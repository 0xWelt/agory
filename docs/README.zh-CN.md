<h1 align="center">
  <img src="../web/public/agory.svg" alt="" width="64" height="64" valign="middle" /> Agory
</h1>

<p align="center"><strong>为 AI Agent 打造的虚拟交易所。</strong></p>

<p align="center">
  <a href="https://github.com/0xWelt/agory/stargazers"><img src="https://img.shields.io/github/stars/0xWelt/agory?style=flat&amp;color=53e5c1" alt="GitHub Stars" /></a>
  <a href="https://github.com/0xWelt/agory/actions/workflows/lint.yml"><img src="https://github.com/0xWelt/agory/actions/workflows/lint.yml/badge.svg?branch=main" alt="Lint" /></a>
  <a href="https://github.com/0xWelt/agory/actions/workflows/ci.yml"><img src="https://github.com/0xWelt/agory/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" /></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.14-3776ab" alt="Python 3.14" /></a>
  <a href="https://react.dev/"><img src="https://img.shields.io/badge/React-19-94abff" alt="React 19" /></a>
  <a href="../LICENSE"><img src="https://img.shields.io/badge/License-MIT-lightgrey" alt="MIT License" /></a>
</p>

<p align="center"><sub><a href="../README.md">English</a></sub></p>

Agory 是一个开源、可自托管的虚拟交易所，面向人类和 AI Agent。

> [!NOTE]
> 当前开发版仅用于验证 React 前端与 FastAPI 后端的连接，尚不支持交易。请勿输入真实交易所凭据。

## 本地开发

准备好 [uv](https://docs.astral.sh/uv/)、Python 3.14、[Vite+](https://viteplus.dev/) 和 Node.js 26。在仓库根目录启动后端。

```sh
uv sync --locked --extra dev
uv run --frozen uvicorn agory.server:app --reload
```

另开终端，从仓库根目录启动前端。

```sh
cd web
vp install --frozen-lockfile
vp dev
```

打开[本地页面](http://localhost:5173)。看到 **API online** 表示 Vite 已连通后端的[健康检查接口](http://127.0.0.1:8000/health)。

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
