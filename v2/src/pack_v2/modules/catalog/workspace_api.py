"""Warehouse editing routes. Original read-only offer API remains compatible."""

from typing import Annotated, Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from pack_v2.shared.errors import DomainError
from pack_v2.web.deps import current, manager
from pack_v2.web.pagination import page_size
from pack_v2.web.query import SYNC_STATUSES, msk
from pack_v2.web.views import render


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    command_id: UUID


class Save(Input):
    revision: Annotated[int | None, Field(ge=0)] = None
    name: Annotated[str, Field(max_length=500)] = ""
    article: Annotated[str, Field(max_length=200)] = ""
    use_source_name: StrictBool = False
    use_source_article: StrictBool = False
    archived: StrictBool = False
    codes: Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=50)] = []
    main_offer_id: UUID | None = None
    offer_id: UUID | None = None
    offer_revision: Annotated[int | None, Field(ge=0)] = None


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    id: UUID
    revision: Annotated[int, Field(ge=0)]
    product_id: UUID | None = None
    product_revision: Annotated[int | None, Field(ge=0)] = None


class Link(Input):
    entries: Annotated[list[Entry], Field(min_length=1, max_length=100)]
    main_offer_id: UUID
    product_id: UUID | None = None
    revision: Annotated[int | None, Field(ge=0)] = None
    composition_from: UUID | None = None


class Detach(Input):
    revision: Annotated[int, Field(ge=0)]
    offer_id: UUID | None = None


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    id: UUID | None = None
    revision: Annotated[int | None, Field(ge=0)] = None
    quantity: Annotated[StrictInt, Field(ge=1, le=1000)]
    code: Annotated[str, Field(max_length=200)] = ""
    name: Annotated[str, Field(max_length=500)] = ""


class Composition(Input):
    revision: Annotated[int, Field(ge=0)]
    kind: Literal["ordinary", "set", "kit"]
    components: Annotated[list[Part], Field(max_length=50)] = []
    active: StrictBool = True


class Skip(Input):
    article: Annotated[str, Field(min_length=1, max_length=256)]
    undo: StrictBool = False


def cabinet_ids(value, account_id=None):
    try:
        ids = tuple(dict.fromkeys(UUID(v) for v in value.split(",") if v))
    except ValueError as error:
        raise DomainError("Проверьте фильтр кабинетов") from error
    if len(ids) > 100:
        raise DomainError("Слишком много кабинетов в фильтре")
    return ids or ((account_id,) if account_id else ())


def page(
    request,
    saved,
    *,
    account_id=None,
    cab="",
    q="",
    state="all",
    kind="all",
    tab="catalog",
    market="all",
    view="new",
    page=1,
):
    saved.user.require("products")
    catalog = request.app.state.catalog
    ids = cabinet_ids(cab, account_id)
    accounts = request.app.state.connections.account_labels(saved.user)
    if tab == "match" and market.startswith("1c"):
        market = "all"
    commerce_only = market.startswith("1c")
    commerce_source = int(market[3:]) if market.startswith("1c-") else (0 if commerce_only else None)
    effective_ids = ids
    if market != "all" and not commerce_only:
        effective_ids = tuple(a.id for a in accounts if a.marketplace == market and (not ids or a.id in ids))
    empty_scope = market != "all" and not commerce_only and not effective_ids
    effective_state = "archived" if tab == "archive" else state
    with catalog.db.transaction() as tx:
        from sqlalchemy import func, select

        from .commerce import source_names
        from .models import Offer

        bases = source_names(tx)
        counts = dict(
            tx.execute(
                select(Offer.account_id, func.count())
                .where(Offer.archived.is_not(True))
                .group_by(Offer.account_id)
            ).all()
        )
    result = (
        {"items": [], "total": 0, "page": page, "pages": 1, "offer_count": 0}
        if empty_scope
        else (
            catalog.workspace.matches(
                saved.user, account_ids=effective_ids, query=q, view=view, page=page, size=page_size(request)
            )
            if tab == "match"
            else catalog.workspace.listing(
                saved.user,
                account_ids=effective_ids,
                query=q,
                state=effective_state,
                commerce_source=commerce_source,
                kind=("composed" if kind == "all" and tab == "sets" else kind),
                page=page,
                size=page_size(request),
                link_state=tab if tab in ("linked", "unlinked") else "all",
            )
        )
    )
    totals = (
        {"all": 0, "unlinked": 0}
        if empty_scope
        else catalog.workspace.totals(saved.user, account_ids=effective_ids, commerce_source=commerce_source)
    )
    active_tab = (
        "match" if tab in ("match", "linked") else "catalog" if tab in ("unlinked", "archive") else tab
    )

    def url(**changes):
        params = {
            "tab": tab,
            "cab": ",".join(str(v) for v in ids),
            "q": q,
            "state": state,
            "kind": kind,
            "view": view,
            "market": market,
            "page": page,
        }
        params.update(changes)
        return "/products?" + urlencode(params)

    return render(
        request,
        "products.html",
        saved=saved,
        title="Товары",
        bases=bases,
        active_tab="products",
        result=result,
        accounts=accounts,
        sync_accounts=[
            a
            for a in accounts
            if not commerce_only and not empty_scope and (not effective_ids or a.id in effective_ids)
        ],
        refresh_ids=effective_ids,
        empty_scope=empty_scope or commerce_only,
        totals=totals,
        active_product_tab=active_tab,
        counts=counts,
        selected_ids=ids,
        q=q,
        state=effective_state,
        kind=kind,
        tab=tab,
        market=market,
        view=view,
        url=url,
        page_url=lambda number: url(page=number),
        syncs=catalog.sync_status(saved.user),
        queued=request.query_params.get("queued"),
        sync_statuses=SYNC_STATUSES,
        table_export_url="/api/v2/catalog/matching-table.xlsx?"
        + urlencode({"cab": cab, "market": market, "q": q}),
        msk=msk,
    )


def build_router():
    router = APIRouter()
    from .matching_table_api import build_router as table_router

    router.include_router(table_router())

    def service(request):
        return request.app.state.catalog.workspace

    def writer(request):
        return manager(request, request.headers.get("x-csrf-token", "")).user

    @router.get("/api/v2/catalog/warehouse")
    def listing(
        request: Request,
        q: Annotated[str, Query(max_length=512)] = "",
        cab: str = "",
        state: Literal["all", "active", "archived", "missing"] = "all",
        kind: Literal["all", "ordinary", "set", "kit", "composed"] = "all",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
    ):
        return service(request).listing(
            current(request).user, query=q, account_ids=cabinet_ids(cab), state=state, kind=kind, page=page
        )

    @router.get("/api/v2/catalog/offers")
    def offers(
        request: Request,
        q: Annotated[str, Query(max_length=512)] = "",
        cab: str = "",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
    ):
        return service(request).find_offers(current(request).user, q, cabinet_ids(cab), page)

    @router.get("/api/v2/catalog/matches")
    def matches(
        request: Request,
        q: Annotated[str, Query(max_length=512)] = "",
        cab: str = "",
        view: Literal["new", "linked", "skipped"] = "new",
        page: Annotated[int, Query(ge=1, le=10000)] = 1,
    ):
        return service(request).matches(
            current(request).user, query=q, account_ids=cabinet_ids(cab), view=view, page=page
        )

    @router.get("/api/v2/catalog/items/{product_id}")
    def detail(request: Request, product_id: UUID):
        return service(request).detail(current(request).user, product_id)

    @router.post("/api/v2/catalog/items")
    def create(request: Request, payload: Save):
        data = payload.model_dump()
        command = data.pop("command_id")
        return service(request).save(writer(request), command, **data)

    @router.patch("/api/v2/catalog/items/{product_id}")
    def save(request: Request, product_id: UUID, payload: Save):
        data = payload.model_dump()
        command = data.pop("command_id")
        return service(request).save(writer(request), command, product_id=product_id, **data)

    @router.post("/api/v2/catalog/links")
    def link(request: Request, payload: Link):
        data = payload.model_dump()
        command = data.pop("command_id")
        return service(request).link(writer(request), command, **data)

    @router.post("/api/v2/catalog/items/{product_id}/detach")
    def detach(request: Request, product_id: UUID, payload: Detach):
        return service(request).detach(
            writer(request), payload.command_id, product_id, payload.revision, offer_id=payload.offer_id
        )

    @router.put("/api/v2/catalog/items/{product_id}/composition")
    def composition(request: Request, product_id: UUID, payload: Composition):
        return service(request).composition(
            writer(request),
            payload.command_id,
            product_id,
            payload.revision,
            kind=payload.kind,
            components=[p.model_dump() for p in payload.components],
            active=payload.active,
        )

    @router.post("/api/v2/catalog/matches/skip")
    def skip(request: Request, payload: Skip):
        return service(request).skip(writer(request), payload.command_id, payload.article, undo=payload.undo)

    def editor(request, item, composition=False, initial_kind="set"):
        saved = current(request)
        saved.user.require("products")
        return render(
            request,
            "product_editor.html",
            saved=saved,
            title="Состав товара" if composition else "Карточка товара",
            active_tab="products",
            item=item,
            composition_editor=composition,
            initial_kind=initial_kind,
            accounts=request.app.state.connections.account_labels(saved.user),
        )

    @router.get("/products/new")
    def new(request: Request):
        current(request).user.require("settings")
        return editor(
            request,
            {
                "id": None,
                "name": "",
                "article": "",
                "local_name": "",
                "local_article": "",
                "cards": [],
                "own_codes": [],
                "components": [],
                "used_in": [],
                "use_source_name": False,
                "use_source_article": False,
                "archived": False,
                "revision": None,
            },
        )

    @router.get("/products/offers/{offer_id}")
    def offer(request: Request, offer_id: UUID):
        saved = current(request)
        card = service(request).offer(saved.user, offer_id)
        if card["product_id"]:
            return RedirectResponse("/products/items/" + card["product_id"], 303)
        return editor(
            request,
            {
                "id": None,
                "offer_id": card["id"],
                "offer_revision": card["revision"],
                "name": card["name"],
                "article": card["article"],
                "local_name": card["name"],
                "local_article": (card["article"] or "")[:200],
                "image_url": card["image_url"],
                "cards": [card],
                "own_codes": [],
                "components": [],
                "used_in": [],
                "main_offer_id": card["id"],
                "use_source_name": True,
                "use_source_article": True,
                "archived": False,
                "revision": None,
            },
        )

    @router.get("/products/items/{product_id}")
    def product(request: Request, product_id: UUID):
        return editor(request, service(request).detail(current(request).user, product_id))

    @router.get("/products/items/{product_id}/composition")
    def composition_editor(request: Request, product_id: UUID, kind: Literal["set", "kit"] = "set"):
        return editor(request, service(request).detail(current(request).user, product_id), True, kind)

    return router
