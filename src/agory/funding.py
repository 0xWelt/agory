"""Settle wallet transfers within a single master account group."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agory import subaccounts
from agory.history import DAY
from agory.ledger import asset_code
from agory.models import Account, Balance, ExchangeError, Movement, SubAccount, fixed, fmt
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
KINDS = ('0', '1', '2', '3', '4')
SIBLINGS = ASSET + 'subaccount/transfer'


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
    kind: str = '0'
    member: str = ''
    sender: str = ''


@dataclass(frozen=True, slots=True)
class MemberBill:
    id: str
    member: str
    time: int
    direction: str
    currency: str
    amount: int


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
    if p.keys() - {'type', 'transId', 'clientId'} or p.get('type', '0') not in KINDS:
        raise ExchangeError('51000', 'Invalid transfer state parameters')
    if p.get('type') == '4' and not ex.account(owner).master:
        raise ExchangeError('58127', 'Unsupported master account transfer type')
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
    if (
        not item
        or item.owner != owner
        or item.kind != p.get('type', '0')
        or item.time < ex.store.clock() - WINDOW
    ):
        return []
    return [
        {
            **_receipt(item),
            'type': item.kind,
            'subAcct': item.member,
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
    fields = {'type', 'ccy', 'amt', 'from', 'to', 'clientId', 'omitPosRisk', 'subAcct'}
    p = {k: v for k, v in body.items() if k != 'loanTrans'}
    if p.keys() - fields or not all(isinstance(v, str) for v in p.values()):
        raise ExchangeError('51000', 'Invalid transfer parameters')
    for field in ('ccy', 'amt', 'from', 'to'):
        if not p.get(field):
            raise ExchangeError('50014', f'Parameter {field} can not be empty.')
    if p.get('omitPosRisk', 'false') != 'false' or p.get('type', '0') not in KINDS:
        raise ExchangeError('51000', 'Invalid transfer parameters')
    if 'clientId' in p and not CLIENT.fullmatch(p['clientId']):
        raise ExchangeError('51000', 'Parameter clientId error')
    if p['from'] not in (FUNDING, TRADING) or p['to'] not in (FUNDING, TRADING):
        raise ExchangeError('51000', 'Invalid transfer account')
    if p.get('type', '0') == '0' and 'subAcct' in p:
        raise ExchangeError('51000', 'Invalid transfer account')
    if p.get('type', '0') == '0' and p['from'] == p['to']:
        raise ExchangeError('58123', 'The From parameter cannot be the same as the To parameter.')
    return p


def _parties(ex: Exchange, owner: str, p: dict[str, str]) -> tuple[str, str]:
    account = ex.account(owner)
    kind = p.get('type', '0')
    if kind == '0':
        return owner, owner
    if account.master and kind in ('1', '2'):
        raise ExchangeError('58128', 'Unsupported sub-account transfer type')
    if not account.master and kind in ('3', '4'):
        raise ExchangeError('58127', 'Unsupported master account transfer type')
    if kind == '3':
        if 'subAcct' in p:
            raise ExchangeError('58129', 'subAcct does not match transfer type')
        return owner, account.master
    name = p.get('subAcct', '')
    if not name:
        raise ExchangeError('50014', 'Parameter subAcct can not be empty.')
    if kind == '4':
        return _siblings(ex, account.master, owner, name, direct=True)
    member = ex.store.get(Account, name)
    if not member or member.master != owner:
        raise ExchangeError('58115', 'Sub-account does not exist.')
    ex.account(name)
    return (owner, name) if kind == '1' else (name, owner)


def _siblings(
    ex: Exchange, master: str, source: str, target: str, *, direct: bool
) -> tuple[str, str]:
    if source == target:
        raise ExchangeError('59507', 'Expected different sub-accounts under one master')
    for name in (source, target):
        account = ex.store.get(Account, name)
        if not account or account.master != master:
            raise ExchangeError('59507', 'Expected different sub-accounts under one master')
        ex.account(name)
    if direct:
        link = ex.store.get(SubAccount, source)
        if not link or not link.transfer_out:
            raise ExchangeError(
                '58119',
                f'{source} Sub-account has no permission to transfer out, please set first.',
            )
    return source, target


def _debit(ex: Exchange, source: str, ccy: str, units: int) -> None:
    if units > ex.balance(source, ccy).available:
        raise ExchangeError('58116', 'Transfer exceeds the available amount.')
    if ccy != CCY or source.startswith('@'):
        return
    try:
        check_collateral(ex, source, units, require_mark=True)
    except ExchangeError as error:
        if error.code != '51008':
            raise
        raise ExchangeError('58121', 'Transfer would put positions at risk') from error


def _index_bill(ex: Exchange, t: Transfer, source: str, target: str, master: str) -> None:
    # The master's ledger leg supplies the public bill ID. Never infer it from event offsets.
    outbound = t.kind == '1'
    bill = ex.bills(source if outbound else target, limit=1)[0]
    assert bill.reference == t.id
    item = MemberBill(bill.id, t.member, bill.time, '0' if outbound else '1', t.currency, t.amount)
    ex.store.put(bill.id, item, owner=master, symbol=t.member)


def move(ex: Exchange, owner: str, body: object) -> dict[str, str]:
    p = _validate(body)
    with ex.store.transaction(write=True):
        sender, recipient = _parties(ex, owner, p)
        return _settle(ex, owner, p, sender, recipient)


def between(ex: Exchange, owner: str, body: object) -> dict[str, str]:
    if not isinstance(body, dict) or body.keys() - {
        'fromSubAccount',
        'toSubAccount',
        'ccy',
        'amt',
        'from',
        'to',
        'loanTrans',
        'omitPosRisk',
    }:
        raise ExchangeError('51000', 'Invalid transfer parameters')
    p = dict(body)
    sender, recipient = p.pop('fromSubAccount', None), p.pop('toSubAccount', None)
    if not sender or not recipient:
        raise ExchangeError('50014', 'Expected both sub-account names')
    if not isinstance(sender, str) or not isinstance(recipient, str):
        raise ExchangeError('51000', 'Invalid account name')
    params = _validate(dict(p, type='4'))
    with ex.store.transaction(write=True):
        subaccounts.master_only(ex, owner)
        _siblings(ex, owner, sender, recipient, direct=False)
        result = _settle(ex, owner, params, sender, recipient)
        return {'transId': result['transId']}


def _settle(
    ex: Exchange, owner: str, p: dict[str, str], sender: str, recipient: str
) -> dict[str, str]:
    client = p.get('clientId', '')
    ccy = asset_code(p['ccy'])
    units = _amount(p['amt'])
    kind = p.get('type', '0')
    source = sender if p['from'] == TRADING else wallet(sender)
    target = recipient if p['to'] == TRADING else wallet(recipient)
    key = owner + ':' + client
    if client and ex.store.get(TransferClient, key):
        raise ExchangeError('58404', 'ClientId already exists')
    _debit(ex, source, ccy, units)
    member = recipient if kind in ('1', '4') else sender if kind != '0' else ''
    record = Transfer(
        str(ex.store.sequence + 1),
        owner,
        ex.store.clock(),
        ccy,
        units,
        p['from'],
        p['to'],
        client,
        kind,
        member,
        sender if kind == '4' else '',
    )
    ex.store.put(record.id, record, owner=owner)
    ex._post('transfer', record.id, [Movement(source, ccy, -units), Movement(target, ccy, units)])
    if kind in ('1', '2', '3'):
        _index_bill(ex, record, source, target, sender if kind == '1' else recipient)
    if client:
        ex.store.put(key, TransferClient(record.id), owner=owner)
    return _receipt(record)
