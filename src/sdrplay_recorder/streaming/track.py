"""Audio track used by aiortc to consume internal PCM queue."""

from __future__ import annotations

import asyncio
from fractions import Fraction

import numpy as np
from aiortc import MediaStreamTrack


class QueueAudioStreamTrack(MediaStreamTrack):
    kind = "audio"

    def __init__(self, queue: asyncio.Queue[bytes], sample_rate: int) -> None:
        super().__init__()
        self._queue = queue
        self._sample_rate = sample_rate
        self._timestamp = 0

    async def recv(self):
        data = await self._queue.get()
        samples = np.frombuffer(data, dtype=np.int16)
        if samples.ndim == 1:
            samples = samples.reshape((-1, 1))

        # We import av lazily to avoid hard dependency at module import time.
        try:
            import av
        except ModuleNotFoundError as exc:
            raise RuntimeError("PyAV (av) is required for WebRTC audio streaming") from exc

        frame = av.AudioFrame.from_ndarray(
            samples,
            format="s16",
            layout="mono" if samples.shape[1] == 1 else "stereo",
        )
        frame.sample_rate = self._sample_rate
        frame.time_base = Fraction(1, self._sample_rate)
        frame.pts = self._timestamp
        self._timestamp += frame.samples
        return frame
