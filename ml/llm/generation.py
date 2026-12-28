"""ML model comparison: generate constrained JSON, validate untouched content independently."""
import csv
import hashlib
import io
import json
import math
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .projection import project

DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "libs/llm/interpretation.schema.json"
# Pin the Git blob and its exact Windows checkout separately. Never rewrite input bytes.
SCHEMA_SHA256 = "468e1a3be506364bbd99d719ddc7ebe8f6deb9d75b3d2437cedc9ad55c2b0a12"
SCHEMA_CRLF_SHA256 = "568d995c4dbb22dd8fcb71e175af8f4fa89d04c3839304252a584d9b9eb7a891"
CATALOG_SHA256 = "d29092ae8571b8791ab0237287ab42263a21beb703d4225a450c17f7b71ffc7e"


class OutputError(ValueError):
    """A failed prediction. Error text must not include the question or model response."""

    def __init__(self, reason, path="$"):
        super().__init__(f"{reason} at {path}")
        self.reason = reason
        self.path = path


def _read(path, expected, kind, *, crlf_sha256=None):
    data = Path(path).read_bytes()
    if crlf_sha256 is not None and b"\r\n" in data:
        expected = crlf_sha256
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"{kind}_sha256 mismatch")
    return data


def _categories(path):
    raw = _read(path, CATALOG_SHA256, "catalog")
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    keys = tuple(row["category_key"] for row in rows)
    if len(keys) != 270 or len(set(keys)) != 270 or any(not k or k != k.strip() for k in keys):
        raise ValueError("invalid category_key list")
    return keys


def _object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise OutputError("duplicate_key")
        obj[key] = value
    return obj


def _nonfinite(_):
    raise OutputError("nonfinite_number")


def _number(token):
    value = float(token)
    if not math.isfinite(value):
        raise OutputError("nonfinite_number")
    # Position is the only numeric field. Never round a fractional position into an integer.
    if value.is_integer() and Decimal(token) != value:
        raise OutputError("invalid_number")
    return value


def _parse(raw):
    if not isinstance(raw, str):
        raise OutputError("raw_text_required")
    try:
        obj = json.loads(raw, object_pairs_hook=_object, parse_constant=_nonfinite,
                         parse_float=_number)
        # JSON escapes can introduce lone surrogates even in a valid UTF-8 input.
        json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return obj
    except OutputError:
        raise
    except UnicodeError:
        raise OutputError("invalid_unicode") from None
    except InvalidOperation:
        raise OutputError("invalid_number") from None
    except (RecursionError, ValueError):
        raise OutputError("invalid_json") from None


class Interpretation:
    """Read and pin both inputs once for a comparison run. No model or network access."""

    def __init__(self, schema_path=DEFAULT_SCHEMA_PATH, catalog_path=None):
        if catalog_path is None:
            raise ValueError("catalog_path required")
        raw = _read(schema_path, SCHEMA_SHA256, "schema", crlf_sha256=SCHEMA_CRLF_SHA256)
        spec = json.loads(raw)
        keys = _categories(catalog_path)
        from jsonschema import Draft202012Validator

        self.categories = frozenset(keys)
        Draft202012Validator.check_schema(spec)
        self._validator = Draft202012Validator(spec)
        schema = project(spec, keys)
        Draft202012Validator.check_schema(schema)
        self._generation = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        self.generation_sha256 = hashlib.sha256(self._generation.encode()).hexdigest()

    def structured_outputs(self):
        """Return a fresh value for the structured_outputs field of a comparison request."""
        return {"json": json.loads(self._generation)}

    def validate(self, raw):
        """Accept just the original message.content string, never a repaired object."""
        obj = _parse(raw)
        error = next(self._validator.iter_errors(obj), None)
        if error is not None:
            raise OutputError(f"schema.{error.validator}", error.json_path)
        for index, key in enumerate(obj["categories"]):
            if key not in self.categories:
                raise OutputError("unknown_category", f"$.categories[{index}]")
        return obj
