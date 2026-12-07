"""Quando a foto não pode ser lida, o Bobby responde só pelo texto e avisa o usuário
sem citar modelo, provedor de IA ou como a resposta é montada."""
import asyncio
import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.services import rag

FORBIDDEN = re.compile(r"gemini|claude|openai|gpt|anthropic|modelo|provedor|administrador|painel|base de conhecimento",
                       re.IGNORECASE)


class FakeLLM:
    """Falha quando a mensagem tem imagem; responde quando é só texto."""

    def __init__(self):
        self.calls = []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        if messages == "with-image":
            raise RuntimeError("vision not supported")
        return SimpleNamespace(content="Resposta pelo texto.")

    async def astream(self, messages):
        if messages == "with-image":
            raise RuntimeError("vision not supported")
        for piece in ("Resposta ", "pelo texto."):
            yield SimpleNamespace(content=piece)


def _prepared():
    return rag.PreparedChat(lc_messages="with-image", text_only_messages="text-only", sources=[],
                            record_count=0, has_images=True)


class VisionFallbackTests(unittest.TestCase):
    def setUp(self):
        self.llm = FakeLLM()
        self.enterContext(patch.object(rag, "get_ai_context", AsyncMock(return_value=(None, self.llm, None))))

    def test_note_is_neutral(self):
        self.assertNotRegex(rag.VISION_FALLBACK_NOTE, FORBIDDEN)
        self.assertIn("tente enviar a foto de novo", rag.VISION_FALLBACK_NOTE)

    def test_run_chat_retries_without_image_and_adds_note(self):
        answer = asyncio.run(rag.run_chat(None, _prepared()))
        self.assertEqual(answer, "Resposta pelo texto." + rag.VISION_FALLBACK_NOTE)
        self.assertEqual(self.llm.calls, ["with-image", "text-only"])
        self.assertNotRegex(answer, FORBIDDEN)

    def test_stream_chat_retries_without_image_and_adds_note(self):
        async def collect():
            return [piece async for piece in rag.stream_chat(None, _prepared())]

        pieces = asyncio.run(collect())
        self.assertEqual("".join(pieces), "Resposta pelo texto." + rag.VISION_FALLBACK_NOTE)


if __name__ == "__main__":
    unittest.main()
