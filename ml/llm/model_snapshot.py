"""Offline validation of a sharded safetensors snapshot and separate adapter pins."""
from hashlib import sha256
from pathlib import Path
import re

from .generation import _parse

_INDEX = "model.safetensors.index.json"
_FIXED = {"config.json", "generation_config.json", "tokenizer.json", "tokenizer_config.json",
          "special_tokens_map.json", _INDEX}
_ADAPTER = {"adapter_model.safetensors", "adapter_config.json"}


def _read(raw, pin):
    if not isinstance(raw, bytes) or sha256(raw).hexdigest() != pin:
        raise ValueError("Unrecognized model manifest")
    doc = _parse(raw.decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("Expected model manifest")
    return doc


def _file(root, name, digest, size=None):
    path = root / name
    if not path.is_file() or path.is_symlink() or path.resolve().parent != root:
        raise ValueError("Expected a local regular file")
    if size is not None and (type(size) is not int or size <= 0 or path.stat().st_size != size):
        raise ValueError("Unexpected file size")
    check = sha256()
    with path.open("rb") as stream:
        while block := stream.read(4 * 1024 * 1024):
            check.update(block)
    if check.hexdigest() != digest:
        raise ValueError("Changed model file")


def _shards(root, files):
    if not isinstance(files, dict) or not _FIXED < files.keys():
        raise ValueError("Missing model configuration or weights")
    shards = files.keys() - _FIXED
    expected = {f"model-{i:05d}-of-{len(shards):05d}.safetensors" for i in range(1, len(shards) + 1)}
    if shards != expected:
        raise ValueError("Invalid shard set")
    for path in root.iterdir():
        if path.suffix.lower() in (".bin", ".safetensors", ".pt", ".pth") and path.name not in shards:
            raise ValueError("Unlisted model weights")
    return shards


def verify_base(folder, raw, expected_sha256):
    """Verify the independent base manifest before constructing any training job."""
    root = Path(folder).resolve(strict=True)
    base = _read(raw, expected_sha256)
    if base.keys() != {"model", "revision", "files"}:
        raise ValueError("Unexpected base fields")
    if not isinstance(base["revision"], str) or not re.fullmatch("[a-f0-9]{40}", base["revision"]):
        raise ValueError("Expected a pinned model revision")
    if not isinstance(base["model"], str) or not base["model"].strip():
        raise ValueError("Missing model name")
    shards = _shards(root, base["files"])
    for name, item in base["files"].items():
        if not isinstance(item, dict) or item.keys() != {"bytes", "sha256"} or type(item["bytes"]) is not int:
            raise ValueError("Expected size and sha256")
        _file(root, name, item["sha256"], item["bytes"])
    index = _parse((root / _INDEX).read_bytes().decode("utf-8"))
    mapping = index.get("weight_map") if isinstance(index, dict) else None
    if not isinstance(mapping, dict) or any(not isinstance(v, str) for v in mapping.values()):
        raise ValueError("Invalid weight index")
    if set(mapping.values()) != shards:
        raise ValueError("Weight index and shard set differ")
    return base


def verify_adapter(folder, raw, expected_sha256):
    """The training receipt identifies the unmodified config and weights together."""
    root = Path(folder).resolve(strict=True)
    files = _read(raw, expected_sha256)
    if files.keys() != _ADAPTER:
        raise ValueError("Expected one LoRA adapter")
    for name, digest in files.items():
        _file(root, name, digest)
    cfg = _parse((root / "adapter_config.json").read_bytes().decode("utf-8"))
    if not isinstance(cfg, dict) or cfg.get("peft_type") != "LORA" or cfg.get("task_type") != "CAUSAL_LM":
        raise ValueError("Unexpected adapter type")
    return expected_sha256
