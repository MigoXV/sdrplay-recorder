# sdrplay-recorder

SDRplay 音频推流服务（FastAPI + WebRTC），基于 SoapySDR 后端，支持通过 RESTful API 配置 SDR 参数与 WebRTC 会话。

## 运行

```bash
poetry install
poetry run python -m sdrplay_recorder.commands.app
```

也可以用脚本入口：

```bash
poetry run sdrplay-recorder
```

## 配置

- `SDR_PLAY_HOST`: 服务监听地址，默认 `0.0.0.0`
- `SDR_PLAY_PORT`: 服务端口，默认 `8080`
- `SDR_PLAY_QUEUE_MAXSIZE`: 音频队列长度，默认 `32`

## API 约定

- `GET /health`：存活探针
- `GET /version`：版本返回
- `GET /api/config`：读取当前流配置
- `POST /api/config`：更新完整配置（当前会话停止时可更新）
- `PATCH /api/config`：局部更新配置（当前会话停止时可更新）
- `POST /api/stream/start`：启动采集
- `POST /api/stream/stop`：停止采集
- `GET /api/stream/status`：返回状态、session 与错误
- `POST /api/webrtc/offer`：提交 SDP offer，返回 SDP answer

## 数据模型

核心模型位于 `src/sdrplay_recorder/models/schemas.py`：

- `SdrTuningConfig`
- `DemodulationConfig`
- `HardwareOptions`
- `WebRtcConfig`
- `StreamConfig`
- `SessionStatus`
- `OfferRequest/OfferResponse`

## 数据源服务接口规范

为了支持后续接入多种数据源服务（例如本地 SDR、远端 SDR 网关、WebRTC 上行、离线文件回放等），建议统一遵守“配置输入 + PCM 音频输出”的抽象边界。这是一份语言无关的接口规范，重点是约束服务能力、生命周期和数据格式，而不是约束具体编程语言或类定义。当前仓库中的 `src/sdrplay_recorder/hardware/base.py` 只是这份规范在 Python 里的一个参考映射。

### 1. 设计目标

- 上层 `StreamService` 不关心底层数据来自 SoapySDR、WebRTC、TCP 还是文件。
- 所有数据源都输出统一格式的音频块，便于复用现有缓冲、重采样、推流与录制逻辑。
- 传输协议与采集协议解耦，数据源负责“产出音频”，WebRTC/HTTP/录制负责“消费音频”。

### 2. 推荐接口

推荐所有数据源服务至少提供以下五类能力：

- `configure`：加载完整配置，但不启动数据采集。
- `start`：启动数据源，要求快速返回，不能通过长时间阻塞表示“正在工作”。
- `stop`：停止数据源并释放资源。
- `read_audio_chunk`：按顺序返回标准 PCM 音频块。
- `is_running`：返回当前是否处于运行态。

如果具体实现语言不支持面向对象，也可以把这五类能力落成模块函数、RPC 接口、进程内回调，或者微服务协议，只要行为语义保持一致即可。

推荐生命周期如下：

1. 调用方先下发完整配置。
2. 数据源完成初始化，但此时还不产出数据。
3. 调用方显式启动数据源。
4. 数据源持续输出标准音频块。
5. 调用方显式停止数据源，资源被回收。

当前仓库里可以把 `SdrHardware` 视为这一规范的 Python 版参考接口，但后续新增数据源时不必被 Python 命名或类层次限制。

### 3. 输出数据约束

所有数据源都应向上层输出 `AudioChunk`，字段语义建议保持如下约束：

- `data`: 原始 `PCM int16 little-endian` 字节流。
- `sample_rate`: 当前音频块的采样率，单位 Hz。
- `channels`: 声道数，当前建议优先支持 `1` 或 `2`。

约束说明：

- 单个 `AudioChunk` 必须是完整帧序列，不能混入压缩编码数据。
- 如果底层输入是 Opus、AAC、G.711 等编码流，必须先在数据源内部解码成 PCM 后再向上层输出。
- 如果底层输入不是目标采样率，可以保留原始采样率，由 `StreamService` 统一重采样；也可以在数据源内部先完成重采样，但行为要稳定且可预测。
- 空块不应作为正常流控手段频繁返回；读不到数据时应阻塞等待，或在必要时以明确错误结束。

### 4. 配置规范

建议所有数据源都复用 `StreamConfig` 作为统一配置入口，不同数据源按以下约定消费字段：

- `tuning`: 仅对 SDR 类数据源生效，例如频率、带宽、增益。
- `demodulation`: 对需要解调的软件链路生效。
- `hardware.extra`: 作为数据源私有扩展配置，避免频繁改动公共模型。
- `webrtc`: 作为输出链路配置使用，控制目标采样率、声道数、编码参数。

推荐做法：

- 公共字段尽量语义稳定，避免为某个数据源加入过于专用的顶层字段。
- 数据源私有参数统一放在 `hardware.extra` 中，并使用明确命名空间，例如：

```json
{
  "hardware": {
    "extra": {
      "source_type": "webrtc_uplink",
      "webrtc_uplink": {
        "remote_url": "wss://example.com/stream",
        "ice_servers": ["stun:stun.l.google.com:19302"]
      }
    }
  }
}
```

### 5. 状态与错误语义

所有数据源应遵守统一状态机语义：

- `configure()` 失败：视为启动失败，阻止进入 `running`。
- `start()` 成功后：`is_running` 应尽快返回 `true`。
- `read_audio_chunk()` 运行中异常：应抛出明确异常，由 `StreamService` 转换为 `ERROR` 状态。
- `stop()` 必须幂等，多次调用不应抛出非预期错误。

错误处理建议：

- 配置错误使用 `ValueError` 或领域内明确异常。
- 运行期数据源故障使用 `SdrHardwareError` 或未来统一的数据源异常类型。
- 异常信息应可直接暴露到 `/api/stream/status.last_error`，因此要简洁、可诊断。

### 6. WebRTC 作为数据源时的建议

当前仓库里的 WebRTC 主要是“对外下发音频”的传输方式，即 `POST /api/webrtc/offer` 返回 answer，客户端负责接收音频。后续如果要把 WebRTC 也作为一种“输入型数据源”，建议遵守下面的边界：

- WebRTC 上行模块负责信令、ICE、媒体接收与解码。
- 数据源层最终仍然只向上层暴露 `AudioChunk`。
- 不要让 `StreamService` 直接感知 SDP、PeerConnection、ICE candidate 等传输细节。
- WebRTC 上行的连接参数、房间号、ICE 配置等，统一放入 `hardware.extra`。

推荐把职责拆成两层：

- WebRTC 输入适配层：负责建立 WebRTC 输入连接并产出 PCM。
- 流服务层：负责消费统一 PCM、排队、状态管理，以及后续再分发到录制或其他输出链路。

### 7. 新数据源接入清单

新增一个数据源实现时，建议至少满足以下条件：

- 实现统一生命周期能力：`configure`、`start`、`stop`、`read_audio_chunk`、`is_running`
- 输出 `AudioChunk`
- 支持 `stop()` 幂等
- 在异常时提供可诊断错误信息
- 能被 `StreamService` 无感接入
- 补充对应单元测试与集成测试

如果后续准备正式引入多数据源选择能力，建议在配置里增加一个显式字段，例如 `hardware.extra.source_type`，由工厂层根据该字段选择不同的数据源实现，例如 SoapySDR、本地文件回放或 WebRTC 上行输入适配器。

## 注意

当前实现默认不强制鉴权，`POST /api/webrtc/offer` 需要先调用 `/api/stream/start`。运行前请确保 SoapySDR 及对应硬件驱动已正确安装。
