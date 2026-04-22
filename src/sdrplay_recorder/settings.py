"""Application settings loaded from environment."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SDR_PLAY_", env_file=".env")

    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8080)
    queue_maxsize: int = Field(default=32)
    backend: str = Field(default="mock")
