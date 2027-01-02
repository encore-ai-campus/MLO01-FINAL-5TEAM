"""Fixed evaluation demonstrations. No question bank access or provider calls."""
import json
from unicodedata import normalize

from .generation import _parse
from .situation_prompt import EXAMPLES


def _examples():
    # S31, checked training paraphrase 4. The other three pairs are original examples.
    _, _, text, keys = EXAMPLES[0]
    base = dict(schema_version="interpretation.v1", scope="catalog", sort="relevance",
                references=[], changes=[], categories=[])
    yield {"question": text}, dict(base, intent="situation", categories=list(keys))

    category = dict(field="category", name=None, action="set", operator="eq",
                    value="키보드", upper=None, unit=None)
    yield {"question": "키보드 코너에서 많이 팔린 순서로 펼쳐 줘"}, dict(
        base, intent="filter", changes=[category], sort="sales_desc")

    clear = dict(field="price", name=None, action="clear", operator=None,
                 value=None, upper=None, unit=None)
    yield dict(question="아까 정한 예산 상한만 없애고 정렬은 유지해 줘",
               previous_question="47달러 이하 손목시계를 싼 순으로 나열해 줘"), dict(
        base, intent="follow_up", scope="previous_query", changes=[clear], sort="keep")

    refs = [dict(by="position", position=n, name=None) for n in (4, 7)]
    yield dict(question="목록에서 4번과 7번의 차이를 나란히 비교해 줘",
               previous_question="헤드폰을 판매량 기준으로 열 개만 보여 줘"), dict(
        base, intent="compare", scope="previous_results", references=refs, sort="keep")


def _text_key(text):
    if not isinstance(text, str):
        raise ValueError("Expected a question string")
    key = "".join(c for c in normalize("NFKC", text).casefold() if c.isalnum())
    if not key:
        raise ValueError("Empty question")
    return key


def check_disjoint(rows):
    """Offline guard. Supply the verified questions, never their answers to the model."""
    keys = {_text_key(s) for content, _ in _examples() for s in content.values()}
    for row in rows:
        for field in ("question", "previous_question"):
            if field in row and _text_key(row[field]) in keys:
                raise ValueError("Evaluation question overlaps a demonstration")


def _message(role, value):
    return dict(role=role, content=json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def evaluation_messages(method, kind, messages):
    """Insert the same pairs before the query for offline base and LoRA interpretation."""
    if method not in ("base", "lora") or kind != "interpretation":
        return messages
    if [m.get("role") for m in messages] != ["system", "user"]:
        raise ValueError("Expected one system instruction and one unmodified question")
    content = _parse(messages[-1]["content"])
    if not isinstance(content, dict) or set(content) not in ({"question"}, {"question", "previous_question"}):
        raise ValueError("Only the current and previous question may be supplied")
    check_disjoint([content])
    pairs = []
    for question, answer in _examples():
        pairs.extend((_message("user", question), _message("assistant", answer)))
    return [messages[0], *pairs, messages[-1]]
