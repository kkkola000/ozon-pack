"""Frozen A4 documents use the existing one-use print delivery protocol."""

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0025_a4_printing"
down_revision = "0024_operation_retries"
branch_labels = None
depends_on = None

A4 = ("pack:sheet", "returns:sheet", "returns:act")


def upgrade():
    op.add_column("print_jobs", sa.Column("encrypted_document", sa.LargeBinary()), schema="pack_v2")
    op.add_column("print_jobs", sa.Column("document_format", sa.String(8)), schema="pack_v2")
    op.add_column(
        "print_jobs",
        sa.Column("document_source", JSONB(), nullable=False, server_default="{}"),
        schema="pack_v2",
    )
    op.drop_constraint("ck_print_jobs_kind", "print_jobs", schema="pack_v2")
    op.drop_constraint("ck_print_jobs_section", "print_jobs", schema="pack_v2")
    op.create_check_constraint(
        "kind",
        "print_jobs",
        "kind IN ('ozon:label','yandex:label','avito:label','marking:duplicate','pack:sheet','returns:sheet','returns:act')",
        schema="pack_v2",
    )
    op.create_check_constraint(
        "section", "print_jobs", "section IN ('pack','stickers','test','returns','reports')", schema="pack_v2"
    )
    op.create_check_constraint(
        "document_pair",
        "print_jobs",
        "(encrypted_document IS NULL AND document_format IS NULL) OR (encrypted_document IS NOT NULL AND document_format IS NOT NULL AND document_format IN ('pdf','html'))",
        schema="pack_v2",
    )
    op.create_check_constraint(
        "document_size",
        "print_jobs",
        "encrypted_document IS NULL OR octet_length(encrypted_document) <= 25165824",
        schema="pack_v2",
    )
    changed = False
    for kind in A4:
        row = dict(kind=kind, size="a4", printer="", orientation="", width=210, height=297, gap=0, x=0, y=0)
        updated = op.get_bind().execute(
            sa.text("""
            UPDATE pack_v2.print_settings SET profiles = profiles || CAST(:profile AS jsonb)
            WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(profiles) p WHERE p->>'kind'=:kind)
        """),
            {"profile": json.dumps([row]), "kind": kind},
        )
        changed |= bool(updated.rowcount)
    if changed:
        op.execute("UPDATE pack_v2.print_settings SET revision=revision+1")


def downgrade():
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM pack_v2.print_jobs WHERE kind IN ('pack:sheet','returns:sheet','returns:act'))"
        )
    ):
        raise RuntimeError("A4 print history exists; retain schema 0025_a4_printing")
    op.execute(
        """UPDATE pack_v2.print_settings SET profiles=COALESCE((SELECT jsonb_agg(p) FROM jsonb_array_elements(profiles) p WHERE p->>'kind' NOT IN ('pack:sheet','returns:sheet','returns:act')), '[]'::jsonb), revision=revision+1"""
    )
    for name in ("document_pair", "document_size", "kind", "section"):
        op.drop_constraint("ck_print_jobs_" + name, "print_jobs", schema="pack_v2")
    op.create_check_constraint(
        "kind",
        "print_jobs",
        "kind IN ('ozon:label','yandex:label','avito:label','marking:duplicate')",
        schema="pack_v2",
    )
    op.create_check_constraint(
        "section", "print_jobs", "section IN ('pack','stickers','test')", schema="pack_v2"
    )
    for name in ("document_source", "document_format", "encrypted_document"):
        op.drop_column("print_jobs", name, schema="pack_v2")
