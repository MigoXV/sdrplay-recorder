"""Audio track used by aiortc to consume internal PCM queue."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from fractions import Fraction

import numpy as np
from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError


class QueueAudioStreamTrack(MediaStreamTrack):
    kind = "audio"

    def __init__(self, queue: asyncio.Queue[bytes], sample_rate: int) -> None:
        super().__init__()
        self._queue = queue
        self._sample_rate = sample_rate
        self._timestamp = 0
        self._ended = asyncio.Event()

    def end(self) -> None:
        self.stop()
        self._ended.set()

    async def recv(self):
        queue_task = asyncio.create_task(self._queue.get())
        end_task = asyncio.create_task(self._ended.wait())
        done, pending = await asyncio.wait(
            {queue_task, end_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        for task in pending:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        if end_task in done:
            queue_task.cancel()
            with suppress(asyncio.CancelledError):
                await queue_task
            raise MediaStreamError

        data = queue_task.result()
        samples = np.frombuffer(data, dtype=np.int16)
        if samples.ndim != 1:
            samples = samples.reshape(-1)
        samples = samples.reshape((1, -1))

        # We import av lazily to avoid hard dependency at module import time.
        try:
            import av
        except ModuleNotFoundError as exc:
            raise RuntimeError("PyAV (av) is required for WebRTC audio streaming") from exc

        frame = av.AudioFrame.from_ndarray(
            samples,
            format="s16",
            layout="mono",
        )
        frame.sample_rate = self._sample_rate
        frame.time_base = Fraction(1, self._sample_rate)
        frame.pts = self._timestamp
        self._timestamp += frame.samples
        return frame
