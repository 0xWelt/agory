"""Serialized order lifecycle with price-time priority and atomic settlement."""

import re
from dataclasses import replace
from typing import TypedDict, Unpack

from agory import (
    attached,
    bands,
    chase,
    iceberg,
    market_orders,
    opening,
    pending,
    rpi,
    split,
    spot,
    swap,
    take_profit,
    trigger,
)
from agory.book import STP_MODES, Attachment, Order, Plan, plan, validate_kind
from agory.conditions import Trigger
from agory.models import (
    ExchangeError,
    Execution,
    Fill,
    Instrument,
    Receipt,
    RpiRules,
    Trade,
    fixed,
    multiply,
)


class OrderOptions(TypedDict, total=False):
    ban_amend: bool
    rpi_taker_access: bool
    rpi_px_round: bool
    amend_price: bool
    attachments: tuple[Attachment, ...]


class Exchange(swap.SwapLedger):
    def _open_due(self, now: int) -> None:
        opening.advance(self, now)

    def tick(self) -> Receipt:
        return swap.tick(self)

    def set_stp_mode(self, owner: str, mode: str) -> None:
        """Configure the default for future taker instructions on a local account."""
        if mode not in STP_MODES:
            raise ExchangeError('51000', 'Invalid self-trade prevention mode')
        with self.store.transaction(write=True):
            current = self.account(owner)
            if current.master:
                raise ExchangeError('59500', 'Only the API key of the main account has permission.')
            if current.stp_mode != mode:
                self.store.put(owner, replace(current, stp_mode=mode), owner=owner)

    def configure_rpi(
        self,
        symbol: str,
        makers: tuple[str, ...] | None,
        *,
        levels: int = 4,
        bps: int = 20,
        limit: int = 0,
        excluded: tuple[str, ...] = (),
        delay_ms: int = 0,
    ) -> None:
        """Opt a local USDT market into RPI. A None roster disables it."""
        if (
            any(type(n) is not int or n < 0 for n in (levels, bps, limit, delay_ms))
            or bps >= 10_000
        ):
            raise ValueError('Expected nonnegative counts and a price band below 10000 bps')
        with self.store.transaction(write=True):
            market = self.instrument(symbol)
            if market.quote != 'USDT':
                raise ValueError('RPI minimum notionals require a USDT market')
            rules = (
                None
                if makers is None
                else RpiRules(tuple(makers), levels, bps, limit, tuple(excluded), delay_ms)
            )
            if rules == market.rpi:
                return
            book = self.store.book(symbol)
            if book.rpi_bids.prices or book.rpi_asks.prices:
                raise ValueError('Cancel resting RPI orders before changing the roster')
            if rules:
                for owner in (*rules.makers, *rules.excluded):
                    self.account(owner)
            self.store.put(symbol, replace(market, rpi=rules), symbol=symbol)

    def set_depth_protection(self, symbol: str, *, enabled: bool) -> Instrument:
        """Operator control for the SWAP post-only window. No depth threshold is inferred."""
        with self.store.transaction(write=True):
            market = self.instrument(symbol)
            if not isinstance(enabled, bool) or not market.swap or not market.enabled:
                raise ValueError('Expected an enabled perpetual and a boolean')
            if market.depth_protection == enabled:
                return market
            updated = replace(market, depth_protection=enabled)
            self.store.put(symbol, updated, symbol=symbol)
            return updated

    def set_market_enabled(self, symbol: str, *, enabled: bool) -> Instrument:
        """Change listing state without stranding orders or open risk."""
        with self.store.transaction(write=True):
            market = self.instrument(symbol)
            if market.enabled == enabled:
                return market
            if (
                enabled
                and market.swap
                and not self.instrument(symbol.removesuffix('-SWAP')).enabled
            ):
                raise ExchangeError('51000', 'Resume the spot market first')
            if not enabled:
                if (
                    self.store.records(Trigger, symbol=symbol, active=True, limit=1)
                    or self.orders(symbol=symbol, limit=1)
                    or self.store.records(swap.Position, symbol=symbol, active=True, limit=1)
                ):
                    raise ExchangeError('51000', 'Cancel orders and close positions first')
                derivative = self.store.get(Instrument, symbol + '-SWAP')
                if derivative and derivative.enabled:
                    raise ExchangeError('51000', 'Suspend the swap market first')
            updated = replace(market, enabled=enabled, depth_protection=False)
            self.store.put(symbol, updated, symbol=symbol)
            return updated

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
            order = self.store.client_order(owner, client_id, symbol)
        if not order or order.owner != owner or (symbol and order.symbol != symbol):
            raise ExchangeError('51603', 'Order does not exist')
        return order

    def order_book(self, symbol: str, limit: int = 20) -> dict[str, list[tuple[int, int, int]]]:
        with self.store.transaction():
            self.instrument(symbol)
            return self.store.book(symbol).depth(limit)

    def trades(self, symbol: str, *, limit: int = 100, before: int | None = None) -> list[Trade]:
        return self.store.records(Trade, symbol=symbol, active=True, limit=limit, before=before)

    def fills(
        self, owner: str, symbol: str | None = None, *, limit: int = 100, before: int | None = None
    ) -> list[Fill]:
        return self.store.records(Fill, owner=owner, symbol=symbol, limit=limit, before=before)

    def _save(self, order: Order, *, exits: list[Order] | None = None) -> None:
        if order.linked_stop:
            take_profit.on_take(self, order)
        if order.source == chase.SOURCE:
            # Preserve the adjacent Order/Fill events used by the private stream.
            chase.on_child(self, order)
        elif order.source == '13' and order.kind == 'limit':
            iceberg.on_child(self, order)
        if order.attachments and not order.active:
            if attached.resting(order):
                # A newly resting exit must not trade against this parent or
                # interfere with the remaining actions in the current sweep.
                self.store.put(
                    order.id, order, owner=order.owner, symbol=order.symbol, active=False
                )
                if exits is not None:
                    exits.append(order)
                else:
                    attached.after_sweep(self, order)
                return
            order = attached.finish(self, order)
        self.store.put(order.id, order, owner=order.owner, symbol=order.symbol, active=order.active)

    def _cancel(self, order: Order, reason: str, *, exits: list[Order] | None = None) -> None:
        if not order.active:
            raise ExchangeError('51400', 'Order already completed')
        market = self.instrument(order.symbol)
        canceled = (swap if market.swap else spot).release(self, market, order)
        self._save(
            replace(canceled, state='canceled', reason=reason, updated=self.store.clock()),
            exits=exits,
        )

    def _cancel_for_risk(self, p: swap.Position, now: int) -> None:
        # Ordinary cancellations can retire a paired stop or a chase strategy.
        # Read the remaining parents only after processing those child events.
        for order in self.orders(p.owner):
            if swap.cancel_for_risk(self, p, order):
                # An isolated opening order released for cross risk still
                # protects its already filled quantity on the unrelated leg.
                reason = (
                    'insufficient_margin'
                    if p.mode == 'cross' and order.mode == 'isolated'
                    else 'liquidation'
                )
                self._cancel(order, reason)
        for item in self.store.records(Trigger, owner=p.owner, active=True):
            if not swap.cancel_for_risk(self, p, item):
                continue
            stopped = replace(item, state='canceled', updated=now, request='', amendment='')
            if stopped.ice:
                iceberg.stop(self, stopped, 'liquidation')
            else:
                trigger.save(self, stopped)

    def cancel_order(self, owner: str, order_id: str, *, command_id: str | None = None) -> Receipt:
        def cancel() -> str:
            self.account(owner)
            self._cancel(self.get_order(owner, order_id), 'user')
            return order_id

        return self.store.execute(
            owner, command_id, ['cancel', order_id], cancel, on_opening=self._open_due
        )

    def amend_order(
        self,
        owner: str,
        order_id: str,
        *,
        price: str | None = None,
        size: str | None = None,
        cancel_on_fail: bool = False,
        amend_price: bool = False,
        rpi_taker_access: bool = False,
        rpi_px_round: bool = False,
        request_id: str = '',
        attachments: tuple[Attachment, ...] = (),
        command_id: str | None = None,
    ) -> Receipt:
        """Amend total size. A price change or increase loses time priority."""
        if not all(isinstance(x, bool) for x in (amend_price, rpi_taker_access, rpi_px_round)):
            raise ExchangeError('51000', 'Invalid price adjustment')
        original: Order | None = None

        def amend() -> str:
            nonlocal original
            self.account(owner)
            current = self.get_order(owner, order_id)
            if not current.active:
                raise ExchangeError('51503', 'Order already completed')
            original = current
            if current.kind == 'market' or current.source in (chase.SOURCE, '13'):
                raise ExchangeError('51506', 'Order modification unavailable for the order type.')
            if price is None and size is None and not attachments:
                raise ExchangeError('51000', 'Missing new price or size')
            if not re.fullmatch('[a-zA-Z0-9]{0,32}', request_id):
                raise ExchangeError('51000', 'Invalid amendment ID')
            if isinstance(price, str) and len(price) > 32:
                raise ExchangeError('51514', 'Amended price exceeds 32 characters')
            px = current.price if price is None else fixed(price)
            qty = current.size if size is None else fixed(size)
            market = self.instrument(current.symbol)
            market.require_trading(current.kind)
            rounded = False
            if current.kind == 'rpi':
                if attachments:
                    raise ExchangeError('54040', 'RPI orders cannot include TP/SL')
                offered = rpi.price(
                    self.store.book(market.symbol),
                    market,
                    replace(current, price=px, size=qty),
                    round_price=rpi_px_round,
                    check_size=size is not None,
                    amend=True,
                )
                if not offered:
                    raise ExchangeError('51511', 'RPI amendment violates post-only pricing')
                rounded = offered != px
                px = bands.check(self, market, current.side, offered, False)
            elif price is not None:
                px = bands.check(self, market, current.side, px, amend_price)
            updated = replace(
                current,
                updated=self.store.clock(),
                request_id=request_id,
                amend_result='0',
                rpi_access=rpi.access(market, owner, current.kind, rpi_taker_access),
                rpi_rounded=rounded,
            )
            if attachments or current.attachments:
                updated = attached.amend(
                    self, market, replace(updated, price=px, size=qty), attachments
                )
                updated = replace(updated, price=current.price, size=current.size)
            if qty <= current.filled:
                released = (swap if market.swap else spot).release(self, market, updated)
                self._save(
                    replace(released, size=current.filled, state='filled', reason='amend_to_filled')
                )
                return order_id
            market.validate(px, qty)
            priority = (
                current.priority
                if px == current.price and qty <= current.size
                else self.store.sequence + 1
            )
            released = (swap if market.swap else spot).release(self, market, updated)
            amended = replace(released, price=px, size=qty, priority=priority)
            self._submit(market, amended)
            return order_id

        def failed() -> None:
            if original is not None and cancel_on_fail:
                self._cancel(
                    replace(original, request_id=request_id, amend_result=''), 'amend_failed'
                )

        return self.store.execute(
            owner,
            command_id,
            ['amend', order_id, price, size, cancel_on_fail, request_id]
            + (['pxAmendType'] if amend_price else [])
            + (['rpiTakerAccess'] if rpi_taker_access else [])
            + (['rpiPxRound'] if rpi_px_round else [])
            + [dict(i.fields) for i in attachments],
            amend,
            on_failure=failed,
            on_opening=self._open_due,
        )

    def close_position(
        self,
        owner: str,
        symbol: str,
        mode: str,
        *,
        pos_side: str = 'net',
        auto_cancel: bool = False,
        client_id: str = '',
        tag: str = '',
        command_id: str | None = None,
    ) -> Receipt:
        """Close the current leg at market using the position size under the writer lock."""

        def close() -> str:
            account = self.account(owner)
            account.require_futures()
            market = self.instrument(symbol)
            market.require_trading()
            p = self.store.get(swap.Position, swap.key(owner, symbol, mode, pos_side))
            if not market.swap or not p or not p.size:
                raise ExchangeError('51023', 'Position does not exist')
            if (
                not re.fullmatch('[a-zA-Z0-9]{0,32}', client_id)
                or not re.fullmatch('[a-zA-Z0-9]{0,16}', tag)
                or not isinstance(auto_cancel, bool)
            ):
                raise ExchangeError('51000', 'Invalid close parameters')
            for order in self.orders(owner):
                if client_id and order.client_id == client_id:
                    raise ExchangeError('51016', 'Client ID already in use')
                if (order.symbol, order.mode, order.pos_side) == (
                    symbol,
                    mode,
                    pos_side,
                ) and swap.closing(p, order):
                    if not auto_cancel:
                        raise ExchangeError('51115', 'Cancel closing orders first')
                    self._cancel(order, 'close_position')
            seq = self.store.sequence + 1
            now = self.store.clock()
            order = Order(
                str(seq),
                owner,
                symbol,
                'sell' if p.size > 0 else 'buy',
                0,
                abs(p.size),
                seq,
                now,
                now,
                'market',
                client_id,
                stp=account.stp_mode,
                master=account.master,
                tag=tag,
                mode=mode,
                pos_side=pos_side,
                reduce_only=True,
            )
            self._submit(market, order)
            return order.id

        return self.store.execute(
            owner,
            command_id,
            ['close_position', symbol, mode, pos_side, auto_cancel, client_id, tag],
            close,
        )

    def _submit(self, market: Instrument, order: Order, *, ban_amend: bool = False) -> None:
        if not order.amend_result:
            pending.admit(self, order.owner, order.symbol)
        first = self.store.sequence
        priced = market_orders.price(self, market, order)
        matched = self._match(market, priced, ban_amend=ban_amend)
        if matched.actions:
            self._check_triggers(first)

    def _check_triggers(self, first: int | None = None) -> None:
        if first is None:
            trigger.reprice(self)
        else:
            trigger.on_trades(self, first)

    def _reprice(self, market: Instrument, order: Order, px: int, now: int) -> None:
        db = self.store.db
        db.execute('SAVEPOINT order_follow')
        first = self.store.sequence
        try:
            bands.check(self, market, order.side, px, False)
            released = swap.release(self, market, order)
            updated = replace(released, price=px, priority=self.store.sequence + 1, updated=now)
            matched = self._match(market, updated, ban_amend=False)
        except ExchangeError:
            # A higher price may require additional collateral. Keep the old,
            # funded quote intact if it is not possible to move.
            db.execute('ROLLBACK TO order_follow')
            return
        finally:
            if db.in_transaction:
                db.execute('RELEASE order_follow')
        if matched.actions:
            self._check_triggers(first)

    def _match(self, market: Instrument, order: Order, *, ban_amend: bool) -> Plan:
        # If a resting order lost its collateral, roll back the whole attempted
        # sweep before replanning, including all previous fills. FOK stays atomic.
        while True:
            prepared, matched = self._prepare(market, order, ban_amend=ban_amend)
            self.store.db.execute('SAVEPOINT sweep')
            try:
                self._execute(market, prepared, matched)
            except swap.InsolventOrderError as error:
                if error.order_id == order.id:
                    raise
                self.store.db.execute('ROLLBACK TO sweep')
                self._cancel(self.get_order(error.owner, error.order_id), 'insufficient_margin')
            else:
                return matched
            finally:
                # An automatic SQLite rollback has already removed all savepoints.
                if self.store.db.in_transaction:
                    self.store.db.execute('RELEASE sweep')

    def _record_fill(
        self,
        previous: Order,
        paid: Order,
        trade: Execution,
        *,
        maker: bool | None,
        exits: list[Order] | None,
        partial: bool = False,
    ) -> Order:
        filled = paid.filled + trade.size
        order = replace(
            paid,
            updated=trade.time,
            filled=filled,
            value=paid.value + trade.notional,
            state='filled' if filled == paid.size and not partial else 'partially_filled',
        )
        if not order.active and order.held:
            market = self.instrument(order.symbol)
            order = (swap if market.swap else spot).release(self, market, order)
        if order.tp_group:
            split.filled(self, order, trade.size)
        self._save(order, exits=exits)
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
            paid.pnl - previous.pnl,
            rpi=trade.rpi,
        )
        self.store.put(fill.id, fill, owner=order.owner, symbol=order.symbol)
        return order

    def _execute(
        self, market: Instrument, taker: Order, matched: Plan, *, liquidation_mark: int = 0
    ) -> None:
        settlement = swap if market.swap else spot
        taker = settlement.reserve(self, market, taker, matched)
        # A crossing post-only order was never available to takers. Record
        # only the terminal notification, including when it had protection.
        if matched.cancel_reason == 'post_only':
            self._cancel(taker, 'post_only')
            return
        self._save(taker)
        self._sweep(market, taker, matched, liquidation_mark)

    def _sweep(
        self, market: Instrument, taker: Order, matched: Plan, liquidation_mark: int = 0
    ) -> None:
        """Settle the plan for an order whose funds are already reserved."""
        exits: list[Order] | None = [] if market.swap and matched.actions else None
        clearance = (
            swap.clearance_rate(taker.symbol, liquidation_mark, matched.filled)
            if taker.liquidation
            else 0
        )
        for action in matched.actions:
            maker = action.maker
            if action.cancel_maker:
                self._cancel(maker, 'self_trade', exits=exits)
                continue
            trade = Trade(
                str(self.store.sequence + 1),
                market.symbol,
                self.store.clock(),
                maker.price,
                action.size,
                taker.side,
                rpi=maker.kind == 'rpi',
            )
            self.store.put(trade.id, trade, symbol=market.symbol)
            if market.swap:
                paid_maker, paid_taker = swap.settle(self, market, maker, taker, trade, clearance)
            else:
                paid_maker, paid_taker = spot.settle(self, market, maker, taker, trade)
            self._record_fill(maker, paid_maker, trade, maker=True, exits=exits)
            taker = self._record_fill(
                taker,
                paid_taker,
                trade,
                maker=False,
                exits=exits,
                partial=bool(matched.cancel_reason),
            )
        if matched.cancel_reason and taker.active:
            self._cancel(taker, matched.cancel_reason, exits=exits)
        if exits:
            for parent in exits:
                attached.after_sweep(self, parent)

    def _prepare(self, market: Instrument, order: Order, *, ban_amend: bool) -> tuple[Order, Plan]:
        validate_kind(order)
        # Strategy children can enter here without going through place_order.
        market.require_trading(order.kind)
        market.validate(
            order.price or market.tick,
            order.size if not order.budget and not order.reduce_only else market.minimum,
        )
        if order.reduce_only and order.size % market.lot:
            raise ExchangeError('51121', 'Invalid order size')
        if (market.limit_amount or market.opening) and order.kind != 'market' and order.price:
            market.check_amount(multiply(order.price, order.size), market=False)
        if market.collecting:
            return order, Plan(())
        book = self.store.book(order.symbol)
        if market.swap:
            matched = plan(order, book, market.lot)
        else:
            order, matched = spot.prepare(self, market, order, book, ban_amend=ban_amend)
        if order.amend_result and matched.cancel_reason == 'post_only':
            raise ExchangeError('51511', 'Amended post-only order would take liquidity')
        return order, matched

    def _quote_improvement(self, market: Instrument, order: Order, *, rounding: bool) -> str:
        validate_kind(order)
        proposed = rpi.price(
            self.store.book(order.symbol), market, order, round_price=rounding, check_size=True
        )
        if not proposed:
            self._save(replace(order, state='canceled', reason='rpi_price'))
            return order.id
        px = bands.check(self, market, order.side, proposed, False)
        self._submit(market, replace(order, price=px, rpi_rounded=px != order.price))
        return order.id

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
        stp: str | None = None,
        tag: str = '',
        mode: str = 'cash',
        pos_side: str = 'net',
        reduce_only: bool = False,
        **options: Unpack[OrderOptions],
    ) -> Receipt:
        if options.keys() - OrderOptions.__optional_keys__:
            raise ExchangeError('51000', 'Unknown order control')
        ban_amend = options.get('ban_amend', False)
        amend_price = options.get('amend_price', False)
        access = options.get('rpi_taker_access', False)
        rounding = options.get('rpi_px_round', False)
        attachments = options.get('attachments', ())
        if not re.fullmatch('[a-zA-Z0-9]{0,32}', client_id) or not re.fullmatch(
            '[a-zA-Z0-9]{0,16}', tag
        ):
            raise ExchangeError('51000', 'Invalid client ID or tag')
        derivative = symbol.endswith('-SWAP') and symbol.count('-') == 2
        if (
            not isinstance(reduce_only, bool)
            or not isinstance(ban_amend, bool)
            or not isinstance(access, bool)
            or not isinstance(rounding, bool)
            or not isinstance(amend_price, bool)
            or (ban_amend and (derivative or kind != 'market'))
            or (derivative and target)
            or (not derivative and (mode != 'cash' or pos_side != 'net' or reduce_only))
        ):
            raise ExchangeError('51000', 'Invalid order parameters')
        quantity = fixed(size)
        if kind == 'optimal_limit_ioc':
            if not derivative or price is not None:
                raise ExchangeError('51000', 'Expected a swap order without px')
            px = 0
        elif kind == 'market':
            if price or target not in ('', 'base_ccy', 'quote_ccy'):
                raise ExchangeError('51000', 'Invalid market price or target')
            target = target or ('quote_ccy' if side == 'buy' and not derivative else 'base_ccy')
            px = 0
        else:
            if target:
                raise ExchangeError('51000', 'Target only applies to market orders')
            px = fixed(price or '')

        def place() -> str:
            account = self.account(owner)
            market = self.instrument(symbol)
            if market.swap:
                account.require_futures()
            if market.depth_protection or market.opening:
                market.require_trading(kind)
            if client_id:
                # Reuse is allowed only once the previous order is terminal.
                # Check across products under the same lock as the placement.
                previous = self.store.client_order(owner, client_id)
                if previous and previous.active:
                    raise ExchangeError('51016', 'Client ID already in use')
            seq = self.store.sequence + 1
            now = self.store.clock()
            order = Order(
                str(seq),
                owner,
                symbol,
                side,
                bands.aggressive(self, market, side, now)
                if kind == 'optimal_limit_ioc'
                else px
                if kind == 'rpi'
                else bands.check(self, market, side, px, amend_price),
                quantity,
                seq,
                now,
                now,
                kind,
                client_id,
                account.stp_mode if stp is None else stp,
                master=account.master,
                budget=quantity if target == 'quote_ccy' else 0,
                tag=tag,
                mode=mode,
                pos_side=pos_side,
                reduce_only=reduce_only,
                quote_fee=side == 'buy' and account.fee_type == '1',
                rpi_access=rpi.access(market, owner, kind, access),
            )
            if kind == 'rpi':
                return self._quote_improvement(
                    market, replace(order, attachments=attachments), rounding=rounding
                )
            if attachments:
                order = attached.prepare(self, market, order, attachments)
            self._submit(market, order, ban_amend=ban_amend)
            return order.id

        request: list[object] = (
            [
                'place',
                symbol,
                side,
                quantity,
                px,
                kind,
                target,
                client_id,
                stp if stp is not None else 'cancel_maker',
                tag,
            ]
            + ([mode, pos_side, reduce_only] if derivative else [])
            + (['banAmend'] if ban_amend else [])
            + (['pxAmendType'] if amend_price else [])
            + (['rpiTakerAccess'] if access else [])
            + (['rpiPxRound'] if rounding else [])
            + [dict(i.fields) for i in attachments]
        )
        # Old receipts conflated the default with an explicit cancel_maker.
        # Keep them retryable, but record the distinction on new commands.
        legacy = None
        if command_id and stp in (None, 'cancel_maker'):
            legacy = request
            request = [*request, ['stpMode', stp]]
        return self.store.execute(
            owner, command_id, request, place, legacy_request=legacy, on_opening=self._open_due
        )
