import io
import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from conftest import login
from openpyxl import Workbook
from sqlalchemy import select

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
        for s in ["В наличии", "Мой артикул · MY-1", "Артикул поставщика · THEIR-1", "Закупочная · 14"]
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
