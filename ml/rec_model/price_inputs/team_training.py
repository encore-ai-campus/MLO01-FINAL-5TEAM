"""Reconstruct a team recommendation request from ordered offline events."""

from dataclasses import dataclass

from ml.rec_model.candidates.team_prior_interest import PriorSessionItem, TeamPriorInterest, is_utc_seconds
from reco.core import DAY
from ml.rec_model.data_prep.team_sessions import iter_team_events
from ml.rec_model.inference import request_team_candidates
from ml.rec_model.price_policy import PriceState
from libs.features.recommendation_interest import reconstruct_interest, seconds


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

    rows = [dict(user_id=e.user, product_id=e.item, event_type=('view','cart','purchase')[e.action],
                 at=e.ts, session_id=e.session, partition=0, offset=e.order)
            for e in history if feature_read_at is not None or e.order < request.order]
    products = reconstruct_interest(rows, user_id=request.user, session_id=request.session,
                                    cutoff=cutoff, read_at=read_at)
    return TeamPriorInterest(request.event_id, request.user, request.session, read_at,
        {int(p['product_id']): PriorSessionItem(v['views'], v['carted'], seconds(v['event_time_utc']))
         for p in products if (v := p['previous_sessions']) is not None})


def prepare_team_training_request(rows, event_id, config, neighbors, *, browser_purchases,
                                  interest_batches, feature_read_at=None, category_reference=None):
    """Without a read clock stop at the action. For a home read, supply its visible row prefix."""
    state = PriceState(config, category_reference)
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
            if feature_read_at is None:
                break
    if request is None:
        raise ValueError(f'Team training request was not found at the feature read time: {event_id}')
    return prepare_team_training_context(state, history, request, neighbors,
        browser_purchases=browser_purchases, interest_batches=interest_batches,
        feature_read_at=feature_read_at)


def prepare_team_training_context(state, history, request, neighbors, *, browser_purchases,
                                  interest_batches, feature_read_at=None):
    """Use the same candidate builder for streaming handoff and request reconstruction."""
    config = state.c
    prior = reconstruct_prior_interest(history, request, interest_batches=interest_batches,
                                       feature_read_at=feature_read_at)
    current = [event for event in history if event.session == request.session]
    cutoff = prior.as_of - config['purchase_exclusion_days'] * DAY
    purchased = {event.item for event in history if request.user is not None and event.user == request.user
                 and event.action == 2 and event.ts > cutoff}
    query = request_team_candidates(state, request, neighbors, tuple(config['request_weights']),
                                    prior_interest=prior, current_events=current, feature_read_at=feature_read_at,
                                    user_purchases=purchased, browser_purchases=browser_purchases)
    return prior, query
