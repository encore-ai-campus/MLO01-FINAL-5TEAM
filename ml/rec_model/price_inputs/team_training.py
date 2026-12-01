"""Reconstruct a team recommendation request from ordered offline events."""

from dataclasses import dataclass

from reco.prior_interest import MIN_VIEWS
from ml.rec_model.candidates.team_prior_interest import PriorSessionItem, TeamPriorInterest, is_utc_seconds
from reco.core import DAY
from ml.rec_model.data_prep.team_sessions import iter_team_events
from ml.rec_model.inference import request_team_candidates
from ml.rec_model.price_policy import PriceState


def _summarize_interest(events):
    items = {}
    for event in events:
        previous = items.get(event.item, PriorSessionItem(0, False, event.ts))
        items[event.item] = PriorSessionItem(
            previous.view_count + int(event.action == 0),
            previous.carted or event.action == 1,
            event.ts,
        )
    return items


@dataclass(frozen=True, slots=True)
class InterestBatch:
    """UTC seconds for daily coverage (exclusive) and publication on the replay clock."""

    cutoff: int
    available_at: int | float


def reconstruct_prior_interest(history, request, *, interest_batches, feature_read_at=None):
    """Use ordered history through the action, or rows visible in an explicit feature read."""
    read_at = request.ts if feature_read_at is None else feature_read_at
    if not is_utc_seconds(read_at) or read_at < request.ts:
        raise ValueError('Feature read time must be at or after the request event')
    cutoff = None
    for batch in interest_batches:
        if (type(batch.cutoff) is not int or batch.cutoff % DAY
                or not is_utc_seconds(batch.available_at) or batch.available_at < batch.cutoff):
            raise ValueError('Invalid interest batch cutoff or publication time')
        if batch.available_at < read_at and (cutoff is None or batch.cutoff > cutoff):
            cutoff = batch.cutoff

    yesterday = read_at // DAY * DAY - DAY
    batched, live = [], []
    if request.user is not None:
        for event in history:
            if (event.user != request.user or event.action not in (0, 1) or event.ts > read_at
                    or (feature_read_at is None and event.order >= request.order)):
                continue
            if cutoff is not None and cutoff - 7 * DAY <= event.ts < cutoff:
                batched.append(event)
            elif event.ts >= yesterday and (cutoff is None or event.ts >= cutoff):
                if event.session != request.session:
                    live.append(event)

    totals = _summarize_interest(batched)
    # Input rows are ordered by UTC time, partition and offset, including ties.
    last_order = {event.item: event.order for event in batched}
    latest = sorted(totals, key=lambda item: (-totals[item].last_seen, -last_order[item], item))
    extra = [item for item in latest[20:] if totals[item].carted or totals[item].view_count >= MIN_VIEWS][:10]
    selected = set(latest[:20] + extra)
    retained = [event for event in batched if event.item in selected and event.session != request.session]
    return TeamPriorInterest(request.event_id, request.user, request.session, read_at,
                             _summarize_interest([*retained, *live]))


def prepare_team_training_request(rows, event_id, config, neighbors, *, browser_purchases,
                                  interest_batches, feature_read_at=None):
    """Without a read clock stop at the action. For a home read, supply its visible row prefix."""
    state = PriceState(config)
    history = []
    request = None
    if feature_read_at is not None and not is_utc_seconds(feature_read_at):
        raise ValueError('Feature read time must be UTC seconds')
    for event in iter_team_events(rows):
        if feature_read_at is not None and event.ts > feature_read_at:
            break
        state.observe(event)
        history.append(event)
        if event.event_id == event_id:
            request = event
            if event.action not in (0, 1):
                raise ValueError('Recommendation training requests must be view or cart events')
            if feature_read_at is None:
                break
    if request is None:
        raise ValueError(f'Team training request was not found at the feature read time: {event_id}')
    prior = reconstruct_prior_interest(history, request, interest_batches=interest_batches,
                                       feature_read_at=feature_read_at)
    current = [event for event in history if event.session == request.session]
    cutoff = prior.as_of - config['purchase_exclusion_days'] * DAY
    purchased = {event.item for event in history if request.user is not None and event.user == request.user
                 and event.action == 2 and event.ts > cutoff}
    query = request_team_candidates(state, request, neighbors, tuple(config['request_weights']),
                                    prior_interest=prior, current_events=current, feature_read_at=prior.as_of,
                                    user_purchases=purchased, browser_purchases=browser_purchases)
    return prior, query
