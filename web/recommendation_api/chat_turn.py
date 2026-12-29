"""Apply already schema-validated interpretation.v1 changes to one chat session."""
from dataclasses import dataclass, replace

from chat_conditions import resolve_attribute


@dataclass(frozen=True)
class Search:
    conditions: tuple = ()
    sort: str = "relevance"
    restrict_to: tuple | None = None
    displayed: tuple = ()
    groups: tuple = ()


def _update(conditions, change):
    field = change["field"]
    action = change["action"]
    key = field, change["name"]
    item = (*key, change["operator"], change["value"], change["upper"], change["unit"])
    if action in ("clear", "set"):
        conditions = tuple(c for c in conditions if c[:2] != key)
    if action == "remove":
        if item not in conditions:
            raise ValueError("제거할 조건을 확인해 주세요.")
        return tuple(c for c in conditions if c != item)
    if action == "clear" or item in conditions:
        return conditions
    return (*conditions, item)


def _ground(change, question, vocabulary):
    if change["field"] != "attribute":
        return change
    candidates, allowed = vocabulary
    label = resolve_attribute(question, candidates, allowed)
    if not label or change["action"] not in ("set", "add") or change["operator"] != "eq":
        raise ValueError("어떤 상품 속성을 원하시나요?")
    name, value = label.split("=", 1)
    return dict(change, name=name, value=value, upper=None, unit=None)


class Conversation:
    """One instance per browser session, never a shared singleton."""

    def __init__(self):
        self.end()

    def end(self):
        self.search = None
        self.shown = []
        self.viewed = None
        self.history = None
        self._identity = None

    def record_display(self, products):
        if self.search is None:
            raise ValueError("검색을 먼저 진행해 주세요.")
        self.search = replace(self.search, displayed=tuple(products))

    def _base(self, scope):
        if scope == "catalog":
            return Search()
        if self.search is None:
            raise ValueError("다시 찾을 상품을 알려 주세요.")
        if scope == "previous_results":
            if not self.search.displayed:
                raise ValueError("직전 결과가 없습니다.")
            return replace(self.search, restrict_to=self.search.displayed)
        if scope != "previous_query":
            raise ValueError("검색 범위를 확인해 주세요.")
        return self.search

    def apply(self, question, turn, vocabulary=((), ())):
        """Commit only after every condition is grounded. Return no stale results."""
        if turn["schema_version"] != "interpretation.v1" or turn["intent"] not in ("filter", "follow_up"):
            raise ValueError("조건 검색과 이어서 찾기만 지원합니다.")
        if turn["references"]:
            raise ValueError("기준 상품과 가격을 확인해 주세요.")
        base = self._base(turn["scope"])
        conditions = base.conditions
        for change in turn["changes"]:
            conditions = _update(conditions, _ground(change, question, vocabulary))
        order = base.sort if turn["sort"] == "keep" else turn["sort"]
        self.search = Search(conditions, order, base.restrict_to)
        return self.search
