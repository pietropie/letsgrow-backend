"""
Consumo de IA por chamada e preco de cada modelo (fase 1 dos creditos por consumo).

Uso interno: nada daqui aparece para o cliente (sem nome de modelo, fornecedor ou tokens).
Cada chamada ao modelo de chat grava uma linha em ai_usage com os tokens que o fornecedor
informou e o custo em dolar calculado com o preco vigente em ai_model_prices.
"""
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

# Recursos que chamam o modelo de chat. Os de admin nao sao do cliente.
AI_FEATURES = {
    "chat": "Mensagem ao Bobby",
    "chat_text_retry": "Mensagem ao Bobby (nova tentativa só com texto)",
    "photo_analysis": "Análise de fotos do diário",
    "admin_extract": "Admin: extração de conversa",
    "admin_improve": "Admin: melhorar mensagem",
    "daily_brief": "Resumo diário do Bobby (grátis)",
    "knowledge_search": "Busca na base de conhecimento (embedding)",
    "knowledge_index": "Indexação da base de conhecimento (embedding)",
    "admin_embedding": "Admin: aprovar trecho e testar a busca (embedding)",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AIModelPrice(Base, TimestampMixin):
    __tablename__ = "ai_model_prices"
    __table_args__ = (UniqueConstraint("provider", "model", name="uq_ai_model_prices_provider_model"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    # USD por 1 milhao de tokens. A saida inclui o raciocinio (os fornecedores cobram assim).
    input_usd_per_m: Mapped[float] = mapped_column(Numeric(10, 4), nullable=False)
    cached_input_usd_per_m: Mapped[float | None] = mapped_column(Numeric(10, 4), nullable=True)
    output_usd_per_m: Mapped[float] = mapped_column(Numeric(10, 4), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    checked_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)


class AIUsage(Base):
    __tablename__ = "ai_usage"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # SET NULL: o consumo continua na conta de custo depois que a conta e excluida
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    feature: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    # Cobranca a que a chamada pertence (null = chamada que nao cobra)
    quote_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("credit_quotes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    # Modelo configurado no admin e o que o fornecedor diz ter respondido (podem diferir)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    response_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Inclui o raciocinio; reasoning_tokens e so o detalhe
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # True = tokens estimados pelo tamanho do texto (resposta cancelada no meio, embeddings:
    # o fornecedor nao informou a contagem)
    tokens_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # null = modelo sem preco cadastrado na hora da chamada
    cost_usd: Mapped[float | None] = mapped_column(Numeric(14, 8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False, index=True)
