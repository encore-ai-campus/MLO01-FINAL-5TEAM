"""Reconstruct a team recommendation request from ordered offline events."""

from reco.prior_interest import MIN_VIEWS
from ml.rec_model.candidates.team_prior_interest import PriorSessionItem, TeamPriorInterest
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


def reconstruct_prior_interest(history, request):
    """Compute prior-session interest from events before the request in source order."""
    if request.user is None:
        return TeamPriorInterest(request.event_id, None, request.session, request.ts, {})
    day = request.ts // DAY * DAY
    prior_days = []
    today = []
    for event in history:
        if (event.user != request.user or event.action not in (0, 1)
                or event.order >= request.order or not day - 7 * DAY <= event.ts <= request.ts):
            continue
        if event.ts < day:
            prior_days.append(event)
        else:
            today.append(event)

    totals = _summarize_interest(prior_days)
    latest = sorted(totals, key=lambda item: (-totals[item].last_seen, item))
    extra = [item for item in latest[20:] if totals[item].carted or totals[item].view_count >= MIN_VIEWS][:10]
    selected = set(latest[:20] + extra)
    retained = [event for event in prior_days if event.item in selected and event.session != request.session]
    retained.extend(event for event in today if event.session != request.session)
    return TeamPriorInterest(request.event_id, request.user, request.session, request.ts,
                             _summarize_interest(retained))


def prepare_team_training_request(rows, event_id, config, neighbors, *, browser_purchases):
    """Build one offline query without fitting or accessing activity after the request."""
    state = PriceState(config)
    history = []
    for event in iter_team_events(rows):
        state.observe(event)
        if event.event_id == event_id:
            if event.action not in (0, 1):
                raise ValueError('Recommendation training requests must be view or cart events')
            prior_interest = reconstruct_prior_interest(history, event)
            current = [e for e in history if e.session == event.session] + [event]
            cutoff = event.ts - config['purchase_exclusion_days'] * DAY
            purchased = {e.item for e in history if event.user is not None and e.user == event.user
                         and e.action == 2 and e.ts > cutoff}
            query = request_team_candidates(state, event, neighbors, tuple(config['request_weights']),
                                            prior_interest=prior_interest, current_events=current,
                                            user_purchases=purchased, browser_purchases=browser_purchases)
            return prior_interest, query
        history.append(event)
    raise ValueError(f'Team training request was not found: {event_id}')
