"""Offline synthetic examples. Network connections explicitly forbidden."""

import json
import runpy
import sqlite3
import sys
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError

import bridge
import cards
import notifier

ROOT = Path(__file__).resolve().parent


def event(name="rec_conversion_request_lag_high", state="firing", start=0):
    labels = {
        "alertname": name,
        "partition": "2",
        "signal": "brand",
        "delta_table": "silver",
        "day_utc": "2019-11-18",
        "model_version": "v1",
        "window_start": "19:00 UTC",
    }
    if name.startswith(("team5_data", "Purchase")):
        labels["test"] = "true"
    return {
        "groupKey": name,
        "status": state,
        "alerts": [
            {
                "labels": labels,
                "status": state,
                "startsAt": f"2026-12-28T00:{start:02}:00Z",
                "annotations": {
                    "lag_count": "1284",
                    "observed_value": "34%",
                    "threshold": "30%",
                },
            }
        ],
    }


def pod():
    return {
        "metadata": {"namespace": "default", "name": "backend-78bc5-x4nq2"},
        "status": {
            "containerStatuses": [
                {
                    "name": "api",
                    "state": {"terminated": {"reason": "OOMKilled", "exitCode": 137}},
                }
            ]
        },
    }


def hpa():
    messages = []
    notifier.hpa_update(
        {
            "metadata": {"namespace": "default"},
            "spec": {"scaleTargetRef": {"name": "backend"}},
            "status": {"desiredReplicas": 3, "lastScaleTime": "now"},
        },
        {"desired": 2},
        "MODIFIED",
        messages.append,
        True,
    )
    return messages[0]


def backup(test):
    deps = [
        "pendulum",
        "airflow.sdk",
        "airflow.timetables.trigger",
        "kubernetes.client",
    ]
    send = Mock(return_value=BytesIO(b'{"id":"7"}'))
    with (
        patch.dict(sys.modules, {name: MagicMock() for name in deps}),
        patch("urllib.request.urlopen", send),
    ):
        env = runpy.run_path(str(ROOT.parent / "airflow/dags/rustfs_d_backup_daily.py"))
        with patch.object(Path, "read_text", return_value="https://example.invalid"):
            env["notify_failure"](
                {
                    "dag_run": NS(
                        run_id="scheduled__2026-12-27", conf={"alert_test": test}
                    )
                }
            )
    return json.loads(send.call_args.args[0].data)


def tunnel():
    api, state, http = Mock(), Mock(), Mock()
    state.value = {}
    api.get.return_value = {
        "items": [{"metadata": {"name": "t", "creationTimestamp": "1"}}]
    }
    api.request.return_value = BytesIO(b"https://example.trycloudflare.com")
    http.open.return_value = BytesIO()
    http.open.return_value.status = 200
    notifier.sync_tunnel(api, state, http)
    return state.add.call_args.args[0]


def examples():
    out = []
    notifier.pod_update(pod(), None, "ADDED", out.append, True)
    return [
        cards.alert(event()),
        hpa(),
        *out,
        backup(False)["embeds"][0],
        cards.pc3(["Kubernetes", "PostgreSQL", "Kafka"], "09:18 KST"),
        tunnel(),
        *[cards.alert(event(k)) for k in cards.NAMES],
        cards.alert(event(state="resolved")),
    ]


class Cases(unittest.TestCase):
    def test_alerts(self):
        for c in examples():
            self.assertLessEqual(len(c["description"].splitlines()), 2)
            self.assertNotIn("kubectl", str(c))
        self.assertIn("1,284", examples()[0]["description"])

    def test_no_value(self):
        e = event()
        e["alerts"][0]["annotations"] = {}
        self.assertNotIn("0건 대기", cards.alert(e)["description"])

    def test_edit_restart(self):
        db = bridge.init(sqlite3.connect(":memory:"))
        send = Mock(return_value="7")
        for e in [
            event(),
            event(),
            event(state="resolved"),
            event(state="resolved"),
            event(start=5),
        ]:
            bridge.process(bridge.init(db), e, send)
        self.assertEqual([a.args[0] for a in send.call_args_list], [None, "7", None])

    def test_pods(self):
        out = []
        obj = pod()
        old = notifier.pod_update(obj, None, "ADDED", out.append, True)
        notifier.pod_update(obj, old, "DELETED", out.append, True)
        self.assertEqual(len(out), 1)
        self.assertIn("OOMKilled", str(out))

    def test_batch(self):
        state, http = Mock(), Mock()
        state.value = {"outbox": [hpa()] * 11}
        http.open.side_effect = lambda *a, **k: BytesIO(b'{"id":"1"}')
        notifier.send_outbox(state, "https://example.invalid", http)
        self.assertEqual(
            [
                len(json.loads(x.args[0].data)["embeds"])
                for x in http.open.call_args_list
            ],
            [10, 1],
        )

    def test_backup(self):
        self.assertIn("[시험]", backup(True)["embeds"][0]["title"])
        self.assertEqual(backup(False)["allowed_mentions"]["parse"], [])

    def test_pc(self):
        self.assertNotEqual(cards.pc3(["Kafka"], "")["color"], cards.GREEN)

    def test_tunnel(self):
        self.assertIn("/store/", tunnel()["description"])

    def test_legacy_queue_drops_lifecycle_only(self):
        state, http = Mock(), Mock()
        state.value = {"outbox": ["➕ **파드 생성** · old", "important", hpa()]}
        http.open.return_value = BytesIO(b'{"id":"1"}')
        notifier.send_outbox(state, "https://example.invalid", http)
        body = json.loads(http.open.call_args.args[0].data)
        self.assertEqual(len(body["embeds"]), 2)
        self.assertIn("important", str(body))
        self.assertEqual(body["allowed_mentions"]["parse"], [])

    def test_measurement_and_boundary_for_each_worker_alert(self):
        for name in (n for n in cards.NAMES if n.startswith("rec_conversion_")):
            with self.subTest(name=name):
                item = event(name)
                item["alerts"][0]["annotations"] = {
                    "measurement": "실측값 A",
                    "threshold": "기준 B",
                }
                body = cards.alert(item)["description"]
                self.assertIn("실측값 A", body)
                self.assertIn("기준 B", body)
                self.assertIn("viewPanel=22504", body)

    def test_partitions_keep_units_and_skip_closed_items(self):
        name = "rec_conversion_request_partition_stalled"
        group = event(name)
        group["alerts"] = []
        for number in range(7):
            state = "resolved" if number == 6 else "firing"
            a = event(name, state)["alerts"][0]
            a["labels"]["partition"] = str(number)
            a["annotations"] = {
                "measurement": f"최장 대기 {number + 61}초"
                if number % 2
                else f"밀림 {number + 1}건 · 3분간 커밋 변경 0회",
                "threshold": "1분 지속",
            }
            group["alerts"].append(a)
        body = cards.alert(group)["description"]
        self.assertIn("P0", body)
        self.assertIn("밀림 1건", body)
        self.assertIn("P5", body)
        self.assertIn("66초", body)
        self.assertNotIn("P6", body)
        self.assertIn(cards.PANEL, body)

    def test_unknown_reading_is_not_zero(self):
        e = event()
        e["alerts"][0]["annotations"] = {"threshold": "100건 초과 · 2분 지속"}
        body = cards.alert(e)["description"]
        self.assertIn("미확인", body)
        self.assertNotIn("0건 대기", body)

    def test_smoke_is_visible_without_mentions(self):
        for status in ("firing", "resolved"):
            c = cards.alert(event("team5_observability_273_smoke", status))
            self.assertTrue(c["title"].startswith("[시험]"))
            self.assertEqual(c["color"], cards.PURPLE)
            self.assertIn("실제 장애", c["description"])
            self.assertEqual(cards.payload(c)["allowed_mentions"], {"parse": []})

    def test_old_close_does_not_close_new_alarm(self):
        db = bridge.init(sqlite3.connect(":memory:"))
        send = Mock(return_value="7")
        for item in [
            event(),
            event(state="resolved"),
            event(start=1),
            event(state="resolved"),
        ]:
            bridge.process(db, item, send)
        self.assertEqual([a.args[0] for a in send.call_args_list], [None, "7", None])

    def test_changed_value_edits_in_place(self):
        db = bridge.init(sqlite3.connect(":memory:"))
        send = Mock(return_value="7")
        bridge.process(db, event(), send)
        changed = event()
        changed["alerts"][0]["annotations"]["lag_count"] = "124"
        bridge.process(db, changed, send)
        self.assertEqual(send.call_args.args[0], "7")
        self.assertIn("124건", str(send.call_args.args[1]))

    def test_test_and_production_do_not_share_messages(self):
        db = bridge.init(sqlite3.connect(":memory:"))
        send = Mock(return_value="7")
        bridge.process(db, event(), send)
        test = event()
        test["alerts"][0]["labels"]["team5_test"] = "true"
        bridge.process(db, test, send)
        self.assertEqual([a.args[0] for a in send.call_args_list], [None, None])

    def test_deleted_message_does_not_create_a_close(self):
        db = bridge.init(sqlite3.connect(":memory:"))
        send = Mock(side_effect=["7", HTTPError("", 404, "", {}, None)])
        bridge.process(db, event(), send)
        bridge.process(db, event(state="resolved"), send)
        self.assertEqual(send.call_count, 2)

    def test_unconfirmed_send_does_not_advance_state(self):
        db = bridge.init(sqlite3.connect(":memory:"))
        send = Mock(side_effect=[TimeoutError, "7"])
        with self.assertRaises(TimeoutError):
            bridge.process(db, event(), send)
        bridge.process(db, event(), send)
        self.assertEqual([a.args[0] for a in send.call_args_list], [None, None])


if __name__ == "__main__":
    unittest.main()
