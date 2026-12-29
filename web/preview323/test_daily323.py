"""Contract tests with synthetic releases and no network access."""
import asyncio
from datetime import datetime
import gzip
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock

from daily323 import Catalog, read_clock


class DailyTests(TestCase):
    def put(self, name, data):
        blob = gzip.compress(json.dumps(data).encode())
        (self.root / name).write_bytes(blob)
        self.manifest[name] = hashlib.sha256(blob).hexdigest()
        (self.root / "manifest.json").write_text(json.dumps(self.manifest))

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = {}
        self.put("catalog.json.gz", [dict(id="1", attrs="", changes=[
            ["2019-10-31T12:00:00+00:00","10","a","x"],
            ["2019-11-02T11:00:00+00:00","20","b","y"]])])
        for day in ("01", "02", "04"):
            info = dict(cutoff_utc=f"2019-11-{day}T00:00:00+00:00", version=day,
                        minimum_exclusive=30, window_days=7)
            self.put(f"2019-11-{day}.json.gz", dict(info=info, stats={"1":[1,2,29+int(day),0.5]}))
        self.catalog = Catalog(self.root)

    def row(self, ts):
        return self.catalog.select(datetime.fromisoformat("2019-11-"+ts))[0][0]

    def test_exact_boundary(self):
        self.assertEqual(self.row("02T09:00:00+09:00")["source_version"], "01")
        self.assertEqual(self.row("02T09:00:00.000001+09:00")["source_version"], "02")

    def test_low_sample(self):
        self.assertIsNone(self.row("01T01:00:00Z")["view_to_purchase"])
        self.assertEqual(self.row("02T01:00:00Z")["view_to_purchase"], 0.5)

    def test_missing_middle_day(self):
        self.assertIsNone(self.row("03T12:00:00Z")["source_version"])
        self.assertIsNone(self.row("01T00:00:00Z")["source_version"])

    def test_price_and_rewind(self):
        self.assertEqual(self.row("02T11:01:00Z")["price"], "20")
        self.assertEqual(self.row("02T11:00:00Z")["price"], "10")

    def test_missing_and_corrupt(self):
        self.row("02T10:00:00Z")
        (self.root/"2019-11-02.json.gz").unlink()
        self.assertIsNone(self.row("02T10:00:00Z")["view_to_purchase"])
        (self.root/"2019-11-01.json.gz").write_bytes(b"broken")
        self.assertIsNone(self.row("01T10:00:00Z")["view_to_purchase"])

    def test_wrong_cutoff(self):
        data = json.loads(gzip.decompress((self.root/"2019-11-04.json.gz").read_bytes()))
        self.put("2019-11-03.json.gz", data)
        self.assertIsNone(self.row("03T12:00:00Z")["view_to_purchase"])

    def test_clock(self):
        client = SimpleNamespace(connection_pool=SimpleNamespace(connection_kwargs={"db":0}),
                                 hmget=AsyncMock(return_value=[b"operator_paused",b"test",b"2019-11-21T01:00:00Z"]))
        self.assertEqual(asyncio.run(read_clock(client))[1].day, 21)
        client.hmget.return_value = ["no_replay",None,None]
        self.assertIsNone(asyncio.run(read_clock(client)))
        client.connection_pool.connection_kwargs["db"]=1
        with self.assertRaises(ValueError):
            asyncio.run(read_clock(client))
