"""Download structured application errors from the existing journal and task queue."""

import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select

from pack_v2 import __version__
from pack_v2.infrastructure.models import AuditEvent, Job
from pack_v2.integrations.contracts import market_title
from pack_v2.integrations.models import MarketplaceAccount
from pack_v2.shared.errors import DomainError

from . import protocol

MSK = ZoneInfo("Europe/Moscow")
MAX_ROWS = 5000
LABELS = {
    "assembly_error": "Ошибка сборки",
    "assembly_ship_failure_observed": "Площадка сообщила об ошибке сборки",
    "instance_api_error": "Проверка дополнительных данных площадки",
    "instance_submission_rejected": "Дополнительные данные отклонены",
    "yandex_instance_data_not_written": "Данные не записаны в Яндекс Маркете",
    "print_delivery_result": "Ошибка печати",
    "returns_missing": "Статус возврата требует сверки",
    "login_failed": "Неудачный вход",
    "http_error": "Ошибка веб-запроса",
    "worker_error": "Ошибка фонового процесса",
}
for dataset, label in {"catalog": "каталога", "orders": "заказов", "returns": "возвратов"}.items():
    for state, title in {
        "failed": "Ошибка загрузки",
        "retrying": "Повтор загрузки",
        "stale": "Сбой загрузки",
    }.items():
        LABELS[f"{dataset}_sync_{state}"] = f"{title} {label}"


def period(since=None, until=None):
    today = datetime.now(MSK).date()
    until = until or today
    since = since or date.fromordinal(max(1, until.toordinal() - 6))
    if not since <= until <= today:
        raise DomainError("Укажите корректный период журнала в московском времени")
    return since, until


def update_failures(state):
    errors = state.get("errors")
    errors = errors if isinstance(errors, list) else []
    if state.get("status") == "failed" and state.get("finished_at"):
        message = state.get("message")
        errors = [
            *errors,
            {
                "finished_at": state["finished_at"],
                "action": state.get("action"),
                "message": _line(message, 400) if isinstance(message, str) else None,
            },
        ]
    return errors[-60:]


def _line(value, limit):
    return "".join(char if char.isprintable() else " " for char in value[:limit])


def _details(values, fields):
    if not isinstance(values, dict):
        return []
    return [
        f"{key}={value}"
        for key in fields
        if isinstance(value := values.get(key), (str, int))
        and re.fullmatch(r"[A-Za-z0-9_./:{}-]{1,160}", str(value))
    ]


def _audit_note(row, accounts):
    details = row.details if isinstance(row.details, dict) else {}
    parts = [LABELS[row.kind]]
    if (account := accounts.get(str(details.get("account_id")))) is not None:
        parts.append(f"{market_title(account.marketplace)} · {_line(account.title, 200)}")
    parts.extend(
        _details(details, ("code", "kind", "state", "status", "method", "route", "type", "incident"))
    )
    parts.extend(
        _details(details.get("api_error") or {}, ("kind", "method", "reason", "field", "http_status"))
    )
    parts.extend(_details(details.get("db_error") or {}, ("sqlstate", "table", "column", "constraint")))
    message = details.get("message")
    if message in ("Конфликт идентификаторов. Загрузка остановлена", "База данных временно недоступна"):
        parts.append(message)
    if row.subject_id:
        parts.append(f"ID {row.subject_id}")
    return " | ".join(parts)


def export(db, updates_directory, since: date, until: date):
    start = datetime.combine(since, time.min, MSK)
    end = datetime.combine(until + timedelta(days=1), time.min, MSK)
    with db.transaction() as tx:
        audit = tx.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.created_at >= start,
                AuditEvent.created_at < end,
                AuditEvent.kind.in_(LABELS),
                or_(
                    AuditEvent.kind != "print_delivery_result",
                    AuditEvent.details["state"].astext.in_(("failed", "uncertain")),
                ),
            )
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
            .limit(MAX_ROWS + 1)
        ).all()
        jobs = tx.execute(
            select(Job.id, Job.kind, Job.finished_at)
            .where(Job.status == "failed", Job.finished_at >= start, Job.finished_at < end)
            .order_by(Job.finished_at.desc(), Job.id.desc())
            .limit(MAX_ROWS + 1)
        ).all()
        accounts = {str(row.id): row for row in tx.scalars(select(MarketplaceAccount))}
        rows = [(row.created_at, _audit_note(row, accounts)) for row in audit]
    rows.extend((job.finished_at, f"Фоновое задание не выполнено | {job.kind} | ID {job.id}") for job in jobs)
    if updates_directory is not None:
        try:
            updates = update_failures(protocol.read(updates_directory))
        except (OSError, ValueError):
            updates = []
        for entry in updates:
            try:
                moment = datetime.fromisoformat(entry["finished_at"])
            except (KeyError, TypeError, ValueError):
                continue
            if moment.tzinfo is not None and start <= moment < end:
                action = "Проверка обновлений" if entry.get("action") == "check" else "Установка обновления"
                message = entry.get("message")
                safe = (
                    _line(message, 400)
                    if isinstance(message, str)
                    else "Служба обновления завершилась с ошибкой"
                )
                rows.append((moment, f"{action} | {safe}"))
    rows.sort(key=lambda entry: entry[0], reverse=True)
    lines = [f"Журнал ошибок Pack v2 {__version__}", f"Период {since:%d.%m.%Y} — {until:%d.%m.%Y} (МСК)", ""]
    if not rows:
        lines.append("За выбранный период ошибок не зарегистрировано.")
    elif len(rows) > MAX_ROWS:
        lines.append(
            f"Показано {MAX_ROWS} последних записей. Сузьте период для просмотра более ранних ошибок."
        )
    lines.extend(f"{moment.astimezone(MSK):%d.%m.%Y %H:%M:%S} | {note}" for moment, note in rows[:MAX_ROWS])
    return "\n".join(lines) + "\n"
