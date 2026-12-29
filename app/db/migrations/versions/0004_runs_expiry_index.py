"""partial index for the expiry sweeper

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_runs_pending_expiry",
        "runs",
        ["expires_at"],
        postgresql_where=sa.text(
            "status IN ('awaiting_outbound_approval', 'awaiting_authority_approval')"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_runs_pending_expiry", table_name="runs")
