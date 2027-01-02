"""OpenAPI descriptions for handlers that must authenticate the exact wire bytes."""

from typing import Any

from agory import (
    account_mode,
    algo,
    archive_index,
    asset_bills,
    attached,
    caa,
    chase,
    contract_data,
    demo,
    fund,
    funding,
    iceberg,
    move_api,
    moves,
    rsi,
    statements,
    stats,
    subaccounts,
    subkeys,
    trailing,
    twap,
    valuation,
)
from agory.history import HISTORY_PARAMS
from agory.market import PUBLIC_PARAMS, PUBLIC_PATHS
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
    STATEMENTS,
)


type Schema = dict[str, Any]
_HEADER_AUTH = ('OK-ACCESS-KEY', 'OK-ACCESS-TIMESTAMP', 'OK-ACCESS-SIGN', 'OK-ACCESS-PASSPHRASE')
_QUERY_PATHS = {
    **asset_bills.PARAMS,
    **subaccounts.BALANCES,
    asset_bills.MEMBERS: asset_bills.MEMBER_FILTERS,
}
_QUERIES = {
    **PUBLIC_PARAMS,
    'bills-history-archive': '!year !quarter type',
    **algo.QUERIES,
    'move-positions-history': move_api.PARAMS,
    'balance': 'ccy',
    'balances': 'ccy',
    'asset-valuation': 'ccy',
    'list': subaccounts.FILTERS,
    'apikey': '!subAcct apiKey',
    'transfer-state': 'transId clientId type',
    'max-withdrawal': 'ccy',
    'account-rate-limit': '',
    'set-account-switch-precheck': '!acctLv',
    'config': '',
    'account-position-risk': 'instType',
    'positions': 'instType instId posId',
    'positions-history': 'instType instId posId mgnMode type after before limit',
    'leverage-info': '!instId !mgnMode',
    'adjust-leverage-info': '!instType !mgnMode !lever !instId ccy posSide',
    'trade-fee': '!instType instId instFamily groupId',
    'subtypes': 'type',
    'max-size': '!instId !tdMode px leverage tradeQuoteCcy',
    'max-avail-size': '!instId !tdMode tradeQuoteCcy',
    'order': '!instId ordId clOrdId',
    **HISTORY_PARAMS,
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
    'px': 'Positive decimal string aligned to tickSz. Omit for market and optimal_limit_ioc.',
    'sz': 'Order size in base units or contracts. A spot market buy defaults to quote notional.',
    'newSz': 'New total size including previously executed quantity.',
    'newPx': 'New limit price aligned to tickSz.',
    'lever': 'Decimal string from 0.01 to 100.',
    'amt': 'Positive amount in simulated USDT.',
    'tgtCcy': 'Spot market order sizing only.',
    'banAmend': 'Spot market orders only. Set true to reject insufficient funds. Defaults to false.',
    'tradeQuoteCcy': 'For spot orders use the listed quote currency.',
    'expTime': 'Order deadline as a Unix timestamp in milliseconds.',
}

_ENUMS = {
    'pxAmendType': ['0', '1'],
    'acctLv': ['1', '2'],
    'feeType': ['0', '1'],
    'instType': ['SPOT', 'SWAP'],
    'side': ['buy', 'sell'],
    'tdMode': ['cash', 'isolated', 'cross'],
    'mgnMode': ['isolated', 'cross'],
    'posSide': ['net', 'long', 'short'],
    'posMode': ['net_mode', 'long_short_mode'],
    'ordType': ['limit', 'post_only', 'ioc', 'fok', 'market', 'optimal_limit_ioc', 'rpi'],
    'stpMode': ['cancel_maker', 'cancel_taker', 'cancel_both'],
    'tgtCcy': ['base_ccy', 'quote_ccy'],
}
_SETTINGS = {
    demo.PATH: ('type adjustments', 'type adjustments'),
    STATEMENTS: ('year quarter type', 'year quarter'),
    **algo.BODIES,
    **subkeys.BODIES,
    move_api.PATH: (move_api.FIELDS, move_api.FIELDS),
    subaccounts.PERMISSION: ('subAcct canTransOut', 'subAcct'),
    funding.SIBLINGS: (
        'ccy amt from to fromSubAccount toSubAccount loanTrans omitPosRisk',
        'ccy amt from to fromSubAccount toSubAccount',
    ),
    subaccounts.CREATE: ('subAcct type label', 'subAcct type'),
    funding.TRANSFER: (
        'type ccy amt from to subAcct loanTrans omitPosRisk clientId',
        'ccy amt from to',
    ),
    account_mode.SWITCH: ('acctLv', 'acctLv'),
    account_mode.FEE_TYPE: ('feeType', 'feeType'),
    caa.PATH: ('timeOut tag', 'timeOut'),
    CLOSE: ('instId mgnMode posSide ccy autoCxl clOrdId tag', 'instId mgnMode'),
    ACCOUNT + 'set-position-mode': ('posMode', 'posMode'),
    ACCOUNT + 'set-leverage': ('instId mgnMode lever posSide', 'instId mgnMode lever'),
    ACCOUNT + 'position/margin-balance': ('instId posSide amt type', 'instId posSide amt type'),
}
_EXAMPLES = {
    'demo-adjust-balance': {
        'type': 'increase',
        'adjustments': [{'ccy': 'BTC', 'amt': '0.5'}, {'ccy': 'USDT', 'amt': '3000'}],
    },
    'bills-history-archive': {'year': '2023', 'quarter': 'Q1'},
    'move-positions': {
        'fromAcct': '0',
        'toAcct': 'member01',
        'legs': [
            {
                'from': {'posId': '1', 'side': 'sell', 'sz': '1'},
                'to': {'tdMode': 'cross', 'posSide': 'net'},
            }
        ],
        'clientId': 'move1',
    },
    'set-transfer-out': {'subAcct': 'alpha01', 'canTransOut': True},
    'subaccount/transfer': {
        'fromSubAccount': 'alpha01',
        'toSubAccount': 'beta001',
        'ccy': 'USDT',
        'amt': '1',
        'from': '18',
        'to': '18',
    },
    'apikey': {
        'subAcct': 'alpha01',
        'label': 'example1',
        'passphrase': 'Example123!',
        'perm': 'read_only',
    },
    'modify-apikey': {
        'subAcct': 'alpha01',
        'apiKey': 'exampleKey',
        'label': 'example2',
        'perm': 'trade',
    },
    'delete-apikey': {'subAcct': 'alpha01', 'apiKey': 'exampleKey'},
    'create-subaccount': {'subAcct': 'alpha01', 'type': '1', 'label': 'strategy1'},
    'transfer': {'ccy': 'USDT', 'amt': '1', 'from': '18', 'to': '6', 'clientId': 'walletA'},
    'set-account-level': {'acctLv': '2'},
    'set-fee-type': {'feeType': '0'},
    'cancel-all-after': {'timeOut': '60', 'tag': 'deskA'},
    'order-algo': {
        'instId': 'BTC-USDT',
        'tdMode': 'cash',
        'side': 'buy',
        'ordType': 'trigger',
        'triggerPx': '105',
        'orderPx': '104',
        'sz': '1',
    },
    'amend-algos': {
        'instId': 'BTC-USDT',
        'algoId': '123',
        'newTriggerPx': '108',
        'newOrdPx': '107',
    },
    'cancel-algos': {'instId': 'BTC-USDT', 'algoId': '123'},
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
    if field in (
        'autoCxl',
        'cxlOnFail',
        'reduceOnly',
        'banAmend',
        'cxlOnClosePos',
        'rpiTakerAccess',
        'rpiPxRound',
    ):
        info['type'] = 'boolean'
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
                    'if': {'properties': {'ordType': {'const': 'rpi'}}},
                    'then': {
                        'not': {'required': ['attachAlgoOrds']},
                        'properties': {'reduceOnly': {'const': False}},
                    },
                }
            )
            rules.append(
                {
                    'if': {'properties': {'ordType': {'enum': ['market', 'optimal_limit_ioc']}}},
                    'then': {'not': {'required': ['px']}},
                    'else': {'required': ['px']},
                }
            )
            rules.append(
                {
                    'if': {'properties': {'ordType': {'const': 'optimal_limit_ioc'}}},
                    'then': {
                        'properties': {
                            'tdMode': {'enum': ['cross', 'isolated']},
                            'instId': {'pattern': '-SWAP$'},
                        }
                    },
                }
            )
            rules.append(
                {
                    'not': {
                        'required': ['stpMode'],
                        'properties': {
                            'ordType': {'const': 'fok'},
                            'stpMode': {'const': 'cancel_both'},
                        },
                    },
                }
            )
        else:
            rules.append(_choices('ordId', 'clOrdId'))
            if action == 'amend-order':
                rules.append(_choices('newPx', 'newSz', 'attachAlgoOrds'))
        item['allOf'] = rules
    item['properties'] = {k: _field(k, body=True) for k in sorted(fields)}
    _account_fields(item, path)
    if path == caa.PATH:
        item['properties']['timeOut']['pattern'] = f'^({caa.TIMEOUT.pattern})$'
        item['properties']['tag']['pattern'] = f'^{caa.TAG.pattern}$'
    if path in ORDER_POST and action in ('order', 'amend-order'):
        keys = attached.FIELDS if action == 'order' else attached.CHANGES
        item['properties']['attachAlgoOrds'] = {
            'type': 'array',
            'minItems': 1,
            'maxItems': 11,
            'items': {
                **_object(keys),
                'additionalProperties': False,
                'allOf': [
                    {'not': {'required': [leg + 'TriggerPx', leg + 'TriggerRatio']}}
                    for leg in (('tp', 'sl') if action == 'order' else ('newTp', 'newSl'))
                ],
            },
        }
    if path in algo.WRITE:
        _strategy(item, path)
    batch = 'batch-' in name or path == algo.CANCEL
    example = _EXAMPLES['subaccount/transfer' if path == funding.SIBLINGS else action]
    schema = (
        {
            'type': 'array',
            'minItems': 1,
            'maxItems': 10 if path == algo.CANCEL else 20,
            'items': item,
        }
        if batch
        else item
    )
    return {
        'required': True,
        'content': {
            'application/json': {'schema': schema, 'example': [example] if batch else example}
        },
    }


def _account_fields(item: Schema, path: str) -> None:
    props = item['properties']
    if path == demo.PATH:
        props['type']['enum'] = ['increase', 'reduce']
        pair = _object('ccy amt')
        pair['properties']['ccy']['enum'] = list(demo.CAPS)
        pair['properties']['amt']['description'] = (
            'Non-negative amount with up to eight decimal places.'
        )
        pair.update(required=['ccy', 'amt'], additionalProperties=False)
        props['adjustments'] = {**_array(pair), 'minItems': 1, 'maxItems': len(demo.CAPS)}
    if path == STATEMENTS:
        props['quarter']['enum'] = list(statements.QUARTERS)
        props['type'] = {
            'type': 'string',
            'description': 'Comma-separated trading account bill types.',
        }
    if path == move_api.PATH:
        props['clientId']['pattern'] = '^' + moves.CLIENT.pattern + '$'
        source = _object('posId side sz')
        source.update(required=['posId', 'side', 'sz'], additionalProperties=False)
        source['properties']['side']['enum'] = ['buy', 'sell']
        dest = _object('tdMode posSide ccy')
        dest['additionalProperties'] = False
        dest['properties']['tdMode'].update(enum=['cross', 'isolated'], default='cross')
        dest['properties']['posSide']['enum'] = ['net', 'long', 'short']
        dest['properties']['ccy']['const'] = 'USDT'
        leg = _object('', **{'from': source, 'to': dest})
        leg.update(required=['from', 'to'], additionalProperties=False)
        props['legs'] = {**_array(leg), 'minItems': 1, 'maxItems': moves.MAX_LEGS}
    if path in subkeys.WRITE:
        _key_fields(props)
    if path == subaccounts.CREATE:
        props['subAcct']['pattern'] = '^' + subaccounts.NAME.pattern + '$'
        props['type'] = {'type': 'string', 'const': '1'}
        props['label'].update(minLength=6, maxLength=32)
    if path == subaccounts.PERMISSION:
        props['canTransOut'] = {'type': 'boolean', 'default': True}
    if path in (funding.TRANSFER, funding.SIBLINGS):
        props['amt']['description'] = 'Positive amount in units of ccy.'
        props['from']['enum'] = props['to']['enum'] = ['6', '18']
        props['loanTrans'] = {'type': 'boolean', 'const': False}
        props['omitPosRisk'] = {'type': 'string', 'const': 'false'}
    if path == funding.TRANSFER:
        props['type'] = {'type': 'string', 'enum': list(funding.KINDS), 'default': '0'}
        item['allOf'] = [
            {
                'if': {'required': ['type'], 'properties': {'type': {'enum': ['1', '2', '4']}}},
                'then': {'required': ['subAcct']},
                'else': {'not': {'required': ['subAcct']}},
            }
        ]
        props['clientId']['pattern'] = '^' + funding.CLIENT.pattern + '$'


def _key_fields(props: Schema) -> None:
    if 'passphrase' in props:
        props['passphrase'].update(format='password', minLength=8, maxLength=32, writeOnly=True)
    if 'label' in props:
        props['label']['pattern'] = '^' + subkeys.LABEL.pattern + '$'
    if 'perm' in props:
        props['perm']['enum'] = list(subkeys.PERMISSIONS)


def _strategy(item: Schema, path: str) -> None:
    """Constrain nested parameters by the active strategy type."""
    if path in (algo.PLACE, algo.AMEND):
        fields = attached.TRIGGER_FIELDS if path == algo.PLACE else attached.TRIGGER_CHANGES
        item['properties']['attachAlgoOrds'] = {
            **_array({**_object(fields), 'additionalProperties': False, 'minProperties': 1}),
            'minItems': 1,
            'maxItems': 1,
        }
        keys = chase.FIELDS if path == algo.PLACE else chase.CHANGES
        nested = _object(keys)
        nested['additionalProperties'] = False
        if path == algo.PLACE:
            for field in ('chaseType', 'maxChaseType'):
                nested['properties'][field]['enum'] = list(chase.UNITS)
            nested['dependentRequired'] = {
                'maxChaseType': ['maxChaseVal'],
                'maxChaseVal': ['maxChaseType'],
            }
        else:
            nested['minProperties'] = 1
        item['properties']['advChaseParams'] = {**_array(nested), 'minItems': 1, 'maxItems': 1}
    if path == algo.PLACE:
        item['properties']['ordType']['enum'] = list(algo.KINDS)
        item['properties']['aggressiveness']['enum'] = list(iceberg.PREFERENCES)
        item['properties']['lmtOrderNumber']['enum'] = ['1', '2', '3', '4', '5']
        start = _object(iceberg.START)
        start.update(required=['triggerAction', 'triggerStrategy'], additionalProperties=False)
        start['properties']['triggerAction']['const'] = 'start'
        start['properties']['triggerStrategy']['enum'] = ['instant', 'price', 'rsi']
        start['properties']['timePeriod']['const'] = '14'
        start['properties']['triggerCond']['enum'] = list(rsi.CONDITIONS)
        start['properties']['timeframe']['enum'] = list(rsi.FRAMES)
        start['properties']['thold']['pattern'] = '^(?:00?[1-9]|0?[1-9][0-9]?|100)$'
        start['allOf'] = [
            {
                'if': {'properties': {'triggerStrategy': {'const': 'price'}}},
                'then': {'required': ['triggerPx']},
                'else': {'not': {'required': ['triggerPx']}},
            },
            {
                'if': {'properties': {'triggerStrategy': {'const': 'rsi'}}},
                'then': {'required': ['triggerCond', 'timeframe', 'thold']},
                'else': {'not': {'anyOf': [{'required': [f]} for f in rsi.PARAMS.split()]}},
            },
        ]
        item['properties']['triggerParams'] = {**_array(start), 'maxItems': 1}
        for k in ('chaseType', 'maxChaseType'):
            item['properties'][k]['enum'] = list(chase.UNITS)
        item['dependentRequired'] = {
            'maxChaseType': ['maxChaseVal'],
            'maxChaseVal': ['maxChaseType'],
        }
        item['properties']['closeFraction']['enum'] = ['1']
        item['allOf'] = [
            {'oneOf': [{'required': ['sz']}, {'required': ['closeFraction']}]},
            {
                'if': {'properties': {'ordType': {'const': twap.KIND}}},
                'then': {
                    'required': ['sz', 'szLimit', 'pxLimit', 'timeInterval'],
                    'oneOf': [{'required': ['pxVar']}, {'required': ['pxSpread']}],
                },
                'else': {
                    'not': {
                        'anyOf': [{'required': [f]} for f in ('pxVar', 'pxSpread', 'timeInterval')]
                    }
                },
            },
            {
                'if': {'properties': {'ordType': {'const': iceberg.KIND}}},
                'then': {'required': ['sz', 'szLimit', 'aggressiveness', 'lmtOrderNumber']},
                'else': {
                    'not': {
                        'anyOf': [
                            {'required': [f]}
                            for f in ('aggressiveness', 'lmtOrderNumber', 'triggerParams')
                        ]
                    }
                },
            },
            {
                'if': {'properties': {'ordType': {'not': {'enum': [twap.KIND, iceberg.KIND]}}}},
                'then': {'not': {'anyOf': [{'required': ['szLimit']}, {'required': ['pxLimit']}]}},
            },
            {
                'if': {'properties': {'ordType': {'const': 'chase'}}},
                'then': {
                    'required': ['sz'],
                    'properties': {
                        'tdMode': {'enum': ['cross', 'isolated']},
                        'instId': {'pattern': '-SWAP$'},
                    },
                },
                'else': {'not': {'anyOf': [{'required': [f]} for f in chase.FIELDS.split()]}},
            },
            {
                'if': {'properties': {'ordType': {'const': trailing.KIND}}},
                'then': {
                    'required': ['sz'],
                    'oneOf': [{'required': ['callbackRatio']}, {'required': ['callbackSpread']}],
                },
            },
            {
                'if': {'properties': {'ordType': {'const': 'trigger'}}},
                'then': {
                    'required': ['sz', 'triggerPx'],
                    'if': {
                        'required': ['advanceOrdType'],
                        'properties': {'advanceOrdType': {'const': 'chase'}},
                    },
                    'then': {
                        'required': ['advChaseParams'],
                        'not': {
                            'anyOf': [{'required': ['orderPx']}, {'required': ['attachAlgoOrds']}]
                        },
                        'properties': {
                            'instId': {'pattern': '-SWAP$'},
                            'tdMode': {'enum': ['cross', 'isolated']},
                        },
                    },
                    'else': {'required': ['orderPx'], 'not': {'required': ['advChaseParams']}},
                },
                'else': {
                    'not': {
                        'anyOf': [
                            {'required': ['advChaseParams']},
                            {'required': ['attachAlgoOrds']},
                        ]
                    }
                },
            },
            {
                'if': {'properties': {'ordType': {'const': 'oco'}}},
                'then': {
                    'required': ['tpOrdPx', 'slTriggerPx', 'slOrdPx'],
                    'if': {
                        'required': ['tpOrdKind'],
                        'properties': {'tpOrdKind': {'const': 'limit'}},
                    },
                    'else': {'required': ['tpTriggerPx']},
                },
            },
            {
                'if': {'required': ['tpOrdKind'], 'properties': {'tpOrdKind': {'const': 'limit'}}},
                'then': {
                    'required': ['cxlOnClosePos', 'reduceOnly', 'sz'],
                    'properties': {
                        'ordType': {'const': 'oco'},
                        'instId': {'pattern': '-SWAP$'},
                        'cxlOnClosePos': {'const': True},
                        'reduceOnly': {'const': True},
                        'tpOrdPx': {'not': {'const': '-1'}},
                    },
                },
            },
            {
                'if': {'properties': {'ordType': {'const': 'conditional'}}},
                'then': {
                    'anyOf': [
                        {'required': ['tpTriggerPx', 'tpOrdPx']},
                        {'required': ['slTriggerPx', 'slOrdPx']},
                    ]
                },
            },
            {
                'if': {
                    'properties': {
                        'tdMode': {'enum': ['isolated', 'cross']},
                        'ordType': {'const': 'trigger'},
                    }
                },
                'then': {
                    'required': ['posSide'],
                    'properties': {'posSide': {'enum': ['long', 'short']}},
                },
            },
            {
                'if': {'properties': {'tdMode': {'const': 'cash'}}},
                'then': {
                    'properties': {
                        k: {'const': 'last'}
                        for k in ('triggerPxType', 'tpTriggerPxType', 'slTriggerPxType')
                    }
                },
            },
        ]
        for key in ('triggerPxType', 'tpTriggerPxType', 'slTriggerPxType'):
            item['properties'][key]['enum'] = ['last', 'mark', 'index']
        item['properties']['tpOrdKind']['enum'] = ['condition', 'limit']
        item['properties']['advanceOrdType']['enum'] = ['', 'ioc', 'fok', chase.KIND]
    elif path in (algo.CANCEL, algo.AMEND):
        item.update(_choices('algoId', 'algoClOrdId'))


def _object(names: str, **custom: Schema) -> Schema:
    return {
        'type': 'object',
        'properties': {**{k: {'type': 'string'} for k in names.split()}, **custom},
    }


def _array(item: Schema) -> Schema:
    return {'type': 'array', 'items': item}


def _reference(name: str) -> Schema:
    return {'$ref': '#/components/schemas/' + name}


def _move_record(*, receipt: bool) -> Schema:
    status = ' sCode sMsg' if receipt else ''
    sender = _object('instId posId px side sz' + status)
    receiver = _object('instId px side sz tdMode posSide ccy' + status)
    return _object(
        'clientId blockTdId state ts fromAcct toAcct',
        legs=_array(_object('', **{'from': sender, 'to': receiver})),
    )


def _components() -> dict[str, Schema]:
    integer = {'type': 'integer'}
    levels = _array(_array({'type': 'string'}))
    balance = _object(
        'ccy eq cashBal availBal availEq frozenBal ordFrozen uTime eqUsd upl isoUpl liab isoEq imr mmr mgnRatio'
    )
    position = _object(
        'instType instId posId tradeId mgnMode posSide pos availPos ccy lever avgPx bePx markPx idxPx last usdPx notionalUsd upl uplRatio uplLastPx uplRatioLastPx imr margin mmr mgnRatio liqPx pnl fee fundingFee liqPenalty realizedPnl cTime uTime',
        closeOrderAlgo=_array(
            _object('algoId slTriggerPx slTriggerPxType tpTriggerPx tpTriggerPxType closeFraction')
        ),
    )
    execution = 'tradeId fillPx fillSz fillTime'
    strategy = _object(
        'pxVar pxSpread szLimit pxLimit timeInterval chaseType chaseVal maxChaseType maxChaseVal amendPxOnTriggerType callbackRatio callbackSpread activePx moveTriggerPx closeFraction tpTriggerPx tpTriggerPxType tpOrdPx slTriggerPx slTriggerPxType slOrdPx tgtCcy reduceOnly instType instId algoId algoClOrdId clOrdId ordId tdMode ccy posSide lever side sz ordType state triggerPx triggerPxType ordPx advanceOrdType actualSz actualPx actualSide triggerTime tag last failCode tradeQuoteCcy cTime uTime',
        linkedOrd=_object('ordId'),
        ordIdList=_array({'type': 'string'}),
        subAlgoIdList=_array({'type': 'string'}),
        advChaseParams=_array(_object(chase.FIELDS)),
        attachAlgoOrds=_array(_object(attached.TRIGGER_FIELDS)),
    )
    listing = 'initPxLmtPct floatPxLmtPct maxPxLmtPct instId instType baseCcy quoteCcy uly groupId instFamily settleCcy tickSz lotSz minSz state ctVal ctMult ctValCcy ctType lever listTime auctionEndTime contTdSwTime openType expTime ruleType maxLmtSz maxMktSz maxLmtAmt maxMktAmt'
    return {
        'Instrument': _object(listing + ' rpiMinLevel rpiMinPxBand', instIdCode=integer),
        'AccountInstrument': _object(
            listing + ' rpi', instIdCode=integer, tradeQuoteCcyList=_array({'type': 'string'})
        ),
        'FeeRates': _object(
            'level ts instType maker taker makerU takerU',
            feeGroup=_array(_object('groupId maker taker rpiMaker')),
        ),
        'Book': _object('ts', asks=levels, bids=levels, seqId=integer),
        'SecurityFund': _object(
            'total instType instFamily', details=_array(_object('balance amt ccy type ts'))
        ),
        'FullBook': _object('ts', asks=levels, bids=levels),
        'Ticker': _object(
            'instId instType last lastSz open24h high24h low24h vol24h volCcy24h sodUtc0 sodUtc8 askPx askSz bidPx bidSz ts'
        ),
        'PublicTrade': _object('instId tradeId px sz side ts source'),
        'PlaceReceipt': _object('ordId clOrdId ts sCode sMsg tag subCode'),
        'AmendReceipt': _object('ordId clOrdId ts sCode sMsg reqId subCode'),
        'CancelReceipt': _object('ordId clOrdId ts sCode sMsg'),
        'StrategyOrder': strategy,
        'StrategyListItem': {
            'type': 'object',
            'properties': {
                **strategy['properties'],
                'lmtOrderNumber': {'type': 'string'},
                'aggressiveness': {'type': 'string'},
                'triggerParams': _array(_object(iceberg.START)),
            },
        },
        'Order': _object(
            'instId instType ordId algoId algoClOrdId source clOrdId tag tdMode side ordType px sz accFillSz avgPx state cTime uTime stpMode tgtCcy tradeQuoteCcy fee feeCcy rebate rebateCcy pnl posSide ccy lever category reduceOnly isTpLimit cancelSource cancelSourceReason '
            + execution,
            linkedAlgoOrd=_object('algoId'),
            attachAlgoOrds=_array(_object('attachAlgoId failCode failReason ' + attached.FIELDS)),
        ),
        'Fill': _object(
            'instType instId ordId clOrdId tag side billId fee feeCcy feeRate tradeQuoteCcy subType ts posSide execType fillPnl '
            + execution
        ),
        'BillType': _object('type typeDesc', subTypeDetails=_array(_object('subType subTypeDesc'))),
        'SubAccount': _object(
            'type subAcct uid label mobile ts subAcctLv firstLvSubAcct',
            frozenFunc=_array({'type': 'string'}),
            **{k: {'type': 'boolean'} for k in ('enable', 'gAuth', 'canTransOut', 'ifDma')},
        ),
        'DemoAdjustment': _object('remainCnt totalCnt', details=_array(_object('ccy amt bal'))),
        'MarketArchive': _object(
            'ts totalSizeMB dateAggrType',
            details=_array(
                _object(
                    'instId instFamily instType dateRangeStart dateRangeEnd groupSizeMB',
                    groupDetails=_array(_object('filename dateTs sizeMB url')),
                )
            ),
        ),
        'AssetValuation': _object('totalBal ts', details=_object('funding trading classic earn')),
        'FundingBalance': _object('ccy bal frozenBal availBal'),
        'MemberBill': _object('billId ccy amt type subAcct ts'),
        'FundingBill': _object('billId ccy clientId balChg bal type notes ts'),
        'Bill': _object(
            'billId ccy ts bal balChg posBalChg type subType instId instType ordId clOrdId tag tradeId fillTime execType px sz pnl fee notes mgnMode'
        ),
        'Balance': _object('uTime totalEq isoEq adjEq ordFroz', details=_array(balance)),
        'Position': position,
        'ClosedPosition': _object(
            'instId instType posId mgnMode posSide direction lever ccy openAvgPx closeAvgPx openMaxPos closeTotalPos pnl fee fundingFee liqPenalty realizedPnl type cTime uTime'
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
        'MoveReceipt': _move_record(receipt=True),
        'MoveHistory': _move_record(receipt=False),
        'PositionMode': _object('posMode'),
        'SetLeverage': _object('instId lever mgnMode posSide'),
        'Leverage': _object('instId ccy lever mgnMode posSide'),
    }


def _response_item(path: str, *, write: bool) -> Schema:
    name = path.rsplit('/', 1)[1]
    if name.endswith('candles'):
        size = 6 if 'index-' in name or 'mark-price-' in name else 9
        return {**_array({'type': 'string'}), 'minItems': size, 'maxItems': size}
    if path in algo.WRITE and write:
        return _object(
            'algoId algoClOrdId reqId sCode sMsg'
            if path == algo.AMEND
            else 'algoId algoClOrdId clOrdId sCode sMsg tag'
        )
    if path in algo.READ:
        return _reference('StrategyOrder' if path == algo.PLACE else 'StrategyListItem')
    if write and path in ORDER_POST:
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
        'insurance-fund': 'SecurityFund',
        'demo-adjust-balance': 'DemoAdjustment',
        'market-data-history': 'MarketArchive',
        'books-full': 'FullBook',
        'books-rpi': 'Book',
        'trades': 'PublicTrade',
        'history-trades': 'PublicTrade',
        'order': 'Order',
        'orders-history': 'Order',
        'orders-pending': 'Order',
        'orders-history-archive': 'Order',
        'fills': 'Fill',
        'fills-history': 'Fill',
        'balance': 'Balance',
        'asset-valuation': 'AssetValuation',
        'balances': 'Balance' if path == subaccounts.TRADING else 'FundingBalance',
        'subtypes': 'BillType',
        'bills': {asset_bills.RECENT: 'FundingBill', asset_bills.MEMBERS: 'MemberBill'}.get(
            path, 'Bill'
        ),
        'bills-history': 'FundingBill',
        'list': 'SubAccount',
        'bills-archive': 'Bill',
        'move-positions': 'MoveReceipt',
        'move-positions-history': 'MoveHistory',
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
        'platform-24-volume': 'volUsd volCny ts',
        'call-auction-details': 'instId eqPx matchedSz unmatchedSz auctionEndTime state ts',
        'bills-history-archive': 'result ts' if write else 'fileHref ts state',
        'create-subaccount': 'subAcct label uid ts',
        'apikey': 'subAcct label apiKey secretKey passphrase perm ip ts'
        if write
        else 'label apiKey perm ip ts',
        'modify-apikey': 'subAcct apiKey label perm ip ts',
        'delete-apikey': 'subAcct',
        'transfer': 'transId' if path == funding.SIBLINGS else 'transId clientId ccy from amt to',
        'set-transfer-out': 'subAcct',
        'transfer-state': 'transId clientId ccy amt type from to subAcct instId toInstId state',
        'cancel-all-after': 'triggerTime tag ts',
        'set-account-level': 'acctLv',
        'adjust-leverage-info': 'estAvailQuoteTrans estAvailTrans estLiqPx estMgn estQuoteMgn estMaxAmt estQuoteMaxAmt maxLever minLever',
        'convert-contract-coin': 'type instId px sz unit',
        'max-withdrawal': 'ccy maxWd maxWdEx spotOffsetMaxWd spotOffsetMaxWdEx',
        'account-rate-limit': 'fillRatio mainFillRatio accRateLimit nextAccRateLimit ts',
        'status': '',
        'price-limit': 'instType instId buyLmt sellLmt ts',
        'mark-price': 'instType instId markPx ts',
        'funding-rate': 'instId instType fundingRate nextFundingRate fundingTime nextFundingTime minFundingRate maxFundingRate interestRate premium settState settFundingRate ts',
        'position-tiers': 'uly instFamily instId tier minSz maxSz mmr imr maxLever optMgnFactor quoteMaxLoan baseMaxLoan',
        'open-interest': 'instId instType oi oiCcy oiUsd ts',
        'index-tickers': 'instId idxPx high24h low24h open24h sodUtc0 sodUtc8 ts',
        'funding-rate-history': 'instId instType fundingTime fundingRate realizedRate',
        'premium-history': 'instId premium ts',
        'max-size': 'instId maxBuy maxSell ccy',
        'max-avail-size': 'instId availBuy availSell',
        'config': 'uid mainUid acctLv posMode acctStpMode level feeType liquidationGear ip perm label',
        'set-fee-type': 'feeType',
        'margin-balance': 'instId posSide amt type leverage ccy',
        'close-position': 'instId posSide clOrdId tag',
    }
    row = _object(names[name])
    if name == 'adjust-leverage-info':
        row['properties']['existOrd'] = {'type': 'boolean'}
    if name == 'price-limit':
        row['properties']['enabled'] = {'type': 'boolean'}
    if path == subaccounts.PERMISSION:
        row['properties']['canTransOut'] = {'type': 'boolean'}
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


def _strategy_query(operation: Schema, path: str) -> None:
    for param in operation['parameters']:
        if param['name'] == 'ordType':
            param['schema']['enum'] = list(algo.QUERY_KINDS)
    if path == algo.PLACE:
        operation['description'] += ' Supply algoId or algoClOrdId.'
    elif path == algo.HISTORY:
        operation['description'] += ' Supply state or algoId.'


def _account_query(operation: Schema, path: str, fields_by_name: Schema) -> None:
    if path == move_api.HISTORY:
        fields_by_name['state']['enum'] = ['pending', 'filled']
        fields_by_name['limit']['default'] = '100'
        fields_by_name['clientId']['pattern'] = '^' + moves.CLIENT.pattern + '$'
    if path == valuation.PATH:
        fields_by_name['ccy'].update(enum=valuation.CURRENCIES, default='BTC')
    if path in asset_bills.PARAMS:
        fields_by_name['thirdPartyType']['enum'] = ['1', '2', '5']
        fields_by_name['limit']['default'] = '100'
        fields_by_name['before']['description'] = 'Newer than this timestamp in milliseconds.'
        fields_by_name['after']['description'] = 'Older than this timestamp in milliseconds.'
        if path == asset_bills.HISTORY:
            fields_by_name['pagingType'].update(enum=['1', '2'], default='1')
            fields_by_name['after']['description'] += ' With pagingType=2 use a bill ID instead.'
    if path in subaccounts.BALANCES:
        operation['description'] += ' Master account only. Supply the sub-account name.'
    if path == subaccounts.LIST:
        fields_by_name['enable']['enum'] = ['true', 'false']
        fields_by_name['limit']['default'] = '100'
        fields_by_name['before']['description'] = 'Created after this timestamp in milliseconds.'
        fields_by_name['after']['description'] = 'Created before this timestamp in milliseconds.'
    if path == funding.STATUS:
        operation['description'] = (
            'Query one transfer within two weeks. Supply transId or clientId. transId takes precedence.'
        )
        fields_by_name['type']['enum'] = list(funding.KINDS)
    if path == asset_bills.MEMBERS:
        fields_by_name['type']['enum'] = ['0', '1']
        fields_by_name['after']['description'] = 'Older than this timestamp in milliseconds.'
        fields_by_name['before']['description'] = 'Newer than this timestamp in milliseconds.'


def _series_query(operation: Schema, path: str, fields: Schema) -> None:
    columns = ', '.join(stats.SERIES[path].split())
    operation['description'] = f'Rows in [{columns}] order, newest first.'
    if 'instId' in fields:
        fields['period'].update(enum=list(stats.PERIODS), default='5m')
        fields['limit']['default'] = '100'
        operation['description'] += ' Both time bounds are exclusive.'
    else:
        fields['period'].update(enum=list(stats.COIN_PERIODS), default='5m')
        operation['description'] += ' Both time bounds are inclusive.'
    if 'unit' in fields:
        fields['unit'].update(enum=['0', '1', '2'], default='1')
    if 'instType' in fields:
        fields['instType']['enum'] = ['SPOT', 'CONTRACTS']


def _describe_query(operation: Schema, path: str, name: str) -> None:
    fields = _QUERY_PATHS[path] if path in _QUERY_PATHS else _QUERIES[name]
    operation['parameters'] = [_parameter(k) for k in fields.split()]
    fields_by_name = {p['name']: p['schema'] for p in operation['parameters']}
    if name in (
        'mark-price',
        'underlying',
        'open-interest',
        'position-tiers',
        'insurance-fund',
        'positions',
        'positions-history',
        'account-position-risk',
        'adjust-leverage-info',
    ):
        fields_by_name['instType']['enum'] = ['SWAP']
    _account_query(operation, path, fields_by_name)
    if path == STATEMENTS:
        fields_by_name['quarter']['enum'] = list(statements.QUARTERS)
        fields_by_name['type']['description'] = 'Comma-separated trading account bill types.'
    if path == archive_index.PATH:
        fields_by_name['dateAggrType']['enum'] = ['daily', 'monthly']
        fields_by_name['module']['enum'] = list(archive_index.MODULES)
        operation['description'] = (
            'Local trades (1), minute bars (2) and settled rates (3). Other modules have no local files.'
        )
    if path in stats.SERIES:
        _series_query(operation, path, fields_by_name)
    if name == 'insurance-fund':
        operation['description'] = 'USDT perpetual security fund movements over the last 30 days.'
        fields_by_name['type']['enum'] = list(fund.TYPES)
        fields_by_name['limit']['default'] = '100'
    if name == 'position-tiers':
        operation['description'] = 'Supply up to five comma-separated SWAP families.'
        fields_by_name['tdMode']['enum'] = ['cross', 'isolated']
    if path in algo.READ:
        _strategy_query(operation, path)
    if name in ('balance', 'balances', 'max-withdrawal') and 'ccy' in fields_by_name:
        operation['description'] += ' Supply up to 20 comma-separated currencies in ccy.'
    elif name in ('max-size', 'max-avail-size'):
        operation['description'] += ' Supply up to five comma-separated instrument IDs of one type.'
    if path == contract_data.CONVERT:
        fields_by_name['sz']['description'] = (
            'Input amount in currency units (type 1) or contracts (type 2).'
        )
        fields_by_name['px']['description'] = 'Price, required for USDT conversion with unit=usds.'
        fields_by_name['type'].update(enum=['1', '2'], default='1')
        fields_by_name['unit'].update(enum=['coin', 'usds'], default='coin')
        fields_by_name['opType'].update(enum=['open', 'close'], default='close')
    if name == 'index-tickers':
        operation['description'] = 'Supply instId or quoteCcy.'
    elif name == 'order':
        operation['description'] += ' Supply instId, plus ordId or clOrdId.'


def _switch_info() -> Schema:
    margin = _object('acctAvailEq mgnRatio', details=_array(_object('ccy availEq mgnRatio')))
    margin['type'] = ['object', 'null']
    return _object(
        'sCode curAcctLv acctLv riskOffsetType',
        unmatchedInfoCheck=_array(_object('type totalAsset', posList=_array({'type': 'string'}))),
        posList=_array(_object('posId lever')),
        posTierCheck=_array(_object('instFamily instType pos lever maxSz')),
        mgnBf=margin,
        mgnAft=margin,
    )


def _response_data(path: str, *, write: bool) -> Schema:
    # The underlying example is a nested array. The index-components data is an object.
    if path == stats.COINS:
        return _object(
            '', **{name: _array({'type': 'string'}) for name in ('spot', 'contract', 'option')}
        )
    if path in stats.SERIES:
        width = len(stats.SERIES[path].split())
        return _array({**_array({'type': 'string'}), 'minItems': width, 'maxItems': width})
    if path == account_mode.PRECHECK:
        return _array(_switch_info())
    if path == contract_data.UNDERLYING:
        return _array(_array({'type': 'string'}))
    if path == contract_data.COMPONENTS:
        return _object('index last ts', components=_array(_object('exch symbol symPx wgt cnvPx')))
    return _array(_response_item(path, write=write))


def _describe_route(operation: Schema, path: str, *, write: bool) -> None:
    private = path not in PUBLIC_PATHS
    name = path.rsplit('/', 1)[1]
    if private:
        operation['security'] = [{k: [] for k in _HEADER_AUTH}]
        operation['description'] = (
            'Sign the exact path, query string and body with a simulator API key.'
        )
    if path in (move_api.PATH, move_api.HISTORY):
        operation['description'] += (
            ' VIP6 or higher master key only. Use 0 for the master and names for sub-accounts.'
        )
    if path in subkeys.WRITE:
        operation['description'] += ' Master account only. Writes require an IP-bound trade key.'
    if path == subaccounts.CREATE:
        operation['description'] += (
            ' Requires an IP-bound master trade key. Standard sub-accounts only.'
        )
    if write:
        if path in EXPIRING:
            operation['parameters'] = [_parameter('expTime', 'header')]
        if path == demo.PATH:
            operation['description'] += (
                ' Requires the local demo adjustment option and a trade key. Three increases per user per UTC day.'
            )
            operation['parameters'] = [
                {
                    'name': demo.HEADER,
                    'in': 'header',
                    'required': True,
                    'schema': {'type': 'string', 'const': '1'},
                }
            ]
        operation['requestBody'] = _instructions(path)
    else:
        _describe_query(operation, path, name)
    schema = _object(
        'code msg inTime outTime' if write and path in ORDER_POST else 'code msg',
        data=_response_data(path, write=write),
    )
    schema['required'] = ['code', 'msg', 'data']
    operation['responses']['200'] = {
        'description': 'Inspect code and per-order sCode for the result.'
        if write
        else 'Inspect code for the query result.',
        'content': {'application/json': {'schema': schema}},
    }
    for status, detail in (
        ('400', 'Invalid request parameters.'),
        ('401', 'Authentication failed.'),
        (
            '429',
            'Transfer rate limit reached.'
            if path == funding.TRANSFER
            else 'Pending close orders must be canceled first.',
        ),
    ):
        if (status == '401' and not private) or (
            status == '429' and path not in (CLOSE, funding.TRANSFER)
        ):
            continue
        operation['responses'][status] = {
            'description': detail,
            'content': {
                'application/json': {
                    'schema': _object(
                        'code msg', data={'type': 'array', 'maxItems': 0, 'items': {}}
                    )
                }
            },
        }
