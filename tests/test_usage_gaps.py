"""Chamadas de IA que faltavam na medicao: resposta cancelada no meio, resumo diario e embeddings.

Precos do teste: chat 0,30 / 2,50 por milhao (entrada / saida); embedding 0,15 por milhao.
1 credito = US$ 0,0006.
"""
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from sqlalchemy import select

from app.models.ai_usage import AIModelPrice, AIUsage
from app.models.credits import CreditQuote
from app.models.knowledge import AIConversation
from app.services import ai_usage, daily_brief
from test_bobby_chat import sse_events
from test_credits_usage import UsageCreditsBase, usage
from test_sem_api import run


def disconnect_after(checks: int):
    """Request.is_disconnected falso nas primeiras `checks` verificacoes e verdadeiro depois."""
    calls = {"n": 0}

    async def is_disconnected(self):
        calls["n"] += 1
        return calls["n"] > checks
    return patch("starlette.requests.Request.is_disconnected", new=is_disconnected)


class CancelledStreamTests(UsageCreditsBase):
    def rows(self):
        return self.session.scalars(select(AIUsage)).all()

    def test_cancel_records_the_tokens_reported_so_far_and_charges_them(self):
        self.enable()
        # cai logo depois do 1o pedaco, que traz 7000 tokens de entrada: US$ 0,0021 -> 3,5 -> 4 creditos
        with disconnect_after(0):
            response = self.client.post("/ai/chat/stream", json={"message": "Oi"})
        names = [name for name, _ in sse_events(response.text)]
        self.assertNotIn("done", names)
        [row] = self.rows()
        self.assertEqual((row.feature, row.input_tokens, row.output_tokens, row.tokens_estimated), ("chat", 7000, 0, False))
        self.session.expire_all()
        quote = self.session.scalars(select(CreditQuote)).one()
        self.assertEqual((quote.status, quote.cost, quote.failure_reason), ("captured", 4, "Cancelada pelo usuário"))
        self.assertEqual(row.quote_id, quote.id)
        self.assertEqual(self.balance(), 96)  # nada fica reservado
        self.assertEqual(self.session.query(AIConversation).count(), 0)  # a conversa nao e gravada

    def test_cancel_without_provider_counts_estimates_from_the_text(self):
        self.enable()

        async def astream(messages):
            yield AIMessageChunk(content="R" * 400)  # 100 tokens estimados
            yield AIMessageChunk(content="fim")
        self.llm.astream = astream
        with disconnect_after(0):
            self.client.post("/ai/chat/stream", json={"message": "Oi"})
        [row] = self.rows()
        self.assertTrue(row.tokens_estimated)
        self.assertEqual(row.output_tokens, 100)
        self.assertGreater(row.input_tokens, 0)
        self.session.expire_all()
        quote = self.session.scalars(select(CreditQuote)).one()
        self.assertEqual(quote.status, "captured")
        self.assertGreaterEqual(quote.cost, 1)
        self.assertEqual(self.balance(), 100 - quote.cost)

    def test_cancel_after_the_full_reply_charges_once(self):
        self.enable()
        with disconnect_after(2):  # os dois pedacos saem; cai antes do `done`
            self.client.post("/ai/chat/stream", json={"message": "Oi"})
        [row] = self.rows()  # um registro so, com a contagem real
        self.assertEqual((row.input_tokens, row.output_tokens, row.tokens_estimated), (7000, 1500, False))
        self.session.expire_all()
        self.assertEqual(self.session.scalars(select(CreditQuote)).one().cost, 10)
        self.assertEqual(self.balance(), 90)

    def test_cancel_with_fixed_pricing_still_returns_the_reservation(self):
        self.enable()
        self.settings_row.credits_usage_pricing = False
        self.session.commit()
        quote_id = self.client.post("/credits/quote", json={"task": "chat_message"}).json()["quote_id"]
        with disconnect_after(1):
            self.client.post("/ai/chat/stream", json={"message": "Oi", "quote_id": quote_id})
        self.session.expire_all()
        self.assertEqual(self.session.scalars(select(CreditQuote)).one().status, "released")
        self.assertEqual(self.balance(), 100)
        self.assertEqual(len(self.rows()), 1)  # o consumo e medido mesmo assim

    def test_cancel_with_credits_off_only_measures(self):
        with disconnect_after(1):
            self.client.post("/ai/chat/stream", json={"message": "Oi"})
        [row] = self.rows()
        self.assertIsNone(row.quote_id)
        self.assertEqual(self.session.scalars(select(CreditQuote)).all(), [])
        self.assertEqual(self.session.query(AIConversation).count(), 0)

    def test_complete_stream_is_recorded_once_without_estimate(self):
        response = self.client.post("/ai/chat/stream", json={"message": "Oi"})
        self.assertIn("done", dict(sse_events(response.text)))
        [row] = self.rows()
        self.assertFalse(row.tokens_estimated)


class DailyBriefTests(UsageCreditsBase):
    def steps(self):
        return [("Aurora", [SimpleNamespace(tier="critical", message="Regar hoje.", action="watering")])]

    def test_brief_text_comes_from_the_model_and_is_measured_for_free(self):
        self.llm.ainvoke = AsyncMock(return_value=AIMessage(
            content=" HOJE você precisa regar a Aurora. Bora? ", usage_metadata=usage(800, 60),
            response_metadata={"model_name": "gemini-3.5-flash-lite"},
        ))
        text = run(daily_brief._generate_brief_text(self.steps(), self.db, self.owner.id))
        self.assertEqual(text, "HOJE você precisa regar a Aurora. Bora?")
        [row] = self.session.scalars(select(AIUsage)).all()
        self.assertEqual((row.feature, row.user_id, row.quote_id), ("daily_brief", self.owner.id, None))
        self.assertAlmostEqual(float(row.cost_usd), (800 * 0.30 + 60 * 2.50) / 1e6, places=8)
        self.assertEqual(self.session.scalars(select(CreditQuote)).all(), [])

    def test_brief_falls_back_to_the_rule_text_when_the_model_fails(self):
        self.llm.ainvoke = AsyncMock(side_effect=RuntimeError("fora do ar"))
        self.assertEqual(run(daily_brief._generate_brief_text(self.steps(), self.db, self.owner.id)), "Regar hoje.")

    def test_brief_reads_block_content(self):
        self.llm.ainvoke = AsyncMock(return_value=AIMessage(content=[{"type": "text", "text": "Tudo certo."}]))
        self.assertEqual(run(daily_brief._generate_brief_text(self.steps(), self.db, self.owner.id)), "Tudo certo.")


class EmbeddingTests(UsageCreditsBase):
    def setUp(self):
        super().setUp()
        self.session.add(AIModelPrice(id=uuid.uuid4(), provider="gemini", model="gemini-embedding-001",
                                      input_usd_per_m=0.15, output_usd_per_m=0))
        self.session.commit()

    def test_record_embedding_estimates_tokens_and_does_not_touch_a_meter(self):
        cost = run(ai_usage.record_embedding(["a" * 4000], feature="knowledge_search", provider="gemini",
                                             model="models/gemini-embedding-001", user_id=self.owner.id))
        self.assertEqual(cost, Decimal("0.00015000"))
        [row] = self.session.scalars(select(AIUsage)).all()
        self.assertEqual((row.model, row.input_tokens, row.output_tokens, row.tokens_estimated, row.quote_id),
                         ("gemini-embedding-001", 1000, 0, True, None))

    def test_knowledge_search_records_the_query_embedding_for_the_user(self):
        from app.rag import retriever

        config = SimpleNamespace(embedding_provider="gemini", embedding_model="models/gemini-embedding-001",
                                 embedding_dimensions=768)
        db = MagicMock()
        db.execute = AsyncMock(return_value=MagicMock(fetchall=lambda: []))
        with patch("app.services.rag.get_ai_context", new=AsyncMock(return_value=(config, None, None))), \
                patch("app.services.ai_provider.embed_query", new=AsyncMock(return_value=[0.1, 0.2])):
            self.assertEqual(run(retriever.retrieve_chunks(db, "como regar", None, user_id=self.owner.id)), [])
        [row] = self.session.scalars(select(AIUsage)).all()
        self.assertEqual((row.feature, row.user_id, row.input_tokens), ("knowledge_search", self.owner.id, 3))

    def test_admin_report_counts_estimated_calls(self):
        run(ai_usage.record_embedding(["oi"], feature="knowledge_search", provider="gemini",
                                      model="gemini-embedding-001"))
        from app.api.v1 import admin_ai_usage
        report = run(admin_ai_usage.usage_report(days=1, _=None, db=self.db))
        [group] = [g for g in report.by_feature if g.key == "knowledge_search"]
        self.assertEqual((group.calls, group.estimated_calls), (1, 1))

    def test_estimates_count_text_blocks_and_images(self):
        message = HumanMessage(content=[{"type": "text", "text": "abcdefgh"},
                                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,x"}}])
        self.assertEqual(ai_usage.estimate_prompt_tokens([message]), 2 + ai_usage.TOKENS_PER_IMAGE)
