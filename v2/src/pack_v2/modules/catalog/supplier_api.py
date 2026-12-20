from datetime import datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import APIRouter, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import Numeric, case, func, select, true

from pack_v2.shared.errors import Conflict, DomainError
from pack_v2.web.deps import manager
from pack_v2.web.pagination import page_size
from pack_v2.web.query import msk
from pack_v2.web.views import render

from . import supplier_feed, warehouse_queries
from .commerce import enrich
from .locking import lock
from .models import CommerceItem, Offer, Product, Supplier, SupplierLine
from .supplier_feed import FIELDS, LIMIT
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
    tab: Literal["list", "settings", "match"] = "list",
    sid: str = "",
    q: str = Query("", max_length=256),
    stock: Literal["all", "gt", "lt", "zero"] = "all",
    qty: str = Query("0", pattern=r"^-?[0-9]{1,15}([.,][0-9]{1,6})?$"),
    sort: Literal["default", "name", "price", "stock"] = "default",
    direction: Literal["asc", "desc"] = "asc",
    page: int = Query(1, ge=1, le=10000),
):
    saved = access(request)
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
        if tab == "list":
            lock(tx, shared=True)
            result = supply_list(
                tx,
                saved.user,
                sources,
                base,
                q.strip(),
                stock,
                Decimal(qty.replace(",", ".")),
                sort,
                direction,
                page,
                size,
            )
            page = result["page"]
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
            sid=sid,
            tab=tab,
            q=q,
            stock=stock,
            qty=qty,
            sort=sort,
            direction=direction,
            page=page,
            result=result,
            count=count,
            fields=FIELDS,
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
        line = tx.get(SupplierLine, (sid, key))
        lock(tx, shared=True)
        active, _, _ = warehouse_queries._selection(state="active")
        if not line or line.target or not tx.scalar(select(active.c.id).where(active.c.id == target)):
            raise Conflict("Проверьте совпадение и обновите страницу")
        line.target = target
        line.manual = True
    return RedirectResponse(url("match", selected, page=page), 303)


def stock_totals():
    # Mirror commerce.enrich: linked cards roll up to their product, variants replace the parent.
    rows = (
        select(
            func.coalesce(CommerceItem.product_id, Offer.product_id, CommerceItem.offer_id).label("target"),
            CommerceItem.external_id.label("ext"),
            CommerceItem.payload["balances"].label("balances"),
        )
        .outerjoin(Offer, Offer.id == CommerceItem.offer_id)
        .where(CommerceItem.payload["deleted"].astext.is_distinct_from("true"))
        .cte()
    )
    variant = rows.alias()
    parent = (
        select(1)
        .where(
            variant.c.target == rows.c.target,
            func.strpos(variant.c.ext, "#") > 0,
            func.split_part(variant.c.ext, "#", 1) == rows.c.ext,
        )
        .exists()
    )
    parts = func.jsonb_each_text(rows.c.balances).table_valued("key", "value")
    return (
        select(rows.c.target, func.sum(parts.c.value.cast(Numeric)).label("qty"))
        .select_from(rows.join(parts, true()))
        .where(~parent)
        .group_by(rows.c.target)
        .subquery()
    )


def supply_list(tx, user, sources, base, query, stock, qty, sort, direction, page, size):
    active, _, _ = warehouse_queries._selection(query=query, state="active")
    stmt = (
        select(active, SupplierLine)
        .join_from(active, SupplierLine, SupplierLine.target == active.c.id)
        .where(base)
    )
    order = active.c.created_at
    if stock != "all" or sort == "stock":
        totals = stock_totals()
        stmt = stmt.outerjoin(totals, totals.c.target == active.c.id)
        amount = totals.c.qty
        if stock != "all":
            stmt = stmt.where({"gt": amount > qty, "lt": amount < qty, "zero": amount == 0}[stock])
        if sort == "stock":
            order = amount
    if sort == "name":
        stmt = stmt.outerjoin(Product, Product.id == active.c.id).outerjoin(Offer, Offer.id == active.c.id)
        order = func.lower(func.coalesce(Product.name, Offer.name))
    elif sort == "price":
        # Keep original supplier text for display and put missing/non-numeric prices last.
        raw = func.regexp_replace(SupplierLine.data["price"].astext, r"[[:space:]  ]", "", "g")
        value = func.replace(func.regexp_replace(raw, "(₽|руб[.]?|RUB)$", "", "i"), ",", ".")
        order = case((value.op("~")(r"^-?[0-9]{1,24}([.][0-9]{1,12})?$"), value.cast(Numeric)))
    total = tx.scalar(select(func.count()).select_from(stmt.subquery()))
    pages = max(1, (total + size - 1) // size)
    page = min(page, pages)
    primary = order.desc() if sort == "default" or direction == "desc" else order.asc()
    selected = tx.execute(
        stmt.order_by(primary.nulls_last(), active.c.id, SupplierLine.supplier, SupplierLine.key)
        .offset((page - 1) * size)
        .limit(size)
    ).all()
    items = warehouse_queries.page_items(tx, selected)
    enrich(tx, list({row.id: item for row, item in zip(selected, items, strict=True)}.values()), user, ())
    result = []
    for row, item in zip(selected, items, strict=True):
        line = row.SupplierLine
        result.append(dict(item, prices=[(sources[str(line.supplier)].title, line.data)]))
    return dict(items=result, pages=pages, page=page, total=total)
