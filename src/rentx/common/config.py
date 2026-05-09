from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AntiBotConfig(BaseModel):
    headed: bool = False
    storage_state_dir: Path = Path("data/browser")
    min_action_ms: int = 200
    max_action_ms: int = 800
    page_idle_min_ms: int = 2000
    page_idle_max_ms: int = 6000
    consecutive_block_threshold: int = 3
    proxy_url: str | None = None


class SearchConfig(BaseModel):
    user_agent: str = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    )
    viewport_width: int = 1440
    viewport_height: int = 900
    max_pages: int = 20
    max_concurrent: int = 1


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RENTX_",
        env_nested_delimiter="__",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    data_dir: Path = Path("data")
    anti_bot: AntiBotConfig = Field(default_factory=AntiBotConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    # Loaded from .env. Field alias keeps the user's existing
    # ``GOOGLE_PLACE_API=...`` env var working without a RENTX_ prefix.
    google_place_api: str | None = Field(default=None, alias="GOOGLE_PLACE_API")
    extras: dict[str, Any] = Field(default_factory=dict)

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    def ensure_dirs(self) -> None:
        for p in (self.raw_dir, self.processed_dir, self.logs_dir, self.anti_bot.storage_state_dir):
            p.mkdir(parents=True, exist_ok=True)


def load_settings(yaml_path: Path | None = None) -> Settings:
    overrides: dict[str, Any] = {}
    if yaml_path and yaml_path.exists():
        overrides = yaml.safe_load(yaml_path.read_text()) or {}
    return Settings(**overrides)
