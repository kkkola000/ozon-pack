from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, Form, Query, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import delete, func, insert, or_, select

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.integrations.public import ReadError
from pack_v2.shared.errors import DomainError
from pack_v2.web.deps import check_csrf, current
from pack_v2.web.pagination import page_size
from pack_v2.web.query import AccountFilter, msk
from pack_v2.web.views import render

from . import select_rates
from .models import OzonPrice, SelectRates
from .price_export import workbook

router = APIRouter()
PAGE = "/reports/prices"


def fmt(value, unit):
    if value is None:
        return "—"
    digits = f"{Decimal(value):,f}"
    if "." in digits:
        digits = digits.rstrip("0").rstrip(".")
    return (digits.replace(",", " ").replace(".", ",") + " " + ("₽" if unit == "RUB" else unit)).strip()


def customer_vat(values):
    price = values.get("customer_price")
    currency = values.get("currency")
    if price is None or values.get("customer_currency", currency) != currency:
        return None
    return (Decimal(price) * 5 / 105).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def fee_details(values, scheme, cost=None, net=False):
    rate = values.get("select_rates", values).get(scheme)
    price = values.get("price")
    if rate is None or price is None:
        return None

    def money(value):
        if value is not None:
            return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return None

    def amount(key):
        return money(values.get(f"{scheme}_{key}_amount"))

    sale = money(Decimal(price) * Decimal(rate) / 100)
    acquiring = money(values.get("acquiring"))
    lines = [
        ("За продажу · " + fmt(rate, "%"), sale, sale),
        ("Эквайринг (макс.)", acquiring, acquiring),
    ]
    if scheme == "fbs":
        lines.append(("Обработка отправления", amount("first_mile_min"), amount("first_mile_max")))
    if scheme != "rfbs":
        lines.append(("Магистраль", amount("direct_flow_trans_min"), amount("direct_flow_trans_max")))
        last = amount("deliv_to_customer")
        lines.append(("Последняя миля", last, last))

    # Never invent a missing bound or mix a partial minimum with a complete maximum.
    totals = [
        sum(x for _, x, y in lines if x is not None and y is not None),
        sum(y for _, x, y in lines if x is not None and y is not None),
    ]
    partial = any(x is None or y is None for _, x, y in lines)
    average_percent = None
    if net:
        base = money(price)
        cost = money(cost)
        vat = customer_vat(values)
        partial = partial or vat is None
        lines = [
            ("Цена без акций", base, base),
            ("Минус комиссия", totals[1], totals[0]),
            ("Себестоимость", cost, cost),
            ("НДС (5%)", vat, vat),
        ]
        totals = [base - (cost or 0) - fee - (vat or 0) for fee in reversed(totals)]
        if base > 0:
            average_percent = sum(totals) / 2 * 100 / base
    unit = values.get("currency", "")
    label = fmt(totals[1], unit)
    if totals[0] != totals[1]:
        label = fmt(totals[0], "") + " – " + label
    return dict(
        lines=lines,
        totals=totals,
        label=label,
        average_percent=average_percent,
        partial=partial,
        returns=amount("return_flow"),
    )


def accounts_for(state, user):
    user.require("reports")
    return [
        a
        for a in state.connections.account_labels(user, section="reports")
        if a.marketplace == "ozon" and a.active and (user.account_ids is None or a.id in user.account_ids)
    ]


def filtered_prices(stmt, q):
    if q:
        stmt = stmt.where(
            or_(
                *(
                    col.icontains(q, autoescape=True)
                    for col in (OzonPrice.article, OzonPrice.product_id, OzonPrice.name)
                )
            )
        )
    return stmt.order_by(OzonPrice.name, OzonPrice.article, OzonPrice.product_id)


def purchase(row, lookup):
    if not lookup:
        return None, ""
    if row.values_json.get("currency") != "RUB":
        return None, "Валюта цены не RUB"
    return lookup(row.product_id, row.article)


def customer_rows(rows, catalog, tx, account_id):
    """Resolve missing prices at read time without modifying the Ozon snapshot."""
    lookup = None
    for row in rows:
        values = row.values_json
        if values.get("customer_price") is None:
            if lookup is None:
                lookup = catalog.commerce_price_lookup(tx, account_id)
            price = lookup(row.product_id, row.article)
            if price and price[1] == values.get("currency"):
                row = SimpleNamespace(
                    name=row.name,
                    article=row.article,
                    product_id=row.product_id,
                    values_json=dict(
                        values, customer_price=price[0], customer_currency=price[1], from_1c=True
                    ),
                )
        yield row


def export_rows(rows, lookup, *, net):
    for row in rows:
        cost, reason = purchase(row, lookup)
        fees = {
            title: fee_details(row.values_json, scheme, cost, net=net)
            for title, scheme in (("FBS", "fbs"), ("FBO", "fbo"), ("realFBS", "rfbs"))
        }
        yield row, fees, cost, reason, customer_vat(row.values_json) if lookup else None


def check_cost_access(user):
    user.require("purchase_cost")
    user.require("economics")


@router.get(PAGE + "/excel")
def export_prices(request: Request, account_id: UUID, net: bool = False, q: str = Query("", max_length=160)):
    state = request.app.state
    user = current(request).user
    user.require("export")
    if net:
        check_cost_access(user)
    user.require_account(account_id)
    if not any(a.id == account_id for a in accounts_for(state, user)):
        raise DomainError("Выберите активный кабинет Ozon")
    stmt = filtered_prices(select(OzonPrice).where(OzonPrice.account_id == account_id), q.strip())
    with state.db.transaction(user) as tx:
        include_cost = user.can("purchase_cost")
        lookup = state.catalog.purchase_lookup(tx, account_id) if include_cost else None
        rows = tx.scalars(stmt.execution_options(yield_per=500))
        rows = customer_rows(rows, state.catalog, tx, account_id)
        content = workbook(export_rows(rows, lookup, net=net), net=net, include_cost=include_cost)
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="ozon-prices.xlsx"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get(PAGE)
def report(
    request: Request,
    account_id: AccountFilter = None,
    q: str = Query("", max_length=160),
    net: bool = False,
    page: int = Query(1, ge=1, le=10000),
):
    return display(request, current(request), account_id, q.strip(), page, net=net)


def display(request, saved, account_id, q="", page=1, error=None, net=False):
    if net:
        check_cost_access(saved.user)
    purchases = {}
    state = request.app.state
    accounts = accounts_for(state, saved.user)
    if account_id:
        saved.user.require_account(account_id)
    account = next((a for a in accounts if not account_id or a.id == account_id), None)
    if account_id and not account:
        raise DomainError("Выберите активный кабинет Ozon")
    rows = []
    loaded = None
    rate_count = 0
    matched_count = 0
    total = 0
    pages = 1
    if account:
        with state.db.transaction(saved.user) as tx:
            stmt = select(OzonPrice).where(OzonPrice.account_id == account.id)
            rate_count = (
                tx.scalar(
                    select(func.jsonb_array_length(SelectRates.rows)).where(
                        SelectRates.account_id == account.id
                    )
                )
                or 0
            )
            if rate_count:
                matched_count = tx.scalar(
                    select(func.count())
                    .select_from(OzonPrice)
                    .where(OzonPrice.account_id == account.id, OzonPrice.values_json.has_key("select_rates"))
                )
            loaded = tx.scalar(stmt.with_only_columns(func.max(OzonPrice.loaded_at)))
            stmt = filtered_prices(stmt, q)
            total = tx.scalar(select(func.count()).select_from(stmt.subquery()))
            size = page_size(request)
            pages = max(1, (total + size - 1) // size)
            page = min(page, pages)
            rows = list(tx.scalars(stmt.limit(size).offset((page - 1) * size)))
            rows = list(customer_rows(rows, state.catalog, tx, account.id))
            if saved.user.can("purchase_cost") and rows:
                lookup = state.catalog.purchase_lookup(tx, account.id)
                purchases = {r.product_id: purchase(r, lookup) for r in rows}
    return render(
        request,
        "prices.html",
        saved=saved,
        title="Цены и комиссии",
        active_tab="prices",
        net=net,
        can_net=saved.user.can("purchase_cost") and saved.user.can("economics"),
        purchases=purchases,
        accounts=accounts,
        account=account,
        q=q,
        rows=rows,
        loaded=loaded,
        rate_count=rate_count,
        matched_count=matched_count,
        can_upload=saved.user.can("settings"),
        total=total,
        page=page,
        pages=pages,
        error=error,
        fmt=fmt,
        fee_details=fee_details,
        msk=msk,
    )


@router.post(PAGE + "/load")
def load(
    request: Request,
    account_id: UUID = Form(),
    file: UploadFile | None = None,
    csrf: str = Form(""),
    net: bool = Form(False),
):
    saved = current(request)
    check_csrf(saved, csrf)
    if net:
        check_cost_access(saved.user)
    state = request.app.state
    saved.user.require_account(account_id)
    if not any(a.id == account_id for a in accounts_for(state, saved.user)):
        raise DomainError("Выберите активный кабинет Ozon")
    uploaded = None
    if file is not None:
        saved.user.require("settings")
        try:
            uploaded = select_rates.read(file.file.read(select_rates.LIMIT + 1))
        except DomainError as exc:
            return display(request, saved, account_id, error=str(exc), net=net)
    with state.db.transaction(saved.user) as tx:
        existing = tx.get(SelectRates, account_id)
        rates = uploaded or (existing.rows if existing else None)
        revision = existing.loaded_at if existing else None
        source = state.connections.source_for_sync(tx, account_id)
        skus = state.catalog.product_skus(tx, account_id)
    if source.marketplace != "ozon":
        raise DomainError("Выберите кабинет Ozon")
    started = datetime.now(UTC)
    try:
        with state.connections.reader_for_sync(source) as reader:
            prices = reader.product_prices()
            warning = None
            if rates and prices:
                categories, resolved_skus = reader.select_categories(prices)
                skus.update(resolved_skus)
                matched = select_rates.apply(prices, categories, rates)
                if matched < len(categories):
                    warning = f"Нет точного совпадения с тарифами Селект для {len(categories) - matched} товаров. Для них оставлены ставки Ozon."
            try:
                reader.add_customer_prices(prices, skus)
            except ReadError as exc:
                warning = ((warning or "") + f" Не удалось загрузить все цены покупателей. {exc}").strip()
    except ReadError as exc:
        return display(request, saved, account_id, error=str(exc), net=net)
    with state.db.transaction(saved.user) as tx:
        state.connections.lock_source(tx, source)
        if tx.scalar(
            select(OzonPrice.product_id)
            .where(OzonPrice.account_id == account_id, OzonPrice.loaded_at > started)
            .limit(1)
        ):
            raise DomainError("Данные уже обновлены другим запросом")
        current_rates = tx.get(SelectRates, account_id)
        if (current_rates.loaded_at if current_rates else None) != revision:
            raise DomainError("Комиссии уже изменились. Обновите страницу.")
        if uploaded:
            tx.merge(SelectRates(account_id=account_id, rows=uploaded, loaded_at=started))
            tx.add(
                AuditEvent(
                    actor_id=saved.user.id,
                    kind="ozon_select_uploaded",
                    subject_id=account_id,
                    details={"message": "Загружены комиссии Селект", "count": len(uploaded)},
                )
            )
        names = state.catalog.product_names(tx, account_id)
        tx.execute(delete(OzonPrice).where(OzonPrice.account_id == account_id))
        if prices:
            tx.execute(
                insert(OzonPrice),
                [
                    dict(
                        account_id=account_id,
                        product_id=pid,
                        name=names.get(pid, ""),
                        loaded_at=started,
                        **values,
                    )
                    for pid, values in prices.items()
                ],
            )
        tx.add(
            AuditEvent(
                actor_id=saved.user.id,
                kind="ozon_prices_loaded",
                subject_id=account_id,
                details={"message": "Загружены цены и комиссии Ozon", "count": len(prices)},
            )
        )
    if warning:
        return display(request, saved, account_id, error=warning, net=net)
    return RedirectResponse(PAGE + "?account_id=" + str(account_id) + ("&net=1" if net else ""), 303)
