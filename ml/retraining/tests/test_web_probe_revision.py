"""Web probe checks with local objects only. No calls to a live service."""

from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from ml.retraining import recommendation_health as health
from ml.retraining.service_validation import CheckedRecommendationInputs
from ml.retraining.tests.test_recommendation_health import observation, personal_items


class WebProbeTests(unittest.TestCase):
    def setUp(self):
        self.context = dict(model="rec_model", run_id="fixture")
        self.payload = dict(page="home", pending=False, replay_status="no_replay", raw_session_id="private",
                            last_action_position=dict(run_id=None, partition=1, offset=7))
        self.record = dict(**self.context, feature_version="v1", post_switch_request=self.payload,
                           source_feature_revision="web:writer:1:6", source_response_sha256="a" * 64)
        source = Mock()
        source.spec = {"service_validation": {"probe_inputs": {}}}
        self.inputs = CheckedRecommendationInputs(source)
        self.enterContext(patch.object(self.inputs.validation, "live_feature_version", return_value="v1"))
        self.enterContext(patch("ml.retraining.service_validation.checked_json", return_value=self.record))

    def test_invalid_position_blocks_before_publication(self):
        for invalid in (None, 3, "", ":1:6", "writer:0:6", "writer:1:8", "writer:1:-1", "writer:1:1.0"):
            self.record["source_feature_revision"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.inputs.validation.recommendation_request(self.context)
        del self.record["source_feature_revision"]
        with self.assertRaises(ValueError):
            self.inputs.validation.recommendation_request(self.context)

    def test_replay_uses_its_own_clock(self):
        self.context["replay_run_id"] = "run"
        self.payload.update(source="replay", replay_status="replaying", replay_run_id="run",
                            user_id="12", replay_at="2019-11-27T00:00:00Z",
                            last_action_position=dict(run_id="run", partition=0, offset=5))
        self.payload.pop("raw_session_id")
        self.assertEqual(self.inputs.validation.recommendation_request(self.context), self.payload)

    def _published(self):
        data = observation()
        name, pointer = data.pop("candidate"), data.pop("pointer")
        objects = {**data.pop("files"), "bundle.json": data.pop("manifest")}
        pointer["bundle_key"] = "fixture/bundle.json"
        intent = dict(action="promote", run_id="fixture", trial_id="fixture", target_version=name)
        pub = Mock()
        pub.current.return_value = {**pointer, "publication": {"intent": intent}}
        pub.verified_candidate.return_value = pointer
        self.enterContext(patch("mlops.model_versions.configured_publisher", return_value=pub))
        self.enterContext(patch("ml.conversion_model.models.logistic.bundle_registry.object_bytes",
                                side_effect=lambda _s3, _bucket, key: (objects[key.split("/")[-1]], None)))
        api = self.enterContext(patch.object(health, "observe", return_value=data))
        body = data["response"]
        body.update(items=personal_items(body["recommendations"]), screen_writer_run_id="web:writer",
                    feature_revision="web:writer:1:6")
        return name, api, body

    def test_duplicate_checkpoint_can_be_ahead_of_last_accepted_action(self):
        name, api, _ = self._published()
        original = deepcopy(self.payload)
        with patch("builtins.print") as log:
            self.assertTrue(self.inputs.published_recommendation_passed(self.context, name))
        api.assert_called_once_with(original)
        self.assertNotIn("private", log.call_args.args[0])
        self.assertNotIn("web:writer", log.call_args.args[0])

    def test_different_action_or_writer_fails_even_for_personalized_response(self):
        name, _, body = self._published()
        for field, value in (("feature_revision", "web:writer:1:7"), ("feature_revision", None),
                             ("screen_writer_run_id", "other"), ("screen_writer_run_id", None)):
            with self.subTest(field=field, value=value), patch.dict(body), patch("builtins.print"):
                if value is None:
                    del body[field]
                else:
                    body[field] = value
                self.assertFalse(self.inputs.published_recommendation_passed(self.context, name))
