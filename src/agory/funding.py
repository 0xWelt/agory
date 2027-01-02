"""Internal transfers between separately posted funding and trading wallets."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agory.history import DAY
from agory.ledger import asset_code
from agory.models import Balance, ExchangeError, Movement, fixed, fmt
from agory.swap import CCY, check_collateral


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange

ASSET = '/api/v5/asset/'
BALANCES = ASSET + 'balances'
TRANSFER = ASSET + 'transfer'
STATUS = ASSET + 'transfer-state'
READ = (BALANCES, STATUS)
FUNDING = '6'
TRADING = '18'
CLIENT = re.compile('[A-Za-z0-9]{1,32}')
WINDOW = 14 * DAY


@dataclass(frozen=True, slots=True)
class Transfer:
    id: str
    owner: str
    time: int
    currency: str
    amount: int
    origin: str
    destination: str
    client: str


@dataclass(frozen=True, slots=True)
class TransferClient:
    id: str


def wallet(owner: str) -> str:
    # User names may not contain @ or :. This namespace is never an API principal.
    return '@funding:' + owner


def balances(ex: Exchange, owner: str, ccy: str = '') -> list[dict[str, str]]:
    funding = wallet(owner)
    if ccy:
        currencies = ccy.split(',')
        if len(currencies) > 20:
            raise ExchangeError('51000', 'Parameter ccy error')
        rows = [ex.balance(funding, asset_code(code)) for code in dict.fromkeys(currencies)]
    else:
        rows = ex.store.records(Balance, owner=funding)
    return [
        {
            'ccy': r.currency,
            'bal': fmt(r.total),
            'availBal': fmt(r.available),
            'frozenBal': fmt(r.frozen),
        }
        for r in rows
        if r.total > 0
    ]


def _receipt(t: Transfer) -> dict[str, str]:
    return {
        'transId': t.id,
        'clientId': t.client,
        'ccy': t.currency,
        'from': t.origin,
        'to': t.destination,
        'amt': fmt(t.amount),
    }


def _status(ex: Exchange, owner: str, p: Mapping[str, str]) -> list[dict[str, str]]:
    if p.keys() - {'type', 'transId', 'clientId'} or p.get('type', '0') != '0':
        raise ExchangeError('51000', 'Invalid transfer state parameters')
    trans = p.get('transId', '')
    if not trans:
        client = p.get('clientId', '')
        if not CLIENT.fullmatch(client):
            raise ExchangeError('51000', 'Expected transId or clientId')
        link = ex.store.get(TransferClient, owner + ':' + client)
        if not link:
            return []
        trans = link.id
    if not trans.isascii() or not trans.isdecimal():
        raise ExchangeError('51000', 'Parameter transId error')
    item = ex.store.get(Transfer, trans)
    if not item or item.owner != owner or item.time < ex.store.clock() - WINDOW:
        return []
    return [
        {
            **_receipt(item),
            'type': '0',
            'subAcct': '',
            'instId': '',
            'toInstId': '',
            'state': 'success',
        }
    ]


def query(ex: Exchange, owner: str, path: str, p: Mapping[str, str]) -> list[dict[str, str]]:
    with ex.store.transaction():
        ex.account(owner)
        if path == BALANCES:
            if p.keys() - {'ccy'}:
                raise ExchangeError('51000', 'Invalid balance parameters')
            return balances(ex, owner, p.get('ccy', ''))
        return _status(ex, owner, p)


def _amount(raw: str) -> int:
    value = fixed(raw.removeprefix('-'), zero=True)
    if not value or raw.startswith('-'):
        raise ExchangeError('58114', 'Transfer amount must be greater than 0')
    return value


def _validate(body: object) -> dict[str, str]:
    if not isinstance(body, dict) or body.get('loanTrans', False) is not False:
        raise ExchangeError('51000', 'Invalid transfer parameters')
    fields = {'type', 'ccy', 'amt', 'from', 'to', 'clientId', 'omitPosRisk'}
    p = {k: v for k, v in body.items() if k != 'loanTrans'}
    if p.keys() - fields or not all(isinstance(v, str) for v in p.values()):
        raise ExchangeError('51000', 'Invalid transfer parameters')
    for field in ('ccy', 'amt', 'from', 'to'):
        if not p.get(field):
            raise ExchangeError('50014', f'Parameter {field} can not be empty.')
    if p.get('omitPosRisk', 'false') != 'false' or p.get('type', '0') != '0':
        raise ExchangeError('51000', 'Invalid transfer parameters')
    if 'clientId' in p and not CLIENT.fullmatch(p['clientId']):
        raise ExchangeError('51000', 'Parameter clientId error')
    if p['from'] not in (FUNDING, TRADING) or p['to'] not in (FUNDING, TRADING):
        raise ExchangeError('51000', 'Invalid transfer account')
    if p['from'] == p['to']:
        raise ExchangeError('58123', 'The From parameter cannot be the same as the To parameter.')
    return p


def move(ex: Exchange, owner: str, body: object) -> dict[str, str]:
    p = _validate(body)
    client = p.get('clientId', '')
    ccy = asset_code(p['ccy'])
    units = _amount(p['amt'])
    source = owner if p['from'] == TRADING else wallet(owner)
    target = owner if p['to'] == TRADING else wallet(owner)
    with ex.store.transaction(write=True):
        ex.account(owner)
        key = owner + ':' + client
        if client and ex.store.get(TransferClient, key):
            raise ExchangeError('58404', 'ClientId already exists')
        if units > ex.balance(source, ccy).available:
            raise ExchangeError('58116', 'Transfer exceeds the available amount.')
        if source == owner and ccy == CCY:
            try:
                check_collateral(ex, owner, units, require_mark=True)
            except ExchangeError as error:
                if error.code != '51008':
                    raise
                raise ExchangeError('58121', 'Transfer would put positions at risk') from error
        record = Transfer(
            str(ex.store.sequence + 1),
            owner,
            ex.store.clock(),
            ccy,
            units,
            p['from'],
            p['to'],
            client,
        )
        ex.store.put(record.id, record, owner=owner)
        ex._post(
            'transfer', record.id, [Movement(source, ccy, -units), Movement(target, ccy, units)]
        )
        if client:
            ex.store.put(key, TransferClient(record.id), owner=owner)
        return _receipt(record)
