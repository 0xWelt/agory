"""Dynamic TP/SL prices for attachments on perpetual entries."""

from typing import TYPE_CHECKING

from agory.models import UNIT, ExchangeError, fixed, fmt


if TYPE_CHECKING:
    from agory.book import Order
    from agory.models import Instrument


LEGS = ('tp', 'sl')


def ratio(value: str) -> int:
    try:
        magnitude = fixed(value.removeprefix('-'))
    except ExchangeError as error:
        raise ExchangeError('54078', 'Invalid trigger ratio') from error
    if magnitude % (UNIT // 10_000):
        raise ExchangeError('54078', 'Expected a multiple of 0.0001')
    return -magnitude if value.startswith('-') else magnitude


def validate(market: Instrument, order: Order, fields: dict[str, str]) -> None:
    for leg in LEGS:
        name = leg + 'TriggerRatio'
        if name not in fields:
            continue
        if leg + 'TriggerPx' in fields:
            raise ExchangeError('51000', 'Specify either a trigger price or a ratio')
        if (
            not market.swap
            or fields.get('tpOrdKind', 'condition') != 'condition'
            or fields.get(leg + 'TriggerPxType', 'last') != 'last'
            or fields.get(leg + 'OrdPx') != '-1'
        ):
            raise ExchangeError('54079', 'Use last price and market execution on a perpetual')
        change = ratio(fields[name])
        rising = order.buying == (leg == 'tp')
        if (change > 0) != rising or change <= -UNIT:
            raise ExchangeError('54078', 'Invalid ratio for the entry direction')


def resolve(order: Order, tick: int, fields: dict[str, str]) -> None:
    """Round once to the simulator's tick, leaving the submitted ratios intact on the order."""
    for leg in LEGS:
        value = fields.pop(leg + 'TriggerRatio', None)
        if value is not None:
            # value / filled is in quote per base. Do not truncate the average first.
            numerator = order.value * (UNIT + ratio(value))
            grid = order.filled * tick
            ticks = (2 * numerator + grid) // (2 * grid)
            fields[leg + 'TriggerPx'] = fmt(ticks * tick)


def replace_mode(fields: dict[str, str], changes: dict[str, str], leg: str) -> None:
    prefix = 'new' + leg.capitalize() + 'Trigger'
    if prefix + 'Px' in changes and prefix + 'Ratio' in changes:
        raise ExchangeError('51000', 'Specify either a new trigger price or a ratio')
    if prefix + 'Px' in changes:
        fields.pop(leg + 'TriggerRatio', None)
    elif prefix + 'Ratio' in changes:
        fields.pop(leg + 'TriggerPx', None)
