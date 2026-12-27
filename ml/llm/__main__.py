"""Offline contract tools. Read raw UTF-8 content from stdin, never the full API envelope."""
import argparse
import json
import sys

from .generation import DEFAULT_SCHEMA_PATH, Interpretation, OutputError


def emit(obj):
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["request", "validate"])
    parser.add_argument("schema", nargs="?", default=DEFAULT_SCHEMA_PATH)
    parser.add_argument("catalog")
    args = parser.parse_args()
    try:
        contract = Interpretation(args.schema, args.catalog)
    except ImportError as exc:
        if exc.name != "jsonschema":
            raise
        parser.error("jsonschema with Draft202012Validator is required for model comparison")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.action == "request":
        emit({"structured_outputs": contract.structured_outputs()})
        return 0
    try:
        contract.validate(sys.stdin.buffer.read().decode("utf-8"))
    except UnicodeDecodeError:
        emit({"valid": False, "reason": "invalid_utf8", "path": "$"})
        return 1
    except OutputError as exc:
        emit({"valid": False, "reason": exc.reason, "path": exc.path})
        return 1
    emit({"valid": True})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
