"""Manual Ozon reconciliation

Revision ID: 0036_reconciliation
Revises: 0035_staff_accounts
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0036_reconciliation"
down_revision = "0035_staff_accounts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reconciliation_postings",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(length=256), nullable=False),
        sa.Column("state", sa.String(length=40), nullable=False),
        sa.Column("source_status", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_on", sa.Date(), nullable=True),
        sa.Column("products", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["pack_v2.marketplace_accounts.id"],
            name=op.f("fk_reconciliation_postings_account_id_marketplace_accounts"),
        ),
        sa.PrimaryKeyConstraint("account_id", "number", name=op.f("pk_reconciliation_postings")),
        schema="pack_v2",
    )
    op.create_table(
        "reconciliation_statements",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(length=64), nullable=False),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("since", sa.Date(), nullable=False),
        sa.Column("until", sa.Date(), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("postings", sa.Integer(), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["pack_v2.marketplace_accounts.id"],
            name=op.f("fk_reconciliation_statements_account_id_marketplace_accounts"),
        ),
        sa.PrimaryKeyConstraint("account_id", "number", name=op.f("pk_reconciliation_statements")),
        schema="pack_v2",
    )
    op.create_table(
        "reconciliation_syncs",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("credential_revision", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pages", sa.Integer(), server_default="0", nullable=False),
        sa.Column("items", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("since <= until", name=op.f("ck_reconciliation_syncs_period")),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["pack_v2.marketplace_accounts.id"],
            name=op.f("fk_reconciliation_syncs_account_id_marketplace_accounts"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["pack_v2.jobs.id"], name=op.f("fk_reconciliation_syncs_job_id_jobs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reconciliation_syncs")),
        sa.UniqueConstraint("job_id", name=op.f("uq_reconciliation_syncs_job_id")),
        schema="pack_v2",
    )
    op.create_index(
        "ix_reconciliation_history",
        "reconciliation_syncs",
        ["account_id", "created_at"],
        unique=False,
        schema="pack_v2",
    )
    op.create_index(
        "uq_reconciliation_active",
        "reconciliation_syncs",
        ["account_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','running','retrying')"),
    )
    op.create_table(
        "reconciliation_lines",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(length=256), nullable=False),
        sa.Column("sku", sa.String(length=64), nullable=False),
        sa.Column("statement", sa.String(length=64), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("article", sa.Text(), nullable=False),
        sa.Column("barcode", sa.Text(), nullable=False),
        sa.Column("sent_on", sa.Date(), nullable=False),
        sa.Column("sold", sa.Integer(), nullable=False),
        sa.Column("returned", sa.Integer(), nullable=False),
        sa.Column("version", sa.Uuid(), nullable=False),
        sa.Column("sale_label", sa.String(length=60), nullable=True),
        sa.Column("sale_color", sa.String(length=5), nullable=True),
        sa.Column("return_label", sa.String(length=60), nullable=True),
        sa.Column("return_color", sa.String(length=5), nullable=True),
        sa.UniqueConstraint("version", name=op.f("uq_reconciliation_lines_version")),
        sa.CheckConstraint(
            "sold >= 0 AND returned >= 0 AND (sold > 0 OR returned > 0)",
            name=op.f("ck_reconciliation_lines_amounts"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "statement"],
            ["pack_v2.reconciliation_statements.account_id", "pack_v2.reconciliation_statements.number"],
            name=op.f("fk_reconciliation_lines_account_id_statement_reconciliation_statements"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "account_id", "number", "sku", "statement", name=op.f("pk_reconciliation_lines")
        ),
        schema="pack_v2",
    )
    op.create_index(
        "ix_reconciliation_statement",
        "reconciliation_lines",
        ["account_id", "statement"],
        unique=False,
        schema="pack_v2",
    )

    employee = "NULLIF(current_setting('pack_v2.employee', true), '')::uuid"
    allowed = f"({employee} IS NULL OR account_id IN (SELECT account_id FROM pack_v2.user_accounts WHERE user_id = {employee}))"
    for table in (
        "reconciliation_syncs",
        "reconciliation_postings",
        "reconciliation_statements",
        "reconciliation_lines",
    ):
        op.execute(f"ALTER TABLE pack_v2.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE pack_v2.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY employee_accounts ON pack_v2.{table} USING {allowed} WITH CHECK {allowed}")


def downgrade():
    for table in ("reconciliation_postings", "reconciliation_statements", "reconciliation_syncs"):
        if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT FROM pack_v2.{table})")):
            raise RuntimeError("Reconciliation history exists. Downgrade would discard manual imports.")

    op.drop_index("ix_reconciliation_statement", table_name="reconciliation_lines", schema="pack_v2")
    op.drop_table("reconciliation_lines", schema="pack_v2")
    op.drop_index(
        "uq_reconciliation_active",
        table_name="reconciliation_syncs",
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','running','retrying')"),
    )
    op.drop_index("ix_reconciliation_history", table_name="reconciliation_syncs", schema="pack_v2")
    op.drop_table("reconciliation_syncs", schema="pack_v2")
    op.drop_table("reconciliation_statements", schema="pack_v2")
    op.drop_table("reconciliation_postings", schema="pack_v2")
