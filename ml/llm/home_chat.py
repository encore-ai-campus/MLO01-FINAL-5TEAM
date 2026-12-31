"""Send only shared, verified reason terms through a caller-owned chat transport."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from math import isfinite
import re
from typing import Callable

from libs.llm.reason_check import MAX_LENGTH, REASONS

from .daily_reasons import Day, _text
from .generation import _parse
from .home_reasons import DailySources, HomeResult, ReasonPrompt, prepare_home_reasons


_SYSTEM = (
    f"홈 추천 카드에 쓸 자연스러운 한국어 한 문장을 완성하세요. 빈칸과 공백을 포함해 {MAX_LENGTH}자 이내입니다. "
    "claims 중 한 구절을 그대로 사용하고, extras에 없는 수식어나 이름은 만들지 마세요. "
    "숫자는 numbers에 있는 표현만 한 번 쓸 수 있습니다. 단어만 나열하지 말고 존댓말로 끝내세요. "
    "따옴표, 제목, 설명 없이 문장만 출력하세요. "
)
GUIDANCE = {
    "viewed_brand": "자주 본 것을 뜻하는 구절 뒤에 {브랜드}를 그대로 한 번 넣고 상품이에요로 끝내세요.",
    "viewed_category": "형식은 [claims의 한 구절] {카테고리} 상품이에요. 빈칸인 {카테고리}는 한 번만 쓰세요.",
    "co_purchase": "방금 보신 상품과 함께 구매한 관계를 나타내고 상품이에요로 끝내세요.",
    "view_to_purchase": "본 뒤 많이 산다는 의미의 구절 다음에 상품이에요를 붙이세요. 비율은 생략하세요.",
    "low_price": "같은 종류 안에서 가격이 낮은 편이라는 뜻으로 쓰세요.",
    "price_drop": "숫자 없이 claims에서 가격이 주어이고 요로 끝나는 문장을 하나 고르세요.",
}


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True, slots=True)
class ChatPlan:
    """The caller pins the serving image, base weights and runtime in deployment."""
    model: str
    deployment: str
    max_tokens: int
    temperature: float

    def __post_init__(self):
        _text(self.model)
        _text(self.deployment)
        if type(self.max_tokens) is not int or self.max_tokens < 1:
            raise ValueError("Expected positive output token limit")
        t = self.temperature
        if type(t) not in (int, float) or not 0 <= t <= 2 or not isfinite(t):
            raise ValueError("Invalid generation temperature")

    @property
    def version(self) -> str:
        fields = dict(format="home-template.v1", enable_thinking=False, plan=asdict(self), system=_SYSTEM, reasons=REASONS)
        return sha256(_encode(fields | {"guidance": GUIDANCE}).encode("utf-8")).hexdigest()

    def _request(self, prompt: ReasonPrompt):
        system = _SYSTEM + GUIDANCE[prompt.kind]
        messages = [dict(role="system", content=system), dict(role="user", content=_encode(asdict(prompt)))]
        return dict(model=self.model, messages=messages, temperature=self.temperature,
                    max_tokens=self.max_tokens, stream=False, n=1, chat_template_kwargs={"enable_thinking": False})


def _content(choice):
    if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
        raise ValueError("Unfinished generation")
    if type(choice.get("index")) is not int or choice["index"] != 0:
        raise ValueError("Unexpected choice index")
    msg = choice.get("message")
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        raise ValueError("Missing assistant message")
    if any(msg.get(key) for key in ("tool_calls", "function_call", "refusal")):
        raise ValueError("Expected only a reason sentence")
    text = msg.get("content")
    if not isinstance(text, str):
        raise ValueError("Missing message content")
    return text


def _response(raw, model, seen):
    packet = _parse(raw)
    if not isinstance(packet, dict) or packet.get("object") != "chat.completion" or "error" in packet:
        raise ValueError("Invalid chat response")
    if packet.get("model") != model:
        raise ValueError("Different generation model")
    key = packet.get("id")
    _text(key)
    if key in seen:
        raise ValueError("Repeated chat response")
    seen.add(key)
    choices = packet.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("Expected one completion")
    return _content(choices[0])


def _check_prompt(prompt):
    if type(prompt) is not ReasonPrompt or prompt.kind not in REASONS:
        raise ValueError("Expected a verified reason prompt")
    if (prompt.claims, prompt.extras) != REASONS[prompt.kind]:
        raise ValueError("Unexpected reason terms")
    if prompt.numbers == ():
        return
    pattern = {"price_drop": r"[0-9]+(?:\.[0-9]+)?[원%]", "view_to_purchase": r"(?:[1-9][0-9]?|100)%"}
    if prompt.kind not in pattern or type(prompt.numbers) is not tuple or len(prompt.numbers) != 1:
        raise ValueError("Unexpected reason numbers")
    if type(prompt.numbers[0]) is not str or not re.fullmatch(pattern[prompt.kind], prompt.numbers[0]):
        raise ValueError("Unexpected number format")


def make_chat_generator(day: Day, *, plan: ChatPlan,
                        complete: Callable[[dict], str]) -> Callable[[ReasonPrompt], str]:
    """Make a single-batch callback for prepare_home_reasons. Text still needs its evidence check."""
    if not isinstance(plan, ChatPlan) or not isinstance(day, Day) or day.generation_version != plan.version:
        raise ValueError("Model or template version differs from the selected day")
    if not callable(complete):
        raise ValueError("Expected a chat transport")
    seen = set()

    def generate(prompt: ReasonPrompt) -> str:
        _check_prompt(prompt)
        return _response(complete(plan._request(prompt)), plan.model, seen)

    return generate


def prepare_chat_reasons(day: Day, rows, *, plan: ChatPlan, sources: DailySources,
                         complete: Callable[[dict], str]) -> HomeResult:
    """complete returns the raw successful response body or raises on transport failure."""
    generate = make_chat_generator(day, plan=plan, complete=complete)
    return prepare_home_reasons(day, rows, generate=generate, sources=sources)
