import unittest
from unittest.mock import Mock, patch

import yaml

from test_release import ARGO
import external_refs as refs

RULES = {"applications": {"frontend": "apps/frontend"}, "configMaps": {"frontend": ["runtime"]},
         "externalConfigMaps": {"pipeline": ["pipeline-config"]}}


def pod(**extra):
    return dict(kind="Pod", metadata={"name": "test"}, spec=dict(containers=[{}], **extra))


def collect(*docs):
    return refs.requirements({"frontend": docs}, RULES)


class References(unittest.TestCase):
    def test_nested(self):
        template = pod(imagePullSecrets=[dict(name="team5-dockerhub")],
                       initContainers=[dict(envFrom=[dict(secretRef=dict(name="frontend-env"))])])
        for key in ("daily-task.yaml", "pod_template_file.yaml", "job.yaml"):
            inner = template if key != "job.yaml" else dict(kind="Job", metadata={}, spec=dict(template=template))
            needed = collect(dict(kind="ConfigMap", metadata=dict(name="runtime"), data={key: yaml.safe_dump(inner)}))
            self.assertIn("REDIS_URL", needed["secret", "frontend-env", False])
            self.assertEqual(needed["secret", "team5-dockerhub", False], {".dockerconfigjson"})

    def test_projected_and_subpath(self):
        obj = pod(volumes=[dict(name="keys", projected=dict(sources=[
            dict(secret=dict(name="recommendation-token", items=[dict(key="recommendation_token", path="alias")]))])),
            dict(name="code", configMap=dict(name="pipeline-config"))])
        obj["spec"]["containers"][0]["volumeMounts"] = [dict(name="code", subPath="loader.py")]
        needed = collect(obj)
        self.assertEqual(needed["secret", "recommendation-token", False], {"recommendation_token"})
        self.assertEqual(needed["configmap", "pipeline-config", False], {"loader.py"})

    def test_unknown_and_wrong_key(self):
        for field, name, key in (("secretKeyRef", "frontend-env", "unknown"),
                                 ("secretKeyRef", "other", "REDIS_URL"),
                                 ("configMapKeyRef", "pipeline-typo", "RUN_ID")):
            obj = pod()
            obj["spec"]["containers"][0]["env"] = [dict(valueFrom={field: dict(name=name, key=key)})]
            with self.assertRaises(ValueError):
                collect(obj)

    def test_managed(self):
        cm = dict(kind="ConfigMap", metadata=dict(name="runtime-abcdefgh12"), data=dict(PORT="8080"))
        obj = pod()
        ref = dict(name="runtime-abcdefgh12", key="PORT")
        obj["spec"]["containers"][0]["env"] = [dict(valueFrom=dict(configMapKeyRef=ref))]
        self.assertEqual(collect(cm, obj), {})
        ref["key"] = "MISSING"
        with self.assertRaises(ValueError):
            collect(cm, obj)

    def test_optional_cannot_hide_required(self):
        optional = ("secret", "recommendation-token", True)
        required = ("secret", "recommendation-token", False)
        lookup = Mock(return_value=set())
        self.assertEqual(len(refs.verify({optional: {"recommendation_token"}}, lookup)), 1)
        with self.assertRaises(ValueError):
            refs.verify({optional: set(), required: {"recommendation_token"}}, lookup)
        lookup.reset_mock()
        lookup.return_value = {"recommendation_token"}
        self.assertEqual(refs.verify({optional: set(), required: {"recommendation_token"}}, lookup), [])
        lookup.assert_called_once()

    def test_remote_only_key_names(self):
        cd = Mock()
        cd.remote.return_value = yaml.safe_dump(pod(imagePullSecrets=[dict(name="team5-dockerhub")]))
        cd.kube.return_value = ".dockerconfigjson\n"
        with patch.object(refs.subprocess, "check_output", return_value=yaml.safe_dump(RULES)):
            refs.guard(cd, ".", ["frontend"], "a"*40, "b"*40)
            self.assertEqual(cd.remote.call_args.args[-1], "b"*40)
            self.assertEqual(cd.kube.call_args.args, ("get", "secret", "team5-dockerhub",
                                                     "--ignore-not-found", "-o", refs.KEYS))
            cd.kube.return_value = "wrong-key\n"
            with self.assertRaises(RuntimeError):
                refs.guard(cd, ".", ["frontend"], "a"*40, "b"*40)
            cd.kube.side_effect = RuntimeError("private-error")
            with self.assertRaises(RuntimeError):
                refs.guard(cd, ".", ["frontend"], "a"*40, "b"*40)
            self.assertNotIn("private-error", str(cd.audit.call_args_list))

    def test_namespace_and_secret_doc(self):
        obj = pod()
        obj["metadata"]["namespace"] = "other"
        for doc in (obj, dict(kind="Secret", metadata={})):
            with self.assertRaises(ValueError):
                collect(doc)
