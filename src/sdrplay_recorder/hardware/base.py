"""Base classes for SDR hardware adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from sdrplay_recorder.models import StreamConfig


@dataclass(slots=True)
class AudioChunk:
    """Raw PCM int16 chunk produced by a hardware backend."""

    data: bytes
    sample_rate: int
    channels: int = 1


class SdrHardwareError(RuntimeError):
    """Error raised by hardware adapters."""


class SdrHardware(ABC):
    """Abstract SDR hardware interface used by the streaming service."""

    @abstractmethod
    async def configure(self, config: StreamConfig) -> None:
        """Apply hardware stream configuration."""

    @abstractmethod
    async def start(self) -> None:
        """Start capture and return quickly."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop capture and cleanup resources."""

    @abstractmethod
    async def read_audio_chunk(self) -> AudioChunk:
        """Read one PCM chunk from hardware."""

    @property
    @abstractmethod
    def is_running(self) -> bool:
        """Whether hardware capture is currently active."""
