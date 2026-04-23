"""FastAPI routes for the SDR recorder service."""

from __future__ import annotations

from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version

from fastapi import APIRouter, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse

from sdrplay_recorder.hardware import (
    SoapySdrPlayBackend,
    SdrHardwareError,
)
from sdrplay_recorder.models import (
    ConfigUpdateRequest,
    OfferRequest,
    OfferResponse,
    SessionState,
    StreamConfig,
    StreamResponse,
    StreamStartRequest,
    SessionStatus,
    VersionInfo,
)
from sdrplay_recorder.settings import ServiceSettings
from sdrplay_recorder.streaming import StreamService


def _error_detail(exc: BaseException) -> str:
    detail = str(exc).strip()
    if detail:
        return detail
    return f"{type(exc).__name__}: {repr(exc)}"


def build_service_factory(settings: ServiceSettings) -> StreamService:
    def create_soapy() -> SoapySdrPlayBackend:
        if SoapySdrPlayBackend is None:
            raise RuntimeError("SoapySDR dependency not installed.")
        return SoapySdrPlayBackend()

    def factory() -> SoapySdrPlayBackend:
        return create_soapy()

    return StreamService(factory, StreamConfig(), queue_maxsize=settings.queue_maxsize)


def create_app(
    settings: ServiceSettings | None = None,
    service_override: StreamService | None = None,
) -> FastAPI:
    settings = settings or ServiceSettings()
    service = service_override or build_service_factory(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            await service.stop()

    app = FastAPI(title="SDRPlay Recorder", lifespan=lifespan, version="0.1.0")
    router = APIRouter(prefix="/api")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/version", response_model=VersionInfo)
    async def version_info() -> VersionInfo:
        try:
            app_version = version("sdrplay-recorder")
        except PackageNotFoundError:
            app_version = "0.0.0-dev"
        return VersionInfo(name="sdrplay-recorder", version=app_version)

    @router.get("/config", response_model=StreamConfig)
    async def get_config() -> StreamConfig:
        return service.config

    @router.post("/config", response_model=StreamConfig)
    async def set_config(payload: StreamConfig) -> StreamConfig:
        if (await service.status()).running:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Config update not allowed while stream is running",
            )
        service.replace_config(payload)
        return payload

    @router.patch("/config", response_model=StreamConfig)
    async def patch_config(payload: ConfigUpdateRequest) -> StreamConfig:
        if (await service.status()).running:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Config patch not allowed while stream is running",
            )
        return service.apply_patch(payload.config)

    @router.post("/stream/start", response_model=StreamResponse)
    async def start_stream(payload: StreamStartRequest) -> StreamResponse:
        try:
            await service.start(payload.config)
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=_error_detail(exc),
            ) from exc
        return StreamResponse(status="running", message="stream started")

    @router.post("/stream/stop", response_model=StreamResponse)
    async def stop_stream() -> StreamResponse:
        await service.stop()
        return StreamResponse(status="stopped", message="stream stopped")

    @router.get("/stream/status", response_model=SessionStatus)
    async def stream_status() -> SessionStatus:
        return await service.status()

    @router.post("/webrtc/offer", response_model=OfferResponse)
    async def webrtc_offer(payload: OfferRequest) -> OfferResponse:
        if (await service.status()).state != SessionState.RUNNING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Stream not running. Call /api/stream/start first.",
            )
        try:
            return await service.create_webrtc_answer(
                session_id=payload.session_id,
                sdp=payload.sdp,
                type=payload.type,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_error_detail(exc),
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=_error_detail(exc),
            ) from exc

    @app.exception_handler(RuntimeError)
    async def handle_runtime_error(_: Request, exc: RuntimeError):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": _error_detail(exc)},
        )

    @app.exception_handler(SdrHardwareError)
    async def handle_hardware_error(_: Request, exc: SdrHardwareError):
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": _error_detail(exc)},
        )

    app.include_router(router)
    return app
