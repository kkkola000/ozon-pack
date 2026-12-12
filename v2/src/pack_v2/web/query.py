from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, BeforeValidator, ConfigDict

DayFilter = Annotated[date | None, BeforeValidator(lambda value: None if value == "" else value)]
AccountFilter = Annotated[UUID | None, BeforeValidator(lambda value: None if value == "" else value)]
SYNC_STATUSES = {
    "queued": ("В очереди", ""),
    "running": ("Загружается", "accent"),
    "retrying": ("Ожидает повтора", "warn"),
    "succeeded": ("Загружено", "ok"),
    "failed": ("Не завершено", "err"),
    "stale": ("Требует обновления", "warn"),
}


class SyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    account_id: AccountFilter = None


def msk(value):
    return value.astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M") if value else "—"


def money(value):
    if value is None:
        return "—"
    number = Decimal(value)
    places = max(2, -number.normalize().as_tuple().exponent)
    return format(number, f",.{places}f").replace(",", " ").replace(".", ",")


SHIPMENT_STATES = {
    "all": ("Все отправления", ""),
    "awaiting_assembly": ("Ожидает сборки", "shipment-status shipment-awaiting-assembly"),
    "awaiting_dispatch": ("Ожидает отгрузки", "shipment-status shipment-awaiting-dispatch"),
    "in_delivery": ("В доставке", "shipment-status"),
    "delivered": ("Доставлен", "shipment-status"),
    "cancelled": ("Отменён", "shipment-status"),
    "split": ("Разделён", "shipment-status"),
    "unknown": ("Уточняется", "shipment-status"),
    "review": ("Нужна проверка", "shipment-status"),
}
