"""Candidate supplementation from the team's already-filtered prior sessions."""

from collections.abc import Mapping
from dataclasses import dataclass

from reco.core import generate
from reco.prior_interest import MIN_VIEWS


@dataclass(frozen=True, slots=True)
class PriorSessionItem:
    view_count: int
    carted: bool
    last_seen: int


@dataclass(frozen=True, slots=True)
class TeamPriorInterest:
    """Normalized model input for one request, supplied after session exclusion."""

    event_id: str
    user: int | str | None
    session_id: str
    as_of: int
    items: Mapping[int, PriorSessionItem]


def validate_aggregate(event, aggregate):
    if not event.session or (aggregate.event_id, aggregate.user, aggregate.session_id, aggregate.as_of) != (
            event.event_id, event.user, event.session, event.ts):
        raise ValueError('Prior session aggregate must match the recommendation request')

    if event.user is None and aggregate.items:
        raise ValueError('Anonymous requests cannot include user prior interest')
    for item, interest in aggregate.items.items():
        if (type(item) is not int or not isinstance(interest, PriorSessionItem)
                or type(interest.view_count) is not int or interest.view_count < 0
                or type(interest.carted) is not bool
                or type(interest.last_seen) is not int or interest.last_seen > event.ts):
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
