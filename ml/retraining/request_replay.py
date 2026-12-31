"""Shared immutable event prefixes and incremental ML request reconstruction.

Candidate rules stay in the existing ML serving functions. Only event replay and
input evidence bookkeeping are shared across requests here.
"""

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, make_dataclass, replace
from functools import lru_cache
from hashlib import sha256
from itertools import islice
import json
from types import MappingProxyType


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


@lru_cache(maxsize=1)
def frozen_event_type():
    from reco.core import Event
    # Keep the existing field contract without copying its schema into ML code.
    return make_dataclass("FrozenEvent", [(field.name, field.type) for field in fields(Event)],
                          frozen=True, slots=True)


class EventHistory:
    def __init__(self, rows):
        frozen = frozen_event_type()
        self.rows = tuple((event if isinstance(event, frozen) else frozen(**asdict(event)), session)
                          for event, session in rows)
        self.users, self.sessions, self.positions = defaultdict(list), defaultdict(list), {}
        for index, (event, session) in enumerate(self.rows):
            if event.session != session or event.order != index or event.event_id in self.positions:
                raise ValueError("Expected unique, normalized canonical team events")
            if index and event.ts < self.rows[index - 1][0].ts:
                raise ValueError("Team events must be in event-time order")
            self.users[event.user].append(index)
            self.sessions[session].append(index)
            self.positions[event.event_id] = index
        self._hash, self._hashed = sha256(), 0
        self._prefix_hashes = {0: self._hash.hexdigest()}

    def prefix(self, count):
        if type(count) is not int or not 0 < count <= len(self.rows):
            raise ValueError("Missing or invalid exact visible event prefix")
        return EventPrefix(self, count)

    def digest(self, count):
        if count not in self._prefix_hashes:
            if count < self._hashed:
                self._hash, self._hashed = sha256(), 0
            for index in range(self._hashed, count):
                event, session = self.rows[index]
                self._hash.update(canonical([asdict(event), session]) + b"\n")
            self._hashed = count
            self._prefix_hashes[count] = self._hash.hexdigest()
        return self._prefix_hashes[count]

    def indexed_events(self, indexes, count):
        for position in islice(indexes, bisect_left(indexes, count)):
            yield self.rows[position][0]


class EventPrefix(Sequence):
    __slots__ = ("history", "count")

    def __init__(self, history, count):
        self.history, self.count = history, count

    def __len__(self):
        return self.count

    def __iter__(self):
        return islice(self.history.rows, self.count)

    def __getitem__(self, index):
        if isinstance(index, slice):
            start, stop, step = index.indices(self.count)
            if start == 0 and step == 1 and stop:
                return EventPrefix(self.history, stop)
            return [self.history.rows[i] for i in range(start, stop, step)]
        if index < 0:
            index += self.count
        if not 0 <= index < self.count:
            raise IndexError(index)
        return self.history.rows[index]


@dataclass(frozen=True, slots=True)
class SeedInterestBatch:
    """Bind the start of the replay to evidence without changing legacy batch digests."""
    cutoff: int
    available_at: int | float
    seed_input: bool = field(default=True, init=False)


class RequestReplay:
    def __init__(self, history, config):
        self.history, self.config = history, config
        self._position = 0
        self.observed_events = 0
        self._reset()
        self._relations = {}
        self._pair_interest = None

    @contextmanager
    def evaluation_pair(self):
        """Share only prior interest while building both arms from one frozen row."""
        self._pair_interest = {}
        try:
            yield
        finally:
            self._pair_interest = None

    def _reset(self):
        from ml.rec_model.price_policy import PriceState
        self.state = PriceState(self.config)
        self._position = 0

    def _prior_interest(self, position, count, interest_batches, feature_read_at):
        from ml.rec_model.price_inputs.team_training import reconstruct_prior_interest

        pair = self._pair_interest
        if pair is not None:
            # Numeric equality alone could mask an invalid float cutoff or boolean read time.
            batches = tuple((type(b), type(b.cutoff), b.cutoff, type(b.available_at), b.available_at)
                            for b in interest_batches)
            key = (position, count, type(feature_read_at), feature_read_at, batches)
            if key in pair:
                return pair[key]

        anchor = self.history.rows[position][0]
        read_at = anchor.ts if feature_read_at is None else feature_read_at
        history = self.history.indexed_events(self.history.users[anchor.user], count)
        # Only prior interest uses the daily seed. Keep the current session and purchase history intact.
        seed = next((b.cutoff for b in interest_batches if isinstance(b, SeedInterestBatch)), None)
        if seed is not None and any(b.cutoff > seed and b.available_at < read_at for b in interest_batches):
            history = (event for event in history if event.ts >= seed)
        prior = reconstruct_prior_interest(history, anchor, interest_batches=interest_batches,
                                           feature_read_at=feature_read_at)
        if pair is not None:
            prior = replace(prior, items=MappingProxyType(prior.items))
            pair[key] = prior
        return prior

    def prepare(self, prefix, event_id, neighbors, *, browser_purchases, interest_batches, feature_read_at):
        from ml.rec_model.inference import request_team_candidates
        from ml.rec_model.hybrid_replay import attach_context
        from reco.core import DAY
        if prefix.history is not self.history:
            raise ValueError("Request prefix belongs to another event snapshot")
        position = self.history.positions.get(event_id)
        if position is None or position >= prefix.count:
            raise ValueError("Team request is outside its visible event prefix")
        anchor = self.history.rows[position][0]
        if feature_read_at is None and prefix.count != position + 1:
            raise ValueError("Without a read clock the prefix must end at the request event")
        read_at = anchor.ts if feature_read_at is None else feature_read_at
        if prefix[-1][0].ts > read_at:
            raise ValueError("Visible prefix contains a future event")
        if prefix.count < self._position:
            self._reset()
        for index in range(self._position, prefix.count):
            self.state.observe(self.history.rows[index][0])
            self.observed_events += 1
        self._position = prefix.count
        prior = self._prior_interest(position, prefix.count, tuple(interest_batches), feature_read_at)
        current = self.history.indexed_events(self.history.sessions[anchor.session], prefix.count)
        cutoff = prior.as_of - self.config['purchase_exclusion_days'] * DAY
        purchased = ({item for ts, item in self.state.purchases.get(anchor.user, ()) if ts > cutoff}
                     if anchor.user is not None else set())
        query = request_team_candidates(self.state, anchor, neighbors, tuple(self.config['request_weights']),
            prior_interest=prior, current_events=current, user_purchases=purchased,
            browser_purchases=browser_purchases, feature_read_at=feature_read_at)
        attach_context(self.state, anchor, query)
        return prior, query

    def evidence_digest(self, evidence, event_id):
        rows, neighbors = evidence['rows'], evidence['neighbors']
        key = id(neighbors)
        cached = self._relations.get(key)
        if cached is None or cached[0] is not neighbors:
            cached = (neighbors, sha256(canonical(dict(neighbors))).hexdigest())
            self._relations[key] = cached
        body = {"schema": "ml-event-prefix-v2", "event_prefix_sha256": self.history.digest(rows.count),
                "visible_event_count": rows.count, "event_id": event_id, "config": evidence['config'],
                "neighbors_sha256": cached[1], "browser_purchases": evidence['browser_purchases'],
                "interest_batches": [asdict(batch) for batch in evidence['interest_batches']],
                "feature_read_at": evidence.get('feature_read_at')}
        return sha256(canonical(body)).hexdigest()


def reconstruct_many(queries, layout):
    """Validate in replay order, but retain the exact original model fitting order."""
    from ml.retraining.recommendation_stages import reconstructed_query
    queries = list(queries)
    groups, output = defaultdict(list), [None] * len(queries)
    for index, query in enumerate(queries):
        rows = query.get('team_input', {}).get('rows')
        if isinstance(rows, EventPrefix):
            groups[(id(rows.history), canonical(query['team_input']['config']))].append((index, query))
        else:
            output[index] = reconstructed_query(query, layout)
    for group in groups.values():
        first = group[0][1]['team_input']
        replay = RequestReplay(first['rows'].history, first['config'])
        for index, query in sorted(group, key=lambda pair: pair[1]['team_input']['rows'].count):
            output[index] = reconstructed_query(query, layout, replay=replay)
    return output


def _shared_replay(replays, query):
    evidence = query.get('team_input', {})
    rows = evidence.get('rows')
    if not isinstance(rows, EventPrefix):
        return None
    key = id(rows.history), canonical(evidence['config'])
    if key not in replays:
        replays[key] = RequestReplay(rows.history, evidence['config'])
    return replays[key]


# What the ranker, its input checks and its digest read. Everything else is dropped after comparison.
FIT_FIELDS = ("request_id", "event_id", "session_id", "user", "as_of", "truth_final_at", "truth", "items", "features",
              "feature_names", "price_policy", "retriever_version", "retriever_ready_at",
              "last_raw_session_event_utc", "team_input_sha256", "team_input_digest_version")


def reconstruct_fit_rows(rows, layout):
    """Verify one fitted request at a time and keep only FIT_FIELDS of it."""
    from ml.retraining.recommendation_stages import reconstructed_query
    replays, partitions = {}, {"training": [], "validation": []}
    for split, index, query in rows:
        checked = reconstructed_query(query, layout, replay=_shared_replay(replays, query))
        partitions[split].append((index, {name: checked[name] for name in FIT_FIELDS if name in checked}))
        del query, checked
    # Rows arrive in replay order; fitting keeps the exact export order.
    return tuple([query for _, query in sorted(partitions[split], key=lambda pair: pair[0])]
                 for split in ("training", "validation"))


def reconstruct_pairs(pairs, layout):
    """Verify one evaluation pair at a time, preserving export and arm order."""
    from ml.retraining.recommendation_stages import reconstructed_query
    replays = {}
    for pair in pairs:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError("Expected a baseline/candidate evaluation pair")
        checked = []
        for query in pair:
            checked.append(reconstructed_query(query, layout, replay=_shared_replay(replays, query)))
        yield tuple(checked)
