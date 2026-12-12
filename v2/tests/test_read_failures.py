"""Actionable read failures retain fail-closed parsing and redact provider values."""

import json
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from test_assembly import call
from test_instance_data import MUFT
from test_instance_data import pipeline as pipeline
from test_orders import posting

from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import AuditEvent
from pack_v2.integrations.contracts import OzonCredentials
from pack_v2.integrations.ozon.instances import GET, POSTING, OzonInstanceAdapter
from pack_v2.integrations.ozon.reader import OzonReadAdapter
from pack_v2.integrations.read_failures import FIELDS, OPERATIONS, REASONS
from pack_v2.integrations.reading import AccountSource, ReadError
from pack_v2.modules.operations.public import Operations

SECRET = 'private-api-key-and-full-code-010950600013435221Secret"Serial\x1d91ABCD\x1d92private-crypto'
SOURCE = AccountSource(uuid4(), "ozon", 0)
CREDS = OzonCredentials("123", SecretStr(SECRET))


def exemplar_data():
    return {
        "posting_number": "p",
        "multi_box_qty": 1,
        "products": [
            {
                "product_id": 1,
                "quantity": 1,
                "is_mandatory_mark_needed": False,
                "is_mandatory_mark_possible": False,
                "is_gtd_needed": False,
                "exemplars": [{"exemplar_id": 11, "marks": []}],
            }
        ],
    }


def handle(data):
    def reply(request):
        if request.url.path == GET:
            return httpx.Response(200, json=data)
        assert request.url.path == POSTING
        return httpx.Response(
            200,
            json={
                "result": {
                    "posting_number": "p",
                    "status": "awaiting_packaging",
                    "products": [{"sku": 1, "quantity": 1}],
                    "requirements": {},
                    "optional": {},
                }
            },
        )

    return reply


@pytest.mark.parametrize(
    "path,value,reason,field",
    [
        (("posting_number",), "other", "posting_mismatch", "posting_number"),
        (("products",), [], "products_missing", "products"),
        (("products",), SECRET, "field_format", "products"),
        (("multi_box_qty",), "1", "field_format", "multi_box_qty"),
        (("products", 0, "quantity"), None, "quantity_missing", "quantity"),
        (("products", 0, "quantity"), 0, "field_format", "quantity"),
        (("products", 0, "is_gtd_needed"), "false", "field_format", "is_gtd_needed"),
        (("products", 0, "is_mandatory_mark_needed"), SECRET, "field_format", "is_mandatory_mark_needed"),
        (("products", 0, "exemplars"), None, "exemplars_missing", "exemplars"),
        (("products", 0, "exemplars"), [], "exemplar_count", "exemplars"),
        (("products", 0, "exemplars", 0, "exemplar_id"), None, "exemplar_id_missing", "exemplar_id"),
        (("products", 0, "exemplars", 0, "marks"), SECRET, "field_format", "marks"),
        (
            ("products", 0, "exemplars", 0, "marks"),
            [{"mark_type": "KIZ", "mark": SECRET}],
            "unsupported_mark_type",
            "mark_type",
        ),
        (("products", 0, "exemplars", 0, "gtd"), {"secret": SECRET}, "field_format", "gtd"),
        (("products", 0, "exemplars", 0, "is_gtd_absent"), "false", "field_format", "is_gtd_absent"),
        (("products", 0, "exemplars", 0, "weight"), -1, "field_format", "weight"),
    ],
)
def test_schema_failures_identify_safe_field_and_operation(path, value, reason, field):
    data = exemplar_data()
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with OzonInstanceAdapter(SOURCE, CREDS, transport=httpx.MockTransport(handle(data))) as client:
        with pytest.raises(ReadError) as error:
            client.discover("p")
    assert error.value.operation == GET
    assert error.value.reason == reason and error.value.field == field
    assert str(error.value).startswith("Получение требований Честного знака и ГТД:")
    assert SECRET not in str(error.value) + repr(error.value) + json.dumps(error.value.diagnostics())


def test_nullable_optional_fields_remain_valid_and_do_not_invent_absence_flags():
    data = exemplar_data()
    data["products"][0]["exemplars"][0].update(gtd=None, rnpt=None, marks=None, weight=None)
    with OzonInstanceAdapter(SOURCE, CREDS, transport=httpx.MockTransport(handle(data))) as client:
        snapshot = client.discover("p")
    unit = snapshot.products[0]["exemplars"][0]
    assert unit == {"exemplar_id": "11", "marks": []}


@pytest.mark.parametrize(
    "status,kind",
    [(401, "unauthorized"), (403, "denied"), (404, "not_found"), (429, "rate_limited"), (503, "unavailable")],
)
def test_http_failures_keep_their_reason_after_discovery_context(status, kind):
    with OzonInstanceAdapter(
        SOURCE,
        CREDS,
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json={"message": SECRET})),
    ) as client:
        with pytest.raises(ReadError) as error:
            client.discover("p")
    assert error.value.kind == kind and error.value.reason is None
    assert error.value.operation == POSTING and error.value.status == status
    assert error.value.retryable == (status in (429, 503))
    assert str(status) in str(error.value) and SECRET not in str(error.value)


@pytest.mark.parametrize(
    "failure,reason", [(httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "connection")]
)
def test_network_errors_are_distinct_without_request_data(failure, reason):
    def reply(request):
        raise failure(SECRET, request=request)

    with OzonInstanceAdapter(SOURCE, CREDS, transport=httpx.MockTransport(reply)) as client:
        with pytest.raises(ReadError) as error:
            client.discover("p")
    assert error.value.kind == "unavailable" and error.value.reason == reason
    assert error.value.retryable and error.value.operation == POSTING
    assert SECRET not in repr(error.value)


def test_posting_schema_identifies_quantity_and_keeps_its_own_operation():
    raw = posting()
    raw["products"][0]["quantity"] = SECRET
    with OzonReadAdapter(
        SOURCE, CREDS, transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"result": raw}))
    ) as client:
        with pytest.raises(ReadError) as error:
            client.get_shipment(raw["posting_number"])
    assert error.value.operation == POSTING and error.value.field == "quantity"
    assert error.value.reason == "field_format"
    assert str(error.value).startswith("Получение отправления:")
    assert SECRET not in str(error.value)


@pytest.mark.parametrize("failure,field", [("denied", None), ("malformed_requirement", "requirements")])
def test_nested_posting_failure_keeps_posting_stage_instead_of_exemplar_stage(failure, field):
    def reply(request):
        if request.url.path == GET:
            return httpx.Response(200, json=exemplar_data())
        if failure == "denied":
            return httpx.Response(403, json={"message": SECRET})
        return httpx.Response(
            200,
            json={
                "result": {
                    "posting_number": "p",
                    "status": "awaiting_packaging",
                    "products": [{"sku": 1, "quantity": 1}],
                    "requirements": {"products_requiring_gtd": SECRET},
                }
            },
        )

    with OzonInstanceAdapter(SOURCE, CREDS, transport=httpx.MockTransport(reply)) as client:
        with pytest.raises(ReadError) as error:
            client.discover("p")
    assert error.value.operation == POSTING and error.value.field == field
    assert str(error.value).startswith("Получение отправления:")
    assert SECRET not in str(error.value) + json.dumps(error.value.diagnostics())


def test_unknown_diagnostic_values_are_discarded_and_all_messages_fit_storage():
    error = ReadError(
        SECRET, status=SECRET, operation=SECRET, reason=SECRET, field=SECRET, marketplace=SECRET
    )
    assert SECRET not in str(error) + repr(error) + json.dumps(error.diagnostics())
    for reason in REASONS:
        for field in FIELDS:
            for operation in OPERATIONS:
                assert (
                    len(str(ReadError("invalid_response", reason=reason, field=field, operation=operation)))
                    <= 500
                )


def test_point_and_exemplar_errors_reach_window_and_journal_with_distinct_stages(pipeline, owner, db):
    assembly, _, remote, _ = pipeline
    opened = assembly.open(owner, uuid4(), code=MUFT)["session"]
    remote.fbs_mode = "denied"
    assembly.orders.perform(Queue(db).claim())
    blocked = call(assembly, owner, opened, "activate")
    assert blocked["session"]["status"] == "blocked" and blocked["session"]["scanned"] == 0
    assert "Получение отправления:" in blocked["message"] and "403" in blocked["message"]
    with db.transaction() as tx:
        event = tx.scalar(select(AuditEvent).where(AuditEvent.kind == "orders_sync_failed"))
        assert event.details["api_error"]["method"] == POSTING
    remote.fbs_mode = "ok"
    retried = call(assembly, owner, blocked["session"], "retry")["session"]
    observation = assembly.orders.perform(Queue(db).claim())
    remote.instance_mode = "denied"
    assembly.continue_opening(observation)
    blocked = call(assembly, owner, retried, "activate")
    assert "Получение требований Честного знака и ГТД:" in blocked["message"]
    assert blocked["session"]["scanned"] == 0
    with db.transaction() as tx:
        event = tx.scalar(select(AuditEvent).where(AuditEvent.kind == "instance_api_error"))
        assert event.details["api_error"]["method"] == GET
        assert event.details["api_error"]["http_status"] == 403
        assert event.details["shipment_id"] == opened["shipment_id"]


def test_redacted_diagnostics_return_json_instead_of_losing_schema_error(pipeline, owner):
    assembly, data, remote, _ = pipeline
    remote.contexts[remote.postings[0]["posting_number"]]["products"][0]["is_gtd_needed"] = SECRET
    operations = Operations(assembly.db, assembly.connections, assembly.orders, data, assembly, None)
    report = operations.diagnose(owner, "ozon", remote.postings[0]["posting_number"])
    assert report["remote_error"]["field"] == "is_gtd_needed"
    assert report["remote_error"]["method"] == GET
    assert SECRET not in json.dumps(report)


@pytest.mark.parametrize(
    "status,text",
    [("cancelled", "отменён"), ("delivering", "передан в доставку"), ("delivered", "доставлен покупателю")],
)
def test_terminal_shipment_has_its_own_comment_without_rescan_advice(pipeline, owner, status, text):
    assembly, _, remote, _ = pipeline
    opened = assembly.open(owner, uuid4(), code=MUFT)["session"]
    remote.details_by_number[opened["posting_number"]]["status"] = status
    assembly.orders.perform(Queue(assembly.db).claim())
    blocked = call(assembly, owner, opened, "activate")
    assert not blocked["ok"] and blocked["session"]["scanned"] == 0
    assert text in blocked["message"] and "другое отправление" in blocked["message"]
    assert not remote.instance_calls
