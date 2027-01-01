import json
from io import BytesIO

import httpx
from conftest import PASSWORD, login
from openpyxl import load_workbook
from test_catalog import setup_catalog as setup_catalog


def test_price_report(client, db, owner, setup_catalog, monkeypatch):
    _, connections, account, remote = setup_catalog
    monkeypatch.setattr(client.app.state, "connections", connections)
    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    page = "/reports/prices"
    assert "Цены и комиссии" in client.get(page).text
    assert client.post(page + "/load", data={"account_id": str(account)}).status_code == 403
    calls = []

    def handle(request):
        if request.url.path == "/v3/product/info/list":
            assert json.loads(request.content)["product_id"] == ["1", "2"]
            return httpx.Response(200, json=dict(items=[dict(id=2, sku=902), dict(id=1, sku=901)]))
        if request.url.path == "/v1/product/prices/details":
            assert sorted(json.loads(request.content)["skus"]) == ["901", "902"]
            return httpx.Response(
                200,
                json=dict(
                    prices=[
                        dict(sku=901, offer_id="ABC-1", price=dict(amount="1250")),
                        dict(sku=902, offer_id="ABC-2", customer_price=dict(amount="889.99", currency="RUB")),
                    ]
                ),
            )
        assert request.url.path == "/v5/product/info/prices"
        data = json.loads(request.content)
        assert data["filter"] == {"visibility": "ALL"}
        calls.append(data["cursor"])
        second = bool(data["cursor"])
        item = dict(
            product_id=2 if second else 1,
            offer_id="ABC-2" if second else "ABC-1",
            price=dict(currency_code="RUB", price=1250, marketing_seller_price="995.5"),
            acquiring=1.5,
            commissions=dict(
                sales_percent_fbs=0,
                sales_percent_fbo=12.5,
                fbo_return_flow_amount=50,
                fbo_deliv_to_customer_amount=14.75,
            ),
        )
        return httpx.Response(200, json=dict(total_items=2, items=[item], cursor="" if second else "next"))

    monkeypatch.setattr(remote, "handle", handle)
    body = dict(csrf=csrf, account_id=str(account))
    r = client.post(page + "/load", data=body)
    assert r.status_code == 303 and calls == ["", "next"]
    html = client.get(page + "?q=ABC-2").text
    assert "ABC-2" in html and "ABC-1" not in html
    assert "12,5 %" in html and "0 %" in html and "172,5 ₽ *" in html and "995,5 ₽" not in html
    assert "Возврат и отмена (вне итога) · 50 ₽" in html
    assert "Скачать Excel" in html and "Цена покупателя" in html and "889,99 ₽" in html
    url = f"{page}/excel?account_id={account}"
    response = client.get(url + "&q=ABC-2")
    assert response.status_code == 200 and "ozon-prices.xlsx" in response.headers["content-disposition"]
    sheet = load_workbook(BytesIO(response.content)).active
    assert sheet.max_row == 2
    assert sheet["B2"].value == "ABC-2"
    assert sheet["C2"].value == "2"
    assert sheet["E2"].value == 1250
    assert sheet["F2"].value == 889.99 and "RUB" in sheet["F2"].number_format
    assert sheet["I2"].value == 172.5
    assert sheet["K2"].value is None
    assert sheet["L2"].value == "FBS, FBO"
    assert load_workbook(BytesIO(client.get(url).content)).active.max_row == 3
    from uuid import uuid4

    from pack_v2.modules.catalog.models import Product, Supplier, SupplierLine

    assert "По сумме начисления" in html
    assert "1 035,12 ₽ *" in client.get(page + "?net=1&q=ABC-2").text
    with db.transaction(owner) as tx:
        pid, sid = uuid4(), uuid4()
        tx.add(Product(id=pid, name="Test", article="ABC-2"))
        tx.add(Supplier(id=sid, title="Supplier", config={}, revision=uuid4()))
        tx.flush()
        tx.add(
            SupplierLine(supplier=sid, key="abc", target=pid, manual=False, data={"cost": "1 000,50 руб."})
        )
    from pack_v2.modules.catalog.models import CommerceItem, CommerceSettings

    with db.transaction(owner) as tx:
        tx.merge(CommerceSettings(id=1, config={"price": "retail"}))
        tx.add(
            CommerceItem(
                source_id=1,
                external_id="abc",
                product_id=pid,
                payload={"prices": {"retail": ["1050", "RUR"], "other": ["900", "RUB"]}},
            )
        )
    net = client.get(page + "?net=1&q=ABC-2").text
    assert "price-average" not in html
    assert "<th>Себестоимость</th>" not in net
    assert "Себестоимость" in net.split('class="fee-card"', 1)[1].split("</td>", 1)[0]
    assert "price-average low" in net and "2,77 %" in net
    assert "price-average good" in net
    assert "34,62 ₽ *" in net and "1 000,5 ₽" in net and "Себестоимость" in net
    sheet = load_workbook(BytesIO(client.get(url + "&net=1").content)).active
    assert sheet["M2"].value == "—" and sheet["I2"].value == 1077.5
    assert sheet["F2"].value == "—" and sheet["F3"].value == 889.99
    assert sheet["M3"].value == 1000.5 and sheet["I3"].value == 34.62
    assert sheet["O2"].value == "—" and sheet["O3"].value == 42.38
    assert "НДС (5%)" in net and "42,38 ₽" in net and "НДС (5%)" not in html
    monkeypatch.setattr(
        remote,
        "handle",
        lambda req: httpx.Response(403, json={}) if req.url.path.endswith("/details") else handle(req),
    )
    failed = client.post(page + "/load", data=body).text
    assert "1 050 ₽" in failed and 'class="muted small">1С' in failed
    sheet = load_workbook(BytesIO(client.get(url + "&net=1").content)).active
    assert sheet["F3"].value == 1050 and sheet["O3"].value == 50
    with db.transaction(owner) as tx:
        tx.merge(CommerceSettings(id=2, config={"types": {"sale": "Продажа"}}))
        tx.add(
            CommerceItem(
                source_id=2, external_id="abc", product_id=pid, payload={"prices": {"sale": ["1200", "RUB"]}}
            )
        )
    assert load_workbook(BytesIO(client.get(url).content)).active["F3"].value == "—"
    with db.transaction(owner) as tx:
        tx.get(CommerceItem, (2, "abc")).present = False
        tx.get(CommerceItem, (1, "abc")).present = False
    assert load_workbook(BytesIO(client.get(url).content)).active["F3"].value == "—"
    assert "Не удалось загрузить все цены покупателей" in failed and "172,5 ₽" in failed
    monkeypatch.setattr(remote, "handle", lambda req: httpx.Response(403, json={}))
    html = client.post(page + "/load", data=body).text
    assert "403" in html and "ABC-1" in html


def test_purchase_price_export_is_independent_of_profit(
    client, db, owner, identity, setup_catalog, monkeypatch
):
    from datetime import UTC, datetime
    from decimal import Decimal

    from pack_v2.modules.reports.models import OzonPrice

    _, connections, account, _ = setup_catalog
    monkeypatch.setattr(client.app.state, "connections", connections)
    with db.transaction(owner) as tx:
        tx.add(
            OzonPrice(
                account_id=account,
                product_id="1",
                article="TEST",
                name="Test",
                loaded_at=datetime.now(UTC),
                values_json={"currency": "RUB", "price": "150", "customer_price": "149"},
            )
        )
    calls = []

    def lookup(tx, aid):
        calls.append(aid)
        return lambda *_: (Decimal("93.75"), "")

    monkeypatch.setattr(client.app.state.catalog, "purchase_lookup", lookup)
    page = "/reports/prices"
    url = f"{page}/excel?account_id={account}"
    for who, extra in (("normal", set()), ("buyer", {"purchase_cost"}), ("analyst", {"economics"})):
        identity.create_user(owner, who, PASSWORD, "packer", frozenset({"reports", "export"} | extra))
        client.cookies.clear()
        login(client, who)
        calls.clear()
        html = client.get(page).text
        response = client.get(url)
        assert response.status_code == 200
        sheet = load_workbook(BytesIO(response.content)).active
        assert ("93,75 ₽" in html) == (who == "buyer")
        assert ("Себестоимость" in [cell.value for cell in sheet[1]]) == (who == "buyer")
        assert (sheet["M2"].value == 93.75) == (who == "buyer")
        assert bool(calls) == (who == "buyer")
        assert client.get(url + "&net=1").status_code == 403
        assert client.get(page + "?net=1").status_code == 403


def test_fee_ranges():
    from pack_v2.modules.reports.prices import fee_details

    values = dict(
        currency="RUB",
        price="2999.99",
        fbs="12",
        fbo="15",
        acquiring="1.5",
        fbs_first_mile_min_amount="0",
        fbs_first_mile_max_amount="10",
        fbs_direct_flow_trans_min_amount="100",
        fbs_direct_flow_trans_max_amount="200",
        fbs_deliv_to_customer_amount="60",
        fbs_return_flow_amount="40",
        fbo_direct_flow_trans_min_amount="50",
        fbo_direct_flow_trans_max_amount="80",
        fbo_deliv_to_customer_amount="14.75",
    )
    assert fee_details(values, "fbs")["label"] == "521,5 – 631,5 ₽"
    assert fee_details(values, "fbo")["label"] == "516,25 – 546,25 ₽"
    assert fee_details(values, "rfbs") is None
    values["rfbs"] = "10"
    assert fee_details(values, "rfbs")["label"] == "301,5 ₽"
    assert fee_details(values, "fbs", 2400, net=True)["label"] == "-31,51 – 78,49 ₽"
    assert fee_details(values, "rfbs", 0, net=True)["label"] == "2 698,49 ₽"
    del values["acquiring"]
    assert fee_details(values, "rfbs")["partial"]


def test_price_excel_preserves_catalog_text():
    from types import SimpleNamespace

    from pack_v2.modules.reports.price_export import workbook

    row = SimpleNamespace(name="=1+1", article="00123", product_id="123456789012345678", values_json={})
    sheet = load_workbook(
        BytesIO(workbook([(row, dict.fromkeys(("FBS", "FBO", "realFBS")), None, "", None)]))
    ).active
    assert sheet["A2"].data_type == "s" and sheet["A2"].value == "=1+1"
    assert sheet["B2"].value == "00123"
    assert sheet["C2"].value == row.product_id


def test_price_cost_by_barcode(db, owner, setup_catalog):
    from uuid import uuid4

    from pack_v2.modules.catalog.models import (
        Offer,
        OfferCode,
        OfferRef,
        Product,
        ProductCode,
        Supplier,
        SupplierLine,
    )

    catalog, _, account, _ = setup_catalog
    pid, oid, sid = uuid4(), uuid4(), uuid4()
    with db.transaction(owner) as tx:
        tx.add(Product(id=pid, name="Warehouse", article="STORE-01"))
        tx.add(Offer(id=oid, account_id=account, name="Ozon", article="OZ-01"))
        tx.add(Supplier(id=sid, title="Supplier", config={}, revision=uuid4()))
        tx.flush()
        code = dict(kind="barcode", value="0012345678905", origin="test")
        tx.add(OfferCode(offer_id=oid, **code))
        tx.add(ProductCode(product_id=pid, **code))
        tx.add(OfferRef(account_id=account, offer_id=oid, kind="product_id", value="123"))
        tx.add(OfferRef(account_id=account, offer_id=oid, kind="sku", value="987"))
        tx.flush()
        assert catalog.product_skus(tx, account) == {"123": "987"}
        tx.add(SupplierLine(supplier=sid, key="abc", target=pid, manual=True, data={"cost": "0"}))
        tx.flush()
        assert catalog.purchase_lookup(tx, account)("123", "OZ-01") == (0, "")
        tx.add(SupplierLine(supplier=sid, key="def", target=pid, manual=True, data={"cost": "200"}))
        tx.flush()
        assert catalog.purchase_lookup(tx, account)("123", "OZ-01") == (None, "Разные закупочные цены")


def test_average_net_percentage():
    from pack_v2.modules.reports.prices import fee_details

    values = dict(
        price="1000",
        fbo="20",
        rfbs="20",
        fbo_direct_flow_trans_min_amount="50",
        fbo_direct_flow_trans_max_amount="150",
    )
    assert fee_details(values, "fbo", 600, net=True)["average_percent"] == 10
    assert fee_details(values, "fbo", 750, net=True)["average_percent"] == -5
    assert fee_details(values, "rfbs", net=True)["average_percent"] == 80
    assert fee_details(values, "rfbs")["average_percent"] is None
    values["price"] = "0"
    assert fee_details(values, "fbo", net=True)["average_percent"] is None


def test_customer_sku_batches():
    from types import SimpleNamespace

    from pack_v2.integrations.ozon.prices import add_customer_prices

    batches = []

    def read(path, body):
        assert path == "/v1/product/prices/details"
        batches.append(len(body["skus"]))
        return {
            "prices": [
                dict(sku=int(sku), customer_price=dict(amount=sku, currency="RUB"))
                for sku in reversed(body["skus"])
            ]
        }

    reader = SimpleNamespace(info_chunk_size=100, http=SimpleNamespace(read=read))
    prices = {str(i): dict(article=str(i), values_json={}) for i in range(1001)}
    skus = {pid: str(int(pid) + 100) for pid in prices}
    add_customer_prices(reader, prices, skus)
    assert batches == [1000, 1]
    assert all(row["values_json"]["customer_price"] == skus[pid] for pid, row in prices.items())


def test_vat_on_customer_price_only():
    from pack_v2.modules.reports.prices import fee_details

    values = dict(
        currency="RUB",
        price="2000",
        customer_price="1050",
        fbs="10",
        rfbs="10",
        acquiring="0",
        fbs_first_mile_min_amount="0",
        fbs_first_mile_max_amount="10",
        fbs_direct_flow_trans_min_amount="100",
        fbs_direct_flow_trans_max_amount="200",
        fbs_deliv_to_customer_amount="0",
    )
    assert fee_details(values, "fbs")["totals"] == [300, 410]
    assert fee_details(values, "fbs", 600, net=True)["totals"] == [940, 1050]
    assert fee_details(values, "rfbs", net=True)["totals"] == [1750, 1750]
    values["customer_currency"] = "USD"
    assert fee_details(values, "rfbs", net=True)["partial"]
    del values["customer_price"]
    missing = fee_details(values, "rfbs", net=True)
    assert missing["totals"] == [1800, 1800] and missing["partial"]


def test_select_excel(client, owner, setup_catalog, monkeypatch):
    from openpyxl import Workbook

    from pack_v2.modules.reports.select_rates import HEADERS

    _, connections, account, remote = setup_catalog
    monkeypatch.setattr(client.app.state, "connections", connections)
    login(client)
    url = "/reports/prices"
    body = dict(csrf=client.get("/api/v2/me").json()["csrf"], account_id=str(account))
    assert "Загрузить комиссии" in client.get(url).text
    book = Workbook()
    book.active.append(HEADERS)
    book.active.append(["Детские товары", "Коляски", "Прогулочная", 0.06, 0.08, "8%", "9,5%"])
    book.active.append(["Детские товары", "Другие", "Прогулочная", 0.1, 0.12, 0.12, 0.12])
    data = BytesIO()
    book.save(data)
    placement = ["SELECT", "OZON_SELECT", "OZON"]

    def handle(request):
        path = request.url.path
        if path == "/v5/product/info/prices":
            return httpx.Response(
                200,
                json=dict(
                    total=3,
                    items=[
                        dict(
                            product_id=i,
                            offer_id=f"ABC-{i}",
                            price=dict(currency_code="RUB", price=1000),
                            commissions=dict(
                                sales_percent_fbs=52, sales_percent_fbo=52, sales_percent_rfbs=52
                            ),
                        )
                        for i in range(1, 4)
                    ],
                ),
            )
        if path == "/v3/product/info/list":
            return httpx.Response(
                200,
                json=dict(
                    items=[dict(id=i, sku=i + 100, description_category_id=5, type_id=6) for i in range(1, 4)]
                ),
            )
        if path == "/v1/product/visibility/info":
            assert json.loads(request.content)["skus"] == ["101", "102", "103"]
            return httpx.Response(
                200,
                json=dict(items=[dict(sku=i + 101, showcases_visibility=v) for i, v in enumerate(placement)]),
            )
        if path == "/v1/description-category/tree":
            return httpx.Response(
                200,
                json=dict(
                    result=[
                        dict(
                            category_name="Детские товары",
                            children=[
                                dict(
                                    category_name="Коляски",
                                    description_category_id=5,
                                    children=[dict(type_id=6, type_name="Прогулочная")],
                                )
                            ],
                        )
                    ]
                ),
            )
        assert path == "/v1/product/prices/details"
        return httpx.Response(200, json=dict(prices=[]))

    monkeypatch.setattr(remote, "handle", handle)
    files = {"file": ("fees.xlsx", data.getvalue())}
    assert client.post(url + "/load", data={"account_id": str(account)}, files=files).status_code == 403
    html = client.post(url + "/load", follow_redirects=True, data=body, files=files).text
    assert "Применено в кабинете · 1" in html
    assert "8 %" in html and "6 %" in html and "9,5 %" in html and html.count("52 %") == 6
    sheet = load_workbook(BytesIO(client.get(url + "/excel", params={"account_id": account}).content)).active
    assert sheet["G2"].value == 80 and sheet["G3"].value == 520
    assert (
        "Не удалось прочитать"
        in client.post(
            url + "/load", follow_redirects=True, data=body, files={"file": ("bad.xlsx", b"bad")}
        ).text
    )
    assert "8 %" in client.post(url + "/load", follow_redirects=True, data=body).text
    placement[0] = "OZON_SELECT"
    assert "8 %" not in client.post(url + "/load", follow_redirects=True, data=body).text
