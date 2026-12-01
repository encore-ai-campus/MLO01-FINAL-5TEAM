"""Candidate supplementation from the team's already-filtered prior sessions."""

from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite

from reco.core import generate
from reco.prior_interest import MIN_VIEWS


@dataclass(frozen=True, slots=True)
class PriorSessionItem:
    view_count: int
    carted: bool
    last_seen: int | float


@dataclass(frozen=True, slots=True)
class TeamPriorInterest:
    """Normalized model input for one request, supplied after session exclusion."""

    event_id: str
    user: int | str | None
    session_id: str
    as_of: int | float
    items: Mapping[int, PriorSessionItem]


def is_utc_seconds(value):
    return type(value) in (int, float) and isfinite(value)


def validate_aggregate(event, aggregate, feature_read_at):
    if (not is_utc_seconds(feature_read_at) or feature_read_at < event.ts
            or not is_utc_seconds(aggregate.as_of) or aggregate.as_of != feature_read_at
            or not event.session or (aggregate.event_id, aggregate.user, aggregate.session_id) != (
                event.event_id, event.user, event.session)):
        raise ValueError('Prior session aggregate must match the recommendation request')

    if event.user is None and aggregate.items:
        raise ValueError('Anonymous requests cannot include user prior interest')
    for item, interest in aggregate.items.items():
        if (type(item) is not int or not isinstance(interest, PriorSessionItem)
                or type(interest.view_count) is not int or interest.view_count < 0
                or type(interest.carted) is not bool
                or not is_utc_seconds(interest.last_seen) or interest.last_seen > feature_read_at):
            raise ValueError(f'Invalid point-in-time prior interest for item {item}')


def supplement_team_prior_interest(state, event, neighbors, weights, baseline, limit, aggregate):
    unavailable = set(baseline['items']) | baseline['excluded'] | {event.item}
    eligible = []
    for item, interest in aggregate.items.items():
        if (item not in unavailable and item in state.metadata
                and (interest.carted or interest.view_count >= MIN_VIEWS)):
            eligible.append(item)

    eligible.sort(key=lambda item: (not aggregate.items[item].carted, -aggregate.items[item].last_seen, item))
    additions = eligible[:limit]
    if not additions:
        return baseline
    return generate(state, event, neighbors, weights, prior_interest_candidates=additions)
