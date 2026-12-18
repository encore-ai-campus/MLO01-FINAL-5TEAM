"""Exercise the archived VM runner with synthetic records. Never start its systemd service."""
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from mlops.deploy.airflow import day_close_ssh
from reco.replay_resume import boundary_context, canonical


ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / "mlops/deploy/day-close-286"


def load_source(name):
    spec = spec_from_file_location(name, ARCHIVE / (name + ".py"))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VMRunnerTests(TestCase):
    def test_release_image_and_retry(self):
        from types import SimpleNamespace

        args = SimpleNamespace(namespace='default', template=ARCHIVE / 'batch-template.json')
        job = json.loads(args.template.read_bytes())
        pod = job['spec']['template']['spec']
        image = 'seonghyeonjo2/final-project:daily-batch-sha-1234567@sha256:' + 'a' * 64
        for item in pod['initContainers'] + pod['containers']:
            item['image'] = image
        data = {'data': {'job.yaml': json.dumps(job), 'image': image}}
        with patch.object(self.runner, 'kube', side_effect=['', json.dumps(data)]) as kube:
            _, actual = self.runner.release_input(args, 'day-close-r-a1-auto', 1)
            self.assertEqual(actual, image)
            self.assertEqual(kube.call_args.args[2:4], ('configmap', 'day-close-template'))
        with patch.object(self.runner, 'kube', return_value=json.dumps(job)) as kube:
            _, actual = self.runner.release_input(args, 'day-close-r-a2-auto', 2)
            self.assertEqual(actual, image)
            self.assertEqual(kube.call_args.args[3], 'day-close-r-a1-auto')
            self.assertEqual(kube.call_count, 1)
        data['data']['image'] = 'untrusted'
        with patch.object(self.runner, 'kube', side_effect=['', json.dumps(data)]), self.assertRaises(ValueError):
            self.runner.release_input(args, 'day-close-r-a1-auto', 1)

    def setUp(self):
        with patch.object(sys, "path", [str(ROOT / "data-pipeline/data09"), *sys.path]):
            self.runner = load_source("boundary_runner")
            self.entry = load_source("boundary_entry")
        self.run_id = "fixture-286"
        self.at = "2019-11-02T00:00:00Z"
        self.context = boundary_context(self.run_id, self.at, "behavior", {"0": 42})
        self.record = dict(self.context, schema_version=1, record_kind="day_boundary",
                           offset_semantics="next_offset_exclusive")

    def test_airflow_and_vm_agree_on_job_identity_stages_and_retry(self):
        plans = Path(self.enterContext(TemporaryDirectory()))
        base = plans / self.run_id
        base.mkdir()
        command = ["python3", "-B", str(ARCHIVE / "boundary_runner.py"), "--automatic", "--online",
                   "--spark-publisher", "--online-redis-secret", "fixture-redis", "--run-id", self.run_id,
                   "--action-topic", "behavior", "--refined-topic", "clean", "--redis-group", "fixture",
                   "--kafka", "fixture", "--bronze-root", "s3a://fixture/bronze", "--silver-root", "s3a://fixture/silver",
                   "--october-parquet", "/state/example", "--template", str(ARCHIVE / "batch-template.json"),
                   "--image", "example.invalid/day:1", "--watch", "--submit"]
        (base / "launch-plan.json").write_text(canonical(dict(run_id=self.run_id, command_without_start_offsets=command)))
        (base / "start-offsets.json").write_text(canonical(dict(run_id=self.run_id, behavior={"0": 7})))
        pin = dict(delta_version=0, completion_sha256="a" * 64, silver=f"s3a://fixture/silver/{self.run_id}/silver_behavior")
        jobs = {}

        def kube(namespace, *args, stdin=None):
            self.assertEqual(namespace, "default")
            if args[:2] == ("get", "job"):
                return json.dumps(jobs[args[2]]) if args[2] in jobs else ""
            self.assertEqual(args, ("create", "-f", "-"))
            job = json.loads(stdin)
            name = job["metadata"]["name"]
            self.assertNotIn(name, jobs)
            jobs[name] = job
            return name

        def launch(argv, **kwargs):
            self.assertNotIn("--watch", argv)
            with patch.object(sys, "argv", argv[2:]):
                self.runner.main()

        self.enterContext(patch.object(self.runner, "pod_json", return_value={self.at: canonical(self.record)}))
        self.enterContext(patch.object(self.runner, "kube", side_effect=kube))
        self.enterContext(patch.object(day_close_ssh, "get_job", side_effect=jobs.get))
        self.enterContext(patch.object(day_close_ssh, "read_pin", return_value=pin))
        submit = self.enterContext(patch.object(day_close_ssh.subprocess, "run", side_effect=launch))
        first = day_close_ssh.reconcile(self.context, plans)
        self.assertEqual(first["status"], "waiting")
        self.assertEqual(first, day_close_ssh.reconcile(self.context, plans))
        jobs[first["job"]]["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
        retry = dict(self.context, pin=pin, attempt=2)
        second = day_close_ssh.reconcile(retry, plans)
        self.assertEqual(second["status"], "waiting")
        self.assertTrue(second["job"].endswith("2019-11-01-a2-auto"))
        completed = jobs[second["job"]]
        completed["status"] = {"conditions": [{"type": "Complete", "status": "True"}], "succeeded": 1}
        self.assertEqual(day_close_ssh.reconcile(retry, plans)["status"], "complete")
        self.assertEqual(submit.call_count, 2)
        selected = self.entry.select_existing(jobs[first["job"]], list(jobs.values()))
        self.assertEqual(selected["metadata"]["name"], second["job"])

    def test_delta_hint_requires_the_boundary_offsets_for_the_right_topic(self):
        line = "DATA07_SPLIT " + canonical(dict(stage="delta", end_offsets=canonical({"behavior": {"0": 42}})))
        progress = self.entry.last_delta_progress(line + "\nDATA07_SPLIT malformed")
        self.assertTrue(self.entry.delta_covers_boundary(self.record, progress))
        for wrong in (None, {"clean": {"0": 42}}, {"behavior": {"0": 41}}):
            self.assertFalse(self.entry.delta_covers_boundary(self.record, wrong))
