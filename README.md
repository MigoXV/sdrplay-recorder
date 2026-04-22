# sdrplay-recorder

SDRplay 音频推流服务（FastAPI + WebRTC），采用可热插拔硬件适配层，默认走 Mock 后端，支持通过 RESTful API 配置 SDR 参数与 WebRTC 会话。

## 运行

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
uvicorn src.sdrplay_recorder.commands.app:app --host 0.0.0.0 --port 8080
```

也可以用脚本入口：

```bash
sdrplay-recorder
```

## 配置

- `SDR_PLAY_HOST`: 服务监听地址，默认 `0.0.0.0`
- `SDR_PLAY_PORT`: 服务端口，默认 `8080`
- `SDR_PLAY_QUEUE_MAXSIZE`: 音频队列长度，默认 `32`
- `SDR_PLAY_BACKEND`: `mock`（默认）或 `soapy`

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

## 注意

当前实现默认不强制鉴权，`POST /api/webrtc/offer` 需要先调用 `/api/stream/start`。
