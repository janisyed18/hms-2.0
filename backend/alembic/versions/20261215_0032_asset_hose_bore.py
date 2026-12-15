"""Store hose nominal bore independently of the two fittings."""

import sqlalchemy as sa

from alembic import op

revision: str = "20261215_0032"
down_revision: str | None = "20261113_0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("assets") as batch:
        batch.add_column(
            sa.Column("hose_nominal_bore_id", sa.String(36), nullable=True)
        )
        batch.create_foreign_key(
            "fk_assets_hose_nominal_bore_id",
            "nominal_bores",
            ["hose_nominal_bore_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("assets") as batch:
        batch.drop_constraint("fk_assets_hose_nominal_bore_id", type_="foreignkey")
        batch.drop_column("hose_nominal_bore_id")
