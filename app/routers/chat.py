from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import CurrentUser
from app.database import get_db
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.persona import Persona
from app.models.user import User
from app.schemas.chat import (
    ChatRequest,
    ConversationCreate,
    ConversationOut,
    MessageOut,
)
from app.services.chat_service import ChatService
from app.services.llm_client import LLMClient, get_llm_client

router = APIRouter(tags=["chat"])


async def _get_own_conversation(
    db: AsyncSession, conversation_id: str, user: User
) -> Conversation:
    """Load a conversation the caller owns, or 404.

    404 rather than 403 for someone else's conversation: a 403 would confirm
    that the id exists, which turns id guessing into a way to enumerate other
    people's chats. From the caller's side, a conversation they cannot see and
    one that does not exist are the same thing.

    Every route reaches a conversation through this function, so ownership is
    checked in one place instead of per-endpoint.
    """
    conversation = await db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user.id
        )
    )
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.post(
    "/conversations", response_model=ConversationOut, status_code=status.HTTP_201_CREATED
)
async def start_conversation(
    payload: ConversationCreate,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> Conversation:
    persona = await db.get(Persona, payload.persona_id)
    if persona is None:
        raise HTTPException(status_code=404, detail="Persona not found")
    conversation = Conversation(
        persona_id=persona.id, user_id=user.id, title=payload.title
    )
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)
    return conversation


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
async def get_messages(
    conversation_id: str,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> list[Message]:
    conversation = await _get_own_conversation(db, conversation_id, user)
    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.id)
    )
    return list(result.scalars().all())


@router.post("/chat/{conversation_id}")
async def chat(
    conversation_id: str,
    payload: ChatRequest,
    request: Request,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    llm: LLMClient = Depends(get_llm_client),
) -> StreamingResponse:
    """Stream the persona's reply as Server-Sent Events."""
    conversation = await _get_own_conversation(db, conversation_id, user)

    service = ChatService(llm, request.app.state.session_factory)
    return StreamingResponse(
        service.stream_turn(db, conversation, payload.message),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
