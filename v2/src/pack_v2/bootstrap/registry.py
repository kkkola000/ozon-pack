from dataclasses import dataclass


@dataclass(frozen=True)
class Module:
    code: str
    title: str
    stage: str


MODULES = (
    Module("identity", "Пользователи и доступ", "staff_management"),
    Module("integrations", "Интеграции", "connections"),
    Module("catalog", "Товары", "warehouse_editor"),
    Module("orders", "Заказы", "synchronization"),
    Module("assembly", "Сборка", "ozon_readiness"),
    Module("instance_data", "Данные экземпляров", "ozon_submission"),
    Module("marking", "Честный знак", "assignments"),
    Module("returns", "Возвраты", "receipt_acts"),
    Module("documents", "Документы и стикеры", "sticker_archive"),
    Module("printing", "Печать", "local_dispatch"),
    Module("reports", "Отчёты", "completed_assembly"),
    Module("reconciliation", "Сверка", "manual_ozon_reports"),
    Module("economics", "Экономика", "monthly_reports"),
    Module("system_update", "Обновление панели", "native_systemd"),
)
