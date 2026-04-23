"""Hardware abstraction for SDR frontends."""

from .base import AudioChunk, SdrHardware, SdrHardwareError

try:
    from .soapy import SoapySdrPlayBackend
except Exception:  # pragma: no cover - import-time optional dependency
    SoapySdrPlayBackend = None  # type: ignore[assignment]

__all__ = [
    "AudioChunk",
    "SdrHardware",
    "SdrHardwareError",
    "SoapySdrPlayBackend",
]
