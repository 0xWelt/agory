"""Public references and size conversion for locally listed linear perpetuals."""

from typing import TYPE_CHECKING

from agory.models import UNIT, ExchangeError, Instrument, fixed, fmt


if TYPE_CHECKING:
    from collections.abc import Mapping

    from agory.exchange import Exchange
    from agory.market import Row

UNDERLYING = '/api/v5/public/underlying'
CONVERT = '/api/v5/public/convert-contract-coin'
COMPONENTS = '/api/v5/market/index-components'
PATHS = (UNDERLYING, CONVERT, COMPONENTS)


def _contracts(amount: int, price: int, lot: int, operation: str) -> int:
    # One local contract is one base unit. Round once in lots, before formatting.
    count, rem = divmod(amount * UNIT, price * lot)
    if operation == 'close' and rem * 2 >= price * lot:
        count += 1
    return count * lot


def _currency(contracts: int, price: int) -> str:
    # Conversion quotes have no ledger effects and can retain all product digits.
    whole, tail = divmod(contracts * price, UNIT * UNIT)
    return str(whole) + (('.' + str(tail).zfill(16).rstrip('0')) if tail else '')


def convert(ex: Exchange, p: Mapping[str, str]) -> dict[str, object]:
    market = ex.instrument(p['instId'])
    if not market.swap:
        raise ExchangeError('51000', 'Expected a perpetual contract')
    mode, unit, operation = p.get('type', '1'), p.get('unit', 'coin'), p.get('opType', 'close')
    if mode not in ('1', '2') or unit not in ('coin', 'usds') or operation not in ('open', 'close'):
        raise ExchangeError('51000', 'Invalid conversion parameters')
    quantity = fixed(p['sz'])
    raw = p.get('px', '')
    price = fixed(raw) if raw or unit == 'usds' else UNIT
    if unit == 'coin':
        price = UNIT
    size = (
        fmt(_contracts(quantity, price, market.lot, operation))
        if mode == '1'
        else _currency(quantity, price)
    )
    return {'type': mode, 'instId': market.symbol, 'px': raw, 'sz': size, 'unit': unit}


def index_components(ex: Exchange, symbol: str) -> dict[str, object]:
    # Both the unprocessed local print and the filtered index have distinct fields.
    status = ex.swap_status(symbol + '-SWAP')
    trades = ex.trades(symbol, limit=1)
    current = fmt(status.index_price) if status.valid else ''
    return {
        'index': symbol,
        'last': current,
        'ts': str(ex.store.clock()),
        'components': [
            {
                'exch': 'Agory',
                'symbol': symbol.replace('-', '/'),
                'symPx': fmt(trades[0].price) if trades else '',
                'wgt': '1',
                'cnvPx': current,
            }
        ],
    }


def reference_data(ex: Exchange, path: str, p: Mapping[str, str]) -> list[Row]:
    if path == CONVERT:
        return [convert(ex, p)]
    if path == COMPONENTS:
        return [index_components(ex, p['index'])]
    if p['instType'] != 'SWAP':
        raise ExchangeError('51000', 'Expected SWAP instType')
    return [sorted(m.symbol.removesuffix('-SWAP') for m in ex.store.records(Instrument) if m.swap)]
