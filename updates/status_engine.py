from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from django.db import transaction
from django.utils import timezone

from .models import ClientDistribution, ClientPresenceHistory, StatusThreshold, UpdateEvent


@dataclass(frozen=True)
class UpdateStatus:
    color: str
    label: str
    days_without_update: int | None
    last_update_at: datetime | None
    last_kind: str
    is_sos: bool = False


def status_interval_labels(thresholds: StatusThreshold) -> dict[str, str]:
    return {
        "green": f"0-{thresholds.green_max_days} дней",
        "yellow": f"{thresholds.green_max_days + 1}-{thresholds.yellow_max_days} дней",
        "orange": f"{thresholds.yellow_max_days + 1}-{thresholds.orange_max_days} дней",
        "red": f"{thresholds.orange_max_days + 1} дней и более",
        "gray": "Нет корректной даты",
    }


def get_update_status(
    distribution: ClientDistribution,
    *,
    today: date | None = None,
    thresholds: StatusThreshold | None = None,
) -> UpdateStatus:
    today = today or timezone.localdate()
    thresholds = thresholds or StatusThreshold.current()
    latest = latest_update_event(distribution.distr_no)
    return update_status_from_latest_event(latest, today=today, thresholds=thresholds)


def update_status_from_latest_event(
    latest: UpdateEvent | None,
    *,
    today: date | None = None,
    thresholds: StatusThreshold | None = None,
) -> UpdateStatus:
    today = today or timezone.localdate()
    thresholds = thresholds or StatusThreshold.current()
    if latest is None:
        return UpdateStatus(
            color="gray",
            label="Нет данных",
            days_without_update=None,
            last_update_at=None,
            last_kind="",
        )

    days_without_update = (today - latest.event_date).days
    last_update_at = datetime.combine(latest.event_date, latest.event_time)
    if days_without_update <= thresholds.green_max_days:
        return UpdateStatus("green", "Актуально", days_without_update, last_update_at, latest.kind)
    if days_without_update <= thresholds.yellow_max_days:
        return UpdateStatus("yellow", "Внимание", days_without_update, last_update_at, latest.kind)
    if days_without_update <= thresholds.orange_max_days:
        return UpdateStatus("orange", "Требуется связаться", days_without_update, last_update_at, latest.kind)
    return UpdateStatus("red", "SOS", days_without_update, last_update_at, latest.kind, is_sos=True)


def latest_update_event(distr_no: str) -> UpdateEvent | None:
    return (
        UpdateEvent.objects.filter(distr_no=distr_no)
        .order_by("-event_date", "-event_time", "-id")
        .first()
    )


def archive_missing_distributions(*, today: date | None = None, thresholds: StatusThreshold | None = None) -> int:
    today = today or timezone.localdate()
    thresholds = thresholds or StatusThreshold.current()
    archive_before_or_on = today - thresholds.archive_after_delta
    now = timezone.now()
    archived_count = 0

    with transaction.atomic():
        candidates = ClientDistribution.objects.filter(
            state=ClientDistribution.RecordState.MISSING,
            disappeared_at__lte=archive_before_or_on,
        )
        for distribution in candidates:
            distribution.state = ClientDistribution.RecordState.ARCHIVED
            distribution.archived_at = now
            distribution.save(update_fields=["state", "archived_at", "updated_at"])
            ClientPresenceHistory.objects.create(
                distribution=distribution,
                event_type=ClientPresenceHistory.EventType.ARCHIVED,
                event_date=today,
                note="Автоматически переведен в архив после отсутствия в актуальном списке",
            )
            archived_count += 1

    return archived_count


def restore_distribution(distribution: ClientDistribution, *, today: date | None = None) -> ClientDistribution:
    today = today or timezone.localdate()
    distribution.state = ClientDistribution.RecordState.ACTIVE
    distribution.disappeared_at = None
    distribution.archived_at = None
    distribution.restored_at = timezone.now()
    distribution.save(update_fields=["state", "disappeared_at", "archived_at", "restored_at", "updated_at"])
    ClientPresenceHistory.objects.create(
        distribution=distribution,
        event_type=ClientPresenceHistory.EventType.RESTORED,
        event_date=today,
        note="Восстановлен из архива",
    )
    return distribution
