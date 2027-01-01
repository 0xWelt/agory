"""Account history visibility, immutable cursors and UTC calendar cutoffs."""

from datetime import UTC, datetime

import pytest

from agory import Exchange, ExchangeError
from agory.bars import DAY
from agory.trading import ACCOUNT, TRADE, private_data

from tests.test_swap import SPOT, SYM, Clock, setup, trade


def millis(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, 12, 0, tzinfo=UTC).timestamp() * 1000) + 123


@pytest.mark.parametrize(
    ('path', 'days'),
    [
        (TRADE + 'orders-history', 7),
        (TRADE + 'fills', 3),
        (ACCOUNT + 'bills', 7),
        (TRADE + 'orders-history-archive', 0),
        (TRADE + 'fills-history', 0),
        (ACCOUNT + 'bills-archive', 0),
        (ACCOUNT + 'positions-history', 0),
    ],
)
def test_visibility_at_ms_boundaries_preserves_journal(path: str, days: int) -> None:
    start = millis(2026, 10, 1)
    clock = Clock(start)
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        trade(ex, buyer='b', seller='a')
        seq = ex.store.sequence
        params = {'instType': 'SWAP'}
        if 'bills' in path:
            params['type'] = '2'
        deadline = start + days * DAY if days else millis(2027, 1, 1)
        for offset in (-1, 0, 1):
            clock.time = deadline + offset
            assert bool(private_data(ex, 'a', path, params)) is (offset <= 0)
        clock.time = start + 120 * DAY
        assert private_data(ex, 'a', path, params) == []
        assert ex.store.sequence == seq
        assert len(ex.trades(SYM)) == len(ex.fills('a')) == 2
        assert ex.bills('a')
        assert ex.position_history('a')


def test_old_orders_are_visible_by_completion_but_filtered_by_creation() -> None:
    clock = Clock(millis(2026, 9, 1))
    with Exchange(clock=clock) as ex:
        setup(ex)
        created = str(clock.time)
        old = ex.place_order('seller', SPOT, side='sell', size='10', price='100').order_id
        empty = ex.place_order('seller', SPOT, side='sell', size='1', price='105').order_id
        clock.time += 100 * DAY
        ex.place_order('buyer', SPOT, side='buy', size='4', price='100')
        ex.cancel_order('seller', old)
        ex.cancel_order('seller', empty)

        def history(**extra: str) -> list[str]:
            return [
                o['ordId']
                for o in private_data(
                    ex, 'seller', TRADE + 'orders-history', {'instType': 'SPOT', **extra}
                )
            ]

        assert history(begin=created, end=created) == [empty, old]
        assert history(begin=str(int(created) + 1)) == []
        clock.time += 7200000
        assert history() == [empty, old]
        clock.time += 1
        assert history() == [old]
        clock.time += 7 * DAY
        assert history() == []
        archived = private_data(
            ex, 'seller', TRADE + 'orders-history-archive', {'instType': 'SPOT'}
        )
        assert old in [r['ordId'] for r in archived]


def test_adjacent_windows_and_timestamp_ties() -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        # Identical timestamps require exclusive ID cursors, never timestamp arithmetic.
        for _ in range(10):
            ex.place_order('seller', SPOT, side='sell', size='1', price='100')
            ex.place_order('buyer', SPOT, side='buy', size='1', price='100')
        for path, field in [
            (TRADE + 'orders-history', 'ordId'),
            (TRADE + 'fills', 'billId'),
            (ACCOUNT + 'bills', 'billId'),
        ]:

            def page(path: str = path, field: str = field, **extra: str) -> list[str]:
                return [
                    r[field] for r in private_data(ex, 'buyer', path, {'instType': 'SPOT', **extra})
                ]

            ids = page()
            assert len(set(ids)) >= 10
            assert page(limit='3', before=ids[6]) == ids[3:6]
            assert page(limit='3', after=ids[1], before=ids[8]) == ids[2:5]
            assert page(begin='1000', end='1000') == ids
            assert page(begin='1001') == []
            assert page(begin='1000', limit='3') == (ids[:3] if 'fills' in path else ids[-3:])
            assert page(limit='3') + page(after=ids[2]) == ids


def test_per_endpoint_query_filters() -> None:
    with Exchange() as ex:
        setup(ex)
        for name in ('orders-history', 'orders-history-archive', 'fills-history'):
            with pytest.raises(ExchangeError):
                private_data(ex, 'a', TRADE + name, {})
        for path, key in [
            (TRADE + 'orders-pending', 'begin'),
            (TRADE + 'fills', 'uly'),
            (ACCOUNT + 'bills', 'instFamily'),
        ]:
            with pytest.raises(ExchangeError):
                private_data(ex, 'a', path, {key: '1'})
        trade(ex)
        trade(ex, buyer='b', seller='a')
        fills = private_data(ex, 'a', TRADE + 'fills', {'subType': '5'})
        assert len(fills) == 1
        bills = private_data(
            ex, 'a', ACCOUNT + 'bills', {'ctType': 'linear', 'mgnMode': 'isolated', 'subType': '5'}
        )
        assert len(bills) == 1
        assert bills[0]['tradeId'] == fills[0]['tradeId']
        assert bills[0]['notes'] == ''
        assert 'posSide' not in bills[0]
        all_rows = private_data(ex, 'a', ACCOUNT + 'bills', {})
        assert {r['type'] for r in all_rows} == {'1', '2'}
        assert [r['subType'] for r in all_rows if r['type'] == '1'] == ['11']
        assert len(ex.bills('a')) > len(all_rows)


def test_calendar_month_clamp_and_tied_closures() -> None:
    from agory.history import months_ago

    assert months_ago(millis(2024, 5, 31)) == millis(2024, 2, 29)
    assert months_ago(millis(2025, 5, 31)) == millis(2025, 2, 28)
    assert months_ago(millis(2027, 1, 1)) == millis(2026, 10, 1)
    clock = Clock(millis(2027, 1, 1))
    with Exchange(clock=clock) as ex:
        setup(ex)
        for _ in range(2):
            trade(ex)
            trade(ex, buyer='b', seller='a')
        path = ACCOUNT + 'positions-history'
        rows = private_data(ex, 'a', path, {'limit': '1'})
        assert len(rows) == 2
        assert len({r['posId'] for r in rows}) == 1
        assert not private_data(ex, 'a', path, {'after': rows[-1]['uTime']})


def test_margin_changes_and_transfers_remain_distinct_from_holds() -> None:
    with Exchange() as ex:
        setup(ex)
        trade(ex)
        ex.adjust_margin('a', SYM, '10')
        ex.adjust_margin('a', SYM, '10', add=False)
        ex.transfer('a', 'b', 'USDT', '1')
        bills = private_data(ex, 'a', ACCOUNT + 'bills', {'type': '6'})
        assert [(b['subType'], b['posBalChg']) for b in bills] == [('161', '-10'), ('160', '10')]
        assert private_data(ex, 'a', ACCOUNT + 'bills', {'type': '1'})[0]['subType'] == '12'
        assert private_data(ex, 'b', ACCOUNT + 'bills', {'type': '1'})[0]['subType'] == '11'
