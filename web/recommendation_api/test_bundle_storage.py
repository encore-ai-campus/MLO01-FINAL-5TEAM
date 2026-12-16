import io
import json
import unittest
from hashlib import sha256

import boto3
from botocore.response import StreamingBody
from botocore.stub import Stubber

from bundle_storage import BundleStorage
from request_bundle import RequestBundles


class BundleStorageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        client = boto3.client("s3", region_name="us-east-1",
                              aws_access_key_id="fixture", aws_secret_access_key="fixture")
        self.addCleanup(client.close)
        self.stub = self.enterContext(Stubber(client))
        self.storage = BundleStorage(client, "test-bucket")
        self.bundles = RequestBundles(
            "rec/current.json", self.storage.read_object,
            lambda version, manifest: self.storage.read_components(
                version.bundle_key, json.loads(manifest)["checksums"]
            ),
        )

    def object(self, key, body):
        stream = StreamingBody(io.BytesIO(body), len(body))
        self.stub.add_response("get_object", {"Body": stream}, {"Bucket": "test-bucket", "Key": key})

    def queue_version(self, letter, file_bytes, missing=False):
        key = f"rec/bundles/{letter}/manifest.json"
        manifest = json.dumps({"checksums": {"ranker.txt": sha256(b"ranker\r\n").hexdigest()}}).encode()
        self.object("rec/current.json", json.dumps({
            "mlflow_model": "rec_recommendation", "rec_model_version": letter, "bundle_key": key,
            "bundle_sha256": sha256(manifest).hexdigest(),
            "settings": {"ranker_version": letter, "retriever_version": "cf-" + letter,
                         "feature_schema_version": 1, "policy_version": "1"},
        }).encode())
        self.object(key, manifest)
        file_key = f"rec/bundles/{letter}/ranker.txt"
        if missing:
            self.stub.add_client_error("get_object", "NoSuchKey", http_status_code=404,
                                       expected_params={"Bucket": "test-bucket", "Key": file_key})
        else:
            self.object(file_key, file_bytes)

    async def test_missing_or_corrupt_component_keeps_previous_version_until_repaired(self):
        self.queue_version("A", b"ranker\r\n")
        async with self.bundles.serving(refresh_seconds=3600):
            a = self.bundles.pin()
            self.assertEqual(a.assets["ranker.txt"], b"ranker\r\n")
            self.queue_version("B", None, missing=True)
            self.assertFalse(await self.bundles.refresh())
            self.assertIs(self.bundles.pin(), a)
            self.queue_version("B", b"ranker\n")
            self.assertFalse(await self.bundles.refresh())
            self.assertIs(self.bundles.pin(), a)
            self.queue_version("B", b"ranker\r\n")
            self.assertTrue(await self.bundles.refresh())
            self.assertEqual(self.bundles.pin().version.rec_model_version, "B")
        self.stub.assert_no_pending_responses()
