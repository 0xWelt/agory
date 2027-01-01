import json
from dataclasses import asdict

import pytest
from msgspec import ValidationError

from agory import Exchange
from agory.book import Order
from agory.codec import decoder
from agory.models import Trade, fixed
from agory.rollups import Summary
from agory.swap import Position
from agory.swap_prices import PricePoint


def test_legacy_records_use_dataclass_defaults() -> None:
    pair = 'BTC-USDT'
    old = json.dumps(
        {
            'id': 'o',
            'owner': 'a',
            'symbol': pair,
            'side': 'sell',
            'price': 120,
            'size': 80,
            'priority': 3,
            'created': 1,
            'updated': 2,
        }
    )
    assert decoder(Order).decode(old) == Order('o', 'a', pair, 'sell', 120, 80, 3, 1, 2)
    assert decoder(PricePoint).decode('{"time":1,"price":2}') == PricePoint(1, 2)
    assert decoder(Position) is decoder(Position)


def test_big_signed_units_and_minute_arrays_survive_rebuild() -> None:
    price = fixed('9999999999999999')
    record = Position(
        'trader', 'BTC-USDT-SWAP', 'isolated', 'net', 1, size=-price, funding=-(price + 1)
    )
    payload = json.dumps(asdict(record))
    assert decoder(Position).decode(payload) == record
    trade = Trade('1', 'BTC-USDT', 1, price, price, 'buy')
    with Exchange() as ex:
        with ex.store.transaction(write=True):
            ex.store.put('1', trade, symbol=trade.symbol)
        for _ in range(2):
            assert ex.trades(trade.symbol) == [trade]
            (raw,) = ex.store.db.execute('SELECT data FROM minutes').fetchone()
            row = decoder(Summary).decode(raw)
            assert row == Summary.sample(1, trade)
            assert row.quote > 2**128
            ex.store.rebuild()


def test_stored_integers_cannot_be_rounded_from_floats() -> None:
    with pytest.raises(ValidationError):
        decoder(PricePoint).decode('{"time":1,"price":1.5}')
