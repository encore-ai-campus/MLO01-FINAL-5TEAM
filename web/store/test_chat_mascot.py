"""Check the assets referenced by the shopping assistant in the web image."""

from pathlib import Path
from unittest import TestCase


STATIC = Path(__file__).resolve().parents[1] / "static"


class ChatMascotTests(TestCase):
    def test_chat_poses_have_transparent_pngs(self):
        script = (STATIC / "store_chat.js").read_text(encoding="utf-8")
        for name in ("01-hello", "02-search", "03-camera", "04-recommend", "05-empty"):
            with self.subTest(name=name):
                self.assertIn(name, script)
                image = (STATIC / "mascot" / f"{name}.png").read_bytes()
                self.assertEqual(image[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(image[25], 6)  # RGBA

    def test_chat_has_night_theme_for_mascot(self):
        css = (STATIC / "store_chat.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.night[^{}]*\.ch-cat\s*\{")
