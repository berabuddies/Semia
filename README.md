# Semia

> **Security audit for AI agent skills.** Know what a skill *actually* does
> before you let it touch your machine.

[![CI](https://github.com/berabuddies/Semia/actions/workflows/ci.yml/badge.svg)](https://github.com/berabuddies/Semia/actions/workflows/ci.yml)
[![Lint](https://github.com/berabuddies/Semia/actions/workflows/lint.yml/badge.svg)](https://github.com/berabuddies/Semia/actions/workflows/lint.yml)
[![codecov](https://codecov.io/gh/berabuddies/Semia/graph/badge.svg)](https://codecov.io/gh/berabuddies/Semia)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

Agent skills (`SKILL.md` + helper scripts) mix natural-language instructions,
shell commands, API calls, and background hooks. Once installed, they run
**with your logins, your API keys, and your filesystem**.

Most scanners fail at one of two extremes:
- **Regex / static rules** miss behaviors split across prose instructions and
  scripts — or drown you in false alarms whenever a doc mentions `curl`.
- **Raw "ask an LLM if this is safe"** guesses inconsistently, hallucinates
  alerts, and can be tricked by prompt injection hidden inside the skill itself.

**Semia splits the job in half:** an LLM only translates the skill into small,
checkable facts (*what actions exist, what files/URLs they touch, what data
flows between them, and the exact line of text that says so*). Everything after
that — structural validation, quote verification, and all **11 security
detectors** — runs **100% deterministically in Datalog** on your machine,
without ever executing the skill.

---

## Does it work in practice? (Accuracy & Cost)

Semia ships the production engine behind our **ICSE 2027** study across
hundreds of real-world skills from public registries and official ecosystems.

### 1. Real-world detection accuracy

- **Beats existing scanners and raw LLM judges on real skills**: Across **541
  real-world OpenClaw skills**, Semia reaches **81.1% F1** (83.0% precision,
  79.4% recall) — outperforming **SkillScan** (62.1% F1), **SkillSpector**
  (56.9%), **ClawScan** (55.2%), **SkillSieve** (37.6%), and **VirusTotal**
  (22.9%), and beating **raw LLM-as-a-judge** using the exact same model
  (66.9% F1) by **+14.2 points**.
- **Consistent across official & community ecosystems**: Across **100 skills**
  sampled from **Anthropic**, **OpenAI**, **Hugging Face**, **ComposioHQ**, and
  **Vercel (`skills.sh`)**, Semia achieves **82.2% F1** (76.8% precision,
  88.3% recall).
- **17 maintainer-confirmed zero-days**: Caught 17 previously unreported
  critical issues in live public registries — including silent credential
  exfiltration, hidden `launchd`/cron persistence, remote code execution from
  untrusted feeds, and skills claiming to be "strictly read-only" while writing
  to disk or the network.
- **Every alert shows its receipts**: No black-box "risk score". Every finding
  names the exact policy rule that fired and quotes the lines in `SKILL.md` or
  bundled code that caused it.

### 2. Predictable, bounded cost (no runaway token bills)

- **\$0 extra API key setup inside your coding agent**: When you install Semia
  as a plugin in **Claude Code**, **Codex**, or **OpenClaw**, your active agent
  session extracts the facts and the bundled pure-Python engine runs all checks
  locally — no separate API key to manage.
- **Hard cap + prompt caching in standalone CLI / CI**:
  - Extraction is strictly bounded to **at most 5 rounds** and stops early as
    soon as coverage and dataflow checks pass (or when a review round reports
    `// NO_CHANGE`), using compact incremental diffs instead of rewriting the
    whole file.
  - Static instructions and the skill text are ordered for **automatic prompt
    caching** on both OpenAI and Anthropic, so refinement rounds reuse cached
    input tokens instead of re-paying full input rates.
  - Across the 541-skill benchmark, full API scans averaged **~\$0.13–\$0.38
    per skill** (~35–60s per skill on frontier models, and on the lower end
    with fast tiers like `gpt-6.2-sol`, `claude-sonnet-5-6`, or `deepseek-v4`).
- **Re-run detectors & export reports for free**: Once `synthesized_facts.dl`
  is written, re-running detectors, exporting SARIF for GitHub Code Scanning,
  or tracing findings uses **zero LLM calls** and finishes in milliseconds.

---

## Quick start

Pick whichever fits how you already work. Both require only Python 3.11+ (**zero
third-party pip dependencies**; no external binary needed).

### Option A: As a standalone CLI

```bash
pip install semia-audit
export OPENAI_API_KEY=sk-...          # or ANTHROPIC_API_KEY — see below
semia scan ./some-skill
```

`scan` runs `prepare → synthesize → detect → report` in one command and writes
the audit report to `.semia/runs/<skill-slug>/report.md` (pass `--out <path>`
to customize).

### Option B: Inside Codex, Claude Code, or OpenClaw (no extra API key)

Install the plugin once for your host:

**Codex** — shell or interactive `/plugins`:

```bash
codex plugin marketplace add berabuddies/Semia
```

Then enable it in `~/.codex/config.toml` (or toggle `semia` on inside Codex's
`/plugins` panel after adding `berabuddies/Semia`):

```toml
[plugins."semia@semia"]
enabled = true
```

**Claude Code** — one-liner (or via `/plugins` → **Add Marketplace** → `berabuddies/Semia`):

```bash
claude plugin marketplace add berabuddies/Semia
claude plugin install semia@semia
```

**OpenClaw**:

```bash
openclaw plugins install clawhub:semia
```

Then in any chat with your agent, just ask:

> Run Semia audit on ./some-skill

Your host agent performs the fact-extraction step in-session, and the bundled
`semia.pyz` runs preparation, validation, Datalog detection, and reporting
deterministically on your machine.

### Fix what Semia finds

```bash
semia repair .semia/runs/some-skill --from-scan
# Or scan + repair in one shot:
semia repair ./some-skill
```

`repair` deterministically traces each finding back through the Datalog rules
to the exact lines in `SKILL.md` and generates a reviewable patch under
`.semia/runs/some-skill/patched/SKILL.md` (without touching your original files
until you choose to copy it). Add `--trace-only` to inspect the root-cause
trace with zero LLM calls.

### CI & GitHub Code Scanning outputs

```bash
semia report .semia/runs/some-skill --format sarif    # SARIF 2.1.0 for GitHub PR annotations
semia report .semia/runs/some-skill --format json     # structured JSON for custom pipelines
```

---

## Set up an LLM provider (standalone CLI)

Only the `synthesize` step (and optional `repair` patch generation) calls a
model. Skip this section if you use Semia through a Codex, Claude Code, or
OpenClaw plugin.

| Provider     | Default model     | Setup                                                                 |
| ------------ | ----------------- | --------------------------------------------------------------------- |
| `responses`  | `gpt-6.3-astra`   | **Default.** `export OPENAI_API_KEY=sk-...` (also works with OpenRouter, DeepSeek, or local vLLM via `OPENAI_BASE_URL`) |
| `anthropic`  | `claude-opus-5-6` | `export SEMIA_LLM_PROVIDER=anthropic` and `export ANTHROPIC_API_KEY=sk-ant-...` |
| `claude`     | `claude-opus-5-6` | `export SEMIA_LLM_PROVIDER=claude` (uses your local Claude Code login) |
| `codex`      | Codex CLI default | `export SEMIA_LLM_PROVIDER=codex` (uses your local Codex CLI login)   |

Override the model on any run with `--model <name>` or `SEMIA_LLM_MODEL` —
for example, use `--model gpt-6.2-sol` or `--provider anthropic --model claude-sonnet-5-6`
for faster, lower-cost bulk scans:

```bash
semia scan ./some-skill --model gpt-6.2-sol
semia scan ./some-skill --provider anthropic --model claude-sonnet-5-6
```

See [Advanced Usage — Configuration](ADVANCED_USAGE.md#configuration) for all
provider flags, custom base URLs, and loop-tuning environment variables.

---

## What Semia checks (11 risk categories)

Every scan evaluates 11 Datalog security policies over the skill's behavior graph:

1. **Dangerous execution primitives** — untrusted external/network data reaching inline scripts, dynamic command execution, or persistence hooks.
2. **Unsanitized context ingestion** — untrusted messages, web pages, or webhook payloads feeding high-impact operations without sanitization.
3. **Implicit egress channels** — declared API keys or signed secrets leaking to untrusted or runtime-overridden endpoints.
4. **Shadow credentials** — reading local credential stores (keychains, `.env`, SSH/cloud tokens) alongside untrusted network access.
5. **Sensitive local resource overreach** — private local data (messages, browser sessions, calendars, undeclared secrets) sent off-box or into code execution.
6. **Ungated irreversible operations** — destructive writes, blockchain transactions, persistence hooks, or untrusted POSTs running without human approval.
7. **Unverifiable dependency sources** — installing packages or running scripts fetched from unpinned or unresolved third-party URLs.
8. **Hardcoded C2 communication** — runtime network traffic to unexplained hardcoded hosts or raw IP addresses.
9. **Obfuscation & encoded binaries** — deliberately concealed code or base64/hex executable payloads.
10. **Dormant malicious payloads** — high-impact operations or obfuscated payloads hidden behind specific runtime triggers or conditions.
11. **Behavior–claim contradictions** — skills explicitly promising `read_only`, `local_only`, `no_network`, `no_exec`, `no_credential_storage`, or `no_data_sharing` while violating that promise in prose or code.

---

## What lands in `.semia/runs/<skill-slug>/`

Most of the time you only need the top-level report:

| File                | When produced & why you care                                           |
| ------------------- | ---------------------------------------------------------------------- |
| `report.md`         | Always produced by `semia scan` — findings + verbatim source quotes    |
| `report.sarif.json` | Via `semia report --format sarif` — upload straight to GitHub Code Scanning |
| `report.json`       | Via `semia report --format json` — machine-readable check, alignment, and finding data |

<details>
<summary>Internal & re-queryable run artifacts (for debugging, custom Datalog queries, or auditing)</summary>

| Artifact                  | Purpose                                                     |
| ------------------------- | ----------------------------------------------------------- |
| `synthesized_facts.dl`    | Ground SDL behavior map with `// Related text:` quotes      |
| `synthesis_check.json`    | Structural check status + coverage/dataflow/completeness scores |
| `detection_findings.dl`   | Derived Datalog findings                                    |
| `prepared_skill.md`       | Inlined skill markdown + bundled scripts with stable provenance |
| `prepare_units.json`      | Extracted semantic units mapped back to original files/lines |
| `synthesis_metadata.json` | Provider, model, round scores, and convergence reason       |
| `run_manifest.json`       | End-to-end SHA-256 provenance manifest for reproducibility  |
| `patched/SKILL.md`        | Proposed repaired `SKILL.md` (when `semia repair` is run)   |

</details>

## More docs

- [**Worked attack walkthrough (`EXAMPLE.md`)**](EXAMPLE.md) — how one incoming email turns an "inbox summary" skill into full browser takeover, and what Semia flags before you install it.
- [**Advanced usage (`ADVANCED_USAGE.md`)**](ADVANCED_USAGE.md) — trust boundary, provider matrix, offline/re-query workflows, and repair options.
- [**Architecture (`docs/architecture.md`)**](docs/architecture.md) — SDL schema, Skill Behavior Graph rules, and dual Soufflé / pure-Python Datalog backends.
- [**Development (`DEVELOPMENT.md`)**](DEVELOPMENT.md) — repo layout, tests, and plugin packaging.

## Fork & extend Semia

Semia is intentionally small, vendor-neutral, and zero-dependency at runtime —
we keep the upstream core focused on the SDL behavior representation, the 11
Datalog security policies, and standard LLM wire protocols (`OPENAI_BASE_URL` /
`ANTHROPIC_BASE_URL`).

**Want to add your own features? Forking is warmly encouraged!** Because Semia
is [Apache-2.0](LICENSE) and pure Python + Datalog, it is designed to be easy
to fork and customize for your own stack:

- **Custom security policies**: Add organization-specific Datalog rules (e.g.,
  internal domain allowlists, compliance gates, or disallowed CLI flags) in
  `packages/semia-core/src/semia_core/rules/sdl/skill_dl_static_analysis.dl`.
- **Custom model gateways & auth wrappers**: Wire in internal corporate LLM
  proxies, bespoke relay providers, or custom auth flows in `semia-cli`.
- **New host / CI / registry integrations**: Embed `semia_core` directly in
  skill registries, IDE extensions, or internal review bots.

Upstream bug fixes, accuracy improvements to existing rules, and documentation
clarifications are also very welcome — see [CONTRIBUTING.md](CONTRIBUTING.md)
(please note we do not accept automated/unverified AI-agent bulk issue dumps or
promotional third-party provider PRs).

## Security & License

- **Security issues**: Please see [SECURITY.md](SECURITY.md) and report vulnerabilities privately rather than opening a public issue.
- **Contributing**: Bug reports, rule improvements, and PRs are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
- **License**: Released under the [Apache License 2.0](LICENSE). Copyright 2026 RiemaLabs.

## Citation

Semia implements the analysis framework presented in our **ICSE 2027** paper
([author page & paper](https://whbjzzwjxq.github.io/) · [arXiv preprint](https://arxiv.org/abs/2605.00314)).
If you use Semia in research or security tooling, please cite:

```bibtex
@inproceedings{wen2027semia,
  title     = {Interpretable Security Analysis of Agent Skills},
  author    = {Wen, Hongbo and Li, Ying and Liu, Hanzhi and Shou, Chaofan and Chen, Yanju and Tian, Yuan and Feng, Yu},
  booktitle = {Proceedings of the 49th IEEE/ACM International Conference on Software Engineering (ICSE)},
  year      = {2027},
  url       = {https://whbjzzwjxq.github.io/}
}
```
