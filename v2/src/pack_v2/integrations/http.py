"""Provider-neutral HTTP response hints; no requests or credentials."""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


def retry_after(value):
    if not value:
        return None
    try:
        return (
            max(0, int(value))
            if value.isascii() and value.isdigit()
            else max(0.0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
        )
    except (ValueError, TypeError, OverflowError):
        return None
