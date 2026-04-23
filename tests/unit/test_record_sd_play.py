from __future__ import annotations

import asyncio
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


def _load_play_module():
    module_path = Path(__file__).resolve().parents[2] / "examples" / "record_sd" / "play.py"
    spec = importlib.util.spec_from_file_location("record_sd_play", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_args() -> SimpleNamespace:
    return SimpleNamespace(
        seconds=0,
        sample_rate=48_000,
        channels=1,
        center_frequency=90_500_000,
        rf_sample_rate=1_000_000,
        rf_bandwidth=200_000,
        ppm=0.0,
        audio_gain=1.0,
        deemphasis_us=50.0,
        demod_mode="fm",
        if_gain_db=None,
        agc=True,
        record_wav=False,
    )


class _FakeOutputStream:
    def __init__(self, *args, **kwargs) -> None:
        del args, kwargs

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb

    def start(self) -> None:
        return None


class _FakeSoundDevice:
    OutputStream = _FakeOutputStream


class _FailingBackend:
    def __init__(self) -> None:
        self.stopped = False

    async def configure(self, config) -> None:
        self.config = config

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        self.stopped = True

    async def read_audio_chunk(self):
        raise RuntimeError("backend boom")


class TestRecordSdPlay(unittest.TestCase):
    def test_run_propagates_background_producer_errors(self) -> None:
        play = _load_play_module()
        backend = _FailingBackend()

        async def run() -> None:
            with patch.dict(sys.modules, {"sounddevice": _FakeSoundDevice()}):
                with patch.object(play, "SoapySdrPlayBackend", lambda: backend):
                    with patch.object(play, "_wait_for_playback_buffer", AsyncMock(return_value=None)):
                        with self.assertRaisesRegex(RuntimeError, "backend boom"):
                            await play._run(_build_args())

        asyncio.run(run())
        self.assertTrue(backend.stopped)
