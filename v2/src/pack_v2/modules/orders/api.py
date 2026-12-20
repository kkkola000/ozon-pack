from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse

from pack_v2.integrations.contracts import market_title
from pack_v2.shared.errors import DomainError
from pack_v2.web.deps import check_csrf, current
from pack_v2.web.pagination import page_size
from pack_v2.web.query import SHIPMENT_STATES as STATES
from pack_v2.web.query import SYNC_STATUSES, AccountFilter, DayFilter, SyncRequest, money, msk
from pack_v2.web.views import render

FIELDS = {
    "cis": "Честный знак",
    "gtd": "ГТД",
    "rnpt": "РНПТ",
    "weight": "Вес",
    "imei": "IMEI",
    "country": "Страна",
}


class OrderSyncRequest(SyncRequest):
    since: DayFilter = None
    until: DayFilter = None


def _list_period(since, until):
    if since is None and until is None:
        today = datetime.now(ZoneInfo("Europe/Moscow")).date()
        return today - timedelta(days=6), today
    return since, until


def build_router():
    router = APIRouter()

    @router.get("/orders")
    def orders(
        request: Request,
        account_id: AccountFilter = None,
        q: Annotated[str, Query(max_length=512)] = "",
        state: str = "awaiting_assembly",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
        since: DayFilter = None,
        until: DayFilter = None,
    ):
        saved = current(request)
        saved.user.require("orders")
        service = request.app.state.orders
        default_period = since is None and until is None
        since, until = _list_period(since, until)
        result = service.list_shipments(
            saved.user,
            account_id=account_id,
            query=q,
            state=state,
            page=page,
            size=page_size(request),
            since=since,
            until=until,
        )
        accounts = request.app.state.connections.account_labels(saved.user, section="orders")
        counts = service.shipment_counts(saved.user, account_id=account_id, query=q, since=since, until=until)
        syncs = service.sync_status(saved.user)
        selected_syncs = [s for s in syncs if not account_id or s.account_id == account_id]
        latest = max((s.last_success_at for s in selected_syncs if s.last_success_at), default=None)

        def url(**changes):
            params = {"q": q, "state": state, "page": page, "since": since, "until": until}
            if account_id:
                params["account_id"] = str(account_id)
            params.update(changes)
            return "/orders?" + urlencode({k: v for k, v in params.items() if v is not None and v != ""})

        return render(
            request,
            "orders.html",
            saved=saved,
            title="Заказы",
            active_tab="orders",
            result=result,
            accounts=accounts,
            account_names={a.id: a.title for a in accounts},
            account_markets={a.id: market_title(a.marketplace) for a in accounts},
            selected_account=account_id,
            q=q,
            state=state,
            since=since,
            until=until,
            default_period=default_period,
            state_counts=counts,
            url=url,
            latest_sync=latest,
            sync_attention=any(
                s.status in ("failed", "stale", "retrying", "running", "queued") for s in selected_syncs
            ),
            states=STATES,
            page_url=lambda number: url(page=number),
            msk=msk,
            syncs=syncs,
            sync_statuses=SYNC_STATUSES,
            sync_endpoint="/api/v2/orders/sync",
            sync_refresh="orders-refresh",
            sync_unit="Отправлений",
            sync_caption="Последняя успешная загрузка",
        )

    @router.get("/orders/{shipment_id}")
    def detail(request: Request, shipment_id: UUID):
        saved = current(request)
        result = request.app.state.orders.shipment(saved.user, shipment_id)
        accounts = request.app.state.connections.account_labels(saved.user, section="orders")
        return render(
            request,
            "order_detail.html",
            saved=saved,
            title=result.shipment.posting_number,
            active_tab="orders",
            detail=result,
            delivery=request.app.state.orders.delivery(saved.user, shipment_id),
            states=STATES,
            fields=FIELDS,
            money=money,
            msk=msk,
            account_names={a.id: a.title for a in accounts},
            account_markets={a.id: market_title(a.marketplace) for a in accounts},
        )

    @router.get("/api/v2/orders")
    def data(
        request: Request,
        account_id: AccountFilter = None,
        q: Annotated[str, Query(max_length=512)] = "",
        state: str = "all",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
        since: DayFilter = None,
        until: DayFilter = None,
    ):
        since, until = _list_period(since, until)
        return asdict(
            request.app.state.orders.list_shipments(
                current(request).user,
                account_id=account_id,
                query=q,
                state=state,
                page=page,
                since=since,
                until=until,
            )
        )

    @router.get("/api/v2/orders/sync")
    def status(request: Request, ids: Annotated[list[UUID] | None, Query(max_length=100)] = None):
        actor = current(request).user
        service = request.app.state.orders
        if ids is not None:
            return service.refresh_status(actor, ids)
        return [asdict(r) for r in service.sync_status(actor)]

    @router.get("/api/v2/orders/{shipment_id}/wildberries-contact")
    def wildberries_contact(request: Request, shipment_id: UUID):
        actor = current(request).user
        orders, connections = request.app.state.orders, request.app.state.connections
        shipment = orders.shipment(actor, shipment_id).shipment
        with orders.db.transaction() as tx:
            source = connections.source_for_sync(tx, shipment.account_id)
        if source.marketplace != "wildberries" or shipment.state not in ("awaiting_dispatch", "in_delivery"):
            raise DomainError("Контакт доступен после подтверждения сборки Wildberries")
        with connections.reader_for_sync(source) as reader:
            contact = reader.delivery_contact(shipment.posting_number)
        return JSONResponse(contact, headers={"Cache-Control": "no-store"})

    @router.get("/api/v2/orders/{shipment_id}")
    def data_detail(request: Request, shipment_id: UUID):
        return asdict(request.app.state.orders.shipment(current(request).user, shipment_id))

    @router.post("/api/v2/orders/sync", status_code=202)
    def sync(request: Request, payload: OrderSyncRequest):
        saved = current(request)
        saved.user.require("orders")
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return {
            "run_ids": request.app.state.orders.request_refresh(
                saved.user, payload.account_id, since=payload.since, until=payload.until
            )
        }

    @router.post("/orders/sync")
    def sync_form(
        request: Request,
        csrf: Annotated[str, Form()],
        account_id: Annotated[AccountFilter, Form()] = None,
        state: Annotated[str, Form()] = "awaiting_assembly",
        q: Annotated[str, Form(max_length=512)] = "",
        since: Annotated[DayFilter, Form()] = None,
        until: Annotated[DayFilter, Form()] = None,
    ):
        saved = current(request)
        saved.user.require("orders")
        check_csrf(saved, csrf)
        if state not in STATES or since and until and since > until:
            raise DomainError("Проверьте фильтры заказов")
        request.app.state.orders.request_refresh(saved.user, account_id, since=since, until=until)
        params = {"state": state, "q": q}
        if account_id:
            params["account_id"] = str(account_id)
        if since:
            params["since"] = since.isoformat()
        if until:
            params["until"] = until.isoformat()
        return RedirectResponse("/orders?" + urlencode(params), 303)

    return router
