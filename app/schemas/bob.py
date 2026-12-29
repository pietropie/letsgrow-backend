"""
Schemas Pydantic para o endpoint /plants/bob-alerts.
"""

import uuid
from datetime import date, datetime
from datetime import date as DateType
from typing import Any, Literal

from pydantic import BaseModel


class BobEvidence(BaseModel):
    """Registro usado por uma observacao do Bobby."""
    kind: Literal["event", "environment_reading", "sensor_reading", "plant"]
    id: str
    observed_at: str | None = None      # ISO 8601; nulo para datas cadastradas na planta
    source: Literal["manual", "sensor"] | None = None
    plant_id: str | None = None
    grow_id: str | None = None
    values: dict = {}


class BobAlertResponse(BaseModel):
    alert_id: str           # determinístico: "{plant_id}:{action}:{date}"
    plant_id: str           # UUID como string
    plant_name: str
    tier: Literal["critical", "anomaly", "attention", "info"]
    action: str
    message: str
    reason: str
    # Registros citados pela regra. Vazio = a regra nao consegue citar a base.
    evidence: list[BobEvidence] = []


class BobbyChangeOut(BaseModel):
    """Uma estimativa que mudou (UX item 35): pelo Bobby ou por um dado que a pessoa editou."""
    id: uuid.UUID
    plant_id: uuid.UUID | None
    grow_id: uuid.UUID | None
    field: Literal["cycle_total_days", "target_phase"]
    old_value: Any = None       # dias (planta) ou {"phase", "basis"} (ambiente)
    new_value: Any = None
    old_label: str
    new_label: str
    origin: Literal["bobby", "person"]  # person = "Informado por você": corrige-se o dado, sem Desfazer
    rule: str
    reason: str
    created_at: datetime
    undone_at: datetime | None
    can_undo: bool


class PhaseProposalOut(BaseModel):
    """Mudança de fase que o Bobby percebeu; só vale se a pessoa confirmar."""
    id: uuid.UUID
    from_phase: str
    to_phase: Literal["germination", "seedling", "veg", "flower"]
    title: str
    reason: str
    suggested_date: date
    min_date: date | None           # germinação; nula quando não informada
    style: Literal["statement", "question"]


class PhaseProposalConfirm(BaseModel):
    date: DateType | None = None    # nula = a data sugerida


class PhaseProposalDismissed(BaseModel):
    snoozed_until: datetime | None  # nula = não pergunta mais


class BobAlertsResponse(BaseModel):
    alerts: list[BobAlertResponse]
    total: int
    has_critical: bool
