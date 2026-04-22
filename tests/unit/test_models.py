from __future__ import annotations

import unittest

from pydantic import ValidationError

from sdrplay_recorder.models import (
    DemodMode,
    SdrTuningConfig,
    StreamConfig,
    StreamConfigPatch,
)


class TestStreamModels(unittest.TestCase):
    def test_default_stream_config_builds(self) -> None:
        config = StreamConfig()
        self.assertEqual(config.tuning.center_frequency_hz, 102_300_000)
        self.assertEqual(config.demodulation.mode, DemodMode.FM)
        self.assertEqual(config.webrtc.target_sample_rate_hz, 48_000)

    def test_tuning_validation_boundaries(self) -> None:
        with self.assertRaises(ValidationError):
            SdrTuningConfig(center_frequency_hz=-100)
        with self.assertRaises(ValidationError):
            SdrTuningConfig(center_frequency_hz=102_300_000, sample_rate_hz=10)

    def test_stream_config_patch_merge(self) -> None:
        config = StreamConfig()
        patch = StreamConfigPatch(
            tuning=config.tuning.model_copy(update={"lna_state": 3}),
        )
        merged = config.model_copy()
        if patch.tuning is not None:
            merged.tuning = patch.tuning
        self.assertEqual(merged.tuning.lna_state, 3)


if __name__ == "__main__":
    unittest.main()
