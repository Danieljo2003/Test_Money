"""Add per-account position limit controls."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f72a1c9d4e80"
down_revision: Union[str, None] = "d92f4b73a615"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "bot_controls",
        sa.Column(
            "position_control_mode",
            sa.String(length=24),
            server_default="normal",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("bot_controls", "position_control_mode")
