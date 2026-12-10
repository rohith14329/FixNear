# Test Google login from a phone

Google rejects a web OAuth callback that uses the computer's private LAN IP
(for example, `http://10.x.x.x:5001/...`). Keep Flask running on port 5001,
but access it from both the phone and the OAuth callback through one HTTPS
tunnel hostname.

## Setup

1. Install and authenticate the `ngrok` command using the instructions on the
   ngrok website. Keep the existing Flask server running.
2. Open a second PowerShell terminal in the FixNear folder and run:

   ```powershell
   ngrok http 5001
   ```

3. Copy the HTTPS forwarding address ngrok displays, such as
   `https://example.ngrok-free.app` (use your actual address).
4. Add this line to the project `.env`, replacing the example hostname:

   ```dotenv
   GOOGLE_REDIRECT_URI=https://example.ngrok-free.app/auth/google/callback
   ```

5. In Google Cloud Console, open the same **Web application OAuth client** used
   by FixNear. Under **Authorized redirect URIs**, add the exact value from
   `GOOGLE_REDIRECT_URI`. Save the client.
6. Restart Flask. Open the HTTPS forwarding address (without the callback
   path) on the phone for the best experience. If you open FixNear through its
   LAN IP instead, clicking **Continue with Google** now forwards to the
   configured HTTPS tunnel before OAuth starts. The OAuth start and callback
   use the same hostname so the browser sends the same FixNear session cookie.

The free ngrok hostname may change when the tunnel restarts. If it does, update
both `.env` and the Google Cloud OAuth client's Authorized redirect URIs, then
restart Flask and use the new address.

Local computer login using `localhost` or `127.0.0.1` continues to use its
current callback when `GOOGLE_REDIRECT_URI` is blank.
