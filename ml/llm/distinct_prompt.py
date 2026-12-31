"""Unmeasured situation prompt variant. Never edit or deduplicate a model reply."""
from .focused_prompt import direct_messages


def distinct_messages(catalog_bytes, question):
    """Keep the same reviewed examples and change only the last instruction."""
    messages = direct_messages(catalog_bytes, question)
    messages[-1]["content"] += (
        "\n답하기 전에 필요한 물건을 용도별로 확인하세요. "
        "서로 다른 필수품이 여럿이면 각각에 맞는 키를 하나씩 고르세요. "
        "이미 고른 키는 반복하지 마세요. 더 필요한 물건이 없으면 배열을 끝내세요."
    )
    return messages
