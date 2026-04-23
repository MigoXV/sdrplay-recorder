from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from sdrplay_recorder.api.routes import create_app
from sdrplay_recorder.hardware.base import SdrHardwareError
from sdrplay_recorder.models import (
    OfferResponse,
    SessionState,
    StreamConfig,
    StreamConfigPatch,
    SessionStatus,
)


class StubService:
    def __init__(
        self,
        *,
        offer_error: Exception | None = None,
        start_error: Exception | None = None,
    ) -> None:
        self._running = False
        self._config = StreamConfig()
        self._offer_error = offer_error
        self._start_error = start_error
        self._status = SessionStatus(
            state=SessionState.STOPPED,
            session_id=None,
            running=False,
            config=self._config,
        )

    async def start(self, config: StreamConfig | None = None) -> None:
        if self._start_error is not None:
            raise self._start_error
        if config is not None:
            self._config = config
        self._running = True
        self._status = SessionStatus(
            state=SessionState.RUNNING,
            session_id="demo",
            running=True,
            config=self._config,
        )

    async def stop(self) -> None:
        self._running = False
        self._status = SessionStatus(
            state=SessionState.STOPPED,
            session_id=None,
            running=False,
            config=self._config,
        )

    async def status(self) -> SessionStatus:
        return self._status

    @property
    def config(self) -> StreamConfig:
        return self._config

    def replace_config(self, config: StreamConfig) -> None:
        self._config = config

    def apply_patch(self, payload: StreamConfigPatch) -> StreamConfig:
        if payload.tuning is not None:
            self._config.tuning = payload.tuning
        if payload.demodulation is not None:
            self._config.demodulation = payload.demodulation
        if payload.hardware is not None:
            self._config.hardware = payload.hardware
        if payload.webrtc is not None:
            self._config.webrtc = payload.webrtc
        return self._config

    async def create_webrtc_answer(self, *, session_id: str | None, sdp: str, type: str) -> OfferResponse:
        if type != "offer":
            raise ValueError("offer expected")
        if not self._running:
            raise RuntimeError("not running")
        if self._offer_error is not None:
            raise self._offer_error
        return OfferResponse(
            sdp="v=0\no=- 0 0 IN IP4 127.0.0.1\ns=stub\n",
            type="answer",
            session_id=session_id or "demo",
        )


class TestApi(unittest.TestCase):
    def test_config_update_and_status(self) -> None:
        service = StubService()
        app = create_app(service_override=service)
        with TestClient(app) as client:
            r = client.get("/api/config")
            self.assertEqual(r.status_code, 200)

            r = client.post("/api/stream/start", json={})
            self.assertEqual(r.status_code, 200)
            self.assertIn("stream started", r.text)

            r = client.get("/api/stream/status")
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.json()["running"])

            r = client.post("/api/stream/stop")
            self.assertEqual(r.status_code, 200)
            self.assertIn("stream stopped", r.text)

    def test_webrtc_offer_requires_running(self) -> None:
        service = StubService()
        app = create_app(service_override=service)
        with TestClient(app) as client:
            response = client.post(
                "/api/webrtc/offer",
                json={"sdp": "v=0\no=- 0 0 IN IP4 127.0.0.1\n", "type": "offer"},
            )
            self.assertEqual(response.status_code, 409)

            client.post("/api/stream/start", json={})
            response = client.post(
                "/api/webrtc/offer",
                json={"sdp": "v=0\no=- 0 0 IN IP4 127.0.0.1\n", "type": "offer"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["type"], "answer")

    def test_webrtc_offer_surfaces_handshake_phase_detail(self) -> None:
        service = StubService(
            offer_error=RuntimeError(
                "WebRTC local description / ICE gathering failed: TimeoutError: TimeoutError()"
            )
        )
        app = create_app(service_override=service)
        with TestClient(app) as client:
            client.post("/api/stream/start", json={})
            response = client.post(
                "/api/webrtc/offer",
                json={"sdp": "v=0\no=- 0 0 IN IP4 127.0.0.1\n", "type": "offer"},
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("WebRTC local description / ICE gathering failed", response.json()["detail"])

    def test_webrtc_offer_maps_value_errors_to_bad_request(self) -> None:
        service = StubService(offer_error=ValueError("offer payload rejected"))
        app = create_app(service_override=service)
        with TestClient(app) as client:
            client.post("/api/stream/start", json={})
            response = client.post(
                "/api/webrtc/offer",
                json={"sdp": "v=0\no=- 0 0 IN IP4 127.0.0.1\n", "type": "offer"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "offer payload rejected")

    def test_start_stream_maps_hardware_errors_to_internal_server_error(self) -> None:
        service = StubService(start_error=SdrHardwareError("driver offline"))
        app = create_app(service_override=service)
        with TestClient(app) as client:
            response = client.post("/api/stream/start", json={})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["detail"], "driver offline")


if __name__ == "__main__":
    unittest.main()
