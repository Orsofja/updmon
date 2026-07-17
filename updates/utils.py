from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation


def normalize_distribution_no(value: object) -> str:
    if value is None:
        return ""

    text = str(value).strip()
    if not text:
        return ""

    try:
        decimal_value = Decimal(text.replace(",", "."))
    except InvalidOperation:
        digits = "".join(ch for ch in text if ch.isdigit())
        return digits.lstrip("0") or ("0" if digits else "")

    if decimal_value == decimal_value.to_integral_value():
        return str(int(decimal_value))

    digits = "".join(ch for ch in text if ch.isdigit())
    return digits.lstrip("0") or ("0" if digits else "")


def parse_consultant_date(value: str | None) -> date | None:
    if not value or value == "0" or value == "00.00.0000":
        return None
    try:
        return datetime.strptime(value, "%d.%m.%Y").date()
    except ValueError:
        return None


def parse_consultant_time(value: str | None) -> time | None:
    if not value or value in {"0", "00.00", "-"}:
        return None
    try:
        return datetime.strptime(value, "%H.%M").time()
    except ValueError:
        return None
