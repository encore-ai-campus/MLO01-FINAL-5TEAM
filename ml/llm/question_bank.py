"""Accept only the two exact checkouts of the pinned selection bank."""
import hashlib
from pathlib import Path

BANK = Path(__file__).resolve().parents[2] / "verification/llm-questions/model_selection.json"
BANK_SHA256 = "e0c8bf64fa7a467c405f93e0e0e61b3656afda0a230a0d2f4cd6c879bc9f9a70"
_WINDOWS_SHA256 = "b3c5250fe3b26cce040b391d8f94eb17ca899c4119eb2786119f3009a4900130"


def verified_selection(raw: bytes | str) -> str:
    """Verify before converting, then use Git's LF bytes for all selection identities."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if hashlib.sha256(raw).hexdigest() == _WINDOWS_SHA256:
        raw = raw.replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != BANK_SHA256:
        raise ValueError("selection_sha256 mismatch")
    return raw.decode("utf-8")
