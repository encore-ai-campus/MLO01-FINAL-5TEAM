import json
import logging
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET


logger = logging.getLogger(__name__)


@require_GET
@never_cache
def recommendations(request):
    request_id = str(uuid4())
    started = perf_counter()
    error = {"request_id": request_id, "detail": "추천 API를 호출할 수 없습니다."}
    try:
        token = Path("/run/secrets/recommendation_token").read_text(encoding="ascii").strip()
        if not token:
            raise ValueError("The recommendation service token is empty")
        with closing(HTTPConnection(settings.RECOMMENDATION_API_HOST, timeout=2)) as client:
            client.request("POST", "/internal/recommendations", headers={
                "Authorization": f"Bearer {token}",
                "X-Request-ID": request_id,
            })
            response = client.getresponse()
            if response.status != 200:
                logger.warning("recommendation request_id=%s upstream_status=%d", request_id, response.status)
                return JsonResponse(error, status=502)
            payload = json.load(response)
            if not isinstance(payload, dict) or payload.get("request_id") != request_id:
                raise ValueError("Invalid recommendation response")
    except (OSError, HTTPException, ValueError) as exc:
        logger.warning("recommendation request_id=%s error=%s", request_id, type(exc).__name__)
        return JsonResponse(error, status=503)

    logger.info("recommendation request_id=%s upstream_status=200 elapsed_ms=%.2f",
                request_id, (perf_counter() - started) * 1000)
    return JsonResponse(payload)
