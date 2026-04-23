"""Realtime playback demo with sounddevice.

This example calls the low-level backend APIs directly:
configure -> start -> read_audio_chunk -> playback.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import asyncio
from contextlib import suppress

import numpy as np
import typer

from sdrplay_recorder.hardware import AudioChunk, SoapySdrPlayBackend
from sdrplay_recorder.models import DemodMode, StreamConfig
from sdrplay_recorder.streaming.audio_buffer import PcmPlaybackBuffer


def _validate_options(
    seconds: int,
    channels: int,
    demod_mode: str,
) -> None:
    if seconds < 0:
        raise typer.BadParameter("--seconds must be >= 0")
    if channels != 1:
        raise typer.BadParameter("--channels currently only supports 1")
    if demod_mode not in [mode.value for mode in DemodMode]:
        raise typer.BadParameter("--demod-mode must be one of FM/AM/USB/LSB/RAW_PASSTHROUGH")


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


async def _wait_for_playback_buffer(
    playback_buffer: PcmPlaybackBuffer,
    stop_event: asyncio.Event,
    prebuffer_samples: int,
    timeout_seconds: float = 3.0,
) -> None:
    if prebuffer_samples <= 0:
        return

    deadline = asyncio.get_running_loop().time() + max(0.0, timeout_seconds)
    while not stop_event.is_set():
        if playback_buffer.buffered_samples() >= prebuffer_samples:
            return
        if asyncio.get_running_loop().time() >= deadline:
            return
        await asyncio.sleep(0.01)


async def _wait_for_stop_or_failure(
    stop_event: asyncio.Event,
    producer_task: asyncio.Task[None],
) -> None:
    stop_waiter = asyncio.create_task(stop_event.wait())
    try:
        done, _ = await asyncio.wait(
            {stop_waiter, producer_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if producer_task in done:
            await producer_task
    finally:
        stop_waiter.cancel()
        with suppress(asyncio.CancelledError):
            await stop_waiter


def _parse_args_and_run(
    seconds: int,
    sample_rate: int,
    channels: int,
    center_frequency: int,
    rf_sample_rate: int,
    rf_bandwidth: int,
    ppm: float,
    audio_gain: float,
    deemphasis_us: float,
    demod_mode: str,
    if_gain_db: float | None,
    agc: bool,
    record_wav: bool,
) -> int:
    _validate_options(
        seconds=seconds,
        channels=channels,
        demod_mode=demod_mode,
    )
    args = SimpleNamespace(
        seconds=seconds,
        sample_rate=sample_rate,
        channels=channels,
        center_frequency=center_frequency,
        rf_sample_rate=rf_sample_rate,
        rf_bandwidth=rf_bandwidth,
        ppm=ppm,
        audio_gain=audio_gain,
        deemphasis_us=deemphasis_us,
        demod_mode=demod_mode,
        if_gain_db=if_gain_db,
        agc=agc,
        record_wav=record_wav,
    )
    return asyncio.run(_run(args))


def main(
    seconds: int = 0,
    sample_rate: int = 48_000,
    channels: int = 1,
    center_frequency: int = 90_500_000,
    rf_sample_rate: int = 1_000_000,
    rf_bandwidth: int = 200_000,
    ppm: float = 0.0,
    audio_gain: float = 1.0,
    deemphasis_us: float = 50.0,
    demod_mode: str = DemodMode.FM.value,
    if_gain_db: float | None = None,
    agc: bool = True,
    record_wav: bool = False,
) -> None:
    raise SystemExit(
        _parse_args_and_run(
            seconds=seconds,
            sample_rate=sample_rate,
            channels=channels,
            center_frequency=center_frequency,
            rf_sample_rate=rf_sample_rate,
            rf_bandwidth=rf_bandwidth,
            ppm=ppm,
            audio_gain=audio_gain,
            deemphasis_us=deemphasis_us,
            demod_mode=demod_mode,
            if_gain_db=if_gain_db,
            agc=agc,
            record_wav=record_wav,
        )
    )


async def _run(args: SimpleNamespace) -> int:
    import sounddevice as sd  # type: ignore

    if SoapySdrPlayBackend is None:
        raise RuntimeError("Soapy backend not available; install SoapySDR")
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
    prebuffer_samples = min(
        args.sample_rate,
        target_samples if target_samples > 0 else max(2048, args.sample_rate // 5),
    )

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

    prod_task = asyncio.create_task(producer())
    producer_failure: BaseException | None = None

    try:
        await _wait_for_playback_buffer(playback_buffer, stop_event, prebuffer_samples)
        with sd.OutputStream(
            samplerate=args.sample_rate,
            channels=args.channels,
            dtype="int16",
            callback=callback,
            blocksize=0,
            latency="high",
        ) as stream:
            stream.start()
            await _wait_for_stop_or_failure(stop_event, prod_task)
    except KeyboardInterrupt:
        print("stopped")
    finally:
        stop_event.set()
        prod_task.cancel()
        [producer_result] = await asyncio.gather(prod_task, return_exceptions=True)
        if (
            producer_failure is None
            and isinstance(producer_result, BaseException)
            and not isinstance(producer_result, asyncio.CancelledError)
        ):
            producer_failure = producer_result
        await backend.stop()
        if wav_writer is not None:
            wav_writer.close()

    if producer_failure is not None:
        raise producer_failure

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
    typer.run(main)
