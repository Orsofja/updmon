from __future__ import annotations

from pathlib import Path

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import BankSnapshot, ClientDistribution, ClientPresenceHistory, ImportBatch, ImportIssue, StatusThreshold, UpdateEvent, XmlImport
from .xml_parser import ParsedXml, XmlParseError, parse_xml_bytes


def import_xml_content(content: bytes, filename: str, batch: ImportBatch | None = None, uploaded_by=None) -> XmlImport:
    owns_batch = batch is None
    if batch is None:
        batch = ImportBatch.objects.create(
            import_type=ImportBatch.ImportType.XML_SINGLE,
            source_name=filename,
            uploaded_by=uploaded_by,
        )

    try:
        parsed = parse_xml_bytes(content, filename)
    except XmlParseError as exc:
        xml_import = XmlImport.objects.create(
            batch=batch,
            source_filename=filename,
            match_status=XmlImport.MatchStatus.PARSE_ERROR,
        )
        _issue(batch, "error", filename, "xml_parse_error", f"XML не прочитан: {exc}")
        _finish_batch(batch, owns_batch, success=0, warnings=0, errors=1)
        return xml_import

    with transaction.atomic():
        distribution, match_status = match_distribution(parsed)
        xml_import = XmlImport.objects.create(
            batch=batch,
            distribution=distribution,
            source_filename=filename,
            file_distr_no=parsed.file_distr_no,
            xml_distr_no=parsed.xml_distr_no,
            match_status=match_status,
            raw_xml_json=parsed.raw_json,
        )

        warnings, errors = register_matching_issues(batch, parsed, filename, match_status)
        if parsed.bank_snapshot is None:
            _issue(batch, "error", filename, "bank_snapshot_missing", "В XML не найден элемент ib/RLAW398")
            errors += 1
        else:
            create_bank_snapshot(xml_import, parsed)
            if parsed.bank_snapshot.violations:
                warnings += 1
                _issue(
                    batch,
                    "warning",
                    filename,
                    "bank_integrity_violation",
                    "; ".join(parsed.bank_snapshot.violations),
                )

        added_events = add_update_events(xml_import, parsed)
        unmatched_status = handle_unmatched_xml_distribution(xml_import, parsed)
        if unmatched_status == "archived":
            warnings += 1
            _issue(
                batch,
                "warning",
                filename,
                "old_xml_without_client_archived",
                f"XML по Distr no. {parsed.xml_distr_no} старше порога и добавлен в архив как дистрибутив без клиента",
            )
        elif unmatched_status == "active":
            warnings += 1
            _issue(
                batch,
                "warning",
                filename,
                "xml_without_client_placeholder",
                f"XML по Distr no. {parsed.xml_distr_no} добавлен как активный дистрибутив без клиента",
            )
        elif unmatched_status == "no_valid_update_date":
            warnings += 1
            _issue(
                batch,
                "warning",
                filename,
                "xml_without_client_no_valid_update_date",
                f"XML по Distr no. {parsed.xml_distr_no} не архивирован автоматически: нет корректной даты обновления",
            )
        batch.summary = {
            **batch.summary,
            "last_xml": filename,
            "last_added_events": added_events,
            "last_unmatched_xml_status": unmatched_status,
        }

    _finish_batch(batch, owns_batch, success=1 if errors == 0 else 0, warnings=warnings, errors=errors)
    return xml_import


def import_xml_path(path: str | Path, batch: ImportBatch | None = None, uploaded_by=None) -> XmlImport:
    file_path = Path(path)
    return import_xml_content(file_path.read_bytes(), file_path.name, batch=batch, uploaded_by=uploaded_by)


def match_distribution(parsed: ParsedXml):
    if parsed.file_distr_no and parsed.xml_distr_no and parsed.file_distr_no != parsed.xml_distr_no:
        return None, XmlImport.MatchStatus.FILE_XML_MISMATCH

    candidates = ClientDistribution.objects.filter(distr_no=parsed.xml_distr_no).exclude(
        state=ClientDistribution.RecordState.ARCHIVED
    )
    count = candidates.count()
    if count == 0:
        return None, XmlImport.MatchStatus.CLIENT_NOT_FOUND
    if count > 1:
        return None, XmlImport.MatchStatus.AMBIGUOUS_CLIENT
    return candidates.first(), XmlImport.MatchStatus.MATCHED


def register_matching_issues(batch: ImportBatch, parsed: ParsedXml, filename: str, match_status: str) -> tuple[int, int]:
    warnings = 0
    errors = 0
    if parsed.file_distr_no and parsed.xml_distr_no and parsed.file_distr_no != parsed.xml_distr_no:
        errors += 1
        _issue(
            batch,
            "error",
            filename,
            "file_xml_distr_mismatch",
            f"Номер в имени файла {parsed.file_distr_no} не совпадает с nDistr {parsed.xml_distr_no}",
        )
        return warnings, errors

    if match_status == XmlImport.MatchStatus.CLIENT_NOT_FOUND:
        warnings += 1
        _issue(batch, "warning", filename, "client_not_found", f"Клиент с Distr no. {parsed.xml_distr_no} не найден")
    elif match_status == XmlImport.MatchStatus.AMBIGUOUS_CLIENT:
        warnings += 1
        _issue(batch, "warning", filename, "ambiguous_client", f"Найдено несколько клиентов с Distr no. {parsed.xml_distr_no}")
    return warnings, errors


def create_bank_snapshot(xml_import: XmlImport, parsed: ParsedXml) -> BankSnapshot:
    snapshot = parsed.bank_snapshot
    return BankSnapshot.objects.create(
        xml_import=xml_import,
        distr_no=snapshot.distr_no,
        directory=snapshot.directory,
        name=snapshot.name,
        n_cat=snapshot.n_cat,
        n_texts=snapshot.n_texts,
        n3=snapshot.n3,
        n4=snapshot.n4,
        n5=snapshot.n5,
        n6=snapshot.n6,
        compliance=snapshot.compliance,
        integrity_status=snapshot.integrity_status,
        violations=snapshot.violations,
    )


def add_update_events(xml_import: XmlImport, parsed: ParsedXml) -> int:
    added = 0
    for event in parsed.update_events:
        try:
            _, created = UpdateEvent.objects.get_or_create(
                distr_no=parsed.xml_distr_no,
                event_date=event.date,
                event_time=event.time,
                docs=event.docs,
                kind=event.kind,
                complect=event.complect,
                defaults={
                    "xml_import": xml_import,
                    "source_slot": event.source_slot,
                    "sysdate": event.sysdate,
                },
            )
        except IntegrityError:
            created = False
        if created:
            added += 1
    return added


def handle_unmatched_xml_distribution(xml_import: XmlImport, parsed: ParsedXml) -> str:
    if xml_import.match_status != XmlImport.MatchStatus.CLIENT_NOT_FOUND or not parsed.xml_distr_no:
        return ""

    latest_event_date = max((event.date for event in parsed.update_events), default=None)
    threshold = StatusThreshold.current()
    today = timezone.localdate()
    should_archive = latest_event_date is not None and latest_event_date <= today - threshold.archive_after_delta
    status = "archived" if should_archive else ("no_valid_update_date" if latest_event_date is None else "active")

    distribution, created = ClientDistribution.objects.get_or_create(
        distr_no=parsed.xml_distr_no,
        defaults={
            "raw_distr_no": parsed.xml_distr_no,
            "excel_distr_no": "",
            "client_title": f"Дистрибутив без клиента {parsed.xml_distr_no}",
            "is_placeholder": True,
            "state": ClientDistribution.RecordState.ARCHIVED if should_archive else ClientDistribution.RecordState.ACTIVE,
            "disappeared_at": latest_event_date,
            "archived_at": timezone.now() if should_archive else None,
        },
    )

    if not created:
        changed_fields = ["updated_at"]
        if not distribution.is_placeholder:
            distribution.is_placeholder = True
            changed_fields.append("is_placeholder")
        if distribution.raw_distr_no != parsed.xml_distr_no:
            distribution.raw_distr_no = parsed.xml_distr_no
            changed_fields.append("raw_distr_no")
        if should_archive and distribution.state != ClientDistribution.RecordState.ARCHIVED:
            distribution.state = ClientDistribution.RecordState.ARCHIVED
            changed_fields.append("state")
        if should_archive and distribution.archived_at is None:
            distribution.archived_at = timezone.now()
            changed_fields.append("archived_at")
        if latest_event_date is not None and distribution.disappeared_at is None:
            distribution.disappeared_at = latest_event_date
            changed_fields.append("disappeared_at")
        if len(changed_fields) > 1:
            distribution.save(update_fields=changed_fields)

    xml_import.distribution = distribution
    xml_import.save(update_fields=["distribution", "updated_at"])
    if created:
        ClientPresenceHistory.objects.create(
            distribution=distribution,
            batch=xml_import.batch,
            event_type=ClientPresenceHistory.EventType.ARCHIVED if should_archive else ClientPresenceHistory.EventType.SEEN,
            event_date=today,
            note="Автоматически создан по XML без клиента",
        )
    return status


def _issue(batch: ImportBatch, level: str, source_ref: str, issue_type: str, description: str) -> None:
    ImportIssue.objects.create(
        batch=batch,
        level=level,
        source="xml",
        source_ref=source_ref,
        issue_type=issue_type,
        description=description,
    )


def _finish_batch(batch: ImportBatch, owns_batch: bool, success: int, warnings: int, errors: int) -> None:
    batch.total_items += 1
    batch.success_items += success
    batch.warning_items += warnings
    batch.error_items += errors
    if owns_batch:
        batch.finished_at = timezone.now()
        if errors:
            batch.status = ImportBatch.Status.FAILED if not success else ImportBatch.Status.COMPLETED_WITH_WARNINGS
        elif warnings:
            batch.status = ImportBatch.Status.COMPLETED_WITH_WARNINGS
        else:
            batch.status = ImportBatch.Status.COMPLETED
    batch.save()
