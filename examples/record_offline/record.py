"""离线录音 Demo：直接调用底层硬件 API，按 PCM chunk 落盘。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import asyncio
import typer
import soundfile as sf

import numpy as np

from sdrplay_recorder.hardware import (
    AudioChunk,
    SdrHardwareError,
    SoapySdrPlayBackend,
)
from sdrplay_recorder.models import DemodMode, StreamConfig


def _validate_options(
    demod_mode: str,
) -> None:
    if demod_mode not in [mode.value for mode in DemodMode]:
        raise typer.BadParameter("--demod-mode must be one of FM/AM/USB/LSB/RAW_PASSTHROUGH")


def _make_output_dir() -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path("data-bin/record") / ts
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def _resample_chunk(chunk: AudioChunk, target_rate: int) -> AudioChunk:
    if chunk.sample_rate == target_rate:
        return chunk

    src = np.frombuffer(chunk.data, dtype=np.int16)
    if len(src) == 0:
        return chunk

    ratio = target_rate / chunk.sample_rate
    target_len = max(1, int(len(src) * ratio))
    x = np.arange(len(src), dtype=np.float32)
    xi = np.linspace(0.0, len(src) - 1, target_len, dtype=np.float32)
    data = np.interp(xi, x, src.astype(np.float32))
    data = np.clip(data, -32768, 32767).astype(np.int16)

    return AudioChunk(
        data=data.tobytes(),
        sample_rate=target_rate,
        channels=chunk.channels,
    )


def main(
    seconds: int = 10,
    sample_rate: int = 48_000,
    center_frequency: int = 90_500_000,
    rf_sample_rate: int = 1_000_000,
    rf_bandwidth: int = 200_000,
    ppm: float = 0.0,
    audio_gain: float = 1.0,
    deemphasis_us: float = 50.0,
    demod_mode: str = DemodMode.FM.value,
    if_gain_db: float | None = None,
    agc: bool = True,
) -> int:
    _validate_options(
        demod_mode=demod_mode,
    )

    args = SimpleNamespace(
        seconds=seconds,
        sample_rate=sample_rate,
        center_frequency=center_frequency,
        rf_sample_rate=rf_sample_rate,
        rf_bandwidth=rf_bandwidth,
        ppm=ppm,
        audio_gain=audio_gain,
        deemphasis_us=deemphasis_us,
        demod_mode=demod_mode,
        if_gain_db=if_gain_db,
        agc=agc,
    )
    return asyncio.run(_run(args))


async def _run(args: SimpleNamespace) -> int:
    if args.seconds <= 0:
        print("--seconds must be > 0")
        return 2

    if SoapySdrPlayBackend is None:
        print("Soapy backend not available; install SoapySDR")
        return 3
    backend = SoapySdrPlayBackend()

    config = StreamConfig()
    config.tuning.center_frequency_hz = args.center_frequency
    config.tuning.sample_rate_hz = args.rf_sample_rate
    config.tuning.rf_bandwidth_hz = args.rf_bandwidth
    config.tuning.ppm = args.ppm
    config.tuning.agc_enabled = args.agc
    if args.if_gain_db is not None:
        config.tuning.if_gain_db = args.if_gain_db
    config.demodulation.audio_gain = args.audio_gain
    config.demodulation.deemphasis_ms = args.deemphasis_us
    config.demodulation.mode = args.demod_mode
    config.webrtc.target_sample_rate_hz = args.sample_rate

    out_dir = _make_output_dir()
    out_path = out_dir / "audio.wav"

    total_samples = 0

    target_frames = max(1, args.seconds * args.sample_rate)
    wf = sf.SoundFile(
        str(out_path),
        mode="w",
        samplerate=args.sample_rate,
        channels=1,
        format="WAV",
        subtype="PCM_16",
    )

    try:
        await backend.configure(config)
        await backend.start()

        while total_samples < target_frames:
            chunk = await backend.read_audio_chunk()
            chunk = _resample_chunk(chunk, args.sample_rate)
            samples = np.frombuffer(chunk.data, dtype=np.int16)
            if chunk.channels > 1 and samples.size:
                samples = samples.reshape((-1, chunk.channels))[:, 0]
            wf.write(samples)
            total_samples += len(samples)

        print(f"saved: {out_path}")
        return 0
    except KeyboardInterrupt:
        print("stopped")
        return 0
    except SdrHardwareError as exc:
        print(f"backend error: {exc}")
        return 1
    finally:
        wf.close()
        await backend.stop()


if __name__ == "__main__":
    typer.run(main)
