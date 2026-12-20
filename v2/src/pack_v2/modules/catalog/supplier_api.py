from datetime import datetime
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import APIRouter, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, select

from pack_v2.shared.errors import Conflict, DomainError
from pack_v2.web.deps import manager
from pack_v2.web.pagination import page_size
from pack_v2.web.query import msk
from pack_v2.web.views import render

from . import supplier_feed, warehouse_queries
from .commerce import enrich
from .locking import lock
from .models import Offer, Product, Supplier, SupplierLine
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
            targets = select(SupplierLine.target).where(base, SupplierLine.target.is_not(None))
            result = warehouse_queries.listing(
                tx, query=q.strip(), state="active", page=page, size=size, targets=targets
            )
            enrich(tx, result["items"], saved.user, ())
            items = {UUID(i["id"] or i["offer_id"]): i for i in result["items"]}
            for item in items.values():
                item["prices"] = []
            for line in tx.scalars(
                select(SupplierLine)
                .where(base, SupplierLine.target.in_(items.keys()))
                .order_by(SupplierLine.supplier, SupplierLine.key)
            ):
                items[line.target]["prices"].append((sources[str(line.supplier)].title, line.data))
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
