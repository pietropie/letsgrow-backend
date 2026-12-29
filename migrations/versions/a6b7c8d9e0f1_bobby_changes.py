"""Bobby keeps plant estimates current (UX item 35, part 2, delivery A).

Revision ID: a6b7c8d9e0f1
Revises: c7d8e9f0a1b2

- strains gains cycle_total_days: seed to harvest, only for autoflowers whose source says so.
  flowering_days keeps its meaning.
- bob_changes: what Bobby changed on his own (cycle estimate of a plant, target phase of a grow),
  with old value, new value, reason and undo.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "a6b7c8d9e0f1"
down_revision = "c7d8e9f0a1b2"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.add_column("strains", sa.Column("cycle_total_days", sa.Integer, nullable=True))
    op.create_check_constraint(
        "ck_strains_cycle_total_days", "strains", "cycle_total_days IS NULL OR cycle_total_days BETWEEN 40 AND 200")
    op.create_table(
        "bob_changes",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("plant_id", UUID, sa.ForeignKey("plants.id", ondelete="CASCADE"), nullable=True),
        sa.Column("grow_id", UUID, sa.ForeignKey("grows.id", ondelete="CASCADE"), nullable=True),
        sa.Column("field", sa.String(30), nullable=False),
        sa.Column("old_value", sa.JSON, nullable=True),
        sa.Column("new_value", sa.JSON, nullable=True),
        sa.Column("rule", sa.String(30), nullable=False),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("evidence", sa.JSON, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("NOW()"), nullable=False),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("(plant_id IS NULL) <> (grow_id IS NULL)", name="ck_bob_changes_one_owner"),
    )
    op.create_index("ix_bob_changes_user_id", "bob_changes", ["user_id"])
    op.create_index("ix_bob_changes_plant_id", "bob_changes", ["plant_id", "created_at"])
    op.create_index("ix_bob_changes_grow_id", "bob_changes", ["grow_id", "created_at"])


def downgrade() -> None:
    op.drop_table("bob_changes")
    op.drop_constraint("ck_strains_cycle_total_days", "strains", type_="check")
    op.drop_column("strains", "cycle_total_days")
