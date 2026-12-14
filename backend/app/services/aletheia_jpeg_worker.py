"""CPU inference with Aletheia's ALASKA2 Steghide EfficientNet-B0 weights."""
import sys

import efficientnet.tfkeras as efn
import numpy as np
from PIL import Image
from tensorflow import keras


def predict(filename):
    with Image.open(filename) as image:
        if image.format != "JPEG" or image.mode != "RGB" or min(image.size) < 512:
            return None
        # Sample native pixels. Resizing alters the embedding traces.
        left = (image.width - 512) // 2
        top = (image.height - 512) // 2
        crop = image.crop((left, top, left + 512, top + 512))
        sample = np.asarray(crop, dtype=np.float32)[None] / 255
    base = efn.EfficientNetB0(input_shape=(512, 512, 3), include_top=False, weights=None)
    model = keras.Sequential([base, keras.layers.GlobalAveragePooling2D(),
                              keras.layers.Dense(2, activation="softmax")])
    model.load_weights("/opt/aletheia/steghide.h5")
    return float(model(sample, training=False)[0, 1])


if __name__ == "__main__":
    value = predict(sys.argv[1])
    print("UNSUPPORTED" if value is None else f"MODEL_SCORE={value:.8f}")
