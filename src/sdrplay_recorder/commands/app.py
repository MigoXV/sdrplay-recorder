"""Application entrypoint."""

from __future__ import annotations

import uvicorn

from sdrplay_recorder.api.routes import create_app
from sdrplay_recorder.settings import ServiceSettings
from fastapi import FastAPI


def build_app() -> FastAPI:
    return create_app(ServiceSettings())


def main() -> int:
    settings = ServiceSettings()
    app = create_app(settings)
    host = settings.host
    port = settings.port
    uvicorn.run(app, host=host, port=port)
    return 0


app = build_app()

if __name__ == "__main__":
    raise SystemExit(main())
