import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from redis.exceptions import RedisError
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.admin import require_admin_token
from app.database import get_db
from app.models.landing import LandingLead, LandingPage
from app.schemas.landing import (
    CONSENT_VERSION,
    Interest,
    LandingContent,
    LandingPublication,
    LandingUpdate,
    LeadRemoval,
    LeadSignup,
    LeadsPage,
)
from app.services.rate_limit import client_ip
from app.services.redis_client import _get_redis

public_router = APIRouter()
admin_router = APIRouter(dependencies=[Depends(require_admin_token)])
Database = Annotated[AsyncSession, Depends(get_db)]

LEAD_WINDOW_SECONDS = 60
LEAD_WINDOW_LIMIT = 30
LEAD_WINDOW_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return count
"""


async def publication(db: AsyncSession) -> LandingPublication:
    row = await db.get(LandingPage, 1)
    if row is None:
        return LandingPublication(revision=0, content=LandingContent())
    return LandingPublication(
        revision=row.revision, content=LandingContent.model_validate(row.content), updated_at=row.updated_at
    )


@public_router.get("/landing", response_model=LandingPublication)
@admin_router.get("/landing", response_model=LandingPublication)
async def get_landing(db: Database) -> LandingPublication:
    return await publication(db)


@admin_router.put("/landing", response_model=LandingPublication)
async def publish_landing(body: LandingUpdate, db: Database) -> LandingPublication:
    content = body.content.model_dump(mode="json")
    if body.revision == 0:
        statement = insert(LandingPage).values(id=1, revision=1, content=content).on_conflict_do_nothing()
    else:
        statement = (
            update(LandingPage)
            .where(LandingPage.id == 1, LandingPage.revision == body.revision)
            .values(revision=body.revision + 1, content=content, updated_at=func.now())
        )
    changed = (await db.execute(statement.returning(LandingPage.revision, LandingPage.updated_at))).one_or_none()
    if changed is None:
        raise HTTPException(409, "Outra edição já foi publicada. Recarregue a página e revise suas alterações.")
    await db.commit()
    return LandingPublication(revision=changed.revision, content=body.content, updated_at=changed.updated_at)


@public_router.post("/landing/leads", status_code=204)
async def sign_up(body: LeadSignup, request: Request, db: Database) -> Response:
    if body.website:
        return Response(status_code=204)

    # A landing envia o formulário pelo servidor dela: sem a chave do BFF, todos os visitantes
    # dividiriam o IP do container. O X-Forwarded-For só vale vindo de proxy confiável.
    ip = client_ip(
        request.client.host if request.client else None,
        request.headers.get("x-forwarded-for"),
        request.headers.get("x-letsgrow-bff-key"),
        request.headers.get("x-letsgrow-client-ip"),
    )
    rate_key = f"landing:lead-window:{ip[:64]}"
    try:
        async with asyncio.timeout(2):
            requests = await _get_redis().eval(LEAD_WINDOW_SCRIPT, 1, rate_key, LEAD_WINDOW_SECONDS)
    except (RedisError, TimeoutError):
        raise HTTPException(503, "Cadastro temporariamente indisponível.") from None
    if requests > LEAD_WINDOW_LIMIT:
        raise HTTPException(429, "Muitas tentativas. Aguarde um minuto.", headers={"Retry-After": "60"})

    rows = [
        {
            "email": body.email,
            "interest": interest,
            "consent_version": CONSENT_VERSION,
            "utm": body.utm.model_dump(mode="json"),
        }
        for interest in sorted(set(body.interests))
    ]
    await db.execute(insert(LandingLead).values(rows).on_conflict_do_nothing())
    await db.commit()
    return Response(status_code=204)


@admin_router.get("/landing/leads", response_model=LeadsPage)
async def list_leads(
    db: Database,
    interest: Interest | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict:
    rows = select(LandingLead)
    count = select(func.count()).select_from(LandingLead)
    if interest:
        rows = rows.where(LandingLead.interest == interest)
        count = count.where(LandingLead.interest == interest)
    rows = rows.order_by(LandingLead.created_at.desc(), LandingLead.email, LandingLead.interest)
    return {
        "items": (await db.scalars(rows.offset(offset).limit(limit))).all(),
        "total": (await db.execute(count)).scalar_one(),
    }


@admin_router.delete("/landing/leads", status_code=204)
async def remove_lead(body: LeadRemoval, db: Database) -> Response:
    await db.execute(
        delete(LandingLead).where(LandingLead.email == body.email, LandingLead.interest == body.interest)
    )
    await db.commit()
    return Response(status_code=204)
