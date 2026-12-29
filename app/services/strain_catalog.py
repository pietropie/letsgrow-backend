"""
Catálogo de strains a partir de Brain/wiki/strains/*.md.

Faz parse do frontmatter YAML (formato simples chave: valor / listas [a, b, c])
e da seção "## Resumo" de cada arquivo, e faz UPSERT idempotente por `slug`
(slug = nome do arquivo .md sem extensão).

Usado por scripts/index_strains.py (wiki no disco) e por
POST /admin/strains/reindex (produção, onde a wiki não está na imagem).

Não usa PyYAML — frontmatter é parseado com regex simples, suficiente para o
formato usado na wiki.
"""
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.strain import Strain
from app.rag.content_policy import is_blocked_text, sanitize_text

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_SUMMARY_RE = re.compile(r"##\s*Resumo\s*\n+(.*?)(?:\n##\s|\Z)", re.DOTALL)

_SUMMARY_MAX_CHARS = 600

# Tags / seed_type values that indicate an autoflowering strain
_AUTO_HINTS = ("auto", "automática", "automatica", "autoflor")

_DOMINANCIA_MAP = {
    "indica": "indica",
    "sativa": "sativa",
    "hibrida": "hybrid",
    "híbrida": "hybrid",
    "hybrid": "hybrid",
}


def _parse_frontmatter(text: str) -> dict:
    """Parse simples de frontmatter YAML: suporta `chave: valor` e `chave: [a, b, c]`.

    Não é um parser YAML completo — cobre o formato usado nos arquivos da wiki
    (chaves simples, listas inline, valores com ou sem aspas).
    """
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}

    fm: dict = {}
    raw = match.group(1)
    for line in raw.splitlines():
        line = line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        # Skip nested/indented lines (e.g. "sources:\n  - ...")
        if line.startswith((" ", "\t", "-")):
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()

        if not value:
            # Could be a multi-line list (e.g. `sources:`) — not needed for our fields
            continue

        if value.startswith("[") and value.endswith("]"):
            inner = value[1:-1]
            items = [v.strip().strip('"').strip("'") for v in inner.split(",")]
            fm[key] = [v for v in items if v]
        else:
            fm[key] = value.strip('"').strip("'")

    return fm


def _extract_summary(body: str) -> str | None:
    match = _SUMMARY_RE.search(body)
    if not match:
        return None
    summary = match.group(1).strip()
    summary = re.sub(r"\s+", " ", summary)
    if len(summary) > _SUMMARY_MAX_CHARS:
        summary = summary[:_SUMMARY_MAX_CHARS].rsplit(" ", 1)[0].rstrip(",.;: ") + "…"
    return summary or None


def _infer_strain_type(fm: dict) -> str:
    haystack = " ".join(
        [
            str(fm.get("seed_type", "")),
            " ".join(fm.get("tags", []) or []),
            " ".join(fm.get("aliases", []) or []),
            str(fm.get("title", "")),
        ]
    ).lower()
    return "auto" if any(hint in haystack for hint in _AUTO_HINTS) else "photo"


def _infer_genetics(fm: dict) -> str | None:
    dominancia = str(fm.get("dominancia", "")).strip().lower()
    return _DOMINANCIA_MAP.get(dominancia)


def _parse_int(value) -> int | None:
    if value is None:
        return None
    match = re.search(r"\d+", str(value))
    return int(match.group()) if match else None


def _parse_cycle_days(value) -> int | None:
    """`ciclo_total_dias`: numa faixa ("50–60") vale o maior número, para não apressar a colheita."""
    numbers = [int(n) for n in re.findall(r"\d+", str(value or ""))]
    days = max(numbers, default=0)
    return days if 40 <= days <= 200 else None


def _name_from_frontmatter(fm: dict, slug: str) -> str:
    title = fm.get("title")
    if title:
        # Title is often "Gelato #41 — Cookie Fam Genetics" — keep only the strain name part
        name = title.split("—")[0].split("-")[0].strip()
        if name:
            return name
    return slug.replace("-", " ").title()


def build_strain_kwargs(slug: str, text: str, source_file: str) -> dict | None:
    """Campos do Strain a partir de um .md da wiki, ou None se não for strain."""
    fm = _parse_frontmatter(text)
    if not fm:
        return None
    if fm.get("type") not in (None, "strain"):
        return None

    return dict(
        name=_name_from_frontmatter(fm, slug),
        slug=slug,
        aliases=fm.get("aliases") or None,
        strain_type=_infer_strain_type(fm),
        genetics=_infer_genetics(fm),
        # Marca própria de loja de sementes ("Seeds Genetics") não aparece como breeder
        breeder=None if is_blocked_text(fm.get("breeder") or "") else fm.get("breeder"),
        thc_pct=fm.get("thc_pct"),
        cbd_pct=fm.get("cbd_pct"),
        dominant_terpene=fm.get("terpeno_dominante"),
        flowering_days=_parse_int(fm.get("floração_dias")),
        cycle_total_days=_parse_cycle_days(fm.get("ciclo_total_dias")),
        height_cm=fm.get("altura_cm"),
        # Resumo sem loja, extração ou efeito de consumo (política da Play; app/rag/content_policy.py)
        summary=sanitize_text(_extract_summary(text)),
        source_file=source_file.replace("\\", "/"),
    )


async def upsert_strains(db: AsyncSession, documents: list[tuple[str, str, str]]) -> tuple[int, int]:
    """Upsert por slug de `documents` = [(slug, markdown, source_file)].
    Retorna (criadas, atualizadas). Arquivos que não são strain são ignorados."""
    created = 0
    updated = 0

    for slug, text, source_file in documents:
        kwargs = build_strain_kwargs(slug, text, source_file)
        if kwargs is None:
            continue

        result = await db.execute(select(Strain).where(Strain.slug == slug))
        existing = result.scalar_one_or_none()

        if existing:
            if kwargs["cycle_total_days"] is None:
                del kwargs["cycle_total_days"]  # ficha sem número não apaga o que o admin preencheu
            for field, value in kwargs.items():
                setattr(existing, field, value)
            updated += 1
        else:
            db.add(Strain(**kwargs))
            created += 1

    await db.commit()
    return created, updated


# ─── Catálogo no prompt do Bobby (receita ou perfil de canabinoides) ─────────

# Pergunta sobre escolher genética por perfil: receita, laudo, teores, quimiotipo.
_CATALOG_TRIGGER = re.compile(
    r"receita|prescri|laudo|\bcbd\b|canabidiol|\bthc\b|\bteor|quimiotipo|propor[çc][ãa]o"
    # efeitos relatados, aroma e sabor de uma genética
    r"|\befeitos?\b|o que (eu )?(posso |vou )?sentir|\baroma\b|\bsabor\b"
    r"|\b(strains?|gen[ée]ticas?|variedades?|cultivares?)\b.*\b(plantar|cultivar|escolher|indica|serve|combina)",
    re.IGNORECASE,
)
_TYPE_LABELS = {"auto": "automática", "photo": "fotoperíodo"}
_GENETICS_LABELS = {"indica": "índica", "sativa": "sativa", "hybrid": "híbrida"}


def wants_strain_catalog(message: str) -> bool:
    return bool(_CATALOG_TRIGGER.search(message or ""))


def _max_pct(value: str | None) -> float:
    numbers = re.findall(r"\d+(?:[.,]\d+)?", value or "")
    return max(float(n.replace(",", ".")) for n in numbers) if numbers else -1.0


def catalog_line(strain: Strain) -> str:
    """Uma linha por genética, só com o que o banco de sementes informa."""
    parts = [strain.name + (f" ({strain.breeder})" if strain.breeder else "")]
    kind = " · ".join(
        label for label in (_TYPE_LABELS.get(strain.strain_type or ""), _GENETICS_LABELS.get(strain.genetics or ""))
        if label
    )
    if kind:
        parts.append(kind)
    parts.append(f"THC {strain.thc_pct}" if strain.thc_pct else "THC não informado")
    parts.append(f"CBD {strain.cbd_pct}" if strain.cbd_pct else "CBD não informado")
    parts.append(f"terpeno dominante: {strain.dominant_terpene}" if strain.dominant_terpene else "terpeno não informado")
    if strain.flowering_days:
        parts.append(f"flora ~{strain.flowering_days} dias")
    if strain.height_cm:
        parts.append(f"altura {strain.height_cm}")
    return "- " + " · ".join(parts)


async def catalog_for_prompt(db: AsyncSession) -> str:
    """Todas as genéticas da base, de maior CBD para menor (empate: nome)."""
    strains = (await db.execute(select(Strain))).scalars().all()
    ordered = sorted(strains, key=lambda s: (-_max_pct(s.cbd_pct), s.name.lower()))
    return "\n".join(catalog_line(s) for s in ordered)
