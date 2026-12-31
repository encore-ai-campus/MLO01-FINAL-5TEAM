"""Bind a confirmed replay boundary to a caller-owned reason publisher."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from .daily_reasons import Day, _utc
from .generation import _parse
from .home_chat import ChatPlan, make_chat_generator


@dataclass(frozen=True, slots=True)
class PublishedDay:
    """The caller confirms publication before passing the original summary."""
    replay_run_id: str
    cutoff: datetime
    summary: str


@dataclass(frozen=True, slots=True)
class DailyCallbacks:
    complete: Callable[[dict], str]
    publish: Callable[..., dict]


def _verify_receipt(day, result, count):
    identity = dict(replay_run_id=day.replay_run_id, cutoff_utc=day.cutoff_utc.isoformat(),
                    generation_version=day.generation_version, source_version=day.source_version)
    if not isinstance(result, dict) or any(result.get(k) != v for k, v in identity.items()):
        raise ValueError("Wrong day or version in publication receipt")
    done, lost = result.get("passed"), result.get("rejected")
    if any(type(x) is not int or x < 0 for x in (result.get("generated"), done, lost)):
        raise ValueError("Invalid publication counts")
    if done + lost != count or result["generated"] != count or type(result.get("published")) is not bool:
        raise ValueError("Incomplete publication")
    if count and (type(result.get("pass_rate")) not in (int, float) or result["pass_rate"] != done / count):
        raise ValueError("Wrong pass rate")
    errors = result.get("rejection_counts")
    if not isinstance(errors, dict) or any(type(v) is not int or v < 0 for v in errors.values()):
        raise ValueError("Invalid rejection counts")
    if sum(errors.values()) != lost:
        raise ValueError("Wrong number of rejections")
    if not isinstance(result.get("available_at"), str):
        raise ValueError("Missing publication timestamp")
    release = datetime.fromisoformat(result["available_at"])
    _utc(release)
    if release < day.cutoff_utc:
        raise ValueError("Publication precedes cutoff")


def publish_day(record: PublishedDay, rows, *, plan: ChatPlan, sources, callbacks: DailyCallbacks):
    """Supply one generation callback. Storage, clock and scheduling stay with the caller."""
    if not isinstance(callbacks, DailyCallbacks) or not callable(callbacks.publish):
        raise ValueError("Missing daily publisher")
    if not isinstance(record, PublishedDay) or not isinstance(plan, ChatPlan):
        raise ValueError("Expected published day, model plan and publisher")
    _utc(record.cutoff)
    day = Day.from_summary(record.replay_run_id, plan.version, record.summary,
                           boundary_time_utc=record.cutoff.isoformat())
    summary = _parse(record.summary)
    if summary.get("replay_run_id", day.replay_run_id) != day.replay_run_id:
        raise ValueError("Wrong replay in daily summary")
    if rows is None or isinstance(rows, (dict, bytes, str)):
        raise ValueError("Expected item rows")
    items = tuple(rows)
    if not items:
        raise ValueError("No daily rows")
    generate = make_chat_generator(day, plan=plan, complete=callbacks.complete)
    result = callbacks.publish(day, items, sources=sources, generate=generate)
    _verify_receipt(day, result, len(items))
    return result
