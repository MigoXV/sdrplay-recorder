"""WebRTC SDR client that receives streamed audio and plays it in real time."""

from __future__ import annotations

import argparse
import asyncio
import signal
from pathlib import Path
import sys
import time

import numpy as np
import httpx
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError


ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
if SRC_DIR.exists() and str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from sdrplay_recorder.streaming.audio_buffer import PcmPlaybackBuffer


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Realtime WebRTC SDR playback client")
    parser.add_argument(
        "--server",
        default="http://127.0.0.1:8081",
        help="SDR recorder base URL",
    )
    parser.add_argument(
        "--preset",
        choices=("atis", "tower", "ground", "app1", "app2", "app3"),
        help="Optional preset frequency for Huanghua airport",
    )
    parser.add_argument("--center-frequency", type=int, default=90_500_000)
    parser.add_argument("--rf-sample-rate", type=int, default=1_000_000)
    parser.add_argument("--rf-bandwidth", type=int, default=200_000)
    parser.add_argument("--ppm", type=float, default=0.0)
    parser.add_argument("--audio-gain", type=float, default=2.0)
    parser.add_argument("--deemphasis-us", type=float, default=50.0)
    parser.add_argument(
        "--demod-mode",
        choices=["fm", "am", "usb", "lsb", "raw_passthrough"],
        default="fm",
    )
    parser.add_argument("--if-gain-db", type=float, default=None)
    parser.add_argument("--agc", action="store_true", default=True)
    parser.add_argument("--sample-rate", type=int, default=48_000)
    parser.add_argument("--opus-bitrate", type=int, default=64_000)
    parser.add_argument("--restart", action="store_true", default=True, help="Restart service stream if already running")
    parser.add_argument("--no-restart", dest="restart", action="store_false")
    parser.add_argument("--duration", type=float, default=0.0, help="Auto stop after N seconds (0 means continuous)")
    parser.add_argument(
        "--wait-server",
        type=float,
        default=12.0,
        help="Seconds to wait for server before giving up",
    )
    parser.add_argument("--show-stats", action="store_true", default=False)
    return parser.parse_args()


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


def _build_config(args: argparse.Namespace) -> dict:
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


async def _post_json(client: httpx.AsyncClient, method: str, path: str, payload: dict | None = None) -> httpx.Response:
    response = await client.request(method, path, json=payload)
    response.raise_for_status()
    return response


def _format_exc(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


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


async def _ensure_stream_started(client: httpx.AsyncClient, args: argparse.Namespace) -> None:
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


async def main() -> int:
    args = parse_args()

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

    def callback(outdata, frames, time_info, status):
        del time_info
        if status:
            print(f"[audio] {status}")
        data = playback_buffer.pop(frames)
        out = np.zeros((frames, 1), dtype=np.int16)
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
            print("- run: curl http://127.0.0.1:8080/health")
            return 2

        try:
            await _ensure_stream_started(client, args)
        except Exception as exc:
            print(f"stream start failed: {exc}")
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
                    raw = frame.to_ndarray(format="s16")
                    mono = _to_mono_int16(raw)
                    source_rate = getattr(frame, "sample_rate", args.sample_rate) or args.sample_rate
                    mono = _resample_int16(mono, int(source_rate), args.sample_rate)
                    playback_buffer.push(mono)
            except MediaStreamError:
                stop_event.set()

        pc.addTransceiver("audio", direction="recvonly")
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)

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
            answer = answer_resp.json()
            await pc.setRemoteDescription(
                RTCSessionDescription(sdp=answer["sdp"], type=answer["type"])
            )
        except Exception as exc:
            stop_event.set()
            print(f"webrtc setup failed: {exc}")
            await _stop_stream(client)
            return 4

        print(f"connected to {base_url}, frequency={args.center_frequency} Hz")
        print("press Ctrl+C to stop")

        with sd.OutputStream(
            samplerate=args.sample_rate,
            channels=1,
            dtype="int16",
            callback=callback,
            blocksize=0,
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


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
