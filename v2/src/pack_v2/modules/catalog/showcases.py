"""Storefronts use an opaque link, with separate authorization for cart costs."""

import hashlib
import io
import operator
import re
import secrets
import time
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from openpyxl import Workbook
from pydantic import BaseModel, Field
from sqlalchemy import select

from pack_v2.shared.errors import DomainError, Forbidden
from pack_v2.web.views import render

from . import warehouse_queries
from .commerce import group_tree, source_names
from .models import CommerceSettings, Showcase, Supplier
from .supplier_api import access, group_membership, money, stock_totals, supply_groups, supply_query

router = APIRouter()
OPS = {">": operator.gt, "≥": operator.ge, "=": operator.eq, "≤": operator.le, "<": operator.lt}
HASH = PasswordHasher()
HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer"}


def check(user):
    if user.account_ids is not None or user.warehouse_ids is not None:
        raise Forbidden("Для публикации нужен доступ ко всем кабинетам и складам")


def settings(tx, user, key):
    check(user)
    shops = list(tx.scalars(select(Showcase).order_by(Showcase.title)))
    active, stmt = supply_query()
    groups, _ = supply_groups(tx, stmt, active, "")
    return dict(
        shops=shops, shop=next((s for s in shops if str(s.id) == key), None), groups=groups, ops=list(OPS)
    )


@router.post("/replenishment/showcases")
def save(
    request: Request,
    csrf: str = Form(""),
    key: UUID | None = Form(None),
    title: str = Form("", max_length=100),
    mode: Literal["single", "union", "switch"] = Form("single"),
    children: list[UUID] = Form([]),
    supplier: str = Form(""),
    source: int = Form(0, ge=0, le=2147483647),
    group: str = Form(""),
    stock: str = Form(""),
    price: str = Form(""),
    stock_op: str = Form(">"),
    price_op: str = Form(">"),
    pin: str = Form(""),
    remove: bool = Form(False),
):
    saved = access(request, csrf)
    check(saved.user)
    url = "/replenishment?tab=showcases"
    with request.app.state.db.transaction(saved.user) as tx:
        shops = {s.id: s for s in tx.scalars(select(Showcase).order_by(Showcase.id).with_for_update())}
        if key and key not in shops:
            raise DomainError("Витрина не найдена")
        if (
            key
            and (remove or mode != "single")
            and any(str(key) in s.config["children"] for s in shops.values())
        ):
            raise DomainError("Сначала исключите витрину из объединения")
        if remove and key:
            tx.delete(shops[key])
            return RedirectResponse(url, 303)
        if not title.strip() or (not key or pin) and not re.fullmatch("[0-9]{4}", pin):
            raise DomainError("Укажите название и код из четырёх цифр")
        if mode == "single":
            children = []
        elif not children or any(
            k == key or k not in shops or shops[k].config["mode"] != "single" for k in children
        ):
            raise DomainError("Выберите витрины с фильтрами")
        if source and source not in source_names(tx):
            raise DomainError("Выберите базу 1С")
        if supplier and supplier not in {str(i) for i in tx.scalars(select(Supplier.id))}:
            raise DomainError("Выберите поставщика")
        if (
            stock_op not in OPS
            or price_op not in OPS
            or any(v and not re.fullmatch(r"-?[0-9]{1,14}([.,][0-9]{1,6})?", v) for v in (stock, price))
        ):
            raise DomainError("Проверьте условия по остатку и цене")
        shop = shops[key] if key else Showcase(id=uuid4())
        shop.title = title.strip()
        if pin:
            shop.pin_hash = HASH.hash(pin)
            shop.failures = shop.retry_at = 0
        shop.config = dict(
            mode=mode,
            children=list(dict.fromkeys(map(str, children))),
            supplier=supplier,
            source=source,
            group=group,
            stock=stock.replace(",", "."),
            stock_op=stock_op,
            price=price.replace(",", "."),
            price_op=price_op,
        )
        tx.add(shop)
        return RedirectResponse(url + "&edit=" + str(shop.id), 303)


def amount(raw):
    text = money(raw)
    if text.endswith("₽") and re.fullmatch(r"[+-]?\d+(,\d+)?₽", text):
        return Decimal(text[:-1].replace(",", "."))
    return None


def matches(cfg, supplier, groups, stock, price):
    if cfg["supplier"] and cfg["supplier"] != supplier or cfg["group"] and cfg["group"] not in groups:
        return False
    for name, value in (("stock", stock), ("price", price)):
        if cfg[name] and (value is None or not OPS[cfg[name + "_op"]](value, Decimal(cfg[name]))):
            return False
    return True


def catalog(tx, shop):
    tree = group_tree(tx)
    names = source_names(tx)
    groups = defaultdict(dict)
    for target, gid, base in tx.execute(select(group_membership())):
        chain = groups[target, base]
        while gid and gid not in chain and len(chain) < 128:
            chain[gid], gid = tree.get(gid, (gid, ""))
    sources = {str(k): v for k, v in tx.execute(select(Supplier.id, Supplier.title))}
    children = [tx.get(Showcase, UUID(k)) for k in shop.config["children"]]
    active, stmt = supply_query()
    stocks = defaultdict(dict)
    warehouses = dict(tx.execute(select(CommerceSettings.id, CommerceSettings.config["warehouses"])).all())
    parts = defaultdict(lambda: defaultdict(Decimal))
    for target, base, wid, qty in tx.execute(select(stock_totals(by_source=True))):
        stocks[target].setdefault(base, None)
        if qty is not None:
            label = (warehouses.get(base) or {}).get(wid, wid or "Без разбивки")
            parts[target, base][label] += qty
            stocks[target][base] = (stocks[target][base] or Decimal(0)) + qty

    def summary(target, bases):
        values = [stocks[target][k] for k in bases if stocks[target][k] is not None]
        labels = {gid: name for k in bases for gid, name in groups[target, k].items()}
        return sum(values) if values else None, labels

    selected = []
    entries = []
    costs = {}
    for row in tx.execute(stmt):
        line = row.SupplierLine
        data = line.data if line else {}
        sid = str(line.supplier) if line else ""
        price = amount(data.get("price"))
        allowed = set(stocks[row.id])
        source = shop.config.get("source")
        if source:
            if source not in allowed:
                continue
            allowed = {source}
        tabs = []
        scopes = {}
        for i, child in enumerate(children):
            if not child:
                continue
            base = child.config.get("source")
            if base and base not in allowed:
                continue
            scope = {base} if base else allowed
            qty, labels = summary(row.id, scope)
            if matches(child.config, sid, labels, qty, price):
                tabs.append(i)
                scopes[i] = scope
        if shop.config["mode"] != "single":
            if not tabs:
                continue
            allowed = set().union(*scopes.values())
        qty, labels = summary(row.id, allowed)
        if not matches(shop.config, sid, labels, qty, price):
            continue
        bases = [
            dict(
                name=names.get(k, "1С") if len(names) > 1 else "Мой",
                warehouses=[[name, float(value)] for name, value in sorted(parts[row.id, k].items())],
                qty=float(stocks[row.id][k]) if stocks[row.id][k] is not None else None,
                groups=list(groups[row.id, k].values()),
                tabs=[i for i, scope in scopes.items() if k in scope],
            )
            for k in sorted(allowed)
        ]
        key = hashlib.sha256(f"{shop.id}:{row.id}:{sid}:{line.key if line else ''}".encode()).hexdigest()
        costs[key] = amount(data.get("cost"))
        selected.append(row)
        entries.append(
            dict(
                key=key,
                tabs=tabs,
                supplier=sources.get(sid, ""),
                sku=data.get("article") or "",
                stock=data.get("stock") or "—",
                bases=bases,
                qty=float(qty) if qty is not None else None,
                price=float(price) if price is not None else None,
                label=money(data.get("price")),
                groups=list(labels.values()),
            )
        )
    for entry, item in zip(entries, warehouse_queries.page_items(tx, selected), strict=True):
        entry.update(
            name=item["name"] or "—", article=item["article"] or "", image=item.get("image_url") or ""
        )
    return dict(
        title=shop.title,
        tabs=[s.title for s in children if s] if shop.config["mode"] == "switch" else [],
        products=entries,
    ), costs


class Order(BaseModel):
    token: UUID
    action: Literal["list", "cost", "excel"] = "list"
    cart: dict[str, int] = Field(default_factory=dict, max_length=5000)
    pin: str = Field("", max_length=4)
    base: str = Field("", max_length=80)
    tab: int | None = Field(None, ge=0)


@router.get("/showcase")
def page(request: Request):
    # Deliver the whole public shell in one response. Only package assets are trusted.
    assets = Path(__file__).resolve().parents[2] / "web" / "static"
    nonce = secrets.token_urlsafe(24)
    response = render(
        request,
        "showcase.html",
        nonce=nonce,
        script=(assets / "showcase.js").read_text(encoding="utf-8"),
        styles=(assets / "showcase.css").read_text(encoding="utf-8"),
    )
    response.headers["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "img-src 'self' https:; connect-src 'self'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'none'"
    )
    response.headers.update(HEADERS)
    return response


def error(message, status):
    return JSONResponse({"error": message}, status_code=status, headers=HEADERS)


@router.post("/showcase")
def public(request: Request, order: Order):
    with request.app.state.db.transaction() as tx:
        shop = tx.get(Showcase, order.token, with_for_update=bool(order.pin))
        if not shop:
            return error("Витрина недоступна", 404)
        if order.action != "list":
            if not order.cart or any(not 1 <= n <= 9999 for n in order.cart.values()):
                return error("Проверьте количество", 400)
            if order.action == "cost" and not order.pin:
                return error("Введите код", 403)
            if order.pin:
                now = int(time.time())
                if shop.retry_at > now:
                    return error("Слишком много попыток. Повторите позже", 429)
                try:
                    HASH.verify(shop.pin_hash, order.pin)
                except VerificationError:
                    shop.failures += 1
                    if shop.failures >= 5:
                        shop.retry_at = now + 900
                        shop.failures = 0
                    return error("Неверный код", 403)
                shop.failures = shop.retry_at = 0
        data, costs = catalog(tx, shop)
        if order.action == "list":
            return JSONResponse(data, headers=HEADERS)
        if not order.cart.keys() <= costs.keys():
            return error("Состав витрины изменился. Обновите страницу", 409)
        if order.action == "cost":
            return JSONResponse(
                {k: float(costs[k]) if costs[k] is not None else None for k in order.cart}, headers=HEADERS
            )
        return spreadsheet(
            data["products"],
            order.cart,
            costs if order.pin else None,
            base=order.base,
            tab=order.tab if data["tabs"] else None,
        )


def spreadsheet(products, cart, costs, *, base="", tab=None):
    book = Workbook()
    sheet = book.active
    sheet.title = "Корзина"
    sheet.append(
        [
            "Товар",
            "Артикул",
            "Поставщик",
            "Артикул поставщика",
            "Количество",
            "Цена",
            "Сумма",
            "Остаток 1С, шт.",
        ]
        + (["Себестоимость за шт.", "Себестоимость"] if costs else [])
    )
    total = cost = 0
    missing_price = missing_cost = False
    for p in products:
        k = p["key"]
        if k not in cart:
            continue
        n = cart[k]
        value = Decimal(str(p["price"])) * n if p["price"] is not None else None
        missing_price |= value is None
        total += value or 0
        quantities = [
            Decimal(str(b["qty"]))
            for b in p["bases"]
            if b["qty"] is not None and (not base or b["name"] == base) and (tab is None or tab in b["tabs"])
        ]
        stock = sum(quantities) if quantities else None
        row = [p["name"], p["article"], p["supplier"], p["sku"], n, p["price"], value, stock]
        if costs:
            subtotal = costs[k] * n if costs[k] is not None else None
            missing_cost |= subtotal is None
            cost += subtotal or 0
            row.extend([costs[k], subtotal])
        sheet.append(row)
        for cell in sheet[sheet.max_row][:4]:
            cell.data_type = "s"
    sheet.append(
        ["Итого", None, None, None, sum(cart.values()), None, None if missing_price else total, None]
        + ([None, None if missing_cost else cost] if costs else [])
    )
    for col in "ABCDEFGHIJ":
        sheet.column_dimensions[col].width = 55 if col == "A" else 23
    stream = io.BytesIO()
    book.save(stream)
    return Response(
        stream.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={**HEADERS, "Content-Disposition": "attachment; filename=cart.xlsx"},
    )
