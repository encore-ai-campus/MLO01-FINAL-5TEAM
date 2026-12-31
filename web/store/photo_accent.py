"""Estimate one optional secondary tone from coherent patches of the foreground."""

NAMES = ("", "검정", "흰색", "빨강", "주황", "노랑", "초록", "파랑",
         "보라", "분홍", "갈색", "베이지", "짙은 녹색", "남색", "회색")
FAMILIES = ({"검정", "회색", "흰색"}, {"초록", "짙은 녹색"},
            {"남색", "파랑"}, {"갈색", "베이지", "주황"}, {"빨강", "분홍"})


def _tones(image):
    import numpy as np

    hsv = np.asarray(image.convert("HSV"), dtype=float)
    h, s, v = np.moveaxis(hsv, -1, 0)
    h *= 360 / 255
    codes = np.digitize(h, [15, 43, 70, 169, 254, 300, 345]) + 3
    codes[h >= 345] = 3
    codes[(codes == 3) & (v > 175) & (s < 145)] = 9
    codes[(h >= 9) & (h < 48) & (v < 168)] = 10
    codes[(h >= 15) & (h < 52) & (s < 120) & (v >= 168)] = 11
    codes[(codes == 6) & (v <= 130)] = 12
    codes[(codes == 7) & (v < 100)] = 13
    neutral = (s < 40) | (s * v < 255 * 9)
    codes[neutral] = 14
    codes[neutral & (v < 60)] = 1
    codes[neutral & (v >= 193)] = 2
    codes[v < 25] = 1
    return codes


def _eligible(main, accent):
    if main == accent or {main, accent} == {"베이지", "흰색"}:
        return False
    if {main, accent} == {"검정", "흰색"}:
        return True
    return not any(main in family and accent in family for family in FAMILIES)


def secondary(image, mask, main):
    import numpy as np

    if mask.sum() < 30:
        return None
    tones = _tones(image)
    tones[~mask] = 0
    # Count only interior patches, suppress isolated pixels, seams and fine print.
    center = tones[1:-1, 1:-1]
    neighbors = [tones[:-2, 1:-1], tones[2:, 1:-1], tones[1:-1, :-2], tones[1:-1, 2:]]
    solid = sum((center == other).astype(int) for other in neighbors) >= 3
    counts = np.bincount(center[solid], minlength=len(NAMES))
    for code in np.argsort(-counts[1:]) + 1:
        color = NAMES[code]
        threshold = 0.16 if color in {"검정", "흰색", "회색"} else 0.095
        if counts[code] >= threshold * mask.sum() and _eligible(main, color):
            return color
    return None
