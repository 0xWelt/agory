# Contributing to Agory

Start with the [local setup](README.md#local-development). Install the shared hook with `uv run --extra dev --frozen pre-commit install`. Use only synthetic fixtures and local endpoints.

## Before opening a pull request

- Run `uv run --extra dev --frozen pre-commit run --all-files`, `uv run --extra dev --frozen pytest` and `uv build` at the root.
- In `web/`, run `vp check`, `vp test` and `vp run build`.
- Commit updated lockfiles. For protocol changes, include offline contract tests.
- Use a branch and one commit per PR. Use `type(scope): description` for both titles. Rebase onto the latest main before squash merging.

## Reproducing performance measurements

Run `uv run --frozen python -m benchmarks.market --trades 3000 --readers 20 --rounds 21` from the checkout. Use the same driver, Python, storage and load on both revisions. A temporary SQLite exchange receives one synthetic trade per second on a simulated clock. Timings cover all subscription reads for a step, excluding writes, setup, two warmups per scenario and network transport. JSON includes raw samples, median and nearest-rank p95 in milliseconds. Use `python -m cProfile` through uv for a separate diagnostic run, never for comparison timings.

Use `uv run --frozen python -m benchmarks.history` for writes with an attached swap, the first ticker after reopening, and trade, index and mark price candles. The write distribution covers the final 500 fills at most. The first ticker is one observation per database.

Use `uv run --frozen python -m benchmarks.orders` for lookups by order ID and client ID, 50 levels of depth, and non-crossing place/cancel pairs. The maker starts with 1,000 uniquely tagged asks across 100 prices. Each measured round restores that book and adds two canceled orders to history.

Run `uv run --frozen python -m benchmarks.risk` for complete risk passes over 100 accounts with two perpetual positions each. Isolated and cross margin use separate databases. Both include a fresh and an expired reference case without a funding settlement or a liquidation.

Run `uv run --frozen python -m benchmarks.depth` for a 400-level book on each side and 40 independent subscribers. The initial snapshots are a single observation. Later rounds check sequence continuity under unrelated writes and single-level updates. Timing ends before JSON encoding or network I/O.

Report vulnerabilities [privately](SECURITY.md).
