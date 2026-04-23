"""Streaming session orchestration for WebRTC audio pushes."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from contextlib import suppress

import numpy as np
from aiortc import RTCPeerConnection, RTCSessionDescription

from sdrplay_recorder.hardware import AudioChunk, SdrHardware
from sdrplay_recorder.models import (
    SessionState,
    StreamConfig,
    StreamConfigPatch,
    SessionStatus,
    OfferResponse,
)
from sdrplay_recorder.streaming.track import QueueAudioStreamTrack


BackendFactory = Callable[[], SdrHardware]


def _format_exc(exc: BaseException) -> str:
    message = str(exc).strip()
    if message:
        return f"{type(exc).__name__}: {message}"
    return f"{type(exc).__name__}: {repr(exc)}"


class StreamService:
    """Runtime service managing one SDR capture session and one WebRTC peer."""

    def __init__(
        self,
        backend_factory: BackendFactory,
        config: StreamConfig,
        queue_maxsize: int = 32,
    ) -> None:
        self._backend_factory = backend_factory
        self._backend: SdrHardware | None = None
        self._backend_config = config
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=queue_maxsize)
        self._producer_task: asyncio.Task[None] | None = None
        self._state = SessionState.STOPPED
        self._last_error: str | None = None
        self._session_id: str | None = None
        self._connected_clients = 0
        self._dropped_frames = 0
        self._peer: RTCPeerConnection | None = None
        self._track: QueueAudioStreamTrack | None = None
        self._lock = asyncio.Lock()

    @property
    def config(self) -> StreamConfig:
        return self._backend_config

    def replace_config(self, config: StreamConfig) -> None:
        self._backend_config = config

    def apply_patch(self, patch: StreamConfigPatch) -> StreamConfig:
        current = self.config.model_copy(deep=True)
        if patch.tuning is not None:
            current.tuning = patch.tuning
        if patch.demodulation is not None:
            current.demodulation = patch.demodulation
        if patch.hardware is not None:
            current.hardware = patch.hardware
        if patch.webrtc is not None:
            current.webrtc = patch.webrtc
        self._backend_config = current
        return current

    def _mark_error(self, exc: BaseException) -> str:
        detail = _format_exc(exc)
        self._last_error = detail
        self._state = SessionState.ERROR
        return detail

    async def _close_peer_with_error(
        self,
        peer,
        stage: str,
        exc: BaseException | None = None,
    ) -> None:
        detail = stage if exc is None else f"{stage}: {_format_exc(exc)}"
        self._last_error = detail
        await peer.close()
        if exc is None:
            raise RuntimeError(detail)
        raise RuntimeError(detail) from exc

    async def start(self, config: StreamConfig | None = None) -> None:
        async with self._lock:
            if self._state in (SessionState.RUNNING, SessionState.STARTING):
                raise RuntimeError("Stream already running")

            if config is not None:
                self._backend_config = config

            self._state = SessionState.STARTING
            self._last_error = None
            self._backend = self._backend_factory()
            try:
                await self._backend.configure(self._backend_config)
                await self._backend.start()
            except Exception as exc:
                detail = self._mark_error(exc)
                raise RuntimeError(f"Failed to start stream: {detail}") from exc

            self._session_id = str(uuid.uuid4())
            self._state = SessionState.RUNNING
            self._producer_task = asyncio.create_task(self._producer_loop())

    async def stop(self) -> None:
        async with self._lock:
            if self._state in (SessionState.STOPPED, SessionState.STOPPING):
                return
            self._state = SessionState.STOPPING

        await self._close_peer_connection()

        producer_task = self._producer_task
        backend = self._backend
        self._producer_task = None
        self._backend = None
        self._state = SessionState.STOPPED
        self._session_id = None
        self._connected_clients = 0

        if producer_task is not None:
            producer_task.cancel()
            await asyncio.gather(producer_task, return_exceptions=True)
        if backend is not None:
            await backend.stop()

        while not self._queue.empty():
            self._queue.get_nowait()

    async def _close_peer_connection(self) -> None:
        peer = self._peer
        track = self._track
        self._peer = None
        self._track = None
        self._connected_clients = 0
        if track is not None:
            track.end()
        if peer is None:
            return
        await peer.close()

    async def create_webrtc_answer(
        self,
        *,
        session_id: str | None,
        sdp: str,
        type: str,
    ) -> OfferResponse:
        if self._state != SessionState.RUNNING:
            raise RuntimeError("Stream is not running")
        if type != "offer":
            raise ValueError("Expected type 'offer'")
        if self._backend is None:
            raise RuntimeError("Backend not running")

        await self._close_peer_connection()

        peer = RTCPeerConnection()
        track = QueueAudioStreamTrack(self._queue, self._backend_config.webrtc.target_sample_rate_hz)
        peer.addTrack(track)

        @peer.on("connectionstatechange")
        def on_conn_change() -> None:
            if peer.connectionState in {"failed", "closed", "disconnected"}:
                asyncio.create_task(self._close_peer_connection())

        request = RTCSessionDescription(sdp=sdp, type=type)
        try:
            await peer.setRemoteDescription(request)
        except Exception as exc:
            await self._close_peer_with_error(
                peer,
                "WebRTC remote SDP application failed",
                exc,
            )

        try:
            answer = await peer.createAnswer()
        except Exception as exc:
            await self._close_peer_with_error(
                peer,
                "WebRTC answer creation failed",
                exc,
            )

        try:
            await peer.setLocalDescription(answer)
        except Exception as exc:
            await self._close_peer_with_error(
                peer,
                "WebRTC local description / ICE gathering failed",
                exc,
            )

        if peer.localDescription is None:
            await self._close_peer_with_error(
                peer,
                "WebRTC local description / ICE gathering failed: missing local description",
            )

        sid = session_id or (self._session_id or str(uuid.uuid4()))
        self._connected_clients = 1
        self._peer = peer
        self._track = track
        self._session_id = sid
        return OfferResponse(sdp=peer.localDescription.sdp, session_id=sid)

    async def status(self) -> SessionStatus:
        return SessionStatus(
            state=self._state,
            session_id=self._session_id,
            running=self._state == SessionState.RUNNING,
            config=self._backend_config,
            dropped_frames=self._dropped_frames,
            connected_clients=self._connected_clients,
            last_error=self._last_error,
        )

    async def _producer_loop(self) -> None:
        assert self._backend is not None
        assert self._state == SessionState.RUNNING
        target_rate = self._backend_config.webrtc.target_sample_rate_hz

        try:
            while self._state == SessionState.RUNNING:
                chunk = await self._backend.read_audio_chunk()
                if chunk is None:
                    await asyncio.sleep(0)
                    continue
                data = _resample_chunk_to_bytes(chunk, target_rate)
                try:
                    self._queue.put_nowait(data)
                except asyncio.QueueFull:
                    _ = self._queue.get_nowait()
                    self._queue.put_nowait(data)
                    self._dropped_frames += 1
                # Some backends can return immediately without awaiting, so we
                # yield explicitly to keep the API event loop responsive.
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # pragma: no cover - hardware runtime
            self._mark_error(exc)
            await self._close_peer_connection()
            backend = self._backend
            self._backend = None
            if backend is not None:
                with suppress(Exception):
                    await backend.stop()


def _resample_chunk_to_bytes(chunk: AudioChunk, target_sample_rate: int) -> bytes:
    samples = np.frombuffer(chunk.data, dtype=np.int16)
    if chunk.sample_rate == target_sample_rate or not samples.size:
        return chunk.data

    ratio = target_sample_rate / chunk.sample_rate
    if ratio <= 0:
        return chunk.data

    target_len = max(1, int(len(samples) * ratio))
    x = np.arange(len(samples), dtype=np.float32)
    xi = np.linspace(0, len(samples) - 1, target_len, dtype=np.float32)
    resampled = np.interp(xi, x, samples.astype(np.float32))
    return np.clip(resampled, -32768, 32767).astype(np.int16).tobytes()
