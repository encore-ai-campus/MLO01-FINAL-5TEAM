"""Test-only. Kafka and Redis must be dedicated sidecars in the same test pod."""
import json
import socket
import sys
import time
import uuid
from datetime import datetime, timezone

from ready_wsgi import MARKER


def driver_up(host):
    try:
        with socket.create_connection((host, 4040), timeout=0.4):
            return True
    except OSError:
        return False


def warm(driver, producer, db):
    good = 0
    for n in range(1, 61):
        session = f"web-{uuid.uuid4()}"
        event = f"web:{uuid.uuid4()}"
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        row = dict(
            schema_version="2", source="web", replay_run_id=None, event_id=event,
            raw_session_id=session, sequence=1, user_id=None, product_id=1004741,
            category_id="2053013555631882655", category_code="construction.tools.light",
            brand="test", price=100.0, occurred_at=now, replay_clock_at=now,
            produced_at=now, source_file=None, source_row=None, event_type="view",
        )
        start = time.monotonic()
        sent = []
        producer.produce(
            "rec_behavior_live", key=session, value=json.dumps(row), partition=(n-1) % 6,
            on_delivery=lambda error, message: sent.append(error),
        )
        if producer.flush(5) or sent != [None]:
            raise RuntimeError("warm-up delivery failed")
        while db.hget(f"rec:feat:current_session:{session}", "session_id") != event:
            if time.monotonic() - start > 120 or not driver_up(driver):
                raise TimeoutError("event not applied")
            time.sleep(0.1)
        ms = round(1000 * (time.monotonic() - start))
        print(json.dumps(dict(n=n, event_id=event, ms=ms)), flush=True)
        good = good + 1 if ms < 1500 else 0
        if n >= 18 and good >= 4:
            return
    raise TimeoutError("unstable warm-up")


def main(driver):
    import redis
    from confluent_kafka import Producer

    MARKER.unlink(missing_ok=True)
    db = redis.Redis(host="127.0.0.1", db=1, decode_responses=True, socket_timeout=1)
    producer = Producer({"bootstrap.servers": "127.0.0.1:9092", "acks": "all",
                         "enable.idempotence": True, "linger.ms": 0})
    while True:
        if not driver_up(driver):
            time.sleep(0.3)
            continue
        try:
            warm(driver, producer, db)
            while driver_up(driver):
                MARKER.touch()
                time.sleep(0.25)
        except (TimeoutError, RuntimeError, redis.RedisError) as exc:
            print(type(exc).__name__, flush=True)
            time.sleep(1)
        finally:
            MARKER.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--isolated-sidecars":
        raise SystemExit("warm_home.py --isolated-sidecars DRIVER_HOST")
    main(sys.argv[2])
