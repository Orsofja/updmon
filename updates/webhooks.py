from __future__ import annotations

import base64
import binascii
import hmac
import json

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from .email_delivery import IGNORED_BREVO_EVENTS, SUPPORTED_BREVO_EVENTS, process_brevo_delivery_event


SAFE_UNAUTHORIZED_RESPONSE = "Unauthorized"
MAX_X_MAILIN_CUSTOM_BYTES = 512
FORWARDED_BREVO_FIELDS = {
    "event",
    "X-Mailin-custom",
    "x-mailin-custom",
    "message-id",
    "message_id",
    "event_id",
    "id",
    "date",
    "ts",
    "event_time",
    "reason",
    "error",
    "message",
}


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest((left or "").encode("utf-8"), (right or "").encode("utf-8"))


def parse_basic_auth(value: str) -> tuple[str, str] | None:
    parts = (value or "").split(" ")
    if len(parts) != 2 or parts[0] != "Basic" or not parts[1]:
        return None
    try:
        decoded = base64.b64decode(parts[1], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None
    if ":" not in decoded:
        return None
    username, password = decoded.split(":", 1)
    return username, password


def is_brevo_webhook_authorized(request) -> bool:
    parsed = parse_basic_auth(request.META.get("HTTP_AUTHORIZATION", ""))
    if parsed is None:
        return False
    username, password = parsed
    expected_username = getattr(settings, "BREVO_WEBHOOK_USERNAME", "")
    expected_password = getattr(settings, "BREVO_WEBHOOK_PASSWORD", "")
    if not expected_username or not expected_password or ":" in expected_username:
        return False
    username_ok = constant_time_equals(username, expected_username)
    password_ok = constant_time_equals(password, expected_password)
    return username_ok and password_ok


def unauthorized_response() -> HttpResponse:
    response = HttpResponse(SAFE_UNAUTHORIZED_RESPONSE, status=401)
    response["WWW-Authenticate"] = 'Basic realm="Brevo transactional webhook"'
    return response


def validate_x_mailin_custom(payload: dict) -> bool:
    custom = payload.get("X-Mailin-custom", payload.get("x-mailin-custom", ""))
    if custom in ("", None):
        return True
    if not isinstance(custom, str):
        return False
    if len(custom.encode("utf-8")) > MAX_X_MAILIN_CUSTOM_BYTES:
        return False
    try:
        parsed = json.loads(custom)
    except json.JSONDecodeError:
        return False
    if not isinstance(parsed, dict):
        return False
    token = parsed.get("correlation_token")
    if not isinstance(token, str):
        return False
    if not token or len(token) > 128:
        return False
    return True


def filtered_brevo_payload(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key in FORWARDED_BREVO_FIELDS}


@csrf_exempt
def brevo_transactional_webhook(request):
    if not getattr(settings, "BREVO_WEBHOOK_ENABLED", False):
        return HttpResponse(status=404)

    if request.method != "POST":
        return HttpResponse(status=405)

    if not is_brevo_webhook_authorized(request):
        return unauthorized_response()

    max_body = int(getattr(settings, "BREVO_WEBHOOK_MAX_BODY_BYTES", 65536) or 65536)
    content_length = request.META.get("CONTENT_LENGTH")
    try:
        if content_length and int(content_length or 0) > max_body:
            return HttpResponse(status=413)
    except ValueError:
        return JsonResponse({"status": "bad_request"}, status=400)

    if not request.body:
        return JsonResponse({"status": "bad_request"}, status=400)

    content_type = (request.META.get("CONTENT_TYPE") or "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return HttpResponse(status=415)
    if len(request.body) > max_body:
        return HttpResponse(status=413)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"status": "bad_request"}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"status": "bad_request"}, status=400)

    event_type = str(payload.get("event") or "").strip().lower()
    if not event_type:
        return JsonResponse({"status": "bad_request"}, status=400)
    if event_type in IGNORED_BREVO_EVENTS or event_type not in SUPPORTED_BREVO_EVENTS:
        return JsonResponse({"status": "accepted"})
    if not validate_x_mailin_custom(payload):
        return JsonResponse({"status": "bad_request"}, status=400)

    try:
        process_brevo_delivery_event(filtered_brevo_payload(payload))
    except Exception:
        return JsonResponse({"status": "temporary_error"}, status=500)
    return JsonResponse({"status": "accepted"})
