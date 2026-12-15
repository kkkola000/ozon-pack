from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from test_operations import return_raw

from pack_v2.integrations.contracts import OzonCredentials, YandexCredentials
from pack_v2.integrations.ozon.reader import OzonReadAdapter
from pack_v2.integrations.reading import AccountSource, ReadError
from pack_v2.integrations.yandex.reader import YandexReadAdapter


def dates():
    return datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 29, tzinfo=UTC)


def test_ozon_return_pages_are_bounded_and_use_actual_receipt_time():
    calls = []

    def handle(request):
        import json

        payload = json.loads(request.content)
        calls.append(payload)
        if payload["last_id"] == 0:
            return httpx.Response(200, json={"returns": [return_raw("100")], "has_next": True})
        assert payload["last_id"] == 100
        return httpx.Response(
            200, json={"returns": [return_raw("101", status="ArrivedAtReturnPlace")], "has_next": False}
        )

    source = AccountSource(uuid4(), "ozon", 1)
    with OzonReadAdapter(
        source,
        OzonCredentials("000123", SecretStr("private-test-key")),
        transport=httpx.MockTransport(handle),
    ) as reader:
        pages = list(reader.iter_returns(*dates()))
    assert len(pages) == 4 and pages[-1].is_last
    assert pages[0].items[0].received_at == datetime(2026, 11, 28, 14, tzinfo=UTC)
    assert pages[1].items[0].state == "pickup" and pages[1].items[0].received_at is None
    assert "PRIVATE-NOT-STORED" not in repr(pages)
    assert calls[0] == {"limit": 500, "last_id": 0, "filter": {"visual_status_name": "ArrivedAtReturnPlace"}}
    assert len(calls[2]["filter"]) == 1 and "visual_status_change_moment" in calls[2]["filter"]


@pytest.mark.parametrize(
    "payload",
    [
        {"returns": [], "has_next": True},
        {"returns": [return_raw("100")], "has_next": "false"},
        {"returns": [return_raw("100"), return_raw("100")], "has_next": False},
    ],
)
def test_ozon_incomplete_or_duplicate_returns_fail_closed(payload):
    source = AccountSource(uuid4(), "ozon", 0)
    with OzonReadAdapter(
        source,
        OzonCredentials("1", SecretStr("private-test-key")),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
    ) as reader:
        with pytest.raises(ReadError):
            list(reader.iter_returns(*dates()))


def test_yandex_campaign_scope_page_token_and_current_date_parameters():
    calls = []
    raw = {
        "id": 7,
        "orderId": 90000000001,
        "shipmentStatus": "PICKED",
        "updateDate": "2026-11-28T13:00:00+03:00",
        "items": [{"shopSku": "PF-M02", "count": 1, "tracks": [{"trackCode": "TRACK-YANDEX"}]}],
    }

    def handle(request):
        calls.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path == "/v2/campaigns":
            return httpx.Response(
                200,
                json={
                    "campaigns": [{"id": 777, "business": {"id": 123}}, {"id": 888, "business": {"id": 999}}],
                    "pager": {"pagesCount": 1},
                },
            )
        assert request.url.path == "/v2/campaigns/777/returns"
        params = request.url.params
        assert "from_date" not in params and "page_token" not in params
        if params.get("shipmentStatuses"):
            return httpx.Response(200, json={"status": "OK", "result": {"returns": [], "paging": {}}})
        if params.get("pageToken"):
            assert params["pageToken"] == "next-page"
            return httpx.Response(200, json={"status": "OK", "result": {"returns": [], "paging": {}}})
        return httpx.Response(
            200, json={"status": "OK", "result": {"returns": [raw], "paging": {"nextPageToken": "next-page"}}}
        )

    source = AccountSource(uuid4(), "yandex", 0)
    with YandexReadAdapter(
        source, YandexCredentials("123", SecretStr("private-test-key")), transport=httpx.MockTransport(handle)
    ) as reader:
        pages = list(reader.iter_returns(*dates()))
    snapshots = [item for page in pages for item in page.items]
    assert len(snapshots) == 1 and snapshots[0].source_id == "777:7"
    assert snapshots[0].received_at == datetime(2026, 11, 28, 10, tzinfo=UTC)
    assert snapshots[0].barcodes == ("90000000001", "TRACK-YANDEX")
    assert not any(path.startswith("/v2/campaigns/888") for _, path, _ in calls)


def test_ozon_post_delivery_returns_use_batches_of_50_and_separate_cursors():
    import json

    postings = [f"00000001-0001-{i}" for i in range(1, 52)]
    calls = []

    def handle(request):
        assert request.url.path == "/v1/returns/list"
        payload = json.loads(request.content)
        assert payload["limit"] == 500 and set(payload["filter"]) == {"posting_numbers"}
        batch = payload["filter"]["posting_numbers"]
        cursor = payload["last_id"]
        calls.append((batch, cursor))
        value = return_raw(str(101 + cursor), posting=batch[-1] if cursor else batch[0])
        value.update(type="ClientReturn", schema="Fbs")
        return httpx.Response(200, json={"returns": [value], "has_next": len(batch) > 1 and cursor == 0})

    source = AccountSource(uuid4(), "ozon", 1)
    with OzonReadAdapter(
        source,
        OzonCredentials("000123", SecretStr("private-test-key")),
        transport=httpx.MockTransport(handle),
    ) as reader:
        assert reader.client_return_statuses([]) == {}
        result = reader.client_return_statuses(postings)
    assert calls == [(postings[:50], 0), (postings[:50], 101), (postings[50:], 0)]
    assert result == {(postings[i], "634662543"): ["ReceivedBySeller"] for i in (0, 49, 50)}
