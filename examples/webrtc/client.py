"""WebRTC SDR client that receives streamed audio and plays it in real time."""

from __future__ import annotations

import asyncio
import signal
import threading
import time
from types import SimpleNamespace

import numpy as np
import httpx
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
import typer

from sdrplay_recorder.streaming.audio_buffer import PcmPlaybackBuffer


app = typer.Typer()


def _validate_options(
    preset: str | None,
    demod_mode: str,
) -> None:
    if preset is not None and preset not in ("atis", "tower", "ground", "app1", "app2", "app3"):
        raise typer.BadParameter("--preset must be one of: atis, tower, ground, app1, app2, app3")
    if demod_mode not in ["fm", "am", "usb", "lsb", "raw_passthrough"]:
        raise typer.BadParameter("--demod-mode must be one of fm/am/usb/lsb/raw_passthrough")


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


def _resample_int16(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    if not samples.size or source_rate == target_rate or source_rate <= 0 or target_rate <= 0:
        return samples
    target_len = max(1, int(len(samples) * (float(target_rate) / float(source_rate))))
    x = np.arange(len(samples), dtype=np.float32)
    xi = np.linspace(0.0, len(samples) - 1, target_len, dtype=np.float32)
    resampled = np.interp(xi, x, samples.astype(np.float32))
    return np.clip(resampled, -32768, 32767).astype(np.int16)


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
    return _resample_int16(mono, int(source_rate), target_rate)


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


async def _post_json(client: httpx.AsyncClient, method: str, path: str, payload: dict | None = None) -> httpx.Response:
    response = await client.request(method, path, json=payload)
    response.raise_for_status()
    return response


def _format_exc(exc: Exception) -> str:
    detail = str(exc).strip()
    if detail:
        return f"{type(exc).__name__}: {detail}"
    return f"{type(exc).__name__}: {repr(exc)}"


def _response_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except Exception:
        return response.text.strip()

    if isinstance(payload, dict):
        detail = payload.get("detail")
        if detail is not None:
            return str(detail).strip()
    return str(payload).strip()


def _format_http_error(exc: httpx.HTTPStatusError) -> str:
    detail = _response_detail(exc.response)
    suffix = f" detail={detail}" if detail else ""
    return f"{type(exc).__name__}: HTTP {exc.response.status_code}{suffix}"


async def _wait_for_server(client: httpx.AsyncClient, timeout_seconds: float) -> None:
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    paths = ("/health", "/api/health")
    last_error: Exception | None = None

    while time.monotonic() < deadline:
        for path in paths:
            try:
                resp = await client.get(path, timeout=2.0)
                if resp.status_code == 200:
                    return
                print(f"[server] health check {path} -> HTTP {resp.status_code}")
            except Exception as exc:  # pragma: no cover - network behavior varies by environment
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
        except Exception:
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

    await _post_json(client, "POST", "/api/stream/start", {"config": config})


async def _stop_stream(client: httpx.AsyncClient) -> None:
    try:
        await _post_json(client, "POST", "/api/stream/stop", None)
    except Exception:
        pass


async def _run(args: SimpleNamespace) -> int:
    if args.preset:
        freq, label = _preset_frequency(args.preset)
        args.center_frequency = freq
        print(f"preset: {label} {freq} Hz")

    try:
        import sounddevice as sd
    except Exception as exc:
        print(f"sounddevice missing: {exc}")
        print("pip install sounddevice")
        return 1

    base_url = args.server.rstrip("/")
    playback_buffer = PcmPlaybackBuffer(max_buffered_samples=max(1, args.sample_rate * 4))
    stop_event = asyncio.Event()
    callback_frames = max(1, int(args.sample_rate * 0.02))
    prebuffer_samples = max(callback_frames * 12, args.sample_rate // 2)
    rebuffer_event = threading.Event()
    if prebuffer_samples <= 0:
        rebuffer_event.set()

    def callback(outdata, frames, time_info, status):
        del time_info
        if status:
            print(f"[audio] {status}")
        out = np.zeros((frames, 1), dtype=np.int16)
        buffered = playback_buffer.buffered_samples()

        if getattr(status, "output_underflow", False):
            rebuffer_event.clear()

        if rebuffer_event.is_set() and buffered < frames:
            rebuffer_event.clear()

        if not rebuffer_event.is_set():
            if buffered < prebuffer_samples:
                outdata[:] = out
                return
            rebuffer_event.set()

        data = playback_buffer.pop(frames)
        out[:, 0] = data
        outdata[:] = out

    def _request_stop(*_: object) -> None:
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
        if sig is not None:
            loop.add_signal_handler(sig, _request_stop)

    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        try:
            await _wait_for_server(client, timeout_seconds=args.wait_server)
        except Exception as exc:
            print(f"server unavailable: {_format_exc(exc)}")
            print("please confirm:")
            print("- service process is running")
            print("- server URL is reachable")
            print("- run: curl http://127.0.0.1:28901/health")
            return 2

        try:
            await _ensure_stream_started(client, args)
        except Exception as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                print(f"stream start failed: {_format_http_error(exc)}")
            else:
                print(f"stream start failed: {_format_exc(exc)}")
            return 3

        pc = RTCPeerConnection()

        @pc.on("connectionstatechange")
        async def _on_connection_change() -> None:
            state = pc.connectionState
            print(f"rtc state: {state}")
            if state in {"failed", "closed", "disconnected"}:
                stop_event.set()

        @pc.on("track")
        async def _on_track(track) -> None:
            print(f"track: kind={track.kind}")
            if track.kind != "audio":
                return

            try:
                while not stop_event.is_set():
                    frame = await track.recv()
                    mono = _frame_to_mono_int16(frame, args.sample_rate)
                    playback_buffer.push(mono)
            except MediaStreamError:
                stop_event.set()

        pc.addTransceiver("audio", direction="recvonly")
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)

        phase = "POST /api/webrtc/offer"
        try:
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
            phase = "parse /api/webrtc/offer response JSON"
            answer = answer_resp.json()
            if not isinstance(answer, dict):
                raise RuntimeError(f"unexpected answer payload: {type(answer).__name__}")
            if not answer.get("sdp"):
                raise RuntimeError("answer payload missing 'sdp'")
            if not answer.get("type"):
                raise RuntimeError("answer payload missing 'type'")

            phase = "pc.setRemoteDescription(answer)"
            await pc.setRemoteDescription(
                RTCSessionDescription(sdp=answer["sdp"], type=answer["type"])
            )
        except httpx.HTTPStatusError as exc:
            stop_event.set()
            print(f"webrtc setup failed during {phase}: {_format_http_error(exc)}")
            await _stop_stream(client)
            return 4
        except httpx.TimeoutException as exc:
            stop_event.set()
            print(f"webrtc setup failed during {phase}: {_format_exc(exc)}")
            await _stop_stream(client)
            return 4
        except Exception as exc:
            stop_event.set()
            print(f"webrtc setup failed during {phase}: {_format_exc(exc)}")
            await _stop_stream(client)
            return 4

        print(f"connected to {base_url}, frequency={args.center_frequency} Hz")
        print("press Ctrl+C to stop")

        await _wait_for_playback_buffer(playback_buffer, stop_event, prebuffer_samples)
        with sd.OutputStream(
            samplerate=args.sample_rate,
            channels=1,
            dtype="int16",
            callback=callback,
            blocksize=callback_frames,
            latency="high",
        ) as stream:
            stream.start()
            try:
                if args.duration > 0:
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=args.duration)
                    except asyncio.TimeoutError:
                        pass
                else:
                    await stop_event.wait()
            except KeyboardInterrupt:
                pass
            finally:
                await _stop_stream(client)
                stop_event.set()
                await pc.close()

        stats = playback_buffer.stats()
        print(
            f"buffer stats: buffered={stats.buffered_samples} "
            f"underruns={stats.underruns} overflows={stats.overflows} "
            f"dropped_samples={stats.dropped_samples}"
        )

        if args.show_stats:
            status_resp = await client.get("/api/stream/status")
            print(f"server status: {status_resp.text}")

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
    restart: bool = True,
    duration: float = 0.0,
    wait_server: float = 12.0,
    show_stats: bool = False,
) -> None:
    _validate_options(preset, demod_mode)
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
        restart=restart,
        duration=duration,
        wait_server=wait_server,
        show_stats=show_stats,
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
    restart: bool = True,
    duration: float = 0.0,
    wait_server: float = 12.0,
    show_stats: bool = False,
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
        restart=restart,
        duration=duration,
        wait_server=wait_server,
        show_stats=show_stats,
    )


if __name__ == "__main__":
    app()
