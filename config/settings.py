import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Secure by default: DEBUG must be switched on explicitly, and outside DEBUG a real secret is required.
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or ("dev-only-insecure-key" if DEBUG else "")
if not SECRET_KEY:
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY (or DJANGO_DEBUG=1 for local development).")
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

# The service is stateless: no users, sessions, cookies or admin, so none of those apps are installed.
INSTALLED_APPS = ["fuel"]
# CSRF protects cookie-authenticated sessions. This service sets no cookies and has no auth,
# so there is nothing for a cross-site request to ride on.
SILENCED_SYSTEM_CHECKS = ["security.W003"]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.gzip.GZipMiddleware",  # route geometry compresses ~4x
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": ["django.template.context_processors.csp"]},
}]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True

# Security headers. OSM tile servers require a Referer, so send the origin (never the full URL).
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
# Strict CSP for the map page: only our nonce'd inline code, Leaflet from unpkg (also pinned by
# SRI in the template) and OSM tiles. JSON responses are unaffected.
SECURE_CSP = {
    "default-src": [CSP.NONE],
    "script-src": [CSP.NONCE, "https://unpkg.com"],
    "style-src": [CSP.NONCE, "https://unpkg.com"],
    "img-src": [CSP.SELF, "data:", "https://tile.openstreetmap.org", "https://unpkg.com"],
    "form-action": [CSP.SELF],
    "base-uri": [CSP.NONE],
    "frame-ancestors": [CSP.NONE],
}
if os.environ.get("DJANGO_HTTPS") == "1":  # set when served behind TLS
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 365
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Per-process cache. Swap for Redis (django.core.cache.backends.redis.RedisCache) when running
# several workers so they share routes and plans.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "TIMEOUT": 60 * 60 * 24,
        "OPTIONS": {"MAX_ENTRIES": 200},  # a coast-to-coast route is ~0.4 MB, so this caps memory near 100 MB
    }
}

FUEL_PRICES_CSV = BASE_DIR / "data" / "fuel-prices-for-be-assessment.csv"
PLACES_CSV = BASE_DIR / "data" / "us_places.csv"

# Routing. The key is read from the environment only and sent in the Authorization header,
# never in a URL, so it cannot end up in logs or error messages.
ORS_API_KEY = os.environ.get("ORS_API_KEY", "")
# api.openrouteservice.org was retired on 2026-11-24 in favour of api.heigit.org.
ORS_BASE_URL = os.environ.get("ORS_BASE_URL", "https://api.heigit.org/openrouteservice")

# Each uncached request spends one call of the routing quota, so cap requests per client IP.
RATE_LIMIT_PER_MINUTE = int(os.environ.get("RATE_LIMIT_PER_MINUTE", "30"))
# Behind a proxy REMOTE_ADDR is the proxy itself. Name the header the proxy sets with the real
# client IP (Railway: HTTP_X_REAL_IP). Only set this when a trusted proxy overwrites that header.
CLIENT_IP_HEADER = os.environ.get("DJANGO_CLIENT_IP_HEADER", "REMOTE_ADDR")

FUEL = {
    "MAX_RANGE_MI": 500,
    "MPG": 10,
    "SEARCH_RADIUS_MI": 10,  # stations are geocoded to their town centre, so allow some slack
    "START_WINDOW_MI": 30,
    # Optional cost (USD) per fuel stop, standing in for the driver's time. Default 0 = strictly
    # cheapest fuel bill. The reported total is always just the fuel bill.
    "STOP_PENALTY_USD": 0.0,
}
