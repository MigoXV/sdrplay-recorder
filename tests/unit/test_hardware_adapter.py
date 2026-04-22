from __future__ import annotations

import unittest

from sdrplay_recorder.hardware import MockSdrBackend
from sdrplay_recorder.models import StreamConfig


class TestMockHardware(unittest.IsolatedAsyncioTestCase):
    async def test_mock_backend_produces_audio(self) -> None:
        backend = MockSdrBackend()
        config = StreamConfig()
        await backend.configure(config)
        await backend.start()
        chunk = await backend.read_audio_chunk()
        await backend.stop()

        self.assertTrue(len(chunk.data) > 0)
        self.assertEqual(chunk.sample_rate, config.webrtc.target_sample_rate_hz)
        self.assertEqual(chunk.channels, 1)
        self.assertGreater(len(chunk.data), 0)

    async def test_mock_backend_running_guard(self) -> None:
        backend = MockSdrBackend()
        with self.assertRaises(Exception):
            await backend.start()

