"""Exercise the real polling function with an isolated registry and controlled sink."""
import ast
import sys
from collections import defaultdict
from itertools import count
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.request import urlopen

import prometheus_client as prom

ROOT = Path(__file__).resolve().parents[1]
NAME = "team5_redis_apply_duration_seconds"

class Finished(Exception):
    pass

class Record:
    def __init__(self, offset, status="accepted", broker=1000):
        self.offset_value = offset
        self.payload = dict(run_id="test", origin_partition=0, origin_offset=offset,
                            status=status, origin_broker_ms=broker, decision_ms=1500)
    def error(self): return None
    def partition(self): return 0
    def offset(self): return self.offset_value
    def value(self): return json.dumps(self.payload).encode()
    def timestamp(self): return 1, 1800

class Source:
    def __init__(self, batches): self.batches = iter(batches)
    def consume(self, **kwargs):
        try: return next(self.batches)
        except StopIteration: raise Finished

class Client:
    def __init__(self): self.state = {}; self.calls = []
    def register_script(self, script): return object()

class MetricsTest(unittest.TestCase):
    def run_poll(self, records, *, instrumented=True, client=None, fail=False, benchmark=False):
        client = client or Client()
        path = ROOT / "data06/redis_kafka.py"
        code = path.read_text(encoding="utf-8-sig")
        tree = ast.parse(code)
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "poll_records")
        # Compare the unchanged polling body with only the two metric additions removed.
        if not instrumented:
            fn.body = [n for n in fn.body if not isinstance(n, ast.ImportFrom)
                       and not (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "apply_delay" for t in n.targets))
                       and not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Name) and n.value.func.id == "start_http_server")]
            emit = next(n for n in ast.walk(fn) if isinstance(n, ast.FunctionDef) and n.name == "emit")
            emit.body = emit.body[1:]
        registry = prom.CollectorRegistry()
        made = []; servers = []; commits = []
        original_histogram = prom.Histogram
        def histogram(*a, **kw):
            h = original_histogram(*a, registry=registry, **kw); made.append(h); return h
        def start(port):
            self.assertEqual(port, 9110)
            server, thread = original_start(0, addr="127.0.0.1", registry=registry)
            servers.append((server, thread))
        def apply(client_, script, run, events, emit, requests=None):
            if fail: raise RuntimeError("write failed")
            applied = skipped = 0
            for event in events:
                if event.origin_offset in client_.state:
                    skipped += 1; continue
                client_.state[event.origin_offset] = event.status
                client_.calls.append(event.origin_offset)
                applied += 1
                emit(event, 1900, 1950, 4000)
            return applied, skipped
        on_tick = count()  # Replay the same clock ticks for both instrumentation modes.
        scope = dict(defaultdict=defaultdict, perf_counter=lambda: next(on_tick) / 1000, json=json, SimpleNamespace=SimpleNamespace, INVALID="invalid",
                     REDIS_APPLY="test-script", serving_requests=lambda a: None,
                     now_ms=lambda: 4000, in_recovery_snapshot=lambda *a: False,
                     apply_redis_pipeline=apply,
                     run_after_redis_recovery=lambda c, f, **kw: f(),
                     record_session_positions=lambda *a: None, retain_sessions=lambda *a: None,
                     applied_boundary=lambda *a: None, cleanup_sessions=lambda *a: None,
                     DEFAULT_SAFETY_TTL_SECONDS=3600)
        # Use the actual group dispatcher and timing code without importing Spark.
        helpers = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                   and n.name in {"apply_replay_groups", "timings"}]
        module = ast.Module(body=[*helpers, fn], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), str(path), "exec"), scope)
        args = SimpleNamespace(fail="", batch_size=100, run_id="test", benchmark_progress=benchmark,
                               session_safety_ttl_seconds=3600, refined_topic="refined")
        output = StringIO(); original_start = prom.start_http_server
        error = None; response = None
        try:
            # Neither parallel-only dependency should be called for this test run ID.
            imports = {"recent_actions": SimpleNamespace(replay_sample=None),
                       "refined": SimpleNamespace(redis_message_key=None)}
            with patch.dict("sys.modules", imports), patch.object(prom, "Histogram", histogram), \
                    patch.object(prom, "start_http_server", start), redirect_stdout(output):
                try: scope["poll_records"](args, None, Source(records), client, lambda p: commits.append(dict(p)))
                except Finished: pass
                except RuntimeError as e: error = str(e)
            if servers:
                with urlopen(f"http://127.0.0.1:{servers[0][0].server_port}/metrics", timeout=3) as r:
                    response = (r.status, r.read().decode())
        finally:
            for server, thread in servers:
                server.shutdown(); server.server_close(); thread.join(3)
        return dict(client=client, commits=commits, registry=registry, response=response, error=error, log=output.getvalue())

    def test_histogram_seconds_buckets_and_http(self):
        r = self.run_poll([[Record(0)]])
        self.assertEqual(r["response"][0], 200)
        self.assertIn("# TYPE " + NAME + " histogram", r["response"][1])
        self.assertEqual(r["registry"].get_sample_value(NAME + "_count"), 1)
        self.assertEqual(r["registry"].get_sample_value(NAME + "_sum"), 3)
        for boundary in ("3.0", "5.0", "+Inf"):
            self.assertEqual(r["registry"].get_sample_value(NAME + "_bucket", {"le":boundary}), 1)
        self.assertEqual(r["registry"].get_sample_value(NAME + "_bucket", {"le":"2.0"}), 0)

    def test_late_duplicate_invalid_and_retransmission_not_observed(self):
        r = self.run_poll([[Record(0), Record(1,"late"), Record(2,"duplicate"), Record(3,"invalid")], [Record(0)]])
        self.assertEqual(r["client"].calls, [0])
        self.assertEqual(r["registry"].get_sample_value(NAME + "_count"), 1)
        self.assertEqual(r["commits"], [{"0":4}, {"0":1}])  # Synthetic direct replay, not actual Kafka group assignment.

    def test_write_failure_not_observed_or_committed(self):
        r=self.run_poll([[Record(0)]], fail=True)
        self.assertEqual(r["error"], "write failed")
        self.assertEqual(r["registry"].get_sample_value(NAME + "_count"), 0)
        self.assertEqual(r["commits"], [])

    def test_restart_does_not_reapply_and_counter_resets(self):
        first=self.run_poll([[Record(0)]])
        second=self.run_poll([[Record(0), Record(1)]], client=first["client"])
        self.assertEqual(second["client"].calls, [0,1])
        self.assertEqual(second["registry"].get_sample_value(NAME + "_count"), 1)

    def test_invalid_clock_samples_excluded(self):
        for broker in (0, -1, 5000):
            with self.subTest(broker=broker):
                r=self.run_poll([[Record(0,broker=broker)]])
                self.assertEqual(r["registry"].get_sample_value(NAME + "_count"), 0)
                self.assertEqual(r["client"].calls, [0])

    def test_instrumentation_preserves_sink_and_commit_results(self):
        for benchmark in (False,True):
            batches=[[Record(0),Record(1),Record(2,"late")],[Record(1),Record(3)]]
            before=self.run_poll(batches,instrumented=False,benchmark=benchmark)
            after=self.run_poll(batches,benchmark=benchmark)
            self.assertEqual(before["client"].state,after["client"].state)
            self.assertEqual(before["client"].calls,after["client"].calls)
            self.assertEqual(before["commits"],after["commits"])
            self.assertEqual(before["log"],after["log"])
            self.assertEqual(after["registry"].get_sample_value(NAME + "_count"),3)

DELIVERY_ROOT = ROOT / "data06"

def assigned(source):
    path = DELIVERY_ROOT / "redis_kafka.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "_AssignedSource")
    scope = {}
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(path), "exec"), scope)
    return scope["_AssignedSource"](source)


class DeliveryTests(unittest.TestCase):
    def test_buffered_batch_returns_without_waiting_for_more(self):
        source = Mock()
        source.consume.return_value = [1, 2, 3]
        self.assertEqual(assigned(source).consume(num_messages=64, timeout=0.05), [1, 2, 3])
        source.consume.assert_called_once_with(num_messages=64, timeout=0)

    def test_empty_queue_blocks_once_with_bounded_wait(self):
        source = Mock()
        source.consume.side_effect = [[], [4]]
        self.assertEqual(assigned(source).consume(num_messages=64, timeout=0.05), [4])
        wait = source.consume.call_args.kwargs["timeout"]
        self.assertGreater(wait, 0)
        self.assertLessEqual(wait, 0.01)

    def test_assignment_loss_stops_before_polling_again(self):
        source = Mock()
        reader = assigned(source)
        reader.lost = True
        with self.assertRaises(SystemExit) as error:
            reader.consume(num_messages=2, timeout=0.05)
        self.assertEqual(error.exception.code, 75)
        source.consume.assert_not_called()

    def test_prediction_does_not_delay_single_confirmed_record(self):
        producer = Mock()
        args = SimpleNamespace(prediction_input_calculator="json:loads", kafka="test",
                               prediction_topic="prediction", prediction_input_version="1",
                               replay_prediction_permille=1000)
        with patch.object(sys, "path", [str(DELIVERY_ROOT), *sys.path]), patch.dict(sys.modules, {
            "confluent_kafka": SimpleNamespace(Producer=producer),
            "tool_kafka": SimpleNamespace(send_record=Mock()),
        }):
            from recent_actions import ConversionRequests
            ConversionRequests(args)
        config = producer.call_args.args[0]
        self.assertEqual(config.get("linger.ms"), 0)
        self.assertEqual(config["acks"], "all")
        self.assertTrue(config["enable.idempotence"])

if __name__ == "__main__": unittest.main()
