"""External OKX Global v5 field checks, independent of Agory's route definitions.

okx_v5.json transcribes parameter tables at source + '#' + reference. IDs are
stable per operation, not compatibility scores. ! means unconditionally required,
fields default to strings, other JSON types use a suffix. Candle rows are ordered
tuples. The tables include products outside our scope: membership permits a name,
it does not imply support. Check the change log and the linked table before edits.
"""

import json
from pathlib import Path
from typing import Any


type Row = dict[str, Any]
type Case = dict[str, str]
REFERENCE = json.loads(Path(__file__).with_name('okx_v5.json').read_text())
REST: dict[str, Case] = REFERENCE['rest']
WS: dict[str, Case] = REFERENCE['ws']
EXPIRING = {'order', 'batch-orders', 'amend-order', 'amend-batch-orders'}


# Minimum fields for the concrete success examples exercised here. A field can be
# conditional in another product or account mode. Candle examples are tuples,
# R33 has no maintenance events.
CANDLES: set[str] = {'R15', 'R16', 'R17', 'R18', 'R20', 'R22', 'W04', 'W14', 'W15'}
EXAMPLE_FIELDS: dict[str, set[str]] = {
    key: set(names.split())
    for keys, names in {
        'R01': 'ts balData posData',
        'R02 W20': 'uTime details',
        'R03 R04': 'billId ccy type subType balChg ts',
        'R05': 'uid mainUid posMode acctStpMode feeType liquidationGear ip perm label',
        'R06 R28 W08': 'instId instIdCode instType tickSz lotSz minSz state listTime auctionEndTime contTdSwTime openType',
        'R07 R41': 'instId lever mgnMode',
        'R08': 'instId availBuy availSell',
        'R09': 'instId maxBuy maxSell',
        'R10 W18': 'instId posId mgnMode posSide pos uTime',
        'R11': 'instId posId posSide closeTotalPos realizedPnl uTime',
        'R12': 'level instType feeGroup ts',
        'R13 W06 W07': 'asks bids ts seqId',
        'R14': 'asks bids ts',
        'R19 R25 W03': 'instId tradeId px sz side ts',
        'R21 W12': 'instId idxPx ts',
        'R23 R24 W01': 'instId last askPx bidPx ts',
        'R26 W10': 'instId fundingRate fundingTime ts',
        'R27': 'instId fundingRate fundingTime',
        'R29 W11': 'instId markPx ts',
        'R30 W09': 'instId oi ts',
        'R31': 'instId premium ts',
        'R32': 'ts',
        'R34 R35': 'instId ordId tradeId billId fillPx fillSz fee ts',
        'R36 R37 R38 R39 W16': 'instId ordId side sz accFillSz state uTime',
        'R40': 'instId posSide type amt',
        'R42': 'posMode',
        'R43 R44 R45 R46 R47 R49 W21 W22 W23 W24 W25 W26': 'ordId sCode sMsg ts',
        'R48': 'instId posSide clOrdId tag',
        'W28': 'instId algoId side state sz moveTriggerPx pTime',
        'W29': 'instType mgnMode posId posSide pos posCcy instId lever markPx mgnRatio ccy cTime uTime pTime',
        'R56': 'triggerTime tag ts',
        'R57': 'fillRatio mainFillRatio accRateLimit nextAccRateLimit ts',
        'R58': 'ccy maxWd maxWdEx spotOffsetMaxWd spotOffsetMaxWdEx',
        'R60': 'type instId px sz unit',
        'R61': 'index last ts components',
        'R62': 'sCode curAcctLv acctLv riskOffsetType unmatchedInfoCheck posList posTierCheck mgnBf mgnAft',
        'R63': 'acctLv',
        'R64': 'feeType',
        'R65': 'estAvailTrans estLiqPx estMgn estMaxAmt existOrd maxLever minLever',
        'R66': 'uly instFamily instId tier minSz maxSz mmr imr maxLever optMgnFactor quoteMaxLoan baseMaxLoan',
        'R67': 'type typeDesc subTypeDetails',
        'R68 W30': 'instType instId buyLmt sellLmt ts enabled',
        'R69 W32': 'asks bids ts seqId',
        'R70': 'total instType instFamily details',
        'R71': 'ccy bal frozenBal availBal',
        'R72': 'transId clientId ccy from amt to',
        'R73': 'transId clientId ccy amt type from to state',
        'R74': 'billId ccy clientId balChg bal type notes ts',
        'R75': 'billId ccy clientId balChg bal type notes ts',
        'R76': 'subAcct label uid ts',
        'R77': 'type enable subAcct uid label mobile gAuth frozenFunc canTransOut ts subAcctLv firstLvSubAcct ifDma',
        'R78': 'uTime totalEq details',
        'R79': 'ccy bal frozenBal availBal',
        'R80': 'ccy maxWd maxWdEx spotOffsetMaxWd spotOffsetMaxWdEx',
        'R81': 'subAcct label apiKey secretKey passphrase perm ip ts',
        'R82': 'label apiKey perm ip ts',
        'R83': 'subAcct apiKey label perm ip ts',
        'R84': 'subAcct',
        'R85': 'billId ccy amt type subAcct ts',
        'R86': 'subAcct canTransOut',
        'R87': 'transId',
        'R88': 'totalBal ts details',
        'R89': 'clientId blockTdId state ts fromAcct toAcct legs',
        'R90': 'clientId blockTdId state ts fromAcct toAcct legs',
        'R91': 'volUsd volCny ts',
        'R92': 'contract option spot',
        'R93': 'ts sellVol buyVol',
        'R94': 'ts sellVol buyVol',
        'R95': 'ts oi oiCcy oiUsd',
        'R96': 'ts oi vol',
        'R97': 'ts ratio',
        'R98': 'ts longShortAcctRatio',
        'R99': 'ts longShortAcctRatio',
        'R100': 'ts longShortPosRatio',
        'R101': 'ts totalSizeMB dateAggrType details',
        'R102': 'result ts',
        'R103': 'fileHref ts state',
        'R104': 'remainCnt totalCnt details',
        'R105': 'instId eqPx matchedSz unmatchedSz auctionEndTime state ts',
        'R50 R51 R52': 'algoId algoClOrdId sCode sMsg',
        'R53 R54 R55 W27': 'instId algoId ordType state triggerPx ordPx sz uTime',
        'W02': 'instId tradeId px sz side ts count seqId',
        'W31': 'asks bids ts seqId prevSeqId',
        'W05 W33 W34': 'asks bids ts seqId prevSeqId checksum',
        'W13': 'instType instId details',
        'W17': 'instId fillSz fillPx side ts ordId clOrdId tradeId execType count',
        'W19': 'pTime eventType',
    }.items()
    for key in keys.split()
}


def fields(spec: str) -> dict[str, str]:
    result = {}
    for entry in spec.split():
        key, _, kind = entry.removeprefix('!').partition(':')
        assert key not in result
        result[key] = kind or 'string'
    return result


def required(spec: str) -> set[str]:
    return {entry[1:].split(':')[0] for entry in spec.split() if entry.startswith('!')}


def check_row(case: Case, row: Row, section: str = 'data') -> set[str]:
    """Return extra keys, but never waive a type mismatch on a documented key."""
    types = {'string': str, 'integer': int, 'array': list, 'boolean': bool, 'object': dict}
    if section == 'data':
        assert EXAMPLE_FIELDS[case['id']] <= row.keys(), (
            case['id'],
            EXAMPLE_FIELDS[case['id']] - row.keys(),
        )
    schema = fields(case[section])
    extra = set()
    for name, value in row.items():
        if name not in schema:
            extra.add(name)
            continue
        if case['id'] == 'R62' and name in ('mgnBf', 'mgnAft') and value is None:
            assert row['sCode'] == '1'
            continue
        if section == 'unmatchedInfoCheck' and name == 'posList':
            assert isinstance(value, list)
            assert all(isinstance(v, str) for v in value)
            continue
        assert type(value) is types[schema[name]], (case['id'], section, name, value)
        if name in ('asks', 'bids'):
            for level in value:
                assert isinstance(level, list)
                assert len(level) == 4
                assert all(isinstance(v, str) for v in level)
        elif isinstance(value, list) and name not in case:
            assert all(isinstance(v, str) for v in value)
        elif name in case and isinstance(value, list | dict):
            for obj in value if isinstance(value, list) else [value]:
                extra.update(f'{name}.{k}' for k in check_row(case, obj, name))
    return extra
