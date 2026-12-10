"""Add editable landing page and opt-in leads."""

import sqlalchemy as sa
from alembic import op

revision = "d2e3f4a5b6c7"
down_revision = "a4b5c6d7e8f9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "landing_page",
        sa.Column("id", sa.Integer(), autoincrement=False, primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_landing_page_singleton"),
    )
    op.create_table(
        "landing_leads",
        sa.Column("email", sa.String(254), primary_key=True),
        sa.Column("interest", sa.String(16), primary_key=True),
        sa.Column("consent_version", sa.String(16), nullable=False),
        sa.Column("utm", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_landing_leads_created_at", "landing_leads", ["created_at"])


def downgrade() -> None:
    op.drop_table("landing_leads")
    op.drop_table("landing_page")
