from io import BytesIO
from uuid import uuid4

from conftest import login
from openpyxl import load_workbook
from sqlalchemy import select

from pack_v2.modules.catalog.commerce import import_xml
from pack_v2.modules.catalog.models import CommerceSettings, Product, Supplier, SupplierLine


def setup_store(client, db):
    with db.transaction() as tx:
        cfg = {}
        import_xml(
            tx,
            """<КоммерческаяИнформация><Каталог><Товары>
        <Товар><Ид>one</Ид><Наименование>Cloud T</Наименование>
        <Группы><Группа><Ид>brand</Ид><Наименование>CYBEX</Наименование></Группа></Группы>
        </Товар><Товар><Ид>two</Ид><Наименование>Other</Наименование></Товар></Товары></Каталог></КоммерческаяИнформация>""".encode(),
            cfg,
        )
        import_xml(
            tx,
            """<КоммерческаяИнформация><ПакетПредложений><Предложения>
        <Предложение><Ид>one</Ид><Количество>5</Количество></Предложение>
        </Предложения></ПакетПредложений></КоммерческаяИнформация>""".encode(),
            cfg,
        )
        sid = uuid4()
        tx.add(CommerceSettings(id=1, config=cfg))
        tx.add(Supplier(id=sid, title="Brand", config={}, revision=uuid4()))
        tx.flush()
        pid = tx.scalar(select(Product.id).where(Product.name == "Cloud T"))
        tx.add(
            SupplierLine(
                supplier=sid,
                target=pid,
                key="one",
                manual=True,
                data=dict(price="1 500 ₽", cost="987", article="=sku"),
            )
        )
    return dict(csrf=client.get("/api/v2/me").json()["csrf"], title="My shop", pin="0123")


def test_showcase(client, owner, db):
    login(client)
    config = setup_store(client, db)
    assert client.get("/replenishment?tab=showcases").status_code == 200

    def create(**kwargs):
        r = client.post("/replenishment/showcases", data={**config, **kwargs})
        assert r.status_code == 303, r.text[:150]
        return r.headers["location"].split("edit=")[1]

    key = create(group="brand", stock="5", stock_op="=", price="1501", price_op="<")
    assert key in client.get("/replenishment?tab=showcases&edit=" + key).text
    second = create(title="All")
    union = create(mode="union", children=[key, second])
    switch = create(mode="switch", children=[key, second])
    client.cookies.clear()

    def public(token, **kw):
        return client.post("/showcase", json=dict(token=token, **kw))

    r = public(key)
    assert r.status_code == 200 and "cost" not in r.text
    products = r.json()["products"]
    assert [p["name"] for p in products] == ["Cloud T"]
    assert len(public(union).json()["products"]) == 2
    assert len(public(switch).json()["tabs"]) == 2
    cart = {products[0]["key"]: 2}
    assert public(second, action="cost", cart=cart, pin="0123").status_code == 409
    assert public(key, action="cost", cart=cart, pin="0123").json() == {products[0]["key"]: 987}
    for pin, columns in [("", 7), ("0123", 9)]:
        sheet = load_workbook(BytesIO(public(key, action="excel", cart=cart, pin=pin).content)).active
        assert sheet.max_column == columns and sheet["G2"].value == 3000 and sheet["D2"].data_type == "s"
    for _ in range(5):
        assert public(key, action="cost", cart=cart, pin="9999").status_code == 403
    assert public(key, action="excel", cart=cart, pin="0123").status_code == 429
