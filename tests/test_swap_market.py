"""Perpetual market data contract and in-process settlement clock."""

from threading import Event
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.market import public_data
from agory.risk import RiskDriver
from agory.server import create_app
from agory.swap import INTERVAL, MAX_AGE

from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade


if TYPE_CHECKING:
    from pathlib import Path

    from agory.models import Receipt

PUB = '/api/v5/public/'
MARKET = '/api/v5/market/'
PARAM = {'instId': SYM, 'instType': 'SWAP'}


def test_swap_http_metadata_and_unpriced_bootstrap(tmp_path: Path) -> None:
    path = tmp_path / 'old.db'
    with Exchange(path) as old:
        old.add_spot(SPOT)
        old.create_account('existing')
    app = create_app(path)
    with TestClient(app) as client:
        ex = app.state.exchange
        assert ex.account('existing')
        (market,) = client.get(PUB + 'instruments', params=PARAM).json()['data']
        assert market['ctType'] == 'linear'
        assert market['ctVal'] == '1'
        assert market['ctValCcy'] == 'BTC'
        assert market['settleCcy'] == 'USDT'
        assert market['instFamily'] == SPOT
        assert (
            client.get(PUB + 'instruments', params={**PARAM, 'instFamily': 'ETH-USDT'}).json()[
                'data'
            ]
            == []
        )
        (mark,) = client.get(PUB + 'mark-price', params=PARAM).json()['data']
        assert mark['markPx'] == ''
        assert mark['valid'] is False
        (idx,) = client.get(MARKET + 'index-tickers', params={'quoteCcy': 'USDT'}).json()['data']
        assert idx['idxPx'] == ''
        assert idx['valid'] is False
        assert client.get(PUB + 'open-interest', params=PARAM).json()['data'][0]['oi'] == '0'
        assert client.get(PUB + 'funding-rate', params=PARAM).json()['data'][0]['fundingRate'] == ''
        assert client.get(MARKET + 'index-tickers').json()['code'] == '51000'
        assert client.get(PUB + 'mark-price', params={'instType': 'SPOT'}).json()['code'] == '51000'
        assert client.get(PUB + 'funding-rate').json()['code'] == '51000'


def test_index_mark_basis_volume_and_history():
    clock = Clock(INTERVAL - 1000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, '102', size='2')
        (row,) = public_data(ex, MARKET + 'ticker', PARAM)
        assert isinstance(row, dict)
        assert row['vol24h'] == row['volCcy24h'] == '2'
        (k,) = public_data(ex, MARKET + 'candles', PARAM)
        assert isinstance(k, list)
        assert k[5:8] == ['2', '2', '204']
        (oi,) = public_data(ex, PUB + 'open-interest', PARAM)
        assert isinstance(oi, dict)
        assert oi['oi'] == oi['oiCcy'] == '2'
        (idx,) = public_data(ex, MARKET + 'index-tickers', {'instId': SPOT})
        assert isinstance(idx, dict)
        assert idx['idxPx'] == idx['high24h'] == idx['low24h'] == '100'
        (mark,) = public_data(ex, PUB + 'mark-price', PARAM)
        assert isinstance(mark, dict)
        assert mark['markPx'] == '100.5'
        (funding,) = public_data(ex, PUB + 'funding-rate', PARAM)
        assert isinstance(funding, dict)
        assert funding['premium'] == '0.005'
        assert funding['fundingRate'] == '0.000725'
        (premium,) = public_data(ex, PUB + 'premium-history', {**PARAM, 'limit': '1'})
        assert isinstance(premium, dict)
        assert premium['premium'] == '0.005'
        clock.time = INTERVAL
        ex.tick()
        for prefix in ('', 'history-'):
            (bar,) = public_data(ex, MARKET + prefix + 'index-candles', {'instId': SPOT})
            assert isinstance(bar, list)
            assert bar[1:] == ['100', '100', '100', '100', '1']
            (bar,) = public_data(ex, MARKET + prefix + 'mark-price-candles', PARAM)
            assert isinstance(bar, list)
            assert bar[1:] == ['100', '100.5', '100', '100.5', '1']
        with pytest.raises(ExchangeError):
            public_data(ex, MARKET + 'mark-price-candles', {**PARAM, 'limit': '101'})
        history = PUB + 'funding-rate-history'
        (payment,) = public_data(ex, history, PARAM)
        assert isinstance(payment, dict)
        assert payment['realizedRate'] == funding['fundingRate']
        assert public_data(ex, history, {**PARAM, 'after': str(INTERVAL)}) == []
        assert public_data(ex, history, {**PARAM, 'before': str(INTERVAL)}) == []
        with pytest.raises(ExchangeError):
            public_data(ex, history, {**PARAM, 'limit': '401'})
        clock.time += MAX_AGE + 1
        (expired,) = public_data(ex, PUB + 'mark-price', PARAM)
        assert isinstance(expired, dict)
        assert expired['markPx'] == ''
        assert expired['valid'] is False


def test_quiet_market_funds_once_and_expires_basis_without_writes():
    clock = Clock(INTERVAL - 1000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex, '102')
        clock.time += 500
        spot(ex)
        driver = RiskDriver(ex)
        driver.step()
        before = ex.store.sequence
        driver.step()
        assert ex.store.sequence == before
        clock.time = INTERVAL
        driver.step()
        assert len(ex.funding_history(SYM)) == 1
        assert ex.funding_entries('a')[0].amount == -ex.funding_entries('b')[0].amount
        before = ex.store.sequence
        clock.time = INTERVAL - 999 + MAX_AGE
        driver.step()
        assert ex.swap_status(SYM).valid
        assert not ex.swap_status(SYM).basis
        assert ex.store.sequence == before


def test_lifespan_runs_funding_without_an_order_and_does_not_repeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    settled = Event()
    tick = Exchange.tick

    def observe(ex: Exchange) -> Receipt:
        result = tick(ex)
        if ex.funding_history(SYM):
            settled.set()
        return result

    monkeypatch.setattr(Exchange, 'tick', observe)
    path = tmp_path / 'swap.db'
    app = create_app(path)
    with TestClient(app):
        ex = app.state.exchange
        due = ex.swap_status(SYM).next_funding_time
        clock = Clock(due - 1000)
        ex.store.clock = clock
        for owner in ('a', 'b', 'seller', 'buyer'):
            ex.create_account(owner)
            ex.credit(owner, 'USDT', '1000')
        ex.credit('seller', 'BTC', '1')
        spot(ex)
        trade(ex)
        clock.time = due
        assert settled.wait(5)
        entries = ex.funding_entries('a')
        assert len(entries) == 1
    with TestClient(app):
        assert app.state.exchange.funding_entries('a') == entries
