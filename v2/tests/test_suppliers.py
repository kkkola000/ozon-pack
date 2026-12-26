import io
import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from conftest import login
from openpyxl import Workbook
from sqlalchemy import select
from test_catalog import setup_catalog as setup_catalog

from pack_v2.infrastructure.jobs import Queue
from pack_v2.modules.catalog import supplier_feed
from pack_v2.modules.catalog.models import Product, ProductCode, Supplier, SupplierLine
from pack_v2.shared.errors import DomainError


def test_formats():
    book = Workbook()
    sheet = book.active
    sheet.append(["code", "qty"])
    sheet.append([12, 0])
    sheet["A2"].number_format = "0000"
    fp = io.BytesIO()
    book.save(fp)
    result = supplier_feed.parse(fp.getvalue(), dict(barcode="code", stock="qty"))
    assert result[0]["barcode"] == "0012" and result[0]["stock"] == "0"
    yml = b'<yml_catalog><shop><offers><offer available="true"><vendorCode>A</vendorCode></offer></offers></shop></yml_catalog>'
    assert supplier_feed.parse(yml, dict(article="vendorCode", stock="@available"))[0]["stock"] == "true"
    with pytest.raises(DomainError):
        supplier_feed.download("http://127.0.0.1/prices")


def test_suppliers(client, owner, db, monkeypatch):
    login(client)
    a, b = uuid4(), uuid4()
    with db.transaction() as tx:
        tx.add_all([Product(id=a, name="Red", article="MY-1"), Product(id=b, name="Blue", article="MY-2")])
        tx.flush()
        tx.add(ProductCode(product_id=a, origin="manual", kind="barcode", value="00123"))
    url = "/replenishment"
    page = client.get(url + "?tab=settings")
    csrf = re.search('name="csrf" value="([^"]+)"', page.text)[1]
    data = dict(
        title="Supplier", article="sku", barcode="bar", stock="availability", price="price", cost="cost"
    )
    raw = "sku;bar;availability;price;cost\nTHEIR-1;00123;В наличии;20;14\nMY-2;00123;>10;40;24".encode()
    assert client.post(url + "/save", data=data, files={"file": ("test.csv", raw)}).status_code == 403
    data["csrf"] = csrf
    response = client.post(url + "/save", data=data, files={"file": ("test.csv", raw)})
    assert response.status_code == 303, response.text
    assert "Загружено 2" in client.get(response.headers["location"]).text
    page = client.get(url).text
    assert all(
        s in page
        for s in [
            "В наличии",
            "Мой артикул · MY-1",
            "Артикул поставщика · THEIR-1",
            "Цена: 20₽",
            "Себестоимость: 14₽",
        ]
    )
    assert "&gt;10" not in page
    assert "Выберите товар" in client.get(url + "?tab=match").text
    with db.transaction() as tx:
        src = tx.scalar(select(Supplier))
        key = tx.scalar(select(SupplierLine.key).where(SupplierLine.target.is_(None)))
    data.update(sid=str(src.id), revision=str(src.revision))
    assert client.post(url + "/match", data=dict(data, key=key, target=str(b))).status_code == 303
    assert "&gt;10" in client.get(url).text
    monkeypatch.setattr(supplier_feed, "download", lambda url: raw)
    data.update(
        link="https://example.org/prices",
        minutes=60,
        positional="true",
        article="A",
        barcode="2",
        stock="c",
        price="4",
        cost="E",
    )
    response = client.post(url + "/save", data=data, files={"file": ("", b"", "application/octet-stream")})
    assert response.status_code == 303, response.text
    with db.transaction() as tx:
        src = tx.get(Supplier, src.id)
        src.due = datetime.now(UTC)
        assert tx.get(SupplierLine, (src.id, key)).manual
    service = client.app.state.catalog.suppliers
    service.schedule()
    job = Queue(db).claim()
    assert job.kind == "supplier.sync"
    monkeypatch.setattr(supplier_feed, "download", lambda url: b"invalid")
    service.perform(job)
    assert "&gt;10" in client.get(url).text
    with db.transaction() as tx:
        assert tx.get(Supplier, src.id).config["error"]
    with db.transaction() as tx:
        tx.get(Supplier, src.id).due = datetime.now(UTC)
    service.schedule()
    monkeypatch.setattr(supplier_feed, "download", lambda url: raw.replace(b">10", b"0"))
    service.perform(Queue(db).claim())
    with db.transaction() as tx:
        assert not tx.get(Supplier, src.id).config["error"]
        updated = tx.get(SupplierLine, (src.id, key))
        assert updated.manual and updated.target == b and updated.data["stock"] == "0"


def test_column_positions():
    csv = "intro\nsku;sku;qty\nA;001;В наличии".encode()
    fields = dict(article="a", barcode="2", stock="C")
    result = supplier_feed.parse(csv, fields, 2, positional=True)
    assert result[0]["barcode"] == "001" and result[0]["stock"] == "В наличии"
    book = Workbook()
    book.active.append(["X"] + [None] * 25 + [0])
    fp = io.BytesIO()
    book.save(fp)
    assert (
        supplier_feed.parse(fp.getvalue(), dict(article="1", stock="AA"), 0, positional=True)[0]["stock"]
        == "0"
    )
    for invalid in ("0", "-1", "A3", "А", "100"):
        with pytest.raises(DomainError):
            supplier_feed.parse(csv, dict(article="A", stock=invalid), 2, positional=True)


def test_cloud_links(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        if url.startswith("https://cloud-api.yandex.net/"):
            return b'{"href":"https://downloader.disk.yandex.ru/file/temporary"}'
        return b"sku,stock\n001,15"

    monkeypatch.setattr(supplier_feed, "fetch", fetch)
    for link in (
        "https://docs.google.com/spreadsheets/d/id-1/edit?usp=sharing#gid=45",
        "https://docs.google.com/spreadsheets/d/e/abc/pubhtml?gid=45",
        "https://disk.yandex.ru/d/test",
        "https://docs.yandex.ru/docs/view?url=ya-disk-public%3A%2F%2Fkey%3D%3D%3A%2Ffile.xlsx",
    ):
        result = supplier_feed.parse(supplier_feed.download(link), dict(article="sku", stock="stock"))
        assert result[0]["article"] == "001"
    assert calls[0].endswith("/id-1/export?format=csv&gid=45")
    assert calls[1].endswith("/e/abc/pub?output=csv&gid=45")
    assert calls[2].endswith("public_key=https%3A%2F%2Fdisk.yandex.ru%2Fd%2Ftest")
    assert calls[4].endswith("public_key=key%3D%3D&path=%2Ffile.xlsx")
    assert calls[3] == calls[5] == "https://downloader.disk.yandex.ru/file/temporary"
    monkeypatch.setattr(supplier_feed, "fetch", lambda _: b"<!DOCTYPE html><html>Login")
    with pytest.raises(DomainError):
        supplier_feed.download("https://docs.google.com/spreadsheets/d/abc/edit")


def test_preview(client, owner, db):
    login(client)
    url = "/replenishment/preview"
    csrf = re.search('name="csrf" value="([^"]+)"', client.get("/replenishment?tab=settings").text)[1]
    book = Workbook()
    book.active.append(["banner"])
    book.active.append(["sku"] + [None] * 25 + ["stock"])
    book.active.append(["001"] + [None] * 25 + ["В наличии"])
    data = io.BytesIO()
    book.save(data)
    files = {"file": ("price.xlsx", data.getvalue())}
    assert client.post(url, files=files).status_code == 403
    r = client.post(url, data=dict(csrf=csrf, header=2), files=files)
    assert r.json()["columns"][26] == dict(letter="AA", number=27, name="stock", samples=["В наличии"])
    assert client.post(url, data=dict(csrf=csrf, header=0), files={"file": ("f.csv", b"001;0")}).json()[
        "columns"
    ][0]["samples"] == ["001"]
    with db.transaction() as tx:
        assert not tx.scalar(select(Supplier))


def test_unmatched_supplier_manual_link(client, owner, db):
    login(client)
    url = "/replenishment"
    with db.transaction() as tx:
        product = Product(name="Other", article="LOCAL-55")
        tx.add(product)
        tx.add_all([Product(name=f"Hidden {i}") for i in range(30)])
    csrf = client.get("/api/v2/me").json()["csrf"]
    config = dict(csrf=csrf, title="Vendor", article="sku", stock="qty")

    def upload(qty):
        return client.post(
            url + "/save", data=config, files={"file": ("stock.csv", f"sku;qty\nDIFFERENT;{qty}".encode())}
        )

    assert upload(7).status_code == 303
    assert "LOCAL-55" not in client.get(url).text
    assert "DIFFERENT" in client.get(url + "?tab=match").text
    with db.transaction() as tx:
        supplier = tx.scalar(select(Supplier))
        line = tx.scalar(select(SupplierLine))
    config.update(sid=str(supplier.id), revision=str(supplier.revision))
    assert (
        client.post(url + "/match", data=dict(config, key=line.key, target=str(uuid4()))).status_code == 409
    )
    assert (
        client.post(url + "/match", data=dict(config, key=line.key, target=str(product.id))).status_code
        == 303
    )
    assert upload(12).status_code == 303
    page = client.get(url + "?page_size=10").text
    assert "LOCAL-55" in page and "DIFFERENT" in page and "Hidden " not in page
    with db.transaction() as tx:
        updated = tx.get(SupplierLine, (supplier.id, line.key))
        assert updated.manual and updated.target == product.id and updated.data["stock"] == "12"


def test_stock_and_price_filters(client, owner, db):
    from pack_v2.modules.catalog.models import CommerceItem

    login(client)
    sid = uuid4()
    with db.transaction() as tx:
        tx.add(Supplier(id=sid, title="Supply", config={}, revision=uuid4()))
        for name, qty, price in [("Alpha", "0", "1 200,50 ₽"), ("Beta", "2", "90"), ("Gamma", None, "—")]:
            pid = uuid4()
            tx.add(Product(id=pid, name=name))
            tx.flush()
            tx.add(SupplierLine(supplier=sid, target=pid, key=name, manual=False, data={"price": price}))
            if qty:
                tx.add(
                    CommerceItem(external_id=name, product_id=pid, payload={"balances": {"A": qty, "B": qty}})
                )

    def names(params):
        r = client.get("/replenishment?" + params)
        assert r.status_code == 200
        return re.findall(r"<strong>(Alpha|Beta|Gamma)</strong>", r.text)

    assert names("") == ["Alpha", "Beta", "Gamma"]
    assert names("sort=default") == ["Alpha", "Beta", "Gamma"]
    assert names("stock=zero&qty=0&sort=name") == ["Alpha", "Beta", "Gamma"]
    assert names("sort=stock&direction=desc") == ["Beta", "Alpha", "Gamma"]
    assert names("sort=price") == ["Beta", "Alpha", "Gamma"]
    assert names("sort=price&direction=desc") == ["Alpha", "Beta", "Gamma"]
    assert names("sort=name&direction=desc&sid=" + str(sid)) == ["Gamma", "Beta", "Alpha"]

    other = uuid4()
    with db.transaction() as tx:
        tx.add(Supplier(id=other, title="Second", config={}, revision=uuid4()))
        tx.flush()
        tx.add(SupplierLine(supplier=other, target=pid, key="Gamma", manual=False, data={"price": "100"}))
    assert names("sort=price") == ["Beta", "Gamma", "Alpha", "Gamma"]
    assert names("sort=price&sid=" + str(sid)) == ["Beta", "Alpha", "Gamma"]


def test_stock_norm_roundtrip(client, owner, db):
    from openpyxl import load_workbook

    from pack_v2.modules.catalog.models import CommerceItem

    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    url = "/replenishment"
    with db.transaction() as tx:
        pid = uuid4()
        tx.add(Product(id=pid, name="Test1", article="ABC"))
        tx.add(Product(name="Test2", article="XYZ"))
        tx.flush()
        tx.add(CommerceItem(external_id="sku", product_id=pid, payload={"balances": {"a": "2", "b": "4"}}))
    assert (
        client.post(
            url + "/save",
            data=dict(csrf=csrf, title="Anex", article="sku", stock="qty"),
            files={"file": ("s.csv", b"sku;qty\nABC;0\nXYZ;7")},
        ).status_code
        == 303
    )
    assert "Нормативы запасов" in client.get(url + "?tab=settings").text
    assert "Скачать Excel" in client.get(url + "?tab=norms").text

    def download():
        return load_workbook(io.BytesIO(client.get(url + "/norms.xlsx").content))

    book = download()
    assert book.active.max_row == 3
    a, b = sorted(list(book.active.rows)[1:], key=lambda row: row[0].value)
    assert a[0].value == "ABC"

    def upload():
        buf = io.BytesIO()
        book.save(buf)
        return client.post(url + "/norms", data={"csrf": csrf}, files={"file": ("n.xlsx", buf.getvalue())})

    a[3].value = 10
    b[3].value = -1
    assert upload().status_code >= 400
    assert "Можно заказать:" not in client.get(url).text
    b[3].value = None
    assert upload().status_code == 303
    assert download().active[a[3].coordinate].value == 10
    text = client.get(url + "?need=buy&sort=need").text
    assert "Можно заказать: 4 шт." in text and "Test2" not in text
    assert "Test2" in client.get(url + "?need=unset").text
    with db.transaction() as tx:
        tx.get(CommerceItem, (1, "sku")).payload = {"balances": {"a": "10"}}
    assert "Test1" in client.get(url + "?need=enough").text
    assert "Test1" not in client.get(url + "?need=buy").text
    a[3].value = None
    assert upload().status_code == 303
    assert "Test1" in client.get(url + "?need=unset").text


def test_unmatched_commerce_product(client, owner, db):
    from pack_v2.modules.catalog.commerce import import_xml
    from pack_v2.modules.catalog.models import CommerceSettings

    login(client)
    with db.transaction() as tx:
        cfg = {}
        import_xml(
            tx,
            """<КоммерческаяИнформация><Каталог><Товары>
        <Товар><Ид>one</Ид><Наименование>Cloud T</Наименование>
        <Группы><Группа><Ид>brand</Ид><Наименование>CYBEX</Наименование></Группа></Группы>
        </Товар></Товары></Каталог></КоммерческаяИнформация>""".encode(),
            cfg,
        )
        tx.add(CommerceSettings(id=1, config=cfg))
    url = "/replenishment"
    page = client.get(url + "?group=brand").text
    assert "CYBEX" in page and "Cloud T" in page and "Без сопоставления" in page
    sid = uuid4()
    with db.transaction() as tx:
        tx.add(Supplier(id=sid, title="Test", config={}, revision=uuid4()))
    assert "Cloud T" not in client.get(f"{url}?sid={sid}").text
    with db.transaction() as tx:
        pid = tx.scalar(select(Product.id).where(Product.name == "Cloud T"))
        tx.add(SupplierLine(supplier=sid, target=pid, key="one", manual=True, data={}))
    page = client.get(url).text
    assert page.count("data-supply-item") == 1 and "Cloud T" in page


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("001234.00", "001234"),
        ("001234,0", "001234"),
        ("8.885020502244E+12", "8885020502244"),
        ("8,885020502244e12", "8885020502244"),
        ("8.88502E+12", "8.88502E+12"),
        ("123.456", "123.456"),
        ("000123", "000123"),
        ("123 456 789", "123456789"),
        ("AB-012", "AB-012"),
    ],
)
def test_supplier_barcode_text(raw, expected):
    parsed = supplier_feed.parse(
        f"sku;bar;qty\nA;{raw};5".encode(), dict(article="sku", barcode="bar", stock="qty")
    )
    assert parsed[0]["barcode"] == expected


def test_supplier_numeric_excel_barcode():
    book = Workbook()
    sheet = book.active
    sheet.append(["barcode", "qty"])
    sheet.append([8885020502244.0, 0])
    sheet["A2"].number_format = "0.00E+00"
    sheet.append(["000123.0", 1])
    data = io.BytesIO()
    book.save(data)
    rows = supplier_feed.parse(data.getvalue(), dict(barcode="barcode", stock="qty"))
    assert [r["barcode"] for r in rows] == ["8885020502244", "000123"]


def test_supplier_market_duplicate_and_repair(client, owner, db, setup_catalog):
    from pack_v2.modules.catalog.models import CommerceItem, Offer, OfferCode
    from pack_v2.modules.catalog.suppliers import snapshot

    login(client)
    pid, sid, oid = uuid4(), uuid4(), uuid4()
    code = "8885020502244"
    rows = [dict(article="SKU", barcode=code, stock="1")]
    with db.transaction() as tx:
        tx.add(Product(id=pid, name="Local seat", article="SKU"))
        tx.add(Product(name="Other seat", article="OTHER"))
        tx.flush()
        tx.add(CommerceItem(external_id="seat", product_id=pid, payload=dict(article="SKU", codes=[code])))
        src = Supplier(id=sid, title="Seats", config={}, revision=uuid4())
        tx.add(src)
        tx.flush()
        snapshot(tx, src, rows)
    with db.transaction() as tx:
        assert tx.scalar(select(SupplierLine.target)) == pid
        tx.add(Offer(id=oid, account_id=setup_catalog[2], name="Marketplace seat", article="SKU"))
        tx.flush()
        tx.add(OfferCode(offer_id=oid, value=code, kind="barcode", origin="marketplace"))
    with db.transaction() as tx:
        snapshot(tx, tx.get(Supplier, sid), rows)
    with db.transaction() as tx:
        line = tx.scalar(select(SupplierLine))
        assert line.target == pid and not line.manual
        line.target = None
        line.data = {**rows[0], "barcode": code + ".0"}
        tx.get(Supplier, sid).config = {}
    client.app.state.catalog.suppliers.schedule()
    with db.transaction() as tx:
        assert tx.scalar(select(SupplierLine.target)) == pid
    for suffix in ["", "&state=active&q=seat"]:
        page = client.get("/products?market=1c" + suffix)
        assert page.status_code == 200 and "Local seat" in page.text
        assert "Other seat" not in page.text and "Marketplace seat" not in page.text


def test_previous_supplier_choice_survives_new_candidates_and_format(db):
    from pack_v2.modules.catalog.suppliers import snapshot

    sid, first = uuid4(), uuid4()
    rows = [dict(article="SKU", barcode="00123", stock="5")]
    with db.transaction() as tx:
        tx.add(Product(id=first, name="First", article="SKU"))
        src = Supplier(id=sid, title="Test", config={}, revision=uuid4())
        tx.add(src)
        tx.flush()
        snapshot(tx, src, rows)
    with db.transaction() as tx:
        tx.add(Product(name="Second", article="SKU"))
        tx.flush()
        snapshot(tx, tx.get(Supplier, sid), rows)
    with db.transaction() as tx:
        line = tx.scalar(select(SupplierLine))
        assert line.target == first and not line.manual
        line.manual = True
        line.data = {**rows[0], "barcode": "00123.00"}
    with db.transaction() as tx:
        snapshot(tx, tx.get(Supplier, sid), rows)
    with db.transaction() as tx:
        line = tx.scalar(select(SupplierLine))
        assert line.target == first and line.manual


def test_late_exact_matches_and_conflicts(db, setup_catalog, owner):
    from pack_v2.modules.catalog.auto_match import request_matching
    from pack_v2.modules.catalog.commerce import import_xml
    from pack_v2.modules.catalog.models import Offer, OfferCode, StockNorm
    from pack_v2.modules.catalog.suppliers import snapshot

    catalog, _, account, _ = setup_catalog
    with db.transaction() as tx:
        src = Supplier(id=uuid4(), title="Early", config={}, revision=uuid4())
        tx.add(src)
        tx.flush()
        snapshot(
            tx,
            src,
            [
                dict(article="X", barcode="", stock="5"),
                dict(article="", barcode="000123", stock="7"),
                dict(article="X", barcode="000123", stock="8"),
            ],
        )
    catalog.suppliers.schedule()
    with db.transaction() as tx:
        import_xml(
            tx,
            """<КоммерческаяИнформация><Каталог><Товары>
        <Товар><Ид>1</Ид><Наименование>One</Наименование><Артикул>X</Артикул></Товар>
        <Товар><Ид>2</Ид><Наименование>Two</Наименование><Артикул>Y</Артикул><Штрихкод>000123</Штрихкод></Товар>
        </Товары></Каталог></КоммерческаяИнформация>""".encode(),
            {},
        )
        cards = [uuid4() for _ in range(4)]
        for oid, article in zip(cards, ["X", "Other", "x", "Y-extra"], strict=True):
            tx.add(Offer(id=oid, account_id=account, name="market", article=article))
        tx.flush()
        tx.add(OfferCode(offer_id=cards[1], value="000123", kind="barcode", origin="marketplace"))
        tx.add(OfferCode(offer_id=cards[3], value="000123", kind="marketplace", origin="marketplace"))
        tx.add(StockNorm(target=cards[0], quantity=7))
    catalog.suppliers.schedule()
    with db.transaction() as tx:
        products = dict(tx.execute(select(Product.article, Product.id)).all())
        assert [tx.get(Offer, k).product_id for k in cards] == [products["X"], products["Y"], None, None]
        assert tx.get(StockNorm, products["X"]).quantity == 7
        assert {r.data["stock"]: r.target for r in tx.scalars(select(SupplierLine))} == {
            "5": products["X"],
            "7": products["Y"],
            "8": None,
        }
        revision = tx.get(Product, products["X"]).revision
    catalog.workspace.detach(owner, uuid4(), products["X"], revision)
    with db.transaction() as tx:
        request_matching(tx)
    catalog.suppliers.schedule()
    with db.transaction() as tx:
        assert tx.get(Offer, cards[0]).product_id is None


def test_manual_archive_follows_link_and_restore(client, owner, db, setup_catalog):
    from pack_v2.modules.catalog.models import CommerceItem, Offer, SupplyArchive

    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    catalog, _, account, _ = setup_catalog
    oid, pid = uuid4(), uuid4()
    with db.transaction() as tx:
        tx.add(Product(id=pid, name="Final"))
        tx.add(Offer(id=oid, name="Original", account_id=account))
        tx.flush()
        tx.add(CommerceItem(offer_id=oid, external_id="one", payload={}))

    def action(key, operation):
        assert (
            client.post(
                "/replenishment/archive", data=dict(csrf=csrf, targets=[str(key)], operation=operation)
            ).status_code
            == 303
        )

    action(oid, "archive")
    shop = client.post("/replenishment/showcases", data=dict(csrf=csrf, title="Test", pin="1234"))
    token = shop.headers["location"].split("edit=")[1]

    def products():
        return client.post("/showcase", json=dict(token=token)).json()["products"]

    assert not products()
    catalog.workspace.link(
        owner, uuid4(), entries=[dict(id=oid, revision=0)], main_offer_id=oid, product_id=pid, revision=0
    )
    catalog.suppliers.schedule()
    with db.transaction() as tx:
        assert not tx.get(SupplyArchive, oid)
        assert tx.get(SupplyArchive, pid).automatic is False
    assert not products()
    assert "Final" in client.get("/replenishment?tab=archive").text
    action(pid, "restore")
    assert len(products()) == 1
