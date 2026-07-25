from __future__ import annotations

import hashlib
import json
import re
from html import escape
from html.parser import HTMLParser
from typing import Iterable

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from django.utils.html import strip_tags

from .models import (
    ClientDistribution,
    CuratorAccount,
    EmailChannel,
    EmailPreparationBatch,
    EmailTemplate,
    EmailTemplateVersion,
    OutgoingEmail,
    OutgoingEmailRecipient,
    UpdateDigestVersion,
    UpdatePackage,
)
from .status_engine import get_update_status


EMAIL_PATTERN = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")
TOKEN_SPLIT_RE = re.compile(r"[;,\s]+")
VARIABLE_RE = re.compile(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}")
ANY_TEMPLATE_RE = re.compile(r"{[%#].*?[#%]}|{{\s*([^}]+?)\s*}}", re.DOTALL)

ALLOWED_TEMPLATE_VARIABLES = {
    "client_name",
    "distribution_no",
    "installation_path",
    "last_update_date",
    "days_since_update",
    "curator_name",
    "curator_email",
    "curator_phone",
    "curator_position",
    "curator_signature",
    "latest_update_digest",
    "package_title",
    "package_date",
    "receive_path",
}

SAFE_HTML_TAGS = {"p", "br", "ul", "ol", "li", "a", "strong", "em", "b", "i", "h2", "h3"}
SAFE_URL_SCHEMES = ("http://", "https://", "mailto:")


def parse_email_addresses(raw_value: str) -> dict:
    valid = []
    invalid = []
    seen = set()
    for token in TOKEN_SPLIT_RE.split(raw_value or ""):
        item = token.strip().strip("<>()[]")
        if not item:
            continue
        normalized = item.lower()
        if EMAIL_PATTERN.fullmatch(normalized):
            if normalized not in seen:
                valid.append(normalized)
                seen.add(normalized)
        else:
            invalid.append(item)
    return {"valid": valid, "invalid": invalid}


def accessible_distributions_for_user(user, ids: Iterable[int]):
    queryset = ClientDistribution.objects.filter(pk__in=list(ids)).exclude(state=ClientDistribution.RecordState.ARCHIVED)
    if user.is_staff or user.is_superuser:
        return queryset.order_by("client_title", "distr_no", "id")
    curator = CuratorAccount.objects.filter(user=user).first()
    if curator is None:
        return queryset.none()
    return queryset.filter(curator_code=curator.code).order_by("client_title", "distr_no", "id")


def ensure_user_can_access_distribution(user, distribution: ClientDistribution) -> None:
    if user.is_staff or user.is_superuser:
        return
    curator = CuratorAccount.objects.filter(user=user).first()
    if curator is None or distribution.curator_code != curator.code:
        raise PermissionDenied("Нет доступа к этому клиенту.")


def recommended_template_kind(distribution: ClientDistribution) -> tuple[str, str]:
    status = get_update_status(distribution)
    days = status.days_without_update
    if days is None:
        return EmailTemplate.TemplateKind.MANUAL_UPDATE, "Нет корректной даты обновления."
    if days < 76:
        return EmailTemplate.TemplateKind.SOFT_REMINDER, f"Прошло {days} дней: достаточно мягкого напоминания."
    if days < 90:
        return EmailTemplate.TemplateKind.FIRM_REMINDER, f"Прошло {days} дней: рекомендуется настойчивое напоминание."
    return EmailTemplate.TemplateKind.MANUAL_UPDATE, f"Прошло {days} дней: рекомендуется восстановление обновлений с файлами."


def validate_template_variables(*texts: str) -> None:
    for text in texts:
        for match in ANY_TEMPLATE_RE.finditer(text or ""):
            raw = match.group(0)
            variable = match.group(1)
            if raw.startswith("{%") or raw.startswith("{#"):
                raise ValidationError("Django-теги и комментарии в шаблонах не разрешены.")
            if variable is None:
                continue
            variable = variable.strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", variable):
                raise ValidationError(f"Недопустимая переменная шаблона: {variable}.")
            if variable not in ALLOWED_TEMPLATE_VARIABLES:
                raise ValidationError(f"Неизвестная переменная шаблона: {variable}.")


def normalize_windows_path(value: str) -> str:
    path = (value or "").strip().replace("/", "\\")
    while path.endswith("\\") and len(path) > 3:
        path = path[:-1]
    return path


def installation_path_for_distribution(distribution: ClientDistribution) -> str:
    if distribution.installation_path_confirmed and distribution.installation_path:
        return normalize_windows_path(distribution.installation_path)
    return ""


def receive_path_for_distribution(distribution: ClientDistribution) -> str:
    base_path = installation_path_for_distribution(distribution)
    if not base_path:
        return "RECEIVE внутри папки установленной системы «Консультант-Бухгалтер»"
    if base_path.lower().endswith("\\receive"):
        return base_path
    return f"{base_path}\\RECEIVE"


class SafeHtmlSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag not in SAFE_HTML_TAGS:
            return
        if tag == "a":
            href = ""
            for name, value in attrs:
                if name.lower() == "href":
                    candidate = (value or "").strip()
                    if candidate.lower().startswith(SAFE_URL_SCHEMES):
                        href = candidate
            if href:
                self.parts.append(f'<a href="{escape(href, quote=True)}">')
                return
        if tag != "a":
            self.parts.append(f"<{tag}>")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in SAFE_HTML_TAGS and tag != "br":
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        self.parts.append(escape(data))

    def handle_entityref(self, name):
        self.parts.append(f"&{name};")

    def handle_charref(self, name):
        self.parts.append(f"&#{name};")

    def html(self) -> str:
        return "".join(self.parts)


def sanitize_html(value: str) -> str:
    sanitizer = SafeHtmlSanitizer()
    sanitizer.feed(value or "")
    sanitizer.close()
    return sanitizer.html()


def html_to_plain_text(html_value: str) -> str:
    text = re.sub(r"<a\s+[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", r"\2 (\1)", html_value or "", flags=re.I | re.S)
    text = re.sub(r"</(p|li|ul|ol)>", "\n", text, flags=re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = strip_tags(text)
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def build_template_context(distribution: ClientDistribution, digest_version: UpdateDigestVersion | None = None, package: UpdatePackage | None = None) -> dict:
    status = get_update_status(distribution)
    curator = CuratorAccount.objects.filter(code=distribution.curator_code).first()
    latest_update_date = status.last_update_at.strftime("%d.%m.%Y") if status.last_update_at else ""
    installation_path = installation_path_for_distribution(distribution)
    return {
        "client_name": distribution.client_title or "клиент",
        "distribution_no": distribution.distr_no,
        "installation_path": installation_path or "каталог установки «Консультант-Бухгалтер»",
        "last_update_date": latest_update_date,
        "days_since_update": "" if status.days_without_update is None else str(status.days_without_update),
        "curator_name": curator.display_name if curator else distribution.curator_name,
        "curator_email": curator.work_email if curator else "",
        "curator_phone": curator.work_phone if curator else "",
        "curator_position": curator.position if curator else "",
        "curator_signature": curator.email_signature if curator else "",
        "latest_update_digest": sanitize_html(digest_version.html_body) if digest_version else "",
        "package_title": package.title if package else "",
        "package_date": package.valid_from.strftime("%d.%m.%Y") if package else "",
        "receive_path": receive_path_for_distribution(distribution),
    }


def render_template_text(template_text: str, context: dict, *, html: bool) -> str:
    validate_template_variables(template_text)

    def replace(match):
        key = match.group(1)
        value = context.get(key, "")
        if value is None:
            value = ""
        if html and key == "latest_update_digest":
            return str(value)
        return escape(str(value)) if html else str(value)

    rendered = VARIABLE_RE.sub(replace, template_text or "")
    if re.search(r"{{|}}|{%|%}", rendered):
        raise ValidationError("Шаблон содержит неподдерживаемую конструкцию.")
    return sanitize_html(rendered) if html else html_to_plain_text(rendered)


def render_email_snapshot(template_version: EmailTemplateVersion, distribution: ClientDistribution, digest_version: UpdateDigestVersion | None = None, package: UpdatePackage | None = None) -> dict:
    context = build_template_context(distribution, digest_version, package)
    subject = render_template_text(template_version.subject, context, html=False)
    html_body = render_template_text(template_version.html_body, context, html=True)
    text_body = render_template_text(template_version.text_body or html_body, context, html=False)
    return {"subject": subject, "html": html_body, "text": text_body, "context": context}


def snapshot_fingerprint(email: OutgoingEmail) -> str:
    payload = {
        "distribution_id": email.distribution_id,
        "recipient_email": email.recipient_email,
        "channel_id": email.channel_id,
        "from_name": email.from_name_snapshot,
        "from_email": email.from_email_snapshot,
        "reply_to": email.reply_to_email_snapshot,
        "subject": email.subject_snapshot,
        "html": email.html_body_snapshot,
        "text": email.text_body_snapshot,
        "template_version_id": email.template_version_id,
        "digest_version_id": email.digest_version_id,
        "package_id": email.package_id,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def latest_template_version_id_for_email(email: OutgoingEmail) -> int | None:
    if not email.template_version_id:
        return None
    return (
        EmailTemplateVersion.objects.filter(template_id=email.template_version.template_id)
        .order_by("-version_number", "-id")
        .values_list("id", flat=True)
        .first()
    )


def latest_digest_version_id_for_email(email: OutgoingEmail) -> int | None:
    if not email.digest_version_id:
        return None
    return (
        UpdateDigestVersion.objects.filter(digest_id=email.digest_version.digest_id)
        .order_by("-version_number", "-id")
        .values_list("id", flat=True)
        .first()
    )


def preview_fingerprint(email: OutgoingEmail) -> str:
    package_payload = None
    if email.package_id:
        package = email.package
        package_payload = {
            "status": package.status,
            "email_usable": package.email_usable,
            "package_fingerprint": package.package_fingerprint,
            "zip_filename": package.zip_filename,
            "zip_size": package.zip_size,
            "zip_sha256": package.zip_sha256,
        }
    distribution = email.distribution
    distribution_payload = {
        "id": distribution.pk,
        "distr_no": distribution.distr_no,
        "client_title": distribution.client_title,
        "contact_name": distribution.contact_name,
        "phone": distribution.phone,
        "email": distribution.email,
        "curator_code": distribution.curator_code,
        "state": distribution.state,
        "payed_till": distribution.payed_till.isoformat() if distribution.payed_till else "",
        "updated_at": distribution.updated_at.isoformat() if distribution.updated_at else "",
        "source_row_hash": distribution.source_row_hash,
        "manual_overrides": distribution.manual_overrides,
    }
    payload = {
        "snapshot": snapshot_fingerprint(email),
        "distribution": distribution_payload,
        "latest_template_version_id": latest_template_version_id_for_email(email),
        "latest_digest_version_id": latest_digest_version_id_for_email(email),
        "from_name": getattr(settings, "EMAIL_FROM_NAME", ""),
        "from_email": getattr(settings, "EMAIL_FROM_ADDRESS", ""),
        "reply_to": getattr(settings, "EMAIL_REPLY_TO", ""),
        "package": package_payload,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def create_email_draft(
    *,
    distribution: ClientDistribution,
    recipient_email: str,
    template_version: EmailTemplateVersion,
    channel: EmailChannel,
    created_by,
    preparation_batch: EmailPreparationBatch | None = None,
    digest_version: UpdateDigestVersion | None = None,
    package: UpdatePackage | None = None,
    subject_override: str = "",
    html_override: str = "",
    text_override: str = "",
) -> OutgoingEmail:
    ensure_user_can_access_distribution(created_by, distribution)
    rendered = render_email_snapshot(template_version, distribution, digest_version, package)
    curator = CuratorAccount.objects.filter(code=distribution.curator_code).first()
    email = OutgoingEmail.objects.create(
        preparation_batch=preparation_batch,
        distribution=distribution,
        recipient_email=recipient_email,
        template_version=template_version,
        digest_version=digest_version,
        package=package,
        channel=channel,
        created_by=created_by,
        subject_snapshot=subject_override or rendered["subject"],
        html_body_snapshot=sanitize_html(html_override) if html_override else rendered["html"],
        text_body_snapshot=html_to_plain_text(text_override) if text_override else rendered["text"],
        from_name_snapshot=getattr(settings, "EMAIL_FROM_NAME", "Baltikons"),
        from_email_snapshot=getattr(settings, "EMAIL_FROM_ADDRESS", "baltikon@baltikon.lv"),
        reply_to_email_snapshot=getattr(settings, "EMAIL_REPLY_TO", "baltikon@baltikon.lv"),
        curator_display_name_snapshot=curator.display_name if curator else distribution.curator_name,
        curator_work_email_snapshot=curator.work_email if curator else "",
        curator_work_phone_snapshot=curator.work_phone if curator else "",
        curator_position_snapshot=curator.position if curator else "",
        curator_signature_snapshot=curator.email_signature if curator else "",
    )
    OutgoingEmailRecipient.objects.create(email=email, address=email.recipient_email)
    return email
