"""Exercise an authenticated request across a live recommendation-bundle switch.

RELATION_TEST_DSN must point at a disposable PostgreSQL fixture. Product 10
has neighbors 11, 13 and 99 in cf-A (ready), cf-B (ready) and cf-C (loading).
The test only reads those rows.
"""
import asyncio
import json
import os
import socket
import unittest
from contextlib import asynccontextmanager
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import uvicorn
from psycopg_pool import AsyncConnectionPool

from relation_lookup import require_ready_async
from request_bundle import BundleUnavailable, RequestBundles


def publish(root, letter):
    key = f"{letter}.json"
    manifest = json.dumps({"label": letter}).encode()
    (root / key).write_bytes(manifest)
    pointer = {
        "bundle_key": key,
        "bundle_sha256": sha256(manifest).hexdigest(),
        "mlflow_model": "rec_recommendation",
        "rec_model_version": "rec-" + letter,
        "settings": {
            "retriever_version": "cf-" + letter, "ranker_version": letter,
            "feature_schema_version": 1, "policy_version": "p1",
        },
    }
    next_pointer = root / "next.json"
    next_pointer.write_text(json.dumps(pointer), encoding="utf-8")
    next_pointer.replace(root / "current.json")


def post(port, request_id):
    client = HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        client.request("POST", "/internal/recommendations", body=b'{"session_id":"fixture"}',
                       headers={"Authorization": "Bearer fixture-token", "X-Request-ID": request_id,
                                "Content-Type": "application/json"})
        response = client.getresponse()
        return response.status, response.getheader("X-Request-ID"), json.load(response)
    finally:
        client.close()


@unittest.skipUnless(os.getenv("RELATION_TEST_DSN"), "requires isolated relation fixture")
class RelationHttpTest(unittest.IsolatedAsyncioTestCase):
    async def test_switch_during_http_request(self):
        with patch.object(Path, "read_bytes", return_value=b"fixture-token"):
            import main

        entered, resume = asyncio.Event(), asyncio.Event()
        b_verified, c_rejected = asyncio.Event(), asyncio.Event()
        first_id = str(uuid4())

        async def session_inputs(request, payload, bundle):
            if request.state.request_id == first_id:
                entered.set()
                await resume.wait()
            return {"interests": [10]}

        def rank(bundle, snapshot, rows):
            return {
                "rec_model_version": bundle.version.rec_model_version,
                "retriever_version": bundle.version.retriever_version,
                "ranking_mode": "fixture",
                "recommendations": [neighbor for neighbor, _ in rows[10]],
            }

        with TemporaryDirectory() as directory, socket.socket() as listener:
            root = Path(directory)
            publish(root, "A")

            @asynccontextmanager
            async def lifespan(app):
                pool = AsyncConnectionPool(os.environ["RELATION_TEST_DSN"], min_size=1, max_size=2,
                                           kwargs={"autocommit": True}, open=False)
                async with pool:
                    async def verify_ready(version):
                        async with pool.connection() as conn:
                            try:
                                await require_ready_async(conn, version.retriever_version)
                            except BundleUnavailable:
                                if version.retriever_version == "cf-C":
                                    c_rejected.set()
                                raise
                        if version.retriever_version == "cf-B":
                            b_verified.set()

                    registry = RequestBundles("current.json", lambda key: (root / key).read_bytes(),
                                              lambda version, manifest: json.loads(manifest),
                                              verify_ready=verify_ready)
                    async with registry.serving(refresh_seconds=0.05):
                        app.state.request_bundles = registry
                        app.state.relation_pool = pool
                        app.state.read_session_inputs = session_inputs
                        app.state.interest_item_ids = lambda snapshot: snapshot["interests"]
                        app.state.rank_recommendations = rank
                        yield

            async def assert_response(request_id, letter, neighbor, result):
                status, header, body = await result
                self.assertEqual(status, 200, body)
                self.assertEqual(header, request_id)
                self.assertEqual(body["request_id"], request_id)
                self.assertIs(body["is_fallback"], False)
                self.assertEqual(body["rec_model_version"], "rec-" + letter)
                self.assertEqual(body["retriever_version"], "cf-" + letter)
                self.assertEqual(body["recommendations"], [neighbor])

            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            app = main.create_app(lifespan)
            server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
            with patch.object(main, "internal_token", b"fixture-token"), \
                 patch.dict(os.environ, {"REC_REQUEST_TIMEOUT_S": "15"}):
                serving = asyncio.create_task(server.serve(sockets=[listener]))
                try:
                    async with asyncio.timeout(8):
                        while not server.started:
                            if serving.done():
                                await serving
                                self.fail("Server exited before startup")
                            await asyncio.sleep(0.01)
                    first = asyncio.create_task(asyncio.to_thread(post, port, first_id))
                    try:
                        await asyncio.wait_for(entered.wait(), 5)
                        publish(root, "B")
                        await asyncio.wait_for(b_verified.wait(), 5)
                        second_id = str(uuid4())
                        await assert_response(second_id, "B", 13, asyncio.to_thread(post, port, second_id))
                    finally:
                        resume.set()
                        await assert_response(first_id, "A", 11, first)

                    publish(root, "C")
                    await asyncio.wait_for(c_rejected.wait(), 5)
                    third_id = str(uuid4())
                    await assert_response(third_id, "B", 13, asyncio.to_thread(post, port, third_id))
                finally:
                    server.should_exit = True
                    await asyncio.wait_for(serving, 10)
