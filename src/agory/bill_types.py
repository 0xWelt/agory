"""Trading-account bill identifiers emitted by the local spot and swap ledgers."""

from typing import Any

from agory.models import ExchangeError


# OKX trading account, not the independent funding-account namespace.
_TYPES = {
    '1': ('Transfer', {'11': 'Transfer in', '12': 'Transfer out'}),
    '2': (
        'Trade',
        {
            '1': 'Buy',
            '2': 'Sell',
            '3': 'Open long',
            '4': 'Open short',
            '5': 'Close long',
            '6': 'Close short',
        },
    ),
    '5': (
        'Liquidation',
        {
            '100': 'Partial liquidation close long',
            '101': 'Partial liquidation close short',
            '104': 'Liquidation long',
            '105': 'Liquidation short',
        },
    ),
    '6': ('Margin transfer', {'160': 'Manual margin increase', '161': 'Manual margin decrease'}),
    '8': ('Funding fee', {'173': 'Funding fee expense', '174': 'Funding fee income'}),
    '32': (
        'Move position',
        {
            '326': 'Move position open long',
            '327': 'Move position open short',
            '328': 'Move position close long',
            '329': 'Move position close short',
        },
    ),
}


def subtypes(raw: str | None) -> list[dict[str, Any]]:
    selected = set(_TYPES if raw is None else raw.split(','))
    if not all(v.isascii() and v.isdecimal() for v in selected):
        raise ExchangeError('51000', 'Invalid bill type')
    return [
        {
            'type': key,
            'typeDesc': label,
            'subTypeDetails': [
                {'subType': value, 'subTypeDesc': description}
                for value, description in items.items()
            ],
        }
        for key, (label, items) in _TYPES.items()
        if key in selected
    ]
