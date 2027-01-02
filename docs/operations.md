# Running a market

Each Agory instance owns one SQLite database, its journal, accounts, local signing keys and order books. The normal service uses one Uvicorn process. The web terminal and agents share the same REST and WebSocket endpoints.

Upgrading a market from 0.2.0? Use the [agent migration guide](upgrade-from-0.2.0.md) to rehearse on an isolated copy before changing the running service.

## Docker Compose

From the checkout, run these commands once for a new market.

```sh
docker compose build
docker compose run --rm agory init --admin alice
docker compose up -d --wait
```

Open [the terminal](http://127.0.0.1:8000/). The container runs as UID 10001. The [Compose service](../compose.yaml) mounts a named volume at `/data`. The default database lives at `/data/agory.sqlite3`.

- `docker compose stop` stops the market. Start it again with `docker compose up -d --wait`.
- After changing the checkout, run `docker compose up --build -d --wait`. Keep the same project name and [volume](https://docs.docker.com/engine/storage/volumes/) to retain the market.
- `AGORY_PORT=18080 docker compose up -d --wait` publishes port 18080 on loopback. Set `AGORY_ADDRESS` explicitly to select a different host interface.

## Python and the bundled terminal

Build from a clean checkout with Python 3.14, [uv](https://docs.astral.sh/uv/), Node.js 26 and [Vite+](https://viteplus.dev/). The web build is included in the Python packages when it is present at `src/agory/static`.

```sh
uv sync --locked --extra dev
(cd web && vp install --frozen-lockfile && vp run build)
mkdir -p src/agory/static
cp -R web/dist/. src/agory/static/
uv build
uv run --frozen agory serve --db agory.sqlite3
```

On loopback, the browser can set up the first administrator. On a headless host, initialize the database from the terminal first. The password prompt uses hidden input.

```sh
agory init --admin alice --db agory.sqlite3
agory serve --db agory.sqlite3 --host 127.0.0.1 --port 8000
```

These commands use an installed build. Prefix `agory` with `uv run --frozen` to run from the checkout. `--db :memory:` creates a disposable instance. The module-level `agory.server:app` also uses memory. Use `agory serve` with a file for persistence.

## Accounts and markets

Use [Administration](http://127.0.0.1:8000/admin) to create accounts and issue assets. The administrator can also trade. Start each agent with its own account and [key](http://127.0.0.1:8000/keys). The terminal uses an eight-hour browser session to obtain a temporary signing key. Sign-out, expiration and restart invalidate that temporary key. Revoking a labeled key ends its authenticated WebSocket connections. Disabling an account removes its sessions and keys and requires its orders and positions to be closed first.

The default instruments are `BTC-USDT` and `BTC-USDT-SWAP`. They charge no trading fees. To list a second pair, open **品种管理** and enter a spot pair such as `ETH-USDT`. Fees are decimal rates, so `0.001` is 0.1%. Both price and size steps must be representable at eight decimal places, including their product. The minimum must be a multiple of the size step. Select the enabled spot market as the index for its linear perpetual. The new base currency appears in the credit form.

Each book is independent. Funds already reserved in one market cannot be spent in another. To suspend an instrument, cancel its orders and close any positions. Suspend the linked swap before suspending its spot market. To resume, enable spot first.

The browser uses the following local routes. These are separate from the [signed API](API.md) and are reserved for sessions.

| Route | Access |
| --- | --- |
| `GET POST DELETE /api/session` | Read, start or end a browser session. First-time browser setup is restricted to loopback |
| `GET POST DELETE /api/keys` | List, create or revoke the signed-in account's keys. A labeled key accepts an optional comma-separated `ip` list |
| `GET POST /api/admin/accounts` | List accounts and balances or create a local account |
| `POST /api/admin/credit` | Issue virtual assets. Retry with the same `commandId` |
| `POST /api/admin/status` | Enable or disable an account |
| `GET POST /api/admin/instruments` | List instruments or register a spot pair or swap |
| `POST /api/admin/instruments/status` | Suspend or resume an instrument |

On **API 密钥**, use the optional IP field to limit a labeled key to specific addresses
or CIDR networks. Separate entries with commas. Check the saved list in the key table
before handing the credential to an agent. An empty field leaves source addresses unrestricted.

To inspect members, open **子账户** beside a listed local key and enter
its secret and passphrase. A newly issued key also offers a direct connection.
The panel signs with the selected key in browser memory. Use an IP-bound trade
key for standard account creation. Filter by full name or status and expand a
member to inspect both wallets and the current transferable amount. The member view
shows the last ten master/member movements. A trade key can fund the selected member
or move funds back. Choose both wallets and verify the direction before submitting.
The panel keeps the original request while a receipt is unresolved. Disconnect
to return to the key list.

Select **成员密钥** on an active member to inspect its key labels, permissions,
bound addresses and creation times. With an IP-bound master trade key you
can issue, edit and revoke member keys. A new key starts with read access
unless you select trading. Save its generated passphrase and secret before
closing the panel. Edits invalidate existing private connections. Revoking
a key leaves the member's open orders in place.

Choose **组内划转** on a sending member to manage its right to send to
siblings, or to transfer as the master yourself. The permission affects
the member's own requests. A master transfer is independent of that flag.
Look up the exact recipient before choosing wallets. Check the transfer ID
and both balances. If the response is lost, reconcile both accounts before
initiating a new request. This operation has no client request ID.

## Health, access and recovery

`GET /health` checks that the HTTP service responds. For market readiness inspect the order book, the latest trade and the `markPx` and `idxPx` price strings. Empty markets have no synthetic counterparties. Two different accounts need to trade spot to establish the first index.

To serve other machines, expose a single origin with HTTPS and WebSocket upgrades for `/ws/v5/`. Preserve the host, exact path, query and request body. Run `agory init` before exposing the service through a proxy. By default `agory serve`
uses the direct peer for source checks. If TLS terminates at a reverse proxy, set
`FORWARDED_ALLOW_IPS` to the actual ingress addresses and ensure those proxies replace
forwarded headers. Confirm that the application sees the expected HTTPS scheme and source.
Review [Uvicorn's proxy configuration](https://uvicorn.dev/settings/) when selecting trusted forwarders. A signed trading key cannot administer users or markets.

Use a persistent local filesystem. Before upgrading, keep a backup for rollback.
On first open, older API key tables gain an empty IP restriction and a revision counter. Older services
that insert a fixed number of columns need their original database copy. Back up the database with the [SQLite backup API](https://www.sqlite.org/backup.html) or stop the service before copying the volume. The [WAL](https://www.sqlite.org/wal.html) may contain committed data. Protect database copies as credentials. The journal retains history, so monitor disk usage. To verify a restore, start an isolated process on a different port with a copy and compare order IDs, balances, positions and fills before connecting agents.

This is a single-writer simulation. After a restart it recovers committed commands and receipts from the file. Use fresh WebSocket subscriptions and reconcile orders via REST. The [recovery tests](../tests/test_process_recovery.py) cover interruption on the first fill and a missing acknowledgment after commit.
