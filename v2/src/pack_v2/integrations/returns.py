"""Provider-neutral return facts; no customer data or raw marketplace response."""

from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from .reading import AccountSource


@dataclass(frozen=True)
class ReturnSnapshot:
    source: AccountSource
    source_id: str
    posting_number: str | None
    order_number: str | None
    external_order_id: str | None
    campaign_id: str | None
    source_status: str
    status_label: str
    state: str
    items: tuple[dict, ...]
    barcodes: tuple[str, ...]
    place: str | None
    reason: str | None
    pickup_until: datetime | None
    received_at: datetime | None
    observed_at: datetime


def text(value, limit=256):
    if value is None or value == "":
        return None
    value = str(value)
    if len(value) > limit or not value.isprintable():
        raise ValueError("Invalid return field")
    return value


def moment(value, *, end_of_day=False):
    if not value:
        return None
    if end_of_day and isinstance(value, str) and len(value) == 10:
        try:
            return datetime.combine(date.fromisoformat(value), time.max, ZoneInfo("Europe/Moscow"))
        except ValueError:
            return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return result if result.tzinfo is not None else None


def quantity(value):
    if (
        isinstance(value, bool)
        or not str(value).isascii()
        or not str(value).isdigit()
        or not 1 <= int(value) <= 1000
    ):
        raise ValueError("Invalid return quantity")
    return int(value)
