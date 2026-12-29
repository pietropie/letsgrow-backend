"""
Dia do ciclo, duração estimada e fase provável da planta (UX item 35).

Tudo é calculado na leitura, a partir do que a pessoa cadastrou; nada é gravado na planta e
`current_phase` nunca muda aqui. Os totais são ESTIMATIVAS, e `cycle_basis` diz de onde vieram.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.models.plant import Plant
from app.services.brazil_time import brazil_date
from app.services.plant_phase import PHASE_ORDER
from app.services.strain_images import StrainFacts

# Automática: teto da faixa de 70–90 dias de Brain/wiki/strains/autoflores.md.
AUTO_CYCLE_DAYS = 90
# Fotoperiódica antes do flip: 18 semanas, o mesmo número do onboarding (web, lib/onboarding.ts).
PHOTO_CYCLE_DAYS = 126
# Fotoperiódica depois do flip, sem dado da planta nem da strain: o mesmo padrão dos avisos de
# colheita do Bobby (bob_rules.py). Sem ele a estimativa sumiria quando a pessoa registrasse o flip.
DEFAULT_FLOWERING_DAYS = 63

# Último dia de cada fase por idade (Brain/wiki/concepts/ciclo-de-vida.md): germinação 0–7 dias,
# muda 7–21 dias; "autoflor padrão" soma 1 semana de germinação e até 4 de vegetativo antes da floração.
GERMINATION_LAST_DAY = 7
SEEDLING_LAST_DAY = 21
AUTO_VEG_LAST_DAY = 35

# Tricomas (timing-colheita.md): margem de 1–2 semanas sobre o breeder, e âmbar de 20–30% como ideal.
STEP_DAYS = 7
MAX_ADJUST_DAYS = 14
RIPE_AMBER_PCT = 20

_ENDED_PHASES = {"harvest", "drying", "curing", "done"}


@dataclass(frozen=True)
class PlantCycle:
    cycle_day: int | None = None
    cycle_total_days: int | None = None
    cycle_basis: str | None = None
    cycle_past_estimate: bool = False
    phase_estimate: str | None = None
    harvest_estimate_date: date | None = None


def cycle_end_date(plant: Plant, last_record: datetime | None, today: date) -> date | None:
    """Colheita; sem ela, hoje (ativa) ou o último registro do diário (inativa)."""
    if plant.harvest_date is not None:
        return plant.harvest_date
    if plant.is_active:
        return today
    return brazil_date(last_record) if last_record is not None else None


def plant_type(plant: Plant, strain: StrainFacts | None) -> tuple[str | None, bool]:
    """(auto | photo | None, veio da ficha da strain?)."""
    if plant.strain_type in ("auto", "photo"):
        return plant.strain_type, False
    if plant.seed_type == "autoflower":
        return "auto", False
    # A ficha só vale quando diz "auto": "photo" também é o padrão de quando ela não informa o tipo.
    if strain is not None and strain.strain_type == "auto":
        return "auto", True
    return None, False


def strain_cycle_key(strain: StrainFacts) -> str:
    """Identifica a evidência: ficha e número. Se um dos dois mudar, é um dado novo."""
    return f"strain_cycle:{strain.slug}:{strain.cycle_total_days}"


@dataclass(frozen=True)
class TrichomeReading:
    """Leitura de tricomas do diário, em % (Brain/wiki/people/problemas/timing-colheita.md)."""
    id: str
    day: date
    clear: int
    amber: int


@dataclass(frozen=True)
class CycleSignals:
    """O que o ambiente e o diário dizem sobre a duração do ciclo."""
    indoor: bool = False
    readings: tuple[TrichomeReading, ...] = ()  # da mais antiga para a mais nova


@dataclass(frozen=True)
class Cause:
    """Um dado que mudou a estimativa e que a pessoa pode desfazer pela `key`."""
    rule: str       # strain_cycle | flip_late | trichomes_clear | trichomes_amber
    key: str
    data: dict


@dataclass(frozen=True)
class CycleEstimate:
    total: int | None = None
    basis: str | None = None
    causes: tuple[Cause, ...] = ()


def cycle_estimate(
    plant: Plant, strain: StrainFacts | None, blocked: frozenset[str] = frozenset(),
    day: int | None = None, signals: CycleSignals = CycleSignals(),
) -> CycleEstimate:
    """Duração estimada no dia `day` do ciclo. `blocked`: evidências que a pessoa desfez."""
    total, basis = _base_total(plant, strain, blocked)
    if total is None:
        return CycleEstimate(total, basis)
    if basis == "photo_default" and signals.indoor and day is not None and _before_flower(plant):
        return _late_flip(plant, strain, blocked, day, total)
    causes = (Cause("strain_cycle", strain_cycle_key(strain), {"strain": strain.name, "days": total}),) \
        if basis == "strain_cycle" else ()
    total, read = _with_trichomes(plant, total, signals.readings, blocked)
    return CycleEstimate(total, basis, causes + read)


def _before_flower(plant: Plant) -> bool:
    return PHASE_ORDER.index(plant.current_phase) < PHASE_ORDER.index("flower") if plant.current_phase in PHASE_ORDER else True


def _late_flip(plant: Plant, strain: StrainFacts | None, blocked: frozenset[str], day: int, base: int) -> CycleEstimate:
    """Indoor sem flip a floração não começou: faltam ao menos os dias dela. Anda em passos de 7 dias."""
    flowering = _flowering_days(plant, strain)[0]
    steps = max(0, -(-(day + flowering - base) // STEP_DAYS))

    def key(step: int) -> str:
        return f"flip_late:{plant.germination_date}:{flowering}:{base + step * STEP_DAYS}"

    # Desfeito um passo, a estimativa para no anterior até haver flip.
    steps = next((n - 1 for n in range(1, steps + 1) if key(n) in blocked), steps)
    if not steps:
        return CycleEstimate(base, "photo_default")
    return CycleEstimate(base + steps * STEP_DAYS, "flip_late", (Cause("flip_late", key(steps), {"flowering": flowering}),))


def _with_trichomes(
    plant: Plant, base: int, readings: tuple[TrichomeReading, ...], blocked: frozenset[str],
) -> tuple[int, tuple[Cause, ...]]:
    total, causes, last = base, [], {}
    for r in readings:
        day = (r.day - plant.germination_date).days + 1
        if day < 1:
            continue
        # Maioria transparente = imatura, mesmo com algum âmbar: na dúvida, não apressa a colheita.
        if r.clear > 50:
            rule, new = "trichomes_clear", min(total + STEP_DAYS, base + MAX_ADJUST_DAYS)
            if day < total - STEP_DAYS or new <= total:
                continue
        elif r.amber >= RIPE_AMBER_PCT:
            rule, new = "trichomes_amber", max(day, base - MAX_ADJUST_DAYS)
            if new >= total:
                continue
        else:
            continue
        key = f"{rule}:{r.id}:{r.day}:{r.clear}:{r.amber}"
        if key in blocked or (rule in last and (r.day - last[rule]).days < STEP_DAYS):
            continue
        total, last[rule] = new, r.day
        causes.append(Cause(rule, key, {"date": r.day.isoformat(), "clear": r.clear, "amber": r.amber}))
    return total, tuple(causes)


def _flowering_days(plant: Plant, strain: StrainFacts | None) -> tuple[int, str]:
    if (plant.expected_harvest_days or 0) > 0:
        return plant.expected_harvest_days, "expected"
    # Numa ficha de automática o número pode ser o ciclo inteiro, então não serve de floração.
    if strain is not None and strain.strain_type != "auto" and (strain.flowering_days or 0) > 0:
        return strain.flowering_days, "strain"
    return DEFAULT_FLOWERING_DAYS, "default"


def _base_total(plant: Plant, strain: StrainFacts | None, blocked: frozenset[str]) -> tuple[int | None, str | None]:
    if plant.germination_date is None:
        return None, None
    kind, from_strain = plant_type(plant, strain)
    if kind == "auto":
        if (strain is not None and strain.strain_type == "auto" and strain.cycle_total_days
                and strain_cycle_key(strain) not in blocked):
            return strain.cycle_total_days, "strain_cycle"
        # expected_harvest_days e flowering_days contam floração, não o ciclo inteiro: não entram aqui.
        return AUTO_CYCLE_DAYS, "strain_auto_default" if from_strain else "auto_default"
    if kind != "photo":
        return None, None
    if plant.flip_date is None:
        return PHOTO_CYCLE_DAYS, "photo_default"
    until_flip = (plant.flip_date - plant.germination_date).days
    if until_flip < 0:  # datas incoerentes: melhor sem estimativa
        return None, None
    flowering, source = _flowering_days(plant, strain)
    return until_flip + flowering, f"flip_plus_{source}"


def _phase_by_age(day: int, kind: str | None, flipped: bool) -> str | None:
    if kind == "photo" and flipped:
        return "flower"
    if day <= GERMINATION_LAST_DAY:
        return "germination"
    if day <= SEEDLING_LAST_DAY:
        return "seedling"
    if kind == "photo" or day <= AUTO_VEG_LAST_DAY:
        return "veg"  # a fotoperiódica só floresce com o flip
    return "flower" if kind == "auto" else None  # sem o tipo, a idade não separa vegetativo de floração


def plant_cycle(
    plant: Plant, strain: StrainFacts | None, end: date | None, today: date, blocked: frozenset[str] = frozenset(),
    signals: CycleSignals = CycleSignals(),
) -> PlantCycle:
    """`end` vem de cycle_end_date: planta colhida ou arquivada para de contar."""
    start = plant.germination_date
    if start is None or end is None or end < start:
        return PlantCycle()
    day = (end - start).days + 1  # o primeiro dia é o dia 1
    if plant.harvest_date is not None or plant.current_phase in _ENDED_PHASES:
        return PlantCycle(cycle_day=day)  # já colhida: não há o que estimar

    estimate = cycle_estimate(plant, strain, blocked, day, signals)
    total, basis = estimate.total, estimate.basis
    past = total is not None and day > total
    phase = None
    if plant.current_phase == "unknown" and plant.is_active and not past:
        kind, _ = plant_type(plant, strain)
        flipped = plant.flip_date is not None and start <= plant.flip_date <= today
        phase = _phase_by_age(day, kind, flipped)
    return PlantCycle(
        cycle_day=day,
        cycle_total_days=None if past else total,  # nunca "95 de 90"
        cycle_basis=basis,
        cycle_past_estimate=past,
        phase_estimate=phase,
        harvest_estimate_date=start + timedelta(days=total - 1) if total and not past else None,
    )
