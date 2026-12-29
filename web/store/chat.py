"""The browser never receives the internal service token."""
from http.client import HTTPException
import logging
from uuid import uuid4

from django.http import JsonResponse
from preview323.web_auth323 import chat_view
from store.recommendations import UpstreamRejected, _call_api


def transport(payload):
    request_id = str(uuid4())
    try:
        data = _call_api("/internal/chat", request_id, payload, timeout=7)
        return JsonResponse(data)
    except UpstreamRejected as error:
        if error.status == 409:
            return JsonResponse({"code": "chat_changed"}, status=409)
        cause = str(error.status)
    except (HTTPException, OSError, ValueError) as error:
        cause = type(error).__name__
    logging.getLogger(__name__).warning("chat unavailable request_id=%s cause=%s", request_id, cause)
    return JsonResponse({"code": "chat_unavailable", "request_id": request_id}, status=503)


ask = chat_view(transport)
