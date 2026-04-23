"""WebRTC SDR recorder that saves incoming audio stream into timestamped WAV chunks."""

from __future__ import annotations

from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import asyncio
import signal
from time import monotonic

import numpy as np
import httpx
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
import typer
import wave
from tqdm import tqdm


app = typer.Typer()


def _validate_options(
    preset: str | None,
    demod_mode: str,
    segment_duration: float,
    sample_rate: int,
) -> None:
    if preset is not None and preset not in ("atis", "tower", "ground", "app1", "app2", "app3"):
        raise typer.BadParameter("--preset must be one of: atis, tower, ground, app1, app2, app3")
    if demod_mode not in ["fm", "am", "usb", "lsb", "raw_passthrough"]:
        raise typer.BadParameter("--demod-mode must be one of fm/am/usb/lsb/raw_passthrough")
    if segment_duration <= 0:
        raise typer.BadParameter("--segment-duration must be > 0")
    if sample_rate <= 0:
        raise typer.BadParameter("--sample-rate must be > 0")


def _preset_frequency(name: str) -> tuple[int, str]:
    presets = {
        "atis": (127_600_000, "Huanghua ATIS"),
        "tower": (118_550_000, "Huanghua Tower"),
        "ground": (121_750_000, "Huanghua Ground"),
        "app1": (119_650_000, "Huanghua Approach AP01"),
        "app2": (125_650_000, "Huanghua Approach AP02"),
        "app3": (124_600_000, "Huanghua Approach AP03"),
    }
    return presets[name]


def _build_config(args: SimpleNamespace) -> dict:
    config: dict = {
        "tuning": {
            "center_frequency_hz": args.center_frequency,
            "sample_rate_hz": args.rf_sample_rate,
            "rf_bandwidth_hz": args.rf_bandwidth,
            "ppm": args.ppm,
            "if_gain_db": args.if_gain_db,
            "agc_enabled": args.agc,
        },
        "demodulation": {
            "enabled": True,
            "mode": args.demod_mode,
            "audio_gain": args.audio_gain,
            "deemphasis_ms": args.deemphasis_us,
        },
        "webrtc": {
            "target_sample_rate_hz": args.sample_rate,
            "opus_bitrate_bps": args.opus_bitrate,
            "target_channels": 1,
        },
        "hardware": {},
    }
    return config


def _beijing_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=8)))


def _format_beijing_time(value: datetime) -> str:
    return value.strftime("%Y-%m-%d_%H-%M-%S")


def _to_mono_int16(samples: np.ndarray) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.int16)
    if arr.ndim == 1:
        return arr.reshape(-1)
    if arr.ndim != 2:
        return arr.astype(np.int16, copy=False).reshape(-1)

    if arr.shape[0] == 1:
        return arr[0].astype(np.int16, copy=False)
    if arr.shape[1] == 1:
        return arr[:, 0].astype(np.int16, copy=False)
    return arr.mean(axis=0).astype(np.int16, copy=False)


def _frame_samples_to_mono_int16(frame) -> np.ndarray:
    raw = np.asarray(frame.to_ndarray(), dtype=np.int16)
    channel_layout = getattr(frame, "layout", None)
    channels = len(getattr(channel_layout, "channels", ()) or ()) or 1
    samples_per_channel = int(getattr(frame, "samples", 0) or 0)

    if channels > 1 and samples_per_channel > 0:
        flat = raw.reshape(-1)
        expected = samples_per_channel * channels
        if flat.size == expected:
            return flat.reshape((samples_per_channel, channels))[:, 0].astype(np.int16, copy=False)

    return _to_mono_int16(raw)


def _frame_to_mono_int16(frame, target_rate: int) -> np.ndarray:
    mono = _frame_samples_to_mono_int16(frame)
    source_rate = getattr(frame, "sample_rate", target_rate) or target_rate
    if source_rate == target_rate or not mono.size:
        return mono

    target_len = max(1, int(len(mono) * (float(target_rate) / float(source_rate))))
    x = np.arange(len(mono), dtype=np.float32)
    xi = np.linspace(0.0, len(mono) - 1, target_len, dtype=np.float32)
    resampled = np.interp(xi, x, mono.astype(np.float32))
    return np.clip(resampled, -32768, 32767).astype(np.int16)


def _make_output_dir(root_dir: Path) -> Path:
    start_time = _beijing_now()
    out_dir = root_dir / _format_beijing_time(start_time)
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def _open_wav(path: Path, sample_rate: int) -> wave.Wave_write:
    writer = wave.open(str(path), "wb")
    writer.setnchannels(1)
    writer.setsampwidth(2)
    writer.setframerate(sample_rate)
    return writer


def _suffix_path(path: Path) -> Path:
    if not path.exists():
        return path
    i = 1
    while True:
        candidate = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not candidate.exists():
            return candidate
        i += 1


async def _post_json(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    payload: dict | None = None,
) -> httpx.Response:
    response = await client.request(method, path, json=payload)
    response.raise_for_status()
    return response


async def _wait_for_server(client: httpx.AsyncClient, timeout_seconds: float) -> None:
    deadline = datetime.now().timestamp() + max(0.0, timeout_seconds)
    paths = ("/health", "/api/health")
    last_error: httpx.HTTPError | None = None

    while datetime.now().timestamp() < deadline:
        for path in paths:
            try:
                resp = await client.get(path, timeout=2.0)
                if resp.status_code == 200:
                    return
                print(f"[server] health check {path} -> HTTP {resp.status_code}")
            except httpx.HTTPError as exc:  # pragma: no cover - network behavior varies
                last_error = exc
        await asyncio.sleep(0.8)

    if last_error is not None:
        raise last_error
    raise RuntimeError("server health check failed")


async def _ensure_stream_started(client: httpx.AsyncClient, args: SimpleNamespace) -> None:
    config = _build_config(args)
    try:
        await _post_json(client, "POST", "/api/stream/start", {"config": config})
        return
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 409 or not args.restart:
            raise

        detail = ""
        try:
            detail = exc.response.json().get("detail", "")
        except ValueError:
            detail = getattr(exc.response, "text", "")
        if "Stream already running" not in detail:
            raise exc
        if detail:
            print(f"stream already running, try restart: {detail}")

    await _post_json(client, "POST", "/api/stream/stop", None)
    for _ in range(15):
        response = await client.get("/api/stream/status")
        status = response.json()
        if status.get("running", False) is False:
            break
        await asyncio.sleep(0.2)

    await _post_json(client, "POST", "/api/stream/start", {"config": _build_config(args)})


async def _best_effort_stop_stream(client: httpx.AsyncClient) -> None:
    with suppress(httpx.HTTPError):
        await _post_json(client, "POST", "/api/stream/stop", None)


async def _stream_stall_reason(client: httpx.AsyncClient) -> str | None:
    try:
        response = await client.get("/api/stream/status", timeout=3.0)
        response.raise_for_status()
    except httpx.HTTPError:
        return None

    try:
        status = response.json()
    except ValueError:
        return None

    if not isinstance(status, dict):
        return None

    state = str(status.get("state", "") or "").strip().lower()
    last_error = str(status.get("last_error", "") or "").strip()
    connected_clients = int(status.get("connected_clients", 1) or 0)

    if state == "error":
        return last_error or "server stream entered error state"
    if status.get("running", True) is False:
        return last_error or f"server stream stopped (state={state or 'unknown'})"
    if connected_clients <= 0:
        return "server closed the WebRTC client connection"
    return None


async def _run(args: SimpleNamespace) -> int:
    if args.preset:
        freq, label = _preset_frequency(args.preset)
        args.center_frequency = freq
        print(f"preset: {label} {freq} Hz")

    base_url = args.server.rstrip("/")
    shutdown_event = asyncio.Event()
    sample_rate = args.sample_rate
    segment_sample_limit = max(1, int(round(args.segment_duration * sample_rate)))
    total_samples = 0
    pbar: tqdm | None = None
    progress_samples = 0
    last_report_monotonic = 0.0
    report_interval = 0.5
    report_min_samples = max(1, int(sample_rate * report_interval))
    reconnect_delay_seconds = 2.0
    deadline = monotonic() + args.duration if args.duration > 0 else None
    reconnect_attempt = 0

    def _refresh_progress() -> None:
        nonlocal last_report_monotonic
        if pbar is None:
            return
        seconds = total_samples / float(sample_rate)
        pbar.set_description(f"累计音频时长: {seconds:.1f}秒")
        pbar.refresh()
        last_report_monotonic = monotonic()

    def _log_status(message: str) -> None:
        if pbar is not None:
            pbar.write(message)
        else:
            print(message)

    def _request_stop(*_: object) -> None:
        shutdown_event.set()

    def _remaining_seconds() -> float | None:
        if deadline is None:
            return None
        return max(0.0, deadline - monotonic())

    loop = asyncio.get_running_loop()
    for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
        if sig is not None:
            loop.add_signal_handler(sig, _request_stop)

    async def _run_session(client: httpx.AsyncClient) -> str | None:
        nonlocal total_samples, progress_samples

        session_stop_event = asyncio.Event()
        recording_dir: Path | None = None
        segment_index = 0
        segment_writer: wave.Wave_write | None = None
        segment_temp_path: Path | None = None
        segment_start: datetime | None = None
        recording_started_at: datetime | None = None
        segment_samples = 0
        reconnect_reason: str | None = None
        closing_session = False
        pc: RTCPeerConnection | None = None
        stream_started = False

        def _resolve_segment_path(start_at: datetime, end_at: datetime) -> Path:
            assert recording_dir is not None
            final_name = f"{_format_beijing_time(start_at)}_{_format_beijing_time(end_at)}.wav"
            return _suffix_path(recording_dir / final_name)

        def _start_segment() -> None:
            nonlocal segment_writer, segment_temp_path, segment_start, segment_samples
            assert recording_dir is not None
            assert recording_started_at is not None
            segment_start = recording_started_at + timedelta(seconds=segment_index * args.segment_duration)
            segment_samples = 0
            segment_temp_path = recording_dir / f".segment_{segment_index:06d}.wav.tmp"
            segment_writer = _open_wav(segment_temp_path, sample_rate)

        def _finalize_segment(full: bool) -> None:
            nonlocal segment_writer, segment_temp_path, segment_samples, segment_start
            if segment_writer is None or segment_temp_path is None:
                return
            if segment_samples <= 0:
                segment_writer.close()
                with suppress(FileNotFoundError):
                    segment_temp_path.unlink()
                segment_writer = None
                segment_temp_path = None
                segment_start = None
                return

            segment_writer.close()
            segment_writer = None

            assert segment_start is not None
            if full:
                end_at = segment_start + timedelta(seconds=args.segment_duration)
            else:
                end_at = segment_start + timedelta(seconds=segment_samples / float(sample_rate))

            final_path = _resolve_segment_path(segment_start, end_at)
            segment_temp_path.replace(final_path)

            segment_temp_path = None
            segment_start = None
            segment_samples = 0

        async def _consume_track(track) -> None:
            nonlocal total_samples, segment_index, segment_writer, segment_samples
            nonlocal segment_temp_path, segment_start, recording_dir, recording_started_at
            nonlocal progress_samples, reconnect_reason

            if track.kind != "audio":
                return

            consecutive_timeouts = 0
            try:
                while not shutdown_event.is_set() and not session_stop_event.is_set():
                    try:
                        frame = await asyncio.wait_for(track.recv(), timeout=1.0)
                    except asyncio.TimeoutError:
                        consecutive_timeouts += 1
                        if consecutive_timeouts >= 3:
                            reason = await _stream_stall_reason(client)
                            if reason:
                                raise RuntimeError(f"audio stream stalled: {reason}")
                        continue

                    consecutive_timeouts = 0
                    mono = _frame_to_mono_int16(frame, sample_rate)
                    if mono.size == 0:
                        continue

                    if recording_dir is None:
                        recording_started_at = _beijing_now()
                        recording_dir = _make_output_dir(Path(args.output_dir))
                        _log_status(f"recording dir: {recording_dir}")

                    view = mono
                    while len(view) > 0 and not shutdown_event.is_set() and not session_stop_event.is_set():
                        if segment_writer is None:
                            _start_segment()

                        remaining = max(0, segment_sample_limit - segment_samples)
                        if remaining == 0:
                            _finalize_segment(full=True)
                            segment_index += 1
                            _start_segment()
                            remaining = segment_sample_limit - segment_samples

                        write_count = min(len(view), remaining)
                        frame_chunk = view[:write_count]
                        segment_writer.writeframes(frame_chunk.tobytes())
                        segment_samples += write_count
                        total_samples += write_count
                        view = view[write_count:]

                        if pbar is not None and total_samples - progress_samples >= report_min_samples:
                            now = monotonic()
                            if now - last_report_monotonic >= report_interval:
                                progress_samples = total_samples
                                _refresh_progress()

                        if segment_samples >= segment_sample_limit:
                            _finalize_segment(full=True)
                            segment_index += 1
                            _start_segment()
            except MediaStreamError:
                if reconnect_reason is None and not shutdown_event.is_set():
                    reconnect_reason = "media stream ended"
                session_stop_event.set()
            except Exception as exc:
                reconnect_reason = str(exc)
                session_stop_event.set()
            finally:
                if pbar is not None and total_samples > progress_samples:
                    progress_samples = total_samples
                    _refresh_progress()
                _finalize_segment(full=False)

        try:
            await _wait_for_server(client, timeout_seconds=args.wait_server)
            await _ensure_stream_started(client, args)
            stream_started = True
            pc = RTCPeerConnection()

            @pc.on("connectionstatechange")
            async def _on_connection_change() -> None:
                nonlocal reconnect_reason
                state = pc.connectionState
                _log_status(f"rtc state: {state}")
                if state in {"failed", "closed", "disconnected"} and not closing_session:
                    if reconnect_reason is None and not shutdown_event.is_set():
                        reconnect_reason = f"rtc state changed to {state}"
                    session_stop_event.set()

            @pc.on("track")
            async def _on_track(track) -> None:
                await _consume_track(track)

            pc.addTransceiver("audio", direction="recvonly")
            offer = await pc.createOffer()
            await pc.setLocalDescription(offer)

            answer_resp = await _post_json(
                client,
                "POST",
                "/api/webrtc/offer",
                {
                    "sdp": offer.sdp,
                    "type": offer.type,
                    "session_id": None,
                },
            )
            answer = answer_resp.json()
            if not isinstance(answer, dict):
                raise RuntimeError(f"unexpected answer payload: {type(answer).__name__}")
            if not answer.get("sdp"):
                raise RuntimeError("answer payload missing 'sdp'")
            if not answer.get("type"):
                raise RuntimeError("answer payload missing 'type'")

            await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))

            _log_status(f"connected to {base_url}, frequency={args.center_frequency} Hz")
            _log_status("press Ctrl+C to stop")

            remaining_seconds = _remaining_seconds()
            if remaining_seconds is not None:
                await asyncio.wait_for(session_stop_event.wait(), timeout=remaining_seconds)
            else:
                await session_stop_event.wait()
        except asyncio.TimeoutError:
            shutdown_event.set()
        except KeyboardInterrupt:
            shutdown_event.set()
        except Exception as exc:
            reconnect_reason = str(exc)
        finally:
            session_stop_event.set()
            if stream_started:
                await _best_effort_stop_stream(client)
            if pc is not None:
                closing_session = True
                await pc.close()

        return reconnect_reason

    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        with tqdm(
            total=None,
            unit="秒",
            desc="累计音频时长: 0.0秒",
            dynamic_ncols=True,
            mininterval=0.5,
            miniters=1,
            bar_format="{desc}",
        ) as current_bar:
            pbar = current_bar
            while not shutdown_event.is_set():
                remaining_seconds = _remaining_seconds()
                if remaining_seconds is not None and remaining_seconds <= 0:
                    break

                reconnect_attempt += 1
                if reconnect_attempt > 1:
                    _log_status(f"reconnect attempt #{reconnect_attempt}")

                reconnect_reason = await _run_session(client)
                if shutdown_event.is_set():
                    break
                if reconnect_reason is None:
                    break

                _log_status(f"stream interrupted, reconnecting in {reconnect_delay_seconds:.1f}s: {reconnect_reason}")
                await asyncio.sleep(reconnect_delay_seconds)
            pbar = None

    return 0


def main(
    server: str = "http://127.0.0.1:28901",
    preset: str | None = None,
    center_frequency: int = 90_500_000,
    rf_sample_rate: int = 1_000_000,
    rf_bandwidth: int = 200_000,
    ppm: float = 0.0,
    audio_gain: float = 2.0,
    deemphasis_us: float = 50.0,
    demod_mode: str = "fm",
    if_gain_db: float | None = None,
    agc: bool = True,
    sample_rate: int = 48_000,
    opus_bitrate: int = 64_000,
    segment_duration: float = 30.0,
    output_dir: str = "data-bin/record-webrtc",
    restart: bool = True,
    duration: float = 0.0,
    wait_server: float = 12.0,
) -> None:
    _validate_options(
        preset=preset,
        demod_mode=demod_mode,
        segment_duration=segment_duration,
        sample_rate=sample_rate,
    )
    args = SimpleNamespace(
        server=server,
        preset=preset,
        center_frequency=center_frequency,
        rf_sample_rate=rf_sample_rate,
        rf_bandwidth=rf_bandwidth,
        ppm=ppm,
        audio_gain=audio_gain,
        deemphasis_us=deemphasis_us,
        demod_mode=demod_mode,
        if_gain_db=if_gain_db,
        agc=agc,
        sample_rate=sample_rate,
        opus_bitrate=opus_bitrate,
        segment_duration=segment_duration,
        output_dir=output_dir,
        restart=restart,
        duration=duration,
        wait_server=wait_server,
    )
    raise SystemExit(asyncio.run(_run(args)))


@app.command()
def cli(
    server: str = "http://127.0.0.1:28901",
    preset: str | None = None,
    center_frequency: int = 90_500_000,
    rf_sample_rate: int = 1_000_000,
    rf_bandwidth: int = 200_000,
    ppm: float = 0.0,
    audio_gain: float = 2.0,
    deemphasis_us: float = 50.0,
    demod_mode: str = "fm",
    if_gain_db: float | None = None,
    agc: bool = True,
    sample_rate: int = 48_000,
    opus_bitrate: int = 64_000,
    segment_duration: float = 300.0,
    output_dir: str = "data-bin/record-webrtc",
    restart: bool = True,
    duration: float = 0.0,
    wait_server: float = 12.0,
) -> None:
    main(
        server=server,
        preset=preset,
        center_frequency=center_frequency,
        rf_sample_rate=rf_sample_rate,
        rf_bandwidth=rf_bandwidth,
        ppm=ppm,
        audio_gain=audio_gain,
        deemphasis_us=deemphasis_us,
        demod_mode=demod_mode,
        if_gain_db=if_gain_db,
        agc=agc,
        sample_rate=sample_rate,
        opus_bitrate=opus_bitrate,
        segment_duration=segment_duration,
        output_dir=output_dir,
        restart=restart,
        duration=duration,
        wait_server=wait_server,
    )


if __name__ == "__main__":
    app()
