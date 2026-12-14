"""Local post-switch response fixtures. No API, publication or model training."""

from hashlib import sha256
import json
import unittest
from unittest.mock import Mock, patch

from ml.rec_model.serving_selection import HYBRID, RULES
from ml.retraining.ranking_selection import SELECTION_FILE, encode, selection_artifacts
from ml.retraining.recommendation_health import normal_recommendation_passed
from ml.retraining import recommendation_health as health
from ml.retraining.service_validation import ServiceValidation
from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import recommendation_report


def observation(*, hybrid=True):
    candidate = "rec-2026.12.12-1"
    context = {"candidate_version": candidate, "current_version": "rec-2026.12.11-1", "run_id": "fixture"}
    report = {**recommendation_report(), **context}
    if not hybrid:
        report["ranking"]["ndcg"]["comparison"].update(mean_delta=-.02, ci95=[-.03, -.01])
    policy = encode({"ranking_mode": RULES, "demo_ranking_mode": HYBRID})
    ranker, relation = b"fixture ranker", "fixture-relation"
    files = {"ranker.txt": ranker, "policy.json": policy,
             **selection_artifacts({**context, "targets": load_targets()}, report, ranker, policy, relation)}
    checksums = {name: sha256(data).hexdigest() for name, data in files.items()}
    settings = {"retriever_version": relation, "ranker_version": checksums["ranker.txt"],
                "policy_version": checksums["policy.json"]}
    manifest = encode({"settings": settings, "relation": {"retriever_version": relation}, "checksums": checksums})
    metadata = {"rec_model_version": candidate, "bundle_sha256": sha256(manifest).hexdigest()}
    request_id = "14e6ffd2-a3e2-4404-a49a-3562ea9e48cd"
    response = {"request_id": request_id, "rec_model_version": candidate, "retriever_version": relation,
                "ranker_version": settings["ranker_version"] if hybrid else None,
                "ranking_mode": HYBRID if hybrid else RULES, "recommendation_basis": "personalized",
                "status": "ok", "is_fallback": False, "candidate_count": 3, "recommendations": ["34", "56"]}
    return dict(candidate=candidate, pointer={**metadata, "settings": settings}, manifest=manifest, files=files,
                metadata_before=metadata.copy(), metadata_after=metadata.copy(), http_status=200,
                request_id=request_id, response_request_id=request_id, response=response)


def personal_items(products):
    return [{"item_id": product, "rank": rank, "personalization_sources": ["session_interest"]}
            for rank, product in enumerate(products, 1)]


class RecommendationHealthTests(unittest.TestCase):
    def setUp(self):
        self.data = observation()
        body = self.data["response"]
        body["items"] = personal_items(body["recommendations"])

    def test_replay_generator_uses_detail_context_on_general_endpoint(self):
        request = {"source": "replay", "user_id": "123", "page": "detail",
                   "current_product_id": 100, "pending": False, "replay_status": "replaying",
                   "replay_at": "2019-11-03T13:00:00Z", "replay_run_id": "fixture",
                   "last_action_position": {"run_id": "fixture", "partition": 0, "offset": 5}}
        health.validate_request(request, "fixture")
        for update in ({"source": "web", "raw_session_id": "test"}, {"source": "loadtest"},
                       {"last_action_position": None}, {"replay_run_id": "other"}, {"current_product_id": 0},
                       {"current_product_id": True}, {"current_product_id": None}, {"current_product_id": 2**63},
                       {"pending": True}, {"user_id": "1" * 257}, {"limit": 11}, {"limit": True}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                health.validate_request({**request, **update}, "fixture")
        with self.assertRaises(ValueError):
            health.validate_request(request, None)

    def test_request_must_belong_to_verified_probe_before_promotion(self):
        context = {"model": "rec_model", "run_id": "fixture", "replay_run_id": "replay1"}
        validator = ServiceValidation({"probe_inputs": {}})
        payload = dict(source="web", page="home", pending=False, replay_status="no_replay",
                       raw_session_id="fixture", last_action_position=dict(run_id=None, partition=0, offset=1))
        record = dict(model="rec_model", run_id="fixture", feature_version="v1", post_switch_request=payload)
        with patch.object(validator, "live_feature_version", return_value="v1"), patch(
                "ml.retraining.service_validation.checked_json") as reader:
            reader.return_value = record
            self.assertEqual(payload, validator.recommendation_request(context))
            for change in (dict(run_id="other"), dict(feature_version="v2"), dict(post_switch_request=None),
                           dict(post_switch_request={**payload, "pending": True}),
                           dict(post_switch_request={**payload, "raw_session_id": ""}),
                           dict(post_switch_request={**payload, "last_action_position": {}})):
                reader.return_value = {**record, **change}
                with self.assertRaises(ValueError):
                    validator.recommendation_request(context)

    def test_same_connection_and_unique_request_header(self):
        replies = [Mock(status=200) for _ in range(3)]
        for item in replies:
            item.getheader.side_effect = lambda key: "fixture" if key == "X-Request-ID" else None
            item.read.return_value = b"{}"
        with patch.dict(health.os.environ, MODEL_VERSION_API="https://example.invalid"), patch.object(
                health.Path, "read_text", return_value="fixture"), patch.object(
                health, "HTTPSConnection") as factory, patch.object(health, "uuid4", return_value="fixture"):
            conn = factory.return_value
            conn.getresponse.side_effect = replies
            result = health.observe({"page": "home"})
            self.assertEqual(result["request_id"], result["response_request_id"])
            factory.assert_called_once()
            conn.connect.assert_called_once()
            conn.close.assert_called_once()
            self.assertIs(conn.auto_open, False)
            calls = conn.request.call_args_list
            self.assertEqual([item.args[0] for item in calls], ["GET", "POST", "GET"])
            self.assertEqual(calls[1].args[3]["X-Request-ID"], "fixture")
            self.assertEqual(calls[0].args[1], calls[2].args[1])
            replies[0].status = 302
            conn.getresponse.side_effect = replies
            with self.assertRaises(ValueError):
                health.observe({"page": "home"})

    def test_current_promotion_and_response_must_both_match(self):
        data = self.data.copy()
        name, pointer = data.pop("candidate"), data.pop("pointer")
        objects = {**data.pop("files"), "bundle.json": data.pop("manifest")}
        pointer["bundle_key"] = "fixture/bundle.json"
        intent = dict(action="promote", run_id="fixture", trial_id="fixture", target_version=name)
        pub = Mock()
        pub.current.return_value = {**pointer, "publication": {"intent": intent}}
        pub.verified_candidate.return_value = pointer
        def check(source="web"):
            return health.check_published({"run_id": "fixture"}, name, {"source": source})
        with patch("mlops.model_versions.configured_publisher", return_value=pub), patch(
                "ml.conversion_model.models.logistic.bundle_registry.object_bytes",
                side_effect=lambda _s3, _bucket, key: (objects[key.split("/")[-1]], None)), patch.object(
                health, "observe", return_value=data) as api:
            self.assertTrue(check())
            items = data["response"].pop("items")
            self.assertFalse(check())
            data["response"]["recommendation_basis"] = "ranked"
            self.assertFalse(check())
            with patch("builtins.print") as logged:
                self.assertTrue(check("replay"))
            data["response"]["items"] = items
            receipt = json.loads(logged.call_args.args[0].split(" ", 1)[1])
            self.assertEqual((receipt["status"], receipt["ranking_mode"], receipt["returned"]),
                             ("pass", data["response"]["ranking_mode"], 2))
            self.assertNotIn("recommendations", receipt)
            self.assertFalse(health.check_published({"run_id": "fixture"}, name,
                                                    {"source": "replay", "limit": 1}))
            data["response"]["is_fallback"] = True
            with patch("builtins.print") as logged:
                self.assertFalse(check("replay"))
            failure = json.loads(logged.call_args.args[0].split(" ", 1)[1])
            self.assertEqual((failure["status"], failure["is_fallback"]), ("failed", True))
            intent["run_id"] = "different"
            api.reset_mock()
            self.assertFalse(check())
            api.assert_not_called()

    def test_matching_version_and_digest_require_a_normal_response(self):
        self.assertTrue(normal_recommendation_passed(**self.data))
        self.data["response"].update(status="fallback", is_fallback=True, fallback_reason="redis_timeout")
        self.assertFalse(normal_recommendation_passed(**self.data))

    def test_explicit_false_and_ok_are_both_required(self):
        for field, value in (("status", "fallback"), ("fallback_reason", "redis_timeout"),
                             ("is_fallback", True), ("is_fallback", 0), ("is_fallback", "false"),
                             ("is_fallback", None), ("recommendation_basis", "product_relations")):
            with self.subTest(field=field, value=value):
                self.assertFalse(self.with_body(**{field: value}))
        del self.data["response"]["is_fallback"]
        self.assertFalse(normal_recommendation_passed(**self.data))

    def with_body(self, **changes):
        return normal_recommendation_passed(**{**self.data, "response": {**self.data["response"], **changes}})

    def test_version_checksum_and_request_must_stay_bound(self):
        for record in ("pointer", "metadata_before", "metadata_after", "response"):
            for key, value in (("rec_model_version", "old"), ("bundle_sha256", "a" * 64)):
                with self.subTest(record=record, key=key):
                    changed = {**self.data, record: {**self.data[record], key: value}}
                    self.assertFalse(normal_recommendation_passed(**changed))
        for key, value in (("http_status", 503), ("response_request_id", "other"), ("request_id", "")):
            with self.subTest(field=key):
                self.assertFalse(normal_recommendation_passed(**{**self.data, key: value}))
        self.assertFalse(self.with_body(request_id="other"))

    def test_mode_must_follow_the_bundled_decision(self):
        self.assertFalse(self.with_body(ranking_mode=RULES, ranker_version=None))
        self.assertFalse(self.with_body(retriever_version="old"))
        self.assertFalse(self.with_body(ranker_version=None))
        self.data = observation(hybrid=False)
        self.data["response"]["items"] = personal_items(self.data["response"]["recommendations"])
        self.assertTrue(self.with_body(recommendation_basis="ranked"))
        self.assertFalse(self.with_body(ranking_mode=HYBRID))

    def test_changed_or_missing_inputs_are_rejected(self):
        for name, value in self.data["files"].items():
            with self.subTest(component=name):
                changed = {**self.data["files"], name: value + b" "}
                self.assertFalse(normal_recommendation_passed(**{**self.data, "files": changed}))
        del self.data["files"][SELECTION_FILE]
        self.assertFalse(normal_recommendation_passed(**self.data))

    def test_rehashed_selection_cannot_overrule_the_evaluated_decision(self):
        files = self.data["files"]
        files[SELECTION_FILE] = encode({**json.loads(files[SELECTION_FILE]), "ranking_mode": RULES,
                                        "decision": "keep_rules", "mode": "rules"})
        manifest = json.loads(self.data["manifest"])
        manifest["checksums"][SELECTION_FILE] = sha256(files[SELECTION_FILE]).hexdigest()
        self.data["manifest"] = encode(manifest)
        for key in ("pointer", "metadata_before", "metadata_after"):
            self.data[key]["bundle_sha256"] = sha256(self.data["manifest"]).hexdigest()
        self.assertFalse(self.with_body(ranking_mode=RULES, ranker_version=None))

    def test_empty_duplicate_or_malformed_recommendations_fail(self):
        for products in ([], None, ["1", "1"], ["0"], [True], ["10", "20", "30", "40"]):
            with self.subTest(products=products):
                self.assertFalse(self.with_body(recommendations=products, items=personal_items(products or [])))
        self.assertFalse(self.with_body(candidate_count=True))
        products = [str(item) for item in range(1, 11)]
        for rows, count, passed in ((products, 100, True), (products + ["11"], 100, False),
                                    (products, 101, False)):
            self.assertEqual(self.with_body(recommendations=rows, items=personal_items(rows),
                                            candidate_count=count), passed)

    def test_returned_items_match_the_displayed_ids_and_one_based_ranks(self):
        first = {"item_id": "34", "rank": 1, "personalization_sources": ["session_interest"]}
        second = {"item_id": "56", "rank": 2}
        self.assertTrue(self.with_body(items=[first, second]))
        for items in (None, {}, [], [first], [first, None], [first, second, first],
                      [first, dict(second, item_id="74")], [second, first],
                      [first, dict(second, rank=1)], [dict(first, rank=True), second]):
            with self.subTest(items=items):
                self.assertFalse(self.with_body(items=items))

    def test_web_needs_at_least_one_personal_item_in_either_ranking_mode(self):
        first = {"item_id": "34", "rank": 1}
        second = {"item_id": "56", "rank": 2}
        for hybrid in (False, True):
            self.data = observation(hybrid=hybrid)
            self.assertFalse(self.with_body())
            self.assertTrue(self.with_body(recommendation_basis="ranked"))
            self.assertTrue(self.with_body(recommendation_basis="ranked", items=[first, second]))
            for sources in (None, [], "session_interest", ["popular"], ["cf"]):
                with self.subTest(hybrid=hybrid, sources=sources):
                    self.assertFalse(self.with_body(items=[first, dict(second, personalization_sources=sources)]))
            for source in ("session_interest", "prior_visit_interest"):
                item = dict(second, personalization_sources=[source])
                self.assertTrue(self.with_body(items=[first, item]))
                self.assertFalse(self.with_body(items=[first, dict(item, product_id="99")]))

    def test_cf_requires_a_related_product_that_the_screen_can_use(self):
        first = {"item_id": "34", "rank": 1, "personalization_sources": ["cf"]}
        second = {"item_id": "56", "rank": 2}
        for related in (None, [], "78", [None, True, "", "0", "01", "-1", "7a", "1" * 20]):
            with self.subTest(related=related):
                self.assertFalse(self.with_body(items=[dict(first, related_product_ids=related), second]))
        self.assertTrue(self.with_body(items=[dict(first, related_product_ids=["0", "1" * 19]), second]))

    def test_product_id_length_limit_is_specific_to_the_web_shelf(self):
        for length in (19, 20):
            products = ["1" * length]
            body = dict(recommendations=products, items=personal_items(products))
            with self.subTest(length=length):
                self.assertEqual(self.with_body(**body), length == 19)
                self.assertTrue(self.with_body(**body, recommendation_basis="ranked"))

    def test_missing_or_incomplete_api_evidence_cannot_pass(self):
        for key in ("response", "metadata_before", "metadata_after", "pointer", "manifest", "files"):
            with self.subTest(key=key):
                self.assertFalse(normal_recommendation_passed(**{**self.data, key: None}))
        for key in ("request_id", "rec_model_version", "ranking_mode", "status", "recommendations"):
            with self.subTest(key=key):
                incomplete = {k: v for k, v in self.data["response"].items() if k != key}
                self.assertFalse(normal_recommendation_passed(**{**self.data, "response": incomplete}))


if __name__ == "__main__":
    unittest.main()
