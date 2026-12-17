"""
Registro do consumo de IA por chamada e medidor da tarefa (cobranca por uso).

- extract_usage le o usage_metadata que o LangChain preenche para Gemini, Anthropic e os
  clientes compativeis com a OpenAI (no streaming, a soma dos pedacos traz o total).
- record grava uma linha em ai_usage numa sessao propria: nao mexe na transacao de quem
  chama e nunca derruba a resposta ao cliente (qualquer erro vira so um aviso no log).
- Sem usage_metadata (modelo falso nos testes, fornecedor que nao informa), nada e gravado.
- UsageMeter soma o custo das chamadas de uma tarefa (ex.: resposta com foto + nova tentativa
  so com texto); a captura dos creditos usa esse total. `complete` fica falso se alguma
  chamada nao teve custo conhecido (sem tokens, sem preco ou erro ao gravar).
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from decimal import Decimal

from sqlalchemy import select

from app.models.ai_usage import AIModelPrice, AIUsage

logger = logging.getLogger(__name__)

_RECORD_TIMEOUT = 5.0


class UsageMeter:
    def __init__(self, quote_id=None):
        self.quote_id = quote_id
        self.calls = 0
        self.cost_usd = Decimal(0)
        self.complete = True

    def add(self, cost: Decimal | None) -> None:
        self.calls += 1
        if cost is None:
            self.complete = False
        else:
            self.cost_usd += cost

    @property
    def known_cost(self) -> Decimal | None:
        """Custo total, ou None se nenhuma chamada teve custo conhecido."""
        if self.calls == 0 or (not self.complete and self.cost_usd == 0):
            return None
        return self.cost_usd


def _session_factory():
    from app.database import AsyncSessionLocal

    return AsyncSessionLocal()


def extract_usage(message) -> dict | None:
    usage = getattr(message, "usage_metadata", None) or {}
    input_tokens = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
    if input_tokens <= 0 and output_tokens <= 0:
        return None
    input_details = usage.get("input_token_details") or {}
    output_details = usage.get("output_token_details") or {}
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": int(input_details.get("cache_read") or 0),
        "output_tokens": output_tokens,
        "reasoning_tokens": int(output_details.get("reasoning") or 0),
    }


def response_model_of(message) -> str | None:
    metadata = getattr(message, "response_metadata", None) or {}
    name = metadata.get("model_name") or metadata.get("model")
    if not name:
        return None
    name = str(name)
    if name.startswith("models/"):  # Gemini devolve "models/<id>"
        name = name[len("models/"):]
    return name[:100]


def cost_usd(usage: dict, price: AIModelPrice | None) -> Decimal | None:
    """Custo em dolar. A entrada lida do cache sai pelo preco de cache (ou pelo cheio, sem ele)."""
    if price is None:
        return None
    million = Decimal(1_000_000)
    cached = min(usage["cached_input_tokens"], usage["input_tokens"])
    fresh = usage["input_tokens"] - cached
    input_price = Decimal(str(price.input_usd_per_m))
    cached_price = (
        Decimal(str(price.cached_input_usd_per_m)) if price.cached_input_usd_per_m is not None else input_price
    )
    output_price = Decimal(str(price.output_usd_per_m))
    total = (fresh * input_price + cached * cached_price + usage["output_tokens"] * output_price) / million
    return total.quantize(Decimal("0.00000001"))


async def find_price(db, provider: str, *models: str | None) -> AIModelPrice | None:
    """Preco do primeiro modelo da lista que tiver cadastro (o que respondeu, depois o configurado)."""
    for model in models:
        if not model:
            continue
        price = (
            await db.execute(
                select(AIModelPrice).where(AIModelPrice.provider == provider, AIModelPrice.model == model)
            )
        ).scalar_one_or_none()
        if price is not None:
            return price
    return None


async def _write(row_data: dict, provider: str, model: str, response_model: str | None) -> Decimal | None:
    async with _session_factory() as db:
        price = await find_price(db, provider, response_model, model)
        row_data["cost_usd"] = cost_usd(row_data, price)
        db.add(AIUsage(id=uuid.uuid4(), **row_data))
        await db.commit()
        return row_data["cost_usd"]


async def record(
    message, *, feature: str, provider: str, model: str, user_id=None, meter: UsageMeter | None = None,
) -> Decimal | None:
    """Grava o consumo de uma chamada e devolve o custo em USD (None se desconhecido). Nunca levanta erro."""
    cost = None
    try:
        usage = extract_usage(message)
        if usage is None:
            return None
        response_model = response_model_of(message)
        row = {
            "user_id": user_id, "feature": feature, "provider": (provider or "")[:20], "model": (model or "")[:100],
            "response_model": response_model, "quote_id": meter.quote_id if meter else None, **usage,
        }
        cost = await asyncio.wait_for(_write(row, provider, model, response_model), timeout=_RECORD_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 — medicao nunca derruba a resposta
        logger.warning("Consumo de IA não registrado (%s): %s", feature, exc)
    finally:
        if meter is not None:
            meter.add(cost)
    return cost


def merge_chunks(total, chunk):
    """Soma os pedacos do streaming (AIMessageChunk soma conteudo e usage_metadata)."""
    if total is None:
        return chunk
    try:
        return total + chunk
    except TypeError:
        return total
