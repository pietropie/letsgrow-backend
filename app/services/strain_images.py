"""Foto da strain de uma planta: nome exato e, se não houver, apelido exato.

A planta guarda só o nome livre (sem FK para Strain). Busca parcial fica de fora de propósito:
mostraria a foto de outra strain. Usado no resumo da planta e no diário, para a mesma planta
aparecer com a mesma foto nas duas telas.
"""
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.strain import Strain


def strain_key(name: str | None) -> str:
    """Chave de comparação: sem espaços nas pontas e sem diferenciar maiúsculas."""
    return (name or "").strip().lower()


async def stored_strain_images(db: AsyncSession, names) -> dict[str, str | None]:
    """{strain_key(nome): image_url guardado} para os nomes que batem por nome ou apelido exato.

    O valor é o que está no banco (chave do objeto); quem chama converte com
    strain_image_url_for_response. Nome sem strain correspondente fica de fora do dicionário.
    """
    needles = {strain_key(n) for n in names if strain_key(n)}
    if not needles:
        return {}
    found: dict[str, str | None] = {
        strain_key(name): image_url
        for name, image_url in (await db.execute(
            select(Strain.name, Strain.image_url).where(func.lower(func.trim(Strain.name)).in_(needles))
        )).all()
    }
    pending = needles - found.keys()
    if pending:
        rows = await db.execute(select(Strain.image_url, Strain.aliases).where(Strain.aliases.is_not(None)))
        for image_url, aliases in rows.all():
            for alias in aliases or []:
                key = strain_key(alias) if isinstance(alias, str) else ""
                if key in pending:
                    found[key] = image_url
                    pending.discard(key)
            if not pending:
                break
    return found
