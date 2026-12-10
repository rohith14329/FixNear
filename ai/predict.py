import os
import json
import subprocess
import sys
import numpy as np
from PIL import Image
from skimage.feature import hog
import joblib


# ==========================================
# FixNear AI - Prediction
# ==========================================

BASE_DIR = os.path.dirname(
    os.path.abspath(__file__)
)

MODEL_PATH = os.path.join(
    BASE_DIR,
    "model.pkl"
)
MOBILENET_HEAD_PATH = os.path.join(BASE_DIR, "mobilenet_head.pkl")
MOBILENET_WORKER_PATH = os.path.join(BASE_DIR, "mobilenet_worker.py")


def get_mobilenet_python():
    """Resolve the TensorFlow interpreter, which may differ from Flask's."""
    configured = os.getenv("FIXNEAR_AI_PYTHON")
    if configured:
        return configured

    project_dir = os.path.dirname(BASE_DIR)
    if os.name == "nt":
        candidate = os.path.join(project_dir, "ai_venv", "Scripts", "python.exe")
    else:
        candidate = os.path.join(project_dir, "ai_venv", "bin", "python")
    return candidate if os.path.isfile(candidate) else None


# ==========================================
# ACTIVE CATEGORIES
# ==========================================

ALLOWED_CATEGORIES = {
    "pothole",
    "garbage",
    "streetlight",
    "traffic",
    "water_leakage"
}


# ==========================================
# IMAGE / HOG SETTINGS
# ==========================================

IMAGE_SIZE = (128, 128)

ORIENTATIONS = 9
PIXELS_PER_CELL = (16, 16)
CELLS_PER_BLOCK = (2, 2)


# ==========================================
# Extract Features
# ==========================================

def extract_features(image):

    # SAME PIPELINE AS TRAINING
    image = image.convert("L")

    image = image.resize(
        IMAGE_SIZE
    )

    image_array = np.array(
        image,
        dtype=np.float32
    ) / 255.0

    features = hog(
        image_array,
        orientations=ORIENTATIONS,
        pixels_per_cell=PIXELS_PER_CELL,
        cells_per_block=CELLS_PER_BLOCK,
        block_norm="L2-Hys"
    )

    return np.asarray(
        features,
        dtype=np.float32
    )


# ==========================================
# Load Model
# ==========================================

if not os.path.exists(MODEL_PATH):

    raise FileNotFoundError(
        f"AI model not found: {MODEL_PATH}"
    )


model = joblib.load(
    MODEL_PATH
)


# ==========================================
# Validate Model
# ==========================================

if not hasattr(
    model,
    "classes_"
):

    raise ValueError(
        "Invalid AI model: "
        "classes_ not found."
    )


model_classes = set(
    model.classes_
)


unsupported_classes = (
    model_classes - ALLOWED_CATEGORIES
)


if unsupported_classes:

    raise ValueError(
        "Model contains unsupported "
        f"categories: {unsupported_classes}"
    )


if model_classes != ALLOWED_CATEGORIES:

    raise ValueError(
        "Model categories do not exactly "
        "match the active FixNear categories."
        f"\nModel: {sorted(model_classes)}"
        f"\nExpected: {sorted(ALLOWED_CATEGORIES)}"
    )


# ==========================================
# Prediction Function
# ==========================================

def predict_image(image_path):

    if not os.path.exists(image_path):

        raise FileNotFoundError(
            f"Image not found: {image_path}"
        )

    # The improved classifier uses a frozen MobileNet feature extractor. Keep
    # TensorFlow isolated in its own environment so the Flask environment does
    # not need to load TensorFlow just to start the web app.
    if os.path.isfile(MOBILENET_HEAD_PATH):
        ai_python = get_mobilenet_python()
        if not ai_python:
            raise RuntimeError(
                "The improved FixNear model is installed, but its TensorFlow "
                "environment was not found. Set FIXNEAR_AI_PYTHON to that "
                "environment's Python executable."
            )

        result = subprocess.run(
            [ai_python, MOBILENET_WORKER_PATH, os.path.abspath(image_path)],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stdout.strip() or result.stderr.strip()
            raise RuntimeError(f"FixNear MobileNet prediction failed: {detail}")

        try:
            prediction_result = json.loads(result.stdout)
            prediction = prediction_result["category"]
            confidence = float(prediction_result["confidence"])
        except (ValueError, KeyError, TypeError) as error:
            raise RuntimeError(
                "FixNear MobileNet returned an invalid prediction response."
            ) from error

        if prediction not in ALLOWED_CATEGORIES:
            raise ValueError(f"AI predicted unsupported category: {prediction}")
        return prediction, confidence


    # Open image
    image = Image.open(
        image_path
    ).convert("RGB")


    # Extract features
    features = extract_features(
        image
    )


    # Convert to 2D
    features = features.reshape(
        1,
        -1
    )


    # ======================================
    # Feature Validation
    # ======================================

    if hasattr(
        model,
        "n_features_in_"
    ):

        expected = (
            model.n_features_in_
        )

        actual = (
            features.shape[1]
        )

        if expected != actual:

            raise ValueError(
                "Feature mismatch: "
                f"model expects {expected} "
                f"features, but prediction "
                f"generated {actual} features."
            )


    # ======================================
    # Prediction
    # ======================================

    prediction = model.predict(
        features
    )[0]


    if prediction not in ALLOWED_CATEGORIES:

        raise ValueError(
            f"AI predicted unsupported "
            f"category: {prediction}"
        )


    # ======================================
    # Confidence
    # ======================================

    probabilities = model.predict_proba(
        features
    )[0]


    predicted_index = list(
        model.classes_
    ).index(prediction)


    confidence = (
        probabilities[predicted_index]
        * 100
    )


    return (
        prediction,
        confidence
    )


# ==========================================
# Command Line Test
# ==========================================

if __name__ == "__main__":

    import sys


    if len(sys.argv) < 2:

        print(
            "Usage:"
        )

        print(
            "python ai/predict.py "
            "path_to_image"
        )

        sys.exit(1)


    image_path = sys.argv[1]


    try:

        category, confidence = (
            predict_image(
                image_path
            )
        )


        print(
            "\n================================"
        )

        print(
            "FixNear AI Prediction"
        )

        print(
            "================================"
        )

        print(
            f"Category: {category}"
        )

        print(
            f"Confidence: {confidence:.2f}%"
        )

        print(
            "================================"
        )


    except Exception as error:

        print(
            f"\nAI prediction failed: {error}"
        )

        sys.exit(1)
