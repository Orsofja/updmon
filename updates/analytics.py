from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import mean
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from .models import ClientDistribution, CuratorAccount, DistributionStatusSnapshot, StatusSnapshot, StatusThreshold, UpdateEvent
from .regularity import REGULARITY_LABELS, calculate_regularity, format_decimal
from .status_engine import get_update_status


STATUS_ORDER = ["red", "orange", "yellow", "green", "gray"]
STATUS_LABELS = {
    "red": "SOS",
    "orange": "Срочно",
    "yellow": "Внимание",
    "green": "Актуально",
    "gray": "Нет данных",
}
STATUS_FILTERS = {
    "red": {"color": "red"},
    "orange": {"color": "orange"},
    "yellow": {"color": "yellow"},
    "green": {"color": "green"},
    "gray": {"color": "gray"},
}
REGULARITY_ORDER = ["regular", "irregular", "insufficient_history"]


@dataclass(frozen=True)
class AnalyticsScope:
    is_admin: bool
    curator_code: str
    curator_label: str
    available_curators: list[dict]
    has_access: bool
    denied_message: str = ""


def distribution_url(**params) -> str:
    clean = {key: value for key, value in params.items() if value not in ("", None)}
    query = urlencode(clean)
    return f"{reverse('distribution_list')}?{query}" if query else reverse("distribution_list")


def percentage(count: int, total: int) -> str:
    if not total:
        return "0%"
    value = round(count * 100 / total, 1)
    return f"{format_decimal(value)}%"


def css_percentage(count: int, total: int) -> str:
    if not total:
        return "0%"
    value = round(count * 100 / total, 1)
    return f"{value:g}%"


def analytics_scope(user, requested_curator: str = "") -> AnalyticsScope:
    is_admin = bool(user.is_staff or user.is_superuser)
    available_curators = [
        {"code": item.code, "label": item.display_name}
        for item in CuratorAccount.objects.order_by("code")
    ]
    if is_admin:
        label = "Все кураторы"
        if requested_curator:
            label = next((item["label"] for item in available_curators if item["code"] == requested_curator), requested_curator)
        return AnalyticsScope(True, requested_curator, label, available_curators, True)

    account = CuratorAccount.objects.filter(user=user).first()
    if account is None:
        return AnalyticsScope(False, "", "", [], False, "Для вашей учётной записи не назначен кураторский код. Обратитесь к администратору.")
    return AnalyticsScope(False, account.code, account.display_name, [{"code": account.code, "label": account.display_name}], True)


def scoped_distributions(scope: AnalyticsScope):
    queryset = ClientDistribution.objects.exclude(state=ClientDistribution.RecordState.ARCHIVED)
    if not scope.has_access:
        return ClientDistribution.objects.none()
    if scope.curator_code:
        queryset = queryset.filter(curator_code=scope.curator_code)
    return queryset


def build_portfolio_rows(rows: list[dict], *, curator_code: str = "") -> list[dict]:
    total = len(rows)
    counts = Counter(row["status"].color for row in rows)
    return [
        {
            "key": color,
            "label": STATUS_LABELS[color],
            "count": counts[color],
            "percent": percentage(counts[color], total),
            "percent_width": css_percentage(counts[color], total),
            "href": distribution_url(curator=curator_code, **STATUS_FILTERS[color]),
        }
        for color in STATUS_ORDER
    ]


def build_distribution_context(queryset, *, today: date, thresholds: StatusThreshold) -> list[dict]:
    rows = []
    for distribution in queryset.order_by("client_title", "distr_no", "id"):
        status = get_update_status(distribution, today=today, thresholds=thresholds)
        regularity = calculate_regularity(distribution, today=today, thresholds=thresholds)
        rows.append({"distribution": distribution, "status": status, "regularity": regularity})
    return rows


def build_curator_comparison(today: date, thresholds: StatusThreshold) -> list[dict]:
    comparison = []
    for curator in CuratorAccount.objects.order_by("code"):
        rows = build_distribution_context(
            ClientDistribution.objects.exclude(state=ClientDistribution.RecordState.ARCHIVED).filter(curator_code=curator.code),
            today=today,
            thresholds=thresholds,
        )
        comparison.append(
            {
                "code": curator.code,
                "label": curator.display_name,
                "total": len(rows),
                "portfolio": build_portfolio_rows(rows, curator_code=curator.code),
            }
        )
    return comparison


def build_urgent_clients(rows: list[dict], curator_code: str = "") -> list[dict]:
    urgent = [row for row in rows if row["status"].color in {"red", "orange"}]
    urgent.sort(
        key=lambda row: (
            0 if row["status"].color == "red" else 1,
            -(row["status"].days_without_update or 0),
            row["distribution"].client_title,
        )
    )
    for row in urgent:
        row["href"] = distribution_url(q=row["distribution"].distr_no, curator=curator_code)
    return urgent[:25]


def build_status_regularity_matrix(rows: list[dict], curator_code: str = "") -> list[dict]:
    total = len(rows)
    matrix = []
    for color in STATUS_ORDER:
        status_row = {
            "key": color,
            "label": STATUS_LABELS[color],
            "cells": [],
        }
        for regularity in REGULARITY_ORDER:
            count = sum(1 for row in rows if row["status"].color == color and row["regularity"].classification == regularity)
            status_row["cells"].append(
                {
                    "key": regularity,
                    "label": REGULARITY_LABELS[regularity],
                    "count": count,
                    "percent": percentage(count, total),
                    "href": distribution_url(color=color, regularity=regularity, curator=curator_code),
                }
            )
        matrix.append(status_row)
    return matrix


def build_gap_buckets(rows: list[dict], thresholds: StatusThreshold, curator_code: str = "") -> list[dict]:
    buckets = [
        {"key": "green", "label": f"0–{thresholds.green_max_days} дней", "color": "green", "min": 0, "max": thresholds.green_max_days},
        {"key": "yellow", "label": f"{thresholds.green_max_days + 1}–{thresholds.yellow_max_days} дней", "color": "yellow", "min": thresholds.green_max_days + 1, "max": thresholds.yellow_max_days},
        {"key": "orange", "label": f"{thresholds.yellow_max_days + 1}–{thresholds.orange_max_days} дней", "color": "orange", "min": thresholds.yellow_max_days + 1, "max": thresholds.orange_max_days},
        {"key": "red_90", "label": f"{thresholds.orange_max_days + 1}–90 дней", "color": "red", "min": thresholds.orange_max_days + 1, "max": 90},
        {"key": "red_120", "label": "91–120 дней", "color": "red", "min": 91, "max": 120},
        {"key": "red_over", "label": "Более 120 дней", "color": "red", "min": 121, "max": None},
        {"key": "gray", "label": "Нет корректной даты", "color": "gray", "min": None, "max": None},
    ]
    total = len(rows)
    result = []
    for bucket in buckets:
        if bucket["key"] == "gray":
            count = sum(1 for row in rows if row["status"].days_without_update is None)
            href = distribution_url(color="gray", curator=curator_code)
        else:
            count = sum(
                1
                for row in rows
                if row["status"].days_without_update is not None
                and row["status"].days_without_update >= bucket["min"]
                and (bucket["max"] is None or row["status"].days_without_update <= bucket["max"])
            )
            href = distribution_url(days_min=bucket["min"], days_max=bucket["max"], curator=curator_code)
        result.append({**bucket, "count": count, "percent": percentage(count, total), "percent_width": css_percentage(count, total), "href": href})
    return result


def build_status_dynamics(scope: AnalyticsScope) -> dict:
    snapshots = StatusSnapshot.objects.all().order_by("snapshot_date", "curator_code")
    if scope.curator_code:
        snapshots = snapshots.filter(curator_code=scope.curator_code)
    elif scope.is_admin:
        snapshots = snapshots.filter(curator_code="")
    else:
        snapshots = snapshots.none()
    snapshots = list(snapshots)
    return {
        "has_data": len(snapshots) >= 2,
        "points": [
            {
                "date": snapshot.snapshot_date.isoformat(),
                "green": snapshot.green,
                "yellow": snapshot.yellow,
                "orange": snapshot.orange,
                "red": snapshot.red,
                "gray": snapshot.gray,
            }
            for snapshot in snapshots[-30:]
        ],
    }


def build_status_transitions(scope: AnalyticsScope) -> dict:
    snapshots = DistributionStatusSnapshot.objects.all().order_by("snapshot_date")
    if scope.curator_code:
        snapshots = snapshots.filter(curator_code=scope.curator_code)
    elif not scope.is_admin:
        snapshots = snapshots.none()

    dates = list(snapshots.values_list("snapshot_date", flat=True).distinct().order_by("snapshot_date"))
    if len(dates) < 2:
        return {"has_data": False, "rows": []}

    previous_date, current_date = dates[-2], dates[-1]
    previous = {
        item.distribution_id: item
        for item in DistributionStatusSnapshot.objects.filter(snapshot_date=previous_date)
    }
    current_qs = DistributionStatusSnapshot.objects.filter(snapshot_date=current_date)
    if scope.curator_code:
        current_qs = current_qs.filter(curator_code=scope.curator_code)
    current = {item.distribution_id: item for item in current_qs}

    transition_defs = [
        ("SOS → актуально", lambda old, new: old == "red" and new == "green", {"color": "green"}),
        ("Срочно → актуально", lambda old, new: old == "orange" and new == "green", {"color": "green"}),
        ("Актуально → внимание", lambda old, new: old == "green" and new == "yellow", {"color": "yellow"}),
        ("Внимание/срочно → SOS", lambda old, new: old in {"yellow", "orange"} and new == "red", {"color": "red"}),
    ]
    rows = []
    for label, predicate, filters in transition_defs:
        count = sum(
            1
            for distribution_id, current_snapshot in current.items()
            if distribution_id in previous and predicate(previous[distribution_id].color, current_snapshot.color)
        )
        rows.append({"label": label, "count": count, "href": distribution_url(curator=scope.curator_code, **filters)})
    return {"has_data": True, "from": previous_date, "to": current_date, "rows": rows}


def build_docs_anomalies(queryset, threshold: int) -> list[dict]:
    anomalies = []
    for distr_no in queryset.exclude(distr_no="").values_list("distr_no", flat=True):
        events = list(UpdateEvent.objects.filter(distr_no=distr_no).order_by("event_date", "event_time"))
        distribution = queryset.filter(distr_no=distr_no).first()
        for previous, current in zip(events, events[1:]):
            delta = current.docs - previous.docs
            if delta == 0 or delta < 0 or delta >= threshold:
                anomalies.append(
                    {
                        "distribution": distribution,
                        "date": current.event_date,
                        "before": previous.docs,
                        "after": current.docs,
                        "delta": delta,
                        "interval": (current.event_date - previous.event_date).days,
                    }
                )
    anomalies.sort(key=lambda row: (row["date"], abs(row["delta"])), reverse=True)
    return anomalies[:50]


def build_payed_context(rows: list[dict], *, today: date, curator_code: str = "") -> dict:
    overdue = [row for row in rows if row["status"].color in {"red", "orange"}]
    expired = [row for row in overdue if row["distribution"].payed_till and row["distribution"].payed_till < today]
    active = [row for row in overdue if row["distribution"].payed_till and row["distribution"].payed_till >= today]
    return {
        "expired": {"count": len(expired), "href": distribution_url(attention="1", payed="overdue", curator=curator_code)},
        "active": {"count": len(active), "href": distribution_url(attention="1", curator=curator_code)},
    }


def build_analytics(user, requested_curator: str = "", today: date | None = None) -> dict:
    today = today or timezone.localdate()
    thresholds = StatusThreshold.current()
    scope = analytics_scope(user, requested_curator)
    queryset = scoped_distributions(scope)
    rows = build_distribution_context(queryset, today=today, thresholds=thresholds)
    sufficient_rows = [row for row in rows if row["regularity"].average_interval_days is not None]
    average_interval = round(mean(row["regularity"].average_interval_days for row in sufficient_rows), 1) if sufficient_rows else None
    max_interval = max(row["regularity"].max_interval_days for row in sufficient_rows if row["regularity"].max_interval_days is not None) if sufficient_rows else None

    return {
        "scope": scope,
        "total": len(rows),
        "average_interval": average_interval,
        "average_interval_display": format_decimal(average_interval) if average_interval is not None else None,
        "max_interval": max_interval,
        "interval_distribution_count": len(sufficient_rows),
        "portfolio": build_portfolio_rows(rows, curator_code=scope.curator_code),
        "curator_comparison": build_curator_comparison(today, thresholds) if scope.is_admin else [],
        "urgent_clients": build_urgent_clients(rows, curator_code=scope.curator_code),
        "matrix": build_status_regularity_matrix(rows, curator_code=scope.curator_code),
        "gap_buckets": build_gap_buckets(rows, thresholds, curator_code=scope.curator_code),
        "status_dynamics": build_status_dynamics(scope),
        "transitions": build_status_transitions(scope),
        "docs_anomalies": build_docs_anomalies(queryset, thresholds.docs_anomaly_large_increase),
        "docs_anomaly_threshold": thresholds.docs_anomaly_large_increase,
        "payed_context": build_payed_context(rows, today=today, curator_code=scope.curator_code),
    }
