"""Add authenticated account ownership to trading state."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d92f4b73a615"
down_revision: Union[str, None] = "4a71d0c3f8b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "trading_accounts",
        sa.Column("auth_user_id", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "trading_accounts",
        sa.Column("alpaca_api_key_encrypted", sa.Text(), nullable=True),
    )
    op.add_column(
        "trading_accounts",
        sa.Column("alpaca_secret_key_encrypted", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_trading_accounts_auth_user_id",
        "trading_accounts",
        ["auth_user_id"],
        unique=False,
    )
    op.create_unique_constraint(
        "uq_trading_account_user_broker",
        "trading_accounts",
        ["auth_user_id", "broker"],
    )
    op.create_unique_constraint(
        "uq_trading_account_broker_external_id",
        "trading_accounts",
        ["broker", "external_account_id"],
    )

    op.add_column(
        "bot_controls",
        sa.Column("trading_account_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "bot_controls",
        sa.Column(
            "mode",
            sa.String(length=24),
            server_default="trend",
            nullable=False,
        ),
    )
    op.create_foreign_key(
        "fk_bot_controls_trading_account_id",
        "bot_controls",
        "trading_accounts",
        ["trading_account_id"],
        ["id"],
    )
    op.create_index(
        "ix_bot_controls_trading_account_id",
        "bot_controls",
        ["trading_account_id"],
        unique=False,
    )
    op.create_unique_constraint(
        "uq_bot_control_trading_account",
        "bot_controls",
        ["trading_account_id"],
    )

    for table_name in ("risk_events", "trading_signals"):
        op.add_column(
            table_name,
            sa.Column("trading_account_id", sa.Integer(), nullable=True),
        )
        op.create_foreign_key(
            f"fk_{table_name}_trading_account_id",
            table_name,
            "trading_accounts",
            ["trading_account_id"],
            ["id"],
        )
        op.create_index(
            f"ix_{table_name}_trading_account_id",
            table_name,
            ["trading_account_id"],
            unique=False,
        )


def downgrade() -> None:
    for table_name in ("risk_events", "trading_signals"):
        op.drop_index(f"ix_{table_name}_trading_account_id", table_name=table_name)
        op.drop_constraint(f"fk_{table_name}_trading_account_id", table_name, type_="foreignkey")
        op.drop_column(table_name, "trading_account_id")

    op.drop_constraint("uq_bot_control_trading_account", "bot_controls", type_="unique")
    op.drop_index("ix_bot_controls_trading_account_id", table_name="bot_controls")
    op.drop_constraint(
        "fk_bot_controls_trading_account_id",
        "bot_controls",
        type_="foreignkey",
    )
    op.drop_column("bot_controls", "mode")
    op.drop_column("bot_controls", "trading_account_id")

    op.drop_constraint(
        "uq_trading_account_broker_external_id",
        "trading_accounts",
        type_="unique",
    )
    op.drop_constraint(
        "uq_trading_account_user_broker",
        "trading_accounts",
        type_="unique",
    )
    op.drop_index("ix_trading_accounts_auth_user_id", table_name="trading_accounts")
    op.drop_column("trading_accounts", "alpaca_secret_key_encrypted")
    op.drop_column("trading_accounts", "alpaca_api_key_encrypted")
    op.drop_column("trading_accounts", "auth_user_id")
