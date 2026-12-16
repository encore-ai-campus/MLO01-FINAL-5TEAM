"""Publish Redis readiness after a verified, saved-state restart."""

from datetime import datetime, timezone
import json
from pathlib import Path
import time

from redis.exceptions import ConnectionError, TimeoutError, WatchError

from redis_connection import connect_redis
from redis_recovery_ready import READY_KEY, compare, validate_manifest


def load_boundary(content):
    manifests = sorted(json.loads(content), key=lambda item: item["db"])
    if [item["db"] for item in manifests] != [0, 1]:
        raise ValueError("Supply one approved boundary for each Redis database")
    for manifest in manifests:
        validate_manifest(manifest)
    if manifests[0]["redis_server_run_id"] != manifests[1]["redis_server_run_id"]:
        raise ValueError("Approved boundaries must belong to the same Redis process")
    return manifests


def check_saved_state(manifests, armed=None):
    """Check both logical databases before atomically publishing either marker."""
    with connect_redis(db=0) as client:
        try:
            with client.pipeline() as pipe:
                pipe.watch(READY_KEY)
                identity = pipe.info("server").get("run_id")
                source = manifests[0]["redis_server_run_id"]
                if not identity or (armed is None and identity != source) or (armed is not None and identity == source):
                    return None

                markers = []
                for manifest in manifests:
                    db, expected = manifest["db"], manifest["expected"]
                    pipe.execute_command("SELECT", db)
                    pipe.watch(READY_KEY, *expected)
                    marker = pipe.hgetall(READY_KEY)
                    replay = manifest["replay_run_id"] or ""
                    if marker.get("redis_run_id") != source or marker.get("replay_run_id") != replay:
                        return None
                    markers.append(marker)

                    actual = set(pipe.scan_iter("rec:feat:*")) | set(pipe.scan_iter("data06:*:user:*"))
                    if actual - expected.keys() or compare(pipe, expected)["differences"]:
                        return None

                if armed is None:
                    return markers
                if markers != armed:
                    return None

                checked_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                pipe.multi()
                for manifest in manifests:
                    pipe.execute_command("SELECT", manifest["db"])
                    pipe.hset(READY_KEY, mapping={
                        "redis_run_id": identity,
                        "replay_run_id": manifest["replay_run_id"] or "",
                        "checked_at": checked_at,
                    })
                pipe.execute_command("SELECT", 0)
                pipe.execute()
                return identity
        finally:
            # An early return or WATCH failure can leave the connection on DB 1.
            client.connection_pool.disconnect()


def main(path=Path("/state/recovery/active/prepared-restart.json")):
    approved_bytes = None
    manifests = None
    armed = None
    print("Waiting for a verified Redis restart boundary", flush=True)
    while True:
        try:
            content = path.read_bytes() if path.is_file() else None
            if content != approved_bytes:
                approved_bytes, armed, manifests = content, None, None
                if content:
                    manifests = load_boundary(content)
            if manifests is not None:
                if armed is None:
                    armed = check_saved_state(manifests)
                    if armed:
                        print("Approved restart boundary verified on DB 0 and DB 1", flush=True)
                else:
                    identity = check_saved_state(manifests, armed)
                    if identity:
                        print("Automatically verified saved Redis data on DB 0 and DB 1", flush=True)
                        manifests, armed = None, None
        except (ConnectionError, TimeoutError, WatchError):
            pass  # The next pass compares the approved state again after reconnecting.
        except (OSError, ValueError, KeyError, TypeError):
            print("Approved Redis restart boundary could not be read or validated", flush=True)
        time.sleep(1)


if __name__ == "__main__":
    main()
