import re

from django.conf import settings
from django.http import HttpResponse
from django.middleware.csrf import CsrfViewMiddleware

_LOCALHOST_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")


def is_allowed_web_origin(origin: str) -> bool:
    """Izinkan origin lokal Flutter Web/Next.js serta origin yang terdaftar di settings."""
    if not origin:
        return False
    if _LOCALHOST_ORIGIN_RE.match(origin):
        return True
    allowed = set(getattr(settings, "CORS_ALLOWED_ORIGINS", [])) | set(
        getattr(settings, "CSRF_TRUSTED_ORIGINS", [])
    )
    return origin in allowed


class CorsMiddleware:
    """Middleware CORS ringan tanpa dependensi tambahan untuk Flutter Web & Next.js."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        origin = request.headers.get("Origin", "")
        allowed = is_allowed_web_origin(origin)

        if request.method == "OPTIONS" and allowed:
            response = HttpResponse(status=204)
        else:
            response = self.get_response(request)

        if allowed:
            response["Access-Control-Allow-Origin"] = origin
            response["Access-Control-Allow-Credentials"] = "true"
            response["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
            response["Access-Control-Allow-Headers"] = (
                "Content-Type, X-CSRFToken, Accept, Authorization"
            )
            vary = response.get("Vary", "")
            if "Origin" not in vary:
                response["Vary"] = f"{vary}, Origin".strip(", ")
        return response


class LocalhostAwareCsrfMiddleware(CsrfViewMiddleware):
    """Tetap wajibkan token CSRF, sambil menerima port dinamis localhost/127.0.0.1 dari Flutter Web."""

    def _origin_verified(self, request):
        origin = request.META.get("HTTP_ORIGIN", "")
        if _LOCALHOST_ORIGIN_RE.match(origin):
            return True
        return super()._origin_verified(request)
