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

## WebRTC 数据平面规范

这里只定义 WebRTC 相关的数据平面约束，不包含控制平面内容。像会话创建、状态管理、配置下发、`offer/answer` 交换、ICE 协商、鉴权这些都不在本节范围内。

### 1. 范围

本节只关心媒体数据在系统中的流动方式：

- 上游数据源产出音频。
- 系统内部统一处理为标准 PCM。
- WebRTC 作为音频承载通道对外发送，或在未来作为音频输入通道接入。

### 2. 数据平面边界

WebRTC 在本项目里应被视为媒体传输层，而不是业务控制层。

- WebRTC 数据平面只负责承载实时音频帧。
- 上游数据源负责产生可播放或可转发的音频内容。
- 系统内部流服务负责缓冲、排队、重采样和媒体分发。
- 控制逻辑不应侵入音频处理主链路。

### 3. 统一音频数据格式

无论底层数据来自 SDR、远端媒体流还是未来的 WebRTC 上行，进入系统内部后都应统一为标准 PCM 音频块。当前仓库中的 `AudioChunk` 可以视为这一约束在 Python 里的参考映射。

建议统一语义如下：

- `data`: 原始 `PCM int16 little-endian` 字节流。
- `sample_rate`: 当前音频块采样率，单位 Hz。
- `channels`: 声道数，建议优先支持 `1` 或 `2`。

约束如下：

- 单个音频块必须只包含线性 PCM，不包含 Opus、AAC、G.711 等压缩数据。
- 如果输入侧拿到的是编码音频，必须先解码，再进入系统内部处理链路。
- 音频块需要保持时间顺序，不能乱序交付。
- 音频块大小可以实现相关，但行为应稳定，避免极端抖动。

### 4. WebRTC 输出约束

当前仓库中的 WebRTC 主要承担音频下发职责。对 WebRTC 输出链路，建议遵守以下数据平面约束：

- 输入给 WebRTC 轨道的数据必须已经是连续、可播放的 PCM 音频。
- 如果源采样率与发送目标采样率不一致，应在进入 WebRTC 编码前完成重采样。
- 输出声道数应与内部约定一致，避免在链路中途频繁切换单声道和双声道。
- 数据平面应优先保证连续性，其次再考虑瞬时延迟最优。
- 当缓冲区满时，应采用明确且稳定的丢帧策略，避免阻塞整个媒体链路。

### 5. WebRTC 输入约束

如果后续引入 WebRTC 作为输入型数据源，本项目建议仍然只在数据平面层面对接媒体内容：

- WebRTC 输入侧负责接收远端音频轨。
- 编码音频在输入适配层完成解码。
- 解码后的音频统一转成标准 PCM 音频块。
- 之后再进入现有缓冲、重采样、录制或再次分发链路。

也就是说，未来的 WebRTC 输入适配层对系统内部暴露的仍然应是“连续的 PCM 音频流”，而不是 SDP、PeerConnection 或其他控制平面对象。

### 6. 职责划分

为了避免控制平面和数据平面耦合，建议把 WebRTC 相关实现拆成两类职责：

- 媒体输入/输出适配层：只处理音频帧接收、解码、编码和发送。
- 流服务层：只处理统一 PCM、排队、重采样、缓冲和分发。

这样的划分有两个好处：

- 后续替换底层传输协议时，不需要重写内部音频处理链路。
- 后续接入新的数据源时，只需要完成“转成统一 PCM”这一件事。

### 7. 实现建议

后续不管数据源服务使用什么语言实现，只要满足下面这条核心约束，就能接入现有 WebRTC 数据平面：

- 对系统内部输出稳定、有序、可持续消费的 PCM 音频流。

这也是当前 `StreamService` 和 WebRTC 音频轨之间最关键的契约。

## 注意

当前实现默认不强制鉴权，`POST /api/webrtc/offer` 需要先调用 `/api/stream/start`。运行前请确保 SoapySDR 及对应硬件驱动已正确安装。
