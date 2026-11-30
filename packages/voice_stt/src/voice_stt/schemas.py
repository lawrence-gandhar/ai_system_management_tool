from pydantic import BaseModel


class Segment(BaseModel):
    start: float
    end: float
    text: str


class TranscriptionResponse(BaseModel):
    model: str
    text: str
    language: str | None
    duration_s: float
    segments: list[Segment]
