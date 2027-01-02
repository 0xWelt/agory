"""Authorized simulated-account balance adjustments with per-user UTC day quotas."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agory.history import DAY
from agory.ledger import ISSUER
from agory.models import UNIT, ExchangeError, Movement, fixed, fmt
from agory.swap import CCY, check_collateral


if TYPE_CHECKING:
    from typing import Any

    from agory.exchange import Exchange


PATH = '/api/v5/account/demo-adjust-balance'
HEADER = 'x-simulated-trading'
CAPS = {'BTC': 1, 'ETH': 1, 'USDT': 5000, 'OKB': 100}
DAILY = 3


@dataclass(frozen=True, slots=True)
class DemoQuota:
    count: int


def _invalid(name: str) -> ExchangeError:
    return ExchangeError('51000', f'Parameter {name} error')


def _parse(body: object) -> tuple[bool, dict[str, int]]:
    if not isinstance(body, dict) or body.keys() - {'type', 'adjustments'}:
        raise _invalid('adjustments')
    for field in ('type', 'adjustments'):
        if field not in body or body[field] in (None, ''):
            raise ExchangeError('50014', f'Parameter {field} can not be empty.')
    if body['type'] not in ('increase', 'reduce'):
        raise _invalid('type')
    adding = body['type'] == 'increase'
    entries = body['adjustments']
    if not isinstance(entries, list) or not 1 <= len(entries) <= len(CAPS):
        raise _invalid('adjustments')
    amounts = {}
    for item in entries:
        if not isinstance(item, dict) or item.keys() - {'ccy', 'amt'}:
            raise _invalid('adjustments')
        ccy = item.get('ccy')
        if not isinstance(ccy, str) or ccy not in CAPS or ccy in amounts:
            raise _invalid('ccy')
        raw = item.get('amt')
        if not isinstance(raw, str) or len(raw.partition('.')[2]) > 8:
            raise _invalid('amt')
        try:
            units = fixed(raw, zero=True)
        except ExchangeError as exc:
            raise _invalid('amt') from exc
        if adding and units > CAPS[ccy] * UNIT:
            raise _invalid('amt')
        amounts[ccy] = units
    return adding, amounts


def _check(ex: Exchange, owner: str, ccy: str, units: int) -> None:
    bal = ex.balance(owner, ccy)
    if units > bal.total:
        raise ExchangeError(
            '59692', f'Insufficient {ccy} balance. Balance cannot go below zero after operation.'
        )
    if units > bal.available:
        raise _held(ccy)
    if units and ccy == CCY:
        try:
            check_collateral(ex, owner, units, require_mark=True)
        except ExchangeError as exc:
            raise _held(ccy) from exc


def _held(ccy: str) -> ExchangeError:
    return ExchangeError(
        '59693',
        f'{ccy} transferable balance insufficient. Some funds are occupied by open orders or positions. Please cancel orders or close positions and try again.',
    )


def adjust(ex: Exchange, owner: str, body: object) -> dict[str, Any]:
    adding, amounts = _parse(body)
    store = ex.store
    with store.transaction(write=True):
        ex.account(owner)
        key = f'{owner}:{store.clock() // DAY}'
        quota = store.get(DemoQuota, key) or DemoQuota(0)
        if adding and quota.count >= DAILY:
            raise ExchangeError(
                '59691',
                f'Daily increase limit reached {DAILY}. Please retry after UTC 0:00 or reset your demo account.',
            )
        postings = []
        for ccy, units in amounts.items():
            if not adding:
                _check(ex, owner, ccy, units)
            delta = units if adding else -units
            postings.extend([Movement(ISSUER, ccy, -delta), Movement(owner, ccy, delta)])
        # Preserve the internal audit trail without assigning a speculative bill subtype.
        ex._post('demo_adjust', str(store.sequence + 1), postings)
        if adding:
            quota = DemoQuota(quota.count + 1)
            store.put(key, quota, owner=owner)
        return {
            'remainCnt': str(DAILY - quota.count),
            'totalCnt': str(DAILY),
            'details': [
                {'ccy': ccy, 'amt': fmt(units), 'bal': fmt(ex.balance(owner, ccy).total)}
                for ccy, units in amounts.items()
            ],
        }
