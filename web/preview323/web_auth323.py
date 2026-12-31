"""Django adapter. Identity comes exclusively from the signed page and account middleware."""
import json
import unicodedata
from django.core import signing
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from store.accounts import account_unavailable, realtime_allowed
from store.recommendations import screen_inputs, session_scope, guest_id


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _parse_turn(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if isinstance(obj, dict) and set(obj) == {"reset"} and obj["reset"] is True:
        return "", True
    if not isinstance(obj, dict) or set(obj) != {"question"} or not isinstance(obj["question"], str):
        raise ValueError
    text = obj["question"].strip()
    if not 0 < len(text) <= 350 or not any(c.isprintable() and not c.isspace() for c in text):
        raise ValueError
    if any(unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\r\t" for c in text):
        raise ValueError
    return text, False


def chat_view(transport):
    @never_cache
    @require_POST
    def ask(request):
        if request.content_type!="application/json" or len(request.body)>4096:
            return JsonResponse({"code":"invalid_question"},status=400)
        if account_unavailable(request):
            return JsonResponse({"code":"authentication_unavailable"},status=503)
        if not realtime_allowed(request) or request.headers.get("X-Login-Scope","")!=request.user.login_scope:
            return JsonResponse({"code":"login_scope_mismatch"},status=403)
        try:
            context=screen_inputs(request)
            if not context or context.get("popular_only") or context.get("catalog_at"):
                raise ValueError()
        except (signing.BadSignature,ValueError,TypeError):
            return JsonResponse({"code":"invalid_screen"},status=403)
        try:
            question, reset = _parse_turn(request.body)
        except (ValueError, TypeError, RecursionError):
            return JsonResponse({"code":"invalid_question"},status=400)
        if context["pending"] and not reset:
            return JsonResponse({"code":"action_pending"},status=409)
        scope=session_scope(context,request.user.login_scope,str(guest_id(request)))
        return transport(dict(scope=scope,question=question,reset=reset,browser=context["raw_session_id"],
                              user=context.get("user_id"),position=context["last_action_position"]))
    return ask
