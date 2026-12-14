from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PublishRequest(BaseModel):
    slug: str = Field(max_length=255, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class PublicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    post_id: int
    slug: str
    status: Literal["preparing", "running", "succeeded", "failed", "needs_attention"]
    run_id: int | None = None
    error: str | None = None
    created_at: datetime
    updated_at: datetime
