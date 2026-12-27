import json

import httpx
from conftest import login
from test_catalog import setup_catalog as setup_catalog


def test_price_report(client, owner, setup_catalog, monkeypatch):
    _, connections, account, remote = setup_catalog
    monkeypatch.setattr(client.app.state, "connections", connections)
    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    page = "/reports/prices"
    assert "Цены и комиссии" in client.get(page).text
    assert client.post(page + "/load", data={"account_id": str(account)}).status_code == 403
    calls = []

    def handle(request):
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
    monkeypatch.setattr(remote, "handle", lambda req: httpx.Response(403, json={}))
    html = client.post(page + "/load", data=body).text
    assert "403" in html and "ABC-1" in html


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
    del values["acquiring"]
    assert fee_details(values, "rfbs")["partial"]
