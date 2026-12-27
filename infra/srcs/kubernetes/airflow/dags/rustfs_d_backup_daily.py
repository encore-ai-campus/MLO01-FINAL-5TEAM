import json
import logging
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pendulum
from airflow.sdk import DAG, Param, get_current_context, task
from airflow.timetables.trigger import CronTriggerTimetable
from kubernetes.client import models as k8s

DAG_ID = "rustfs_d_backup_daily"
HOST = "Playdata@192.168.0.240"
SSH_DIR = Path("/run/backup-ssh")
IMAGE = "seonghyeonjo2/final-project:airflow-backup-ssh-v1@sha256:415e7240ed2ed8932c0e9e25a35756aed1aecbb03eb4a2887e6c08fbef3b2e15"

def notify_failure(context):
    run = context["dag_run"]
    test = (run.conf or {}).get("alert_test") is True
    run_id = str(run.run_id).replace("`", "")[:240]
    embed = {
        "title": ("[시험] " if test else "") + "RustFS · 백업 또는 검증 실패",
        "description": f"DESKTOP-TTAAHQ4 · D드라이브 · `backup_and_verify` 로그 확인\n`{run_id}`",
        "color": 0x9865EF if test else 0xED4245,
    }
    url = Path("/run/backup-discord/url").read_text().strip()
    request = Request(url + "?wait=true", data=json.dumps({
        "username": "Airflow 백업", "embeds": [embed], "allowed_mentions": {"parse": []},
    }).encode(), headers={"Content-Type": "application/json", "User-Agent": "team5-airflow/1.0"})
    try:
        with urlopen(request, timeout=15) as response:
            message_id = json.load(response)["id"]
    except (HTTPError, URLError) as error:
        raise RuntimeError(f"Discord delivery failed ({getattr(error, 'code', type(error).__name__)})") from None
    logging.info("backup_failure_discord_message_id=%s run_id=%s", message_id, run.run_id)

worker = k8s.V1Pod(spec=k8s.V1PodSpec(
    containers=[k8s.V1Container(name="base", image=IMAGE,
        resources=k8s.V1ResourceRequirements(requests={"cpu": "100m", "memory": "512Mi"}),
        volume_mounts=[
            k8s.V1VolumeMount(name="backup-ssh", mount_path=str(SSH_DIR), read_only=True),
        ])],
    volumes=[
        k8s.V1Volume(name="backup-ssh", secret=k8s.V1SecretVolumeSource(secret_name="airflow-backup-ssh")),
    ],
))

with DAG(
    dag_id=DAG_ID,
    schedule=CronTriggerTimetable("0 0 * * *", timezone="Asia/Seoul", run_immediately=True),
    start_date=pendulum.datetime(2026, 12, 7, tz="Asia/Seoul"),
    catchup=False, max_active_runs=1, is_paused_upon_creation=True,
    on_failure_callback=notify_failure,
    params={"alert_test": Param(False, type="boolean")},
    tags=["backup", "rustfs"],
) as dag:
    @task(task_id="backup_and_verify", retries=0, execution_timeout=timedelta(hours=2),
          executor_config={"pod_override": worker})
    def backup_and_verify():
        run = get_current_context()["dag_run"]
        test = run.run_type == "manual" and (run.conf or {}).get("alert_test") is True
        with TemporaryDirectory() as tmp:
            key = Path(tmp) / "id_ed25519"
            shutil.copyfile(SSH_DIR / "id_ed25519", key)
            key.chmod(0o600)
            result = subprocess.run([
                "ssh", "-T", "-i", str(key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={SSH_DIR}/known_hosts",
                "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
                HOST, "alert-test" if test else "backup",
            ], stdout=subprocess.PIPE, text=True, timeout=6900)
        if result.returncode:
            raise RuntimeError(f"Backup PC SSH/command exit code {result.returncode}")
        report = json.loads(result.stdout)
        if report.get("passed") is not True or not report.get("snapshot_id"):
            raise ValueError("Missing successful verification for this run")
        logging.info("backup_exit=0 verification=%s", report)
        return report

    backup_and_verify()
