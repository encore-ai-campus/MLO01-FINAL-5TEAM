"""대화형 추천의 설명을 근거와 대조하고, 떨어진 문장을 고정 문구로 바꾼다.

쓰는 순서
1. conditions = describe_conditions(적용 중인 조건, 상황 추천의 카테고리 한글 이름)
2. answer = build_answer(evidence.v1 근거 목록, explanation.v1 설명 응답, conditions)
   설명 호출이 실패했으면 설명 자리에 None을 넣는다. 모든 문장이 고정 문구가 된다.

근거의 allowed_expressions에는 그 근거 값에서 참인 말만 넣어야 한다. 예를 들어 비율이 낮으면
"많이 사는"을 넣지 않는다. 이 검사는 LLM이 그 말을 벗어났는지를 본다.
허용 표현에는 {값}, {단위}, {이름} 빈칸을 쓸 수 있고, 검사를 지난 뒤 근거 값으로 채운다.
"""
import re

from libs.llm.wording import CHANGE, find_phrases, has_number, is_change_amount, leftover, normalize

UNKNOWN_PRODUCT = "unknown_product"  # 보여 주지 않은 상품 번호
DUPLICATE_PRODUCT = "duplicate_product"  # 같은 상품의 두 번째 이유
MISSING = "missing"  # 이유나 안내가 없음
EVIDENCE_NOT_IN_PRODUCT = "evidence_not_in_product"  # 그 상품의 근거가 아닌 근거 ID
DIRECT_NUMBER = "direct_number"  # LLM이 직접 쓴 숫자
MISUSED_NUMBER = "misused_number"  # 값을 되풀이했거나, 가격 변화액을 가격처럼 씀
REASON_MISMATCH = "reason_mismatch"  # 고른 근거로는 할 수 없는 주장
EXPRESSION_NOT_ALLOWED = "expression_not_allowed"  # 허용 표현 밖의 말
NO_PRODUCTS = "no_products"  # 보여 줄 상품이 없음

NO_FACT_TEXT = "추천 상품이에요."
NO_PRODUCT_TEXT = "조건에 맞는 상품이 없어요."

# 근거가 있어야 할 수 있는 주장. 고른 근거의 허용 표현에 없이 쓰면 근거와 맞지 않는 이유다.
_CLAIMS = re.compile(
    r"저렴|비싸|비싼|싸|싼|많이\s*(?:사|산|구매|팔|본|보)|팔린|팔려|판매|조회|"
    r"함께|같이|내려|내렸|내린|올라|올랐|할인|자주|관심")
_SENTENCE = re.compile(r"[가-힣](?:요|다)[.!~\s]*$")
_WHOLE = re.compile(rf"\{{값\}}.*(?:{CHANGE})")
_BOUNDS = {"lt": "미만", "lte": "이하", "gt": "초과", "gte": "이상"}
_REFERENCE = {
    "lower_than_reference": ("기준 상품보다 저렴한", "기준 상품보다 싼", "더 저렴한", "더 싼"),
    "higher_than_reference": ("기준 상품보다 비싼", "더 비싼"),
}


def build_answer(evidence, explanation, conditions):
    """화면에 보일 안내와 상품별 이유. failed가 None이 아니면 고정 문구로 바뀐 것이다."""
    products = evidence["products"]
    explanation = explanation if isinstance(explanation, dict) else {}
    chosen, ignored = _match_reasons(products, explanation.get("reasons"))
    return {
        "intro": _intro(explanation.get("intro"), products, conditions),
        "products": [_product_text(p, chosen.get(p["product_id"])) for p in products],
        "ignored": ignored,
    }


def check_reason(product, reason):
    """상품 하나의 이유 문장이 떨어진 까닭. 통과하면 None."""
    text, facts = reason.get("text"), product["facts"]
    if not _filled(text):
        return MISSING
    fact = _find_fact(product, reason.get("evidence_id"))
    if fact is None:
        return EVIDENCE_NOT_IN_PRODUCT
    allowed = fact["allowed_expressions"]
    words = leftover(text, allowed)
    if has_number(words):
        return DIRECT_NUMBER
    others = [e for f in facts if f is not fact for e in f["allowed_expressions"]]
    if words and _claims_other(text, allowed, others):
        return REASON_MISMATCH
    if words or not find_phrases(allowed).search(normalize(text)):
        return EXPRESSION_NOT_ALLOWED
    return MISUSED_NUMBER if _misuses_value(text, fact) else None


def check_intro(text, conditions):
    """전체 안내 문장이 떨어진 까닭. 적용한 조건 밖의 말이 있거나 문장으로 끝나지 않으면 떨어진다."""
    if not _filled(text):
        return MISSING
    words = leftover(text, [phrase for condition in conditions for phrase in condition])
    if has_number(words):
        return DIRECT_NUMBER
    if words or not _SENTENCE.search(normalize(text)):
        return EXPRESSION_NOT_ALLOWED
    return None


def describe_conditions(changes, category_names=()):
    """적용 중인 조건을 (고정 문구에 쓸 말, 안내에 허용할 다른 말…)의 목록으로 바꾼다.

    changes는 interpretation.v1의 change 형식이다. 이어 가기에서는 이번에 바뀐 조건만이 아니라
    대화 상태에 남아 있는 전체 조건을 넣는다. category_names는 상황 추천에서 고른 카테고리의 한글 이름이다.
    """
    kept = [c for c in changes if c["action"] in ("set", "add")]
    return [(name,) for name in category_names] + [_describe(c) for c in kept]


def fixed_intro(conditions):
    labels = ", ".join(condition[0] for condition in conditions)
    return f"요청하신 조건({labels})에 맞는 상품이에요." if labels else "요청하신 상품이에요."


def fixed_reason(product):
    """서버가 가장 앞에 둔 근거의 이름과 값. 근거가 없으면 주장을 하지 않는다."""
    if not product["facts"]:
        return NO_FACT_TEXT
    fact = product["facts"][0]
    return f"{fact['label']}: {fact['datum']['value']}{fact['datum']['unit']}"


def _match_reasons(products, reasons):
    shown = {p["product_id"] for p in products}
    chosen, ignored = {}, []
    for reason in reasons if isinstance(reasons, list) else []:
        product_id = reason.get("product_id") if isinstance(reason, dict) else None
        if not isinstance(product_id, str) or product_id not in shown:
            ignored.append({"product_id": product_id, "failed": UNKNOWN_PRODUCT})
        elif product_id in chosen:
            ignored.append({"product_id": product_id, "failed": DUPLICATE_PRODUCT})
        else:
            chosen[product_id] = reason
    return chosen, ignored


def _product_text(product, reason):
    failed = MISSING if reason is None else check_reason(product, reason)
    result = {"product_id": product["product_id"], "evidence_id": None, "failed": failed}
    if failed:
        return {**result, "text": fixed_reason(product)}
    fact = _find_fact(product, reason["evidence_id"])
    return {**result, "evidence_id": fact["evidence_id"], "text": _fill(reason["text"], fact)}


def _intro(text, products, conditions):
    if not products:
        return {"text": NO_PRODUCT_TEXT, "failed": NO_PRODUCTS}
    failed = check_intro(text, conditions)
    return {"text": fixed_intro(conditions) if failed else normalize(text), "failed": failed}


def _claims_other(text, allowed, others):
    rest = find_phrases(allowed).sub(" ", normalize(text))
    return bool(_CLAIMS.search(rest) or find_phrases(others).search(rest))


def _misuses_value(text, fact):
    """값을 되풀이했거나, 가격 변화액이 바뀐 가격으로 읽히는지 본다."""
    text = normalize(text)
    if text.count("{값}") > 1:
        return True
    if fact["kind"] != "price_change":
        return False
    # "{값}{단위}만큼 내려갔어요"처럼 변화까지 서버가 한 표현으로 준 말은 그대로 믿는다.
    given = [e for e in fact["allowed_expressions"] if "{값}" in e]
    rest = find_phrases([e for e in given if _WHOLE.search(e)]).sub(" ", text)
    amounts = [e[e.index("{값}"):] for e in given if not _WHOLE.search(e)]  # "{값}원"처럼 단위를 바로 쓴 표현도 있다
    return not is_change_amount(rest, amounts)


def _find_fact(product, evidence_id):
    return next((f for f in product["facts"] if f["evidence_id"] == evidence_id), None)


def _fill(text, fact):
    values = {"{값}": fact["datum"]["value"], "{단위}": fact["datum"]["unit"], "{이름}": fact["label"]}
    return re.sub(r"\{(?:값|단위|이름)\}", lambda m: values[m.group()], normalize(text))


def _filled(text):
    return isinstance(text, str) and bool(text.strip())


def _describe(change):
    operator, value, unit = change["operator"], change["value"], change["unit"] or ""
    if operator in _REFERENCE:
        return _REFERENCE[operator]
    name = "가격" if change["field"] == "price" else change["name"]
    if operator == "neq":
        said = f"{name} {value}{unit}" if name else value
        return (f"{said} 제외", f"{value}{unit} 제외", f"{value}{unit} 말고", f"{value}{unit} 빼고")
    said = _range(operator, value, change["upper"], unit)
    return (f"{name} {said}", said) if name else (said,)


def _range(operator, value, upper, unit):
    if operator == "between":
        return f"{value}{unit} 이상 {upper}{unit} 이하"
    bound = _BOUNDS.get(operator)
    return f"{value}{unit} {bound}" if bound else f"{value}{unit}"
