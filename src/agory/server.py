"""ASGI entry point for local development."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from agory import __version__


app = FastAPI(title='Agory', version=__version__)


@app.get('/health', include_in_schema=False)
def health() -> dict[str, str]:
    return {'status': 'ok'}


assets = Path(__file__).with_name('static')
if (assets / 'index.html').is_file():
    app.mount('/', StaticFiles(directory=assets, html=True), name='web')
