from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import CurrentUser
from app.database import get_db
from app.models.persona import Persona
from app.models.user import User
from app.schemas.persona import PersonaCreate, PersonaOut, PersonaUpdate

router = APIRouter(prefix="/personas", tags=["personas"])


async def _get_persona_or_404(db: AsyncSession, persona_id: str) -> Persona:
    persona = await db.get(Persona, persona_id)
    if persona is None:
        raise HTTPException(status_code=404, detail="Persona not found")
    return persona


async def _get_editable_persona(db: AsyncSession, persona_id: str, user: User) -> Persona:
    """Load a persona the caller is allowed to change, or fail.

    Personas are a shared library: any signed-in user can read one and chat with
    it. Editing and deleting are restricted to the author, because deleting a
    persona cascades to *every* conversation with them — including other users'.
    Seeded personas have no author, so only an administrator can touch those.

    403 rather than 404 here, unlike conversations: the persona's existence is
    not a secret (it is in the list everyone can read), so there is nothing to
    hide by pretending otherwise, and a clear error beats a confusing one.
    """
    persona = await _get_persona_or_404(db, persona_id)
    if user.is_admin or (persona.created_by is not None and persona.created_by == user.id):
        return persona
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Only the persona's author can change it",
    )


@router.post("", response_model=PersonaOut, status_code=status.HTTP_201_CREATED)
async def create_persona(
    payload: PersonaCreate,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> Persona:
    persona = Persona(**payload.model_dump(), created_by=user.id)
    db.add(persona)
    await db.commit()
    await db.refresh(persona)
    return persona


@router.get("", response_model=list[PersonaOut])
async def list_personas(
    user: CurrentUser, db: AsyncSession = Depends(get_db)
) -> list[Persona]:
    result = await db.execute(select(Persona).order_by(Persona.created_at))
    return list(result.scalars().all())


@router.get("/{persona_id}", response_model=PersonaOut)
async def get_persona(
    persona_id: str,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> Persona:
    return await _get_persona_or_404(db, persona_id)


@router.put("/{persona_id}", response_model=PersonaOut)
async def update_persona(
    persona_id: str,
    payload: PersonaUpdate,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> Persona:
    persona = await _get_editable_persona(db, persona_id, user)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(persona, field, value)
    await db.commit()
    await db.refresh(persona)
    return persona


@router.delete("/{persona_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_persona(
    persona_id: str,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> None:
    persona = await _get_editable_persona(db, persona_id, user)
    await db.delete(persona)
    await db.commit()
