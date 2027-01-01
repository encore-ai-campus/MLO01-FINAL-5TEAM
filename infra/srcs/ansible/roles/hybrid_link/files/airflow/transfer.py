"""One JSON header followed by exactly the declared regular files, streamed over SSH."""
import hashlib
import json
import re
import shutil
from pathlib import Path

MAX_HEADER = 8 * 1024 * 1024
# Only non-secret settings. Worker factories and Docker options stay under host control.
SETTINGS = {
    "ML_REQUIRE_CUTOFF_MANIFESTS", "ML_RECOMMENDATION_INPUT_MANIFEST",
    "ML_RECOMMENDATION_INPUT_SHA256", "ML_CONVERSION_RUN_SPEC", "ML_CONVERSION_SNAPSHOT",
    "ML_CONVERSION_SAMPLES", "ML_CONVERSION_SPEC_SHA256", "ML_CONVERSION_TEAM_LABELS",
    "ML_CONVERSION_CONFIRMATIONS", "ML_CONVERSION_VISIT_CLOSE_BASIS",
    "MODEL_VERSION_API", "MODEL_VERSION_TOKEN_FILE",
}


def identity(task, args):
    if task not in {f"{m}.{s}" for m in ("rec_model", "conversion_model") for s in ("train", "compare")}:
        raise ValueError("Unexpected hybrid task")
    model, stage = task.split(".")
    if not isinstance(args, list) or len(args) != (3 if stage == "train" else 2):
        raise ValueError("Unexpected task arguments")
    run = args[0]["run_id"]
    if args[0]["model"] != model or not re.fullmatch(r"[A-Za-z0-9_-]+", run):
        raise ValueError("Invalid training identity")
    return Path("retraining", run, model)


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _chunks(stream, size, error):
    """Read exactly one file without consuming the next file in the stream."""
    while size:
        chunk = stream.read(min(size, 1024 * 1024))
        if not chunk:
            raise ValueError(error)
        yield chunk
        size -= len(chunk)


def send(stream, info, base, paths):
    files = {}
    for path in paths:
        if path.resolve() != path or not path.is_file():
            raise ValueError("Expected an ordinary file under the shared directory")
        files[path.relative_to(base).as_posix()] = [path.stat().st_size, digest(path)]
    header = json.dumps({"info": info, "files": files}, allow_nan=False).encode() + b"\n"
    if len(header) > MAX_HEADER:
        raise ValueError("Hybrid file manifest exceeds 8 MiB")
    stream.write(header)
    for name, (size, _) in files.items():
        with (base / name).open("rb") as source:
            for chunk in _chunks(source, size, "Input changed during upload"):
                stream.write(chunk)
    stream.flush()


def receive(stream, empty):
    """The caller supplies a new private directory. Never unpack links or archive metadata."""
    header = stream.readline(MAX_HEADER + 1)
    if len(header) > MAX_HEADER or not header.endswith(b"\n"):
        raise ValueError("Incomplete hybrid transfer header")
    data = json.loads(header)
    available = shutil.disk_usage(empty).free
    total = 0
    for name, (size, expected) in data["files"].items():
        path = Path(name)
        if (not path.parts or path.parts[0] not in ("inputs", "retraining")
                or ".." in path.parts or path.as_posix() != name or "\\" in name):
            raise ValueError("Unexpected transfer path")
        if type(size) is not int or size < 0 or total + size > available:
            raise ValueError("Invalid transfer size or insufficient free space")
        total += size
        dest = empty / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        check = hashlib.sha256()
        with dest.open("xb") as handle:
            for chunk in _chunks(stream, size, "Truncated hybrid transfer"):
                handle.write(chunk)
                check.update(chunk)
        if check.hexdigest() != expected:
            raise ValueError("Hybrid transfer checksum mismatch")
    if stream.read(1):
        raise ValueError("Unexpected trailing data")
    return data["info"]
