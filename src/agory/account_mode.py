"""Read-only compatibility checks and atomic switches for the two local account modes."""

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agory.conditions import Trigger
from agory.models import Balance, ExchangeError, fmt


if TYPE_CHECKING:
    from agory.exchange import Exchange

PRECHECK = '/api/v5/account/set-account-switch-precheck'
SWITCH = '/api/v5/account/set-account-level'
FEE_TYPE = '/api/v5/account/set-fee-type'

type Row = dict[str, Any]


def _target(body: object) -> str:
    if (
        not isinstance(body, dict)
        or body.keys() != {'acctLv'}
        or body['acctLv'] not in ('1', '2', '3', '4')
    ):
        raise ExchangeError('51000', 'Invalid acctLv')
    level = body['acctLv']
    if level in ('3', '4'):
        raise ExchangeError('51070', 'Account mode is not enabled')
    return level


def _margin(ex: Exchange, owner: str, level: str) -> Row:
    # A switch between Spot and Futures can pass only without positions or open orders.
    details = []
    if level == '2':
        details = [
            {'ccy': b.currency, 'availEq': fmt(b.available), 'mgnRatio': ''}
            for b in ex.store.records(Balance, owner=owner)
            if b.total
        ]
    return {'acctAvailEq': '', 'mgnRatio': '', 'details': details}


def _reasons(ex: Exchange, owner: str, target: str) -> list[Row]:
    issues = []
    if ex.orders(owner, limit=1):
        issues.append({'type': 'pending_orders', 'totalAsset': '', 'posList': []})
    if ex.store.records(Trigger, owner=owner, active=True, limit=1):
        issues.append({'type': 'pending_algos', 'totalAsset': '', 'posList': []})
    if target == '1' and (positions := ex.positions(owner)):
        issues.append(
            {'type': 'all_positions', 'totalAsset': '', 'posList': [p.id for p in positions]}
        )
    return issues


def check(ex: Exchange, owner: str, body: object) -> Row:
    current = ex.account(owner).level
    level = _target(body)
    issues = _reasons(ex, owner, level) if current != level else []
    return {
        'sCode': '1' if issues else '0',
        'curAcctLv': current,
        'acctLv': level,
        'riskOffsetType': '',
        'unmatchedInfoCheck': issues,
        'posList': [],
        'posTierCheck': [],
        'mgnBf': None if issues else _margin(ex, owner, current),
        'mgnAft': None if issues else _margin(ex, owner, level),
    }


def switch(ex: Exchange, owner: str, body: object) -> Row:
    level = _target(body)
    with ex.store.transaction(write=True):
        account = ex.account(owner)
        if account.level != level:
            issues = _reasons(ex, owner, level)
            if issues:
                if issues[0]['type'] == 'all_positions':
                    raise ExchangeError(
                        '59134', 'Close incompatible positions before switching modes'
                    )
                raise ExchangeError(
                    '59132', 'Cancel pending orders and strategies before switching modes'
                )
            ex.store.put(owner, replace(account, level=level), owner=owner)
        return {'acctLv': level}


def set_fee_type(ex: Exchange, owner: str, body: object) -> dict[str, str]:
    if (
        not isinstance(body, dict)
        or body.keys() != {'feeType'}
        or body['feeType'] not in ('0', '1')
    ):
        raise ExchangeError('51000', 'Invalid feeType')
    fee = body['feeType']
    with ex.store.transaction(write=True):
        account = ex.account(owner)
        if account.fee_type != fee:
            if account.level != '1':
                raise ExchangeError('59679', 'Unsupported fee currency for this account mode')
            if ex.orders(owner, limit=1) or ex.store.records(
                Trigger, owner=owner, active=True, limit=1
            ):
                raise ExchangeError(
                    '59678', 'Cancel pending spot orders before switching fee currency'
                )
            ex.store.put(owner, replace(account, spot_fee_type=fee), owner=owner)
        return {'feeType': fee}
