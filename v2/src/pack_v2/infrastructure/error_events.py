import re
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from .models import AuditEvent

TECHNICAL_EVENTS = ("http_error", "worker_error")


def database_fields(error):
    original = getattr(error, "orig", None)
    diag = getattr(original, "diag", None)
    fields = {"sqlstate": getattr(original, "sqlstate", None)}
    for name in ("table", "column", "constraint"):
        fields[name] = getattr(diag, name + "_name", None)
    return {
        key: value
        for key, value in fields.items()
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]{1,63}", value)
    }


def record_error(db, kind, details, *, subject_id=None, actor_id=None, command_id=None):
    """Persist short, structured diagnostics without changing the failed operation's outcome."""
    try:
        with db.transaction() as tx:
            values = dict(kind=kind, subject_id=subject_id, actor_id=actor_id, details=details)
            if command_id is None:
                tx.add(AuditEvent(**values))
            else:
                event_id = uuid5(NAMESPACE_URL, f"pack-v2:audit:{kind}:{actor_id}:{command_id}")
                tx.execute(insert(AuditEvent).values(id=event_id, **values).on_conflict_do_nothing())
    except SQLAlchemyError:
        # The original failure still reaches the server journal if the database is unavailable.
        pass
