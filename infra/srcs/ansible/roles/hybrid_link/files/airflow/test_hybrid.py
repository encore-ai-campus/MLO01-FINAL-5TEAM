"""Local regression checks. No AWS, Docker, SSH server or Airflow installation is needed."""
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import inputs
import transfer

# GitOps projects these sibling modules under prefixed names.
with patch.dict(sys.modules, {
    "airflow.sdk": SimpleNamespace(get_current_context=None),
    "hybrid_transfer": transfer,
    "hybrid_inputs": inputs,
}):
    import dispatch
    import routing


class HybridTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.context = {"run_id": "run1", "model": "rec_model", "current_version": "current"}
        self.prepared = self.base / "retraining/run1/rec_model"
        self.prepared.mkdir(parents=True)
        self.inputs = self.base / "inputs"
        self.inputs.mkdir()

    def test_default_local_hybrid_and_failure_never_call_both(self):
        calls = []
        def train(context, selected, retriever):
            calls.append("local")
            return "candidate"
        run = routing.route("rec_model.train", train)
        conf = {}
        current = {"dag_run": SimpleNamespace(conf=conf)}
        with patch.object(routing, "get_current_context", return_value=current), patch.object(routing, "dispatch_remote") as remote:
            self.assertEqual(run(self.context, {}, "v1"), "candidate")
            remote.assert_not_called()
            conf["training_location"] = "hybrid"
            remote.return_value = "remote"
            self.assertEqual(run(self.context, retriever="v1", selected={}), "remote")
            remote.assert_called_once_with("rec_model.train", [self.context, {}, "v1"])
            remote.side_effect = ConnectionError
            with self.assertRaises(ConnectionError):
                run(self.context, {}, "v1")
            conf["training_location"] = "typo"
            with self.assertRaises(ValueError):
                run(self.context, {}, "v1")
        self.assertEqual(calls, ["local"])

    def test_missing_policy_never_trains_locally(self):
        current = {"dag_run": SimpleNamespace(conf={"training_location": "hybrid"})}
        def train(context, selected, retriever):
            self.fail("unexpected local training")
        with patch.object(routing, "get_current_context", return_value=current), patch("os.path.isfile", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Missing hybrid"):
                routing.route("rec_model.train", train)(self.context, {}, None)

    def test_corrupt_truncated_and_misplaced_data(self):
        src = self.inputs / "rows"
        src.write_bytes(b"example")
        payload = io.BytesIO()
        transfer.send(payload, {"task": "test"}, self.base, [src])
        b = payload.getvalue()
        target = self.base / "target"
        target.mkdir()
        self.assertEqual(transfer.receive(io.BytesIO(b), target), {"task": "test"})
        self.assertEqual((target / "inputs/rows").read_bytes(), b"example")
        for n, blob in enumerate([b[:-1], b[:-1] + b"x", b + b"!", b.replace(b"inputs/rows", b"inputs/../../x")]):
            (self.base / str(n)).mkdir()
            with self.assertRaises(ValueError):
                transfer.receive(io.BytesIO(blob), self.base / str(n))

    def test_scope_and_cross_model_metadata(self):
        (self.inputs / "sample.json").write_text('{"tiers":[{"users_file":"users"}]}')
        for name in ("users", "events", "requests", "check", "secret.json"):
            (self.inputs / name).touch()
        rec = self.inputs / "rec.json"
        conv = self.inputs / "conv.json"
        spec = {"sample_manifest": "sample.json", "requests": "requests", "events": "events",
                "relations": {}, "current_bundle": {}}
        rec.write_text(json.dumps(spec))
        conv.write_text(json.dumps({"worker_inputs": {"samples": str(self.inputs / "sample.json")}}))
        self.context.update(input_mode="cutoff_manifests", input_check=str(self.inputs / "check"),
                            input_manifests={"rec_model": str(rec), "conversion_model": str(conv)})
        env = {"ML_RETRAINING_OUTPUT_ROOT": str(self.base / "retraining")}
        files = inputs.input_paths(self.base, self.context, env)
        self.assertIn(conv, files)
        self.assertNotIn(self.inputs / "secret.json", files)
        for name in ("secret.json", "../private", "/etc/passwd"):
            rec.write_text(json.dumps({**spec, "events": name}))
            with self.assertRaises(ValueError):
                inputs.input_paths(self.base, self.context, env)

    def test_no_wrong_task_or_mismatched_result(self):
        with self.assertRaises(ValueError):
            transfer.identity("rec_model.apply", [])
        with self.assertRaises(ValueError):
            transfer.identity("conversion_model.train", [self.context, {}, None])
        request = {"task": "rec_model.compare", "args": [self.context, "v1"], "commit": "a"}
        with self.assertRaises(ValueError):
            dispatch.restore(self.base, self.base, request,
                             {"task": "rec_model.compare", "run": "other", "commit": "a"})
        self.assertFalse((self.prepared / "comparison.json").exists())


if __name__ == "__main__":
    unittest.main()
