# Agent 规范

## 公共约定

- 约定式提交（Conventional Commits），格式为 `type(scope): 描述`，描述可以用中文。commit 和 PR 标题都用这个格式。
- 项目相关内容写在仓库内：
  - Grok Bot 把实现、修复、重构和调查代码行为交给 Grok Build cloud agent。读一个文件、看 PR 或 diff、合并，留在对话里用远程工具完成。必须在某台具体机器上跑的工作，就在那台机器上做。
- 从分支开 PR，并请 review。每个 PR 在 review 阶段保持一个提交。
- 合入 `main` 前，先 `git fetch origin main`，将 PR 分支 rebase 到最新的 `origin/main`。确认 PR 只有一个提交，且该提交的唯一父提交就是最新的 `origin/main`，满足 fast-forward 条件。验证通过后用 squash and merge 合入，随后删除分支。

## Python

- 用 uv 管理 Python 和依赖，用 hatchling 构建包。
- 用 `uv run --extra dev --frozen pre-commit run --all-files` 检查全仓，用 `uv run --extra dev --frozen pytest` 运行测试。
- Ruff 和 ty 由 [pre-commit](.pre-commit-config.yaml) 提供，规则见 [pyproject.toml](pyproject.toml)。hook 版本由 Renovate 管理。
- 选 Python 版本按项目类型：
  - 通用库（被其他项目作为依赖导入）：`requires-python` 默认覆盖当前最新正式稳定版往前推 2～3 个活跃次版本。只用最低版本已原生支持的语法与标准库。
  - 独立 / 专用项目（直接运行、应用、CLI 或实验仓库）：主力目标优先上一代成熟稳定版。仅在明确依赖独占新特性时锁定当前最新正式稳定版。
- 调整 `requires-python` 时，让 Ruff 和 ty 的目标版本与最低支持版本一致，并检查根目录的 [.python-version](.python-version)。
- 处理类型错误时优先缩小类型范围。只读容器参数优先使用 `Sequence` 或 `Mapping`。
- `typing.cast` 仅用于测试替身。
- 确需忽略类型诊断时，写明原因。

## Agory

- 只用模拟资产与本地凭据。不得向实盘转发。
- Python 在根目录运行。前端进入 web/ 运行，提交 package-lock.json。只安装根目录 pre-commit，前端由本地 hook 和独立 CI 检查。

## TS / JS

- 用 Vite+（`vp`）作为唯一入口。用 `vp check` 检查代码，用 `vp test` 运行测试。
- 检查配置见 [vite.config.ts](web/vite.config.ts) 和 [tsconfig.json](web/tsconfig.json)。
- `vite-plus`、它 pin 住的 vite override（`@voidzero-dev/vite-plus-core`）和 vitest override 保持锁步。
