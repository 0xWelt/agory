"""Only committed cash and position changes belong in balance_and_position."""

from agory import Exchange
from agory.swap import INTERVAL
from agory.ws import Subscription

from tests.okx import WS, check_row
from tests.test_swap import SPOT, SYM, Clock, setup, spot, trade


ARG = {'channel': 'balance_and_position'}
CASE = WS['/ws/v5/private channel balance_and_position']


def read(sub: Subscription, ex: Exchange, owner: str = 'a') -> list[dict]:
    rows = []
    for frame in sub.read(ex, owner):
        assert frame['arg'] == dict(ARG, uid=owner)
        (row,) = frame['data']
        assert not check_row(CASE, row)
        assert int(row['pTime']) <= ex.store.clock()
        rows.append(row)
    return rows


def test_cash_only_initial_and_transfer_to_zero() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        sub = Subscription(ARG)
        clock.time += 1
        (initial,) = read(sub, ex)
        assert initial['eventType'] == 'snapshot'
        assert initial['balData'] == [{'ccy': 'USDT', 'cashBal': '10000', 'uTime': '1000'}]
        assert not initial.get('posData')
        ex.credit('b', 'BTC', '10')
        assert not read(sub, ex)
        ex.transfer('a', 'b', 'USDT', '10000')
        (gone,) = read(sub, ex)
        assert gone['eventType'] == 'transferred'
        assert gone['balData'] == [{'ccy': 'USDT', 'cashBal': '0', 'uTime': '1001'}]
        assert not gone.get('posData')
        assert not read(Subscription(ARG), ex)[0].get('balData')


def test_only_executions_move_cash_and_trade_ids_are_local_to_the_event() -> None:
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex, cold=True)
        sub = Subscription(ARG)
        read(sub, ex, 'seller')
        oid = ex.place_order('seller', SPOT, side='sell', price='101', size='3').order_id
        assert not read(sub, ex, 'seller')
        for _ in range(2):
            ex.place_order('buyer', SPOT, side='buy', price='101', size='1')
        ex.cancel_order('seller', oid)
        first, second = read(sub, ex, 'seller')
        for row, t, base, quote in zip(
            [first, second],
            reversed(ex.trades(SPOT)),
            ['99', '98'],
            ['10101', '10202'],
            strict=True,
        ):
            assert row['eventType'] == 'filled'
            assert row['trades'] == [{'instId': SPOT, 'tradeId': t.id}]
            assert {d['ccy']: d['cashBal'] for d in row['balData']} == {'BTC': base, 'USDT': quote}
            assert not row.get('posData')
        assert not read(sub, ex, 'seller')


def test_margin_funding_and_close_report_matching_position_and_previous_fill() -> None:
    clock = Clock(INTERVAL - 1000)
    with Exchange(clock=clock) as ex:
        setup(ex)
        sub = Subscription(ARG)
        read(sub, ex)
        trade(ex)
        opening = ex.trades(SYM)[0].id
        ex.adjust_margin('a', SYM, '1')
        ex.set_leverage('a', SYM, 2, mode='isolated')
        clock.time = INTERVAL
        ex.tick()
        trade(ex, '102', buyer='b', seller='a')
        closing = ex.trades(SYM)[0].id
        events = read(sub, ex)
        assert [r['eventType'] for r in events] == [
            'filled',
            'adjust_margin',
            'set_leverage',
            'funding_fee',
            'filled',
        ]
        assert [r['posData'][0]['tradeId'] for r in events] == [opening] * 4 + [closing]
        assert [r['posData'][0]['pos'] for r in events] == ['1'] * 4 + ['0']
        assert not events[0].get('balData')
        assert events[3]['balData'][0]['cashBal'] == '9999.99'
        assert not events[3].get('trades')
        assert events[-1]['trades'] == [{'instId': SYM, 'tradeId': closing}]
        assert events[-1]['balData'][0]['cashBal'] == '10001.99'
        assert not read(sub, ex)


def test_liquidation_keeps_its_event_type() -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.set_leverage('a', SYM, 10, mode='isolated')
        trade(ex)
        sub = Subscription(ARG)
        (original,) = read(sub, ex)
        ex.place_order('c', SYM, mode='cross', side='buy', size='1', price='80')
        spot(ex, '80')
        spot(ex, '80')
        ex.tick()
        (closed,) = read(sub, ex)
        assert closed['eventType'] == 'liquidation'
        assert closed['posData'][0]['posId'] == original['posData'][0]['posId']
        assert closed['posData'][0]['pos'] == '0'
        assert closed['balData'][0]['cashBal'] == '9990'


def test_combined_channel_drains_over_two_thousand_fills_without_relabeling() -> None:
    with Exchange(clock=Clock()) as ex:
        setup(ex, cold=True)
        sub = Subscription(ARG)
        sub.read(ex, 'seller')
        ex.place_order('seller', SPOT, side='sell', price='10', size='21')
        for _ in range(2001):
            ex.place_order('buyer', SPOT, side='buy', price='10', size='0.01')
        ids = []
        while rows := read(sub, ex, 'seller'):
            assert len(rows) <= 256
            ids.extend(r['trades'][0]['tradeId'] for r in rows)
            assert len(ids) <= 2001
        assert len(ids) == 2001
        assert ids == [t.id for t in reversed(ex.trades(SPOT, limit=2001))]
        (snap,) = read(Subscription(ARG), ex, 'seller')
        assert not snap.get('trades')
        assert {b['ccy']: b['cashBal'] for b in snap['balData']} == {
            'BTC': '79.99',
            'USDT': '10200.1',
        }
