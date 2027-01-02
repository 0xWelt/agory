# Trading API

This guide describes the **source checkout**. For installed packages, use the guide for [0.3.0](https://github.com/0xWelt/agory/blob/v0.3.0/docs/API.md) or [0.2.0](https://github.com/0xWelt/agory/blob/v0.2.0/docs/API.md). See [migration steps](upgrade-from-0.2.0.md) before upgrading.

Agory implements a subset of [OKX Global v5](https://www.okx.com/docs-v5/en/) for local spot and linear USDT perpetual markets. The tables below list 105 REST operations, 28 WebSocket channel families available to local accounts and 6 WebSocket trading operations. Check [Swagger UI](http://127.0.0.1:8000/docs) or [OpenAPI](http://127.0.0.1:8000/openapi.json) for the request parameters accepted by the running build.

The [reference cases](../tests/okx_v5.json) link to the official parameter tables checked on 2027-01-02. The [REST tests](../tests/test_reference.py) and [WebSocket tests](../tests/test_ws_reference.py) check local examples against those tables. The [installed package check](../.github/smoke.py) signs real loopback requests, compares events with fills and positions, then restarts the server. These tests cover selected scenarios. They do not access a live OKX account.

## Connect an agent

Start the [local server](../README.md#run-from-source). Create an account in the administration page, assign virtual assets, then sign in **as that account** and open **API 密钥**. Use read access for data clients and trading access for orders and position settings. The secret and passphrase are shown once. Administration uses the browser session.

[LocalClient](../examples/local_client.py) signs requests with the Python standard library. Set `AGORY_API_KEY`, `AGORY_SECRET_KEY` and `AGORY_PASSPHRASE` from this account’s Agory key. Run `uv run --frozen python examples/local_client.py` for a read-only balance query. It connects to `127.0.0.1` on port 8000 unless `AGORY_PORT` is set.

For REST, send `OK-ACCESS-KEY`, `OK-ACCESS-PASSPHRASE`, `OK-ACCESS-TIMESTAMP` and `OK-ACCESS-SIGN`. Use a UTC ISO 8601 timestamp ending in `Z`. The signature is Base64 of HMAC-SHA256 keyed by the local secret. Concatenate the timestamp, uppercase method, raw path including any encoded query, and exact JSON bytes. A GET has an empty body. The accepted timestamp window is 30 seconds.

```python
import os
from uuid import uuid4
from examples.local_client import LocalClient

client = LocalClient(
    os.environ['AGORY_API_KEY'],
    os.environ['AGORY_SECRET_KEY'],
    os.environ['AGORY_PASSPHRASE'],
)
command = uuid4().hex
reply = client.request(
    '/api/v5/trade/order',
    {
        'instId': 'BTC-USDT',
        'tdMode': 'cash',
        'side': 'sell',
        'ordType': 'limit',
        'px': '100',
        'sz': '10',
        'clOrdId': command,
    },
)
if reply['code'] != '0':
    raise RuntimeError(reply)
order_id = reply['data'][0]['ordId']
order = client.request(f'/api/v5/trade/order?instId=BTC-USDT&ordId={order_id}')
```

A successful submission acknowledges acceptance. Read `state`, `accFillSz` and `avgPx` or subscribe to `orders` to observe execution. Price-time priority applies at the resting order's price. Quantities and prices use decimal strings with up to eight fractional digits. IDs are local to the instance. Use `instId` for REST. For WebSocket order entry, read the integer `instIdCode` from the matching instrument on this server. The deprecated WS order parameter `instId` is ignored. Subscriptions still use the identifiers documented for their own channel.

## Public REST

| Operation | Local behavior |
| --- | --- |
| `GET /api/v5/public/market-data-history` | Local trade, 1m candle and SWAP funding ZIP files (modules `1`, `2`, `3`). Inclusive UTC+8 dates, up to 10 days or 10 months. Files appear two days after the last included date. Use `instIdList` for spot and `instFamilyList` for swaps. The public service rejects a sixth name with `50025` despite the table listing ten. Each file uses `dateTs` as in the [response example](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-historical-market-data). `ANY` combines the day's markets. Individual funding archives are monthly. No depth or borrowing files |
| `GET /api/v5/public/time` | Server time in Unix milliseconds |
| `GET /api/v5/system/status` | Empty maintenance list. Accepts the documented `state` filter |
| `GET /api/v5/public/underlying` | Supply `instType=SWAP`. The [response example](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-underlying) wraps the list of local underlying pairs in a second array |
| `GET /api/v5/public/convert-contract-coin` | Convert `sz` for a linear swap `instId`. Type `1` converts currency to contracts and type `2` reverses it. Use `unit=coin` (default) or `unit=usds` with `px`. In type 1, `opType=open` floors to a lot and `close` (default) rounds to the nearest lot |
| `GET /api/v5/public/instruments` | Use `instType=SPOT` or `SWAP`. Inspect `state`, `tickSz`, `lotSz` and `minSz` before submitting. A SWAP in `post_only` accepts only post-only limit orders |
| `GET /api/v5/market/call-auction-details` | [Call auction details](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-call-auction-details) by `instId`. Direct listings report `continuous_trading`, zero sizes and empty equilibrium price and auction end time. Normal fills do not count as auction trades |
| `GET /api/v5/market/ticker` | One local market by `instId` |
| `GET /api/v5/rubik/stat/contracts/long-short-account-ratio` | Net-long to net-short account count for a currency (`ccy`) |
| `GET /api/v5/rubik/stat/contracts/long-short-account-ratio-contract` | Net-long to net-short account count for a SWAP (`instId`) |
| `GET /api/v5/rubik/stat/contracts/long-short-account-ratio-contract-top-trader` | Net-long to net-short account count in the largest 5% by position value |
| `GET /api/v5/rubik/stat/contracts/long-short-position-ratio-contract-top-trader` | Total long to short position value in that same group |
| `GET /api/v5/rubik/stat/contracts/open-interest-history` | Single linear SWAP by `instId`. Returns `[ts, oi, oiCcy, oiUsd]`, at most 100 rows, with exclusive time bounds |
| `GET /api/v5/rubik/stat/contracts/open-interest-volume` | Linear swaps by `ccy`. Returns `[ts, oi, vol]` in USD with inclusive time bounds |
| `GET /api/v5/rubik/stat/trading-data/support-coin` | Base currencies grouped under `spot` and `contract`. The `option` list is empty |
| `GET /api/v5/rubik/stat/taker-volume` | `ccy` and `instType=SPOT` (base units) or `CONTRACTS` (USDT). Inclusive `begin` and `end` |
| `GET /api/v5/rubik/stat/taker-volume-contract` | One SWAP `instId`. Exclusive `begin` and `end`, maximum 100 rows. `unit=0` for coin, `1` for contracts (default), `2` for USDT |
| `GET /api/v5/market/platform-24-volume` | [Rolling 24-hour book turnover](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-24h-total-volume) across spot and swap markets. `volUsd` and `volCny` use current local quotes, with USDT at USD parity. A missing or stale conversion leaves the affected total blank |
| `GET /api/v5/market/tickers` | All markets for an instrument type |
| `GET /api/v5/market/books` | Up to 400 price levels per side, including the journal sequence |
| `GET /api/v5/market/books-rpi` | Up to 400 consolidated levels per side, default 1, on the next 200 ms refresh |
| `GET /api/v5/market/books-full` | Up to 5,000 levels per side |
| `GET /api/v5/market/trades` | Last 500 trades at most |
| `GET /api/v5/market/history-trades` | Up to 100 trades per page for the last 3 months. Cursor is a trade ID, or a timestamp with `type=2` and `after` |
| `GET /api/v5/market/candles` | Local OHLC and volume, up to 300 rows per page |
| `GET /api/v5/market/history-candles` | Older local bars. `bar=1s` covers up to 3 months |
| `GET /api/v5/market/index-components` | Supply `index=BTC-USDT`. The `data` object contains one local component. `symPx` is the last spot print and `cnvPx` is its filtered reference. An expired index leaves `last` and `cnvPx` empty |
| `GET /api/v5/market/index-tickers` | Supply a spot pair such as `BTC-USDT` or `quoteCcy=USDT` |
| `GET /api/v5/market/index-candles` | Local spot index samples in OHLC bars |
| `GET /api/v5/market/history-index-candles` | Earlier index bars, up to 100 per page |
| `GET /api/v5/public/mark-price` | Supply `instType=SWAP` and optionally `instId` |
| `GET /api/v5/market/mark-price-candles` | Mark samples for a swap, up to 100 bars |
| `GET /api/v5/market/history-mark-price-candles` | Earlier mark bars |
| `GET /api/v5/public/price-limit` | Active highest bid and lowest ask. When no internal reference is available, `enabled` is false and both prices are empty |
| `GET /api/v5/public/insurance-fund` | USDT perpetual security fund, by `instFamily`, over the last 30 days |
| `GET /api/v5/public/position-tiers` | SWAP risk tiers for one to five comma-separated families in cross or isolated mode. Filter by `tier` |
| `GET /api/v5/public/open-interest` | Contracts counted once per matched pair |
| `GET /api/v5/public/funding-rate` | Current simulated rate and settlement time |
| `GET /api/v5/public/funding-rate-history` | Settled rates for the last 3 months, up to 400 per page |
| `GET /api/v5/public/premium-history` | Local basis samples for the last 6 months, up to 100 per page |

For trade and candle history, `before` alone returns the latest matching data. Funding and premium history use the general paging rule and return the closest newer records first, in descending order.

Bars are newest first. The current ordinary candle uses the previous close for all four prices and zero volume until the first trade in the interval. An instrument with no trades has no candle. Local historical series omit gaps. Trade bars have nine columns. Index and mark bars have six and use only recorded price points. The last field is `"1"` for a closed interval and `"0"` for an open interval. Local archives read the same retained journal as recent history. There is no import of external history.

[Taker volume](https://www.okx.com/docs-v5/en/#trading-statistics-rest-api-get-taker-volume)
uses the aggressor side of each book match. Rows contain
`[ts, sellVol, buyVol]`, most recent bucket first, including the open
bucket. Intervals without local trades are omitted. The currency series
supports 5m, 1H and 1D over two, 30 and 180 days respectively. The
contracts aggregate returns at most 72 rows per query. The
[instrument series](https://www.okx.com/docs-v5/en/#trading-statistics-rest-api-get-contract-taker-volume)
supports up to 1,440 periods. See OpenAPI for its longer UTC and UTC+8
intervals. Both default to five minutes. The simulator uses one unit of
base currency per linear contract.

[Open interest](https://www.okx.com/docs-v5/en/#trading-statistics-rest-api-get-contract-open-interest-history)
counts the long side once, including hedged legs. For each period the
snapshot uses the latest settled sizes up to its end, while volume
counts all public trades inside the period. A quiet period carries the
open positions and contributes zero volume. Local USD figures use the
latest contract trade then available at USDT parity. The exact upstream
valuation and sampling instants are unverified. No external feed is used.

[Long/short ratios](https://www.okx.com/docs-v5/en/#trading-statistics-rest-api-get-contract-long-short-ratio)
return `[ts, ratio]` using the corresponding open interest window.
Account counts net all the account's legs first. Equal long and short
sizes give no directional vote. The [top group](https://www.okx.com/help/how-do-i-use-the-top-position-long-short-ratio-indicator)
ranks active accounts by total open value. Agory omits periods where
there is no short denominator, the 5% cutoff falls between account
counts or a tie straddles it. The last two restrictions apply only to
top traders. Upstream tie handling, sample timing and exact rounding
remain unverified.

## Signed REST

Private REST requests always require signatures and private WebSockets require an explicit login. The browser cookie authenticates only the local management pages and key issuance. The terminal requests a session-bound key from the existing local key manager, keeps it in memory and signs its own trading requests. Logout, expiry and server restart invalidate this key. Labeled agent keys are independent. Use HTTPS or loopback for browser signing.

Labeled keys can be restricted to [up to 20 IPv4/IPv6 addresses or networks](https://www.okx.com/docs-v5/en/#overview-api-key-creation-api-key-security).
For example, pass `ip='127.0.0.1,::1,192.0.2.0/24'` to `Identity.new_key` or include
the same comma-separated `ip` string when issuing a labeled key through the local key manager.
An empty value leaves the key unrestricted, including pre-upgrade keys. These settings
stay outside the replay journal. Check the requesting key's `ip`, `label` and `perm`
via [account configuration](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-account-configuration).
Private REST requests from other sources receive HTTP 401 and code `50110`.
The simulator rejects restricted WebSocket logins with the generic login error `60009`.
A more specific live WebSocket mapping is unverified.

`agory serve` now uses the direct peer by default. For a reverse proxy, initialize
the administrator before exposing the service and set [FORWARDED_ALLOW_IPS](https://uvicorn.dev/settings/)
to the trusted proxy addresses. Configure the proxy to overwrite incoming forwarded headers.
Verify the source address and HTTPS handling when upgrading a proxied deployment.

| Operation | Local behavior |
| --- | --- |
| `POST /api/v5/users/subaccount/create-subaccount` | Create a first-level standard account under the signing master using an IP-bound trade key |
| `GET /api/v5/users/subaccount/list` | List the master's sub-accounts, with optional status, name and creation-time filters |
| `POST /api/v5/users/subaccount/apikey` | Issue a key for a standard member |
| `GET /api/v5/users/subaccount/apikey` | Inspect member key metadata, optionally by `apiKey` |
| `POST /api/v5/users/subaccount/modify-apikey` | Replace the supplied label, permissions or source restrictions |
| `POST /api/v5/users/subaccount/delete-apikey` | Revoke a member key |
| `GET /api/v5/account/subaccount/balances` | Trading balance for one member, all currencies |
| `GET /api/v5/asset/subaccount/balances` | Funding balances for one member |
| `GET /api/v5/account/subaccount/max-withdrawal` | Maximum transferable trading amounts for one member |
| `GET /api/v5/asset/asset-valuation` | Combined trading and funding value of the signing account, in BTC by default. Supply `ccy` to change the unit |
| `GET /api/v5/asset/balances` | Positive funding balances, optionally filtered by up to 20 comma-separated currencies |
| `POST /api/v5/asset/transfer` | Move simulated assets between funding (`6`) and trading (`18`) wallets, including master/member transfers |
| `POST /api/v5/users/subaccount/set-transfer-out` | Set direct sibling transfer permission for up to 20 members |
| `POST /api/v5/asset/subaccount/transfer` | A master moves simulated assets between two members |
| `GET /api/v5/asset/subaccount/bills` | Master account's transfer history with its members since September 28, 2022 |
| `GET /api/v5/asset/bills` | Funding movements over the past month |
| `GET /api/v5/asset/bills-history` | Funding movements since February 2021 with a 30-second refresh |
| `GET /api/v5/asset/transfer-state` | Look up a transfer in the last two weeks by `transId` or `clientId` |
| `POST /api/v5/trade/order-algo` | Place a trigger, conditional TP/SL, OCO, trailing stop, TWAP, smart iceberg or perpetual chase order |
| `POST /api/v5/trade/amend-algos` | Amend trigger prices, TP/SL legs or quantity |
| `POST /api/v5/trade/cancel-algos` | Cancel an array of 1 to 10 strategies. Inspect each `sCode` |
| `GET /api/v5/trade/order-algo` | Query by `algoId` or `algoClOrdId`. The exchange ID takes precedence |
| `GET /api/v5/trade/orders-algo-pending` | Active strategies by `ordType`, optionally filtered by instrument or strategy ID. Use `conditional,oco` for both TP/SL types in one page |
| `GET /api/v5/trade/orders-algo-history` | Terminal strategies from the past three months. Supply `ordType` and either `state` or `algoId`. The same `conditional,oco` filter applies |
| `POST /api/v5/trade/order` | Place a cash or perpetual order |
| `POST /api/v5/trade/batch-orders` | Place 1–20 orders with one result per input |
| `POST /api/v5/trade/amend-order` | Change price or total quantity. An increase or price change loses queue priority |
| `POST /api/v5/trade/amend-batch-orders` | Amend up to 20 orders |
| `POST /api/v5/trade/cancel-order` | Cancel the unfilled remainder |
| `POST /api/v5/trade/cancel-batch-orders` | Cancel up to 20 orders |
| `POST /api/v5/trade/cancel-all-after` | Arm or renew a cancellation countdown with `timeOut` in seconds (10–120), or send `"0"` to disable it. Optional `tag` |
| `POST /api/v5/trade/close-position` | Submit a market close for the leg. `autoCxl` can cancel competing close orders. Acknowledges `instId`, `posSide`, `clOrdId` and `tag` |
| `GET /api/v5/trade/order` | Identify the order by instrument and `ordId` or `clOrdId` |
| `GET /api/v5/trade/orders-pending` | Active and partially filled orders, paged by `ordId` |
| `GET /api/v5/trade/orders-history` | Completions in the last 7 days. Unfilled cancellations appear for 2 hours. Requires `instType` |
| `GET /api/v5/trade/orders-history-archive` | Completions in the last 3 months. Requires `instType` |
| `GET /api/v5/trade/fills` | Executions from the last 3 days, with maker/taker flag, fee and PnL |
| `GET /api/v5/trade/account-rate-limit` | Current two-second new/amend order cap. Lv1 accounts have empty fill ratios and no projected limit. One query per second per user |
| `GET /api/v5/trade/fills-history` | Executions from the last 3 months. Requires `instType` |
| `GET /api/v5/account/config` | Account and master IDs, position mode, `acctStpMode` and requesting key `label`, `ip` and `perm` |
| `GET /api/v5/account/instruments` | Local listings with permitted spot quote currencies |
| `GET /api/v5/account/set-account-switch-precheck` | Check `acctLv` and inspect `sCode`, unmatched orders, strategies or positions, and available equity |
| `POST /api/v5/account/set-fee-type` | In Spot mode choose fees in the received currency (`0`) or quote currency (`1`). Check `feeType` in `account/config` |
| `POST /api/v5/account/demo-adjust-balance` | Opt in at startup with `agory serve --demo-adjustments`. All trade keys on that server can then adjust their own balances. The bundled trading terminal shows the control under **资产** on this server. Use `vp dev --mode demo` in `web/` to show it in development. Send `x-simulated-trading: 1` with the signed request. Each user can increase balances three times per UTC day. Per-request caps are 1 BTC, 1 ETH, 5,000 USDT and 100 OKB. Reductions use available collateral and do not consume increases. The whole batch commits or rolls back together |
| `POST /api/v5/account/set-account-level` | Switch between locally enabled Spot (`1`) and Futures (`2`) account modes. Orders and positions must be resolved first |
| `GET /api/v5/account/balance` | Nonzero balances by default. Explicit `ccy` includes previously held currencies with zero cash balance |
| `GET /api/v5/account/subtypes` | [Bill types](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-bill-types) and subtypes emitted by the local ledger. Optional comma-separated `type` filters transfers, trades, liquidations, margin transfers and funding fees |
| `GET /api/v5/account/bills` | Transfers, trades, margin changes, liquidations and funding from the last 7 days |
| `GET /api/v5/account/bills-archive` | Account bills from the last 3 months |
| `POST /api/v5/account/bills-history-archive` | Request a past quarter with read access using `year`, `quarter` (Q1–Q4) and optional comma-separated `type`. One request per user every 10 seconds per the [rate change](https://www.okx.com/docs-v5/log_en/#2026-06-11-apply-bills-details-since-2021-rate-limit-relaxed). The simulation uses UTC quarters from February 2021, a two-hour processing window and 30-day reuse |
| `GET /api/v5/account/bills-history-archive` | Query the same selection. A finished request yields a private ZIP link valid for 5½ hours. Treat the URL as a credential and exclude `/download/` from proxy access logs. Key revocation, expiry or changed key permissions invalidate the grant. The CSV contains available trading bill data at application time, newest bill ID first. Unrecorded historical fields are blank |
| `GET /api/v5/account/trade-fee` | Fee groups by `instType`. Optionally select `instId` for spot, `instFamily` for swaps, or `groupId` alone within a type |
| `GET /api/v5/account/max-size` | Up to five instruments of one type. [Default prices](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-maximum-order-quantity) are the latest spot trade or the respective swap buy and sell limits. A single instrument accepts `px`. Multiple instruments ignore it. Spot `maxBuy` is in base and `maxSell` in quote. Swap sizes are contracts. The local single-order cap and lot grid apply |
| `GET /api/v5/account/max-withdrawal` | Transferable balance for up to 20 comma-separated currencies in `ccy`, or all owned currencies. This read-only estimate excludes holds and reserves for cross losses. Local accounts do not borrow |
| `GET /api/v5/account/max-avail-size` | Spendable quote and sellable base for spot, available USDT collateral for swaps |
| `GET /api/v5/account/positions` | Open legs by default. `instId` or `posId` can also identify flat legs. Check `pos` before attempting to close |
| `POST /api/v5/account/move-positions` | Transfer up to 30 perpetual legs between two different accounts under one master. VIP6 or higher master trade key, one request per second |
| `GET /api/v5/account/move-positions-history` | VIP6 or higher master key, two requests per two seconds. Last three days, newest first. Optional `blockTdId`, `clientId`, `state`, inclusive `beginTs` and `endTs` in milliseconds, and `limit` up to 100 |
| `GET /api/v5/account/positions-history` | Closing activity in the last 3 months, grouped by open/close cycle |
| `GET /api/v5/account/account-position-risk` | Account balances and positions from one snapshot |
| `GET /api/v5/account/leverage-info` | Leverage by instrument and margin mode |
| `GET /api/v5/account/adjust-leverage-info` | Estimate SWAP margin, transferable collateral, liquidation price, pending orders and additional contract capacity for `lever` |
| `POST /api/v5/account/set-position-mode` | `net_mode` or `long_short_mode` when the account has no orders or positions |
| `POST /api/v5/account/set-leverage` | Decimal `lever` from 0.01 to 100, up to eight decimal places locally. Cancel affected orders before changing it |
| `POST /api/v5/account/position/margin-balance` | `add` or `reduce` isolated collateral with a positive `amt` |

Prices and fees come from the simulator. Spot size estimates use the last trade when `px` is absent. Before the first trade supply an explicit price for a single instrument. Swap estimates use the internal mark in place of live price limits. The first ordinary spot fee schedules use groups 12–14, zero-fee spot uses 11, and ordinary swaps use 4–5. These are local assignments within the [instrument group definitions](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-instruments). Additional schedules have no group and can be queried by pair or family. Local USD estimates use internal rates. Simulated VIP tiers control access to selected operations and channels. They do not change fee schedules.

For a [position transfer](https://www.okx.com/docs-v5/en/#trading-account-rest-api-move-positions),
set `fromAcct` and `toAcct` to sub-account names or `"0"` for the master.
Use a case-sensitive alphanumeric `clientId` of up to 32 characters.
Each leg pairs `from` (`posId`, closing `side`, positive contract `sz`)
with `to` (optional `tdMode`, `posSide` and cross `ccy`). The destination
defaults to cross and opens a new exposure in hedge mode if `posSide` is
omitted. The entire batch settles together, with no public order, public
print or trading fee. Check type `32` trading bills and fill subtypes
`326` through `329` on the two accounts. Only successful requests count
toward the limit of 15 per source in a rolling 24 hours.

Pricing needs all 60 completed one-minute mark closes (`70065` on a gap).
Agory rounds their mean to the nearest tick and checks the book price
bands. After a lost response, check [transfer history](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-move-positions-history)
before retrying. Local settlement is synchronous, so only `filled`
requests appear. Repeated client ID behavior, exact price rounding and
the error for an ineligible VIP tier remain unverified against OKX.

The position REST and private WS views distinguish the latest trade
(`last`, `uplLastPx`, `uplRatioLastPx`) from the mark used in risk and
equity (`markPx`, `upl`, `uplRatio`). The [PnL denominator](https://www.okx.com/help/futures-pnl-calculation-rules)
uses opening margin for isolated legs and the marked initial requirement
for cross legs. Adding isolated collateral changes risk without changing
that ratio. `notionalUsd` uses absolute marked exposure. The simulated
settlement currency has `usdPx` of one. Without a fresh mark the last trade
can still be shown, but cross ratios and marked requirements are unavailable.
The internal ledger reserves collateral at entry. The displayed cross
requirement moves with the mark and does not itself move funds.

A position's [breakeven estimate](https://www.okx.com/help/auto-breakeven-introduction-and-faq)
(`bePx`) includes booked trade fees, funding, realized PnL, liquidation
charges and the estimated taker cost of closing the remainder. The local
linear calculation truncates at eight decimals and leaves the field empty
for a flat position or when there is no positive solution. This estimate
does not place an order or change attached stops.

The [position ID](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-positions) identifies a leg by account, instrument, margin mode, side and settlement currency. Reopening within 30 days of a full close reuses the ID. The same ID can appear in several history rows. A net reversal can change the sign of `pos` without changing the ID. The terminal derives closable size from nonzero positions and pending orders.

[Pagination](https://www.okx.com/docs-v5/trick_en/) uses exclusive `after` (older) and `before` (newer) cursors. Orders use `ordId`, fills and bills use their own `billId` cursors, and position history uses `uTime`. Use `tradeId` and `ordId` to match executions to ledger entries. Results are newest first. With only `before`, the closest newer IDs are returned. Position history instead returns the most recent entries and keeps equal timestamps together. Private pages default to 100 records. The activity table shows the latest page.

Time filters include `begin` and `end`. Order eligibility uses completion time, but explicit time filters use creation time. The simulator counts three months back on the UTC calendar, clamping to the last day of a shorter month. These windows affect query visibility only. The journal retains all events, including internal holds and releases, which are excluded from account bills. Initial simulated credits appear as transfers in.

The trading [balance](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-balance)
and account channel report `totalEq` for the trading wallet only, including
unrealized PnL. A currency filter restricts the rows in `details`. The total
still covers the account. Each `eqUsd` uses the same internal conversion as
[asset valuation](#funding-account). A missing rate leaves the affected
value and total empty. Known values in other currencies remain visible.
In Futures mode `isoEq` includes isolated margin and its unrealized PnL.
The isolated part of each currency's PnL appears in `isoUpl`.

## Sub-accounts

Use a master account's IP-bound trade key to
[create a standard sub-account](https://www.okx.com/docs-v5/en/#sub-account-rest-api-create-sub-account)
with `{"subAcct":"alpha01","type":"1","label":"strategy1"}`. Names follow the
[login name rules](https://www.okx.com/help/what-is-sub-account) and use 6–20 ASCII letters
and digits, including at least one letter. An optional label takes 6–32 printable characters.
The simulator uses the account name as its UID and starts each member with no funds.
Independent business logins, custody, broker and second-level accounts are outside this scope.
An unbound key is denied with the standard permission error locally. The precise live
rejection code and account-specific creation quota remain unverified.

[Listing](https://www.okx.com/docs-v5/en/#sub-account-rest-api-get-sub-account-list)
requires the master key and accepts `subAcct`, `enable`, `after`, `before` and `limit`
(up to 100). The two time cursors are exclusive creation timestamps, in milliseconds.
Use a full name to distinguish accounts created in the same millisecond.

A master read or trade key can inspect one member by `subAcct`. Its
[trading balance](https://www.okx.com/docs-v5/en/#sub-account-rest-api-get-sub-account-trading-balance)
uses the same details array as a direct balance request and accepts no currency filter.
[Funding balances](https://www.okx.com/docs-v5/en/#sub-account-rest-api-get-sub-account-funding-balance)
and [maximum transferable amounts](https://www.okx.com/docs-v5/en/#sub-account-rest-api-get-sub-account-maximum-withdrawals)
accept a comma-separated `ccy` filter for up to 20 currencies. The simulator denies
lookups for globally suspended members. Exact live visibility while frozen is unverified.

Use the IP-bound master trade key to
[issue a member key](https://www.okx.com/docs-v5/en/#sub-account-rest-api-create-an-api-key-for-a-sub-account).
Pass `subAcct`, an alphanumeric `label` and a `passphrase` (8–32 characters, including
uppercase, lowercase, a number and punctuation). Store the simulated secret and
passphrase on creation. [Queries](https://www.okx.com/docs-v5/en/#sub-account-rest-api-query-the-api-key-of-a-sub-account)
show metadata only. The simulator defaults omitted `perm` to `read_only` and includes read
access for `trade`. Set permissions explicitly when comparing live behavior. Local labeled
keys are limited to 50 per account and do not expire for inactivity.

[Modification](https://www.okx.com/docs-v5/en/#sub-account-rest-api-reset-the-api-key-of-a-sub-account)
and [deletion](https://www.okx.com/docs-v5/en/#sub-account-rest-api-delete-the-api-key-of-sub-accounts)
require the same signing privileges as creation. Omitted settings remain unchanged.
An empty `ip` clears the member's restriction. After a change reconnect private and
business sockets and check pending orders. The simulator invalidates any earlier login,
including when the permissions change back, and rechecks delayed instructions before execution.

## Funding account

[Asset valuation](https://www.okx.com/docs-v5/en/#funding-account-rest-api-get-account-asset-valuation)
uses the signing account's cash, including holds, and unrealized perpetual PnL.
It excludes other members. Funding and trading values are computed separately
and summed. Each wallet is truncated toward zero at eight decimal places.
There are no local Classic or Earn holdings.

The local USD convention is one simulated USDT. Conversion to a different
currency requires fresh internal spot references against USDT, including
for any non-USD fiat valuation unit. Holding only the requested unit needs
no conversion. An unavailable conversion or stale position mark leaves the
affected wallet and total empty. A known empty wallet is `"0"`.
These pricing, rounding and cold-market conventions are local. Precision
and missing-rate behavior on the venue have not been verified.

The [funding balance](https://www.okx.com/docs-v5/en/#funding-account-rest-api-get-balance)
is separate from available trading cash. The local administrator credits the trading account.
A signed [transfer](https://www.okx.com/docs-v5/en/#funding-account-rest-api-funds-transfer)
with `{"ccy":"USDT","amt":"1","from":"18","to":"6","clientId":"walletA"}` moves
one simulated USDT to funding. Reverse the two account codes and use a fresh ID to move it back.
The engine settles both legs together. Frozen trading assets and collateral required by
open positions cannot be moved. No external payments, borrowing or risk overrides are enabled.

For two members of the same master, use one of these signed paths.

- A master can [move funds between members](https://www.okx.com/docs-v5/en/#sub-account-rest-api-master-accounts-manage-the-transfers-between-sub-accounts)
  by specifying `fromSubAccount`, `toSubAccount`, `from`, `to`, `ccy` and `amt`.
  The receipt provides `transId`. Verify the two balances separately.
- A member can send directly to a sibling via `asset/transfer` with `type=4` and
  `subAcct` set to the recipient. The sender needs the master's
  [transfer-out permission](https://www.okx.com/docs-v5/en/#sub-account-rest-api-set-permission-of-transfer-out).
  Members start without this permission. The setting accepts up to 20 comma-separated
  names. Omitting `canTransOut` on the settings request enables it. Passing `false` revokes it.

Both paths post balanced entries in the journal. Neither path moves assets through the
master's wallet. The public funding bill types for sibling legs are unverified.
The simulator omits those legs from funding bill queries, so use the two balances
for reconciliation. Trading-account transfer bills still reflect the trading legs.

The default transfer type is `0` for one owner's two wallets. The master may send
to a member (`1`) or move funds back (`2`), specifying `subAcct`. A member may send
to its own master (`3`) without a target name. Different owners may use the same wallet
code on both ends. The sender's trading collateral rules still apply. Look up state using
the original signing account and transfer type. Use a local trade key to move funds
and a read or trade key for queries. This follows the [key permission overview](https://www.okx.com/docs-v5/en/#overview-api-key-creation-api-key-permissions).
The transfer endpoint separately mentions transfer privileges. Exact live entitlement mapping is unverified.
If the response is lost, [query the state](https://www.okx.com/docs-v5/en/#funding-account-rest-api-get-funds-transfer-state)
with the original `clientId` before submitting again. Supply 1–32 alphanumeric characters.
A `transId` takes precedence when both IDs are specified. Local client IDs stay reserved per account,
including after the two-week lookup window. An unavailable record yields an empty list locally.
The live reuse window and missing-record response are unverified.

[Funding bills](https://www.okx.com/docs-v5/en/#funding-account-rest-api-asset-bills-details)
use types `130` (from trading) and `131` (to trading) for same-account moves.
Funding legs on a master show `20` out and `21` in. A member sees `22` out and `23` in.
The master's [member transfer history](https://www.okx.com/docs-v5/en/#sub-account-rest-api-get-history-of-sub-account-transfer)
uses `0` for transfers to members and `1` for receipts from them. It accepts
`subAcct`, `ccy`, `type`, exclusive millisecond `after` and `before` cursors, and
`limit` up to 100. In the simulator its bill ID identifies the master's ledger leg.

Each funding bill includes its signed
change and the resulting funding balance, even when the last transfer emptied the wallet.
Filter by `ccy`, `type` or `clientId`. The simulator has no custody-provider activity.
For the recent month both cursors are exclusive millisecond timestamps.
[Historical bills](https://www.okx.com/docs-v5/en/#funding-account-rest-api-asset-bills-details-history)
use the same timestamps by default. With `pagingType=2`, pass a bill ID in `after`.
The `before` field still takes a timestamp per its parameter definition.
Use ID paging to continue through a group of same-millisecond transfers. Local history
publishes completed UTC 30-second intervals starting February 1, 2021.

The terminal's funding panel reads trading withdrawal limits and funding availability
for the selected asset. It checks the receipt before reporting success. If a reply is lost,
keep the panel open to look up the original ID or explicitly retry the same request.
Pending requests are held in page memory. The panel shows the latest 100 recent records
and pages through history by bill ID.

## Security fund

Request [security fund history](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-security-fund)
with `instType=SWAP&instFamily=BTC-USDT`. Local `total` is the current signed balance
across all swap families, valuing one simulated USDT at one USD. A shortfall can
leave it negative. Each detail shows the family's closing balance across all types,
including movements before the 30-day window. The local ledger groups movements at
the next 08:00 UTC boundary. It reports signed losses from liquidation or funding,
and omits days with zero net transfers. An empty ledger gives an empty `details` list.

On forced closes the simulator follows the linear contract
[clearance fee calculation](https://www.okx.com/help/v-tiered-maintenance-margin-ratio-rules).
The executed quantity determines the tier. The mark at the start of a liquidation
and the maintenance rate apply to the whole sweep. Each fill pays the difference
between successive cumulative charges, rounded up to the smallest local USDT unit.
Unfilled size incurs no charge. Ordinary closes only pay the trading fee.

The account's `fee` includes the trading charge. Position updates and history
show cumulative clearance fees as a negative `liqPenalty` when charged. Both
affect `realizedPnl`. Any net liquidation charges after covering the shortfall
go to the security fund as `liquidation_balance_deposit`. A net loss is
`bankruptcy_loss`. The local book executes against resting orders. External
takeover pricing and the exact rounding convention remain unverified. Older
positions retain previously posted balances and start with no clearance fee.

An operator can allocate simulated reserves in Python on the exchange instance.

```python
from agory import fund

fund.rebalance(ex, 'BTC-USDT-SWAP', '1000', command_id='initial-reserve')
```

Use `add=False` to take back available reserves for that family. This is a local
operation. No customer endpoint moves reserve funds.

The response follows the documented field table and the
[30-day retention update](https://www.okx.com/docs-v5/log_en/#2026-12-01).
The simulator applies strict `before` and `after` timestamp bounds and returns up
to `limit` rows, newest first. Public samples also showed a top-level `ccy` and
did not consistently honor the pagination parameters. That extra field, live
pagination behavior and the sign of reported bankruptcy losses remain unverified.

## Retail price improvement

A local operator can enable [RPI](https://www.okx.com/help/okx-retail-price-improvement-program-rpi) for a USDT instrument in the Python engine. The market is disabled for RPI until configured. The maker roster contains existing simulated accounts. Parameters are local market settings.

```python
ex.configure_rpi('BTC-USDT', ('maker',), levels=3, bps=20, delay_ms=20)
```

Read `rpiMinLevel` and `rpiMinPxBand` on public instruments and `rpi` on account instruments. Permission `0` means disabled, `1` allows no maker quotes and `2` allows maker quotes. The simulator uses the ordinary maker fee for `feeGroup[].rpiMaker`. Minimum notionals are [500 USD on spot and 5,000 USD on perpetuals](https://www.okx.com/docs-v5/log_en/#2026-09-15), treating one simulated USDT as one USD. A quantity amendment rechecks the minimum. A price-only amendment skips this check.

Use `ordType="rpi"` to place a post-only maker order without TP/SL or reduce-only. A failed price check cancels with source 45. Use `rpiPxRound=true` to request the nearest eligible passive tick. The initial adjustment has `amendSource="6"` in the private orders stream. Local spacing failures on amendment use the post-only amendment error. The RPI-specific rejection details for amendments remain unverified.

Limit, market, IOC and FOK takers can set `rpiTakerAccess=true` on REST and WebSocket single or batch orders. Repeat this boolean on each amendment. Ordinary liquidity wins at an equal price. RPI fills have public trade source `1` and contribute to trade candles. Ordinary books, best quotes and internal reference prices exclude RPI. The trading terminal displays total visible quantity and requests RPI access on eligible order placements and amendments.

For the [speed bump](https://www.okx.com/help/okx-retail-price-improvement-program-rpi), set `delay_ms` on the local instrument. Zero (the default) disables timing. The example uses the [historical ELP interval](https://www.okx.com/en-gb/help/okx-to-adjust-elp-taker-eligibility). Current RPI timing is unverified. The delay applies to opted-in HTTP and WebSocket placements and amendments, including post-only instructions. Cancellation has no delay. Attempts to amend or cancel a waiting order by either ID return 54047 or 54048. The local service admits up to 64 waiting instructions, then reports 54049. A mixed batch preserves response order and does not hold back unrelated rows. Delays and reservations are in memory and end with the service.

## Trigger orders

After a spot trade establishes a last price, sign [a trigger instruction](https://www.okx.com/docs-v5/en/#order-book-trading-algo-trading-post-place-algo-order) as you would a regular order. For a market last traded at 100, this example submits a limit buy at 104 once the last trade reaches or exceeds 105.

```json
{"instId":"BTC-USDT","tdMode":"cash","side":"buy","ordType":"trigger","sz":"2","triggerPx":"105","orderPx":"104","algoClOrdId":"entry1"}
```

A live trigger holds no funds. On a crossing trade, available funds can reduce the child size. Set `orderPx` to `-1` for a market child, or set a limit price and optionally select `advanceOrdType` of `ioc` or `fok`. The child uses regular order-book priority. Reconcile an `effective` strategy using `ordIdList` and the regular orders channel. A child may still be open, partly filled or canceled. Its `source` is `6`. A failed placement records `order_failed` and `failCode` on the strategy.

The local implementation requires a trigger distinct from the last trade. An unpriced book and an exact initial tie have no verified exchange equivalent. Spot triggers use `last` and the local quote currency. Listings and accounts with live triggers must drain them before suspension. Queries accept up to 100 records and page by strategy ID. The three writes have separate limits of 20 per two seconds per account and instrument, counting each cancellation. Each query allows 20 per two seconds per account.

For a perpetual trigger, use `tdMode` of `cross` or `isolated`, and `posSide` of `long` or `short`. Size is in contracts. Net mode rejects trigger orders with [51298](https://www.okx.com/docs-v5/en/#error-code). Select `triggerPxType` of `last` for perpetual prints, `index` for the underlying spot index, or `mark` for the perpetual mark. A valid local index or mark can arm a trigger before the first perpetual trade. Specify the desired source again in `newTriggerPxType` when amending. Check pending strategies before changing position mode.

When a trigger fires, the engine checks current collateral or the remaining size of the leg after other closing orders. A closing trigger cannot reverse the position. An expired index cannot open fresh exposure. Use `instType` of `SWAP` or `ANY` for these strategy events on the business socket.

### Trigger a chase order

With a perpetual in long/short mode, send `advanceOrdType="chase"` and a single `advChaseParams` object in an array. Omit `orderPx` and attachments. This [trigger type](https://www.okx.com/docs-v5/log_en/#2026-07-23-chase-limit-order-for-futures-swap-trigger-orders) creates a second strategy. Read its ID from `subAlgoIdList`, then query that strategy's `ordIdList` for the post-only order.

```json
{"instId":"BTC-USDT-SWAP","tdMode":"isolated","side":"buy","posSide":"long","ordType":"trigger","triggerPxType":"index","triggerPx":"102","sz":"1","advanceOrdType":"chase","advChaseParams":[{"chaseVal":"0.5","maxChaseType":"ratio","maxChaseVal":"0.03"}]}
```

Before activation, `amend-algos` accepts `newChaseVal` and `newMaxChaseVal` inside `advChaseParams`. Supply `newTriggerPx` and the intended `newTriggerPxType`. Keep the same units and the original choice between following directly and using an offset. A maximum can change only when one was set at placement. The local chase variant omits `newOrdPx` because it has no fixed order price.

### Trigger orders with attached protection

In futures mode a trigger can pass one `attachAlgoOrds` entry to its ordinary child. The child can carry fixed TP/SL, dynamic perpetual TP/SL or a trailing stop. A pending trigger reserves its attachment's client ID. It releases the ID on cancellation or failure. A successful trigger passes responsibility for the attachment to the ordinary child, which arms protection on completion under the same fill rules as a direct entry.

```json
{"instId":"BTC-USDT-SWAP","tdMode":"isolated","posSide":"long","ordType":"trigger","side":"buy","sz":"1","triggerPx":"101","orderPx":"100","attachAlgoOrds":[{"attachAlgoClOrdId":"cover2","tpTriggerRatio":"0.03","tpOrdPx":"-1","slTriggerRatio":"-0.02","slOrdPx":"-1"}]}
```

When amending an untriggered order, include the new trigger and execution prices with the nested `new…` fields. The trigger has a single attachment without an attachment ID. Once triggered, query the ordinary order for its `attachAlgoId`. A trigger that starts a chase cannot carry protection.

## Perpetual chase orders

A [chase order](https://www.okx.com/help/how-to-use-chase-order) immediately creates a post-only limit order. Supply a same-side quote first. Send this signed instruction to `POST /api/v5/trade/order-algo`.

```json
{"instId":"BTC-USDT-SWAP","tdMode":"isolated","side":"buy","ordType":"chase","sz":"2","chaseType":"distance","chaseVal":"0.5","maxChaseType":"ratio","maxChaseVal":"0.02"}
```

The buy follows the best bid minus 0.5 USDT. A sell follows the best ask plus the offset. With no offset the order joins the best price. Both distance fields also support `ratio`, where `0.02` means 2%. The optional maximum requires both `maxChaseType` and `maxChaseVal`. The child reports `cancelSource=42` once the distance from its initial limit to the latest reference reaches the maximum.

The local risk clock checks once a second, ignoring the child itself when it is alone at the best price. The price rounds outward to the tick. A missing reference or a failed collateral check leaves the prior funded order in place. Neither the strategy nor its child accepts manual amendments. Use `cancel-algos` or cancel the linked child. Follow the parent on `orders-algo` and the ordinary child on `orders` with [source 34](https://www.okx.com/docs-v5/log_en/#2024-11-20-chase-order). Partial fills remain on the same order until completion or cancellation.

## Take profit and stop loss

Use `ordType=conditional` with `tpTriggerPx` and `tpOrdPx` for a take-profit order, or `slTriggerPx` and `slOrdPx` for a stop loss. A net conditional instruction containing both executes only the stop loss. To arm both legs use `oco`. The first activation disarms the other leg, even when the child order is still pending.

```json
{"instId":"BTC-USDT","tdMode":"cash","ordType":"oco","side":"sell","sz":"2","tpTriggerPx":"105","tpOrdPx":"104","slTriggerPx":"95","slOrdPx":"-1"}
```

Each leg takes a limit price or `-1` for a market execution. A spot market buy with `conditional` can select `tgtCcy`. Perpetual legs can select `last`, `mark` or `index` independently using `tpTriggerPxType` and `slTriggerPxType`. These strategies support net perpetual positions and long/short positions. Use `reduceOnly` for a net close. Use the corresponding `newTp…` or `newSl…` fields to modify a leg. Zeroing a price removes that leg. Keep at least one leg active. The strategy reports `actualSide` and the ordinary child reports `source` of `7`. Up to 100 TP/SL strategies may be pending per account and instrument.

### Resting perpetual take profit

A [limit take profit](https://www.okx.com/docs-v5/log_en/#2024-02-28) can rest in the order book immediately. For an existing long position, submit the following pair to `POST /api/v5/trade/order-algo` when the reference price is 100.

```json
{"instId":"BTC-USDT-SWAP","tdMode":"isolated","side":"sell","ordType":"oco","sz":"1","tpOrdKind":"limit","tpOrdPx":"105","slTriggerPx":"96","slOrdPx":"95","reduceOnly":true,"cxlOnClosePos":true}
```

The returned strategy ID identifies the stop. Read `linkedOrd.ordId` from the strategy or `linkedAlgoOrd.algoId` from the ordinary REST order. The TP order carries `isTpLimit="true"` on REST and WebSocket. The order channel omits the reverse link because its published nested ID type conflicts with the example. The simulator lists the remaining SL as a conditional order, mirrors the unfilled TP quantity and cancels the SL when the TP completes or is canceled. Exact partial-fill and reverse-cancellation behavior on OKX remains unverified. Amend the size via the ordinary TP order. An SL trigger cancels the resting TP with source 36, and an SL cancellation uses source 37.

### Full-position stops

Use `closeFraction="1"` instead of `sz` for one market-executed full-position stop per perpetual leg. Net mode requires `reduceOnly=true`. [The parameter update](https://www.okx.com/docs-v5/log_en/#2023-06-20) also allows a long or short position side. At activation the child is sized to the available position, taking into account existing closing orders. Read `closeOrderAlgo` on the position for the current strategy ID and its trigger prices. A fixed-size TP/SL with both `cxlOnClosePos=true` and `reduceOnly=true` is canceled if its position is closed independently.

## Attached protection

The signed REST order and batch order routes accept an entry in `attachAlgoOrds` for absolute-price TP/SL, OCO or a trailing stop. Identify the entry with `attachAlgoId` or `attachAlgoClOrdId` when amending. Use `newTpTriggerPx`, `newSlOrdPx` or the other fields listed by the amendment schema. After activation, use the strategy ID or the original `attachAlgoClOrdId` as `algoClOrdId`. The ordinary order's `clOrdId` is independent.

```json
{"instId":"BTC-USDT","tdMode":"cash","side":"buy","ordType":"limit","sz":"3","px":"100","attachAlgoOrds":[{"attachAlgoClOrdId":"cover1","tpTriggerPx":"110","tpOrdPx":"109","slTriggerPx":"95","slOrdPx":"-1"}]}
```

A live partially filled order keeps its attachment pending. On full execution or [cancellation of a partly filled parent](https://www.okx.com/help/okx-announcement-on-optimizing-order-placement-for-order-attached-take), protection is submitted for the executed amount. A cancellation without any execution creates no strategy. Reconcile through the order detail and strategy history. Check `failCode` and `failReason` on the attachment if the parent filled but its protection could not be placed.

On perpetual entries, `{"attachAlgoClOrdId":"take1","tpOrdKind":"limit","tpOrdPx":"105"}` in `attachAlgoOrds` creates an ordinary reducing limit when the entry fills. For one target, look it up with `GET /api/v5/trade/order` using the attachment's client ID as `clOrdId`. An optional `slTriggerPx` and `slOrdPx` in the same attachment link the exit to a stop. A partially filled, canceled entry creates an exit only for executed quantity. A failed exit leaves the entry fills intact and reports `failCode` on the parent attachment. Before activation, amend the price with `newTpOrdPx` or change the kind with `newTpOrdKind`.

A perpetual entry can use [dynamic TP/SL](https://www.okx.com/help/xi-strategy-order-types). For a buy, use a positive `tpTriggerRatio` and an `slTriggerRatio` between -1 and 0. Reverse the signs for a sell. Use multiples of 0.0001, the last price and market execution. The local engine applies the signed change to the actual average fill price, rounding once to the nearest tick (ties up). The parent retains the ratios and the activated strategy reports absolute prices. To change or delete a leg, supply `newTpTriggerRatio` or `newSlTriggerRatio`, with `"0"` meaning delete. Never supply a ratio and a fixed trigger for the same leg in one request.

The terminal accepts positive percentage magnitudes and displays the direction of the change. For a buy, Agory follows [error 54078](https://www.okx.com/docs-v5/en/#error-code) and sends a negative stop-loss ratio. The [request table](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order) lists a positive range for that case. This discrepancy remains unverified against the venue.

```json
{"instId":"BTC-USDT-SWAP","tdMode":"cross","side":"buy","ordType":"limit","sz":"1","px":"100","attachAlgoOrds":[{"tpTriggerRatio":"0.05","tpOrdPx":"-1","slTriggerRatio":"-0.02","slOrdPx":"-1"}]}
```

A perpetual entry can split a take profit into two to ten conditional targets. Supply one `sz` per target, with total size equal to the entry, distinct trigger prices or ratios, one shared price source and `tpOrdPx="-1"`. A separate stop-loss object can use `amendPxOnTriggerType="1"` to move its trigger to the parent's average execution price when the first take profit triggers. Split protection waits for a complete fill. Canceling the unexecuted part of a partially filled split entry does not arm it.

For split [limit targets](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order), use `tpOrdKind="limit"`, a distinct positive `tpOrdPx` and a size on each target. Keep all targets the same kind. After full entry execution, find the resting TP orders in ordinary pending orders. A separate SL covers this entry's remaining quantity. Agory treats the first fill on a limit target as the activation for cost-price SL. The precise partial-fill timing on OKX is unverified. Canceling or triggering this SL removes only this group's outstanding limits.

## Trailing stops

Place `ordType=move_order_stop` with either `callbackRatio` (for example `0.05` for 5%) or a fixed price distance in `callbackSpread`. Optionally supply `activePx` to wait for a price crossing before tracking starts. A sell follows the highest trade since activation, a buy follows the lowest. A reversal by the specified distance submits a market child with `source=25`. No funds are reserved while tracking. The current level is `moveTriggerPx`. Use the strategy cancellation route to stop tracking. Trailing stops cannot be amended.

Subscribe to [algo-advance](https://www.okx.com/docs-v5/en/#order-book-trading-algo-trading-ws-advance-algo-orders-channel) after logging in on the business socket. It sends the matching live strategies first, then changes. Filters include `instType`, `instId` and `algoId`. Trailing stops appear on this channel separately from `orders-algo`.

## Smart iceberg orders

Use [smart iceberg](https://www.okx.com/help/comprehensive-upgrade-of-the-iceberg-bot) on spot or perpetual markets to split a target across up to five visible limit orders. The following body starts immediately on a market with bids and asks.

```json
{"instId":"BTC-USDT","tdMode":"cash","side":"buy","ordType":"smart_iceberg","sz":"6","szLimit":"1","lmtOrderNumber":"3","aggressiveness":"mid"}
```

A buy starts at the best ask for `radical`, the midpoint for `mid`, or the best bid for `conservative`. Lower orders follow the [price ladder](https://www.okx.com/zh-hans/help/introduction-to-trading-bot-mode). A sell uses the opposite sides. The simulator treats `szLimit` as the minimum slice amount, joining a smaller tail to the preceding slice. Risk passes replenish filled levels, keep unchanged quotes in place and skip the strategy's own quotes when computing the next ladder. `pxLimit` bounds the submitted prices. A last price outside that bound pauses the strategy and releases visible orders.

Leave `triggerParams` empty for immediate activation or use `[{"triggerAction":"start","triggerStrategy":"price","triggerPx":"102"}]` to start on a crossing of the last trade. Query the strategy list for its settings. The `algo-advance` channel carries the cumulative child count, quantity and average execution price. Match ordinary orders using the returned `algoId`. Cancel the parent with `cancel-algos` to pull the entire ladder. The local scheduler stops after an individual child is canceled by a user or by risk controls.

For an RSI start, set `triggerParams` to `[{"triggerAction":"start","triggerStrategy":"rsi","timeframe":"3m","triggerCond":"cross_up","thold":"50","timePeriod":"14"}]`. Use a threshold from 1 to 100 and a timeframe of `3m`, `5m`, `15m`, `30m`, `1H`, `4H` or `1D`. The period is fixed at 14. Agory uses [Wilder smoothing](https://www.okx.com/learn/what-is-the-relative-strength-index) over completed, nonempty trade candles from that instrument. The first reading needs 15 closes and some movement. The local scheduler checks `above` and `below` against the latest reading. For `cross_up`, `cross_down` and `cross` the latest bar must close after placement and move strictly past the threshold. Missed bars update the indicator without retroactively placing orders.

## Time-weighted orders

The [time-weighted average price strategy](https://www.okx.com/help/xiii-time-weighted-average-price-twap) submits immediate-or-cancel slices. Both spot and perpetual orders use `POST /api/v5/trade/order-algo`. Choose either a constant distance (`pxSpread`) or a fraction from 0.0001 to 0.01 (`pxVar`). Use base quantities for spot and contracts for perpetuals.

```json
{"instId":"BTC-USDT","tdMode":"cash","side":"buy","ordType":"twap","sz":"5","szLimit":"2","pxSpread":"2","pxLimit":"101","timeInterval":"10"}
```

This example follows the best bid plus 2 USDT, up to 101. It pauses when the last price exceeds 101. A sell follows the best ask minus the distance and pauses below its lower limit. The local scheduler first checks on the next risk pass and scales each subsequent interval by a random factor between 0.5 and 1. It samples available opposite depth in range and, when needed, the requested average size. Sizes respect the lot step and the remaining target. A local price limit of zero disables the strategy-level cap. The exchange's own price bands still apply.

`timeInterval` is in whole seconds. Use a total greater than the average size. Funds are checked per slice. Only actual fills reduce the remaining target. A failed slice rolls back independently and stops the strategy. A restart skips missed intervals. In embedded use, advance the clock with `tick()`.

Subscribe to `algo-advance` for the count and accumulated fills. Query the strategy by ID or with `ordType=twap`, including paused strategies in pending results. The strategy references its most recent child. For all children filter ordinary orders by their returned `algoId`. Cancel a live or paused strategy using `cancel-algos`.

## Account mode

Local accounts start in Futures mode (`acctLv=2`) with both simple Spot and Futures modes available. [Check the switch](https://www.okx.com/docs-v5/en/#trading-account-rest-api-precheck-account-mode-switch) for blockers and inspect `sCode` inside `data`. The [write](https://www.okx.com/docs-v5/en/#trading-account-rest-api-set-account-mode) checks for pending orders, strategies and incompatible positions again inside the transaction. Spot mode (`1`) keeps cash trading and public market data available while disabling swap orders. Multi-currency and portfolio margin modes are not enabled locally.

### Spot fees

The [fee preference](https://www.okx.com/docs-v5/en/#trading-account-rest-api-set-fee-type) belongs to an individual account. Close its pending spot orders before switching. When using quote fees, a spot buy delivers the full purchased quantity and charges the fee on top of the purchase amount. Sell fees still come from the proceeds. Local Futures mode keeps fees in the received asset. The simulator retains the Spot preference when changing modes.

## Order rules

### Spot pre-open

A local operator can start an [OKX-style pre-open](https://www.okx.com/help/call-auction-mechanism) for a new USDT pair. Choose a future switch time in milliseconds and explicit upper buy and lower sell prices aligned to the tick.

```python
from agory import Exchange, PreQuote

with Exchange('market.sqlite3') as ex:
    end = ex.store.clock() + 3_600_000
    ex.add_spot('LIST-USDT', pre_quote=PreQuote(end, max_buy='110', min_sell='90'))
```

In [product data](https://www.okx.com/docs-v5/log_en/#2025-05-29), `listTime` starts the collection period and `contTdSwTime` ends it. The listed pair is live with `openType=pre_quote`. Limit orders reserve assets, allow amendments and cancellations, and can produce a bid above the best ask. Other order types fail with `51196`. Local price limits apply at submission. The simulation retains compliant orders at the switch. It does not cancel orders just for crossing a reference price.

At the switch, the single writer replays the queued limits in priority order using normal price-time matching. The service advances the clock automatically. Embedded applications can call `ex.tick()`. Trades use the earlier order's price, fees apply on execution and unfilled orders retain their priority. A buy paying fees in quote currency initially reserves the higher of both fee rates, then releases the excess. The first five minutes of continuous trading cap new orders at 10,000 USD or the configured lower limit. Pre-open produces no call auction result.

### Per-order amounts

Use `ex.set_order_amounts('BTC-USDT', limit='20000000', market='1000000')` to configure a local USDT listing. Both parameters are required. Use `None` to clear a limit. [The USD fields](https://www.okx.com/docs-v5/log_en/#2023-11-13) are separate from order quantities. Public and account instrument lists return `maxLmtAmt` for priced orders and `maxMktAmt` for spot market orders. Unconfigured amounts are blank. A swap accepts only the limit amount setting.

The simulator values USDT at USD parity. It checks the accepted price times the full submitted size, including amendments. A spot market order in quote units is checked against its requested amount. For a base-sized market order the local check uses the notional executable across the book before settlement. OKX's reference price for that conversion is unverified. A value above the configured cap fails with `51185`. Updating a cap leaves resting orders in place.

### Price limits

An operator can use `ex.set_depth_protection('BTC-USDT-SWAP', enabled=True)` on a local exchange to simulate [post-only SWAP trading](https://www.okx.com/docs-v5/log_en/#2026-05-06) during insufficient depth. With the restriction active the instrument reports `post_only` on both REST instrument lists and the WebSocket instrument channel. Post-only orders can be placed and amended. Resting orders can still be canceled. The local simulation uses the depth protection condition (`54012`), pauses liquidation of protected positions and allows adding isolated margin. Set `enabled=False` to resume normal matching. The simulator does not infer a depth threshold.

[Price limits](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-limit-price) and the public [price-limit channel](https://www.okx.com/docs-v5/en/#public-data-websocket-price-limit-channel) share the order admission calculation. A buy above `buyLmt` or a sell below `sellLmt` fails with `51006`. Set `pxAmendType` to the string `"1"` at placement or amendment to use the nearest permitted price instead. The default is `"0"`. Check the resulting `px` on the order. The channel checks for changes at 200 ms intervals.

The simulator uses the [index-based formula](https://www.okx.com/help/iii-price-limit-rules) with BTC-USDT templates. During the first ten minutes a swap starts with a 2% band. New spot listings have no initial band. Mature local USDT markets use a 0.5% floating width, capped at 1% from the internal spot index. Listings created before listing timestamps were stored follow the mature rules. Both prices are empty when a fresh index is missing.

The local averaging window is one minute. Risk passes sample the midpoint of two-sided quotes against the index and persist changes for recovery. Missing quotes do not add samples. Without observations the premium is zero. An embedded exchange uses `tick()` for risk passes. `add_swap(..., initial_limit="0.05")` selects a different initial width for an experiment. No order request can change those settings.

The [pending order limits](https://www.okx.com/help/adjustment-to-pending-order-limit-for-okx-trading-symbols) are 500 per instrument and 4,000 per account. Spot and swap instruments have distinct counts. The local check includes resting orders and active TP/SL orders. An OCO occupies one slot. A trigger or trailing stop needs a slot for its child at activation. Canceling an order frees capacity.

A taker can [match up to 1,000 maker orders](https://www.okx.com/docs-v5/log_en/#2023-09-28). A sweep that would consume another maker cancels the remainder with `cancelSource="33"`. FOK cancels in full without changing the book. Orders at the same price count separately.

- For a SWAP [optimal limit IOC](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order), send `ordType=optimal_limit_ioc` and omit `px`. The order takes up to the active buy limit or down to the active sell limit. Any remainder cancels immediately. Check `accFillSz` and `cancelSource` (`14` for an incomplete IOC). Without a local reference, this order cannot increase exposure or execute an unpriced close.
- Both products support `limit`, `market`, `post_only`, `ioc` and `fok`. Of these, only `market` omits `px`. [Self-trade prevention](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order) uses the taker's `stpMode` or the account default `acctStpMode` from `GET /api/v5/account/config`. The initial setting is `cancel_maker`. An embedded exchange can set `set_stp_mode(owner, mode)` for future orders. `cancel_taker` leaves the maker in place. `cancel_both` cancels both orders and conflicts with FOK (`50016`). Self-trade cancellations report `cancelSource=32`.

For an embedded exchange, `create_account("desk1", master="team")` creates a first-level
member of an existing account. The [master-level STP rule](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order)
covers the master itself and all members, including strategy children. A member inherits
the group's default for new takers. Membership is fixed at creation. Balances, positions,
orders and client IDs remain separate. The simulator excludes related accounts from
liquidation depth and groups reverse trades by master when updating the internal index.
- For spot use `tdMode=cash`. A market buy spends quote currency by default. A market sell specifies base quantity. Use `tgtCcy` to select `base_ccy` or `quote_ccy` explicitly. Fees come out of the asset received. If supplied, `tradeQuoteCcy` must match the local listing.
- [Spot price protection](https://www.okx.com/help/iii-price-limit-rules) cancels an entire order when its estimated fill price is more than 5% worse than the best opposite quote (`cancelSource=27`). The local estimate uses the volume-weighted average of planned fills before fees. It excludes self-trade cancellations. Equality passes. A spot market order can take only the portion within an active price band. When the band blocks the rest, completed fills stand and the remaining size cancels (`cancelSource=15`).
- A [spot market order](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order) can shrink to fit available funds. Set `banAmend` to `true` to reject the order when funds are insufficient. Check `sz` in the requested unit and `accFillSz` in base units. When sizing by the asset to receive, Agory uses executable local levels and rounds down to the lot step. It does not simulate OKX's advance price-risk reserve. Insufficient depth can still result in a partial fill with the remainder canceled.
- For a swap such as `BTC-USDT-SWAP`, use `tdMode=isolated` or `cross`. Size is in contracts. One contract represents one unit of the base asset and can be divided by the lot size. In net mode a sufficiently large opposite trade reverses the position. Use `reduceOnly=true` for a close without reversal.
- [Leverage previews](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-leverage-estimated-info) use the current local mark, entry costs and reserved collateral. Specify `posSide` in hedge mode to select a leg. Cross leverage changes both directions together. Estimates leave the wallet unchanged. A pending order or a shortfall may prevent the actual change. Without a fresh mark the estimate shows zero opening capacity and no liquidation price.
- In hedge mode, `buy/long` and `sell/short` open separate legs. `sell/long` and `buy/short` close them. Cross leverage is shared by both directions. Isolated hedge leverage is set per `posSide`.
- With a fresh local index, a [perpetual market order](https://www.okx.com/help/x-basic-order-types) starts at the buy or sell limit. Remaining size can stay open, including on a full-position close or a strategy child. The local engine checks the limit every 500 ms for up to ten minutes. An unchanged limit preserves priority. A price change resets priority and reserves collateral again. If the index expires or the new reservation fails, the prior quote remains. After ten minutes automatic repricing stops. Cancel a live market order before placing a replacement. A stale index permits only paired reductions under the existing risk checks.
- For amendments `newSz` includes fills already received. Reducing it to or below the filled quantity completes the order as `filled` and releases the remainder. Do not include the same order twice in one amendment batch. When both identifiers are supplied, `ordId` takes precedence over `clOrdId`.

### Reconcile a position close

Send a unique `clOrdId` with [close-position](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-close-positions). The acknowledgment does not report execution. After acceptance or a lost response, query `trade/order` by instrument and client ID. Compare its `accFillSz` to `trade/fills` for the resulting `ordId` and check `account/positions` for the same margin mode and position side. An empty book can leave the entire position and the closing order open. Rechecking the outcome must not submit a second close.

### Cancel all after

Send a signed [countdown](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-cancel-all-after) with the trading permission. Omit `tag` for the account or match the case-sensitive tag of orders to protect. Up to 20 [tag timers](https://www.okx.com/docs-v5/log_en/#2024-06-19) can run alongside the account timer. The limit is one request per second per account and tag. The response uses Unix seconds for `ts` and `triggerTime` as in the published example.

The local clock checks deadlines at startup and during risk passes. Cancellation releases the unfilled remainder of resting spot and perpetual orders. Check the orders channel or order history for `cancelSource="20"`. Separate untriggered strategies and open positions remain in place.

## Receipts and retry

Using the wrong HTTP method on a listed route returns HTTP 405 with code `50115`. Trading errors may arrive with HTTP 200. Inspect `code`, `msg` and each `data[].sCode` and `sMsg`. A batch can return `2` for partial success. Each input commits independently. `1` indicates that all order operations failed. Common codes include `51000` for invalid parameters, `51008` for insufficient funds or unavailable collateral, `51603` for unknown orders, and `50011` for rate limits.

For a rejected reduce-only order, distinguish no position (`51169`), an order in the same direction (`51170`) and size above the available amount (`51112`). A market close blocked by pending closing orders returns HTTP 429 with `51115`. Reconcile those orders before deciding whether to use `autoCxl`. A post-only amendment that would cross returns `51511` and leaves the original order live unless `cxlOnFail` is true.

Clients upgrading from 0.2.0 must remove the local `Idempotency-Key` header. Each submission is independent. Choose a fresh `clOrdId` for each order and reconcile lost acknowledgments by instrument and client ID before resubmitting. Reconcile every batch item separately. Client IDs need only be unique among active orders. Use `ordId` for unambiguous history. Only placement and amendment, including their batch forms, support a millisecond `expTime` deadline (REST header or WS message field).

## Request limits

Agory uses per-process sliding windows. Public REST counts by client IP. Private operations count by account across all its keys. [Trading quotas](https://www.okx.com/docs-v5/en/#overview-rate-limits-trading-related-apis) are shared between REST and WebSocket. The [operation table](../src/agory/limits.py) specifies the limits for each method and route.

- Balance allows 10 requests per 2 seconds per account. Other queries have their own windows.
- Placement, amendment and cancellation each allow 60 single orders per 2 seconds per account and instrument. A batch of one consumes the single-order quota. Larger batches consume separate quotas of 300 orders per 2 seconds for each operation and instrument. A rejected quota check does not reserve capacity on another instrument.
- New orders and amendments also share the [account cap](https://www.okx.com/docs-v5/en/#overview-rate-limits-sub-account-rate-limit) of 1,000 orders per 2 seconds. Cancels and position closes do not consume this cap. The service checks all quotas before processing a batch. After admission, each order can succeed or fail separately.
- A refused request returns `50011` for most operations, `58102` for transfers (2 requests per second per account and currency) or `50061` for the combined cap. These business errors can use HTTP 200. No rejected order is submitted by the limiter. A restart clears the counters.

The local transport accepts private request bodies and socket frames up to 128 KiB.

## WebSocket

Use the same host as REST. Send JSON text frames and the literal text `ping` for a `pong`. Send the heartbeat before 30 seconds of inactivity. [Connections](https://www.okx.com/docs-v5/en/#overview-websocket-connect) are limited to three openings per IP per second across all WS URLs. Each connection shares 480 login, subscribe and unsubscribe requests per hour. Over-limit control requests return `60014`. The [subscription arguments](https://www.okx.com/docs-v5/en/#overview-websocket-subscribe) must fit in 64 KiB.

Read the [close frame](https://www.okx.com/docs-v5/en/#error-code-websocket-public-close-frame) before reconnecting. An idle connection closes with `4004`. If a key is revoked after login, the session closes with `4007`. Discard the old credentials. An oversized message closes the connection with `1009`.

For [strategy updates](https://www.okx.com/docs-v5/en/#order-book-trading-algo-trading-ws-algo-orders-channel), log in on `/ws/v5/business` and subscribe to `{"channel":"orders-algo","instType":"SPOT"}`. There is no initial snapshot. Reconcile via REST after subscribing and after reconnecting. A trigger failing for insufficient funds (`51008`) has a REST failure record without an `orders-algo` failure push.

For each [private channel](https://www.okx.com/docs-v5/en/#overview-websocket-connection-count-limit), an account can have up to 30 subscribed connections. Multiple filters on one connection count once. After the subscription acknowledgment, check `channel-conn-count` or `channel-conn-count-error`. A failed channel does not stop trading operations or other subscriptions. Disconnecting or removing the last filter releases the slot.

| Socket | Channels or operations |
| --- | --- |
| `/ws/v5/public` | `instruments`, `tickers`, `books-l2-tbt`, `books50-l2-tbt`, `books`, `books-rpi`, `books5`, `bbo-tbt`, `bbo-rpi-tbt`, `price-limit`, `trades`, `index-tickers`, `mark-price`, `funding-rate`, `open-interest`, `liquidation-orders` |
| `/ws/v5/business` | `candle1m`, `index-candle1m`, `mark-price-candle1m` and their supported bar intervals, plus `trades-all`. After login, `orders-algo` and `algo-advance` |
| `/ws/v5/private` | `account`, `positions`, `balance_and_position`, `liquidation-warning`, `orders`, and the single and batch order placement, amendment and cancellation operations |

```json
{"op":"subscribe","args":[{"channel":"books","instId":"BTC-USDT-SWAP"},{"channel":"index-tickers","instId":"BTC-USDT"},{"channel":"mark-price","instId":"BTC-USDT-SWAP"}]}
```

Use `instType` instead of `instId` for `instruments` and `liquidation-orders`. Public liquidation events omit account identifiers. For a private API connection send `client.login_frame()` as JSON first. The timestamp is Unix seconds. Its signature covers that timestamp followed by `GET/users/self/verify`. Wait for a successful login event.

```json
{"op":"subscribe","args":[{"channel":"orders","instType":"SWAP"},{"channel":"positions","instType":"SWAP"},{"channel":"account"}]}
```

```json
{"id":"request1","op":"order","args":[{"instIdCode":123456,"tdMode":"isolated","posSide":"net","side":"buy","ordType":"limit","sz":"1","px":"100"}]}
```

[`account`](https://www.okx.com/docs-v5/en/#trading-account-websocket-account-channel) and [`positions`](https://www.okx.com/docs-v5/en/#trading-account-websocket-positions-channel) send an initial `snapshot` and periodic snapshots with integer `curPage` and boolean `lastPage`. The UI and agents should merge each `event_update` by currency or position ID. Events omit page metadata. An event due at the snapshot boundary goes first. If local equity cannot be valued because a mark has expired, existing cash stays visible with empty equity and restricted availability.

To disable periodic updates, send `"extraParams":"{\"updateInterval\":\"0\"}"` inside the subscription argument. Positions also accept 2000, 3000 and 4000 milliseconds. Agory uses five seconds for the default positions interval and for regular account snapshots. The latter is a local timing choice.

The [`balance_and_position` channel](https://www.okx.com/docs-v5/en/#trading-account-websocket-balance-and-position-channel) starts with nonzero cash and open positions. Subsequent events reflect committed transfers, executions, liquidations, funding, margin adjustments or leverage changes. Cash entries contain only `ccy`, `cashBal` and `uTime`. Order holds and changes in unrealized PnL alone do not create cash events. Use `account` and `positions` for risk and available collateral.

The [position risk warning](https://www.okx.com/docs-v5/en/#trading-account-websocket-position-risk-warning) channel uses the [default liquidation gear](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-account-configuration) (`liquidationGear=-1`). A subscription checks current positions, then reports those at or below a 300% margin ratio at most once per open position per hour. Use `instType=SWAP` or `ANY`, optionally filtered by `instFamily` or `instId`. Isolated legs use their own margin. Cross positions use the shared ratio before applying filters. A missing mark suppresses the affected valuation. Local throttling resets on resubscription. A fast liquidation can precede the alert.

The private [`fills` channel](https://www.okx.com/docs-v5/en/#order-book-trading-trade-ws-fills-channel) requires VIP4 or higher. Ordinary accounts receive error `64003`. For an eligible account,
subscribe to `{"channel":"fills"}` with an optional `instId`. No history
is pushed. Taker executions at the same price in one matching pass share
one record and the final trade ID. Maker executions are separate. Client
order IDs outside the positive signed 64-bit decimal format appear as
`"0"` on this channel only. Use `orders` and reconcile execution IDs
with REST `GET /api/v5/trade/fills`, including non-order-book events.

An operator can provision a local fixture with
`ex.create_account('desk', vip=4)` before issuing a key. The optional
Python argument accepts 0 (the default, Lv1) through 9. It cannot be
set via v5. Standard members inherit the master tier at the next
[UTC+8 midnight](https://www.okx.com/help/trading-fee-rules-faq).
The tier is fixed for that fixture. Fees stay instrument-specific, and
automatic volume grading and fill-ratio rate upgrades are not simulated.

Both `orders` and `positions` require `instType`. Subscribe to `orders` before trading. No initial order history is pushed.

WS order operations are `order`, `amend-order`, `cancel-order`, `batch-orders`, [`batch-amend-orders`](https://www.okx.com/docs-v5/en/#order-book-trading-trade-ws-amend-multiple-orders) and [`batch-cancel-orders`](https://www.okx.com/docs-v5/en/#order-book-trading-trade-ws-cancel-multiple-orders). The corresponding REST batch paths end in `amend-batch-orders` and `cancel-batch-orders`. Use a distinct alphanumeric request `id` of up to 32 characters. A malformed argument list returns an order reply with code `60013` and empty `data`.

Replace the example number 123456 with the integer from `GET /api/v5/public/instruments?instType=SWAP`. The WS [placement](https://www.okx.com/docs-v5/log_en/#2026-03-26) and [amendment and cancellation](https://www.okx.com/docs-v5/log_en/#2026-04-07-deprecate-instid-request-parameter-in-ws-order-operation-channels) changes apply to both single and batch requests. REST order details show the last execution. The private orders channel reports execution fields for the current update only.

Private operation IDs correlate responses. After an interrupted instruction, reconcile via REST before retrying. Reconnect, authenticate again and resubscribe. Account and position subscriptions provide an initial snapshot. Order and trade events start at subscription time. Closing a leg publishes zero size for its old ID.

Business channels support the [documented candle periods](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-ws-candlesticks-channel), including 5D and 5Dutc. Only trade candles support 1s. The [retired half-year and year periods](https://www.okx.com/docs-v5/log_en/#2022-12-28) are unavailable. These subscription names do not extend REST bar parameters.

Pushes follow the local clock. Changed quotes use 100 ms for tickers, index and depth snapshots or deltas, 10 ms for best bid/offer, 200 ms for marks, 1 s for candles and 3 s for open interest. Funding uses 30 s. Quiet marks repeat every 10 s and quiet indices every minute. The server can coalesce changes and delivery can take longer under load.

Read the instrument list from `GET /api/v5/public/instruments`. The [`instruments` subscription](https://www.okx.com/docs-v5/log_en/#2022-12-28) only reports subsequent changes.

For 10 ms incremental depth, sign in on `/ws/v5/public` with a local
VIP4 or higher key. `books-l2-tbt` carries 400 levels and
`books50-l2-tbt` carries 50. Both use the same snapshot and incremental
format as `books`. A public login grants no private data or order access.
The 400-level tick stream [takes precedence](https://www.okx.com/docs-v5/log_en/#2024-07-17)
over `books` and `books50-l2-tbt` on the same connection and instrument.
Subscribing to it replaces both. Adding either while it is active produces
a subscription acknowledgment followed by `64004`.

For [`books`](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-ws-order-book-channel), start with a snapshot (`prevSeqId=-1`). Replace levels or delete zero sizes. Each update must link its `prevSeqId` to the previous `seqId`. IDs need not be consecutive. Discard the local book and resubscribe if the link is broken. The [deprecated checksum](https://www.okx.com/docs-v5/log_en/#2026-06-23-deprecation-of-checksum-field-in-order-book-channels) is always zero. A minute without changes produces empty arrays and repeats the sequence ID. `books5` and `bbo-tbt` deliver complete snapshots instead.

[`books-rpi`](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-get-rpi-order-book) uses the same snapshot and delta sequence rules as `books` and omits `checksum`. On REST and WebSocket each row is `[price, totalQty, nonRpiQty, count]`. Only visible RPI quotes contribute to total quantity and order count. The [separate `bbo-rpi-tbt` snapshot](https://www.okx.com/docs-v5/log_en/#2026-10-27) shows the best RPI level including hidden orders, using `[price, rpiQty, "0", rpiOrderCount]`. An empty side is `[]`.

[`trades`](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-ws-trades-channel) groups executions by taker order and price. Local executions have a single source. The last trade ID identifies each group, and `count` gives its size in matches. [`trades-all`](https://www.okx.com/docs-v5/en/#order-book-trading-market-data-ws-all-trades-channel) on the business connection delivers individual executions. Both start with new trades only. After reconnecting, query trade history to recover missed executions.

## Simulation model

Agory forms prices solely from local matches. An empty swap can have an index and mark while its last trade is blank. An accepted underlying spot print gives a 60-second reference. Subsequent prints are averaged with the previous index. A jump over 10% needs a second aggressive order within one minute and within 3% of the candidate. Same-account fills are prevented and rapid reversals by the same pair are excluded from pricing. Coordinated multi-account behavior can still affect the market.

Perpetual trades contribute one premium sample per aggressive order. The basis is capped at ±2% and smoothed with weight 1/4. Mark equals index times one plus basis. Every eight hours, the funding rate is the configured interest (default 0.01%) plus one eighth of the basis, capped at ±0.1%. When no current price is available, this simulator returns an empty `idxPx` or `markPx` and withholds the rate. Check the price fields directly. While stale, new exposure, liquidation and funding are blocked. Paired reductions and cancellations remain possible. Missed stale funding intervals are skipped.

The 60-second cutoff is specific to this simulator. The exact error returned by OKX for a missing reference price has not been established. Do not infer a stale price from `51008` alone. The spot order API accepts the listed quote currency. Custom `slippagePct` is not supported. See the price limits and RPI sections above for `pxAmendType`, `rpiTakerAccess` and `rpiPxRound`.

[Position tiers](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-position-tiers) limit exposure at the selected leverage. The local BTC and ETH families use 99 bands derived from the public SWAP schedules on 2027-01-02. Other local families use the BTC schedule. Tier boundaries respect the listed lot and use local contracts. Isolated hedge legs count independently. Cross hedge orders share a cap across both legs. Net reversals count the new exposure. The simulation uses the same family schedule for both directions. The service does not fetch remote prices or risk settings. Maintenance now starts at 0.4% of marked notional and rises with the size of the position. Upgrading changes margin ratios and estimated liquidation prices for existing positions.

The maintenance margin ratio includes the estimated taker fee to close open
positions at the mark. The reported `mmr` remains the maintenance amount alone.
Cross legs share the USDT risk ratio, also shown in balance details when all
their marks are valid. A missing mark on an isolated leg does not hide a valid
cross ratio. The fee estimate affects risk checks and liquidation price previews
without charging the wallet. Pending orders are represented by their local holds,
without a full account simulation of every possible execution.

At a maintenance margin ratio of 100% or below, the engine cancels eligible
orders and checks risk again. Isolated risk affects ordinary orders and strategies
on the same leg. Cross risk cancels cross orders and strategies, local spot orders
reserving USDT and isolated opening limits. In hedge mode it also cancels
isolated opening stop losses. Isolated closing orders and unrelated isolated
strategies survive cross risk. A risk-canceled entry cannot re-arm exits on the
liquidating leg. Protection for filled size on a separate isolated leg is retained.

For [isolated](https://www.okx.com/help/vii-introduction-to-the-isolated-mode-of-single-multi-currency-portfolio-margin) and [cross](https://www.okx.com/help/iii-single-currency-margin-cross-margin-trading) perpetual positions, it places a forced order on the local book to reach the previous tier's maximum whole lot. If risk persists, it repeats the check after each step and closes the remaining position at tier one. The order category records the intended reduction (`partial_liquidation` or `full_liquidation`), independently of how much liquidity was available. If liquidity runs out, the next risk pass recalculates the needed size.

In cross hedge mode, the simulator first offsets opposite legs of the same
contract at the mark. Both close in one transaction. The transfer generates
private fills and liquidation updates, without adding public trades or changing
candles. The simulator rounds the matched notional down to eight decimal places
on both legs. The remaining risk is rechecked before placing orders on the
book. With multiple cross contracts the next step prioritizes the more liquid
market. The simulator compares visible opposite-side size from other owners,
up to 1,000 makers per book, valued at each local mark. It recomputes depth and
risk after each step. A dry market does not block another contract. The venue's
exact liquidity score, public tape treatment of internal transfers and takeover
pricing for market orders remain unverified.

Uncovered losses post to a signed simulated insurance ledger. Estimated liquidation prices hold other instruments' marks fixed. External USD valuations, tiered portfolio margin, inverse contracts, options and real deposits or withdrawals are outside this implementation.
