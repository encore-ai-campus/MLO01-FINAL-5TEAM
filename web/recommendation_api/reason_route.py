"""Only offline evaluation can select an interpreter."""
from contextvars import ContextVar

evaluation = ContextVar("chat_evaluation", default=None)
request_id = ContextVar("chat_request_id", default=None)


def route(method, connected):
    if method is None:
        return False, connected
    if method == "rule":
        return False, False
    if method not in ("base", "lora") or not connected:
        raise ValueError("Evaluation needs an explicit model endpoint")
    return True, True


def current():
    sample = evaluation.get()
    return sample["method"] if sample else None
