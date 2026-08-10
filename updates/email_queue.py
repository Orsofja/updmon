from __future__ import annotations

import hashlib
import json
import os
import smtplib
import socket
import ssl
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
from .email_delivery import is_email_suppressed
from .mail_control import get_mail_sending_state
from .email_preparation import ensure_user_can_access_distribution, snapshot_fingerprint
from .models import EmailSendAttempt, MailSendingControl, OutgoingEmail, UserActionLog
from .update_packages import is_within_mb_limit, sha256_file


SAFE_BACKENDS = {"file", "locmem", "smtp"}
LOCMEM_OUTBOX: list[bytes] = []
SMTP_CLIENT_FACTORY = None
ACTIVE_ATTEMPT_RESULTS = {EmailSendAttempt.AttemptResult.STARTED}
RETRYABLE_STATUSES = {OutgoingEmail.Status.TEMPORARY_FAILED}
QUEUEABLE_STATUSES = {OutgoingEmail.Status.CONFIRMED}


class MailQueueError(ValidationError):
    pass


class TemporaryMailQueueError(Exception):
    pass


class PermanentMailQueueError(Exception):
    pass


class UnknownSubmissionMailQueueError(Exception):
    pass


class MailConfigurationError(PermanentMailQueueError, MailQueueError):
    pass


def backend_mode() -> str:
    return (getattr(settings, "EMAIL_BACKEND_MODE", "file") or "").strip().lower()


def validate_safe_mail_configuration(*, require_enabled: bool = True) -> str:
    mode = backend_mode()
    mail_state = get_mail_sending_state()
    if mode not in SAFE_BACKENDS:
        raise MailQueueError(f"Mail backend '{mode or 'empty'}' is not allowed. Allowed: file, locmem or smtp.")
    if mail_state.emergency_stop:
        raise MailQueueError("Аварийная остановка почты включена. Новые письма не ставятся на отправку.")
    if require_enabled and not mail_state.sending_enabled:
        raise MailQueueError("Отправка выключена. Включите режим отправки в разделе управления отправкой.")
    if mode == "file" and not getattr(settings, "MAIL_FILE_OUTBOX_DIR", ""):
        raise MailQueueError("Для file backend задайте приватный MAIL_FILE_OUTBOX_DIR.")
    if mode == "smtp":
        _smtp_settings()
    return mode


def _bool_setting(name: str) -> bool:
    return bool(getattr(settings, name, False))


def _smtp_settings() -> dict[str, object]:
    use_tls = _bool_setting("SMTP_USE_TLS")
    use_ssl = _bool_setting("SMTP_USE_SSL")
    if use_tls and use_ssl:
        raise MailConfigurationError("SMTP_USE_TLS и SMTP_USE_SSL не могут быть включены одновременно.")
    host = (getattr(settings, "SMTP_HOST", "") or "").strip()
    if not host:
        raise MailConfigurationError("SMTP_HOST не задан.")
    port = int(getattr(settings, "SMTP_PORT", 0) or 0)
    if port <= 0:
        raise MailConfigurationError("SMTP_PORT должен быть положительным.")
    timeout = int(getattr(settings, "SMTP_TIMEOUT", 20) or 20)
    if timeout <= 0:
        raise MailConfigurationError("SMTP_TIMEOUT должен быть положительным.")
    return {
        "host": host,
        "port": port,
        "username": getattr(settings, "SMTP_USERNAME", "") or "",
        "password": getattr(settings, "SMTP_PASSWORD", "") or "",
        "use_tls": use_tls,
        "use_ssl": use_ssl,
        "timeout": timeout,
    }


def _smtp_allowlist() -> set[str]:
    configured = getattr(settings, "EMAIL_SMTP_RECIPIENT_ALLOWLIST", [])
    if isinstance(configured, str):
        configured = configured.split(",")
    return {item.strip().lower() for item in configured if item and item.strip()}


def _validate_smtp_recipient_allowed(email: OutgoingEmail) -> None:
    mail_state = get_mail_sending_state()
    if mail_state.recipient_policy == MailSendingControl.RecipientPolicy.REAL_RECIPIENTS:
        return
    allowlist = _smtp_allowlist()
    if allowlist and email.recipient_email.lower() not in allowlist:
        raise MailQueueError("Получатель не входит в SMTP allowlist.")


def _sanitize_smtp_text(value: object) -> str:
    text = str(value or "")
    for secret in [getattr(settings, "SMTP_PASSWORD", ""), getattr(settings, "SMTP_USERNAME", "")]:
        if secret:
            text = text.replace(secret, "[hidden]")
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text[:1000]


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


def _validate_smtp_processing_limits(email: OutgoingEmail) -> None:
    now = timezone.now()
    hour_start = now - timezone.timedelta(hours=1)
    day_start = now - timezone.timedelta(days=1)
    hourly = OutgoingEmail.objects.filter(queued_at__gte=hour_start).exclude(pk=email.pk).count()
    daily = OutgoingEmail.objects.filter(queued_at__gte=day_start).exclude(pk=email.pk).count()
    if hourly + 1 > getattr(settings, "MAIL_MAX_PER_HOUR", 40):
        raise MailQueueError("SMTP-обработка заблокирована часовым лимитом.")
    if daily + 1 > getattr(settings, "MAIL_MAX_PER_DAY", 250):
        raise MailQueueError("SMTP-обработка заблокирована дневным лимитом.")


def validate_queueable_email(email: OutgoingEmail, *, actor=None) -> None:
    if actor is not None:
        can_user_manage_email(actor, email)
    validate_safe_mail_configuration(require_enabled=True)
    if email.status not in QUEUEABLE_STATUSES:
        raise MailQueueError("В тестовую очередь можно поставить только подтвержденное письмо.")
    validate_email(email.recipient_email)
    if is_email_suppressed(email.recipient_email):
        raise MailQueueError("Адрес получателя заблокирован после события доставки.")
    if not email.channel_id or not email.channel.is_active:
        raise MailQueueError("Канал письма не активен.")
    if backend_mode() == "smtp":
        _validate_smtp_recipient_allowed(email)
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
    if email.send_attempts.filter(result=EmailSendAttempt.AttemptResult.SUBMITTED).exists():
        raise MailQueueError("Для письма уже есть успешная попытка обработки.")


def validate_smtp_processable_email(email: OutgoingEmail) -> None:
    if email.status != OutgoingEmail.Status.SENDING or not email.queued_at:
        raise MailQueueError("SMTP-обработка разрешена только для письма, взятого из очереди.")
    validate_safe_mail_configuration(require_enabled=True)
    validate_email(email.recipient_email)
    _validate_smtp_processing_limits(email)
    _validate_smtp_recipient_allowed(email)
    if not email.channel_id or not email.channel.is_active:
        raise MailQueueError("Канал письма не активен.")
    if email.confirmed_fingerprint and snapshot_fingerprint(email) != email.confirmed_fingerprint:
        raise MailQueueError("Снимок письма изменен.")
    if email.send_attempts.filter(result=EmailSendAttempt.AttemptResult.SUBMITTED).exists():
        raise MailQueueError("Для письма уже есть успешная попытка обработки.")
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
    message["X-Mailin-custom"] = json.dumps({"correlation_token": email.correlation_token}, separators=(",", ":"))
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


def _smtp_client(config: dict[str, object]):
    if SMTP_CLIENT_FACTORY is not None:
        return SMTP_CLIENT_FACTORY(config)
    klass = smtplib.SMTP_SSL if config["use_ssl"] else smtplib.SMTP
    return klass(config["host"], int(config["port"]), timeout=int(config["timeout"]))


def _smtp_error_code(exc: Exception) -> int | None:
    code = getattr(exc, "smtp_code", None)
    try:
        return int(code) if code is not None else None
    except (TypeError, ValueError):
        return None


def _smtp_error_text(exc: Exception) -> str:
    error = getattr(exc, "smtp_error", "")
    if isinstance(error, bytes):
        error = error.decode("utf-8", errors="replace")
    return _sanitize_smtp_text(error or exc)


def _with_smtp_details(exc: Exception, *, code: int | None, response: str) -> Exception:
    setattr(exc, "smtp_response_code", code)
    setattr(exc, "smtp_response", _sanitize_smtp_text(response))
    return exc


def _raise_by_smtp_code(exc: Exception) -> None:
    code = _smtp_error_code(exc)
    text = _smtp_error_text(exc)
    if code is not None and 400 <= code < 500:
        raise _with_smtp_details(TemporaryMailQueueError(text), code=code, response=text) from exc
    raise _with_smtp_details(PermanentMailQueueError(text), code=code, response=text) from exc


def _send_smtp_backend(email: OutgoingEmail, attempt_number: int) -> tuple[str, str, str, int | None, str]:
    config = _smtp_settings()
    mime_bytes = build_mime_message(email)
    sha256 = hashlib.sha256(mime_bytes).hexdigest()
    message = EmailMessage()
    # Reparse-free path: send the already built standards-compliant message.
    from email import policy
    from email.parser import BytesParser

    message = BytesParser(policy=policy.default).parsebytes(mime_bytes)
    client = None
    try:
        try:
            client = _smtp_client(config)
            if config["use_tls"]:
                client.starttls(context=ssl.create_default_context())
            if config["username"]:
                client.login(config["username"], config["password"])
        except smtplib.SMTPAuthenticationError as exc:
            text = _smtp_error_text(exc)
            raise _with_smtp_details(PermanentMailQueueError(text), code=_smtp_error_code(exc), response=text) from exc
        except smtplib.SMTPResponseException as exc:
            _raise_by_smtp_code(exc)
        except (TimeoutError, socket.timeout, OSError) as exc:
            raise TemporaryMailQueueError(_sanitize_smtp_text(exc)) from exc
        except smtplib.SMTPException as exc:
            raise PermanentMailQueueError(_sanitize_smtp_text(exc)) from exc

        try:
            refused = client.send_message(message)
        except smtplib.SMTPDataError as exc:
            _raise_by_smtp_code(exc)
        except smtplib.SMTPRecipientsRefused as exc:
            codes = [value[0] for value in exc.recipients.values() if value]
            response = _sanitize_smtp_text(exc)
            code = int(codes[0]) if codes else None
            if codes and all(400 <= int(code) < 500 for code in codes):
                raise _with_smtp_details(TemporaryMailQueueError(response), code=code, response=response) from exc
            raise _with_smtp_details(PermanentMailQueueError(response), code=code, response=response) from exc
        except smtplib.SMTPServerDisconnected as exc:
            raise UnknownSubmissionMailQueueError(_sanitize_smtp_text(exc)) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise TemporaryMailQueueError(_sanitize_smtp_text(exc)) from exc
        except OSError as exc:
            raise UnknownSubmissionMailQueueError(_sanitize_smtp_text(exc)) from exc
        except smtplib.SMTPResponseException as exc:
            _raise_by_smtp_code(exc)
        except smtplib.SMTPException as exc:
            raise PermanentMailQueueError(_sanitize_smtp_text(exc)) from exc

        if refused:
            raise PermanentMailQueueError("SMTP refused one or more recipients.")
        smtp_message_id = str(message.get("Message-ID", "")).strip()
        return sha256, "smtp://submitted", smtp_message_id, 250, "OK"
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:
                pass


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


def recover_stale_sending_emails(*, worker_id: str) -> int:
    validate_safe_mail_configuration(require_enabled=True)
    stale_after = max(60, int(getattr(settings, "MAIL_STALE_SENDING_SECONDS", 1800) or 1800))
    threshold = timezone.now() - timezone.timedelta(seconds=stale_after)
    candidate_ids = list(
        EmailSendAttempt.objects.filter(
            result=EmailSendAttempt.AttemptResult.STARTED,
            finished_at__isnull=True,
            started_at__lte=threshold,
            email__status=OutgoingEmail.Status.SENDING,
        )
        .order_by("started_at", "id")
        .values_list("id", flat=True)
    )
    recovered = 0
    for attempt_id in candidate_ids:
        with transaction.atomic():
            attempt = (
                EmailSendAttempt.objects.select_for_update()
                .select_related("email")
                .filter(pk=attempt_id)
                .first()
            )
            if attempt is None or attempt.result != EmailSendAttempt.AttemptResult.STARTED or attempt.finished_at is not None:
                continue
            email = OutgoingEmail.objects.select_for_update().get(pk=attempt.email_id)
            if email.status != OutgoingEmail.Status.SENDING:
                continue
            latest_number = email.send_attempts.aggregate(number=Max("attempt_number"))["number"]
            if attempt.attempt_number != latest_number:
                continue
            error = "Mail worker stopped before the SMTP result was recorded."
            email.transition_to(OutgoingEmail.Status.SUBMISSION_UNKNOWN)
            email.last_error = error
            email.save(update_fields=["status", "last_error", "updated_at"])
            attempt.finished_at = timezone.now()
            attempt.status_after = email.status
            attempt.result = EmailSendAttempt.AttemptResult.SUBMISSION_UNKNOWN
            attempt.sanitized_error = error
            attempt.can_retry = False
            attempt.save(
                update_fields=[
                    "finished_at",
                    "status_after",
                    "result",
                    "sanitized_error",
                    "can_retry",
                ]
            )
            log_user_action(
                action_type=UserActionLog.ActionType.EMAIL_FAILED,
                title="Email sending result is unknown after worker interruption",
                distribution=email.distribution,
                description=error,
                metadata={"email_id": email.pk, "attempt_id": attempt.pk, "worker_id": worker_id},
            )
            recovered += 1
    return recovered


def requeue_due_temporary_failures(*, worker_id: str, limit: int | None = None) -> int:
    validate_safe_mail_configuration(require_enabled=True)
    now = timezone.now()
    queryset = (
        EmailSendAttempt.objects.filter(
            result=EmailSendAttempt.AttemptResult.TEMPORARY_FAILED,
            can_retry=True,
            next_retry_at__isnull=False,
            next_retry_at__lte=now,
            email__status=OutgoingEmail.Status.TEMPORARY_FAILED,
        )
        .order_by("next_retry_at", "id")
        .values_list("id", flat=True)
    )
    if limit is not None:
        queryset = queryset[:limit]
    candidate_ids = list(queryset)
    requeued = 0
    for attempt_id in candidate_ids:
        with transaction.atomic():
            attempt = (
                EmailSendAttempt.objects.select_for_update()
                .select_related("email")
                .filter(pk=attempt_id)
                .first()
            )
            if attempt is None or not attempt.can_retry or attempt.next_retry_at is None or attempt.next_retry_at > timezone.now():
                continue
            email = OutgoingEmail.objects.select_for_update().get(pk=attempt.email_id)
            if email.status != OutgoingEmail.Status.TEMPORARY_FAILED:
                continue
            latest_number = email.send_attempts.aggregate(number=Max("attempt_number"))["number"]
            if attempt.attempt_number != latest_number:
                continue
            attempt.can_retry = False
            attempt.save(update_fields=["can_retry"])
            email.transition_to(OutgoingEmail.Status.QUEUED)
            email.last_error = ""
            email.save(update_fields=["status", "queued_at", "last_error", "updated_at"])
            log_user_action(
                action_type=UserActionLog.ActionType.EMAIL_RETRIED,
                title="Email automatically returned to queue after temporary failure",
                distribution=email.distribution,
                metadata={"email_id": email.pk, "attempt_id": attempt.pk, "worker_id": worker_id, "automatic": True},
            )
            requeued += 1
    return requeued


def process_email(email: OutgoingEmail, *, worker_id: str | None = None) -> EmailSendAttempt:
    mode = backend_mode()
    if mode not in SAFE_BACKENDS:
        raise MailQueueError(f"Mail backend '{mode or 'empty'}' is not allowed. Allowed: file, locmem or smtp.")
    if mode != "smtp":
        validate_safe_mail_configuration(require_enabled=True)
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
        smtp_message_id = ""
        smtp_response_code = None
        smtp_response = ""
        if mode == "smtp":
            validate_smtp_processable_email(email)
        if mode == "file":
            sha256, artifact_path = _write_file_backend(email, attempt_number)
        elif mode == "locmem":
            sha256, artifact_path = _write_locmem_backend(email, attempt_number)
        elif mode == "smtp":
            sha256, artifact_path, smtp_message_id, smtp_response_code, smtp_response = _send_smtp_backend(email, attempt_number)
        else:
            raise PermanentMailQueueError("Недопустимый backend.")
    except TemporaryMailQueueError as exc:
        return _finish_attempt(
            email,
            attempt,
            OutgoingEmail.Status.TEMPORARY_FAILED,
            str(exc),
            smtp_response_code=getattr(exc, "smtp_response_code", None),
            smtp_response=getattr(exc, "smtp_response", ""),
            can_retry=True,
        )
    except UnknownSubmissionMailQueueError as exc:
        return _finish_attempt(
            email,
            attempt,
            OutgoingEmail.Status.SUBMISSION_UNKNOWN,
            str(exc),
            smtp_response_code=getattr(exc, "smtp_response_code", None),
            smtp_response=getattr(exc, "smtp_response", ""),
            can_retry=False,
        )
    except PermanentMailQueueError as exc:
        return _finish_attempt(
            email,
            attempt,
            OutgoingEmail.Status.PERMANENT_FAILED,
            str(exc),
            smtp_response_code=getattr(exc, "smtp_response_code", None),
            smtp_response=getattr(exc, "smtp_response", ""),
            can_retry=False,
        )
    except MailQueueError as exc:
        return _finish_attempt(email, attempt, OutgoingEmail.Status.PERMANENT_FAILED, str(exc), can_retry=False)

    return _finish_attempt(
        email,
        attempt,
        OutgoingEmail.Status.SUBMITTED,
        "",
        mime_sha256=sha256,
        artifact_path=artifact_path,
        smtp_message_id=smtp_message_id,
        smtp_response_code=smtp_response_code,
        smtp_response=smtp_response,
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
    smtp_message_id: str = "",
    smtp_response_code: int | None = None,
    smtp_response: str = "",
    can_retry: bool = False,
) -> EmailSendAttempt:
    with transaction.atomic():
        email = OutgoingEmail.objects.select_for_update().get(pk=email.pk)
        attempt = EmailSendAttempt.objects.select_for_update().get(pk=attempt.pk)
        if status == OutgoingEmail.Status.SUBMITTED:
            email.transition_to(OutgoingEmail.Status.SUBMITTED)
            result = EmailSendAttempt.AttemptResult.SUBMITTED
            action = UserActionLog.ActionType.EMAIL_SUBMITTED
            title = "Письмо обработано backend"
        elif status == OutgoingEmail.Status.SUBMISSION_UNKNOWN:
            email.transition_to(OutgoingEmail.Status.SUBMISSION_UNKNOWN)
            result = EmailSendAttempt.AttemptResult.SUBMISSION_UNKNOWN
            action = UserActionLog.ActionType.EMAIL_FAILED
            title = "Результат отправки письма неизвестен"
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
        attempt.smtp_message_id = smtp_message_id[:255]
        attempt.smtp_response_code = smtp_response_code
        attempt.smtp_response = _sanitize_smtp_text(smtp_response)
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
        metadata = {
            "email_id": email.pk,
            "attempt_id": attempt.pk,
            "backend": attempt.backend,
            "mime_sha256": mime_sha256,
        }
        if attempt.smtp_response_code:
            metadata["smtp_response_code"] = attempt.smtp_response_code
        log_user_action(
            action_type=action,
            title=title,
            distribution=email.distribution,
            description=attempt.sanitized_error,
            metadata=metadata,
        )
    return attempt


def retry_email(email: OutgoingEmail, *, actor, acknowledge_unknown_risk: bool = False) -> None:
    can_user_manage_email(actor, email)
    if email.status == OutgoingEmail.Status.SUBMITTED:
        raise MailQueueError("Сохраненное file-backend письмо не повторяется автоматически.")
    if email.status == OutgoingEmail.Status.SUBMISSION_UNKNOWN:
        if not (actor.is_superuser or actor.has_perm("updates.retry_test_email")):
            raise PermissionDenied("Нет права на повтор письма с неизвестным результатом отправки.")
        if not acknowledge_unknown_risk:
            raise MailQueueError("Подтвердите риск дубля перед повтором письма с неизвестным результатом отправки.")
        email.transition_to(OutgoingEmail.Status.QUEUED, actor=actor)
        log_user_action(
            actor=actor,
            action_type=UserActionLog.ActionType.EMAIL_RETRIED,
            title="Письмо с неизвестным результатом возвращено в очередь вручную",
            distribution=email.distribution,
            description="Пользователь подтвердил риск повторной отправки.",
            metadata={"email_id": email.pk, "risk_acknowledged": True},
        )
        return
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
    recover_stale_sending_emails(worker_id=worker_id)
    requeue_limit = limit if limit is not None else None
    requeue_due_temporary_failures(worker_id=worker_id, limit=requeue_limit)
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
