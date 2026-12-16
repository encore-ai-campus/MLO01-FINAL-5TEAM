"""Verify predictions_one_coupon_per_session against a live PostgreSQL instance.

CONVERSION_TEST_DSN must point at a disposable PostgreSQL 15+ database.
"""
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from psycopg_pool import AsyncConnectionPool

import conversion_predictions


SQL_PATH = Path(__file__).resolve().parent / "sql" / "conversion_predictions.sql"
INPUTS = {
    "sequence_actions": 1,
    "same_product_view_run": 1,
    "product_switch_rate": 0.0,
    "returned_to_product": 0,
    "last_pair": "0->0",
    "product_pattern": "A",
}


class ConversionPgCouponTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.getenv("CONVERSION_TEST_DSN"), "CONVERSION_TEST_DSN is not set")
    async def test_concurrent_eligible_actions_claim_only_one_coupon_in_postgres(self):
        dsn = os.environ["CONVERSION_TEST_DSN"]
        ddl = SQL_PATH.read_text(encoding="utf-8")

        async def run_case(replay_run_id):
            raw_session_id = f"web-{uuid4()}"
            session_id = f"web:{uuid4()}"
            events = [f"web:{uuid4()}", f"web:{uuid4()}"]
            pool = AsyncConnectionPool(dsn, min_size=2, max_size=4, open=False)
            await pool.open(wait=True)
            try:
                async with pool.connection() as conn:
                    await conn.execute(ddl)
                    await conn.execute(
                        "DELETE FROM conversion.prediction WHERE source = 'web' AND session_id = %s",
                        (session_id,),
                    )

                scorer = SimpleNamespace(
                    model_format="receipt",
                    artifact_sha256="a" * 64,
                    predict=lambda _inputs: {"purchase_probability": 0.15, "coupon_eligible": True},
                )
                model = SimpleNamespace(
                    version="conversion-pg-test-1",
                    input_version="1",
                    bundle_sha256="b" * 64,
                    scorer=scorer,
                )
                models = SimpleNamespace(get=AsyncMock(return_value=model))
                publish_feedback = AsyncMock()
                app = SimpleNamespace(
                    state=SimpleNamespace(
                        conversion_pool=pool,
                        conversion_models=models,
                        conversion_conflicts_total=0,
                        publish_feedback=publish_feedback,
                    )
                )

                def build_args(idx, event_id):
                    at = f"2019-11-04T16:01:2{idx}.000Z"
                    body = {
                        "schema_version": "2",
                        "source": "web",
                        "replay_run_id": replay_run_id,
                        "user_id": None,
                        "raw_session_id": raw_session_id,
                        "session_id": session_id,
                        "event_id": event_id,
                        "sequence": idx + 1,
                        "event_type": "view",
                        "occurred_at": at,
                        "replay_clock_at": at,
                        "produced_at": at,
                        "input_event_id": event_id,
                        "input_occurred_at": at,
                        "input_version": "1",
                        "feature_revision": f"verify183:0:{idx}",
                        "inputs": dict(INPUTS),
                    }
                    event = conversion_predictions.Event.model_validate(body)
                    fields = conversion_predictions.request_fields(body, event)
                    request = SimpleNamespace(
                        app=app,
                        state=SimpleNamespace(request_id=f"req-{replay_run_id}-{idx}"),
                    )
                    return request, fields, body["inputs"]

                req_a = build_args(0, events[0])
                req_b = build_args(1, events[1])
                results = await asyncio.gather(
                    conversion_predictions.save(*req_a),
                    conversion_predictions.save(*req_b),
                )
                self.assertEqual(len(results), 2)
                self.assertTrue(all(item["status"] == "ok" and item["coupon_eligible"] for item in results))
                self.assertEqual(publish_feedback.await_count, 2)

                async with pool.connection() as conn:
                    cur = await conn.execute(
                        """
                        SELECT COUNT(*),
                               COUNT(*) FILTER (WHERE coupon_claimed_at IS NOT NULL),
                               COUNT(*) FILTER (WHERE coupon_claimed_at IS NULL AND coupon_shown IS FALSE),
                               COUNT(*) FILTER (WHERE published_at IS NOT NULL)
                          FROM conversion.prediction
                         WHERE source = 'web'
                           AND replay_run_id IS NOT DISTINCT FROM %s
                           AND session_id = %s
                        """,
                        (replay_run_id, session_id),
                    )
                    total_rows, claimed_rows, unclaimed_rows, published_rows = await cur.fetchone()
                self.assertEqual(total_rows, 2)
                self.assertEqual(claimed_rows, 1)
                self.assertEqual(unclaimed_rows, 1)
                self.assertEqual(published_rows, 2)
            finally:
                await pool.close()

        await run_case("verify183-replay")
        await run_case(None)
