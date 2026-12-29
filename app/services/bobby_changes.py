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
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bob import BobChange
from app.models.event import GrowEvent
from app.models.grow import Grow
from app.models.plant import Plant
from app.services import ideal_ranges as ranges
from app.services import phase_proposals as proposals
from app.services.brazil_time import brazil_date, brazil_today
from app.services.plant_cycle import (
    AUTO_CYCLE_DAYS, DEFAULT_FLOWERING_DAYS, PHOTO_CYCLE_DAYS, Cause, CycleEstimate, CycleSignals, PlantCycle, TrichomeReading,
    cycle_end_date, cycle_estimate, plant_cycle,
)
from app.services.strain_images import StrainFacts, strain_facts, strain_key

logger = logging.getLogger(__name__)

CYCLE_FIELD = "cycle_total_days"
TARGET_FIELD = "target_phase"
REASON_MAX = 300  # bob_changes.reason
PERSON, BOBBY = "person", "bobby"  # de onde veio a mudança
BASELINE = "baseline"  # ponto de partida: guarda o valor, mas não aparece como mudança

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
        "origin": PERSON if (change.evidence or {}).get("informed") else BOBBY,
        "rule": change.rule, "reason": change.reason, "created_at": change.created_at, "undone_at": change.undone_at,
        # só a mudança que está valendo pode ser desfeita
        "can_undo": change.undone_at is None
                    and (change.rule == "target_phase" or bool((change.evidence or {}).get("key")))
                    and newest is not None and newest.id == change.id,
    }


def visible(history: list[BobChange]) -> list[dict]:
    return [change_out(c, history) for c in history if c.rule != BASELINE]


def last_bobby_change(history: list[BobChange]) -> dict | None:
    """A mudança que está valendo, se foi o Bobby que fez. Se foi um dado da pessoa, nada a anunciar."""
    changes = visible(history)
    return changes[0] if changes and changes[0]["origin"] == BOBBY else None


async def _signals(db: AsyncSession, plant: Plant, indoor: bool) -> CycleSignals:
    rows = (await db.execute(
        select(GrowEvent).where(
            GrowEvent.plant_id == plant.id,
            GrowEvent.trichome_clear_pct.is_not(None) | GrowEvent.trichome_amber_pct.is_not(None),
            GrowEvent.event_date <= datetime.now(timezone.utc),
        ).order_by(GrowEvent.event_date, GrowEvent.id)
    )).scalars().all()
    return CycleSignals(indoor, tuple(
        TrichomeReading(str(e.id), brazil_date(e.event_date), e.trichome_clear_pct or 0, e.trichome_amber_pct or 0)
        for e in rows))


async def _is_indoor(db: AsyncSession, grow_id: uuid.UUID) -> bool:
    return (await db.execute(select(Grow.grow_type).where(Grow.id == grow_id))).scalar_one_or_none() == "indoor"


async def plant_cycle_view(
    db: AsyncSession, plant: Plant, strain: StrainFacts | None, last_record: datetime | None, today: date,
) -> tuple[PlantCycle, dict | None]:
    """(ciclo da planta com o que foi desfeito, última mudança do Bobby)."""
    history = await plant_history(db, plant.id)
    signals = await _signals(db, plant, await _is_indoor(db, plant.grow_id))
    cycle = plant_cycle(plant, strain, cycle_end_date(plant, last_record, today), today, blocked_keys(history), signals)
    if cycle.phase_estimate:
        refused = (await proposals.refused_phases(db, [plant.id])).get(plant.id)
        cycle = replace(cycle, phase_estimate=proposals.capped(cycle.phase_estimate, refused))
    return cycle, last_bobby_change(history)


# ─── Metas do ambiente ───────────────────────────────────────────────────────

@dataclass(frozen=True)
class GrowTargets:
    phase: str
    basis: str                      # plants | estimated | assumed | none
    mix: list[dict] = field(default_factory=list)


def _target_phase(
    plant: Plant, strain: StrainFacts | None, refused: str | None, indoor: bool, today: date,
) -> tuple[str | None, bool]:
    """(fase que conta para as metas, é estimada?)."""
    if plant.current_phase and plant.current_phase != "unknown":
        return plant.current_phase, False
    phase = proposals.capped(plant_cycle(plant, strain, today, today, signals=CycleSignals(indoor)).phase_estimate, refused)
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
    indoor = await _is_indoor(db, grow_id)
    counted: list[tuple[Plant, str, bool]] = []
    for plant in plants:
        phase, estimated = _target_phase(plant, facts.get(strain_key(plant.strain_name)), refused.get(plant.id), indoor, today)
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


@dataclass(frozen=True)
class PlantFacts:
    """O que a pessoa informa e entra na estimativa do ciclo, como estava antes de uma edição."""
    strain_type: str | None
    seed_type: str | None
    strain_name: str | None
    germination_date: date | None
    flip_date: date | None
    expected_harvest_days: int | None
    current_phase: str | None
    grow_id: uuid.UUID
    grow_type: str | None = None  # None = o tipo atual do ambiente em `grow_id`


def plant_facts(plant: Plant, grow_type: str | None = None) -> PlantFacts:
    """Chame ANTES de alterar a planta e passe o resultado a `refresh`."""
    return PlantFacts(**{f.name: getattr(plant, f.name) for f in fields(PlantFacts) if f.name != "grow_type"},
                      grow_type=grow_type)


_TYPE_NAMES = {"auto": "automática", "photo": "fotoperiódica", "autoflower": "automática"}
_GROW_NAMES = {"indoor": "interno", "outdoor": "externo", "greenhouse": "estufa"}


def _informed_item(name: str, now: PlantFacts) -> tuple[bool, str, str]:
    """(informou? senão retirou, o dado, o valor)."""
    value = getattr(now, name)
    flip = "flip" if now.grow_type == "indoor" else "início da floração"  # o nome que a tela usa
    if name == "strain_type":
        return True, "o tipo", _TYPE_NAMES.get(value, "não informado")
    if name == "seed_type":
        return True, "o tipo da semente", _TYPE_NAMES.get(value, "não informado")
    if name == "strain_name":
        return bool(value), "a variedade", value or ""
    if name == "current_phase":
        return True, "a fase", _PHASE_NAMES.get(value, "não informada")
    if name == "grow_type":
        return True, "o tipo do ambiente", _GROW_NAMES.get(value, value or "não informado")
    if name == "expected_harvest_days":
        return bool(value), "os dias de floração", str(value or "")
    if name == "flip_date":
        return (True, f"o {flip} em {_br(value)}", "") if value else (False, f"a data do {flip}", "")
    return True, f"a germinação em {_br(value)}", ""


def _fit(reason: str) -> str:
    return reason if len(reason) <= REASON_MAX else reason[:REASON_MAX - 1].rstrip() + "…"


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} e {items[-1]}"


def _informed_reason(plant: Plant, strain: StrainFacts | None, now: CycleEstimate, facts: PlantFacts, names: list[str]) -> str:
    items = [_informed_item(name, facts) for name in names]
    given = [(what, value) for informed, what, value in items if informed]
    removed = [what for informed, what, _ in items if not informed]
    tail = "".join(f" {_cause_reason(c)}" for c in now.causes if c.rule.startswith("trichomes"))
    if names == ["flip_date"] and given and (now.basis or "").startswith("flip_plus_"):
        days, source = {
            "flip_plus_expected": (plant.expected_harvest_days, "como está na planta"),
            "flip_plus_strain": (strain.flowering_days if strain else None, f"pela ficha da {strain.name if strain else ''}"),
            "flip_plus_default": (DEFAULT_FLOWERING_DAYS, "o padrão"),
        }[now.basis]
        return _fit(f"Você informou {given[0][0]}: são mais {days} dias de floração, {source}.{tail}")
    said = []
    if len(given) == 1:
        what, value = given[0]
        said.append(f"Você informou {what}: {value}." if value else f"Você informou {what}.")
    elif given:
        said.append(f"Você informou {_join([f'{what} ({value})' if value else what for what, value in given])}.")
    if removed:
        said.append(f"Você retirou {_join(removed)}.")
    return _fit(f"{' '.join(said)} {_cycle_reason(plant, strain, now)}{tail}")


def _cause_reason(cause: Cause) -> str:
    data = cause.data
    if cause.rule == "strain_cycle":
        return f"A ficha da {data['strain']} indica {data['days']} dias do plantio à colheita."
    if cause.rule == "flip_late":
        return f"Sem flip registrado, a floração ainda não começou: depois dele são cerca de {data['flowering']} dias."
    day = _br(date.fromisoformat(data["date"]))
    if cause.rule == "trichomes_clear":
        return f"Tricomas {data['clear']}% transparentes em {day}: a planta ainda não está madura."
    return f"Tricomas {data['amber']}% âmbar em {day}: a planta já está na janela de colheita."


def _cycle_reason(plant: Plant, strain: StrainFacts | None, now: CycleEstimate) -> str:
    basis = now.basis
    if basis == "flip_late":
        return _cause_reason(now.causes[0])
    if basis == "strain_cycle":
        return f"A ficha da {strain.name} indica {strain.cycle_total_days} dias do plantio à colheita."
    if basis in ("auto_default", "strain_auto_default"):
        return f"Automática sem ciclo próprio na ficha: estimativa padrão de {AUTO_CYCLE_DAYS} dias."
    if basis == "photo_default":
        return f"Sem flip registrado, vale a estimativa padrão de {PHOTO_CYCLE_DAYS} dias."
    if basis == "flip_plus_expected":
        return f"Flip em {_br(plant.flip_date)} mais {plant.expected_harvest_days} dias de floração informados na planta."
    if basis == "flip_plus_strain":
        return f"Flip em {_br(plant.flip_date)} mais {strain.flowering_days} dias de floração da ficha da {strain.name}."
    if basis == "flip_plus_default":
        return f"Flip em {_br(plant.flip_date)} mais {DEFAULT_FLOWERING_DAYS} dias, a floração padrão."
    return "Faltam dados da planta para estimar o ciclo."


async def _informed(
    db: AsyncSession, plant: Plant, strain: StrainFacts | None, now: CycleEstimate, before: PlantFacts, after: PlantFacts,
    blocked: frozenset[str], signals: CycleSignals, today: date,
) -> tuple[int | None, list[str]]:
    """(estimativa sem a edição da pessoa, dados editados que a mudaram).

    As duas contas usam a mesma ficha, os mesmos registros e o mesmo dia: a diferença só pode vir da edição.
    """
    old_strain = strain
    if strain_key(before.strain_name) != strain_key(after.strain_name):
        old_strain = (await strain_facts(db, [before.strain_name])).get(strain_key(before.strain_name))

    def total(facts: PlantFacts) -> int | None:
        day = (today - facts.germination_date).days + 1 if facts.germination_date else None
        sheet = strain if facts.strain_name == after.strain_name else old_strain
        return cycle_estimate(facts, sheet, blocked, day, replace(signals, indoor=facts.grow_type == "indoor")).total

    old = total(before)
    if old == now.total:
        return old, []
    changed = [f.name for f in fields(PlantFacts)
               if f.name != "grow_id" and getattr(before, f.name) != getattr(after, f.name)]
    # Entre os dados editados, só os que mudam a conta; se só juntos mudam, todos.
    alone = [n for n in changed if total(replace(after, **{n: getattr(before, n)})) != now.total]
    return old, alone or changed


async def _refresh_plant(db: AsyncSession, plant: Plant, grow: Grow, today: date, before: PlantFacts | None = None) -> None:
    strain = (await strain_facts(db, [plant.strain_name])).get(strain_key(plant.strain_name))
    history = await plant_history(db, plant.id)
    day = (today - plant.germination_date).days + 1 if plant.germination_date else None
    signals = await _signals(db, plant, grow.grow_type == "indoor")

    def estimate(blocked: frozenset[str]) -> CycleEstimate:
        return cycle_estimate(plant, strain, blocked, day, signals)

    await proposals.sync(db, plant, grow, strain, estimate(blocked_keys(history)).total, today)
    if plant.is_active and plant.germination_date is not None and plant.harvest_date is None:
        informed = None
        if before is not None:
            blocked = blocked_keys(history)
            now, after = estimate(blocked), plant_facts(plant, grow.grow_type)
            old, names = await _informed(db, plant, strain, now, before, after, blocked, signals, today)
            if names:
                informed = old, names, _informed_reason(plant, strain, now, after, names)
        _log_cycle(db, plant, strain, history, estimate, informed)


def _log_cycle(
    db: AsyncSession, plant: Plant, strain: StrainFacts | None, history: list[BobChange],
    estimate: Callable[[frozenset[str]], CycleEstimate], informed: tuple[int | None, list[str], str] | None = None,
) -> None:
    blocked = blocked_keys(history)
    now = estimate(blocked)
    newest = _newest(history, CYCLE_FIELD)
    if newest is not None and _recorded(newest) == now.total:
        return
    known = set(((newest.evidence if newest else None) or {}).get("keys", [])) - blocked
    keys = [c.key for c in now.causes]
    change = BobChange(user_id=plant.user_id, plant_id=plant.id, field=CYCLE_FIELD, new_value=now.total,
                       rule=now.basis or "no_estimate", reason=_cycle_reason(plant, strain, now),
                       evidence={"keys": keys})
    # A primeira estimativa da planta não é uma edição: segue como no cadastro.
    if informed and (newest is not None or informed[0] is not None):
        change.old_value, names, change.reason = informed
        change.evidence = {"keys": keys, "informed": names}  # corrige-se o dado, não há o que desfazer
        db.add(change)
        return
    for cause in reversed(now.causes):
        # "Anterior" é o que vale sem este dado: é para onde o Desfazer volta.
        without = estimate(blocked | {cause.key}).total
        if cause.key not in known and without != now.total:
            change.rule, change.reason, change.old_value = cause.rule, _cause_reason(cause), without
            change.evidence = {"key": cause.key, "keys": keys, **cause.data}
            break
    else:
        if newest is None:
            change.rule = BASELINE
        else:  # a ficha ou um registro mudou, ou algo foi desfeito: não há evidência para desfazer
            change.old_value = _recorded(newest)
            if any(k.startswith("trichomes") for k in known - set(keys)):
                change.reason = "Os registros de tricomas mudaram."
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


async def refresh(
    db: AsyncSession, plant_ids: Iterable[uuid.UUID], grow_ids: Iterable[uuid.UUID] = (),
    before: dict[uuid.UUID, PlantFacts] | None = None,
) -> None:
    """Registra o que mudou depois de um dado novo. Já com o dado salvo; nunca derruba o pedido.

    `before`: os dados da planta antes da edição (`plant_facts`), quando foi a pessoa que editou.
    """
    try:
        async with db.begin_nested():
            # Trava em ordem fixa: dois pedidos ao mesmo tempo não gravam a mesma mudança duas vezes.
            plants = (await db.execute(
                select(Plant).where(Plant.id.in_(set(plant_ids))).order_by(Plant.id).with_for_update()
                .execution_options(populate_existing=True)
            )).scalars().all()
            before = before or {}
            grows = {p.grow_id for p in plants} | set(grow_ids) | {f.grow_id for f in before.values()}
            by_id = {g.id: g for g in (await db.execute(
                select(Grow).where(Grow.id.in_(grows)).order_by(Grow.id).with_for_update()
            )).scalars().all()}
            today = brazil_today()
            for plant in plants:
                facts = before.get(plant.id)
                if facts is not None and facts.grow_type is None:
                    facts = replace(facts, grow_type=by_id[facts.grow_id].grow_type)
                await _refresh_plant(db, plant, by_id[plant.grow_id], today, facts)
            for grow_id in sorted(grows):
                await _refresh_grow(db, grow_id, today)
        await db.commit()
    except Exception as exc:
        logger.warning("Bobby: não registrou as mudanças de estimativa: %s", exc)


async def refresh_grow(db: AsyncSession, grow_id: uuid.UUID, old_type: str | None = None) -> None:
    """A luz ou o tipo do ambiente mudou (`old_type` = o de antes): vale para todas as plantas dele."""
    plants = (await db.execute(select(Plant).where(Plant.grow_id == grow_id, Plant.is_active.is_(True)))).scalars().all()
    await refresh(db, [p.id for p in plants], [grow_id], {p.id: plant_facts(p, old_type) for p in plants})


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
