"""Guard chat evidence and attribute candidates before filtering any products."""
from datetime import datetime, timedelta
import re
from unicodedata import normalize


def safe_question(text):
    text = normalize("NFKC", text)
    text = re.sub(r"[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}", "[이메일]", text)
    return re.sub(r"(?<!\d)(?:\+82[ .-]?0?|0)\d{1,2}[ .-]?\d{3,4}[ .-]?\d{4}(?!\d)", "[전화]", text)


def behavior_evidence(row, request_at):
    """One UTC daily release. At exact midnight only yesterday's release qualifies."""
    if not row or request_at.utcoffset() is None:
        return None
    cutoff = datetime.fromisoformat(row["cutoff_utc"])
    if cutoff.utcoffset() is None or not timedelta(0) < request_at - cutoff <= timedelta(days=1):
        return None
    result = dict(row)
    if result["viewed_sessions"] <= 30:
        result["view_to_purchase"] = None
    return result


def lookup_behavior(lookup, root, product_id, request_at):
    """Read from a single replay's directory using the data08 reader."""
    if request_at.utcoffset() is None:
        return None
    row = lookup(root, product_id, request_at)
    if not row or row.get("product_id") != product_id:
        return None
    return behavior_evidence(row, request_at)


_ALIASES = {
    "소재=천연가죽": ("진짜가죽", "천연가죽"),
    "소재=알루미늄": ("알루미늄으로만든",),
    "소재=나무": ("나무로만든",),
    "계절=겨울": ("한겨울", "겨울용"),
    "계절=여름": ("한여름", "여름용"),
    "계절=사계절": ("일년내내", "사계절"),
    "연결 방식=블루투스": ("블루투스",),
    "핏=오버사이즈": ("오버사이즈",),
    "피부 타입=민감성": ("예민한피부", "민감한피부"),
    "피부 타입=지성": ("기름진피부",),
    "피부 타입=건성": ("건조한피부",),
}


def resolve_attribute(question, candidates, allowed):
    """None requires clarification. Vector ranking alone never authorizes a filter."""
    text = re.sub(r"\s+", "", safe_question(question))
    if re.search(r"말고|아닌|아니|아님|제외|빼고|않|안되|없이|필요없|못하|또는|거나|랑|하고|상관없", text):
        return None
    supported = set(allowed)
    ranked = set(candidates)
    matches = {key for key, phrases in _ALIASES.items() if any(p in text for p in phrases)}
    if "방수기능없음" in text or "물이스며드는" in text:
        matches.add("방수=아니오")
    elif "물에강한" in text or re.search(r"방수(되는|기능있는)?(운동화|스니커즈|신발|가방|헤드폰|이어폰|시계)|방수(되는것|되는거|가능|만)$", text) or text == "방수":
        matches.add("방수=예")
    elif "방수" in text:
        return None
    if len(matches) != 1:
        return None
    label = matches.pop()
    if label not in supported or (label not in ranked and not label.startswith("방수=")):
        return None
    return label
