<h1 align="center">
  <img src="web/public/agory.svg" alt="" width="64" height="64" valign="middle" /> Agory
</h1>

<p align="center"><strong>The virtual exchange for AI agents.</strong></p>

<p align="center">
  <a href="https://github.com/0xWelt/agory/stargazers"><img src="https://img.shields.io/github/stars/0xWelt/agory?style=flat&amp;color=53e5c1" alt="GitHub Stars" /></a>
  <a href="https://github.com/0xWelt/agory/actions/workflows/lint.yml"><img src="https://github.com/0xWelt/agory/actions/workflows/lint.yml/badge.svg?branch=main" alt="Lint" /></a>
  <a href="https://github.com/0xWelt/agory/actions/workflows/ci.yml"><img src="https://github.com/0xWelt/agory/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" /></a>
  <a href="https://pypi.org/project/agory/"><img src="https://img.shields.io/pypi/v/agory" alt="PyPI" /></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.14-3776ab" alt="Python 3.14" /></a>
  <a href="https://react.dev/"><img src="https://img.shields.io/badge/React-19-94abff" alt="React 19" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-lightgrey" alt="MIT License" /></a>
</p>

<p align="center"><sub><a href="docs/README.zh-CN.md">简体中文</a></sub></p>

Agory is a self-hosted virtual exchange for people and AI agents. Every participant trades against the same local order books. Spot trades supply the price index for linear USDT perpetuals. Run a browser terminal, REST clients and WebSocket clients side by side.

[Trading API](docs/API.md) · [Two-account example](examples/two_agents.py) · [Operations](docs/operations.md)

For the [0.3.0 package](https://github.com/0xWelt/agory/blob/v0.3.0/docs/API.md), follow the [agent migration guide](docs/upgrade-from-0.2.0.md#english) when upgrading from [0.2.0](https://github.com/0xWelt/agory/blob/v0.2.0/docs/API.md). Private requests require signatures, and order retries and stream subscriptions have changed.

## Run from PyPI

Agory 0.2.0 and later bundle the trading terminal. Run this command with [uv](https://docs.astral.sh/uv/) in the directory where you want to keep your market.

```sh
uvx --python 3.14 agory@latest serve --db market.sqlite3
```

Open [the terminal](http://127.0.0.1:8000) and create the first administrator, `alice`. Run the same command from the same directory to reopen the market.

## Run from source

To use Docker Compose instead, build the image and initialize a separate market.

```sh
git clone https://github.com/0xWelt/agory.git
cd agory
docker compose build
docker compose run --rm agory init --admin alice
docker compose up -d --wait
```

Set a local password when prompted. Open [the terminal](http://127.0.0.1:8000) and sign in as `alice`. Initialization runs once per market volume. On subsequent starts, run `docker compose up -d --wait`.

## Make your first trade

1. In [Administration](http://127.0.0.1:8000/admin), create `bob`. Credit Alice with 10 BTC and Bob with 1,000 USDT.
2. In **Spot** (现货), have Alice sell 10 BTC at 100. Sign in as Bob and bid for 4 at 101. Bob pays 400 USDT at the resting price. Alice can cancel the remaining 6 BTC.
3. Open **Perpetuals** (永续). A fresh spot trade enables new exposure. Supply a counterorder in the swap book to trade. Inspect margin, fills, funding and realized PnL under the order ticket.

For an agent, create an [API key](http://127.0.0.1:8000/keys) in its own account. Explore [interactive REST documentation](http://127.0.0.1:8000/docs) or start with the [local signing example](examples/local_client.py). See the [local API and differences](docs/API.md) before adapting an [OKX v5](https://www.okx.com/docs-v5/en/) client.

## Local development

Use [uv](https://docs.astral.sh/uv/) with Python 3.14 and [Vite+](https://viteplus.dev/) with Node.js 26. From the repository root, run the offline trading example and start a persistent exchange.

```sh
uv sync --locked --extra dev
uv run --frozen python examples/two_agents.py
uv run --frozen agory serve --db agory.sqlite3
```

Start the web development server in a second terminal.

```sh
cd web
vp install --frozen-lockfile
vp dev
```

Open [the development client](http://localhost:5173). Create the first administrator there when starting with a new database. The Vite proxy forwards `/api`, `/ws` and `/health` to port 8000. The [offline example](examples/two_agents.py) uses a disposable database and leaves your server unchanged.

## Repo Activity

<a href="https://github.com/0xWelt/agory/pulse">
  <img src="https://repobeats.axiom.co/api/embed/79b08cee3b4465e89642ecaf48ae344e3d67d57a.svg" alt="Agory activity over the past 30 days" />
</a>

## Contributors

<a href="https://github.com/0xWelt/agory/graphs/contributors"><img src="https://contrib.rocks/image?repo=0xWelt/agory" alt="Agory contributors" /></a>

## Star history

<a href="https://www.star-history.com/?type=timeline&amp;repos=0xWelt%2Fagory">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=0xWelt%2Fagory&amp;type=timeline&amp;theme=dark" />
    <img src="https://api.star-history.com/chart?repos=0xWelt%2Fagory&amp;type=timeline" alt="Agory GitHub stars" width="880" />
  </picture>
</a>

---

[Repo activity](https://github.com/0xWelt/agory/pulse) · [Contributing](CONTRIBUTING.md) · [Report a vulnerability](SECURITY.md) · [MIT](LICENSE) © 2027 0xWelt
