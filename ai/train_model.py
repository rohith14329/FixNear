import os
import gc
import numpy as np
from PIL import Image, ImageEnhance
from skimage.feature import hog
from sklearn.model_selection import train_test_split
from sklearn.svm import SVC
from sklearn.metrics import accuracy_score, classification_report
import joblib


# ==========================================
# FixNear AI - Memory Efficient Training
# ==========================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATASET_DIR = os.path.join(BASE_DIR, "dataset")
MODEL_PATH = os.path.join(BASE_DIR, "model.pkl")


# ==========================================
# ACTIVE CATEGORIES
# ==========================================

CATEGORIES = [
    "pothole",
    "garbage",
    "streetlight",
    "traffic",
    "water_leakage"
]


IMAGE_SIZE = (128, 128)


# ==========================================
# HOG SETTINGS
# ==========================================

ORIENTATIONS = 9
PIXELS_PER_CELL = (16, 16)
CELLS_PER_BLOCK = (2, 2)


# ==========================================
# Extract HOG Features
# ==========================================

def extract_features(image):

    # Convert to grayscale
    image = image.convert("L")

    # Resize
    image = image.resize(IMAGE_SIZE)

    # Convert to numpy
    image_array = np.array(
        image,
        dtype=np.float32
    ) / 255.0

    # HOG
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
# Create Augmentations
# ==========================================

def augment_image(image):

    augmented = []

    # Horizontal flip
    augmented.append(
        image.transpose(
            Image.Transpose.FLIP_LEFT_RIGHT
        )
    )

    # Brightness
    brightness = ImageEnhance.Brightness(image)

    augmented.append(
        brightness.enhance(0.85)
    )

    augmented.append(
        brightness.enhance(1.15)
    )

    # Contrast
    contrast = ImageEnhance.Contrast(image)

    augmented.append(
        contrast.enhance(0.85)
    )

    augmented.append(
        contrast.enhance(1.15)
    )

    return augmented


# ==========================================
# Load Dataset
# ==========================================

print("========================================")
print("FixNear AI Training")
print("========================================")

print("\nLoading FixNear images...")


image_paths = []
labels = []


for category in CATEGORIES:

    folder = os.path.join(
        DATASET_DIR,
        category
    )

    if not os.path.exists(folder):

        print(
            f"WARNING: Folder not found: {category}"
        )

        continue

    files = [
        f
        for f in os.listdir(folder)
        if f.lower().endswith(
            (
                ".jpg",
                ".jpeg",
                ".png",
                ".webp"
            )
        )
    ]

    print(
        f"{category}: {len(files)} images"
    )

    for filename in files:

        image_path = os.path.join(
            folder,
            filename
        )

        try:

            # Verify image can be opened
            with Image.open(image_path) as image:
                image.verify()

            image_paths.append(
                image_path
            )

            labels.append(
                category
            )

        except Exception as error:

            print(
                f"Skipping {filename}: {error}"
            )


print(
    f"\nTotal original images loaded: "
    f"{len(image_paths)}"
)


if len(image_paths) == 0:

    raise RuntimeError(
        "No training images were found."
    )


# ==========================================
# Check Categories
# ==========================================

found_categories = set(labels)

missing_categories = (
    set(CATEGORIES) - found_categories
)

if missing_categories:

    raise RuntimeError(
        "Missing dataset categories: "
        + ", ".join(sorted(missing_categories))
    )


# ==========================================
# Split ORIGINAL images
# ==========================================

train_paths, test_paths, y_train, y_test = (
    train_test_split(
        image_paths,
        labels,
        test_size=0.20,
        random_state=42,
        stratify=labels
    )
)


print(
    f"Training original images: "
    f"{len(train_paths)}"
)

print(
    f"Testing original images: "
    f"{len(test_paths)}"
)


# ==========================================
# Calculate Feature Size
# ==========================================

test_image = Image.new(
    "RGB",
    IMAGE_SIZE
)

feature_size = len(
    extract_features(test_image)
)

del test_image

print(
    f"\nHOG features per image: "
    f"{feature_size}"
)


# ==========================================
# Number of training samples
# ==========================================

# Original image + 5 augmentations
AUGMENTATIONS_PER_IMAGE = 6

training_count = (
    len(train_paths)
    * AUGMENTATIONS_PER_IMAGE
)

print(
    f"Expected training samples after "
    f"augmentation: {training_count}"
)


# ==========================================
# Allocate Feature Matrix
# ==========================================

print(
    "\nAllocating training feature matrix..."
)


X_train = np.empty(
    (
        training_count,
        feature_size
    ),
    dtype=np.float32
)

training_labels = []


# ==========================================
# Extract Training Features
# ==========================================

print(
    "Extracting training features..."
)


row = 0


for index, (image_path, label) in enumerate(
    zip(train_paths, y_train),
    start=1
):

    try:

        with Image.open(image_path) as image:

            image = image.convert("RGB")

            # ----------------------------------
            # Original
            # ----------------------------------

            features = extract_features(
                image
            )

            X_train[row] = features
            training_labels.append(label)

            row += 1

            # ----------------------------------
            # Augmented images
            # ----------------------------------

            augmented_images = augment_image(
                image
            )

            for augmented in augmented_images:

                features = extract_features(
                    augmented
                )

                X_train[row] = features
                training_labels.append(label)

                row += 1

    except Exception as error:

        print(
            f"Skipping training image "
            f"{image_path}: {error}"
        )


    # Progress
    if index % 25 == 0:

        print(
            f"Processed "
            f"{index}/{len(train_paths)} "
            f"training images..."
        )

    gc.collect()


# ==========================================
# Remove unused rows
# ==========================================

if row < len(X_train):

    X_train = X_train[:row]


training_labels = np.array(
    training_labels
)


print(
    f"\nFinal training feature matrix: "
    f"{X_train.shape}"
)


# ==========================================
# Extract Testing Features
# ==========================================

print(
    "\nExtracting testing features..."
)


X_test_list = []


for image_path in test_paths:

    try:

        with Image.open(image_path) as image:

            image = image.convert("RGB")

            features = extract_features(
                image
            )

            X_test_list.append(
                features
            )

    except Exception as error:

        print(
            f"Skipping test image "
            f"{image_path}: {error}"
        )


X_test = np.asarray(
    X_test_list,
    dtype=np.float32
)

y_test = np.asarray(
    y_test[:len(X_test)]
)


print(
    f"Testing feature matrix: "
    f"{X_test.shape}"
)


# ==========================================
# Free unnecessary memory
# ==========================================

del X_test_list
gc.collect()


# ==========================================
# Train SVM
# ==========================================

print(
    "\n========================================"
)

print(
    "Training FixNear AI model..."
)

print(
    "========================================"
)


model = SVC(
    kernel="rbf",
    C=10,
    gamma="scale",
    probability=True,
    class_weight="balanced",
    random_state=42
)


model.fit(
    X_train,
    training_labels
)


# ==========================================
# Test Model
# ==========================================

print(
    "\nTesting FixNear AI model..."
)


predictions = model.predict(
    X_test
)


accuracy = accuracy_score(
    y_test,
    predictions
)


# ==========================================
# Results
# ==========================================

print(
    "\n========================================"
)

print(
    "FixNear AI Training Complete!"
)

print(
    "========================================"
)

print(
    f"Accuracy: {accuracy * 100:.2f}%"
)


print(
    "\nClassification Report:"
)


print(
    classification_report(
        y_test,
        predictions,
        labels=CATEGORIES,
        zero_division=0
    )
)


# ==========================================
# Save Model
# ==========================================

joblib.dump(
    model,
    MODEL_PATH
)


print(
    "\nModel saved successfully:"
)

print(
    MODEL_PATH
)


print(
    "\n========================================"
)

print(
    "ACTIVE AI CATEGORIES"
)

print(
    "========================================"
)

for category in CATEGORIES:

    print(
        f"✓ {category}"
    )


print(
    "\nAI model is ready."
)

print(
    "========================================"
)