"""Persist the selected AI provider and per-provider models."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005_ai_provider_settings"
down_revision: Union[str, None] = "0004_assistant_memory_actions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "assistant_profiles",
        sa.Column("selected_provider", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "assistant_profiles",
        sa.Column(
            "provider_models",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("assistant_profiles", "provider_models")
    op.drop_column("assistant_profiles", "selected_provider")
