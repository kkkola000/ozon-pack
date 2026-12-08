"""Manual refresh period policy; shared synchronization owns queue and source fencing."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pack_v2.shared.errors import Conflict, DomainError

MODES = ("recent", "period")


def window(since, until):
    if since is None and until is None:
        return None
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    end = until or today
    start = since or end - timedelta(days=min(6, end.toordinal() - 1))
    if start > end:
        raise DomainError("Начало периода не может быть позже окончания")
    zone = ZoneInfo("Europe/Moscow")
    return (
        datetime.combine(start, time.min, zone).astimezone(UTC),
        datetime.combine(end, time.max, zone).astimezone(UTC),
    )


def validate_reuse(run, period):
    if (run.mode == "period") != (period is not None) or period and (run.since, run.until) != period:
        raise Conflict("Уже загружается другой период. Дождитесь завершения и обновите заказы снова")


def chunks(since, until):
    """Bound each list request, including historical ranges spanning several months."""
    while True:
        end = since + min(timedelta(days=30), until - since)
        yield since, end
        if end == until:
            return
        # Marketplace timestamp precision differs; overlap the boundary, never skip it.
        since = end
