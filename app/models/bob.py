"""Models para o sistema de accountability e anomalias do Bob."""
import uuid
from datetime import datetime, timezone, timedelta

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSON, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class BobRecommendation(Base):
    """Tarefa sugerida (kind='task') ou proposta de fase (kind='phase', services/phase_proposals.py)."""
    __tablename__ = "bob_recommendations"
    __table_args__ = (Index(
        "uq_bob_recommendations_open_phase", "plant_id", unique=True,
        postgresql_where=text("kind = 'phase' AND followed_up = false"),
        sqlite_where=text("kind = 'phase' AND followed_up = 0"),
    ),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    plant_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("plants.id", ondelete="SET NULL"), nullable=True
    )
    plant_name: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    recommended_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    followed_up: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    kind: Mapped[str] = mapped_column(String(10), default="task", server_default="task", nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dismiss_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    # confirmed | declined | superseded | closed; null = aberta
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)


class BobAnomaly(Base):
    __tablename__ = "bob_anomalies"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    plant_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("plants.id", ondelete="SET NULL"), nullable=True
    )
    anomaly_type: Mapped[str] = mapped_column(String(50), nullable=False)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    details: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class BobChange(Base):
    """O que o Bobby mudou sozinho (só estimativas), com valor anterior, novo, motivo e desfazer."""
    __tablename__ = "bob_changes"
    __table_args__ = (CheckConstraint("(plant_id IS NULL) <> (grow_id IS NULL)", name="ck_bob_changes_one_owner"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # planta (duração do ciclo) OU ambiente (metas sugeridas)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("plants.id", ondelete="CASCADE"), nullable=True
    )
    grow_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("grows.id", ondelete="CASCADE"), nullable=True
    )
    # cycle_total_days | target_phase
    field: Mapped[str] = mapped_column(String(30), nullable=False)
    old_value: Mapped[dict | int | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    new_value: Mapped[dict | int | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    rule: Mapped[str] = mapped_column(String(30), nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    evidence: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BobMemory(Base, TimestampMixin):
    """Preferencia informada pelo proprio usuario e usada no prompt do Bobby."""
    __tablename__ = "bob_memories"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(String(300), nullable=False)
    # Somente "user" nesta versao: nada e extraido automaticamente das conversas.
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="user")


class BobFeedback(Base):
    """Correcao de contexto (de um alerta) ou avaliacao de uma resposta do chat; revisada no admin."""
    __tablename__ = "bob_feedback"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    alert_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    plant_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("plants.id", ondelete="SET NULL"), nullable=True
    )
    grow_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("grows.id", ondelete="SET NULL"), nullable=True
    )
    evidence_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Avaliacao de uma resposta do chat (B3/B7): conversa, id da mensagem, gostei/nao gostei e motivo
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # up | down
    rating: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # wrong_record | missing_context | not_helpful | other
    reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # new | reviewed
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="new")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
