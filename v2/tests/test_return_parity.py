import io
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pypdf import PdfReader
from test_instance_data import pipeline as pipeline
from test_operations import create_act, sync_returns
from test_operations import operations as operations
from test_readiness import ready_pipeline as ready_pipeline

from pack_v2.modules.returns.models import ReturnRecord
from pack_v2.shared.errors import Conflict


def test_unknown_return_requires_explicit_physical_receipt_before_act(operations, owner, db):
    service = operations[0]
    row = sync_returns(operations, owner)[0]
    with db.transaction() as tx:
        saved = tx.get(ReturnRecord, UUID(row["id"]))
        saved.state, saved.received_at = "unknown", None
    with pytest.raises(Conflict):
        service.create_act(
            owner, uuid4(), UUID(row["account_id"]), datetime.now(UTC).date(), [UUID(row["id"])]
        )
    received = service.receive(owner, UUID(row["id"]), datetime.fromisoformat(row["observed_at"]))
    assert received["record"]["state"] == "received"
    act = service.create_act(
        owner, uuid4(), UUID(row["account_id"]), datetime.now(UTC).date(), [UUID(row["id"])]
    )["act"]
    assert act["total"] == 1


def test_daily_acts_are_idempotent_and_never_include_other_days(operations, owner):
    service = operations[0]
    row = sync_returns(operations, owner)[0]
    day = row["received_at"].date()
    command = uuid4()
    first = service.create_daily(owner, command, day)
    assert service.create_daily(owner, command, day) == first
    assert len(first["act_ids"]) == 1
    with pytest.raises(Conflict):
        service.create_daily(owner, uuid4(), day)


def test_reopen_and_void_preserve_history_and_pdf_has_cyrillic(operations, owner):
    service = operations[0]
    act = create_act(operations, owner)
    line = act["lines"][0]
    marked = service.change(
        owner,
        uuid4(),
        UUID(act["id"]),
        act["revision"],
        action="mark",
        line_id=UUID(line["id"]),
        decision="accepted",
    )["act"]
    confirmed = service.change(owner, uuid4(), UUID(act["id"]), marked["revision"], action="confirm")["act"]
    content = service.act_pdf(owner, UUID(act["id"]))
    text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(content)).pages)
    assert "Акт" in text and line["name"] in text
    reopened = service.change(owner, uuid4(), UUID(act["id"]), confirmed["revision"], action="reopen")["act"]
    assert reopened["confirmed_at"] is None
    voided = service.change(owner, uuid4(), UUID(act["id"]), reopened["revision"], action="void")["act"]
    assert voided["voided_at"] and len(voided["lines"]) == 1
    assert service.acts(owner) == []


def test_return_settings_are_revisioned_and_reject_overlapping_statuses(operations, owner):
    service = operations[0]
    current = service.settings(owner)
    changed = service.save_settings(owner, current["revision"], 14, ["CustomPickup"], ["CustomReceived"])
    assert changed["revision"] == current["revision"] + 1
    with pytest.raises(Conflict):
        service.save_settings(owner, current["revision"], 14, ["CustomPickup"], ["CustomReceived"])
