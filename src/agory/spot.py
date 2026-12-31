"""Spot reservations and two-sided settlement in the incoming asset."""

from dataclasses import replace
from typing import TYPE_CHECKING

from agory import swap
from agory.ledger import FEES, Ledger
from agory.models import UNIT, ExchangeError, Movement, multiply


if TYPE_CHECKING:
    from agory.book import Order, Plan
    from agory.models import Instrument, Trade


def reserve(ledger: Ledger, market: Instrument, order: Order, plan: Plan) -> Order:
    ccy = market.quote if order.buying else market.base
    if order.kind == 'market':
        cost = sum(multiply(m.maker.price, m.size) for m in plan.actions)
        funds = (order.budget or cost) if order.buying else order.size
    else:
        funds = multiply(order.price, order.remaining) if order.buying else order.remaining
    if ccy == swap.CCY:
        swap.check_collateral(ledger, order.owner, funds, require_mark=True)
    ledger._post('reserve', order.id, [Movement(order.owner, ccy, -funds, funds)])
    return replace(order, held=funds)


def release(ledger: Ledger, market: Instrument, order: Order) -> Order:
    ccy = market.quote if order.buying else market.base
    ledger._post('release', order.id, [Movement(order.owner, ccy, order.held, -order.held)])
    return replace(order, held=0)


def settle(
    ledger: Ledger, market: Instrument, maker: Order, taker: Order, trade: Trade
) -> tuple[Order, Order]:
    if (market.quote if maker.buying else market.base) == swap.CCY:
        # A resting order can predate a loss. Its hold has already left available.
        try:
            swap.check_collateral(ledger, maker.owner, 0, require_mark=True)
        except ExchangeError as exc:
            raise swap.InsolventOrderError(maker) from exc
    swap.observe(ledger, market, maker, taker, trade)
    buy, sell = (maker, taker) if maker.buying else (taker, maker)
    qty = trade.size
    cost = multiply(trade.price, qty)
    reserved = multiply(buy.price, qty) if buy.price else cost
    if reserved < cost or buy.held < reserved or sell.held < qty:
        raise ExchangeError('51008', 'Insufficient order reservation')
    buyer_fee = qty * (market.maker if maker.buying else market.taker) // UNIT
    seller_fee = cost * (market.taker if maker.buying else market.maker) // UNIT
    ledger._post(
        'trade',
        trade.id,
        [
            Movement(buy.owner, market.quote, reserved - cost, -reserved),
            Movement(sell.owner, market.quote, cost - seller_fee),
            Movement(FEES, market.quote, seller_fee),
            Movement(sell.owner, market.base, 0, -qty),
            Movement(buy.owner, market.base, qty - buyer_fee),
            Movement(FEES, market.base, buyer_fee),
        ],
    )
    buy = replace(buy, held=buy.held - reserved, fee=buy.fee + buyer_fee, fee_ccy=market.base)
    sell = replace(sell, held=sell.held - qty, fee=sell.fee + seller_fee, fee_ccy=market.quote)
    return (buy, sell) if maker.buying else (sell, buy)
