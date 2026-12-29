"""Atomic ML inventory publication and read-only worker handoff by replay and cutoff."""
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ml.retraining.cutoff_inputs import scoped_path, verified_file
from reco.replay_resume import unique_object


_TIMES = tuple(f"2019-11-27T{h}:00:00Z" for h in ("00", "06", "12"))


def _load(ref):
    path = verified_file(ref)
    raw = path.read_bytes()
    if path.resolve() != path or sha256(raw).hexdigest() != ref["sha256"]:
        raise ValueError("Changed or redirected inventory")
    return json.loads(raw, object_pairs_hook=unique_object)


def _directory(root, replay, cutoff):
    if not re.fullmatch("[A-Za-z0-9_-]+", replay) or cutoff not in _TIMES:
        raise ValueError("Invalid replay or cutoff")
    path = scoped_path(root) / "_ml" / replay / cutoff[11:13]
    if path.resolve() != path:
        raise ValueError("Redirected catalog")
    return path


def read_catalog(root, replay, cutoff):
    """A missing ready marker means wait. Once committed, all bytes are mandatory."""
    directory = _directory(root, replay, cutoff)
    marker = directory / "materials.json.sha256"
    if not marker.exists() and not marker.is_symlink():
        return None
    if marker.resolve() != marker:
        raise ValueError("Redirected checksum")
    raw = marker.read_bytes()
    if not re.fullmatch(rb"[0-9a-f]{64}\n", raw):
        raise ValueError("Malformed catalog checksum")
    body = _load({"path": str(directory / "materials.json"), "sha256": raw[:-1].decode("ascii")})
    if set(body) != {"export_root", "verified_hashes", "settings"}:
        raise ValueError("Invalid replay catalog")
    settings = body["settings"]
    if (body["export_root"] != str(Path(root)) or settings["replay_run_id"] != replay
            or set(settings["cutoffs"]) != set(_TIMES[:_TIMES.index(cutoff)+1])):
        raise ValueError("Unexpected replay catalog identity")
    return body


def handoff_paths(root, replay):
    """Configure once. The scheduled reader resolves the two siblings for each UTC cutoff."""
    path = _directory(root, replay, _TIMES[0]) / "materials.json"
    return {"ML_REPLAY_MATERIALS_PATH": str(path),
            "ML_REPLAY_MATERIALS_SHA256_PATH": str(path) + ".sha256"}


def _publish(root, replay, cutoff, body):
    directory = _directory(root, replay, cutoff)
    raw = (json.dumps(body, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n").encode()
    checksum = sha256(raw).hexdigest()
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent) as tmp:
        staged = Path(tmp) / "complete"
        staged.mkdir()
        path = staged / "materials.json"
        path.write_bytes(raw)
        if _load({"path": str(path), "sha256": checksum}) != body:
            raise ValueError("Catalog changed on disk")
        (staged / "materials.json.sha256").write_bytes((checksum + "\n").encode())
        if directory.exists():
            raise ValueError("Refusing to replace a published catalog")
        staged.rename(directory)
