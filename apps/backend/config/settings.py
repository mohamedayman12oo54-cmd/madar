"""
Django settings for the Madar backend.

Configuration is environment-driven (see .env.example) so the exact same
codebase runs safely in development and production — only the .env file
changes. Nothing sensitive is hard-coded here.
"""
import os
import sys
from datetime import timedelta
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from corsheaders.defaults import default_headers
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_str(name, default=""):
    """Like os.environ.get, but a blank value (`NAME=` in a .env file) counts as
    unset — otherwise an empty line silently overrides a safe default."""
    val = os.environ.get(name)
    return default if val is None or not val.strip() else val.strip()


def env_bool(name, default=False):
    val = env_str(name, "")
    if not val:
        return default
    return val.lower() in ("1", "true", "yes", "on")


def env_list(name, default=""):
    val = env_str(name, default)
    return [item.strip() for item in val.split(",") if item.strip()]


def env_int(name, default):
    val = os.environ.get(name)
    if val is None or not val.strip():
        return default
    try:
        return int(val)
    except ValueError:
        raise ImproperlyConfigured(f"{name} must be an integer, got {val!r}.")


# ---------------------------------------------------------------- core ----
# SECURITY WARNING: keep the secret key used in production secret, and set
# it via the DJANGO_SECRET_KEY environment variable — never commit a real
# one. The fallback only exists so `runserver` works in DEBUG without a .env.
_DEV_SECRET_KEY = "insecure-dev-only-key-do-not-use-in-production"
SECRET_KEY = env_str("DJANGO_SECRET_KEY", _DEV_SECRET_KEY)

DEBUG = env_bool("DJANGO_DEBUG", default=False)


# ------------------------------------------------- production guard rails --
# With DEBUG off the app refuses to start on configuration that is unsafe by
# construction, instead of booting and relying on someone reading a warning.
_PLACEHOLDER_PREFIXES = ("change-me", "changeme", "insecure", "your-", "secret")


def _https_only(name, values):
    bad = [v for v in values if v == "*" or not v.startswith("https://")]
    if bad:
        raise ImproperlyConfigured(
            f"{name} must contain only https:// origins when DJANGO_DEBUG is off "
            f"(offending: {bad})."
        )


if not DEBUG:
    if (
        SECRET_KEY == _DEV_SECRET_KEY
        or SECRET_KEY.lower().startswith(_PLACEHOLDER_PREFIXES)
        or len(SECRET_KEY) < 50
        or len(set(SECRET_KEY)) < 8
    ):
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY is missing, a placeholder, or too weak (need >= 50 chars, "
            "not a 'change-me' style value). Generate one with: "
            'python -c "from django.core.management.utils import get_random_secret_key as g; print(g())"'
        )


# In production there is no localhost default: the host list must be explicit.
ALLOWED_HOSTS = env_list(
    "DJANGO_ALLOWED_HOSTS",
    "localhost,127.0.0.1" if DEBUG else "",
)

if not DEBUG and (not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS):
    raise ImproperlyConfigured(
        "DJANGO_ALLOWED_HOSTS must list explicit hostnames "
        "(no '*', not empty) when DJANGO_DEBUG is off."
    )


# ------------------------------------------------------------ apps/mw -----
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",

    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",

    "accounts",
    "environments",
    "academics",
    "scheduling",
    "financials",
    "evaluation",
    "notifications",
    "content",
    "curriculum",
    "ai",
    "knowledge",
    "parents",
    "studentarea",
    "learning",
    "billing",
    "control",
    "campaigns",
]


MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "config.middleware.NullByteGuardMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]


ROOT_URLCONF = "config.urls"


TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]


WSGI_APPLICATION = "config.wsgi.application"


# --------------------------------------------------------------- data -----
# PostgreSQL is the ONLY supported database (SQLite support was removed).
# Billing (student-capacity limits, one invoice per cycle, webhook idempotency)
# relies on row locks and partial unique indexes. Credentials come from the
# environment only; there are no defaults for user/password/host.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env_str("DB_NAME", "madar"),
        "USER": os.environ.get("DB_USER", ""),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "HOST": os.environ.get("DB_HOST", ""),
        "PORT": os.environ.get("DB_PORT", "5432"),
        # Reusing connections matters on PostgreSQL (each new connection forks
        # a backend process). 0 = close after every request (safe default for
        # local dev). CONN_HEALTH_CHECKS stops a pooled connection that the
        # server already dropped from surfacing as a request error.
        "CONN_MAX_AGE": env_int("DB_CONN_MAX_AGE", 0),
        "CONN_HEALTH_CHECKS": env_bool("DB_CONN_HEALTH_CHECKS", default=False),
    }
}

_db = DATABASES["default"]
if not (_db["USER"] and _db["PASSWORD"] and _db["HOST"]):
    raise ImproperlyConfigured(
        "PostgreSQL needs DB_USER, DB_PASSWORD and DB_HOST (see backend/POSTGRESQL.md)."
    )


# ------------------------------------------------------------- cache -------
# Throttle counters (accounts/throttles.py) live in the cache, so the cache
# must be SHARED by every web worker or each worker enforces its own limit
# (and a restart wipes it). Django's built-in database cache satisfies that
# with no new dependency: run `python manage.py createcachetable` once per
# deployment. Local dev and the test suite use in-process memory.
CACHE_BACKEND = env_str(
    "DJANGO_CACHE_BACKEND",
    "locmem" if DEBUG else "db",
).lower()

if "test" in sys.argv or CACHE_BACKEND == "locmem":
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "madar-local",
        }
    }

elif CACHE_BACKEND == "db":
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "madar_cache",
        }
    }

else:
    raise ImproperlyConfigured(
        "DJANGO_CACHE_BACKEND must be 'db' or 'locmem'."
    )


# Which ai/providers.py implementation the worker uses.
#   "stub" — rule-based placeholders (default; needs no credentials).
#   "llm"  — the real model through the LLM client (ai/quiz_generation.py): quiz generation AND the Study
#            Assistant's answers; needs GEMINI_API_KEY / GEMINI_MODEL and QUIZ_LANGUAGE below. The monthly
#            State suggestion stays a transparent rule on the attendance/recitation counts (no model).
AI_PROVIDER = env_str("AI_PROVIDER", "stub")
# Tests must be hermetic: a developer .env that selects the real LLM must never make
# the suite call the network (cost, data leakage, flaky results). Tests that need the
# llm provider opt in with override_settings.
if "test" in sys.argv:
    AI_PROVIDER = "stub"

# Who runs an AI operation once it is saved (ai/dispatch.py).
#   "thread"   — (default) this process starts it immediately in a small pool, so the Study Assistant and
#                "quiz me" answer with no separate worker to run. `process_ai_operations` may still run beside it.
#   "external" — only `manage.py process_ai_operations` (cron / --loop) works on operations.
AI_WORKER_MODE = env_str("AI_WORKER_MODE", "thread")
if AI_WORKER_MODE not in ("thread", "external"):
    raise ImproperlyConfigured("AI_WORKER_MODE must be 'thread' or 'external'.")
AI_INLINE_WORKERS = env_int("AI_INLINE_WORKERS", 4)   # simultaneous provider calls from this process
if "test" in sys.argv:
    AI_WORKER_MODE = "external"  # tests drive the worker by hand; threads would race the test transaction

# --- Intelligent Student Monitoring Agent (ai/agent_*.py) ------------------------
# Global kill-switch. OFF by default and never implied by the presence of users: the agent also needs the
# `ai.performance_analysis` entitlement and an explicit per-environment activation (ai.AgentActivation).
# Checked at the API, in the worker and again at intervention execution.
AGENT_FEATURE_ENABLED = env_bool("AGENT_FEATURE_ENABLED", False)

# --- Monitoring Agent LLM provider (ai/agent_llm.py, ai/openai_compatible.py) — Stage 05-A -----------------
# INDEPENDENT of the AI Quiz / Study Assistant provider above (LLM_PROVIDER / GEMINI_*): the agent's Stage 01-03 use
# ONLY these settings and never fall back to Gemini. Values are kept as raw strings and validated lazily when an agent
# client is requested (ai.agent_llm.AgentLLMConfig), so a missing or malformed value never blocks Django start-up,
# the workers or any other AI feature. Documented in ai/AGENT_EVALUATION.md.
AGENT_LLM_PROVIDER = env_str("AGENT_LLM_PROVIDER", "openai_compatible")
AGENT_LLM_BASE_URL = env_str("AGENT_LLM_BASE_URL", "")          # e.g. https://api.groq.com/openai/v1
AGENT_LLM_API_KEY = env_str("AGENT_LLM_API_KEY", "")            # agent-specific; never GEMINI_API_KEY
AGENT_LLM_MODEL = env_str("AGENT_LLM_MODEL", "")                # no default: models change
AGENT_LLM_PROFILE = env_str("AGENT_LLM_PROFILE", "")            # groq | openrouter | generic; blank = from the host
AGENT_LLM_ALLOWED_HOSTS = env_str("AGENT_LLM_ALLOWED_HOSTS", "api.groq.com,openrouter.ai")
AGENT_LLM_STRUCTURED_OUTPUT = env_str("AGENT_LLM_STRUCTURED_OUTPUT", "json_object")  # json_schema | json_object | none
AGENT_LLM_STRICT_SCHEMA = env_str("AGENT_LLM_STRICT_SCHEMA", "true")
AGENT_LLM_TOKEN_PARAMETER = env_str("AGENT_LLM_TOKEN_PARAMETER", "")  # max_tokens | max_completion_tokens; blank = profile
AGENT_LLM_MAX_OUTPUT_TOKENS = env_str("AGENT_LLM_MAX_OUTPUT_TOKENS", "4096")
AGENT_LLM_TIMEOUT_SECONDS = env_str("AGENT_LLM_TIMEOUT_SECONDS", "60")
AGENT_LLM_MAX_RETRIES = env_str("AGENT_LLM_MAX_RETRIES", "1")
AGENT_LLM_RETRY_BASE_SECONDS = env_str("AGENT_LLM_RETRY_BASE_SECONDS", "1")
AGENT_LLM_RETRY_MAX_WAIT_SECONDS = env_str("AGENT_LLM_RETRY_MAX_WAIT_SECONDS", "30")
AGENT_LLM_TEMPERATURE = env_str("AGENT_LLM_TEMPERATURE", "0")   # set to an empty value to not send it
if os.environ.get("AGENT_LLM_TEMPERATURE") is not None and not os.environ["AGENT_LLM_TEMPERATURE"].strip():
    AGENT_LLM_TEMPERATURE = ""
AGENT_LLM_TOP_P = env_str("AGENT_LLM_TOP_P", "")
# Stage 05-B efficiency controls. Blank = not sent / global cap. Reasoning controls exist only for the openrouter
# (`reasoning` object) and groq (`reasoning_effort`) profiles; set at most one of the two.
AGENT_LLM_REASONING_EFFORT = env_str("AGENT_LLM_REASONING_EFFORT", "")          # low | medium | high
AGENT_LLM_REASONING_MAX_TOKENS = env_str("AGENT_LLM_REASONING_MAX_TOKENS", "")  # openrouter only, e.g. 1024
AGENT_LLM_STAGE01_MAX_OUTPUT_TOKENS = env_str("AGENT_LLM_STAGE01_MAX_OUTPUT_TOKENS", "")
AGENT_LLM_STAGE02_MAX_OUTPUT_TOKENS = env_str("AGENT_LLM_STAGE02_MAX_OUTPUT_TOKENS", "")
AGENT_LLM_STAGE03_MAX_OUTPUT_TOKENS = env_str("AGENT_LLM_STAGE03_MAX_OUTPUT_TOKENS", "")
# Model price metadata for cost ESTIMATES (per million tokens). Blank = unknown; a provider is never assumed free.
AGENT_LLM_INPUT_PRICE_PER_MILLION = env_str("AGENT_LLM_INPUT_PRICE_PER_MILLION", "")
AGENT_LLM_OUTPUT_PRICE_PER_MILLION = env_str("AGENT_LLM_OUTPUT_PRICE_PER_MILLION", "")
AGENT_LLM_PRICE_CURRENCY = env_str("AGENT_LLM_PRICE_CURRENCY", "USD")
# Explicit opt-in for `manage.py evaluate_monitoring_agent --mode live`. Independent of AGENT_FEATURE_ENABLED: live
# evaluation never needs (or enables) the production agent routes.
AGENT_LLM_EVALUATION_ENABLED = env_bool("AGENT_LLM_EVALUATION_ENABLED", False)
if "test" in sys.argv:
    # Hermetic tests: a developer .env with a real agent key must never let the suite reach a provider, and no local
    # tuning (provider, caps, reasoning) may change test behaviour. Tests that need values set them with override_settings.
    AGENT_LLM_API_KEY = ""
    AGENT_LLM_EVALUATION_ENABLED = False
    AGENT_LLM_BASE_URL = AGENT_LLM_MODEL = AGENT_LLM_PROFILE = AGENT_LLM_TOKEN_PARAMETER = AGENT_LLM_TOP_P = ""
    AGENT_LLM_REASONING_EFFORT = AGENT_LLM_REASONING_MAX_TOKENS = ""
    AGENT_LLM_STAGE01_MAX_OUTPUT_TOKENS = AGENT_LLM_STAGE02_MAX_OUTPUT_TOKENS = AGENT_LLM_STAGE03_MAX_OUTPUT_TOKENS = ""
    AGENT_LLM_ALLOWED_HOSTS, AGENT_LLM_STRUCTURED_OUTPUT, AGENT_LLM_STRICT_SCHEMA = "api.groq.com,openrouter.ai", "json_object", "true"
    AGENT_LLM_MAX_OUTPUT_TOKENS, AGENT_LLM_TIMEOUT_SECONDS, AGENT_LLM_MAX_RETRIES = "4096", "60", "1"
    AGENT_LLM_RETRY_BASE_SECONDS, AGENT_LLM_RETRY_MAX_WAIT_SECONDS, AGENT_LLM_TEMPERATURE = "1", "30", "0"
    AGENT_LLM_INPUT_PRICE_PER_MILLION = AGENT_LLM_OUTPUT_PRICE_PER_MILLION = ""

# --- AI Quiz generation (ai/quiz_contract.py, ai/quiz_prompt.py) ---------------
# The quiz LANGUAGE has no default: Madar has no language policy yet, so the
# deployment must choose one explicitly. One of: ar-msa (Modern Standard
# Arabic), ar-eg (Egyptian Arabic), en. Unset => generation fails with a clear
# "not configured" error instead of the code picking a language.
QUIZ_LANGUAGE = env_str("QUIZ_LANGUAGE", "")
# Total model calls per quiz: 1 generation + (N-1) corrective regenerations. 1..3.
QUIZ_MAX_ATTEMPTS = env_int("QUIZ_MAX_ATTEMPTS", 2)
# Below this many characters of lesson material the quiz fails explicitly with
# "insufficient source" instead of asking the model to invent content.
QUIZ_MIN_SOURCE_CHARS = env_int("QUIZ_MIN_SOURCE_CHARS", 400)
# One extra, non-retried model call per quiz request that classifies the
# transcript as EDUCATIONAL / NON_EDUCATIONAL before any quiz is generated
# (ai/content_validation_prompt.py). On by default; set to False to generate
# a quiz from every transcript regardless of content, as before this setting
# existed.
QUIZ_CONTENT_VALIDATION_ENABLED = env_bool("QUIZ_CONTENT_VALIDATION_ENABLED", True)
# Speed: run that check AT THE SAME TIME as the first generation attempt instead of before it, so the student
# waits for one model call, not two. A NON_EDUCATIONAL verdict still discards the quiz and no corrective retry is
# started once it is known. Set False to keep the strict "check first, generate after" order.
QUIZ_VALIDATION_PARALLEL = env_bool("QUIZ_VALIDATION_PARALLEL", True)
# The classifier only needs to recognise WHAT the lesson is, not read every minute of it: above this many
# characters it sees the beginning, middle and end (a third each). 0 = always the whole transcript.
QUIZ_VALIDATION_SAMPLE_CHARS = env_int("QUIZ_VALIDATION_SAMPLE_CHARS", 9000)

# --- LLM client foundation (ai/llm.py, ai/gemini.py) --------------------------
# The low-level "send text, get text" seam a future real AIProvider will sit
# on. Nothing in the product calls it yet; `manage.py check_llm_provider`
# verifies it. Credentials and the model id come ONLY from the environment —
# there is deliberately no default model (available models change), and no key
# is ever hardcoded. Provider quotas are not assumed anywhere in the code.
LLM_PROVIDER = env_str("LLM_PROVIDER", "gemini")
GEMINI_API_KEY = env_str("GEMINI_API_KEY", "")
GEMINI_MODEL = env_str("GEMINI_MODEL", "")
# Optional "how much the model thinks before answering" (Gemini). Thinking models are noticeably slower; for quiz
# writing and short tutor answers little or none is enough. Blank = do not send anything (the model's default).
# A whole number is a token budget (Gemini 2.5: 0 = off); minimal/low/medium/high is a level (Gemini 3.x).
# Check a change with `manage.py check_llm_provider` — a model that does not accept the field answers 400.
GEMINI_THINKING = env_str("GEMINI_THINKING", "")
# Per socket operation (connect / read), not a total deadline.
LLM_TIMEOUT_SECONDS = env_int("LLM_TIMEOUT_SECONDS", 60)
# 0 = do not send a limit; use the provider's own default.
LLM_MAX_OUTPUT_TOKENS = env_int("LLM_MAX_OUTPUT_TOKENS", 0)
# Retries apply only to transient failures (429, timeout, network, 5xx).
LLM_MAX_RETRIES = env_int("LLM_MAX_RETRIES", 2)
LLM_RETRY_BASE_SECONDS = env_int("LLM_RETRY_BASE_SECONDS", 1)
LLM_RETRY_MAX_WAIT_SECONDS = env_int("LLM_RETRY_MAX_WAIT_SECONDS", 30)


# Test runs only: PBKDF2 is deliberately slow (that is its job in production);
# a fast hasher keeps the suite quick without touching real password security.
if "test" in sys.argv:
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


AUTH_USER_MODEL = "accounts.User"


AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME":
            "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {
        "NAME":
            "django.contrib.auth.password_validation.CommonPasswordValidator"
    },
    {
        "NAME":
            "accounts.validators.MadarPasswordValidator"
    },
]


# ------------------------------------------------------------- i18n/tz ----
LANGUAGE_CODE = "ar"

TIME_ZONE = env_str(
    "DJANGO_TIME_ZONE",
    "Africa/Cairo",
)

USE_I18N = True
USE_TZ = True


# ------------------------------------------------------------- static -----
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# --------------------------------------------------------- DRF / JWT ------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        # SimpleJWT + session_version check (revoked sessions stop working
        # immediately) — see accounts/authentication.py.
        "accounts.authentication.MadarJWTAuthentication",
        # Guardians have no User row; they present a signed, read-only
        # session bound to one Enrollment (parents/auth.py).
        "parents.auth.ParentSessionAuthentication",
    ),

    # Secure by default: every view requires auth unless it explicitly
    # opts out (AllowAny) — so a forgotten permission_classes never
    # accidentally exposes an endpoint.
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),

    # Throttles are attached explicitly, per view (accounts/throttles.py).
    "DEFAULT_THROTTLE_CLASSES": (),

    "DEFAULT_THROTTLE_RATES": {
        # --- per client IP ---
        "login": "10/min",
        "otp-request": "5/hour",
        "otp-verify": "10/hour",
        "sensitive": "20/hour",

        # --- per submitted identifier (phone/email), any number of IPs ---
        "login-account": "20/hour",
        "otp-target": "5/hour",
        # guardian code login: per IP, per guardian phone, per student code
        "guardian-login": "30/hour",
        "guardian-phone": "10/hour",
        "guardian-code": "10/hour",
        # session self check-in (public): per IP / per phone / per link (covers the whole class)
        "checkin-ip": "120/hour",
        "checkin-phone": "8/hour",
        "checkin-link": "200/hour",
        # student self-registration (public): per IP / per phone / per link
        "register-ip": "60/hour",
        "register-phone": "5/hour",
        "register-link": "300/hour",
        # launch-campaign applications (public): per IP / per phone / per link
        "campaign-ip": "120/hour",
        "campaign-phone": "5/hour",
        "campaign-link": "1500/hour",

        # --- per authenticated user ---
        "scan": "240/min",
        "video-upload": "20/hour",
        "video-upload-chunk": "600/min",   # chunks of a running upload (not attempts)
        "exam-answer": "240/min",   # autosave while sitting an exam
        "exam-event": "60/min",     # integrity events reported by the exam page
        "student-add": "300/hour",
        "ai-submit": "30/hour",
        "billing-checkout": "10/hour",
        "billing-cancel": "10/hour",
        "billing-status": "120/min",
        "billing-webhook": "600/min",
        # support tickets raised / answered by teachers and students (control app)
        "support-write": "60/hour",
        "broadcast": "20/hour",
        "class-pass": "600/hour",
        "push-test": "10/hour",
        "guardian-message": "120/hour",
        "guardian-reply": "20/hour",
        "password-change": "10/hour",
        "token-refresh": "300/hour",
    },

    # How many reverse proxies sit in front of Django and append to
    # X-Forwarded-For. 0 (default) means "trust none": the header is ignored
    # and the socket address is the client IP, so it cannot be spoofed to
    # dodge throttling. Set DJANGO_NUM_PROXIES=N only when N trusted proxies
    # really append the real client address.
    "NUM_PROXIES": env_int(
        "DJANGO_NUM_PROXIES",
        0,
    ),

    "DEFAULT_RENDERER_CLASSES": (
        "rest_framework.renderers.JSONRenderer",
    ),

    "DEFAULT_PARSER_CLASSES": (
        "rest_framework.parsers.JSONParser",
    ),

    # Phase 2+ tenant-scoped list endpoints (Grade/Group/Session/...) get
    # pagination for free by using generics/viewsets. The current teacher/
    # student environment lists are plain APIViews and stay unpaginated on
    # purpose (see environments/tenancy.py:StandardPagination).
    "DEFAULT_PAGINATION_CLASS":
        "environments.tenancy.StandardPagination",

    "EXCEPTION_HANDLER":
        "config.exceptions.api_exception_handler",

    "TEST_REQUEST_DEFAULT_FORMAT": "json",
}


SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=14),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}


# ------------------------------------------------------------- CORS -------
# Explicit allow-list only — never a wildcard, since that would let any
# website read API responses on a logged-in user's behalf if credentials
# were ever involved. We use header-based JWT (no cookies), so credentials
# stay off too.

CORS_ALLOWED_ORIGINS = env_list(
    "CORS_ALLOWED_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173" if DEBUG else "",
)

CORS_ALLOW_CREDENTIALS = False


# Custom header sent by the Madar frontend to identify
# the active environment/tenant.
CORS_ALLOW_HEADERS = [
    *default_headers,
    "x-madar-environment",
    # Resumable video upload. Without these the browser's preflight fails and
    # the PATCH never reaches Django at all — which surfaces to the user as a
    # bare "unexpected error" with nothing in the server log.
    "upload-offset",
    "upload-length",
    "tus-resumable",
]

# The client must be able to READ the server's authoritative offset to resume.
CORS_EXPOSE_HEADERS = [
    "upload-offset",
    "upload-length",
]


CSRF_TRUSTED_ORIGINS = env_list(
    "DJANGO_CSRF_TRUSTED_ORIGINS",
    "",
)


if not DEBUG:
    _https_only(
        "CORS_ALLOWED_ORIGINS",
        CORS_ALLOWED_ORIGINS,
    )

    _https_only(
        "DJANGO_CSRF_TRUSTED_ORIGINS",
        CSRF_TRUSTED_ORIGINS,
    )


# --------------------------------------------------------- security -------
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"


# Request bodies are small JSON documents (Phase 5 file handling will set its
# own, separate limits). An explicit cap keeps oversized JSON from being
# buffered in memory.
# The resumable uploader PATCHes chunks up to MAX_CHUNK_BYTES (16 MiB), and
# Django raises RequestDataTooBig when `request.body` exceeds this limit — so
# it MUST stay above the chunk size or every real upload fails while small
# test chunks pass.
DATA_UPLOAD_MAX_MEMORY_SIZE = env_int("DATA_UPLOAD_MAX_MEMORY_SIZE", 20 * 1024 * 1024)

# --- Private media (uploaded videos) ----------------------------------------
# NOT under STATIC_ROOT and never mapped to a public URL: every byte is served
# by an authenticated, authorisation-checked view (content.streaming). Uploads
# are large, so they stream to a temp file instead of being buffered in memory.
MEDIA_ROOT = os.environ.get("MEDIA_ROOT") or str(BASE_DIR / "private-media")
MEDIA_URL = None  # deliberately unset: there is no public media URL

VIDEO_MAX_BYTES = env_int("VIDEO_MAX_BYTES", 4 * 1024 * 1024 * 1024)  # 4 GB — uploads are chunked and resumable
# Starting a video upload: this many tries, then a cooldown with a visible timer, then the allowance is full again.
VIDEO_UPLOAD_ATTEMPTS = env_int("VIDEO_UPLOAD_ATTEMPTS", 5)
VIDEO_UPLOAD_COOLDOWN_SECONDS = env_int("VIDEO_UPLOAD_COOLDOWN_SECONDS", 5 * 60)
DOCUMENT_MAX_BYTES = env_int("DOCUMENT_MAX_BYTES", 50 * 1024 * 1024)  # PDF study files, single request
FILE_UPLOAD_MAX_MEMORY_SIZE = env_int("FILE_UPLOAD_MAX_MEMORY_SIZE", 2 * 1024 * 1024)
# Uploaded files must never be executable, and the private dir must not be
# world-readable.
FILE_UPLOAD_PERMISSIONS = 0o640
FILE_UPLOAD_DIRECTORY_PERMISSIONS = 0o750

# How long a signed playback URL stays valid. Short enough that a copied link
# dies quickly; long enough to start a video on a slow connection.
# A playback URL must be self-authenticating (a <video> element cannot send an
# Authorization header), which makes it a BEARER credential: anyone holding it
# can stream until it expires. Hence a deliberately short life — long enough to
# start playing, short enough that a copied link is near-useless. The player
# re-requests a ticket when it needs one.
VIDEO_PLAYBACK_TTL_SECONDS = env_int("VIDEO_PLAYBACK_TTL_SECONDS", 120)
# Which content/providers.py implementation serves video. "local" = Madar
# stores and streams it itself (one rendition, no transcoding). A hosted
# provider would be added there, not by changing the domain.
VIDEO_PROVIDER = env_str("VIDEO_PROVIDER", "local")
# When behind nginx, set this to the internal location to hand streaming off
# to the web server (X-Accel-Redirect) instead of piping bytes through Django.
VIDEO_XACCEL_PREFIX = env_str("VIDEO_XACCEL_PREFIX", "")

# --- Lesson transcription (content/transcription.py) ------------------------
# "gemini_audio" is the only active provider: ffmpeg pulls a small mono mp3 out of the video and Gemini
# (`generateContent`, audio sent inline, through ai.gemini.GeminiClient) writes what is said with timestamps.
# If it is unconfigured, rate limited, times out or is otherwise unavailable, the transcript fails and can be retried.
# Local faster-whisper is FROZEN: "faster_whisper" is not accepted here.
TRANSCRIPTION_PROVIDER = env_str("TRANSCRIPTION_PROVIDER", "gemini_audio")
# Blank during test runs regardless of the environment (same reasoning as
# VIDEO_TRANSCODE below): the suite must never place a real network call.
# The key is read ONLY from the environment variable `api_for_transcript` (put it in .env, which is git-ignored);
# it is never written in source. It is a Gemini API key, separate from GEMINI_API_KEY (quizzes and the assistant).
TRANSCRIPT_API_KEY = env_str("api_for_transcript", "") if "test" not in sys.argv else ""
# The Gemini model that transcribes. Blank = GEMINI_MODEL (the one the quiz generator already uses).
GEMINI_TRANSCRIBE_MODEL = env_str("GEMINI_TRANSCRIBE_MODEL", "")
# Per request (one piece of audio). Audio longer than TRANSCRIPT_CHUNK_SECONDS goes out in pieces of that length
# (never more than ~26 minutes: a whole inline request may not pass 20 MB) and the pieces are stitched back in order.
TRANSCRIPT_TIMEOUT_SECONDS = env_int("TRANSCRIPT_TIMEOUT_SECONDS", 180)
TRANSCRIPT_CHUNK_SECONDS = env_int("TRANSCRIPT_CHUNK_SECONDS", 600)
# Output cap per piece. On "thinking" models the thinking tokens count toward it, hence the generous default.
TRANSCRIPT_MAX_OUTPUT_TOKENS = env_int("TRANSCRIPT_MAX_OUTPUT_TOKENS", 32768)
# Same syntax as GEMINI_THINKING (a token budget, or minimal/low/medium/high). Blank sends nothing.
TRANSCRIPT_THINKING = env_str("TRANSCRIPT_THINKING", "")
# Optional full path to ffmpeg. Otherwise: the one on PATH, then the copy bundled with `imageio-ffmpeg`.
FFMPEG_BINARY = env_str("FFMPEG_BINARY", "")
# Frozen with faster-whisper: nothing reads the next three until it is registered again.
TRANSCRIPTION_MODEL = env_str("TRANSCRIPTION_MODEL", "small")
# cpu works everywhere. "cuda" needs the NVIDIA CUDA/cuBLAS libraries installed; "auto" picks
# cuda whenever a GPU is present and then fails if those libraries are missing.
TRANSCRIPTION_DEVICE = env_str("TRANSCRIPTION_DEVICE", "cpu")
TRANSCRIPTION_COMPUTE_TYPE = env_str("TRANSCRIPTION_COMPUTE_TYPE", "int8")
# "" = auto-detect the spoken language; or force one, e.g. "ar".
TRANSCRIPTION_LANGUAGE = env_str("TRANSCRIPTION_LANGUAGE", "")
# "thread" = run inside the web process right after upload (zero setup);
# "worker" = only `manage.py transcribe_videos` processes them (production).
TRANSCRIPTION_BACKGROUND = env_str("TRANSCRIPTION_BACKGROUND", "thread")
# Quality ladder (360p/480p/720p/1080p) generated with ffmpeg after an upload.
# Needs `ffmpeg` + `ffprobe` on the server; if they are missing nothing breaks,
# students just see "تلقائي" (the original). Off while running the test suite.
VIDEO_TRANSCODE = env_bool("VIDEO_TRANSCODE", True) and "test" not in sys.argv
VIDEO_TRANSCODE_SYNC = False          # True = encode inside the request (tests only)
VIDEO_TRANSCODE_TIMEOUT = env_int("VIDEO_TRANSCODE_TIMEOUT", 3600)  # per rendition, seconds


# ------------------------------------------------- payment provider -------
# Which billing/providers.py implementation handles payments (BILL-WU-017).
# "fake" = a deterministic in-process fake with no network/credentials,
# default in DEBUG or under the test runner. "kashier" is the real adapter
# (BILL-WU-018, not implemented yet); its keys are mode-specific (test vs.
# live) and Kashier's own docs (reviewed 2026-10-15) say a key from one mode
# can't be used in the other.
PAYMENT_PROVIDER = env_str("PAYMENT_PROVIDER", "fake" if (DEBUG or "test" in sys.argv) else "kashier")
if "test" in sys.argv:
    PAYMENT_PROVIDER = "fake"  # never let a .env point the suite at a real payment provider
KASHIER_MODE = env_str("KASHIER_MODE", "test")
KASHIER_MERCHANT_ID = env_str("KASHIER_MERCHANT_ID", "")
KASHIER_PAYMENT_API_KEY_TEST = env_str("KASHIER_PAYMENT_API_KEY_TEST", "")
KASHIER_PAYMENT_API_KEY_LIVE = env_str("KASHIER_PAYMENT_API_KEY_LIVE", "")
KASHIER_SECRET_KEY_TEST = env_str("KASHIER_SECRET_KEY_TEST", "")
KASHIER_SECRET_KEY_LIVE = env_str("KASHIER_SECRET_KEY_LIVE", "")
KASHIER_API_BASE_TEST = env_str("KASHIER_API_BASE_TEST", "https://test-api.kashier.io")
KASHIER_API_BASE_LIVE = env_str("KASHIER_API_BASE_LIVE", "https://api.kashier.io")
KASHIER_FEP_BASE_TEST = env_str("KASHIER_FEP_BASE_TEST", "https://test-fep.kashier.io")
KASHIER_FEP_BASE_LIVE = env_str("KASHIER_FEP_BASE_LIVE", "https://fep.kashier.io")
# Public HTTPS URL Kashier calls (the ONE inbound integration, ADR-016). Kashier rejects
# localhost/private addresses, so sandbox needs a tunnel/staging URL.
KASHIER_WEBHOOK_URL = env_str("KASHIER_WEBHOOK_URL", "")
# Where the teacher's BROWSER lands after the hosted page (a FRONTEND route, display only —
# a redirect is never proof of payment). e.g. https://app.example.com/app/billing
BILLING_CHECKOUT_RETURN_URL = env_str("BILLING_CHECKOUT_RETURN_URL", "")
# How a renewal charge is labelled. Kashier's own pages disagree (CONTAUTH vs RECURRING / MOTO): confirm in test mode.
KASHIER_CHARGE_INTERACTION_SOURCE = env_str("KASHIER_CHARGE_INTERACTION_SOURCE", "CONTAUTH")
# BILL-EXT-01: agreement cadence values are configuration, deliberately NOT defaulted.
KASHIER_AGREEMENT_TYPE = env_str("KASHIER_AGREEMENT_TYPE", "")
KASHIER_AGREEMENT_PAYMENT_FREQUENCY = env_str("KASHIER_AGREEMENT_PAYMENT_FREQUENCY", "")
KASHIER_AGREEMENT_MIN_DAYS_BETWEEN = env_str("KASHIER_AGREEMENT_MIN_DAYS_BETWEEN", "")
KASHIER_AGREEMENT_EXPIRY_DATE = env_str("KASHIER_AGREEMENT_EXPIRY_DATE", "")
KASHIER_AGREEMENT_NUMBER_OF_PAYMENTS = env_str("KASHIER_AGREEMENT_NUMBER_OF_PAYMENTS", "")


if KASHIER_MODE not in ("test", "live"):
    raise ImproperlyConfigured("KASHIER_MODE must be 'test' or 'live'.")

# The fake provider must be impossible to select in production: it is a
# no-credentials stand-in, never a real payment path.
if not DEBUG and PAYMENT_PROVIDER == "fake":
    raise ImproperlyConfigured(
        "PAYMENT_PROVIDER=fake is not allowed when DJANGO_DEBUG is off. Configure "
        "PAYMENT_PROVIDER=kashier with the keys for the configured KASHIER_MODE."
    )

if not DEBUG and PAYMENT_PROVIDER == "kashier":
    _kashier_api_key = KASHIER_PAYMENT_API_KEY_TEST if KASHIER_MODE == "test" else KASHIER_PAYMENT_API_KEY_LIVE
    _kashier_secret = KASHIER_SECRET_KEY_TEST if KASHIER_MODE == "test" else KASHIER_SECRET_KEY_LIVE
    _kashier_api_key_name = "KASHIER_PAYMENT_API_KEY_TEST" if KASHIER_MODE == "test" else "KASHIER_PAYMENT_API_KEY_LIVE"
    _kashier_secret_name = "KASHIER_SECRET_KEY_TEST" if KASHIER_MODE == "test" else "KASHIER_SECRET_KEY_LIVE"
    _kashier_missing = [
        name for name, value in (
            ("KASHIER_MERCHANT_ID", KASHIER_MERCHANT_ID),
            (_kashier_api_key_name, _kashier_api_key),
            (_kashier_secret_name, _kashier_secret),
            ("KASHIER_WEBHOOK_URL", KASHIER_WEBHOOK_URL),
            ("BILLING_CHECKOUT_RETURN_URL", BILLING_CHECKOUT_RETURN_URL),
        )
        if not value
    ]
    if _kashier_missing:
        raise ImproperlyConfigured(
            f"PAYMENT_PROVIDER=kashier (KASHIER_MODE={KASHIER_MODE!r}) is missing: "
            f"{', '.join(_kashier_missing)}."
        )
    for _name, _url in (("KASHIER_WEBHOOK_URL", KASHIER_WEBHOOK_URL),
                        ("BILLING_CHECKOUT_RETURN_URL", BILLING_CHECKOUT_RETURN_URL)):
        if _url and not _url.lower().startswith("https://"):
            raise ImproperlyConfigured(f"{_name} must be an https:// URL in production.")

# Live-mode kill switch for the renewal-charging worker (BILL-WU-025).
# Madar owns the billing schedule and initiates each cycle's charge
# itself, so this is the one setting that decides whether a real card is
# ever actually charged. Stays False until BILL-WU-026 (the 30-day
# compatibility gate) passes — this unit builds and verifies the
# capability against the fake provider only; it never flips this on.
BILLING_RENEWALS_LIVE_ENABLED = env_bool("BILLING_RENEWALS_LIVE_ENABLED", False)


# HTTPS-only hardening — left off in DEBUG so local http:// dev keeps working.
SECURE_SSL_REDIRECT = env_bool(
    "DJANGO_SECURE_SSL_REDIRECT",
    default=not DEBUG,
)

# The Django admin is a password form with no throttle: in production it is OFF unless an operator
# deliberately turns it on, and then it should live on a non-guessable path (and ideally behind a VPN /
# IP allow-list at the proxy). The product itself never needs it (it is an API + SPA).
ENABLE_ADMIN = env_bool("DJANGO_ENABLE_ADMIN", default=DEBUG or "test" in sys.argv)
ADMIN_URL = env_str("DJANGO_ADMIN_PATH", "admin/").strip("/") + "/"

SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG

SESSION_COOKIE_HTTPONLY = True

CSRF_COOKIE_HTTPONLY = True
# Django admin only; the API uses Bearer tokens, not cookies

SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

SECURE_HSTS_SECONDS = (
    0
    if DEBUG
    else env_int(
        "DJANGO_HSTS_SECONDS",
        60 * 60 * 24 * 30,
    )
)

SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool(
    "DJANGO_HSTS_INCLUDE_SUBDOMAINS",
    default=not DEBUG,
)

SECURE_HSTS_PRELOAD = env_bool(
    "DJANGO_HSTS_PRELOAD",
    default=not DEBUG,
)


# Behind a TLS-terminating reverse proxy Django only sees plain HTTP, so
# SECURE_SSL_REDIRECT would redirect forever unless it can learn the original
# scheme. Only enable this when the proxy OVERWRITES X-Forwarded-Proto (never
# passes a client-supplied value through) — otherwise clients could forge it.
if env_bool(
    "DJANGO_BEHIND_TLS_PROXY",
    default=False,
):
    SECURE_PROXY_SSL_HEADER = (
        "HTTP_X_FORWARDED_PROTO",
        "https",
    )


# The OTP code is NEVER returned by the API outside `manage.py test` (the suite
# reads it from the `debug_otp` field). It is deliberately NOT controlled by an
# environment variable: anything in the response is readable by anyone in the
# browser's Network tab, which defeats sending the code to a phone/inbox, and a
# forgotten `.env` line must never be able to switch it on. In development read
# the code from the runserver terminal (console email) or your real inbox.
EXPOSE_OTP_IN_RESPONSE = "test" in sys.argv


# ------------------------------------------------- OTP delivery (SMS/email) -
# Email goes through Django's normal email machinery. In DEBUG the default is
# the console backend (the message is printed by runserver); outside DEBUG it
# is SMTP and EMAIL_HOST / EMAIL_HOST_USER / EMAIL_HOST_PASSWORD must be set
# (Gmail SMTP works with an app password: smtp.gmail.com:587, TLS).
EMAIL_BACKEND = env_str(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend" if DEBUG else "django.core.mail.backends.smtp.EmailBackend",
)
EMAIL_HOST = env_str("EMAIL_HOST", "")
EMAIL_PORT = env_int("EMAIL_PORT", 587)
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", default=True)
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = env_str("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER or "Madar <no-reply@madar.local>")

# SMS has no built-in provider. Point this at a class with
# `send(phone, message)` (see accounts/delivery.py) once an SMS account
# exists. The default only logs, and outside DEBUG it refuses to pretend a
# message was sent.
OTP_SMS_BACKEND = env_str("OTP_SMS_BACKEND", "accounts.delivery.ConsoleSMSBackend")
# Fixed at startup (not read from settings.DEBUG at runtime, which Django's
# test runner forces to False): may the console SMS stand-in count as "sent"?
OTP_SMS_CONSOLE_ALLOWED = DEBUG


# ------------------------------------------------------------ logging -----
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,

    "formatters": {
        "simple": {
            "format": "[{asctime}] {levelname} {name}: {message}",
            "style": "{",
        },
    },

    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },

    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },

    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "WARNING" if not DEBUG else "INFO",
            "propagate": False,
        },

        "django.security": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },

        # BILL-WU-035: structured, redacted billing money-state lines
        # (`billing/audit.py`'s `log()` is the only caller). INFO so a
        # production deployment keeps every event/attempt/reconciliation/
        # renewal line without DEBUG's unrelated noise.
        "billing": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}


# ---- Web Push (notifications that reach a closed app) ---------------------------------------------
# Generate once per deployment:  python manage.py generate_vapid_keys   and paste the lines into .env.
# Leave both keys empty to keep in-app notifications only (the worker then uses the null provider).
VAPID_PUBLIC_KEY = env_str("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = env_str("VAPID_PRIVATE_KEY", "")
VAPID_CONTACT = env_str("VAPID_CONTACT", "mailto:admin@example.com")
# Blank during test runs regardless of the developer .env (same reasoning as TRANSCRIPT_API_KEY): the suite must never
# push to a real device, and tests that need keys opt in with override_settings.
if "test" in sys.argv:
    VAPID_PUBLIC_KEY = VAPID_PRIVATE_KEY = ""
# Who delivers notifications once they are saved (notifications/dispatch.py).
#   "thread"   — (default) this process starts delivery immediately, so pushes go out with no separate worker.
#   "external" — only `manage.py process_notifications` (cron / --loop) delivers. The two can run together.
NOTIFICATION_WORKER_MODE = env_str("NOTIFICATION_WORKER_MODE", "thread")
if NOTIFICATION_WORKER_MODE not in ("thread", "external"):
    raise ImproperlyConfigured("NOTIFICATION_WORKER_MODE must be 'thread' or 'external'.")
if "test" in sys.argv:
    NOTIFICATION_WORKER_MODE = "external"  # tests drive delivery by hand; a thread would race the test transaction
# A notification older than this is not pushed any more (it stays in the in-app inbox, marked failed: expired).
NOTIFICATION_MAX_AGE_HOURS = env_int("NOTIFICATION_MAX_AGE_HOURS", 48)
# The only hosts a push subscription may point at (the server POSTs to it): Chrome/Android/Brave/Samsung (FCM),
# Firefox, Edge (WNS) and Safari. Anything else is refused at subscribe time (SSRF guard).
PUSH_ENDPOINT_HOST_SUFFIXES = tuple(s.strip().lower() for s in env_list(
    "PUSH_ENDPOINT_HOST_SUFFIXES",
    "fcm.googleapis.com,push.services.mozilla.com,notify.windows.com,push.apple.com") if s.strip())
