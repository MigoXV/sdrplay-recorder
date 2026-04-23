"""Application settings loaded from environment."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ServiceSettings:
    """Runtime settings for the service."""

    host: str = "0.0.0.0"
    port: int = 28901
    queue_maxsize: int = 32
