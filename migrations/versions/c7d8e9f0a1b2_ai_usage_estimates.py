"""Measure the AI calls that were missing from the cost report.

Revision ID: c7d8e9f0a1b2
Revises: b6c7d8e9f0a1

- ai_usage.tokens_estimated: true when the tokens were estimated from the text length
  (a streamed reply cancelled before the provider reported usage, and embeddings, whose
  LangChain clients do not return a token count).
- ai_model_prices: embedding prices, only where the (provider, model) pair is not there yet.
  OpenAI read verbatim from https://developers.openai.com/api/docs/pricing on 2026-12-17;
  Gemini came from a summary of https://aistudio.google.com/docs/pricing, so it is marked
  "conferir na página" like the other summarised rows.
"""
from alembic import op
import sqlalchemy as sa

revision = "c7d8e9f0a1b2"
down_revision = "b6c7d8e9f0a1"
branch_labels = None
depends_on = None

_BY = "migracao c7d8e9f0a1b2"
# provider, model, input USD per 1M tokens, source, note
_PRICES = [
    ("gemini", "gemini-embedding-001", "0.15", "https://aistudio.google.com/docs/pricing", "embedding; conferir na página"),
    ("openai", "text-embedding-3-small", "0.02", "https://developers.openai.com/api/docs/pricing", "embedding"),
    ("openai", "text-embedding-3-large", "0.13", "https://developers.openai.com/api/docs/pricing", "embedding"),
]


def upgrade() -> None:
    op.add_column(
        "ai_usage", sa.Column("tokens_estimated", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    for provider, model, price, source, note in _PRICES:
        op.execute(
            f"""
            INSERT INTO ai_model_prices
                (id, provider, model, input_usd_per_m, cached_input_usd_per_m, output_usd_per_m,
                 source_url, checked_at, note, updated_by, created_at, updated_at)
            SELECT {_uuid_sql()}, '{provider}', '{model}', {price}, NULL, 0,
                   '{source}', DATE '2026-12-17', '{note}', '{_BY}', now(), now()
            WHERE NOT EXISTS (
                SELECT 1 FROM ai_model_prices WHERE provider = '{provider}' AND model = '{model}'
            )
            """
        )


def _uuid_sql() -> str:
    return "gen_random_uuid()"  # nativo no PostgreSQL 13+


def downgrade() -> None:
    op.execute(f"DELETE FROM ai_model_prices WHERE updated_by = '{_BY}'")
    op.drop_column("ai_usage", "tokens_estimated")
