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
    "economics": "Просмотр экономики",
    "economics_edit": "Редактирование экономики (включает просмотр)",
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
        if section == "settings":
            return self.role == "admin" and self.account_ids is None
        if section == "printing":
            return True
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
