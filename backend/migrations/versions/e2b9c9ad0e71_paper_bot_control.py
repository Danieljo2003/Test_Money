"""Persist the Paper bot emergency stop and risk baselines."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e2b9c9ad0e71"
down_revision: Union[str, None] = "13fcfeedbc29"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bot_controls",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("emergency_stop", sa.Boolean(), nullable=False),
        sa.Column("week_start_date", sa.Date(), nullable=True),
        sa.Column("week_start_equity", sa.Numeric(precision=24, scale=8), nullable=True),
        sa.Column("high_watermark", sa.Numeric(precision=24, scale=8), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("bot_controls")
