"""Map signed position transfers and their actual settled legs to v5."""

from typing import TYPE_CHECKING, Any

from agory import moves
from agory.bars import number
from agory.history import DAY
from agory.models import ExchangeError, fixed, fmt


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory import Exchange


type Row = dict[str, Any]
PATH = '/api/v5/account/move-positions'
HISTORY = PATH + '-history'
PARAMS = 'blockTdId clientId beginTs endTs limit state'
FIELDS = 'fromAcct toAcct legs clientId'


def _object(value: object, required: str, optional: str = '') -> Row:
    if not isinstance(value, dict) or value.keys() - set((required + ' ' + optional).split()):
        raise ExchangeError('51000', 'Invalid position transfer parameters')
    for name in required.split():
        if name not in value or value[name] in ('', None):
            raise ExchangeError('50014', f'Parameter {name} can not be empty.')
    return value


def _strings(value: object, required: str, optional: str = '') -> dict[str, str]:
    row = _object(value, required, optional)
    if not all(isinstance(v, str) for v in row.values()):
        raise ExchangeError('51000', 'Expected string fields')
    return row


def _leg(value: object) -> moves.Leg:
    row = _object(value, 'from to')
    source = _strings(row['from'], 'posId side sz')
    target = _strings(row['to'], '', 'tdMode posSide ccy')
    return moves.Leg(
        source['posId'],
        source['side'],
        fixed(source['sz']),
        target.get('tdMode', 'cross'),
        target.get('posSide', ''),
        target.get('ccy', ''),
    )


def _result(item: moves.Moved, *, receipt: bool) -> Row:
    leg = item.leg
    fields = {'instId': item.symbol, 'sz': fmt(leg.size), 'px': fmt(item.price)}
    if receipt:
        fields.update(sCode='0', sMsg='')
    return {
        'from': dict(fields, posId=leg.position_id, side=leg.side),
        'to': dict(
            fields,
            side='buy' if leg.side == 'sell' else 'sell',
            tdMode=leg.mode,
            posSide=leg.pos_side,
            ccy=leg.currency,
        ),
    }


def _row(event: moves.PositionTransfer, *, receipt: bool) -> Row:
    return {
        'clientId': event.client,
        'blockTdId': event.id,
        'state': 'filled',
        'ts': str(event.time),
        'fromAcct': event.source,
        'toAcct': event.destination,
        'legs': [_result(item, receipt=receipt) for item in event.legs],
    }


def move(ex: Exchange, owner: str, body: object) -> Row:
    moves.require_master(ex, owner)
    values = _object(body, FIELDS)
    legs = values['legs']
    if not isinstance(legs, list) or not 1 <= len(legs) <= moves.MAX_LEGS:
        raise ExchangeError('51000', 'Invalid legs')
    if not all(isinstance(values[k], str) for k in ('fromAcct', 'toAcct', 'clientId')):
        raise ExchangeError('51000', 'Invalid account or clientId')
    result = moves.transfer(
        ex, owner, values['fromAcct'], values['toAcct'], tuple(map(_leg, legs)), values['clientId']
    )
    return _row(result, receipt=True)


def history(ex: Exchange, owner: str, params: Mapping[str, str]) -> list[Row]:
    moves.require_master(ex, owner)
    if params.keys() - set(PARAMS.split()) or params.get('state', 'filled') not in (
        'pending',
        'filled',
    ):
        raise ExchangeError('51000', 'Invalid position transfer query')
    if not moves.CLIENT.fullmatch(params.get('clientId', '0')) or not params.get('blockTdId', '0'):
        raise ExchangeError('51000', 'Invalid position transfer identifier')
    limit = number(params, 'limit', 100, 100)
    now = ex.store.clock()
    start = max(now - 3 * DAY, number(params, 'beginTs', 0))
    end = number(params, 'endTs', now)
    result = []
    if params.get('state') == 'pending':
        return []
    for record in ex.store.by_id(moves.PositionTransfer, owner):
        if (
            not start <= record.time <= end
            or params.get('clientId', record.client) != record.client
            or params.get('blockTdId', record.id) != record.id
        ):
            continue
        result.append(_row(record, receipt=False))
        if len(result) >= limit:
            break
    return result
