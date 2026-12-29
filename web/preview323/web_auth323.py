"""Django adapter. Identity comes exclusively from the signed page and account middleware."""
import json
from django.core import signing
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from store.accounts import account_unavailable, realtime_allowed
from store.recommendations import screen_inputs, session_scope, guest_id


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
            body=json.loads(request.body)
            reset=isinstance(body,dict) and set(body)=={"reset"} and body["reset"] is True
            if not reset and (not isinstance(body,dict) or set(body)!={"question"} or
                not isinstance(body["question"],str) or not 0<len(body["question"].strip())<=350):
                raise ValueError()
        except (ValueError,TypeError):
            return JsonResponse({"code":"invalid_question"},status=400)
        if context["pending"] and not reset:
            return JsonResponse({"code":"action_pending"},status=409)
        scope=session_scope(context,request.user.login_scope,str(guest_id(request)))
        return transport(dict(scope=scope,question=body.get("question",""),reset=reset,browser=context["raw_session_id"],
                              user=context.get("user_id"),position=context["last_action_position"]))
    return ask
