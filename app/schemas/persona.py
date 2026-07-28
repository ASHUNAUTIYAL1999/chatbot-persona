from datetime import datetime

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
)

from app.services.persona_voice import describe_voice, profile_voice
from app.services.text_analysis import dedupe

MIN_SAMPLE_MESSAGES = 3


class PersonaBase(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    age: int | None = Field(default=None, ge=1, le=130)
    background: str = ""
    personality_traits: list[str] = Field(default_factory=list)
    speaking_style: str = ""
    typical_length: str = "short, 1-2 sentences"
    interests: list[str] = Field(default_factory=list)
    opinions: dict[str, str] = Field(default_factory=dict)
    sample_messages: list[str] = Field(
        min_length=MIN_SAMPLE_MESSAGES,
        description="Real example messages written by this person (at least 3).",
    )
    conversation_habits: str = ""
    languages: str = "English"

    @field_validator("personality_traits", "interests")
    @classmethod
    def clean_list(cls, v: list[str]) -> list[str]:
        """Duplicates and stray whitespace here become repetition in the prompt."""
        return dedupe(v)

    @field_validator("opinions")
    @classmethod
    def clean_opinions(cls, v: dict[str, str]) -> dict[str, str]:
        return {
            topic.strip(): stance.strip()
            for topic, stance in v.items()
            if topic.strip() and stance.strip()
        }

    @field_validator("sample_messages")
    @classmethod
    def no_blank_samples(cls, v: list[str]) -> list[str]:
        # Samples drive the voice fingerprint, so a duplicate would skew the
        # measurements as well as wasting a few-shot slot.
        cleaned = [s.strip() for s in v if s.strip()]
        if len(cleaned) < MIN_SAMPLE_MESSAGES:
            raise ValueError(
                f"at least {MIN_SAMPLE_MESSAGES} non-empty sample messages are required"
            )
        deduped = dedupe(cleaned)
        if len(deduped) < MIN_SAMPLE_MESSAGES:
            raise ValueError(
                f"at least {MIN_SAMPLE_MESSAGES} distinct sample messages are required"
            )
        return deduped


class PersonaCreate(PersonaBase):
    pass


class PersonaUpdate(BaseModel):
    """Partial update — only supplied fields are changed."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    age: int | None = Field(default=None, ge=1, le=130)
    background: str | None = None
    personality_traits: list[str] | None = None
    speaking_style: str | None = None
    typical_length: str | None = None
    interests: list[str] | None = None
    opinions: dict[str, str] | None = None
    sample_messages: list[str] | None = Field(default=None, min_length=MIN_SAMPLE_MESSAGES)
    conversation_habits: str | None = None
    languages: str | None = None

    @field_validator("personality_traits", "interests")
    @classmethod
    def clean_list(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else dedupe(v)


class PersonaOut(PersonaBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    created_at: datetime
    conversation_count: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def voice_profile(self) -> list[str]:
        """The voice rules derived from `sample_messages` and fed to the model.

        Exposed so whoever authors a persona can see what their samples actually
        taught it, and fix the samples rather than guessing at the prose fields.
        """
        return describe_voice(
            profile_voice(tuple(self.sample_messages), self.speaking_style)
        )
