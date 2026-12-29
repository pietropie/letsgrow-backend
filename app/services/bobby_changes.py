"""
O que o Bobby muda sozinho, com histórico e "Desfazer" (UX item 35, parte 2).

Só entram ESTIMATIVAS: a duração do ciclo da planta e a fase usada nas metas sugeridas do ambiente.
Nada que a pessoa registrou ou ajustou (regas, datas, variedade, `grow_ideal_ranges`) é tocado aqui.

O valor que vale é sempre calculado na leitura, por regra. `bob_changes` guarda o que mudou, quando e
por quê; desfazer uma mudança bloqueia aquela regra com aquela evidência, e só um dado novo a reativa.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bob import BobChange
from app.models.grow import Grow
from app.models.plant import Plant
from app.services import ideal_ranges as ranges
from app.services import phase_proposals as proposals
from app.services.brazil_time import brazil_today
from app.services.plant_cycle import (
    AUTO_CYCLE_DAYS, DEFAULT_FLOWERING_DAYS, PlantCycle, cycle_estimate, cycle_end_date, plant_cycle, strain_cycle_key,
)
from app.services.strain_images import StrainFacts, strain_facts, strain_key

logger = logging.getLogger(__name__)

CYCLE_FIELD = "cycle_total_days"
TARGET_FIELD = "target_phase"
BASELINE = "baseline"  # ponto de partida: guarda o valor, mas não aparece como mudança
UNDOABLE_RULES = {"strain_cycle", "target_phase"}

_TARGET_LABELS = {"seedling": "Metas de muda", "veg": "Metas de vegetativo", "flower": "Metas de floração",
                  "late_flower": "Metas do fim da floração", None: "Sem metas sugeridas"}

_PHASE_NAMES = {"germination": "germinação", "seedling": "muda", "veg": "vegetativo", "flower": "floração",
                "late_flower": "fim da floração", "harvest": "colheita", "drying": "secagem", "curing": "cura"}


# ─── Leitura ─────────────────────────────────────────────────────────────────

async def _history(db: AsyncSession, column, owner_id: uuid.UUID) -> list[BobChange]:
    """Da mais nova para a mais antiga."""
    return list((await db.execute(
        select(BobChange).where(column == owner_id).order_by(BobChange.created_at.desc())
    )).scalars().all())


async def plant_history(db: AsyncSession, plant_id: uuid.UUID) -> list[BobChange]:
    return await _history(db, BobChange.plant_id, plant_id)


async def grow_history(db: AsyncSession, grow_id: uuid.UUID) -> list[BobChange]:
    return await _history(db, BobChange.grow_id, grow_id)


def _newest(history: list[BobChange], field_name: str) -> BobChange | None:
    return next((c for c in history if c.field == field_name), None)


def _recorded(change: BobChange):
    return change.old_value if change.undone_at else change.new_value


def blocked_keys(history: list[BobChange]) -> frozenset[str]:
    return frozenset(c.evidence["key"] for c in history if c.undone_at and (c.evidence or {}).get("key"))


def _label(field_name: str, value) -> str:
    if field_name == TARGET_FIELD:
        return _TARGET_LABELS.get(ranges.PHASE_GROUP.get((value or {}).get("phase")), _TARGET_LABELS[None])
    return "Sem estimativa" if value is None else f"{value} dias"


def change_out(change: BobChange, history: list[BobChange]) -> dict:
    newest = _newest(history, change.field)
    return {
        "id": change.id, "plant_id": change.plant_id, "grow_id": change.grow_id, "field": change.field,
        "old_value": change.old_value, "new_value": change.new_value,
        "old_label": _label(change.field, change.old_value), "new_label": _label(change.field, change.new_value),
        "rule": change.rule, "reason": change.reason, "created_at": change.created_at, "undone_at": change.undone_at,
        # só a mudança que está valendo pode ser desfeita
        "can_undo": change.undone_at is None and change.rule in UNDOABLE_RULES
                    and newest is not None and newest.id == change.id,
    }


def visible(history: list[BobChange]) -> list[dict]:
    return [change_out(c, history) for c in history if c.rule != BASELINE]


async def plant_cycle_view(
    db: AsyncSession, plant: Plant, strain: StrainFacts | None, last_record: datetime | None, today: date,
) -> tuple[PlantCycle, dict | None]:
    """(ciclo da planta com o que foi desfeito, última mudança do Bobby)."""
    history = await plant_history(db, plant.id)
    cycle = plant_cycle(plant, strain, cycle_end_date(plant, last_record, today), today, blocked_keys(history))
    if cycle.phase_estimate:
        refused = (await proposals.refused_phases(db, [plant.id])).get(plant.id)
        cycle = replace(cycle, phase_estimate=proposals.capped(cycle.phase_estimate, refused))
    changes = visible(history)
    return cycle, changes[0] if changes else None


# ─── Metas do ambiente ───────────────────────────────────────────────────────

@dataclass(frozen=True)
class GrowTargets:
    phase: str
    basis: str                      # plants | estimated | assumed | none
    mix: list[dict] = field(default_factory=list)


def _target_phase(
    plant: Plant, strain: StrainFacts | None, refused: str | None, today: date,
) -> tuple[str | None, bool]:
    """(fase que conta para as metas, é estimada?)."""
    if plant.current_phase and plant.current_phase != "unknown":
        return plant.current_phase, False
    phase = proposals.capped(plant_cycle(plant, strain, today, today).phase_estimate, refused)
    # Metas de floração são mais secas: só com o flip ou a fase registrados, nunca pela idade.
    if phase == "flower" and not (plant.strain_type == "photo" and plant.flip_date):
        phase = "veg"
    return phase, True


async def _computed_targets(db: AsyncSession, grow_id: uuid.UUID, today: date) -> GrowTargets:
    plants = (await db.execute(
        select(Plant).where(Plant.grow_id == grow_id, Plant.is_active.is_(True)).order_by(Plant.created_at)
    )).scalars().all()
    unknown = [p for p in plants if p.current_phase == "unknown"]
    facts = await strain_facts(db, [p.strain_name for p in unknown])
    refused = await proposals.refused_phases(db, [p.id for p in unknown])
    counted: list[tuple[Plant, str, bool]] = []
    for plant in plants:
        phase, estimated = _target_phase(plant, facts.get(strain_key(plant.strain_name)), refused.get(plant.id), today)
        if phase:
            counted.append((plant, phase, estimated))
    phase, basis = ranges.grow_phase([p for _, p, _ in counted] or ["unknown"] * bool(plants))
    if basis == "plants" and all(estimated for _, p, estimated in counted if p == phase):
        basis = "estimated"
    mix = [
        {
            "phase": name,
            "count": sum(1 for _, p, _ in counted if p == name),
            "estimated": sum(1 for _, p, estimated in counted if p == name and estimated),
            "plants": [{"id": plant.id, "name": plant.display_name or plant.strain_name or "Planta"}
                       for plant, p, _ in counted if p == name],
        }
        for name in sorted({p for _, p, _ in counted}, key=ranges.phase_rank, reverse=True)
    ]
    return GrowTargets(phase, basis, mix)


def _held(computed: GrowTargets, newest: BobChange | None) -> GrowTargets:
    """Mudança desfeita: ficam as metas anteriores até a fase do ambiente mudar de novo."""
    if newest is None or not newest.undone_at or not newest.old_value:
        return computed
    if ranges.PHASE_GROUP.get(computed.phase) != ranges.PHASE_GROUP.get(newest.new_value["phase"]):
        return computed
    return replace(computed, phase=newest.old_value["phase"], basis=newest.old_value["basis"])


async def grow_targets(db: AsyncSession, grow_id: uuid.UUID, today: date | None = None) -> GrowTargets:
    computed = await _computed_targets(db, grow_id, today or brazil_today())
    return _held(computed, _newest(await grow_history(db, grow_id), TARGET_FIELD))


# ─── Registro das mudanças ───────────────────────────────────────────────────

def _br(day: date) -> str:
    return day.strftime("%d/%m/%Y")


def _cycle_reason(plant: Plant, strain: StrainFacts | None, basis: str | None) -> str:
    if basis == "strain_cycle":
        return f"A ficha da {strain.name} indica {strain.cycle_total_days} dias do plantio à colheita."
    if basis in ("auto_default", "strain_auto_default"):
        return f"Automática sem ciclo próprio na ficha: estimativa padrão de {AUTO_CYCLE_DAYS} dias."
    if basis == "photo_default":
        return "Fotoperiódica sem flip registrado: estimativa padrão."
    if basis == "flip_plus_expected":
        return f"Flip em {_br(plant.flip_date)} mais {plant.expected_harvest_days} dias de floração informados na planta."
    if basis == "flip_plus_strain":
        return f"Flip em {_br(plant.flip_date)} mais {strain.flowering_days} dias de floração da ficha da {strain.name}."
    if basis == "flip_plus_default":
        return f"Flip em {_br(plant.flip_date)} mais {DEFAULT_FLOWERING_DAYS} dias, a floração padrão."
    return "Faltam dados da planta para estimar o ciclo."


async def _refresh_plant(db: AsyncSession, plant: Plant, grow: Grow, today: date) -> None:
    strain = (await strain_facts(db, [plant.strain_name])).get(strain_key(plant.strain_name))
    history = await plant_history(db, plant.id)
    total, basis = cycle_estimate(plant, strain, blocked_keys(history))
    await proposals.sync(db, plant, grow, strain, total, today)
    if plant.is_active and plant.germination_date is not None and plant.harvest_date is None:
        _log_cycle(db, plant, strain, history, total, basis)


def _log_cycle(
    db: AsyncSession, plant: Plant, strain: StrainFacts | None, history: list[BobChange], total: int | None, basis: str | None,
) -> None:
    newest = _newest(history, CYCLE_FIELD)
    if newest is not None and _recorded(newest) == total:
        return
    change = BobChange(user_id=plant.user_id, plant_id=plant.id, field=CYCLE_FIELD, new_value=total,
                       rule=basis or "no_estimate", reason=_cycle_reason(plant, strain, basis))
    if basis == "strain_cycle" and total != AUTO_CYCLE_DAYS:
        # "Anterior" é o que vale sem a ficha: é para onde o Desfazer volta.
        change.old_value = AUTO_CYCLE_DAYS
        change.evidence = {"key": strain_cycle_key(strain), "strain": strain.name, "days": strain.cycle_total_days}
    elif newest is None:
        change.rule = BASELINE
    else:
        change.old_value = _recorded(newest)
        if basis == "strain_cycle":
            change.rule = "auto_default"  # a ficha confirma os 90: desfazer não mudaria nada
    db.add(change)


async def _refresh_grow(db: AsyncSession, grow_id: uuid.UUID, today: date) -> None:
    owner = (await db.execute(select(Grow.user_id).where(Grow.id == grow_id))).scalar_one_or_none()
    computed = await _computed_targets(db, grow_id, today)
    if owner is None or computed.basis == "none":
        return
    newest = _newest(await grow_history(db, grow_id), TARGET_FIELD)
    held = _held(computed, newest)
    group = ranges.PHASE_GROUP.get(held.phase)
    value = {"phase": held.phase, "basis": held.basis}
    if newest is None:
        db.add(BobChange(user_id=owner, grow_id=grow_id, field=TARGET_FIELD, new_value=value, rule=BASELINE,
                         reason="Metas iniciais do ambiente."))
        return
    old = _recorded(newest)
    if ranges.PHASE_GROUP.get(old["phase"]) == group:
        return
    lead = next((m for m in held.mix if m["phase"] == held.phase), None)
    active = sum(m["count"] for m in held.mix)
    if lead is None:
        reason = "Nenhuma planta tem fase conhecida: valem as metas de vegetativo."
    else:
        who = f"{lead['plants'][0]['name']} está" if active == 1 else (
            f"{lead['count']} de {active} plantas {'está' if lead['count'] == 1 else 'estão'}")
        reason = f"{who} em {_PHASE_NAMES.get(held.phase, held.phase)}" + (", pela idade." if held.basis == "estimated" else ".")
    db.add(BobChange(user_id=owner, grow_id=grow_id, field=TARGET_FIELD, old_value=old, new_value=value,
                     rule="target_phase", reason=reason,
                     evidence={"mix": [{"phase": m["phase"], "count": m["count"]} for m in held.mix]}))


async def refresh(db: AsyncSession, plant_ids: Iterable[uuid.UUID], grow_ids: Iterable[uuid.UUID] = ()) -> None:
    """Registra o que mudou depois de um dado novo. Já com o dado salvo; nunca derruba o pedido."""
    try:
        async with db.begin_nested():
            # Trava em ordem fixa: dois pedidos ao mesmo tempo não gravam a mesma mudança duas vezes.
            plants = (await db.execute(
                select(Plant).where(Plant.id.in_(set(plant_ids))).order_by(Plant.id).with_for_update()
                .execution_options(populate_existing=True)
            )).scalars().all()
            grows = {p.grow_id for p in plants} | set(grow_ids)
            by_id = {g.id: g for g in (await db.execute(
                select(Grow).where(Grow.id.in_(grows)).order_by(Grow.id).with_for_update()
            )).scalars().all()}
            today = brazil_today()
            for plant in plants:
                await _refresh_plant(db, plant, by_id[plant.grow_id], today)
            for grow_id in sorted(grows):
                await _refresh_grow(db, grow_id, today)
        await db.commit()
    except Exception as exc:
        logger.warning("Bobby: não registrou as mudanças de estimativa: %s", exc)


async def refresh_grow(db: AsyncSession, grow_id: uuid.UUID) -> None:
    """A luz ou o tipo do ambiente mudou: vale para todas as plantas dele."""
    ids = (await db.execute(select(Plant.id).where(Plant.grow_id == grow_id, Plant.is_active.is_(True)))).scalars().all()
    await refresh(db, ids, [grow_id])


async def refresh_all(db: AsyncSession) -> int:
    """Rotina diária: o tempo passa e a fase estimada muda sem ninguém registrar nada."""
    rows = (await db.execute(
        select(Plant.grow_id, Plant.id).where(Plant.is_active.is_(True)).order_by(Plant.grow_id)
    )).all()
    by_grow: dict[uuid.UUID, list[uuid.UUID]] = {}
    for grow_id, plant_id in rows:
        by_grow.setdefault(grow_id, []).append(plant_id)
    for plant_ids in by_grow.values():
        await refresh(db, plant_ids)
    return len(rows)


# ─── Desfazer ────────────────────────────────────────────────────────────────

class UndoError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


async def undo(db: AsyncSession, change_id: uuid.UUID, user_id: uuid.UUID) -> dict:
    change = (await db.execute(
        select(BobChange).where(BobChange.id == change_id, BobChange.user_id == user_id).with_for_update()
    )).scalar_one_or_none()
    if change is None or change.rule == BASELINE:
        raise UndoError(404, "Mudança não encontrada")
    if change.undone_at:
        raise UndoError(409, "Esta mudança já foi desfeita")
    history = await (plant_history(db, change.plant_id) if change.plant_id else grow_history(db, change.grow_id))
    if not change_out(change, history)["can_undo"]:
        raise UndoError(409, "Esta mudança não pode mais ser desfeita")
    change.undone_at = datetime.now(timezone.utc)
    await db.commit()
    return change_out(change, history)
