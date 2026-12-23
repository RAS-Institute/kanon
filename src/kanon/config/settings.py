"""Django settings for Kanon.

Every value that differs between deployments comes from the environment through
`kanon.config.env`; nothing here reads `os.environ` directly. `.env.example` lists the variables.
"""

from datetime import timedelta
from pathlib import Path

from kanon.config.env import (
    env_bool,
    env_database,
    env_fernet_key,
    env_int,
    env_list,
    env_optional_str,
    env_secret_key,
    env_str,
)
from kanon.config.errors import DebugInProductionError

ENVIRONMENTS = ("development", "test", "production")
KANON_ENV = env_str("KANON_ENV", choices=ENVIRONMENTS)
IS_PRODUCTION = KANON_ENV == "production"

# The development key published in .env.example; production refuses it, and any weak key.
PUBLISHED_SECRET_KEYS = ("development-only-not-a-secret",)
SECRET_KEY = (
    env_secret_key("KANON_SECRET_KEY", published=PUBLISHED_SECRET_KEYS)
    if IS_PRODUCTION
    else env_str("KANON_SECRET_KEY")
)
DEBUG = env_bool("KANON_DEBUG", default=False)
ALLOWED_HOSTS = env_list("KANON_ALLOWED_HOSTS")
DATABASES = {"default": env_database("KANON_DATABASE_URL")}
MEDIA_ROOT = Path(env_str("KANON_MEDIA_ROOT")).resolve()
# Upload limits (docs/ARCHITECTURE.md section 10), checked by kanon.documents before a file is
# stored.
KANON_UPLOAD_MAX_BYTES = env_int("KANON_UPLOAD_MAX_BYTES", default=25 * 1024 * 1024)
KANON_MAX_DOCUMENTS_PER_ORGANISATION = env_int("KANON_MAX_DOCUMENTS_PER_ORGANISATION", default=200)
# The address space the process that parses one upload may use, in bytes; past it, the
# document fails with a reason. kanon.documents.parsing.limits sizes the DOCX limit to the
# default, 2 GiB.
KANON_PARSE_MEMORY_LIMIT_BYTES = env_int("KANON_PARSE_MEMORY_LIMIT_BYTES", default=2 * 1024**3)

# Read by kanon.ai.residency, whose ResidencyPolicy has these values; `eu_only` unless the
# operator says otherwise. Any other value stops the start, so a typo cannot loosen the policy.
AI_RESIDENCY_POLICIES = ("eu_only", "any")
KANON_AI_RESIDENCY = env_str("KANON_AI_RESIDENCY", default="eu_only", choices=AI_RESIDENCY_POLICIES)
# Encrypts provider API keys at rest. Optional outside production, where no provider
# needs a key yet; None means not configured. Production refuses to start with an invalid key
# rather than fail at the first provider saved with one.
KANON_FERNET_KEY = (
    env_fernet_key("KANON_FERNET_KEY") if IS_PRODUCTION else env_optional_str("KANON_FERNET_KEY")
)

if IS_PRODUCTION and DEBUG:
    # docs/ARCHITECTURE.md section 10: the app refuses to start rather than run production with
    # DEBUG on.
    raise DebugInProductionError

INSTALLED_APPS = [
    "django.contrib.admin",
    # Before `django.contrib.auth`: the first app listed that has a management command of a
    # name provides it, and Kanon's `changepassword` replaces Django's.
    "kanon.accounts",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "axes",
    "procrastinate.contrib.django",
    # Installed as an app so that the API documentation page uses django-ninja's bundled static
    # files; without it, django-ninja loads them from a CDN (docs/ARCHITECTURE.md constraint 10).
    "ninja",
    "kanon.web",
    "kanon.audit",
    "kanon.catalogue",
    "kanon.ai",
    "kanon.documents",
    "kanon.matching",
    "kanon.reports",
    "kanon.evaluation",
]

MIDDLEWARE = [
    # First, so that every answer carries the headers, those of the other middleware included.
    "kanon.web.middleware.SecurityHeadersMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Before anything that reads the request body (the CSRF check, a view).
    "kanon.web.middleware.RequestBodyLimitMiddleware",
    "kanon.audit.middleware.AuditOriginMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "kanon.accounts.middleware.CurrentOrganisationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Last, as django-axes asks: it replaces the answer to a login that is locked out.
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "kanon.config.urls"
WSGI_APPLICATION = "kanon.config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "autoescape": True,
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "kanon.web.context_processors.navigation",
                "kanon.catalogue.context_processors.catalogue_navigation",
            ],
        },
    },
]

AUTH_USER_MODEL = "accounts.User"
# The throttle first: it refuses a locked login before the other looks at the password.
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "accounts:organisations"
LOGOUT_REDIRECT_URL = "accounts:login"

# The first hasher hashes every new password and rehashes an older hash at its next login; the
# second only verifies such older hashes (Django's default before this list was set).
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en"
USE_I18N = True
TIME_ZONE = "UTC"
USE_TZ = True

STATIC_URL = "static/"
# Where the image collects the static files at build time, for whitenoise to serve in production.
STATIC_ROOT = (
    env_str("KANON_STATIC_ROOT") if IS_PRODUCTION else env_optional_str("KANON_STATIC_ROOT")
)

# A working day after the login, whatever is done in between, then log in again
# (kanon.accounts.services.fix_session_end).
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

# Kanon runs behind the operator's reverse proxy in production, and only there, so only there
# may the headers a proxy sets be believed (kanon.accounts.login_throttle.client_address).
KANON_BEHIND_PROXY = IS_PRODUCTION

# The login throttle (kanon.accounts.login_throttle; docs/THREAT_MODEL.md has the reasons).
# Ten failures for one account, or from one address, refuse more until fifteen minutes after the
# last. A refused login does not extend it, so a stranger cannot hold a lockout with one request
# now and then. A successful login does not clear failures: axes would clear all those of its
# address, and anyone with an account could then go on guessing at another's.
AXES_FAILURE_LIMIT = 10
AXES_COOLOFF_TIME = timedelta(minutes=15)
AXES_RESET_COOL_OFF_ON_FAILURE_DURING_LOCKOUT = False
AXES_RESET_ON_SUCCESS = False
AXES_USERNAME_FORM_FIELD = "username"
AXES_USERNAME_CALLABLE = "kanon.accounts.login_throttle.account_name"
AXES_CLIENT_IP_CALLABLE = "kanon.accounts.login_throttle.client_address"
AXES_LOCKOUT_PARAMETERS = "kanon.accounts.login_throttle.lockout_parameters"
AXES_LOCKOUT_CALLABLE = "kanon.accounts.views.locked_out"
# Personal data: no record of successful logins, and names and addresses masked in the log.
AXES_DISABLE_ACCESS_LOG = True
AXES_VERBOSE = False
# Its admin deletes attempts without an audit event; Kanon has its own page (accounts:lockouts).
AXES_ENABLE_ADMIN = False

if IS_PRODUCTION:
    # Where whitenoise asks to be: straight after SecurityMiddleware. Only production has collected
    # files to serve; `runserver` serves the apps' own.
    MIDDLEWARE.insert(
        MIDDLEWARE.index("django.middleware.security.SecurityMiddleware") + 1,
        "whitenoise.middleware.WhiteNoiseMiddleware",
    )
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31_536_000
    # The operator's reverse proxy terminates TLS and sets this header.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"banned_keys": {"()": "kanon.config.log.BannedKeysFilter"}},
    "formatters": {"json": {"()": "kanon.config.log.JsonFormatter"}},
    "handlers": {
        "stdout": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "filters": ["banned_keys"],
            "formatter": "json",
        },
    },
    "root": {"handlers": ["stdout"], "level": "INFO"},
    # Django installs its own plain-text handlers on these two loggers; replace them so that
    # every line on stdout is JSON and passes the filter.
    "loggers": {
        "django": {"handlers": ["stdout"], "level": "INFO", "propagate": False},
        "django.server": {"handlers": ["stdout"], "level": "INFO", "propagate": False},
        # WeasyPrint, which lays out the PDF reports, names in a warning each character no font has,
        # so its log can spell out a quoted passage (docs/ARCHITECTURE.md section 8). The report
        # marks those characters before the layout, but by the fonts' own tables, with which the
        # installed layout library may disagree, as it does on U+2028. It logs nothing as critical,
        # so this silences it and its child loggers. A font it cannot load still stops the
        # rendering, as an exception (kanon.reports.exporters.pdf).
        "weasyprint": {"level": "CRITICAL"},
        # pypdf, which reads uploaded PDFs, warns of a syntax error by quoting the bytes around it,
        # so its log can hold a document's text (docs/ARCHITECTURE.md section 8). It logs nothing as
        # critical, so this silences it and its child loggers. A file it cannot read still fails, as
        # an exception. The other parsing libraries log below INFO only, or not at all.
        "pypdf": {"level": "CRITICAL"},
    },
}
