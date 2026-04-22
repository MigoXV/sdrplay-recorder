"""SoapySDR SDRplay backend skeleton."""

from __future__ import annotations

import importlib
import types
import numpy as np

from sdrplay_recorder.hardware.base import AudioChunk, SdrHardware, SdrHardwareError
from sdrplay_recorder.models import StreamConfig


class SoapySdrPlayBackend(SdrHardware):
    """Best-effort SoapySDR backend.

    The project is designed so Mock backend can be used immediately, while Soapy
    can be switched on at runtime when SDR hardware and drivers are available.
    """

    SOAPY_MODULE = "SoapySDR"

    def __init__(self) -> None:
        try:
            self._soapysdr = importlib.import_module(self.SOAPY_MODULE)
            self._soapy_stream_constants = getattr(self._soapysdr, "SOAPY_SDR_RX", 0)
        except ModuleNotFoundError as exc:
            raise SdrHardwareError(
                "SoapySDR package is required for this backend"
            ) from exc
        self._device = None
        self._stream = None
        self._running = False
        self._config: StreamConfig | None = None
        self._chunk_size = 960

    async def configure(self, config: StreamConfig) -> None:
        self._config = config
        self._chunk_size = int(config.webrtc.target_sample_rate_hz * 0.02)
        if self._chunk_size <= 0:
            raise SdrHardwareError("Invalid chunk size")

        if self._device is not None:
            self._apply_runtime_configuration(config)

    async def start(self) -> None:
        if self._config is None:
            raise SdrHardwareError("configure() must be called before start()")
        if self._running:
            return

        args = {"driver": "sdrplay"}
        args.update(self._config.hardware.extra)
        self._device = self._soapysdr.Device(args)

        self._apply_runtime_configuration(self._config)
        stream_format = getattr(self._soapysdr, "SOAPY_SDR_CF32", "CF32")
        self._stream = self._device.setupStream(
            self._soapy_stream_constants, stream_format
        )
        self._device.activateStream(self._stream)
        self._running = True

    async def stop(self) -> None:
        self._running = False
        if self._stream is not None and self._device is not None:
            try:
                self._device.deactivateStream(self._stream)
                self._device.closeStream(self._stream)
            finally:
                self._stream = None
                self._device = None

    async def read_audio_chunk(self) -> AudioChunk:
        if not self._running or self._device is None or self._stream is None:
            raise SdrHardwareError("Hardware is not running")
        if self._config is None:
            raise SdrHardwareError("Hardware not configured")

        iq_buffer = np.zeros((1, self._chunk_size), dtype=np.complex64)
        result = self._device.readStream(
            self._stream,
            [iq_buffer],
            self._chunk_size,
            100000,
        )

        samples_read = _extract_samples_read(result)
        if samples_read <= 0:
            raise SdrHardwareError("No samples from SDR device")
        samples = _complex_to_pcm_int16(
            iq_buffer[0, :samples_read], self._config.demodulation.audio_gain
        )
        return AudioChunk(
            data=samples.tobytes(),
            sample_rate=self._config.webrtc.target_sample_rate_hz,
            channels=1,
        )

    @property
    def is_running(self) -> bool:
        return self._running

    def _apply_runtime_configuration(self, config: StreamConfig) -> None:
        if self._device is None:
            return
        if config.tuning.center_frequency_hz > 0:
            self._device.setFrequency(
                self._soapy_stream_constants,
                0,
                config.tuning.center_frequency_hz,
            )
        self._device.setSampleRate(
            self._soapy_stream_constants,
            0,
            float(config.tuning.sample_rate_hz),
        )
        if config.tuning.rf_bandwidth_hz > 0:
            self._device.setBandwidth(
                self._soapy_stream_constants,
                0,
                float(config.tuning.rf_bandwidth_hz),
            )
        if config.tuning.agc_enabled is True:
            self._device.setGainMode(
                self._soapy_stream_constants, 0, True
            )
            return
        self._device.setGainMode(self._soapy_stream_constants, 0, False)
        if config.tuning.if_gain_db is not None:
            self._device.setGain(
                self._soapy_stream_constants, 0, float(config.tuning.if_gain_db)
            )


def _extract_samples_read(result: int | types.SimpleNamespace | object) -> int:
    if isinstance(result, int):
        return result
    if hasattr(result, "ret"):
        return int(getattr(result, "ret"))
    return 0


def _complex_to_pcm_int16(samples: np.ndarray, gain: float) -> np.ndarray:
    audio = np.real(samples) * gain
    if np.max(np.abs(audio)) > 0:
        audio = audio / np.max(np.abs(audio))
    scaled = np.clip(audio * 32767.0, -32768, 32767)
    return scaled.astype(np.int16)
