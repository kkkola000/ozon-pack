"""warehouse products and frozen compositions

Revision ID: 0016_catalog_workspace
Revises: 0015_returns_reports
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016_catalog_workspace"
down_revision = "0015_returns_reports"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "catalog_commands",
        sa.Column("command_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("outcome", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["pack_v2.users.id"], name=op.f("fk_catalog_commands_actor_id_users")
        ),
        sa.PrimaryKeyConstraint("command_id", name=op.f("pk_catalog_commands")),
        schema="pack_v2",
    )
    op.create_index(
        op.f("ix_catalog_commands_actor_id"), "catalog_commands", ["actor_id"], unique=False, schema="pack_v2"
    )
    op.create_table(
        "catalog_link_skips",
        sa.Column("article", sa.String(length=256), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["pack_v2.users.id"], name=op.f("fk_catalog_link_skips_actor_id_users")
        ),
        sa.PrimaryKeyConstraint("article", name=op.f("pk_catalog_link_skips")),
        schema="pack_v2",
    )
    op.add_column(
        "assembly_lines",
        sa.Column("recipe", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        schema="pack_v2",
    )
    op.add_column(
        "assembly_units",
        sa.Column(
            "scan_progress", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False
        ),
        schema="pack_v2",
    )
    op.add_column(
        "product_components",
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        schema="pack_v2",
    )
    op.add_column("products", sa.Column("main_offer_id", sa.Uuid(), nullable=True), schema="pack_v2")
    op.add_column(
        "products",
        sa.Column("use_source_name", sa.Boolean(), server_default="false", nullable=False),
        schema="pack_v2",
    )
    op.add_column(
        "products",
        sa.Column("use_source_article", sa.Boolean(), server_default="false", nullable=False),
        schema="pack_v2",
    )
    op.add_column(
        "products",
        sa.Column("composition_kind", sa.String(length=16), server_default="ordinary", nullable=False),
        schema="pack_v2",
    )
    op.add_column(
        "products",
        sa.Column("composition_active", sa.Boolean(), server_default="false", nullable=False),
        schema="pack_v2",
    )
    op.add_column("products", sa.Column("merged_into_id", sa.Uuid(), nullable=True), schema="pack_v2")
    op.create_index(
        op.f("ix_products_merged_into_id"), "products", ["merged_into_id"], unique=False, schema="pack_v2"
    )
    op.create_foreign_key(
        op.f("fk_products_merged_into_id_products"),
        "products",
        "products",
        ["merged_into_id"],
        ["id"],
        source_schema="pack_v2",
        referent_schema="pack_v2",
    )
    op.create_foreign_key(
        "fk_products_main_offer_id_offers",
        "products",
        "offers",
        ["main_offer_id"],
        ["id"],
        source_schema="pack_v2",
        referent_schema="pack_v2",
        use_alter=True,
    )

    op.create_check_constraint(
        op.f("ck_products_composition_kind"),
        "products",
        "composition_kind IN ('ordinary','set','kit')",
        schema="pack_v2",
    )
    op.create_check_constraint(op.f("ck_products_revision"), "products", "revision >= 0", schema="pack_v2")


def downgrade():
    count = op.get_bind().scalar(
        sa.text(
            "SELECT (SELECT count(*) FROM pack_v2.catalog_commands) + (SELECT count(*) FROM pack_v2.assembly_lines WHERE recipe != '{}'::jsonb)"
        )
    )
    if count:
        raise RuntimeError(
            "Откат удалит историю редактирования или составы сборки. Сначала сохраните данные отдельным переносом"
        )
    op.drop_constraint(op.f("ck_products_revision"), "products", schema="pack_v2", type_="check")
    op.drop_constraint(op.f("ck_products_composition_kind"), "products", schema="pack_v2", type_="check")
    op.drop_constraint("fk_products_main_offer_id_offers", "products", schema="pack_v2", type_="foreignkey")
    op.drop_constraint(
        op.f("fk_products_merged_into_id_products"), "products", schema="pack_v2", type_="foreignkey"
    )
    op.drop_index(op.f("ix_products_merged_into_id"), table_name="products", schema="pack_v2")
    op.drop_column("products", "merged_into_id", schema="pack_v2")
    op.drop_column("products", "composition_active", schema="pack_v2")
    op.drop_column("products", "composition_kind", schema="pack_v2")
    op.drop_column("products", "use_source_article", schema="pack_v2")
    op.drop_column("products", "use_source_name", schema="pack_v2")
    op.drop_column("products", "main_offer_id", schema="pack_v2")
    op.drop_column("product_components", "position", schema="pack_v2")
    op.drop_column("assembly_units", "scan_progress", schema="pack_v2")
    op.drop_column("assembly_lines", "recipe", schema="pack_v2")
    op.drop_table("catalog_link_skips", schema="pack_v2")
    op.drop_index(op.f("ix_catalog_commands_actor_id"), table_name="catalog_commands", schema="pack_v2")
    op.drop_table("catalog_commands", schema="pack_v2")
