"""Refine dark catalog colors once during photo indexing, never during a query."""
from io import BytesIO


def dark_green(pixels):
    import numpy as np

    if len(pixels) < 30:
        return False
    r, g, b = pixels.T
    # Preserve small channel differences before palette quantization. A small
    # green logo or a slight lighting cast should not recolor a black item.
    green = ((g >= 22) & (g <= 130) & (g - r >= 6) &
             (g - b >= 4) & (g - r >= 0.10 * g))
    red, middle, blue = np.median(pixels, axis=0)
    return bool(green.mean() >= 0.35 and middle <= 110
                and middle - max(red, blue) >= 4
                and (g - (r + b) / 2).mean() >= 5)


def palette(raw, original):
    from store.photo_accent import secondary
    import numpy as np
    from PIL import Image

    with Image.open(BytesIO(raw)) as image:
        sample = image.convert("RGB")
        sample.thumbnail((96, 96))
        rgb = np.asarray(sample, dtype=float)
    border = np.concatenate((rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]))
    distance = np.max(np.abs(rgb - np.median(border, axis=0)), axis=2)
    mask = distance > 29
    if mask.mean() < 0.10:
        mask = distance > 12
    primary = original
    if original in {"검정", "남색", "회색", "초록", "갈색"} and dark_green(rgb[mask]):
        primary = "짙은 녹색"
    return primary, secondary(sample, mask, primary)
