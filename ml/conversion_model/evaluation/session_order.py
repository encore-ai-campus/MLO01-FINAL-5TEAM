"""Chronological evaluation order with a session sequence for tied source events."""

from datetime import datetime, timedelta


def ordered_predictions(rows, *, session_field, source_field):
    keys = []
    for row in rows:
        timestamp = datetime.fromisoformat(row['event_time_utc'])
        if timestamp.utcoffset() != timedelta(0):
            raise ValueError('Expected event_time_utc to be in UTC')
        source = row[source_field]
        if type(source) is not int or source < 0:
            raise ValueError('Expected a nonnegative integer source sequence')
        seq = row.get('seq')
        if 'seq' in row and (type(seq) is not int or seq < 1):
            raise ValueError('Expected a positive integer session seq')
        keys.append((timestamp, source, seq or 0))

    indices = sorted(range(len(rows)), key=keys.__getitem__)
    previous, last_seq = {}, {}
    for index in indices:
        session = rows[index][session_field]
        timestamp, source, seq = keys[index]
        # Missing seq sorts first; a second row at that source key makes the tie ambiguous.
        if previous.get(session) == (timestamp, source, 0):
            raise ValueError(f'Ambiguous prediction order in session {session}')
        if seq and seq <= last_seq.get(session, 0):
            raise ValueError(f'Duplicate or reversed session seq in session {session}')
        if seq:
            last_seq[session] = seq
        previous[session] = (timestamp, source, seq)
    return indices
