"""Add eDBS delivery details, mutation evidence and internal sticker printing."""

import sqlalchemy as sa
from alembic import op

revision = "0034_wildberries_edbs"
down_revision = "0033_economics_blocks"
branch_labels = None
depends_on = None

SCHEMA = "pack_v2"
PRINT_KINDS = (
    "'ozon:label','yandex:label','avito:label','marking:duplicate','pack:sheet','returns:sheet','returns:act'"
)
ACTIONS = "'ready','dispatch','labels','reset'"


def constraints(print_kinds, actions, *, upgrading):
    for table, name, check in (
        ("print_jobs", "ck_print_jobs_kind", f"kind IN ({print_kinds})"),
        ("order_operations", "ck_order_operations_action", f"action IN ({actions})"),
    ):
        previous = "ck_order_operations_" + name if upgrading and table == "order_operations" else name
        replacement = "ck_order_operations_" + name if not upgrading and table == "order_operations" else name
        op.drop_constraint(op.f(previous), table, schema=SCHEMA, type_="check")
        op.create_check_constraint(op.f(replacement), table, check, schema=SCHEMA)


def upgrade():
    op.add_column("shipments", sa.Column("encrypted_delivery", sa.LargeBinary()), schema=SCHEMA)
    op.add_column("order_operations", sa.Column("encrypted_confirmation", sa.LargeBinary()), schema=SCHEMA)
    op.add_column(
        "instance_submissions", sa.Column("customs_started_at", sa.DateTime(timezone=True)), schema=SCHEMA
    )
    constraints(PRINT_KINDS + ",'wildberries:label'", ACTIONS + ",'receive','reject'", upgrading=True)
    op.execute("""
        UPDATE pack_v2.print_settings SET profiles = profiles ||
        '[{"kind":"wildberries:label","size":"58x40","printer":"","orientation":"","width": 58,"height": 40,"gap": 0,"x": 0,"y": 0}]'::jsonb
        WHERE NOT profiles @> '[{"kind":"wildberries:label"}]'::jsonb
    """)


def downgrade():
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM pack_v2.marketplace_accounts WHERE marketplace = 'wildberries')"
        )
    ):
        raise RuntimeError("Кабинеты Wildberries требуют схему 0034_wildberries_edbs")
    constraints(PRINT_KINDS, ACTIONS, upgrading=False)
    op.execute("""
        UPDATE pack_v2.print_settings
        SET profiles = (SELECT jsonb_agg(profile)
                        FROM jsonb_array_elements(profiles) AS profile
                        WHERE profile->>'kind' <> 'wildberries:label')
        WHERE profiles @> '[{"kind":"wildberries:label"}]'::jsonb
    """)
    op.drop_column("instance_submissions", "customs_started_at", schema=SCHEMA)
    op.drop_column("order_operations", "encrypted_confirmation", schema=SCHEMA)
    op.drop_column("shipments", "encrypted_delivery", schema=SCHEMA)
