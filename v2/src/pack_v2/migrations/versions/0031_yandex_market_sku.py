"""Allow multiple seller offers to refer to one Yandex Market card."""

import sqlalchemy as sa
from alembic import op

revision = "0031_yandex_market_sku"
down_revision = "0030_return_act_lines"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "UPDATE pack_v2.offer_refs AS ref SET kind = 'market_sku' "
        "FROM pack_v2.marketplace_accounts AS account "
        "WHERE ref.account_id = account.id AND account.marketplace = 'yandex' AND ref.kind = 'sku'"
    )
    op.drop_constraint("uq_offer_refs_account_id_kind_value", "offer_refs", schema="pack_v2", type_="unique")
    op.create_index(
        "uq_offer_refs_identity",
        "offer_refs",
        ["account_id", "kind", "value"],
        schema="pack_v2",
        unique=True,
        postgresql_where=sa.text("kind <> 'market_sku'"),
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM pack_v2.offer_refs WHERE kind IN ('sku', 'market_sku') "
            "GROUP BY account_id, value HAVING count(*) > 1)"
        )
    ):
        raise RuntimeError("Shared Market SKU mappings exist; retain schema 0031_yandex_market_sku")
    op.execute("UPDATE pack_v2.offer_refs SET kind = 'sku' WHERE kind = 'market_sku'")
    op.drop_index("uq_offer_refs_identity", table_name="offer_refs", schema="pack_v2")
    op.create_unique_constraint(
        "uq_offer_refs_account_id_kind_value", "offer_refs", ["account_id", "kind", "value"], schema="pack_v2"
    )
