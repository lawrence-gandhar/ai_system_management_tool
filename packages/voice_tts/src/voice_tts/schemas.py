from pydantic import BaseModel, Field


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1)
    model: str | None = Field(default=None, max_length=200)
    voice: str | None = Field(default=None, pattern=r"^[\w.-]{1,64}$")
    speed: float = Field(default=1.0, ge=0.25, le=4.0)
