"""Coordinate local graph edits with multi-query assembly snapshots."""

from sqlalchemy import text

KEY = 721047230


def lock(tx, *, shared=False):
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    tx.execute(text(f"SELECT {function}({KEY})"))
