"""Textual TUI demo for offline/live playback with realtime parameter tuning."""

from __future__ import annotations

import argparse
import asyncio
from typing import Any

import numpy as np

from sdrplay_recorder.hardware import AudioChunk, SdrHardwareError, MockSdrBackend, SoapySdrPlayBackend
from sdrplay_recorder.models import DemodMode, StreamConfig
from sdrplay_recorder.streaming.audio_buffer import PcmPlaybackBuffer


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Textual SDR playback demo")
    parser.add_argument(
        "--backend",
        choices=("mock", "soapy"),
        default="soapy",
        help="Backend to use",
    )
    return parser.parse_args()


try:
    from textual.app import App, ComposeResult
    from textual.containers import Horizontal, Vertical
    from textual.widgets import Button, Footer, Header, Input, Static, Switch
except Exception:  # pragma: no cover - optional dependency
    App = None  # type: ignore


try:
    import sounddevice as sd  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    sd = None  # type: ignore


def _to_mono_int16(chunk: AudioChunk, target_rate: int) -> np.ndarray:
    samples = np.frombuffer(chunk.data, dtype=np.int16)
    if chunk.channels > 1 and samples.size:
        samples = samples.reshape((-1, chunk.channels))[:, 0]

    if chunk.sample_rate == target_rate:
        return samples

    if samples.size == 0:
        return samples

    ratio = target_rate / chunk.sample_rate
    target_len = max(1, int(len(samples) * ratio))
    x = np.arange(len(samples), dtype=np.float32)
    xi = np.linspace(0.0, len(samples) - 1, target_len, dtype=np.float32)
    data = np.interp(xi, x, samples.astype(np.float32))
    return np.clip(data, -32768, 32767).astype(np.int16)


class OfflineError(Exception):
    pass


if App is not None:
    class RecordTui(App):
        CSS = """
        Screen {
            align: center middle;
        }
        .panel {
            width: 1fr;
            border: solid $primary;
            padding: 1 2;
        }
        Input {
            width: 100%;
        }
        Button {
            margin: 1 0;
        }
        .status {
            height: 7;
        }
        """

        def __init__(self, *, backend_name: str = "soapy") -> None:
            super().__init__()
            self._backend_name = backend_name
            self._backend: Any = None
            self._producer_task: asyncio.Task[None] | None = None
            self._playback_buffer = PcmPlaybackBuffer(max_buffered_samples=96_000)
            self._stop_event = asyncio.Event()
            self._running = False
            self._audio_stream = None
            self._sample_rate = 48_000
            self._last_audio_status = "idle"
            self._stop_event.clear()

        def compose(self) -> ComposeResult:
            with Horizontal():
                with Vertical(classes="panel"):
                    yield Static("输入参数（修改后点 Apply）")
                    yield Static("中心频率(HZ):")
                    yield Input(value="90500000", id="center-frequency")
                    yield Static("RF采样率(HZ):")
                    yield Input(value="1000000", id="rf-sample-rate")
                    yield Static("RF带宽(HZ):")
                    yield Input(value="200000", id="rf-bandwidth")
                    yield Static("音频增益:")
                    yield Input(value="1.0", id="audio-gain")
                    yield Static("IF增益(dB，可空):")
                    yield Input(value="", id="if-gain")
                with Vertical(classes="panel"):
                    yield Static("音频目标采样率(HZ):")
                    yield Input(value="48000", id="audio-sample-rate")
                    yield Static("解调模式:")
                    yield Input(value=DemodMode.FM.value, id="demod-mode")
                    yield Static("AGC:")
                    yield Switch(id="agc", value=True)
                    yield Button("Start", id="start")
                    yield Button("Stop", id="stop")
                    yield Button("Apply", id="apply")
                    yield Button("Quit", id="quit", variant="error")
                with Vertical(classes="panel status"):
                    yield Static("状态: 未启动", id="status")
                    yield Static("buffer: buffered=0 underruns=0 overflows=0 dropped=0", id="buffer-stats")
                    yield Static("audio: idle", id="audio-status")
                    yield Static("log:")
                    yield Static("", id="log")
            yield Header()
            yield Footer()

        def on_mount(self) -> None:
            self.set_interval(0.25, self._refresh_stats)

        def _set_status(self, text: str) -> None:
            status = self.query_one("#status", Static)
            status.update(f"状态: {text}")

        def _log(self, text: str) -> None:
            log = self.query_one("#log", Static)
            log.update(text)

        def _refresh_stats(self) -> None:
            stats = self._playback_buffer.stats()
            self.query_one("#buffer-stats", Static).update(
                "buffer:"
                f" buffered={stats.buffered_samples}"
                f" underruns={stats.underruns}"
                f" overflows={stats.overflows}"
                f" dropped={stats.dropped_samples}"
            )
            self.query_one("#audio-status", Static).update(f"audio: {self._last_audio_status}")

        def _build_config(self) -> StreamConfig:
            center = int(self._input_value("center-frequency"))
            rf_sample_rate = int(self._input_value("rf-sample-rate"))
            rf_bandwidth = int(self._input_value("rf-bandwidth"))
            audio_gain = float(self._input_value("audio-gain", default="1.0"))
            audio_sample_rate = int(self._input_value("audio-sample-rate"))
            demod_mode = str(self._input_value("demod-mode", default=DemodMode.FM.value)).strip() or DemodMode.FM.value
            if demod_mode not in {mode.value for mode in DemodMode}:
                demod_mode = DemodMode.FM.value
            if_gain_raw = self._input_value("if-gain").strip()

            config = StreamConfig()
            config.tuning.center_frequency_hz = center
            config.tuning.sample_rate_hz = rf_sample_rate
            config.tuning.rf_bandwidth_hz = rf_bandwidth
            config.tuning.agc_enabled = bool(self.query_one("#agc", Switch).value)
            if if_gain_raw:
                config.tuning.if_gain_db = float(if_gain_raw)
            config.demodulation.audio_gain = audio_gain
            config.demodulation.enabled = True
            config.demodulation.mode = demod_mode
            config.webrtc.target_sample_rate_hz = audio_sample_rate
            self._sample_rate = audio_sample_rate
            return config

        def _input_value(self, widget_id: str, default: str | None = None) -> str:
            try:
                value = self.query_one(f"#{widget_id}", Input).value
                if value is None or value == "":
                    return default or ""
                return value
            except Exception:
                return default or ""

        def _audio_callback(self, outdata, frames, time_info, status):
            del time_info
            if status:
                self._last_audio_status = str(status)
                self.call_from_thread(self._log, f"{status}")
            else:
                self._last_audio_status = "ok"

            data = self._playback_buffer.pop(frames)
            out = np.zeros((frames, 1), dtype=np.int16)
            out[:, 0] = data
            outdata[:] = out

        async def _producer_loop(self, backend, config: StreamConfig) -> None:
            try:
                await backend.configure(config)
                await backend.start()
                self._log(f"backend started: {self._backend_name}")
                while not self._stop_event.is_set():
                    chunk = await backend.read_audio_chunk()
                    samples = _to_mono_int16(chunk, self._sample_rate)
                    if samples.size == 0:
                        continue
                    self._playback_buffer.push(samples)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self.call_from_thread(self._set_status, f"采集异常: {exc}")
                self._log(f"backend error: {exc}")
                self._stop_event.set()

        async def _start_capture(self) -> None:
            if self._running:
                return
            if sd is None:
                raise OfflineError("sounddevice 未安装: pip install sounddevice")

            config = self._build_config()
            self._playback_buffer = PcmPlaybackBuffer(
                max_buffered_samples=max(self._sample_rate * 2, 4096)
            )
            self._last_audio_status = "ok"

            if self._backend_name == "mock":
                self._backend = MockSdrBackend()
            else:
                if SoapySdrPlayBackend is None:
                    raise OfflineError(
                        "SoapySDR 后端不可用，请安装 SoapySDR 或切换为 mock"
                    )
                self._backend = SoapySdrPlayBackend()

            self._stop_event.clear()
            self._audio_stream = sd.OutputStream(
                samplerate=self._sample_rate,
                channels=1,
                dtype="int16",
                callback=self._audio_callback,
                blocksize=0,
            )
            self._audio_stream.start()
            self._producer_task = asyncio.create_task(self._producer_loop(self._backend, config))
            self._running = True
            self._set_status("运行中")
            self._log("started")

        async def _stop_capture(self) -> None:
            if not self._running:
                return
            self._stop_event.set()
            if self._producer_task is not None:
                self._producer_task.cancel()
                await asyncio.gather(self._producer_task, return_exceptions=True)
                self._producer_task = None

            if self._backend is not None:
                await self._backend.stop()
                self._backend = None

            if self._audio_stream is not None:
                self._audio_stream.close()
                self._audio_stream = None

            self._playback_buffer.clear()
            self._last_audio_status = "idle"
            self._running = False
            self._set_status("已停止")
            self._log("stopped")

        async def on_button_pressed(self, event: Any) -> None:
            button_id = str(event.button.id)
            if button_id == "start":
                try:
                    await self._start_capture()
                except Exception as exc:
                    self._set_status(f"启动失败: {exc}")
            elif button_id == "stop":
                await self._stop_capture()
            elif button_id == "apply":
                if self._running:
                    self._set_status("应用参数中...")
                    await self._stop_capture()
                    try:
                        await self._start_capture()
                    except Exception as exc:
                        self._set_status(f"参数应用失败: {exc}")
                else:
                    self._set_status("未运行，先 Start")
            elif button_id == "quit":
                await self._stop_capture()
                self.exit()

        async def on_unmount(self) -> None:
            await self._stop_capture()
else:
    class RecordTui:
        pass


def main() -> int:
    args = parse_args()
    if App is None:
        print("textual 未安装。请先 pip install textual")
        return 1

    app = RecordTui(backend_name=args.backend)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
