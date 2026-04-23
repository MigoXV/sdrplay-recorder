from __future__ import annotations

import asyncio
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import av
import httpx
import numpy as np


def _load_client_module():
    module_path = Path(__file__).resolve().parents[2] / "examples" / "webrtc" / "client.py"
    spec = importlib.util.spec_from_file_location("record_webrtc_client", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_args() -> SimpleNamespace:
    return SimpleNamespace(
        server="http://127.0.0.1:28901",
        preset=None,
        center_frequency=90_500_000,
        rf_sample_rate=1_000_000,
        rf_bandwidth=200_000,
        ppm=0.0,
        audio_gain=2.0,
        deemphasis_us=50.0,
        demod_mode="fm",
        if_gain_db=None,
        agc=True,
        sample_rate=48_000,
        opus_bitrate=64_000,
        restart=True,
        duration=0.01,
        wait_server=0.01,
        show_stats=False,
    )


class _FakeOutputStream:
    def __init__(self, *args, **kwargs) -> None:
        del args, kwargs

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb

    def start(self) -> None:
        return None


class _FakeSoundDevice:
    OutputStream = _FakeOutputStream


class _FakeAsyncClient:
    def __init__(self, *args, **kwargs) -> None:
        del args, kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb


class _FakePeerConnection:
    def __init__(self) -> None:
        self.connectionState = "new"
        self.localDescription = None

    def on(self, event_name: str):
        del event_name

        def decorator(func):
            return func

        return decorator

    def addTransceiver(self, *args, **kwargs) -> None:
        del args, kwargs

    async def createOffer(self):
        return SimpleNamespace(sdp="v=0\no=- 0 0 IN IP4 127.0.0.1\n", type="offer")

    async def setLocalDescription(self, offer) -> None:
        self.localDescription = offer

    async def setRemoteDescription(self, description) -> None:
        self.remote_description = description

    async def close(self) -> None:
        return None


class _StatusResponse:
    def __init__(self, payload: object) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> object:
        return self._payload


class _StatusClient:
    def __init__(self, payload: object) -> None:
        self._payload = payload

    async def get(self, path: str, timeout: float | None = None) -> _StatusResponse:
        del path, timeout
        return _StatusResponse(self._payload)


class TestRecordWebRtcClient(unittest.TestCase):
    def test_frame_to_mono_int16_supports_current_pyav_signature(self) -> None:
        client = _load_client_module()
        frame = av.AudioFrame.from_ndarray(
            np.arange(960, dtype=np.int16).reshape((1, 960)),
            format="s16",
            layout="mono",
        )
        frame.sample_rate = 48_000

        samples = client._frame_to_mono_int16(frame, 48_000)

        self.assertEqual(samples.dtype, np.int16)
        self.assertEqual(samples.shape, (960,))
        self.assertEqual(samples[0], 0)
        self.assertEqual(samples[-1], 959)

    def test_frame_to_mono_int16_handles_packed_stereo_without_doubling_samples(self) -> None:
        client = _load_client_module()
        interleaved = np.arange(1920, dtype=np.int16).reshape((1, 1920))
        frame = av.AudioFrame.from_ndarray(
            interleaved,
            format="s16",
            layout="stereo",
        )
        frame.sample_rate = 48_000

        samples = client._frame_to_mono_int16(frame, 48_000)

        self.assertEqual(samples.dtype, np.int16)
        self.assertEqual(samples.shape, (960,))
        self.assertEqual(samples[0], 0)
        self.assertEqual(samples[1], 2)
        self.assertEqual(samples[-1], 1918)

    def test_run_propagates_server_wait_failures(self) -> None:
        client = _load_client_module()

        async def run() -> None:
            with patch.dict(sys.modules, {"sounddevice": _FakeSoundDevice()}):
                with patch.object(client.httpx, "AsyncClient", _FakeAsyncClient):
                    with patch.object(
                        client,
                        "_wait_for_server",
                        AsyncMock(side_effect=httpx.ConnectError("server down")),
                    ):
                        with self.assertRaises(httpx.ConnectError):
                            await client._run(_build_args())

        asyncio.run(run())

    def test_run_propagates_stream_start_failures(self) -> None:
        client = _load_client_module()

        async def run() -> None:
            with patch.dict(sys.modules, {"sounddevice": _FakeSoundDevice()}):
                with patch.object(client.httpx, "AsyncClient", _FakeAsyncClient):
                    with patch.object(client, "_wait_for_server", AsyncMock(return_value=None)):
                        with patch.object(
                            client,
                            "_ensure_stream_started",
                            AsyncMock(side_effect=RuntimeError("stream start failed")),
                        ):
                            with self.assertRaisesRegex(RuntimeError, "stream start failed"):
                                await client._run(_build_args())

        asyncio.run(run())

    def test_run_propagates_webrtc_offer_failures(self) -> None:
        client = _load_client_module()
        request = httpx.Request("POST", "http://127.0.0.1:28901/api/webrtc/offer")
        response = httpx.Response(409, request=request)
        offer_error = httpx.HTTPStatusError("offer failed", request=request, response=response)

        async def run() -> None:
            with patch.dict(sys.modules, {"sounddevice": _FakeSoundDevice()}):
                with patch.object(client.httpx, "AsyncClient", _FakeAsyncClient):
                    with patch.object(client, "_wait_for_server", AsyncMock(return_value=None)):
                        with patch.object(client, "_ensure_stream_started", AsyncMock(return_value=None)):
                            with patch.object(client, "RTCPeerConnection", _FakePeerConnection):
                                with patch.object(
                                    client,
                                    "_post_json",
                                    AsyncMock(side_effect=offer_error),
                                ):
                                    with self.assertRaises(httpx.HTTPStatusError):
                                        await client._run(_build_args())

        asyncio.run(run())

    def test_stream_stall_reason_reports_server_error(self) -> None:
        client = _load_client_module()

        async def run() -> None:
            reason = await client._stream_stall_reason(
                _StatusClient(
                    {
                        "state": "error",
                        "running": False,
                        "connected_clients": 0,
                        "last_error": "SdrHardwareError: device stalled",
                    }
                )
            )
            self.assertEqual(reason, "SdrHardwareError: device stalled")

        asyncio.run(run())

    def test_stream_stall_reason_reports_peer_disconnect(self) -> None:
        client = _load_client_module()

        async def run() -> None:
            reason = await client._stream_stall_reason(
                _StatusClient(
                    {
                        "state": "running",
                        "running": True,
                        "connected_clients": 0,
                        "last_error": None,
                    }
                )
            )
            self.assertEqual(reason, "server closed the WebRTC client connection")

        asyncio.run(run())
