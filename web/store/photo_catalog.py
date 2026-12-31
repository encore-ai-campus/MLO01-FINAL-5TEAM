"""Validated, immutable input for the photo search index."""

import hashlib
import json
import os
from pathlib import Path
from zipfile import ZipFile

COUNT = 2000
MANIFEST_SHA = "6c07e79cb460640b207544f4c13e843b1c2794dbd3d18beebb5290dc760469d0"
VECTOR_SHA = "524b94487814a97cd09f776c1d83a87d2985ff254f8ba2bda32142f55c68e9fc"


def photo_archive():
    return Path(os.environ["SHOP_VISION_DIR"]) / "shop-photos.zip"


def validate_rows(rows):
    if len(rows) != COUNT or len({r["product_id"] for r in rows}) != COUNT:
        raise ValueError("Expected 2000 distinct products")


def load_rows():
    import numpy as np

    from store.photo_search import MODEL, encoder
    from store.photo_shade import palette

    manifest = Path(__file__).with_name("photo_manifest.json").read_text("utf8")
    if hashlib.sha256(manifest.encode()).hexdigest() != MANIFEST_SHA:
        raise ValueError("Unexpected photo manifest")
    rows = json.loads(manifest)
    validate_rows(rows)
    path = photo_archive().parent / (MODEL + ".npy")
    if hashlib.sha256(path.read_bytes()).hexdigest() != VECTOR_SHA:
        raise ValueError("Unexpected vector file")
    vectors = np.load(path, allow_pickle=False)
    if vectors.shape != (COUNT, 768) or not np.isfinite(vectors).all():
        raise ValueError("Invalid embedding file")
    encoder()
    with ZipFile(photo_archive()) as archive:
        for i, row in enumerate(rows):
            raw = archive.read(str(row["product_id"]) + ".webp")
            if hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise ValueError("Unexpected photo")
            row["color"], row["accent"] = palette(raw, row["color"])
            if i in (0, COUNT // 2, COUNT - 1):
                _check_sample(raw, vectors[i])
    return list(zip(rows, vectors, strict=True))


def _check_sample(raw, vector):
    import numpy as np

    from store.photo_search import embed, pixels

    query = json.loads(embed(pixels(raw, "image/webp")))
    if np.dot(query, vector) < 0.999:
        raise ValueError("Embedding mismatch")
