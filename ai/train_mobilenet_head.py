"""Train and evaluate a five-category SVM on frozen MobileNetV2 features.

Run this file with the project's TensorFlow environment. Evaluation deduplicates
exact resized copies before making a stratified 80/20 split, tunes only on the
training fold, and reports once on the held-out fold. --save-full then fits the
selected configuration on all unique images for production use.
"""

import argparse
import hashlib
import json
import os

import joblib
import numpy as np
import tensorflow as tf
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
from sklearn.model_selection import GridSearchCV, StratifiedKFold, train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATASET_DIR = os.path.join(BASE_DIR, "dataset")
BACKBONE_PATH = os.path.join(BASE_DIR, "fixnear_mobilenet.keras")
HEAD_PATH = os.path.join(BASE_DIR, "mobilenet_head.pkl")
CATEGORIES = ["pothole", "garbage", "streetlight", "traffic", "water_leakage"]
IMAGE_SIZE = (224, 224)


def load_unique_images():
    paths, labels, seen = [], [], set()
    counts = {category: 0 for category in CATEGORIES}

    for category in CATEGORIES:
        folder = os.path.join(DATASET_DIR, category)
        if not os.path.isdir(folder):
            raise FileNotFoundError(f"Missing dataset folder: {folder}")

        for filename in sorted(os.listdir(folder)):
            if not filename.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                continue
            path = os.path.join(folder, filename)
            try:
                image = tf.io.decode_image(
                    tf.io.read_file(path), channels=3, expand_animations=False
                )
                small = tf.image.resize(image, (32, 32)).numpy().astype(np.uint8)
            except Exception as error:
                print(f"Skipping unreadable image {path}: {error}")
                continue

            fingerprint = hashlib.sha256(small.tobytes()).hexdigest()
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            paths.append(path)
            labels.append(category)
            counts[category] += 1

    if not paths:
        raise RuntimeError("No readable images found in the five active categories.")
    return paths, np.asarray(labels), counts


def make_embedder():
    if not os.path.isfile(BACKBONE_PATH):
        raise FileNotFoundError(f"Missing frozen MobileNet model: {BACKBONE_PATH}")
    full_model = tf.keras.models.load_model(BACKBONE_PATH)
    return tf.keras.Model(
        inputs=full_model.input,
        outputs=full_model.get_layer("global_average_pooling2d").output,
    )


def extract_embeddings(embedder, paths, batch_size=32):
    images = []
    for path in paths:
        image = tf.io.decode_image(
            tf.io.read_file(path), channels=3, expand_animations=False
        )
        images.append(tf.image.resize(image, IMAGE_SIZE).numpy())

    batches = [
        embedder(np.asarray(images[start : start + batch_size]), training=False).numpy()
        for start in range(0, len(images), batch_size)
    ]
    return np.concatenate(batches, axis=0)


def new_pipeline(c_value, probability=False):
    return make_pipeline(
        StandardScaler(),
        SVC(
            kernel="rbf",
            C=float(c_value),
            gamma="scale",
            class_weight=None,
            probability=probability,
            random_state=42,
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--save-full",
        action="store_true",
        help="After held-out evaluation, fit the selected head on all unique images.",
    )
    args = parser.parse_args()

    tf.keras.utils.set_random_seed(42)
    paths, labels, counts = load_unique_images()
    print("Unique images per category:", json.dumps(counts, sort_keys=True))

    train_paths, test_paths, y_train, y_test = train_test_split(
        paths,
        labels,
        test_size=0.20,
        random_state=42,
        stratify=labels,
    )
    embedder = make_embedder()
    print("Extracting train features...")
    x_train = extract_embeddings(embedder, train_paths)
    print("Extracting held-out features...")
    x_test = extract_embeddings(embedder, test_paths)

    search = GridSearchCV(
        new_pipeline(1),
        {"svc__C": [0.5, 1.0, 2.0, 4.0]},
        scoring="balanced_accuracy",
        cv=StratifiedKFold(n_splits=4, shuffle=True, random_state=31),
        n_jobs=1,
        refit=True,
    )
    search.fit(x_train, y_train)
    predictions = search.predict(x_test)

    print(f"Training images: {len(y_train)} | held-out images: {len(y_test)}")
    print(f"Best cross-validation balanced accuracy: {search.best_score_ * 100:.2f}%")
    print(f"Selected C: {search.best_params_['svc__C']}")
    print(f"Held-out accuracy: {accuracy_score(y_test, predictions) * 100:.2f}%")
    print(
        classification_report(
            y_test, predictions, labels=CATEGORIES, zero_division=0, digits=3
        )
    )
    print("Confusion matrix (rows=true, columns=predicted):")
    print(confusion_matrix(y_test, predictions, labels=CATEGORIES))

    if args.save_full:
        print("Fitting production head on all unique images...")
        x_all = np.concatenate((x_train, x_test), axis=0)
        y_all = np.concatenate((y_train, y_test), axis=0)
        final_head = new_pipeline(search.best_params_["svc__C"], probability=True)
        final_head.fit(x_all, y_all)
        joblib.dump(final_head, HEAD_PATH)
        print(f"Saved production model: {HEAD_PATH}")


if __name__ == "__main__":
    main()
