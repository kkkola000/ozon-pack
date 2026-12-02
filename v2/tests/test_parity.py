"""Parity regressions exercise exact provider evidence, not only HTTP success."""

from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from test_assembly import call
from test_instance_data import state
from test_yandex import CREDS, SOURCE, fill, settle, unit
from test_yandex import pipeline as pipeline
from test_yandex_fulfillment import flow as flow
from test_yandex_fulfillment import marked, opened, until
from yandex_remote import GTD, ORDER, YandexRemote, mark

from pack_v2.integrations.yandex.reader import YandexReadAdapter
from pack_v2.modules.assembly.models import AssemblySession
from pack_v2.shared.cis_response import full_matches, matches
from pack_v2.shared.product_codes import variants


@pytest.mark.parametrize(
    "representation",
    [
        lambda v: v,
        lambda v: v + "\x1d",
        lambda v: "]d2" + v + "\r\n",
        lambda v: v.split("\x1d")[0],
        lambda v: v[2:16] + v[18:].split("\x1d")[0],
    ],
)
def test_yandex_response_forms_match_only_exact_identity(representation):
    code = mark()
    assert matches(representation(code), code)
    assert not matches(representation(mark("OTHER-SERIAL")), code)
    assert not matches(
        representation(code.replace("abcdefghijklmnop", "othercryptotail")), code
    ) or "\x1d" not in representation(code)
    assert not full_matches(code.split("\x1d")[0], code)


@pytest.mark.parametrize("remote_status", ["FAILED", "NOT_ON_VALIDATION"])
def test_failed_can_be_explicitly_rescanned_after_ack(pipeline, owner, remote_status):
    view = fill(pipeline, owner)
    settle(pipeline, owner, view)
    pipeline[2].cis_status = remote_status
    view = settle(pipeline, owner, view)
    assert view["data"]["status"] == "retryable"
    assert unit(view)["cis_status"] == "saved"
    assert len([c for c in pipeline[2].calls if c[0] == "PUT"]) == 1
    result = call(pipeline[0], owner, view, "scan", mark())
    assert result["ok"], result
    settle(pipeline, owner, result["session"])
    assert len([c for c in pipeline[2].calls if c[0] == "PUT"]) == 2


def test_express_orders_are_read_without_losing_native_program():
    remote = YandexRemote()
    remote.raw["programType"] = "EXPRESS"
    with remote.reader(SOURCE, CREDS) as reader:
        assert reader.get_shipment(ORDER).state == "awaiting_assembly"
    assert remote.calls[-1][2]["programTypes"] == ["FBS", "EXPRESS"]


def test_returns_use_official_page_token_on_second_page():
    queries = []

    def handle(request):
        if request.url.path == "/v2/campaigns":
            return httpx.Response(200, json={"campaigns": [{"id": 777, "business": {"id": 123}}]})
        params = dict(request.url.params)
        queries.append(params)
        if params.get("pageToken") == "second":
            result = {"returns": [], "paging": {}}
        else:
            result = {
                "returns": [
                    {
                        "id": 1,
                        "orderId": int(ORDER),
                        "shipmentStatus": "READY_FOR_PICKUP",
                        "items": [{"shopSku": "SYN-MARKED", "count": 1}],
                    }
                ],
                "paging": {"nextPageToken": "second"},
            }
        return httpx.Response(200, json={"status": "OK", "result": result})

    with YandexReadAdapter(SOURCE, CREDS, transport=httpx.MockTransport(handle)) as reader:
        assert len(list(reader.iter_returns(datetime.now(UTC), datetime.now(UTC)))) == 4
    assert sum(q.get("pageToken") == "second" for q in queries) == 2
    assert not any("page_token" in q for q in queries)


def test_ready_yandex_missing_cis_is_local_only_and_finishes_by_sticker(flow, owner):
    assembly, _, remote, _, _ = flow
    remote.raw["substatus"] = "READY_TO_SHIP"
    remote.raw["items"][0]["instances"] = [{"gtd": GTD}]
    remote.raw["delivery"]["boxesLayout"][0]["items"][0]["instances"] = [{"gtd": GTD}]
    view = opened(flow, owner)
    view = call(assembly, owner, view, "scan", "MRKT900000001")["session"]
    view = call(assembly, owner, view, "scan", mark())["session"]
    view = until(flow, owner, view, lambda v: v["data"]["status"] == "not_recorded")
    assert view["data"]["status"] == "not_recorded", view
    assert not view["data"]["can_verify"] and view["data"]["can_complete_sticker"]
    assert unit(view)["cis_status"] == "saved"
    assert not call(assembly, owner, view, "complete")["ok"]
    view = state(flow, owner, view)
    result = call(assembly, owner, view, "scan", "seller-box-888")
    assert result["ok"], result
    view = until(flow, owner, result["session"], lambda v: v["status"] == "ready")
    assert not any(c[0] == "PUT" for c in remote.calls)
    assert unit(view)["cis_status"] != "accepted"


def test_market_preparation_does_not_complete_physical_assembly(flow, owner):
    assembly = flow[0]
    view = marked(flow, owner)
    result = call(assembly, owner, view, "prepare")
    assert result["ok"], result

    view = until(flow, owner, result["session"], lambda v: v["readiness"]["status"] == "accepted")
    assert view["status"] == "scanning"
    with assembly.db.transaction() as tx:
        assert (
            assembly.completion_snapshot(
                tx,
                tx.get(
                    AssemblySession,
                    UUID(view["id"]),
                ),
            )
            is None
        )
    result = call(assembly, owner, view, "scan", flow[2].raw["delivery"]["boxesLayout"][0]["barcode"])
    assert result["ok"], result


def test_only_valid_product_gtins_get_zero_padding_variants():
    assert variants("9506000134352") == {"9506000134352", "09506000134352"}
    assert variants("012345678905") == {"012345678905", "0012345678905", "00012345678905"}
    for opaque in ("ii50210823737", "OZN00012345678905", "012345678904", "123", "000000000000001"):
        assert variants(opaque) == {opaque}
