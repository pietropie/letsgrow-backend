"""Modelos Gemini 3 ou mais novos: o langchain-google-genai devolve `content` como lista de blocos.

Ex.: [{"type": "text", "text": "...", "extras": {"signature": "..."}}], as vezes com um bloco
"thinking" antes. Antes da correcao, `.strip()` / `.find()` nessa lista viravam erro 500.
"""
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage
from sqlalchemy import select

import test_sem_api as sem
from app.models.base import Base
from app.models.knowledge import AIConversation, KnowledgeChunk
from app.services import ai_provider
from app.services.rag import analyze_event_photos
from test_sem_api import run


def blocks(text: str) -> list:
    return [
        {"type": "thinking", "thinking": "pensando...", "signature": "c2ln"},
        {"type": "text", "text": text, "extras": {"signature": "c2ln"}},
    ]


class BlockLLM:
    def __init__(self, text: str):
        self.text = text

    async def ainvoke(self, messages):
        return AIMessage(content=blocks(self.text))


class ResponseTextTests(sem.Base_):
    def test_joins_only_the_text_blocks(self):
        self.assertEqual(ai_provider.response_text(AIMessage(content=blocks("Oi"))), "Oi")
        self.assertEqual(ai_provider.response_text([{"type": "text", "text": "a"}, "b",
                                                    {"type": "executable_code", "executable_code": "x"}]), "ab")
        self.assertEqual(ai_provider.response_text("texto"), "texto")
        self.assertEqual(ai_provider.response_text(None), "")


class AdminBase(sem.Base_):
    def setUp(self):
        super().setUp()
        Base.metadata.create_all(self.engine, tables=[KnowledgeChunk.__table__])
        self.conversation = AIConversation(
            id=uuid.uuid4(), user_id=self.owner.id, title="Rega",
            messages=[{"role": "user", "content": "Como regar?"}, {"role": "assistant", "content": "Quando o vaso estiver leve."}],
        )
        self.session.add(self.conversation)
        self.session.commit()
        self.llm = BlockLLM("[]")
        config = SimpleNamespace(provider="gemini", chat_model="gemini-3.5-flash-lite")
        self.enterContext(patch("app.services.rag.get_ai_context", new=AsyncMock(side_effect=lambda db: (config, self.llm, None))))
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.v1 import admin_ai
        from app.database import get_db

        app = FastAPI()
        app.include_router(admin_ai.router, prefix="/admin")
        app.dependency_overrides[get_db] = lambda: self.db
        self.admin_client = TestClient(app)
        self.addCleanup(self.admin_client.close)

    def extract(self):
        return self.admin_client.post(f"/admin/ai/conversations/{self.conversation.id}/extract", headers=self.admin())


class ExtractTests(AdminBase):
    def test_block_content_with_insights_creates_drafts(self):
        self.llm.text = '```json\n[{"content": "Regue quando o vaso estiver leve.", "source_type": "technique", ' \
                        '"tags": ["rega"], "phase_relevance": ["veg"], "confidence": 0.8, "reasoning": "dica"}]\n```'
        response = self.extract()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["chunks_created"], 1)
        chunk = self.session.scalars(select(KnowledgeChunk)).one()
        self.assertEqual((chunk.content, chunk.source_type, chunk.status), ("Regue quando o vaso estiver leve.", "technique", "draft"))

    def test_no_insights_is_a_valid_result(self):
        response = self.extract()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["chunks_created"], 0)

    def test_malformed_items_are_skipped_and_fields_cleaned(self):
        self.llm.text = ('[1, "texto", {"content": ""}, {"content": "  Ok.  ", "source_type": "inventado", '
                         '"confidence": "alta", "tags": "rega", "phase_relevance": [1, "veg"]}]')
        response = self.extract()
        self.assertEqual(response.status_code, 200, response.text)
        chunk = self.session.scalars(select(KnowledgeChunk)).one()
        self.assertEqual((chunk.content, chunk.source_type, chunk.confidence_score, chunk.tags, chunk.phase_relevance),
                         ("Ok.", "user_experience", 0.5, None, ["veg"]))

    def test_invalid_json_is_a_clear_error_without_the_raw_output(self):
        self.llm.text = "Não encontrei nada {quebrado"
        response = self.extract()
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("quebrado", response.text)
        self.assertEqual(self.session.scalars(select(KnowledgeChunk)).all(), [])


class ImproveTests(AdminBase):
    def test_block_content_returns_the_suggestions(self):
        self.llm.text = '["a", "b", 3]'
        response = self.admin_client.post("/admin/ai/injection-message/improve", json={"current_message": "x"}, headers=self.admin())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["suggestions"], ["a", "b"])


class ChatAndPhotoTests(sem.Base_):
    def setUp(self):
        super().setUp()
        self.llm = BlockLLM("Resposta em blocos.")
        config = SimpleNamespace(provider="gemini", chat_model="gemini-3.5-flash-lite")
        self.enterContext(patch("app.services.rag.get_ai_context", new=AsyncMock(side_effect=lambda db: (config, self.llm, None))))
        self.enterContext(patch("app.services.rag.retrieve_chunks", new=AsyncMock(return_value=[])))

    def test_chat_reply_is_plain_text(self):
        response = self.client.post("/ai/chat", json={"message": "Oi"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["reply"], "Resposta em blocos.")

    def test_photo_analysis_parses_json_inside_blocks(self):
        self.llm.text = '```json\n{"status": "ok", "resumo": "Saudável.", "problemas": [], "recomendacoes": ["Manter"]}\n```'
        event = SimpleNamespace(photo_keys=["a.jpg"], id=uuid.uuid4())
        with patch("app.services.rag._read_photo_object", return_value=(b"x", "image/jpeg")), \
                patch("app.services.rag._build_photo_analysis_prompt", return_value="Analise"):
            result = run(analyze_event_photos(self.db, plant=self.plant, event=event))
        self.assertEqual((result["status"], result["resumo"], result["recomendacoes"]), ("ok", "Saudável.", ["Manter"]))


class PhotoAnalysisChargeTests(unittest.TestCase):
    """Falha depois da reserva (inclusive ao montar a resposta): nada e cobrado e a reserva volta."""

    def setUp(self):
        import test_private_access as support

        self.f = support.PrivateAccessTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.addCleanup(self.f.tearDown)
        self.f.event.photo_keys = [self.f.own_key]
        self.f.session.commit()

    def analyze(self, analysis):
        reservation = SimpleNamespace(id=uuid.uuid4(), cost=10)
        self.quote = SimpleNamespace(id=reservation.id)
        import test_private_access as support

        db_type = support.AsyncSessionAdapter
        with patch("app.services.rag.analyze_event_photos", new=analysis), \
                patch("app.api.v1.credits.start_paid_task", new=AsyncMock(return_value=reservation)), \
                patch("app.services.credits.capture", new=AsyncMock()) as capture, \
                patch("app.services.credits.release", new=AsyncMock()) as release, \
                patch.object(db_type, "get", new=AsyncMock(return_value=self.quote), create=True), \
                patch("app.api.v1.plants.logger"):
            response = self.f.client.post(f"/plants/{self.f.plant}/events/{self.f.event.id}/analyze")
        return response, capture, release

    def test_model_without_text_releases_and_does_not_charge(self):
        response, capture, release = self.analyze(AsyncMock(side_effect=RuntimeError("O modelo respondeu sem texto")))
        self.assertEqual(response.status_code, 502)
        capture.assert_not_awaited()
        release.assert_awaited_once()
        self.assertIs(release.await_args.args[1], self.quote)

    def test_unusable_analysis_releases_and_does_not_charge(self):
        broken = {"status": "ok", "resumo": None, "problemas": [], "recomendacoes": []}
        response, capture, release = self.analyze(AsyncMock(return_value=broken))
        self.assertEqual(response.status_code, 502)
        capture.assert_not_awaited()
        release.assert_awaited_once()

    def test_good_analysis_is_charged(self):
        good = {"status": "ok", "resumo": "Saudável.", "problemas": [], "recomendacoes": []}
        response, capture, release = self.analyze(AsyncMock(return_value=good))
        self.assertEqual(response.status_code, 200, response.text)
        capture.assert_awaited_once()
        release.assert_not_awaited()
        self.assertEqual(response.json()["credits_charged"], 10)
