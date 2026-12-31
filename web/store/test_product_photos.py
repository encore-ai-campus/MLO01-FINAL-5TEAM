from pathlib import Path
import json
from zipfile import ZipFile
from django.test import SimpleTestCase


class ProductPhotoTests(SimpleTestCase):
    def test_packaged_catalog(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "static/shop-photos.js").read_text(encoding="utf-8")
        ids = json.loads(script.split("=", 1)[1].strip().rstrip(";"))
        with ZipFile(root / "store/shop-photos.zip") as photos:
            self.assertEqual(len(photos.namelist()), 2000)
            self.assertEqual(set(photos.namelist()), {f"{key}.webp" for key in ids})
            self.assertIsNone(photos.testzip())
        response = self.client.get(f"/static/products/{ids[0]}.webp")
        self.assertEqual(response["Content-Type"], "image/webp")
        self.assertEqual(response.content[8:12], b"WEBP")
        self.assertEqual(self.client.get("/static/products/0.webp").status_code, 404)
