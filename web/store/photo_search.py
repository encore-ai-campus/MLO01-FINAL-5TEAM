"""Read-only search over the SigLIP catalog. No uploaded photos are persisted."""

import hashlib
import io
import json
import logging
import os
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore
from zipfile import ZipFile

from django.core import signing
from django.db import DatabaseError, connection
from django.http import Http404, HttpResponse, JsonResponse
from django.views.decorators.cache import cache_control, never_cache
from django.views.decorators.http import require_GET, require_POST

from store.accounts import account_unavailable, realtime_allowed
from store.payments import FIXED_KRW_PER_USD
from store.photo_filters import labels, parse
from store.photo_state import pack, unpack
from store.recommendations import guest_id, screen_inputs, session_scope

MODEL = "siglip-base-patch16-224"
REVISION = "4649052661e53c7000355844105f8a1792088239"
DIGEST = "f89d41bac7f4d4b87e010a467d93f98689d708916ed22f5a07f96fdfa26f475f"
LIMIT = 5 * 1024 * 1024
TYPES = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}
slot = BoundedSemaphore(1)


@lru_cache(maxsize=1)
def encoder():
    import onnxruntime as ort

    path = Path(os.environ["SHOP_VISION_DIR"]) / (MODEL + "-vision_model.onnx")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != DIGEST:
            raise RuntimeError("model mismatch")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def pixels(raw, mime):
    import numpy as np
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(raw), formats=[TYPES[mime]]) as im:
            if im.width * im.height > 16000000 or getattr(im, "is_animated", False):
                raise ValueError
            image = (
                ImageOps.exif_transpose(im)
                .convert("RGB")
                .resize((224, 224), Image.Resampling.BICUBIC)
            )
            return ((np.asarray(image, np.float32) / 255 - 0.5) / 0.5).transpose(
                2, 0, 1
            )[None]
    except (Image.DecompressionBombError, OSError, SyntaxError, OverflowError) as exc:
        raise ValueError from exc


def embed(batch):
    import numpy as np

    session = encoder()
    v = session.run(["pooler_output"], {session.get_inputs()[0].name: batch})[0][0]
    norm = np.linalg.norm(v)
    if v.shape != (768,) or not np.isfinite(norm) or norm <= 0:
        raise RuntimeError("invalid embedding")
    return "[" + ",".join(map(str, v / norm)) + "]"


def search(query, category, filters):
    conditions = ["p.model=%s", "p.revision=%s"]
    args = [query, FIXED_KRW_PER_USD, MODEL, REVISION]
    if category and filters:
        conditions.append("p.category=%s")
        args.append(category)
    for key, column in (("color", "p.color"), ("accent", "p.accent")):
        if key in filters:
            color = filters[key]
            values = ["초록", "짙은 녹색"] if color == "초록" else [color]
            conditions.append(column + "=ANY(%s)")
            args.append(values)
    for key, op in (("low", ">="), ("high", "<=")):
        if key in filters:
            conditions.append("ROUND(h.price::numeric * %s) " + op + " %s")
            args.extend([FIXED_KRW_PER_USD, filters[key]])
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT p.product_id, p.label, h.price, p.embedding <=> %s::vector AS distance,
                   p.category, p.color, p.accent, ROUND(h.price::numeric * %s)
            FROM vision.products_768 p
            JOIN LATERAL (
                SELECT price FROM catalog.product_history
                WHERE product_id=p.product_id AND observed_at<=CURRENT_TIMESTAMP
                ORDER BY observed_at DESC, event_seq DESC LIMIT 1
            ) h ON h.price>0
            WHERE """
            + " AND ".join(conditions)
            + " ORDER BY distance,p.product_id LIMIT 5",
            args,
        )
        return [
            dict(
                id=str(pid),
                label=label,
                price=float(price),
                similarity=round(1 - dist, 6),
                category=cat,
                color=color,
                accent=accent,
                won=int(won),
            )
            for pid, label, price, dist, cat, color, accent, won in cursor.fetchall()
        ]


def _scope(request):
    if (
        not realtime_allowed(request)
        or request.headers.get("X-Login-Scope", "") != request.user.login_scope
    ):
        raise signing.BadSignature
    context = screen_inputs(request)
    if not context or context.get("popular_only") or context.get("catalog_at"):
        raise signing.BadSignature
    if context["pending"]:
        return None
    return session_scope(context, request.user.login_scope, str(guest_id(request)))


def _refine(request, scope):
    data = json.loads(request.read(32769))
    if not isinstance(data, dict) or set(data) != {"photo_id", "question"}:
        raise ValueError
    token = data["photo_id"]
    if not isinstance(token, str) or len(token) > 30000:
        raise ValueError
    query, category, previous = unpack(scope, token)
    return query, category, parse(data["question"], previous)


def _results(scope, query, category, filters):
    products = search(query, category, filters)
    if not category and products:
        category = products[0]["category"]
    return JsonResponse(
        dict(
            mode="photo",
            products=products,
            ids=[p["id"] for p in products],
            photo_id=pack(scope, query, category, filters),
            labels=labels(filters),
            category=category,
            reasons={p["id"]: "주색 " + p["color"] + (" · 보조 " + p["accent"] if p["accent"] else "")
                     for p in products},
        )
    )


def _error(code, status):
    return JsonResponse({"code": code}, status=status)


def _handle(request, scope):
    if request.content_type == "application/json":
        try:
            parts = _refine(request, scope)
        except signing.BadSignature:
            return _error("expired_photo", 410)
        except (TypeError, ValueError):
            return _error("invalid_filter", 422)
        return _results(scope, *parts)
    if request.content_type not in TYPES:
        return _error("unsupported_image", 415)
    raw = request.read(LIMIT + 1)
    if len(raw) > LIMIT:
        return _error("too_large", 413)
    try:
        batch = pixels(raw, request.content_type)
    except ValueError:
        return _error("invalid_image", 400)
    return _results(scope, embed(batch), None, {})


@never_cache
@require_POST
def photo_search(request):
    if account_unavailable(request):
        return _error("authentication_unavailable", 503)
    try:
        scope = _scope(request)
    except (signing.BadSignature, ValueError, TypeError):
        return _error("invalid_screen", 403)
    if not scope:
        return _error("action_pending", 409)
    if not slot.acquire(blocking=False):
        return _error("search_busy", 429)
    try:
        return _handle(request, scope)
    except (
        DatabaseError,
        RuntimeError,
        ImportError,
        ValueError,
        OSError,
        KeyError,
    ) as exc:
        logging.getLogger(__name__).warning(
            "photo search unavailable cause=%s", type(exc).__name__
        )
        return _error("photo_unavailable", 503)
    finally:
        slot.release()


@require_GET
@cache_control(private=True, max_age=86400)
def thumbnail(request, product_id):
    from store.photo_catalog import photo_archive

    try:
        with ZipFile(photo_archive()) as archive:
            return HttpResponse(
                archive.read(f"{product_id}.webp"), content_type="image/webp"
            )
    except (KeyError, OSError) as exc:
        raise Http404 from exc
