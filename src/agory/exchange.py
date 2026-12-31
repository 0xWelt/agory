"""Serialized order lifecycle with price-time priority and atomic settlement."""

import re
from dataclasses import replace

from agory import spot
from agory.book import Order, Plan, depth, plan, validate_kind
from agory.ledger import Ledger
from agory.models import ExchangeError, Fill, Instrument, Receipt, Trade, fixed, multiply


class Exchange(Ledger):
    def orders(
        self,
        owner: str | None = None,
        symbol: str | None = None,
        *,
        active: bool | None = True,
        limit: int = -1,
    ) -> list[Order]:
        return self.store.records(Order, owner=owner, symbol=symbol, active=active, limit=limit)

    def get_order(
        self, owner: str, order_id: str = '', *, client_id: str = '', symbol: str = ''
    ) -> Order:
        order = None
        if order_id:
            order = self.store.get(Order, order_id)
        elif client_id:
            order = next(
                (
                    o
                    for o in self.orders(owner, symbol or None, active=None)
                    if o.client_id == client_id
                ),
                None,
            )
        if not order or order.owner != owner or (symbol and order.symbol != symbol):
            raise ExchangeError('51603', 'Order does not exist')
        return order

    def order_book(self, symbol: str, limit: int = 20) -> dict[str, list[tuple[int, int, int]]]:
        self.instrument(symbol)
        return depth(self.orders(symbol=symbol), limit)

    def trades(self, symbol: str, *, limit: int = 100, before: int | None = None) -> list[Trade]:
        return self.store.records(Trade, symbol=symbol, limit=limit, before=before)

    def fills(
        self, owner: str, symbol: str | None = None, *, limit: int = 100, before: int | None = None
    ) -> list[Fill]:
        return self.store.records(Fill, owner=owner, symbol=symbol, limit=limit, before=before)

    def _save(self, order: Order) -> None:
        self.store.put(order.id, order, owner=order.owner, symbol=order.symbol, active=order.active)

    def _cancel(self, order: Order, reason: str) -> None:
        if not order.active:
            raise ExchangeError('51401', 'Order already completed')
        canceled = spot.release(self, self.instrument(order.symbol), order)
        self._save(replace(canceled, state='canceled', reason=reason, updated=self.store.clock()))

    def cancel_order(self, owner: str, order_id: str, *, command_id: str | None = None) -> Receipt:
        def cancel() -> str:
            self.account(owner)
            self._cancel(self.get_order(owner, order_id), 'user')
            return order_id

        return self.store.execute(owner, command_id, ['cancel', order_id], cancel)

    def amend_order(
        self,
        owner: str,
        order_id: str,
        *,
        price: str | None = None,
        size: str | None = None,
        cancel_on_fail: bool = False,
        request_id: str = '',
        command_id: str | None = None,
    ) -> Receipt:
        """Amend total size. A price change or increase loses time priority."""
        original: Order | None = None

        def amend() -> str:
            nonlocal original
            self.account(owner)
            current = self.get_order(owner, order_id)
            if not current.active:
                raise ExchangeError('51502', 'Order already completed')
            original = current
            if price is None and size is None:
                raise ExchangeError('51000', 'Missing new price or size')
            if not re.fullmatch('[a-zA-Z0-9]{0,32}', request_id):
                raise ExchangeError('51000', 'Invalid amendment ID')
            px = current.price if price is None else fixed(price)
            qty = current.size if size is None else fixed(size)
            if qty < current.filled:
                raise ExchangeError('51503', 'New size is below executed size')
            market = self.instrument(current.symbol)
            updated = replace(
                current, updated=self.store.clock(), request_id=request_id, amend_result='0'
            )
            if qty == current.filled:
                self._cancel(updated, 'amend_to_filled')
                return order_id
            market.validate(px, qty)
            priority = (
                current.priority
                if px == current.price and qty <= current.size
                else self.store.sequence + 1
            )
            released = spot.release(self, market, updated)
            amended = replace(released, price=px, size=qty, priority=priority)
            order, matched = self._prepare(market, amended)
            self._execute(market, order, matched)
            return order_id

        def failed() -> None:
            if original is not None and cancel_on_fail:
                self._cancel(
                    replace(original, request_id=request_id, amend_result='-1'), 'amend_failed'
                )

        return self.store.execute(
            owner,
            command_id,
            ['amend', order_id, price, size, cancel_on_fail, request_id],
            amend,
            on_failure=failed,
        )

    def _record_fill(
        self, previous: Order, paid: Order, trade: Trade, *, maker: bool, partial: bool = False
    ) -> Order:
        filled = paid.filled + trade.size
        order = replace(
            paid,
            updated=trade.time,
            filled=filled,
            value=paid.value + multiply(trade.price, trade.size),
            state='filled' if filled == paid.size and not partial else 'partially_filled',
        )
        if not order.active and order.held:
            order = spot.release(self, self.instrument(order.symbol), order)
        self._save(order)
        fill = Fill(
            str(self.store.sequence + 1),
            trade.id,
            order.id,
            order.owner,
            order.symbol,
            order.side,
            trade.price,
            trade.size,
            trade.time,
            maker,
            paid.fee - previous.fee,
            paid.fee_ccy,
        )
        self.store.put(fill.id, fill, owner=order.owner, symbol=order.symbol)
        return order

    def _execute(self, market: Instrument, taker: Order, matched: Plan) -> None:
        taker = spot.reserve(self, market, taker, matched)
        self._save(taker)
        for action in matched.actions:
            maker = action.maker
            if action.cancel_maker:
                self._cancel(maker, 'self_trade')
                continue
            trade = Trade(
                str(self.store.sequence + 1),
                market.symbol,
                self.store.clock(),
                maker.price,
                action.size,
                taker.side,
            )
            self.store.put(trade.id, trade, symbol=market.symbol)
            paid_maker, paid_taker = spot.settle(self, market, maker, taker, trade)
            self._record_fill(maker, paid_maker, trade, maker=True)
            taker = self._record_fill(
                taker, paid_taker, trade, maker=False, partial=bool(matched.cancel_reason)
            )
        if matched.cancel_reason and taker.active:
            self._cancel(taker, matched.cancel_reason)

    def _prepare(self, market: Instrument, order: Order) -> tuple[Order, Plan]:
        validate_kind(order)
        market.validate(
            order.price or market.tick, order.size if not order.budget else market.minimum
        )
        book = self.orders(symbol=order.symbol)
        if order.budget:
            capacity = sum(o.remaining for o in book if o.side != order.side)
            order = replace(order, size=capacity)
        matched = plan(order, book, market.lot)
        if order.budget:
            if matched.filled < market.minimum:
                raise ExchangeError('51020', 'Budget too small or book empty')
            if order.buying and self.balance(order.owner, market.quote).available < order.budget:
                raise ExchangeError('51008', 'Insufficient balance')
            # Quote-denominated market orders report sz in quote units and fills in base.
            order = replace(order, size=matched.filled)
        return order, matched

    def place_order(
        self,
        owner: str,
        symbol: str,
        *,
        side: str,
        size: str,
        price: str | None = None,
        kind: str = 'limit',
        target: str = '',
        client_id: str = '',
        command_id: str | None = None,
        stp: str = 'cancel_maker',
        tag: str = '',
    ) -> Receipt:
        if not re.fullmatch('[a-zA-Z0-9]{0,32}', client_id) or not re.fullmatch(
            '[a-zA-Z0-9]{0,16}', tag
        ):
            raise ExchangeError('51000', 'Invalid client ID or tag')
        quantity = fixed(size)
        if kind == 'market':
            if price or target not in ('', 'base_ccy', 'quote_ccy'):
                raise ExchangeError('51000', 'Invalid market price or target')
            target = target or ('quote_ccy' if side == 'buy' else 'base_ccy')
            px = 0
        else:
            if target:
                raise ExchangeError('51000', 'Target only applies to market orders')
            px = fixed(price or '')

        def place() -> str:
            self.account(owner)
            market = self.instrument(symbol)
            if client_id and any(o.client_id == client_id for o in self.orders(owner)):
                raise ExchangeError('51016', 'Client ID already in use')
            seq = self.store.sequence + 1
            now = self.store.clock()
            order = Order(
                str(seq),
                owner,
                symbol,
                side,
                px,
                quantity,
                seq,
                now,
                now,
                kind,
                client_id,
                stp,
                budget=quantity if target == 'quote_ccy' else 0,
                tag=tag,
            )
            order, matched = self._prepare(market, order)
            self._execute(market, order, matched)
            return order.id

        return self.store.execute(
            owner,
            command_id,
            ['place', symbol, side, quantity, px, kind, target, client_id, stp, tag],
            place,
        )
