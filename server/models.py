from datetime import date
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator


Identifier = Annotated[str, StringConstraints(pattern=r'^[A-Za-z0-9_.-]{1,80}$')]


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class VisitMetadata(Input):
    visit_id: UUID
    seller_id: Identifier
    point_id: Identifier
    trip_id: Identifier
    shift_date: date
    captured_at: AwareDatetime
    timezone: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    region: Identifier | None = None

    @model_validator(mode='after')
    def local_shift_date(self):
        try:
            local = self.captured_at.astimezone(ZoneInfo(self.timezone))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError('timezone must be an IANA name') from exc
        if local.date() != self.shift_date:
            raise ValueError('shift_date must match captured_at in timezone')
        return self


class Turn(Input):
    turn_id: Identifier
    role: Literal['seller', 'customer', 'unknown']
    text: Annotated[str, StringConstraints(min_length=1, max_length=6000)]
    start_ms: int | None = Field(None, ge=0)
    end_ms: int | None = Field(None, ge=0)

    @model_validator(mode='after')
    def valid_turn(self):
        if not self.text.strip():
            raise ValueError('Turn text must contain at least one visible character')
        if (self.start_ms is None) != (self.end_ms is None):
            raise ValueError('Turn timestamps must be supplied together')
        if self.start_ms is not None and self.end_ms < self.start_ms:
            raise ValueError('end_ms must be at or after start_ms')
        return self


class VisitInput(VisitMetadata):
    transcript: list[Turn] = Field(min_length=1, max_length=1500)
    raw_transcript: str | None = Field(None, max_length=300000)

    @model_validator(mode='after')
    def unique_turns(self):
        if len({turn.turn_id for turn in self.transcript}) != len(self.transcript):
            raise ValueError('Turn IDs must be unique within a visit')
        return self

    def intake(self):
        payload = self.model_dump(mode='json', exclude_none=True)
        transcript = payload.pop('transcript')
        raw_transcript = payload.pop('raw_transcript', None)
        return payload, transcript, raw_transcript


class ReviewInput(Input):
    turn_id: Identifier
    decision: Literal['confirmed', 'dismissed', 'needs_follow_up']
    note: str = Field('', max_length=3000)


class QuestionInput(Input):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
