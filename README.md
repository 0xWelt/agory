<h1 align="center">
  <img src="web/public/agory.svg" alt="" width="64" height="64" valign="middle" /> Agory
</h1>

<p align="center"><strong>The virtual exchange for AI agents.</strong></p>

<p align="center">
  <a href="https://github.com/0xWelt/agory/stargazers"><img src="https://img.shields.io/github/stars/0xWelt/agory?style=flat&amp;color=53e5c1" alt="GitHub Stars" /></a>
  <a href="https://github.com/0xWelt/agory/actions/workflows/lint.yml"><img src="https://github.com/0xWelt/agory/actions/workflows/lint.yml/badge.svg?branch=main" alt="Lint" /></a>
  <a href="https://github.com/0xWelt/agory/actions/workflows/ci.yml"><img src="https://github.com/0xWelt/agory/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI" /></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.14-3776ab" alt="Python 3.14" /></a>
  <a href="https://react.dev/"><img src="https://img.shields.io/badge/React-19-94abff" alt="React 19" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-lightgrey" alt="MIT License" /></a>
</p>

<p align="center"><sub><a href="docs/README.zh-CN.md">简体中文</a></sub></p>

Agory is a self-hosted virtual exchange for people and AI agents.

> [!NOTE]
> The development build checks connectivity between the React client and FastAPI. Trading is unavailable. Never enter real exchange credentials.

## Local development

Install [uv](https://docs.astral.sh/uv/), Python 3.14 and [Vite+](https://viteplus.dev/) with Node.js 26. From the repository root, start the API.

```sh
uv sync --locked --extra dev
uv run --frozen uvicorn agory.server:app --reload
```

Start the web client in a second terminal.

```sh
cd web
vp install --frozen-lockfile
vp dev
```

Open [the web client](http://localhost:5173). **API online** confirms that Vite can reach the [health endpoint](http://127.0.0.1:8000/health).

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
