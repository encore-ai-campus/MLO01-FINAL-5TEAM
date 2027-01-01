"""Offline checks for the separate small capture path. No trained model required."""
import json
import unittest
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
from unittest.mock import Mock, patch

from ml.llm.generation import _parse
from ml.llm.tests.test_selection import _example


def _hash(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.bank = [_example(k, i) for k in ("situation", "filter", "follow_up", "compare") for i in range(20)]
        self.contract = Mock(validate=_parse, generation_sha256="mock-schema")
        self.ids = ["situation-0", "follow_up-0"]
        self.lines = []
        self.accepted = []

    def evidence_check(self):
        # Unit tests only admit exact copies of the intended product fixtures.
        validator = Mock(spec_set=["is_valid"])
        validator.is_valid.side_effect = self.accepted.__contains__
        return patch("ml.llm.chat_capture._evidence_validator", return_value=validator)

    def prepare(self):
        from ml.llm import chat_pilot as pilot

        self.plan = pilot.plan(self.contract, self.bank, self.ids, "mock")
        for method in ("rule", "base", "lora"):
            for key in self.ids:
                content = self.plan["inputs"][key]["content"]
                row = dict(content=content, call_id=method + key, elapsed_ms=50, reply=None, log=None,
                           evidence=None, output={"failure": "timeout"})
                row["trace"] = dict(request_id=row["call_id"], version=method, interpretation_ms=None,
                                    previous_applied="previous_question" in content, row_sha256=_hash(row))
                self.lines.append(pilot.capture(self.plan, method, key, method, row))
        return pilot

    def report(self, tool):
        with self.evidence_check():
            return tool.check(self.contract, self.bank, self.plan, self.lines)

    def test_plan_only_exposes_input_and_digest(self):
        self.prepare()
        self.assertEqual(list(self.plan["inputs"]), self.ids)
        self.assertEqual(set(self.plan["inputs"]["follow_up-0"]["content"]), {"question", "previous_question"})
        self.assertNotIn("expected", json.dumps(self.plan))

    def test_empty_duplicate_unknown_or_full_selection(self):
        tool = self.prepare()
        for ids in ([], ["unknown"], self.ids * 2, [q["id"] for q in self.bank]):
            with self.subTest(ids=len(ids)), self.assertRaises(ValueError):
                tool.plan(self.contract, self.bank, ids, "mock")

    def test_unanswered_is_scored_and_not_green(self):
        tool = self.prepare()
        self.lines.reverse()
        result = self.report(tool)
        self.assertEqual(result["scope"], "pilot")
        self.assertFalse(result["final_evaluation"])
        self.assertFalse(result["all_responses"])
        self.assertEqual(result["methods"]["base"]["metrics"]["no_response"]["numerator"], 2)
        self.assertNotIn("previous_question", json.dumps(result))

    def test_missing_observation_is_not_a_timeout(self):
        tool = self.prepare()
        self.lines.pop()
        self.assertRaises(ValueError, self.report, tool)

    def test_duplicate_row_rejected_before_indexing(self):
        tool = self.prepare()
        self.lines.append(self.lines[0])
        self.assertRaises(ValueError, self.report, tool)

    def test_cannot_change_plan_inputs(self):
        tool = self.prepare()
        self.plan["inputs"][self.ids[0]]["sha256"] = "0" * 64
        self.assertRaises(ValueError, self.report, tool)

    def test_no_mixed_measurement_or_stale_plan(self):
        tool = self.prepare()
        for field, value in (("mode", "measured"), ("plan_sha256", "x"), ("method", "other"),
                             ("question_id", "compare-1"), ("version", "changed")):
            old = self.lines[0][field]
            self.lines[0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.report(tool)
            self.lines[0][field] = old

    def test_trace_is_required_even_for_mock(self):
        tool = self.prepare()
        del self.lines[0]["row"]["trace"]
        self.assertRaises(ValueError, self.report, tool)

    def test_call_id_must_be_unique_across_methods(self):
        tool = self.prepare()
        row = self.lines[-1]["row"]
        trace = row.pop("trace")
        row["call_id"] = self.lines[0]["row"]["call_id"]
        row["trace"] = dict(trace, request_id=row["call_id"], row_sha256=_hash(row))
        self.assertRaises(ValueError, self.report, tool)

    def test_wrong_previous_flag(self):
        tool = self.prepare()
        self.lines[1]["row"]["trace"]["previous_applied"] = False
        self.assertRaises(ValueError, self.report, tool)

    def test_separate_formal_gate(self):
        from ml.llm import final_audit
        self.prepare()
        with self.assertRaisesRegex(ValueError, "Incomplete evaluation"):
            final_audit.evaluate(self.contract, self.bank[:2], dict.fromkeys(final_audit.MODES))

    def test_same_adapter_version(self):
        tool = self.prepare()
        for row in self.lines[-2:]:
            row["version"] = row["row"]["trace"]["version"] = "base"
        self.assertRaises(ValueError, self.report, tool)

    def test_schema_check_for_nonempty_evidence(self):
        tool = self.prepare()
        row = self.lines[0]["row"]
        trace = row.pop("trace")
        row["evidence"] = {"schema_version": "evidence.v1", "products": []}
        row["trace"] = dict(trace, row_sha256=_hash(row))
        self.assertRaises(ValueError, self.report, tool)

    def test_cannot_score_tampered_original(self):
        tool = self.prepare()
        self.lines[0]["row"]["elapsed_ms"] = 20
        self.assertRaises(ValueError, self.report, tool)

    def test_scored_clarification(self):
        tool = self.prepare()
        for line in self.lines[::2]:
            row = line["row"]
            trace = row.pop("trace")
            method = "local" if line["method"] == "rule" else "model"
            row.update(output=json.dumps(self.bank[0]["expected"]), reply=dict(ids=[], mode="clarify", message="retry"),
                       log=dict(mode=method, outcome="clarify", intent="situation", elapsed_ms=20, shown=[],
                                question=row["content"]["question"]))
            row["trace"] = dict(trace, interpretation_ms=10, row_sha256=_hash(row))
        result = self.report(tool)["methods"]["base"]
        self.assertEqual(result["metrics"]["success"]["value"], 0.5)
        self.assertEqual(result["questions"][self.ids[0]]["status"], "matched")

    def products(self):
        self.ids = ["filter-0"]
        tool = self.prepare()
        instant = "2026-01-01T00:00:00.000Z"
        for line in self.lines:
            row = line["row"]
            trace = row.pop("trace")
            method = "local" if line["method"] == "rule" else "model"
            datum = dict(type="number", value="5.00", value_num=5.0, value_max=None, unit="")
            fact = dict(evidence_id="price-1", kind="price", label="가격", datum=datum,
                        source_version="v1", cutoff_utc="2025-12-01T00:00:00.000Z",
                        allowed_expressions=["가격은 {값}달러예요."])
            item = dict(product_id="1", category_key="테스트", facts=[fact])
            row.update(output=json.dumps(_example("filter", 0)["expected"]),
                       log=dict(mode=method, outcome=method, question="filter-0", elapsed_ms=21,
                                intent="filter", request_at=instant, shown=[["1", "5.00"]]),
                       reply=dict(mode=method, ids=["1"], message="상품", reasons={"1": "가격"},
                                  explanation_fallback=False),
                       evidence=dict(schema_version="evidence.v1", intent="filter",
                                     request_at_utc=instant, products=[item]))
            row["trace"] = dict(trace, interpretation_ms=8, row_sha256=_hash(row))
        self.accepted.append(deepcopy(self.lines[0]["row"]["evidence"]))
        return tool

    def test_rehashed_product_without_category_fails_schema(self):
        tool = self.products()
        row = self.lines[0]["row"]
        trace = row.pop("trace")
        del row["evidence"]["products"][0]["category_key"]
        row["trace"] = dict(trace, row_sha256=_hash(row))
        with self.assertRaisesRegex(ValueError, "Invalid evidence[.]v1"):
            self.report(tool)

    def test_matched_products_and_no_text_in_report(self):
        result = self.report(self.products())
        self.assertTrue(result["all_responses"])
        for method in result["methods"].values():
            self.assertEqual(method["metrics"]["success"]["numerator"], 1)
            self.assertEqual(method["questions"]["filter-0"]["status"], "matched")
        self.assertNotIn("테스트", json.dumps(result, ensure_ascii=False))

    def test_fact_revision_mismatch_despite_equal_ids(self):
        tool = self.products()
        row = self.lines[-1]["row"]
        trace = row.pop("trace")
        row["evidence"]["products"][0]["facts"][0]["source_version"] = "v2"
        self.accepted.append(deepcopy(row["evidence"]))
        row["trace"] = dict(trace, row_sha256=_hash(row))
        with self.assertRaisesRegex(ValueError, "Different products"):
            self.report(tool)

    def test_collection_error_is_visible_even_if_clarification_arrived(self):
        tool = self.prepare()
        row = self.lines[0]["row"]
        trace = row.pop("trace")
        row.update(reply=dict(mode="clarify", ids=[], message="retry"), output={"failure": "failed"},
                   log=dict(mode="local", outcome="clarify", elapsed_ms=20, shown=[], question="situation-0"))
        row["trace"] = dict(trace, interpretation_ms=5, row_sha256=_hash(row))
        detail = self.report(tool)["methods"]["rule"]["questions"]["situation-0"]
        self.assertEqual(detail["interpretation_failure"], "failed")
        self.assertEqual(detail["route"], "local")

    def test_mismatched_policy_rejected(self):
        tool = self.prepare()
        with self.assertRaises(ValueError):
            tool.check(self.contract, self.bank, self.plan, self.lines, {"selection_sha256": "other"})


def integration_suite():
    """Explicitly run the same cases with the repository schema and jsonschema."""
    class SchemaTests(PilotTests):
        def evidence_check(self):
            return nullcontext()

    return unittest.defaultTestLoader.loadTestsFromTestCase(SchemaTests)
