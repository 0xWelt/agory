"""The trading application can discover the subtypes emitted by its own ledger."""

import pytest
from fastapi.testclient import TestClient

from agory import Exchange, ExchangeError
from agory.server import create_app
from agory.trading import ACCOUNT, private_data

from tests.test_limits import get
from tests.test_swap import SYM, Clock, setup, spot, trade


PATH = ACCOUNT + 'subtypes'


def test_signed_read_only_catalog_and_csv_selection():
    app = create_app()
    with TestClient(app) as web:
        ex = app.state.exchange
        ex.create_account('a')
        key = app.state.identity.new_key('a', 'report', trade=False)
        assert web.get(PATH).json()['code'] != '0'
        before = ex.store.sequence
        result = get(web, key, PATH + '?type=1,8')
        assert result['code'] == '0'
        assert result['data'] == [
            {
                'type': '1',
                'typeDesc': 'Transfer',
                'subTypeDetails': [
                    {'subType': '11', 'subTypeDesc': 'Transfer in'},
                    {'subType': '12', 'subTypeDesc': 'Transfer out'},
                ],
            },
            {
                'type': '8',
                'typeDesc': 'Funding fee',
                'subTypeDetails': [
                    {'subType': '173', 'subTypeDesc': 'Funding fee expense'},
                    {'subType': '174', 'subTypeDesc': 'Funding fee income'},
                ],
            },
        ]
        assert ex.store.sequence == before


def test_all_reported_bills_and_archive_rows_resolve_to_one_local_mapping():
    clock = Clock()
    with Exchange(clock=clock) as ex:
        setup(ex)
        trade(ex)
        ex.adjust_margin('a', SYM, '1')
        ex.adjust_margin('a', SYM, '1', add=False)
        ex.transfer('a', 'b', 'USDT', '5')
        clock.time = ex.swap_status(SYM).next_funding_time
        spot(ex)
        ex.tick()
        trade(ex, seller='a', buyer='b')
        rows = private_data(ex, 'a', PATH, {})
        assert {r['type'] for r in rows} == {'1', '2', '5', '6', '8', '32'}
        all_pairs = [(r['type'], d['subType']) for r in rows for d in r['subTypeDetails']]
        assert len(all_pairs) == len(set(all_pairs)) == 20
        seen = set()
        for suffix in ('bills', 'bills-archive'):
            for actor in ('a', 'b', 'buyer', 'seller'):
                bills = private_data(ex, actor, ACCOUNT + suffix, {})
                assert bills
                seen.update((b['type'], b['subType']) for b in bills)
        assert seen == {pair for pair in all_pairs if pair[0] not in ('5', '32')}
        rows[0]['subTypeDetails'].clear()
        assert private_data(ex, 'a', PATH, {'type': '1'})[0]['subTypeDetails']


@pytest.mark.parametrize(
    'params', [{'type': '1,'}, {'type': ' '}, {'type': 'bad'}, {'subType': '12'}]
)
def test_unsupported_parameters(params: dict[str, str]):
    with Exchange() as ex:
        ex.create_account('a')
        with pytest.raises(ExchangeError) as err:
            private_data(ex, 'a', PATH, params)
        assert err.value.code == '51000'


@pytest.mark.parametrize(
    ('owner', 'side', 'price', 'partial', 'full'),
    [('a', 'buy', '80', '100', '104'), ('b', 'sell', '120', '101', '105')],
)
def test_liquidation_bills_are_distinct_from_regular_fills(
    owner: str, side: str, price: str, partial: str, full: str
):
    with Exchange(clock=Clock()) as ex:
        setup(ex)
        ex.set_leverage(owner, SYM, 10, mode='isolated')
        trade(ex)
        ex.place_order('c', SYM, mode='cross', side=side, price=price, size='0.4')
        spot(ex, price)
        spot(ex, price)
        spot(ex, price)
        ex.tick()
        ex.place_order('c', SYM, mode='cross', side=side, price=price, size='0.6')
        ex.tick()
        labels = private_data(ex, owner, PATH, {'type': '5'})[0]['subTypeDetails']
        data = private_data(ex, owner, ACCOUNT + 'bills', {'type': '5'})
        assert [r['subType'] for r in data] == [full, partial]
        assert {r['subType'] for r in data} <= {s['subType'] for s in labels}
