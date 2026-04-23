"""Application entrypoint."""

from __future__ import annotations

import typer
import uvicorn

from sdrplay_recorder.api.routes import create_app
from sdrplay_recorder.settings import ServiceSettings

app = typer.Typer()


@app.command()
def sdplay_webrtc(
    host: str = typer.Option("0.0.0.0", envvar="SDR_PLAY_HOST", show_default=False),
    port: int = typer.Option(28901, envvar="SDR_PLAY_PORT", show_default=False),
    queue_maxsize: int = typer.Option(
        32, envvar="SDR_PLAY_QUEUE_MAXSIZE", show_default=False
    ),
):
    settings = ServiceSettings(
        host=host,
        port=port,
        queue_maxsize=queue_maxsize,
    )
    app = create_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port)


def main():
    app()


if __name__ == "__main__":
    app()
