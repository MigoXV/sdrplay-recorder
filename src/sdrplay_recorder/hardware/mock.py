"""Deterministic mock SDR backend for local development and tests."""

from __future__ import annotations

import asyncio

import numpy as np

from sdrplay_recorder.hardware.base import AudioChunk, SdrHardware, SdrHardwareError
from sdrplay_recorder.models import StreamConfig


class MockSdrBackend(SdrHardware):
    """Simple sine-wave backend producing int16 PCM."""

    def __init__(self) -> None:
        self._running = False
        self._config: StreamConfig | None = None
        self._phase = 0.0
        self._chunk_size = 960
        self._tone_hz = 1000.0

    async def configure(self, config: StreamConfig) -> None:
        self._config = config
        sample_rate = config.webrtc.target_sample_rate_hz
        self._chunk_size = int(sample_rate * 0.02)
        if self._chunk_size <= 0:
            raise SdrHardwareError("Invalid derived chunk size")

    async def start(self) -> None:
        if self._config is None:
            raise SdrHardwareError("configure() must be called before start()")
        self._running = True
        self._phase = 0.0

    async def stop(self) -> None:
        self._running = False

    async def read_audio_chunk(self) -> AudioChunk:
        if not self._running or self._config is None:
            raise SdrHardwareError("Hardware is not running")

        sample_rate = self._config.webrtc.target_sample_rate_hz
        duration_s = self._chunk_size / sample_rate
        await asyncio.sleep(duration_s)

        t = (
            np.arange(self._chunk_size, dtype=np.float32)
            / sample_rate
            + self._phase
        )
        signal = np.sin(2 * np.pi * self._tone_hz * t) * 0.5
        pcm = np.clip(signal * np.iinfo(np.int16).max, -32768, 32767).astype(
            np.int16
        )
        self._phase += self._chunk_size / sample_rate
        return AudioChunk(
            data=pcm.tobytes(),
            sample_rate=sample_rate,
            channels=1,
        )

    @property
    def is_running(self) -> bool:
        return self._running
