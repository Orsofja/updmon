from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .action_log import log_user_action
from .models import EmailDeliveryEvent, EmailSuppression, OutgoingEmail, UserActionLog


SUPPORTED_BREVO_EVENTS = {
    "delivered",
    "soft_bounce",
    "deferred",
    "hard_bounce",
    "invalid_email",
    "blocked",
    "spam",
    "error",
    "unsubscribed",
}
IGNORED_BREVO_EVENTS = {
    "opened",
    "unique_opened",
    "click",
    "clicked",
}
SUPPRESSION_EVENTS = {"hard_bounce", "invalid_email", "spam"}


EVENT_TO_DELIVERY_STATUS = {
    "delivered": OutgoingEmail.DeliveryStatus.DELIVERED,
    "soft_bounce": OutgoingEmail.DeliveryStatus.DELAYED,
    "deferred": OutgoingEmail.DeliveryStatus.DELAYED,
    "hard_bounce": OutgoingEmail.DeliveryStatus.HARD_BOUNCED,
    "invalid_email": OutgoingEmail.DeliveryStatus.INVALID,
    "blocked": OutgoingEmail.DeliveryStatus.BLOCKED,
    "spam": OutgoingEmail.DeliveryStatus.COMPLAINED,
    "error": OutgoingEmail.DeliveryStatus.DELAYED,
    "unsubscribed": OutgoingEmail.DeliveryStatus.PENDING,
}

TERMINAL_STATUSES = {
    OutgoingEmail.DeliveryStatus.DELIVERED,
    OutgoingEmail.DeliveryStatus.HARD_BOUNCED,
    OutgoingEmail.DeliveryStatus.INVALID,
    OutgoingEmail.DeliveryStatus.COMPLAINED,
}
FAILURE_STATUSES = {
    OutgoingEmail.DeliveryStatus.HARD_BOUNCED,
    OutgoingEmail.DeliveryStatus.INVALID,
    OutgoingEmail.DeliveryStatus.BLOCKED,
    OutgoingEmail.DeliveryStatus.COMPLAINED,
}


def delivered_action_title(email: OutgoingEmail) -> str:
    template = email.template_version.template if email.template_version_id and email.template_version else None
    template_kind = template.get_kind_display() if template else "Письмо"
    return f"Доставлено: {email.masked_recipient_email} · {template_kind}"


@dataclass(frozen=True)
class NormalizedDeliveryEvent:
    provider: str
    event_type: str
    correlation_token: str = ""
    occurred_at: object = None
    provider_event_id: str = ""
    provider_message_id: str = ""
    reason: str = ""


def token_hash(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def sanitize_provider_text(value: object) -> str:
    text = str(value or "")
    for secret in [getattr(settings, "SMTP_PASSWORD", ""), getattr(settings, "SMTP_USERNAME", "")]:
        if secret:
            text = text.replace(secret, "[hidden]")
    text = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[email]", text)
    text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "[ip]", text)
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text[:1000]


def event_fingerprint(*, provider: str, event_type: str, correlation_token: str = "", provider_event_id: str = "", provider_message_id: str = "", occurred_at=None) -> str:
    stable = "|".join(
        [
            (provider or "").strip().lower(),
            (event_type or "").strip().lower(),
            (provider_event_id or "").strip(),
            token_hash(correlation_token or "") if correlation_token else "",
            (provider_message_id or "").strip(),
            occurred_at.isoformat() if occurred_at else "",
        ]
    )
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def normalize_brevo_event(payload: dict) -> NormalizedDeliveryEvent | None:
    event_type = str(payload.get("event") or "").strip().lower()
    if event_type in IGNORED_BREVO_EVENTS:
        return None
    if event_type not in SUPPORTED_BREVO_EVENTS:
        return None
    token = str(payload.get("correlation_token") or "").strip()
    custom = payload.get("X-Mailin-custom") or payload.get("x-mailin-custom") or ""
    if not token and custom:
        if isinstance(custom, dict):
            token = str(custom.get("correlation_token") or "").strip()
        else:
            try:
                parsed = json.loads(str(custom))
            except json.JSONDecodeError:
                parsed = {}
            if isinstance(parsed, dict):
                token = str(parsed.get("correlation_token") or "").strip()
    occurred_at = payload.get("date") or payload.get("ts") or payload.get("event_time")
    if isinstance(occurred_at, str):
        occurred_at = parse_datetime(occurred_at) or timezone.now()
    if occurred_at is None:
        occurred_at = timezone.now()
    return NormalizedDeliveryEvent(
        provider="brevo",
        event_type=event_type,
        correlation_token=token,
        occurred_at=occurred_at,
        provider_event_id=sanitize_provider_text(payload.get("event_id") or payload.get("id") or ""),
        provider_message_id=sanitize_provider_text(payload.get("message-id") or payload.get("message_id") or ""),
        reason=sanitize_provider_text(payload.get("reason") or payload.get("error") or payload.get("message") or ""),
    )


def should_apply_delivery_status(email: OutgoingEmail, new_status: str, occurred_at) -> bool:
    if not email.delivery_updated_at:
        return True
    if email.delivery_status == OutgoingEmail.DeliveryStatus.DELIVERED and new_status == OutgoingEmail.DeliveryStatus.DELAYED:
        return False
    if email.delivery_status in TERMINAL_STATUSES and new_status == OutgoingEmail.DeliveryStatus.DELAYED:
        return False
    if occurred_at and email.delivery_updated_at and occurred_at < email.delivery_updated_at and email.delivery_status in TERMINAL_STATUSES:
        return False
    return True


def process_delivery_event(event: NormalizedDeliveryEvent) -> tuple[EmailDeliveryEvent | None, bool]:
    event_type = event.event_type.strip().lower()
    if event_type not in SUPPORTED_BREVO_EVENTS:
        return None, False
    delivery_status = EVENT_TO_DELIVERY_STATUS[event_type]
    fingerprint = event_fingerprint(
        provider=event.provider,
        event_type=event_type,
        correlation_token=event.correlation_token,
        provider_event_id=event.provider_event_id,
        provider_message_id=event.provider_message_id,
        occurred_at=event.occurred_at,
    )
    existing = EmailDeliveryEvent.objects.filter(event_fingerprint=fingerprint).first()
    if existing:
        return existing, False

    with transaction.atomic():
        email = None
        if event.correlation_token:
            email = OutgoingEmail.objects.select_for_update().filter(correlation_token=event.correlation_token).first()
        match_status = EmailDeliveryEvent.MatchStatus.MATCHED if email else EmailDeliveryEvent.MatchStatus.UNMATCHED
        requires_review = False
        if email and event_type == "unsubscribed":
            requires_review = True
        if email and email.delivery_status == OutgoingEmail.DeliveryStatus.DELIVERED and delivery_status in FAILURE_STATUSES:
            requires_review = True

        try:
            delivery_event = EmailDeliveryEvent.objects.create(
                email=email,
                event_type=event_type,
                delivery_status=delivery_status,
                provider_event_id=event.provider_event_id,
                event_fingerprint=fingerprint,
                provider_message_id=event.provider_message_id,
                correlation_token_hash=token_hash(event.correlation_token) if event.correlation_token else "",
                match_status=match_status,
                reason=event.reason,
                requires_review=requires_review,
                occurred_at=event.occurred_at or timezone.now(),
                metadata={"provider": event.provider},
            )
        except IntegrityError:
            return EmailDeliveryEvent.objects.get(event_fingerprint=fingerprint), False

        if email:
            if event_type == "unsubscribed":
                email.delivery_requires_review = True
                email.delivery_updated_at = event.occurred_at or timezone.now()
                email.delivery_last_reason = event.reason
            elif requires_review:
                email.delivery_requires_review = True
            elif should_apply_delivery_status(email, delivery_status, event.occurred_at):
                email.delivery_status = delivery_status
                email.delivery_updated_at = event.occurred_at or timezone.now()
                email.delivery_last_reason = event.reason
                email.delivery_requires_review = False
            email.save(update_fields=["delivery_status", "delivery_updated_at", "delivery_last_reason", "delivery_requires_review", "updated_at"])

            if event_type in SUPPRESSION_EVENTS:
                EmailSuppression.objects.get_or_create(
                    recipient_email=email.recipient_email,
                    is_active=True,
                    defaults={
                        "reason": event_type,
                        "source_event": delivery_event,
                        "details": event.reason,
                    },
                )
            action_title = "Получено событие доставки письма"
            if event_type == "delivered" and delivery_status == OutgoingEmail.DeliveryStatus.DELIVERED:
                action_title = delivered_action_title(email)
            log_user_action(
                action_type=UserActionLog.ActionType.EMAIL_DELIVERY_EVENT,
                title=action_title,
                distribution=email.distribution,
                description=event.reason,
                metadata={
                    "email_id": email.pk,
                    "event_type": event_type,
                    "delivery_status": delivery_status,
                    "requires_review": requires_review,
                    "recipient": email.masked_recipient_email,
                    "template_kind": email.template_version.template.kind if email.template_version_id and email.template_version else "",
                },
            )
        return delivery_event, True


def process_brevo_delivery_event(payload: dict) -> tuple[EmailDeliveryEvent | None, bool]:
    normalized = normalize_brevo_event(payload)
    if normalized is None:
        return None, False
    return process_delivery_event(normalized)


def is_email_suppressed(address: str) -> bool:
    return EmailSuppression.objects.filter(recipient_email=(address or "").strip().lower(), is_active=True).exists()


def lift_email_suppression(suppression: EmailSuppression, *, actor, reason: str) -> EmailSuppression:
    if not (actor and (actor.is_superuser or actor.has_perm("updates.lift_email_suppression"))):
        raise PermissionDenied("Нет права на снятие блокировки адреса.")
    reason = sanitize_provider_text(reason)
    if not reason:
        raise ValidationError("Укажите причину снятия блокировки адреса.")
    suppression.is_active = False
    suppression.lifted_by = actor
    suppression.lifted_at = timezone.now()
    suppression.lift_reason = reason
    suppression.save(update_fields=["is_active", "lifted_by", "lifted_at", "lift_reason", "updated_at"])
    log_user_action(
        actor=actor,
        action_type=UserActionLog.ActionType.EMAIL_SUPPRESSION_CHANGED,
        title="Снята блокировка адреса",
        description=reason,
        metadata={"suppression_id": suppression.pk},
    )
    return suppression
