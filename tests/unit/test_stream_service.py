from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from aiortc import RTCPeerConnection, RTCSessionDescription

from sdrplay_recorder.hardware.base import AudioChunk, SdrHardware, SdrHardwareError
from sdrplay_recorder.models import SessionState, StreamConfig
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


class TightLoopHardware(SdrHardware):
    def __init__(self) -> None:
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    async def configure(self, config: StreamConfig) -> None:
        del config

    async def start(self) -> None:
        self._running = True

    async def stop(self) -> None:
        self._running = False

    async def read_audio_chunk(self) -> AudioChunk:
        if not self._running:
            raise RuntimeError("not running")
        return AudioChunk(data=(b"\x00\x00" * 64), sample_rate=48_000, channels=1)


class FailingStartHardware(SdrHardware):
    @property
    def is_running(self) -> bool:
        return False

    async def configure(self, config: StreamConfig) -> None:
        del config
        raise SdrHardwareError("driver missing")

    async def start(self) -> None:
        raise AssertionError("configure() should fail first")

    async def stop(self) -> None:
        return None

    async def read_audio_chunk(self) -> AudioChunk:
        raise AssertionError("read_audio_chunk() should never be called")


class FailingReadHardware(SdrHardware):
    def __init__(self, fail_after_event: asyncio.Event | None = None) -> None:
        self._running = False
        self._fail_after_event = fail_after_event
        self._reads_after_event = 0

    @property
    def is_running(self) -> bool:
        return self._running

    async def configure(self, config: StreamConfig) -> None:
        del config

    async def start(self) -> None:
        self._running = True

    async def stop(self) -> None:
        self._running = False

    async def read_audio_chunk(self) -> AudioChunk:
        if not self._running:
            raise RuntimeError("not running")
        await asyncio.sleep(0.001)
        if self._fail_after_event is not None and not self._fail_after_event.is_set():
            return AudioChunk(data=(b"\x00\x00" * 192), sample_rate=48_000, channels=1)
        self._reads_after_event += 1
        if self._reads_after_event >= 3:
            raise SdrHardwareError("device stalled")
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

    async def test_start_failure_marks_service_error_state(self) -> None:
        service = StreamService(lambda: FailingStartHardware(), StreamConfig(), queue_maxsize=2)

        with self.assertRaises(RuntimeError) as ctx:
            await service.start()

        status = await service.status()
        self.assertEqual(status.state, SessionState.ERROR)
        self.assertIn("SdrHardwareError: driver missing", status.last_error or "")
        self.assertIn("Failed to start stream", str(ctx.exception))

    async def test_producer_loop_yields_to_event_loop_for_tight_backends(self) -> None:
        service = StreamService(lambda: TightLoopHardware(), StreamConfig(), queue_maxsize=2)

        await service.start()
        try:
            await asyncio.wait_for(asyncio.sleep(0.01), timeout=0.2)
            status = await asyncio.wait_for(service.status(), timeout=0.2)
        finally:
            await service.stop()

        self.assertTrue(status.running)

    async def test_create_webrtc_answer_negotiates_with_real_peer(self) -> None:
        service = StreamService(lambda: DummyHardware(), StreamConfig(), queue_maxsize=2)
        client_pc = RTCPeerConnection()
        frame_future: asyncio.Future[tuple[int, int]] = asyncio.get_running_loop().create_future()

        try:
            await service.start()

            @client_pc.on("track")
            async def on_track(track) -> None:
                try:
                    frame = await asyncio.wait_for(track.recv(), timeout=2.0)
                except Exception as exc:
                    if not frame_future.done():
                        frame_future.set_exception(exc)
                    return
                if not frame_future.done():
                    frame_future.set_result((frame.sample_rate, frame.samples))

            client_pc.addTransceiver("audio", direction="recvonly")
            offer = await client_pc.createOffer()
            await client_pc.setLocalDescription(offer)

            answer = await service.create_webrtc_answer(
                session_id=None,
                sdp=offer.sdp,
                type=offer.type,
            )

            await client_pc.setRemoteDescription(
                RTCSessionDescription(sdp=answer.sdp, type=answer.type)
            )

            self.assertEqual(answer.type, "answer")
            self.assertIsNotNone(client_pc.remoteDescription)
            self.assertEqual(client_pc.remoteDescription.type, "answer")
            sample_rate, frame_samples = await asyncio.wait_for(frame_future, timeout=3.0)
            self.assertEqual(sample_rate, 48_000)
            self.assertGreater(frame_samples, 0)
            status = await service.status()
            self.assertEqual(status.connected_clients, 1)
            await asyncio.sleep(0.1)
        finally:
            await client_pc.close()
            await service.stop()

    async def test_create_webrtc_answer_wraps_blank_local_description_failures(self) -> None:
        service = StreamService(lambda: DummyHardware(), StreamConfig(), queue_maxsize=2)

        class FakePeer:
            def __init__(self) -> None:
                self.localDescription = None

            def addTrack(self, track) -> None:
                self.track = track

            def on(self, event_name: str):
                del event_name

                def decorator(func):
                    return func

                return decorator

            async def setRemoteDescription(self, request) -> None:
                self.request = request

            async def createAnswer(self):
                return object()

            async def setLocalDescription(self, answer) -> None:
                del answer
                raise TimeoutError()

            async def close(self) -> None:
                return None

        await service.start()
        try:
            with patch("sdrplay_recorder.streaming.service.RTCPeerConnection", FakePeer):
                with self.assertRaises(RuntimeError) as ctx:
                    await service.create_webrtc_answer(
                        session_id=None,
                        sdp="v=0\no=- 0 0 IN IP4 127.0.0.1\n",
                        type="offer",
                    )
        finally:
            await service.stop()

        self.assertIn("WebRTC local description / ICE gathering failed", str(ctx.exception))
        self.assertIn("TimeoutError", str(ctx.exception))

    async def test_producer_error_closes_peer_and_marks_service_error(self) -> None:
        fail_after_event = asyncio.Event()
        service = StreamService(
            lambda: FailingReadHardware(fail_after_event),
            StreamConfig(),
            queue_maxsize=2,
        )
        client_pc = RTCPeerConnection()

        try:
            await service.start()
            client_pc.addTransceiver("audio", direction="recvonly")
            offer = await client_pc.createOffer()
            await client_pc.setLocalDescription(offer)

            answer = await service.create_webrtc_answer(
                session_id=None,
                sdp=offer.sdp,
                type=offer.type,
            )
            await client_pc.setRemoteDescription(
                RTCSessionDescription(sdp=answer.sdp, type=answer.type)
            )
            fail_after_event.set()

            status = None
            for _ in range(100):
                status = await service.status()
                if status.state == SessionState.ERROR:
                    break
                await asyncio.sleep(0.01)

            self.assertIsNotNone(status)
            assert status is not None
            self.assertEqual(status.state, SessionState.ERROR)
            self.assertEqual(status.connected_clients, 0)
            self.assertIn("SdrHardwareError: device stalled", status.last_error or "")
        finally:
            await client_pc.close()
            await service.stop()
