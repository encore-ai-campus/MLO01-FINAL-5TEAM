"""추천 이유 문장 일 배치의 규칙 검사. 통과한 문장만 저장한다.

문장은 이유 종류마다 정한 말, 입력으로 준 이름과 숫자, 조사와 연결 말로만 이루어져야 한다.
LLM 요청에는 REASONS의 말을 함께 넣어 그 안에서 쓰게 한다.

부르는 쪽이 지킬 것
- 이유 종류는 그 상품의 값에서 참일 때만 고른다. 예: view_to_purchase는 비율이 정한 기준 이상인 상품에만 쓴다.
- numbers에는 그 이유 종류의 값만 넣는다. 다른 뜻의 숫자를 넣으면 거짓 문장이 통과할 수 있다.
- price_drop의 numbers에는 내린 금액이나 비율만 넣는다. 내리기 전이나 내린 뒤의 가격은 넣지 않는다.
- 길이는 {브랜드} 같은 빈칸을 채우기 전에 센다. 채운 뒤의 길이는 화면에 보일 때 맞춘다.
"""
import re

from libs.llm.wording import find_phrases, has_number, is_change_amount, is_repeated, leftover, normalize

MAX_LENGTH = 40  # 공백과 빈칸 표시를 포함한 글자 수

EMPTY = "empty"
TOO_LONG = "too_long"  # 40자 초과
DIFFERENT_NUMBER = "different_number"  # 입력과 다른 숫자
MISUSED_NUMBER = "misused_number"  # 같은 숫자를 되풀이했거나, 내린 금액을 가격처럼 씀
OUTSIDE_REASON = "outside_reason"  # 이유 종류를 벗어난 주장
UNKNOWN_WORD = "unknown_word"  # 입력에 없는 이름이나 정하지 않은 말

_VIEWED = ("자주 보신", "자주 보셨던", "자주 본", "자주 보시는", "자주 찾으신", "자주 찾으시는")

# 이유 종류: (이유를 말하는 말. 하나는 꼭 들어간다, 함께 쓸 수 있는 말)
REASONS = {
    "viewed_brand": (_VIEWED, ("{브랜드}", "브랜드")),
    "viewed_category": (_VIEWED, ("{카테고리}", "종류")),
    "co_purchase": (
        ("함께 산", "함께 구매한", "같이 산", "같이 구매한", "함께 사는", "같이 사는",
         "함께 많이 산", "함께 많이 사는"),
        ("방금 본", "방금 보신", "다른 분들이", "다른 사용자가")),
    "view_to_purchase": (
        ("보고 나서 많이 사는", "보고 많이 사는", "본 뒤 많이 사는", "보고 나서 많이 산",
         "보고 나서 많이 구매하는", "보고 나서 샀어요", "보고 샀어요"),
        ("본 사람", "본 분", "다른 분들이")),
    "low_price": (
        ("저렴한 편", "저렴한", "저렴해요", "저렴합니다", "가격이 낮은 편", "가격이 낮은"),
        ("이 종류에서", "같은 종류에서", "같은 종류 중", "종류", "가격")),
    "price_drop": (
        ("가격이 내려간", "가격이 내려갔어요", "가격이 내린", "가격이 내렸어요",
         "내려갔어요", "내렸어요"),
        ("최근", "최근에", "가격이", "전보다")),
}
_CLAIMS = re.compile(
    r"인기|최고|최저|가장|제일|1위|할인|특가|신상|품질|저렴|싸|싼|비싸|비싼|"
    r"팔린|판매|많이|자주|함께|같이|내려|내렸|올라|올랐")


def check_reason_text(kind, text, names=(), numbers=()):
    """떨어진 까닭을 돌려준다. 통과하면 None.

    names는 LLM 요청에 넣은 카테고리·브랜드 이름, numbers는 단위까지 붙인 표시 글자("12%")다.
    """
    if not isinstance(text, str) or not text.strip():
        return EMPTY
    if len(text) > MAX_LENGTH:
        return TOO_LONG
    text = normalize(text)
    claims, extras = REASONS[kind]
    numbers = tuple(numbers)
    allowed = (*claims, *extras, *names, *numbers)
    words = leftover(text, allowed)
    if has_number(words):
        return DIFFERENT_NUMBER
    if _claims_other(text, allowed) or not find_phrases(claims).search(text):
        return OUTSIDE_REASON
    if words:
        return UNKNOWN_WORD
    if is_repeated(text, numbers) or (kind == "price_drop" and not is_change_amount(text, numbers)):
        return MISUSED_NUMBER
    return None


def _claims_other(text, allowed):
    return bool(_CLAIMS.search(find_phrases(allowed).sub(" ", text)))
