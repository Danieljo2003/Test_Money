"""Persist strategy-comparison mode and fill attribution."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "be64f2998a71"
down_revision: Union[str, None] = "f72a1c9d4e80"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "bot_controls",
        sa.Column(
            "strategy_comparison_enabled",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.add_column(
        "trading_signals",
        sa.Column(
            "strategy_key",
            sa.String(length=32),
            server_default="legacy",
            nullable=False,
        ),
    )
    op.add_column(
        "trading_signals",
        sa.Column("last_price", sa.Numeric(20, 8)),
    )
    op.add_column("orders", sa.Column("filled_quantity", sa.Numeric(24, 12)))
    op.add_column("orders", sa.Column("filled_avg_price", sa.Numeric(20, 8)))
    op.add_column(
        "orders",
        sa.Column("filled_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_column("orders", "filled_at")
    op.drop_column("orders", "filled_avg_price")
    op.drop_column("orders", "filled_quantity")
    op.drop_column("trading_signals", "last_price")
    op.drop_column("trading_signals", "strategy_key")
    op.drop_column("bot_controls", "strategy_comparison_enabled")
