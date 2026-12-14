"""데스크룸 로그인 세션. 브라우저에는 무작위 토큰만 전달한다."""
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import uuid4

from django.contrib.auth.hashers import check_password, make_password
from django.db import DatabaseError, InterfaceError
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.functional import SimpleLazyObject
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from .models import UserAccount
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

    @property
    def is_authenticated(self):
        return self.pk is not None


def token_hash(token):
    return sha256(token.encode()).hexdigest()


def active_accounts():
    return UserAccount.objects.filter(is_withdrawn=False, is_deletion_requested=False)


def account_state(request):
    token = request.COOKIES.get(LOGIN_COOKIE)
    if not token:
        return AccountState(is_anonymous_session=True)
    try:
        row = active_accounts().filter(
            token_hash=token_hash(token), expires_at__gt=timezone.now(),
        ).values("pk", "is_analysis_consented", "is_team_test").first()
    except (DatabaseError, InterfaceError):
        return AccountState(is_unavailable=True)
    if not row:
        return AccountState()
    return AccountState(row["pk"], row["is_analysis_consented"] and not row["is_team_test"])


def account_middleware(get_response):
    def middleware(request):
        request.user = SimpleLazyObject(lambda: account_state(request))
        return get_response(request)
    return middleware


def account_unavailable(request):
    return getattr(getattr(request, "user", None), "is_unavailable", False)


def analysis_allowed(request):
    user = getattr(request, "user", None)
    return bool(user and user.is_authenticated and getattr(user, "is_analysis_allowed", False))


def realtime_allowed(request):
    # 로그인하지 않은 사용자는 원래 세션 값으로 실시간 추천만 받는다.
    # 만료·탈퇴·조회 실패는 로그인 쿠키가 없는 경우와 구분한다.
    user = getattr(request, "user", None)
    if user is None:
        return not request.COOKIES.get(LOGIN_COOKIE)
    return getattr(user, "is_anonymous_session", False) or analysis_allowed(request)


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
        row = active_accounts().filter(login_id=login_id).values("pk", "password_hash").first()
        if not row:
            make_password(password)  # 알 수 없는 아이디에도 같은 비용으로 해시를 계산한다.
            return login_page(request, LOGIN_ERROR, 400)
        if not check_password(password, row["password_hash"]):
            return login_page(request, LOGIN_ERROR, 400)
        token = token_urlsafe(32)
        # 비밀번호 검증 중 계정이 변경됐다면 로그인을 허용하지 않는다.
        updated = active_accounts().filter(pk=row["pk"], password_hash=row["password_hash"]).update(
            token_hash=token_hash(token), expires_at=timezone.now() + LOGIN_DURATION,
        )
        if not updated:
            return login_page(request, LOGIN_ERROR, 400)
    except (DatabaseError, InterfaceError):
        return login_page(request, "지금은 로그인할 수 없습니다. 잠시 후 다시 시도해 주세요.", 503)

    rotate_token(request)
    response = redirect("store-home")
    response.set_cookie(LOGIN_COOKIE, token, httponly=True, secure=request.is_secure(), samesite="Lax")
    return response


@require_POST
@never_cache
def logout(request):
    from .screen_events import SESSION_COOKIE

    token = request.COOKIES.get(LOGIN_COOKIE)
    if token:
        try:
            UserAccount.objects.filter(token_hash=token_hash(token)).update(token_hash=None, expires_at=None)
        except (DatabaseError, InterfaceError):
            return render(request, "store_login.html", {
                "retry_logout": True, "error": "로그아웃을 완료하지 못했습니다. 다시 시도해 주세요.",
            }, status=503)
    request.session.flush()
    rotate_token(request)
    response = redirect("store-home")
    response.delete_cookie(LOGIN_COOKIE, samesite="Lax")
    response.delete_cookie(GUEST_COOKIE, samesite="Lax")
    response.set_cookie(SESSION_COOKIE, str(uuid4()), max_age=30 * 24 * 60 * 60,
                        secure=request.is_secure(), samesite="Lax")
    return response
