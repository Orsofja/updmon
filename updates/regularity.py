from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from django.utils import timezone

from .models import ClientDistribution, StatusThreshold, UpdateEvent


REGULARITY_LABELS = {
    "regular": "Обновляется регулярно",
    "irregular": "Обновляется нерегулярно",
    "insufficient_history": "Недостаточно истории для оценки",
}


def format_decimal(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return f"{value:.1f}".replace(".", ",")


def interval_word(count: int) -> str:
    if count % 10 == 1 and count % 100 != 11:
        return "интервал"
    if count % 10 in {2, 3, 4} and count % 100 not in {12, 13, 14}:
        return "интервала"
    return "интервалов"


@dataclass(frozen=True)
class RegularityResult:
    classification: str
    label: str
    analysis_days: int
    allowed_gap_days: int
    exceedance_limit: int
    unique_update_dates: int
    average_interval_days: float | None
    max_interval_days: int | None
    exceedance_count: int
    explanation: str

    @property
    def average_interval_display(self) -> str:
        if self.average_interval_days is None:
            return "-"
        return f"{format_decimal(self.average_interval_days)} дня"

    @property
    def max_interval_display(self) -> str:
        if self.max_interval_days is None:
            return "-"
        return f"{self.max_interval_days} дней"


def regularity_settings(thresholds: StatusThreshold | None = None) -> tuple[int, int, int]:
    thresholds = thresholds or StatusThreshold.current()
    return (
        thresholds.regularity_analysis_days,
        thresholds.effective_regularity_allowed_gap_days,
        thresholds.regularity_exceedance_limit,
    )


def update_dates_for_distribution(
    distr_no: str,
    *,
    today: date | None = None,
    thresholds: StatusThreshold | None = None,
) -> list[date]:
    today = today or timezone.localdate()
    analysis_days, _allowed_gap_days, _exceedance_limit = regularity_settings(thresholds)
    start_date = today - timedelta(days=analysis_days)
    return list(
        UpdateEvent.objects.filter(
            distr_no=distr_no,
            kind__in=["I", "P", "R"],
            event_date__gte=start_date,
            event_date__lte=today,
        )
        .order_by("event_date")
        .values_list("event_date", flat=True)
        .distinct()
    )


def calculate_regularity(
    distribution: ClientDistribution,
    *,
    today: date | None = None,
    thresholds: StatusThreshold | None = None,
) -> RegularityResult:
    today = today or timezone.localdate()
    thresholds = thresholds or StatusThreshold.current()
    dates = update_dates_for_distribution(distribution.distr_no, today=today, thresholds=thresholds)
    return calculate_regularity_from_dates(dates, thresholds=thresholds)


def calculate_regularity_from_dates(
    dates: list[date],
    *,
    thresholds: StatusThreshold | None = None,
) -> RegularityResult:
    thresholds = thresholds or StatusThreshold.current()
    analysis_days, allowed_gap_days, exceedance_limit = regularity_settings(thresholds)
    dates = sorted(set(dates))
    if len(dates) < 3:
        return RegularityResult(
            classification="insufficient_history",
            label=REGULARITY_LABELS["insufficient_history"],
            analysis_days=analysis_days,
            allowed_gap_days=allowed_gap_days,
            exceedance_limit=exceedance_limit,
            unique_update_dates=len(dates),
            average_interval_days=None,
            max_interval_days=None,
            exceedance_count=0,
            explanation="За анализируемый период найдено меньше трех уникальных дат обновления.",
        )

    intervals = [(current - previous).days for previous, current in zip(dates, dates[1:])]
    exceedance_count = sum(1 for interval in intervals if interval > allowed_gap_days)
    average_interval = round(sum(intervals) / len(intervals), 1)
    max_interval = max(intervals)

    if exceedance_count >= exceedance_limit:
        classification = "irregular"
        explanation = (
            f"За анализируемый период обнаружено {exceedance_count} {interval_word(exceedance_count)} "
            f"больше {allowed_gap_days} дня. Порог нерегулярности — {exceedance_limit} превышения."
        )
    else:
        classification = "regular"
        explanation = (
            f"Обнаружено {exceedance_count} {interval_word(exceedance_count)} больше {allowed_gap_days} дня. "
            f"Порог нерегулярности — {exceedance_limit} превышения."
        )

    return RegularityResult(
        classification=classification,
        label=REGULARITY_LABELS[classification],
        analysis_days=analysis_days,
        allowed_gap_days=allowed_gap_days,
        exceedance_limit=exceedance_limit,
        unique_update_dates=len(dates),
        average_interval_days=average_interval,
        max_interval_days=max_interval,
        exceedance_count=exceedance_count,
        explanation=explanation,
    )
