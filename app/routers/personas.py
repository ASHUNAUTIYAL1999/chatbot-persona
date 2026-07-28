from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.persona import Persona
from app.schemas.persona import PersonaCreate, PersonaOut, PersonaUpdate

router = APIRouter(prefix="/personas", tags=["personas"])


async def _get_persona_or_404(db: AsyncSession, persona_id: str) -> Persona:
    persona = await db.get(Persona, persona_id)
    if persona is None:
        raise HTTPException(status_code=404, detail="Persona not found")
    return persona


@router.post("", response_model=PersonaOut, status_code=status.HTTP_201_CREATED)
async def create_persona(
    payload: PersonaCreate, db: AsyncSession = Depends(get_db)
) -> Persona:
    persona = Persona(**payload.model_dump())
    db.add(persona)
    await db.commit()
    await db.refresh(persona)
    return persona


@router.get("", response_model=list[PersonaOut])
async def list_personas(db: AsyncSession = Depends(get_db)) -> list[Persona]:
    result = await db.execute(select(Persona).order_by(Persona.created_at))
    return list(result.scalars().all())


@router.get("/{persona_id}", response_model=PersonaOut)
async def get_persona(persona_id: str, db: AsyncSession = Depends(get_db)) -> Persona:
    return await _get_persona_or_404(db, persona_id)


@router.put("/{persona_id}", response_model=PersonaOut)
async def update_persona(
    persona_id: str, payload: PersonaUpdate, db: AsyncSession = Depends(get_db)
) -> Persona:
    persona = await _get_persona_or_404(db, persona_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(persona, field, value)
    await db.commit()
    await db.refresh(persona)
    return persona


@router.delete("/{persona_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_persona(persona_id: str, db: AsyncSession = Depends(get_db)) -> None:
    persona = await _get_persona_or_404(db, persona_id)
    await db.delete(persona)
    await db.commit()
