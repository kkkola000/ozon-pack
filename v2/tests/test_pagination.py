from conftest import login

from pack_v2.modules.catalog.models import Product
from pack_v2.web.pagination import numbers


def test_numbers():
    assert numbers(2, 5) == [1, 2, 3, 4, 5]
    assert numbers(4, 10) == [1, 4, 5, 6, 10]
    assert numbers(1, 10) == [1, 2, 3, 10]
    assert numbers(9, 10) == [1, 9, 10]
    assert numbers(10, 10) == [1, 10]


def test_product_page_size(client, owner, db):
    login(client)
    with db.transaction() as tx:
        tx.add_all([Product(name=f"PagerItem {i}") for i in range(108)])
    for value, size in [("", 20), ("10", 10), ("20", 20), ("50", 50), ("100", 100), ("500", 20)]:
        response = client.get("/products?q=PagerItem&page_size=" + value)
        assert response.status_code == 200
        assert response.text.count("data-product-select=") == size
    response = client.get("/products?q=PagerItem&page=4&page_size=10")
    assert 'aria-label="Страница 4" aria-current="page"' in response.text
    assert "q=PagerItem&amp;page=5&amp;page_size=10" in response.text
    assert 'aria-label="Страница 11"' in response.text
    assert 'aria-label="Страница 3"' not in response.text
    assert 'aria-label="Страница 7"' not in response.text
    assert client.get("/api/v2/products").status_code == 200


def test_board_pages_preserve_full_queue(client, owner, monkeypatch):
    login(client)
    service = client.app.state.assembly
    monkeypatch.setattr(service, "board", lambda *args, **kwargs: dict(queue=list(range(103)), count=103))
    assert len(client.get("/api/v2/assembly/board").json()["queue"]) == 103
    data = client.get("/api/v2/assembly/board?page=3&page_size=50").json()
    assert data["queue"] == [100, 101, 102] and data["count"] == 103
    assert data["pages"] == 3 and "/pack?" in data["pager"]
