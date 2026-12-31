"""An immutable, per-cutoff claim in the ML worker's durable attempt directory."""
from hashlib import sha256
import json
from pathlib import Path
import re


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def _reuse(path, fingerprint, read):
    try:
        record = json.loads(path.read_bytes())
        checksum = record.pop("checksum")
        receipt = record["receipt"]
        if checksum != digest(record) or receipt["published"] is not True:
            raise RuntimeError("Damaged completion record")
        if fingerprint != record["input"] or record["edition"] != read():
            raise RuntimeError("Day input or publication changed")
        return dict(receipt, published=False)
    except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Unresolved day attempt, reconcile before retry") from exc


def publish_once(root, key, fingerprint, read, send):
    """A pending or incomplete claim survives a crash. Never expire it or regenerate automatically."""
    if not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("Invalid day key")
    claim = Path(root) / (".home-" + key)
    ready = claim / "confirmed.json"
    if claim.exists():
        return _reuse(ready, fingerprint, read)
    if read() is not None:
        raise RuntimeError("Publication exists without a matching local record")
    try:
        claim.mkdir()
    except FileExistsError:
        return _reuse(ready, fingerprint, read)
    (claim / "pending.json").write_bytes(json.dumps({"input": fingerprint}).encode())
    return finish_claim(claim, fingerprint, read, send)


def finish_claim(claim, fingerprint, read, send):
    """Only the owner of the initial or single recovery reservation may finish."""
    ready = claim / "confirmed.json"
    receipt = send()
    edition = read()
    if receipt.get("published") is not True or not isinstance(edition, str) or not re.fullmatch("[a-f0-9]{64}", edition):
        raise RuntimeError("Could not confirm new publication")
    record = dict(input=fingerprint, edition=edition, receipt=receipt)
    record["checksum"] = digest(record)
    temp = claim / "writing.json"
    temp.write_bytes(json.dumps(record, allow_nan=False).encode())
    temp.replace(ready)
    return receipt
