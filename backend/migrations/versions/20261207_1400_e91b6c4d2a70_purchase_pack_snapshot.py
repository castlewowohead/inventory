"""Freeze the package contents used by each purchase.

Revision ID: e91b6c4d2a70
Revises: d6fa4b38c721

Existing purchases had no dated specification.  The migration copies the
currently matching preferred specification and marks it legacy_inferred.  It
does not claim that this was the actual contents on an old invoice.  Records
without a match stay pending; later preferred changes never rewrite either.
"""

from alembic import op
import sqlalchemy as sa


revision = "e91b6c4d2a70"
down_revision = "d6fa4b38c721"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from src.services.catalog.units import canonical_packaging_unit

    op.create_table(
        "pack_spec_changes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("pack_spec_id", sa.Integer(), nullable=False),
        sa.Column("change_kind", sa.String(24), nullable=False),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("before_json", sa.Text(), nullable=True),
        sa.Column("after_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_pack_spec_changes_pack_spec_id", "pack_spec_changes", ["pack_spec_id"])
    op.add_column("purchases", sa.Column("pack_size", sa.Integer(), nullable=True))
    op.add_column("purchases", sa.Column("pack_unit", sa.String(16), nullable=True))
    op.add_column("purchases", sa.Column("pack_spec_text", sa.String(60), nullable=True))
    op.add_column("purchases", sa.Column("pack_spec_provenance", sa.String(24), nullable=True))
    op.add_column("purchases", sa.Column("pack_spec_reference_id", sa.Integer(), nullable=True))
    op.add_column("purchases", sa.Column("pack_spec_match", sa.String(24), nullable=True))
    connection = op.get_bind()
    rows = connection.execute(sa.text(
        "SELECT id, food_item_id, source_name_normalized, purchase_unit "
        "FROM purchases WHERE food_item_id IS NOT NULL"
    )).mappings()
    for row in rows:
        unit = canonical_packaging_unit(row["purchase_unit"])
        if unit is None:
            continue
        spec = connection.execute(sa.text(
            "SELECT id, pack_size, pack_unit, spec_text, source_name_normalized FROM pack_specs "
            "WHERE food_item_id=:food_item_id AND purchase_unit_normalized=:unit "
            "AND (source_name_normalized=:source OR source_name_normalized IS NULL) "
            "ORDER BY CASE WHEN source_name_normalized=:source THEN 0 ELSE 1 END LIMIT 1"
        ), {"food_item_id": row["food_item_id"], "unit": unit,
            "source": row["source_name_normalized"]}).mappings().first()
        if spec is not None:
            connection.execute(sa.text(
                "UPDATE purchases SET pack_size=:size, pack_unit=:unit, "
                "pack_spec_text=:text, pack_spec_reference_id=:reference_id, pack_spec_match=:match, "
                "pack_spec_provenance='legacy_inferred' WHERE id=:id"
            ), {"size": spec["pack_size"], "unit": spec["pack_unit"],
                "text": spec["spec_text"], "reference_id": spec["id"], "id": row["id"],
                "match": "exact_source" if spec["source_name_normalized"] is not None else "any_source"})


def downgrade() -> None:
    op.drop_column("purchases", "pack_spec_match")
    op.drop_column("purchases", "pack_spec_reference_id")
    op.drop_column("purchases", "pack_spec_provenance")
    op.drop_column("purchases", "pack_spec_text")
    op.drop_column("purchases", "pack_unit")
    op.drop_column("purchases", "pack_size")
    op.drop_index("ix_pack_spec_changes_pack_spec_id", table_name="pack_spec_changes")
    op.drop_table("pack_spec_changes")
