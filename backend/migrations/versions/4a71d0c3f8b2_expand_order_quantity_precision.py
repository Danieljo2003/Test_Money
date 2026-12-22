"""Preserve fractional quantities for crypto Paper orders."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "4a71d0c3f8b2"
down_revision: Union[str, None] = "c91f8e03a4b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "orders",
        "quantity",
        existing_type=sa.Numeric(precision=24, scale=8),
        type_=sa.Numeric(precision=24, scale=12),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "orders",
        "quantity",
        existing_type=sa.Numeric(precision=24, scale=12),
        type_=sa.Numeric(precision=24, scale=8),
        existing_nullable=False,
    )
