from __future__ import annotations

from django.core.exceptions import ValidationError


ALLOWED_EMAIL_STATUS_TRANSITIONS = {
    "draft": {"previewed", "cancelled", "suppressed"},
    "previewed": {"draft", "confirmed", "held", "cancelled", "suppressed"},
    "confirmed": {"draft", "queued", "held", "cancelled", "suppressed"},
    "queued": {"sending", "held", "cancelled", "suppressed"},
    "sending": {"submitted", "temporary_failed", "permanent_failed", "submission_unknown"},
    "submitted": {"delivered", "temporary_failed", "permanent_failed"},
    "submission_unknown": {"queued", "held"},
    "temporary_failed": {"queued", "held", "permanent_failed", "cancelled"},
    "permanent_failed": set(),
    "delivered": set(),
    "held": {"previewed", "confirmed", "cancelled"},
    "cancelled": set(),
    "suppressed": set(),
}


def validate_email_status_transition(old_status: str, new_status: str) -> None:
    if old_status == new_status:
        return
    allowed = ALLOWED_EMAIL_STATUS_TRANSITIONS.get(old_status, set())
    if new_status not in allowed:
        raise ValidationError(f"Недопустимый переход статуса письма: {old_status} -> {new_status}.")
