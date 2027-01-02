"""Local exchange interface. All money moves through balanced postings."""

import re
from collections import defaultdict
from dataclasses import replace
from typing import TYPE_CHECKING, Self

from agory.depth import DepthView
from agory.history import DAY
from agory.journal import Journal, milliseconds
from agory.models import (
    Account,
    Balance,
    Bill,
    ExchangeError,
    Instrument,
    Movement,
    Opening,
    PreQuote,
    Receipt,
    SubAccount,
    fixed,
)
from agory.ticker import Day, Ticker


if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from agory.market import RecentTrades

ISSUER = '@issuer'
FEES = '@fees'
CLEARING = '@clearing'
INSURANCE = '@insurance'


def asset_code(code: str) -> str:
    if not re.fullmatch('[A-Z0-9]{1,16}', code):
        raise ExchangeError('51000', 'Invalid asset code')
    return code


class Ledger:
    def __init__(
        self,
        path: str | Path = ':memory:',
        *,
        clock: Callable[[], int] = milliseconds,
        _read_only: bool = False,
    ):
        self.store = Journal(path, clock, read_only=_read_only)
        self.last_reprice = 0
        self.next_reprice: int | None = None
        self.premiums: dict[str, tuple[int, int, tuple[int, int]]] = {}
        self.recent: dict[str, RecentTrades] = {}
        self.depths: defaultdict[tuple[str, str], DepthView] = defaultdict(DepthView)
        self.tickers: defaultdict[str, Ticker] = defaultdict(Ticker)
        self.indices: defaultdict[str, Day] = defaultdict(Day)

    @classmethod
    def open(cls, path: str | Path) -> Self:
        return cls(path)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self.store.close()

    def add_spot(
        self,
        symbol: str,
        *,
        tick_size: str = '0.01',
        lot_size: str = '0.000001',
        min_size: str | None = None,
        maker_fee: str = '0',
        taker_fee: str = '0',
        pre_quote: PreQuote | None = None,
    ) -> Instrument:
        base, _, quote = symbol.partition('-')
        now = self.store.clock()
        opening = None
        tick = fixed(tick_size)
        if pre_quote is not None:
            opening = Opening(pre_quote.end, fixed(pre_quote.max_buy), fixed(pre_quote.min_sell))
            if (
                quote != 'USDT'
                or type(opening.end) is not int
                or not now < opening.end < 2**63
                or opening.sell > opening.buy
                or opening.buy % tick
                or opening.sell % tick
            ):
                raise ValueError('Expected a future USDT spot opening with valid price limits')
        market = Instrument(
            symbol,
            asset_code(base),
            asset_code(quote),
            tick,
            fixed(lot_size),
            fixed(lot_size if min_size is None else min_size),
            fixed(maker_fee, zero=True),
            fixed(taker_fee, zero=True),
            listed=now,
            opening=opening,
        )
        with self.store.transaction(write=True):
            if self.store.get(Instrument, symbol):
                raise ExchangeError('51000', 'Instrument already exists')
            self.store.put(symbol, market, symbol=symbol)
        return market

    def instrument(self, symbol: str) -> Instrument:
        market = self.store.get(Instrument, symbol)
        if not market:
            raise ExchangeError('51001', 'Unknown instrument')
        return market

    def set_order_amounts(
        self, symbol: str, *, limit: str | None, market: str | None
    ) -> Instrument:
        """Set both per-order USD limits for a USDT listing. None clears a cap."""
        with self.store.transaction(write=True):
            product = self.instrument(symbol)
            if product.quote != 'USDT' or (product.swap and market is not None):
                raise ValueError('Expected a USDT pair and a spot-only market order amount')
            updated = replace(
                product,
                limit_amount=0 if limit is None else fixed(limit),
                market_amount=0 if market is None else fixed(market),
            )
            if updated != product:
                self.store.put(symbol, updated, symbol=symbol)
            return updated

    def create_account(
        self, name: str, *, master: str = '', label: str = '', vip: int = 0
    ) -> Account:
        if not re.fullmatch('[a-zA-Z0-9_-]{1,48}', name):
            raise ExchangeError('51000', 'Invalid account name')
        if label and not master:
            raise ExchangeError('51000', 'Expected a sub-account')
        if type(vip) is not int or not 0 <= vip <= 9 or (master and vip):
            raise ValueError('Set the simulated VIP tier on a master account only (0-9)')
        account = Account(name, master=master, vip=vip)
        with self.store.transaction(write=True):
            if master:
                parent = self.account(master)
                if parent.master:
                    raise ExchangeError(
                        '59500', 'Only the API key of the main account has permission.'
                    )
                account = replace(account, stp_mode=parent.stp_mode)
            if self.store.get(Account, name):
                raise ExchangeError('51000', 'Account already exists')
            if master:
                self.store.put(name, SubAccount(name, self.store.clock(), label), owner=master)
            self.store.put(name, account, owner=name)
        return account

    def account(self, name: str) -> Account:
        account = self.store.get(Account, name)
        if not account or not account.enabled:
            raise ExchangeError('50120', 'Account unavailable')
        if account.master:
            # A master link is assigned only at creation and cannot be nested.
            master = self.store.get(Account, account.master)
            if not master or not master.enabled:
                raise ExchangeError('50120', 'Account unavailable')
            if account.stp_mode != master.stp_mode:
                return replace(account, stp_mode=master.stp_mode)
        return account

    def vip_tier(self, owner: str) -> int:
        """Sub-accounts inherit the master's tier at the next UTC+8 midnight."""
        account = self.account(owner)
        if not account.master:
            return account.vip
        link = self.store.get(SubAccount, owner)
        offset = 8 * 60 * 60 * 1000
        if not link or (self.store.clock() + offset) // DAY <= (link.created + offset) // DAY:
            return 0
        return self.account(account.master).vip

    def fee_level(self, owner: str) -> str:
        tier = self.vip_tier(owner)
        return f'VIP{tier}' if tier else 'Lv1'

    def balance(self, owner: str, currency: str) -> Balance:
        return self.store.get(Balance, f'{owner}:{currency}') or Balance(owner, currency)

    def bills(self, owner: str, *, before: int | None = None, limit: int = 100) -> list[Bill]:
        return self.store.records(Bill, owner=owner, before=before, limit=limit)

    def credit(
        self, owner: str, currency: str, amount: str, *, command_id: str | None = None
    ) -> Receipt:
        units = fixed(amount)
        asset_code(currency)

        def issue() -> str:
            self.account(owner)
            self._post(
                'deposit',
                str(self.store.sequence + 1),
                [Movement(ISSUER, currency, -units), Movement(owner, currency, units)],
            )
            return ''

        return self.store.execute(owner, command_id, ['credit', currency, units], issue)

    def _post(self, reason: str, reference: str, moves: Sequence[Movement]) -> None:
        totals: dict[str, int] = defaultdict(int)
        for m in moves:
            totals[m.currency] += m.available + m.frozen
        if any(totals.values()):
            raise RuntimeError('Unbalanced posting')
        now = self.store.clock()
        for m in moves:
            # Converting a fully reserved swap order to margin may have no
            # net wallet delta. Retain the trade reference for reconciliation.
            if (
                not m.available
                and not m.frozen
                and (reason not in ('swap_trade', 'liquidation') or m.owner.startswith('@'))
            ):
                continue
            previous = self.balance(m.owner, m.currency)
            updated = Balance(
                m.owner, m.currency, previous.available + m.available, previous.frozen + m.frozen
            )
            if updated.frozen < 0 or (
                updated.available < 0 and m.owner not in (ISSUER, CLEARING, INSURANCE)
            ):
                raise ExchangeError('51008', 'Insufficient balance', sub_code='1000')
            self.store.put(f'{m.owner}:{m.currency}', updated, owner=m.owner)
            bill = Bill(
                str(self.store.sequence + 1),
                now,
                reason,
                reference,
                m.owner,
                m.currency,
                m.available,
                m.frozen,
                updated.available,
                updated.frozen,
            )
            self.store.put(bill.id, bill, owner=m.owner)
