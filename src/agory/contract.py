"""OpenAPI descriptions for handlers that must authenticate the exact wire bytes."""

from typing import Any

from agory.market import PUBLIC_PATHS
from agory.private import EXPIRING
from agory.sessions import COOKIE
from agory.swap_account import CLOSE
from agory.trading import (
    ACCOUNT,
    AMEND,
    IDENTITY,
    ORDER_POST,
    PLACE,
    PRIVATE_GET,
    PRIVATE_POST,
    TRADE,
)


type Schema = dict[str, Any]
_HEADER_AUTH = ('OK-ACCESS-KEY', 'OK-ACCESS-TIMESTAMP', 'OK-ACCESS-SIGN', 'OK-ACCESS-PASSPHRASE')
_FAMILY = 'instType instId instFamily uly'
_LIST = '!instType instId instFamily uly'
_BARS = '!instId bar after before limit'
_PAGE = _FAMILY + ' after before limit begin end'
_QUERIES = {
    'time': '',
    'status': '',
    'instruments': '!instType instId instFamily',
    'tickers': _LIST,
    'ticker': '!instId',
    'books': '!instId sz',
    'books-full': '!instId sz',
    'trades': '!instId limit',
    'history-trades': '!instId type after before limit',
    'index-tickers': 'instId quoteCcy',
    'mark-price': _LIST,
    'open-interest': _LIST,
    'funding-rate': '!instId',
    'funding-rate-history': '!instId after before limit',
    'premium-history': '!instId after before limit',
    'balance': 'ccy',
    'config': '',
    'account-position-risk': 'instType',
    'positions': 'instType instId posId',
    'positions-history': 'instType instId posId mgnMode type after before limit',
    'leverage-info': '!instId !mgnMode',
    'trade-fee': '!instType instId instFamily groupId',
    'max-size': '!instId !tdMode px leverage tradeQuoteCcy',
    'max-avail-size': '!instId !tdMode tradeQuoteCcy',
    'order': '!instId ordId clOrdId',
    'orders-pending': _PAGE + ' ordType state',
    'orders-history': _PAGE + ' ordType state',
    'orders-history-archive': _PAGE + ' ordType state',
    'fills': _PAGE + ' ordId',
    'fills-history': _PAGE + ' ordId',
    'bills': _PAGE + ' type subType ccy',
    'bills-archive': _PAGE + ' type subType ccy',
}

_DESCRIPTIONS = {
    'instId': 'Local instrument, e.g. BTC-USDT or BTC-USDT-SWAP.',
    'instFamily': 'Underlying spot pair, e.g. BTC-USDT.',
    'before': 'Exclusive cursor for newer rows.',
    'after': 'Exclusive cursor for older rows.',
    'begin': 'Inclusive Unix time in milliseconds.',
    'end': 'Inclusive Unix time in milliseconds.',
    'bar': 'Local candle interval, e.g. 1m, 5m, 1H or 1Dutc.',
    'clOrdId': 'Alphanumeric client ID, unique among active orders on the same account.',
    'px': 'Positive decimal string aligned to tickSz. Omit for market orders.',
    'sz': 'Order size in base units or contracts. A spot market buy defaults to quote notional.',
    'newSz': 'New total size including previously executed quantity.',
    'newPx': 'New limit price aligned to tickSz.',
    'lever': 'Integer string from 1 to 100.',
    'amt': 'Positive amount in simulated USDT.',
    'tgtCcy': 'Spot market order sizing only.',
    'expTime': 'Order deadline as a Unix timestamp in milliseconds.',
}

_ENUMS = {
    'instType': ['SPOT', 'SWAP'],
    'side': ['buy', 'sell'],
    'tdMode': ['cash', 'isolated', 'cross'],
    'mgnMode': ['isolated', 'cross'],
    'posSide': ['net', 'long', 'short'],
    'posMode': ['net_mode', 'long_short_mode'],
    'ordType': ['limit', 'post_only', 'ioc', 'fok', 'market'],
    'stpMode': ['cancel_maker', 'cancel_taker', 'cancel_both'],
    'tgtCcy': ['base_ccy', 'quote_ccy'],
}
_SETTINGS = {
    CLOSE: ('instId mgnMode posSide ccy autoCxl clOrdId tag', 'instId mgnMode'),
    ACCOUNT + 'set-position-mode': ('posMode', 'posMode'),
    ACCOUNT + 'set-leverage': ('instId mgnMode lever posSide', 'instId mgnMode lever'),
    ACCOUNT + 'position/margin-balance': ('instId posSide amt type', 'instId posSide amt type'),
}
_EXAMPLES = {
    'order': {
        'instId': 'BTC-USDT',
        'tdMode': 'cash',
        'side': 'sell',
        'ordType': 'limit',
        'px': '100',
        'sz': '10',
    },
    'cancel-order': {'instId': 'BTC-USDT', 'ordId': '123'},
    'amend-order': {'instId': 'BTC-USDT', 'ordId': '123', 'newSz': '8'},
    'close-position': {'instId': 'BTC-USDT-SWAP', 'mgnMode': 'isolated', 'posSide': 'net'},
    'set-position-mode': {'posMode': 'net_mode'},
    'set-leverage': {'instId': 'BTC-USDT-SWAP', 'mgnMode': 'isolated', 'lever': '5'},
    'margin-balance': {'instId': 'BTC-USDT-SWAP', 'posSide': 'net', 'type': 'add', 'amt': '10'},
}


def _choices(*keys: str) -> Schema:
    return {'anyOf': [{'required': [key]} for key in keys]}


def _field(field: str, *, body: bool = False) -> Schema:
    info: Schema = {'type': 'string'}
    if field in _DESCRIPTIONS:
        info['description'] = _DESCRIPTIONS[field]
    if field in _ENUMS and (body or field != 'ordType'):
        info['enum'] = _ENUMS[field]
    if field in ('autoCxl', 'cxlOnFail', 'reduceOnly'):
        info = {'type': 'boolean'}
    elif body and field == 'type':
        info['enum'] = ['add', 'reduce']
    elif not body and field == 'sz':
        info['description'] = 'Number of price levels on each side.'
    return info


def _parameter(name: str, location: str = 'query') -> Schema:
    key = name.removeprefix('!')
    return {'in': location, 'name': key, 'required': name.startswith('!'), 'schema': _field(key)}


def _instructions(path: str) -> Schema:
    name = path.rsplit('/', 1)[1]
    action = name.replace('batch-orders', 'order')
    item: Schema = {'type': 'object', 'additionalProperties': False}
    if path in _SETTINGS:
        allowed, required = _SETTINGS[path]
        fields = set(allowed.split())
        item['required'] = required.split()
    else:
        fields = {'order': PLACE, 'amend-order': AMEND, 'cancel-order': IDENTITY}[action]
        item['required'] = ['instId']
        rules = []
        if action == 'order':
            item['required'] = ['instId', 'tdMode', 'ordType', 'side', 'sz']
            rules.append(
                {
                    'if': {'properties': {'ordType': {'const': 'market'}}},
                    'then': {'not': {'required': ['px']}},
                    'else': {'required': ['px']},
                }
            )
        else:
            rules.append(_choices('ordId', 'clOrdId'))
            if action == 'amend-order':
                rules.append(_choices('newPx', 'newSz'))
        item['allOf'] = rules
    item['properties'] = {k: _field(k, body=True) for k in sorted(fields)}
    batch = 'batch-' in name
    example = _EXAMPLES[action]
    schema = {'type': 'array', 'minItems': 1, 'maxItems': 20, 'items': item} if batch else item
    return {
        'required': True,
        'content': {
            'application/json': {'schema': schema, 'example': [example] if batch else example}
        },
    }


def _object(names: str, **custom: Schema) -> Schema:
    return {
        'type': 'object',
        'properties': {**{k: {'type': 'string'} for k in names.split()}, **custom},
    }


def _array(item: Schema) -> Schema:
    return {'type': 'array', 'items': item}


def _reference(name: str) -> Schema:
    return {'$ref': '#/components/schemas/' + name}


def _components() -> dict[str, Schema]:
    integer = {'type': 'integer'}
    levels = _array(_array({'type': 'string'}))
    balance = _object(
        'ccy eq cashBal availBal availEq frozenBal ordFrozen uTime eqUsd upl liab isoEq imr mmr'
    )
    position = _object(
        'instType instId posId mgnMode posSide pos availPos ccy lever avgPx markPx idxPx upl uplRatio imr margin mmr mgnRatio liqPx pnl fee fundingFee realizedPnl cTime uTime'
    )
    execution = 'tradeId fillPx fillSz fillTime'
    listing = 'instId instType baseCcy quoteCcy uly groupId instFamily settleCcy tickSz lotSz minSz state ctVal ctMult ctValCcy ctType lever listTime expTime ruleType maxLmtSz maxMktSz maxLmtAmt maxMktAmt'
    return {
        'Instrument': _object(listing, instIdCode=integer),
        'AccountInstrument': _object(
            listing, instIdCode=integer, tradeQuoteCcyList=_array({'type': 'string'})
        ),
        'FeeRates': _object(
            'level ts instType maker taker makerU takerU',
            feeGroup=_array(_object('groupId maker taker')),
        ),
        'Book': _object('ts', asks=levels, bids=levels, seqId=integer),
        'Ticker': _object(
            'instId instType last lastSz open24h high24h low24h vol24h volCcy24h sodUtc0 sodUtc8 askPx askSz bidPx bidSz ts'
        ),
        'PublicTrade': _object('instId tradeId px sz side ts source'),
        'PlaceReceipt': _object('ordId clOrdId ts sCode sMsg tag subCode'),
        'AmendReceipt': _object('ordId clOrdId ts sCode sMsg reqId subCode'),
        'CancelReceipt': _object('ordId clOrdId ts sCode sMsg'),
        'Order': _object(
            'instId instType ordId clOrdId tag tdMode side ordType px sz accFillSz avgPx state cTime uTime stpMode tgtCcy fee feeCcy rebate rebateCcy pnl posSide ccy lever category reduceOnly cancelSource cancelSourceReason '
            + execution,
            attachAlgoOrds=_array({'type': 'object'}),
        ),
        'Fill': _object(
            'instType instId ordId clOrdId tag side billId fee feeCcy ts posSide execType fillPnl '
            + execution
        ),
        'Bill': _object(
            'billId ccy ts bal balChg type subType instId instType ordId tradeId px sz pnl fee notes posSide mgnMode'
        ),
        'Balance': _object('uTime totalEq adjEq ordFroz', details=_array(balance)),
        'Position': position,
        'ClosedPosition': _object(
            'instId instType posId mgnMode posSide direction lever ccy openAvgPx closeAvgPx openMaxPos closeTotalPos pnl fee fundingFee realizedPnl type cTime uTime'
        ),
        'Risk': _object(
            'ts adjEq',
            balData=_array(_object('ccy eq disEq')),
            posData=_array(
                _object(
                    'instId instType posId mgnMode posSide pos ccy posCcy baseBal quoteBal notionalCcy notionalUsd'
                )
            ),
        ),
        'PositionMode': _object('posMode'),
        'SetLeverage': _object('instId lever mgnMode posSide'),
        'Leverage': _object('instId ccy lever mgnMode posSide'),
    }


def _response_item(path: str, *, write: bool) -> Schema:
    name = path.rsplit('/', 1)[1]
    if name.endswith('candles'):
        size = 6 if 'index-' in name or 'mark-price-' in name else 9
        return {**_array({'type': 'string'}), 'minItems': size, 'maxItems': size}
    if write and path.startswith(TRADE) and path != CLOSE:
        receipt = {
            'order': 'PlaceReceipt',
            'amend-order': 'AmendReceipt',
            'cancel-order': 'CancelReceipt',
        }[name.replace('batch-orders', 'order')]
        return _reference(receipt)
    refs = {
        'instruments': 'AccountInstrument' if path.startswith(ACCOUNT) else 'Instrument',
        'trade-fee': 'FeeRates',
        'ticker': 'Ticker',
        'tickers': 'Ticker',
        'books': 'Book',
        'books-full': 'Book',
        'trades': 'PublicTrade',
        'history-trades': 'PublicTrade',
        'order': 'Order',
        'orders-history': 'Order',
        'orders-pending': 'Order',
        'orders-history-archive': 'Order',
        'fills': 'Fill',
        'fills-history': 'Fill',
        'balance': 'Balance',
        'bills': 'Bill',
        'bills-archive': 'Bill',
        'positions': 'Position',
        'positions-history': 'ClosedPosition',
        'account-position-risk': 'Risk',
        'set-position-mode': 'PositionMode',
        'leverage-info': 'Leverage',
        'set-leverage': 'SetLeverage',
    }
    if name in refs:
        return _reference(refs[name])
    names = {
        'time': 'ts',
        'status': '',
        'mark-price': 'instType instId markPx ts',
        'funding-rate': 'instId instType fundingRate fundingTime nextFundingTime minFundingRate maxFundingRate interestRate premium settState settFundingRate ts',
        'open-interest': 'instId instType oi oiCcy oiUsd ts',
        'index-tickers': 'instId idxPx high24h low24h open24h sodUtc0 sodUtc8 ts',
        'funding-rate-history': 'instId instType fundingTime fundingRate realizedRate',
        'premium-history': 'instId premium ts',
        'max-size': 'instId maxBuy maxSell ccy',
        'max-avail-size': 'instId availBuy availSell',
        'config': 'uid mainUid acctLv posMode acctStpMode level',
        'margin-balance': 'instId posSide amt type leverage ccy',
        'close-position': 'instId posSide clOrdId tag',
    }
    row = _object(names[name])
    if name in ('mark-price', 'funding-rate', 'index-tickers'):
        row['properties']['valid'] = {'type': 'boolean'}
    if name == 'config':
        row['properties']['autoLoan'] = {'type': 'boolean'}
    return row


def describe(doc: Schema) -> None:
    components = doc['components']
    components['schemas'].update(_components())
    components['securitySchemes'] = {
        'AgorySession': {'type': 'apiKey', 'in': 'cookie', 'name': COOKIE},
        **{k: {'type': 'apiKey', 'in': 'header', 'name': k} for k in _HEADER_AUTH},
    }
    for path, operations in doc['paths'].items():
        for method, operation in operations.items():
            if path in PUBLIC_PATHS or path in PRIVATE_GET or path in PRIVATE_POST:
                _describe_route(operation, path, write=method == 'post')
            elif path != '/api/session':
                operation['security'] = [{'AgorySession': []}]


def _describe_route(operation: Schema, path: str, *, write: bool) -> None:
    private = path not in PUBLIC_PATHS
    name = path.rsplit('/', 1)[1]
    if private:
        operation['security'] = [{k: [] for k in _HEADER_AUTH}]
        operation['description'] = (
            'Sign the exact path, query string and body with a simulator API key.'
        )
    if write:
        if path in EXPIRING:
            operation['parameters'] = [_parameter('expTime', 'header')]
        operation['requestBody'] = _instructions(path)
    else:
        fields = _BARS if name.endswith('candles') else _QUERIES[name]
        operation['parameters'] = [_parameter(k) for k in fields.split()]
        if name in (
            'mark-price',
            'open-interest',
            'positions',
            'positions-history',
            'account-position-risk',
        ):
            for param in operation['parameters']:
                if param['name'] == 'instType':
                    param['schema']['enum'] = ['SWAP']
        if name.startswith('max-'):
            operation['description'] += (
                ' Supply up to five comma-separated instrument IDs of one type.'
            )
        if name == 'index-tickers':
            operation['description'] = 'Supply instId or quoteCcy.'
        elif name == 'order':
            operation['description'] += ' Supply instId, plus ordId or clOrdId.'
    schema = _object(
        'code msg inTime outTime' if path in ORDER_POST else 'code msg',
        data=_array(_response_item(path, write=write)),
    )
    schema['required'] = ['code', 'msg', 'data']
    operation['responses']['200'] = {
        'description': 'Inspect code and per-order sCode for the result.'
        if write
        else 'Inspect code for the query result.',
        'content': {'application/json': {'schema': schema}},
    }
