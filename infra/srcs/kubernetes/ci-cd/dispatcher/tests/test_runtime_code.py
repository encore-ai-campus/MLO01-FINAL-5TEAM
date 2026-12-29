"""Offline tests. No API, workload execution or real ConfigMap data."""
import ast
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import yaml

from test_release import ARGO
import external_refs as refs
import gitops_cutover as cutover
import runtime_code as code


def deployment(dep):
    spec = code.MOUNTS[dep]
    config = dict(name=spec.config, defaultMode=420)
    if dep == code.WATCHER:
        mounts = [dict(name="files", mountPath=spec.directory, readOnly=True)]
    else:
        mounts = [dict(name="files", mountPath=spec.directory + "/" + f, readOnly=True, subPath=f)
                  for f in spec.files]
    pod = dict(volumes=[dict(name="files", configMap=config)],
               containers=[dict(name=spec.container, volumeMounts=mounts)])
    if dep == code.REDIS:
        pod["containers"][0]["image"] = code.LEGACY_IMAGE
    return dict(kind="Deployment", metadata=dict(name=dep), spec=dict(template=dict(spec=pod)))


def config(dep):
    spec = code.MOUNTS[dep]
    data = {key: (code.ROOT / rel).read_text(encoding="utf8")
            for key, rel in spec.files.items()}
    return dict(kind="ConfigMap", metadata=dict(name=spec.config), data=data)


class RuntimeCode(unittest.TestCase):
    def setUp(self):
        self.owners = [m.config for m in code.MOUNTS.values()]
        self.rules = dict(applications=list(code.APPS), configMaps={},
                          externalConfigMaps=dict(runtimeMounts=self.owners))
        self.docs = {dep: deployment(dep) for dep in code.MOUNTS}
        self.maps = {m.config: config(dep) for dep, m in code.MOUNTS.items()}
        self.rendered = {app: [self.docs[n] for n in code.targets([app])] for app in code.APPS}

    def reviewed_fixture(self):
        value = code.source_digest(code.MOUNTS[code.REDIS], "redis_kafka.py")
        self.enterContext(patch.object(code, "LEGACY_DIGEST", value))
        self.enterContext(patch.dict(code.os.environ, CD_REDIS_LEGACY_SHA256=value))

    def test_legacy_needs_review_and_native_keeps_watcher(self):
        app = code.REDIS
        with patch.dict(code.os.environ, CD_REDIS_LEGACY_SHA256=""), self.assertRaisesRegex(ValueError, "review"):
            code.legacy_digest()
        pod = self.docs[app]["spec"]["template"]["spec"]
        pod["volumes"].clear()
        c = pod["containers"][0]
        c["volumeMounts"].clear()
        with self.assertRaises(ValueError):
            code.redis_mode(pod)
        c["image"] = code.LEGACY_IMAGE.split("38d0e69")[0] + "abcdef0@sha256:" + "a"*64
        needed = code.bindings({app: self.rendered[app]}, self.rules)
        watcher = code.MOUNTS[code.WATCHER].config
        self.assertEqual(set(needed), {("configmap", watcher, False)})
        code.verify([app], {watcher: code.WATCHER_DIGESTS}, redis="image")
        for path in ("/opt/data06", "/opt/data06/replay_policy.py", "/opt/data06/redis_kafka.py"):
            c["volumeMounts"] = [dict(mountPath=path)]
            with self.assertRaisesRegex(ValueError, "shadowed"):
                code.redis_mode(pod)

    def test_mapping_and_sources(self):
        refs_required = refs.requirements(self.rendered, self.rules)
        self.assertEqual(sum(map(len, refs_required.values())), 7)
        self.assertEqual(refs_required["configmap", code.MOUNTS[code.WATCHER].config, False],
                         {"verify-saved-restart.py", "partitioned_restart.py"})
        self.assertEqual(code.ROOT, ARGO.parents[4])
        self.assertEqual(code.MOUNTS["frontend"].files["replay_clock.py"], "web/store/replay_clock.py")
        self.assertEqual(sum(bool(f) for m in code.MOUNTS.values() for f in m.files.values()), 7)
        self.owners.pop()
        with self.assertRaises(ValueError):
            refs.requirements(self.rendered, self.rules)

    def test_bad_mount(self):
        for name, change in (("optional", {"optional": True}),
                             ("remap", {"items": [dict(key="other", path="refined.py")]})):
            doc = deepcopy(self.docs["delta-loader"])
            doc["spec"]["template"]["spec"]["volumes"][0]["configMap"].update(change)
            with self.subTest(name=name), self.assertRaises(ValueError):
                code.bindings({"delta": [doc]}, self.rules)
        for field, value in (("mountPath", "/other"), ("readOnly", False), ("subPath", "other.py")):
            doc = deepcopy(self.docs["frontend"])
            doc["spec"]["template"]["spec"]["containers"][0]["volumeMounts"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                code.bindings({"frontend": [doc]}, self.rules)

    def test_shadowed_and_shared(self):
        pod = self.docs["frontend"]["spec"]["template"]["spec"]
        for mount in ("/app", "/app/store", "/app/store/replay_clock.py"):
            pod["containers"][0]["volumeMounts"].append(dict(name="unexpected", mountPath=mount))
            with self.assertRaises(ValueError):
                code.check_mount("frontend", pod)
            pod["containers"][0]["volumeMounts"].pop()
        pod["initContainers"] = [dict(name="copy", volumeMounts=[dict(name="files", mountPath="/tmp")])]
        with self.assertRaises(ValueError):
            code.check_mount("frontend", pod)

    def test_strict_content_inventory(self):
        cm = config(code.WATCHER)
        for bad in (dict(cm, kind="Secret"), dict(cm, binaryData={"extra": "x"}),
                    dict(cm, data={}), dict(cm, data=dict(cm["data"], extra="x")),
                    dict(cm, metadata=dict(cm["metadata"], deletionTimestamp="pending"))):
            with self.assertRaises(ValueError):
                code.snapshot([bad])
        with self.assertRaises(ValueError):
            code.snapshot([cm, cm])
        with self.assertRaises(ValueError):
            json.loads('{"a":{"k":1,"k":2}}', object_pairs_hook=code.unique)

    def test_content_matches_trusted_source_only(self):
        for dep, spec in code.MOUNTS.items():
            for key, path in spec.files.items():
                objects = [config(n) for n in code.targets([spec.app])]
                hashes = code.snapshot(objects)
                self.assertEqual(hashes[spec.config][key], code.digest((code.ROOT/path).read_bytes()))
                hashes[spec.config][key] = "0"*64
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, key + ": runtime code differs"):
                    code.verify([spec.app], hashes)

    def test_watcher_pair_and_consumer_are_checked_together(self):
        self.reviewed_fixture()
        app = "redis-consumer"
        docs = self.rendered[app]
        maps = [self.maps[m.config] for m in code.targets([app]).values()]
        hashes = code.snapshot(maps)
        watcher = code.MOUNTS[code.WATCHER]
        self.assertEqual(hashes[watcher.config], code.WATCHER_DIGESTS)
        for key in watcher.files:
            ast.parse(self.maps[watcher.config]["data"][key])
        with TemporaryDirectory() as tmp:
            args = SimpleNamespace(app=app, runtime_hashes=Path(tmp)/"proof.json")
            args.runtime_hashes.write_text(json.dumps(hashes))
            cutover.check_runtime_inputs(args, {"items": docs}, docs)
            hashes[code.MOUNTS[app].config]["redis_kafka.py"] = "0"*64
            args.runtime_hashes.write_text(json.dumps(hashes))
            with self.assertRaisesRegex(ValueError, "redis_kafka.py: runtime code differs"):
                cutover.check_runtime_inputs(args, {"items": docs}, docs)

    def test_watcher_reference_cannot_be_learned_from_live_data(self):
        spec = code.MOUNTS[code.WATCHER]
        hashes = code.snapshot(self.maps.values())
        with patch.dict(code.WATCHER_DIGESTS, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "watcher reference"):
                code.verify(code.APPS, hashes)
        with TemporaryDirectory() as tmp, patch.object(code, "ROOT", Path(tmp)):
            with self.assertRaisesRegex(ValueError, "runtime source"):
                code.bindings(self.rendered, self.rules)
            for key, relative in spec.files.items():
                path = Path(tmp) / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(self.maps[spec.config]["data"][key].encode() + b" ")
            with self.assertRaisesRegex(ValueError, "watcher reference"):
                code.bindings(self.rendered, self.rules)

    def test_watcher_rechecked_after_promotion(self):
        self.reviewed_fixture()
        client = Mock()
        client.get.side_effect = lambda kind, name: (self.maps if kind == "configmap" else self.docs)[name]
        app = ["redis-consumer"]
        body = self.maps[code.MOUNTS[code.WATCHER].config]["data"]
        key = "partitioned_restart.py"
        body[key] = body[key].replace("\n", "\r\n")
        code.live_check(client, app)
        body[key] += " "
        with self.assertRaisesRegex(ValueError, "partitioned_restart.py: runtime code differs"):
            code.live_check(client, app)
        del body[key]
        with self.assertRaisesRegex(ValueError, "unexpected runtime file set"):
            code.live_check(client, app)

    def test_rollback_requires_original_code_even_after_unmount(self):
        self.reviewed_fixture()
        app = code.REDIS
        client = Mock()
        client.remote.return_value = yaml.safe_dump_all(self.rendered[app])
        client.kube.return_value = "redis_kafka.py\npartitioned_restart.py\nverify-saved-restart.py\n"
        client.get.side_effect = lambda kind, name: (self.maps if kind == "configmap" else self.docs)[name]
        pod = self.docs[app]["spec"]["template"]["spec"]
        pod["volumes"].clear()
        c = pod["containers"][0]
        c["volumeMounts"].clear()
        c["image"] = code.LEGACY_IMAGE.split("38d0e69")[0] + "abcdef0@sha256:" + "a"*64
        with patch.object(refs.subprocess, "check_output", return_value=yaml.safe_dump(self.rules)):
            recheck = refs.guard(client, ".", [app], "a"*40, "a"*40)
            cm = self.maps[code.MOUNTS[app].config]["data"]
            cm["redis_kafka.py"] += " "
            with self.assertRaises(RuntimeError):
                refs.guard(client, ".", [app], "a"*40, "a"*40)
            self.docs[app] = deployment(app)
            with self.assertRaisesRegex(ValueError, "runtime code differs"):
                recheck()

    def test_release_and_recheck(self):
        client = Mock()
        client.remote.return_value = yaml.safe_dump(self.docs["frontend"])
        cm = self.maps[code.MOUNTS["frontend"].config]
        client.kube.return_value = "replay_clock.py\n"
        client.get.side_effect = lambda kind, name: (self.maps if kind == "configmap" else self.docs)[name]
        key = "replay_clock.py"
        cm["data"][key] = cm["data"][key].replace("\n", "\r\n")
        with patch.object(refs.subprocess, "check_output", return_value=yaml.safe_dump(self.rules)):
            recheck = refs.guard(client, ".", ["frontend"], "a"*40, "b"*40)
            recheck()
            cm["data"][key] = "# unexpected file body"
            with self.assertRaisesRegex(ValueError, "runtime code differs"):
                recheck()
            with self.assertRaises(RuntimeError):
                refs.guard(client, ".", ["frontend"], "a"*40, "a"*40)
            self.assertNotIn("unexpected file body", str(client.audit.call_args_list))

    def test_cutover_needs_evidence_and_actual_mounts(self):
        live = dict(items=[deepcopy(self.docs["frontend"])])
        with TemporaryDirectory() as tmp:
            args = SimpleNamespace(app="frontend", runtime_hashes=None)
            with self.assertRaisesRegex(ValueError, "runtime-hashes"):
                cutover.check_runtime_inputs(args, live, self.rendered["frontend"])
            args.runtime_hashes = Path(tmp)/"proof.json"
            args.runtime_hashes.write_text(json.dumps(code.snapshot([config("frontend")])))
            cutover.check_runtime_inputs(args, live, self.rendered["frontend"])
            live["items"][0]["spec"]["template"]["spec"]["volumes"].clear()
            with self.assertRaises(ValueError):
                cutover.check_runtime_inputs(args, live, self.rendered["frontend"])

    def test_unrelated_app_does_not_read_code(self):
        client = Mock()
        code.live_check(client, ["backend", "airflow", "day-close"])
        self.assertFalse(client.mock_calls)
