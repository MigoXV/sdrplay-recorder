from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import av
import numpy as np


def _load_client_module():
    module_path = Path(__file__).resolve().parents[2] / "examples" / "record_webrtc" / "client.py"
    spec = importlib.util.spec_from_file_location("record_webrtc_client", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
