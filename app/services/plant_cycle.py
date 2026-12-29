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


def _plant_type(plant: Plant, strain: StrainFacts | None) -> tuple[str | None, bool]:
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


def cycle_estimate(
    plant: Plant, strain: StrainFacts | None, blocked: frozenset[str] = frozenset(),
) -> tuple[int | None, str | None]:
    """(duração estimada, de onde veio). `blocked`: evidências que a pessoa desfez."""
    if plant.germination_date is None:
        return None, None
    kind, from_strain = _plant_type(plant, strain)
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
    if (plant.expected_harvest_days or 0) > 0:
        return until_flip + plant.expected_harvest_days, "flip_plus_expected"
    # Numa ficha de automática o número pode ser o ciclo inteiro, então não serve de floração.
    if strain is not None and strain.strain_type != "auto" and (strain.flowering_days or 0) > 0:
        return until_flip + strain.flowering_days, "flip_plus_strain"
    return until_flip + DEFAULT_FLOWERING_DAYS, "flip_plus_default"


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
) -> PlantCycle:
    """`end` vem de cycle_end_date: planta colhida ou arquivada para de contar."""
    start = plant.germination_date
    if start is None or end is None or end < start:
        return PlantCycle()
    day = (end - start).days + 1  # o primeiro dia é o dia 1
    if plant.harvest_date is not None or plant.current_phase in _ENDED_PHASES:
        return PlantCycle(cycle_day=day)  # já colhida: não há o que estimar

    total, basis = cycle_estimate(plant, strain, blocked)
    past = total is not None and day > total
    phase = None
    if plant.current_phase == "unknown" and plant.is_active and not past:
        kind, _ = _plant_type(plant, strain)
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
