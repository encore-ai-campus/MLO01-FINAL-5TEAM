"""어댑터 가상 비교. 공용 형식과 PM 확정 분류표는 실제 원본을 읽는다."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ml.llm import adapter_gate
from ml.llm.generation import CATALOG_SHA256, DEFAULT_SCHEMA_PATH, Interpretation
from ml.llm.tests.contract_checks import encode
from ml.llm.tests.scoring_checks import BAG, UMBRELLA, WALLET, answer, raw


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def fixture(contract):
    """The margin, dates, IDs and receipts below are synthetic test inputs only."""
    context = dict(purpose="select", scope="situation", base_sha256=digest("fake-base"),
                   prompt_sha256=digest("fake-prompt"), settings_sha256=digest("fake-settings"),
                   questions_sha256=digest("fake-questions"), catalog_sha256=CATALOG_SHA256,
                   generation_sha256=contract.generation_sha256)
    plan = dict(
        context=context,
        questions={"partial": answer([BAG, WALLET], []), "optional": answer([], [WALLET]),
                   "outside": answer([], [])},
        selection={"merged_at_utc": "2000-01-01T00:00:00Z", "review_sha256": digest("fake-selection")},
        base_review_sha256=digest("fake-base-review"), candidate_adapter_sha256=digest("fake-adapter"),
        previous_bundle_sha256=digest("fake-previous"), probe_questions_sha256=digest("fake-probes"),
        approval=dict(approval_record="fixture-only", approved_at_utc="2000-01-02T00:00:00Z",
                      minimum_improvement="0.5", improvement_unit="absolute_ratio"),
    )
    run = dict(
        plan_sha256=digest(encode(plan)), started_at_utc="2000-01-03T00:00:00Z",
        base=dict(context=context.copy(), adapter_sha256=None,
                  responses=dict(partial=raw(BAG), optional=raw(WALLET), outside=raw())),
        candidate=dict(context=context.copy(), adapter_sha256=plan["candidate_adapter_sha256"],
                       responses=dict(outside=raw(), optional=raw(WALLET), partial=raw(BAG, WALLET))),
    )
    return plan, run


def observations(plan, run, phase):
    candidate = {key: plan["context"][key] for key in ("base_sha256", "generation_sha256", "prompt_sha256")}
    candidate["adapter_sha256"] = plan["candidate_adapter_sha256"]
    bundle = digest(json.dumps(candidate, sort_keys=True, separators=(",", ":")))
    prior = plan["previous_bundle_sha256"]
    checks = dict(phase=phase, run_sha256=digest(encode(run)), previous_worker_sha256=prior)
    for stage in ("before", "after", "restored"):
        checks[stage] = dict(stage=stage, bundle_sha256=prior if stage == "restored" else bundle,
                             questions_sha256=plan["probe_questions_sha256"],
                             response_sha256=digest("fake-response-" + stage), passed=True)
        if stage == phase:
            break
    if phase == "restored":
        checks["after"]["passed"] = False
    return checks


class AdapterCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = Interpretation(os.environ.get("ML_INTERPRETATION_SCHEMA", DEFAULT_SCHEMA_PATH),
                                      os.environ["ML_CATEGORY_GROUPS"])

    def setUp(self):
        self.plan, self.run = fixture(self.contract)

    def evaluate(self, probes=None):
        # Synthetic three-question boundary cases. SelectionCheck exercises the pinned bank separately.
        records = (digest("fake-questions"), self.plan["questions"])
        with patch.object(adapter_gate, "_selection_records", return_value=records):
            return adapter_gate.evaluate_adapter(self.contract, encode(self.plan), self.run["plan_sha256"],
                                                 encode(self.run), probes_raw=encode(probes) if probes else None)

    def freeze_trial(self):
        self.run["plan_sha256"] = digest(encode(self.plan))

    def test_shared_scorer_receives_one_pair_and_untouched_responses(self):
        with patch.object(adapter_gate, "score_categories", wraps=adapter_gate.score_categories) as scorer:
            report = self.evaluate()
        scorer.assert_called_once()
        contract, batch = scorer.call_args.args
        self.assertIs(contract, self.contract)
        self.assertEqual(json.loads(batch), dict(questions=self.plan["questions"],
                         models={role: self.run[role]["responses"] for role in ("base", "candidate")}))
        self.assertEqual(report["models"]["base"]["group_accuracy"], dict(numerator=1, denominator=2, value=0.5))
        self.assertEqual(report["models"]["base"]["exact_match_rate"]["value"], 2 / 3)
        self.assertEqual(report["models"]["candidate"]["group_accuracy"]["value"], 1)
        self.assertEqual(report["models"]["candidate"]["precision"]["value"], 1)
        self.assertEqual(report["decision"], "eligible_for_review")
        self.assertEqual(report["switch_check"], "await_precheck")

    def test_report_records_approved_margin_and_observed_gain(self):
        report = self.evaluate()
        self.assertEqual(report["minimum_improvement"], "0.5")
        self.assertEqual(report["improvement_unit"], "absolute_ratio")
        self.assertEqual(report["accuracy_gain"], {"numerator": 1, "denominator": 2})

    def test_insufficient_gain_keeps_old_bundle(self):
        self.plan["approval"]["minimum_improvement"] = "0.50000000000000001"
        self.freeze_trial()
        report = self.evaluate()
        self.assertEqual((report["decision"], report["reason"]), ("keep", "insufficient_gain"))

    def test_outside_prediction_lowers_precision(self):
        self.run["candidate"]["responses"]["outside"] = raw(UMBRELLA)
        report = self.evaluate()
        self.assertEqual(report["models"]["candidate"]["precision"]["value"], 3 / 4)
        self.assertEqual((report["decision"], report["reason"]), ("keep", "precision_drop"))

    def test_no_required_categories_holds_with_optional_exact_hits(self):
        self.plan["questions"]["partial"] = answer([], [BAG, WALLET])
        self.freeze_trial()
        report = self.evaluate()
        self.assertIsNone(report["models"]["candidate"]["group_accuracy"]["value"])
        self.assertEqual(report["models"]["candidate"]["exact_match_rate"]["value"], 1)
        self.assertEqual(report["reason"], "accuracy_undefined")
        self.assertIsNone(report["accuracy_gain"])

    def test_empty_predictions_are_not_perfect_precision(self):
        self.run["base"]["responses"] = {qid: raw() for qid in self.plan["questions"]}
        report = self.evaluate()
        self.assertEqual(report["reason"], "precision_undefined")
        self.assertEqual(report["switch_check"], "blocked")

    def test_failures_cannot_improve_a_decision_by_removing_examples(self):
        for side in ("base", "candidate"):
            for response, reason in (({"failure": "timeout"}, "timeout"),
                                     ('{"sort":"keep",' + raw()[1:], "duplicate_key"),
                                     (raw("가방"), "unknown_category")):
                with self.subTest(side=side, reason=reason):
                    self.run[side]["responses"]["outside"] = response
                    report = self.evaluate()
                    self.assertEqual(report["models"][side]["failures"], {reason: 1})
                    self.assertEqual(report["models"][side]["exact_match_rate"]["denominator"], 3)
                    self.assertEqual((report["decision"], report["reason"]), ("hold", "invalid_responses"))
            self.run[side]["responses"]["outside"] = raw()

    def test_missing_prerequisites_do_not_score(self):
        for field, reason in (("selection", "selection_unverified"), ("base_review_sha256", "base_unverified")):
            self.plan, self.run = fixture(self.contract)
            self.plan[field] = None
            self.freeze_trial()
            with self.subTest(field=field), patch.object(adapter_gate, "score_categories") as scorer:
                report = self.evaluate()
                scorer.assert_not_called()
                self.assertEqual((report["decision"], report["reason"], report["models"]), ("hold", reason, None))

    def test_unapproved_margin_has_no_fallback(self):
        self.plan["approval"] = None
        self.freeze_trial()
        report = self.evaluate()
        self.assertEqual((report["reason"], report["switch_check"]), ("unapproved_margin", "blocked"))
        self.assertIsNone(report["minimum_improvement"])

    def test_threshold_format_is_explicit_and_positive(self):
        for bad in ("0", "0.000", "-0.1", "1.01", "NaN", "0.1%", True, 0.5, None):
            self.plan["approval"]["minimum_improvement"] = bad
            self.freeze_trial()
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.evaluate()

    def test_approval_and_merge_must_precede_evaluation(self):
        for field, key in (("selection", "merged_at_utc"), ("approval", "approved_at_utc")):
            for bad in (self.run["started_at_utc"], "2000-01-04T00:00:00Z", "1999-12-31", None):
                self.plan, self.run = fixture(self.contract)
                self.plan[field][key] = bad
                self.freeze_trial()
                with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                    self.evaluate()

    def test_approval_record_and_unit_cannot_be_inferred(self):
        for field, bad in (("approval_record", " "), ("improvement_unit", "percent")):
            self.plan, self.run = fixture(self.contract)
            self.plan["approval"][field] = bad
            self.freeze_trial()
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.evaluate()

    def test_different_labels_or_policy_fail_the_external_plan_pin(self):
        self.plan["questions"]["partial"] = answer([BAG], [])
        with self.assertRaisesRegex(ValueError, "plan changed"):
            self.evaluate()
        self.plan["approval"]["minimum_improvement"] = "0.1"
        self.freeze_trial()
        with self.assertRaisesRegex(ValueError, "plan changed"):
            adapter_gate.evaluate_adapter(self.contract, encode(self.plan), digest("old-plan"), encode(self.run))

    def test_run_pin_must_also_match(self):
        initial = self.run["plan_sha256"]
        self.run["plan_sha256"] = digest("other-plan")
        with self.assertRaisesRegex(ValueError, "another plan"):
            adapter_gate.evaluate_adapter(self.contract, encode(self.plan), initial, encode(self.run))

    def test_changed_context_is_rejected_for_each_side(self):
        for role in ("base", "candidate"):
            for key in self.plan["context"]:
                self.run[role]["context"][key] = digest("changed")
                with self.subTest(role=role, key=key), self.assertRaises(ValueError):
                    self.evaluate()
                self.run[role]["context"][key] = self.plan["context"][key]

    def test_nonselection_context_or_wrong_contract_cannot_be_reapproved(self):
        for key, value in (("scope", "filter"), ("purpose", "final"), ("catalog_sha256", digest("other")),
                           ("generation_sha256", digest("other")), ("base_sha256", None)):
            self.plan, self.run = fixture(self.contract)
            for item in (self.plan, self.run["base"], self.run["candidate"]):
                item["context"][key] = value
            self.freeze_trial()
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.evaluate()

    def test_adapter_only_on_candidate(self):
        for role, value in (("base", self.plan["candidate_adapter_sha256"]), ("candidate", None),
                            ("candidate", digest("other"))):
            self.plan, self.run = fixture(self.contract)
            self.run[role]["adapter_sha256"] = value
            with self.subTest(role=role), self.assertRaises(ValueError):
                self.evaluate()

    def test_response_id_change_rejected_even_when_counts_match(self):
        rows = self.run["base"]["responses"]
        rows["other"] = rows.pop("partial")
        with self.assertRaisesRegex(ValueError, "IDs must match"):
            self.evaluate()

    def test_repeated_escaped_json_id_is_rejected_before_scoring(self):
        text = encode(self.run).replace('"partial":', r'"par\u0074ial":"duplicate","partial":', 1)
        with self.assertRaisesRegex(ValueError, "duplicate_key"):
            adapter_gate.evaluate_adapter(self.contract, encode(self.plan), self.run["plan_sha256"], text)

    def test_duplicate_candidate_is_not_a_new_version(self):
        self.plan["previous_bundle_sha256"] = self.evaluate()["candidate_bundle_sha256"]
        self.freeze_trial()
        with self.assertRaisesRegex(ValueError, "must differ"):
            self.evaluate()

    def test_matching_precheck_allows_review(self):
        checks = observations(self.plan, self.run, "before")
        self.assertEqual(self.evaluate(checks)["switch_check"], "precheck_passed")

    def test_precheck_missing_or_failed_blocks_switch(self):
        checks = observations(self.plan, self.run, "before")
        for value in (None, {**checks["before"], "passed": False}):
            self.assertEqual(self.evaluate({**checks, "before": value})["switch_check"], "blocked")
        checks["previous_worker_sha256"] = digest("unexpected-old")
        self.assertEqual(self.evaluate(checks)["switch_check"], "blocked")

    def test_current_candidate_verified_after_both_checks(self):
        checks = observations(self.plan, self.run, "after")
        self.assertEqual(self.evaluate(checks)["switch_check"], "candidate_verified")

    def test_postcheck_missing_or_wrong_requires_rollback(self):
        good = observations(self.plan, self.run, "after")
        for key, value in (("passed", False), ("passed", 1), ("response_sha256", None),
                           ("bundle_sha256", digest("other")), ("questions_sha256", digest("other")),
                           ("stage", "before")):
            broken = deepcopy(good)
            broken["after"][key] = value
            with self.subTest(key=key, value=value):
                self.assertEqual(self.evaluate(broken)["switch_check"], "rollback_required")
        del good["after"]
        self.assertEqual(self.evaluate(good)["switch_check"], "rollback_required")

    def test_stale_run_cannot_confirm_candidate(self):
        checks = observations(self.plan, self.run, "after")
        checks["run_sha256"] = digest("stale")
        self.assertEqual(self.evaluate(checks)["switch_check"], "rollback_required")

    def test_attempted_switch_after_keep_is_never_marked_verified(self):
        self.run["candidate"]["responses"] = self.run["base"]["responses"].copy()
        checks = observations(self.plan, self.run, "after")
        report = self.evaluate(checks)
        self.assertEqual((report["decision"], report["switch_check"]), ("keep", "rollback_required"))

    def test_recovery_needs_previous_bundle_and_passing_probe(self):
        good = observations(self.plan, self.run, "restored")
        self.assertEqual(self.evaluate(good)["switch_check"], "rollback_verified")
        for key, value in (("passed", False), ("bundle_sha256", digest("other")), ("stage", "after")):
            broken = deepcopy(good)
            broken["restored"][key] = value
            with self.subTest(key=key):
                self.assertEqual(self.evaluate(broken)["switch_check"], "rollback_unverified")

    def test_restoration_requires_a_known_previous_worker(self):
        checks = observations(self.plan, self.run, "restored")
        del checks["previous_worker_sha256"]
        self.assertEqual(self.evaluate(checks)["switch_check"], "rollback_unverified")

    def test_restoration_needs_an_attempt_record(self):
        checks = observations(self.plan, self.run, "restored")
        del checks["before"], checks["after"]
        self.assertEqual(self.evaluate(checks)["switch_check"], "rollback_unverified")

    def test_explicit_no_postcheck_response_can_be_followed_by_recovery(self):
        checks = observations(self.plan, self.run, "restored")
        checks["after"] = None
        self.assertEqual(self.evaluate(checks)["switch_check"], "rollback_verified")

    def test_copied_restore_cannot_replace_before_or_after(self):
        for stages in (("before",), ("after",), ("before", "after")):
            checks = observations(self.plan, self.run, "restored")
            for stage in stages:
                checks[stage] = deepcopy(checks["restored"])
            with self.subTest(stages=stages):
                self.assertEqual(self.evaluate(checks)["switch_check"], "rollback_unverified")

    def test_invalid_attempt_record_is_not_a_timeout(self):
        good = observations(self.plan, self.run, "restored")
        for stage in ("before", "after"):
            for value in (1, False, "", [], {}, {**good[stage], "passed": 0},
                          {**good[stage], "unexpected": True}, {**good[stage], "response_sha256": None},
                          {**good[stage], "bundle_sha256": "bad"}, {**good[stage], "questions_sha256": digest("other")}):
                with self.subTest(stage=stage, value=value):
                    self.assertEqual(self.evaluate({**good, stage: value})["switch_check"], "rollback_unverified")

    def test_recovery_needs_a_passed_candidate_precheck(self):
        good = observations(self.plan, self.run, "restored")
        for value in (None, {**good["before"], "passed": False},
                      {**good["before"], "bundle_sha256": digest("different")}):
            with self.subTest(value=value):
                self.assertEqual(self.evaluate({**good, "before": value})["switch_check"], "rollback_unverified")

    def test_recovery_after_an_observed_wrong_version(self):
        checks = observations(self.plan, self.run, "restored")
        checks["after"].update(bundle_sha256=digest("other"), passed=True)
        self.assertEqual(self.evaluate(checks)["switch_check"], "rollback_verified")

    def test_successful_switch_cannot_be_counted_as_failure(self):
        checks = observations(self.plan, self.run, "restored")
        checks["after"]["passed"] = True
        self.assertEqual(self.evaluate(checks)["switch_check"], "rollback_unverified")

    def test_blocked_comparison_cannot_justify_a_restore(self):
        self.run["candidate"]["responses"] = self.run["base"]["responses"].copy()
        checks = observations(self.plan, self.run, "restored")
        report = self.evaluate(checks)
        self.assertEqual((report["decision"], report["switch_check"]), ("keep", "rollback_unverified"))

    def test_conflicting_stages_are_rejected(self):
        checks = observations(self.plan, self.run, "after")
        checks["phase"] = "before"
        with self.assertRaisesRegex(ValueError, "unexpected switch evidence"):
            self.evaluate(checks)


class SelectionCheck(unittest.TestCase):
    """Use the merged selection bank with synthetic replies and approval records only."""

    @classmethod
    def setUpClass(cls):
        cls.contract = Interpretation(catalog_path=os.environ["ML_CATEGORY_GROUPS"])
        cls.path = Path(__file__).resolve().parents[3] / "verification/llm-questions/model_selection.json"
        cls.bank = json.loads(cls.path.read_bytes())

    def setUp(self):
        self.plan, self.run = fixture(self.contract)
        self.plan["approval"] = None
        rows = [r for r in self.bank["questions"] if r["kind"] == "situation"]
        self.plan["questions"] = {r["id"]: answer(r["required"], r["optional"]) for r in rows}
        inputs = [{"id": r["id"], "question": r["question"]} for r in rows]
        self.plan["context"]["questions_sha256"] = digest(json.dumps(inputs, ensure_ascii=False, separators=(",", ":")))
        for role in ("base", "candidate"):
            self.run[role]["responses"] = {r["id"]: raw(*r["required"]) for r in rows}

    def freeze(self):
        for role in ("base", "candidate"):
            self.run[role]["context"] = self.plan["context"].copy()
        self.run["plan_sha256"] = digest(encode(self.plan))

    def evaluate(self):
        self.freeze()
        return adapter_gate.evaluate_adapter(self.contract, encode(self.plan), self.run["plan_sha256"], encode(self.run))

    def test_all_ten_situations_only_and_no_approval(self):
        report = self.evaluate()
        git_text = self.path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
        self.assertEqual(report["selection_sha256"], digest(git_text))
        self.assertEqual((report["decision"], report["reason"]), ("hold", "unapproved_margin"))
        for row in report["models"].values():
            self.assertEqual(row["exact_match_rate"]["denominator"], 10)
            self.assertEqual(row["group_accuracy"]["denominator"], 10)

    def test_changed_answers_rejected_even_in_matching_plan_and_run(self):
        self.plan["questions"]["S01"]["required"] = [BAG]
        with self.assertRaisesRegex(ValueError, "selection answers"):
            self.evaluate()

    def test_omitting_out_of_scope_question_rejected_even_if_both_models_omit_it(self):
        del self.plan["questions"]["S10"]
        for role in ("base", "candidate"):
            del self.run[role]["responses"]["S10"]
        with self.assertRaisesRegex(ValueError, "selection answers"):
            self.evaluate()

    def test_changed_request_hash_rejected_even_when_both_models_agree(self):
        self.plan["context"]["questions_sha256"] = digest("different inputs")
        with self.assertRaisesRegex(ValueError, "selection inputs"):
            self.evaluate()

    def test_changed_bank_bytes_rejected_before_scoring(self):
        with TemporaryDirectory() as folder:
            altered = Path(folder) / "selection.json"
            altered.write_bytes(self.path.read_bytes() + b" ")
            with patch.object(adapter_gate, "BANK", altered), self.assertRaisesRegex(ValueError, "selection_sha256"):
                self.evaluate()

    def test_cli_checks_recovery_for_a_synthetic_gain_at_the_exact_boundary(self):
        fake_plan, _ = fixture(self.contract)
        self.plan["approval"] = fake_plan["approval"]
        # Drop five of the ten required keys from the baseline only. Precision stays at one.
        for key in ("S01", "S02", "S03", "S04", "S05"):
            self.run["base"]["responses"][key] = raw()
        self.freeze()
        with TemporaryDirectory() as folder:
            plan, run, probes = [Path(folder) / name for name in ("plan.json", "run.json", "probes.json")]
            plan.write_bytes(encode(self.plan).encode())
            run.write_bytes(encode(self.run).encode())
            command = [sys.executable, "-B", "-X", "utf8", "-m", "ml.llm.adapter_gate",
                       os.environ["ML_CATEGORY_GROUPS"], plan, self.run["plan_sha256"], run, "--probes", probes]
            for stage, expected in (("after", "rollback_required"), ("restored", "rollback_verified")):
                with self.subTest(stage=stage):
                    evidence = observations(self.plan, self.run, stage)
                    evidence["after"]["passed"] = False
                    probes.write_bytes(encode(evidence).encode())
                    result = subprocess.run(command, capture_output=True, timeout=30, check=True)
                    report = json.loads(result.stdout)
                    self.assertEqual(report["decision"], "eligible_for_review")
                    self.assertEqual(report["accuracy_gain"], {"numerator": 1, "denominator": 2})
                    self.assertEqual(report["switch_check"], expected)

    def test_cli_preserves_plan_bytes_and_emits_utf8_lf_without_raw_replies(self):
        self.freeze()
        with TemporaryDirectory() as folder:
            plan, run = Path(folder) / "plan.json", Path(folder) / "run.json"
            plan.write_bytes(encode(self.plan).encode("utf-8"))
            run.write_bytes(encode(self.run).encode("utf-8"))
            command = [sys.executable, "-B", "-X", "utf8", "-m", "ml.llm.adapter_gate",
                       os.environ["ML_CATEGORY_GROUPS"], plan, self.run["plan_sha256"], run]
            result = subprocess.run(command, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout), self.evaluate())
            self.assertTrue(result.stdout.endswith(b"\n"))
            self.assertNotIn(b"\r", result.stdout)
            self.assertNotIn(b"furniture.living_room.sofa", result.stdout)
            plan.write_bytes(plan.read_bytes() + b"\r\n")
            rejected = subprocess.run(command, capture_output=True, timeout=30)
            self.assertEqual((rejected.returncode, rejected.stdout), (2, b""))
            self.assertIn(b"comparison plan changed", rejected.stderr)
