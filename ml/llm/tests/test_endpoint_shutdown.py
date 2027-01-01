"""Local shutdown evidence. No worker or network access."""
import json
import os
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from ml.llm.tests.test_endpoint_audit import listing


def workers(state):
    data = listing(int(bool(state)))
    data["pagination"] = dict(hasNextPage=False)
    if state:
        data["workers"][0].update(id="one", status=state.upper(), startedAt=stamp(1))
        data["summary"].update(running=0)
        data["summary"][state] = 1
    return data


def stamp(seconds):
    return (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)).isoformat()


def example():
    from ml.llm import endpoint_audit as audit
    history = []
    samples = []
    for sec, state in [(0, ""), (6, "running"), (72, "idle"), (82, "idle")]:
        data = workers(state)
        history.append(audit.observe(data, "image") | dict(at_utc=stamp(sec)))
        samples.append(dict(data, current_time=stamp(sec), spendRate=dict(current=int(state == "running"))))
    summary = samples[-1]["summary"]
    settings = dict(min=0, max=1, idleTimeout=60, initTimeout=900)
    after = dict(id="test", version=4, image="image", settings=settings, time=stamp(85),
                 workers=summary.copy(), rate=dict(current=0), more=False)
    reply = dict(attempts=1, http_status=200, stop=True, sent_at_utc=stamp(4), response_at_utc=stamp(5),
                 request_sha256=audit._PROBE, response_sha256="a"*64, version_sha256="b"*64, model="model")
    record = dict(reply, observations=history, status="idle_pending_evidence", error="IdleEvidenceRequired",
                  idle_observed=False, endpoint_sha256=sha256(b"test").hexdigest(), image="image")
    system = [[stamp(2), "start container for image: begin"], [stamp(66), "stop container abc"],
              [stamp(68), "remove container"]]
    verified = dict(reply, endpoint_id="test", status="response_verified")
    return record, dict(samples=samples, worker_id="one", system=system, verified=verified, changes=[], after=after)


class ShutdownTests(TestCase):
    def test_live_job_keeps_idle_unconfirmed(self):
        from ml.llm import endpoint_audit as audit
        config = dict(image="image")
        actual = dict(config, id="test")
        replies = [actual, workers(""), workers("running"), *[workers("idle")]*13, actual]

        def probe(host, key, body, record):
            record.update(attempts=1, response_sha256="a"*64)

        env = dict(RUNPOD_ENDPOINT_ID="test", RUNPOD_API_KEY="mock", RUNPOD_READ_KEY="mock")
        with TemporaryDirectory() as tmp, patch.dict(os.environ, env), patch.object(audit, "sleep"):
            target = Path(tmp) / "record.json"
            with (
                patch.object(audit, "load", return_value=(config, b"{}")),
                patch.object(audit, "_probe", probe),
                patch.object(audit, "exchange", side_effect=[json.dumps(r).encode() for r in replies]),
                self.assertRaises(TimeoutError),
            ):
                audit.audit(Path(tmp), "b"*64, target)
            result = json.loads(target.read_bytes())
            self.assertEqual(result["status"], "idle_pending_evidence")
            self.assertFalse(result["idle_observed"])
            self.assertEqual(result["observations"][-1]["worker_id"], "one")

    def test_incomplete_pages_never_prove_zero(self):
        from ml.llm import endpoint_audit as audit
        data = workers("")
        data["pagination"]["hasNextPage"] = True
        with self.assertRaises(ValueError):
            audit.observe(data, "image")

    def test_full_evidence_confirms_stop_separately(self):
        from ml.llm.endpoint_shutdown import confirm
        record, proof = example()
        self.assertEqual(confirm(record, proof)["container_stop_s"], 61)
        self.assertFalse(record["idle_observed"])

    def test_same_id_with_different_start_is_not_the_same_run(self):
        from ml.llm.endpoint_shutdown import confirm
        record, proof = example()
        for when in (stamp(2), stamp(75), None):
            with self.subTest(when=when):
                proof["samples"][-1]["workers"][0]["startedAt"] = when
                with self.assertRaises(ValueError):
                    confirm(record, proof)

    def test_original_timeout_requires_independent_worker_evidence(self):
        from ml.llm.endpoint_shutdown import confirm
        record, proof = example()
        record.update(status="response_verified", error="TimeoutError",
                      detail="Scale to zero not observed", endpoint_id="test")
        for item in record["observations"][-2:]:
            item.pop("worker_id")
        self.assertEqual(confirm(record, proof)["status"], "shutdown_verified")
        record["detail"] = "Readiness not observed"
        with self.assertRaises(ValueError):
            confirm(record, proof)

    def test_conflicting_evidence_is_not_success(self):
        from ml.llm.endpoint_shutdown import confirm
        for path, value in [
            (("worker_id",), "other"), (("system",), []), (("system", 1, 0), stamp(64)),
            (("changes",), [{}]), (("after", "settings", "max"), 0), (("after", "rate", "current"), 1),
            (("samples", -2, "spendRate", "current"), 1), (("samples", -1, "current_time"), stamp(72)),
            (("samples", -1, "workers", 0, "isStale"), True), (("samples", -1, "endpointVersion"), 5),
            (("samples", -1, "pagination", "hasNextPage"), True), (("verified", "response_sha256"), "c"*64),
            (("verified", "attempts"), 2), (("verified", "http_status"), 500), (("after", "id"), "other"),
            (("after", "workers", "running"), 1), (("after", "workers", "idle"), True),
        ]:
            with self.subTest(path=path):
                record, proof = example()
                obj = proof
                for key in path[:-1]:
                    obj = obj[key]
                obj[path[-1]] = value
                with self.assertRaises(ValueError):
                    confirm(record, proof)

    def test_busy_or_changed_worker_is_not_pending(self):
        from ml.llm import endpoint_audit as audit
        for state in ("running", "initializing", "throttled", "unhealthy", "idle"):
            data = workers(state)
            if state == "idle":
                data["workers"][0]["id"] = "another"
            history = [audit.observe(workers("running"), "image")]
            with self.assertRaises((ValueError, TimeoutError)) as caught:
                audit.wait_idle(Mock(return_value=data), "image", history, Mock())
            self.assertNotIsInstance(caught.exception, audit.IdleEvidenceRequired)
