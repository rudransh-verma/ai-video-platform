"""Django settings. Everything secret or deploy-specific comes from environment variables
(see .env.example)."""
import os
from pathlib import Path

import dj_database_url
from celery.schedules import crontab

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name, default=None):
    return os.environ.get(name, default)


def env_bool(name, default=False):
    return str(os.environ.get(name, str(default))).lower() in ("1", "true", "yes", "on")


def env_float(name, default):
    return float(os.environ.get(name, default))


def env_int(name, default):
    return int(os.environ.get(name, default))


SECRET_KEY = env("DJANGO_SECRET_KEY", "dev-insecure-change-me")
DEBUG = env_bool("DJANGO_DEBUG", False)
ALLOWED_HOSTS = [h.strip() for h in env("DJANGO_ALLOWED_HOSTS", "*").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in env("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]
# The public https base URL of this app, used to register the Telegram webhook.
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "").rstrip("/")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "studio",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
LOGIN_URL = "/admin/login/"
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
            ]
        },
    }
]
WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": dj_database_url.config(
        default=env("DATABASE_URL", f"sqlite:///{BASE_DIR / 'db.sqlite3'}"), conn_max_age=600
    )
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en-us"
TIME_ZONE = env("TIME_ZONE", "Asia/Kolkata")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
MEDIA_ROOT = Path(env("MEDIA_ROOT", BASE_DIR / "media"))
WORK_DIR = Path(env("WORK_DIR", "/tmp/reelforge"))

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
}

# ---------------------------------------------------------------- Celery
CELERY_BROKER_URL = env("REDIS_URL", "redis://localhost:6379/0")
CELERY_RESULT_BACKEND = None  # pipeline state lives in Postgres, not in Celery results
CELERY_TASK_ALWAYS_EAGER = env_bool("CELERY_TASK_ALWAYS_EAGER", False)
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TIMEZONE = TIME_ZONE

# When videos get made is set on the Settings page (days + time); this tick checks it.
CELERY_BEAT_SCHEDULE = {
    "schedule-tick": {"task": "studio.tasks.schedule_tick", "schedule": crontab(minute="*/5")},
    "auto-approve-stale": {"task": "studio.tasks.auto_approve_stale", "schedule": crontab(minute="*/15")},
    "resume-stuck-work": {"task": "studio.tasks.watchdog", "schedule": crontab(minute="*/10")},
}

# ---------------------------------------------------------------- Claude
# Cost-tuned defaults: Sonnet writes and reviews, Haiku checks frames. Switch CLAUDE_MODEL to
# claude-opus-5-5 if you want the strongest writer (roughly 2x the script cost).
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY")
CLAUDE_MODEL = env("CLAUDE_MODEL", "claude-sonnet-5-5")
CLAUDE_QA_MODEL = env("CLAUDE_QA_MODEL", "claude-haiku-5-5")
CLAUDE_WRITER_EFFORT = env("CLAUDE_WRITER_EFFORT", "medium")
CLAUDE_REVIEW_EFFORT = env("CLAUDE_REVIEW_EFFORT", "low")
CLAUDE_QA_EFFORT = env("CLAUDE_QA_EFFORT", "low")
CLAUDE_MAX_REWRITES = env_int("CLAUDE_MAX_REWRITES", 1)  # extra drafts if the review is weak
CLAUDE_FALLBACKS = env_bool("CLAUDE_FALLBACKS", True)  # server-side refusal fallback (Sonnet/Opus only)
FRAME_QA_ENABLED = env_bool("FRAME_QA_ENABLED", True)
# USD per million tokens: (input, output). Cache writes bill 1.25x input, cache reads 0.1x input.
CLAUDE_PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}

# ---------------------------------------------------------------- Video providers
VEO_API_KEY = env("GEMINI_API_KEY")
VEO_MODEL = env("VEO_MODEL", "veo-3.1-lite-generate-preview")
VEO_RESOLUTION = env("VEO_RESOLUTION", "720p")
# Character pictures and per-scene keyframes (Gemini image model, same GEMINI_API_KEY)
IMAGE_MODEL = env("IMAGE_MODEL", "gemini-2.5-flash-image")
COST_IMAGE = env_float("COST_IMAGE", 0.04)
RUNWAY_API_KEY = env("RUNWAY_API_KEY")
RUNWAY_MODEL = env("RUNWAY_MODEL", "gen4.5")
LUMA_API_KEY = env("LUMA_API_KEY")
LUMA_MODEL = env("LUMA_MODEL", "ray-2")
KLING_ACCESS_KEY = env("KLING_ACCESS_KEY")
KLING_SECRET_KEY = env("KLING_SECRET_KEY")
KLING_MODEL = env("KLING_MODEL", "kling-v2-1-master")
KLING_BASE_URL = env("KLING_BASE_URL", "https://api-singapore.klingai.com")
PEXELS_API_KEY = env("PEXELS_API_KEY")
PIXABAY_API_KEY = env("PIXABAY_API_KEY")

# Rough USD cost per generated second, used for budget caps. Tune to your plans.
PROVIDER_COST_PER_SECOND = {
    "veo": env_float("COST_VEO_PER_SEC", 0.05),
    "runway": env_float("COST_RUNWAY_PER_SEC", 0.12),
    "luma": env_float("COST_LUMA_PER_SEC", 0.08),
    "kling": env_float("COST_KLING_PER_SEC", 0.07),
    "pexels": 0.0,
    "pixabay": 0.0,
    "fake": 0.0,
}
COST_ELEVENLABS_PER_1K_CHARS = env_float("COST_ELEVENLABS_PER_1K_CHARS", 0.30)
# Budget pre-check estimate for one Claude call; actual spend is recorded from token usage.
COST_CLAUDE_PER_CALL = env_float("COST_CLAUDE_PER_CALL", 0.03)

# ---------------------------------------------------------------- Voice
ELEVENLABS_API_KEY = env("ELEVENLABS_API_KEY")
ELEVENLABS_MODEL = env("ELEVENLABS_MODEL", "eleven_multilingual_v2")

# ---------------------------------------------------------------- Storage (S3 / Cloudflare R2)
STORAGE_BACKEND = env("STORAGE_BACKEND", "s3")  # "s3" or "local"
S3_BUCKET = env("S3_BUCKET")
S3_ENDPOINT_URL = env("S3_ENDPOINT_URL")  # R2: https://<account>.r2.cloudflarestorage.com
S3_ACCESS_KEY_ID = env("S3_ACCESS_KEY_ID")
S3_SECRET_ACCESS_KEY = env("S3_SECRET_ACCESS_KEY")
S3_REGION = env("S3_REGION", "auto")
STORAGE_PUBLIC_BASE_URL = env("STORAGE_PUBLIC_BASE_URL", "").rstrip("/")

# ---------------------------------------------------------------- Telegram
TELEGRAM_BOT_TOKEN = env("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = env("TELEGRAM_CHAT_ID")  # only this chat may approve
TELEGRAM_WEBHOOK_SECRET = env("TELEGRAM_WEBHOOK_SECRET", "change-me")

# ---------------------------------------------------------------- Instagram
INSTAGRAM_USER_ID = env("INSTAGRAM_USER_ID")
INSTAGRAM_ACCESS_TOKEN = env("INSTAGRAM_ACCESS_TOKEN")
GRAPH_API_VERSION = env("GRAPH_API_VERSION", "v21.0")
INSTAGRAM_DRY_RUN = env_bool("INSTAGRAM_DRY_RUN", False)

# ---------------------------------------------------------------- Pipeline tuning
SCENE_MAX_ATTEMPTS = env_int("SCENE_MAX_ATTEMPTS", 4)
SCENE_POLL_SECONDS = env_int("SCENE_POLL_SECONDS", 20)
SCENE_POLL_TIMEOUT_SECONDS = env_int("SCENE_POLL_TIMEOUT_SECONDS", 1200)
FONT_PATH = env("FONT_PATH", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
# Font used for Devanagari captions (the Docker image installs Noto via fonts-noto-core).
DEVANAGARI_FONT = env("DEVANAGARI_FONT", "Noto Sans Devanagari")
MUSIC_DIR = Path(env("MUSIC_DIR", BASE_DIR / "assets" / "music"))
