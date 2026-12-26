import re

from conftest import login
from sqlalchemy import select
from test_catalog import setup_catalog as setup_catalog

from pack_v2.modules.catalog.models import Product

URL = "/exchange/1c?type=catalog&mode="
PW = "only-for-test-12345"


def test_commerce_catalog(client, owner, db):
    login(client)
    response = client.get("/settings?tab=commerce")
    assert "/exchange/1c" in response.text
    csrf = re.search('name="csrf" value="([^"]+)"', response.text)[1]
    config = {"login": "commerce", "password": PW, "enabled": "true"}
    assert client.post("/api/v2/catalog/commerce", data=config).status_code == 403
    assert client.post("/api/v2/catalog/commerce", data={**config, "csrf": csrf}).status_code == 303
    assert client.get(URL + "checkauth", auth=("commerce", "wrong")).status_code == 401
    result = client.get(URL + "checkauth", auth=("commerce", PW))
    status, key, token = result.text.splitlines()
    assert status == "success"
    headers = {"cookie": key + "=" + token}
    assert "zip=no" in client.get(URL + "init", headers=headers).text

    def upload(name, body):
        suffix = "&filename=" + name + ".xml"
        data = ('<КоммерческаяИнформация xmlns="urn:1C">' + body + "</КоммерческаяИнформация>").encode()
        for piece in (data[:37], data[37:]):
            assert client.post(URL + "file" + suffix, content=piece, headers=headers).text == "success"
        return client.get(URL + "import" + suffix, headers=headers).text

    catalog = """<Классификатор><Склады><Склад><Ид>1</Ид><Наименование>Реутов</Наименование></Склад></Склады></Классификатор>
    <Каталог><Товары><Товар><Ид>abc</Ид><Наименование>Чехол</Наименование><Артикул>AC-1</Артикул><Штрихкод>00123456</Штрихкод></Товар></Товары></Каталог>"""
    offers = """<ПакетПредложений><Предложения><Предложение><Ид>abc</Ид>
    <Цены><Цена><ИдТипаЦены>r</ИдТипаЦены><ЦенаЗаЕдиницу>3490.00</ЦенаЗаЕдиницу></Цена></Цены>
    <Количество>24</Количество><Склад ИдСклада="1" КоличествоНаСкладе="15"/><Склад ИдСклада="2" КоличествоНаСкладе="9"/>
    </Предложение></Предложения></ПакетПредложений>"""
    for name, body in (("import", catalog), ("offers", offers), ("import", catalog)):
        assert upload(name, body) == "success"
    assert upload("bad", offers.replace("15", "oops")).startswith("failure")
    page = client.get("/products?q=00123456").text
    for part in ("24 шт.", "3490 ₽", "00123456", "Реутов", "15 шт.", "AC-1"):
        assert part in page
    with db.transaction() as tx:
        assert len(list(tx.scalars(select(Product)))) == 1


def test_ozon_balance_matches_without_changing_offer(setup_catalog, owner, db, monkeypatch):
    import httpx
    from test_catalog import execute

    from pack_v2.modules.catalog.commerce import import_xml
    from pack_v2.modules.catalog.models import CommerceSettings

    catalog, _, account, remote = setup_catalog
    with db.transaction() as tx:
        tx.add(CommerceSettings(id=1, config={"enabled": True}))
    original = remote.handle

    def handle(request):
        if request.url.path.endswith("/stocks-by-warehouse/fbs"):
            return httpx.Response(
                200,
                json={
                    "products": [
                        {
                            "offer_id": "PF-M02",
                            "warehouse_id": 12,
                            "warehouse_name": "Склад 12",
                            "free_stock": 0,
                        }
                    ]
                },
            )
        return original(request)

    monkeypatch.setattr(remote, "handle", handle)
    execute(catalog, owner, account, db)
    with db.transaction() as tx:
        cfg = tx.get(CommerceSettings, 1)
        values = dict(cfg.config)
        import_xml(
            tx,
            """<КоммерческаяИнформация><Каталог><Товары><Товар><Ид>ab</Ид><Наименование>Другое</Наименование>
        <Артикул>PF-M02</Артикул><Количество>8</Количество></Товар></Товары></Каталог></КоммерческаяИнформация>""".encode(),
            values,
        )
        cfg.config = values
    item = catalog.workspace.listing(owner, query="PF-M02")["items"][0]
    assert item["name"] == "Тестовые муфты"
    assert item["balances"] == [
        ("1С", "8", [("Без разбивки", "8")]),
        ("Ozon", "0", [("ANEX · Склад 12", "0")]),
    ]


def test_multiple_prices_variants_and_market_stock_readers():
    from types import SimpleNamespace

    from pack_v2.integrations.balances import avito, wb, yandex
    from pack_v2.modules.catalog.commerce import parse

    cfg = {}
    changes = parse(
        """<КоммерческаяИнформация><ПакетПредложений><Предложения><Предложение>
    <Ид>one#blue</Ид><Цены><Цена><ИдТипаЦены>retail</ИдТипаЦены><ЦенаЗаЕдиницу>10,50</ЦенаЗаЕдиницу></Цена>
    <Цена><ИдТипаЦены>wholesale</ИдТипаЦены><ЦенаЗаЕдиницу>7</ЦенаЗаЕдиницу></Цена></Цены>
    <Остатки><Остаток><Склад><Ид>a</Ид><Количество>12</Количество></Склад></Остаток></Остатки>
    </Предложение></Предложения></ПакетПредложений></КоммерческаяИнформация>""".encode(),
        cfg,
    )
    assert changes["one#blue"]["balances"] == {"a": "12"}
    assert changes["one#blue"]["prices"] == {"retail": ["10.50", "RUB"], "wholesale": ["7", "RUB"]}
    assert set(cfg["types"]) == {"retail", "wholesale"}
    items = [SimpleNamespace(source_id="123", size_ids=(5, 6))]
    warehouses = {"42": ("Склад", ["777"])}

    def request(path, payload):
        assert path == "/api/v3/stocks/42" and payload == {"chrtIds": [5, 6]}
        return {"stocks": [{"chrtId": 5, "amount": 4}, {"chrtId": 6, "amount": 7}]}

    def pages(path, payload, limit):
        assert path == "/v2/campaigns/777/offers/stocks" and payload == {"offerIds": ["123"]}
        yield (
            {
                "warehouses": [
                    {
                        "warehouseId": 42,
                        "offers": [
                            {
                                "offerId": "123",
                                "stocks": [{"type": "FIT", "count": 3}, {"type": "DEFECT", "count": 1}],
                            }
                        ],
                    }
                ]
            },
            None,
        )

    reader = SimpleNamespace(
        http=SimpleNamespace(
            request=request, stocks=lambda ids: {"stocks": [{"itemId": ids[0], "quantity": 7}]}
        ),
        pages=pages,
    )
    assert wb(reader, items, warehouses) == {"123": {"42": ["Склад", 11]}}
    assert yandex(reader, items, warehouses) == {"123": {"42": ["Склад", 3]}}
    assert avito(reader, items) == {"123": {"total": ["Без разбивки", 7]}}


def test_replenishment_archive_exchange(client, owner, db):
    from pack_v2.modules.catalog.models import SupplyArchive

    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    assert (
        client.post(
            "/api/v2/catalog/commerce", data=dict(csrf=csrf, login="commerce", password=PW, enabled="true")
        ).status_code
        == 303
    )

    def begin():
        _, key, token = client.get(URL + "checkauth", auth=("commerce", PW)).text.splitlines()
        return {"cookie": key + "=" + token}

    def send(ids, flag="false", bad=False):
        items = "".join(
            f"<Товар><Ид>{i}</Ид><Артикул>{i}</Артикул><Наименование>Sample-{i}</Наименование></Товар>"
            for i in ids
        )
        xml = f'<КоммерческаяИнформация><Каталог СодержитТолькоИзменения="{flag}"><Ид>main</Ид><Товары>{items}</Товары></Каталог></КоммерческаяИнформация>'
        assert (
            client.post(
                URL + "file&filename=import.xml", headers=headers, content=b"broken" if bad else xml.encode()
            ).text
            == "success"
        )
        assert client.get(URL + "import&filename=import.xml", headers=headers).text.startswith(
            "failure" if bad else "success"
        )

    def finish():
        assert client.get(URL + "complete", headers=headers).text == "success"

    def archive():
        with db.transaction() as tx:
            return dict(
                tx.execute(
                    select(Product.article, SupplyArchive.automatic).join(
                        SupplyArchive, Product.id == SupplyArchive.target
                    )
                ).all()
            )

    headers = begin()
    send("ABC")
    finish()
    with db.transaction() as tx:
        c = tx.scalar(select(Product.id).where(Product.article == "C"))
        tx.add(SupplyArchive(target=c))
    headers = begin()
    send("A", "true")
    finish()
    assert archive() == {"C": False}
    headers = begin()
    send("A")
    send("B", bad=True)
    finish()
    assert archive() == {"C": False}
    headers = begin()
    send("A")
    assert archive() == {"C": False}
    send("B")
    finish()
    assert archive() == {"C": False}
    headers = begin()
    send("A")
    finish()
    assert archive() == {"B": True, "C": False}
    headers = begin()
    send("BC", "true")
    finish()
    assert archive() == {"C": False}

    # UT 11 uses separate logins and no complete/deactivate for these two files.
    def pair(ids, flag="false", scope="main", bad=False):
        begin()
        for name in ("import0_1.xml", "offers0_1.xml"):
            h = begin()
            assert "zip=no" in client.get(URL + "init&sessid=", headers=h).text
            if name.startswith("import"):
                entries = "".join(f"<Товар><Ид>{i}</Ид></Товар>" for i in ids)
                body = f'<Каталог СодержитТолькоИзменения="{flag}"><Ид>main</Ид><Товары>{entries}</Товары></Каталог>'
            else:
                entries = "".join(
                    f"<Предложение><Ид>{i}</Ид><Количество>5</Количество></Предложение>" for i in ids
                )
                body = f"<ПакетПредложений><ИдКаталога>{scope}</ИдКаталога><Предложения>{entries}</Предложения></ПакетПредложений>"
                if bad:
                    body = "broken"
            suffix = "&filename=" + name + "&sessid="
            xml = f'<КоммерческаяИнформация xmlns="urn:1C">{body}</КоммерческаяИнформация>'.encode()
            assert client.post(URL + "file" + suffix, headers=h, content=xml).text == "success"
            response = client.get(URL + "import" + suffix, headers=h)
            assert response.text.startswith("failure" if body == "broken" else "success")

    pair("A", flag="true")
    pair("A", flag="")
    pair("A", scope="other")
    pair("A", bad=True)
    assert archive() == {"C": False}
    pair("A")
    assert archive() == {"B": True, "C": False}
    pair("ABC")
    assert archive() == {"C": False}


def test_independent_connections(client, owner, db):
    from pack_v2.modules.catalog.models import CommerceItem, SupplyArchive

    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    urls = [URL, URL.replace("1c?", "1c/2?")]
    sessions = []
    for i, title in enumerate(("Север", "Юг")):
        body = dict(
            csrf=csrf, source_id=1 - i, title=title, login="exchange", password=PW + str(i), enabled=True
        )
        response = client.post("/api/v2/catalog/commerce", data=body)
        assert response.status_code == 303
        assert urls[i].split("?")[0] in client.get(response.headers["location"]).text
        _, name, token = client.get(urls[i] + "checkauth", auth=("exchange", PW + str(i))).text.splitlines()
        sessions.append({"cookie": name + "=" + token})
    assert client.get(urls[1] + "init", headers=sessions[0]).text.startswith("failure")
    assert client.get(urls[1] + "checkauth", auth=("exchange", PW + "0")).status_code == 401

    def upload(i, items):
        products = "".join(
            f"""<Товар><Ид>{key}</Ид><Наименование>Item-{article}</Наименование>
        <Артикул>{article}</Артикул><Штрихкод>{code}</Штрихкод><Группы><Ид>g</Ид></Группы>
        <Склад ИдСклада="w" КоличествоНаСкладе="{qty}"/></Товар>"""
            for key, article, code, qty in items
        )
        data = f"""<КоммерческаяИнформация><Классификатор><Группы><Группа><Ид>g</Ид><Наименование>Group{i}</Наименование></Группа></Группы>
        <Склады><Склад><Ид>w</Ид><Наименование>Stock{i}</Наименование></Склад></Склады></Классификатор>
        <Каталог СодержитТолькоИзменения="false"><Ид>main</Ид><Товары>{products}</Товары></Каталог></КоммерческаяИнформация>"""
        assert (
            client.post(urls[i] + "file&filename=import.xml", headers=sessions[i], content=data.encode()).text
            == "success"
        )

    def finish(i):
        for mode in ("import&filename=import.xml", "complete"):
            assert client.get(urls[i] + mode, headers=sessions[i]).text == "success"

    north = [("a", "Alpha", "001", 2), ("b", "Bravo", "002", 3)]
    south = [("a", "Another", "001", 5), ("b", "Charlie", "003", 1), ("x", "Bravo", "004", 4)]
    upload(0, north)
    upload(1, south)
    finish(0)
    finish(1)
    with db.transaction() as tx:
        pids = {(r.source_id, r.external_id): r.product_id for r in tx.scalars(select(CommerceItem))}
        assert len(set(pids.values())) == 3
        assert pids[1, "a"] == pids[2, "a"]
        assert pids[1, "b"] == pids[2, "x"]
    page = client.get("/products?market=1c").text
    assert all(x in page for x in ("7 шт.", "Север · Stock0", "Юг · Stock1"))
    page = client.get("/products?market=1c-1").text
    assert "Item-Alpha" in page and "Item-Charlie" not in page and "Stock1" not in page
    page = client.get("/replenishment?q=Alpha").text
    assert "Мой:" not in page and "Север: 2 шт." in page and "Юг: 5 шт." in page
    tips = re.findall(
        r'<div popover id="(supply-stock-[^"]+)"[^>]*>(.*?)</strong></div>\s*</div>', page, re.S
    )
    assert len(tips) == 2 and tips[0][0] != tips[1][0]
    assert "Stock0" in tips[0][1] and "Stock1" not in tips[0][1]
    assert "Stock1" in tips[1][1] and "Stock0" not in tips[1][1]
    page = client.get("/replenishment?source=2&group=2:g").text
    assert "Юг: 5 шт." in page and "Север:" not in page and "Мой:" not in page
    assert "Item-Charlie" in page and "5 шт." in page and "Group0" not in page
    shop = client.post("/replenishment/showcases", data=dict(csrf=csrf, title="North", source=1, pin="1234"))
    token = shop.headers["location"].split("edit=")[1]
    result = client.post("/showcase", json=dict(token=token))
    assert "Юг" not in result.text
    assert sorted(p["qty"] for p in result.json()["products"]) == [2, 3]
    upload(0, north[1:])
    finish(0)
    with db.transaction() as tx:
        assert not tx.get(SupplyArchive, pids[1, "a"])
        assert not tx.get(CommerceItem, (1, "a")).present
    assert "Item-Alpha" not in client.get("/products?market=1c-1").text
    upload(1, south[1:])
    finish(1)
    with db.transaction() as tx:
        assert tx.get(SupplyArchive, pids[1, "a"]).automatic
    upload(0, north)
    finish(0)
    with db.transaction() as tx:
        assert not tx.get(SupplyArchive, pids[1, "a"])
