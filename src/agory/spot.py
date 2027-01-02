"""Spot reservations and balanced settlement with per-account fee currency."""

from dataclasses import replace
from typing import TYPE_CHECKING

from agory import bands, swap
from agory.book import Plan, plan
from agory.ledger import FEES, Ledger
from agory.models import UNIT, ExchangeError, Movement, multiply


if TYPE_CHECKING:
    from agory.book import Order, OrderBook
    from agory.models import Instrument, Trade


def spending_limit(funds: int, rate: int) -> int:
    """Largest notional whose value plus the truncated fee fits this balance."""
    return ((funds + 1) * UNIT - 1) // (UNIT + rate)


def _hold_fee(market: Instrument, order: Order, matched: Plan) -> int:
    # A crossing limit can take first and then rest at a different fee rate.
    taken = sum(multiply(m.maker.price, m.size) * market.taker // UNIT for m in matched.actions)
    if matched.cancel_reason or not order.price:
        return taken
    remaining = multiply(order.price, order.remaining - matched.filled)
    return taken + remaining * market.maker // UNIT


def fit_market_order(
    ledger: swap.SwapLedger, market: Instrument, order: Order, matched: Plan
) -> Order:
    """Reduce only for a funding shortfall. Lack of liquidity is still a partial execution."""
    ccy = market.quote if order.buying else market.base
    funds = (
        swap.free_collateral(ledger, order.owner)
        if ccy == swap.CCY
        else ledger.balance(order.owner, ccy).available
    )
    if order.quote_fee:
        funds = spending_limit(funds, market.taker)
    if not funds:
        if ccy == swap.CCY:
            swap.check_collateral(ledger, order.owner, 0, require_mark=True)
        raise ExchangeError('51008', 'Insufficient balance', sub_code='1000')

    # An order expressed in the currency being spent can be capped directly.
    if order.buying and order.budget:
        return replace(order, budget=funds) if funds < order.budget else order
    if not order.buying and not order.budget:
        if funds < market.minimum:
            raise ExchangeError('51008', 'Insufficient balance', sub_code='1000')
        return replace(order, size=funds - funds % market.lot) if funds < order.size else order

    # For a target in the currency received, walk the actual fills in priority order.
    # A canceled self-match spends nothing. Stay on the lot grid even at the last level.
    base = quote = 0
    for action in matched.actions:
        if action.cancel_maker:
            continue
        price = action.maker.price
        cost = multiply(price, market.lot) if order.buying else market.lot
        size = min(action.size, funds // cost * market.lot)
        base += size
        quote += multiply(price, size)
        if size < action.size:
            if base < market.minimum:
                raise ExchangeError('51008', 'Insufficient balance', sub_code='1000')
            return replace(order, size=base, budget=0 if order.buying else quote)
        funds -= cost * (size // market.lot)
    return order


def _protected(order: Order, book: OrderBook, matched: Plan) -> bool:
    # Estimate the fill as a single volume-weighted price, before settlement
    # and fees. Compare exact products so equality at five percent passes.
    if len(matched.actions) < 2:
        return False
    prices = book.opposite(order).prices
    if not prices:
        return False
    best = abs(prices[0])
    value = quantity = 0
    for action in matched.actions:
        value += action.maker.price * action.size
        quantity += action.size
    reference = best * quantity
    return value * 100 > reference * 105 if order.buying else value * 100 < reference * 95


def prepare(
    ledger: swap.SwapLedger, market: Instrument, order: Order, book: OrderBook, *, ban_amend: bool
) -> tuple[Order, Plan]:
    """Plan a cash sweep against the band before touching collateral or depth."""
    band = 0
    if order.kind == 'market':
        if order.budget and (market.market_amount or market.opening):
            market.check_amount(order.budget, market=True)
        band = bands.aggressive(ledger, market, order.side, ledger.store.clock())
    if order.budget:
        order = replace(order, size=book.available(order))

    # Keep the admission cap out of the order's px and its cash reservation.
    matched = plan(replace(order, price=band) if band else order, book, market.lot)
    if order.kind == 'market' and not ban_amend:
        funded = fit_market_order(ledger, market, order, matched)
        if funded is not order:
            order = funded
            matched = plan(replace(order, price=band) if band else order, book, market.lot)
    if (
        band
        and matched.cancel_reason == 'unfilled'
        and (worst := book.worst(order))
        and (worst > band if order.buying else worst < band)
    ):
        matched = Plan(matched.actions, 'price_limit')
    if (market.market_amount or market.opening) and order.kind == 'market' and not order.budget:
        # A base-sized order has no quote amount. Check all executable lots
        # before any STP cancellation, fill or posting becomes visible.
        market.check_amount(
            sum(multiply(item.maker.price, item.size) for item in matched.actions),
            market=True,
        )
    if _protected(order, book, matched):
        matched = Plan((), 'price_protection')
    if order.budget:
        # A quote-sized trade may encounter only the owner's own quotes.
        protected = matched.cancel_reason in ('price_limit', 'price_protection', 'self_trade')
        filled = matched.filled
        if filled < market.minimum and not protected and (filled or not matched.actions):
            raise ExchangeError('51020', 'Budget too small or book empty')
        if order.buying and ledger.balance(order.owner, market.quote).available < order.budget:
            raise ExchangeError('51008', 'Insufficient balance', sub_code='1000')
        # sz stays in quote currency while fills accumulate in the base currency.
        order = replace(order, size=filled)
    return order, matched


def reserve(ledger: Ledger, market: Instrument, order: Order, plan: Plan) -> Order:
    ccy = market.quote if order.buying else market.base
    if order.kind == 'market':
        cost = sum(multiply(m.maker.price, m.size) for m in plan.actions)
        funds = (order.budget or cost) if order.buying else order.size
    else:
        funds = multiply(order.price, order.remaining) if order.buying else order.remaining
    if order.quote_fee:
        # Until price-time replay at the open, either liquidity role is possible.
        fee = (
            funds * max(market.maker, market.taker) // UNIT
            if market.collecting
            else _hold_fee(market, order, plan)
        )
        available = ledger.balance(order.owner, ccy).available
        if funds <= available < funds + fee:
            raise ExchangeError(
                '51008', 'Insufficient balance for the spot fee in quote currency', sub_code='1020'
            )
        funds += fee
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
    buyer_rate = market.maker if maker.buying else market.taker
    quote_fee = cost * buyer_rate // UNIT if buy.quote_fee else 0
    base_fee = 0 if buy.quote_fee else qty * buyer_rate // UNIT
    if buy.quote_fee:
        if maker.buying:
            # Keep exactly the maker reserve on the remainder, releasing rounding dust.
            remaining = multiply(buy.price, buy.remaining - qty)
            reserved = buy.held - remaining - remaining * market.maker // UNIT
        else:
            reserved += quote_fee
    if reserved < cost + quote_fee or buy.held < reserved or sell.held < qty:
        raise ExchangeError('51008', 'Insufficient order reservation')
    seller_fee = cost * (market.taker if maker.buying else market.maker) // UNIT
    ledger._post(
        'trade',
        trade.id,
        [
            Movement(buy.owner, market.quote, reserved - cost - quote_fee, -reserved),
            Movement(sell.owner, market.quote, cost - seller_fee),
            Movement(FEES, market.quote, seller_fee + quote_fee),
            Movement(sell.owner, market.base, 0, -qty),
            Movement(buy.owner, market.base, qty - base_fee),
            Movement(FEES, market.base, base_fee),
        ],
    )
    buy = replace(
        buy,
        held=buy.held - reserved,
        fee=buy.fee + base_fee + quote_fee,
        fee_ccy=market.quote if buy.quote_fee else market.base,
    )
    sell = replace(sell, held=sell.held - qty, fee=sell.fee + seller_fee, fee_ccy=market.quote)
    return (buy, sell) if maker.buying else (sell, buy)
