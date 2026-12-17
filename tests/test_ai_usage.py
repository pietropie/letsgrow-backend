"""Fase 1 dos creditos por consumo: registro dos tokens de cada chamada de IA e relatorio no admin.

O registro nunca muda a resposta ao cliente: sem usage_metadata nada e gravado e um erro de banco
vira so um aviso no log.
"""
import asyncio
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AIMessageChunk
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import test_private_access as support  # registra JSONB -> JSON no SQLite
from app.api.v1 import admin_ai_usage
from app.config import settings
from app.database import get_db
from app.models.ai_config import AIConfig
from app.models.ai_usage import AIModelPrice, AIUsage
from app.models.app_settings import AppSettings
from app.models.base import Base
from app.models.credits import CreditQuote
from app.models.user import User
from app.services import ai_usage, rag
from test_sem_api import Db

CONFIG = SimpleNamespace(provider="gemini", chat_model="gemini-2.5-flash")


def usage_message(text="ok", input_tokens=7000, output_tokens=1500, cached=0, reasoning=0, model="gemini-3.5-flash-lite"):
    return AIMessage(
        content=text,
        usage_metadata={
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "input_token_details": {"cache_read": cached}, "output_token_details": {"reasoning": reasoning},
        },
        response_metadata={"model_name": f"models/{model}"},
    )


class SessionContext:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *exc):
        return False


class UsageBase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        Base.metadata.create_all(self.engine, tables=[
            User.__table__, CreditQuote.__table__, AIModelPrice.__table__, AIUsage.__table__, AppSettings.__table__, AIConfig.__table__,
        ])
        self.session = Session(self.engine, expire_on_commit=False)
        self.db = Db(self.session)
        self.user = User(id=uuid.uuid4(), email='dona@example.test', username='dona')
        self.session.add(self.user)
        self.session.add(AIModelPrice(
            id=uuid.uuid4(), provider="gemini", model="gemini-3.5-flash-lite",
            input_usd_per_m=0.30, cached_input_usd_per_m=0.03, output_usd_per_m=2.50,
        ))
        self.session.commit()
        self.enterContext(patch.object(ai_usage, "_session_factory", lambda: SessionContext(self.db)))

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def rows(self):
        return self.session.execute(select(AIUsage).order_by(AIUsage.created_at)).scalars().all()


class ExtractAndCostTests(unittest.TestCase):
    def test_reads_cache_and_reasoning(self):
        usage = ai_usage.extract_usage(usage_message(cached=2000, reasoning=900))
        self.assertEqual(usage, {"input_tokens": 7000, "cached_input_tokens": 2000,
                                 "output_tokens": 1500, "reasoning_tokens": 900})
        self.assertEqual(ai_usage.response_model_of(usage_message()), "gemini-3.5-flash-lite")

    def test_without_usage_returns_none(self):
        self.assertIsNone(ai_usage.extract_usage(SimpleNamespace(content="x")))
        self.assertIsNone(ai_usage.extract_usage(None))

    def test_cost_uses_cache_price_for_cached_input(self):
        price = AIModelPrice(input_usd_per_m=0.30, cached_input_usd_per_m=0.03, output_usd_per_m=2.50)
        usage = {"input_tokens": 7000, "cached_input_tokens": 2000, "output_tokens": 1500, "reasoning_tokens": 0}
        # 5000 x 0,30 + 2000 x 0,03 + 1500 x 2,50 = 5310 por milhao
        self.assertEqual(ai_usage.cost_usd(usage, price), Decimal("0.00531000"))
        price.cached_input_usd_per_m = None
        self.assertEqual(ai_usage.cost_usd(usage, price), Decimal("0.00585000"))
        self.assertIsNone(ai_usage.cost_usd(usage, None))


class RecordTests(UsageBase):
    def test_records_cost_with_the_model_that_answered(self):
        asyncio.run(ai_usage.record(usage_message(), feature="chat", provider="gemini",
                                    model="gemini-2.5-flash", user_id=self.user.id))
        [row] = self.rows()
        self.assertEqual((row.feature, row.model, row.response_model), ("chat", "gemini-2.5-flash", "gemini-3.5-flash-lite"))
        self.assertEqual(row.user_id, self.user.id)
        self.assertAlmostEqual(float(row.cost_usd), 0.00585, places=8)

    def test_unpriced_model_is_recorded_without_cost(self):
        asyncio.run(ai_usage.record(usage_message(model="outro"), feature="chat", provider="gemini", model="outro"))
        [row] = self.rows()
        self.assertIsNone(row.cost_usd)

    def test_nothing_is_recorded_without_usage_and_errors_never_raise(self):
        asyncio.run(ai_usage.record(SimpleNamespace(content="x"), feature="chat", provider="gemini", model="m"))
        self.assertEqual(self.rows(), [])

        def broken():
            raise RuntimeError("banco fora")

        with patch.object(ai_usage, "_session_factory", broken):
            asyncio.run(ai_usage.record(usage_message(), feature="chat", provider="gemini", model="m"))


class FakeLLM:
    async def ainvoke(self, messages):
        return usage_message("Resposta.")

    async def astream(self, messages):
        yield AIMessageChunk(content="Res", usage_metadata={"input_tokens": 7000, "output_tokens": 600, "total_tokens": 7600})
        yield AIMessageChunk(content="posta.", usage_metadata={"input_tokens": 0, "output_tokens": 900, "total_tokens": 900},
                             response_metadata={"model_name": "gemini-3.5-flash-lite"})


class ChatRecordingTests(UsageBase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(rag, "get_ai_context", AsyncMock(return_value=(CONFIG, FakeLLM(), None))))
        self.prepared = rag.PreparedChat(lc_messages="m", text_only_messages="m", sources=[], record_count=0,
                                         has_images=False, user_id=self.user.id)

    def test_run_chat_records_one_call(self):
        self.assertEqual(asyncio.run(rag.run_chat(None, self.prepared)), "Resposta.")
        [row] = self.rows()
        self.assertEqual((row.feature, row.input_tokens, row.output_tokens), ("chat", 7000, 1500))

    def test_stream_chat_records_the_sum_of_the_chunks(self):
        async def collect():
            return [piece async for piece in rag.stream_chat(None, self.prepared)]

        self.assertEqual("".join(asyncio.run(collect())), "Resposta.")
        [row] = self.rows()
        self.assertEqual((row.input_tokens, row.output_tokens), (7000, 1500))
        self.assertEqual(row.response_model, "gemini-3.5-flash-lite")
        self.assertAlmostEqual(float(row.cost_usd), 0.00585, places=8)


class AdminUsageTests(UsageBase):
    def setUp(self):
        super().setUp()
        self.session.add(AIConfig(id=uuid.uuid4(), provider="gemini", chat_model="gemini-2.5-flash",
                                  embedding_model="gemini-embedding-001"))
        self.session.commit()
        app = FastAPI()
        app.include_router(admin_ai_usage.router, prefix="/admin")
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app)
        self.enterContext(patch.object(settings, "ADMIN_TOKEN", "token-de-teste"))

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def admin(self):
        return {"X-Admin-Token": "token-de-teste"}

    def test_prices_need_the_token_and_upsert_by_provider_and_model(self):
        self.assertEqual(self.client.get("/admin/ai/prices").status_code, 403)
        body = {"provider": "Gemini", "model": "gemini-2.5-flash", "input_usd_per_m": 0.3,
                "cached_input_usd_per_m": 0.03, "output_usd_per_m": 2.5, "checked_at": "2026-12-16"}
        created = self.client.put("/admin/ai/prices", json=body, headers=self.admin()).json()
        self.assertEqual(created["provider"], "gemini")
        body["output_usd_per_m"] = 3.0
        updated = self.client.put("/admin/ai/prices", json=body, headers=self.admin()).json()
        self.assertEqual(updated["id"], created["id"])
        prices = self.client.get("/admin/ai/prices", headers=self.admin()).json()
        self.assertEqual(len(prices), 2)
        self.assertEqual(self.client.delete(f"/admin/ai/prices/{created['id']}", headers=self.admin()).status_code, 204)
        self.assertEqual(len(self.client.get("/admin/ai/prices", headers=self.admin()).json()), 1)
        bad = {**body, "input_usd_per_m": -1}
        self.assertEqual(self.client.put("/admin/ai/prices", json=bad, headers=self.admin()).status_code, 422)

    def test_fx_round_trip(self):
        put = self.client.put("/admin/ai/fx", json={"usd_brl": 5.7691, "usd_brl_date": "2026-12-16"}, headers=self.admin())
        self.assertEqual(put.json(), {"usd_brl": 5.7691, "usd_brl_date": "2026-12-16"})
        self.assertEqual(self.client.get("/admin/ai/fx", headers=self.admin()).json()["usd_brl"], 5.7691)

    def test_usage_report_groups_and_flags_other_model(self):
        now = datetime.now(timezone.utc)
        for i, (feature, cost) in enumerate([("chat", "0.006"), ("chat", "0.004"), ("photo_analysis", "0.007")]):
            self.session.add(AIUsage(
                id=uuid.uuid4(), user_id=self.user.id, feature=feature, provider="gemini", model="gemini-2.5-flash",
                response_model="gemini-3.5-flash-lite", input_tokens=7000, output_tokens=1500,
                cost_usd=Decimal(cost), created_at=now - timedelta(hours=i),
            ))
        self.session.add(AIUsage(id=uuid.uuid4(), feature="chat", provider="gemini", model="x", input_tokens=10,
                                 output_tokens=5, cost_usd=None, created_at=now))
        self.session.add(AIUsage(id=uuid.uuid4(), feature="chat", provider="gemini", model="x", input_tokens=10,
                                 output_tokens=5, cost_usd=Decimal("1"), created_at=now - timedelta(days=30)))
        self.session.commit()
        self.client.put("/admin/ai/fx", json={"usd_brl": 5.0, "usd_brl_date": "2026-12-16"}, headers=self.admin())

        report = self.client.get("/admin/ai/usage?days=14", headers=self.admin()).json()
        self.assertEqual(report["calls"], 4)
        self.assertAlmostEqual(report["cost_usd"], 0.017)
        self.assertAlmostEqual(report["cost_brl"], 0.085)
        self.assertEqual(report["other_model_calls"], 3)
        self.assertEqual(report["unpriced_calls"], 1)
        self.assertEqual(report["configured_model"], "gemini-2.5-flash")
        self.assertFalse(report["configured_model_priced"])
        chat = next(g for g in report["by_feature"] if g["key"] == "chat")
        self.assertEqual((chat["calls"], chat["unpriced_calls"], chat["label"]), (3, 1, "Mensagem ao Bobby"))
        self.assertAlmostEqual(chat["cost_usd_avg"], 0.005)
        self.assertAlmostEqual(chat["cost_usd_p95"], 0.006)
        self.assertEqual(report["top_users"][0]["email"], "dona@example.test")
        self.assertEqual(self.client.get("/admin/ai/usage?days=91", headers=self.admin()).status_code, 422)


if __name__ == "__main__":
    unittest.main()
