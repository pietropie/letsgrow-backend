"""Bobby asks before changing a plant's phase (UX item 35, part 2, delivery B).

Revision ID: b7c8d9e0f1a2
Revises: a6b7c8d9e0f1

bob_recommendations also keeps phase proposals: kind ('task' for everything that already exists),
payload, snoozed_until, dismiss_count and outcome. At most one open proposal per plant.
"""
from alembic import op
import sqlalchemy as sa

revision = "b7c8d9e0f1a2"
down_revision = "a6b7c8d9e0f1"
branch_labels = None
depends_on = None

TABLE = "bob_recommendations"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("kind", sa.String(10), server_default="task", nullable=False))
    op.add_column(TABLE, sa.Column("payload", sa.JSON, nullable=True))
    op.add_column(TABLE, sa.Column("snoozed_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column(TABLE, sa.Column("dismiss_count", sa.Integer, server_default="0", nullable=False))
    op.add_column(TABLE, sa.Column("outcome", sa.String(20), nullable=True))
    op.create_index("uq_bob_recommendations_open_phase", TABLE, ["plant_id"], unique=True,
                    postgresql_where=sa.text("kind = 'phase' AND followed_up = false"))


def downgrade() -> None:
    op.drop_index("uq_bob_recommendations_open_phase", table_name=TABLE)
    op.execute("DELETE FROM bob_recommendations WHERE kind = 'phase'")
    for column in ("outcome", "dismiss_count", "snoozed_until", "payload", "kind"):
        op.drop_column(TABLE, column)
