from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import BankSnapshot, ClientDistribution, ClientPresenceHistory, CuratorAccount, IgnoredDistributionNumber, ImportBatch, ImportIssue, StatusThreshold, UpdateEvent, XmlImport
from .status_engine import get_update_status
from .xml_parser import ParsedXml, XmlParseError, parse_xml_bytes

STALE_UNMATCHED_XML_DAYS = 183
DEFAULT_WARNING_ACK_RESET_DAYS = 7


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
        unmatched_policy = unmatched_xml_policy(parsed, match_status)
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
        update_distribution_technical_info(distribution, parsed, xml_import)
        if unmatched_policy == "ignored_deleted":
            warnings += 1
            _issue(
                batch,
                "warning",
                filename,
                "deleted_xml_without_client_ignored",
                f"XML по Distr no. {parsed.xml_distr_no} проигнорирован: неопознанный дистрибутив ранее удален из рабочей базы",
            )
            added_events = 0
            unmatched_status = "ignored_deleted"
        elif unmatched_policy == "ignored_stale":
            warnings += 1
            _issue(
                batch,
                "warning",
                filename,
                "stale_xml_without_client_ignored",
                f"XML по Distr no. {parsed.xml_distr_no} старше полугода и проигнорирован: клиент не найден",
            )
            added_events = 0
            unmatched_status = "ignored_stale"
        else:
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
            if unmatched_status == "active":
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
                    f"XML по Distr no. {parsed.xml_distr_no} добавлен как активный дистрибутив без клиента: нет корректной даты обновления",
                )
        batch.summary = {
            **batch.summary,
            "last_xml": filename,
            "last_added_events": added_events,
            "last_unmatched_xml_status": unmatched_status,
        }

    _finish_batch(batch, owns_batch, success=1 if errors == 0 else 0, warnings=warnings, errors=errors)
    if errors == 0:
        reset_warning_acknowledgement_for_distribution(distribution)
    return xml_import


def curator_warning_acknowledgement_reset_days(distribution: ClientDistribution) -> int:
    curator = CuratorAccount.objects.filter(code=distribution.curator_code).first()
    if curator is None:
        return DEFAULT_WARNING_ACK_RESET_DAYS
    return max(1, min(curator.warning_acknowledgement_reset_days or DEFAULT_WARNING_ACK_RESET_DAYS, 365))


def should_reset_warning_acknowledgement(distribution: ClientDistribution, *, now=None, thresholds=None) -> bool:
    if distribution is None or distribution.warning_acknowledged_at is None:
        return False
    now = now or timezone.now()
    thresholds = thresholds or StatusThreshold.current()
    status = get_update_status(distribution, today=timezone.localdate(now), thresholds=thresholds)
    if status.color == "green":
        return True
    reset_after = timedelta(days=curator_warning_acknowledgement_reset_days(distribution))
    return now - distribution.warning_acknowledged_at >= reset_after


def reset_warning_acknowledgement_for_distribution(distribution: ClientDistribution | None) -> int:
    if not should_reset_warning_acknowledgement(distribution):
        return 0
    return ClientDistribution.objects.filter(pk=distribution.pk, warning_acknowledged_at__isnull=False).update(
        warning_acknowledged_at=None,
        warning_acknowledged_by=None,
        warning_acknowledged_from_status="",
        updated_at=timezone.now(),
    )


def technical_info_timestamp(parsed: ParsedXml, xml_import: XmlImport):
    latest_event = max(
        (
            timezone.datetime.combine(event.date, event.time)
            for event in parsed.update_events
            if event.date and event.time
        ),
        default=None,
    )
    if latest_event is not None:
        return timezone.make_aware(latest_event) if timezone.is_naive(latest_event) else latest_event
    return xml_import.imported_at


def update_distribution_technical_info(distribution: ClientDistribution | None, parsed: ParsedXml, xml_import: XmlImport) -> None:
    if distribution is None:
        return
    info = parsed.technical_info
    if not any(
        [
            info.processor,
            info.memory,
            info.windows,
            info.ms_office,
            info.browser,
            info.email_client,
            info.base_path,
            info.receive_dir,
            info.temp_dir,
            info.net_count,
            info.technol_type,
            info.distribution_version,
        ]
    ):
        return
    source_timestamp = technical_info_timestamp(parsed, xml_import)
    if distribution.tech_info_updated_at and source_timestamp < distribution.tech_info_updated_at:
        return

    distribution.distribution_version = info.distribution_version
    distribution.package_net_count = info.net_count
    distribution.package_technol_type = info.technol_type
    distribution.tech_processor = info.processor
    distribution.tech_memory = info.memory
    distribution.tech_windows = info.windows
    distribution.tech_ms_office = info.ms_office
    distribution.tech_browser = info.browser
    distribution.tech_email_client = info.email_client
    distribution.tech_base_path = info.base_path
    distribution.tech_receive_dir = info.receive_dir
    distribution.tech_temp_dir = info.temp_dir
    distribution.tech_info_source_filename = xml_import.source_filename
    distribution.tech_info_updated_at = source_timestamp
    distribution.save(
        update_fields=[
            "distribution_version",
            "package_net_count",
            "package_technol_type",
            "tech_processor",
            "tech_memory",
            "tech_windows",
            "tech_ms_office",
            "tech_browser",
            "tech_email_client",
            "tech_base_path",
            "tech_receive_dir",
            "tech_temp_dir",
            "tech_info_source_filename",
            "tech_info_updated_at",
            "updated_at",
        ]
    )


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


def latest_xml_event_date(parsed: ParsedXml):
    return max((event.date for event in parsed.update_events if event.date), default=None)


def unmatched_xml_policy(parsed: ParsedXml, match_status: str) -> str:
    if match_status != XmlImport.MatchStatus.CLIENT_NOT_FOUND or not parsed.xml_distr_no:
        return ""
    if IgnoredDistributionNumber.objects.filter(distr_no=parsed.xml_distr_no).exists():
        return "ignored_deleted"
    latest_event_date = latest_xml_event_date(parsed)
    if latest_event_date and latest_event_date <= timezone.localdate() - timedelta(days=STALE_UNMATCHED_XML_DAYS):
        return "ignored_stale"
    return "review"


def handle_unmatched_xml_distribution(xml_import: XmlImport, parsed: ParsedXml) -> str:
    if xml_import.match_status != XmlImport.MatchStatus.CLIENT_NOT_FOUND or not parsed.xml_distr_no:
        return ""

    latest_event_date = latest_xml_event_date(parsed)
    today = timezone.localdate()
    status = "no_valid_update_date" if latest_event_date is None else "active"

    distribution, created = ClientDistribution.objects.get_or_create(
        distr_no=parsed.xml_distr_no,
        defaults={
            "raw_distr_no": parsed.xml_distr_no,
            "excel_distr_no": "",
            "client_title": f"Дистрибутив без клиента {parsed.xml_distr_no}",
            "is_placeholder": True,
            "state": ClientDistribution.RecordState.ACTIVE,
            "disappeared_at": latest_event_date,
            "archived_at": None,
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
        if distribution.state != ClientDistribution.RecordState.ACTIVE:
            distribution.state = ClientDistribution.RecordState.ACTIVE
            changed_fields.append("state")
        if distribution.archived_at is not None:
            distribution.archived_at = None
            changed_fields.append("archived_at")
        if latest_event_date is not None and distribution.disappeared_at is None:
            distribution.disappeared_at = latest_event_date
            changed_fields.append("disappeared_at")
        if len(changed_fields) > 1:
            distribution.save(update_fields=changed_fields)

    xml_import.distribution = distribution
    xml_import.save(update_fields=["distribution", "updated_at"])
    update_distribution_technical_info(distribution, parsed, xml_import)
    if created:
        ClientPresenceHistory.objects.create(
            distribution=distribution,
            batch=xml_import.batch,
            event_type=ClientPresenceHistory.EventType.SEEN,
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
