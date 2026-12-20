from datetime import date, datetime, timedelta
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, Request, UploadFile

from pack_v2.shared.errors import DomainError
from pack_v2.web.deps import check_csrf, current
from pack_v2.web.pagination import page_size
from pack_v2.web.query import SHIPMENT_STATES, SYNC_STATUSES, AccountFilter, DayFilter, msk
from pack_v2.web.views import render

from .public import MSK
from .queries import OPERATIONS, TABS
from .workbook import MAX_BYTES

PAGE = "/reports/reconciliation"
API = "/api/v2/reconciliation"


def build_router():
    router = APIRouter()

    @router.get(PAGE)
    def index(
        request: Request,
        account_id: AccountFilter = None,
        tab: str = "all",
        operation: str = "all",
        report: str = "",
        state: str = "",
        basis: str = "shipment",
        since: DayFilter = None,
        until: DayFilter = None,
        q: Annotated[str, Query(max_length=256)] = "",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
    ):
        saved = current(request)
        service = request.app.state.reconciliation
        accounts = service.accounts(saved.user)
        if not account_id and accounts:
            account_id = next((a.id for a in accounts if a.active), accounts[0].id)
        account = next((a for a in accounts if a.id == account_id), None)
        if state == "all":
            state = ""
        if state == "review" or (state and state not in (*SHIPMENT_STATES, "absent", "returned")):
            raise DomainError("Выберите статус Ozon")
        # Preserve bookmarked links to the former operation tabs.
        if tab not in TABS and tab in OPERATIONS:
            operation, tab = tab, "all"
        filters = dict(
            tab=tab,
            operation=operation,
            report=report,
            state=state,
            basis=basis,
            since=since,
            until=until,
            q=q,
            page=page,
        )

        def url(**changes):
            params = {**filters, "account_id": account_id, **changes}
            return (
                PAGE
                + "?"
                + urlencode({key: value for key, value in params.items() if value not in (None, "")})
            )

        result = (
            service.listing(saved.user, account_id, size=page_size(request), **filters)
            if account_id
            else None
        )
        sync = service.status(saved.user, account_id) if account_id else None
        today = datetime.now(MSK).date()
        first = today.replace(day=1)
        last = first - timedelta(days=1)
        periods = [
            ("Все даты", None, None),
            ("Этот месяц", first, today),
            ("Прошлый месяц", last.replace(day=1), last),
        ]
        return render(
            request,
            "reconciliation.html",
            saved=saved,
            title="Сверка",
            active_tab="reconciliation",
            accounts=accounts,
            account=account,
            result=result,
            sync=sync,
            tabs=TABS,
            operations=OPERATIONS,
            filters=filters,
            url=url,
            states=SHIPMENT_STATES,
            sync_statuses=SYNC_STATUSES,
            msk=msk,
            today=today,
            periods=periods,
        )

    @router.get(API + "/sync")
    def status(request: Request, account_id: UUID):
        return request.app.state.reconciliation.status(current(request).user, account_id)

    @router.post(API + "/sync", status_code=202)
    def load(
        request: Request,
        account_id: Annotated[UUID, Form()],
        since: Annotated[date, Form()],
        until: Annotated[date, Form()],
        csrf: Annotated[str, Form()],
    ):
        saved = current(request)
        check_csrf(saved, csrf)
        return {"id": request.app.state.reconciliation.request(saved.user, account_id, since, until)}

    @router.get(API + "/clear-orders/preview")
    def preview_clear_orders(
        request: Request, account_id: UUID, since: DayFilter = None, until: DayFilter = None
    ):
        return request.app.state.reconciliation.preview_clear_orders(
            current(request).user, account_id, since, until
        )

    @router.post(API + "/clear-orders")
    def clear_orders(
        request: Request,
        account_id: Annotated[UUID, Form()],
        scope: Annotated[str, Form()],
        digest: Annotated[str, Form(min_length=64, max_length=64)],
        csrf: Annotated[str, Form()],
        since: Annotated[date | None, Form()] = None,
        until: Annotated[date | None, Form()] = None,
    ):
        saved = current(request)
        check_csrf(saved, csrf)
        removed = request.app.state.reconciliation.clear_orders(
            saved.user, account_id, scope, digest, since, until
        )
        return {"removed": removed}

    @router.post(API + "/import")
    def upload(
        request: Request,
        account_id: Annotated[UUID, Form()],
        file: Annotated[UploadFile, File()],
        csrf: Annotated[str, Form()],
    ):
        saved = current(request)
        check_csrf(saved, csrf)
        saved.user.require("reports")
        saved.user.require_account(account_id)
        return request.app.state.reconciliation.upload(saved.user, account_id, file.file.read(MAX_BYTES + 1))

    @router.post(API + "/status")
    def edit_status(
        request: Request,
        account_id: Annotated[UUID, Form()],
        kind: Annotated[str, Form()],
        csrf: Annotated[str, Form()],
        version: Annotated[UUID | None, Form()] = None,
        posting: Annotated[str, Form(max_length=256)] = "",
        sku: Annotated[str, Form(max_length=64)] = "",
        label: Annotated[str, Form(max_length=60)] = "",
        color: Annotated[str, Form()] = "",
        reset: Annotated[bool, Form()] = False,
    ):
        saved = current(request)
        check_csrf(saved, csrf)
        request.app.state.reconciliation.edit_status(
            saved.user, account_id, version, kind, label, color, reset=reset, posting=posting, sku=sku
        )
        return {"ok": True}

    @router.post(API + "/clear")
    def clear(
        request: Request,
        account_id: Annotated[UUID, Form()],
        number: Annotated[str, Form(max_length=64)],
        digest: Annotated[str, Form(max_length=64)],
        csrf: Annotated[str, Form()],
    ):
        saved = current(request)
        check_csrf(saved, csrf)
        request.app.state.reconciliation.clear(saved.user, account_id, number, digest)
        return {"ok": True}

    return router
