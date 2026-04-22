"""Pydantic data models for API and stream configuration."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class GainMode(str, Enum):
    AUTO = "auto"
    MANUAL = "manual"


class DemodMode(str, Enum):
    FM = "fm"
    AM = "am"
    LSB = "lsb"
    USB = "usb"
    RAW_PASSTHROUGH = "raw_passthrough"


class StreamState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    ERROR = "error"


SessionState = StreamState


class SdrTuningConfig(BaseModel):
    """Core SDR tuning config."""

    center_frequency_hz: int = Field(
        default=102_300_000,
        ge=100_000,
        le=6_000_000_000,
        description="Receive center frequency in Hertz.",
    )
    sample_rate_hz: int = Field(
        default=1_000_000,
        ge=100_000,
        le=10_000_000,
        description="SDR device sample rate in Hertz.",
    )
    rf_bandwidth_hz: int = Field(
        default=200_000,
        ge=1_000,
        le=80_000_000,
        description="RF bandwidth in Hertz.",
    )
    gain_mode: GainMode = Field(
        default=GainMode.AUTO,
        description="SDR gain mode.",
    )
    if_gain_db: float | None = Field(
        default=None,
        ge=-80.0,
        le=120.0,
        description="Intermediate-frequency gain in dB (manual mode).",
    )
    ppm: float = Field(
        default=0.0,
        ge=-200.0,
        le=200.0,
        description="Frequency offset in ppm.",
    )
    lna_state: int = Field(
        default=0,
        ge=0,
        le=10,
        description="LNA state index.",
    )
    agc_enabled: bool = Field(
        default=False,
        description="Whether AGC is enabled in SDR hardware.",
    )


class DemodulationConfig(BaseModel):
    """Software demodulation config."""

    enabled: bool = Field(default=True, description="Whether demodulation layer is used.")
    mode: DemodMode = Field(
        default=DemodMode.FM,
        description="Demodulation mode.",
    )
    audio_gain: float = Field(
        default=1.0,
        gt=0.0,
        le=10.0,
        description="Post gain on output audio stream.",
    )
    deemphasis_ms: float | None = Field(
        default=50.0,
        ge=0.0,
        le=500.0,
        description="Optional de-emphasis constant. Historical field name; values >= 1 are interpreted as microseconds.",
    )


class HardwareOptions(BaseModel):
    """Pass-through options sent to hardware backend."""

    extra: dict[str, Any] = Field(
        default_factory=dict,
        description="Raw dictionary passed to underlying driver.",
    )


class WebRtcConfig(BaseModel):
    """WebRTC transport config."""

    opus_bitrate_bps: int = Field(
        default=64000,
        ge=6000,
        le=320000,
        description="Target Opus bitrate in bps.",
    )
    target_sample_rate_hz: int = Field(
        default=48000,
        ge=8000,
        le=96000,
        description="Internal PCM target sample rate before WebRTC encode.",
    )
    target_channels: int = Field(
        default=1,
        ge=1,
        le=2,
        description="Audio channel count for output stream.",
    )


class StreamConfig(BaseModel):
    tuning: SdrTuningConfig = Field(default_factory=SdrTuningConfig)
    demodulation: DemodulationConfig = Field(default_factory=DemodulationConfig)
    hardware: HardwareOptions = Field(default_factory=HardwareOptions)
    webrtc: WebRtcConfig = Field(default_factory=WebRtcConfig)


class StreamConfigPatch(BaseModel):
    """Partial config patch."""

    tuning: SdrTuningConfig | None = None
    demodulation: DemodulationConfig | None = None
    hardware: HardwareOptions | None = None
    webrtc: WebRtcConfig | None = None


class StreamConfigState(BaseModel):
    config: StreamConfig
    changed_fields: list[str] = Field(default_factory=list)


class StreamStartRequest(BaseModel):
    config: StreamConfig | None = None


class SessionRequest(BaseModel):
    session_id: str | None = None


class SessionStatus(BaseModel):
    state: StreamState
    session_id: str | None
    running: bool
    config: StreamConfig | None = None
    dropped_frames: int = 0
    connected_clients: int = 0
    last_error: str | None = None


class OfferRequest(BaseModel):
    sdp: str
    type: Literal["offer"] = "offer"
    session_id: str | None = None


class OfferResponse(BaseModel):
    sdp: str
    type: Literal["answer"] = "answer"
    session_id: str


class ConfigUpdateRequest(BaseModel):
    config: StreamConfigPatch


class ConfigPatchResponse(BaseModel):
    status: str
    config: StreamConfig
    message: str = ""


class StreamResponse(BaseModel):
    status: str
    message: str


class VersionInfo(BaseModel):
    name: str
    version: str


class PydanticSdrException(ValueError):
    """Custom domain exception used by service and API layers."""
