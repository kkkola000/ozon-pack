from datetime import datetime
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import APIRouter, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import Numeric, case, delete, func, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from pack_v2.shared.errors import Conflict, DomainError
from pack_v2.web.deps import manager
from pack_v2.web.pagination import page_size
from pack_v2.web.query import msk
from pack_v2.web.views import render

from . import stock_norms, supplier_feed, warehouse_queries
from .commerce import display, enrich, group_tree, source_names
from .locking import lock
from .models import (
    CommerceItem,
    Offer,
    Product,
    StockNorm,
    Supplier,
    SupplierLine,
    SupplyArchive,
)
from .supplier_feed import FIELDS, LIMIT, money
from .suppliers import index, matches, read, snapshot

router = APIRouter(prefix="/replenishment")


def access(request, csrf=None):
    saved = manager(request, csrf)
    saved.user.require("products")
    return saved


def url(tab, sid=None, q="", page=1):
    return "/replenishment?" + urlencode(dict(tab=tab, sid=sid or "", q=q, page=page))


@router.get("")
def view(
    request: Request,
    tab: Literal["list", "settings", "match", "norms", "archive", "showcases"] = "list",
    sid: str = "",
    source: int = Query(0, ge=0, le=2147483647),
    group: str = Query("", max_length=280),
    q: str = Query("", max_length=256),
    sort: Literal["default", "name", "price", "stock", "need"] = "name",
    need: Literal["all", "buy", "enough", "unset"] = "all",
    direction: Literal["asc", "desc"] = "asc",
    page: int = Query(1, ge=1, le=10000),
):
    saved = access(request)
    if tab == "settings":
        saved.user.require("purchase_cost")
    if sort == "default":
        sort, direction = "name", "asc"
    catalog = request.app.state.catalog
    size = page_size(request)
    result = {}
    with catalog.db.transaction(saved.user) as tx:
        sources = {str(s.id): s for s in tx.scalars(select(Supplier).order_by(Supplier.title))}
        if sid and sid not in sources:
            raise DomainError("Поставщик не найден")
        ids = [sources[sid].id] if sid else [s.id for s in sources.values()]
        base = SupplierLine.supplier.in_(ids)
        pending = base & SupplierLine.target.is_(None)
        count = tx.scalar(select(func.count()).select_from(SupplierLine).where(pending))
        if tab in ("list", "archive"):
            lock(tx, shared=True)
            result = supply_list(
                tx,
                saved.user,
                sources,
                base if sid else None,
                q.strip(),
                sort,
                direction,
                need,
                page,
                size,
                source=source,
                group=group,
                archived=tab == "archive",
            )
            page = result["page"]
        elif tab == "showcases":
            from .showcases import settings

            result = settings(tx, saved.user, request.query_params.get("edit"))
        elif tab == "match":
            pages = max(1, (count + size - 1) // size)
            page = min(page, pages)
            lines = list(
                tx.scalars(
                    select(SupplierLine)
                    .where(pending)
                    .order_by(SupplierLine.supplier, SupplierLine.key)
                    .offset((page - 1) * size)
                    .limit(size)
                )
            )
            idx = index(tx)
            choices = [(s, sources[str(s.supplier)], matches(idx, s.data)) for s in lines]
            keys = set().union(*(c for _, _, c in choices))
            labels = {}
            for model in (Product, Offer):
                for key, name, article in tx.execute(
                    select(model.id, model.name, model.article).where(model.id.in_(keys))
                ):
                    labels[key] = f"{name} · {article or '—'} · {str(key)[:8]}"
            result = dict(choices=choices, labels=labels, pages=pages)
        return render(
            request,
            "replenishment.html",
            saved=saved,
            title="Пополнение запасов",
            active_tab="replenishment",
            sources=sources,
            src=sources.get(sid),
            source=source,
            bases=source_names(tx),
            sid=sid,
            group=group,
            tab=tab,
            q=q,
            sort=sort,
            direction=direction,
            need=need,
            page=page,
            result=result,
            count=count,
            fields=FIELDS,
            money=money,
            url=url,
            last=lambda s: msk(datetime.fromisoformat(s.config["last"])),
        )


def checked(tx, sid, revision, lock=False):
    src = tx.get(Supplier, sid, with_for_update=lock)
    if not src or src.revision != revision:
        raise Conflict("Прайс изменился. Обновите страницу")
    return src


def source_data(saved, service, link, file, sid, revision):
    link = link.strip()
    if file and not file.filename and not file.size:
        file = None
    if file and link:
        raise DomainError("Укажите только один источник прайса")
    data = file.file.read(LIMIT + 1) if file else None
    if sid and not file and not link:
        with service.db.transaction(saved.user) as tx:
            old = checked(tx, sid, revision)
            if old.link:
                link = service.box.open(old.link).decode()
    if not link and data is None:
        raise DomainError("Выберите файл или укажите ссылку")
    return data, link


@router.post("/preview")
def preview(
    request: Request,
    csrf: str = Form(""),
    sid: UUID | None = Form(None),
    revision: UUID | None = Form(None),
    link: str = Form("", max_length=4096),
    file: UploadFile | None = None,
    header: int = Form(1, ge=0, le=1000),
):
    saved = access(request, csrf)
    saved.user.require("purchase_cost")
    try:
        data, link = source_data(saved, request.app.state.catalog.suppliers, link, file, sid, revision)
        if data is None:
            data = supplier_feed.download(link)
        result = supplier_feed.preview(data, header)
    except DomainError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    except Exception:
        return JSONResponse(
            {"detail": "Не удалось прочитать прайс. Проверьте ссылку и формат файла"}, status_code=400
        )
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/save")
def save(
    request: Request,
    csrf: str = Form(""),
    title: str = Form(max_length=160),
    sid: UUID | None = Form(None),
    revision: UUID | None = Form(None),
    link: str = Form("", max_length=4096),
    file: UploadFile | None = None,
    minutes: int = Form(0, ge=0, le=525600),
    header: int = Form(1, ge=0, le=1000),
    positional: bool = Form(False),
    article: str = Form(""),
    barcode: str = Form(""),
    name: str = Form(""),
    stock: str = Form(""),
    price: str = Form(""),
    cost: str = Form(""),
):
    saved = access(request, csrf)
    saved.user.require("purchase_cost")
    service = request.app.state.catalog.suppliers
    if not title.strip():
        raise DomainError("Укажите название поставщика")
    data, link = source_data(saved, service, link, file, sid, revision)
    fields = dict(article=article, barcode=barcode, name=name, stock=stock, price=price, cost=cost)
    config = dict(
        fields={k: v.strip() for k, v in fields.items()},
        minutes=minutes if link else 0,
        header=header,
        positional=positional,
    )
    rows = read(config, data, link)
    with service.db.transaction(saved.user) as tx:
        src = checked(tx, sid, revision, True) if sid else Supplier(id=uuid4(), revision=uuid4())
        src.title = title.strip()
        src.config = config
        src.link = service.box.seal(link.encode()) if link else None
        tx.add(src)
        snapshot(tx, src, rows)
        return RedirectResponse(url("settings", src.id), 303)


@router.post("/match")
def match(
    request: Request,
    csrf: str = Form(""),
    sid: UUID = Form(),
    revision: UUID = Form(),
    key: str = Form(),
    target: UUID = Form(),
    selected: str = Form(""),
    page: int = Form(1, ge=1, le=10000),
):
    saved = access(request, csrf)
    with request.app.state.db.transaction(saved.user) as tx:
        checked(tx, sid, revision, True)
        lock(tx, shared=True)
        line = tx.get(SupplierLine, (sid, key))
        active, _, _ = warehouse_queries._selection(state="active")
        if not line or line.target or not tx.scalar(select(active.c.id).where(active.c.id == target)):
            raise Conflict("Проверьте совпадение и обновите страницу")
        line.target = target
        line.manual = True
    return RedirectResponse(url("match", selected, page=page), 303)


def stock_totals(source=0, *, by_source=False):
    # Mirror commerce.enrich: linked cards roll up to their product, variants replace the parent.
    rows = (
        select(
            func.coalesce(CommerceItem.product_id, Offer.product_id, CommerceItem.offer_id).label("target"),
            CommerceItem.source_id,
            CommerceItem.external_id.label("ext"),
            CommerceItem.payload["balances"].label("balances"),
        )
        .outerjoin(Offer, Offer.id == CommerceItem.offer_id)
        .where(
            CommerceItem.present,
            CommerceItem.source_id == source if source else True,
            CommerceItem.payload["deleted"].astext.is_distinct_from("true"),
        )
        .cte()
    )
    variant = rows.alias()
    parent = (
        select(1)
        .where(
            variant.c.target == rows.c.target,
            variant.c.source_id == rows.c.source_id,
            func.strpos(variant.c.ext, "#") > 0,
            func.split_part(variant.c.ext, "#", 1) == rows.c.ext,
        )
        .exists()
    )
    parts = func.jsonb_each_text(rows.c.balances).table_valued("key", "value")
    keys = [rows.c.target, rows.c.source_id, parts.c.key] if by_source else [rows.c.target]
    return (
        select(*keys, func.sum(parts.c.value.cast(Numeric)).label("qty"))
        .select_from(rows.join(parts, true(), isouter=by_source))
        .where(~parent)
        .group_by(*keys)
        .subquery()
    )


def supply_query(query="", base=None, archived=False):
    active, _, _ = warehouse_queries._selection(query=query, state="active")
    stmt = select(active, SupplierLine).join_from(
        active, SupplierLine, SupplierLine.target == active.c.id, isouter=base is None
    )
    if base is None:
        stmt = stmt.where(
            SupplierLine.target.is_not(None) | active.c.id.in_(warehouse_queries.commerce_targets())
        )
    else:
        stmt = stmt.where(base)
    hidden = select(SupplyArchive.target).where(SupplyArchive.target == active.c.id).exists()
    stmt = stmt.where(hidden if archived else ~hidden)
    return active, stmt


def supply_list(
    tx, user, sources, base, query, sort, direction, need, page, size, *, group, archived, source=0
):
    active, stmt = supply_query(query, base, archived)
    if source:
        stmt = stmt.where(active.c.id.in_(warehouse_queries.commerce_targets(source, present=not archived)))
    groups, members = supply_groups(tx, stmt, active, group, source)
    if group:
        stmt = stmt.where(active.c.id.in_(members))
    totals = stock_totals(source)
    norm = StockNorm.quantity
    shortage = case(
        ((norm.is_not(None)) & (totals.c.qty.is_not(None)), func.greatest(norm - totals.c.qty, 0))
    ).label("shortage")
    stmt = (
        stmt.outerjoin(StockNorm, StockNorm.target == active.c.id)
        .outerjoin(totals, totals.c.target == active.c.id)
        .add_columns(norm, shortage)
    )
    if need != "all":
        stmt = stmt.where({"buy": shortage > 0, "enough": shortage == 0, "unset": norm.is_(None)}[need])
    if sort == "stock":
        order = totals.c.qty
    elif sort == "need":
        order = shortage
    elif sort == "name":
        # Match the displayed name, including products named from their main card.
        stmt = stmt.outerjoin(Product, Product.id == active.c.id).outerjoin(
            Offer, Offer.id == case((active.c.warehouse, Product.main_offer_id), else_=active.c.id)
        )
        name = func.coalesce(case((Product.use_source_name, Offer.name)), Product.name, Offer.name)
        order = func.replace(func.lower(func.trim(name)), "ё", "е")
    elif sort == "price":
        # Keep original supplier text for display and put missing/non-numeric prices last.
        raw = func.regexp_replace(SupplierLine.data["price"].astext, r"[[:space:]  ]", "", "g")
        value = func.replace(func.regexp_replace(raw, "(₽|руб[.]?|RUB)$", "", "i"), ",", ".")
        order = case((value.op("~")(r"^-?[0-9]{1,24}([.][0-9]{1,12})?$"), value.cast(Numeric)))
    total = tx.scalar(select(func.count()).select_from(stmt.subquery()))
    pages = max(1, (total + size - 1) // size)
    page = min(page, pages)
    primary = order.desc() if direction == "desc" else order.asc()
    selected = tx.execute(
        stmt.order_by(primary.nulls_last(), active.c.id, SupplierLine.supplier, SupplierLine.key)
        .offset((page - 1) * size)
        .limit(size)
    ).all()
    items = warehouse_queries.page_items(tx, selected)
    enrich(
        tx,
        list({row.id: item for row, item in zip(selected, items, strict=True)}.values()),
        user,
        (),
        source_id=source,
    )
    result = []
    for row, item in zip(selected, items, strict=True):
        line = row.SupplierLine
        result.append(
            dict(
                item,
                norm=row.quantity,
                shortage=display(row.shortage) if row.shortage is not None else None,
                prices=[
                    (
                        sources[str(line.supplier)].title,
                        line.data
                        if user.can("purchase_cost")
                        else {k: v for k, v in line.data.items() if k != "cost"},
                    )
                ]
                if line
                else [(None, {})],
            )
        )
    return dict(items=result, pages=pages, page=page, total=total, groups=groups)


@router.get("/norms.xlsx")
def download_norms(request: Request):
    saved = access(request)
    saved.user.require("export")
    with request.app.state.db.transaction(saved.user) as tx:
        data = stock_norms.export(tx, saved.user)
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="stock-norms.xlsx"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/norms")
def upload_norms(request: Request, file: UploadFile, csrf: str = Form("")):
    saved = access(request, csrf)
    changes = stock_norms.parse(file.file.read(stock_norms.LIMIT + 1))
    with request.app.state.db.transaction(saved.user) as tx:
        stock_norms.save(tx, changes)
    return RedirectResponse(url("norms") + "&saved_norms=1", 303)


@router.post("/archive")
def archive_products(
    request: Request,
    targets: list[UUID] = Form(..., min_length=1, max_length=100),
    operation: Literal["archive", "restore"] = Form(...),
    csrf: str = Form(""),
):
    saved = access(request, csrf)
    keys = set(targets)
    with request.app.state.db.transaction(saved.user) as tx:
        lock(tx)
        if operation == "archive":
            active, _, _ = warehouse_queries._selection(state="active")
            current = (
                select(active.c.id)
                .outerjoin(SupplierLine, SupplierLine.target == active.c.id)
                .where(
                    SupplierLine.target.is_not(None) | active.c.id.in_(warehouse_queries.commerce_targets())
                )
                .where(active.c.id.in_(keys))
            )
            if set(tx.scalars(current)) != keys:
                raise Conflict("Список товаров изменился. Обновите страницу")
            tx.execute(
                insert(SupplyArchive)
                .values([dict(target=k) for k in keys])
                .on_conflict_do_update(index_elements=[SupplyArchive.target], set_={"automatic": False})
            )
        else:
            tx.execute(delete(SupplyArchive).where(SupplyArchive.target.in_(keys)))
    params = {
        k: v
        for k, v in request.query_params.items()
        if k in ("sid", "group", "q", "sort", "direction", "need", "page", "page_size")
    }
    params["tab"] = "archive" if operation == "restore" else "list"
    return RedirectResponse("/replenishment?" + urlencode(params), 303)


def supply_groups(tx, stmt, active, selected, source=0):
    """Resolve CommerceML groups for the visible supplier scope, including variant parents."""
    tree = group_tree(tx)
    membership = group_membership(source)
    visible = stmt.with_only_columns(active.c.id, maintain_column_froms=True)
    used = tx.scalars(select(membership.c.gid).where(membership.c.target.in_(visible)).distinct())
    labels = {}
    descendants = []
    for gid in used:
        chain = []
        key = gid
        while key and key not in chain and len(chain) < 64:
            chain.append(key)
            key = tree.get(key, ("", ""))[1]
        if selected in chain:
            descendants.append(gid)
        path = []
        for key in reversed(chain):
            path.append(tree.get(key, (key, ""))[0])
            labels[key] = " / ".join(path)
    if selected and selected not in labels:
        labels[selected] = tree.get(selected, (selected, ""))[0]
    options = dict(sorted(labels.items(), key=lambda pair: pair[1].casefold()))
    return options, select(membership.c.target).where(membership.c.gid.in_(descendants))


def group_membership(source=0):
    parent = aliased(CommerceItem)
    target = func.coalesce(CommerceItem.product_id, Offer.product_id, CommerceItem.offer_id)
    ids = func.coalesce(CommerceItem.payload["groups"], parent.payload["groups"])
    membership = (
        select(
            CommerceItem.source_id, target.label("target"), func.jsonb_array_elements_text(ids).label("gid")
        )
        .outerjoin(Offer, Offer.id == CommerceItem.offer_id)
        .outerjoin(
            parent,
            (func.strpos(CommerceItem.external_id, "#") > 0)
            & (parent.source_id == CommerceItem.source_id)
            & (parent.external_id == func.split_part(CommerceItem.external_id, "#", 1)),
        )
        .where(
            CommerceItem.present,
            CommerceItem.source_id == source if source else True,
            CommerceItem.payload["deleted"].astext.is_distinct_from("true"),
        )
        .subquery()
    )
    cols = membership.c
    gid = case((cols.source_id == 1, cols.gid), else_=func.concat(cols.source_id, ":", cols.gid))
    return select(cols.target, gid.label("gid"), cols.source_id).subquery()
