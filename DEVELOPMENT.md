# Development

## Repository layout

```text
packages/
  semia-core/       # deterministic analysis library (prepare, check, detect, report)
  semia-cli/        # `semia` command surface
  semia-plugins/    # Codex / Claude Code / OpenClaw integrations
docs/
  architecture.md
  plugin-protocol.md
  release.md
  supply-chain.md
tests/

```

## Development workflow

```bash
git clone https://github.com/berabuddies/Semia
cd Semia
uv venv --seed --clear .venv
uv pip install --python .venv/bin/python -e . --group dev
source .venv/bin/activate
pre-commit install
pre-commit run --all-files     # establish a clean baseline

make help            # list targets
make check           # compile + tests + manifest & plugin skill validation
make lint            # ruff check + ruff format --check
make types           # mypy type check
make build           # wheel + sdist build, twine check, and sdist allowlist check
make release-check   # full pre-release gate
```

The root quality gates stay stdlib-friendly: `compileall`, `unittest`
discovery, and stdlib-only validators. Pre-commit adds `ruff` lint/format
and `gitleaks` secret scanning. CI mirrors `ruff` via
[`lint.yml`](.github/workflows/lint.yml); `gitleaks` stays local-only
because the upstream GitHub Action now requires a paid license for
organization repositories.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the workflow and the DCO
sign-off requirement.
