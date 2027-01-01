import re
import unicodedata
from dataclasses import dataclass
from uuid import UUID

from pack_v2.shared.errors import DomainError, Forbidden

SECTION_LABELS = {
    "pack": "Сборка",
    "orders": "Заказы",
    "returns": "Возвраты",
    "products": "Товары",
    "reports": "Отчёты",
    "economics": "Прибыль и просмотр экономики",
    "economics_edit": "Редактирование экономики (включает просмотр)",
    "purchase_cost": "Закупочные цены",
    "export": "Экспорт таблиц (Excel и CSV)",
    "logs": "Журнал",
    "stickers": "Стикеры",
    "mark_reveal": "Просмотр полных ЧЗ",
    "mark_reprint": "Повторная печать ЧЗ",
}
SECTIONS = frozenset(SECTION_LABELS)
MARK_RIGHTS = frozenset({"mark_reveal", "mark_reprint"})
ROLES = {"owner": "Владелец", "admin": "Администратор", "packer": "Сборщик"}


def normalize_login(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip().casefold()
    if not re.fullmatch(r"[\w.@+-]{1,64}", normalized):
        raise DomainError("Логин: от 1 до 64 букв, цифр или символов . @ + - _")
    return normalized


@dataclass(frozen=True)
class Principal:
    id: UUID
    login: str
    role: str
    sections: frozenset[str]

    account_ids: frozenset[UUID] | None = None

    warehouse_ids: frozenset[str] | None = None

    def require_account(self, account_id: UUID) -> None:
        if self.account_ids is not None and account_id not in self.account_ids:
            raise Forbidden("Нет доступа к этому кабинету")

    def can(self, section: str) -> bool:
        if self.role == "owner":
            return True
        if section == "staff":
            return self.role == "admin" and self.account_ids != frozenset()
        if section == "settings":
            return self.role == "admin" and self.account_ids is None and self.warehouse_ids is None
        if section in ("integrations", "security"):
            return False
        if section == "printing":
            return True
        # Economics reports cover the whole company. They cannot be scoped by cabinet or warehouse.
        if section in ("economics", "economics_edit") and (
            self.account_ids is not None or self.warehouse_ids is not None
        ):
            return False
        if section == "economics" and "economics_edit" in self.sections:
            return True
        return section in self.sections

    def require(self, section: str) -> None:
        if not self.can(section):
            raise Forbidden("Нет доступа к этому разделу")


@dataclass(frozen=True)
class Authenticated:
    user: Principal
    session_id: UUID
    csrf_token: str


def may_delegate(actor, role, sections, accounts, warehouses):
    """Access must be contained in the manager's current permissions, including future scope."""
    if actor.role == "owner":
        return True
    if not actor.can("staff") or role != "packer" or not all(actor.can(s) for s in sections):
        return False
    if actor.account_ids is not None and (accounts is None or not set(accounts) <= actor.account_ids):
        return False
    return actor.warehouse_ids is None or (warehouses is not None and set(warehouses) <= actor.warehouse_ids)


def may_manage(actor, target):
    return may_delegate(actor, target.role, target.sections, target.account_ids, target.warehouse_ids)


def rights_snapshot(user):
    return {
        "role": user.role,
        "sections": sorted(user.sections),
        "accounts": None if user.account_ids is None else sorted(map(str, user.account_ids)),
        "warehouses": None if user.warehouse_ids is None else sorted(user.warehouse_ids),
    }
