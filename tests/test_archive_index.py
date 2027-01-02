"""Historical market data lists and files on the public transport."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, archive_index
from agory.archive import Archive
from agory.archive_index import PATH, Catalog, megabytes
from agory.history import DAY
from agory.market import public_data
from agory.server import create_app
from agory.swap import INTERVAL

from tests.test_archive import START, unpack
from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path
    from typing import BinaryIO


BASE = {
    'module': '1',
    'instType': 'SPOT',
    'dateAggrType': 'daily',
    'begin': str(START + DAY - 1),
    'end': str(START + DAY - 1),
    'instIdList': SPOT,
}
SWAP = {**BASE, 'instType': 'SWAP', 'instFamilyList': SPOT}
del SWAP['instIdList']


def read(web: TestClient, p: dict[str, str]) -> dict[str, Any]:
    res = web.get(PATH, params=p)
    assert res.status_code == 200
    assert res.json()['code'] == '0'
    return res.json()['data'][0]


def test_file_listing_and_read_only_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db = tmp_path / 'test.sqlite'
    clock = Clock(START)
    with Exchange(db, clock=clock) as ex:
        setup(ex)
        trade(ex)
        clock.time += INTERVAL
        spot(ex)
        ex.tick()
        clock.time = START + DAY
        spot(ex)
        (row,) = public_data(ex, PATH, BASE)
        assert isinstance(row, dict)
        assert not row['details']
    app = create_app(db)
    with TestClient(app) as web:
        clock.time = START + DAY * 2 - 1
        app.state.exchange.store.clock = clock
        assert app.state.archive_catalog.ex is not app.state.market_reader
        before = app.state.exchange.store.sequence
        assert read(web, BASE) == {
            'ts': str(clock.time),
            'dateAggrType': 'daily',
            'totalSizeMB': '0',
            'details': [],
        }
        spec = Archive('1', START, False, (SPOT,))
        assert web.get(spec.path).status_code == 404
        clock.time += 1
        (info,) = read(web, BASE | {'ignored': 'x'})['details']
        link = 'http://testserver' + spec.path
        assert info == {
            'dateRangeStart': str(START),
            'dateRangeEnd': str(START),
            'instId': SPOT,
            'instFamily': '',
            'instType': 'SPOT',
            'groupSizeMB': '0',
            'groupDetails': [
                {'dateTs': str(START), 'filename': spec.name + '.zip', 'url': link, 'sizeMB': '0'}
            ],
        }
        response = web.get(link)
        assert response.headers['content-type'] == 'application/zip'
        assert len(unpack(response.content)) == 3
        assert web.get(link).content == response.content
        clock.time += DAY
        both = read(web, BASE | {'end': str(START + DAY)})
        assert [int(item['dateTs']) for item in both['details'][0]['groupDetails']] == [
            START + DAY,
            START,
        ]
        spot_trade = read(web, BASE | {'instIdList': 'ANY'})
        assert spot_trade['details'][0]['instId'] == ''
        assert (
            spot_trade['details'][0]['groupDetails'][0]['filename']
            == 'allspot-trades-2025-09-01.zip'
        )
        assert app.state.exchange.store.sequence == before
        clock.time = START + DAY - 1
        assert web.get(link).status_code == 404
    with TestClient(create_app(db)) as web:
        assert web.get(link).content == response.content
        monkeypatch.setattr(archive_index, 'MAX_CACHED_SIZE', 1)
        data = read(web, SWAP | {'module': '2'})
        group = data['details'][0]
        assert group['instFamily'] == SPOT
        assert group['instId'] == ''
        day = web.get(group['groupDetails'][0]['url'])
        assert len(unpack(day.content)) == 1441
        assert data['totalSizeMB'] == megabytes(len(day.content))
        assert not read(web, SWAP | {'module': '3'})['details']
        for query in [{'instFamilyList': 'ANY'}, {'dateAggrType': 'monthly'}]:
            names = read(web, SWAP | {'module': '3'} | query)['details']
            payload = web.get(names[0]['groupDetails'][0]['url']).content
            assert unpack(payload)[1] == f'{SYM},0.0001,{START + INTERVAL}'


def test_snapshot_invalidation_after_late_execution():
    clock = Clock(START)
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        catalog = Catalog(ex)
        spec = Archive('1', START, False, (SPOT,))
        assert not catalog.download(spec.path)
        clock.time += DAY * 2
        assert not catalog.listing(BASE)['details']
        clock.time = START
        spot(ex)
        clock.time += DAY * 2
        assert catalog.listing(BASE)['details']
        cached = catalog.download(spec.path)
        assert isinstance(cached, bytes)
        assert len(unpack(cached)) == 2
        spot(ex)
        assert catalog.download(spec.path) == cached
        clock.time = START + 1
        spot(ex)
        clock.time += DAY * 2
        assert catalog.download(spec.path) != cached


@pytest.mark.parametrize(
    ('changes', 'status', 'code'),
    [
        ({'instType': 'MARGIN'}, 400, '51000'),
        ({'module': ''}, 400, '50014'),
        ({'module': '9'}, 400, '51000'),
        ({'module': '3'}, 400, '50016'),
        ({'module': '6', 'dateAggrType': 'monthly'}, 400, '50016'),
        ({'module': '11', 'dateAggrType': 'monthly'}, 400, '50016'),
        ({'dateAggrType': 'weekly'}, 400, '51000'),
        ({'begin': 'bad'}, 400, '51000'),
        ({'end': '9' * 15}, 400, '51000'),
        ({'begin': str(START - 9 * DAY - 1)}, 400, '50076'),
        ({'dateAggrType': 'monthly', 'begin': '0'}, 400, '50077'),
        ({'instIdList': 'A,B,C,D,E,F'}, 200, '50025'),
    ],
)
def test_public_history_errors(changes: dict[str, str], status: int, code: str):
    with TestClient(create_app()) as web:
        res = web.get(PATH, params=BASE | changes)
        assert res.status_code == status
        assert res.json()['code'] == code
        assert res.json()['data'] == []


def test_public_history_rejections_and_ip_limits():
    app = create_app()
    with TestClient(app) as web:
        clock = Clock()
        app.state.limits.clock = clock
        for extra in [
            {'instIdList': 'ANY', 'dateAggrType': 'monthly'},
            {'end': str(START - 1)},
            {'instIdList': 'missing'},
            {'module': '4'},
            {'module': '11'},
        ]:
            assert not read(web, BASE | extra)['details']
        assert web.get(PATH, params=BASE).json()['code'] == '50011'
        clock.time += 2000
        assert not read(web, BASE | {'begin': str(START - 9 * DAY)})['details']
        assert web.get(PATH + '?module=1&module=1').json()['code'] == '51000'


def test_download_path_never_looks_up_external_files():
    with TestClient(create_app()) as web:
        path = Archive('1', START, False, (SPOT,)).path
        for value in [
            path,
            path.replace('20250901', '20250230'),
            path.replace('trades/', 'rates/'),
            path.replace('trades/', 'swaprates/'),
            path.replace('20250901', '99991231'),
            path.replace('09-01', '09-02'),
            path.replace(SPOT, 'BTC-SWAP'),
            path.replace('.zip', '.csv'),
            path.replace(SPOT, '%2e%2e%2Fother'),
        ]:
            assert web.get(value).status_code == 404
    assert megabytes(10485760) == '10'
    assert megabytes(44244) == '0.04'


def test_file_compression_does_not_hold_the_writer_or_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db = tmp_path / 'concurrent.db'
    with Exchange(db, clock=Clock(START)) as ex:
        setup(ex)
    entered, release = Event(), Event()
    original = Archive.write

    def blocked(spec: Archive, ex: Exchange, dest: BinaryIO) -> int:
        entered.set()
        assert release.wait(6)
        return original(spec, ex, dest)

    monkeypatch.setattr(Archive, 'write', blocked)
    app = create_app(db)
    with TestClient(app) as web, ThreadPoolExecutor(max_workers=2) as pool:
        listing = pool.submit(read, web, BASE)
        try:
            assert entered.wait(3)
            pool.submit(spot, app.state.exchange, '101').result(timeout=3)
            ticker = pool.submit(web.get, '/api/v5/market/ticker?instId=BTC-USDT').result(timeout=3)
            assert ticker.json()['data'][0]['last'] == '101'
        finally:
            release.set()
        link = listing.result(timeout=3)['details'][0]['groupDetails'][0]['url']
        assert len(unpack(web.get(link).content)) == 2
