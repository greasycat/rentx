from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

SCHEMA_VERSION = "1"


class Unit(BaseModel):
    bed: int | None = None
    bath: float | None = None
    sqft: int | None = None
    price: int | None = None
    available_from: datetime | None = None
    unit_label: str | None = None


class Agent(BaseModel):
    agent_id: str
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    agency: str | None = None
    contact_form_url: str | None = None


class Review(BaseModel):
    review_id: str
    listing_id: str
    source: str
    text: str
    rating: int | None = None
    date: datetime | None = None
    author_handle: str | None = None
    sentiment_score: float | None = None
    review_topics: list[str] = Field(default_factory=list)


class Listing(BaseModel):
    listing_id: str
    source: str
    name: str | None = None
    address: str
    lat: float | None = None
    lng: float | None = None
    url: str
    units: list[Unit] = Field(default_factory=list)
    amenities: list[str] = Field(default_factory=list)
    photo_count: int | None = None
    pet_policy: str | None = None
    cats_allowed: bool | None = None
    dogs_allowed: bool | None = None
    parking: str | None = None
    utilities_included: list[str] = Field(default_factory=list)
    agent: Agent | None = None
    agent_email_status: str = "none"
    review_count: int | None = None
    avg_rating: float | None = None
    sentiment_mean: float | None = None
    top_topics: list[str] = Field(default_factory=list)
    status: str = "active"
    schema_version: str = SCHEMA_VERSION
    scraped_at: datetime
    enriched_at: datetime | None = None

    def flat_row(self) -> dict[str, Any]:
        d = self.model_dump(mode="json")
        d["units"] = [u for u in d["units"]]
        return d


class OutreachEvent(BaseModel):
    listing_id: str
    agent_id: str
    event: str
    ts: datetime
    payload_json: dict[str, Any] = Field(default_factory=dict)


class RunMetadata(BaseModel):
    run_id: str
    stage: str
    started_at: datetime
    finished_at: datetime | None = None
    config_snapshot: dict[str, Any] = Field(default_factory=dict)
    input_paths: list[str] = Field(default_factory=list)
    input_hashes: dict[str, str] = Field(default_factory=dict)
    output_paths: list[str] = Field(default_factory=list)
    git_sha: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)
