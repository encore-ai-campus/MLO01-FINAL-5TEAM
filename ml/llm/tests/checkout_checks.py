"""실제 319번 스키마로 Windows 체크아웃과 파일 변경을 구분한다."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ml.llm.generation import (
    DEFAULT_SCHEMA_PATH, SCHEMA_CRLF_SHA256, SCHEMA_SHA256, Interpretation, _read,
)


def _checkout_variants(source):
    # Check the unmodified bytes before deriving either fixture.
    raw = _read(source, SCHEMA_SHA256, "schema", crlf_sha256=SCHEMA_CRLF_SHA256)
    lf = raw.replace(b"\r\n", b"\n")
    return lf, lf.replace(b"\n", b"\r\n")


class CheckoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(os.environ.get("ML_INTERPRETATION_SCHEMA", DEFAULT_SCHEMA_PATH))
        cls.catalog = Path(os.environ["ML_CATEGORY_GROUPS"])
        cls.lf, cls.crlf = _checkout_variants(source)

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.schema = Path(folder.name) / "interpretation.schema.json"

    def test_mixed_source_is_rejected_before_building_fixtures(self):
        self.schema.write_bytes(self.lf.replace(b"\n", b"\r\n", 1))
        with self.assertRaisesRegex(ValueError, "^schema_sha256 mismatch$"):
            _checkout_variants(self.schema)

    def test_lf_and_windows_checkout_generate_identical_requests(self):
        self.schema.write_bytes(self.lf)
        original = Interpretation(self.schema, self.catalog)
        self.schema.write_bytes(self.crlf)
        windows = Interpretation(self.schema, self.catalog)
        self.assertEqual(windows.structured_outputs(), original.structured_outputs())
        self.assertEqual(windows.generation_sha256, original.generation_sha256)
        self.assertEqual(self.schema.read_bytes(), self.crlf)

    def test_schema_version_change_is_rejected_in_both_checkouts(self):
        for name, data in (("LF", self.lf), ("CRLF", self.crlf)):
            with self.subTest(checkout=name):
                changed = data.replace(b'"interpretation.v1"', b'"interpretation.v2"', 1)
                self.assertNotEqual(data, changed)
                self.schema.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, "^schema_sha256 mismatch$"):
                    Interpretation(self.schema, self.catalog)

    def test_non_checkout_byte_changes_are_rejected(self):
        for name, data in (
            ("mixed", self.lf.replace(b"\n", b"\r\n", 1)),
            ("bare_cr", self.lf.replace(b"\n", b"\r")),
            ("space", self.crlf + b" "),
            ("extra_newline", self.crlf + b"\r\n"),
        ):
            with self.subTest(change=name):
                self.schema.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "^schema_sha256 mismatch$"):
                    Interpretation(self.schema, self.catalog)

    def test_catalog_line_endings_remain_pinned(self):
        self.schema.write_bytes(self.lf)
        catalog = self.schema.with_name("category_groups.csv")
        raw = self.catalog.read_bytes()
        changed = raw.replace(b"\r\n", b"\n") if b"\r\n" in raw else raw.replace(b"\n", b"\r\n")
        self.assertNotEqual(raw, changed)
        catalog.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, "^catalog_sha256 mismatch$"):
            Interpretation(self.schema, catalog)
