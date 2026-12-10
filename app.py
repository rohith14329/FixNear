
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, Response, flash
import os
import csv
import io
import ipaddress
import secrets
import smtplib
from urllib.parse import urlsplit

from datetime import datetime, timedelta

from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from dotenv import load_dotenv

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether

from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from PIL import Image
from authlib.integrations.flask_client import OAuth

from db import get_db_connection
from ai.predict import predict_image, ALLOWED_CATEGORIES
from ai.priority import predict_priority

app = Flask(
    __name__,
    template_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates"),
)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True


@app.after_request
def disable_login_page_cache(response):
    # Make sure browsers do not keep showing an older version of the login page.
    if request.endpoint == "login":
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

load_dotenv()

# Set FLASK_SECRET_KEY to a long random value in every environment. The
# development fallback keeps a local checkout usable but must not be deployed.
app.secret_key = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
)

oauth = OAuth(app)
oauth.register(
    name="google",
    client_id=os.getenv("GOOGLE_CLIENT_ID"),
    client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
    # Google's published OIDC metadata values avoid a discovery-document
    # request during /auth/google. Authlib still validates the ID token's
    # issuer, signature (using Google's JWKS), audience, expiry, and nonce.
    authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
    access_token_url="https://oauth2.googleapis.com/token",
    issuer="https://accounts.google.com",
    jwks_uri="https://www.googleapis.com/oauth2/v3/certs",
    userinfo_endpoint="https://openidconnect.googleapis.com/v1/userinfo",
    id_token_signing_alg_values_supported=["RS256"],
    client_kwargs={"scope": "openid email profile"},
)

facebook_graph_version = os.getenv("FACEBOOK_GRAPH_VERSION", "").strip()
facebook_graph_base = f"https://graph.facebook.com/{facebook_graph_version}/"
oauth.register(
    name="facebook",
    client_id=os.getenv("FACEBOOK_APP_ID"),
    client_secret=os.getenv("FACEBOOK_APP_SECRET"),
    authorize_url=f"https://www.facebook.com/{facebook_graph_version}/dialog/oauth",
    access_token_url=f"{facebook_graph_base}oauth/access_token",
    api_base_url=facebook_graph_base,
    client_kwargs={"scope": "public_profile"},
)


# ==========================================
# FIXNEAR ACTIVE ISSUE CATEGORIES
# ==========================================

# Keep the backend synchronized with the AI model.
# These are the only categories accepted for new reports.
ALLOWED_ISSUE_CATEGORIES = set(ALLOWED_CATEGORIES)
MIN_CIVIC_IMAGE_CONFIDENCE = 75.0



# ==========================================
# SECURE FILE UPLOAD SETTINGS
# ==========================================

UPLOAD_FOLDER = "static/uploads"

app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

# Maximum upload size: 5 MB
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024

# Only these image extensions are allowed
ALLOWED_IMAGE_EXTENSIONS = {
    "jpg",
    "jpeg",
    "png",
    "webp"
}

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# Profile images are stored separately and mapped to the logged-in user ID.
PROFILE_IMAGE_FOLDER = os.path.join(UPLOAD_FOLDER, "profile_images")
os.makedirs(PROFILE_IMAGE_FOLDER, exist_ok=True)

# ==========================================
# USER THEME PREFERENCES
# ==========================================

_user_theme_table_ready = False


def ensure_user_theme_table():
    """
    Create the per-account theme table when the feature is first used.
    Existing users are not modified; they simply receive the default
    dark theme until they choose another theme.
    """
    global _user_theme_table_ready

    if _user_theme_table_ready:
        return

    connection = get_db_connection()
    cursor = connection.cursor()

    try:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id INT PRIMARY KEY,
                theme VARCHAR(10) NOT NULL DEFAULT 'dark',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    ON UPDATE CURRENT_TIMESTAMP
            )
            """
        )
        connection.commit()
        _user_theme_table_ready = True
    finally:
        cursor.close()
        connection.close()


def get_user_theme(user_id):
    """
    Return the saved theme for one citizen account.
    Supported values: dark / light.
    """
    if not user_id:
        return "dark"

    ensure_user_theme_table()

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT theme
            FROM user_preferences
            WHERE user_id = %s
            """,
            (user_id,)
        )

        row = cursor.fetchone()

        if row and row.get("theme") in ("dark", "light"):
            return row["theme"]

        return "dark"
    finally:
        cursor.close()
        connection.close()


@app.route("/api/theme", methods=["POST"])
def save_user_theme():
    """
    Save the appearance choice for the currently logged-in citizen.
    """
    if "user_id" not in session:
        return jsonify({
            "success": False,
            "message": "Login required."
        }), 401

    data = request.get_json(silent=True) or {}
    theme = str(data.get("theme", "")).strip().lower()

    if theme not in ("dark", "light"):
        return jsonify({
            "success": False,
            "message": "Invalid theme."
        }), 400

    ensure_user_theme_table()

    connection = get_db_connection()
    cursor = connection.cursor()

    try:
        cursor.execute(
            """
            INSERT INTO user_preferences (user_id, theme)
            VALUES (%s, %s)
            ON DUPLICATE KEY UPDATE
                theme = %s
            """,
            (session["user_id"], theme, theme)
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
        connection.close()

    # Keep the current Flask session synchronized so the next page
    # immediately uses the same account preference.
    session["user_theme"] = theme

    return jsonify({
        "success": True,
        "theme": theme
    })


@app.context_processor
def inject_fixnear_user_theme():
    """
    Make the logged-in user's theme available to every citizen template.
    """
    user_id = session.get("user_id")

    if not user_id:
        return {"fixnear_theme": "dark"}

    theme = session.get("user_theme")

    if theme not in ("dark", "light"):
        try:
            theme = get_user_theme(user_id)
        except Exception as error:
            print(f"FixNear theme lookup failed: {error}")
            theme = "dark"

        session["user_theme"] = theme

    return {"fixnear_theme": theme}




def is_allowed_image(filename):
    """
    Check whether the filename has
    an allowed image extension.
    """

    if not filename:
        return False

    if "." not in filename:
        return False

    extension = filename.rsplit(".", 1)[1].lower()

    return extension in ALLOWED_IMAGE_EXTENSIONS




def get_profile_image_path(user_id):
    """Return the stored profile image path for one user, if it exists."""

    prefix = f"user_{int(user_id)}."

    for filename in os.listdir(PROFILE_IMAGE_FOLDER):
        if filename.startswith(prefix):
            full_path = os.path.join(PROFILE_IMAGE_FOLDER, filename)
            if os.path.isfile(full_path):
                return os.path.join("uploads", "profile_images", filename).replace("\\", "/")

    return None


def validate_image_file(image):
    """
    Validate uploaded image using:
    1. filename extension
    2. actual image contents
    """

    if not image or not image.filename:
        return False, "No image selected."

    # Check extension
    if not is_allowed_image(image.filename):
        return False, (
            "Invalid image type. "
            "Only JPG, JPEG, PNG and WEBP images are allowed."
        )

    try:

        # Read the image from the upload stream
        image.stream.seek(0)

        img = Image.open(image.stream)

        # Verify that the file is actually a valid image
        img.verify()

        # Reset stream so it can be saved later
        image.stream.seek(0)

        return True, None

    except Exception:

        image.stream.seek(0)

        return False, (
            "The uploaded file is not a valid image."
        )


# ==========================================
# HOME
# ==========================================

@app.route("/")
def home():

    return render_template("index.html")


# ==========================================
# REGISTER
# ==========================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "POST":

        name = request.form["name"].strip()
        email = request.form["email"].strip().lower()
        password = request.form["password"]
        confirm_password = request.form["confirm_password"]

        if password != confirm_password:
            return "Passwords do not match."

        password_hash = generate_password_hash(password)

        connection = get_db_connection()
        cursor = connection.cursor()

        try:

            cursor.execute(
                """
                INSERT INTO users
                (name, email, password_hash)
                VALUES (%s, %s, %s)
                """,
                (
                    name,
                    email,
                    password_hash
                )
            )

            connection.commit()

        except Exception as error:

            connection.rollback()

            return f"Registration failed: {error}"

        finally:

            cursor.close()
            connection.close()

        return redirect(url_for("login"))

    return render_template("register.html")


# ==========================================
# LOGIN
# ==========================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        try:

            # Do NOT filter is_active here.
            # We need to detect a valid but deactivated account.
            cursor.execute(
                """
                SELECT *
                FROM users
                WHERE email = %s
                """,
                (email,)
            )

            user = cursor.fetchone()

        finally:

            cursor.close()
            connection.close()

        # --------------------------------------------------
        # INVALID EMAIL OR PASSWORD
        # --------------------------------------------------

        if not user or not check_password_hash(
            user["password_hash"],
            password
        ):
            return render_template(
                "login.html",
                show_reactivate=False,
                login_error="Invalid email or password."
            )

        # --------------------------------------------------
        # DEACTIVATED CITIZEN ACCOUNT
        # --------------------------------------------------
        # Only show the Reactivate Account option when:
        # 1. The email exists
        # 2. The password is correct
        # 3. The citizen account is deactivated
        # --------------------------------------------------

        if not user["is_active"]:

            if str(user.get("role", "")).lower() in (
                "user",
                "citizen"
            ):

                return render_template(
                    "login.html",
                    show_reactivate=True,
                    login_error=(
                        "Your account is currently deactivated. "
                        "You can reactivate it below."
                    )
                )

            # Do not expose account status for other roles.
            return render_template(
                "login.html",
                show_reactivate=False,
                login_error="Invalid email or password."
            )

        # --------------------------------------------------
        # ACTIVE ADMIN ACCOUNT
        # --------------------------------------------------

        if str(user.get("role", "")).lower() == "admin":

            session["admin_id"] = user["user_id"]
            session["admin_name"] = user["name"]

            return redirect(url_for("admin_dashboard"))

        # --------------------------------------------------
        # ACTIVE CITIZEN ACCOUNT
        # --------------------------------------------------

        session["user_id"] = user["user_id"]
        session["user_name"] = user["name"]
        session["user_role"] = "Citizen"
        session["user_theme"] = get_user_theme(user["user_id"])

        return redirect(url_for("dashboard"))

    # ------------------------------------------------------
    # NORMAL LOGIN PAGE
    # Reactivate option is hidden by default.
    # ------------------------------------------------------

    return render_template(
        "login.html",
        show_reactivate=False
    )


# ==========================================
# CONNECTED SOCIAL ACCOUNTS
# ==========================================

SOCIAL_PROVIDERS = {"google", "facebook"}


def is_placeholder_credential(value):
    """Return True for blank or documentation-style placeholder values."""
    value = str(value or "").strip()
    lowered = value.lower()
    return (
        not value
        or (value.startswith("<") and value.endswith(">"))
        or any(marker in lowered for marker in ("placeholder", "your meta", "meta app id", "meta app secret", "supported graph api version"))
    )


def social_provider_configured(provider):
    if provider == "google":
        return not is_placeholder_credential(os.getenv("GOOGLE_CLIENT_ID")) and not is_placeholder_credential(os.getenv("GOOGLE_CLIENT_SECRET"))
    if provider == "facebook":
        return all(
            not is_placeholder_credential(value)
            for value in (
                os.getenv("FACEBOOK_APP_ID"),
                os.getenv("FACEBOOK_APP_SECRET"),
                facebook_graph_version,
            )
        )
    return False


def facebook_setup_message():
    return (
        "Facebook connection is not configured. Add a real Meta App ID, App Secret, "
        "and Graph API version to .env, then restart FixNear."
    )


def get_facebook_oauth_redirect_uri():
    """Return Facebook's exact callback URI, preferring configured HTTPS hosts."""
    callback_path = url_for("facebook_callback")
    configured_uri = os.getenv("FACEBOOK_REDIRECT_URI", "").strip()
    if configured_uri:
        parsed = urlsplit(configured_uri)
        is_local_http = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not parsed.hostname
            or parsed.username
            or parsed.password
            or (parsed.scheme != "https" and not (parsed.scheme == "http" and is_local_http))
            or parsed.path != callback_path
            or parsed.query
            or parsed.fragment
        ):
            return None, f"FACEBOOK_REDIRECT_URI must be HTTPS and end exactly with {callback_path}."
        return configured_uri, None

    # On this deployment Google already has the public HTTPS tunnel configured.
    # Reuse its origin so Facebook never receives a private IP or HTTP callback.
    google_uri = urlsplit(os.getenv("GOOGLE_REDIRECT_URI", "").strip())
    if google_uri.scheme == "https" and google_uri.hostname and google_uri.netloc:
        return f"{google_uri.scheme}://{google_uri.netloc}{callback_path}", None

    return url_for("facebook_callback", _external=True), None


def social_login_user(user):
    """Establish the same citizen session fields used by password login."""
    if not user or not user.get("is_active") or str(user.get("role", "")).lower() not in ("user", "citizen"):
        return False
    session.clear()
    session["user_id"] = user["user_id"]
    session["user_name"] = user["name"]
    session["user_role"] = "Citizen"
    session["user_theme"] = get_user_theme(user["user_id"])
    return True


def get_linked_provider_ids(user_id):
    connection = get_db_connection()
    cursor = connection.cursor()
    try:
        cursor.execute(
            "SELECT provider FROM connected_accounts WHERE user_id = %s",
            (user_id,),
        )
        return {row[0] for row in cursor.fetchall()}
    finally:
        cursor.close()
        connection.close()


def store_connected_account(user_id, provider, provider_id):
    connection = get_db_connection()
    cursor = connection.cursor()
    try:
        cursor.execute(
            """INSERT INTO connected_accounts (user_id, provider, provider_id)
               VALUES (%s, %s, %s)""",
            (user_id, provider, provider_id),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
        connection.close()


def clear_social_flow_state():
    session.pop("social_action", None)
    session.pop("social_connect_user_id", None)


def get_google_oauth_redirect_uri():
    """Return an OAuth callback URL Google can use for this browser origin.

    Mobile devices cannot complete this web-server flow through a private LAN
    IP. For tunnel/production use, configure one exact HTTPS callback URL and
    open the app through that same hostname so the Flask session is preserved.
    """
    configured_uri = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
    if configured_uri:
        configured = urlsplit(configured_uri)
        current = urlsplit(request.host_url)
        expected_path = url_for("google_callback")
        is_local_http = configured.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            configured.scheme != "https" and not (configured.scheme == "http" and is_local_http)
        ) or not configured.hostname or configured.username or configured.password:
            return None, "Google callback must use HTTPS (HTTP is allowed only on localhost)."
        if configured.path != expected_path or configured.query or configured.fragment:
            return None, f"GOOGLE_REDIRECT_URI must end exactly with {expected_path}."
        if configured.netloc.lower() != current.netloc.lower():
            return None, "Open FixNear using the same HTTPS tunnel address configured for Google OAuth."
        return configured_uri, None

    callback_uri = url_for("google_callback", _external=True)
    callback_host = urlsplit(callback_uri).hostname
    try:
        host_ip = ipaddress.ip_address(callback_host)
    except ValueError:
        host_ip = None
    if host_ip and host_ip.is_private and not host_ip.is_loopback:
        return None, (
            "Google sign-in cannot use this private network address. Open FixNear through an "
            "HTTPS tunnel and set GOOGLE_REDIRECT_URI to that tunnel's /auth/google/callback URL."
        )
    return callback_uri, None


@app.route("/auth/google")
def google_login():
    if not social_provider_configured("google"):
        flash("Google login is not configured yet. Please use email and password.")
        return redirect(url_for("login"))

    # A user may reach the login page through the computer's private LAN IP.
    # Move the browser to the configured HTTPS host before creating OAuth
    # state, so that the session cookie is created on the same host as callback.
    configured_uri = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
    if configured_uri:
        configured = urlsplit(configured_uri)
        current = urlsplit(request.host_url)
        if (
            configured.scheme == "https"
            and configured.hostname
            and configured.path == url_for("google_callback")
            and not configured.query
            and not configured.fragment
            and configured.netloc.lower() != current.netloc.lower()
        ):
            return redirect(
                f"{configured.scheme}://{configured.netloc}{url_for('google_login')}"
            )

    session["social_action"] = "login"
    session.pop("social_connect_user_id", None)
    nonce = secrets.token_urlsafe(32)
    redirect_uri, error = get_google_oauth_redirect_uri()
    if error:
        flash(error)
        return redirect(url_for("login"))
    return oauth.google.authorize_redirect(redirect_uri, nonce=nonce)


@app.route("/settings/connect-google", methods=["POST"])
def connect_google():
    if "user_id" not in session:
        return redirect(url_for("login"))
    if not validate_settings_csrf():
        flash("Please reload Settings and try connecting Google again.")
        return redirect(url_for("dashboard"))
    if not social_provider_configured("google"):
        flash("Google login is not configured yet.")
        return redirect(url_for("dashboard"))
    session["social_action"] = "connect"
    session["social_connect_user_id"] = session["user_id"]
    nonce = secrets.token_urlsafe(32)
    redirect_uri, error = get_google_oauth_redirect_uri()
    if error:
        flash(error)
        return redirect(url_for("dashboard"))
    return oauth.google.authorize_redirect(redirect_uri, nonce=nonce)


@app.route("/auth/google/callback")
def google_callback():
    try:
        token = oauth.google.authorize_access_token()
        identity = token.get("userinfo") or {}
        email = str(identity.get("email", "")).strip().lower()
        provider_id = str(identity.get("sub", "")).strip()
        if not email or not provider_id or identity.get("email_verified") is not True:
            raise ValueError("Google did not return a verified email address.")

        action = session.get("social_action", "login")
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        try:
            cursor.execute("SELECT user_id, name, email, role, is_active FROM users WHERE email = %s", (email,))
            user = cursor.fetchone()
            cursor.execute(
                "SELECT user_id FROM connected_accounts WHERE provider = 'google' AND provider_id = %s",
                (provider_id,),
            )
            linked = cursor.fetchone()
        finally:
            cursor.close()
            connection.close()

        if action == "connect":
            connect_user_id = session.get("social_connect_user_id")
            if not connect_user_id or str(connect_user_id) != str(session.get("user_id")):
                raise ValueError("Your FixNear session changed during account linking. Please try again.")
            if linked and str(linked["user_id"]) != str(connect_user_id):
                raise ValueError("This Google account is already connected to another FixNear account.")
            if linked:
                flash("Google is already connected to a FixNear account.")
            else:
                store_connected_account(connect_user_id, "google", provider_id)
                flash("Google account connected.")
            clear_social_flow_state()
            return redirect(url_for("dashboard"))

        if not user:
            clear_social_flow_state()
            flash("No FixNear account was found with this Google email. Please register first.")
            return redirect(url_for("login"))
        if linked and str(linked["user_id"]) != str(user["user_id"]):
            raise ValueError("This Google account is connected to a different FixNear account. Use email and password or contact support.")
        if not social_login_user(user):
            raise ValueError("This FixNear account is inactive or cannot use citizen login.")
        return redirect(url_for("dashboard"))
    except Exception as error:
        print(f"Google OAuth callback failed: {error}")
        clear_social_flow_state()
        flash("Google sign-in was cancelled or could not be verified. Please try again.")
        return redirect(url_for("login"))


@app.route("/auth/facebook")
def facebook_login():
    if not social_provider_configured("facebook"):
        flash(facebook_setup_message())
        return redirect(url_for("login"))
    if request.args.get("action") == "connect":
        return redirect(url_for("connect_facebook"))
    redirect_uri, error = get_facebook_oauth_redirect_uri()
    if error:
        flash(error)
        return redirect(url_for("login"))
    callback = urlsplit(redirect_uri)
    current = urlsplit(request.host_url)
    if callback.netloc.lower() != current.netloc.lower():
        return redirect(f"{callback.scheme}://{callback.netloc}{url_for('facebook_login')}")
    session["social_action"] = "login"
    session.pop("social_connect_user_id", None)
    return oauth.facebook.authorize_redirect(redirect_uri)


def validate_settings_csrf():
    submitted = request.form.get("csrf_token", "")
    expected = session.get("settings_csrf_token", "")
    return bool(submitted and expected and secrets.compare_digest(submitted, expected))


@app.route("/settings/connect-facebook", methods=["POST"])
def connect_facebook():
    if "user_id" not in session:
        return redirect(url_for("login"))
    if not validate_settings_csrf():
        flash("Please reload Settings and try connecting Facebook again.")
        return redirect(url_for("dashboard"))
    if not social_provider_configured("facebook"):
        flash(facebook_setup_message())
        return redirect(url_for("dashboard"))
    redirect_uri, error = get_facebook_oauth_redirect_uri()
    if error:
        flash(error)
        return redirect(url_for("dashboard"))
    callback = urlsplit(redirect_uri)
    current = urlsplit(request.host_url)
    if callback.netloc.lower() != current.netloc.lower():
        flash("Open FixNear using the configured HTTPS address, sign in there, then connect Facebook from Settings.")
        return redirect(url_for("dashboard"))
    session["social_action"] = "connect"
    session["social_connect_user_id"] = session["user_id"]
    return oauth.facebook.authorize_redirect(redirect_uri)


@app.route("/auth/facebook/callback")
def facebook_callback():
    try:
        token = oauth.facebook.authorize_access_token()
        response = oauth.facebook.get("me?fields=id")
        response.raise_for_status()
        identity = response.json()
        provider_id = str(identity.get("id", "")).strip()
        if not provider_id:
            raise ValueError("Facebook did not return an account ID.")

        action = session.get("social_action", "login")
        if action == "connect":
            connect_user_id = session.get("social_connect_user_id")
            if not connect_user_id or str(connect_user_id) != str(session.get("user_id")):
                raise ValueError("Your FixNear session changed during account linking. Please try again.")
            store_connected_account(connect_user_id, "facebook", provider_id)
            clear_social_flow_state()
            flash("Facebook account connected.")
            return redirect(url_for("dashboard"))

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        try:
            cursor.execute(
                """SELECT u.user_id, u.name, u.role, u.is_active
                   FROM connected_accounts AS ca
                   JOIN users AS u ON u.user_id = ca.user_id
                   WHERE ca.provider = 'facebook' AND ca.provider_id = %s""",
                (provider_id,),
            )
            user = cursor.fetchone()
        finally:
            cursor.close()
            connection.close()
        clear_social_flow_state()
        if not user:
            flash("This Facebook account is not connected to a FixNear account. Please log in with your email and password and connect Facebook from Settings.")
            return redirect(url_for("login"))
        if not social_login_user(user):
            raise ValueError("This FixNear account is inactive or cannot use citizen login.")
        return redirect(url_for("dashboard"))
    except Exception as error:
        print(f"Facebook OAuth callback failed: {error}")
        clear_social_flow_state()
        flash("Facebook sign-in was cancelled or could not be verified. Please try again.")
        return redirect(url_for("login"))


@app.route("/settings/disconnect-account/<provider>", methods=["POST"])
def disconnect_social_account(provider):
    if "user_id" not in session:
        return redirect(url_for("login"))
    if provider not in SOCIAL_PROVIDERS or not validate_settings_csrf():
        flash("Please reload Settings and try again.")
        return redirect(url_for("dashboard"))
    connection = get_db_connection()
    cursor = connection.cursor()
    try:
        cursor.execute(
            "DELETE FROM connected_accounts WHERE user_id = %s AND provider = %s",
            (session["user_id"], provider),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
        connection.close()
    flash(f"{provider.title()} account disconnected.")
    return redirect(url_for("dashboard"))


# ==========================================
# SEND PASSWORD RESET OTP EMAIL
# ==========================================

def send_reset_otp_email(receiver_email, otp):

    sender_email = os.getenv("MAIL_EMAIL")
    sender_password = os.getenv("MAIL_APP_PASSWORD")

    if not sender_email or not sender_password:
        raise Exception("Email configuration is missing in .env")

    subject = "FixNear — Password Reset OTP"

    # ------------------------------------------
    # PLAIN TEXT VERSION
    # ------------------------------------------

    plain_body = f"""
Hello,

We received a request to reset your FixNear password.

Your FixNear verification code is:

{otp}

This verification code is valid for 5 minutes.

If you did not request a password reset,
you can safely ignore this email.

Regards,
FixNear Team
"""

    # ------------------------------------------
    # HTML VERSION
    # ------------------------------------------

    html_body = f"""
<!DOCTYPE html>

<html>

<head>

    <meta charset="UTF-8">

    <meta name="viewport"
          content="width=device-width, initial-scale=1.0">

    <title>FixNear Password Reset</title>

</head>

<body style="
    margin:0;
    padding:0;
    background:#f4f7fb;
    font-family:Arial,Helvetica,sans-serif;
">

    <div style="
        max-width:600px;
        margin:40px auto;
        background:#ffffff;
        border-radius:16px;
        overflow:hidden;
        box-shadow:0 8px 30px rgba(0,0,0,0.08);
    ">

        <!-- HEADER -->

        <div style="
            background:#2563eb;
            padding:28px 24px;
            text-align:center;
        ">

            <div style="
                color:#ffffff;
                font-size:28px;
                font-weight:800;
            ">
                ✦ FixNear
            </div>

            <div style="
                color:#dbeafe;
                font-size:14px;
                margin-top:6px;
            ">
                Civic Issue Reporting Platform
            </div>

        </div>


        <!-- CONTENT -->

        <div style="
            padding:32px 28px;
        ">

            <h2 style="
                margin:0 0 12px 0;
                color:#111827;
                font-size:22px;
            ">
                Password Reset
            </h2>


            <p style="
                color:#4b5563;
                font-size:15px;
                line-height:1.6;
            ">
                Hello,
            </p>


            <p style="
                color:#4b5563;
                font-size:15px;
                line-height:1.6;
            ">
                We received a request to reset your
                FixNear account password.
            </p>


            <p style="
                color:#4b5563;
                font-size:15px;
                line-height:1.6;
            ">
                Please use the verification code below:
            </p>


            <!-- OTP BOX -->

            <div style="
                margin:28px 0;
                padding:20px;
                background:#eff6ff;
                border:1px solid #bfdbfe;
                border-radius:12px;
                text-align:center;
            ">

                <div style="
                    color:#64748b;
                    font-size:12px;
                    font-weight:700;
                    text-transform:uppercase;
                    letter-spacing:1.5px;
                    margin-bottom:10px;
                ">
                    Verification Code
                </div>

                <div style="
                    color:#1d4ed8;
                    font-size:34px;
                    font-weight:800;
                    letter-spacing:8px;
                ">
                    {otp}
                </div>

            </div>


            <p style="
                color:#6b7280;
                font-size:14px;
                line-height:1.6;
            ">
                ⏱️ This verification code is valid for
                <strong>5 minutes</strong>.
            </p>


            <p style="
                color:#6b7280;
                font-size:14px;
                line-height:1.6;
            ">
                If you did not request a password reset,
                you can safely ignore this email.
            </p>

        </div>


        <!-- FOOTER -->

        <div style="
            background:#f8fafc;
            border-top:1px solid #e5e7eb;
            padding:20px 28px;
            text-align:center;
        ">

            <div style="
                color:#111827;
                font-size:14px;
                font-weight:700;
            ">
                FixNear Team
            </div>

            <div style="
                color:#9ca3af;
                font-size:12px;
                margin-top:5px;
            ">
                Making neighborhoods cleaner, safer and better.
            </div>

        </div>

    </div>

</body>

</html>
"""

    # ------------------------------------------
    # CREATE EMAIL
    # ------------------------------------------

    message = MIMEMultipart("alternative")

    message["From"] = f"FixNear <{sender_email}>"
    message["To"] = receiver_email
    message["Subject"] = subject

    # Plain-text fallback
    message.attach(
        MIMEText(
            plain_body,
            "plain",
            "utf-8"
        )
    )

    # HTML version
    message.attach(
        MIMEText(
            html_body,
            "html",
            "utf-8"
        )
    )

    # ------------------------------------------
    # SEND THROUGH GMAIL SMTP
    # ------------------------------------------

    with smtplib.SMTP(
        "smtp.gmail.com",
        587
    ) as server:

        server.starttls()

        server.login(
            sender_email,
            sender_password
        )

        server.sendmail(
            sender_email,
            receiver_email,
            message.as_string()
        )


# ==========================================
# ACCOUNT OTP HELPERS
# ==========================================

def send_account_otp_email(receiver_email, otp, purpose):

    sender_email = os.getenv("MAIL_EMAIL")
    sender_password = os.getenv("MAIL_APP_PASSWORD")

    if not sender_email or not sender_password:
        raise Exception("Email configuration is missing in .env")

    # ------------------------------------------
    # EMAIL CONTENT
    # ------------------------------------------

    if purpose == "deactivate":

        subject = "FixNear — Account Deactivation OTP"

        title = "Account Deactivation"
        message_text = (
            "You requested to deactivate your FixNear account."
        )

    elif purpose == "delete":

        subject = "FixNear — Account Deletion OTP"
        title = "Account Deletion"
        message_text = (
            "You requested permanent deletion of your FixNear account and submitted reports."
        )

    else:

        subject = "FixNear — Account Reactivation OTP"

        title = "Account Reactivation"
        message_text = (
            "You requested to reactivate your FixNear account."
        )

    # ------------------------------------------
    # PLAIN TEXT VERSION
    # ------------------------------------------

    plain_body = f"""
Hello,

{message_text}

Your FixNear verification code is:

{otp}

This OTP is valid for 5 minutes.

If you did not request this action, please ignore this email.

Regards,
FixNear Team
"""

    # ------------------------------------------
    # HTML VERSION
    # ------------------------------------------

    html_body = f"""
<!DOCTYPE html>

<html>

<head>

    <meta charset="UTF-8">

    <meta name="viewport"
          content="width=device-width, initial-scale=1.0">

    <title>FixNear OTP</title>

</head>

<body style="
    margin:0;
    padding:0;
    background:#f4f7fb;
    font-family:Arial,Helvetica,sans-serif;
">

    <div style="
        max-width:600px;
        margin:40px auto;
        background:#ffffff;
        border-radius:16px;
        overflow:hidden;
        box-shadow:0 8px 30px rgba(0,0,0,0.08);
    ">

        <!-- HEADER -->

        <div style="
            background:#2563eb;
            padding:28px 24px;
            text-align:center;
        ">

            <div style="
                color:#ffffff;
                font-size:28px;
                font-weight:800;
            ">
                ✦ FixNear
            </div>

            <div style="
                color:#dbeafe;
                font-size:14px;
                margin-top:6px;
            ">
                Civic Issue Reporting Platform
            </div>

        </div>


        <!-- CONTENT -->

        <div style="
            padding:32px 28px;
        ">

            <h2 style="
                margin:0 0 12px 0;
                color:#111827;
                font-size:22px;
            ">
                {title}
            </h2>


            <p style="
                color:#4b5563;
                font-size:15px;
                line-height:1.6;
            ">
                Hello,
            </p>


            <p style="
                color:#4b5563;
                font-size:15px;
                line-height:1.6;
            ">
                {message_text}
            </p>


            <p style="
                color:#4b5563;
                font-size:15px;
                line-height:1.6;
            ">
                Please use the verification code below:
            </p>


            <!-- OTP BOX -->

            <div style="
                margin:28px 0;
                padding:20px;
                background:#eff6ff;
                border:1px solid #bfdbfe;
                border-radius:12px;
                text-align:center;
            ">

                <div style="
                    color:#64748b;
                    font-size:12px;
                    font-weight:700;
                    text-transform:uppercase;
                    letter-spacing:1.5px;
                    margin-bottom:10px;
                ">
                    Verification Code
                </div>

                <div style="
                    color:#1d4ed8;
                    font-size:34px;
                    font-weight:800;
                    letter-spacing:8px;
                ">
                    {otp}
                </div>

            </div>


            <p style="
                color:#6b7280;
                font-size:14px;
                line-height:1.6;
            ">
                ⏱️ This verification code is valid for
                <strong>5 minutes</strong>.
            </p>


            <p style="
                color:#6b7280;
                font-size:14px;
                line-height:1.6;
            ">
                If you did not request this action,
                you can safely ignore this email.
            </p>

        </div>


        <!-- FOOTER -->

        <div style="
            background:#f8fafc;
            border-top:1px solid #e5e7eb;
            padding:20px 28px;
            text-align:center;
        ">

            <div style="
                color:#111827;
                font-size:14px;
                font-weight:700;
            ">
                FixNear Team
            </div>

            <div style="
                color:#9ca3af;
                font-size:12px;
                margin-top:5px;
            ">
                Making neighborhoods cleaner, safer and better.
            </div>

        </div>

    </div>

</body>

</html>
"""

    # ------------------------------------------
    # CREATE EMAIL
    # ------------------------------------------

    message = MIMEMultipart("alternative")

    message["From"] = f"FixNear <{sender_email}>"
    message["To"] = receiver_email
    message["Subject"] = subject

    # Plain-text fallback
    message.attach(
        MIMEText(
            plain_body,
            "plain",
            "utf-8"
        )
    )

    # HTML version
    message.attach(
        MIMEText(
            html_body,
            "html",
            "utf-8"
        )
    )

    # ------------------------------------------
    # SEND THROUGH GMAIL SMTP
    # ------------------------------------------

    with smtplib.SMTP(
        "smtp.gmail.com",
        587
    ) as server:

        server.starttls()

        server.login(
            sender_email,
            sender_password
        )

        server.sendmail(
            sender_email,
            receiver_email,
            message.as_string()
        )

# ==========================================
# CREATE ACCOUNT OTP
# ==========================================

def create_account_otp(user_id, purpose):

    # Generate secure 6-digit OTP
    otp = str(
        secrets.randbelow(900000) + 100000
    )

    # Store only hashed OTP in database
    otp_hash = generate_password_hash(otp)

    # OTP valid for 5 minutes
    expires_at = (
        datetime.now()
        + timedelta(minutes=5)
    )

    connection = get_db_connection()
    cursor = connection.cursor()

    try:

        # Remove previous OTP
        # for the same user and action
        cursor.execute(
            """
            DELETE FROM account_otp
            WHERE user_id = %s
              AND purpose = %s
            """,
            (
                user_id,
                purpose
            )
        )

        # Store new OTP
        cursor.execute(
            """
            INSERT INTO account_otp
            (
                user_id,
                purpose,
                otp_hash,
                expires_at,
                attempts
            )
            VALUES (%s, %s, %s, %s, 0)
            """,
            (
                user_id,
                purpose,
                otp_hash,
                expires_at
            )
        )

        connection.commit()

    except Exception:

        connection.rollback()

        raise

    finally:

        cursor.close()
        connection.close()

    # Return the plain OTP
    # so it can be sent by email
    return otp

# ==========================================
# DEACTIVATE MY ACCOUNT
# ==========================================

@app.route("/deactivate-account", methods=["GET", "POST"])
def deactivate_account():

    if "user_id" not in session:
        return redirect(url_for("login"))

    user_id = session["user_id"]

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:

        cursor.execute(
            """
            SELECT user_id, name, email, role, is_active
            FROM users
            WHERE user_id = %s
              AND LOWER(role) IN ('user', 'citizen')
            """,
            (user_id,)
        )

        user = cursor.fetchone()

    finally:
        cursor.close()
        connection.close()

    if not user:
        return redirect(url_for("login"))

    if not user["is_active"]:
        return redirect(url_for("login"))

    if request.method == "POST":

        try:

            otp = create_account_otp(
                user["user_id"],
                "deactivate"
            )

            send_account_otp_email(
                user["email"],
                otp,
                "deactivate"
            )

            session["deactivate_user_id"] = user["user_id"]

            return redirect(
                url_for("verify_deactivate_otp")
            )

        except Exception as error:

            print(f"Account deactivation OTP failed: {error}")

            return render_template(
                "deactivate_account.html",
                user=user,
                error="Unable to send OTP. Please try again."
            )

    return render_template(
        "deactivate_account.html",
        user=user
    )

# ==========================================
# VERIFY DEACTIVATION OTP
# ==========================================

def otp_verification_error(template_name, message):
    """Return an inline OTP error for the animated form or its normal POST."""
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"success": False, "message": message}), 400
    return render_template(template_name, error=message)


@app.route("/verify-deactivate-otp", methods=["GET", "POST"])
def verify_deactivate_otp():

    user_id = session.get("deactivate_user_id")

    if not user_id:
        return redirect(url_for("login"))

    if request.method == "POST":

        entered_otp = request.form.get(
            "otp",
            ""
        ).strip()

        if not entered_otp.isdigit() or len(entered_otp) != 6:
            return otp_verification_error(
                "verify_deactivate_otp.html", "Please enter a valid 6-digit OTP."
            )

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        try:

            cursor.execute(
                """
                SELECT *
                FROM account_otp
                WHERE user_id = %s
                  AND purpose = 'deactivate'
                ORDER BY otp_id DESC
                LIMIT 1
                """,
                (user_id,)
            )

            otp_record = cursor.fetchone()

            if not otp_record:

                return otp_verification_error(
                    "verify_deactivate_otp.html", "OTP not found. Please request a new OTP."
                )

            if datetime.now() > otp_record["expires_at"]:

                cursor.execute(
                    """
                    DELETE FROM account_otp
                    WHERE otp_id = %s
                    """,
                    (otp_record["otp_id"],)
                )

                connection.commit()

                return otp_verification_error(
                    "verify_deactivate_otp.html", "OTP has expired. Please request a new OTP."
                )

            if otp_record["attempts"] >= 5:

                return otp_verification_error(
                    "verify_deactivate_otp.html", "Too many incorrect attempts. Please request a new OTP."
                )

            if not check_password_hash(
                otp_record["otp_hash"],
                entered_otp
            ):

                cursor.execute(
                    """
                    UPDATE account_otp
                    SET attempts = attempts + 1
                    WHERE otp_id = %s
                    """,
                    (otp_record["otp_id"],)
                )

                connection.commit()

                return otp_verification_error(
                    "verify_deactivate_otp.html", "Incorrect OTP."
                )

            cursor.execute(
                """
                UPDATE users
                SET is_active = FALSE
                WHERE user_id = %s
                  AND LOWER(role) IN ('user', 'citizen')
                """,
                (user_id,)
            )

            cursor.execute(
                """
                DELETE FROM account_otp
                WHERE otp_id = %s
                """,
                (otp_record["otp_id"],)
            )

            connection.commit()

        except Exception as error:

            connection.rollback()

            print(
                f"Account deactivation failed: {error}"
            )

            return otp_verification_error(
                "verify_deactivate_otp.html", "Unable to deactivate account."
            )

        finally:

            cursor.close()
            connection.close()

        # Remove citizen login session
        session.pop("user_id", None)
        session.pop("user_name", None)
        session.pop("user_role", None)
        session.pop("deactivate_user_id", None)

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({
                "success": True,
                "success_message": "Your account was deactivated successfully.",
                "redirect_url": url_for("login")
            })

        return render_template(
            "account_deactivated.html"
        )

    return render_template(
        "verify_deactivate_otp.html"
    )


# ==========================================
# PERMANENT ACCOUNT DELETION
# ==========================================

@app.route("/delete-account", methods=["GET", "POST"])
def delete_account():
    user_id = session.get("user_id")
    if not user_id:
        return redirect(url_for("login"))

    if request.method == "GET":
        return render_template(
            "delete_account.html",
            csrf_token=session.setdefault("settings_csrf_token", secrets.token_urlsafe(32)),
        )

    if not validate_settings_csrf():
        flash("Please reload Settings and try again.")
        return redirect(url_for("dashboard"))
    if request.form.get("confirm_delete") != "yes":
        return render_template(
            "delete_account.html",
            csrf_token=session.get("settings_csrf_token", ""),
            error="Please confirm that you understand what will be permanently deleted.",
        )

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT user_id, email, role, is_active FROM users WHERE user_id = %s",
            (user_id,),
        )
        user = cursor.fetchone()
    finally:
        cursor.close()
        connection.close()

    if not user or not user["is_active"] or (user.get("role") or "").lower() != "user":
        session.clear()
        return redirect(url_for("login"))

    try:
        otp = create_account_otp(user_id, "delete")
        send_account_otp_email(user["email"], otp, "delete")
        session["delete_user_id"] = user_id
        return redirect(url_for("verify_delete_account_otp"))
    except Exception as error:
        print(f"Account deletion OTP failed: {error}")
        return render_template(
            "delete_account.html",
            csrf_token=session.get("settings_csrf_token", ""),
            error="Unable to send the verification code. Please try again.",
        )


@app.route("/verify-delete-account-otp", methods=["GET", "POST"])
def verify_delete_account_otp():
    user_id = session.get("delete_user_id")
    if not user_id or session.get("user_id") != user_id:
        return redirect(url_for("login"))

    if request.method == "POST":
        if not validate_settings_csrf():
            return render_template(
                "verify_delete_account_otp.html",
                error="Your security check expired. Return to Settings and try again.",
                csrf_token=session.get("settings_csrf_token", ""),
            )

        entered_otp = request.form.get("otp", "").strip()
        if not entered_otp.isdigit() or len(entered_otp) != 6:
            return render_template(
                "verify_delete_account_otp.html",
                error="Please enter a valid 6-digit OTP.",
                csrf_token=session.get("settings_csrf_token", ""),
            )

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        image_paths = []
        profile_path = get_profile_image_path(user_id)
        try:
            cursor.execute(
                "SELECT * FROM account_otp WHERE user_id = %s AND purpose = 'delete' ORDER BY otp_id DESC LIMIT 1",
                (user_id,),
            )
            otp_record = cursor.fetchone()
            if not otp_record:
                return render_template(
                    "verify_delete_account_otp.html",
                    error="OTP not found. Return to Settings and request a new code.",
                    csrf_token=session.get("settings_csrf_token", ""),
                )
            if datetime.now() > otp_record["expires_at"]:
                cursor.execute("DELETE FROM account_otp WHERE otp_id = %s", (otp_record["otp_id"],))
                connection.commit()
                return render_template(
                    "verify_delete_account_otp.html",
                    error="OTP expired. Return to Settings and request a new code.",
                    csrf_token=session.get("settings_csrf_token", ""),
                )
            if otp_record["attempts"] >= 5:
                return render_template(
                    "verify_delete_account_otp.html",
                    error="Too many incorrect attempts. Return to Settings and request a new code.",
                    csrf_token=session.get("settings_csrf_token", ""),
                )
            if not check_password_hash(otp_record["otp_hash"], entered_otp):
                cursor.execute(
                    "UPDATE account_otp SET attempts = attempts + 1 WHERE otp_id = %s",
                    (otp_record["otp_id"],),
                )
                connection.commit()
                return render_template(
                    "verify_delete_account_otp.html",
                    error="Incorrect OTP.",
                    csrf_token=session.get("settings_csrf_token", ""),
                )

            # Preserve the FixNear user's public reports for nobody: this is a
            # full account deletion, including the user's report history.
            cursor.execute("SELECT image_path FROM issues WHERE user_id = %s", (user_id,))
            image_paths = [row["image_path"] for row in cursor.fetchall() if row["image_path"]]
            cursor.execute("DELETE FROM issues WHERE user_id = %s", (user_id,))
            cursor.execute("DELETE FROM user_preferences WHERE user_id = %s", (user_id,))
            cursor.execute("DELETE FROM users WHERE user_id = %s AND role = 'user'", (user_id,))
            if cursor.rowcount != 1:
                raise RuntimeError("Account could not be deleted")
            connection.commit()
        except Exception as error:
            connection.rollback()
            print(f"Account deletion failed: {error}")
            return render_template(
                "verify_delete_account_otp.html",
                error="Unable to delete the account. Please try again or contact support.",
                csrf_token=session.get("settings_csrf_token", ""),
            )
        finally:
            cursor.close()
            connection.close()

        # Remove only files located inside FixNear's upload folders.
        upload_root = os.path.abspath(app.config["UPLOAD_FOLDER"])
        for relative_path in image_paths:
            candidate = os.path.abspath(os.path.join("static", relative_path))
            if os.path.commonpath([upload_root, candidate]) == upload_root and os.path.isfile(candidate):
                try:
                    os.remove(candidate)
                except OSError as error:
                    print(f"Could not remove deleted account upload: {error}")
        if profile_path:
            profile_file = os.path.abspath(os.path.join("static", profile_path))
            profile_root = os.path.abspath(PROFILE_IMAGE_FOLDER)
            if os.path.commonpath([profile_root, profile_file]) == profile_root and os.path.isfile(profile_file):
                try:
                    os.remove(profile_file)
                except OSError as error:
                    print(f"Could not remove deleted account profile image: {error}")

        session.clear()
        flash("Your FixNear account and its submitted reports were permanently deleted.")
        return redirect(url_for("login"))

    return render_template(
        "verify_delete_account_otp.html",
        csrf_token=session.get("settings_csrf_token", ""),
    )

# ==========================================
# REACTIVATE ACCOUNT
# ==========================================

@app.route("/reactivate-account", methods=["GET", "POST"])
def reactivate_account():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()

        if not email:
            return render_template(
                "reactivate_account.html",
                error="Please enter your email address."
            )

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        try:

            cursor.execute(
                """
                SELECT user_id, name, email, role, is_active
                FROM users
                WHERE email = %s
                  AND LOWER(role) IN ('user', 'citizen')
                """,
                (email,)
            )

            user = cursor.fetchone()

        finally:

            cursor.close()
            connection.close()

        if not user:
            return render_template(
                "reactivate_account.html",
                error="No citizen account found with this email."
            )

        if user["is_active"]:
            return render_template(
                "reactivate_account.html",
                error="This account is already active. Please login."
            )

        try:

            otp = create_account_otp(
                user["user_id"],
                "reactivate"
            )

            send_account_otp_email(
                user["email"],
                otp,
                "reactivate"
            )

            session["reactivate_user_id"] = user["user_id"]

            return redirect(
                url_for("verify_reactivate_otp")
            )

        except Exception as error:

            print(
                f"Account reactivation OTP failed: {error}"
            )

            return render_template(
                "reactivate_account.html",
                error="Unable to send OTP. Please try again."
            )

    return render_template(
        "reactivate_account.html"
    )


# ==========================================
# VERIFY REACTIVATION OTP
# ==========================================

@app.route("/verify-reactivate-otp", methods=["GET", "POST"])
def verify_reactivate_otp():

    user_id = session.get("reactivate_user_id")

    if not user_id:
        return redirect(url_for("reactivate_account"))

    if request.method == "POST":

        entered_otp = request.form.get(
            "otp",
            ""
        ).strip()

        if not entered_otp.isdigit() or len(entered_otp) != 6:

            return otp_verification_error(
                "verify_reactivate_otp.html", "Please enter a valid 6-digit OTP."
            )

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        try:

            cursor.execute(
                """
                SELECT *
                FROM account_otp
                WHERE user_id = %s
                  AND purpose = 'reactivate'
                ORDER BY otp_id DESC
                LIMIT 1
                """,
                (user_id,)
            )

            otp_record = cursor.fetchone()

            if not otp_record:

                return otp_verification_error(
                    "verify_reactivate_otp.html", "OTP not found. Please request a new OTP."
                )

            if datetime.now() > otp_record["expires_at"]:

                cursor.execute(
                    """
                    DELETE FROM account_otp
                    WHERE otp_id = %s
                    """,
                    (otp_record["otp_id"],)
                )

                connection.commit()

                return otp_verification_error(
                    "verify_reactivate_otp.html", "OTP has expired. Please request a new OTP."
                )

            if otp_record["attempts"] >= 5:

                return otp_verification_error(
                    "verify_reactivate_otp.html", "Too many incorrect attempts. Please request a new OTP."
                )

            if not check_password_hash(
                otp_record["otp_hash"],
                entered_otp
            ):

                cursor.execute(
                    """
                    UPDATE account_otp
                    SET attempts = attempts + 1
                    WHERE otp_id = %s
                    """,
                    (otp_record["otp_id"],)
                )

                connection.commit()

                return otp_verification_error(
                    "verify_reactivate_otp.html", "Incorrect OTP."
                )

            cursor.execute(
                """
                UPDATE users
                SET is_active = TRUE
                WHERE user_id = %s
                  AND LOWER(role) IN ('user', 'citizen')
                """,
                (user_id,)
            )

            cursor.execute(
                """
                DELETE FROM account_otp
                WHERE otp_id = %s
                """,
                (otp_record["otp_id"],)
            )

            connection.commit()

        except Exception as error:

            connection.rollback()

            print(
                f"Account reactivation failed: {error}"
            )

            return otp_verification_error(
                "verify_reactivate_otp.html", "Unable to reactivate account."
            )

        finally:

            cursor.close()
            connection.close()

        session.pop("reactivate_user_id", None)

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({
                "success": True,
                "success_message": "Your account was reactivated successfully.",
                "redirect_url": url_for("login")
            })

        return render_template(
            "account_reactivated.html"
        )

    return render_template(
        "verify_reactivate_otp.html"
    )


# ==========================================
# FORGOT PASSWORD
# ==========================================

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()

        if not email:
            return "Please enter your email address.", 400

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        try:

            cursor.execute(
                """
                SELECT user_id, name, email
                FROM users
                WHERE email = %s
                """,
                (email,)
            )

            user = cursor.fetchone()

        finally:

            cursor.close()
            connection.close()

        # Check whether the email exists
        if not user:
            return "No account found with this email address.", 404

        # Generate a secure 6-digit OTP
        otp = str(secrets.randbelow(900000) + 100000)

        # Store OTP information temporarily in the session
        session["reset_email"] = email
        session["reset_otp"] = otp
        session["reset_otp_expires"] = (
            datetime.now() + timedelta(minutes=5)
        ).timestamp()

        # Send OTP to the registered email
        try:

            send_reset_otp_email(
                email,
                otp
            )

        except Exception as error:

            print(f"OTP email failed: {error}")

            session.pop("reset_email", None)
            session.pop("reset_otp", None)
            session.pop("reset_otp_expires", None)

            return "Could not send OTP email. Please check your email configuration.", 500

        return redirect(url_for("verify_otp"))

    return render_template("forgot_password.html")

# ==========================================
# VERIFY OTP
# ==========================================

@app.route("/verify-otp", methods=["GET", "POST"])
def verify_otp():

    # Make sure an OTP reset session exists
    if "reset_otp" not in session:
        return redirect(url_for("forgot_password"))

    if request.method == "POST":

        entered_otp = request.form.get("otp", "").strip()

        stored_otp = session.get("reset_otp")
        expires_at = session.get("reset_otp_expires")

        # The redesigned Verify OTP page verifies through AJAX so the
        # six-digit animation can stay on the same page. Normal POSTs
        # are still supported as a fallback.
        is_ajax = (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or "application/json" in request.headers.get("Accept", "")
        )

        # Check OTP expiry
        if not expires_at or datetime.now().timestamp() > expires_at:

            session.pop("reset_otp", None)
            session.pop("reset_otp_expires", None)

            message = "OTP has expired. Please request a new OTP."

            if is_ajax:
                return jsonify({
                    "success": False,
                    "message": message
                }), 400

            flash(message, "error")
            return render_template("verify_otp.html"), 400

        # Check OTP
        if entered_otp != stored_otp:

            message = "Invalid OTP. Please try again."

            if is_ajax:
                return jsonify({
                    "success": False,
                    "message": message
                }), 400

            flash(message, "error")
            return render_template("verify_otp.html"), 400

        # OTP is correct
        session["reset_verified"] = True

        # Remove OTP so it cannot be reused
        session.pop("reset_otp", None)
        session.pop("reset_otp_expires", None)

        if is_ajax:
            return jsonify({
                "success": True,
                "redirect_url": url_for("reset_password")
            })

        return redirect(url_for("reset_password"))

    return render_template("verify_otp.html")

# ==========================================
# RESET PASSWORD
# ==========================================

@app.route("/reset-password", methods=["GET", "POST"])
def reset_password():

    # User must verify OTP first
    if not session.get("reset_verified"):
        return redirect(url_for("forgot_password"))

    reset_email = session.get("reset_email")

    if not reset_email:
        return redirect(url_for("forgot_password"))

    if request.method == "POST":

        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        # Check password length
        if len(password) < 6:
            return "Password must contain at least 6 characters.", 400

        # Check passwords match
        if password != confirm_password:
            return "Passwords do not match.", 400

        # Hash the new password
        password_hash = generate_password_hash(password)

        connection = get_db_connection()
        cursor = connection.cursor()

        try:

            cursor.execute(
                """
                UPDATE users
                SET password_hash = %s
                WHERE email = %s
                """,
                (
                    password_hash,
                    reset_email
                )
            )

            if cursor.rowcount == 0:
                connection.rollback()
                return "Account not found.", 404

            connection.commit()

        except Exception as error:

            connection.rollback()

            return f"Password reset failed: {error}", 500

        finally:

            cursor.close()
            connection.close()

        # Clear password reset session
        session.pop("reset_email", None)
        session.pop("reset_verified", None)
        session.pop("reset_otp", None)
        session.pop("reset_otp_expires", None)

        return redirect(url_for("login"))

    return render_template("reset_password.html")

# ==========================================
# NOTIFICATIONS
# ==========================================

@app.route("/notifications")
def notifications():

    if "user_id" not in session:
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT
                notification_id,
                issue_id,
                message,
                is_read,
                created_at
            FROM notifications
            WHERE user_id = %s
            ORDER BY created_at DESC
            LIMIT 20
            """,
            (session["user_id"],)
        )

        notification_rows = cursor.fetchall()

        cursor.execute(
            """
            SELECT COUNT(*) AS unread_count
            FROM notifications
            WHERE user_id = %s
              AND is_read = FALSE
            """,
            (session["user_id"],)
        )

        unread_result = cursor.fetchone()

    finally:
        cursor.close()
        connection.close()

    return jsonify({
        "success": True,
        "notifications": notification_rows,
        "unread_count": unread_result["unread_count"]
    })


@app.route("/notifications/unread-count")
def notification_unread_count():

    if "user_id" not in session:
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT COUNT(*) AS unread_count
            FROM notifications
            WHERE user_id = %s
              AND is_read = FALSE
            """,
            (session["user_id"],)
        )

        result = cursor.fetchone()

    finally:
        cursor.close()
        connection.close()

    return jsonify({
        "success": True,
        "unread_count": result["unread_count"]
    })


@app.route("/notifications/mark-read/<int:notification_id>", methods=["POST"])
def mark_notification_read(notification_id):

    if "user_id" not in session:
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    connection = get_db_connection()
    cursor = connection.cursor()

    try:
        cursor.execute(
            """
            UPDATE notifications
            SET is_read = TRUE
            WHERE notification_id = %s
              AND user_id = %s
            """,
            (
                notification_id,
                session["user_id"]
            )
        )

        connection.commit()

    except Exception as error:
        connection.rollback()

        return jsonify({
            "success": False,
            "message": f"Could not mark notification as read: {error}"
        }), 500

    finally:
        cursor.close()
        connection.close()

    return jsonify({
        "success": True
    })


@app.route("/notifications/mark-all-read", methods=["POST"])
def mark_all_notifications_read():

    if "user_id" not in session:
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    connection = get_db_connection()
    cursor = connection.cursor()

    try:
        cursor.execute(
            """
            UPDATE notifications
            SET is_read = TRUE
            WHERE user_id = %s
              AND is_read = FALSE
            """,
            (session["user_id"],)
        )

        connection.commit()

    except Exception as error:
        connection.rollback()

        return jsonify({
            "success": False,
            "message": f"Could not mark notifications as read: {error}"
        }), 500

    finally:
        cursor.close()
        connection.close()

    return jsonify({
        "success": True
    })


# ==========================================
# PROFILE IMAGE
# ==========================================

@app.route("/profile-image", methods=["POST"])
def upload_profile_image():

    if "user_id" not in session:
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    image = request.files.get("profile_image")

    valid, error_message = validate_image_file(image)

    if not valid:
        return jsonify({
            "success": False,
            "message": error_message
        }), 400

    user_id = int(session["user_id"])
    extension = secure_filename(image.filename).rsplit(".", 1)[1].lower()

    # Remove the previous image for this user so every user has
    # one active profile picture only.
    prefix = f"user_{user_id}."
    for filename in os.listdir(PROFILE_IMAGE_FOLDER):
        if filename.startswith(prefix):
            old_path = os.path.join(PROFILE_IMAGE_FOLDER, filename)
            if os.path.isfile(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass

    filename = f"user_{user_id}.{extension}"
    save_path = os.path.join(PROFILE_IMAGE_FOLDER, filename)

    try:
        image.save(save_path)
    except Exception as error:
        print(f"Profile image save failed: {error}")
        return jsonify({
            "success": False,
            "message": "Unable to save profile image."
        }), 500

    image_path = os.path.join(
        "uploads", "profile_images", filename
    ).replace("\\", "/")

    return jsonify({
        "success": True,
        "image_url": url_for("static", filename=image_path) + f"?v={int(datetime.now().timestamp())}"
    })


@app.route("/profile-image", methods=["DELETE"])
def remove_profile_image():

    if "user_id" not in session:
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    user_id = int(session["user_id"])
    prefix = f"user_{user_id}."
    removed = False

    for filename in os.listdir(PROFILE_IMAGE_FOLDER):
        if filename.startswith(prefix):
            file_path = os.path.join(PROFILE_IMAGE_FOLDER, filename)
            if os.path.isfile(file_path):
                try:
                    os.remove(file_path)
                    removed = True
                except OSError as error:
                    print(f"Profile image removal failed: {error}")

    return jsonify({
        "success": True,
        "removed": removed
    })


# ==========================================
# DASHBOARD
# ==========================================

@app.route("/dashboard")
def dashboard():

    if "user_id" not in session:
        return redirect(url_for("login"))

    session.setdefault("settings_csrf_token", secrets.token_urlsafe(32))
    connected_providers = get_linked_provider_ids(session["user_id"])

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    # Period values are allowlisted before they are interpolated into SQL.
    period_conditions = {
        "this_month": "created_at >= DATE_FORMAT(CURDATE(), '%Y-%m-01') AND created_at < DATE_FORMAT(CURDATE() + INTERVAL 1 MONTH, '%Y-%m-01')",
        "last_month": "created_at >= DATE_FORMAT(CURDATE() - INTERVAL 1 MONTH, '%Y-%m-01') AND created_at < DATE_FORMAT(CURDATE(), '%Y-%m-01')",
        "this_year": "created_at >= MAKEDATE(YEAR(CURDATE()), 1)",
        "all_time": "1=1",
    }
    impact_period = request.args.get("impact_period", "this_month")
    category_period = request.args.get("category_period", "this_month")
    if impact_period not in period_conditions:
        impact_period = "this_month"
    if category_period not in period_conditions:
        category_period = "this_month"

    try:

        cursor.execute(
            f"""
            SELECT
                COUNT(*) AS total_reports,

                SUM(
                    CASE
                        WHEN LOWER(status) = 'in progress'
                        THEN 1
                        ELSE 0
                    END
                ) AS issues_being_fixed,

                SUM(
                    CASE
                        WHEN LOWER(status) = 'resolved'
                        THEN 1
                        ELSE 0
                    END
                ) AS resolved_issues,

                SUM(
                    CASE
                        WHEN LOWER(status) = 'rejected'
                        THEN 1
                        ELSE 0
                    END
                ) AS rejected_issues

            FROM issues

            WHERE user_id = %s
              AND is_deleted = FALSE
              AND ({period_conditions[impact_period]})
            """,
            (session["user_id"],)
        )

        stats = cursor.fetchone()

        cursor.execute(
            """
            SELECT
                issue_id,
                category,
                description,
                image_path,
                location_name,
                status,
                created_at
            FROM issues
            WHERE user_id = %s
              AND is_deleted = FALSE
            ORDER BY created_at DESC
            LIMIT 4
            """,
            (session["user_id"],)
        )
        recent_reports = cursor.fetchall()

        cursor.execute(
            f"""
            SELECT category, COUNT(*) AS total
            FROM issues
            WHERE user_id = %s
              AND is_deleted = FALSE
              AND ({period_conditions[category_period]})
            GROUP BY category
            ORDER BY total DESC
            """,
            (session["user_id"],)
        )
        category_rows = cursor.fetchall()

    finally:

        cursor.close()
        connection.close()

    profile_image = get_profile_image_path(session["user_id"])
    facebook_redirect_uri, facebook_redirect_uri_error = get_facebook_oauth_redirect_uri()

    category_colors = {
        "pothole": "#1677ff",
        "garbage": "#09c795",
        "streetlight": "#ffb740",
        "traffic": "#bd3cff",
        "water leakage": "#ef476f",
    }
    category_total = sum((row["total"] or 0) for row in category_rows)
    category_stats = []
    gradient_stops = []
    current_percent = 0.0
    for row in category_rows:
        total = row["total"] or 0
        end_percent = current_percent + (total / category_total * 100 if category_total else 0)
        color = category_colors.get((row["category"] or "").strip().lower(), "#6685ff")
        category_stats.append({
            "category": row["category"] or "Other",
            "total": total,
            "percent": round(total / category_total * 100) if category_total else 0,
            "color": color,
        })
        gradient_stops.append(f"{color} {current_percent:.1f}% {end_percent:.1f}%")
        current_percent = end_percent
    category_gradient = "conic-gradient(" + ", ".join(gradient_stops) + ")" if gradient_stops else "conic-gradient(#193252 0 100%)"

    return render_template(
        "dashboard.html",
        stats=stats,
        profile_image=profile_image,
        recent_reports=recent_reports,
        category_stats=category_stats,
        category_total=category_total,
        category_gradient=category_gradient,
        impact_period=impact_period,
        category_period=category_period,
        connected_providers=connected_providers,
        facebook_configured=social_provider_configured("facebook"),
        facebook_redirect_uri=facebook_redirect_uri,
        facebook_redirect_uri_error=facebook_redirect_uri_error,
        settings_csrf_token=session["settings_csrf_token"],
    )


# ==========================================
# MY REPORTS
# ==========================================

@app.route("/my-reports")
def my_reports():

    if "user_id" not in session:
        return redirect(url_for("login"))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:

        # Get user's reports
        cursor.execute(
            """
            SELECT
                i.issue_id,
                i.category,
                i.description,
                i.image_path,
                i.location_name,
                i.latitude,
                i.longitude,
                i.status,
                i.priority,
                i.ai_confidence,
                i.created_at,
                f.feedback_id AS feedback_id,
                f.rating AS feedback_rating,
                f.comment AS feedback_comment,
                f.created_at AS feedback_created_at
            FROM issues AS i
            LEFT JOIN issue_feedback AS f
                ON f.issue_id = i.issue_id
               AND f.user_id = i.user_id
            WHERE i.user_id = %s
              AND i.is_deleted = FALSE
            ORDER BY i.created_at DESC
            """,
            (session["user_id"],)
        )

        reports = cursor.fetchall()

        # Get status history for the user's reports
        cursor.execute(
            """
            SELECT
                issue_id,
                status,
                changed_at
            FROM issue_status_history
            WHERE issue_id IN (
                SELECT issue_id
                FROM issues
                WHERE user_id = %s
            )
            ORDER BY changed_at ASC
            """,
            (session["user_id"],)
        )

        status_history_rows = cursor.fetchall()

    finally:

        cursor.close()
        connection.close()

    # Organize status history by issue_id
    status_history = {}

    for row in status_history_rows:

        issue_id = row["issue_id"]

        if issue_id not in status_history:
            status_history[issue_id] = []

        status_history[issue_id].append(row)

    return render_template(
        "my_reports.html",
        reports=reports,
        status_history=status_history
    )


# ==========================================
# CITIZEN FEEDBACK & RATING
# ==========================================

@app.route("/submit-feedback/<int:issue_id>", methods=["POST"])
def submit_feedback(issue_id):

    if "user_id" not in session:
        return redirect(url_for("login"))

    rating = request.form.get("rating", type=int)
    comment = request.form.get("comment", "").strip()

    if rating not in [1, 2, 3, 4, 5]:
        return "Please select a rating from 1 to 5.", 400

    if len(comment) > 500:
        return "Feedback comment must be 500 characters or less.", 400

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT issue_id, status
            FROM issues
            WHERE issue_id = %s
              AND user_id = %s
              AND is_deleted = FALSE
            """,
            (issue_id, session["user_id"])
        )

        issue = cursor.fetchone()

        if not issue:
            return "Report not found.", 404

        if (issue["status"] or "").strip().lower() != "resolved":
            return "Feedback can be submitted only after the issue is resolved.", 400

        cursor.execute(
            """
            SELECT feedback_id
            FROM issue_feedback
            WHERE issue_id = %s
              AND user_id = %s
            """,
            (issue_id, session["user_id"])
        )

        existing_feedback = cursor.fetchone()

        if existing_feedback:
            return redirect(url_for("my_reports"))

        cursor.execute(
            """
            INSERT INTO issue_feedback
            (issue_id, user_id, rating, comment)
            VALUES (%s, %s, %s, %s)
            """,
            (issue_id, session["user_id"], rating, comment or None)
        )

        connection.commit()

    except Exception as error:
        connection.rollback()
        return f"Feedback submission failed: {error}"

    finally:
        cursor.close()
        connection.close()

    return redirect(url_for("my_reports"))


# ==========================================
# ADMIN EXPORT REPORTS - CSV
# ==========================================

@app.route("/admin/export")
def export_admin_reports():

    # Admin login required
    if "admin_id" not in session:
        return redirect(url_for("login"))

    # Get the same filter values used by the Admin Dashboard.
    search = request.args.get("search", "").strip()
    category = request.args.get("category", "").strip()
    status = request.args.get("status", "").strip()
    priority = request.args.get("priority", "").strip()
    country = request.args.get("country", "").strip()
    state = request.args.get("state", "").strip()
    district = request.args.get("district", "").strip()

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        query = """
            SELECT
                issues.issue_id,
                users.name AS reporter_name,
                users.email AS reporter_email,
                issues.category,
                issues.description,
                issues.location_name,
                issues.country,
                issues.state,
                issues.district,
                issues.latitude,
                issues.longitude,
                issues.status,
                issues.priority,
                issues.ai_confidence,
                issues.created_at
            FROM issues
            INNER JOIN users
                ON issues.user_id = users.user_id
            WHERE issues.is_deleted = FALSE
        """

        parameters = []

        # SEARCH
        if search:
            query += """
                AND (
                    CAST(issues.issue_id AS CHAR) LIKE %s
                    OR issues.description LIKE %s
                    OR issues.location_name LIKE %s
                    OR users.name LIKE %s
                    OR users.email LIKE %s
                    OR issues.category LIKE %s
                    OR issues.country LIKE %s
                    OR issues.state LIKE %s
                    OR issues.district LIKE %s
                )
            """

            search_value = f"%{search}%"
            parameters.extend([search_value] * 9)

        # LOCATION FILTERS
        if country:
            query += " AND TRIM(issues.country) = %s"
            parameters.append(country)

        if state:
            query += " AND TRIM(issues.state) = %s"
            parameters.append(state)

        if district:
            query += " AND TRIM(issues.district) = %s"
            parameters.append(district)

        # CATEGORY
        if category:
            query += " AND issues.category = %s"
            parameters.append(category)

        # STATUS
        if status:
            query += " AND issues.status = %s"
            parameters.append(status)

        # PRIORITY
        if priority:
            query += " AND issues.priority = %s"
            parameters.append(priority)

        query += " ORDER BY issues.created_at DESC"

        cursor.execute(query, tuple(parameters))
        reports = cursor.fetchall()

    finally:
        cursor.close()
        connection.close()

    # Build CSV in memory.
    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow([
        "Issue ID",
        "Citizen Name",
        "Citizen Email",
        "Category",
        "Description",
        "Location",
        "Country",
        "State",
        "District",
        "Latitude",
        "Longitude",
        "Status",
        "Priority",
        "AI Confidence (%)",
        "Created At"
    ])

    for report in reports:
        writer.writerow([
            report.get("issue_id"),
            report.get("reporter_name"),
            report.get("reporter_email"),
            report.get("category"),
            report.get("description"),
            report.get("location_name"),
            report.get("country"),
            report.get("state"),
            report.get("district"),
            report.get("latitude"),
            report.get("longitude"),
            report.get("status"),
            report.get("priority"),
            report.get("ai_confidence"),
            report.get("created_at")
        ])

    # UTF-8 BOM helps Excel display the CSV correctly.
    csv_content = "\ufeff" + output.getvalue()

    filename = f"fixnear_reports_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    return Response(
        csv_content,
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )


# ==========================================
# ADMIN EXPORT REPORTS - PDF
# ==========================================

@app.route("/admin/export-pdf")
def export_admin_reports_pdf():

    # Admin login required
    if "admin_id" not in session:
        return redirect(url_for("login"))

    # Use the same search and filters as the Admin Dashboard / CSV export.
    search = request.args.get("search", "").strip()
    category = request.args.get("category", "").strip()
    status = request.args.get("status", "").strip()
    priority = request.args.get("priority", "").strip()
    country = request.args.get("country", "").strip()
    state = request.args.get("state", "").strip()
    district = request.args.get("district", "").strip()

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        query = """
            SELECT
                issues.issue_id,
                users.name AS reporter_name,
                users.email AS reporter_email,
                issues.category,
                issues.description,
                issues.location_name,
                issues.country,
                issues.state,
                issues.district,
                issues.latitude,
                issues.longitude,
                issues.status,
                issues.priority,
                issues.ai_confidence,
                issues.created_at
            FROM issues
            INNER JOIN users
                ON issues.user_id = users.user_id
            WHERE issues.is_deleted = FALSE
        """

        parameters = []

        if search:
            query += """
                AND (
                    CAST(issues.issue_id AS CHAR) LIKE %s
                    OR issues.description LIKE %s
                    OR issues.location_name LIKE %s
                    OR users.name LIKE %s
                    OR users.email LIKE %s
                    OR issues.category LIKE %s
                    OR issues.country LIKE %s
                    OR issues.state LIKE %s
                    OR issues.district LIKE %s
                )
            """
            search_value = f"%{search}%"
            parameters.extend([search_value] * 9)

        if country:
            query += " AND TRIM(issues.country) = %s"
            parameters.append(country)

        if state:
            query += " AND TRIM(issues.state) = %s"
            parameters.append(state)

        if district:
            query += " AND TRIM(issues.district) = %s"
            parameters.append(district)

        if category:
            query += " AND issues.category = %s"
            parameters.append(category)

        if status:
            query += " AND issues.status = %s"
            parameters.append(status)

        if priority:
            query += " AND issues.priority = %s"
            parameters.append(priority)

        query += " ORDER BY issues.created_at DESC"

        cursor.execute(query, tuple(parameters))
        reports = cursor.fetchall()

    finally:
        cursor.close()
        connection.close()

    # Build a professional landscape A4 PDF in memory.
    pdf_buffer = io.BytesIO()
    document = SimpleDocTemplate(
        pdf_buffer,
        pagesize=landscape(A4),
        rightMargin=10 * mm,
        leftMargin=10 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "FixNearTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=22,
        leading=26,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#2563eb"),
        spaceAfter=4
    )
    subtitle_style = ParagraphStyle(
        "FixNearSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#64748b"),
        spaceAfter=12
    )
    small_style = ParagraphStyle(
        "FixNearSmall",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7,
        leading=9,
        textColor=colors.HexColor("#334155")
    )
    cell_style = ParagraphStyle(
        "FixNearCell",
        parent=small_style,
        fontSize=6.8,
        leading=8.2
    )
    header_style = ParagraphStyle(
        "FixNearHeader",
        parent=small_style,
        fontName="Helvetica-Bold",
        fontSize=7,
        leading=8,
        textColor=colors.white,
        alignment=TA_CENTER
    )

    def safe_text(value):
        if value is None or value == "":
            return "-"
        return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def cell(value):
        return Paragraph(safe_text(value), cell_style)

    generated_at = datetime.now().strftime("%d %b %Y, %I:%M:%S %p")
    active_filters = []
    if search:
        active_filters.append(f"Search: {search}")
    if country:
        active_filters.append(f"Country: {country}")
    if state:
        active_filters.append(f"State: {state}")
    if district:
        active_filters.append(f"District: {district}")
    if category:
        active_filters.append(f"Category: {category}")
    if status:
        active_filters.append(f"Status: {status}")
    if priority:
        active_filters.append(f"Priority: {priority}")

    filter_text = "All active reports" if not active_filters else " | ".join(active_filters)

    story = [
        Paragraph("FixNear", title_style),
        Paragraph("Admin Civic Issue Report", subtitle_style),
        Paragraph(f"Generated: {safe_text(generated_at)}", small_style),
        Spacer(1, 4 * mm),
        Paragraph(f"<b>Reports included:</b> {len(reports)}", small_style),
        Spacer(1, 2 * mm),
        Paragraph(f"<b>Applied filters:</b> {safe_text(filter_text)}", small_style),
        Spacer(1, 5 * mm)
    ]

    headers = [
        "Issue ID", "Citizen", "Category", "Description", "Location",
        "District", "State", "Priority", "Status", "AI Confidence", "Created"
    ]
    table_data = [[Paragraph(h, header_style) for h in headers]]

    for report in reports:
        created = report.get("created_at")
        if created:
            try:
                created = created.strftime("%d-%m-%Y %H:%M")
            except AttributeError:
                created = str(created)

        confidence = report.get("ai_confidence")
        if confidence is not None:
            try:
                confidence = f"{float(confidence):.2f}%"
            except (TypeError, ValueError):
                confidence = str(confidence)

        table_data.append([
            cell(report.get("issue_id")),
            cell(report.get("reporter_name")),
            cell(report.get("category")),
            cell(report.get("description")),
            cell(report.get("location_name")),
            cell(report.get("district")),
            cell(report.get("state")),
            cell(report.get("priority")),
            cell(report.get("status")),
            cell(confidence),
            cell(created)
        ])

    col_widths = [
        13 * mm, 25 * mm, 22 * mm, 55 * mm, 40 * mm,
        25 * mm, 25 * mm, 19 * mm, 22 * mm, 22 * mm, 28 * mm
    ]

    report_table = Table(
        table_data,
        colWidths=col_widths,
        repeatRows=1,
        hAlign="LEFT"
    )

    report_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2563eb")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [
            colors.white,
            colors.HexColor("#f8fafc")
        ]),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    story.append(report_table)

    if not reports:
        story.append(Spacer(1, 8 * mm))
        story.append(Paragraph("No reports matched the selected search and filters.", small_style))

    document.build(pdf_story := story)

    pdf_buffer.seek(0)
    filename = f"fixnear_admin_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"

    return Response(
        pdf_buffer.getvalue(),
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )



# ==========================================
# STEP 38 - ADMIN USER MANAGEMENT
# ==========================================

@app.route("/admin/users")
def admin_users():

    # Admin login required
    if "admin_id" not in session:
        return redirect(url_for("login"))

    search = request.args.get("search", "").strip()
    role = request.args.get("role", "").strip().lower()
    account_status = request.args.get("status", "").strip().lower()

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        query = """
            SELECT
                u.user_id,
                u.name,
                u.email,
                u.role,
                u.is_active,
                u.created_at,
                COUNT(i.issue_id) AS report_count
            FROM users AS u
            LEFT JOIN issues AS i
                ON i.user_id = u.user_id
               AND i.is_deleted = FALSE
            WHERE 1 = 1
        """
        parameters = []

        if search:
            query += """
                AND (
                    CAST(u.user_id AS CHAR) LIKE %s
                    OR u.name LIKE %s
                    OR u.email LIKE %s
                )
            """
            value = f"%{search}%"
            parameters.extend([value, value, value])

        if role == "admin":
            query += " AND LOWER(u.role) = 'admin'"
        elif role == "citizen":
            # FixNear stores normal citizen accounts as "user" in the database.
            # Accept "citizen" too for compatibility with older records.
            query += " AND LOWER(u.role) IN ('user', 'citizen')"

        if account_status == "active":
            query += " AND u.is_active = TRUE"
        elif account_status == "inactive":
            query += " AND u.is_active = FALSE"

        query += """
            GROUP BY
                u.user_id,
                u.name,
                u.email,
                u.role,
                u.is_active,
                u.created_at
            ORDER BY u.created_at DESC
        """

        cursor.execute(query, tuple(parameters))
        users = cursor.fetchall()

        cursor.execute("""
            SELECT
                COUNT(*) AS total_users,
                COALESCE(SUM(CASE WHEN is_active = TRUE THEN 1 ELSE 0 END), 0) AS active_users,
                COALESCE(SUM(CASE WHEN is_active = FALSE THEN 1 ELSE 0 END), 0) AS inactive_users,
                COALESCE(SUM(CASE WHEN LOWER(role) IN ('user', 'citizen') THEN 1 ELSE 0 END), 0) AS citizen_users,
                COALESCE(SUM(CASE WHEN LOWER(role) = 'admin' THEN 1 ELSE 0 END), 0) AS admin_users
            FROM users
        """)
        stats = cursor.fetchone()

    finally:
        cursor.close()
        connection.close()

    return render_template(
        "admin_users.html",
        users=users,
        stats=stats,
        search=search,
        selected_role=role,
        selected_status=account_status
    )

# ==========================================
# ADMIN USER STATUS
# ==========================================
# Admin can VIEW account status from User Management,
# but cannot activate/deactivate citizen accounts.
#
# Citizens will control their own account status.
# ==========================================



# ==========================================
# ADMIN DASHBOARD
# ==========================================

@app.route("/admin")
def admin_dashboard():

    # Admin login required
    if "admin_id" not in session:
        return redirect(url_for("login"))

    # Get filter values from URL
    search = request.args.get("search", "").strip()
    category = request.args.get("category", "").strip()
    status = request.args.get("status", "").strip()
    priority = request.args.get("priority", "").strip()

    # Country / State / District location filters
    country = request.args.get("country", "").strip()
    state = request.args.get("state", "").strip()
    district = request.args.get("district", "").strip()

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:

        # ==========================================
        # GET ALL CATEGORIES FOR FILTER
        # ==========================================

        cursor.execute(
            """
            SELECT DISTINCT category
            FROM issues
            WHERE category IS NOT NULL
              AND is_deleted = FALSE
            ORDER BY category
            """
        )

        categories = cursor.fetchall()


        # ==========================================
        # BUILD REPORT QUERY
        # ==========================================

        query = """
            SELECT
                issues.issue_id,
                issues.category,
                issues.description,
                issues.image_path,
                issues.country,
                issues.state,
                issues.district,
                issues.location_name,
                issues.latitude,
                issues.longitude,
                issues.status,
                issues.priority,
                issues.ai_confidence,
                issues.created_at,

                users.name AS reporter_name,
                users.email AS reporter_email,

                issue_feedback.feedback_id AS feedback_id,
                issue_feedback.rating AS feedback_rating,
                issue_feedback.comment AS feedback_comment,
                issue_feedback.created_at AS feedback_created_at

            FROM issues

            INNER JOIN users
                ON issues.user_id = users.user_id

            LEFT JOIN issue_feedback
                ON issue_feedback.issue_id = issues.issue_id
               AND issue_feedback.user_id = issues.user_id

            WHERE issues.is_deleted = FALSE
        """

        parameters = []


        # ==========================================
        # SEARCH
        # ==========================================

        if search:

            query += """
                AND (
                    CAST(issues.issue_id AS CHAR) LIKE %s
                    OR issues.description LIKE %s
                    OR issues.location_name LIKE %s
                    OR users.name LIKE %s
                    OR users.email LIKE %s
                    OR issues.category LIKE %s
                    OR issues.country LIKE %s
                    OR issues.state LIKE %s
                    OR issues.district LIKE %s
                )
            """

            search_value = f"%{search}%"

            parameters.extend([
                search_value,
                search_value,
                search_value,
                search_value,
                search_value,
                search_value,
                search_value,
                search_value,
                search_value
            ])


        # ==========================================
        # LOCATION FILTERS
        # ==========================================

        # Each level is independent:
        # India                  -> all India reports
        # India + Karnataka      -> all Karnataka reports
        # India + Karnataka + Koppal -> only Koppal reports

        if country:
            query += """
                AND TRIM(issues.country) = %s
            """
            parameters.append(country)

        if state:
            query += """
                AND TRIM(issues.state) = %s
            """
            parameters.append(state)

        if district:
            query += """
                AND TRIM(issues.district) = %s
            """
            parameters.append(district)


        # ==========================================
        # CATEGORY FILTER
        # ==========================================

        if category:

            query += """
                AND issues.category = %s
            """

            parameters.append(category)


        # ==========================================
        # STATUS FILTER
        # ==========================================

        if status:

            query += """
                AND issues.status = %s
            """

            parameters.append(status)


        # ==========================================
        # PRIORITY FILTER
        # ==========================================

        if priority:

            query += """
                AND issues.priority = %s
            """

            parameters.append(priority)


        # ==========================================
        # ORDER
        # ==========================================

        query += """
            ORDER BY issues.created_at DESC
        """


        # ==========================================
        # GET REPORTS
        # ==========================================

        cursor.execute(
            query,
            tuple(parameters)
        )

        reports = cursor.fetchall()


        # ==========================================
        # FILTERED STATISTICS
        # ==========================================

        # Reuse the exact WHERE/JOIN conditions from the report query
        # so the dashboard statistics match the filtered report list.
        stats_query = """
            SELECT
                COUNT(*) AS total_issues,

                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(issues.status) = 'submitted'
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS submitted_issues,

                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(issues.status) = 'in progress'
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS in_progress_issues,

                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(issues.status) = 'resolved'
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS resolved_issues,

                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(issues.priority) = 'high'
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS high_priority_issues,

                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(issues.priority) = 'medium'
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS medium_priority_issues,

                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(issues.priority) = 'low'
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS low_priority_issues,

                COALESCE(
                    SUM(
                        CASE
                            WHEN issue_feedback.feedback_id IS NOT NULL
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS feedback_count,

                COALESCE(AVG(issue_feedback.rating), 0) AS average_feedback_rating,

                COALESCE(
                    SUM(
                        CASE
                            WHEN issue_feedback.rating = 5
                            THEN 1
                            ELSE 0
                        END
                    ), 0
                ) AS five_star_feedback

            FROM issues

            INNER JOIN users
                ON issues.user_id = users.user_id

            LEFT JOIN issue_feedback
                ON issue_feedback.issue_id = issues.issue_id
               AND issue_feedback.user_id = issues.user_id

            WHERE issues.is_deleted = FALSE
        """

        stats_parameters = []

        if search:
            stats_query += """
                AND (
                    CAST(issues.issue_id AS CHAR) LIKE %s
                    OR issues.description LIKE %s
                    OR issues.location_name LIKE %s
                    OR users.name LIKE %s
                    OR users.email LIKE %s
                    OR issues.category LIKE %s
                    OR issues.country LIKE %s
                    OR issues.state LIKE %s
                    OR issues.district LIKE %s
                )
            """

            stats_search_value = f"%{search}%"

            stats_parameters.extend([
                stats_search_value,
                stats_search_value,
                stats_search_value,
                stats_search_value,
                stats_search_value,
                stats_search_value,
                stats_search_value,
                stats_search_value,
                stats_search_value
            ])

        if country:
            stats_query += """
                AND TRIM(issues.country) = %s
            """
            stats_parameters.append(country)

        if state:
            stats_query += """
                AND TRIM(issues.state) = %s
            """
            stats_parameters.append(state)

        if district:
            stats_query += """
                AND TRIM(issues.district) = %s
            """
            stats_parameters.append(district)

        if category:
            stats_query += """
                AND issues.category = %s
            """
            stats_parameters.append(category)

        if status:
            stats_query += """
                AND issues.status = %s
            """
            stats_parameters.append(status)

        if priority:
            stats_query += """
                AND issues.priority = %s
            """
            stats_parameters.append(priority)

        cursor.execute(
            stats_query,
            tuple(stats_parameters)
        )

        stats = cursor.fetchone()


    finally:

        cursor.close()
        connection.close()


    return render_template(
        "admin.html",
        reports=reports,
        stats=stats,
        categories=categories,

        search=search,
        selected_category=category,
        selected_status=status,
        selected_priority=priority,
        selected_country=country,
        selected_state=state,
        selected_district=district
    )


# ==========================================
# STEP 34 - ADMIN ISSUE DETAILS ENHANCEMENT
# ==========================================
# Admin issue details now includes country/state/district data for the
# enhanced details page. Existing status history and admin controls remain.
# ==========================================

@app.route("/admin/issue/<int:issue_id>")
def admin_issue_details(issue_id):

    # Admin login required
    if "admin_id" not in session:
        return redirect(url_for("login"))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:

        cursor.execute(
            """
            SELECT
                issues.issue_id,
                issues.category,
                issues.description,
                issues.image_path,
                issues.location_name,
                issues.country,
                issues.state,
                issues.district,
                issues.latitude,
                issues.longitude,
                issues.status,
                issues.priority,
                issues.ai_confidence,
                issues.created_at,

                users.name AS reporter_name,
                users.email AS reporter_email

            FROM issues

            INNER JOIN users
                ON issues.user_id = users.user_id

            WHERE issues.issue_id = %s
              AND issues.is_deleted = FALSE
            """,
            (issue_id,)
        )

        report = cursor.fetchone()

        # Get status history for this issue
        cursor.execute(
            """
            SELECT
                status,
                changed_at
            FROM issue_status_history
            WHERE issue_id = %s
            ORDER BY changed_at ASC
            """,
            (issue_id,)
        )

        status_history = cursor.fetchall()

    finally:
        cursor.close()
        connection.close()

    if not report:
        return "Issue not found.", 404

    return render_template(
        "admin_issue_details.html",
        issue=report,
        status_history=status_history
    )

# ==========================================
# ADMIN UPDATE ISSUE STATUS
# ==========================================

@app.route("/admin/update-status/<int:issue_id>", methods=["POST"])
def update_issue_status(issue_id):

    if "admin_id" not in session:
        return redirect(url_for("login"))

    new_status = request.form.get("status")

    allowed_statuses = [
        "Submitted",
        "In Progress",
        "Resolved"
    ]

    if new_status not in allowed_statuses:
        return "Invalid status.", 400

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:

        # Get current status first
        cursor.execute(
            """
            SELECT status
            FROM issues
            WHERE issue_id = %s
              AND is_deleted = FALSE
            """,
            (issue_id,)
        )

        current_issue = cursor.fetchone()

        if not current_issue:
            return "Issue not found.", 404

        current_status = current_issue["status"]

        # Update only when the status actually changes
        if current_status != new_status:

            cursor.execute(
                """
                UPDATE issues
                SET status = %s
                WHERE issue_id = %s
                  AND is_deleted = FALSE
                """,
                (
                    new_status,
                    issue_id
                )
            )

            # Save the status change in history
            cursor.execute(
                """
                INSERT INTO issue_status_history
                (issue_id, status)
                VALUES (%s, %s)
                """,
                (
                    issue_id,
                    new_status
                )
            )

            # Create a notification for the citizen who owns this report.
            cursor.execute(
                """
                SELECT user_id
                FROM issues
                WHERE issue_id = %s
                  AND is_deleted = FALSE
                """,
                (issue_id,)
            )

            issue_owner = cursor.fetchone()

            if issue_owner:
                if new_status == "In Progress":
                    notification_message = (
                        f"Issue #{issue_id} is now In Progress."
                    )
                elif new_status == "Resolved":
                    notification_message = (
                        f"Issue #{issue_id} has been Resolved."
                    )
                else:
                    notification_message = (
                        f"Issue #{issue_id} status changed to {new_status}."
                    )

                cursor.execute(
                    """
                    INSERT INTO notifications
                    (user_id, issue_id, message)
                    VALUES (%s, %s, %s)
                    """,
                    (
                        issue_owner["user_id"],
                        issue_id,
                        notification_message
                    )
                )

        connection.commit()

    except Exception as error:

        connection.rollback()

        return f"Status update failed: {error}"

    finally:

        cursor.close()
        connection.close()

    return redirect(url_for("admin_dashboard"))


# ==========================================
# ADMIN UPDATE ISSUE PRIORITY
# ==========================================

@app.route("/admin/update-priority/<int:issue_id>", methods=["POST"])
def update_issue_priority(issue_id):

    if "admin_id" not in session:
        return redirect(url_for("login"))

    new_priority = request.form.get("priority")

    allowed_priorities = [
        "Low",
        "Medium",
        "High"
    ]

    if new_priority not in allowed_priorities:
        return "Invalid priority.", 400

    connection = get_db_connection()
    cursor = connection.cursor()

    try:

        cursor.execute(
            """
            UPDATE issues
            SET priority = %s
            WHERE issue_id = %s
              AND is_deleted = FALSE
            """,
            (
                new_priority,
                issue_id
            )
        )

        connection.commit()

    except Exception as error:

        connection.rollback()

        return f"Priority update failed: {error}"

    finally:

        cursor.close()
        connection.close()

    return redirect(url_for("admin_dashboard"))


# ==========================================
# AI PREVIEW
# ==========================================

@app.route("/ai-preview", methods=["POST"])
def ai_preview():

    if "user_id" not in session:
        return jsonify({
            "success": False,
            "message": "Please login first."
        }), 401

    image = request.files.get("image")

    if not image or not image.filename:
        return jsonify({
            "success": False,
            "message": "No image selected."
        }), 400

    preview_path = None

    try:

        # Validate uploaded image
        valid_image, image_error = validate_image_file(image)

        if not valid_image:
            return jsonify({
                "success": False,
                "message": image_error
            }), 400

        # Secure original filename
        original_filename = secure_filename(
            image.filename
        )

        # Unique temporary filename
        filename = (
            "ai_preview_"
            + secrets.token_hex(8)
            + "_"
            + original_filename
        )

        preview_path = os.path.join(
            app.config["UPLOAD_FOLDER"],
            filename
        )

        # Save temporary image
        image.save(preview_path)

        # Run AI prediction
        category, confidence = predict_image(
            preview_path
        )

        if category not in ALLOWED_ISSUE_CATEGORIES:
            raise ValueError(
                f"AI returned unsupported category: {category}"
            )

        if confidence < MIN_CIVIC_IMAGE_CONFIDENCE:
            return jsonify({
                "success": False,
                "valid": False,
                "category": category,
                "confidence": round(confidence, 2),
                "message": (
                    "This photo does not clearly show a supported civic issue. "
                    "Please upload a clear image of a pothole, garbage, streetlight, traffic issue, or water leakage."
                )
            }), 422

        return jsonify({
            "success": True,
            "category": category,
            "confidence": round(confidence, 2)
        })

    except Exception as error:

        print(f"AI Preview Error: {error}")

        return jsonify({
            "success": False,
            "message": "AI could not analyze this image."
        }), 500

    finally:

        # Delete temporary preview image
        if preview_path and os.path.exists(preview_path):

            try:
                os.remove(preview_path)

            except:
                pass


# ==========================================
# DELETE MY REPORT
# ==========================================

@app.route("/delete-report/<int:issue_id>", methods=["POST"])
def delete_report(issue_id):

    if "user_id" not in session:
        return redirect(url_for("login"))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        # Only the owner of the report can delete it.
        cursor.execute(
            """
            SELECT issue_id
            FROM issues
            WHERE issue_id = %s
              AND user_id = %s
              AND is_deleted = FALSE
            """,
            (
                issue_id,
                session["user_id"]
            )
        )

        report = cursor.fetchone()

        if not report:
            return "Report not found or you do not have permission to delete it.", 404

        # Soft delete: keep the record and status history,
        # but hide the report from the application.
        cursor.execute(
            """
            UPDATE issues
            SET is_deleted = TRUE
            WHERE issue_id = %s
              AND user_id = %s
            """,
            (
                issue_id,
                session["user_id"]
            )
        )

        connection.commit()

    except Exception as error:

        connection.rollback()

        return f"Report deletion failed: {error}"

    finally:

        cursor.close()
        connection.close()

    return redirect(url_for("my_reports"))


# ==========================================
# REPORT ISSUE
# ==========================================

@app.route("/report", methods=["GET", "POST"])
def report_issue():

    if "user_id" not in session:
        return redirect(url_for("login"))

    if request.method == "POST":

        category = request.form.get("category", "").strip()
        description = request.form.get("description", "").strip()
        location_name = request.form.get("location_name", "").strip()

        # Country / State / District
        country = request.form.get("country", "").strip()
        state = request.form.get("state", "").strip()
        district = request.form.get("district", "").strip()

        # Location coordinates
        latitude = request.form.get("latitude") or None
        longitude = request.form.get("longitude") or None

        # Uploaded image
        image = request.files.get("image")

        image_path = None
        ai_confidence = None
        full_image_path = None

        # ==========================================
        # BASIC INPUT VALIDATION
        # ==========================================

        if not category:
            return render_template(
                "report.html",
                error="Please select an issue category."
            )

        if category not in ALLOWED_ISSUE_CATEGORIES:
            return render_template(
                "report.html",
                error="Invalid issue category."
            )

        if not description:
            return render_template(
                "report.html",
                error="Please describe the issue before submitting."
            )

        if len(description) > 2000:
            return render_template(
                "report.html",
                error="Description must be 2000 characters or less."
            )

        # ==========================================
        # SECURE IMAGE UPLOAD
        # IMAGE IS REQUIRED
        # ==========================================

        if not image or not image.filename:
            return render_template(
                "report.html",
                error="Please upload an image of the issue before submitting."
            )

        valid_image, image_error = validate_image_file(image)

        if not valid_image:
            return render_template(
                "report.html",
                error=image_error
            )

        original_filename = secure_filename(image.filename)

        if not original_filename:
            return render_template(
                "report.html",
                error="Invalid image filename."
            )

        filename = secrets.token_hex(8) + "_" + original_filename

        full_image_path = os.path.join(
            app.config["UPLOAD_FOLDER"],
            filename
        )

        try:
            image.save(full_image_path)
        except Exception as error:
            print(f"Image save failed: {error}")
            return render_template(
                "report.html",
                error="Could not save the uploaded image. Please try again."
            )

        image_path = f"uploads/{filename}"

        # ==========================================
        # FIXNEAR AI - IMAGE CLASSIFICATION
        # ==========================================

        try:

            ai_category, ai_confidence = predict_image(
                full_image_path
            )

            if ai_category not in ALLOWED_ISSUE_CATEGORIES:
                raise ValueError(
                    f"AI returned unsupported category: {ai_category}"
                )

            if ai_confidence < MIN_CIVIC_IMAGE_CONFIDENCE:
                if full_image_path and os.path.exists(full_image_path):
                    os.remove(full_image_path)
                return render_template(
                    "report.html",
                    error=(
                        "This photo is not clear enough to confirm a civic issue. "
                        "Please upload a clear pothole, garbage, streetlight, traffic, or water leakage photo."
                    )
                )

            print("========================================")
            print("FixNear AI Prediction")
            print("========================================")
            print(f"Predicted Category: {ai_category}")
            print(f"Confidence: {ai_confidence:.2f}%")
            print("========================================")

            # AI prediction is the final report category.
            category = ai_category

        except Exception as error:

            print("========================================")
            print("FixNear AI Prediction Failed")
            print("========================================")
            print(f"Error: {error}")
            print("========================================")

            # Do not silently save using the user's selected category.
            if full_image_path and os.path.exists(full_image_path):
                try:
                    os.remove(full_image_path)
                except Exception:
                    pass

            return render_template(
                "report.html",
                error=(
                    "AI could not classify this image. "
                    "Please upload a clear image of the issue and try again."
                )
            )

        # ==========================================
        # AI PRIORITY PREDICTION
        # ==========================================

        try:

            priority = predict_priority(
                category,
                description
            )

            print("========================================")
            print("FixNear AI Priority Prediction")
            print("========================================")
            print(f"Category: {category}")
            print(f"Predicted Priority: {priority}")
            print("========================================")

        except Exception as error:

            print(f"Priority prediction failed: {error}")
            priority = "Medium"

        # ==========================================
        # SAVE REPORT TO DATABASE
        # ==========================================

        connection = get_db_connection()
        cursor = connection.cursor()

        try:

            cursor.execute(
                """
                INSERT INTO issues
                (
                    user_id, category, description, image_path,
                    country, state, district, location_name,
                    latitude, longitude, priority, ai_confidence
                )
                VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    session["user_id"],
                    category,
                    description,
                    image_path,
                    country,
                    state,
                    district,
                    location_name,
                    latitude,
                    longitude,
                    priority,
                    ai_confidence
                )
            )

            new_issue_id = cursor.lastrowid

            cursor.execute(
                """
                INSERT INTO issue_status_history (issue_id, status)
                VALUES (%s, %s)
                """,
                (new_issue_id, "Submitted")
            )

            connection.commit()

        except Exception as error:

            connection.rollback()

            if full_image_path and os.path.exists(full_image_path):
                try:
                    os.remove(full_image_path)
                except Exception:
                    pass

            return f"Report submission failed: {error}"

        finally:

            cursor.close()
            connection.close()

        return redirect(
            url_for("report_success", issue_id=new_issue_id)
        )

    return render_template("report.html")


# ==========================================
# REPORT SUBMISSION SUCCESS
# ==========================================

@app.route("/report-success")
def report_success():

    if "user_id" not in session:
        return redirect(url_for("login"))

    issue_id = request.args.get("issue_id", type=int)

    if not issue_id:
        return redirect(url_for("my_reports"))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:

        cursor.execute(
            """
            SELECT
                issue_id,
                category,
                description,
                image_path,
                location_name,
                latitude,
                longitude,
                status,
                priority,
                ai_confidence,
                created_at

            FROM issues

            WHERE issue_id = %s
              AND user_id = %s
              AND is_deleted = FALSE
            """,
            (
                issue_id,
                session["user_id"]
            )
        )

        report = cursor.fetchone()

    finally:

        cursor.close()
        connection.close()

    if not report:
        return redirect(url_for("my_reports"))

    return render_template(
        "report_success.html",
        report=report
    )


# ==========================================
# CITIZEN REPORT DETAILS
# ==========================================

@app.route("/report-details/<int:issue_id>")
def report_details(issue_id):

    if "user_id" not in session:
        return redirect(url_for("login"))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:

        cursor.execute(
            """
            SELECT
                issue_id,
                category,
                description,
                image_path,
                location_name,
                latitude,
                longitude,
                status,
                priority,
                ai_confidence,
                created_at
            FROM issues
            WHERE issue_id = %s
              AND user_id = %s
              AND is_deleted = FALSE
            """,
            (
                issue_id,
                session["user_id"]
            )
        )

        issue = cursor.fetchone()

    finally:

        cursor.close()
        connection.close()

    if not issue:
        return "Report not found.", 404

    return render_template(
        "issue_details.html",
        issue=issue
    )


# ==========================================
# LOGOUT
# ==========================================

@app.route("/logout")
def logout():

    # Citizen logout only. Keep any active admin session.
    session.pop("user_id", None)
    session.pop("user_name", None)
    session.pop("user_role", None)
    session.pop("user_theme", None)

    return redirect(url_for("login"))


@app.route("/admin-logout")
def admin_logout():

    # Admin logout only. Keep any active citizen session.
    session.pop("admin_id", None)
    session.pop("admin_name", None)

    return redirect(url_for("login"))

# ==========================================
# GLOBAL ERROR HANDLING
# ==========================================

@app.errorhandler(404)
def page_not_found(error):

    return render_template(
        "error.html",
        error_code=404,
        error_title="Page Not Found",
        error_message="The page you are looking for does not exist or may have been moved."
    ), 404


@app.errorhandler(413)
def request_too_large(error):

    return render_template(
        "error.html",
        error_code=413,
        error_title="File Too Large",
        error_message="The uploaded image is too large. Please upload an image smaller than 5 MB."
    ), 413


@app.errorhandler(500)
def internal_server_error(error):

    return render_template(
        "error.html",
        error_code=500,
        error_title="Something Went Wrong",
        error_message="Something went wrong on our side. Please try again in a moment."
    ), 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5001)), debug=False)
