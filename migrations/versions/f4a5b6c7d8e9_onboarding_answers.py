"""Onboarding answers on the user (UX item 31).

Revision ID: f4a5b6c7d8e9
Revises: d2e3f4a5b6c7

- users gains grow_experience (iniciante | algum | experiente), grow_goal
  (aprender_basico | registrar_cultivo | controlar_ambiente) and hub_interest
  (tenho | quero_conhecer | agora_nao). All optional; existing accounts stay null.
"""
from alembic import op
import sqlalchemy as sa

revision = "f4a5b6c7d8e9"
down_revision = "d2e3f4a5b6c7"
branch_labels = None
depends_on = None

_CHECKS = [
    ("ck_users_grow_experience", "grow_experience", ("iniciante", "algum", "experiente")),
    ("ck_users_grow_goal", "grow_goal", ("aprender_basico", "registrar_cultivo", "controlar_ambiente")),
    ("ck_users_hub_interest", "hub_interest", ("tenho", "quero_conhecer", "agora_nao")),
]


def upgrade() -> None:
    op.add_column("users", sa.Column("grow_experience", sa.String(20), nullable=True))
    op.add_column("users", sa.Column("grow_goal", sa.String(30), nullable=True))
    op.add_column("users", sa.Column("hub_interest", sa.String(20), nullable=True))
    for name, column, values in _CHECKS:
        allowed = ", ".join(f"'{v}'" for v in values)
        op.create_check_constraint(name, "users", f"{column} IS NULL OR {column} IN ({allowed})")


def downgrade() -> None:
    for name, _, _ in _CHECKS:
        op.drop_constraint(name, "users", type_="check")
    op.drop_column("users", "hub_interest")
    op.drop_column("users", "grow_goal")
    op.drop_column("users", "grow_experience")
