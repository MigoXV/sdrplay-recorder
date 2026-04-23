from __future__ import annotations

import asyncio
import importlib.util
import unittest
from pathlib import Path


def _load_record_module():
    module_path = Path(__file__).resolve().parents[2] / "examples" / "webrtc" / "record.py"
    spec = importlib.util.spec_from_file_location("record_webrtc_record", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


class TestRecordWebRtcRecord(unittest.TestCase):
    def test_stream_stall_reason_reports_stopped_server(self) -> None:
        record = _load_record_module()

        async def run() -> None:
            reason = await record._stream_stall_reason(
                _StatusClient(
                    {
                        "state": "stopped",
                        "running": False,
                        "connected_clients": 0,
                        "last_error": None,
                    }
                )
            )
            self.assertEqual(reason, "server stream stopped (state=stopped)")

        asyncio.run(run())

    def test_stream_stall_reason_reports_server_error(self) -> None:
        record = _load_record_module()

        async def run() -> None:
            reason = await record._stream_stall_reason(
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


if __name__ == "__main__":
    unittest.main()
