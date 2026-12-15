"""Compare the union of manually imported postings and per-order realization lines."""

from collections import defaultdict

from sqlalchemy import String, and_, cast, column, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH

from pack_v2.integrations.public import ExternalReference
from pack_v2.shared.errors import DomainError

from .models import ManualStatus, Posting, Statement, StatementLine

TABS = {"all": "Все", "document": "Есть в документе", "missing": "Нет в документе"}
OPERATIONS = {
    "all": "Все отправления",
    "sold": "Только реализация",
    "both": "Обе операции",
    "returned": "Только возврат",
    "missing": "Нет в отчёте",
    "report_only": "Есть в отчёте, но нет в заказах",
}
PAGE_SIZE = 50


def _within(day, since, until):
    conditions = []
    if since:
        conditions.append(day >= since)
    if until:
        conditions.append(day <= until)
    return conditions


def product_exists(account_id, number, sku, *scope):
    """Match a real product from either visible source, including report-only SKUs."""
    ozon = select(1).where(
        Posting.account_id == account_id,
        Posting.number == number,
        Posting.products.contains(func.jsonb_build_array(func.jsonb_build_object("sku", cast(sku, String)))),
    )
    excel = select(1).where(
        StatementLine.account_id == account_id,
        StatementLine.number == number,
        StatementLine.sku == sku,
        *scope,
    )
    return or_(ozon.exists(), excel.exists())


def _manual_statuses(account_id, scope, q):
    marks = select(
        ManualStatus.number,
        func.bool_or(ManualStatus.kind == "sale").label("sold"),
        func.bool_or(ManualStatus.kind == "return").label("returned"),
    )
    if q:
        marks = marks.add_columns(
            func.bool_or(ManualStatus.label.icontains(q, autoescape=True)).label("found")
        )
    return (
        marks.where(
            ManualStatus.account_id == account_id,
            product_exists(account_id, ManualStatus.number, ManualStatus.sku, *scope),
        )
        .group_by(ManualStatus.number)
        .subquery()
    )


def listing(
    tx,
    catalog,
    account_id,
    *,
    tab="all",
    operation="all",
    report="",
    state="",
    basis="shipment",
    since=None,
    until=None,
    q="",
    page=1,
):
    if basis not in ("shipment", "report"):
        raise DomainError("Выберите дату отправления или дату отчёта")
    if (
        (tab not in TABS and tab not in OPERATIONS)
        or operation not in OPERATIONS
        or (since and until and since > until)
        or not 1 <= page <= 10000
        or len(q) > 256
    ):
        raise DomainError("Проверьте фильтры сверки")
    reports = list(
        tx.scalars(
            select(Statement).where(Statement.account_id == account_id).order_by(Statement.since.desc())
        )
    )
    selected = next((s for s in reports if s.number == report), None)
    if report and not selected:
        raise DomainError("Выберите загруженный отчёт этого кабинета")

    scope = [StatementLine.account_id == account_id]
    if selected:
        scope.append(StatementLine.statement == selected.number)
    by_report = basis == "report" and (since is not None or until is not None)
    if by_report:
        # Restrict the evidence before grouping so a later return cannot turn a sale into "both".
        in_period = [
            s.number
            for s in reports
            if (not since or s.issued_on >= since) and (not until or s.issued_on <= until)
        ]
        scope.append(StatementLine.statement.in_(in_period))
    q = q.strip()
    sales = select(
        StatementLine.number,
        func.min(StatementLine.sent_on).label("sent_on"),
        func.bool_or(StatementLine.sold > 0).label("sold"),
        func.bool_or(StatementLine.returned > 0).label("returned"),
    )
    if q:
        sales = sales.add_columns(
            func.bool_or(
                or_(
                    *[
                        column.icontains(q, autoescape=True)
                        for column in (
                            StatementLine.name,
                            StatementLine.sku,
                            StatementLine.article,
                            StatementLine.barcode,
                            StatementLine.sale_label,
                            StatementLine.return_label,
                        )
                    ]
                )
            ).label("found")
        )
    sales = sales.where(*scope).group_by(StatementLine.number).subquery()
    api = select(Posting).where(Posting.account_id == account_id).subquery()
    marks = _manual_statuses(account_id, scope, q)
    number = func.coalesce(api.c.number, sales.c.number)
    day = func.coalesce(sales.c.sent_on, api.c.sent_on)
    joined = select(
        number.label("number"),
        day.label("day"),
        api.c.state,
        api.c.source_status,
        api.c.observed_at,
        api.c.products,
        or_(func.coalesce(sales.c.sold, False), func.coalesce(marks.c.sold, False)).label("sold"),
        or_(func.coalesce(sales.c.returned, False), func.coalesce(marks.c.returned, False)).label("returned"),
    ).select_from(
        api.join(sales, api.c.number == sales.c.number, full=True).outerjoin(marks, marks.c.number == number)
    )
    if selected:
        # A November sale can refer to an October shipment. Keep it in the selected report.
        joined = joined.where(
            or_(sales.c.number.is_not(None), api.c.sent_on.between(selected.since, selected.until))
        )
    if by_report:
        # Always keep shipments from the matched statements. Unmatched orders have only an Ozon date.
        joined = joined.where(or_(sales.c.number.is_not(None), and_(*_within(api.c.sent_on, since, until))))
        if selected and selected.number not in in_period:
            joined = joined.where(False)
    else:
        joined = joined.where(*_within(day, since, until))
    if state == "returned":
        joined = joined.where(api.c.products.path_exists(cast("$[*].ozon_returns[0]", JSONPATH)))
    elif state:
        joined = joined.where(api.c.state.is_(None) if state == "absent" else api.c.state == state)
    if q:
        product = func.jsonb_array_elements(api.c.products).table_valued(column("value", JSONB))
        product_found = (
            select(1)
            .select_from(product)
            .where(
                or_(
                    *(
                        product.c.value[key].astext.icontains(q, autoescape=True)
                        for key in ("name", "article", "sku")
                    )
                )
            )
            .correlate(api)
            .exists()
        )
        search = [
            number.icontains(q, autoescape=True),
            sales.c.found,
            marks.c.found,
            product_found,
        ]
        cards = catalog.cards(tx, account_id, catalog.code_offers(tx, q, account_id))
        for card in cards.values():
            for kind, value in card.references:
                if kind == "sku":
                    search.append(api.c.products.contains([{"sku": value}]))
        joined = joined.where(or_(*search))

    rows = joined.subquery()
    flags = {
        "sold": and_(rows.c.sold, ~rows.c.returned),
        "returned": and_(~rows.c.sold, rows.c.returned),
        "both": and_(rows.c.sold, rows.c.returned),
        "missing": and_(~rows.c.sold, ~rows.c.returned),
        "report_only": rows.c.state.is_(None),
    }
    criteria = [flags[operation]] if operation != "all" else []
    totals = (
        tx.execute(
            select(
                func.count().label("all"),
                *(func.count().filter(flag).label(key) for key, flag in flags.items()),
            )
            .select_from(rows)
            .where(*criteria)
        )
        .mappings()
        .one()
    )
    tab_counts = dict(
        all=totals["all"], document=totals["all"] - totals["missing"], missing=totals["missing"]
    )
    count = tab_counts[tab] if tab in TABS else totals[tab]
    pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    query = select(rows).where(*criteria)
    if tab != "all":
        query = query.where(~flags["missing"] if tab == "document" else flags[tab])
    items = [
        dict(row)
        for row in tx.execute(
            query.order_by(rows.c.day.desc().nullslast(), rows.c.number)
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE)
        ).mappings()
    ]
    if items:
        _details(tx, catalog, account_id, scope, items)
    order_count = tx.scalar(select(func.count()).select_from(Posting).where(Posting.account_id == account_id))
    return dict(
        reports=reports,
        rows=items,
        counts=totals,
        tab_counts=tab_counts,
        page=page,
        pages=pages,
        order_count=order_count,
    )


def _details(tx, catalog, account_id, scope, items):
    numbers = [item["number"] for item in items]
    marks = defaultdict(list)
    for mark in tx.scalars(
        select(ManualStatus).where(ManualStatus.account_id == account_id, ManualStatus.number.in_(numbers))
    ):
        marks[mark.number, mark.sku].append(mark)
    by_posting = defaultdict(list)
    for row, issued_on in tx.execute(
        select(StatementLine, Statement.issued_on)
        .join(Statement)
        .where(*scope, StatementLine.number.in_(numbers))
        .order_by(StatementLine.sku, StatementLine.statement)
    ):
        by_posting[row.number].append((row, issued_on))
    refs = {}
    for item in items:
        products = {p["sku"]: dict(p, sold=0, returned=0, from_api=True) for p in item["products"] or []}
        movements = defaultdict(lambda: {"sales": [], "returns": []})
        for line, issued_on in by_posting[item["number"]]:
            product = products.setdefault(
                line.sku,
                dict(
                    sku=line.sku,
                    article=line.article,
                    name=line.name,
                    quantity=0,
                    sold=0,
                    returned=0,
                    from_api=False,
                ),
            )
            if line.sold:
                movements[line.sku]["sales"].append(
                    dict(
                        day=issued_on,
                        number=line.statement,
                        quantity=line.sold,
                        version=line.version,
                        label=line.sale_label,
                        color=line.sale_color,
                    )
                )
            if line.returned:
                movements[line.sku]["returns"].append(
                    dict(
                        day=issued_on,
                        number=line.statement,
                        quantity=line.returned,
                        version=line.version,
                        label=line.return_label,
                        color=line.return_color,
                    )
                )
            product["sold"] += line.sold
            product["returned"] += line.returned
            product["name"] = product["name"] or line.name
            product["article"] = product["article"] or line.article
        item["products"] = list(products.values())
        for sku in products:
            for key, values in movements[sku].items():
                products[sku][key] = sorted(values, key=lambda item: item["day"], reverse=True)
            for mark in marks[item["number"], sku]:
                key = "sales" if mark.kind == "sale" else "returns"
                products[sku][key].append(
                    dict(manual=True, label=mark.label, color=mark.color, version=mark.version)
                )
            refs[sku] = (ExternalReference("sku", sku, True),)
    matches = catalog.match_offers(tx, account_id, refs)
    cards = catalog.cards(tx, account_id, {match.offer_id for match in matches.values() if match.offer_id})
    for item in items:
        for product in item["products"]:
            card = cards.get(matches[product["sku"]].offer_id)
            product["image_url"] = card.image_url if card else None
            product["name"] = product["name"] or (card.name if card else "SKU " + product["sku"])
            product["article"] = product["article"] or (card.article if card else "")
            if not product["from_api"]:
                product["quantity"] = max(product["sold"], product["returned"])
