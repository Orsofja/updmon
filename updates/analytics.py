from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from statistics import mean

from django.db.models import Count
from django.utils import timezone

from .models import ClientDistribution, StatusThreshold, UpdateEvent
from .regularity import format_decimal
from .status_engine import get_update_status


def build_analytics(today: date | None = None) -> dict:
    today = today or timezone.localdate()
    thresholds = StatusThreshold.current()
    distributions = list(ClientDistribution.objects.exclude(state=ClientDistribution.RecordState.ARCHIVED))
    color_counts = Counter()
    curator_stats: dict[str, Counter] = defaultdict(Counter)
    worsened = []
    returned_green = []

    for distribution in distributions:
        status = get_update_status(distribution, today=today, thresholds=thresholds)
        color_counts[status.color] += 1
        curator = distribution.curator_name or distribution.curator_code or "Без куратора"
        curator_stats[curator][status.color] += 1
        if status.color in {"yellow", "orange", "red"}:
            worsened.append({"distribution": distribution, "status": status})
        if status.color == "green" and had_long_gap_before_latest(distribution.distr_no, thresholds.green_max_days):
            returned_green.append({"distribution": distribution, "status": status})

    monthly_updates = Counter(event.event_date.strftime("%Y-%m") for event in UpdateEvent.objects.all())
    kind_stats = Counter(dict(UpdateEvent.objects.values_list("kind").annotate(count=Count("id"))))
    intervals = update_intervals()

    docs_events = (
        UpdateEvent.objects.exclude(docs__isnull=True)
        .order_by("-event_date", "-event_time")[:50]
    )

    average_interval = round(mean(intervals), 1) if intervals else None
    return {
        "color_counts": dict(color_counts),
        "monthly_updates": dict(sorted(monthly_updates.items())),
        "kind_stats": dict(kind_stats),
        "curator_stats": {curator: dict(counter) for curator, counter in curator_stats.items()},
        "average_interval": average_interval,
        "average_interval_display": format_decimal(average_interval) if average_interval is not None else None,
        "max_interval": max(intervals) if intervals else None,
        "docs_dynamics": [
            {"date": event.event_date.isoformat(), "docs": event.docs, "distr_no": event.distr_no}
            for event in reversed(list(docs_events))
        ],
        "worsened": worsened[:50],
        "returned_green": returned_green[:50],
    }


def update_intervals() -> list[int]:
    intervals: list[int] = []
    distr_nos = UpdateEvent.objects.values_list("distr_no", flat=True).distinct()
    for distr_no in distr_nos:
        dates = list(UpdateEvent.objects.filter(distr_no=distr_no).order_by("event_date", "event_time").values_list("event_date", flat=True))
        for previous, current in zip(dates, dates[1:]):
            intervals.append((current - previous).days)
    return intervals


def had_long_gap_before_latest(distr_no: str, green_max_days: int) -> bool:
    events = list(UpdateEvent.objects.filter(distr_no=distr_no).order_by("-event_date", "-event_time")[:2])
    if len(events) < 2:
        return False
    return (events[0].event_date - events[1].event_date).days > green_max_days
