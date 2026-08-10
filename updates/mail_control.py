from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import MailSendingControl


@dataclass(frozen=True)
class MailSendingState:
    sending_enabled: bool
    emergency_stop: bool
    backend_mode: str
    source: str
    recipient_policy: str = MailSendingControl.RecipientPolicy.TEST_ONLY
    enabled_until: object | None = None
    reason: str = ""
    is_expired: bool = False
    control: MailSendingControl | None = None


def get_mail_sending_state(*, now=None) -> MailSendingState:
    now = now or timezone.now()
    backend_mode = getattr(settings, "EMAIL_BACKEND_MODE", "")
    control = MailSendingControl.objects.filter(pk=1).select_related("updated_by").first()
    if control is None:
        return MailSendingState(
            sending_enabled=bool(getattr(settings, "EMAIL_SENDING_ENABLED", False)),
            emergency_stop=bool(getattr(settings, "MAIL_EMERGENCY_STOP", False)),
            backend_mode=backend_mode,
            source="settings",
            recipient_policy=MailSendingControl.RecipientPolicy.TEST_ONLY,
        )

    is_expired = bool(control.sending_enabled and control.enabled_until and control.enabled_until <= now)
    return MailSendingState(
        sending_enabled=bool(control.sending_enabled and not is_expired),
        emergency_stop=bool(control.emergency_stop or is_expired),
        backend_mode=backend_mode,
        source="database",
        recipient_policy=control.recipient_policy,
        enabled_until=control.enabled_until,
        reason=control.reason,
        is_expired=is_expired,
        control=control,
    )


def set_mail_sending_mode(
    *,
    actor,
    sending_enabled: bool,
    emergency_stop: bool,
    minutes: int | None = None,
    reason: str = "",
    recipient_policy: str = MailSendingControl.RecipientPolicy.TEST_ONLY,
) -> MailSendingControl:
    enabled_until = None
    if sending_enabled and not emergency_stop:
        minutes = minutes or 10
        enabled_until = timezone.now() + timedelta(minutes=minutes)
    if recipient_policy not in MailSendingControl.RecipientPolicy.values:
        recipient_policy = MailSendingControl.RecipientPolicy.TEST_ONLY
    control, _created = MailSendingControl.objects.update_or_create(
        pk=1,
        defaults={
            "sending_enabled": sending_enabled,
            "emergency_stop": emergency_stop,
            "recipient_policy": recipient_policy,
            "enabled_until": enabled_until,
            "reason": (reason or "").strip()[:255],
            "updated_by": actor if getattr(actor, "is_authenticated", False) else None,
        },
    )
    return control
