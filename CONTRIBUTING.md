# Contributing to Agory

Start with the [local setup](README.md#local-development). Install the shared hook with `uv run --extra dev --frozen pre-commit install`. Use only synthetic fixtures and local endpoints.

## Before opening a pull request

- Run `uv run --extra dev --frozen pre-commit run --all-files`, `uv run --extra dev --frozen pytest` and `uv build` at the root.
- In `web/`, run `vp check`, `vp test` and `vp run build`.
- Commit updated lockfiles. For protocol changes, include offline contract tests.
- Use a branch and one commit per PR. Use `type(scope): description` for both titles. Rebase onto the latest main before squash merging.

Report vulnerabilities [privately](SECURITY.md).
