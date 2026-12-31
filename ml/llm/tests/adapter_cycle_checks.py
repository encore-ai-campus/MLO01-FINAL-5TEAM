"""Simulated training and responses. Only the pinned question bank and catalog are real."""
from hashlib import sha256
import json
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock

from ml.llm.generation import Interpretation
from ml.llm.tests.adapter_checks import fixture, digest


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class CycleChecks(TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(os.environ["ML_CATEGORY_GROUPS"])
        cls.catalog = path.read_bytes()
        cls.contract = Interpretation(catalog_path=path)

    def setUp(self):
        from ml.llm import adapter_cycle as cycle

        self.cycle = cycle
        plan, _ = fixture(self.contract)
        self.spec = {key: plan[key] for key in ("selection", "base_review_sha256", "approval",
                                                "previous_bundle_sha256", "probe_questions_sha256")}
        self.spec["approval"]["minimum_improvement"] = "0.2"
        self.spec.update(base=dict(model="fake", revision="fake-rev", files={"fake": digest("weights")}),
                         training=dict(seed=321), settings=dict(
                             engine=dict(model="fake", revision="fake-rev", candidate="fake-lora"),
                             parameters=dict(model="fake", structured_outputs=self.contract.structured_outputs(),
                                             temperature=0, n=1, stream=False)))
        self.adapter = digest("fake-adapter")
        self.ops = Mock()
        self.ops.now.return_value = "2026-01-01T00:00:00Z"
        self.ops.train.side_effect = lambda payload: dict(training_sha256=sha256(payload).hexdigest(),
                                                         adapter_sha256=self.adapter)
        self.ops.freeze.side_effect = digest
        self.ops.complete.side_effect = self.reply

    def reply(self, key, request, adapter):
        from ml.llm.tests.scoring_checks import raw

        self.assertNotIn("required", request)
        self.assertNotIn("expected", request)
        self.assertEqual(request["model"], "fake-lora" if adapter else "fake")
        return raw()

    def execute(self, expected=None):
        spec = encode(self.spec)
        return self.cycle.run_cycle(self.contract, self.catalog, spec, expected or digest(spec), self.ops)

    def test_same_inputs_and_no_external_switch_on_undefined_precision(self):
        data = self.execute()
        self.assertEqual(data["report"]["decision"], "hold")
        self.assertEqual(self.ops.complete.call_count, 20)
        calls = self.ops.complete.call_args_list
        for left, right in zip(calls[:10], calls[10:]):
            self.assertEqual(left.args[0], right.args[0])
            self.assertEqual(left.args[1] | {"model": "fake-lora"}, right.args[1])
            self.assertIsNone(left.args[2])
            self.assertEqual(right.args[2], self.adapter)
        self.ops.publish.assert_not_called()

    def test_training_excludes_five_prompt_groups(self):
        self.execute()
        payload = json.loads(self.ops.train.call_args.args[0])
        self.assertEqual(len(payload["samples"]), 275)
        groups = {row["source"] for row in payload["samples"]}
        self.assertEqual(len(groups), 25)
        self.assertFalse(groups & {"S31", "S32", "S39", "S48", "S58"})

    def test_request_bytes_preserve_recorded_order(self):
        data = self.execute()
        self.assertEqual(list(data["run"]["candidate"]), ["context", "responses", "adapter_sha256"])
        for call in self.ops.complete.call_args_list:
            request = call.args[1]
            self.assertEqual(list(request), ["messages", *self.spec["settings"]["parameters"]])

    def test_unchanged_duplicate_is_counted_even_if_another_category_is_right(self):
        from ml.llm.tests.scoring_checks import raw, BAG, WALLET

        self.ops.complete.side_effect = lambda key, req, adapter: raw(BAG, WALLET, BAG) if adapter else raw(BAG)
        result = self.execute()
        self.assertEqual(result["report"]["models"]["candidate"]["failures"], {"schema.uniqueItems": 10})
        self.assertEqual(result["report"]["switch_check"], "blocked")
        self.assertEqual(result["run"]["candidate"]["responses"]["S01"], raw(BAG, WALLET, BAG))

    def test_trial_keeps_examples_and_separates_multiple_needs_from_duplicates(self):
        from ml.llm.distinct_prompt import distinct_messages
        from ml.llm.focused_prompt import direct_messages

        text = "첫째 용도와 둘째 용도를 모두 해결하고 싶어"
        before = direct_messages(self.catalog, text)
        after = distinct_messages(self.catalog, text)
        self.assertEqual(before[:-1], after[:-1])
        self.assertIn(text, after[-1]["content"])
        self.assertIn("이미 고른 키", after[-1]["content"])
        self.assertIn("서로 다른 필수품", after[-1]["content"])
        self.assertNotEqual(after, before)

    def test_same_alias_or_injected_output_blocks_before_training(self):
        self.spec["settings"]["engine"]["candidate"] = "fake"
        with self.assertRaises(ValueError):
            self.execute()
        self.spec["settings"]["engine"]["candidate"] = "fake-lora"
        self.spec["settings"]["parameters"]["expected"] = "leak"
        with self.assertRaises(ValueError):
            self.execute()
        self.ops.train.assert_not_called()

    def test_changed_spec_or_missing_review_blocks_before_training(self):
        with self.assertRaises(ValueError):
            self.execute(digest("other"))
        self.spec["selection"] = None
        with self.assertRaises(ValueError):
            self.execute()
        self.ops.train.assert_not_called()

    def test_bad_receipt_cannot_be_scored(self):
        self.ops.train.side_effect = None
        self.ops.train.return_value = dict(training_sha256=digest("wrong"), adapter_sha256=self.adapter)
        with self.assertRaises(ValueError):
            self.execute()
        self.ops.complete.assert_not_called()

    def test_changed_plan_never_reaches_inference(self):
        self.ops.freeze.side_effect = None
        self.ops.freeze.return_value = digest("different")
        with self.assertRaises(ValueError):
            self.execute()
        self.ops.complete.assert_not_called()

    def test_timeout_is_counted_without_retry(self):
        self.ops.complete.side_effect = TimeoutError
        data = self.execute()
        self.assertEqual(data["report"]["reason"], "invalid_responses")
        self.assertEqual(data["report"]["models"]["candidate"]["failures"], {"timeout": 10})
        self.assertEqual(self.ops.complete.call_count, 20)

    def test_inconsistent_registry_or_non_situation_worker_is_rejected(self):
        data = self.execute()
        bundle = data["bundle"]
        self.assertEqual(bundle["adapter_sha256"], self.adapter)
        receipt = dict(version="1", bundle_sha256=data["report"]["candidate_bundle_sha256"], scope="situation")
        self.cycle.verify_readback(bundle, receipt, receipt.copy())
        for update in (dict(version="2"), dict(scope="home"), dict(bundle_sha256=digest("other"))):
            with self.assertRaises(ValueError):
                self.cycle.verify_readback(bundle, receipt, receipt | update)
