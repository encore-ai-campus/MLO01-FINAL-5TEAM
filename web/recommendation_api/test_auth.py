import importlib.util
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials


class RecommendationAuthTests(IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        spec = importlib.util.spec_from_file_location("recommendation_auth_under_test", Path(__file__).with_name("main.py"))
        cls.api = importlib.util.module_from_spec(spec)
        # Load an isolated API module with a test-only secret.
        with patch.object(Path, "read_bytes", return_value=b"unit-token"):
            spec.loader.exec_module(cls.api)

    async def test_valid_bearer_returns_stub_and_same_request_id(self):
        request_id = uuid4()
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="unit-token")
        result = await self.api.recommend(credentials, request_id)
        self.assertEqual(result.model_dump(), {"request_id": request_id, "status": "stub", "recommendations": []})

    async def assert_denied(self, credentials):
        request_id = uuid4()
        with self.assertRaises(HTTPException) as caught:
            await self.api.recommend(credentials, request_id)
        self.assertEqual(caught.exception.status_code, 401)
        self.assertEqual(caught.exception.headers["WWW-Authenticate"], "Bearer")
        self.assertEqual(caught.exception.headers["X-Request-ID"], str(request_id))

    async def test_missing_bearer_denied(self):
        await self.assert_denied(None)

    async def test_wrong_bearer_denied(self):
        await self.assert_denied(HTTPAuthorizationCredentials(scheme="Bearer", credentials="wrong"))
