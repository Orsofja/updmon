from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Iterable

import openpyxl
import xlrd
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import ClientChangeLog, ClientDistribution, ClientPresenceHistory, IgnoredDistributionNumber, ImportBatch, ImportIssue, XmlImport
from .utils import normalize_distribution_no


CURATOR_NAMES = {
    "16": "Inna",
    "10": "Tatjana",
}

MULTI_DISTR_RE = re.compile(r"(?<!\d)\d{4,6}(?!\d)")

COLUMN_ALIASES = {
    "distr no.": "distr_no",
    "distr no": "distr_no",
    "client title": "client_title",
    "phone": "phone",
    "name surname": "contact_name",
    "special": "special",
    "client_curator": "curator_code",
    "client curator": "curator_code",
    "e-mail": "email",
    "email": "email",
    "installation date": "installation_date",
    "payed till": "payed_till",
    "paid till": "payed_till",
}


@dataclass(frozen=True)
class ExcelRow:
    row_number: int
    data: dict[str, object]


def import_excel_content(
    content: bytes,
    filename: str,
    *,
    mode: str,
    uploaded_by=None,
    today: date | None = None,
) -> ImportBatch:
    if mode not in {"full", "partial"}:
        raise ValueError("mode must be 'full' or 'partial'")

    today = today or timezone.localdate()
    batch = ImportBatch.objects.create(
        import_type=ImportBatch.ImportType.EXCEL_FULL if mode == "full" else ImportBatch.ImportType.EXCEL_PARTIAL,
        source_name=filename,
        uploaded_by=uploaded_by,
    )

    try:
        rows = read_excel_rows(content, filename)
    except ValueError as exc:
        _issue(batch, "error", filename, "excel_read_error", str(exc))
        _finish_excel_batch(batch, total=0, success=0, warnings=0, errors=1)
        return batch

    with transaction.atomic():
        success = 0
        warnings = 0
        errors = 0
        seen_distr_nos: set[str] = set()
        distr_counts: dict[str, int] = {}

        import_rows = []
        for row in rows:
            raw_distr_no = clean_text(row.data.get("distr_no"))
            distr_nos = excel_distribution_numbers(row.data.get("distr_no"))
            if not distr_nos:
                issue_type = "missing_distr_no" if not raw_distr_no else "invalid_distr_no"
                description = "Строка Excel без Distr no. пропущена" if not raw_distr_no else f"Некорректный Distr no. '{raw_distr_no}' не является цифровым номером"
                warnings += 1
                _issue(
                    batch,
                    "warning",
                    f"row {row.row_number}",
                    issue_type,
                    description,
                    {"row_number": row.row_number, "raw_distr_no": raw_distr_no},
                )
                import_rows.append((row, "", False))
                continue
            if len(distr_nos) > 1:
                warnings += 1
                _issue(
                    batch,
                    "info",
                    f"row {row.row_number}",
                    "multiple_distr_no",
                    f"В строке Excel найдено несколько Distr no.: {', '.join(distr_nos)}",
                    {"row_number": row.row_number, "raw_distr_no": raw_distr_no, "distr_nos": distr_nos},
                )
            for distr_no in distr_nos:
                distr_counts[distr_no] = distr_counts.get(distr_no, 0) + 1
                import_rows.append((row, distr_no, True))

        duplicate_distr_nos = {distr_no for distr_no, count in distr_counts.items() if count > 1}
        for distr_no in sorted(duplicate_distr_nos):
            warnings += 1
            _issue(
                batch,
                "warning",
                distr_no,
                "duplicate_distr_no",
                f"Distr no. {distr_no} повторяется в импортируемом Excel",
                {"distr_no": distr_no, "count": distr_counts[distr_no]},
            )

        duplicate_positions: dict[str, int] = {}
        for row, distr_no, has_valid_distr_no in import_rows:
            is_duplicate_row = False
            if has_valid_distr_no:
                seen_distr_nos.add(distr_no)
                duplicate_positions[distr_no] = duplicate_positions.get(distr_no, 0) + 1
                is_duplicate_row = distr_no in duplicate_distr_nos and duplicate_positions[distr_no] > 1
            distribution = upsert_distribution(
                row,
                distr_no,
                batch,
                is_duplicate_row=is_duplicate_row,
                has_valid_distr_no=has_valid_distr_no,
            )
            ClientPresenceHistory.objects.create(
                distribution=distribution,
                batch=batch,
                event_type=ClientPresenceHistory.EventType.SEEN,
                event_date=today,
            )
            success += 1

        if mode == "full":
            missing_qs = (
                ClientDistribution.objects.filter(state=ClientDistribution.RecordState.ACTIVE)
                .exclude(distr_no="")
                .exclude(distr_no__in=seen_distr_nos)
                .exclude(excel_distr_no__in=seen_distr_nos)
            )
            for distribution in missing_qs:
                distribution.state = ClientDistribution.RecordState.MISSING
                distribution.disappeared_at = today
                distribution.save(update_fields=["state", "disappeared_at", "updated_at"])
                ClientPresenceHistory.objects.create(
                    distribution=distribution,
                    batch=batch,
                    event_type=ClientPresenceHistory.EventType.MISSING,
                    event_date=today,
                    note=f"С {today:%d.%m.%Y} нет в списке клиентов",
                )

        batch.summary = {
            "mode": mode,
            "rows_read": len(rows),
            "rows_imported": success,
            "rows_without_distr_no": ImportIssue.objects.filter(batch=batch, issue_type="missing_distr_no").count(),
            "rows_with_invalid_distr_no": ImportIssue.objects.filter(batch=batch, issue_type="invalid_distr_no").count(),
            "duplicate_distr_no": sorted(duplicate_distr_nos),
        }

    _finish_excel_batch(batch, total=len(rows), success=success, warnings=warnings, errors=errors)
    return batch


def import_excel_path(path: str | Path, *, mode: str, uploaded_by=None, today: date | None = None) -> ImportBatch:
    file_path = Path(path)
    return import_excel_content(file_path.read_bytes(), file_path.name, mode=mode, uploaded_by=uploaded_by, today=today)


def read_excel_rows(content: bytes, filename: str) -> list[ExcelRow]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".xlsx":
        return read_xlsx_rows(content)
    if suffix == ".xls":
        return read_xls_rows(content)
    raise ValueError("Поддерживаются только файлы XLS и XLSX")


def read_xlsx_rows(content: bytes) -> list[ExcelRow]:
    workbook = openpyxl.load_workbook(BytesIO(content), data_only=True, read_only=True)
    sheet = workbook.active
    values = list(sheet.iter_rows(values_only=True))
    return rows_from_values(values)


def read_xls_rows(content: bytes) -> list[ExcelRow]:
    workbook = xlrd.open_workbook(file_contents=content)
    sheet = workbook.sheet_by_index(0)
    values = []
    for row_idx in range(sheet.nrows):
        row_values = []
        for col_idx in range(sheet.ncols):
            cell = sheet.cell(row_idx, col_idx)
            if cell.ctype == xlrd.XL_CELL_DATE:
                row_values.append(xlrd.xldate_as_datetime(cell.value, workbook.datemode).date())
            else:
                row_values.append(cell.value)
        values.append(row_values)
    return rows_from_values(values)


def rows_from_values(values: Iterable[Iterable[object]]) -> list[ExcelRow]:
    values = list(values)
    if not values:
        return []

    header = [normalize_header(value) for value in values[0]]
    rows: list[ExcelRow] = []
    for index, raw_row in enumerate(values[1:], start=2):
        data: dict[str, object] = {}
        has_any_value = False
        for col_index, value in enumerate(raw_row):
            if value not in (None, ""):
                has_any_value = True
            if col_index >= len(header):
                continue
            key = header[col_index]
            if key:
                data[key] = value
        if has_any_value:
            rows.append(ExcelRow(row_number=index, data=data))
    return rows


def normalize_header(value: object) -> str:
    text = str(value or "").strip().lower()
    return COLUMN_ALIASES.get(text, "")


def excel_distribution_numbers(value: object) -> list[str]:
    raw_value = clean_text(value)
    if not raw_value:
        return []

    parts = MULTI_DISTR_RE.findall(raw_value)
    if len(parts) >= 2:
        normalized_parts = [normalize_distribution_no(part) for part in parts]
        return list(dict.fromkeys(part for part in normalized_parts if part))

    distr_no = normalize_distribution_no(value)
    return [distr_no] if distr_no else []


def upsert_distribution(
    row: ExcelRow,
    distr_no: str,
    batch: ImportBatch,
    *,
    is_duplicate_row: bool,
    has_valid_distr_no: bool,
) -> ClientDistribution:
    row_data = normalized_distribution_data(row, distr_no, batch)
    if not has_valid_distr_no:
        existing_review_row = (
            ClientDistribution.objects.filter(
                distr_no="",
                source_row_hash=row_data["source_row_hash"],
            )
            .order_by("id")
            .first()
        )
        if existing_review_row is not None:
            apply_excel_row(existing_review_row, row_data)
            return existing_review_row
        return ClientDistribution.objects.create(**row_data)

    if is_duplicate_row:
        existing_duplicate = (
            ClientDistribution.objects.filter(
                Q(distr_no=distr_no) | Q(excel_distr_no=distr_no),
                source_row_hash=row_data["source_row_hash"],
            )
            .order_by("id")
            .first()
        )
        if existing_duplicate is not None:
            apply_excel_row(existing_duplicate, row_data)
            IgnoredDistributionNumber.objects.filter(distr_no=distr_no).delete()
            return existing_duplicate
        distribution = ClientDistribution.objects.create(**row_data)
        IgnoredDistributionNumber.objects.filter(distr_no=distr_no).delete()
        return distribution

    existing = (
        ClientDistribution.objects.filter(Q(distr_no=distr_no) | Q(excel_distr_no=distr_no))
        .order_by("id")
        .first()
    )
    if existing is None:
        distribution = ClientDistribution.objects.create(**row_data)
        IgnoredDistributionNumber.objects.filter(distr_no=distr_no).delete()
        return distribution

    apply_excel_row(existing, row_data)
    IgnoredDistributionNumber.objects.filter(distr_no=distr_no).delete()
    return existing


def apply_excel_row(distribution: ClientDistribution, row_data: dict[str, object]) -> None:
    was_placeholder = distribution.is_placeholder
    was_archived = distribution.state == ClientDistribution.RecordState.ARCHIVED
    manual_overrides = set((distribution.manual_overrides or {}).keys())
    protected_fields = {"manual_distr_no"}
    protected_fields.update(manual_overrides)
    if distribution.manual_distr_no:
        protected_fields.add("distr_no")
    for field, value in row_data.items():
        if field == "excel_data":
            distribution.excel_data = value
            continue
        if field in protected_fields:
            continue
        setattr(distribution, field, value)
    if distribution.is_placeholder:
        distribution.is_placeholder = False
    if distribution.state == ClientDistribution.RecordState.ARCHIVED:
        distribution.state = ClientDistribution.RecordState.ACTIVE
        distribution.archived_at = None
        distribution.disappeared_at = None
    distribution.save()
    if was_placeholder or was_archived:
        XmlImport.objects.filter(distribution=distribution).update(match_status=XmlImport.MatchStatus.MATCHED)
        ClientChangeLog.objects.create(
            distribution=distribution,
            field_name="excel_placeholder_linked",
            old_value="placeholder",
            new_value=f"Excel row linked to Distr no. {distribution.distr_no}",
        )


def normalized_distribution_data(row: ExcelRow, distr_no: str, batch: ImportBatch) -> dict[str, object]:
    curator_code = normalize_distribution_no(row.data.get("curator_code")) or clean_text(row.data.get("curator_code"))
    data = {
        "distr_no": distr_no,
        "raw_distr_no": clean_text(row.data.get("distr_no")),
        "excel_distr_no": distr_no,
        "client_title": clean_text(row.data.get("client_title")),
        "phone": clean_text(row.data.get("phone")),
        "contact_name": clean_text(row.data.get("contact_name")),
        "special": clean_text(row.data.get("special")),
        "curator_code": curator_code,
        "curator_name": CURATOR_NAMES.get(curator_code, ""),
        "email": clean_text(row.data.get("email")),
        "installation_date": normalize_excel_date(row.data.get("installation_date")),
        "payed_till": normalize_excel_date(row.data.get("payed_till")),
        "state": ClientDistribution.RecordState.ACTIVE,
        "disappeared_at": None,
        "archived_at": None,
        "last_seen_import": batch,
        "last_excel_row": row.row_number,
        "source_row_hash": row_hash(row, distr_no),
    }
    data["excel_data"] = {
        key: serialize_excel_value(value)
        for key, value in data.items()
        if key
        in {
            "distr_no",
            "client_title",
            "phone",
            "contact_name",
            "special",
            "curator_code",
            "curator_name",
            "email",
            "installation_date",
            "payed_till",
        }
    }
    return data


def serialize_excel_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def normalize_excel_date(value: object) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        return date(1899, 12, 30) + timedelta(days=int(value))
    text = str(value).strip()
    if not text or text in {"0", "00.00.0000"}:
        return None
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def clean_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value).strip()


def row_hash(row: ExcelRow, distr_no: str) -> str:
    parts = [distr_no]
    for key in sorted(row.data):
        parts.append(f"{key}={clean_text(row.data[key])}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _issue(
    batch: ImportBatch,
    level: str,
    source_ref: str,
    issue_type: str,
    description: str,
    context: dict | None = None,
) -> None:
    ImportIssue.objects.create(
        batch=batch,
        level=level,
        source="excel",
        source_ref=source_ref,
        issue_type=issue_type,
        description=description,
        context=context or {},
    )


def _finish_excel_batch(batch: ImportBatch, *, total: int, success: int, warnings: int, errors: int) -> None:
    batch.total_items = total
    batch.success_items = success
    batch.warning_items = warnings
    batch.error_items = errors
    batch.finished_at = timezone.now()
    if errors:
        batch.status = ImportBatch.Status.FAILED if not success else ImportBatch.Status.COMPLETED_WITH_WARNINGS
    elif warnings:
        batch.status = ImportBatch.Status.COMPLETED_WITH_WARNINGS
    else:
        batch.status = ImportBatch.Status.COMPLETED
    batch.save()
