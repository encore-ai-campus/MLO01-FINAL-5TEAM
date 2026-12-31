"""Korean follow-up filters for the current photo. No external LLM call."""

import re
from decimal import Decimal

COLORS = {
    "검정": "검정|검은|검정색|블랙|까만|검은색|black",
    "흰색": "흰색|화이트|하얀|흰|white",
    "회색": "회색|그레이|gray|grey",
    "베이지": "베이지|beige",
    "갈색": "갈색|브라운|brown",
    "파랑": "파랑|파란|청색|블루|blue",
    "남색": "남색|네이비|navy",
    "빨강": "빨강|빨간|레드|red",
    "초록": "초록|녹색|그린|green",
    "짙은 녹색": "진녹|딥그린|다크그린|darkgreen",
    "분홍": "분홍|핑크|pink",
    "노랑": "노랑|노란|옐로우|yellow",
    "보라": "보라|퍼플|purple",
    "주황": "주황|오렌지|orange",
}
AMOUNT = re.compile(
    r"(\d+(?:\.\d+)?)(만|천)?원?(이하|미만|이상|초과|까지|부터|넘지않|보다싸|보다저렴|대)?"
)
GUIDE = "주색과 보조색을 구분해 주세요. 예: 검정 바탕에 파란 포인트"


def _normalize(text, previous):
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 350:
        raise ValueError(GUIDE)
    q = re.sub(r"\s+", "", text.lower())
    q = re.sub(r"(?:짙은|진한|어두운|진|다크|딥)(?:녹색|초록색?|그린)|진녹색|darkgreen", "진녹", q)
    current = previous.get("color")
    if current and "말고" in q:
        before, after = q.split("말고", 1)
        if re.fullmatch(f"(?:{COLORS[current]})색?", before) and any(
            re.match(pattern, after) for key, pattern in COLORS.items() if key != current
        ):
            q = after
    if re.search(r"\d,", q):
        q = re.sub(r"\d{1,3}(?:,\d{3})+(?![\d,])", lambda m: m[0].replace(",", ""), q)
    if re.search(r"\d,|\d달러|달러|usd|\$|제외|빼고|말고|아닌|않은색|마이너스|-\d", q):
        raise ValueError(GUIDE)
    return q


ACCENT = r"(?:보조색상?|보조컬러|보조|포인트색상?|포인트|배색|장식)"
BASE = r"(?:바탕|베이스|본체|주색상?|메인)"
COLOR_WORD = re.compile("|".join(f"(?P<c{i}>{pattern})" for i, pattern in enumerate(COLORS.values())))


def _color_updates(q):
    hits = list(COLOR_WORD.finditer(q))
    if not hits:
        return {}
    if len(hits) > 2:
        raise ValueError(GUIDE)
    colors = [list(COLORS)[int(hit.lastgroup[1:])] for hit in hits]
    if len(hits) == 1:
        return {"accent" if re.search(ACCENT, q) else "color": colors[0]}
    before = q[:hits[0].start()]
    middle = q[hits[0].end():hits[1].start()]
    after = q[hits[1].end():]
    accent_first = re.match(rf"색?{ACCENT}(?:가|이|를|을|있는|들어간|의)", middle)
    if re.search(ACCENT, before) or re.search(BASE, after) or accent_first:
        colors.reverse()
    elif not (re.search(BASE, before + middle) or re.search(ACCENT, middle + after)):
        raise ValueError(GUIDE)
    return dict(zip(("color", "accent"), colors, strict=True))


def _conditions(q, out):
    out = out.copy()
    matched = False
    if re.search(r"(가격|예산)(제한|조건)?(은|는|만)?(무관|상관없|제한없|해제|빼|풀어)", q):
        out.pop("low", None)
        out.pop("high", None)
        matched = True
    clear = r"(?:조건)?(?:은|는|만)?(?:무관|상관없|제한없|해제|빼|풀어)"
    for pattern, keys in ((ACCENT, ("accent",)), (BASE, ("color",)),
                          (r"(?:색상|컬러|(?<![가-힣])색)", ("color", "accent"))):
        q, removed = re.subn(pattern + clear, "", q)
        if removed:
            for key in keys:
                out.pop(key, None)
            matched = True
    if re.search(r"실버|금색|민트|아이보리|카키|골드|하늘색|연두|청록|와인색", q):
        raise ValueError(GUIDE)
    updates = _color_updates(q)
    out.update(updates)
    if "accent" in out and out.get("color") == out["accent"]:
        raise ValueError(GUIDE)
    return out, matched or bool(updates)


def _prices(q):
    amounts = list(AMOUNT.finditer(q))
    if len(amounts) > 2:
        raise ValueError(GUIDE)
    bounds = {}
    for i, m in enumerate(amounts):
        price, op, unit = _amount(m)
        if op == "대" and unit:
            bounds.update(low=price, high=price + ({"만": 10000, "천": 1000}[unit]) - 1)
        elif op in ("이상", "부터", "초과") or (
            not op and len(amounts) == 2 and i == 0
        ):
            bounds["low"] = price + int(op == "초과")
        else:
            bounds["high"] = price - int(op in ("미만", "보다싸", "보다저렴"))
    if len(amounts) == 2 and len(bounds) != 2:
        raise ValueError(GUIDE)
    return bounds


def _amount(m):
    raw, unit, op = m.groups()
    if len(raw) > 14 or not (unit or "원" in m[0] or op):
        raise ValueError(GUIDE)
    value = Decimal(raw) * {"만": 10000, "천": 1000, None: 1}[unit]
    if value != value.to_integral_value() or value > 10**12:
        raise ValueError(GUIDE)
    price = int(value)
    return price, op, unit


def parse(text, previous):
    q = _normalize(text, previous)
    if q in ("조건초기화", "필터초기화", "조건해제", "처음부터"):
        return {}
    out, matched = _conditions(q, previous)
    bounds = _prices(q)
    out.update(bounds)
    matched = matched or bool(bounds)
    if not matched or out.get("low", 0) > out.get("high", 10**12):
        raise ValueError("최저가와 최고가를 확인해 주세요." if matched else GUIDE)
    return out


def labels(filters):
    result = []
    if "color" in filters:
        result.append("주색 " + filters["color"])
    if "accent" in filters:
        result.append("보조색 " + filters["accent"])
    for key, op in (("low", "이상"), ("high", "이하")):
        if key in filters:
            result.append(f"{filters[key]:,}원 {op}")
    return result
