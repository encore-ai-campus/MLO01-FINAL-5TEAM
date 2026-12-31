"""Small stand-ins for a pinned base and LoRA. No model or network calls."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase


def digest(data):
    return sha256(data).hexdigest()


class SnapshotChecks(TestCase):
    def setUp(self):
        from ml.llm.model_snapshot import verify_base, verify_adapter

        self.verify = verify_base
        self.verify_adapter = verify_adapter
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.shard = "model-00001-of-00001.safetensors"
        data = {"config.json": b"{}", "tokenizer.json": b"{}", "tokenizer_config.json": b"{}",
                "generation_config.json": b"{}", "special_tokens_map.json": b"{}", self.shard: b"test",
                "model.safetensors.index.json": json.dumps({"weight_map": {"a": self.shard}}).encode()}
        self.files = {}
        for k, value in data.items():
            self.put(k, value)
        self.base = dict(model="test/base", revision="a" * 40, files=self.files)

    def put(self, key, value):
        (self.folder / key).write_bytes(value)
        self.files[key] = dict(bytes=len(value), sha256=digest(value))

    def check(self):
        raw = json.dumps(self.base).encode()
        return self.verify(self.folder, raw, digest(raw))

    def test_integer_lengths_and_exact_snapshot(self):
        self.assertEqual(self.check(), self.base)
        self.files[self.shard]["bytes"] = 4.0
        with self.assertRaises(ValueError):
            self.check()

    def test_missing_or_corrupt_shard_blocks_use(self):
        (self.folder / self.shard).write_bytes(b"TEST")
        with self.assertRaises(ValueError):
            self.check()
        (self.folder / self.shard).unlink()
        with self.assertRaises(ValueError):
            self.check()

    def test_index_cannot_import_other_paths(self):
        for name in ("../other", "unknown.safetensors"):
            self.put("model.safetensors.index.json", json.dumps({"weight_map":{"a":name}}).encode())
            with self.assertRaises(ValueError):
                self.check()

    def test_unlisted_weights_cannot_shadow_shards(self):
        (self.folder / "model.safetensors").write_bytes(b"other")
        with self.assertRaises(ValueError):
            self.check()

    def test_wrong_reference_or_changed_manifest_is_rejected(self):
        with self.assertRaises(ValueError):
            self.verify(self.folder, json.dumps(self.base).encode(), digest(b"different"))
        self.files["../config.json"] = self.files["config.json"]
        with self.assertRaises(ValueError):
            self.check()

    def test_adapter_pair_must_match_both_pins(self):
        files = {"adapter_config.json": b'{"peft_type":"LORA","task_type":"CAUSAL_LM"}',
                 "adapter_model.safetensors": b"weights"}
        for k, value in files.items():
            (self.folder / k).write_bytes(value)
        raw = json.dumps({k:digest(v) for k,v in files.items()}).encode()
        self.assertEqual(self.verify_adapter(self.folder, raw, digest(raw)), digest(raw))
        (self.folder / "adapter_config.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.verify_adapter(self.folder, raw, digest(raw))
