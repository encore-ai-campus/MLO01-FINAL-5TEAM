"""The browser never receives the internal service token."""
from http.client import HTTPException
import logging
from uuid import uuid4

from django.http import JsonResponse
from preview323.web_auth323 import chat_view
from store.recommendations import UpstreamRejected, _call_api


def _valid_labels(data):
    labels = data.get("labels")
    return isinstance(labels, list) and all(isinstance(label, str) for label in labels)


def _valid_reply(data, reset):
    if not isinstance(data, dict):
        return False
    if reset:
        return data.get("reset") is True
    if not _valid_labels(data) or not isinstance(data.get("message"), str) or not data["message"].strip():
        return False
    products, ids = data.get("products"), data.get("ids")
    if not isinstance(products, list) or not isinstance(ids, list):
        return False
    if not all(isinstance(p, dict) and isinstance(p.get("label"), str) for p in products):
        return False
    if not all(type(i) in (int, str) and str(i).isdigit() for i in ids):
        return False
    return [p.get("id") for p in products] == ids and len(set(map(str, ids))) == len(ids)


def transport(payload):
    request_id = str(uuid4())
    try:
        data = _call_api("/internal/chat", request_id, payload, timeout=4.75)
        if not _valid_reply(data, payload["reset"]):
            raise ValueError("Invalid chat response")
        return JsonResponse(data)
    except UpstreamRejected as error:
        if error.status == 409:
            return JsonResponse({"code": "chat_changed", "request_id": request_id}, status=409)
        if error.status == 422:
            return JsonResponse({"code": "invalid_question", "request_id": request_id}, status=400)
        cause = str(error.status)
    except (HTTPException, OSError, ValueError, RecursionError) as error:
        cause = type(error).__name__
    logging.getLogger(__name__).warning("chat unavailable request_id=%s cause=%s", request_id, cause)
    return JsonResponse({"code": "chat_unavailable", "request_id": request_id}, status=503)


ask = chat_view(transport)
