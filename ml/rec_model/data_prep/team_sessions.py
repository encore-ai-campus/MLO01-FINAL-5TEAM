"""Preserve canonical team session IDs on normalized recommendation events."""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import replace

from reco.core import Event


def iter_team_events(rows: Iterable[tuple[Event, str]]) -> Iterator[Event]:
    """Read normalized events paired with their canonical session_id in event order."""
    previous_time = None
    for order, (event, session_id) in enumerate(rows):
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError(f'Missing or invalid team session_id for event {event.event_id}')
        if previous_time is not None and event.ts < previous_time:
            raise ValueError('Team events must be in event-time order')
        previous_time = event.ts
        yield replace(event, session=session_id, order=order)


def validate_session_users(session_id: str, events: Sequence[Event]) -> None:
    """A browser session can span login changes; a replay session belongs to one user."""
    users = {event.user for event in events if event.user is not None}
    if len(users) > 1 and not all(event.event_id.startswith(('web:', 'load:')) for event in events):
        raise ValueError(f'Team session_id has events for more than one user: {session_id}')


def prepare_team_sessions(rows: Iterable[tuple[Event, str]]) -> tuple[list[Event], dict[str, list[Event]]]:
    """Return the ordered events and session groups required by training query selection."""
    events = list(iter_team_events(rows))
    sessions: dict[str, list[Event]] = {}
    for event in events:
        sessions.setdefault(event.session, []).append(event)
    for session_id, visit in sessions.items():
        validate_session_users(session_id, visit)
    return events, sessions
