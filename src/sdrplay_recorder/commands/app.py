"""Application entrypoint."""

from __future__ import annotations

import typer
import uvicorn

from fastapi import FastAPI

from sdrplay_recorder.api.routes import create_app
from sdrplay_recorder.settings import ServiceSettings


def build_app() -> FastAPI:
    return create_app(ServiceSettings.from_env())


def main(
    host: str = typer.Option("0.0.0.0", envvar="SDR_PLAY_HOST", show_default=False),
    port: int = typer.Option(8080, envvar="SDR_PLAY_PORT", show_default=False),
    queue_maxsize: int = typer.Option(32, envvar="SDR_PLAY_QUEUE_MAXSIZE", show_default=False),
    backend: str = typer.Option("mock", envvar="SDR_PLAY_BACKEND", show_default=False),
) -> int:
    settings = ServiceSettings(
        host=host,
        port=port,
        queue_maxsize=queue_maxsize,
        backend=backend,
    )
    app = create_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port)
    return 0


app = build_app()

if __name__ == "__main__":
    typer.run(main)
