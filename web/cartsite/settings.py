import math
import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = False
# Enable only when an ingress we control strips and sets this header.
SECURE_PROXY_SSL_HEADER = (
    ("HTTP_X_FORWARDED_PROTO", "https")
    if os.environ.get("DJANGO_TRUST_PROXY_HEADERS", "0") == "1" else None
)
ALLOWED_HOSTS = [host.strip() for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",") if host.strip()]

INSTALLED_APPS = ["django.contrib.auth", "django.contrib.contenttypes", "django.contrib.humanize", "store"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "store.accounts.account_middleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "cartsite.urls"
WSGI_APPLICATION = "cartsite.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
    }
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["POSTGRES_DB"],
        "USER": os.environ["POSTGRES_USER"],
        "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        "HOST": os.environ.get("POSTGRES_HOST", "db"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": int(os.environ.get("DJANGO_DB_CONN_MAX_AGE", "60")),
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {
            "options": "-c search_path=web,public",
            "connect_timeout": int(os.environ.get("POSTGRES_CONNECT_TIMEOUT", "3")),
            "target_session_attrs": os.environ.get("POSTGRES_TARGET_SESSION_ATTRS", "read-write"),
            "keepalives": 1,
            "keepalives_idle": int(os.environ.get("POSTGRES_KEEPALIVES_IDLE", "15")),
            "keepalives_interval": int(os.environ.get("POSTGRES_KEEPALIVES_INTERVAL", "5")),
            "keepalives_count": int(os.environ.get("POSTGRES_KEEPALIVES_COUNT", "3")),
        },
    }
}
POSTGRES_RETRY_TIMEOUT_S = float(os.environ.get("POSTGRES_RETRY_TIMEOUT_S", "5"))
if not math.isfinite(POSTGRES_RETRY_TIMEOUT_S) or POSTGRES_RETRY_TIMEOUT_S <= 0:
    raise ValueError("POSTGRES_RETRY_TIMEOUT_S must be a positive finite number")
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_NAME = "deskroom_session"
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
CSRF_COOKIE_NAME = "local_cart_csrf"
# Exact public HTTPS origin for TLS termination without trusted proxy headers.
PAYMENT_PUBLIC_ORIGIN = os.getenv("DJANGO_PUBLIC_ORIGIN", "").strip().rstrip("/").lower()
if PAYMENT_PUBLIC_ORIGIN:
    import re
    if not re.fullmatch(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?", PAYMENT_PUBLIC_ORIGIN):
        raise ValueError("DJANGO_PUBLIC_ORIGIN requires one HTTPS origin without a path")
    CSRF_TRUSTED_ORIGINS = [PAYMENT_PUBLIC_ORIGIN]
CSRF_FAILURE_VIEW = "store.views.csrf_failure"
RECOMMENDATION_API_HOST = os.environ.get("RECOMMENDATION_API_HOST", "recommendation-api:8000")
REC_REQUEST_TIMEOUT_S = float(os.environ.get("REC_REQUEST_TIMEOUT_S", "4.5"))
if not math.isfinite(REC_REQUEST_TIMEOUT_S) or REC_REQUEST_TIMEOUT_S <= 0:
    raise ValueError("REC_REQUEST_TIMEOUT_S must be a positive finite number")
REFLECTION_POLL_INTERVAL_MS = int(os.environ.get("REFLECTION_POLL_INTERVAL_MS", "300"))
REFLECTION_TIMEOUT_MS = int(os.environ.get("REFLECTION_TIMEOUT_MS", "10000"))
PURCHASE_TIMEOUT_MS = int(os.environ.get("PURCHASE_TIMEOUT_MS", "12000"))
if not 0 < PURCHASE_TIMEOUT_MS <= 2**31 - 1:
    raise ValueError("PURCHASE_TIMEOUT_MS must fit in a positive browser timer")
if not 0 < REFLECTION_POLL_INTERVAL_MS <= REFLECTION_TIMEOUT_MS:
    raise ValueError("The reflection poll interval must fit in the screen wait limit")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {
        "store.models": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "store.recommendations": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
STATIC_URL = "/static/"
LANGUAGE_CODE = "ko-kr"
TIME_ZONE = "Asia/Seoul"
USE_TZ = True

CHAT_ENABLED = os.getenv("CHAT_ENABLED") == "1"
