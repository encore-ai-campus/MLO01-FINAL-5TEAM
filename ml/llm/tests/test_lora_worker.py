"""Local worker contracts with synthetic tensors, no training, registry, or serving."""
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch


class TrainingTests(TestCase):
    def setUp(self):
        from ml.llm import lora_job
        self.job = lora_job

    def test_only_assistant_tokens(self):
        tokenizer = Mock()
        tokenizer.encode.side_effect = [[1, 2], [1, 2, 3, 4]]
        row = dict(user={"role": "user", "content": "x"}, answer="a")
        self.assertEqual(self.job.pair(tokenizer, [], row), ([1, 2, 3, 4], 2))

    def test_boundary_or_changed_prefix_rejected(self):
        for ids in [[2, 3], [1], [1] * 4096]:
            t = Mock()
            t.encode.side_effect = [[1], ids]
            with self.assertRaises(ValueError):
                self.job.pair(t, [], dict(user={}, answer="a"))

    def test_input_hash_before_training(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            (path / "train.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                self.job.load_input(path, "a" * 64)

    def test_unapproved_config(self):
        cfg = dict(seed=321, rank=8, alpha=16, dropout=0.05, epochs=1, accum=4,
                   lr=0.0001, targets=["q_proj", "v_proj"])
        for bad in [dict(rank=4), dict(epochs=2), dict(targets=["k_proj"]), dict(epochs=True)]:
            with self.assertRaises(ValueError):
                self.job.settings(cfg | bad)

    def test_last_group_learning_rate(self):
        self.assertEqual(self.job.factor(6, 69), 1)
        self.assertEqual(self.job.factor(68, 69), 1 / 62)


class RegistryTests(TestCase):
    def setUp(self):
        from ml.llm import lora_registry
        self.reg = lora_registry
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.bundle = {}
        for name in ("base", "adapter", "prompt", "generation"):
            data = json.dumps({"name": name}).encode()
            (self.path / (name + ".json")).write_bytes(data)
            self.bundle[name + "_sha256"] = sha256(data).hexdigest()

    def test_changed_prompt(self):
        (self.path / "prompt.json").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.reg.check_parts(self.path, self.bundle)

    def test_missing_adapter_file(self):
        with self.assertRaises(ValueError):
            self.reg.check_parts(self.path, self.bundle)

    def test_block_unapproved_switch(self):
        hook = Mock()
        self.assertEqual(self.reg.recover({"decision": "hold"}, {}, {}, hook), "blocked")
        hook.assert_not_called()

    def test_rollback_proof_must_match_previous_worker(self):
        prior, candidate, questions, run = [s * 64 for s in "abcd"]
        report = dict(decision="eligible_for_review", run_sha256=run)
        plan = dict(previous_bundle_sha256=prior, probe_questions_sha256=questions)
        def proof(stage, digest, passed):
            return dict(stage=stage, bundle_sha256=digest, questions_sha256=questions,
                        response_sha256="e" * 64, passed=passed)
        checks = dict(phase="after", run_sha256=run, previous_worker_sha256=prior,
                      before=proof("before", candidate, True), after=proof("after", candidate, False))
        with patch.object(self.reg.gate, "_candidate_digest", return_value=candidate):
            for digest, outcome in [(prior, "rollback_verified"), (candidate, "rollback_unverified")]:
                callback = Mock(return_value=proof("restored", digest, True))
                self.assertEqual(self.reg.recover(report, plan, checks, callback), outcome)
                callback.assert_called_once_with(prior)

    def test_no_recovery_on_unrelated_observations(self):
        callback = Mock()
        with self.assertRaises(ValueError):
            self.reg.recover(dict(decision="eligible_for_review", run_sha256="a" * 64),
                             {}, {"phase": "after", "run_sha256": "b" * 64}, callback)
        callback.assert_not_called()
