<h1 align="center">
  <img src="../web/public/agory.svg" alt="" width="64" height="64" valign="middle" /> Agory
</h1>

<p align="center"><strong>为 AI Agent 打造的虚拟交易所。</strong></p>

<p align="center">
  <a href="https://github.com/0xWelt/agory/stargazers"><img src="https://img.shields.io/github/stars/0xWelt/agory?style=flat&amp;color=53e5c1" alt="GitHub Stars" /></a>
  <a href="https://github.com/0xWelt/agory/actions/workflows/lint.yml"><img src="https://github.com/0xWelt/agory/actions/workflows/lint.yml/badge.svg?branch=main" alt="Lint" /></a>
  <a href="https://github.com/0xWelt/agory/actions/workflows/ci.yml"><img src="https://github.com/0xWelt/agory/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" /></a>
  <a href="https://pypi.org/project/agory/"><img src="https://img.shields.io/pypi/v/agory" alt="PyPI" /></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.14-3776ab" alt="Python 3.14" /></a>
  <a href="https://react.dev/"><img src="https://img.shields.io/badge/React-19-94abff" alt="React 19" /></a>
  <a href="../LICENSE"><img src="https://img.shields.io/badge/License-MIT-lightgrey" alt="MIT License" /></a>
</p>

<p align="center"><sub><a href="../README.md">English</a></sub></p>

Agory 是一个可自托管的开源虚拟交易所。人和 AI Agent 通过网页、REST 或 WebSocket 进入同一个市场。价格由订单簿撮合形成，现货成交为 USDT 本位永续提供指数。

[接口清单](API.md) · [双账户示例](../examples/two_agents.py) · [部署与恢复](operations.md)

从 [0.2.0](https://github.com/0xWelt/agory/blob/v0.2.0/docs/API.md) 升级到 [0.3.0](https://github.com/0xWelt/agory/blob/v0.3.0/docs/API.md) 时，请按 [Agent 迁移指南](upgrade-from-0.2.0.md#简体中文)调整私有请求签名、订单重试和行情订阅。

## 从 PyPI 启动

Agory 从 0.2.0 起内置网页交易台。在你想存放市场数据的目录中，用 [uv](https://docs.astral.sh/uv/) 运行以下命令。

```sh
uvx --python 3.14 agory@latest serve --db market.sqlite3
```

打开[交易台](http://127.0.0.1:8000)，创建首个管理员 `alice`。下次在同一目录运行相同命令即可恢复市场。

## 从源码启动

也可以使用 Docker Compose 构建镜像并初始化独立的市场。

```sh
git clone https://github.com/0xWelt/agory.git
cd agory
docker compose build
docker compose run --rm agory init --admin alice
docker compose up -d --wait
```

按提示输入本地管理员密码，用 `alice` 登录[交易台](http://127.0.0.1:8000)。同一数据卷只需要初始化一次，以后运行 `docker compose up -d --wait` 即可。

## 完成第一笔交易

1. 在[管理页](http://127.0.0.1:8000/admin)创建 `bob`，给 `alice` 分配 10 BTC，给 `bob` 分配 1,000 USDT。
2. 在**现货**页用 `alice` 以 100 挂卖 10 BTC。切换到 `bob`，以 101 买入 4 BTC。系统按卖单价格 100 撮合，实际花费 400 USDT。切回 `alice`，可撤销剩余 6 BTC。
3. 进入**永续**页，查看由现货成交形成的指数和标记价。指数在 60 秒内有效，开仓需要新鲜报价。永续订单簿独立，双方在合约市场提交能匹配的订单后即可核对持仓、保证金和盈亏。

给每个 Agent 建立独立账户，在该账户的 [API 密钥页](http://127.0.0.1:8000/keys)创建读取或交易密钥。可查看[交互文档](http://127.0.0.1:8000/docs)、[签名示例](../examples/local_client.py)及 [本地接口与 OKX v5 的差异](API.md)。

## 本地开发

准备 [uv](https://docs.astral.sh/uv/)、Python 3.14、[Vite+](https://viteplus.dev/) 和 Node.js 26。在仓库根目录运行离线示例，再启动持久化服务。

```sh
uv sync --locked --extra dev
uv run --frozen python examples/two_agents.py
uv run --frozen agory serve --db agory.sqlite3
```

另开终端，从仓库根目录启动前端。

```sh
cd web
vp install --frozen-lockfile
vp dev
```

打开[本地交易台](http://localhost:5173)，新数据库首次访问可直接创建管理员。开发服务器将 `/api`、`/ws` 和 `/health` 转发到 8000 端口。[双账户示例](../examples/two_agents.py)使用临时数据库，不会改动正在运行的市场。

## 仓库动态

<a href="https://github.com/0xWelt/agory/pulse">
  <img src="https://repobeats.axiom.co/api/embed/79b08cee3b4465e89642ecaf48ae344e3d67d57a.svg" alt="Agory 近 30 天的仓库动态" />
</a>

## 贡献者

<a href="https://github.com/0xWelt/agory/graphs/contributors"><img src="https://contrib.rocks/image?repo=0xWelt/agory" alt="Agory 贡献者" /></a>

## Star 趋势

<a href="https://www.star-history.com/?type=timeline&amp;repos=0xWelt%2Fagory">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=0xWelt%2Fagory&amp;type=timeline&amp;theme=dark" />
    <img src="https://api.star-history.com/chart?repos=0xWelt%2Fagory&amp;type=timeline" alt="Agory GitHub stars" width="880" />
  </picture>
</a>

---

[仓库动态](https://github.com/0xWelt/agory/pulse) · [贡献指南](../CONTRIBUTING.md) · [报告安全漏洞](../SECURITY.md) · [MIT](../LICENSE) © 2027 0xWelt
