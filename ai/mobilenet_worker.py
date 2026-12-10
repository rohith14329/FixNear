"""Single-image inference worker for the MobileNet feature SVM."""

import json
import os
import sys

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")

import joblib
import numpy as np
import tensorflow as tf


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BACKBONE_PATH = os.path.join(BASE_DIR, "fixnear_mobilenet.keras")
HEAD_PATH = os.path.join(BASE_DIR, "mobilenet_head.pkl")


def predict(image_path):
    if not os.path.isfile(image_path):
        raise FileNotFoundError(image_path)
    if not os.path.isfile(HEAD_PATH):
        raise FileNotFoundError(f"Missing trained head: {HEAD_PATH}")

    full_model = tf.keras.models.load_model(BACKBONE_PATH)
    embedder = tf.keras.Model(
        inputs=full_model.input,
        outputs=full_model.get_layer("global_average_pooling2d").output,
    )
    image = tf.io.decode_image(
        tf.io.read_file(image_path), channels=3, expand_animations=False
    )
    image = tf.image.resize(image, (224, 224)).numpy()[None, ...]
    features = embedder(image, training=False).numpy()

    head = joblib.load(HEAD_PATH)
    category = str(head.predict(features)[0])
    class_index = list(head.classes_).index(category)
    confidence = float(head.predict_proba(features)[0][class_index] * 100)
    return category, confidence


if __name__ == "__main__":
    try:
        category, confidence = predict(sys.argv[1])
        print(json.dumps({"category": category, "confidence": confidence}))
    except Exception as error:
        print(json.dumps({"error": str(error)}))
        raise SystemExit(1)
