import os
import json
import numpy as np
import tensorflow as tf

from tensorflow.keras import layers, models
from tensorflow.keras.applications import MobileNetV2
from tensorflow.keras.applications.mobilenet_v2 import preprocess_input

# ==========================================
# FixNear AI - MobileNetV2 Transfer Learning
# ==========================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATASET_DIR = os.path.join(BASE_DIR, "dataset")

MODEL_PATH = os.path.join(BASE_DIR, "fixnear_mobilenet.keras")
LABELS_PATH = os.path.join(BASE_DIR, "class_names.json")

IMAGE_SIZE = (224, 224)
BATCH_SIZE = 16
EPOCHS = 15

print("========================================")
print("FixNear AI - MobileNetV2 Training")
print("========================================")

print("\nLoading dataset...")

# Load 80% for training and 20% for validation
train_dataset = tf.keras.utils.image_dataset_from_directory(
    DATASET_DIR,
    validation_split=0.20,
    subset="training",
    seed=42,
    image_size=IMAGE_SIZE,
    batch_size=BATCH_SIZE,
    label_mode="categorical"
)

validation_dataset = tf.keras.utils.image_dataset_from_directory(
    DATASET_DIR,
    validation_split=0.20,
    subset="validation",
    seed=42,
    image_size=IMAGE_SIZE,
    batch_size=BATCH_SIZE,
    label_mode="categorical"
)

class_names = train_dataset.class_names
num_classes = len(class_names)

print("\nClasses:")
for i, name in enumerate(class_names):
    print(f"{i}: {name}")

print(f"\nNumber of classes: {num_classes}")

# Save class names
with open(LABELS_PATH, "w") as f:
    json.dump(class_names, f)

# ==========================================
# Performance optimization
# ==========================================

AUTOTUNE = tf.data.AUTOTUNE

train_dataset = train_dataset.prefetch(AUTOTUNE)
validation_dataset = validation_dataset.prefetch(AUTOTUNE)

# ==========================================
# Data augmentation
# ==========================================

data_augmentation = tf.keras.Sequential([
    layers.RandomFlip("horizontal"),
    layers.RandomRotation(0.08),
    layers.RandomZoom(0.10),
    layers.RandomContrast(0.10)
])

# ==========================================
# MobileNetV2 base model
# ==========================================

print("\nLoading MobileNetV2...")

base_model = MobileNetV2(
    input_shape=(224, 224, 3),
    include_top=False,
    weights="imagenet"
)

# Freeze the pretrained layers initially
base_model.trainable = False

# ==========================================
# Build model
# ==========================================

inputs = layers.Input(shape=(224, 224, 3))

x = data_augmentation(inputs)
x = preprocess_input(x)

x = base_model(x, training=False)

x = layers.GlobalAveragePooling2D()(x)

x = layers.Dropout(0.30)(x)

outputs = layers.Dense(
    num_classes,
    activation="softmax"
)(x)

model = models.Model(inputs, outputs)

model.compile(
    optimizer=tf.keras.optimizers.Adam(learning_rate=0.0001),
    loss="categorical_crossentropy",
    metrics=["accuracy"]
)

print("\nModel created successfully.")

model.summary()

# ==========================================
# Training
# ==========================================

print("\n========================================")
print("Starting training...")
print("========================================")

history = model.fit(
    train_dataset,
    validation_data=validation_dataset,
    epochs=EPOCHS
)

# ==========================================
# Save model
# ==========================================

print("\nSaving model...")

model.save(MODEL_PATH)

print("\n========================================")
print("FixNear AI Training Complete!")
print("========================================")

print(f"Model saved to:")
print(MODEL_PATH)

print(f"\nClass names saved to:")
print(LABELS_PATH)

# ==========================================
# Final accuracy
# ==========================================

final_train_accuracy = history.history["accuracy"][-1]
final_val_accuracy = history.history["val_accuracy"][-1]

print("\nFinal Training Accuracy:")
print(f"{final_train_accuracy * 100:.2f}%")

print("\nFinal Validation Accuracy:")
print(f"{final_val_accuracy * 100:.2f}%")

print("\n========================================")
print("Training finished successfully!")
print("========================================")