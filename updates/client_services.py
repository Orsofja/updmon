from __future__ import annotations

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import ClientChangeLog, ClientDistribution, ImportIssue, XmlImport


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
        for field in EDITABLE_FIELDS:
            old_value = "" if is_new else stringify(old_values.get(field))
            new_value = stringify(new_values.get(field))
            if is_new or old_value != new_value:
                ClientChangeLog.objects.create(
                    distribution=distribution,
                    changed_by=user if getattr(user, "is_authenticated", False) else None,
                    field_name=field,
                    old_value=old_value,
                    new_value=new_value,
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
    return distribution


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
