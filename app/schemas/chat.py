from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ConversationCreate(BaseModel):
    persona_id: str
    title: str = "New chat"


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    persona_id: str
    title: str
    summary: str | None = None
    created_at: datetime


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: str
    role: str
    content: str
    created_at: datetime
