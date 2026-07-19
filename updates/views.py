from __future__ import annotations

import re
from datetime import timedelta
from urllib.parse import urlencode

import openpyxl
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.paginator import Paginator
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .analytics import build_analytics
from .client_services import save_client_distribution_form
from .excel_importer import import_excel_content
from .forms import ClientDistributionForm, CuratorAccountForm, ExcelImportForm, StaffPasswordChangeForm, StaffUserCreationForm, StatusThresholdForm, XmlImportForm
from .importers import import_xml_content
from .models import BankSnapshot, ClientDistribution, CuratorAccount, ImportBatch, StatusThreshold, UpdateEvent, XmlImport
from .regularity import REGULARITY_LABELS, calculate_regularity
from .status_engine import get_update_status, restore_distribution, status_interval_labels


KNOWN_CURATOR_CODES = {"10", "16"}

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
    "days_min": "Дней от",
    "days_max": "Дней до",
}

FILTER_VALUE_LABELS = {
    "color": {
        "green": "Актуально",
        "yellow": "Внимание",
        "orange": "Требуется связаться",
        "red": "SOS",
        "gray": "Нет данных",
    },
    "kind": KIND_LABELS,
    "bank": BANK_STATUS_LABELS,
    "xml": {"yes": "Есть XML", "no": "Без XML"},
    "payed": {"overdue": "Просрочен", "soon": "Ближайшие 30 дней", "active": "Действует"},
    "regularity": REGULARITY_LABELS,
    "attention": {"1": "Требуют внимания"},
    "view": {"attention": "Требуют внимания", "irregular": "Нерегулярные", "without_xml": "Без XML"},
}

REVIEW_TYPE_LABELS = {
    "missing_distr_no": "Не указан Distr no.",
    "invalid_distr_no": "Некорректный Distr no.",
    "duplicate_distr_no": "Дубликаты",
    "unknown_curator": "Неизвестный куратор",
}


def is_staff_user(user):
    return user.is_authenticated and user.is_staff


def current_distributions():
    return ClientDistribution.objects.exclude(state=ClientDistribution.RecordState.ARCHIVED)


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


def review_row(issue_type: str, problem: str, description: str, distribution: ClientDistribution) -> dict:
    return {
        "issue_type": issue_type,
        "problem": problem,
        "description": description,
        "distribution": distribution,
        "source_ref": f"Excel, строка {distribution.last_excel_row}" if distribution.last_excel_row else "Excel",
    }


def current_review_rows() -> tuple[list[dict], dict[str, int]]:
    rows: list[dict] = []
    counts = {
        "missing_distr_no": 0,
        "invalid_distr_no": 0,
        "duplicate_distr_no": 0,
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


def query_without(request, key: str) -> str:
    params = request.GET.copy()
    params.pop(key, None)
    params.pop("page", None)
    return params.urlencode()


def active_filter_chips(request, curators) -> list[dict]:
    curator_names = {item["curator_code"]: item["curator_name"] or item["curator_code"] for item in curators}
    chips = []
    for key in ["q", "color", "curator", "kind", "bank", "xml", "payed", "regularity", "attention", "days_min", "days_max"]:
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
    return sum(1 for key in ["color", "curator", "xml", "payed", "regularity"] if request.GET.get(key, ""))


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


def regularity_cards(color_counts: dict[str, int], total: int, intervals: dict[str, str]) -> list[dict]:
    return [
        {
            "color": "red",
            "title": "SOS",
            "count": color_counts["red"],
            "percent": percent(color_counts["red"], total),
            "interval": intervals["red"],
            "description": "SOS — обновление просрочено",
            "href": f"{reverse('distribution_list')}?{add_query(color='red')}",
        },
        {
            "color": "orange",
            "title": "Требуется связаться",
            "count": color_counts["orange"],
            "percent": percent(color_counts["orange"], total),
            "interval": intervals["orange"],
            "description": "Требуется связаться с клиентом",
            "href": f"{reverse('distribution_list')}?{add_query(color='orange')}",
        },
        {
            "color": "yellow",
            "title": "Внимание",
            "count": color_counts["yellow"],
            "percent": percent(color_counts["yellow"], total),
            "interval": intervals["yellow"],
            "description": "Пора обратить внимание",
            "href": f"{reverse('distribution_list')}?{add_query(color='yellow')}",
        },
        {
            "color": "green",
            "title": "Актуально",
            "count": color_counts["green"],
            "percent": percent(color_counts["green"], total),
            "interval": intervals["green"],
            "description": "Обновление актуально",
            "href": f"{reverse('distribution_list')}?{add_query(color='green')}",
        },
        {
            "color": "gray",
            "title": "Нет данных",
            "count": color_counts["gray"],
            "percent": percent(color_counts["gray"], total),
            "interval": intervals["gray"],
            "description": "XML еще не получен или корректная дата обновления отсутствует",
            "href": f"{reverse('distribution_list')}?{add_query(color='gray')}",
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
        rows.append(
            {
                "distribution": distribution,
                "status": status,
                "priority": "SOS" if status.color == "red" else "Требуется связаться",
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
        rows.append(
            {
                "distribution": distribution,
                "status": get_update_status(distribution, today=today, thresholds=thresholds),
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
    distributions = list(current_distributions())
    total = len(distributions)
    color_counts = {"green": 0, "yellow": 0, "orange": 0, "red": 0, "gray": 0}
    for distribution in distributions:
        color_counts[get_update_status(distribution, today=today, thresholds=thresholds).color] += 1

    rows_without_distr_no = current_distributions().filter(distr_no="", raw_distr_no="").count()
    rows_with_invalid_distr_no = current_distributions().filter(distr_no="").exclude(raw_distr_no="").count()
    duplicate_distr_no = len(current_duplicate_distr_numbers())
    unknown_curators = current_distributions().exclude(curator_code="").exclude(curator_code__in=KNOWN_CURATOR_CODES).count()
    without_xml = sum(1 for item in distributions if not XmlImport.objects.filter(xml_distr_no=item.distr_no).exists())
    bank_errors = BankSnapshot.objects.filter(integrity_status=BankSnapshot.IntegrityStatus.WARNING).count()
    xml_without_client = XmlImport.objects.filter(match_status=XmlImport.MatchStatus.CLIENT_NOT_FOUND).count()
    curators = list(ClientDistribution.objects.exclude(curator_code="").values("curator_code", "curator_name").distinct().order_by("curator_code"))
    attention_curator = request.GET.get("attention_curator", "")
    attention_query = add_query(view="attention", curator=attention_curator)
    attention_sort = request.GET.get("attention_sort", "")
    irregular_sort = request.GET.get("irregular_sort", "")
    attention_queue = sort_attention_rows(build_attention_queue(distributions, today=today, thresholds=thresholds, curator_code=attention_curator), attention_sort)
    irregular_rows = sort_irregular_rows(build_irregular_rows(distributions, today=today, thresholds=thresholds), irregular_sort)

    dashboard_data = {
        "total_current": total,
        "updated_at": now,
        "last_excel_import": ImportBatch.objects.filter(import_type__in=[ImportBatch.ImportType.EXCEL_FULL, ImportBatch.ImportType.EXCEL_PARTIAL]).order_by("-started_at").first(),
        "last_xml_import": ImportBatch.objects.filter(import_type__in=[ImportBatch.ImportType.XML_SINGLE, ImportBatch.ImportType.XML_MULTIPLE, ImportBatch.ImportType.XML_FOLDER]).order_by("-started_at").first(),
        "regularity_cards": regularity_cards(color_counts, total, status_interval_labels(thresholds)),
        "attention_queue": attention_queue,
        "attention_curator": attention_curator,
        "attention_sort": attention_sort,
        "attention_table_url": f"{reverse('distribution_list')}?{attention_query}",
        "irregular_rows": irregular_rows,
        "irregular_sort": irregular_sort,
        "irregular_table_url": f"{reverse('distribution_list')}?{add_query(view='irregular')}",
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
            {"title": "Неизвестный куратор", "count": unknown_curators, "href": f"{reverse('review_issues')}?type=unknown_curator"},
        ],
    }
    return render(request, "updates/dashboard.html", {"dashboard": dashboard_data, "curators": curators})


@login_required
def distribution_list(request):
    rows = build_distribution_rows(current_distributions(), request)
    rows = sort_rows(rows, request.GET.get("sort", "client"))
    paginator = Paginator(rows, 25)
    page = paginator.get_page(request.GET.get("page"))
    curators = list(ClientDistribution.objects.exclude(curator_code="").values("curator_code", "curator_name").distinct().order_by("curator_code"))
    view_counts = distribution_view_counts(request)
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


@login_required
def export_distributions(request):
    rows = sort_rows(build_distribution_rows(current_distributions(), request), request.GET.get("sort", "client"))
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Distributions"
    headers = [
        "Цветовой статус",
        "Клиент",
        "Distr no.",
        "Куратор",
        "Последнее обновление",
        "Дней без обновления",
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
                status.label,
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


def build_distribution_rows(queryset, request=None, params=None):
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
    attention_filter = params.get("attention", "")
    days_min = params.get("days_min", "")
    days_max = params.get("days_max", "")

    for distribution in queryset.order_by("client_title", "distr_no", "id"):
        status = get_update_status(distribution, today=today, thresholds=thresholds)
        regularity = calculate_regularity(distribution, today=today, thresholds=thresholds)
        latest_snapshot = BankSnapshot.objects.filter(distr_no=distribution.distr_no).order_by("-created_at").first()
        latest_xml = XmlImport.objects.filter(xml_distr_no=distribution.distr_no).order_by("-imported_at").first()
        has_xml = latest_xml is not None
        bank_status = latest_snapshot.integrity_status if latest_snapshot else "no_data"

        row = {
            "distribution": distribution,
            "status": status,
            "latest_snapshot": latest_snapshot,
            "latest_xml": latest_xml,
            "has_xml": has_xml,
            "bank_status": bank_status,
            "bank_status_label": BANK_STATUS_LABELS.get(bank_status, bank_status),
            "last_kind_label": KIND_LABELS.get(status.last_kind, status.last_kind),
            "regularity": regularity,
            "n_cat": latest_snapshot.n_cat if latest_snapshot else None,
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
        if view_filter == "attention" and status.color not in {"red", "orange"}:
            continue
        if view_filter == "irregular" and regularity.classification != "irregular":
            continue
        if view_filter == "without_xml" and has_xml:
            continue
        if xml_filter == "yes" and not has_xml:
            continue
        if xml_filter == "no" and has_xml:
            continue
        if regularity_filter and regularity.classification != regularity_filter:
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
    context = {
        "distribution": distribution,
        "status": get_update_status(distribution),
        "regularity": calculate_regularity(distribution),
        "latest_snapshot": latest_snapshot,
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
        "email_items": email_items(distribution.email),
        "phone_items": split_contact_values(distribution.phone),
        "kind_labels": KIND_LABELS,
        "bank_status_label": BANK_STATUS_LABELS.get(latest_snapshot.integrity_status, latest_snapshot.integrity_status) if latest_snapshot else "Нет данных",
    }
    return render(request, "updates/distribution_detail.html", context)


@login_required
def distribution_edit(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk)
    form = ClientDistributionForm(request.POST or None, instance=distribution)
    if request.method == "POST" and form.is_valid():
        save_client_distribution_form(form, user=request.user)
        messages.success(request, "Данные дистрибутива сохранены.")
        return redirect("distribution_detail", pk=distribution.pk)
    return render(request, "updates/distribution_edit.html", {"form": form, "distribution": distribution})


@login_required
def excel_import(request):
    form = ExcelImportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        batch = import_excel_content(upload.read(), upload.name, mode=form.cleaned_data["mode"], uploaded_by=request.user)
        messages.success(request, f"Импорт Excel завершен: строк {batch.success_items}, предупреждений {batch.warning_items}, ошибок {batch.error_items}.")
        return redirect("import_log")
    return render(request, "updates/import_excel.html", {"form": form})


@login_required
def xml_import(request):
    form = XmlImportForm(request.POST or None, request.FILES or None)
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
        messages.success(request, f"Импорт XML завершен: файлов {batch.total_items}, предупреждений {batch.warning_items}, ошибок {batch.error_items}.")
        return redirect("import_log")
    return render(request, "updates/import_xml.html", {"form": form})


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
    return render(request, "updates/archive.html", {"page": page, "q": q})


@login_required
def restore_archived(request, pk):
    distribution = get_object_or_404(ClientDistribution, pk=pk, state=ClientDistribution.RecordState.ARCHIVED)
    if request.method == "POST":
        restore_distribution(distribution)
        messages.success(request, "Запись восстановлена из архива.")
    return redirect("archive")


@login_required
def threshold_settings(request):
    thresholds = StatusThreshold.current()
    form = StatusThresholdForm(request.POST or None, instance=thresholds)
    if request.method == "POST" and form.is_valid():
        form.save()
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
            messages.success(request, f"Пользователь {user.username} создан и назначен куратором {curator.display_name}.")
        else:
            messages.success(request, f"Пользователь {user.username} создан.")
        return redirect("user_list")
    return render(request, "updates/user_form.html", {"form": form})


@user_passes_test(is_staff_user)
def user_password_change(request, pk):
    target_user = get_object_or_404(get_user_model(), pk=pk)
    form = StaffPasswordChangeForm(target_user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Пароль пользователя {target_user.username} изменён.")
        return redirect("user_list")
    return render(request, "updates/user_password_form.html", {"form": form, "target_user": target_user})


@user_passes_test(is_staff_user)
def curator_account_edit(request, code):
    curator_account = get_object_or_404(CuratorAccount, code=code)
    form = CuratorAccountForm(request.POST or None, instance=curator_account)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Куратор {curator_account.display_name} привязан к выбранной учётке.")
        return redirect("user_list")
    return render(request, "updates/curator_account_form.html", {"form": form, "curator_account": curator_account})


@login_required
def analytics(request):
    return render(request, "updates/analytics.html", {"analytics": build_analytics(request.user, request.GET.get("curator", ""))})
