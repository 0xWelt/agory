"""ASGI entry point for local development."""

from fastapi import FastAPI

from agory import __version__


app = FastAPI(title='Agory', version=__version__)


@app.get('/health', include_in_schema=False)
def health() -> dict[str, str]:
    return {'status': 'ok'}
