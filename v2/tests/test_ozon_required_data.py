"""Ozon's negative requirements are evidence, not fabricated exemplar IDs."""

from copy import deepcopy

import pytest
from sqlalchemy import func, select
from test_assembly import call
from test_assembly_opening import refresh
from test_instance_data import KONVERT, MUFT, finish_data, input_data, open_window, state, target
from test_instance_data import pipeline as pipeline  # noqa: F401
from test_readiness import ready_pipeline as ready_pipeline  # noqa: F401
from test_readiness import run_ready
from test_splitting import split_pipeline as split_pipeline  # noqa: F401

from pack_v2.integrations.ozon.instances import GET, POSTING, SET
from pack_v2.integrations.ozon.normalize import REQUIREMENTS
from pack_v2.modules.instance_data.models import InstanceContext, Submission, UnitDetail


def ordinary(flow, *, ready=False):
    remote = flow[2]
    raw = deepcopy(remote.postings[0])
    raw["requirements"] = {"products_requiring_" + name: [] for name in REQUIREMENTS}
    raw["optional"] = {"products_with_possible_mandatory_mark": []}
    raw["product_exemplars"] = {"products": []}
    for item in raw["products"]:
        item.pop("mandatory_mark", None)
    if ready:
        raw.update(status="awaiting_deliver", substatus="awaiting_deliver")
    remote.postings = [raw]
    remote.make_context(raw, cis=False, gtd=False)
    return remote.details_by_number[raw["posting_number"]]


@pytest.mark.parametrize("ready", [False, True])
@pytest.mark.parametrize("continuation", [False, True])
def test_ordinary_opening_reads_only_posting_and_keeps_physical_scans(
    ready_pipeline, owner, db, ready, continuation
):
    assembly, _, remote, _ = ready_pipeline
    ordinary(ready_pipeline, ready=ready)
    if continuation:
        opened, observation = refresh(ready_pipeline, owner)
        assert assembly.continue_opening(observation)
        view = call(assembly, owner, opened, "activate")["session"]
        assert not remote.instance_calls
    else:
        view = open_window(ready_pipeline, owner, MUFT)
        assert [path for path, _, _ in remote.instance_calls] == [POSTING]
    assert view["scanned"] == 1 and view["need"] == 3
    assert view["data"]["can_verify"] and not remote.ship_calls
    assert all(not item["cis"] for item in view["data"]["items"].values())
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(UnitDetail)) == 0
        assert tx.scalar(select(func.count()).select_from(Submission)) == 0
        context = tx.scalar(select(InstanceContext))
        assert ready_pipeline[1]._open(context.encrypted_snapshot)["requirements_only"]
    for _ in range(2):
        result = call(assembly, owner, view, "scan", KONVERT)
        assert result["ok"], result
        view = result["session"]
    result = call(assembly, owner, view, "complete")
    assert result["ok"] and result["session"]["status"] == "preparing", result
    run_ready(ready_pipeline)
    if not ready:
        assert state(ready_pipeline, owner, view)["status"] == "preparing"
        assert len(remote.ship_calls) == 1
        run_ready(ready_pipeline)
    assert state(ready_pipeline, owner, view)["status"] == "ready"
    assert all(path == POSTING for path, _, _ in remote.instance_calls)


@pytest.mark.parametrize(
    "change",
    [
        "missing-required-list",
        "missing-optional",
        "optional-cis",
        "required-gtd",
        "weight",
        "existing-data",
        "malformed-exemplars",
        "partial-exemplars",
        "ready-without-exemplars",
    ],
)
def test_incomplete_positive_or_existing_data_still_reads_native_exemplars(ready_pipeline, owner, change):
    assembly, _, remote, _ = ready_pipeline
    raw = ordinary(ready_pipeline)
    if change == "missing-required-list":
        raw["requirements"].pop("products_requiring_gtd")
    elif change == "missing-optional":
        raw.pop("optional")
    elif change == "optional-cis":
        raw["optional"]["products_with_possible_mandatory_mark"] = [634662543]
    elif change == "required-gtd":
        raw["requirements"]["products_requiring_gtd"] = [634662543]
    elif change == "weight":
        raw["products"][0]["is_weight_needed"] = True
    elif change == "existing-data":
        raw["products"][0]["mandatory_mark"] = ["existing-mark-must-be-reconciled"]
    elif change == "malformed-exemplars":
        raw["product_exemplars"] = "not-an-object"
    elif change == "partial-exemplars":
        raw["product_exemplars"] = {
            "products": [{"sku": raw["products"][0]["sku"], "exemplars": [{"exemplar_id": 42}]}]
        }
    else:
        raw.update(status="awaiting_deliver", substatus="awaiting_deliver")
        raw.pop("product_exemplars")
    opened, observation = refresh(ready_pipeline, owner)
    assert assembly.continue_opening(observation)
    assert [path for path, _, _ in remote.instance_calls] == [GET]
    result = call(assembly, owner, opened, "activate")
    assert result["ok"], result
    if change in ("optional-cis", "required-gtd", "weight"):
        assert not result["session"]["data"]["can_verify"]


def test_unknown_native_flags_never_become_permission_to_finish(ready_pipeline, owner):
    assembly, _, remote, _ = ready_pipeline
    raw = ordinary(ready_pipeline)
    raw["requirements"].pop("products_requiring_gtd")
    for product in remote.contexts[raw["posting_number"]]["products"]:
        product.pop("is_gtd_needed")
    opened, observation = refresh(ready_pipeline, owner)
    assert assembly.continue_opening(observation)
    result = call(assembly, owner, opened, "activate")
    assert not result["ok"] and result["session"]["scanned"] == 0
    assert not result["session"]["data"]["can_verify"]
    assert not remote.ship_calls


def test_cancellation_can_reopen_untracked_order_without_requesting_ids(ready_pipeline, owner):
    assembly, _, remote, _ = ready_pipeline
    ordinary(ready_pipeline)
    first = open_window(ready_pipeline, owner, MUFT)
    assert call(assembly, owner, first, "cancel")["ok"]
    second = open_window(ready_pipeline, owner, MUFT)
    assert second["id"] != first["id"] and second["scanned"] == 1
    assert [path for path, _, _ in remote.instance_calls] == [POSTING, POSTING]


@pytest.mark.parametrize("change", ["requirement", "boxes"])
def test_change_before_ship_blocks_the_write(ready_pipeline, owner, change):
    assembly, _, remote, _ = ready_pipeline
    raw = ordinary(ready_pipeline)
    view = open_window(ready_pipeline, owner, MUFT)
    for _ in range(2):
        view = call(assembly, owner, view, "scan", KONVERT)["session"]
    result = call(assembly, owner, view, "complete")
    assert result["ok"], result
    if change == "requirement":
        raw["requirements"]["products_requiring_gtd"] = [634662543]
    else:
        raw["multi_box_qty"] = 4
    run_ready(ready_pipeline)
    current = state(ready_pipeline, owner, view)
    assert current["status"] != "ready" and current["readiness"]["status"] != "accepted"
    assert not remote.ship_calls


def test_untracked_split_proves_children_and_obtains_real_ids_only_after_split(split_pipeline, owner, db):
    assembly, _, remote, _ = split_pipeline
    ordinary(split_pipeline)
    view = open_window(split_pipeline, owner, MUFT)
    for _ in range(2):
        result = call(assembly, owner, view, "scan", KONVERT)
        assert result["ok"], result
        view = result["session"]
    result = call(assembly, owner, view, "complete")
    assert result["ok"], result
    run_ready(split_pipeline)
    assert all(path == POSTING for path, _, _ in remote.instance_calls)
    assert len(remote.split_calls) == 1 and len(remote.split_calls[0]["packages"]) == 3
    run_ready(split_pipeline)
    current = state(split_pipeline, owner, view)
    assert current["status"] == "ready", current["readiness"]
    assert len(current["readiness"]["children"]) == 3
    with db.transaction() as tx:
        details = list(tx.scalars(select(UnitDetail)))
        assert len(details) == 3
        assert all(int(detail.exemplar_id) >= 10000 for detail in details)
    assert not any(
        path.endswith(("/set", "/validate", "/status", "/update")) for path, _, _ in remote.instance_calls
    )


@pytest.mark.parametrize("required_by", ["flag", "posting", "neither"])
@pytest.mark.parametrize("upper", [2000, 2000.5, "not-a-weight", -1, True])
def test_bounds_are_numeric_when_required_and_ignored_otherwise(ready_pipeline, owner, required_by, upper):
    assembly, _, remote, _ = ready_pipeline
    raw = ordinary(ready_pipeline)
    # Force native discovery independently of whether weight is required.
    raw["requirements"].pop("products_requiring_imei")
    product = remote.contexts[raw["posting_number"]]["products"][0]
    product.update(weight_min=1.25, weight_max=upper)
    if required_by == "flag":
        product["is_weight_needed"] = True
    elif required_by == "posting":
        raw["requirements"]["products_requiring_weight"] = [product["product_id"]]
    opened, observation = refresh(ready_pipeline, owner)
    assert assembly.continue_opening(observation)
    result = call(assembly, owner, opened, "activate")
    valid = required_by == "neither" or type(upper) in (int, float) and upper >= 1.25
    assert result["ok"] is valid, result
    if not valid:
        assert "вес" in result["message"].lower()
        assert result["session"]["scanned"] == 0


def test_prior_native_bindings_cannot_be_erased_by_empty_posting_requirements(ready_pipeline, owner):
    assembly, _, remote, _ = ready_pipeline
    first = open_window(ready_pipeline, owner, MUFT)
    assert call(assembly, owner, first, "cancel")["ok"]
    ordinary(ready_pipeline)
    remote.instance_calls.clear()
    second = open_window(ready_pipeline, owner, MUFT)
    assert [path for path, _, _ in remote.instance_calls] == [POSTING, GET]
    assert not second["data"]["can_verify"]


def test_new_requirement_in_split_child_is_not_silently_accepted(split_pipeline, owner, db):
    assembly, _, remote, _ = split_pipeline
    ordinary(split_pipeline)
    view = open_window(split_pipeline, owner, MUFT)
    for _ in range(2):
        view = call(assembly, owner, view, "scan", KONVERT)["session"]
    assert call(assembly, owner, view, "complete")["ok"]
    run_ready(split_pipeline)
    remote.contexts[remote.split_children[0]]["products"][0]["is_gtd_needed"] = True
    run_ready(split_pipeline)
    current = state(split_pipeline, owner, view)
    assert current["status"] != "ready" and not current["readiness"]["children"]
    assert len(remote.split_calls) == 1
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(UnitDetail)) == 0


@pytest.mark.parametrize("entered", ["1500.25", "1500,25"])
def test_decimal_weight_is_submitted_with_the_full_marking_and_gtd_packet(pipeline, owner, entered):
    from uuid import UUID

    assembly, _, remote, _ = pipeline
    number = remote.postings[0]["posting_number"]
    product = next(p for p in remote.contexts[number]["products"] if p["product_id"] == 634662543)
    product.update(is_weight_needed=True, weight_min=1000.5, weight_max=2000.5)
    view = input_data(pipeline, owner)
    assert not view["data"]["can_verify"]
    result = call(assembly, owner, view, "extra", UUID(target(view)), "weight", entered)
    assert result["ok"], result
    view = finish_data(pipeline, owner, result["session"])
    assert view["data"]["can_verify"], view
    request = next(payload for path, payload, _ in remote.instance_calls if path == SET)
    unit = next(p for p in request["products"] if p["product_id"] == 634662543)["exemplars"][0]
    assert unit["weight"] == 1500.25 and unit["gtd"] and unit["marks"]
