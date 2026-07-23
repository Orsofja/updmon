from __future__ import annotations

import hashlib
import os
import socket
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .action_log import log_user_action
from .email_preparation import ensure_user_can_access_distribution, snapshot_fingerprint
from .models import EmailSendAttempt, OutgoingEmail, UserActionLog
from .update_packages import is_within_mb_limit, sha256_file


SAFE_BACKENDS = {"file", "locmem"}
LOCMEM_OUTBOX: list[bytes] = []
ACTIVE_ATTEMPT_RESULTS = {EmailSendAttempt.AttemptResult.STARTED}
RETRYABLE_STATUSES = {OutgoingEmail.Status.TEMPORARY_FAILED}
QUEUEABLE_STATUSES = {OutgoingEmail.Status.CONFIRMED}


class MailQueueError(ValidationError):
    pass


class TemporaryMailQueueError(Exception):
    pass


class PermanentMailQueueError(Exception):
    pass


def backend_mode() -> str:
    return (getattr(settings, "EMAIL_BACKEND_MODE", "file") or "").strip().lower()


def validate_safe_mail_configuration(*, require_enabled: bool = True) -> str:
    mode = backend_mode()
    if mode not in SAFE_BACKENDS:
        raise MailQueueError(f"Mail backend '{mode or 'empty'}' is blocked in Block C. Allowed: file or locmem.")
    if getattr(settings, "MAIL_EMERGENCY_STOP", False):
        raise MailQueueError("Аварийная остановка почты включена. Новые письма в очередь не ставятся.")
    if require_enabled and not getattr(settings, "EMAIL_SENDING_ENABLED", False):
        raise MailQueueError("Тестовая очередь выключена настройкой EMAIL_SENDING_ENABLED=false.")
    if mode == "file" and not getattr(settings, "MAIL_FILE_OUTBOX_DIR", ""):
        raise MailQueueError("Для file backend задайте приватный MAIL_FILE_OUTBOX_DIR.")
    return mode


def can_user_manage_email(user, email: OutgoingEmail) -> None:
    ensure_user_can_access_distribution(user, email.distribution)


def _active_attempt_exists(email: OutgoingEmail) -> bool:
    return email.send_attempts.filter(result__in=ACTIVE_ATTEMPT_RESULTS).exists()


def _validate_queue_limits(user, count: int) -> None:
    max_batch = getattr(settings, "MAIL_MAX_PER_CONFIRMATION_BATCH", 20)
    if count > max_batch:
        raise MailQueueError(f"За один раз можно поставить в тестовую очередь не более {max_batch} писем.")
    now = timezone.now()
    hour_start = now - timezone.timedelta(hours=1)
    day_start = now - timezone.timedelta(days=1)
    hourly = OutgoingEmail.objects.filter(queued_at__gte=hour_start).count()
    daily = OutgoingEmail.objects.filter(queued_at__gte=day_start).count()
    if hourly + count > getattr(settings, "MAIL_MAX_PER_HOUR", 40):
        raise MailQueueError("Постановка заблокирована часовым лимитом тестовой очереди.")
    if daily + count > getattr(settings, "MAIL_MAX_PER_DAY", 250):
        raise MailQueueError("Постановка заблокирована дневным лимитом тестовой очереди.")


def validate_queueable_email(email: OutgoingEmail, *, actor=None) -> None:
    if actor is not None:
        can_user_manage_email(actor, email)
    validate_safe_mail_configuration(require_enabled=True)
    if email.status not in QUEUEABLE_STATUSES:
        raise MailQueueError("В тестовую очередь можно поставить только подтвержденное письмо.")
    validate_email(email.recipient_email)
    if not email.channel_id or not email.channel.is_active:
        raise MailQueueError("Канал письма не активен.")
    if email.confirmed_fingerprint and snapshot_fingerprint(email) != email.confirmed_fingerprint:
        raise MailQueueError("Снимок письма изменен.")
    if email.package_id:
        if email.package.status in {"revoked", "expired"}:
            raise MailQueueError("Комплект письма отозван или просрочен.")
        if email.package.sendability() == "blocked":
            raise MailQueueError("Комплект письма просрочен.")
        try:
            attachment = email.attachment_snapshot
        except OutgoingEmail.attachment_snapshot.RelatedObjectDoesNotExist as exc:
            raise MailQueueError("Для письма с комплектом нет подтвержденного снимка вложения.") from exc
        zip_path = Path(attachment.zip_storage_path)
        if not zip_path.exists() or sha256_file(zip_path) != attachment.sha256:
            raise MailQueueError("ZIP-вложение не найдено или изменено после подтверждения.")
    if _active_attempt_exists(email):
        raise MailQueueError("Письмо уже обрабатывается.")


def queue_confirmed_emails(email_ids: list[int], *, actor) -> int:
    validate_safe_mail_configuration(require_enabled=True)
    unique_ids = list(dict.fromkeys(email_ids))
    _validate_queue_limits(actor, len(unique_ids))
    queued = 0
    with transaction.atomic():
        emails = (
            OutgoingEmail.objects.select_for_update()
            .filter(pk__in=unique_ids)
            .order_by("id")
        )
        for email in emails:
            if email.status == OutgoingEmail.Status.QUEUED:
                continue
            validate_queueable_email(email, actor=actor)
            email.transition_to(OutgoingEmail.Status.QUEUED, actor=actor)
            queued += 1
            log_user_action(
                actor=actor,
                action_type=UserActionLog.ActionType.EMAIL_QUEUED,
                title="Письмо поставлено в тестовую очередь",
                distribution=email.distribution,
                metadata={"email_id": email.pk, "backend": backend_mode()},
            )
    return queued


def build_mime_message(email: OutgoingEmail) -> bytes:
    message = EmailMessage()
    message["Message-ID"] = make_msgid(domain="baltikon.lv")
    message["From"] = formataddr((email.from_name_snapshot, email.from_email_snapshot))
    message["Reply-To"] = email.reply_to_email_snapshot
    message["To"] = email.recipient_email
    message["Subject"] = email.subject_snapshot
    message.set_content(email.text_body_snapshot or "", charset="utf-8")
    message.add_alternative(email.html_body_snapshot or "", subtype="html", charset="utf-8")
    if email.package_id:
        try:
            attachment = email.attachment_snapshot
        except OutgoingEmail.attachment_snapshot.RelatedObjectDoesNotExist as exc:
            raise PermanentMailQueueError("Для письма с комплектом нет подтвержденного снимка вложения.") from exc
        zip_path = Path(attachment.zip_storage_path)
        if not zip_path.exists() or sha256_file(zip_path) != attachment.sha256:
            raise PermanentMailQueueError("ZIP-вложение не найдено или изменено после подтверждения.")
        with open(zip_path, "rb") as handle:
            message.add_attachment(handle.read(), maintype="application", subtype="zip", filename=attachment.filename)
        mime_bytes = message.as_bytes()
        if not is_within_mb_limit(len(mime_bytes), int(getattr(settings, "EMAIL_MIME_MAX_SIZE_MB", 10))):
            raise PermanentMailQueueError("Полный размер MIME-письма превышает лимит.")
        return mime_bytes
    return message.as_bytes()


def _safe_outbox_path(email: OutgoingEmail, attempt_number: int) -> Path:
    root = Path(settings.MAIL_FILE_OUTBOX_DIR).resolve()
    media_root = Path(settings.MEDIA_ROOT).resolve()
    static_root = Path(settings.STATIC_ROOT).resolve()
    if root == media_root or root == static_root or media_root in root.parents or static_root in root.parents:
        raise PermanentMailQueueError("MAIL_FILE_OUTBOX_DIR не должен находиться в публичных каталогах.")
    root.mkdir(parents=True, exist_ok=True)
    name = f"email-{email.pk}-attempt-{attempt_number}-{timezone.now():%Y%m%d%H%M%S%f}.eml"
    path = (root / name).resolve()
    if root not in path.parents:
        raise PermanentMailQueueError("Недопустимый путь file backend.")
    return path


def _write_file_backend(email: OutgoingEmail, attempt_number: int) -> tuple[str, str]:
    try:
        mime_bytes = build_mime_message(email)
        sha256 = hashlib.sha256(mime_bytes).hexdigest()
        path = _safe_outbox_path(email, attempt_number)
        with open(path, "xb") as handle:
            handle.write(mime_bytes)
        return sha256, str(path)
    except FileExistsError as exc:
        raise TemporaryMailQueueError("Файл попытки уже существует, повторите позже.") from exc
    except PermissionError as exc:
        raise TemporaryMailQueueError("Каталог file backend временно недоступен.") from exc
    except OSError as exc:
        raise TemporaryMailQueueError("Не удалось записать MIME-файл.") from exc


def _write_locmem_backend(email: OutgoingEmail, attempt_number: int) -> tuple[str, str]:
    mime_bytes = build_mime_message(email)
    sha256 = hashlib.sha256(mime_bytes).hexdigest()
    LOCMEM_OUTBOX.append(mime_bytes)
    return sha256, f"locmem://email/{email.pk}/attempt/{attempt_number}"


def _next_attempt_number(email: OutgoingEmail) -> int:
    latest = email.send_attempts.aggregate(number=Max("attempt_number"))["number"]
    return (latest or 0) + 1


def claim_next_queued_email(*, worker_id: str) -> OutgoingEmail | None:
    validate_safe_mail_configuration(require_enabled=True)
    with transaction.atomic():
        queryset = (
            OutgoingEmail.objects.select_for_update(skip_locked=True)
            .filter(status=OutgoingEmail.Status.QUEUED)
            .order_by("queued_at", "id")
        )
        email = queryset.first()
        if email is None:
            return None
        email.transition_to(OutgoingEmail.Status.SENDING)
        log_user_action(
            action_type=UserActionLog.ActionType.EMAIL_WORKER_CLAIMED,
            title="Письмо взято обработчиком тестовой очереди",
            distribution=email.distribution,
            metadata={"email_id": email.pk, "worker_id": worker_id},
        )
        return email


def process_email(email: OutgoingEmail, *, worker_id: str | None = None) -> EmailSendAttempt:
    mode = validate_safe_mail_configuration(require_enabled=True)
    worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
    with transaction.atomic():
        email = OutgoingEmail.objects.select_for_update().get(pk=email.pk)
        if email.status != OutgoingEmail.Status.SENDING:
            raise MailQueueError("Письмо не находится в обработке.")
        attempt_number = _next_attempt_number(email)
        attempt = EmailSendAttempt.objects.create(
            email=email,
            attempt_number=attempt_number,
            backend=mode,
            worker_id=worker_id,
            status_before=OutgoingEmail.Status.SENDING,
            status_after=OutgoingEmail.Status.SENDING,
        )

    try:
        if mode == "file":
            sha256, artifact_path = _write_file_backend(email, attempt_number)
        elif mode == "locmem":
            sha256, artifact_path = _write_locmem_backend(email, attempt_number)
        else:
            raise PermanentMailQueueError("Недопустимый backend.")
    except TemporaryMailQueueError as exc:
        return _finish_attempt(email, attempt, OutgoingEmail.Status.TEMPORARY_FAILED, str(exc), can_retry=True)
    except PermanentMailQueueError as exc:
        return _finish_attempt(email, attempt, OutgoingEmail.Status.PERMANENT_FAILED, str(exc), can_retry=False)

    return _finish_attempt(
        email,
        attempt,
        OutgoingEmail.Status.SUBMITTED,
        "",
        mime_sha256=sha256,
        artifact_path=artifact_path,
        can_retry=False,
    )


def _finish_attempt(
    email: OutgoingEmail,
    attempt: EmailSendAttempt,
    status: str,
    error: str,
    *,
    mime_sha256: str = "",
    artifact_path: str = "",
    can_retry: bool = False,
) -> EmailSendAttempt:
    with transaction.atomic():
        email = OutgoingEmail.objects.select_for_update().get(pk=email.pk)
        attempt = EmailSendAttempt.objects.select_for_update().get(pk=attempt.pk)
        if status == OutgoingEmail.Status.SUBMITTED:
            email.transition_to(OutgoingEmail.Status.SUBMITTED)
            result = EmailSendAttempt.AttemptResult.SUBMITTED
            action = UserActionLog.ActionType.EMAIL_SUBMITTED
            title = "MIME-письмо сохранено file backend"
        elif status == OutgoingEmail.Status.TEMPORARY_FAILED:
            email.transition_to(OutgoingEmail.Status.TEMPORARY_FAILED)
            result = EmailSendAttempt.AttemptResult.TEMPORARY_FAILED
            action = UserActionLog.ActionType.EMAIL_FAILED
            title = "Временная ошибка тестовой очереди"
        else:
            email.transition_to(OutgoingEmail.Status.PERMANENT_FAILED)
            result = EmailSendAttempt.AttemptResult.PERMANENT_FAILED
            action = UserActionLog.ActionType.EMAIL_FAILED
            title = "Постоянная ошибка тестовой очереди"
        email.last_error = error
        email.save()
        attempt.finished_at = timezone.now()
        attempt.status_after = email.status
        attempt.result = result
        attempt.sanitized_error = error[:1000]
        attempt.mime_sha256 = mime_sha256
        attempt.artifact_path = artifact_path
        attempt.can_retry = can_retry
        if can_retry and attempt.attempt_number < getattr(settings, "MAIL_MAX_ATTEMPTS", 3):
            attempt.next_retry_at = timezone.now() + timezone.timedelta(seconds=getattr(settings, "MAIL_RETRY_DELAY_SECONDS", 300))
        elif can_retry:
            attempt.can_retry = False
            email.transition_to(OutgoingEmail.Status.PERMANENT_FAILED)
            email.last_error = "Исчерпан лимит попыток."
            email.save()
            attempt.status_after = email.status
            attempt.result = EmailSendAttempt.AttemptResult.PERMANENT_FAILED
            attempt.sanitized_error = email.last_error
        attempt.save()
        log_user_action(
            action_type=action,
            title=title,
            distribution=email.distribution,
            description=attempt.sanitized_error,
            metadata={"email_id": email.pk, "attempt_id": attempt.pk, "backend": attempt.backend, "mime_sha256": mime_sha256},
        )
    return attempt


def retry_email(email: OutgoingEmail, *, actor) -> None:
    can_user_manage_email(actor, email)
    if email.status == OutgoingEmail.Status.SUBMITTED:
        raise MailQueueError("Сохраненное file-backend письмо не повторяется автоматически.")
    if email.status not in RETRYABLE_STATUSES:
        raise MailQueueError("Повтор возможен только после временной ошибки.")
    latest = email.send_attempts.order_by("-attempt_number").first()
    if not latest or not latest.can_retry:
        raise MailQueueError("Для письма нет доступного повтора.")
    email.transition_to(OutgoingEmail.Status.QUEUED, actor=actor)
    log_user_action(
        actor=actor,
        action_type=UserActionLog.ActionType.EMAIL_RETRIED,
        title="Письмо возвращено в тестовую очередь",
        distribution=email.distribution,
        metadata={"email_id": email.pk, "attempt_id": latest.pk},
    )


def process_mail_queue_once(*, worker_id: str | None = None, limit: int | None = None) -> int:
    worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
    processed = 0
    while True:
        if limit is not None and processed >= limit:
            break
        email = claim_next_queued_email(worker_id=worker_id)
        if email is None:
            break
        process_email(email, worker_id=worker_id)
        processed += 1
    return processed
