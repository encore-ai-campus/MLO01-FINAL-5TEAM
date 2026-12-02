"""Bind one serving request to its supplied session, prior interests and purchases."""

from dataclasses import dataclass, replace

from ml.rec_model.data_prep.team_sessions import validate_session_users


@dataclass(frozen=True, slots=True)
class InterestAction:
    item: int
    ts: int
    action: int


def purchase_ids(values):
    """Map team string product IDs to the numeric catalog used by this model."""
    if values is None or isinstance(values, (str, bytes)):
        raise ValueError('A collection of purchased product IDs is required')
    result = set()
    for value in values:
        if type(value) is int:
            result.add(value)
        elif isinstance(value, str) and value.isascii() and value.isdecimal():
            result.add(int(value))
        else:
            raise ValueError('Purchased product IDs must be numeric catalog IDs')
    return result


class TeamCandidateState:
    def __init__(self, state, request, prior_interest, current_events, user_purchases, browser_purchases):
        current = tuple(current_events)
        if (not current or current[-1] != request
                or any(e.session != request.session for e in current)
                or len({e.event_id for e in current}) != len(current)
                or any((a.ts, a.order) >= (b.ts, b.order) for a, b in zip(current, current[1:]))):
            raise ValueError('Current session events must end at this request in event order')
        validate_session_users(request.session, current)
        user_purchases = purchase_ids(user_purchases)
        if request.user is None and user_purchases:
            raise ValueError('Anonymous requests cannot include user purchases')
        self.c = state.c
        self.metadata = state.metadata
        self.popularity = state.popularity
        self.popular = state.popular
        self.current = current
        # The generator uses its event clock for elapsed time, gaps and CF decay.
        # Keep the observed event (and its original timestamp) in current history.
        self.scoring_event = replace(request, ts=prior_interest.as_of)
        self.excluded = user_purchases | purchase_ids(browser_purchases)
        if request.action == 0:
            self.excluded.add(request.item)
        elif request.action == 2:
            # A home read can precede the purchase-history refresh for the whole cart.
            self.excluded.update(event.item for event in current if event.action == 2)
        # generate() uses the strongest interest and the most recent time for
        # each seed. A prior cart remains the strongest signal after a later view.
        history = [InterestAction(item, interest.last_seen, int(interest.carted))
                   for item, interest in prior_interest.items.items() if item in self.metadata]
        self.history = sorted([*history, *current], key=lambda action: action.ts)

    def context(self, event):
        if event != self.scoring_event:
            raise ValueError('Candidate state is bound to a different request')
        return self.history, self.current, self.excluded
