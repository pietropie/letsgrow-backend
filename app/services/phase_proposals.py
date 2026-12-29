"""
Proposta de fase do Bobby (UX item 35): ele percebe que a planta deve ter mudado de fase e PERGUNTA.

A fase só muda quando a pessoa confirma, pelo mesmo caminho do registro manual (diário +
apply_phase_event). A colheita nunca é proposta: confirmar arquivaria a planta.

As propostas ficam em `bob_recommendations` com kind='phase', uma linha por planta e por motivo
(`action` = "fase:motivo"), e no máximo uma aberta por planta. Os leitores de tarefas filtram kind='task'.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bob import BobRecommendation
from app.models.event import GrowEvent
from app.models.grow import Grow
from app.models.plant import Plant
from app.services.brazil_time import BRAZIL_TZ, brazil_today
from app.services.plant_cycle import (
    AUTO_VEG_LAST_DAY, GERMINATION_LAST_DAY, SEEDLING_LAST_DAY, plant_type,
)
from app.services.plant_phase import PHASE_ORDER, apply_phase_event
from app.services.strain_images import StrainFacts

KIND = "phase"
FLOWER_LIGHT_MINUTES = 12 * 60      # Brain/wiki/concepts/ciclo-de-vida.md: 12/12
OUTDOOR_FROM_DAY = 42               # pré-flores perto da 6ª semana (sexagem)
OUTDOOR_MONTHS = range(2, 9)        # 1/fev a 31/ago, janela do Sul e Sudeste
SNOOZE_DAYS, LONG_SNOOZE_DAYS = 7, 14
MAX_REFUSALS = 3

# fase -> registro do diário que a inicia (o inverso de plant_phase.PHASE_EVENTS)
_EVENT_TYPE = {"germination": "germination", "seedling": "seedling", "veg": "veg", "flower": "flip"}
_TITLES = {
    "germination": "Parece que está germinando. Confirmar?",
    "seedling": "Parece que já é muda. Confirmar?",
    "veg": "Parece que entrou em vegetativo. Confirmar?",
    "flower": "Parece que entrou em floração. Confirmar?",
}


class ProposalError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass(frozen=True)
class Target:
    phase: str
    rule: str       # age | flip | light | season

    @property
    def action(self) -> str:
        return f"{self.phase}:{self.rule}"


def _rank(phase: str | None) -> int:
    return PHASE_ORDER.index(phase) if phase in PHASE_ORDER else 0


def _day(plant: Plant, today: date) -> int | None:
    start = plant.germination_date
    return (today - start).days + 1 if start is not None and start <= today else None


# ─── Regras ──────────────────────────────────────────────────────────────────

def _expected(plant: Plant, grow: Grow, kind: str | None, day: int | None, past: bool, today: date) -> Target | None:
    flip = plant.flip_date
    if kind == "photo" and flip is not None and flip <= today and (
            plant.germination_date is None or flip >= plant.germination_date):
        return Target("flower", "flip")
    if kind != "auto":
        grown = plant.current_phase == "veg" or (day is not None and day > SEEDLING_LAST_DAY)
        minutes = grow.photoperiod_light_minutes
        if grow.grow_type == "indoor" and grown and minutes and minutes <= FLOWER_LIGHT_MINUTES:
            return Target("flower", "light")
        if (kind == "photo" and grow.grow_type != "indoor" and day is not None and day >= OUTDOOR_FROM_DAY
                and today.month in OUTDOOR_MONTHS):
            return Target("flower", "season")
    if day is None or past:  # passou da estimativa: a idade não diz mais nada
        return None
    if day <= GERMINATION_LAST_DAY:
        return Target("germination", "age")
    if day <= SEEDLING_LAST_DAY:
        return Target("seedling", "age")
    return Target("flower" if kind == "auto" and day > AUTO_VEG_LAST_DAY else "veg", "age")


def expected_phase(plant: Plant, grow: Grow, strain: StrainFacts | None, total: int | None, today: date) -> Target | None:
    """Fase que a planta já deve ter alcançado, só quando está à frente da registrada."""
    if not plant.is_active or plant.harvest_date is not None:
        return None
    day = _day(plant, today)
    past = total is not None and day is not None and day > total
    target = _expected(plant, grow, plant_type(plant, strain)[0], day, past, today)
    return target if target and _rank(target.phase) > _rank(plant.current_phase) else None


# ─── Abrir, trocar e fechar (roda no refresh, nunca em um GET) ───────────────

def _close(rec: BobRecommendation, outcome: str) -> None:
    rec.followed_up = True
    rec.outcome = outcome


async def sync(db: AsyncSession, plant: Plant, grow: Grow, strain: StrainFacts | None, total: int | None, today: date) -> None:
    """Deixa aberta só a proposta que vale hoje. Com a planta travada; não faz commit."""
    target = expected_phase(plant, grow, strain, total, today)
    rows = {r.action: r for r in (await db.execute(
        select(BobRecommendation).where(BobRecommendation.plant_id == plant.id, BobRecommendation.kind == KIND)
        .execution_options(populate_existing=True)
    )).scalars().all()}
    for rec in rows.values():
        if not rec.followed_up and (target is None or rec.action != target.action):
            _close(rec, "superseded" if target else "closed")
    await db.flush()  # fecha antes de abrir: o índice único só aceita uma aberta por planta
    if target is None:
        return

    now = datetime.now(timezone.utc)
    rec = rows.get(target.action)
    if rec is None:
        db.add(BobRecommendation(
            user_id=plant.user_id, plant_id=plant.id, plant_name=plant.display_name or plant.strain_name or "Planta",
            kind=KIND, action=target.action, recommended_at=now,
            deadline=now,  # já vencida: o código antigo, durante o deploy, ignora tarefas vencidas
            payload={"from_phase": plant.current_phase, "to_phase": target.phase, "rule": target.rule},
        ))
    elif rec.followed_up and rec.outcome != "declined":
        if rec.outcome == "confirmed":
            # A pessoa confirmou e depois voltou a fase: vale como um "Ainda não".
            rec.dismiss_count = max(rec.dismiss_count, 1)
            rec.snoozed_until = now + timedelta(days=SNOOZE_DAYS)
        rec.followed_up, rec.fulfilled_at, rec.outcome, rec.recommended_at = False, None, None, now
        rec.payload = {**rec.payload, "from_phase": plant.current_phase}
    await db.flush()


# ─── Leitura ─────────────────────────────────────────────────────────────────

def _aware(when: datetime | None) -> datetime | None:
    return when.replace(tzinfo=timezone.utc) if when is not None and when.tzinfo is None else when


def _snoozed(rec: BobRecommendation) -> bool:
    until = _aware(rec.snoozed_until)
    return until is not None and until > datetime.now(timezone.utc)


def _applies(rec: BobRecommendation, plant: Plant) -> bool:
    return (not rec.followed_up and plant.is_active and plant.harvest_date is None
            and _rank(rec.payload["to_phase"]) > _rank(plant.current_phase))


def _reason(plant: Plant, rule: str, today: date) -> str:
    if rule == "flip":
        return f"Flip registrado em {plant.flip_date.strftime('%d/%m/%Y')}." if plant.flip_date else "Flip registrado."
    if rule == "light":
        return "A luz do ambiente está em 12 horas por dia ou menos."
    if rule == "season":
        return "Se sim, ela entrou em floração."
    day = _day(plant, today)
    if day is None:
        return "Pela idade da planta."
    return f"Dia {day} de uma automática." if plant.strain_type == "auto" else f"Dia {day} desde a germinação."


def proposal_out(rec: BobRecommendation, plant: Plant, today: date) -> dict:
    to, rule = rec.payload["to_phase"], rec.payload["rule"]
    name = plant.display_name or plant.strain_name or "planta"
    question = rule == "season"
    suggested = today
    if to == "germination" and plant.germination_date:
        suggested = plant.germination_date
    elif rule == "flip" and plant.flip_date:
        suggested = plant.flip_date
    return {
        "id": rec.id, "from_phase": plant.current_phase, "to_phase": to,
        "title": f"Já apareceram pelinhos brancos nos nós da {name}?" if question else _TITLES[to],
        "reason": _reason(plant, rule, today), "suggested_date": suggested, "min_date": plant.germination_date,
        "style": "question" if question else "statement",
    }


async def open_proposal(db: AsyncSession, plant: Plant, today: date | None = None) -> dict | None:
    """A proposta que a tela mostra agora; silenciada ou já resolvida, nenhuma."""
    rec = (await db.execute(select(BobRecommendation).where(
        BobRecommendation.plant_id == plant.id, BobRecommendation.kind == KIND,
        BobRecommendation.followed_up.is_(False),
    ))).scalar_one_or_none()
    if rec is None or _snoozed(rec) or not _applies(rec, plant):
        return None
    return proposal_out(rec, plant, today or brazil_today())


async def flower_proposed(db: AsyncSession, plant: Plant) -> bool:
    """Com a pergunta da floração na tela, a dica "avalie o flip" se cala."""
    if plant.strain_type == "auto" or _rank(plant.current_phase) >= _rank("flower"):
        return False
    proposal = await open_proposal(db, plant)
    return proposal is not None and proposal["to_phase"] == "flower"


async def refused_phases(db: AsyncSession, plant_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Fase da proposta atual de cada planta, quando a pessoa respondeu "Ainda não"."""
    ids = list(plant_ids)
    if not ids:
        return {}
    rows = (await db.execute(
        select(BobRecommendation).where(BobRecommendation.plant_id.in_(ids), BobRecommendation.kind == KIND)
        .order_by(BobRecommendation.recommended_at)
    )).scalars().all()
    current = {r.plant_id: r for r in rows}  # a mais nova vence
    return {pid: r.payload["to_phase"] for pid, r in current.items()
            if r.dismiss_count and r.outcome in (None, "declined")}


def capped(estimate: str | None, refused: str | None) -> str | None:
    """"Ainda não" vale também para a fase estimada: ela fica na anterior até haver outro sinal."""
    if estimate is None or refused in (None, "germination") or _rank(estimate) < _rank(refused):
        return estimate
    return PHASE_ORDER[_rank(refused) - 1]


# ─── Resposta da pessoa ──────────────────────────────────────────────────────

async def _locked(db: AsyncSession, plant_id: uuid.UUID, proposal_id: uuid.UUID, user_id: uuid.UUID):
    """(planta, proposta) do dono, travadas nesta ordem, a mesma do refresh."""
    plant = (await db.execute(
        select(Plant).where(Plant.id == plant_id, Plant.user_id == user_id)
        .with_for_update().execution_options(populate_existing=True)
    )).scalar_one_or_none()
    rec = (await db.execute(
        select(BobRecommendation).where(
            BobRecommendation.id == proposal_id, BobRecommendation.plant_id == plant_id,
            BobRecommendation.user_id == user_id, BobRecommendation.kind == KIND,
        ).with_for_update().execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if plant is None or rec is None:
        raise ProposalError(404, "Proposta não encontrada")
    return plant, rec


async def confirm(
    db: AsyncSession, plant_id: uuid.UUID, proposal_id: uuid.UUID, user_id: uuid.UUID, when: date | None,
) -> tuple[Plant, GrowEvent | None]:
    """Registra a fase no diário. Repetir a mesma confirmação não cria outro registro (evento None)."""
    plant, rec = await _locked(db, plant_id, proposal_id, user_id)
    if rec.outcome == "confirmed" and (when is None or when.isoformat() == rec.payload.get("confirmed_date")):
        return plant, None
    if _snoozed(rec) or not _applies(rec, plant):
        raise ProposalError(409, "Esta proposta não vale mais")
    today = brazil_today()
    day = when or proposal_out(rec, plant, today)["suggested_date"]
    if day > today or (plant.germination_date and day < plant.germination_date):
        raise ProposalError(422, "Escolha uma data entre a germinação e hoje")

    now = datetime.now(timezone.utc)
    to = rec.payload["to_phase"]
    event = GrowEvent(
        plant_id=plant.id, event_type=_EVENT_TYPE[to],
        event_date=now if day == today else datetime.combine(day, time(12), BRAZIL_TZ).astimezone(timezone.utc),
        event_metadata={"origin": "bobby_proposal", "proposal_id": str(rec.id)},
    )
    db.add(event)
    apply_phase_event(plant, event.event_type, event.event_date)
    _close(rec, "confirmed")
    rec.fulfilled_at = now
    rec.payload = {**rec.payload, "confirmed_date": day.isoformat()}
    await db.commit()
    return plant, event


async def dismiss(db: AsyncSession, plant_id: uuid.UUID, proposal_id: uuid.UUID, user_id: uuid.UUID) -> datetime | None:
    """"Ainda não": silencia. Devolve até quando, ou None quando o Bobby não pergunta mais."""
    plant, rec = await _locked(db, plant_id, proposal_id, user_id)
    if rec.outcome == "declined":
        return None
    if not _applies(rec, plant):
        raise ProposalError(409, "Esta proposta não vale mais")
    if _snoozed(rec):  # toque repetido não conta duas vezes
        return _aware(rec.snoozed_until)
    rec.dismiss_count += 1
    if rec.dismiss_count >= MAX_REFUSALS:
        _close(rec, "declined")
        rec.snoozed_until = None
    else:
        long = rec.payload["rule"] == "season" or rec.dismiss_count > 1
        rec.snoozed_until = datetime.now(timezone.utc) + timedelta(days=LONG_SNOOZE_DAYS if long else SNOOZE_DAYS)
    await db.commit()
    return _aware(rec.snoozed_until)
