"""Git LF and Windows checkouts must identify exactly the same selected questions."""
import hashlib
import json
import unittest
from pathlib import Path


class QuestionBankTest(unittest.TestCase):
    def setUp(self):
        from ml.llm import question_bank

        self.bank = question_bank
        path = Path(__file__).resolve().parents[3] / "verification/llm-questions/model_selection.json"
        self.lf = path.read_bytes().replace(b"\r\n", b"\n")
        self.windows = self.lf.replace(b"\n", b"\r\n")

    def test_exact_checkouts_have_one_identity(self):
        self.assertNotEqual(self.lf, self.windows)
        self.assertEqual(hashlib.sha256(self.lf).hexdigest(), self.bank.BANK_SHA256)
        for raw in (self.lf, self.windows):
            self.assertEqual(self.bank.verified_selection(raw).encode(), self.lf)

    def test_changed_question_in_each_checkout(self):
        first = json.loads(self.lf)["questions"][0]["question"]
        before = json.dumps(first, ensure_ascii=False).encode()
        after = json.dumps(first + "?", ensure_ascii=False).encode()
        for raw in (self.lf, self.windows):
            self.assertIn(before, raw)
            with self.assertRaisesRegex(ValueError, "selection_sha256 mismatch"):
                self.bank.verified_selection(raw.replace(before, after, 1))

    def test_other_byte_changes_are_not_checkout_variants(self):
        for raw in (self.windows.replace(b"\r\n", b"\n", 1), self.lf.replace(b"\n", b"\r"),
                    self.lf + b" ", self.lf.rstrip(b"\n"), b"\xef\xbb\xbf" + self.lf, self.lf + b"\n"):
            with self.subTest(digest=hashlib.sha256(raw).hexdigest()):
                with self.assertRaisesRegex(ValueError, "selection_sha256 mismatch"):
                    self.bank.verified_selection(raw)
