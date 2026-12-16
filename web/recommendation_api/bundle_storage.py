"""Read recommendation artifacts from one S3-compatible bucket."""

from contextlib import closing
from hashlib import sha256
from pathlib import PurePosixPath
from types import MappingProxyType

from botocore.exceptions import BotoCoreError, ClientError

from request_bundle import BundleUnavailable


class BundleStorage:
    def __init__(self, client, bucket):
        self.client = client
        self.bucket = bucket

    def read_object(self, key):
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            with closing(response["Body"]) as stream:
                return stream.read()
        except (BotoCoreError, ClientError) as error:
            raise BundleUnavailable("Unable to read recommendation object") from error

    def read_components(self, manifest_key, checksums):
        """Load files relative to the verified manifest, preserving their original bytes."""
        if not isinstance(checksums, dict) or not checksums:
            raise BundleUnavailable("Missing bundle component checksums")
        directory = PurePosixPath(manifest_key).parent
        components = {}
        for filename, expected in checksums.items():
            if not isinstance(filename, str) or not filename or filename in (".", ".."):
                raise BundleUnavailable("Invalid bundle filename")
            if PurePosixPath(filename).name != filename or "\\" in filename:
                raise BundleUnavailable("Expected a bundle filename")
            data = self.read_object(str(directory / filename))
            if not isinstance(expected, str) or sha256(data).hexdigest() != expected.lower():
                raise BundleUnavailable("Recommendation component SHA-256 mismatch")
            components[filename] = data
        return MappingProxyType(components)
