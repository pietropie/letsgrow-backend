"""Histórico do que o Bobby mudou sozinho, e "Desfazer" (UX item 35)."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.grow import Grow
from app.models.plant import Plant
from app.models.user import User
from app.schemas.bob import BobbyChangeOut
from app.services import bobby_changes
from app.services.auth import get_current_user

router = APIRouter()


async def _require_owner(db: AsyncSession, model, item_id: uuid.UUID, user: User, detail: str) -> None:
    found = (await db.execute(select(model.id).where(model.id == item_id, model.user_id == user.id))).scalar_one_or_none()
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


@router.get("/plants/{plant_id}/bobby-changes", response_model=list[BobbyChangeOut])
async def list_plant_changes(
    plant_id: uuid.UUID, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    await _require_owner(db, Plant, plant_id, current_user, "Planta não encontrada")
    return bobby_changes.visible(await bobby_changes.plant_history(db, plant_id))


@router.get("/grows/{grow_id}/bobby-changes", response_model=list[BobbyChangeOut])
async def list_grow_changes(
    grow_id: uuid.UUID, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    await _require_owner(db, Grow, grow_id, current_user, "Ambiente não encontrado")
    return bobby_changes.visible(await bobby_changes.grow_history(db, grow_id))


@router.post("/bobby-changes/{change_id}/undo", response_model=BobbyChangeOut)
async def undo_change(
    change_id: uuid.UUID, current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """Volta ao valor anterior; a mesma regra com o mesmo dado não se repete."""
    try:
        return await bobby_changes.undo(db, change_id, current_user.id)
    except bobby_changes.UndoError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
