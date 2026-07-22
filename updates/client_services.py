from __future__ import annotations

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .action_log import log_user_action
from .models import ClientChangeLog, ClientDistribution, ClientPresenceHistory, ImportIssue, XmlImport


EDITABLE_FIELDS = [
    "distr_no",
    "manual_distr_no",
    "client_title",
    "phone",
    "contact_name",
    "special",
    "curator_code",
    "curator_name",
    "email",
    "installation_date",
    "payed_till",
    "state",
]

MANUAL_OVERRIDE_FIELDS = {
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


def save_client_distribution_form(form, user=None) -> ClientDistribution:
    distribution = form.instance
    is_new = distribution.pk is None
    old_values = {}
    old_excel_data = {}
    old_manual_overrides = {}
    if not is_new:
        old = ClientDistribution.objects.get(pk=distribution.pk)
        old_values = {field: getattr(old, field) for field in EDITABLE_FIELDS}
        old_excel_data = old.excel_data or {}
        old_manual_overrides = old.manual_overrides or {}

    with transaction.atomic():
        distribution = form.save()
        manual_overrides = dict(distribution.manual_overrides or old_manual_overrides)
        if form.cleaned_data.get("clear_manual_override"):
            manual_overrides.pop("distr_no", None)
        for field in MANUAL_OVERRIDE_FIELDS:
            current_value = stringify(getattr(distribution, field))
            excel_value = stringify(old_excel_data.get(field, ""))
            if field == "distr_no" and distribution.manual_distr_no:
                manual_overrides[field] = current_value
            elif field != "distr_no" and current_value != excel_value:
                manual_overrides[field] = current_value
            elif field in manual_overrides:
                manual_overrides.pop(field, None)
        distribution.manual_overrides = manual_overrides
        distribution.save(update_fields=["manual_overrides", "updated_at"])
        new_values = {field: getattr(distribution, field) for field in EDITABLE_FIELDS}
        changed_fields = []
        for field in EDITABLE_FIELDS:
            old_value = "" if is_new else stringify(old_values.get(field))
            new_value = stringify(new_values.get(field))
            if is_new or old_value != new_value:
                changed_fields.append(field)
                ClientChangeLog.objects.create(
                    distribution=distribution,
                    changed_by=user if getattr(user, "is_authenticated", False) else None,
                    field_name=field,
                    old_value=old_value,
                    new_value=new_value,
                )
        if changed_fields:
            log_user_action(
                actor=user,
                distribution=distribution,
                action_type="client_created" if is_new else "client_updated",
                title="Создана клиентская запись" if is_new else "Изменены данные клиента",
                description=f"Измененные поля: {', '.join(changed_fields)}",
                metadata={"fields": changed_fields},
            )
        linked_xml = link_unmatched_xml_to_distribution(distribution)
        resolve_distribution_number_issues(distribution, user=user)
        if distribution.is_placeholder and distribution.state == ClientDistribution.RecordState.ARCHIVED:
            distribution.state = ClientDistribution.RecordState.ACTIVE
            distribution.archived_at = None
            distribution.disappeared_at = None
            distribution.is_placeholder = False
            distribution.save(update_fields=["state", "archived_at", "disappeared_at", "is_placeholder", "updated_at"])
        elif distribution.is_placeholder and distribution.client_title and not distribution.client_title.startswith("Дистрибутив без клиента"):
            distribution.is_placeholder = False
            distribution.save(update_fields=["is_placeholder", "updated_at"])
        if linked_xml:
            ClientChangeLog.objects.create(
                distribution=distribution,
                changed_by=user if getattr(user, "is_authenticated", False) else None,
                field_name="xml_linked",
                old_value="0",
                new_value=str(linked_xml),
            )
            log_user_action(
                actor=user,
                distribution=distribution,
                action_type="xml_linked",
                title="Связаны ранее загруженные XML",
                description=f"Связано XML-импортов: {linked_xml}",
                metadata={"linked_xml": linked_xml},
            )
        distribution = merge_primary_placeholder_from_manual_split(form, distribution, user=user)
        for extra_distribution in create_extra_distributions_from_manual_split(form, distribution, user=user):
            linked_xml = link_unmatched_xml_to_distribution(extra_distribution)
            resolve_distribution_number_issues(extra_distribution, user=user)
            if linked_xml:
                ClientChangeLog.objects.create(
                    distribution=extra_distribution,
                    changed_by=user if getattr(user, "is_authenticated", False) else None,
                    field_name="xml_linked",
                    old_value="0",
                    new_value=str(linked_xml),
                )
                log_user_action(
                    actor=user,
                    distribution=extra_distribution,
                    action_type="xml_linked",
                    title="Связаны ранее загруженные XML",
                    description=f"Связано XML-импортов: {linked_xml}",
                    metadata={"linked_xml": linked_xml},
                )
    return distribution


def merge_primary_placeholder_from_manual_split(form, source: ClientDistribution, user=None) -> ClientDistribution:
    parts = getattr(form, "_distr_no_parts", [])
    if not parts:
        return source
    placeholder = (
        ClientDistribution.objects.filter(distr_no=parts[0], is_placeholder=True)
        .exclude(pk=source.pk)
        .order_by("id")
        .first()
    )
    if placeholder is None:
        return source

    raw_input = getattr(form, "_raw_distr_no_input", "")
    primary = link_placeholder_to_existing_client(placeholder, source, user=user)
    if raw_input and primary.raw_distr_no != raw_input:
        primary.raw_distr_no = raw_input
        primary.save(update_fields=["raw_distr_no", "updated_at"])
    XmlImport.objects.filter(distribution=source).update(distribution=primary)
    ClientPresenceHistory.objects.filter(distribution=source).update(distribution=primary)
    ClientChangeLog.objects.filter(distribution=source).update(distribution=primary)
    source.delete()
    return primary


def create_extra_distributions_from_manual_split(form, source: ClientDistribution, user=None) -> list[ClientDistribution]:
    parts = getattr(form, "_distr_no_parts", [])
    raw_input = getattr(form, "_raw_distr_no_input", "")
    if len(parts) <= 1:
        return []

    created = []
    for distr_no in parts[1:]:
        placeholder = ClientDistribution.objects.filter(distr_no=distr_no, is_placeholder=True).order_by("id").first()
        if placeholder:
            extra = link_placeholder_to_existing_client(placeholder, source, user=user)
        else:
            extra = clone_distribution_for_distr_no(source, distr_no, raw_distr_no=raw_input or source.raw_distr_no, user=user)
        created.append(extra)
    return created


def split_merged_distribution_into_existing_client(merged: ClientDistribution, source: ClientDistribution, parts: list[str], user=None) -> ClientDistribution:
    primary = None
    for index, distr_no in enumerate(parts):
        existing = ClientDistribution.objects.filter(distr_no=distr_no).exclude(pk=merged.pk).order_by("id").first()
        if existing:
            target = link_placeholder_to_existing_client(existing, source, user=user) if existing.is_placeholder else existing
        else:
            target = clone_distribution_for_distr_no(source, distr_no, raw_distr_no=merged.raw_distr_no or merged.distr_no, user=user)
        if index == 0:
            primary = target
        XmlImport.objects.filter(xml_distr_no=distr_no).update(distribution=target, match_status=XmlImport.MatchStatus.MATCHED)
    XmlImport.objects.filter(distribution=merged).update(distribution=primary)
    ClientPresenceHistory.objects.filter(distribution=merged).update(distribution=primary)
    ClientChangeLog.objects.filter(distribution=merged).update(distribution=primary)
    merged.delete()
    return primary or source


def clone_distribution_for_distr_no(source: ClientDistribution, distr_no: str, *, raw_distr_no: str = "", user=None) -> ClientDistribution:
    extra = ClientDistribution.objects.create(
        distr_no=distr_no,
        raw_distr_no=raw_distr_no,
        excel_distr_no="",
        manual_distr_no=distr_no,
        excel_data=dict(source.excel_data or {}),
        manual_overrides=dict(source.manual_overrides or {}),
        is_placeholder=False,
        client_title=source.client_title,
        phone=source.phone,
        contact_name=source.contact_name,
        special=source.special,
        curator_code=source.curator_code,
        curator_name=source.curator_name,
        email=source.email,
        installation_date=source.installation_date,
        payed_till=source.payed_till,
        state=source.state,
        disappeared_at=source.disappeared_at,
        archived_at=source.archived_at,
        restored_at=source.restored_at,
        last_seen_import=source.last_seen_import,
        last_excel_row=source.last_excel_row,
        source_row_hash=f"{source.source_row_hash}:{distr_no}"[:64] if source.source_row_hash else "",
        distribution_version=source.distribution_version,
        package_net_count=source.package_net_count,
        package_technol_type=source.package_technol_type,
        tech_processor=source.tech_processor,
        tech_memory=source.tech_memory,
        tech_windows=source.tech_windows,
        tech_ms_office=source.tech_ms_office,
        tech_browser=source.tech_browser,
        tech_email_client=source.tech_email_client,
        tech_base_path=source.tech_base_path,
        tech_receive_dir=source.tech_receive_dir,
        tech_temp_dir=source.tech_temp_dir,
        tech_info_source_filename=source.tech_info_source_filename,
        tech_info_updated_at=source.tech_info_updated_at,
    )
    ClientChangeLog.objects.create(
        distribution=extra,
        changed_by=user if getattr(user, "is_authenticated", False) else None,
        field_name="distr_no_split",
        old_value=source.distr_no,
        new_value=distr_no,
    )
    log_user_action(
        actor=user,
        distribution=extra,
        action_type="distribution_split",
        title="Создана запись при разделении Distr no.",
        description=f"Из номера {source.distr_no} создан Distr no. {distr_no}",
        metadata={"source_distr_no": source.distr_no, "new_distr_no": distr_no},
    )
    return extra


def link_placeholder_to_existing_client(placeholder: ClientDistribution, source: ClientDistribution, user=None) -> ClientDistribution:
    old_title = placeholder.client_title
    placeholder.client_title = source.client_title
    placeholder.phone = source.phone
    placeholder.contact_name = source.contact_name
    placeholder.special = source.special
    placeholder.curator_code = source.curator_code
    placeholder.curator_name = source.curator_name
    placeholder.email = source.email
    placeholder.installation_date = source.installation_date
    placeholder.payed_till = source.payed_till
    placeholder.excel_data = dict(source.excel_data or {})
    placeholder.manual_overrides = dict(source.manual_overrides or {})
    placeholder.manual_distr_no = placeholder.distr_no
    placeholder.is_placeholder = False
    placeholder.state = ClientDistribution.RecordState.ACTIVE
    placeholder.archived_at = None
    placeholder.disappeared_at = None
    placeholder.last_seen_import = source.last_seen_import
    placeholder.last_excel_row = source.last_excel_row
    placeholder.save()
    XmlImport.objects.filter(xml_distr_no=placeholder.distr_no).update(distribution=placeholder, match_status=XmlImport.MatchStatus.MATCHED)
    ClientChangeLog.objects.create(
        distribution=placeholder,
        changed_by=user if getattr(user, "is_authenticated", False) else None,
        field_name="placeholder_linked_to_client",
        old_value=old_title,
        new_value=f"{source.client_title or 'Без названия'} ({source.distr_no})",
    )
    log_user_action(
        actor=user,
        distribution=placeholder,
        action_type="placeholder_linked",
        title="Дистрибутив без клиента связан с клиентом",
        description=f"Distr no. {placeholder.distr_no} связан с {source.client_title or 'Без названия'}",
        metadata={"source_distribution_id": source.pk, "source_distr_no": source.distr_no},
    )
    return placeholder


def link_unmatched_xml_to_distribution(distribution: ClientDistribution) -> int:
    if not distribution.distr_no:
        return 0
    queryset = XmlImport.objects.filter(xml_distr_no=distribution.distr_no).filter(
        Q(distribution__isnull=True) | Q(distribution=distribution)
    )
    count = queryset.update(distribution=distribution, match_status=XmlImport.MatchStatus.MATCHED)
    return count


def resolve_distribution_number_issues(distribution: ClientDistribution, user=None) -> int:
    if not distribution.raw_distr_no:
        return 0
    now = timezone.now()
    issues = ImportIssue.objects.filter(
        resolved_at__isnull=True,
        issue_type__in=["missing_distr_no", "invalid_distr_no"],
    )
    if distribution.raw_distr_no:
        issues = issues.filter(context__raw_distr_no=distribution.raw_distr_no)
    updated = issues.update(
        resolved_at=now,
        resolved_by=user if getattr(user, "is_authenticated", False) else None,
        resolution_note=f"Исправлено в карточке Distr no. {distribution.distr_no}",
    )
    return updated


def stringify(value) -> str:
    if value is None:
        return ""
    return str(value)
