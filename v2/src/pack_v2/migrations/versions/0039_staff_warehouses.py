"""Account-qualified warehouse permissions and partner warehouse directory."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0039_staff_warehouses"
down_revision = "0038_sync_streams"
branch_labels = depends_on = None
SCHEMA = "pack_v2"
USER = "NULLIF(current_setting('pack_v2.warehouse_user', true), '')::uuid"
VISIBLE = "SELECT id FROM pack_v2.shipments"
ORDERS = "SELECT order_id FROM pack_v2.shipments"
BY_SHIPMENT = """assembly_sessions assembly_units assembly_dispatches instance_contexts
instance_submissions unit_details marking_assignments order_operations packages
shipment_completions shipment_items shipment_labels shipment_refs shipment_relations""".split()
RULES = {
    "shipments": f"""(SELECT warehouse_ids FROM pack_v2.users WHERE id={USER})
       ? (account_id::text || ':id:' || NULLIF(warehouse_id,''))""",
    **{name: f"shipment_id IN ({VISIBLE})" for name in BY_SHIPMENT},
    "orders": f"id IN ({ORDERS})",
    "order_lines": f"order_id IN ({ORDERS})",
    "order_refs": f"order_id IN ({ORDERS})",
    "order_units": f"order_id IN ({ORDERS})",
    "package_refs": "package_id IN (SELECT id FROM pack_v2.packages)",
    "assembly_lines": "session_id IN (SELECT id FROM pack_v2.assembly_sessions)",
    "assembly_commands": "session_id IS NULL OR session_id IN (SELECT id FROM pack_v2.assembly_sessions)",
    "shipment_units": f"shipment_id IN ({VISIBLE})",
    "package_contents": f"shipment_id IN ({VISIBLE})",
    "packing_layouts": f"shipment_id IN ({VISIBLE})",
    "return_records": f"shipment_id IN ({VISIBLE})",
    "return_acts": """cardinality(member_ids)>0 AND NOT EXISTS (
         SELECT FROM unnest(member_ids) AS member(id)
         WHERE NOT EXISTS (SELECT FROM pack_v2.return_records r WHERE r.id=member.id))""",
    "return_act_lines": "act_id IN (SELECT id FROM pack_v2.return_acts)",
    "return_releases": "act_id IN (SELECT id FROM pack_v2.return_acts)",
    "return_commands": "act_id IS NULL OR act_id IN (SELECT id FROM pack_v2.return_acts)",
    **{
        table: """(account_id,number) IN (SELECT account_id,value FROM pack_v2.shipment_refs
        WHERE kind='posting_number' AND authoritative)"""
        for table in ("reconciliation_postings", "reconciliation_lines", "reconciliation_marks")
    },
    "reconciliation_statements": "false",
}


def upgrade():
    op.add_column("users", sa.Column("warehouse_ids", JSONB()), schema=SCHEMA)
    op.create_table(
        "market_warehouses",
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("pack_v2.marketplace_accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("warehouse_id", sa.String(256), primary_key=True),
        sa.Column("name", sa.String(500), nullable=False),
        sa.Column("campaigns", JSONB(), nullable=False),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    op.add_column(
        "return_acts",
        sa.Column("member_ids", sa.ARRAY(sa.Uuid()), nullable=False, server_default="{}"),
        schema=SCHEMA,
    )
    op.execute("""UPDATE pack_v2.return_acts a SET member_ids=ARRAY(
        SELECT DISTINCT return_id FROM pack_v2.return_act_lines WHERE act_id=a.id)""")
    op.create_table(
        "return_act_counters",
        sa.Column("account_id", sa.Uuid(), primary_key=True),
        sa.Column("received_day", sa.Date(), primary_key=True),
        sa.Column("last_number", sa.Integer(), nullable=False),
        schema=SCHEMA,
    )
    op.execute("""INSERT INTO pack_v2.return_act_counters SELECT account_id,received_day,max(sequence)
                  FROM pack_v2.return_acts GROUP BY account_id,received_day""")
    for table, rule in RULES.items():
        condition = f"({USER} IS NULL OR ({rule}))"
        op.execute(
            f"CREATE POLICY employee_warehouses ON pack_v2.{table} AS RESTRICTIVE USING {condition} WITH CHECK {condition}"
        )


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT FROM pack_v2.users WHERE warehouse_ids IS NOT NULL)")
    ):
        raise RuntimeError("Сначала проверьте ограничения доступа к складам")
    for table in reversed(RULES):
        op.execute(f"DROP POLICY employee_warehouses ON pack_v2.{table}")
    op.drop_table("return_act_counters", schema=SCHEMA)
    op.drop_column("return_acts", "member_ids", schema=SCHEMA)
    op.drop_table("market_warehouses", schema=SCHEMA)
    op.drop_column("users", "warehouse_ids", schema=SCHEMA)
