"""SoapySDR SDRplay backend with simple software demodulation."""

from __future__ import annotations

import importlib
import math
import types

import numpy as np
from scipy import signal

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
        self._iq_sos: np.ndarray | None = None
        self._iq_zi_real: np.ndarray | None = None
        self._iq_zi_imag: np.ndarray | None = None
        self._iq_decimation = 1
        self._if_rate = 48_000
        self._audio_sos: np.ndarray | None = None
        self._audio_zi: np.ndarray | None = None
        self._audio_dc_sos: np.ndarray | None = None
        self._audio_dc_zi: np.ndarray | None = None
        self._deemphasis_state = np.zeros(1, dtype=np.float32)
        self._peak_state = np.ones(1, dtype=np.float32)

    async def configure(self, config: StreamConfig) -> None:
        self._config = config
        self._chunk_size = max(
            1024,
            int(config.tuning.sample_rate_hz * 0.02),
        )
        if self._chunk_size <= 0:
            raise SdrHardwareError("Invalid chunk size")
        self._prepare_dsp(config)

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
        self._reset_dsp_state()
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
        if config.tuning.agc_enabled is True or config.tuning.if_gain_db is None:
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
        mode = self._config.demodulation.mode
        gain = self._config.demodulation.audio_gain

        if not self._config.demodulation.enabled:
            iq = self._filter_and_decimate_iq(samples)
            stage_rate = self._if_rate
            audio = np.real(iq).astype(np.float32, copy=False)
        elif mode == DemodMode.FM:
            iq = self._filter_and_decimate_iq(samples)
            stage_rate = self._if_rate
            audio = self._demodulate_fm(iq)
        elif mode == DemodMode.AM:
            iq = self._filter_and_decimate_iq(samples)
            stage_rate = self._if_rate
            audio = self._demodulate_am(iq)
        elif mode in {DemodMode.USB, DemodMode.LSB}:
            iq = self._filter_and_decimate_iq(samples)
            stage_rate = self._if_rate
            audio = np.real(iq).astype(np.float32, copy=False)
        elif mode == DemodMode.RAW_PASSTHROUGH:
            stage_rate = self._config.tuning.sample_rate_hz
            audio = np.real(samples).astype(np.float32, copy=False)
        else:
            iq = self._filter_and_decimate_iq(samples)
            stage_rate = self._if_rate
            audio = np.real(iq).astype(np.float32, copy=False)

        if self._audio_sos is not None and self._audio_zi is not None and audio.size:
            audio, self._audio_zi = signal.sosfilt(self._audio_sos, audio, zi=self._audio_zi)

        audio = _resample_audio(audio, stage_rate, target_rate)

        audio = _apply_deemphasis(
            audio,
            target_rate,
            self._config.demodulation.deemphasis_ms,
            self._deemphasis_state,
        )

        if self._audio_dc_sos is not None and self._audio_dc_zi is not None and audio.size:
            audio, self._audio_dc_zi = signal.sosfilt(
                self._audio_dc_sos, audio, zi=self._audio_dc_zi
            )

        return _float_audio_to_pcm_int16(audio, gain, self._peak_state)

    def _demodulate_fm(self, samples: np.ndarray) -> np.ndarray:
        limited = _limit_complex_magnitude(samples)
        prev = self._prev_iq
        if prev is None:
            prev = limited[0]

        shifted = np.empty_like(limited)
        shifted[0] = prev
        shifted[1:] = limited[:-1]
        self._prev_iq = limited[-1]

        prod = limited * np.conjugate(shifted)
        return np.angle(prod).astype(np.float32) / np.pi

    def _demodulate_am(self, samples: np.ndarray) -> np.ndarray:
        audio = np.abs(samples).astype(np.float32)
        return audio - np.mean(audio, dtype=np.float32)

    def _prepare_dsp(self, config: StreamConfig) -> None:
        input_rate = int(config.tuning.sample_rate_hz)
        target_rate = int(config.webrtc.target_sample_rate_hz)
        mode = config.demodulation.mode

        if mode == DemodMode.FM:
            desired_if_rate = min(input_rate, max(target_rate * 5, 240_000))
            channel_cutoff_hz = min(
                100_000.0,
                max(75_000.0, config.tuning.rf_bandwidth_hz * 0.45),
            )
            audio_cutoff_hz = min(15_000.0, target_rate * 0.42)
        elif mode == DemodMode.AM:
            desired_if_rate = min(input_rate, max(target_rate * 4, 96_000))
            channel_cutoff_hz = min(12_000.0, input_rate * 0.2)
            audio_cutoff_hz = min(8_000.0, target_rate * 0.45)
        else:
            desired_if_rate = min(input_rate, max(target_rate * 2, 96_000))
            channel_cutoff_hz = min(20_000.0, input_rate * 0.25)
            audio_cutoff_hz = min(18_000.0, target_rate * 0.45)

        self._iq_decimation = max(1, int(input_rate // desired_if_rate))
        self._if_rate = max(1, int(input_rate / self._iq_decimation))

        iq_cutoff_hz = min(channel_cutoff_hz, self._if_rate * 0.45)
        if iq_cutoff_hz > 0 and input_rate > 0:
            self._iq_sos = signal.butter(
                6,
                iq_cutoff_hz,
                btype="lowpass",
                fs=input_rate,
                output="sos",
            )
        else:
            self._iq_sos = None

        if audio_cutoff_hz > 0 and self._if_rate > 0:
            self._audio_sos = signal.butter(
                6,
                audio_cutoff_hz,
                btype="lowpass",
                fs=self._if_rate,
                output="sos",
            )
        else:
            self._audio_sos = None

        if target_rate > 200:
            self._audio_dc_sos = signal.butter(
                2,
                30.0,
                btype="highpass",
                fs=target_rate,
                output="sos",
            )
        else:
            self._audio_dc_sos = None

        self._reset_dsp_state()

    def _reset_dsp_state(self) -> None:
        self._prev_iq = None
        self._deemphasis_state = np.zeros(1, dtype=np.float32)
        self._peak_state = np.ones(1, dtype=np.float32)

        if self._iq_sos is not None:
            zi = signal.sosfilt_zi(self._iq_sos).astype(np.float32)
            self._iq_zi_real = np.zeros_like(zi)
            self._iq_zi_imag = np.zeros_like(zi)
        else:
            self._iq_zi_real = None
            self._iq_zi_imag = None

        if self._audio_sos is not None:
            zi = signal.sosfilt_zi(self._audio_sos).astype(np.float32)
            self._audio_zi = np.zeros_like(zi)
        else:
            self._audio_zi = None

        if self._audio_dc_sos is not None:
            zi = signal.sosfilt_zi(self._audio_dc_sos).astype(np.float32)
            self._audio_dc_zi = np.zeros_like(zi)
        else:
            self._audio_dc_zi = None

    def _filter_and_decimate_iq(self, samples: np.ndarray) -> np.ndarray:
        filtered = samples
        if self._iq_sos is not None and self._iq_zi_real is not None and self._iq_zi_imag is not None:
            real, self._iq_zi_real = signal.sosfilt(
                self._iq_sos, samples.real.astype(np.float32, copy=False), zi=self._iq_zi_real
            )
            imag, self._iq_zi_imag = signal.sosfilt(
                self._iq_sos, samples.imag.astype(np.float32, copy=False), zi=self._iq_zi_imag
            )
            filtered = real.astype(np.complex64) + 1j * imag.astype(np.complex64)

        if self._iq_decimation > 1:
            filtered = filtered[:: self._iq_decimation]
        return filtered


def _extract_samples_read(result: int | types.SimpleNamespace | object) -> int:
    if isinstance(result, int):
        return result
    if hasattr(result, "ret"):
        return int(getattr(result, "ret"))
    return 0


def _limit_complex_magnitude(samples: np.ndarray) -> np.ndarray:
    if samples.size == 0:
        return samples
    magnitude = np.abs(samples).astype(np.float32, copy=False)
    magnitude = np.maximum(magnitude, np.float32(1e-12))
    return (samples / magnitude).astype(np.complex64, copy=False)


def _resample_audio(
    samples: np.ndarray,
    source_rate: int,
    target_rate: int,
) -> np.ndarray:
    if samples.size == 0 or source_rate == target_rate:
        return samples.astype(np.float32, copy=False)

    if source_rate <= 0 or target_rate <= 0:
        return samples.astype(np.float32, copy=False)

    factor = math.gcd(int(source_rate), int(target_rate))
    up = max(1, target_rate // factor)
    down = max(1, source_rate // factor)
    return signal.resample_poly(samples.astype(np.float32, copy=False), up, down).astype(
        np.float32,
        copy=False,
    )


def _apply_deemphasis(
    samples: np.ndarray,
    sample_rate: int,
    deemphasis_ms: float | None,
    state: np.ndarray,
) -> np.ndarray:
    if samples.size == 0 or not deemphasis_ms or deemphasis_ms <= 0:
        return samples

    dt = 1.0 / sample_rate
    rc = _resolve_deemphasis_seconds(deemphasis_ms)
    alpha = dt / (rc + dt)
    out = np.empty_like(samples, dtype=np.float32)
    last = state[0]
    for idx, value in enumerate(samples.astype(np.float32, copy=False)):
        last = last + alpha * (value - last)
        out[idx] = last
    state[0] = last
    return out


def _resolve_deemphasis_seconds(value: float) -> float:
    if value <= 0:
        return 0.0
    if value >= 1.0:
        return value / 1_000_000.0
    return value / 1000.0


def _float_audio_to_pcm_int16(samples: np.ndarray, gain: float, peak_state: np.ndarray) -> np.ndarray:
    audio = samples.astype(np.float32, copy=False) * np.float32(gain)
    current_peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    tracked_peak = max(current_peak, float(peak_state[0]) * 0.98)
    if tracked_peak < 1e-4:
        tracked_peak = 1.0
    peak_state[0] = tracked_peak
    audio = audio / tracked_peak
    scaled = np.clip(audio * 32767.0, -32768, 32767)
    return scaled.astype(np.int16)
