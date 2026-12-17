"""Credits charged by real AI usage (reserve the ceiling, capture the real cost).

Revision ID: b6c7d8e9f0a1
Revises: a5b6c7d8e9f0

Schema:
- app_settings.credits_usage_pricing (bool) and usd_per_credit (1 credit = US$ 0.0006 of AI cost);
- credit_task_costs.estimate_credits (typical cost shown before sending; minimum balance to start);
- credit_quotes.pricing / reserved / cost_usd (what was reserved and the real AI cost of the task);
- ai_usage.quote_id (links each AI call to the charge, for calibration).

Data (numbers from the 2026-12-16 proposal, all editable in the admin). credits_enabled is NOT
touched: it stays the launch switch and is off in production, so nothing is charged by this migration.
- plans: monthly_credits free 50, jardineiro 1500, cultivador 2700, grower_pro 5400; the
  "Sem limites" badge goes away (Cultivador and Grower Pro use credits once credits_enabled is on);
- task costs: chat_message estimate 10 / ceiling 40, photo_analysis estimate 8 / ceiling 30, active;
- packages R$ 9,90 = 500, R$ 19,90 = 1100, R$ 39,90 = 2400, valid 365 days, only if there are none;
- app_settings: credits_usage_pricing and credits_replace_query_limit on;
- ai_config: gemini-2.5-flash was shut down on 2026-12-01 and Google routes it to
  gemini-3.5-flash-lite (https://aistudio.google.com/docs/deprecations); the config now names
  the model that actually answers. Same price, same behaviour.
"""
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "b6c7d8e9f0a1"
down_revision = "a5b6c7d8e9f0"
branch_labels = None
depends_on = None

_PLAN_CREDITS = {"free": 50, "jardineiro": 1500, "cultivador": 2700, "grower_pro": 5400}
_BY = "migracao b6c7d8e9f0a1"
_PACKAGES = [("500 créditos", 500, 9.90, 1), ("1.100 créditos", 1100, 19.90, 2), ("2.400 créditos", 2400, 39.90, 3)]


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("credits_usage_pricing", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("app_settings", sa.Column("usd_per_credit", sa.Float(), nullable=False, server_default="0.0006"))
    op.add_column("credit_task_costs", sa.Column("estimate_credits", sa.Integer(), nullable=True))
    op.add_column("credit_quotes", sa.Column("pricing", sa.String(10), nullable=True))
    op.add_column("credit_quotes", sa.Column("reserved", sa.Integer(), nullable=True))
    op.add_column("credit_quotes", sa.Column("cost_usd", sa.Numeric(14, 8), nullable=True))
    op.add_column("ai_usage", sa.Column("quote_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_ai_usage_quote_id", "ai_usage", "credit_quotes", ["quote_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_ai_usage_quote_id", "ai_usage", ["quote_id"])

    # SQL literal (sem parametros) para o `alembic upgrade --sql` mostrar exatamente o que roda.
    for plan_key, credits in _PLAN_CREDITS.items():
        op.execute(f"UPDATE plan_configs SET monthly_credits = {credits} WHERE plan_key = '{plan_key}'")
    op.execute("UPDATE plan_configs SET badge_text = NULL WHERE badge_text = 'Sem limites'")

    for task_key, estimate, ceiling in (("chat_message", 10, 40), ("photo_analysis", 8, 30)):
        op.execute(
            "INSERT INTO credit_task_costs (task_key, credits, estimate_credits, is_active, updated_by) "
            f"VALUES ('{task_key}', {ceiling}, {estimate}, true, '{_BY}') "
            f"ON CONFLICT (task_key) DO UPDATE SET credits = {ceiling}, estimate_credits = {estimate}, "
            f"is_active = true, updated_by = '{_BY}', updated_at = NOW()"
        )

    # Pacotes so se ainda nao houver nenhum (os do admin nao sao tocados).
    for label, credits, price, order in _PACKAGES:
        op.execute(
            "INSERT INTO credit_packages (id, label, credits, price_brl, validity_days, is_active, sort_order, updated_by) "
            f"SELECT '{uuid.uuid4()}', '{label}', {credits}, {price:.2f}, 365, true, {order}, '{_BY}' "
            "WHERE NOT EXISTS (SELECT 1 FROM credit_packages WHERE updated_by IS DISTINCT FROM "
            f"'{_BY}')"
            f" AND NOT EXISTS (SELECT 1 FROM credit_packages WHERE credits = {credits} AND updated_by = '{_BY}')"
        )

    op.execute("UPDATE app_settings SET credits_usage_pricing = true, credits_replace_query_limit = true, usd_per_credit = 0.0006")
    op.execute("UPDATE ai_config SET chat_model = 'gemini-3.5-flash-lite' WHERE provider = 'gemini' AND chat_model = 'gemini-2.5-flash'")


def downgrade() -> None:
    op.drop_index("ix_ai_usage_quote_id", table_name="ai_usage")
    op.drop_constraint("fk_ai_usage_quote_id", "ai_usage", type_="foreignkey")
    op.drop_column("ai_usage", "quote_id")
    op.drop_column("credit_quotes", "cost_usd")
    op.drop_column("credit_quotes", "reserved")
    op.drop_column("credit_quotes", "pricing")
    op.drop_column("credit_task_costs", "estimate_credits")
    op.drop_column("app_settings", "usd_per_credit")
    op.drop_column("app_settings", "credits_usage_pricing")
