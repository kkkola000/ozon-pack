from dataclasses import asdict
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import RedirectResponse

from pack_v2.shared.errors import DomainError
from pack_v2.web.deps import current, manager
from pack_v2.web.query import AccountFilter, SyncRequest

STATES = {
    "all": "Все товары",
    "active": "Активные",
    "archived": "В архиве",
    "missing": "Нет в последней загрузке",
}


def build_router() -> APIRouter:
    router = APIRouter()
    from .workspace_api import build_router as workspace_router
    from .workspace_api import cabinet_ids
    from .workspace_api import page as workspace_page

    router.include_router(workspace_router())
    from .commerce_api import router as commerce_router

    router.include_router(commerce_router)
    from .showcases import router as showcase_router
    from .supplier_api import router as supplier_router

    router.include_router(supplier_router)
    router.include_router(showcase_router)

    @router.get("/products")
    def products(
        request: Request,
        account_id: AccountFilter = None,
        q: Annotated[str, Query(max_length=512)] = "",
        state: Literal["all", "active", "archived", "missing"] = "all",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
        cab: Annotated[str, Query(max_length=4000)] = "",
        tab: Literal["catalog", "linked", "unlinked", "sets", "archive", "match"] = "catalog",
        market: Annotated[
            str, Query(pattern=r"^(all|1c|1c-[1-9][0-9]{0,8}|ozon|yandex|avito|wildberries)$")
        ] = "all",
        view: Literal["new", "linked", "skipped"] = "new",
        kind: Literal["all", "ordinary", "set", "kit"] = "all",
    ):
        saved = current(request)
        return workspace_page(
            request,
            saved,
            account_id=account_id,
            cab=cab,
            q=q,
            state=state,
            kind=kind,
            tab=tab,
            market=market,
            view=view,
            page=page,
        )

    @router.get("/api/v2/products")
    def product_data(
        request: Request,
        account_id: AccountFilter = None,
        q: Annotated[str, Query(max_length=512)] = "",
        state: Literal["all", "active", "archived", "missing"] = "all",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
    ):
        saved = current(request)
        return asdict(
            request.app.state.catalog.list_offers(
                saved.user, account_id=account_id, query=q, state=state, page=page
            )
        )

    @router.get("/api/v2/catalog/sync")
    def sync_status(request: Request):
        return [asdict(r) for r in request.app.state.catalog.sync_status(current(request).user)]

    @router.post("/api/v2/catalog/sync", status_code=202)
    def sync(request: Request, payload: SyncRequest):
        saved = manager(request, request.headers.get("x-csrf-token", ""))
        return {"run_ids": request.app.state.catalog.request_sync(saved.user, payload.account_id)}

    @router.post("/products/sync")
    def sync_form(
        request: Request,
        csrf: Annotated[str, Form()],
        account_id: Annotated[AccountFilter, Form()] = None,
        cab: Annotated[str, Form(max_length=4000)] = "",
        market: Annotated[Literal["all", "ozon", "yandex", "avito", "wildberries"], Form()] = "all",
    ):
        saved = manager(request, csrf)
        selected = cabinet_ids(cab, account_id)
        if market != "all":
            selected = tuple(
                a.id
                for a in request.app.state.connections.account_labels(saved.user)
                if a.marketplace == market and (not selected or a.id in selected)
            )
            if not selected:
                raise DomainError("Нет кабинетов выбранной площадки")
        ids = []
        for account in selected or (None,):
            ids.extend(request.app.state.catalog.request_sync(saved.user, account))
        params = {"queued": str(len(ids)), "market": market}
        if selected:
            params["cab"] = ",".join(map(str, selected))
        if account_id:
            params["account_id"] = str(account_id)
        return RedirectResponse("/products?" + urlencode(params), 303)

    return router
