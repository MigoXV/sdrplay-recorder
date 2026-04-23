"""Thread-safe PCM playback buffer shared by realtime examples."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import threading

import numpy as np


@dataclass(slots=True)
class PlaybackBufferStats:
    buffered_samples: int = 0
    underruns: int = 0
    overflows: int = 0
    dropped_samples: int = 0


class PcmPlaybackBuffer:
    """Accumulate mono int16 PCM and serve exact frame counts to audio callbacks."""

    def __init__(self, max_buffered_samples: int) -> None:
        self._max_buffered_samples = max(1, int(max_buffered_samples))
        self._chunks: deque[np.ndarray] = deque()
        self._chunk_offset = 0
        self._buffered_samples = 0
        self._underruns = 0
        self._overflows = 0
        self._dropped_samples = 0
        self._lock = threading.Lock()

    def push(self, samples: np.ndarray) -> None:
        chunk = np.asarray(samples, dtype=np.int16).reshape(-1)
        if chunk.size == 0:
            return

        chunk = chunk.copy()
        with self._lock:
            self._chunks.append(chunk)
            self._buffered_samples += int(chunk.size)
            overflow = self._buffered_samples - self._max_buffered_samples
            if overflow > 0:
                dropped = self._drop_oldest_locked(overflow)
                if dropped > 0:
                    self._overflows += 1
                    self._dropped_samples += dropped

    def pop(self, frame_count: int) -> np.ndarray:
        if frame_count <= 0:
            return np.zeros(0, dtype=np.int16)

        output = np.zeros(frame_count, dtype=np.int16)
        filled = 0

        with self._lock:
            while filled < frame_count and self._chunks:
                head = self._chunks[0]
                available = head.size - self._chunk_offset
                take = min(available, frame_count - filled)
                output[filled : filled + take] = head[
                    self._chunk_offset : self._chunk_offset + take
                ]
                filled += take
                self._chunk_offset += take
                self._buffered_samples -= take

                if self._chunk_offset >= head.size:
                    self._chunks.popleft()
                    self._chunk_offset = 0

            if filled < frame_count:
                self._underruns += 1

        return output

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._chunk_offset = 0
            self._buffered_samples = 0

    def stats(self) -> PlaybackBufferStats:
        with self._lock:
            return PlaybackBufferStats(
                buffered_samples=self._buffered_samples,
                underruns=self._underruns,
                overflows=self._overflows,
                dropped_samples=self._dropped_samples,
            )

    def buffered_samples(self) -> int:
        with self._lock:
            return self._buffered_samples

    def _drop_oldest_locked(self, samples_to_drop: int) -> int:
        dropped = 0
        while samples_to_drop > 0 and self._chunks:
            head = self._chunks[0]
            available = head.size - self._chunk_offset
            take = min(samples_to_drop, available)
            self._chunk_offset += take
            self._buffered_samples -= take
            samples_to_drop -= take
            dropped += take

            if self._chunk_offset >= head.size:
                self._chunks.popleft()
                self._chunk_offset = 0
        return dropped
