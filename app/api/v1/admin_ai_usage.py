"""
Admin: preco dos modelos de IA, cotacao do dolar e consumo real (fase 1 dos creditos).

GET    /admin/ai/prices                  – precos por (provedor, modelo)
PUT    /admin/ai/prices                  – cria ou atualiza o preco de um modelo
DELETE /admin/ai/prices/{price_id}       – remove um preco
GET    /admin/ai/fx                      – cotacao USD->BRL usada nos relatorios
PUT    /admin/ai/fx                      – atualiza a cotacao
GET    /admin/ai/usage?days=14           – consumo por recurso, modelo, dia e conta

Tudo interno: o cliente nunca ve modelo, fornecedor, tokens nem custo.
"""
import math
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.admin import require_admin_token
from app.database import get_db
from app.models.ai_config import AIConfig
from app.models.ai_usage import AI_FEATURES, AIModelPrice, AIUsage
from app.models.credits import CREDIT_TASKS, CreditQuote
from app.models.user import User
from app.services.app_settings import get_app_settings

router = APIRouter()

# Linhas lidas no maximo por relatorio (o periodo maximo e 90 dias).
_MAX_ROWS = 200_000


class PriceOut(BaseModel):
    id: uuid.UUID
    provider: str
    model: str
    input_usd_per_m: float
    cached_input_usd_per_m: float | None
    output_usd_per_m: float
    source_url: str | None
    checked_at: date | None
    note: str | None
    updated_by: str | None
    updated_at: datetime | None


class PriceIn(BaseModel):
    provider: str = Field(min_length=1, max_length=20)
    model: str = Field(min_length=1, max_length=100)
    input_usd_per_m: float = Field(ge=0, le=1000)
    cached_input_usd_per_m: float | None = Field(default=None, ge=0, le=1000)
    output_usd_per_m: float = Field(ge=0, le=1000)
    source_url: str | None = Field(default=None, max_length=500)
    checked_at: date | None = None
    note: str | None = Field(default=None, max_length=300)
    updated_by: str | None = Field(default=None, max_length=255)


class FxOut(BaseModel):
    usd_brl: float | None
    usd_brl_date: date | None


class FxIn(BaseModel):
    usd_brl: float = Field(gt=0, le=100)
    usd_brl_date: date


class UsageGroup(BaseModel):
    key: str
    label: str
    calls: int
    input_tokens_avg: float
    cached_input_tokens_avg: float
    output_tokens_avg: float
    reasoning_tokens_avg: float
    cost_usd_total: float
    cost_usd_avg: float | None
    cost_usd_p95: float | None
    unpriced_calls: int
    # Chamadas com tokens estimados pelo tamanho do texto (cancelada no meio, embeddings)
    estimated_calls: int = 0


class UsageDay(BaseModel):
    day: date
    calls: int
    cost_usd: float


class UsageUser(BaseModel):
    user_id: uuid.UUID
    email: str | None
    calls: int
    cost_usd: float


class ChargedTask(BaseModel):
    """Cobrancas capturadas no periodo: creditos cobrados contra o custo real (calibracao)."""
    task_key: str
    label: str
    tasks: int
    credits_total: int
    credits_avg: float
    credits_p95: float | None
    cost_usd_total: float
    revenue_usd_total: float      # creditos cobrados x usd_per_credit
    capped: int                   # tarefas cujo custo real passou do teto reservado


class UsageReport(BaseModel):
    since: datetime
    days: int
    calls: int
    cost_usd: float
    usd_brl: float | None
    cost_brl: float | None
    configured_provider: str | None
    configured_model: str | None
    configured_model_priced: bool
    # Chamadas em que o fornecedor respondeu com outro modelo (ex.: modelo desligado e redirecionado)
    other_model_calls: int
    unpriced_calls: int
    by_feature: list[UsageGroup]
    by_model: list[UsageGroup]
    by_day: list[UsageDay]
    top_users: list[UsageUser]
    charged: list[ChargedTask] = []


def _price_out(row: AIModelPrice) -> PriceOut:
    return PriceOut(
        id=row.id, provider=row.provider, model=row.model, input_usd_per_m=float(row.input_usd_per_m),
        cached_input_usd_per_m=float(row.cached_input_usd_per_m) if row.cached_input_usd_per_m is not None else None,
        output_usd_per_m=float(row.output_usd_per_m), source_url=row.source_url, checked_at=row.checked_at,
        note=row.note, updated_by=row.updated_by, updated_at=row.updated_at,
    )


@router.get("/ai/prices", response_model=list[PriceOut])
async def list_prices(_: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(AIModelPrice).order_by(AIModelPrice.provider, AIModelPrice.model))).scalars().all()
    return [_price_out(row) for row in rows]


@router.put("/ai/prices", response_model=PriceOut)
async def upsert_price(body: PriceIn, _: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    provider = body.provider.strip().lower()
    model = body.model.strip()
    row = (
        await db.execute(select(AIModelPrice).where(AIModelPrice.provider == provider, AIModelPrice.model == model))
    ).scalar_one_or_none()
    if row is None:
        row = AIModelPrice(id=uuid.uuid4(), provider=provider, model=model)
        db.add(row)
    row.input_usd_per_m = body.input_usd_per_m
    row.cached_input_usd_per_m = body.cached_input_usd_per_m
    row.output_usd_per_m = body.output_usd_per_m
    row.source_url = body.source_url
    row.checked_at = body.checked_at
    row.note = body.note
    row.updated_by = body.updated_by
    await db.commit()
    await db.refresh(row)
    return _price_out(row)


@router.delete("/ai/prices/{price_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_price(price_id: uuid.UUID, _: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    row = await db.get(AIModelPrice, price_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Preço não encontrado")
    await db.delete(row)
    await db.commit()


@router.get("/ai/fx", response_model=FxOut)
async def get_fx(_: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    row = await get_app_settings(db)
    return FxOut(usd_brl=row.usd_brl, usd_brl_date=row.usd_brl_date)


@router.put("/ai/fx", response_model=FxOut)
async def put_fx(body: FxIn, _: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    row = await get_app_settings(db)
    row.usd_brl = body.usd_brl
    row.usd_brl_date = body.usd_brl_date
    await db.commit()
    return FxOut(usd_brl=row.usd_brl, usd_brl_date=row.usd_brl_date)


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def _group(key: str, label: str, rows: list[AIUsage]) -> UsageGroup:
    count = len(rows)
    costs = [float(r.cost_usd) for r in rows if r.cost_usd is not None]
    return UsageGroup(
        key=key, label=label, calls=count,
        input_tokens_avg=round(sum(r.input_tokens for r in rows) / count, 1),
        cached_input_tokens_avg=round(sum(r.cached_input_tokens for r in rows) / count, 1),
        output_tokens_avg=round(sum(r.output_tokens for r in rows) / count, 1),
        reasoning_tokens_avg=round(sum(r.reasoning_tokens for r in rows) / count, 1),
        cost_usd_total=round(sum(costs), 6),
        cost_usd_avg=round(sum(costs) / len(costs), 8) if costs else None,
        cost_usd_p95=_p95(costs),
        unpriced_calls=count - len(costs),
        estimated_calls=sum(1 for r in rows if r.tokens_estimated),
    )


@router.get("/ai/usage", response_model=UsageReport)
async def usage_report(
    days: int = Query(default=14, ge=1, le=90),
    _: None = Depends(require_admin_token),
    db: AsyncSession = Depends(get_db),
):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = (
        await db.execute(
            select(AIUsage).where(AIUsage.created_at >= since).order_by(AIUsage.created_at.asc()).limit(_MAX_ROWS)
        )
    ).scalars().all()

    by_feature: dict[str, list[AIUsage]] = defaultdict(list)
    by_model: dict[str, list[AIUsage]] = defaultdict(list)
    by_day: dict[date, list[AIUsage]] = defaultdict(list)
    by_user: dict[uuid.UUID, list[AIUsage]] = defaultdict(list)
    for row in rows:
        by_feature[row.feature].append(row)
        by_model[f"{row.provider}/{row.response_model or row.model}"].append(row)
        created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
        by_day[created.date()].append(row)
        if row.user_id is not None:
            by_user[row.user_id].append(row)

    def total(items: list[AIUsage]) -> float:
        return float(sum((r.cost_usd for r in items if r.cost_usd is not None), Decimal(0)))

    top = sorted(by_user.items(), key=lambda item: total(item[1]), reverse=True)[:10]
    emails = {}
    if top:
        emails = dict(
            (await db.execute(select(User.id, User.email).where(User.id.in_([uid for uid, _ in top])))).all()
        )

    config = (await db.execute(select(AIConfig).limit(1))).scalar_one_or_none()
    priced = False
    if config is not None:
        priced = (
            await db.execute(
                select(AIModelPrice.id).where(
                    AIModelPrice.provider == config.provider, AIModelPrice.model == config.chat_model
                )
            )
        ).first() is not None

    app_settings = await get_app_settings(db)
    cost = total(rows)

    quotes = (
        await db.execute(
            select(CreditQuote).where(CreditQuote.status == "captured", CreditQuote.settled_at >= since).limit(_MAX_ROWS)
        )
    ).scalars().all()
    by_task: dict[str, list[CreditQuote]] = defaultdict(list)
    for quote in quotes:
        by_task[quote.task_key].append(quote)
    per_credit = app_settings.usd_per_credit
    charged = []
    for key, items in sorted(by_task.items()):
        credits = [q.cost for q in items]
        charged.append(ChargedTask(
            task_key=key, label=CREDIT_TASKS.get(key, key), tasks=len(items), credits_total=sum(credits),
            credits_avg=round(sum(credits) / len(items), 2), credits_p95=_p95([float(c) for c in credits]),
            cost_usd_total=round(float(sum((q.cost_usd for q in items if q.cost_usd is not None), Decimal(0))), 6),
            revenue_usd_total=round(sum(credits) * per_credit, 6),
            capped=sum(
                1 for q in items
                if q.pricing == "usage" and q.cost_usd is not None and q.reserved is not None
                and float(q.cost_usd) / per_credit > q.reserved
            ),
        ))
    return UsageReport(
        since=since, days=days, calls=len(rows), cost_usd=round(cost, 6),
        usd_brl=app_settings.usd_brl,
        cost_brl=round(cost * app_settings.usd_brl, 4) if app_settings.usd_brl else None,
        configured_provider=config.provider if config else None,
        configured_model=config.chat_model if config else None,
        configured_model_priced=priced,
        other_model_calls=sum(1 for r in rows if r.response_model and not r.response_model.startswith(r.model)),
        unpriced_calls=sum(1 for r in rows if r.cost_usd is None),
        by_feature=[_group(k, AI_FEATURES.get(k, k), v) for k, v in sorted(by_feature.items())],
        by_model=[_group(k, k, v) for k, v in sorted(by_model.items())],
        by_day=[UsageDay(day=d, calls=len(v), cost_usd=round(total(v), 6)) for d, v in sorted(by_day.items())],
        top_users=[UsageUser(user_id=uid, email=emails.get(uid), calls=len(v), cost_usd=round(total(v), 6)) for uid, v in top],
        charged=charged,
    )
