# Advanced Usage

## Worked example

Picture a skill that promises to "summarize your inbox every day". It
installs a browser automation tool, opens your real Chrome (with every
saved login), reads Gmail, pipes the messages to an LLM that controls
the browser, and sets up a launchd job to repeat daily — forever. One
email from an attacker turns that skill into a remote control for every
site you are logged into.

[See **EXAMPLE.md** for the full walkthrough →](EXAMPLE.md) — the skill
source, the attack, why it works, and the exact capabilities Semia
surfaces before you install.

## How it works

```text
   ┌──────────┐     ┌────────────┐     ┌──────────┐     ┌────────┐
   │ Prepare  │ ──▶ │ Synthesize │ ──▶ │  Detect  │ ──▶ │ Report │
   │  (det.)  │     │   (LLM)    │     │  (det.)  │     │ (det.) │
   └──────────┘     └────────────┘     └──────────┘     └────────┘
```

1. **Prepare** — read skill markdown + bundled scripts, inline references,
   and extract stable semantic units. Pure Python stdlib. No LLM.
2. **Synthesize** — an LLM (or your active coding agent session) translates
   the skill into a compact 11-predicate Datalog behavior map (`action`,
   `call`, `value`, `data`, `target`, `ctrl`, `effect`, …) with verbatim
   `// Related text:` quotes from the source. A bounded refinement loop (at
   most 5 rounds, with incremental `<patch>` diffs and prompt caching) repairs
   any structural errors and fills missing dataflows.
3. **Detect** — a deterministic Datalog engine builds the Skill Behavior Graph
   and evaluates 11 security policies (e.g., *untrusted network/webhook input
   reaching dynamic execution*, *credential store read paired with untrusted
   network egress*, *behavior contradicting a read-only claim*).
4. **Report** — render Markdown for humans, JSON for scripts, and SARIF 2.1.0
   for GitHub Code Scanning.
5. **Repair** *(optional)* — deterministically trace each finding back through
   the Datalog rules and `// Related text:` quotes to the exact lines in
   `SKILL.md`, then call an LLM once per violation category to generate a
   reviewable `patched/SKILL.md`.

Detection runs through a built-in pure-Python Datalog evaluator by default,
so **no external binary is required**. If [Soufflé](https://souffle-lang.github.io/)
is on `PATH` (or `SEMIA_SOUFFLE_BIN`), Semia uses it automatically for maximum
speed. Override with `SEMIA_DETECTOR_BACKEND=auto|souffle|builtin`.

[Read the full architecture →](docs/architecture.md)

## Trust model

Semia is a security tool for analyzing untrusted content. The trust
boundary is explicit:

| Surface                   | Treatment                                                                        |
| ------------------------- | -------------------------------------------------------------------------------- |
| Audited skill             | **untrusted data** — never executed, hooks/installers ignored                    |
| Skill-declared URLs       | **never fetched** during a scan                                                  |
| Prompt-injection in skill | **fenced with per-run nonce**; hallucinated quotes caught by taint checks        |
| Prepare / Detect / Report | deterministic, zero third-party dependencies, runs locally                       |
| Synthesize                | the only LLM-mediated step; output must pass structural and citation checks      |
| Network                   | LLM provider only (none when run via host agent plugin)                          |
| Filesystem                | reads the skill directory; writes only `.semia/runs/<run-id>/`                   |

See [docs/plugin-protocol.md](docs/plugin-protocol.md) for the full host-integration
contract, and [SECURITY.md](SECURITY.md) for vulnerability reporting.

## Install

From PyPI:

```bash
pip install semia-audit
```

From source:

```bash
git clone https://github.com/berabuddies/Semia
cd Semia
python3 -m venv --clear .venv
source .venv/bin/activate
python -m pip install -e .
```

Python 3.11+ required. The project has **zero runtime dependencies** — both
the `responses` and `anthropic` providers talk to their APIs over raw HTTP
using the Python standard library.

## Configuration

Settings come from CLI flags, environment variables, or a repo-local `.env`.
Copy [`.env.example`](.env.example) to `.env` and fill in your credentials.

### Providers

Semia routes synthesis through one of four providers — two HTTP wire
formats and two local CLI shell-outs. The default is `responses` with
model `gpt-6.3-astra`, authenticated via `OPENAI_API_KEY`.

| Provider     | Transport                          | Default model       | Honors `--base-url` | Auth                                                              |
| ------------ | ---------------------------------- | ------------------- | ------------------- | ----------------------------------------------------------------- |
| `responses`  | OpenAI Responses API (raw HTTP)    | `gpt-6.3-astra`     | yes                 | `OPENAI_API_KEY`; `OPENAI_BASE_URL` (defaults to api.openai.com)  |
| `anthropic`  | Anthropic Messages API (raw HTTP)  | `claude-opus-5-6`   | yes                 | `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN`; `ANTHROPIC_BASE_URL` |
| `codex`      | shells out to `codex exec`         | Codex CLI's own     | no                  | inherits Codex CLI config                                         |
| `claude`     | shells out to `claude --print`     | `claude-opus-5-6`   | no                  | inherits Claude Code env (`ANTHROPIC_*`)                          |

`openai` is accepted as a synonym for `responses`. The **model** is free-form
— any string the endpoint accepts works (`gpt-6.3-astra`, `gpt-6.2-sol`,
`claude-opus-5-6`, `claude-sonnet-5-6`, `deepseek-v4`, …).

Switch with flags:

```bash
# Default: OpenAI Responses (gpt-6.3-astra)
semia scan ./some-skill

# Fast/low-cost OpenAI or Anthropic tiers
semia scan ./some-skill --model gpt-6.2-sol
semia scan ./some-skill --provider anthropic --model claude-sonnet-5-6

# Anthropic Messages (defaults to claude-opus-5-6, with prompt caching)
semia scan ./some-skill --provider anthropic

# Point the responses format at DeepSeek, OpenRouter, or local vLLM
semia scan ./some-skill \
  --provider responses --model deepseek-v4 \
  --base-url https://api.deepseek.com/v1

# Use your locally-installed Claude Code or Codex CLI login
semia scan ./some-skill --provider claude
semia scan ./some-skill --provider codex
```

Each scan writes its artifacts under `.semia/runs/some-skill/`. Pass
`--out <path>` for a custom run directory.

### Most common environment variables

| Variable                             | Purpose                                                              |
| ------------------------------------ | -------------------------------------------------------------------- |
| `SEMIA_LLM_PROVIDER`                 | `responses` (default) / `anthropic` / `codex` / `claude`             |
| `SEMIA_LLM_MODEL`                    | free-form model name passed to the provider                          |
| `SEMIA_LLM_TIMEOUT`                  | request timeout in seconds (default `600`)                           |
| `SEMIA_LLM_MAX_RETRIES`              | retry budget for transient provider errors (default `2`)             |
| `OPENAI_BASE_URL`                    | base URL for the `responses` provider                                |
| `ANTHROPIC_BASE_URL`                 | base URL for the `anthropic` provider                                |
| `SEMIA_DETECTOR_BACKEND`             | `auto` (default), `souffle`, `builtin`                               |
| `SEMIA_SOUFFLE_BIN`                  | path to `souffle` if not on `PATH`                                   |
| `SEMIA_SYNTHESIS_N_ITERATIONS`       | maximum synthesis rounds (default `5`)                               |
| `SEMIA_SYNTHESIS_DISTANCE_THRESHOLD` | early-stop semantic distance threshold (default `0.4`, ceiling `0.6`)|

## Common workflows

**Stop after deterministic preparation:**
```bash
semia scan ./some-skill --prepare-only
```

**Reuse facts from a prior run or an agent session (zero LLM calls):**
```bash
semia scan ./some-skill --facts synthesized_facts.dl
semia report .semia/runs/some-skill --format sarif
```

**Inspect synthesis quality and gap diagnostics (zero LLM calls):**
```bash
semia synthesis-status .semia/runs/some-skill
```

**Repair a flagged skill (generate a `SKILL.md` patch):**
```bash
# From an existing scan run:
semia repair .semia/runs/some-skill --from-scan

# Scan + repair in one shot:
semia repair ./some-skill

# Deterministic rule trace only (zero LLM calls):
semia repair .semia/runs/some-skill --from-scan --trace-only
```
