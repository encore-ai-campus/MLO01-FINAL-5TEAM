"""Exercise common readers on serialized Redis rows, without a running service."""
import base64
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest

from data06 import online_features as common
from data06.online_features.interest_storage import encode_items
import online_features as web
import online_session
from serving_tasks import PersonalizationSkipped


RUN = "common-reader-205"
USER = "web-7"
SESSION = "session-current"
BROWSER = "web-browser-205"
AT = "2019-11-18T00:10:00Z"
INTEREST_KEY = "rec:feat:interest:v1"
USER_INTEREST_KEY = f"rec:feat:user:{USER}:interest7d"


class StoredRows:
    """In-memory transport retaining the same hash/list/string shapes as Redis."""
    def __init__(self, db=0):
        self.connection_pool = SimpleNamespace(connection_kwargs={"db": db})
        self.hashes, self.lists, self.strings = {}, {}, {}
        self.lookups = []

    def read(self, command, args):
        self.lookups.append((command, *args))
        if command == "info":
            return {"run_id": "redis-current"}
        key = args[0]
        if command == "hgetall":
            return dict(self.hashes.get(key, {}))
        if command == "hget":
            return self.hashes.get(key, {}).get(args[1])
        if command == "hmget":
            return [self.hashes.get(key, {}).get(field) for field in args[1:]]
        if command == "get":
            return self.strings.get(key)
        if command == "lrange":
            start, end = args[1:]
            return self.lists.get(key, [])[start:None if end == -1 else end + 1]
        raise AssertionError(f"Unexpected Redis command: {command}")

    async def hgetall(self, key):
        return self.read("hgetall", (key,))

    def pipeline(self, transaction=True):
        store = self

        class Pipeline:
            def __init__(self):
                self.commands = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def watch(self, *keys):
                return None

            def multi(self):
                return None

            def __getattr__(self, name):
                if name not in {"info", "hgetall", "hget", "hmget", "get", "lrange"}:
                    raise AttributeError(name)

                def append(*args):
                    self.commands.append((name, args))
                    return self
                return append

            async def execute(self):
                return [store.read(command, args) for command, args in self.commands]

        return Pipeline()


def contribution(views, *, carted=False, at="2019-11-17T23:59:00.000000+00:00", offset="4"):
    return {
        "views": views, "carted": carted, "event_type": "cart" if carted else "view",
        "event_time_utc": at, "order": [at, 0, offset],
    }


def interest_item(*, closed=False):
    current = contribution(2)
    previous = contribution(3, carted=True, at="2019-11-17T23:58:00.000000+00:00", offset="3")
    if closed:
        return {"product_id": "200", **{key: value for key, value in previous.items() if key != "order"},
                "portions": {"": previous}}
    return {
        "product_id": "100", **{key: value for key, value in current.items() if key != "order"},
        "views": 5, "carted": True, "portions": {SESSION: current, "previous-session": previous},
    }


def fixture(*, compressed=False, closed=False, db=0):
    store = StoredRows(db)
    revision = f"{RUN}:0:5"
    store.hashes["rec:redis:recovered"] = {
        "redis_run_id": "redis-current", "checked_at": "2026-12-04T01:02:03Z",
        "replay_run_id": RUN if db == 0 else "",
    }
    store.hashes[f"rec:feat:current_session:{BROWSER}"] = {
        "session_id": SESSION, "processed_position": revision, "last_accepted_at": AT, "purchased": "0",
    }
    store.hashes[f"rec:feat:session:{SESSION}"] = {
        "features": json.dumps({"session_start_event_id": SESSION, "last_event_id": SESSION, "event_count": 1}),
        "as_of": AT, "available_at": AT, "feature_revision": revision, "run_id": RUN,
    }
    store.lists[f"rec:feat:session:{SESSION}:recent"] = ["100"]
    store.lists[f"rec:feat:session:{SESSION}:events"] = [json.dumps({
        "event_id": SESSION, "product_id": "100", "event_type": "view", "occurred_at": AT,
        "user_id": USER, "session_id": SESSION, "raw_session_id": BROWSER,
    })]
    store.hashes[INTEREST_KEY] = {
        "_generation": "current", "_as_of": "2019-11-18T00:00:00Z", "_available_at": "2019-11-18T00:01:00Z",
    }
    items = [interest_item(closed=closed)]
    stored = encode_items(items) if compressed else items
    store.strings[USER_INTEREST_KEY] = json.dumps({"1": {"current": stored}})
    if not closed:
        today = contribution(1, at=AT, offset="5")
        store.hashes[f"rec:feat:user:{USER}:interest_day:2019-11-18"] = {
            "state": json.dumps({"products": {"100": {SESSION: today}}}),
            "revision": "7", "run_id": RUN, f"pos:{RUN}:0": "5",
        }
    return store


def request_payload(store):
    run = RUN if store.connection_pool.connection_kwargs["db"] == 0 else None
    request = SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(
        online_stores={store.connection_pool.connection_kwargs["db"]: store},
        feature_definition_version="1", request_timeout=1,
    )))
    payload = {
        "raw_session_id": BROWSER, "user_id": USER, "pending": False,
        "last_action_position": {"run_id": run, "partition": 0, "offset": 5},
        "replay_status": "replaying" if run else "no_replay", "replay_run_id": run, "replay_at": AT,
    }
    return request, payload


async def read(reader, store):
    run = RUN if store.connection_pool.connection_kwargs["db"] == 0 else None
    return await reader(store, SESSION, USER, "1", AT, replay_run_id=run, raw_session_id=BROWSER)


class CommonOnlineFeatureTests(unittest.IsolatedAsyncioTestCase):
    async def test_stored_legacy_and_encoded_interest_preserve_current_prior_and_today_portions(self):
        results = []
        for compressed in (False, True):
            store = fixture(compressed=compressed)
            common_result = await read(common.read_session_features, store)
            web_result = await read(web.read_session_features, store)
            self.assertEqual(web_result, common_result)
            row, = web_result["interest_products"]
            self.assertEqual(row["current_session"]["views"], 3)
            self.assertFalse(row["current_session"]["carted"])
            self.assertEqual(row["previous_sessions"]["views"], 3)
            self.assertTrue(row["previous_sessions"]["carted"])
            self.assertEqual(web_result["today_interest"]["revisions"], {"2019-11-18": {"run_id": RUN, "revision": 7}})
            results.append(web_result)
        self.assertEqual(results[0], results[1])

    async def test_closed_owner_compaction_preserves_the_public_interest_split(self):
        legacy = await read(web.read_session_features, fixture(closed=True))
        compressed = await read(web.read_session_features, fixture(compressed=True, closed=True))
        self.assertEqual(legacy["interest_products"], compressed["interest_products"])
        row, = compressed["interest_products"]
        self.assertIsNone(row["current_session"])
        self.assertEqual(row["previous_sessions"]["views"], 3)
        self.assertTrue(row["previous_sessions"]["carted"])

    async def test_unpublished_generation_reads_previous_encoded_generation(self):
        store = fixture(compressed=True)
        store.hashes[INTEREST_KEY + ":previous"] = dict(store.hashes[INTEREST_KEY])
        store.hashes[INTEREST_KEY].update(_generation="not-yet-visible", _available_at=AT)
        slots = json.loads(store.strings[USER_INTEREST_KEY])
        slots["1"]["not-yet-visible"] = {"encoding": "unknown", "data": "invalid future snapshot"}
        store.strings[USER_INTEREST_KEY] = json.dumps(slots)
        actual = await read(web.read_session_features, store)
        expected = await read(common.read_session_features, fixture(compressed=True))
        self.assertEqual(actual, expected)
        self.assertEqual(actual["recent_interest"]["available_at"], "2019-11-18T00:01:00Z")

    async def test_user_absent_from_visible_generation_does_not_reappear_from_previous(self):
        store = fixture(compressed=True)
        store.hashes[INTEREST_KEY + ":previous"] = dict(store.hashes[INTEREST_KEY])
        store.hashes[INTEREST_KEY]["_generation"] = "new-visible-without-user"
        result = await read(web.read_session_features, store)
        self.assertIsNone(result["recent_interest"])
        row, = result["interest_products"]
        self.assertIsNone(row["previous_sessions"])
        self.assertEqual(row["current_session"]["views"], 1)

    async def test_corrupt_compression_skips_personalization_and_recovers_on_next_read(self):
        store = fixture(compressed=True)
        healthy = store.strings[USER_INTEREST_KEY]
        corrupt = {"encoding": "zlib-json-v1", "data": base64.b64encode(b"not zlib").decode("ascii")}
        store.strings[USER_INTEREST_KEY] = json.dumps({"1": {"current": corrupt}})
        request, payload = request_payload(store)
        with self.assertRaises(PersonalizationSkipped) as raised:
            await online_session.read_session_inputs(request, payload, None)
        self.assertEqual(raised.exception.reason, "invalid_session_features")
        store.strings[USER_INTEREST_KEY] = healthy
        snapshot = await online_session.read_session_inputs(request, payload, None)
        self.assertEqual(snapshot["session_id"], SESSION)
        self.assertEqual(snapshot["redis_run_id"], "redis-current")
        self.assertEqual(snapshot["prior_interest"][0]["views"], 3)

    async def test_missing_and_stale_recovery_markers_still_block_common_reads(self):
        for db in (0, 1):
            for missing in (True, False):
                with self.subTest(db=db, missing=missing):
                    store = fixture(compressed=True, db=db)
                    valid = deepcopy(store.hashes["rec:redis:recovered"])
                    store.hashes["rec:redis:recovered"] = {} if missing else {**valid, "redis_run_id": "old-rdb"}
                    request, payload = request_payload(store)
                    with self.assertRaises(PersonalizationSkipped) as raised:
                        await online_session.read_session_inputs(request, payload, None)
                    self.assertEqual(raised.exception.reason, "redis_not_ready")
                    self.assertNotIn(("hgetall", f"rec:feat:current_session:{BROWSER}"), store.lookups)
                    store.hashes["rec:redis:recovered"] = valid
                    snapshot = await online_session.read_session_inputs(request, payload, None)
                    self.assertEqual(snapshot["session_id"], SESSION)
                    self.assertEqual(snapshot["redis_run_id"], "redis-current")
