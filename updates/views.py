from __future__ import annotations

import re
import difflib
from collections import defaultdict
from datetime import timedelta
from urllib.parse import urlencode
from uuid import uuid4

import openpyxl
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.conf import settings
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied, TooManyFilesSent, ValidationError
from django.db import models, transaction
from django.db.models import Count, Max, Min
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django.utils import timezone

from .analytics import build_analytics
from .action_log import log_user_action
from .client_services import link_placeholder_to_existing_client, save_client_distribution_form, split_merged_distribution_into_existing_client
from .excel_importer import import_excel_content
from .email_preparation import (
    ALLOWED_TEMPLATE_VARIABLES,
    accessible_distributions_for_user,
    create_email_draft,
    ensure_user_can_access_distribution,
    html_to_plain_text,
    parse_email_addresses,
    preview_fingerprint,
    recommended_template_kind,
    render_email_snapshot,
    render_template_text,
    sanitize_html,
    validate_template_variables,
)
from .email_queue import MailQueueError, queue_confirmed_emails, retry_email
from .mail_control import get_mail_sending_state, set_mail_sending_mode
from .forms import ArchiveDistributionForm, ClientDistributionForm, CuratorAccountForm, CuratorPreferencesForm, EmailPreparationForm, EmailTemplateDraftForm, ExcelImportForm, LinkPlaceholderDistributionForm, OutgoingEmailEditForm, StaffPasswordChangeForm, StaffUserCreationForm, StatusThresholdForm, UpdateDigestDraftForm, UpdatePackageUploadForm, XmlImportForm
from .importers import import_xml_content
from .models import BankSnapshot, ClientDistribution, ClientPresenceHistory, CuratorAccount, EmailChannel, EmailDeliveryEvent, EmailPreparationBatch, EmailSendAttempt, EmailTemplate, EmailTemplateVersion, IgnoredDistributionNumber, ImportBatch, ImportIssue, MailSendingControl, OutgoingEmail, StatusThreshold, UpdateDigest, UpdateDigestVersion, UpdateEvent, UpdatePackage, UpdatePackageFile, UserActionLog, XmlImport
from .regularity import REGULARITY_LABELS, calculate_regularity, calculate_regularity_from_dates
from .status_engine import get_update_status, restore_distribution, status_interval_labels, update_status_from_latest_event
from .update_packages import PackageValidationError, activate_package, active_email_package, create_attachment_snapshot, create_update_package_from_uploads, package_manifest, revoke_package, sha256_file


KNOWN_CURATOR_CODES = {"10", "16"}
WARNING_ACK_ALLOWED_COLORS = {"red", "orange", "gray"}
WARNING_ACK_LABEL = "Предупреждён"

COMMUNICATION_STATUS_CHOICES = [
    {"value": "red", "label": "SOS"},
    {"value": "orange", "label": "Связаться"},
    {"value": "yellow", "label": "Внимание"},
    {"value": "gray", "label": "Нет данных"},
    {"value": "blue", "label": WARNING_ACK_LABEL},
]

KIND_LABELS = {
    "I": "Интернет-пополнение",
    "P": "Классическое/массовое пополнение",
    "R": "Замена информационного банка",
}

BANK_STATUS_LABELS = {
    "ok": "Норма",
    "warning": "Есть нарушения",
    "no_data": "Нет данных",
}

FILTER_LABELS = {
    "q": "Поиск",
    "view": "Представление",
    "color": "Статус",
    "curator": "Куратор",
    "kind": "Способ",
    "bank": "Состояние ИБ",
    "xml": "XML",
    "payed": "Срок оплаты",
    "regularity": "Регулярность",
    "attention": "Рабочая очередь",
    "ack": "Рабочая отметка",
    "days_min": "Дней от",
    "days_max": "Дней до",
}

FILTER_VALUE_LABELS = {
    "color": {
        "green": "Актуально",
        "yellow": "Внимание",
        "orange": "Связаться",
        "red": "SOS",
        "gray": "Нет данных",
    },
    "kind": KIND_LABELS,
    "bank": BANK_STATUS_LABELS,
    "xml": {"yes": "Есть XML", "no": "Без XML"},
    "payed": {"overdue": "Просрочен", "soon": "Ближайшие 30 дней", "active": "Действует"},
    "regularity": REGULARITY_LABELS,
    "attention": {"1": "Требуют внимания"},
    "ack": {"warned": WARNING_ACK_LABEL, "normal": "Без отметки"},
    "view": {"attention": "Требуют внимания", "irregular": "Нерегулярные", "without_xml": "Без XML"},
}

REVIEW_TYPE_LABELS = {
    "missing_distr_no": "Не указан Distr no.",
    "invalid_distr_no": "Некорректный Distr no.",
    "duplicate_distr_no": "Дубликаты",
    "suspicious_distr_no": "Подозрительный Distr no.",
    "xml_without_client": "XML без клиента",
    "unknown_curator": "Неизвестный куратор",
}


def is_staff_user(user):
    return user.is_authenticated and user.is_staff


def current_distributions():
    return ClientDistribution.objects.exclude(state=ClientDistribution.RecordState.ARCHIVED)


def user_curator_account(user):
    if not user.is_authenticated or user.is_staff or user.is_superuser:
        return None
    return CuratorAccount.objects.filter(user=user).first()


def scoped_current_distributions(user):
    queryset = current_distributions()
    if not user.is_authenticated or user.is_staff or user.is_superuser:
        return queryset
    curator_account = user_curator_account(user)
    if curator_account is None:
        return queryset.none()
    return queryset.filter(curator_code=curator_account.code)


def scoped_archived_distributions(user):
    queryset = ClientDistribution.objects.filter(state=ClientDistribution.RecordState.ARCHIVED)
    if not user.is_authenticated or user.is_staff or user.is_superuser:
        return queryset
    curator_account = user_curator_account(user)
    if curator_account is None:
        return queryset.none()
    return queryset.filter(curator_code=curator_account.code)


def available_curators_for_user(user, queryset=None) -> list[dict]:
    curator_account = user_curator_account(user)
    if curator_account is not None:
        return [{"curator_code": curator_account.code, "curator_name": curator_account.display_name}]
    source = queryset if queryset is not None else current_distributions()
    return list(source.exclude(curator_code="").values("curator_code", "curator_name").distinct().order_by("curator_code"))


def current_duplicate_distr_numbers() -> list[str]:
    return list(
        current_distributions()
        .exclude(distr_no="")
        .values("distr_no")
        .annotate(count=Count("id"))
        .filter(count__gt=1)
        .values_list("distr_no", flat=True)
        .order_by("distr_no")
    )


def is_plausible_single_distr_no(value: str) -> bool:
    return (len(value) == 4 and value.startswith(("1", "2"))) or (len(value) == 5 and value.startswith(("3", "7")))


def suspicious_distr_no_splits(value: str) -> list[list[str]]:
    if not value.isdigit() or len(value) < 8:
        return []

    result: list[list[str]] = []

    def walk(position: int, parts: list[str]) -> None:
        if position == len(value):
            if len(parts) >= 2:
                result.append(parts.copy())
            return
        for size in (4, 5):
            part = value[position : position + size]
            if len(part) == size and is_plausible_single_distr_no(part):
                parts.append(part)
                walk(position + size, parts)
                parts.pop()

    walk(0, [])
    return result


def suspicious_distr_no_description(distribution: ClientDistribution, split: list[str]) -> str:
    pieces = " + ".join(split)
    matched_parts = [
        part
        for part in split
        if XmlImport.objects.filter(xml_distr_no=part).exists() or UpdateEvent.objects.filter(distr_no=part).exists()
    ]
    xml_note = f" По возможным частям уже есть XML/история: {', '.join(matched_parts)}." if matched_parts else ""
    return f"Номер {distribution.distr_no} похож на склейку нескольких Distr no.: {pieces}.{xml_note}"


def review_row(issue_type: str, problem: str, description: str, distribution: ClientDistribution) -> dict:
    return {
        "issue_type": issue_type,
        "problem": problem,
        "description": description,
        "distribution": distribution,
        "can_delete_erroneous": can_delete_erroneous_distribution(distribution),
        "source_ref": f"Excel, строка {distribution.last_excel_row}" if distribution.last_excel_row else "Excel",
    }


def merged_distribution_candidates_for(distribution: ClientDistribution) -> list[dict]:
    if not distribution.distr_no or distribution.is_placeholder:
        return []
    candidates = []
    queryset = (
        current_distributions()
        .exclude(pk=distribution.pk)
        .filter(distr_no__regex=r"^\d{8,}$", client_title=distribution.client_title)
        .order_by("distr_no", "id")
    )
    for merged in queryset:
        for split in suspicious_distr_no_splits(merged.distr_no):
            if distribution.distr_no in split:
                candidates.append({"distribution": merged, "parts": split, "parts_label": " + ".join(split)})
                break
    return candidates


def current_review_rows() -> tuple[list[dict], dict[str, int]]:
    rows: list[dict] = []
    counts = {
        "missing_distr_no": 0,
        "invalid_distr_no": 0,
        "duplicate_distr_no": 0,
        "suspicious_distr_no": 0,
        "xml_without_client": 0,
        "unknown_curator": 0,
    }

    for distribution in current_distributions().filter(distr_no="", raw_distr_no="").order_by("client_title", "id"):
        counts["missing_distr_no"] += 1
        rows.append(review_row("missing_distr_no", "Не указан Distr no.", "Нужно добавить корректный номер дистрибутива.", distribution))

    for distribution in current_distributions().filter(distr_no="").exclude(raw_distr_no="").order_by("client_title", "id"):
        counts["invalid_distr_no"] += 1
        rows.append(review_row("invalid_distr_no", "Некорректный Distr no.", f"Значение {distribution.raw_distr_no} не является цифровым номером.", distribution))

    for distr_no in current_duplicate_distr_numbers():
        duplicates = current_distributions().filter(distr_no=distr_no).order_by("client_title", "id")
        counts["duplicate_distr_no"] += duplicates.count()
        for distribution in duplicates:
            rows.append(review_row("duplicate_distr_no", "Дубликат Distr no.", f"Номер {distr_no} есть у нескольких записей.", distribution))

    suspicious_distributions = (
        current_distributions()
        .exclude(distr_no="")
        .filter(distr_no__regex=r"^\d{8,}$")
        .order_by("distr_no", "client_title", "id")
    )
    for distribution in suspicious_distributions:
        splits = suspicious_distr_no_splits(distribution.distr_no)
        if not splits:
            continue
        counts["suspicious_distr_no"] += 1
        rows.append(
            review_row(
                "suspicious_distr_no",
                "Подозрительный Distr no.",
                suspicious_distr_no_description(distribution, splits[0]),
                distribution,
            )
        )

    placeholders = current_distributions().filter(is_placeholder=True).order_by("distr_no", "client_title", "id")
    for distribution in placeholders:
        counts["xml_without_client"] += 1
        rows.append(
            review_row(
                "xml_without_client",
                "XML без клиента",
                "По этому Distr no. импортирован XML, но клиент отсутствует в актуальной клиентской таблице.",
                distribution,
            )
        )

    unknown_curators = (
        current_distributions()
        .exclude(curator_code="")
        .exclude(curator_code__in=KNOWN_CURATOR_CODES)
        .order_by("curator_code", "client_title", "id")
    )
    for distribution in unknown_curators:
        counts["unknown_curator"] += 1
        rows.append(review_row("unknown_curator", "Неизвестный куратор", f"Код {distribution.curator_code} не сопоставлен с Inna или Tatjana.", distribution))

    return rows, counts


def percent(value: int, total: int) -> str:
    if total == 0:
        return "0%"
    return f"{value / total * 100:.1f}%"


def is_warning_acknowledged(distribution: ClientDistribution, status) -> bool:
    if not distribution.warning_acknowledged_at or status.color not in WARNING_ACK_ALLOWED_COLORS:
        return False
    curator = CuratorAccount.objects.filter(code=distribution.curator_code).first()
    reset_days = curator.warning_acknowledgement_reset_days if curator else 7
    reset_days = max(1, min(reset_days or 7, 365))
    return timezone.now() - distribution.warning_acknowledged_at < timedelta(days=reset_days)


def display_status(distribution: ClientDistribution, status) -> dict:
    if is_warning_acknowledged(distribution, status):
        return {
            "color": "blue",
            "label": WARNING_ACK_LABEL,
            "is_acknowledged": True,
            "can_acknowledge": False,
            "can_clear_acknowledgement": True,
            "original_color": status.color,
            "original_label": status.label,
            "title": f"Исходный статус: {status.label}. Отметка действует до свежего XML после заданного срока.",
        }
    return {
        "color": status.color,
        "label": status.label,
        "is_acknowledged": False,
        "can_acknowledge": status.color in WARNING_ACK_ALLOWED_COLORS,
        "can_clear_acknowledgement": False,
        "original_color": status.color,
        "original_label": status.label,
        "title": "",
    }


def query_without(request, key: str) -> str:
    params = request.GET.copy()
    params.pop(key, None)
    params.pop("page", None)
    return params.urlencode()


def active_filter_chips(request, curators) -> list[dict]:
    curator_names = {item["curator_code"]: item["curator_name"] or item["curator_code"] for item in curators}
    chips = []
    for key in ["q", "color", "curator", "kind", "bank", "xml", "payed", "regularity", "ack", "attention", "days_min", "days_max"]:
        value = request.GET.get(key, "")
        if not value:
            continue
        if key == "curator":
            display = curator_names.get(value, value)
        elif key == "q":
            display = value
        else:
            display = FILTER_VALUE_LABELS.get(key, {}).get(value, value)
        chips.append({"label": FILTER_LABELS[key], "value": display, "remove_query": query_without(request, key)})
    return chips


def additional_filter_count(request) -> int:
    return sum(1 for key in ["color", "curator", "xml", "payed", "regularity", "ack"] if request.GET.get(key, ""))


def query_with_params(request, **updates) -> str:
    query = request.GET.copy()
    for key, value in updates.items():
        if value in (None, ""):
            query.pop(key, None)
        else:
            query[key] = str(value)
    query.pop("page", None)
    encoded = query.urlencode()
    return f"?{encoded}" if encoded else "?"


def add_query(**params) -> str:
    return urlencode({key: value for key, value in params.items() if value not in (None, "")})


def regularity_cards(color_counts: dict[str, int], total: int, intervals: dict[str, str], *, curator_code: str = "") -> list[dict]:
    return [
        {
            "color": "blue",
            "title": WARNING_ACK_LABEL,
            "count": color_counts.get("blue", 0),
            "percent": percent(color_counts.get("blue", 0), total),
            "interval": "до свежего XML после срока",
            "description": "С клиентом уже связались",
            "href": f"{reverse('distribution_list')}?{add_query(ack='warned', curator=curator_code)}",
        },
        {
            "color": "red",
            "title": "SOS",
            "count": color_counts.get("red", 0),
            "percent": percent(color_counts.get("red", 0), total),
            "interval": intervals["red"],
            "description": "SOS — обновление просрочено",
            "href": f"{reverse('distribution_list')}?{add_query(color='red', curator=curator_code)}",
        },
        {
            "color": "orange",
            "title": "Связаться",
            "count": color_counts.get("orange", 0),
            "percent": percent(color_counts.get("orange", 0), total),
            "interval": intervals["orange"],
            "description": "Связаться с клиентом",
            "href": f"{reverse('distribution_list')}?{add_query(color='orange', curator=curator_code)}",
        },
        {
            "color": "yellow",
            "title": "Внимание",
            "count": color_counts["yellow"],
            "percent": percent(color_counts["yellow"], total),
            "interval": intervals["yellow"],
            "description": "Пора обратить внимание",
            "href": f"{reverse('distribution_list')}?{add_query(color='yellow', curator=curator_code)}",
        },
        {
            "color": "green",
            "title": "Актуально",
            "count": color_counts["green"],
            "percent": percent(color_counts["green"], total),
            "interval": intervals["green"],
            "description": "Обновление актуально",
            "href": f"{reverse('distribution_list')}?{add_query(color='green', curator=curator_code)}",
        },
        {
            "color": "gray",
            "title": "Нет данных",
            "count": color_counts.get("gray", 0),
            "percent": percent(color_counts.get("gray", 0), total),
            "interval": intervals["gray"],
            "description": "XML еще не получен или корректная дата обновления отсутствует",
            "href": f"{reverse('distribution_list')}?{add_query(color='gray', curator=curator_code)}",
        },
    ]


def build_attention_queue(distributions, *, today=None, thresholds=None, curator_code: str = "") -> list[dict]:
    rows = []
    for distribution in distributions:
        if curator_code and distribution.curator_code != curator_code:
            continue
        status = get_update_status(distribution, today=today, thresholds=thresholds)
        if status.color not in {"red", "orange"}:
            continue
        status_display = display_status(distribution, status)
        rows.append(
            {
                "distribution": distribution,
                "status": status,
                "display_status": status_display,
                "priority": "SOS" if status.color == "red" else "Связаться",
                "priority_order": 0 if status.color == "red" else 1,
            }
        )
    return sorted(rows, key=lambda row: (row["priority_order"], -(row["status"].days_without_update or 0), row["distribution"].client_title))


def build_irregular_rows(distributions, *, today=None, thresholds=None) -> list[dict]:
    rows = []
    for distribution in distributions:
        regularity = calculate_regularity(distribution, today=today, thresholds=thresholds)
        if regularity.classification != "irregular":
            continue
        status = get_update_status(distribution, today=today, thresholds=thresholds)
        rows.append(
            {
                "distribution": distribution,
                "status": status,
                "display_status": display_status(distribution, status),
                "regularity": regularity,
            }
        )
    return sorted(
        rows,
        key=lambda row: (
            -row["regularity"].exceedance_count,
            -(row["regularity"].max_interval_days or 0),
            row["distribution"].client_title,
        ),
    )


def build_attention_queue_from_rows(rows, *, curator_code: str = "") -> list[dict]:
    result = []
    for row in rows:
        distribution = row["distribution"]
        status = row["status"]
        if curator_code and distribution.curator_code != curator_code:
            continue
        if status.color not in {"red", "orange"}:
            continue
        result.append(
            {
                **row,
                "priority": "SOS" if status.color == "red" else "Связаться",
                "priority_order": 0 if status.color == "red" else 1,
            }
        )
    return sorted(result, key=lambda row: (row["priority_order"], -(row["status"].days_without_update or 0), row["distribution"].client_title))


def build_irregular_rows_from_rows(rows) -> list[dict]:
    result = [row for row in rows if row["regularity"].classification == "irregular"]
    return sorted(
        result,
        key=lambda row: (
            -row["regularity"].exceedance_count,
            -(row["regularity"].max_interval_days or 0),
            row["distribution"].client_title,
        ),
    )


def sort_attention_rows(rows, sort_key):
    if not sort_key:
        return rows
    reverse = sort_key.startswith("-")
    key = sort_key[1:] if reverse else sort_key

    def value(row):
        distribution = row["distribution"]
        if key == "priority":
            return row["priority_order"]
        if key == "distr":
            return distribution.distr_no
        if key == "last_update":
            return row["status"].last_update_at or timezone.datetime.min
        if key == "days":
            return row["status"].days_without_update if row["status"].days_without_update is not None else -1
        if key == "curator":
            return distribution.curator_name or distribution.curator_code or ""
        if key == "contact":
            return distribution.contact_name or ""
        if key == "phone":
            return distribution.phone or ""
        if key == "email":
            return distribution.email or ""
        return distribution.client_title.lower()

    return sorted(rows, key=value, reverse=reverse)


def sort_irregular_rows(rows, sort_key):
    if not sort_key:
        return rows
    reverse = sort_key.startswith("-")
    key = sort_key[1:] if reverse else sort_key

    def value(row):
        distribution = row["distribution"]
        regularity = row["regularity"]
        if key == "distr":
            return distribution.distr_no
        if key == "curator":
            return distribution.curator_name or distribution.curator_code or ""
        if key == "status":
            return row["status"].color
        if key == "avg_interval":
            return regularity.average_interval_days or -1
        if key == "max_interval":
            return regularity.max_interval_days or -1
        if key == "exceedance":
            return regularity.exceedance_count
        return distribution.client_title.lower()

    return sorted(rows, key=value, reverse=reverse)


@login_required
def dashboard(request):
    today = timezone.localdate()
    now = timezone.localtime()
    thresholds = StatusThreshold.current()
    distributions_qs = scoped_current_distributions(request.user)
    scoped_curator = user_curator_account(request.user)
    scoped_curator_code = scoped_curator.code if scoped_curator else ""
    rows = build_distribution_rows(distributions_qs, params={}, apply_view=False)
    curators = available_curators_for_user(request.user, distributions_qs)
    available_curator_codes = {item["curator_code"] for item in curators}
    requested_curator_code = request.GET.get("attention_curator", "")
    if scoped_curator_code:
        selected_curator_code = scoped_curator_code
    elif requested_curator_code in available_curator_codes:
        selected_curator_code = requested_curator_code
    else:
        selected_curator_code = ""
    selected_rows = [
        row for row in rows if not selected_curator_code or row["distribution"].curator_code == selected_curator_code
    ]
    selected_distributions_qs = distributions_qs
    if selected_curator_code:
        selected_distributions_qs = selected_distributions_qs.filter(curator_code=selected_curator_code)
    total = len(selected_rows)
    color_counts = {"blue": 0, "green": 0, "yellow": 0, "orange": 0, "red": 0, "gray": 0}
    for row in selected_rows:
        distribution = row["distribution"]
        status = row["status"]
        color_counts[status.color] += 1
        if is_warning_acknowledged(distribution, status):
            color_counts["blue"] += 1

    rows_without_distr_no = selected_distributions_qs.filter(distr_no="", raw_distr_no="").count()
    rows_with_invalid_distr_no = selected_distributions_qs.filter(distr_no="").exclude(raw_distr_no="").count()
    duplicate_distr_no = len(
        list(
            selected_distributions_qs.exclude(distr_no="")
            .values("distr_no")
            .annotate(count=Count("id"))
            .filter(count__gt=1)
            .values_list("distr_no", flat=True)
        )
    )
    suspicious_distr_no = sum(
        1
        for distribution in selected_distributions_qs.exclude(distr_no="").filter(distr_no__regex=r"^\d{8,}$")
        if suspicious_distr_no_splits(distribution.distr_no)
    )
    unknown_curators = selected_distributions_qs.exclude(curator_code="").exclude(curator_code__in=KNOWN_CURATOR_CODES).count()
    without_xml = sum(1 for row in selected_rows if row["distribution"].distr_no and not row["has_xml"])
    bank_errors = sum(1 for row in selected_rows if row["bank_status"] == BankSnapshot.IntegrityStatus.WARNING)
    xml_without_client = selected_distributions_qs.filter(is_placeholder=True).count()
    attention_query = add_query(view="attention", curator=selected_curator_code)
    attention_sort = request.GET.get("attention_sort", "")
    irregular_sort = request.GET.get("irregular_sort", "")
    attention_queue = sort_attention_rows(build_attention_queue_from_rows(selected_rows), attention_sort)
    irregular_rows = sort_irregular_rows(build_irregular_rows_from_rows(selected_rows), irregular_sort)
    curator_filter_options = []
    if not scoped_curator_code:
        curator_filter_options.append(
            {
                "code": "",
                "label": "Все",
                "count": len(rows),
                "active": selected_curator_code == "",
                "href": reverse("dashboard"),
            }
        )
    for curator in curators:
        code = curator["curator_code"]
        curator_filter_options.append(
            {
                "code": code,
                "label": curator["curator_name"] or code,
                "count": sum(1 for row in rows if row["distribution"].curator_code == code),
                "active": selected_curator_code == code,
                "href": f"{reverse('dashboard')}?{add_query(attention_curator=code)}",
            }
        )

    dashboard_data = {
        "total_current": total,
        "updated_at": now,
        "last_excel_import": ImportBatch.objects.filter(import_type__in=[ImportBatch.ImportType.EXCEL_FULL, ImportBatch.ImportType.EXCEL_PARTIAL]).order_by("-started_at").first(),
        "last_xml_import": ImportBatch.objects.filter(import_type__in=[ImportBatch.ImportType.XML_SINGLE, ImportBatch.ImportType.XML_MULTIPLE, ImportBatch.ImportType.XML_FOLDER]).order_by("-started_at").first(),
        "regularity_cards": regularity_cards(color_counts, total, status_interval_labels(thresholds), curator_code=selected_curator_code),
        "attention_queue": attention_queue,
        "attention_curator": selected_curator_code,
        "curator_filter_options": curator_filter_options,
        "attention_sort": attention_sort,
        "attention_table_url": f"{reverse('distribution_list')}?{attention_query}",
        "irregular_rows": irregular_rows,
        "irregular_sort": irregular_sort,
        "irregular_table_url": f"{reverse('distribution_list')}?{add_query(view='irregular', curator=selected_curator_code)}",
        "regularity_settings": {
            "analysis_days": thresholds.regularity_analysis_days,
            "allowed_gap_days": thresholds.effective_regularity_allowed_gap_days,
            "exceedance_limit": thresholds.regularity_exceedance_limit,
        },
        "quality_cards": [
            {"title": "Без XML", "count": without_xml, "href": f"{reverse('distribution_list')}?{add_query(xml='no')}"},
            {"title": "Ошибки ИБ", "count": bank_errors, "href": f"{reverse('distribution_list')}?{add_query(bank='warning')}"},
            {"title": "XML без клиента", "count": xml_without_client, "href": reverse("review_issues")},
            {"title": "Без Distr no.", "count": rows_without_distr_no, "href": f"{reverse('review_issues')}?type=missing_distr_no"},
            {"title": "Некорректный номер", "count": rows_with_invalid_distr_no, "href": f"{reverse('review_issues')}?type=invalid_distr_no"},
            {"title": "Дубли номеров", "count": duplicate_distr_no, "href": f"{reverse('review_issues')}?type=duplicate_distr_no"},
            {"title": "Подозрительные номера", "count": suspicious_distr_no, "href": f"{reverse('review_issues')}?type=suspicious_distr_no"},
            {"title": "Неизвестный куратор", "count": unknown_curators, "href": f"{reverse('review_issues')}?type=unknown_curator"},
        ],
    }
    return render(request, "updates/dashboard.html", {"dashboard": dashboard_data, "curators": curators})


@login_required
def dashboard_search_suggestions(request):
    query = request.GET.get("q", "").strip()
    if len(query) < 2:
        return JsonResponse({"results": []})

    thresholds = StatusThreshold.current()
    scope = request.GET.get("scope", "current")
    source_queryset = scoped_archived_distributions(request.user) if scope == "archive" else scoped_current_distributions(request.user)
    queryset = (
        source_queryset
        .filter(
            models.Q(client_title__icontains=query)
            | models.Q(distr_no__icontains=query)
            | models.Q(raw_distr_no__icontains=query)
            | models.Q(contact_name__icontains=query)
            | models.Q(phone__icontains=query)
            | models.Q(email__icontains=query)
        )
        .order_by("client_title", "distr_no", "id")[:8]
    )
    results = []
    for distribution in queryset:
        title = distribution.client_title or "Без названия"
        status = get_update_status(distribution, thresholds=thresholds)
        status_display = display_status(distribution, status)
        detail_parts = []
        if distribution.distr_no:
            detail_parts.append(f"Distr no. {distribution.distr_no}")
        if distribution.contact_name:
            detail_parts.append(distribution.contact_name)
        results.append(
            {
                "label": title,
                "detail": " · ".join(detail_parts),
                "query": title,
                "status_label": status_display["label"],
                "status_color": status_display["color"],
                "url": reverse("distribution_detail", args=[distribution.pk]),
            }
        )
    return JsonResponse({"results": results})


@login_required
def distribution_list(request):
    distributions_qs = scoped_current_distributions(request.user)
    base_rows = build_distribution_rows(distributions_qs, request, apply_view=False)
    view_counts = distribution_view_counts_from_rows(base_rows)
    rows = filter_rows_by_view(base_rows, request.GET.get("view", ""))
    rows = sort_rows(rows, request.GET.get("sort", "client"))
    paginator = Paginator(rows, 25)
    page = paginator.get_page(request.GET.get("page"))
    curators = available_curators_for_user(request.user, distributions_qs)
    return render(
        request,
        "updates/distribution_list.html",
        {
            "page": page,
            "total_found": len(rows),
            "curators": curators,
            "filters": request.GET,
            "active_filter_chips": active_filter_chips(request, curators),
            "additional_filter_count": additional_filter_count(request),
            "view_tabs": [
                {"key": "", "label": "Все", "count": view_counts["all"], "href": query_with_params(request, view=""), "active": request.GET.get("view", "") == ""},
                {"key": "attention", "label": "Требуют внимания", "count": view_counts["attention"], "href": query_with_params(request, view="attention"), "active": request.GET.get("view", "") == "attention"},
                {"key": "irregular", "label": "Нерегулярные", "count": view_counts["irregular"], "href": query_with_params(request, view="irregular"), "active": request.GET.get("view", "") == "irregular"},
                {"key": "without_xml", "label": "Без XML", "count": view_counts["without_xml"], "href": query_with_params(request, view="without_xml"), "active": request.GET.get("view", "") == "without_xml"},
            ],
            "communication_status_choices": COMMUNICATION_STATUS_CHOICES,
        },
    )


@login_required
def distribution_create(request):
    form = ClientDistributionForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        distribution = save_client_distribution_form(form, user=request.user)
        messages.success(request, "Клиентская запись создана.")
        return redirect("distribution_detail", pk=distribution.pk)
    return render(request, "updates/distribution_edit.html", {"form": form, "distribution": None, "is_create": True})


def xlsx_datetime(value):
    if value is None:
        return None
    if timezone.is_aware(value):
        return timezone.localtime(value).replace(tzinfo=None)
    return value


def split_contact_values(value: str) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in re.split(r"[;,]+", value) if item.strip()]


def email_items(value: str) -> list[dict]:
    items = []
    for item in split_contact_values(value):
        is_email = re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", item) is not None
        items.append({"value": item, "is_email": is_email})
    return items


def latest_template_version(template: EmailTemplate, user=None) -> EmailTemplateVersion:
    version = template.versions.order_by("-version_number").first()
    if version is None:
        raise ValidationError("У шаблона нет опубликованной версии.")
    return version


def latest_digest_version(digest: UpdateDigest | None, user=None):
    if digest is None:
        return None
    version = digest.versions.order_by("-version_number").first()
    if version is None:
        raise ValidationError("У обзора обновлений нет опубликованной версии.")
    return version


def can_manage_email_templates(user) -> bool:
    return bool(user.is_authenticated and (user.is_superuser or user.has_perm("updates.manage_email_templates")))


def require_email_template_manager(user) -> bool:
    if can_manage_email_templates(user):
        return True
    raise PermissionDenied("Нет доступа к управлению шаблонами писем.")


TEMPLATE_VARIABLE_INFO = [
    {
        "name": "Клиент",
        "variable": "client_name",
        "description": "Название клиента из карточки.",
        "example": "Baltikons SIA",
    },
    {
        "name": "Distr no.",
        "variable": "distribution_no",
        "description": "Номер сопровождаемого дистрибутива.",
        "example": "1445",
    },
    {
        "name": "Папка RECEIVE",
        "variable": "receive_path",
        "description": "Путь, куда клиенту нужно скопировать файлы .ANS.",
        "example": r"C:\Baltikon\RECEIVE",
    },
    {
        "name": "Путь установки",
        "variable": "installation_path",
        "description": "Подтвержденный путь установки для конкретного Distr no.",
        "example": r"C:\Baltikon",
    },
    {
        "name": "Последнее обновление",
        "variable": "last_update_date",
        "description": "Дата последнего корректного обновления.",
        "example": "20.07.2026",
    },
    {
        "name": "Дней прошло",
        "variable": "days_since_update",
        "description": "Количество дней без обновления.",
        "example": "78",
    },
    {
        "name": "Куратор",
        "variable": "curator_name",
        "description": "Имя ответственного куратора.",
        "example": "Tatjana",
    },
    {
        "name": "E-mail куратора",
        "variable": "curator_email",
        "description": "Рабочий e-mail куратора.",
        "example": "curator@example.lv",
    },
    {
        "name": "Телефон куратора",
        "variable": "curator_phone",
        "description": "Рабочий телефон куратора.",
        "example": "+371 20000000",
    },
    {
        "name": "Должность",
        "variable": "curator_position",
        "description": "Должность куратора для подписи.",
        "example": "консультант",
    },
    {
        "name": "Подпись",
        "variable": "curator_signature",
        "description": "Готовая подпись куратора.",
        "example": "С уважением, Tatjana",
    },
    {
        "name": "Обзор обновлений",
        "variable": "latest_update_digest",
        "description": "Выбранный опубликованный обзор обновлений.",
        "example": "Краткий обзор изменений",
    },
    {
        "name": "Комплект",
        "variable": "package_title",
        "description": "Название выбранного комплекта пополнения.",
        "example": "Комплект 06.07",
    },
    {
        "name": "Дата комплекта",
        "variable": "package_date",
        "description": "Дата актуальности комплекта.",
        "example": "06.07.2026",
    },
]


SYNTHETIC_TEMPLATE_CONTEXT = {
    "client_name": "Тестовый клиент",
    "distribution_no": "1445",
    "installation_path": r"C:\Baltikon",
    "last_update_date": "20.07.2026",
    "days_since_update": "78",
    "curator_name": "Куратор",
    "curator_email": "curator@example.lv",
    "curator_phone": "+371 20000000",
    "curator_position": "консультант",
    "curator_signature": "С уважением, Куратор",
    "latest_update_digest": "<p>Краткий обзор обновлений.</p>",
    "package_title": "Комплект пополнения",
    "package_date": "06.07.2026",
    "receive_path": r"C:\Baltikon\RECEIVE",
}


def template_used_variables(*texts: str) -> list[str]:
    found = set()
    for text in texts:
        for variable in re.findall(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}", text or ""):
            if variable in ALLOWED_TEMPLATE_VARIABLES:
                found.add(variable)
    return sorted(found)


def render_template_preview_payload(template: EmailTemplate) -> dict:
    subject = render_template_text(template.subject, SYNTHETIC_TEMPLATE_CONTEXT, html=False)
    html_body = render_template_text(template.html_body, SYNTHETIC_TEMPLATE_CONTEXT, html=True)
    text_body = render_template_text(template.text_body or html_body, SYNTHETIC_TEMPLATE_CONTEXT, html=False)
    return {"subject": subject, "html": html_body, "text": text_body}


def template_content_matches_version(template: EmailTemplate, version: EmailTemplateVersion | None) -> bool:
    if version is None:
        return False
    return (
        template.subject == version.subject
        and template.html_body == version.html_body
        and template.text_body == version.text_body
    )


def template_version_changes(template: EmailTemplate, version: EmailTemplateVersion | None) -> list[dict]:
    if version is None:
        return [{"field": "Все поля", "summary": "Это первая опубликованная версия шаблона."}]
    fields = [
        ("Тема", version.subject, template.subject),
        ("HTML", version.html_body, template.html_body),
        ("Текст", version.text_body, template.text_body),
    ]
    changes = []
    for label, old, new in fields:
        if old != new:
            diff = list(difflib.unified_diff(
                (old or "").splitlines(),
                (new or "").splitlines(),
                fromfile="предыдущая версия",
                tofile="черновик",
                lineterm="",
            ))
            changes.append({"field": label, "summary": "\n".join(diff[:80])})
    return changes


def publish_email_template_version(template_id: int, user) -> EmailTemplateVersion:
    with transaction.atomic():
        template = EmailTemplate.objects.select_for_update().get(pk=template_id)
        validate_template_variables(template.subject, template.html_body, template.text_body)
        latest = template.versions.order_by("-version_number").first()
        if template_content_matches_version(template, latest):
            raise ValidationError("Черновик полностью совпадает с текущей опубликованной версией.")
        return template.create_version(created_by=user)


def can_manage_update_digests(user) -> bool:
    return bool(user.is_authenticated and (user.is_superuser or user.has_perm("updates.manage_update_digests")))


def require_update_digest_manager(user) -> bool:
    if can_manage_update_digests(user):
        return True
    raise PermissionDenied("Нет доступа к управлению обзорами обновлений.")


def update_digest_status_label(status: str) -> str:
    if status == UpdateDigest.DigestStatus.ACTIVE:
        return "Готов к использованию"
    return dict(UpdateDigest.DigestStatus.choices).get(status, status)


def digest_content_matches_version(digest: UpdateDigest, version: UpdateDigestVersion | None) -> bool:
    if version is None:
        return False
    return (
        digest.title == version.title
        and digest.update_period == version.update_period
        and digest.html_body == version.html_body
        and digest.text_body == version.text_body
    )


def digest_version_changes(digest: UpdateDigest, version: UpdateDigestVersion | None) -> list[dict]:
    if version is None:
        return [{"field": "Все поля", "summary": "Это первая опубликованная версия обзора."}]
    fields = [
        ("Заголовок", version.title, digest.title),
        ("Период", version.update_period, digest.update_period),
        ("HTML", version.html_body, digest.html_body),
        ("Текст", version.text_body, digest.text_body),
    ]
    changes = []
    for label, old, new in fields:
        if old != new:
            diff = list(difflib.unified_diff(
                (old or "").splitlines(),
                (new or "").splitlines(),
                fromfile="предыдущая версия",
                tofile="черновик",
                lineterm="",
            ))
            changes.append({"field": label, "summary": "\n".join(diff[:80])})
    return changes


def publish_update_digest_version(digest_id: int, user) -> UpdateDigestVersion:
    with transaction.atomic():
        digest = UpdateDigest.objects.select_for_update().get(pk=digest_id)
        latest = digest.versions.order_by("-version_number").first()
        if digest_content_matches_version(digest, latest):
            raise ValidationError("Черновик полностью совпадает с текущей опубликованной версией.")
        return digest.create_version(created_by=user)


@login_required
@user_passes_test(require_email_template_manager)
def email_template_list(request):
    templates = (
        EmailTemplate.objects.annotate(version_count=Count("versions"))
        .prefetch_related("versions")
        .order_by("kind", "name")
    )
    rows = []
    for template in templates:
        latest = template.versions.order_by("-version_number").first()
        rows.append(
            {
                "template": template,
                "latest": latest,
                "available": template.is_active and latest is not None,
                "version_count": template.version_count,
            }
        )
    return render(request, "updates/email_template_list.html", {"rows": rows})


@login_required
@user_passes_test(require_email_template_manager)
def email_template_create(request):
    form = EmailTemplateDraftForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        template = form.save(commit=False)
        template.created_by = request.user
        template.save()
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.TEMPLATE_CHANGED,
            title="Сохранен черновик шаблона письма",
            metadata={"template_id": template.pk, "operation": "draft_created"},
        )
        messages.success(request, "Черновик шаблона сохранен. Чтобы он стал доступен для писем, опубликуйте версию.")
        return redirect("email_template_detail", pk=template.pk)
    return render(
        request,
        "updates/email_template_form.html",
        {
            "form": form,
            "template": None,
            "variables": TEMPLATE_VARIABLE_INFO,
            "preview": None,
            "preview_context": SYNTHETIC_TEMPLATE_CONTEXT,
            "used_variables": [],
            "changes": [],
            "latest_version": None,
        },
    )


@login_required
@user_passes_test(require_email_template_manager)
def email_template_detail(request, pk):
    template = get_object_or_404(EmailTemplate.objects.prefetch_related("versions"), pk=pk)
    latest_version = template.versions.order_by("-version_number").first()
    preview = None
    changes = template_version_changes(template, latest_version)
    used_variables = template_used_variables(template.subject, template.html_body, template.text_body)

    if request.method == "POST":
        action = request.POST.get("template_action", "save")
        if action == "publish":
            try:
                preview = render_template_preview_payload(template)
                version = publish_email_template_version(template.pk, request.user)
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
            else:
                log_user_action(
                    actor=request.user,
                    action_type=UserActionLog.ActionType.TEMPLATE_CHANGED,
                    title="Опубликована версия шаблона письма",
                    metadata={"template_id": template.pk, "version_id": version.pk, "version_number": version.version_number},
                )
                messages.success(request, f"Опубликована версия {version.version_number}.")
                return redirect("email_template_detail", pk=template.pk)
            form = EmailTemplateDraftForm(instance=template)
        else:
            form = EmailTemplateDraftForm(request.POST, instance=template)
            if form.is_valid():
                form.save()
                log_user_action(
                    actor=request.user,
                    action_type=UserActionLog.ActionType.TEMPLATE_CHANGED,
                    title="Сохранен черновик шаблона письма",
                    metadata={"template_id": template.pk, "operation": "draft_saved"},
                )
                messages.success(request, "Черновик сохранен. Опубликованные версии и уже подготовленные письма не изменились.")
                return redirect("email_template_detail", pk=template.pk)
    else:
        form = EmailTemplateDraftForm(instance=template)

    try:
        preview = preview or render_template_preview_payload(template)
    except ValidationError:
        preview = None
    template.refresh_from_db()
    latest_version = template.versions.order_by("-version_number").first()
    changes = template_version_changes(template, latest_version)
    used_variables = template_used_variables(template.subject, template.html_body, template.text_body)
    return render(
        request,
        "updates/email_template_form.html",
        {
            "form": form,
            "template": template,
            "variables": TEMPLATE_VARIABLE_INFO,
            "preview": preview,
            "preview_context": SYNTHETIC_TEMPLATE_CONTEXT,
            "used_variables": used_variables,
            "changes": changes,
            "latest_version": latest_version,
            "versions": template.versions.order_by("-version_number"),
        },
    )


@login_required
@user_passes_test(require_email_template_manager)
def email_template_version_detail(request, pk, version_number):
    template = get_object_or_404(EmailTemplate, pk=pk)
    version = get_object_or_404(EmailTemplateVersion, template=template, version_number=version_number)
    latest = template.versions.order_by("-version_number").first()
    return render(
        request,
        "updates/email_template_version_detail.html",
        {
            "template": template,
            "version": version,
            "is_latest": latest and latest.pk == version.pk,
        },
    )


@login_required
@user_passes_test(require_email_template_manager)
@require_POST
def email_template_use_version_as_draft(request, pk, version_number):
    template = get_object_or_404(EmailTemplate, pk=pk)
    version = get_object_or_404(EmailTemplateVersion, template=template, version_number=version_number)
    template.subject = version.subject
    template.html_body = version.html_body
    template.text_body = version.text_body
    template.save(update_fields=["subject", "html_body", "text_body", "updated_at"])
    log_user_action(
        actor=request.user,
        action_type=UserActionLog.ActionType.TEMPLATE_CHANGED,
        title="Черновик шаблона создан из опубликованной версии",
        metadata={"template_id": template.pk, "version_id": version.pk, "version_number": version.version_number},
    )
    messages.success(request, f"Черновик обновлен содержимым версии {version.version_number}.")
    return redirect("email_template_detail", pk=template.pk)


@login_required
@user_passes_test(require_update_digest_manager)
def update_digest_list(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    digests = UpdateDigest.objects.annotate(version_count=Count("versions")).prefetch_related("versions").order_by("-updated_at", "title")
    if query:
        digests = digests.filter(models.Q(title__icontains=query) | models.Q(update_period__icontains=query) | models.Q(html_body__icontains=query) | models.Q(text_body__icontains=query))
    if status in dict(UpdateDigest.DigestStatus.choices):
        digests = digests.filter(status=status)
    rows = []
    for digest in digests:
        latest = digest.versions.order_by("-version_number").first()
        rows.append(
            {
                "digest": digest,
                "latest": latest,
                "available": digest.status == UpdateDigest.DigestStatus.ACTIVE and latest is not None,
                "version_count": digest.version_count,
                "status_label": update_digest_status_label(digest.status),
            }
        )
    status_choices = [(value, update_digest_status_label(value)) for value, _label in UpdateDigest.DigestStatus.choices]
    return render(
        request,
        "updates/update_digest_list.html",
        {
            "rows": rows,
            "query": query,
            "status": status,
            "status_choices": status_choices,
        },
    )


@login_required
@user_passes_test(require_update_digest_manager)
def update_digest_create(request):
    form = UpdateDigestDraftForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        digest = form.save(commit=False)
        digest.created_by = request.user
        digest.save()
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.DIGEST_CHANGED,
            title="Сохранен черновик обзора обновлений",
            metadata={"digest_id": digest.pk, "operation": "draft_created"},
        )
        messages.success(request, "Черновик обзора сохранен. Чтобы он стал доступен для писем, отметьте его как готовый к использованию и опубликуйте версию.")
        return redirect("update_digest_detail", pk=digest.pk)
    return render(
        request,
        "updates/update_digest_form.html",
        {
            "form": form,
            "digest": None,
            "preview": None,
            "changes": [],
            "latest_version": None,
            "status_label": "",
        },
    )


@login_required
@user_passes_test(require_update_digest_manager)
def update_digest_detail(request, pk):
    digest = get_object_or_404(UpdateDigest.objects.prefetch_related("versions"), pk=pk)
    latest_version = digest.versions.order_by("-version_number").first()
    preview = {"html": sanitize_html(digest.html_body), "text": digest.text_body, "future_version": 1 if latest_version is None else latest_version.version_number + 1}
    changes = digest_version_changes(digest, latest_version)

    if request.method == "POST":
        action = request.POST.get("digest_action", "save")
        if action == "publish":
            try:
                version = publish_update_digest_version(digest.pk, request.user)
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
            else:
                log_user_action(
                    actor=request.user,
                    action_type=UserActionLog.ActionType.DIGEST_CHANGED,
                    title="Опубликована версия обзора обновлений",
                    metadata={"digest_id": digest.pk, "version_id": version.pk, "version_number": version.version_number},
                )
                messages.success(request, f"Опубликована версия {version.version_number} от {timezone.localtime(version.created_at).strftime('%d.%m.%Y %H:%M')}.")
                return redirect("update_digest_detail", pk=digest.pk)
            form = UpdateDigestDraftForm(instance=digest)
        else:
            form = UpdateDigestDraftForm(request.POST, instance=digest)
            if form.is_valid():
                form.save()
                log_user_action(
                    actor=request.user,
                    action_type=UserActionLog.ActionType.DIGEST_CHANGED,
                    title="Сохранен черновик обзора обновлений",
                    metadata={"digest_id": digest.pk, "operation": "draft_saved", "status": form.cleaned_data.get("status")},
                )
                messages.success(request, "Черновик обзора сохранен. Опубликованные версии и уже подготовленные письма не изменились.")
                return redirect("update_digest_detail", pk=digest.pk)
    else:
        form = UpdateDigestDraftForm(instance=digest)

    digest.refresh_from_db()
    latest_version = digest.versions.order_by("-version_number").first()
    preview = {"html": sanitize_html(digest.html_body), "text": digest.text_body, "future_version": 1 if latest_version is None else latest_version.version_number + 1}
    changes = digest_version_changes(digest, latest_version)
    return render(
        request,
        "updates/update_digest_form.html",
        {
            "form": form,
            "digest": digest,
            "preview": preview,
            "changes": changes,
            "latest_version": latest_version,
            "versions": digest.versions.order_by("-version_number"),
            "status_label": update_digest_status_label(digest.status),
        },
    )


@login_required
@user_passes_test(require_update_digest_manager)
def update_digest_version_detail(request, pk, version_number):
    digest = get_object_or_404(UpdateDigest, pk=pk)
    version = get_object_or_404(UpdateDigestVersion, digest=digest, version_number=version_number)
    latest = digest.versions.order_by("-version_number").first()
    return render(
        request,
        "updates/update_digest_version_detail.html",
        {
            "digest": digest,
            "version": version,
            "is_latest": latest and latest.pk == version.pk,
        },
    )


@login_required
@user_passes_test(require_update_digest_manager)
@require_POST
def update_digest_use_version_as_draft(request, pk, version_number):
    digest = get_object_or_404(UpdateDigest, pk=pk)
    version = get_object_or_404(UpdateDigestVersion, digest=digest, version_number=version_number)
    digest.title = version.title
    digest.update_period = version.update_period
    digest.html_body = version.html_body
    digest.text_body = version.text_body
    digest.save(update_fields=["title", "update_period", "html_body", "text_body", "updated_at"])
    log_user_action(
        actor=request.user,
        action_type=UserActionLog.ActionType.DIGEST_CHANGED,
        title="Черновик обзора создан из опубликованной версии",
        metadata={"digest_id": digest.pk, "version_id": version.pk, "version_number": version.version_number},
    )
    messages.success(request, f"Черновик обновлен содержимым версии {version.version_number}.")
    return redirect("update_digest_detail", pk=digest.pk)


def communication_distribution_ids_from_request(request) -> list[int]:
    bulk_ids = communication_bulk_distribution_ids_from_request(request)
    if bulk_ids is not None:
        return bulk_ids
    values = request.POST.getlist("distribution_ids") or request.GET.getlist("distribution")
    if not values and request.GET.get("distributions"):
        values = request.GET.get("distributions", "").split(",")
    if not values and request.POST.get("distributions"):
        values = request.POST.get("distributions", "").split(",")
    ids = []
    for value in values:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    return ids


def communication_bulk_distribution_ids_from_request(request) -> list[int] | None:
    if request.method != "POST":
        return None
    mode = request.POST.get("selection_mode", "").strip()
    if mode not in {"filtered_all", "status"}:
        return None

    params = QueryDict(request.POST.get("selection_query", ""), mutable=True)
    params.pop("page", None)
    params.pop("sort", None)
    rows = build_distribution_rows(scoped_current_distributions(request.user), params=params)
    if mode == "status":
        status = request.POST.get("selection_status", "").strip()
        allowed = {item["value"] for item in COMMUNICATION_STATUS_CHOICES}
        if status not in allowed:
            return []
        rows = [row for row in rows if row["display_status"]["color"] == status]

    selected = [row["distribution"].pk for row in rows if row["has_valid_email"]]
    skipped = len(rows) - len(selected)
    request._communication_bulk_selection = {
        "mode": mode,
        "selected": len(selected),
        "skipped": skipped,
        "total": len(rows),
    }
    return selected


def can_prepare_emails(user) -> bool:
    return bool(user.is_authenticated and (user.is_staff or user.is_superuser or user.has_perm("updates.prepare_email")))


def ensure_user_can_prepare_email(user) -> None:
    if not can_prepare_emails(user):
        raise PermissionDenied("Нет права на подготовку писем.")


def ensure_user_can_access_email(user, email: OutgoingEmail) -> None:
    if user.is_staff or user.is_superuser:
        return
    if email.created_by_id != user.id:
        raise PermissionDenied("Нет доступа к этому письму.")
    ensure_user_can_access_distribution(user, email.distribution)


def ensure_user_can_access_batch(user, batch: EmailPreparationBatch) -> None:
    if user.is_staff or user.is_superuser:
        return
    if batch.created_by_id != user.id:
        raise PermissionDenied("Нет доступа к этой подготовке писем.")
    for email in batch.emails.select_related("distribution"):
        ensure_user_can_access_email(user, email)


@login_required
def communication_prepare(request):
    ensure_user_can_prepare_email(request.user)
    distribution_ids = communication_distribution_ids_from_request(request)
    bulk_selection = getattr(request, "_communication_bulk_selection", None)
    if not distribution_ids and bulk_selection:
        messages.warning(
            request,
            f"Для подготовки выбрано записей с корректным e-mail: {bulk_selection['selected']}. "
            f"Пропущено без пригодного e-mail: {bulk_selection['skipped']}.",
        )
        return redirect("distribution_list")
    distributions = list(accessible_distributions_for_user(request.user, distribution_ids))
    inaccessible_count = max(len(set(distribution_ids)) - len({item.pk for item in distributions}), 0)
    if not distribution_ids:
        messages.error(request, "Выберите клиентов для подготовки письма.")
        return redirect("distribution_list")
    if not distributions:
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.EMAIL_FAILED,
            title="Подготовка письма заблокирована",
            description="Нет доступных клиентских записей для выбранных идентификаторов.",
        )
        messages.error(request, "Нет доступных клиентов для подготовки письма.")
        return redirect("distribution_list")
    if bulk_selection:
        messages.info(
            request,
            f"Для подготовки выбрано записей с корректным e-mail: {bulk_selection['selected']}. "
            f"Пропущено без пригодного e-mail: {bulk_selection['skipped']}.",
        )

    address_rows = []
    email_choices = []
    invalid_fragments = []
    recommended_counts = defaultdict(int)
    for distribution in distributions:
        parsed = parse_email_addresses(distribution.email)
        recommendation, reason = recommended_template_kind(distribution)
        recommended_counts[recommendation] += 1
        row_choices = []
        for address in parsed["valid"]:
            token = f"{distribution.pk}:{address}"
            email_choices.append({"value": token, "label": address})
            row_choices.append({"token": token, "address": address})
        for item in parsed["invalid"]:
            invalid_fragments.append({"distribution": distribution, "value": item})
        address_rows.append(
            {
                "distribution": distribution,
                "valid": row_choices,
                "invalid": parsed["invalid"],
                "recommendation": recommendation,
                "recommendation_reason": reason,
            }
        )

    initial_template_kind = max(recommended_counts, key=recommended_counts.get) if recommended_counts else EmailTemplate.TemplateKind.SOFT_REMINDER
    initial_template = EmailTemplate.objects.filter(is_active=True, kind=initial_template_kind, versions__isnull=False).distinct().order_by("name").first()
    if initial_template is None:
        initial_template = EmailTemplate.objects.filter(is_active=True, versions__isnull=False).distinct().order_by("kind", "name").first()
    initial_channel = EmailChannel.objects.filter(is_active=True).order_by("name").first()
    initial_digest = UpdateDigest.objects.filter(status=UpdateDigest.DigestStatus.ACTIVE, versions__isnull=False).distinct().order_by("-updated_at").first()
    initial_package = active_email_package()
    if initial_template is None or initial_template.kind != EmailTemplate.TemplateKind.MANUAL_UPDATE:
        initial_package = None

    if request.method == "POST" and request.POST.get("prepare_action") == "create":
        form = EmailPreparationForm(request.POST, email_choices=email_choices, user=request.user)
        selected_email_tokens = set(request.POST.getlist("selected_emails"))
        if form.is_valid():
            prepare_token = form.cleaned_data.get("prepare_token", "")
            prepare_tokens = request.session.setdefault("email_prepare_tokens", {})
            existing_batch_id = prepare_tokens.get(prepare_token) if prepare_token else None
            if existing_batch_id and EmailPreparationBatch.objects.filter(pk=existing_batch_id, created_by=request.user).exists():
                messages.info(request, "Эта подготовка уже создана. Открыт существующий предпросмотр.")
                return redirect("communication_preview_batch", batch_id=existing_batch_id)
            selected_tokens = form.cleaned_data["selected_emails"]
            token_map = {f"{distribution.pk}:{address}": (distribution, address) for distribution in distributions for address in parse_email_addresses(distribution.email)["valid"]}
            selected_pairs = [token_map[token] for token in selected_tokens if token in token_map]
            manual_template = form.cleaned_data["template"].kind == EmailTemplate.TemplateKind.MANUAL_UPDATE
            early_manual = [
                distribution
                for distribution, _address in selected_pairs
                if (get_update_status(distribution).days_without_update or 0) < 90
            ]
            if manual_template and early_manual and not form.cleaned_data.get("manual_update_reason"):
                form.add_error("manual_update_reason", "Для выбора файлового шаблона раньше 90 дней укажите причину.")
            else:
                try:
                    template_version = latest_template_version(form.cleaned_data["template"], request.user)
                    digest_version = latest_digest_version(form.cleaned_data.get("digest"), request.user)
                except ValidationError as exc:
                    form.add_error(None, exc)
                else:
                    batch = EmailPreparationBatch.objects.create(created_by=request.user, note=f"Подготовлено писем: {len(selected_pairs)}")
                    created_emails = []
                    for distribution, address in selected_pairs:
                        email = create_email_draft(
                            distribution=distribution,
                            recipient_email=address,
                            template_version=template_version,
                            digest_version=digest_version,
                            channel=form.cleaned_data["channel"],
                            created_by=request.user,
                            preparation_batch=batch,
                            package=form.cleaned_data.get("package"),
                        )
                        created_emails.append(email)
                        log_user_action(
                            actor=request.user,
                            action_type=UserActionLog.ActionType.EMAIL_DRAFT_CREATED,
                            title="Создан черновик письма",
                            distribution=distribution,
                            metadata={"email_id": email.pk, "batch_id": batch.pk},
                        )
                    log_user_action(
                        actor=request.user,
                        action_type=UserActionLog.ActionType.EMAIL_DRAFT_CREATED,
                        title="Начата подготовка писем",
                        description=f"Создано черновиков: {len(created_emails)}",
                        metadata={"batch_id": batch.pk, "count": len(created_emails)},
                    )
                    messages.success(request, f"Черновики подготовлены: {len(created_emails)}.")
                    if prepare_token:
                        prepare_tokens[prepare_token] = batch.pk
                        request.session["email_prepare_tokens"] = prepare_tokens
                        request.session.modified = True
                    return redirect("communication_preview_batch", batch_id=batch.pk)
        if form.errors:
            log_user_action(
                actor=request.user,
                action_type=UserActionLog.ActionType.EMAIL_FAILED,
                title="Подготовка письма заблокирована",
                description="Форма подготовки содержит ошибки.",
                metadata={"error_fields": list(form.errors.keys())},
            )
    else:
        initial = {
            "prepare_token": uuid4().hex,
            "distributions": ",".join(str(item.pk) for item in distributions),
            "selected_emails": [item["value"] for item in email_choices],
            "template": initial_template.pk if initial_template else None,
            "channel": initial_channel.pk if initial_channel else None,
            "digest": initial_digest.pk if initial_digest else None,
            "package": initial_package.pk if initial_package else None,
        }
        form = EmailPreparationForm(initial=initial, email_choices=email_choices, user=request.user)
        selected_email_tokens = {item["value"] for item in email_choices}

    return render(
        request,
        "updates/communication_prepare.html",
        {
            "form": form,
            "distributions": distributions,
            "address_rows": address_rows,
            "invalid_fragments": invalid_fragments,
            "inaccessible_count": inaccessible_count,
            "email_choices_count": len(email_choices),
            "selected_email_tokens": selected_email_tokens,
            "from_name": settings.EMAIL_FROM_NAME,
            "from_email": settings.EMAIL_FROM_ADDRESS,
            "reply_to": settings.EMAIL_REPLY_TO,
            "active_package": initial_package,
        },
    )


@login_required
def communication_preview_batch(request, batch_id):
    ensure_user_can_prepare_email(request.user)
    batch = get_object_or_404(EmailPreparationBatch, pk=batch_id)
    ensure_user_can_access_batch(request.user, batch)
    emails = list(batch.emails.select_related("distribution", "channel", "template_version__template", "digest_version__digest", "package").order_by("distribution__client_title", "recipient_email"))
    for email in emails:
        if email.status == OutgoingEmail.Status.DRAFT:
            email.transition_to(OutgoingEmail.Status.PREVIEWED, actor=request.user)
            log_user_action(
                actor=request.user,
                action_type=UserActionLog.ActionType.EMAIL_PREVIEWED,
                title="Открыт предпросмотр письма",
                distribution=email.distribution,
                metadata={"email_id": email.pk, "batch_id": batch.pk},
            )
    emails = list(batch.emails.select_related("distribution", "channel", "template_version__template", "digest_version__digest", "package").order_by("distribution__client_title", "recipient_email"))
    status_counts = defaultdict(int)
    for email in emails:
        status_counts[email.status] += 1
    active_emails = [email for email in emails if email.status != OutgoingEmail.Status.CANCELLED]
    distinct_template_versions = {email.template_version_id for email in active_emails if email.template_version_id}
    distinct_digest_versions = {email.digest_version_id for email in active_emails if email.digest_version_id}
    distinct_packages = {email.package_id for email in active_emails if email.package_id}
    batch_summary = {
        "draft_count": status_counts[OutgoingEmail.Status.DRAFT],
        "previewed_count": status_counts[OutgoingEmail.Status.PREVIEWED],
        "confirmed_count": status_counts[OutgoingEmail.Status.CONFIRMED],
        "queued_count": status_counts[OutgoingEmail.Status.QUEUED],
        "sending_count": status_counts[OutgoingEmail.Status.SENDING],
        "submitted_count": status_counts[OutgoingEmail.Status.SUBMITTED],
        "delivered_count": status_counts[OutgoingEmail.Status.DELIVERED],
        "temporary_failed_count": status_counts[OutgoingEmail.Status.TEMPORARY_FAILED],
        "permanent_failed_count": status_counts[OutgoingEmail.Status.PERMANENT_FAILED],
        "held_count": status_counts[OutgoingEmail.Status.HELD],
        "cancelled_count": status_counts[OutgoingEmail.Status.CANCELLED],
        "queueable_count": status_counts[OutgoingEmail.Status.CONFIRMED],
        "confirmable_count": status_counts[OutgoingEmail.Status.PREVIEWED],
        "active_count": len(active_emails),
        "recipient_count": len({email.recipient_email for email in active_emails}),
        "attachment_count": sum(1 for email in active_emails if email.package_id),
        "template_version_count": len(distinct_template_versions),
        "digest_version_count": len(distinct_digest_versions),
        "package_count": len(distinct_packages),
        "is_uniform": len(distinct_template_versions) <= 1 and len(distinct_digest_versions) <= 1 and len(distinct_packages) <= 1,
    }
    mail_state = get_mail_sending_state()
    return render(
        request,
        "updates/communication_preview.html",
        {
            "batch": batch,
            "emails": [{"email": email, "fingerprint": preview_fingerprint(email)} for email in emails],
            "total_emails": len(emails),
            "batch_summary": batch_summary,
            "can_queue_emails": request.user.is_superuser or request.user.has_perm("updates.queue_test_email"),
            "can_hold_emails": can_hold_email(request.user),
            "can_resume_emails": can_resume_held_email(request.user),
            "mail_backend_mode": mail_state.backend_mode,
            "mail_sending_enabled": mail_state.sending_enabled,
            "mail_emergency_stop": mail_state.emergency_stop,
        },
    )


@login_required
def communication_edit_email(request, pk):
    ensure_user_can_prepare_email(request.user)
    email = get_object_or_404(OutgoingEmail.objects.select_related("distribution", "preparation_batch"), pk=pk)
    ensure_user_can_access_email(request.user, email)
    if email.status in OutgoingEmail.LOCKED_STATUSES:
        messages.error(request, "Подтвержденный снимок письма нельзя изменить.")
        return redirect("communication_preview_batch", batch_id=email.preparation_batch_id)
    if not request.user.is_staff and not request.user.is_superuser and email.created_by_id != request.user.id:
        raise PermissionDenied("Нет доступа к этому черновику.")
    form = OutgoingEmailEditForm(request.POST or None, instance=email)
    if request.method == "POST" and form.is_valid():
        email = form.save(commit=False)
        if email.status == OutgoingEmail.Status.PREVIEWED:
            email.status = OutgoingEmail.Status.DRAFT
            email.previewed_at = None
        email.html_body_snapshot = sanitize_html(email.html_body_snapshot)
        email.save()
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.EMAIL_DRAFT_CREATED,
            title="Изменен индивидуальный текст письма",
            distribution=email.distribution,
            metadata={"email_id": email.pk, "batch_id": email.preparation_batch_id},
        )
        messages.success(request, "Черновик изменен. Перед подтверждением откройте свежий предпросмотр.")
        return redirect("communication_preview_batch", batch_id=email.preparation_batch_id)
    return render(request, "updates/communication_edit_email.html", {"form": form, "email": email})


@login_required
@require_POST
def communication_confirm_batch(request, batch_id):
    ensure_user_can_prepare_email(request.user)
    batch = get_object_or_404(EmailPreparationBatch, pk=batch_id)
    ensure_user_can_access_batch(request.user, batch)
    emails = list(batch.emails.select_related("distribution", "template_version__template", "digest_version__digest", "package"))
    selected_ids = {int(value) for value in request.POST.getlist("confirm_email_ids") if str(value).isdigit()}
    previewed_emails = [email for email in emails if email.status == OutgoingEmail.Status.PREVIEWED]
    if selected_ids:
        confirmable_emails = [email for email in previewed_emails if email.pk in selected_ids]
    else:
        confirmable_emails = previewed_emails
    if not confirmable_emails:
        messages.error(request, "Выберите письма в статусе предпросмотра для подтверждения.")
        return redirect("communication_preview_batch", batch_id=batch.pk)
    confirmed = 0
    for email in confirmable_emails:
        posted_fingerprint = request.POST.get(f"fingerprint_{email.pk}", "")
        if not posted_fingerprint or posted_fingerprint != preview_fingerprint(email):
            log_user_action(
                actor=request.user,
                action_type=UserActionLog.ActionType.EMAIL_FAILED,
                title="Подтверждение письма заблокировано",
                distribution=email.distribution,
                description="Предпросмотр устарел.",
                metadata={"email_id": email.pk, "batch_id": batch.pk},
            )
            messages.error(request, "Предпросмотр устарел. Проверьте письма заново.")
            return redirect("communication_preview_batch", batch_id=batch.pk)
    for email in confirmable_emails:
        try:
            create_attachment_snapshot(email, actor=request.user)
        except (PackageValidationError, ValidationError) as exc:
            messages.error(request, str(exc))
            return redirect("communication_preview_batch", batch_id=batch.pk)
        email.transition_to(OutgoingEmail.Status.CONFIRMED, actor=request.user)
        confirmed += 1
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.EMAIL_CONFIRMED,
            title="Письмо подтверждено",
            distribution=email.distribution,
            metadata={
                "email_id": email.pk,
                "batch_id": batch.pk,
                "template_version_id": email.template_version_id,
                "digest_version_id": email.digest_version_id,
                "package_id": email.package_id,
                "has_attachment": bool(email.package_id),
            },
        )
    messages.success(request, f"Подтверждено писем: {confirmed}. На отправку они пока не ставятся.")
    return redirect("communication_preview_batch", batch_id=batch.pk)


@login_required
@require_POST
def communication_cancel_email(request, pk):
    ensure_user_can_prepare_email(request.user)
    email = get_object_or_404(OutgoingEmail.objects.select_related("distribution", "preparation_batch"), pk=pk)
    ensure_user_can_access_email(request.user, email)
    if email.status not in {
        OutgoingEmail.Status.DRAFT,
        OutgoingEmail.Status.PREVIEWED,
        OutgoingEmail.Status.CONFIRMED,
        OutgoingEmail.Status.QUEUED,
        OutgoingEmail.Status.TEMPORARY_FAILED,
        OutgoingEmail.Status.HELD,
    }:
        return HttpResponseBadRequest("Нельзя отменить письмо после начала обработки отправки.")
    if email.status != OutgoingEmail.Status.CANCELLED:
        email.transition_to(OutgoingEmail.Status.CANCELLED, actor=request.user)
    log_user_action(
        actor=request.user,
        action_type=UserActionLog.ActionType.EMAIL_FAILED,
        title="Письмо отменено",
        distribution=email.distribution,
        metadata={"email_id": email.pk, "batch_id": email.preparation_batch_id},
    )
    messages.success(request, "Письмо исключено из подготовки.")
    return redirect(safe_next_url(request, fallback_name="communication_preview_batch", fallback_kwargs={"batch_id": email.preparation_batch_id}))


HELD_ALLOWED_STATUSES = {
    OutgoingEmail.Status.PREVIEWED,
    OutgoingEmail.Status.CONFIRMED,
    OutgoingEmail.Status.QUEUED,
    OutgoingEmail.Status.TEMPORARY_FAILED,
    OutgoingEmail.Status.SUBMISSION_UNKNOWN,
}


def can_hold_email(user) -> bool:
    return user.is_superuser or user.has_perm("updates.hold_email_sending") or user.has_perm("updates.prepare_email")


def can_resume_held_email(user) -> bool:
    return user.is_superuser or user.has_perm("updates.resume_held_email") or user.has_perm("updates.prepare_email")


def resume_target_for_held_email(email: OutgoingEmail) -> str:
    if email.held_from_status == OutgoingEmail.Status.PREVIEWED:
        return OutgoingEmail.Status.PREVIEWED
    return OutgoingEmail.Status.CONFIRMED


@login_required
@require_POST
def communication_hold_email(request, pk):
    email = get_object_or_404(communication_email_queryset_for_user(request.user), pk=pk)
    if not can_hold_email(request.user):
        raise PermissionDenied("Нет права отложить письмо.")
    if email.status not in HELD_ALLOWED_STATUSES:
        return HttpResponseBadRequest("Это письмо нельзя отложить в текущем состоянии.")
    previous_status = email.status
    email.held_from_status = previous_status
    email.held_by = request.user
    email.transition_to(OutgoingEmail.Status.HELD, actor=request.user)
    if previous_status == OutgoingEmail.Status.TEMPORARY_FAILED:
        email.send_attempts.filter(can_retry=True).update(can_retry=False, next_retry_at=None)
    log_user_action(
        actor=request.user,
        action_type=UserActionLog.ActionType.EMAIL_HELD,
        title="Письмо отложено",
        distribution=email.distribution,
        metadata={"email_id": email.pk, "batch_id": email.preparation_batch_id, "previous_status": previous_status},
    )
    messages.success(request, "Письмо отложено. Отправка не начнётся, пока его не возобновят.")
    return redirect(safe_next_url(request, fallback_name="communication_preview_batch", fallback_kwargs={"batch_id": email.preparation_batch_id}))


@login_required
@require_POST
def communication_resume_email(request, pk):
    email = get_object_or_404(communication_email_queryset_for_user(request.user), pk=pk)
    if not can_resume_held_email(request.user):
        raise PermissionDenied("Нет права возобновить отложенное письмо.")
    if email.status != OutgoingEmail.Status.HELD:
        return HttpResponseBadRequest("Возобновить можно только отложенное письмо.")
    previous_status = email.held_from_status or ""
    target_status = resume_target_for_held_email(email)
    email.transition_to(target_status, actor=request.user)
    log_user_action(
        actor=request.user,
        action_type=UserActionLog.ActionType.EMAIL_RESUMED,
        title="Отложенное письмо возобновлено",
        distribution=email.distribution,
        metadata={"email_id": email.pk, "batch_id": email.preparation_batch_id, "previous_status": previous_status, "new_status": target_status},
    )
    if target_status == OutgoingEmail.Status.CONFIRMED:
        messages.success(request, "Письмо возобновлено и снова ожидает решения: поставить на отправку или отменить.")
    else:
        messages.success(request, "Письмо возобновлено для проверки.")
    return redirect(safe_next_url(request, fallback_name="communication_preview_batch", fallback_kwargs={"batch_id": email.preparation_batch_id}))


@login_required
@require_POST
def communication_queue_batch(request, batch_id):
    if not (request.user.is_superuser or request.user.has_perm("updates.queue_test_email")):
        raise PermissionDenied("Нет права поставить письма на отправку.")
    batch = get_object_or_404(EmailPreparationBatch, pk=batch_id)
    ensure_user_can_access_batch(request.user, batch)
    selected_ids = [int(value) for value in request.POST.getlist("email_ids") if str(value).isdigit()]
    if not selected_ids:
        selected_ids = list(batch.emails.filter(status=OutgoingEmail.Status.CONFIRMED).values_list("id", flat=True))
    else:
        selected_ids = list(batch.emails.filter(pk__in=selected_ids).values_list("id", flat=True))
    try:
        queued = queue_confirmed_emails(selected_ids, actor=request.user)
    except (MailQueueError, ValidationError, PermissionDenied) as exc:
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.EMAIL_FAILED,
            title="Постановка письма в тестовую очередь заблокирована",
            description=str(exc),
            metadata={"batch_id": batch.pk, "email_ids": selected_ids},
        )
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Поставлено на отправку: {queued}. Это не подтверждает доставку клиенту.")
    return redirect("communication_preview_batch", batch_id=batch.pk)


@login_required
@require_POST
def communication_queue_selected(request):
    if not (request.user.is_superuser or request.user.has_perm("updates.queue_test_email")):
        raise PermissionDenied("Нет права поставить письма на отправку.")
    selected_ids = [int(value) for value in request.POST.getlist("email_ids") if str(value).isdigit()]
    if not selected_ids:
        messages.error(request, "Выберите подтверждённые письма для постановки на отправку.")
        return redirect(safe_next_url(request, fallback_name="communication_email_list"))
    allowed_ids = list(communication_email_queryset_for_user(request.user).filter(pk__in=selected_ids).values_list("id", flat=True))
    try:
        queued = queue_confirmed_emails(allowed_ids, actor=request.user)
    except (MailQueueError, ValidationError, PermissionDenied) as exc:
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.EMAIL_FAILED,
            title="Постановка выбранных писем на отправку заблокирована",
            description=str(exc),
            metadata={"email_ids": allowed_ids},
        )
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Поставлено на отправку: {queued}. Обработка начнётся только при включённой отправке и выключенной аварийной остановке.")
    return redirect(safe_next_url(request, fallback_name="communication_email_list"))


def communication_email_batch_filter_for_user(user, batch_id: int):
    allowed_queryset = communication_email_queryset_for_user(user)
    if not allowed_queryset.filter(preparation_batch_id=batch_id).exists():
        return None, allowed_queryset.none()
    batch = EmailPreparationBatch.objects.select_related("created_by").get(pk=batch_id)
    return batch, allowed_queryset.filter(preparation_batch_id=batch_id)


def communication_email_queryset_for_user(user):
    queryset = OutgoingEmail.objects.select_related(
        "distribution",
        "created_by",
        "channel",
        "template_version__template",
        "package",
    ).prefetch_related("send_attempts", "delivery_events")
    if user.is_staff or user.is_superuser:
        return queryset
    curator = CuratorAccount.objects.filter(user=user).first()
    if curator is None:
        return queryset.none()
    return queryset.filter(distribution__curator_code=curator.code)


EMAIL_ACTION_LOG_TECHNICAL_TYPES = [
    UserActionLog.ActionType.EMAIL_DRAFT_CREATED,
    UserActionLog.ActionType.EMAIL_PREVIEWED,
    UserActionLog.ActionType.EMAIL_CONFIRMED,
    UserActionLog.ActionType.EMAIL_QUEUED,
    UserActionLog.ActionType.EMAIL_WORKER_CLAIMED,
    UserActionLog.ActionType.EMAIL_SUBMITTED,
    UserActionLog.ActionType.EMAIL_FAILED,
    UserActionLog.ActionType.EMAIL_RETRIED,
    UserActionLog.ActionType.EMAIL_HELD,
    UserActionLog.ActionType.EMAIL_RESUMED,
    UserActionLog.ActionType.EMAIL_SENDING_CONTROL,
    UserActionLog.ActionType.EMAIL_LIMIT_BLOCKED,
    UserActionLog.ActionType.EMAIL_EMERGENCY_STOP,
    UserActionLog.ActionType.EMAIL_SUPPRESSION_CHANGED,
]


def business_action_log_queryset(queryset):
    return queryset.exclude(action_type__in=EMAIL_ACTION_LOG_TECHNICAL_TYPES).filter(
        models.Q(
            action_type=UserActionLog.ActionType.EMAIL_DELIVERY_EVENT,
            metadata__event_type="delivered",
            metadata__delivery_status=OutgoingEmail.DeliveryStatus.DELIVERED,
        )
        | ~models.Q(action_type=UserActionLog.ActionType.EMAIL_DELIVERY_EVENT)
    )


def business_action_type_choices():
    hidden = set(EMAIL_ACTION_LOG_TECHNICAL_TYPES)
    return [(value, label) for value, label in UserActionLog.ActionType.choices if value not in hidden]


def require_staff_user(user) -> bool:
    if user.is_authenticated and (user.is_staff or user.is_superuser):
        return True
    raise PermissionDenied("Нет доступа к техническому журналу писем.")


def require_mail_sending_admin(user) -> bool:
    if user.is_authenticated and (user.is_staff or user.is_superuser):
        return True
    raise PermissionDenied("Нет доступа к управлению режимом отправки.")


def communication_queue_summary(queryset):
    mail_state = get_mail_sending_state()
    status_counts = dict(queryset.values_list("status").annotate(total=Count("id")))
    delivery_counts = dict(queryset.values_list("delivery_status").annotate(total=Count("id")))
    oldest_queued = queryset.filter(status=OutgoingEmail.Status.QUEUED).aggregate(value=Min("queued_at"))["value"]
    last_attempt_at = EmailSendAttempt.objects.filter(email__in=queryset).aggregate(value=Max("updated_at"))["value"]
    queued_count = status_counts.get(OutgoingEmail.Status.QUEUED, 0)
    sending_count = status_counts.get(OutgoingEmail.Status.SENDING, 0)
    submitted_count = status_counts.get(OutgoingEmail.Status.SUBMITTED, 0)
    delivered_count = delivery_counts.get(OutgoingEmail.DeliveryStatus.DELIVERED, 0)
    review_count = queryset.filter(delivery_requires_review=True).count()
    failed_count = (
        status_counts.get(OutgoingEmail.Status.TEMPORARY_FAILED, 0)
        + status_counts.get(OutgoingEmail.Status.PERMANENT_FAILED, 0)
        + status_counts.get(OutgoingEmail.Status.SUBMISSION_UNKNOWN, 0)
        + review_count
    )
    worker_mode = "ready"
    worker_label = "Готова к отправке"
    worker_warning = ""
    if mail_state.emergency_stop:
        worker_mode = "stopped"
        worker_label = "Отправка остановлена"
        if mail_state.is_expired:
            worker_warning = "Временное окно отправки истекло. Письма можно подготовить, но новые письма не будут обработаны до повторного включения отправки."
        else:
            worker_warning = "Письма можно подготовить, но отправка не начнётся до снятия аварийной остановки."
    elif not mail_state.sending_enabled:
        worker_mode = "disabled"
        worker_label = "Отправка выключена"
        worker_warning = "Письма можно поставить на отправку, но обработка не начнётся до включения режима отправки администратором."
    elif queued_count or sending_count:
        worker_mode = "active"
        worker_label = "Идёт отправка"
    total_count = queryset.count()
    confirmed_count = status_counts.get(OutgoingEmail.Status.CONFIRMED, 0)
    if status_counts.get(OutgoingEmail.Status.PREVIEWED, 0):
        next_step_label = "Проверить и подтвердить письма"
        next_step_detail = "Откройте подготовку, выберите проверенные письма и подтвердите их. Отправка на этом шаге не начнётся."
    elif confirmed_count:
        next_step_label = "Поставить подтверждённые письма на отправку"
        next_step_detail = "Выберите нужные письма ниже. После подтверждения они будут ждать автоматической обработки."
    elif queued_count or sending_count:
        next_step_label = "Дождаться обработки"
        next_step_detail = "Письма уже поставлены на отправку. Следите за SMTP-статусом и событиями доставки."
    elif submitted_count and delivered_count < submitted_count:
        next_step_label = "Ожидать подтверждение доставки"
        next_step_detail = "SMTP-сервис принял письма. Доставка подтверждается отдельным событием Brevo."
    elif delivered_count and total_count and delivered_count >= total_count:
        next_step_label = "Подготовка завершена"
        next_step_detail = "По всем письмам этой подготовки получено подтверждение доставки."
    elif status_counts.get(OutgoingEmail.Status.HELD, 0):
        next_step_label = "Проверить отложенные письма"
        next_step_detail = "Отложенные письма не отправляются, пока пользователь не возобновит их вручную."
    elif status_counts.get(OutgoingEmail.Status.CANCELLED, 0) == total_count and total_count:
        next_step_label = "Подготовка отменена"
        next_step_detail = "Все письма этой подготовки отменены."
    else:
        next_step_label = "Действий не требуется"
        next_step_detail = "Сейчас для этой выборки нет доступного следующего шага."
    return {
        "status_counts": status_counts,
        "delivery_counts": delivery_counts,
        "total_count": total_count,
        "queued_count": queued_count,
        "sending_count": sending_count,
        "temporary_failed_count": status_counts.get(OutgoingEmail.Status.TEMPORARY_FAILED, 0),
        "permanent_failed_count": status_counts.get(OutgoingEmail.Status.PERMANENT_FAILED, 0),
        "submission_unknown_count": status_counts.get(OutgoingEmail.Status.SUBMISSION_UNKNOWN, 0),
        "confirmed_count": confirmed_count,
        "previewed_count": status_counts.get(OutgoingEmail.Status.PREVIEWED, 0),
        "submitted_count": submitted_count,
        "delivered_count": delivered_count,
        "delivery_pending_count": delivery_counts.get(OutgoingEmail.DeliveryStatus.PENDING, 0),
        "failed_count": failed_count,
        "review_count": review_count,
        "held_count": status_counts.get(OutgoingEmail.Status.HELD, 0),
        "cancelled_count": status_counts.get(OutgoingEmail.Status.CANCELLED, 0),
        "oldest_queued": oldest_queued,
        "last_attempt_at": last_attempt_at,
        "worker_mode": worker_mode,
        "worker_label": worker_label,
        "worker_warning": worker_warning,
        "sending_enabled": mail_state.sending_enabled,
        "emergency_stop": mail_state.emergency_stop,
        "backend_mode": mail_state.backend_mode,
        "control_source": mail_state.source,
        "enabled_until": mail_state.enabled_until,
        "control_reason": mail_state.reason,
        "control_is_expired": mail_state.is_expired,
        "recipient_policy": mail_state.recipient_policy,
        "recipient_policy_label": MailSendingControl.RecipientPolicy(mail_state.recipient_policy).label,
        "next_step_label": next_step_label,
        "next_step_detail": next_step_detail,
    }


@login_required
def communication_sending_dashboard(request):
    queryset = communication_email_queryset_for_user(request.user)
    queue_summary = communication_queue_summary(queryset)
    recent_batches = list(
        EmailPreparationBatch.objects.filter(emails__in=queryset)
        .annotate(
            total_emails=Count("emails", filter=models.Q(emails__in=queryset)),
            previewed_count=Count("emails", filter=models.Q(emails__in=queryset, emails__status=OutgoingEmail.Status.PREVIEWED)),
            confirmed_count=Count("emails", filter=models.Q(emails__in=queryset, emails__status=OutgoingEmail.Status.CONFIRMED)),
            queued_count=Count("emails", filter=models.Q(emails__in=queryset, emails__status=OutgoingEmail.Status.QUEUED)),
            sending_count=Count("emails", filter=models.Q(emails__in=queryset, emails__status=OutgoingEmail.Status.SENDING)),
            submitted_count=Count("emails", filter=models.Q(emails__in=queryset, emails__status=OutgoingEmail.Status.SUBMITTED)),
            delivered_count=Count("emails", filter=models.Q(emails__in=queryset, emails__delivery_status=OutgoingEmail.DeliveryStatus.DELIVERED)),
            held_count=Count("emails", filter=models.Q(emails__in=queryset, emails__status=OutgoingEmail.Status.HELD)),
            cancelled_count=Count("emails", filter=models.Q(emails__in=queryset, emails__status=OutgoingEmail.Status.CANCELLED)),
            attention_count=Count(
                "emails",
                filter=models.Q(
                    emails__in=queryset,
                    emails__status__in=[
                        OutgoingEmail.Status.TEMPORARY_FAILED,
                        OutgoingEmail.Status.PERMANENT_FAILED,
                        OutgoingEmail.Status.SUBMISSION_UNKNOWN,
                    ],
                )
                | models.Q(emails__in=queryset, emails__delivery_requires_review=True),
            ),
            last_email_at=Max("emails__updated_at", filter=models.Q(emails__in=queryset)),
        )
        .filter(total_emails__gt=0)
        .select_related("created_by")
        .order_by("-last_email_at", "-id")[:8]
    )
    actionable_batches = []
    for batch in recent_batches:
        action_url = reverse("communication_email_list") + "?" + urlencode({"batch": batch.pk})
        if batch.previewed_count:
            batch.action_label = "Проверить письма"
            batch.action_detail = f"{batch.previewed_count} к подтверждению"
            batch.action_url = reverse("communication_preview_batch", args=[batch.pk])
        elif batch.confirmed_count:
            batch.action_label = "Поставить на отправку"
            batch.action_detail = f"{batch.confirmed_count} подтверждено"
            batch.action_url = action_url + "&" + urlencode({"status": OutgoingEmail.Status.CONFIRMED})
        elif batch.held_count:
            batch.action_label = "Открыть отложенные"
            batch.action_detail = f"{batch.held_count} отложено"
            batch.action_url = action_url + "&" + urlencode({"status": OutgoingEmail.Status.HELD})
        elif batch.attention_count:
            batch.action_label = "Разобрать проблему"
            batch.action_detail = f"{batch.attention_count} требует внимания"
            batch.action_url = action_url
        else:
            continue
        actionable_batches.append(batch)
    return render(
        request,
        "updates/communication_sending_dashboard.html",
        {
            "queue_summary": queue_summary,
            "recent_batches": recent_batches,
            "actionable_batches": actionable_batches,
            "can_queue_emails": request.user.is_superuser or request.user.has_perm("updates.queue_test_email"),
            "can_hold_emails": can_hold_email(request.user),
            "can_resume_emails": can_resume_held_email(request.user),
            "mail_sending_enabled": queue_summary["sending_enabled"],
            "mail_emergency_stop": queue_summary["emergency_stop"],
            "can_manage_sending_mode": request.user.is_staff or request.user.is_superuser,
        },
    )


@login_required
@user_passes_test(require_mail_sending_admin)
@require_POST
def communication_sending_mode(request):
    action = request.POST.get("action", "")
    reason = (request.POST.get("reason", "") or "").strip()
    if action == "enable":
        try:
            minutes = int(request.POST.get("minutes", "10"))
        except (TypeError, ValueError):
            minutes = 10
        minutes = max(1, min(minutes, 120))
        recipient_policy = request.POST.get("recipient_policy", MailSendingControl.RecipientPolicy.TEST_ONLY)
        if recipient_policy not in MailSendingControl.RecipientPolicy.values:
            recipient_policy = MailSendingControl.RecipientPolicy.TEST_ONLY
        control = set_mail_sending_mode(
            actor=request.user,
            sending_enabled=True,
            emergency_stop=False,
            minutes=minutes,
            reason=reason or f"Временное разрешение на {minutes} мин.",
            recipient_policy=recipient_policy,
        )
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.EMAIL_SENDING_CONTROL,
            title="Отправка временно включена",
            metadata={
                "sending_enabled": True,
                "emergency_stop": False,
                "minutes": minutes,
                "enabled_until": control.enabled_until.isoformat() if control.enabled_until else "",
                "recipient_policy": control.recipient_policy,
            },
        )
        messages.success(request, f"Отправка разрешена на {minutes} мин. После окончания окна обработка снова остановится.")
    elif action == "stop":
        set_mail_sending_mode(
            actor=request.user,
            sending_enabled=False,
            emergency_stop=True,
            reason=reason or "Остановлено администратором",
        )
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.EMAIL_SENDING_CONTROL,
            title="Отправка остановлена",
            metadata={"sending_enabled": False, "emergency_stop": True},
        )
        messages.success(request, "Отправка остановлена. Новые письма не будут обработаны до повторного включения.")
    else:
        messages.error(request, "Неизвестное действие режима отправки.")
    return redirect("communication_sending_dashboard")


@login_required
def communication_email_list(request):
    status = request.GET.get("status", "")
    batch_param = (request.GET.get("batch") or "").strip()
    selected_batch = None
    batch_filter_error = ""
    queryset = communication_email_queryset_for_user(request.user)
    if batch_param:
        if batch_param.isdigit():
            selected_batch, queryset = communication_email_batch_filter_for_user(request.user, int(batch_param))
            if selected_batch is None:
                batch_filter_error = "Подготовка писем не найдена или недоступна."
        else:
            queryset = queryset.none()
            batch_filter_error = "Некорректный номер подготовки писем."
    queue_summary = communication_queue_summary(queryset)
    status_counts = queue_summary["status_counts"]
    if status:
        queryset = queryset.filter(status=status)
    mail_state = get_mail_sending_state()
    paginator = Paginator(queryset.order_by("-updated_at", "-id"), 50)
    page = paginator.get_page(request.GET.get("page"))
    page_queueable_count = sum(1 for email in page.object_list if email.status == OutgoingEmail.Status.CONFIRMED)
    status_choices = []
    for value, label in OutgoingEmail.Status.choices:
        if value == OutgoingEmail.Status.SUBMITTED:
            label = OutgoingEmail.submitted_label_for_backend(settings.EMAIL_BACKEND_MODE)
        status_choices.append((value, label))
    return render(
        request,
        "updates/communication_email_list.html",
        {
            "page": page,
            "status": status,
            "batch_param": batch_param,
            "selected_batch": selected_batch,
            "batch_filter_error": batch_filter_error,
            "status_counts": status_counts,
            "status_choices": status_choices,
            "queue_summary": queue_summary,
            "page_queueable_count": page_queueable_count,
            "can_queue_emails": request.user.is_superuser or request.user.has_perm("updates.queue_test_email"),
            "can_hold_emails": can_hold_email(request.user),
            "can_resume_emails": can_resume_held_email(request.user),
            "can_retry_emails": request.user.is_superuser or request.user.has_perm("updates.retry_test_email"),
            "mail_backend_mode": mail_state.backend_mode,
            "mail_sending_enabled": mail_state.sending_enabled,
            "mail_emergency_stop": mail_state.emergency_stop,
        },
    )


@login_required
@user_passes_test(require_staff_user)
def communication_technical_log(request):
    control_logs = UserActionLog.objects.filter(action_type=UserActionLog.ActionType.EMAIL_SENDING_CONTROL).select_related("actor").order_by("-created_at", "-id")[:40]
    attempts = (
        EmailSendAttempt.objects.select_related("email", "email__distribution", "email__template_version__template")
        .order_by("-updated_at", "-id")[:80]
    )
    delivery_events = (
        EmailDeliveryEvent.objects.select_related("email", "email__distribution", "email__template_version__template")
        .order_by("-received_at", "-id")[:80]
    )
    return render(
        request,
        "updates/communication_technical_log.html",
        {
            "control_logs": control_logs,
            "attempts": attempts,
            "delivery_events": delivery_events,
        },
    )


@login_required
@require_POST
def communication_retry_email(request, pk):
    email = get_object_or_404(communication_email_queryset_for_user(request.user), pk=pk)
    if not (request.user.is_superuser or request.user.has_perm("updates.retry_test_email")):
        raise PermissionDenied("Нет права на повтор письма.")
    try:
        retry_email(email, actor=request.user, acknowledge_unknown_risk=request.POST.get("acknowledge_unknown_risk") == "1")
    except (MailQueueError, ValidationError, PermissionDenied) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Письмо возвращено в тестовую очередь.")
    return redirect(safe_next_url(request, fallback_name="communication_email_list"))


@login_required
def communication_download_attempt(request, attempt_id):
    if settings.EMAIL_BACKEND_MODE != "file":
        raise Http404("File backend is disabled.")
    if not (request.user.is_superuser or request.user.has_perm("updates.download_test_email_file")):
        raise PermissionDenied("Нет права на скачивание тестового .eml.")
    attempt = get_object_or_404(
        EmailSendAttempt.objects.select_related("email", "email__distribution"),
        pk=attempt_id,
        backend="file",
    )
    if not (request.user.is_staff or request.user.is_superuser):
        curator = CuratorAccount.objects.filter(user=request.user).first()
        if curator is None or attempt.email.distribution.curator_code != curator.code:
            raise PermissionDenied("Нет доступа к письму чужого портфеля.")
    root = settings.MAIL_FILE_OUTBOX_DIR
    artifact_path = attempt.artifact_path
    if not root or not artifact_path:
        raise Http404("File artifact not found.")
    from pathlib import Path

    root_path = Path(root).resolve()
    file_path = Path(artifact_path).resolve()
    if root_path not in file_path.parents or file_path.suffix.lower() != ".eml":
        raise PermissionDenied("Недопустимый путь file artifact.")
    if not file_path.exists():
        raise Http404("File artifact not found.")
    return FileResponse(open(file_path, "rb"), as_attachment=True, filename=file_path.name, content_type="message/rfc822")


def user_can_manage_packages(user) -> bool:
    return user.is_superuser or user.has_perm("updates.manage_update_packages")


def user_can_download_packages(user) -> bool:
    return user.is_superuser or user.has_perm("updates.download_update_package") or can_prepare_emails(user)


@login_required
def update_package_list(request):
    packages = UpdatePackage.objects.prefetch_related("files").order_by("-valid_from", "-id")
    paginator = Paginator(packages, 30)
    page = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "updates/update_package_list.html",
        {
            "page": page,
            "can_manage_packages": user_can_manage_packages(request.user),
            "can_download_packages": user_can_download_packages(request.user),
        },
    )


@login_required
def update_package_upload(request):
    if not user_can_manage_packages(request.user):
        raise PermissionDenied("Нет права на управление комплектами пополнения.")
    form = UpdatePackageUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST":
        if form.is_valid():
            try:
                package, created = create_update_package_from_uploads(
                    uploaded_files=form.cleaned_data["files"],
                    package_date=form.cleaned_data["package_date"],
                    actor=request.user,
                    activate=form.cleaned_data.get("activate", False),
                    override_reason=form.cleaned_data.get("override_reason", ""),
                )
            except (PackageValidationError, ValidationError, PermissionDenied) as exc:
                log_user_action(
                    actor=request.user,
                    action_type=UserActionLog.ActionType.PACKAGE_UPLOAD_FAILED,
                    title="Загрузка комплекта пополнения отклонена",
                    description=str(exc),
                )
                messages.error(request, str(exc))
            else:
                if created:
                    messages.success(request, "Комплект загружен, проверен и сохранен.")
                else:
                    messages.info(request, "Такой комплект уже был загружен ранее. Новая версия не создана.")
                return redirect("update_package_detail", pk=package.pk)
        else:
            log_user_action(
                actor=request.user,
                action_type=UserActionLog.ActionType.PACKAGE_UPLOAD_FAILED,
                title="Загрузка комплекта пополнения отклонена",
                metadata={"error_fields": list(form.errors.keys())},
            )
    return render(request, "updates/update_package_upload.html", {"form": form})


@login_required
def update_package_detail(request, pk):
    package = get_object_or_404(UpdatePackage.objects.prefetch_related("files"), pk=pk)
    return render(
        request,
        "updates/update_package_detail.html",
        {
            "package": package,
            "files": package.files.order_by("file_index"),
            "manifest": package_manifest(package),
            "package_sendability": package.sendability(),
            "can_manage_packages": user_can_manage_packages(request.user),
            "can_download_packages": user_can_download_packages(request.user),
        },
    )


@login_required
@require_POST
def update_package_activate(request, pk):
    if not user_can_manage_packages(request.user):
        raise PermissionDenied("Нет права на активацию комплектов.")
    package = get_object_or_404(UpdatePackage, pk=pk)
    try:
        activate_package(package, actor=request.user, override_reason=request.POST.get("override_reason", ""))
    except (PackageValidationError, ValidationError, PermissionDenied) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Комплект активирован.")
    return redirect("update_package_detail", pk=package.pk)


@login_required
@require_POST
def update_package_revoke(request, pk):
    if not user_can_manage_packages(request.user):
        raise PermissionDenied("Нет права на отзыв комплектов.")
    package = get_object_or_404(UpdatePackage, pk=pk)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Укажите причину отзыва комплекта.")
    else:
        revoke_package(package, actor=request.user, reason=reason)
        messages.success(request, "Комплект отозван.")
    return redirect("update_package_detail", pk=package.pk)


@login_required
def update_package_download_zip(request, pk):
    if not user_can_download_packages(request.user):
        raise PermissionDenied("Нет права на скачивание ZIP комплекта.")
    package = get_object_or_404(UpdatePackage, pk=pk)
    from pathlib import Path

    root = Path(settings.UPDATE_PACKAGE_STORAGE_DIR).resolve()
    zip_path = Path(package.zip_storage_path).resolve()
    if root not in zip_path.parents or not zip_path.exists() or zip_path.suffix.lower() != ".zip":
        raise Http404("ZIP не найден.")
    if sha256_file(zip_path) != package.zip_sha256:
        raise PermissionDenied("ZIP не совпадает с контрольной суммой.")
    log_user_action(
        actor=request.user,
        action_type=UserActionLog.ActionType.PACKAGE_CHANGED,
        title="ZIP комплекта скачан",
        metadata={"package_id": package.pk, "zip_sha256": package.zip_sha256},
    )
    return FileResponse(open(zip_path, "rb"), as_attachment=True, filename=package.zip_filename, content_type="application/zip")


@login_required
def export_distributions(request):
    rows = sort_rows(build_distribution_rows(scoped_current_distributions(request.user), request), request.GET.get("sort", "client"))
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Distributions"
    headers = [
        "Цветовой статус",
        "Клиент",
        "Distr no.",
        "Куратор",
        "Последнее обновление",
        "Дней прошло",
        "Способ",
        "nCat",
        "Статус ИБ",
        "Payed till",
        "Состояние",
        "Дата последнего XML",
        "Регулярность обновлений",
        "Средний интервал",
        "Максимальный перерыв",
        "Превышений нормы",
    ]
    sheet.append(headers)
    for row in rows:
        distribution = row["distribution"]
        status = row["status"]
        sheet.append(
            [
                row["display_status"]["label"],
                distribution.client_title,
                distribution.distr_no,
                distribution.curator_name or distribution.curator_code,
                xlsx_datetime(status.last_update_at),
                status.days_without_update,
                status.last_kind,
                row["n_cat"],
                row["bank_status_label"],
                distribution.payed_till,
                distribution.get_state_display(),
                xlsx_datetime(row["latest_xml"].imported_at) if row["latest_xml"] else None,
                row["regularity"].label,
                row["regularity"].average_interval_days,
                row["regularity"].max_interval_days,
                row["regularity"].exceedance_count,
            ]
        )
    for column_cells in sheet.columns:
        width = min(max(len(str(cell.value or "")) for cell in column_cells) + 2, 40)
        sheet.column_dimensions[column_cells[0].column_letter].width = width
    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="distributions.xlsx"'
    workbook.save(response)
    return response


def build_distribution_rows(queryset, request=None, params=None, *, apply_view=True):
    today = timezone.localdate()
    thresholds = StatusThreshold.current()
    rows = []
    params = params if params is not None else request.GET
    search = params.get("q", "").strip().lower()
    view_filter = params.get("view", "")
    color_filter = params.get("color", "")
    curator_filter = params.get("curator", "")
    kind_filter = params.get("kind", "")
    bank_filter = params.get("bank", "")
    payed_filter = params.get("payed", "")
    xml_filter = params.get("xml", "")
    regularity_filter = params.get("regularity", "")
    ack_filter = params.get("ack", "")
    attention_filter = params.get("attention", "")
    days_min = params.get("days_min", "")
    days_max = params.get("days_max", "")

    distributions = list(queryset.order_by("client_title", "distr_no", "id"))
    distr_nos = sorted({distribution.distr_no for distribution in distributions if distribution.distr_no})
    latest_events = latest_update_events_by_distr_no(distr_nos)
    update_dates = update_dates_by_distr_no(distr_nos, today=today, thresholds=thresholds)
    latest_snapshots = latest_bank_snapshots_by_distr_no(distr_nos)
    latest_xml_imports = latest_xml_imports_by_distr_no(distr_nos)

    for distribution in distributions:
        status = update_status_from_latest_event(latest_events.get(distribution.distr_no), today=today, thresholds=thresholds)
        status_display = display_status(distribution, status)
        regularity = calculate_regularity_from_dates(update_dates.get(distribution.distr_no, []), thresholds=thresholds)
        latest_event = latest_events.get(distribution.distr_no)
        latest_snapshot = latest_snapshots.get(distribution.distr_no)
        latest_xml = latest_xml_imports.get(distribution.distr_no)
        has_xml = latest_xml is not None
        bank_status = latest_snapshot.integrity_status if latest_snapshot else "no_data"

        row = {
            "distribution": distribution,
            "status": status,
            "display_status": status_display,
            "latest_snapshot": latest_snapshot,
            "latest_xml": latest_xml,
            "has_xml": has_xml,
            "bank_status": bank_status,
            "bank_status_label": BANK_STATUS_LABELS.get(bank_status, bank_status),
            "last_kind_label": KIND_LABELS.get(status.last_kind, status.last_kind),
            "regularity": regularity,
            "n_cat": latest_event.docs if latest_event else (latest_snapshot.n_cat if latest_snapshot else None),
            "has_valid_email": bool(parse_email_addresses(distribution.email)["valid"]),
        }

        haystack = f"{distribution.client_title} {distribution.distr_no} {distribution.phone} {distribution.contact_name} {distribution.email}".lower()
        if search and search not in haystack:
            continue
        if color_filter and status.color != color_filter:
            continue
        if curator_filter and distribution.curator_code != curator_filter:
            continue
        if kind_filter and status.last_kind != kind_filter:
            continue
        if bank_filter and row["bank_status"] != bank_filter:
            continue
        if apply_view and not row_matches_view(row, view_filter):
            continue
        if xml_filter == "yes" and not has_xml:
            continue
        if xml_filter == "no" and has_xml:
            continue
        if regularity_filter and regularity.classification != regularity_filter:
            continue
        if ack_filter == "warned" and not status_display["is_acknowledged"]:
            continue
        if ack_filter == "normal" and status_display["is_acknowledged"]:
            continue
        if attention_filter == "1" and status.color not in {"red", "orange"}:
            continue
        if days_min:
            try:
                if status.days_without_update is None or status.days_without_update < int(days_min):
                    continue
            except ValueError:
                pass
        if days_max:
            try:
                if status.days_without_update is None or status.days_without_update > int(days_max):
                    continue
            except ValueError:
                pass
        if payed_filter == "overdue" and (not distribution.payed_till or distribution.payed_till >= today):
            continue
        if payed_filter == "soon" and (not distribution.payed_till or distribution.payed_till < today or distribution.payed_till > today + timedelta(days=30)):
            continue
        if payed_filter == "active" and (not distribution.payed_till or distribution.payed_till < today):
            continue

        rows.append(row)
    return rows


def latest_update_events_by_distr_no(distr_nos):
    latest = {}
    if not distr_nos:
        return latest
    events = (
        UpdateEvent.objects.filter(distr_no__in=distr_nos)
        .order_by("distr_no", "-event_date", "-event_time", "-id")
    )
    for event in events:
        latest.setdefault(event.distr_no, event)
    return latest


def update_dates_by_distr_no(distr_nos, *, today, thresholds):
    dates_by_distr_no = defaultdict(list)
    if not distr_nos:
        return dates_by_distr_no
    start_date = today - timedelta(days=thresholds.regularity_analysis_days)
    rows = (
        UpdateEvent.objects.filter(
            distr_no__in=distr_nos,
            kind__in=["I", "P", "R"],
            event_date__gte=start_date,
            event_date__lte=today,
        )
        .order_by("distr_no", "event_date")
        .values_list("distr_no", "event_date")
        .distinct()
    )
    for distr_no, event_date in rows:
        dates_by_distr_no[distr_no].append(event_date)
    return dates_by_distr_no


def latest_bank_snapshots_by_distr_no(distr_nos):
    latest = {}
    if not distr_nos:
        return latest
    snapshots = BankSnapshot.objects.filter(distr_no__in=distr_nos).order_by("distr_no", "-created_at", "-id")
    for snapshot in snapshots:
        latest.setdefault(snapshot.distr_no, snapshot)
    return latest


def latest_xml_imports_by_distr_no(distr_nos):
    latest = {}
    if not distr_nos:
        return latest
    imports = XmlImport.objects.filter(xml_distr_no__in=distr_nos).order_by("xml_distr_no", "-imported_at", "-id")
    for xml_import in imports:
        latest.setdefault(xml_import.xml_distr_no, xml_import)
    return latest


def row_matches_view(row, view_key):
    if view_key == "attention":
        return row["status"].color in {"red", "orange"}
    if view_key == "irregular":
        return row["regularity"].classification == "irregular"
    if view_key == "without_xml":
        return not row["has_xml"]
    return True


def filter_rows_by_view(rows, view_key):
    return [row for row in rows if row_matches_view(row, view_key)]


def distribution_view_counts(request):
    counts = {}
    for view_key in ["", "attention", "irregular", "without_xml"]:
        params = request.GET.copy()
        params.pop("page", None)
        if view_key:
            params["view"] = view_key
        else:
            params.pop("view", None)
        counts[view_key or "all"] = len(build_distribution_rows(current_distributions(), params=params))
    return counts


def distribution_view_counts_from_rows(rows):
    return {
        "all": len(rows),
        "attention": sum(1 for row in rows if row_matches_view(row, "attention")),
        "irregular": sum(1 for row in rows if row_matches_view(row, "irregular")),
        "without_xml": sum(1 for row in rows if row_matches_view(row, "without_xml")),
    }


def sort_rows(rows, sort_key):
    reverse = sort_key.startswith("-")
    key = sort_key[1:] if reverse else sort_key

    def value(row):
        distribution = row["distribution"]
        if key == "distr":
            return distribution.distr_no
        if key == "status":
            return row["status"].color
        if key == "curator":
            return distribution.curator_name or distribution.curator_code or ""
        if key == "contact":
            return distribution.contact_name or ""
        if key == "phone":
            return distribution.phone or ""
        if key == "email":
            return distribution.email or ""
        if key == "days":
            return row["status"].days_without_update if row["status"].days_without_update is not None else 999999
        if key == "last_update":
            return row["status"].last_update_at or timezone.datetime.min
        if key == "kind":
            return row["last_kind_label"] or ""
        if key == "docs":
            return row["n_cat"] or -1
        if key == "bank":
            return row["bank_status_label"] or ""
        if key == "payed":
            return distribution.payed_till or timezone.datetime.max.date()
        if key == "state":
            return distribution.get_state_display()
        if key == "xml":
            return row["latest_xml"].imported_at if row["latest_xml"] else timezone.datetime.min
        if key == "regularity":
            return row["regularity"].classification
        if key == "avg_interval":
            return row["regularity"].average_interval_days or -1
        if key == "max_interval":
            return row["regularity"].max_interval_days or -1
        if key == "exceedance":
            return row["regularity"].exceedance_count
        return distribution.client_title.lower()

    return sorted(rows, key=value, reverse=reverse)


@login_required
def distribution_detail(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk)
    events = list(UpdateEvent.objects.filter(distr_no=distribution.distr_no).order_by("-event_date", "-event_time")[:100])
    latest_snapshot = BankSnapshot.objects.filter(distr_no=distribution.distr_no).order_by("-created_at").first()
    latest_event = events[0] if events else None
    status = get_update_status(distribution)
    context = {
        "distribution": distribution,
        "status": status,
        "display_status": display_status(distribution, status),
        "regularity": calculate_regularity(distribution),
        "latest_snapshot": latest_snapshot,
        "bank_documents_count": latest_event.docs if latest_event else (latest_snapshot.n_cat if latest_snapshot else None),
        "snapshots": BankSnapshot.objects.filter(distr_no=distribution.distr_no).order_by("-created_at")[:20],
        "events": events,
        "event_chart": [
            {
                "date": item.event_date.isoformat(),
                "date_label": item.event_date.strftime("%d.%m.%Y"),
                "time_label": item.event_time.strftime("%H:%M") if item.event_time else "",
                "docs": item.docs,
                "kind": item.kind,
                "kind_label": KIND_LABELS.get(item.kind, item.kind),
            }
            for item in reversed(events)
        ],
        "xml_imports": XmlImport.objects.filter(xml_distr_no=distribution.distr_no).order_by("-imported_at")[:50],
        "presence": distribution.presence_history.all()[:50],
        "change_log": distribution.change_log.select_related("changed_by")[:50],
        "action_log": business_action_log_queryset(distribution.action_logs.select_related("actor"))[:50],
        "merged_distribution_candidates": merged_distribution_candidates_for(distribution),
        "email_items": email_items(distribution.email),
        "phone_items": split_contact_values(distribution.phone),
        "kind_labels": KIND_LABELS,
        "can_delete_erroneous": can_delete_erroneous_distribution(distribution),
        "bank_status_label": BANK_STATUS_LABELS.get(latest_snapshot.integrity_status, latest_snapshot.integrity_status) if latest_snapshot else "Нет данных",
    }
    return render(request, "updates/distribution_detail.html", context)


def safe_next_url(request, fallback_name="distribution_detail", fallback_kwargs=None):
    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return next_url
    return reverse(fallback_name, kwargs=fallback_kwargs or {})


@login_required
@require_POST
def acknowledge_distribution_warning(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk)
    status = get_update_status(distribution)
    if status.color not in WARNING_ACK_ALLOWED_COLORS:
        messages.warning(request, "Отметку «Предупреждён» можно поставить только для SOS, «Связаться» или «Нет данных».")
        return redirect(safe_next_url(request, fallback_kwargs={"pk": distribution.pk}))

    distribution.warning_acknowledged_at = timezone.now()
    distribution.warning_acknowledged_by = request.user
    distribution.warning_acknowledged_from_status = status.color
    distribution.save(update_fields=["warning_acknowledged_at", "warning_acknowledged_by", "warning_acknowledged_from_status", "updated_at"])
    log_user_action(
        actor=request.user,
        distribution=distribution,
        action_type=UserActionLog.ActionType.WARNING_ACKNOWLEDGED,
        title="Напоминание о необходимости сделать обновление",
        description=f"Исходный статус: {status.label}",
        metadata={"status_color": status.color, "status_label": status.label},
    )
    messages.success(request, "Клиент отмечен как предупреждённый до свежего XML после заданного срока.")
    return redirect(safe_next_url(request, fallback_kwargs={"pk": distribution.pk}))


@login_required
@require_POST
def clear_distribution_warning(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk)
    distribution.warning_acknowledged_at = None
    distribution.warning_acknowledged_by = None
    distribution.warning_acknowledged_from_status = ""
    distribution.save(update_fields=["warning_acknowledged_at", "warning_acknowledged_by", "warning_acknowledged_from_status", "updated_at"])
    log_user_action(
        actor=request.user,
        distribution=distribution,
        action_type=UserActionLog.ActionType.WARNING_CLEARED,
        title="Снята отметка «Предупреждён»",
    )
    messages.success(request, "Отметка «Предупреждён» снята.")
    return redirect(safe_next_url(request, fallback_kwargs={"pk": distribution.pk}))


def can_delete_erroneous_distribution(distribution: ClientDistribution) -> bool:
    if distribution.is_placeholder:
        return False
    if not distribution.distr_no:
        return False
    if XmlImport.objects.filter(distribution=distribution).exists():
        return False
    has_duplicate_record = ClientDistribution.objects.filter(distr_no=distribution.distr_no).exclude(pk=distribution.pk).exists()
    if has_duplicate_record:
        return True
    if XmlImport.objects.filter(xml_distr_no=distribution.distr_no).exists():
        return False
    if BankSnapshot.objects.filter(distr_no=distribution.distr_no).exists():
        return False
    if UpdateEvent.objects.filter(distr_no=distribution.distr_no).exists():
        return False
    return True


@login_required
def distribution_edit(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk)
    form = ClientDistributionForm(request.POST or None, instance=distribution)
    if request.method == "POST" and form.is_valid():
        distribution = save_client_distribution_form(form, user=request.user)
        messages.success(request, "Данные дистрибутива сохранены.")
        return redirect("distribution_detail", pk=distribution.pk)
    return render(request, "updates/distribution_edit.html", {"form": form, "distribution": distribution})


@login_required
def delete_placeholder_distribution(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk, is_placeholder=True)
    if request.method != "POST":
        return redirect("distribution_detail", pk=distribution.pk)
    distr_no = distribution.distr_no or distribution.raw_distr_no
    if distr_no:
        IgnoredDistributionNumber.objects.update_or_create(
            distr_no=distr_no,
            defaults={
                "reason": "Удален неопознанный дистрибутив без клиента",
                "created_by": request.user if request.user.is_authenticated else None,
            },
        )
    log_user_action(
        actor=request.user,
        distribution=distribution,
        action_type=UserActionLog.ActionType.CLIENT_DELETED,
        title="Удален дистрибутив без клиента",
        description=f"Distr no. {distr_no} удален из рабочей базы, XML-журналы сохранены.",
        metadata={"distr_no": distr_no, "is_placeholder": True},
    )
    distribution.delete()
    messages.success(request, f"Дистрибутив без клиента {distr_no} удалён из рабочей базы. Журнал XML сохранён.")
    return redirect("review_issues")


@login_required
def delete_erroneous_distribution(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk)
    if request.method != "POST":
        return redirect("distribution_detail", pk=distribution.pk)
    if not request.user.is_staff:
        messages.error(request, "Удалять ошибочные записи может только администратор.")
        return redirect("distribution_detail", pk=distribution.pk)
    if not can_delete_erroneous_distribution(distribution):
        messages.error(request, "Запись нельзя удалить: по этому Distr no. уже есть XML-история, снимки ИБ или события обновлений.")
        return redirect("distribution_detail", pk=distribution.pk)

    distr_no = distribution.distr_no
    title = distribution.client_title or "Без названия"
    ImportIssue.objects.create(
        level=ImportIssue.Level.INFO,
        source="manual",
        source_ref=f"Distr no. {distr_no}",
        issue_type="erroneous_excel_distribution_deleted",
        description=f"Администратор удалил ошибочную Excel-запись без XML-истории: {title} ({distr_no})",
        context={
            "distribution_id": distribution.pk,
            "distr_no": distr_no,
            "client_title": title,
            "deleted_by": request.user.username,
        },
    )
    log_user_action(
        actor=request.user,
        distribution=distribution,
        action_type=UserActionLog.ActionType.CLIENT_DELETED,
        title="Удалена ошибочная Excel-запись",
        description=f"{title} ({distr_no}) удален как ошибочная запись без XML-истории.",
        metadata={"distr_no": distr_no, "client_title": title},
    )
    distribution.delete()
    messages.success(request, f"Ошибочная запись {title} ({distr_no}) удалена. XML-истории по этому номеру не было.")
    return redirect("distribution_list")


@login_required
def link_placeholder_distribution(request, pk):
    placeholder = get_object_or_404(ClientDistribution, pk=pk, is_placeholder=True)
    query = request.GET.get("q", "")
    form = LinkPlaceholderDistributionForm(request.POST or None, placeholder=placeholder, query=query)
    if request.method == "POST" and form.is_valid():
        source = form.cleaned_data["source_distribution"]
        linked = link_placeholder_to_existing_client(placeholder, source, user=request.user)
        messages.success(request, f"Distr no. {linked.distr_no} связан с клиентом {linked.client_title}.")
        return redirect("distribution_detail", pk=linked.pk)
    return render(request, "updates/distribution_link_placeholder.html", {"form": form, "distribution": placeholder, "q": query})


@login_required
def split_merged_distribution(request, pk, merged_pk):
    source = get_object_or_404(ClientDistribution, pk=pk)
    merged = get_object_or_404(ClientDistribution, pk=merged_pk)
    if request.method != "POST":
        return redirect("distribution_detail", pk=source.pk)
    valid_split = next((split for split in suspicious_distr_no_splits(merged.distr_no) if source.distr_no in split), None)
    if not valid_split or merged.client_title != source.client_title:
        messages.error(request, "Склеенный Distr no. не удалось однозначно сопоставить с этим клиентом.")
        return redirect("distribution_detail", pk=source.pk)
    primary = split_merged_distribution_into_existing_client(merged, source, valid_split, user=request.user)
    log_user_action(
        actor=request.user,
        distribution=primary,
        action_type=UserActionLog.ActionType.DISTRIBUTION_SPLIT,
        title="Разделен склеенный Distr no.",
        description=f"Склеенный Distr no. {merged.distr_no} разнесен на {'; '.join(valid_split)}.",
        metadata={"merged_distr_no": merged.distr_no, "parts": valid_split},
    )
    messages.success(request, f"Склеенный Distr no. разнесён: {'; '.join(valid_split)}.")
    return redirect("distribution_detail", pk=primary.pk)


@login_required
def archive_distribution(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk)
    if distribution.state == ClientDistribution.RecordState.ARCHIVED:
        messages.info(request, "Запись уже находится в архиве.")
        return redirect("distribution_detail", pk=distribution.pk)

    form = ArchiveDistributionForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        reason_label = dict(form.fields["reason"].choices)[form.cleaned_data["reason"]]
        note = form.cleaned_data.get("note", "").strip()
        full_note = reason_label if not note else f"{reason_label}. {note}"
        distribution.state = ClientDistribution.RecordState.ARCHIVED
        distribution.archived_at = timezone.now()
        distribution.disappeared_at = timezone.localdate()
        distribution.save(update_fields=["state", "archived_at", "disappeared_at", "updated_at"])
        ClientPresenceHistory.objects.create(
            distribution=distribution,
            event_type=ClientPresenceHistory.EventType.ARCHIVED,
            event_date=timezone.localdate(),
            note=full_note,
        )
        log_user_action(
            actor=request.user,
            distribution=distribution,
            action_type=UserActionLog.ActionType.CLIENT_ARCHIVED,
            title="Клиент перенесен в архив",
            description=full_note,
            metadata={"reason": form.cleaned_data["reason"]},
        )
        messages.success(request, "Запись перенесена в архив.")
        return redirect("distribution_detail", pk=distribution.pk)
    return render(request, "updates/distribution_archive.html", {"form": form, "distribution": distribution})


@login_required
def excel_import(request):
    form = ExcelImportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        batch = import_excel_content(upload.read(), upload.name, mode=form.cleaned_data["mode"], uploaded_by=request.user)
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.EXCEL_IMPORTED,
            title="Импортирован Excel",
            description=f"Файл: {upload.name}. Строк: {batch.success_items}, предупреждений: {batch.warning_items}, ошибок: {batch.error_items}.",
            metadata={"batch_id": batch.pk, "filename": upload.name, "mode": form.cleaned_data["mode"]},
        )
        messages.success(request, f"Импорт Excel завершен: строк {batch.success_items}, предупреждений {batch.warning_items}, ошибок {batch.error_items}.")
        return redirect("import_log")
    return render(request, "updates/import_excel.html", {"form": form})


@login_required
def xml_import(request):
    try:
        form = XmlImportForm(request.POST or None, request.FILES or None)
    except TooManyFilesSent:
        messages.error(request, f"Выбрано слишком много файлов. Текущий лимит: {settings.DATA_UPLOAD_MAX_NUMBER_FILES} файлов за один импорт.")
        form = XmlImportForm()
    if request.method == "POST" and form.is_valid():
        files = form.cleaned_data["files"]
        batch = ImportBatch.objects.create(
            import_type=ImportBatch.ImportType.XML_MULTIPLE if len(files) > 1 else ImportBatch.ImportType.XML_SINGLE,
            source_name=xml_batch_source_name([upload.name for upload in files]),
            uploaded_by=request.user,
        )
        for upload in files:
            import_xml_content(upload.read(), upload.name, batch=batch, uploaded_by=request.user)
        if batch.error_items:
            batch.status = ImportBatch.Status.COMPLETED_WITH_WARNINGS if batch.success_items else ImportBatch.Status.FAILED
        elif batch.warning_items:
            batch.status = ImportBatch.Status.COMPLETED_WITH_WARNINGS
        else:
            batch.status = ImportBatch.Status.COMPLETED
        batch.finished_at = timezone.now()
        batch.save(update_fields=["status", "finished_at", "updated_at"])
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.XML_IMPORTED,
            title="Импортирован XML",
            description=f"Файлов: {batch.total_items}, предупреждений: {batch.warning_items}, ошибок: {batch.error_items}.",
            metadata={"batch_id": batch.pk, "files": len(files)},
        )
        messages.success(request, f"Импорт XML завершен: файлов {batch.total_items}, предупреждений {batch.warning_items}, ошибок {batch.error_items}.")
        return redirect("import_log")
    return render(request, "updates/import_xml.html", {"form": form, "max_files": settings.DATA_UPLOAD_MAX_NUMBER_FILES})


def xml_batch_source_name(filenames):
    filenames = [name for name in filenames if name]
    if not filenames:
        return "XML import"
    if len(filenames) == 1:
        return filenames[0][:255]

    first_name = filenames[0]
    source_name = f"{len(filenames)} XML files: {first_name}"
    if len(source_name) <= 255:
        return source_name
    return f"{len(filenames)} XML files"


@login_required
def import_log(request):
    batches = ImportBatch.objects.all().order_by("-started_at")
    page = Paginator(batches, 30).get_page(request.GET.get("page"))
    return render(request, "updates/import_log.html", {"page": page})


@login_required
def action_log(request):
    queryset = business_action_log_queryset(UserActionLog.objects.select_related("actor", "distribution")).order_by("-created_at")
    users = get_user_model().objects.filter(action_logs__isnull=False).distinct().order_by("username")
    selected_user = request.GET.get("user", "")
    selected_action = request.GET.get("action", "")

    if request.user.is_staff or request.user.is_superuser:
        if selected_user:
            queryset = queryset.filter(actor_id=selected_user)
    else:
        queryset = queryset.filter(actor=request.user)
        selected_user = str(request.user.pk)

    if selected_action:
        queryset = queryset.filter(action_type=selected_action)

    page = Paginator(queryset, 50).get_page(request.GET.get("page"))
    return render(
        request,
        "updates/action_log.html",
        {
            "page": page,
            "users": users,
            "selected_user": selected_user,
            "selected_action": selected_action,
            "action_types": business_action_type_choices(),
            "can_filter_users": request.user.is_staff or request.user.is_superuser,
        },
    )


@login_required
def review_issues(request):
    rows, counts = current_review_rows()
    selected_type = request.GET.get("type", "")
    if selected_type:
        rows = [row for row in rows if row["issue_type"] == selected_type]
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    tabs = [{"key": "", "label": "Все", "count": sum(counts.values())}]
    tabs.extend({"key": key, "label": REVIEW_TYPE_LABELS[key], "count": counts[key]} for key in REVIEW_TYPE_LABELS)
    return render(request, "updates/review_issues.html", {"page": page, "counts": counts, "tabs": tabs, "selected_type": selected_type})


@login_required
def archive(request):
    archived = ClientDistribution.objects.filter(state=ClientDistribution.RecordState.ARCHIVED).order_by("client_title", "distr_no")
    q = request.GET.get("q", "").strip()
    if q:
        archived = archived.filter(client_title__icontains=q) | archived.filter(distr_no__icontains=q)
    page = Paginator(archived, 30).get_page(request.GET.get("page"))
    for distribution in page.object_list:
        history = distribution.presence_history.filter(event_type=ClientPresenceHistory.EventType.ARCHIVED).order_by("-created_at").first()
        distribution.archive_reason = history.note if history and history.note else ""
    return render(request, "updates/archive.html", {"page": page, "q": q})


@login_required
def restore_archived(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk, state=ClientDistribution.RecordState.ARCHIVED)
    if request.method == "POST":
        restore_distribution(distribution)
        log_user_action(
            actor=request.user,
            distribution=distribution,
            action_type=UserActionLog.ActionType.CLIENT_RESTORED,
            title="Клиент восстановлен из архива",
        )
        messages.success(request, "Запись восстановлена из архива.")
    return redirect("archive")


@login_required
def threshold_settings(request):
    thresholds = StatusThreshold.current()
    form = StatusThresholdForm(request.POST or None, instance=thresholds)
    if request.method == "POST" and form.is_valid():
        form.save()
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.SETTINGS_CHANGED,
            title="Изменены настройки порогов",
            metadata={"form": "StatusThresholdForm"},
        )
        messages.success(request, "Пороги сохранены.")
        return redirect("threshold_settings")
    return render(request, "updates/threshold_settings.html", {"form": form})


@user_passes_test(is_staff_user)
def user_list(request):
    users = get_user_model().objects.order_by("username")
    curator_accounts = CuratorAccount.objects.select_related("user").order_by("code")
    return render(request, "updates/user_list.html", {"users": users, "curator_accounts": curator_accounts})


@user_passes_test(is_staff_user)
def user_create(request):
    form = StaffUserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        curator_code = form.cleaned_data.get("curator_code")
        if curator_code:
            curator = CuratorAccount.objects.get(code=curator_code)
            curator.user = user
            curator.save(update_fields=["user", "updated_at"])
            log_user_action(
                actor=request.user,
                action_type=UserActionLog.ActionType.USER_CREATED,
                title="Создан пользователь",
                description=f"Создан пользователь {user.username}, привязан к куратору {curator.display_name}.",
                metadata={"username": user.username, "curator_code": curator.code},
            )
            messages.success(request, f"Пользователь {user.username} создан и назначен куратором {curator.display_name}.")
        else:
            log_user_action(
                actor=request.user,
                action_type=UserActionLog.ActionType.USER_CREATED,
                title="Создан пользователь",
                description=f"Создан пользователь {user.username}.",
                metadata={"username": user.username},
            )
            messages.success(request, f"Пользователь {user.username} создан.")
        return redirect("user_list")
    return render(request, "updates/user_form.html", {"form": form})


@user_passes_test(is_staff_user)
def user_password_change(request, pk):
    target_user = get_object_or_404(get_user_model(), pk=pk)
    form = StaffPasswordChangeForm(target_user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.USER_PASSWORD_CHANGED,
            title="Изменен пароль пользователя",
            description=f"Изменен пароль пользователя {target_user.username}.",
            metadata={"username": target_user.username},
        )
        messages.success(request, f"Пароль пользователя {target_user.username} изменён.")
        return redirect("user_list")
    return render(request, "updates/user_password_form.html", {"form": form, "target_user": target_user})


@user_passes_test(is_staff_user)
def curator_account_edit(request, code):
    curator_account = get_object_or_404(CuratorAccount, code=code)
    form = CuratorAccountForm(request.POST or None, instance=curator_account)
    if request.method == "POST" and form.is_valid():
        form.save()
        linked_username = curator_account.user.username if curator_account.user else ""
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.CURATOR_LINKED,
            title="Куратор привязан к пользователю",
            description=f"Куратор {curator_account.display_name} привязан к пользователю {linked_username or 'не задан'}.",
            metadata={"curator_code": curator_account.code, "username": linked_username},
        )
        messages.success(request, f"Куратор {curator_account.display_name} привязан к выбранной учётке.")
        return redirect("user_list")
    return render(request, "updates/curator_account_form.html", {"form": form, "curator_account": curator_account})


@login_required
def curator_preferences(request):
    curator_account = CuratorAccount.objects.filter(user=request.user).first()
    if curator_account is None:
        raise PermissionDenied
    form = CuratorPreferencesForm(request.POST or None, instance=curator_account)
    if request.method == "POST" and form.is_valid():
        form.save()
        log_user_action(
            actor=request.user,
            action_type=UserActionLog.ActionType.SETTINGS_CHANGED,
            title="Изменены настройки куратора",
            description="Изменен срок автоматического снятия отметки «Предупреждён».",
            metadata={
                "curator_code": curator_account.code,
                "warning_acknowledgement_reset_days": curator_account.warning_acknowledgement_reset_days,
            },
        )
        messages.success(request, "Настройки сохранены.")
        return redirect("curator_preferences")
    return render(request, "updates/curator_preferences.html", {"form": form, "curator_account": curator_account})


@login_required
def analytics(request):
    return render(request, "updates/analytics.html", {"analytics": build_analytics(request.user, request.GET.get("curator", ""))})
