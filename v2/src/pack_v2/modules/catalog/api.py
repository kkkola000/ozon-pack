from dataclasses import asdict
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import RedirectResponse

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
    from .workspace_api import page as workspace_page

    router.include_router(workspace_router())

    @router.get("/products")
    def products(
        request: Request,
        account_id: AccountFilter = None,
        q: Annotated[str, Query(max_length=512)] = "",
        state: Literal["all", "active", "archived", "missing"] = "all",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
        cab: Annotated[str, Query(max_length=4000)] = "",
        tab: Literal["catalog", "sets", "match"] = "catalog",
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
        request: Request, csrf: Annotated[str, Form()], account_id: Annotated[AccountFilter, Form()] = None
    ):
        saved = manager(request, csrf)
        selected = account_id
        ids = request.app.state.catalog.request_sync(saved.user, selected)
        params = {"queued": str(len(ids))}
        if selected:
            params["account_id"] = str(selected)
        return RedirectResponse("/products?" + urlencode(params), 303)

    return router
