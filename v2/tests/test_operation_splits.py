import pytest
from test_assembly import call
from test_instance_data import pipeline as pipeline
from test_instance_data import state
from test_readiness import complete, run_ready
from test_readiness import ready_pipeline as ready_pipeline
from test_splitting import split_pipeline as split_pipeline

from pack_v2.infrastructure.jobs import Queue
from pack_v2.modules.reports.public import Reports


@pytest.mark.parametrize("cancelled", [False, True])
def test_split_reports_only_children_and_never_cancelled_work(split_pipeline, owner, client, db, cancelled):
    assembly = split_pipeline[0]
    reports = Reports(db, assembly.connections, assembly, assembly.orders, client.app.state.identity)
    assembly.on_complete = assembly.readiness.on_complete = reports.capture
    view = complete(split_pipeline, owner)
    run_ready(split_pipeline)
    if cancelled:
        view = state(split_pipeline, owner, view)
        assert call(assembly, owner, view, "cancel")["ok"]
    run_ready(split_pipeline)
    result = reports.listing(owner)
    assert result["total"] == (0 if cancelled else 3)
    assert sum(row["quantity"] for row in result["items"]) == (0 if cancelled else 3)
    # A later backfill may not turn cancelled child proofs into shipment facts.
    reports.schedule()
    job = Queue(db).claim(120)
    assert job.kind == "reports.backfill"
    reports.perform(job)
    assert reports.listing(owner)["total"] == (0 if cancelled else 3)
