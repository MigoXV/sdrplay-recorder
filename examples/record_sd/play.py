"""Realtime playback demo with sounddevice.

This example calls the low-level backend APIs directly:
configure -> start -> read_audio_chunk -> playback.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from pathlib import Path

import numpy as np

from sdrplay_recorder.hardware import AudioChunk, SdrHardwareError, MockSdrBackend, SoapySdrPlayBackend
from sdrplay_recorder.models import DemodMode, StreamConfig
from sdrplay_recorder.streaming.audio_buffer import PcmPlaybackBuffer


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Realtime SDR playback demo")
    parser.add_argument(
        "--backend",
        choices=("soapy", "mock"),
        default="soapy",
        help="Backend to use",
    )
    parser.add_argument("--seconds", type=int, default=0, help="Stop after N seconds, 0 means continuous")
    parser.add_argument("--sample-rate", type=int, default=48_000, help="PCM output sample rate")
    parser.add_argument("--channels", type=int, default=1, choices=[1], help="Output channels")
    parser.add_argument(
        "--center-frequency",
        type=int,
        default=90_500_000,
        help="SDR center frequency (Hz)",
    )
    parser.add_argument(
        "--rf-sample-rate",
        type=int,
        default=1_000_000,
        help="Hardware/tuner sampling rate (Hz)",
    )
    parser.add_argument("--rf-bandwidth", type=int, default=200_000, help="RF bandwidth (Hz)")
    parser.add_argument("--ppm", type=float, default=0.0, help="Tuner frequency correction in ppm")
    parser.add_argument("--audio-gain", type=float, default=1.0, help="Audio gain for demod chain")
    parser.add_argument(
        "--deemphasis-us",
        type=float,
        default=50.0,
        help="FM deemphasis constant in microseconds",
    )
    parser.add_argument(
        "--demod-mode",
        choices=[mode.value for mode in DemodMode],
        default=DemodMode.FM.value,
        help="Demod mode",
    )
    parser.add_argument("--if-gain-db", type=float, default=None, help="IF gain (manual mode)")
    parser.add_argument("--agc", action="store_true", default=True, help="Enable AGC")
    parser.add_argument(
        "--record-wav",
        action="store_true",
        help="Also dump captured PCM to data-bin/record_sd/{timestamp}.wav",
    )
    return parser.parse_args()


def _build_output_path() -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path("data-bin/record_sd")
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / f"{ts}.wav"


def _to_mono_int16(chunk: AudioChunk, target_rate: int) -> np.ndarray:
    samples = np.frombuffer(chunk.data, dtype=np.int16)
    if chunk.channels > 1 and samples.size:
        samples = samples.reshape((-1, chunk.channels))[:, 0]

    if chunk.sample_rate == target_rate:
        return samples

    if samples.size == 0:
        return samples

    ratio = target_rate / chunk.sample_rate
    target_len = max(1, int(len(samples) * ratio))
    x = np.arange(len(samples), dtype=np.float32)
    xi = np.linspace(0.0, len(samples) - 1, target_len, dtype=np.float32)
    resampled = np.interp(xi, x, samples.astype(np.float32))
    return np.clip(resampled, -32768, 32767).astype(np.int16)


async def main() -> int:
    args = parse_args()

    try:
        import sounddevice as sd  # type: ignore
    except Exception as exc:  # pragma: no cover - missing optional dependency
        print("sounddevice is not installed. Install with: pip install sounddevice")
        return 2

    if args.backend == "mock":
        backend = MockSdrBackend()
    else:
        if SoapySdrPlayBackend is None:
            print("Soapy backend not available, use --backend mock or install SoapySDR")
            return 3
        backend = SoapySdrPlayBackend()

    config = StreamConfig()
    config.tuning.center_frequency_hz = args.center_frequency
    config.tuning.sample_rate_hz = args.rf_sample_rate
    config.tuning.rf_bandwidth_hz = args.rf_bandwidth
    config.tuning.ppm = args.ppm
    config.demodulation.audio_gain = args.audio_gain
    config.demodulation.deemphasis_ms = args.deemphasis_us
    config.demodulation.mode = args.demod_mode
    config.demodulation.enabled = True
    config.tuning.agc_enabled = args.agc
    if args.if_gain_db is not None:
        config.tuning.if_gain_db = args.if_gain_db
    config.webrtc.target_sample_rate_hz = args.sample_rate

    playback_buffer = PcmPlaybackBuffer(max_buffered_samples=args.sample_rate * 2)
    stop_event = asyncio.Event()
    total_samples = 0
    target_samples = args.seconds * args.sample_rate if args.seconds > 0 else 0

    wav_path = _build_output_path() if args.record_wav else None
    wav_writer = None
    if wav_path is not None:
        import wave

        wav_writer = wave.open(str(wav_path), "wb")
        wav_writer.setnchannels(args.channels)
        wav_writer.setsampwidth(2)
        wav_writer.setframerate(args.sample_rate)

    def callback(outdata, frames, time_info, status):
        del time_info
        if status:
            print(f"[audio] {status}")
        data = playback_buffer.pop(frames)
        out = np.zeros((frames, args.channels), dtype=np.int16)
        out[:, 0] = data
        outdata[:] = out

    async def producer() -> None:
        nonlocal total_samples
        try:
            await backend.configure(config)
            await backend.start()
            while not stop_event.is_set():
                chunk = await backend.read_audio_chunk()
                samples = _to_mono_int16(chunk, args.sample_rate)
                playback_buffer.push(samples)
                total_samples += len(samples)
                if wav_writer is not None and samples.size:
                    wav_writer.writeframes(samples.tobytes())
                if target_samples > 0 and total_samples >= target_samples:
                    stop_event.set()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            print(f"[backend] {exc}")
            stop_event.set()

    prod_task = asyncio.create_task(producer())

    try:
        with sd.OutputStream(
            samplerate=args.sample_rate,
            channels=args.channels,
            dtype="int16",
            callback=callback,
            blocksize=0,
        ) as stream:
            stream.start()
            if target_samples > 0:
                await stop_event.wait()
            else:
                await asyncio.Future()
    except KeyboardInterrupt:
        print("stopped")
    except SdrHardwareError as exc:
        print(f"backend error: {exc}")
        return 1
    finally:
        stop_event.set()
        prod_task.cancel()
        await asyncio.gather(prod_task, return_exceptions=True)
        await backend.stop()
        if wav_writer is not None:
            wav_writer.close()

    if wav_path is not None:
        print(f"wav saved: {wav_path}")
    stats = playback_buffer.stats()
    print(
        "buffer stats:"
        f" buffered={stats.buffered_samples}"
        f" underruns={stats.underruns}"
        f" overflows={stats.overflows}"
        f" dropped_samples={stats.dropped_samples}"
    )
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
