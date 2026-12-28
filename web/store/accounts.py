"""데스크룸 로그인 세션. 브라우저에는 무작위 토큰만 전달한다."""
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import uuid4

from django.contrib.auth import authenticate, get_user_model
from django.db import DatabaseError, InterfaceError, transaction
from django.http import JsonResponse
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.functional import SimpleLazyObject
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from .models import LoginSession
from .views import GUEST_COOKIE


LOGIN_COOKIE = "deskroom_login"
LOGIN_DURATION = timedelta(hours=12)
LOGIN_ERROR = "아이디 또는 비밀번호를 확인해 주세요."


@dataclass(frozen=True)
class AccountState:
    pk: int | None = None
    is_analysis_allowed: bool = False
    is_unavailable: bool = False
    is_anonymous_session: bool = False
    login_scope: str = ""
    expired_cookie: str = ""

    @property
    def is_authenticated(self):
        return self.pk is not None


def token_hash(token):
    return sha256(token.encode()).hexdigest()


def login_scope(token):
    return salted_hmac("store.queue.login", token, algorithm="sha256").hexdigest()


def login_cookies(request):
    # Still accept the original fixed name. Never use an arbitrary cookie name
    # for deletion, or let a copied token select a different login's scope.
    for name, token in request.COOKIES.items():
        if token and (name == LOGIN_COOKIE or (
            name.startswith(LOGIN_COOKIE + "_") and name == f"{LOGIN_COOKIE}_{login_scope(token)}"
        )):
            yield name, token


def active_accounts():
    return get_user_model().objects.filter(is_active=True, privacy__deletion_requested_at__isnull=True)


def account_state(request):
    cookies = list(login_cookies(request))
    if not cookies:
        return AccountState(is_anonymous_session=True)
    if len(cookies) != 1:
        # Simultaneous logins must not choose an account by cookie order.
        return AccountState()
    name, token = cookies[0]
    try:
        row = active_accounts().filter(login_session__token_hash=token_hash(token)).values(
            "pk", "login_session__expires_at", "privacy__is_analytics_consented", "privacy__is_test_account",
        ).first()
    except (DatabaseError, InterfaceError):
        return AccountState(is_unavailable=True)
    if not row:
        return AccountState()
    if row["login_session__expires_at"] <= timezone.now():
        # Only a confirmed expiry can resume this visit without an account.
        return AccountState(is_anonymous_session=True, expired_cookie=name)
    consent = row["privacy__is_analytics_consented"] is True and not row["privacy__is_test_account"]
    return AccountState(row["pk"], consent, login_scope=login_scope(token))


def account_middleware(get_response):
    def middleware(request):
        state = None

        def load_account():
            nonlocal state
            state = account_state(request)
            return state

        request.user = SimpleLazyObject(load_account)
        # Browser cookies (including CSRF) can already belong to another login
        # before that tab has initialized its queues. Older pages lack a scope.
        if request.method == "POST" and request.path_info.startswith(("/api/behavior/", "/api/feedback/")):
            scope = request.headers.get("X-Login-Scope")
            if scope is not None or "Origin" in request.headers or "Sec-Fetch-Site" in request.headers:
                user = request.user
                if user.is_authenticated and scope != user.login_scope:
                    return JsonResponse({"code": "login_scope_mismatch", "error": "화면을 새로고침해 주세요."}, status=403)
        response = get_response(request)
        # A delayed response may arrive after the browser has signed in again.
        if state is not None and state.expired_cookie:
            response.delete_cookie(state.expired_cookie, samesite="Lax")
        return response
    return middleware


def account_unavailable(request):
    return getattr(getattr(request, "user", None), "is_unavailable", False)


def analysis_allowed(request):
    user = getattr(request, "user", None)
    return bool(user and user.is_authenticated and getattr(user, "is_analysis_allowed", False))


def realtime_allowed(request):
    # 동의는 메시지의 사용자 ID에만 적용한다. 로그인 세션이 만료되면 비로그인으로 이어 간다.
    user = getattr(request, "user", None)
    if user is None:
        return not any(login_cookies(request))
    return getattr(user, "is_anonymous_session", False) or user.is_authenticated


def analysis_user_id(request):
    if analysis_allowed(request):
        return f"web-{request.user.pk}"
    return None


def login_page(request, error="", status=200):
    return render(request, "store_login.html", {"error": error}, status=status)


@sensitive_post_parameters("login_id", "password")
@require_http_methods(["GET", "POST"])
@never_cache
def login(request):
    if request.user.is_authenticated:
        return redirect("store-home")
    if request.method == "GET":
        return login_page(request)

    login_id = request.POST.get("login_id", "").strip()
    password = request.POST.get("password", "")
    if not login_id or not password or len(login_id) > 80 or len(password) > 256 or "\x00" in login_id:
        return login_page(request, LOGIN_ERROR, 400)
    try:
        user = authenticate(request, username=login_id, password=password)
        if user is None:
            return login_page(request, LOGIN_ERROR, 400)
        token = token_urlsafe(32)
        with transaction.atomic():
            # Serialize overlapping logins, including the first session for this user.
            if not active_accounts().select_for_update(of=("self",)).filter(
                pk=user.pk, password=user.password,
            ).only("pk").first():
                return login_page(request, LOGIN_ERROR, 400)
            LoginSession.objects.update_or_create(
                user_id=user.pk,
                defaults={"token_hash": token_hash(token), "expires_at": timezone.now() + LOGIN_DURATION},
            )
    except (DatabaseError, InterfaceError):
        return login_page(request, "지금은 로그인할 수 없습니다. 잠시 후 다시 시도해 주세요.", 503)

    rotate_token(request)
    response = redirect("store-home")
    for name, _ in login_cookies(request):
        response.delete_cookie(name, samesite="Lax")
    response.set_cookie(f"{LOGIN_COOKIE}_{login_scope(token)}", token,
                        httponly=True, secure=request.is_secure(), samesite="Lax")
    return response


@require_POST
@never_cache
def logout(request):
    from .screen_events import SESSION_COOKIE

    cookies = list(login_cookies(request))
    if cookies:
        try:
            LoginSession.objects.filter(token_hash__in=[token_hash(token) for _, token in cookies]).delete()
        except (DatabaseError, InterfaceError):
            return render(request, "store_login.html", {
                "retry_logout": True, "error": "로그아웃을 완료하지 못했습니다. 다시 시도해 주세요.",
            }, status=503)
    request.session.flush()
    rotate_token(request)
    response = redirect("store-home")
    for name, _ in cookies:
        response.delete_cookie(name, samesite="Lax")
    response.delete_cookie(GUEST_COOKIE, samesite="Lax")
    response.set_cookie(SESSION_COOKIE, str(uuid4()), max_age=30 * 24 * 60 * 60,
                        secure=request.is_secure(), samesite="Lax")
    return response
