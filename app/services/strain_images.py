"""Ficha da strain de uma planta: nome exato e, se não houver, apelido exato.

A planta guarda só o nome livre (sem FK para Strain). Busca parcial fica de fora de propósito:
mostraria a foto ou os números de outra strain. Usado no resumo da planta, no diário e na
estimativa do ciclo, para a mesma planta aparecer igual em todas as telas.
"""
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.strain import Strain


class StrainFacts(NamedTuple):
    image_url: str | None        # o que está no banco; converta com strain_image_url_for_response
    strain_type: str | None      # auto | photo ("photo" também é o padrão quando a ficha não diz)
    flowering_days: int | None   # 0 ou None = não informado
    cycle_total_days: int | None = None  # do plantio à colheita; só automáticas com fonte clara
    slug: str | None = None
    name: str | None = None


def strain_key(name: str | None) -> str:
    """Chave de comparação: sem espaços nas pontas e sem diferenciar maiúsculas."""
    return (name or "").strip().lower()


async def strain_facts(db: AsyncSession, names) -> dict[str, StrainFacts]:
    """{strain_key(nome): StrainFacts} para os nomes que batem por nome ou apelido exato.

    Nome sem strain correspondente fica de fora do dicionário.
    """
    needles = {strain_key(n) for n in names if strain_key(n)}
    if not needles:
        return {}
    columns = (Strain.image_url, Strain.strain_type, Strain.flowering_days, Strain.cycle_total_days, Strain.slug, Strain.name)
    found: dict[str, StrainFacts] = {
        strain_key(name): StrainFacts(*facts)
        for name, *facts in (await db.execute(
            select(Strain.name, *columns).where(func.lower(func.trim(Strain.name)).in_(needles))
        )).all()
    }
    pending = needles - found.keys()
    if pending:
        rows = await db.execute(select(Strain.aliases, *columns).where(Strain.aliases.is_not(None)))
        for aliases, *facts in rows.all():
            for alias in aliases or []:
                key = strain_key(alias) if isinstance(alias, str) else ""
                if key in pending:
                    found[key] = StrainFacts(*facts)
                    pending.discard(key)
            if not pending:
                break
    return found


async def stored_strain_images(db: AsyncSession, names) -> dict[str, str | None]:
    """Só a foto de strain_facts: {strain_key(nome): image_url guardado}."""
    return {key: facts.image_url for key, facts in (await strain_facts(db, names)).items()}
