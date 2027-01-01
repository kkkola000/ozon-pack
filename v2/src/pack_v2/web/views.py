from zoneinfo import ZoneInfo

from fastapi import Request

from pack_v2.modules.identity.public import ROLES, SECTION_LABELS, Authenticated
from pack_v2.shared.document_basis import document_basis
from pack_v2.web.pagination import SIZES, links, page_size

NAV = (
    ("pack", "Сборка", "/pack"),
    ("orders", "Заказы", "/orders"),
    ("returns", "Возвраты", "/returns"),
    ("products", "Товары", "/products"),
)
REPORTS = (
    ("reports", "Акты возвратов", "/reports/returns"),
    ("reports", "Отгруженные товары", "/reports/shipped"),
    ("reports", "Сверка", "/reports/reconciliation"),
    ("reports", "Цены и комиссии", "/reports/prices"),
    ("products", "Пополнение запасов", "/replenishment"),
    ("economics", "Экономика", "/reports/economics"),
    ("logs", "Журнал", "/logs"),
    ("stickers", "Стикеры", "/reports/stickers"),
)
TABS = {
    "printing": (
        "Сборка и печать",
        "",
    ),
    "accounts": ("Кабинеты", ""),
    "commerce": ("Обмен с 1С", ""),
    "returns": ("Возвраты", "Статусы и фоновая загрузка возвратов Ozon."),
    "staff": ("Сотрудники", ""),
    "security": ("Безопасность", ""),
    "updates": ("Обновление", ""),
}
ACCOUNT_STATUSES = {
    "unverified": ("Не проверен", ""),
    "checking": ("Проверяется", "accent"),
    "passed": ("Чтение доступно", "ok"),
    "partial": ("Доступ частичный", "warn"),
    "failed": ("Нет доступа", "err"),
    "unavailable": ("Повторите проверку", "warn"),
}
NOTICES = {
    "saved": "Кабинет сохранён",
    "updated": "Настройки кабинета сохранены",
    "warehouses": "Справочник складов обновлён",
    "checked": "Проверка завершена. Результат указан под кабинетом",
    "active": "Состояние кабинета изменено",
}


def render(request: Request, template: str, *, saved: Authenticated | None = None, **context):
    user = saved.user if saved else None
    return request.app.state.templates.TemplateResponse(
        request=request,
        name=template,
        context={
            "user": user,
            "page_links": links,
            "page_sizes": SIZES,
            "current_size": page_size(request),
            "csrf": saved.csrf_token if saved else "",
            "roles": ROLES,
            "nav": [v for v in NAV if user and user.can(v[0])],
            "reports_nav": [
                v for v in REPORTS if user and user.can(v[0]) and (v[0] != "products" or user.can("settings"))
            ],
            "active_tab": "",
            "document_basis": document_basis,
            **context,
        },
    )


def settings_page(
    request: Request,
    saved: Authenticated,
    tab: str = "printing",
    *,
    error: str | None = None,
    form: dict | None = None,
    status: int = 200,
    printing_only: bool = False,
):
    if not printing_only and tab in {"staff", "printing"} and saved.user.can("staff"):
        saved.user.require("staff")
    elif not printing_only and tab in {"security", "accounts", "commerce"}:
        saved.user.require("security" if tab == "security" else "integrations")
    else:
        saved.user.require("printing" if printing_only else "settings")
    if tab == "updates":
        request.app.state.updates.authorize(saved.user)
    selected = "printing" if printing_only else tab if tab in TABS else "printing"
    from pack_v2.modules.catalog.commerce_api import settings as commerce_settings

    error_period = request.app.state.updates.error_period() if selected == "updates" else None
    accounts = request.app.state.connections.list_accounts(saved.user) if selected == "accounts" else []
    response = render(
        request,
        "settings.html",
        saved=saved,
        tabs={"printing": TABS["printing"]}
        if printing_only
        else {
            key: value
            for key, value in TABS.items()
            if saved.user.role == "owner"
            or key in ("printing", "staff")
            or (key == "returns" and saved.user.can("settings"))
        },
        role_templates=request.app.state.identity.templates(saved.user) if selected == "staff" else [],
        security=request.app.state.identity.security(
            saved, rights_only=request.query_params.get("events") == "rights"
        )
        if selected == "security"
        else None,
        printing=request.app.state.printing.settings(saved.user) if selected == "printing" else None,
        commerce=commerce_settings(request.app.state.db) if selected == "commerce" else None,
        return_policy=request.app.state.returns.settings(saved.user) if selected == "returns" else None,
        report_settings=request.app.state.reports.settings(saved.user)
        if selected == "printing" and saved.user.can("settings")
        else None,
        selected=selected,
        error_period=error_period,
        staff=request.app.state.identity.list_users(saved.user) if selected == "staff" else [],
        sections=SECTION_LABELS,
        staff_warehouses=request.app.state.identity.warehouse_choices(saved.user)
        if selected == "staff"
        else {},
        staff_accounts=request.app.state.connections.account_labels(saved.user, section="staff")
        if selected == "staff"
        else [],
        title="Настройки",
        active_tab="settings",
        accounts=accounts,
        account_statuses=ACCOUNT_STATUSES,
        notice=NOTICES.get(request.query_params.get("notice")) if not error else None,
        error=error,
        form=form or {},
        msk=lambda value: (
            value.astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M") if value else ""
        ),
    )
    response.status_code = status
    return response
