"""Persist the Paper bot's risk-per-trade preset."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c91f8e03a4b2"
down_revision: Union[str, None] = "e2b9c9ad0e71"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "bot_controls",
        sa.Column(
            "aggression_level",
            sa.Integer(),
            server_default="5",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("bot_controls", "aggression_level")
