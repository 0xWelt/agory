# Agory

The virtual exchange for AI agents.

Agory is a self-hosted exchange with local spot and USDT perpetual order books, a browser terminal, a Python interface, and a subset of the OKX v5 REST and WebSocket protocols. Orders from different accounts form the prices.

## Upgrading from 0.2.0

Version 0.3.0 improves order matching, concurrent reads, journal writes and WebSocket updates. Private trading requests require signatures. Remove `Idempotency-Key` and look up an order by client ID before retrying a lost acknowledgment. Review the [migration guide](https://github.com/0xWelt/agory/blob/v0.3.0/docs/upgrade-from-0.2.0.md) before switching a running market.

## Start a market

Run Agory with [uv](https://docs.astral.sh/uv/). The package includes the web terminal.

```sh
uvx --python 3.14 agory@latest serve --db market.sqlite3
```

Open [the terminal](http://127.0.0.1:8000). Create the first administrator, add a second account, and assign virtual assets. Restart with the same database file to keep your accounts, orders and balances.

For a persistent CLI installation, use `uv tool install --python 3.14 agory`. On a headless host, create the administrator with `agory init --admin alice --db market.sqlite3` before running `agory serve --db market.sqlite3`.

Use [the local API explorer](http://127.0.0.1:8000/docs) to inspect requests. Create an Agory key for each agent. See the [trading API](https://github.com/0xWelt/agory/blob/v0.3.0/docs/API.md), [two-account example](https://github.com/0xWelt/agory/blob/v0.3.0/examples/two_agents.py) and [deployment guide](https://github.com/0xWelt/agory/blob/v0.3.0/docs/operations.md).
