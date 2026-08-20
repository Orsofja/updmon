from pathlib import Path
import os
import re

BASE_DIR = Path(__file__).resolve().parent.parent


def parse_email_allowlist(value):
    return [item.strip().lower() for item in re.split(r"[;,]", value or "") if item.strip()]


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-secret-key")
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = [host.strip() for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if host.strip()]
DATA_UPLOAD_MAX_NUMBER_FILES = int(os.environ.get("DATA_UPLOAD_MAX_NUMBER_FILES", "300"))
EMAIL_FROM_NAME = os.environ.get("EMAIL_FROM_NAME", "Baltikons")
EMAIL_FROM_ADDRESS = os.environ.get("EMAIL_FROM_ADDRESS", "baltikon@baltikon.lv")
EMAIL_REPLY_TO = os.environ.get("EMAIL_REPLY_TO", "baltikon@baltikon.lv")
EMAIL_SENDING_ENABLED = os.environ.get("EMAIL_SENDING_ENABLED", "false").lower() == "true"
EMAIL_BACKEND_MODE = os.environ.get("EMAIL_BACKEND_MODE", "file").strip().lower()
EMAIL_SMTP_RECIPIENT_ALLOWLIST = parse_email_allowlist(os.environ.get("EMAIL_SMTP_RECIPIENT_ALLOWLIST", ""))
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or "587")
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "true").lower() == "true"
SMTP_USE_SSL = os.environ.get("SMTP_USE_SSL", "false").lower() == "true"
SMTP_TIMEOUT = int(os.environ.get("SMTP_TIMEOUT", "20") or "20")
MAIL_EMERGENCY_STOP = os.environ.get("MAIL_EMERGENCY_STOP", "false").lower() == "true"
MAIL_FILE_OUTBOX_DIR = os.environ.get("MAIL_FILE_OUTBOX_DIR", "")
MAIL_MAX_ATTEMPTS = int(os.environ.get("MAIL_MAX_ATTEMPTS", "3"))
MAIL_RETRY_DELAY_SECONDS = int(os.environ.get("MAIL_RETRY_DELAY_SECONDS", "300"))
MAIL_WORKER_POLL_SECONDS = int(os.environ.get("MAIL_WORKER_POLL_SECONDS", "10"))
MAIL_STALE_SENDING_SECONDS = int(os.environ.get("MAIL_STALE_SENDING_SECONDS", "1800"))
MAIL_MAX_PER_CONFIRMATION_BATCH = int(os.environ.get("MAIL_MAX_PER_CONFIRMATION_BATCH", "20"))
MAIL_MAX_PER_HOUR = int(os.environ.get("MAIL_MAX_PER_HOUR", "40"))
MAIL_MAX_PER_DAY = int(os.environ.get("MAIL_MAX_PER_DAY", "250"))
UPDATE_PACKAGE_STORAGE_DIR = os.environ.get("UPDATE_PACKAGE_STORAGE_DIR", str(BASE_DIR / "var" / "update_packages"))
UPDATE_PACKAGE_SOURCE_MAX_SIZE_MB = int(os.environ.get("UPDATE_PACKAGE_SOURCE_MAX_SIZE_MB", "25"))
UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB = int(os.environ.get("UPDATE_PACKAGE_ZIP_ATTACHMENT_MAX_SIZE_MB", "6"))
EMAIL_MIME_MAX_SIZE_MB = int(os.environ.get("EMAIL_MIME_MAX_SIZE_MB", "10"))
BREVO_WEBHOOK_ENABLED = os.environ.get("BREVO_WEBHOOK_ENABLED", "false").lower() == "true"
BREVO_WEBHOOK_USERNAME = os.environ.get("BREVO_WEBHOOK_USERNAME", "")
BREVO_WEBHOOK_PASSWORD = os.environ.get("BREVO_WEBHOOK_PASSWORD", "")
BREVO_WEBHOOK_MAX_BODY_BYTES = int(os.environ.get("BREVO_WEBHOOK_MAX_BODY_BYTES", "65536") or "65536")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_htmx",
    "updates",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "updates_control"),
        "USER": os.environ.get("POSTGRES_USER", "updates_control"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "updates_control"),
        "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": int(os.environ.get("DB_CONN_MAX_AGE", "60")),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "ru"
TIME_ZONE = "Europe/Riga"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "http://localhost:8000").split(",")
    if origin.strip()
]

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SECURE_SSL_REDIRECT", "0") == "1"
SESSION_COOKIE_SECURE = os.environ.get("DJANGO_SESSION_COOKIE_SECURE", "0") == "1"
CSRF_COOKIE_SECURE = os.environ.get("DJANGO_CSRF_COOKIE_SECURE", "0") == "1"
SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_SECURE_HSTS_SECONDS", "0"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = os.environ.get("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", "0") == "1"
SECURE_HSTS_PRELOAD = os.environ.get("DJANGO_SECURE_HSTS_PRELOAD", "0") == "1"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO"),
    },
    "loggers": {
        "django.security": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}
