from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from pack_v2.web.deps import check_csrf, current
from pack_v2.web.pagination import page_size
from pack_v2.web.query import SHIPMENT_STATES as STATES
from pack_v2.web.query import AccountFilter, DayFilter, msk
from pack_v2.web.views import render

LABELS = {
    "assembly_completed": "Сборка завершена",
    "order_operation_started": "Начато действие с заказом",
    "order_operation_completed": "Действие с заказом выполнено",
    "order_operation_failed": "Ошибка действия с заказом",
    "account_created": "Кабинет добавлен",
    "account_updated": "Настройки кабинета сохранены",
    "account_credentials_updated": "Данные доступа кабинета обновлены",
    "account_enabled": "Кабинет включён",
    "account_disabled": "Кабинет отключён",
    "account_access_checked": "Проверка доступа к кабинету",
    "instance_submission_rejected": "Дополнительные данные отклонены",
    "instance_submission_accepted": "Дополнительные данные приняты",
    "yandex_instance_data_not_written": "Данные не записаны в Яндекс Маркете",
    "orders_sync_failed": "Ошибка загрузки заказов",
    "instance_api_error": "Ошибка проверки дополнительных данных площадки",
    "returns_sync_failed": "Ошибка загрузки возвратов",
    "returns_missing": "Статус возвратов требует сверки",
    "assembly_unit_scanned": "Товар отсканирован",
    "assembly_scan_opened": "Сканирование для открытия сборки",
    "assembly_scan": "Сканирование в сборке",
    "assembly_opened": "Открыта сборка",
    "assembly_activate": "Проверено отправление",
    "assembly_prepare": "Запрошена подготовка отправления",
    "assembly_complete": "Запрошено завершение сборки",
    "assembly_retry": "Повторная проверка отправления",
    "assembly_retry_label": "Повторный запрос стикера",
    "assembly_check_data": "Запрошена проверка дополнительных данных",
    "assembly_error": "Ошибка сборки",
    "assembly_readiness_confirmed": "Готовность подтверждена площадкой",
    "assembly_products_verified": "Товары проверены",
    "assembly_cancelled": "Сборка отменена",
    "return_act_created": "Создан акт возврата",
    "return_act_mark": "Отметка возврата",
    "return_act_scan": "Приёмка сканированием",
    "return_sticker_scan": "Сканирование стикера возврата",
    "return_act_scan_failed": "Ошибка сканирования товара в возврате",
    "return_act_mark_failed": "Ошибка отметки возврата",
    "return_act_create_failed": "Ошибка создания акта",
    "return_act_create_daily_failed": "Ошибка формирования актов",
    "return_act_confirm_failed": "Ошибка подтверждения акта",
    "return_act_reopen_failed": "Ошибка открытия акта",
    "return_act_void_failed": "Ошибка аннулирования акта",
    "return_act_confirm": "Акт возврата подтверждён",
    "marking_released_return": "Честный знак отвязан по акту",
    "marking_released_admin": "Честный знак отвязан администратором",
    "staff_updated": "Изменён сотрудник",
    "session_revoked": "Сеанс завершён",
    "sessions_revoked": "Сеансы завершены",
    "template_created": "Шаблон прав создан",
    "template_updated": "Шаблон прав изменён",
    "template_deleted": "Шаблон прав удалён",
    "commerce_changed": "Настройки 1С изменены",
    "login_limited": "Достигнут лимит входов",
    "user_created": "Добавлен сотрудник",
    "login_succeeded": "Вход в панель",
    "login_failed": "Неудачный вход",
    "logout": "Выход из панели",
    "report_cutoff_set": "Изменено закрытие дня",
    "economics_report_saved": "Сохранён отчёт экономики",
    "reconciliation_sync_requested": "Запрошены заказы Ozon для сверки",
    "reconciliation_sync_succeeded": "Заказы Ozon загружены для сверки",
    "reconciliation_sync_retrying": "Повтор загрузки заказов для сверки",
    "reconciliation_sync_failed": "Ошибка загрузки заказов для сверки",
    "reconciliation_sync_stale": "Загрузка заказов для сверки устарела",
    "reconciliation_imported": "Загружен отчёт реализации Ozon",
    "reconciliation_mark_saved": "Сохранена ручная отметка в сверке",
    "reconciliation_mark_removed": "Снята ручная отметка в сверке",
    "reconciliation_status_edited": "Изменён статус операции в сверке",
    "reconciliation_status_reset": "Восстановлен статус операции из отчёта",
    "reconciliation_orders_cleared": "Очищены заказы Ozon в сверке",
    "reconciliation_cleared": "Удалён отчёт реализации Ozon",
    "orders_sync_requested": "Запрошены заказы",
    "orders_sync_succeeded": "Заказы загружены",
    "returns_sync_requested": "Запрошены возвраты",
    "returns_sync_succeeded": "Возвраты загружены",
    "catalog_sync_requested": "Запрошен каталог",
    "catalog_sync_succeeded": "Каталог загружен",
    "catalog_saved": "Сохранение товара",
    "catalog_composition": "Сохранение состава товара",
    "catalog_skip": "Изменение предложения сопоставления",
    "catalog_linked": "Сопоставление карточек",
    "catalog_unlinked": "Отвязка карточек",
    "catalog_linked_table": "Загрузка сопоставлений из таблицы",
}

for dataset, title in (("orders", "Заказы"), ("catalog", "Каталог"), ("returns", "Возвраты")):
    for state, label in (
        ("retrying", "повтор загрузки"),
        ("stale", "загрузка требует обновления"),
        ("failed", "ошибка загрузки"),
    ):
        LABELS.setdefault(f"{dataset}_sync_{state}", f"{title}: {label}")


class Cutoff(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    cutoff: str = Field(min_length=5, max_length=5)
    revision: int = Field(ge=0, strict=True)


def build_router():
    from .prices import router as price_router

    router = APIRouter()
    router.include_router(price_router)

    @router.get("/reports")
    def reports_redirect(request: Request):
        current(request).user.require("reports")
        query = urlencode(request.query_params.multi_items())
        return RedirectResponse("/reports/shipped" + ("?" + query if query else ""), status_code=307)

    @router.get("/reports/shipped")
    def shipped(
        request: Request,
        day: DayFilter = None,
        account_id: AccountFilter = None,
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
    ):
        saved = current(request)
        saved.user.require("reports")
        return render(
            request,
            "shipped_reports.html",
            saved=saved,
            title="Отгруженные товары",
            active_tab="reports",
            result=request.app.state.reports.listing(
                saved.user, day=day, account_id=account_id, page=page, size=page_size(request)
            ),
            accounts=request.app.state.connections.account_labels(saved.user, section="reports"),
            selected_account=account_id,
            page_url=lambda number: "/reports/shipped?" + urlencode(dict(request.query_params, page=number)),
            states=STATES,
            msk=msk,
        )

    @router.get("/reports/export.csv")
    def export(request: Request, day: DayFilter = None, account_id: AccountFilter = None):
        blob = request.app.state.reports.csv(current(request).user, day=day, account_id=account_id)
        return Response(
            blob,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="shipments.csv"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/reports/returns")
    def return_acts(
        request: Request,
        account_id: AccountFilter = None,
        day: DayFilter = None,
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
    ):
        saved = current(request)
        saved.user.require("reports")
        return render(
            request,
            "return_reports.html",
            saved=saved,
            title="Акты возвратов",
            active_tab="reports",
            history=request.app.state.returns.act_history(
                saved.user, account_id=account_id, day=day, page=page, size=page_size(request)
            ),
            accounts=request.app.state.connections.account_labels(saved.user, section="reports"),
            selected_account=account_id,
            day=day,
            page_url=lambda number: "/reports/returns?" + urlencode(dict(request.query_params, page=number)),
            msk=msk,
        )

    @router.get("/reports/returns/{act_id}")
    def return_act(request: Request, act_id: UUID):
        saved = current(request)
        saved.user.require("reports")
        return render(
            request,
            "return_act.html",
            saved=saved,
            title="Акт возврата",
            active_tab="reports",
            act=request.app.state.returns.detail(saved.user, act_id, section="reports"),
            msk=msk,
            readonly=True,
            printing=False,
        )

    @router.get("/reports/returns/{act_id}/print")
    def print_act(request: Request, act_id: UUID):
        saved = current(request)
        saved.user.require("reports")
        return render(
            request,
            "return_act.html",
            saved=saved,
            title="Акт возврата",
            active_tab="reports",
            act=request.app.state.returns.detail(saved.user, act_id, section="reports"),
            msk=msk,
            readonly=True,
            printing=True,
        )

    @router.get("/reports/returns/{act_id}/document.pdf")
    def act_pdf(request: Request, act_id: UUID):
        saved = current(request)
        content = request.app.state.returns.act_pdf(saved.user, act_id, section="reports")
        return Response(
            content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'attachment; filename="return-act.pdf"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/logs")
    def logs(
        request: Request,
        account_id: AccountFilter = None,
        kind: Annotated[str, Query(max_length=80)] = "",
        q: Annotated[str, Query(max_length=256)] = "",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
    ):
        saved = current(request)
        saved.user.require("logs")
        return render(
            request,
            "logs.html",
            saved=saved,
            title="Журнал",
            active_tab="logs",
            result=request.app.state.reports.logs(
                saved.user, account_id=account_id, kind=kind, query=q, page=page, size=page_size(request)
            ),
            accounts=request.app.state.connections.account_labels(saved.user, section="logs"),
            selected_account=account_id,
            kind=kind,
            q=q,
            labels=LABELS,
            page_url=lambda number: "/logs?" + urlencode(dict(request.query_params, page=number)),
            msk=msk,
        )

    @router.get("/api/v2/reports/settings")
    def settings(request: Request):
        return request.app.state.reports.settings(current(request).user)

    @router.put("/api/v2/reports/settings")
    def save(request: Request, payload: Cutoff):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return request.app.state.reports.set_cutoff(saved.user, payload.cutoff, payload.revision)

    return router
