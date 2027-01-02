from typing import TYPE_CHECKING

from fastapi.testclient import TestClient

from agory import server
from agory.server import app


if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_health() -> None:
    with TestClient(app) as client:
        response = client.get('/health')
        assert response.status_code == 200
        assert response.json() == {'status': 'ok'}


def test_only_demo_root_enables_self_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, '__file__', str(tmp_path / 'server.py'))
    assets = tmp_path / 'static'
    assets.mkdir()
    (assets / 'index.html').write_text(
        '<html><body><div id="root"></div></body></html>', encoding='utf-8'
    )
    for enabled in (False, True):
        with TestClient(server.create_app(demo_adjustments=enabled)) as web:
            for path in ('/', '/index.html', '/admin', '/keys'):
                response = web.get(path)
                assert response.status_code == 200
                assert ('data-demo-adjustments' in response.text) == (
                    enabled and path in ('/', '/index.html')
                )
                assert '/' not in web.get('/openapi.json').json()['paths']
