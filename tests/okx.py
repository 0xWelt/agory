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
    schema = fields(case[section])
    extra = set()
    for name, value in row.items():
        if name not in schema:
            extra.add(name)
            continue
        assert type(value) is types[schema[name]], (case['id'], section, name, value)
        if name in case and isinstance(value, list | dict):
            for obj in value if isinstance(value, list) else [value]:
                extra.update(f'{name}.{k}' for k in check_row(case, obj, name))
    return extra
