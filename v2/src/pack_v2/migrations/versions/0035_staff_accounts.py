"""Separate marking privileges and scope warehouse data to assigned accounts."""

import sqlalchemy as sa
from alembic import op

revision = "0035_staff_accounts"
down_revision = "0034_wildberries_edbs"
branch_labels = depends_on = None
SCHEMA = "pack_v2"
OLD = "'pack','orders','returns','products','reports','logs','stickers','economics','economics_edit'"
NEW = OLD + ",'mark_reveal','mark_reprint'"
DIRECT = """
account_checks account_secrets assembly_dispatches assembly_sessions assembly_units
catalog_syncs instance_contexts instance_submissions marking_assignments offer_refs offers
order_lines order_operations order_refs order_syncs orders package_refs packages
return_act_lines return_acts return_records return_releases return_syncs shipment_completions
shipment_items shipment_labels shipment_refs shipment_relations shipments unit_details
""".split()

# Children lacking their own account key inherit their parent's row policy.
LINKS = {
    "assembly_lines": ("session_id", "assembly_sessions"),
    "offer_codes": ("offer_id", "offers"),
    "order_units": ("order_id", "orders"),
    "packing_layouts": ("shipment_id", "shipments"),
    "shipment_units": ("shipment_id", "shipments"),
    "package_contents": ("shipment_id", "shipments"),
    "return_commands": ("act_id", "return_acts"),
    "marking_transmissions": ("assignment_id", "marking_assignments"),
    "product_codes": ("product_id", "products"),
}
EMPLOYEE = "NULLIF(current_setting('pack_v2.employee', true), '')::uuid"


def permissions(values):
    name = op.f("ck_user_sections_section")
    op.drop_constraint(name, "user_sections", schema=SCHEMA, type_="check")
    op.create_check_constraint(name, "user_sections", f"section IN ({values})", schema=SCHEMA)


def policies():
    allowed = f"(SELECT account_id FROM pack_v2.user_accounts WHERE user_id = {EMPLOYEE})"
    return {
        **{name: f"account_id IN {allowed}" for name in DIRECT},
        "marketplace_accounts": f"id IN {allowed}",
        **{name: f"{col} IN (SELECT id FROM pack_v2.{parent})" for name, (col, parent) in LINKS.items()},
        "assembly_commands": "session_id IS NULL OR session_id IN (SELECT id FROM pack_v2.assembly_sessions)",
        "products": """id IN (SELECT product_id FROM pack_v2.offers UNION
                       SELECT component_id FROM pack_v2.product_components)""",
        "product_components": "product_id IN (SELECT product_id FROM pack_v2.offers)",
    }


def upgrade():
    permissions(NEW)
    op.add_column(
        "users",
        sa.Column("all_accounts", sa.Boolean(), nullable=False, server_default=sa.true()),
        schema=SCHEMA,
    )
    op.create_table(
        "user_accounts",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("pack_v2.users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("pack_v2.marketplace_accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        schema=SCHEMA,
    )
    for table, rule in policies().items():
        op.execute(f"ALTER TABLE pack_v2.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE pack_v2.{table} FORCE ROW LEVEL SECURITY")
        condition = f"({EMPLOYEE} IS NULL OR ({rule}))"
        op.execute(
            f"CREATE POLICY employee_accounts ON pack_v2.{table} USING {condition} WITH CHECK {condition}"
        )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM pack_v2.users WHERE NOT all_accounts)")):
        raise RuntimeError("Откат откроет скрытые кабинеты. Сначала проверьте права сотрудников")
    for table in reversed(policies()):
        op.execute(f"DROP POLICY employee_accounts ON pack_v2.{table}")
        op.execute(f"ALTER TABLE pack_v2.{table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE pack_v2.{table} DISABLE ROW LEVEL SECURITY")
    op.drop_table("user_accounts", schema=SCHEMA)
    op.drop_column("users", "all_accounts", schema=SCHEMA)
    op.execute("DELETE FROM pack_v2.user_sections WHERE section IN ('mark_reveal','mark_reprint')")
    permissions(OLD)
