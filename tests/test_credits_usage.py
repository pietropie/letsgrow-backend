"""Creditos cobrados pelo uso real da IA: reserva ate o teto, captura do custo real, devolucao do resto.

Custo da chamada falsa: 7000 tokens de entrada x US$ 0,30 + 1500 de saida x US$ 2,50 por milhao
= US$ 0,00585; com 1 credito = US$ 0,0006, sao 9,75 -> 10 creditos.
"""
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage, AIMessageChunk
from sqlalchemy import func, select

import test_sem_api as sem
from app.api.v1 import ai
from app.models.ai_usage import AIModelPrice, AIUsage
from app.models.base import Base
from app.models.credits import CreditLedgerEntry, CreditQuote, CreditTaskCost
from app.models.knowledge import AIConversation
from app.models.plan_config import PlanConfig
from app.services import ai_usage, credits as credit_service, plan_config_service
from test_bobby_chat import sse_events
from test_sem_api import run


def usage(input_tokens=7000, output_tokens=1500):
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": input_tokens + output_tokens}


class FakeLLM:
    def __init__(self):
        self.usage = usage()

    async def ainvoke(self, messages):
        return AIMessage(content="Resposta.", usage_metadata=self.usage,
                         response_metadata={"model_name": "models/gemini-3.5-flash-lite"})

    async def astream(self, messages):
        yield AIMessageChunk(content="Res", usage_metadata=usage(self.usage["input_tokens"], 0))
        yield AIMessageChunk(content="posta.", usage_metadata=usage(0, self.usage["output_tokens"]),
                             response_metadata={"model_name": "gemini-3.5-flash-lite"})


class UsageCreditsBase(sem.Base_):
    def setUp(self):
        super().setUp()
        Base.metadata.create_all(self.engine, tables=[AIModelPrice.__table__, AIUsage.__table__])
        self.session.add(AIModelPrice(id=uuid.uuid4(), provider="gemini", model="gemini-3.5-flash-lite",
                                      input_usd_per_m=0.30, cached_input_usd_per_m=0.03, output_usd_per_m=2.50))
        self.session.commit()
        self.llm = FakeLLM()
        config = SimpleNamespace(provider="gemini", chat_model="gemini-3.5-flash-lite")
        self.enterContext(patch("app.services.rag.get_ai_context", new=AsyncMock(side_effect=lambda db: (config, self.llm, None))))
        self.enterContext(patch("app.services.rag.retrieve_chunks", new=AsyncMock(return_value=[])))

        @asynccontextmanager
        async def session():
            yield self.db
        self.enterContext(patch.object(ai, "stream_session", new=session))
        self.enterContext(patch.object(ai_usage, "_session_factory", session))

    def enable(self, monthly=100, ceiling=40, estimate=10, plan="free"):
        self.settings_row.credits_enabled = True
        self.settings_row.credits_replace_query_limit = True
        self.settings_row.credits_usage_pricing = True
        self.settings_row.usd_per_credit = 0.0006
        run(plan_config_service.get_all_plan_configs(self.db))
        for row in self.session.scalars(select(PlanConfig)).all():
            row.monthly_credits = monthly if row.plan_key == plan else row.monthly_credits
        self.session.add(CreditTaskCost(task_key="chat_message", credits=ceiling, estimate_credits=estimate, is_active=True))
        self.session.commit()
        plan_config_service._invalidate()

    def balance(self):
        return self.client.get("/credits/balance").json()["available"]

    def task_item(self):
        return [i for i in self.client.get("/credits/ledger").json()["items"] if i["type"] == "task"][0]


class ChargeTests(UsageCreditsBase):
    def test_charges_the_real_cost_without_a_quote_and_returns_the_rest(self):
        self.enable()
        response = self.client.post("/ai/chat", json={"message": "Oi"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["credits_charged"], 10)
        self.assertEqual(self.balance(), 90)
        item = self.task_item()
        self.assertEqual((item["amount"], item["cost"], item["reserved"], item["pricing"]), (-10, 10, 40, "usage"))
        quote = self.session.scalars(select(CreditQuote)).one()
        self.assertAlmostEqual(float(quote.cost_usd), 0.00585, places=8)
        [row] = self.session.scalars(select(AIUsage)).all()
        self.assertEqual(row.quote_id, quote.id)
        from app.services.usage import get_usage
        self.assertEqual(run(get_usage(self.db, self.owner))["credits"]["used_in_period"], 10)

    def test_cost_above_the_ceiling_charges_only_the_ceiling(self):
        self.enable()
        self.llm.usage = usage(7000, 30000)  # US$ 0,0771 -> 129 creditos
        response = self.client.post("/ai/chat", json={"message": "Oi"})
        self.assertEqual(response.json()["reply"], "Resposta.")
        self.assertEqual(response.json()["credits_charged"], 40)
        self.assertEqual(self.balance(), 60)

    def test_without_known_cost_charges_the_estimate(self):
        self.enable(estimate=12)
        self.llm.usage = usage(0, 0)  # fornecedor que nao informa tokens
        self.assertEqual(self.client.post("/ai/chat", json={"message": "Oi"}).json()["credits_charged"], 12)
        self.assertEqual(self.balance(), 88)

    def test_reservation_is_limited_to_the_balance_and_balance_below_estimate_blocks(self):
        self.enable(monthly=15)
        self.assertEqual(self.client.post("/ai/chat", json={"message": "Oi"}).json()["credits_charged"], 10)
        self.assertEqual(self.task_item()["reserved"], 15)
        blocked = self.client.post("/ai/chat", json={"message": "De novo"})
        self.assertEqual(blocked.status_code, 402)
        self.assertEqual(blocked.json()["detail"]["code"], "insufficient_credits")
        self.assertEqual(self.balance(), 5)
        self.assertEqual(self.session.scalar(select(func.count(AIConversation.id))), 1)

    def test_failure_returns_everything(self):
        self.enable()

        async def broken(messages):
            raise RuntimeError("fora do ar")
        self.llm.ainvoke = broken
        with self.assertRaises(RuntimeError):
            self.client.post("/ai/chat", json={"message": "Oi"})
        self.assertEqual(self.balance(), 100)
        self.assertEqual(self.task_item()["status"], "released")

    def test_stream_reports_the_charge_in_done(self):
        self.enable()
        response = self.client.post("/ai/chat/stream", json={"message": "Oi"})
        events = dict(sse_events(response.text))
        self.assertEqual(events["done"]["credits_charged"], 10)
        self.assertEqual(self.balance(), 90)

    def test_quote_and_estimates_show_estimate_and_ceiling(self):
        self.enable()
        quote = self.client.post("/credits/quote", json={"task": "chat_message"}).json()
        self.assertEqual((quote["pricing"], quote["cost"], quote["estimate"], quote["max_cost"]), ("usage", 10, 10, 40))
        estimates = self.client.get("/credits/estimates").json()
        chat = next(t for t in estimates["tasks"] if t["task"] == "chat_message")
        self.assertEqual((estimates["pricing"], chat["charged"], chat["estimate"], chat["max"], chat["sufficient"]),
                         ("usage", True, 10, 40, True))
        photo = next(t for t in estimates["tasks"] if t["task"] == "photo_analysis")
        self.assertFalse(photo["charged"])
        # Com cotacao confirmada tambem funciona e cobra o real
        response = self.client.post("/ai/chat", json={"message": "Oi", "quote_id": quote["quote_id"]})
        self.assertEqual(response.json()["credits_charged"], 10)

    def test_fixed_pricing_still_requires_a_quote(self):
        self.enable()
        self.settings_row.credits_usage_pricing = False
        self.session.commit()
        missing = self.client.post("/ai/chat", json={"message": "Oi"})
        self.assertEqual(missing.json()["detail"]["code"], "quote_required")
        quote = self.client.post("/credits/quote", json={"task": "chat_message"}).json()
        self.assertEqual((quote["pricing"], quote["cost"], quote["max_cost"]), ("fixed", 40, 40))
        response = self.client.post("/ai/chat", json={"message": "Oi", "quote_id": quote["quote_id"]})
        self.assertEqual(response.json()["credits_charged"], 40)

    def test_plan_without_monthly_credits_is_not_charged(self):
        self.enable()
        run(plan_config_service.get_all_plan_configs(self.db))
        self.session.scalars(select(PlanConfig).where(PlanConfig.plan_key == "free")).one().monthly_credits = None
        self.session.scalars(select(PlanConfig).where(PlanConfig.plan_key == "free")).one().ai_queries_per_month = None
        self.session.commit()
        plan_config_service._invalidate()
        response = self.client.post("/ai/chat", json={"message": "Oi"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["credits_charged"])


class PlanAndBonusTests(UsageCreditsBase):
    def test_upgrade_mid_month_tops_up_the_difference_once(self):
        self.enable(monthly=50)
        run(plan_config_service.get_all_plan_configs(self.db))
        self.session.scalars(select(PlanConfig).where(PlanConfig.plan_key == "jardineiro")).one().monthly_credits = 1500
        self.session.commit()
        plan_config_service._invalidate()
        self.assertEqual(self.balance(), 50)
        self.owner.plan = "jardineiro"
        self.owner.plan_expires_at = self.now + timedelta(days=30)
        self.session.commit()
        self.assertEqual(self.balance(), 1500)
        self.assertEqual(self.balance(), 1500)
        usage_now = self.client.get("/credits/balance").json()
        self.assertEqual(usage_now["plan_available"], 1500)
        start, _ = credit_service.period_bounds(self.now)
        self.assertEqual(run(credit_service.plan_granted(self.db, self.owner.id, start)), 1500)

    def test_transition_bonus_dry_run_then_once(self):
        self.enable()
        run(plan_config_service.get_all_plan_configs(self.db))
        self.session.scalars(select(PlanConfig).where(PlanConfig.plan_key == "cultivador")).one().monthly_credits = 2700
        self.other.plan = "cultivador"
        self.other.plan_expires_at = self.now + timedelta(days=20)
        self.session.commit()
        plan_config_service._invalidate()
        h = self.admin()
        dry = self.client.post("/admin/credits/transition-bonus", headers=h, json={}).json()
        self.assertEqual((dry["dry_run"], dry["users"], dry["credits_total"]), (True, 1, 2700))
        self.assertEqual(self.session.scalar(select(func.count(CreditLedgerEntry.id))), 0)
        done = self.client.post("/admin/credits/transition-bonus", headers=h, json={"dry_run": False}).json()
        self.assertEqual(done["items"][0]["email"], "outra@example.test")
        again = self.client.post("/admin/credits/transition-bonus", headers=h, json={"dry_run": False}).json()
        self.assertEqual(again["users"], 0)
        self.current = self.other
        balance = self.client.get("/credits/balance").json()
        self.assertEqual(balance["extra_available"], 2700)
        self.assertTrue(any(i["title"] == "Bônus de lançamento dos créditos" for i in self.client.get("/credits/ledger").json()["items"]))

    def test_admin_settings_and_task_cost_estimate(self):
        h = self.admin()
        patched = self.client.patch("/admin/app-settings", headers=h, json={"credits_usage_pricing": True, "usd_per_credit": 0.001})
        self.assertEqual((patched.json()["credits_usage_pricing"], patched.json()["usd_per_credit"]), (True, 0.001))
        self.assertEqual(self.client.patch("/admin/app-settings", headers=h, json={"usd_per_credit": 0}).status_code, 422)
        put = self.client.put("/admin/credits/task-costs/chat_message", headers=h,
                              json={"credits": 40, "estimate_credits": 10, "is_active": True})
        self.assertEqual(put.json()["estimate_credits"], 10)
        bad = self.client.put("/admin/credits/task-costs/chat_message", headers=h,
                              json={"credits": 5, "estimate_credits": 10, "is_active": True})
        self.assertEqual(bad.status_code, 422)


class ChargeMathTests(sem.unittest.TestCase):
    def test_credits_round_up_with_minimum_one(self):
        self.assertEqual(credit_service.credits_for_cost(0.00585, 0.0006), 10)
        self.assertEqual(credit_service.credits_for_cost(0.0006, 0.0006), 1)
        self.assertEqual(credit_service.credits_for_cost(0, 0.0006), 1)
        quote = CreditQuote(cost=10, reserved=40, pricing="usage")
        self.assertEqual(credit_service.charge_for(quote, None, 0.0006), 10)
        self.assertEqual(credit_service.charge_for(quote, 1, 0.0006), 40)
        self.assertEqual(credit_service.charge_for(CreditQuote(cost=3, reserved=None, pricing=None), 1, 0.0006), 3)

    def test_meter_known_cost(self):
        meter = ai_usage.UsageMeter()
        self.assertIsNone(meter.known_cost)
        meter.add(None)
        self.assertIsNone(meter.known_cost)
        meter.add(ai_usage.Decimal("0.002"))
        self.assertEqual(meter.known_cost, ai_usage.Decimal("0.002"))
