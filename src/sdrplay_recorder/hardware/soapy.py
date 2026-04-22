"""SoapySDR SDRplay backend with simple software demodulation."""

from __future__ import annotations

import importlib
import types

import numpy as np

from sdrplay_recorder.hardware.base import AudioChunk, SdrHardware, SdrHardwareError
from sdrplay_recorder.models import DemodMode, StreamConfig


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
        self._prev_iq: complex | None = None
        self._fm_state = np.zeros(1, dtype=np.float32)

    async def configure(self, config: StreamConfig) -> None:
        self._config = config
        self._chunk_size = max(
            1024,
            int(config.tuning.sample_rate_hz * 0.02),
        )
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
        self._prev_iq = None
        self._fm_state = np.zeros(1, dtype=np.float32)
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
        samples = self._demodulate_to_pcm_int16(iq_buffer[0, :samples_read])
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

    def _demodulate_to_pcm_int16(self, samples: np.ndarray) -> np.ndarray:
        assert self._config is not None
        target_rate = self._config.webrtc.target_sample_rate_hz
        source_rate = self._config.tuning.sample_rate_hz
        mode = self._config.demodulation.mode
        gain = self._config.demodulation.audio_gain

        if not self._config.demodulation.enabled:
            audio = np.real(samples).astype(np.float32)
        elif mode == DemodMode.FM:
            audio = self._demodulate_fm(samples)
        elif mode == DemodMode.AM:
            audio = self._demodulate_am(samples)
        elif mode in {DemodMode.USB, DemodMode.LSB}:
            audio = np.real(samples).astype(np.float32)
        elif mode == DemodMode.RAW_PASSTHROUGH:
            audio = np.real(samples).astype(np.float32)
        else:
            audio = np.real(samples).astype(np.float32)

        audio = _highpass_dc_block(audio, self._fm_state)
        audio = _resample_audio(audio, source_rate, target_rate)
        audio = _apply_deemphasis(
            audio,
            target_rate,
            self._config.demodulation.deemphasis_ms,
        )
        return _float_audio_to_pcm_int16(audio, gain)

    def _demodulate_fm(self, samples: np.ndarray) -> np.ndarray:
        prev = self._prev_iq
        if prev is None:
            prev = samples[0]

        shifted = np.empty_like(samples)
        shifted[0] = prev
        shifted[1:] = samples[:-1]
        self._prev_iq = samples[-1]

        prod = samples * np.conjugate(shifted)
        return np.angle(prod).astype(np.float32)

    def _demodulate_am(self, samples: np.ndarray) -> np.ndarray:
        audio = np.abs(samples).astype(np.float32)
        return audio - np.mean(audio, dtype=np.float32)


def _extract_samples_read(result: int | types.SimpleNamespace | object) -> int:
    if isinstance(result, int):
        return result
    if hasattr(result, "ret"):
        return int(getattr(result, "ret"))
    return 0


def _highpass_dc_block(samples: np.ndarray, state: np.ndarray) -> np.ndarray:
    if samples.size == 0:
        return samples
    alpha = np.float32(0.995)
    out = np.empty_like(samples, dtype=np.float32)
    prev_y = state[0]
    prev_x = np.float32(0.0)
    for idx, value in enumerate(samples.astype(np.float32, copy=False)):
        y = value - prev_x + alpha * prev_y
        out[idx] = y
        prev_x = value
        prev_y = y
    state[0] = prev_y
    return out


def _resample_audio(
    samples: np.ndarray,
    source_rate: int,
    target_rate: int,
) -> np.ndarray:
    if samples.size == 0 or source_rate == target_rate:
        return samples.astype(np.float32, copy=False)

    ratio = target_rate / source_rate
    if ratio <= 0:
        return samples.astype(np.float32, copy=False)

    target_len = max(1, int(len(samples) * ratio))
    x = np.arange(len(samples), dtype=np.float32)
    xi = np.linspace(0.0, len(samples) - 1, target_len, dtype=np.float32)
    return np.interp(xi, x, samples.astype(np.float32)).astype(np.float32)


def _apply_deemphasis(
    samples: np.ndarray,
    sample_rate: int,
    deemphasis_ms: float | None,
) -> np.ndarray:
    if samples.size == 0 or not deemphasis_ms or deemphasis_ms <= 0:
        return samples

    dt = 1.0 / sample_rate
    rc = deemphasis_ms / 1000.0
    alpha = dt / (rc + dt)
    out = np.empty_like(samples, dtype=np.float32)
    last = np.float32(0.0)
    for idx, value in enumerate(samples.astype(np.float32, copy=False)):
        last = last + alpha * (value - last)
        out[idx] = last
    return out


def _float_audio_to_pcm_int16(samples: np.ndarray, gain: float) -> np.ndarray:
    audio = samples.astype(np.float32, copy=False) * np.float32(gain)
    peak = np.max(np.abs(audio)) if audio.size else 0.0
    if peak > 0:
        audio = audio / peak
    scaled = np.clip(audio * 32767.0, -32768, 32767)
    return scaled.astype(np.int16)
