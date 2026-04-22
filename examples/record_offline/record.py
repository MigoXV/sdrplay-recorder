"""离线录音 Demo：直接调用底层硬件 API，按 PCM chunk 落盘。"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from pathlib import Path
import wave
import numpy as np

from sdrplay_recorder.hardware import AudioChunk, SdrHardwareError, MockSdrBackend, SoapySdrPlayBackend
from sdrplay_recorder.models import StreamConfig


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Offline SDR audio recorder demo")
    parser.add_argument(
        "--backend",
        choices=("soapy", "mock"),
        default="soapy",
        help="Backend: soapy or mock",
    )
    parser.add_argument(
        "--seconds",
        type=int,
        default=10,
        help="Recording duration (seconds)",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        default=48_000,
        help="Output sample rate",
    )
    return parser.parse_args()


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


async def main() -> int:
    args = parse_args()
    if args.seconds <= 0:
        print("--seconds must be > 0")
        return 2

    if args.backend == "mock":
        backend = MockSdrBackend()
    else:
        if SoapySdrPlayBackend is None:
            print("Soapy backend not available; pass --backend mock or install SoapySDR")
            return 3
        backend = SoapySdrPlayBackend()

    config = StreamConfig()
    config.webrtc.target_sample_rate_hz = args.sample_rate

    out_dir = _make_output_dir()
    out_path = out_dir / "audio.wav"

    total_samples = 0

    target_frames = max(1, args.seconds * args.sample_rate)
    wf = wave.open(str(out_path), "wb")
    wf.setnchannels(1)
    wf.setsampwidth(2)
    wf.setframerate(args.sample_rate)

    try:
        await backend.configure(config)
        await backend.start()

        while total_samples < target_frames:
            chunk = await backend.read_audio_chunk()
            chunk = _resample_chunk(chunk, args.sample_rate)
            wf.writeframes(chunk.data)
            total_samples += len(np.frombuffer(chunk.data, dtype=np.int16))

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
    raise SystemExit(asyncio.run(main()))
