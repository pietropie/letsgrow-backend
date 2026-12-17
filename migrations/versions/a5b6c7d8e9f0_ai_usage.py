"""AI usage per call and AI model prices (phase 1 of usage-based credits).

Revision ID: a5b6c7d8e9f0
Revises: f4a5b6c7d8e9

- ai_model_prices: USD per 1M tokens per (provider, model), editable in the admin.
  Seeded with the official prices read on 2026-12-16; the ones marked "conferir"
  came from a summary of the page and must be checked in the admin.
- ai_usage: one row per chat-model call (tokens reported by the provider and cost in USD).
- app_settings gains usd_brl / usd_brl_date (admin reports only), seeded with the
  PTAX of 2026-12-16.
"""
import uuid
from datetime import date

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "a5b6c7d8e9f0"
down_revision = "f4a5b6c7d8e9"
branch_labels = None
depends_on = None

_GOOGLE = "https://aistudio.google.com/docs/pricing"
_ANTHROPIC = "https://platform.claude.com/docs/en/about-claude/pricing"
_DEEPSEEK = "https://api-docs.deepseek.com/quick_start/pricing"
_CHECKED = date(2026, 12, 16)

# provider, model, input, cached input, output, source, note
_PRICES = [
    ("gemini", "gemini-3.5-flash-lite", 0.30, 0.03, 2.50, _GOOGLE, "conferir na página"),
    ("gemini", "gemini-2.5-flash", 0.30, 0.03, 2.50, _GOOGLE,
     "Desligado em 01/12/2026: o Google responde com o gemini-3.5-flash-lite (preço dele)"),
    ("gemini", "gemini-2.5-flash-lite", 0.10, 0.01, 0.40, _GOOGLE, "conferir na página"),
    ("gemini", "gemini-3.1-flash-lite", 0.25, 0.025, 1.50, _GOOGLE, "conferir na página; desliga em 07/05/2027"),
    ("gemini", "gemini-3.6-flash", 0.75, 0.075, 3.75, _GOOGLE,
     "Promocional até 31/12/2026; a partir de 01/01/2027: 1,50 / 0,15 / 7,50"),
    ("gemini", "gemini-3.8-flash", 0.75, 0.075, 3.75, _GOOGLE,
     "Promocional até 31/12/2026; a partir de 01/01/2027: 1,50 / 0,15 / 7,50"),
    ("gemini", "gemini-3.1-pro-preview", 2.00, 0.20, 12.00, _GOOGLE, "conferir na página; prompt até 200k"),
    ("anthropic", "claude-haiku-5-5", 0.10, 0.01, 0.50, _ANTHROPIC, "prompt até 100k tokens"),
    ("anthropic", "claude-sonnet-5-5", 2.00, 0.10, 10.00, _ANTHROPIC, None),
    ("anthropic", "claude-opus-5-5", 4.00, 0.20, 20.00, _ANTHROPIC, None),
    ("deepseek", "deepseek-flash", 0.30, 0.006, 1.20, _DEEPSEEK, "Preço de pico; fora do pico custa a metade"),
]


def upgrade() -> None:
    prices = op.create_table(
        "ai_model_prices",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("input_usd_per_m", sa.Numeric(10, 4), nullable=False),
        sa.Column("cached_input_usd_per_m", sa.Numeric(10, 4), nullable=True),
        sa.Column("output_usd_per_m", sa.Numeric(10, 4), nullable=False),
        sa.Column("source_url", sa.String(500), nullable=True),
        sa.Column("checked_at", sa.Date(), nullable=True),
        sa.Column("note", sa.String(300), nullable=True),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("provider", "model", name="uq_ai_model_prices_provider_model"),
    )
    op.bulk_insert(prices, [
        {
            "id": uuid.uuid4(), "provider": provider, "model": model, "input_usd_per_m": inp,
            "cached_input_usd_per_m": cached, "output_usd_per_m": out, "source_url": source,
            "checked_at": _CHECKED, "note": note, "updated_by": "migração a5b6c7d8e9f0",
        }
        for provider, model, inp, cached, out, source, note in _PRICES
    ])

    op.create_table(
        "ai_usage",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("feature", sa.String(30), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("response_model", sa.String(100), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cached_input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(14, 8), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_ai_usage_user_id", "ai_usage", ["user_id"])
    op.create_index("ix_ai_usage_feature", "ai_usage", ["feature"])
    op.create_index("ix_ai_usage_created_at", "ai_usage", ["created_at"])

    op.add_column("app_settings", sa.Column("usd_brl", sa.Float(), nullable=True))
    op.add_column("app_settings", sa.Column("usd_brl_date", sa.Date(), nullable=True))
    op.execute("UPDATE app_settings SET usd_brl = 5.7691, usd_brl_date = DATE '2026-12-16'")


def downgrade() -> None:
    op.drop_column("app_settings", "usd_brl_date")
    op.drop_column("app_settings", "usd_brl")
    op.drop_index("ix_ai_usage_created_at", table_name="ai_usage")
    op.drop_index("ix_ai_usage_feature", table_name="ai_usage")
    op.drop_index("ix_ai_usage_user_id", table_name="ai_usage")
    op.drop_table("ai_usage")
    op.drop_table("ai_model_prices")
