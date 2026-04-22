from __future__ import annotations

import asyncio
import unittest

from sdrplay_recorder.hardware.base import AudioChunk, SdrHardware
from sdrplay_recorder.models import StreamConfig
from sdrplay_recorder.streaming import StreamService


class DummyHardware(SdrHardware):
    def __init__(self) -> None:
        self._running = False
        self._configure_count = 0

    @property
    def is_running(self) -> bool:
        return self._running

    async def configure(self, config: StreamConfig) -> None:
        self._configure_count += 1

    async def start(self) -> None:
        self._running = True

    async def stop(self) -> None:
        self._running = False

    async def read_audio_chunk(self) -> AudioChunk:
        if not self._running:
            raise RuntimeError("not running")
        await asyncio.sleep(0.001)
        return AudioChunk(data=(b"\x00\x00" * 192), sample_rate=48_000, channels=1)


class TestStreamService(unittest.IsolatedAsyncioTestCase):
    async def test_state_machine(self) -> None:
        service = StreamService(lambda: DummyHardware(), StreamConfig(), queue_maxsize=2)

        await service.start()
        status = await service.status()
        self.assertTrue(status.running)
        await service.stop()
        status = await service.status()
        self.assertFalse(status.running)

    async def test_start_conflict(self) -> None:
        service = StreamService(lambda: DummyHardware(), StreamConfig(), queue_maxsize=2)
        await service.start()
        with self.assertRaises(RuntimeError):
            await service.start()
        await service.stop()

