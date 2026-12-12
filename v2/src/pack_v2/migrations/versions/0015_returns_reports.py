"""returns acts and completed assembly reports

Revision ID: 0015_returns_reports
Revises: 0014_yandex_fulfillment
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_returns_reports"
down_revision = "0014_yandex_fulfillment"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_audit_events_timeline", "audit_events", ["created_at", "id"], schema="pack_v2")
    op.create_index("ix_audit_events_kind", "audit_events", ["kind", "created_at"], schema="pack_v2")
    op.create_table(
        "report_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cutoff", sa.String(length=5), server_default="18:00", nullable=False),
        sa.Column("revision", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint(
            "cutoff ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'", name=op.f("ck_report_settings_cutoff")
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_report_settings_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_report_settings")),
        schema="pack_v2",
    )
    op.create_table(
        "return_acts",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("received_day", sa.Date(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("confirmed_by", sa.Uuid(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("sequence > 0 AND revision >= 0", name=op.f("ck_return_acts_revision")),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["pack_v2.marketplace_accounts.id"],
            name=op.f("fk_return_acts_account_id_marketplace_accounts"),
        ),
        sa.ForeignKeyConstraint(
            ["confirmed_by"], ["pack_v2.users.id"], name=op.f("fk_return_acts_confirmed_by_users")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["pack_v2.users.id"], name=op.f("fk_return_acts_created_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_return_acts")),
        sa.UniqueConstraint("account_id", "id", name=op.f("uq_return_acts_account_id_id")),
        sa.UniqueConstraint(
            "account_id",
            "received_day",
            "sequence",
            name=op.f("uq_return_acts_account_id_received_day_sequence"),
        ),
        schema="pack_v2",
    )
    op.create_table(
        "return_syncs",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("credential_revision", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pages", sa.Integer(), server_default="0", nullable=False),
        sa.Column("items", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued','running','retrying','succeeded','failed','stale')",
            name=op.f("ck_return_syncs_status"),
        ),
        sa.CheckConstraint(
            "pages >= 0 AND items >= 0 AND credential_revision >= 0", name=op.f("ck_return_syncs_progress")
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["pack_v2.marketplace_accounts.id"],
            name=op.f("fk_return_syncs_account_id_marketplace_accounts"),
        ),
        sa.ForeignKeyConstraint(["job_id"], ["pack_v2.jobs.id"], name=op.f("fk_return_syncs_job_id_jobs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_return_syncs")),
        sa.UniqueConstraint("account_id", "id", name=op.f("uq_return_syncs_account_id_id")),
        sa.UniqueConstraint("job_id", name=op.f("uq_return_syncs_job_id")),
        schema="pack_v2",
    )
    op.create_index(
        "uq_return_syncs_active",
        "return_syncs",
        ["account_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','running','retrying')"),
    )
    op.create_table(
        "return_commands",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("command_id", sa.Uuid(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("act_id", sa.Uuid(), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["act_id"], ["pack_v2.return_acts.id"], name=op.f("fk_return_commands_act_id_return_acts")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["pack_v2.users.id"], name=op.f("fk_return_commands_user_id_users")
        ),
        sa.PrimaryKeyConstraint("user_id", "command_id", name=op.f("pk_return_commands")),
        schema="pack_v2",
    )
    op.create_table(
        "return_releases",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("act_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("bindings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','applied','failed')", name=op.f("ck_return_releases_status")
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "act_id"],
            ["pack_v2.return_acts.account_id", "pack_v2.return_acts.id"],
            name=op.f("fk_return_releases_account_id_act_id_return_acts"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "order_id"],
            ["pack_v2.orders.account_id", "pack_v2.orders.id"],
            name=op.f("fk_return_releases_account_id_order_id_orders"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["pack_v2.users.id"], name=op.f("fk_return_releases_actor_id_users")
        ),
        sa.ForeignKeyConstraint(["job_id"], ["pack_v2.jobs.id"], name=op.f("fk_return_releases_job_id_jobs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_return_releases")),
        sa.UniqueConstraint("act_id", "order_id", name=op.f("uq_return_releases_act_id_order_id")),
        sa.UniqueConstraint("job_id", name=op.f("uq_return_releases_job_id")),
        schema="pack_v2",
    )
    op.create_table(
        "return_records",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("external_id", sa.String(length=256), nullable=False),
        sa.Column("posting_number", sa.String(length=256), nullable=True),
        sa.Column("external_order_id", sa.String(length=256), nullable=True),
        sa.Column("order_number", sa.String(length=256), nullable=True),
        sa.Column("campaign_id", sa.String(length=32), nullable=True),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("shipment_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("source_status", sa.String(length=100), nullable=False),
        sa.Column("status_label", sa.String(length=200), nullable=False),
        sa.Column("items", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("barcodes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("place", sa.String(length=500), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("pickup_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("act_id", sa.Uuid(), nullable=True),
        sa.Column("last_run_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "state IN ('pickup','received','transit','unknown','closed')",
            name=op.f("ck_return_records_state"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "act_id"],
            ["pack_v2.return_acts.account_id", "pack_v2.return_acts.id"],
            name=op.f("fk_return_records_account_id_act_id_return_acts"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "last_run_id"],
            ["pack_v2.return_syncs.account_id", "pack_v2.return_syncs.id"],
            name=op.f("fk_return_records_account_id_last_run_id_return_syncs"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "order_id"],
            ["pack_v2.orders.account_id", "pack_v2.orders.id"],
            name=op.f("fk_return_records_account_id_order_id_orders"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "shipment_id"],
            ["pack_v2.shipments.account_id", "pack_v2.shipments.id"],
            name=op.f("fk_return_records_account_id_shipment_id_shipments"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["pack_v2.marketplace_accounts.id"],
            name=op.f("fk_return_records_account_id_marketplace_accounts"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_return_records")),
        sa.UniqueConstraint(
            "account_id", "external_id", name=op.f("uq_return_records_account_id_external_id")
        ),
        sa.UniqueConstraint("account_id", "id", name=op.f("uq_return_records_account_id_id")),
        schema="pack_v2",
    )
    op.create_index(
        "ix_return_records_queue",
        "return_records",
        ["account_id", "state", "received_at"],
        unique=False,
        schema="pack_v2",
    )
    op.create_table(
        "return_act_lines",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("act_id", sa.Uuid(), nullable=False),
        sa.Column("return_id", sa.Uuid(), nullable=False),
        sa.Column("source_line_id", sa.String(length=200), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("article", sa.String(length=256), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("scanned", sa.Integer(), server_default="0", nullable=False),
        sa.Column("decision", sa.String(length=20), server_default="", nullable=False),
        sa.Column("note", sa.String(length=2000), server_default="", nullable=False),
        sa.Column("marked_by", sa.Uuid(), nullable=True),
        sa.Column("marked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("references", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("posting_number", sa.String(length=256), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "decision IN ('','accepted','rejected')", name=op.f("ck_return_act_lines_decision")
        ),
        sa.CheckConstraint(
            "quantity > 0 AND scanned >= 0 AND scanned <= quantity", name=op.f("ck_return_act_lines_quantity")
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "act_id"],
            ["pack_v2.return_acts.account_id", "pack_v2.return_acts.id"],
            name=op.f("fk_return_act_lines_account_id_act_id_return_acts"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "return_id"],
            ["pack_v2.return_records.account_id", "pack_v2.return_records.id"],
            name=op.f("fk_return_act_lines_account_id_return_id_return_records"),
        ),
        sa.ForeignKeyConstraint(
            ["marked_by"], ["pack_v2.users.id"], name=op.f("fk_return_act_lines_marked_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_return_act_lines")),
        sa.UniqueConstraint(
            "return_id", "source_line_id", name=op.f("uq_return_act_lines_return_id_source_line_id")
        ),
        schema="pack_v2",
    )
    op.create_table(
        "shipment_completions",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("shipment_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("report_day", sa.Date(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("posting_number", sa.String(length=256), nullable=False),
        sa.Column("account_title", sa.String(length=160), nullable=False),
        sa.Column("marketplace", sa.String(length=20), nullable=False),
        sa.Column("warehouse", sa.String(length=500), nullable=True),
        sa.Column("items", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id", "order_id"],
            ["pack_v2.orders.account_id", "pack_v2.orders.id"],
            name=op.f("fk_shipment_completions_account_id_order_id_orders"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "shipment_id"],
            ["pack_v2.shipments.account_id", "pack_v2.shipments.id"],
            name=op.f("fk_shipment_completions_account_id_shipment_id_shipments"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["pack_v2.users.id"], name=op.f("fk_shipment_completions_actor_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["pack_v2.assembly_sessions.id"],
            name=op.f("fk_shipment_completions_session_id_assembly_sessions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shipment_completions")),
        sa.UniqueConstraint("session_id", name=op.f("uq_shipment_completions_session_id")),
        schema="pack_v2",
    )
    op.create_index(
        "ix_shipment_completions_day_account",
        "shipment_completions",
        ["report_day", "account_id"],
        unique=False,
        schema="pack_v2",
    )
    op.create_index(
        op.f("ix_shipment_completions_report_day"),
        "shipment_completions",
        ["report_day"],
        unique=False,
        schema="pack_v2",
    )


def downgrade():
    op.drop_index("ix_audit_events_kind", table_name="audit_events", schema="pack_v2")
    op.drop_index("ix_audit_events_timeline", table_name="audit_events", schema="pack_v2")
    op.drop_index(
        op.f("ix_shipment_completions_report_day"), table_name="shipment_completions", schema="pack_v2"
    )
    op.drop_index("ix_shipment_completions_day_account", table_name="shipment_completions", schema="pack_v2")
    op.drop_table("shipment_completions", schema="pack_v2")
    op.drop_table("return_act_lines", schema="pack_v2")
    op.drop_index("ix_return_records_queue", table_name="return_records", schema="pack_v2")
    op.drop_table("return_records", schema="pack_v2")
    op.drop_table("return_releases", schema="pack_v2")
    op.drop_table("return_commands", schema="pack_v2")
    op.drop_index(
        "uq_return_syncs_active",
        table_name="return_syncs",
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','running','retrying')"),
    )
    op.drop_table("return_syncs", schema="pack_v2")
    op.drop_table("return_acts", schema="pack_v2")
    op.drop_table("report_settings", schema="pack_v2")
