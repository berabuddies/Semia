# Semia Architecture

Semia is built around Skill Behavior Mapping: translating an untrusted agent
skill into a compact, structurally validated SDL behavior map before running
deterministic Datalog security analysis.

Semia is split into three layers:

```text
semia-core      zero-dependency analysis contracts, SDL checker/scorer, and Datalog engine
semia-cli       command surface for prepare / synthesize / detect / report / scan / repair
semia-plugins   Codex, Claude Code, and OpenClaw integration packages
```

## Data Flow

```text
SkillInput
  -> PreparedSkill + SemanticUnits (prepare)
  -> SynthesisPrompt (fenced with per-run hostile-input nonce)
  -> Candidate SDL Facts + `// Related text:` quotes (synthesize)
  -> Structural Checker + CGRS Scorer + Citation Aligner (check)
  -> Skill Behavior Graph + 11 Datalog Security Policies (detect)
  -> Markdown / JSON / SARIF 2.1.0 Reports (report)
```

Each step communicates through stable files in `.semia/runs/<slug>/`, keeping
the CLI, CI workflows, and host agent plugins aligned.

## Prepare

Prepare is 100% deterministic (pure Python stdlib). It reads `SKILL.md` and
bundled scripts (`.py`, `.js`/`.ts`, `.sh`, `.md`, `.yaml`, etc.), inlines them
with provenance line maps, extracts semantic units, and generates a per-run
hostile-input fence nonce.

Primary outputs:

- `prepared_skill.md`
- `prepare_metadata.json`
- `prepare_units.json` & `prepare_units.dl`
- `synthesis_prompt.md`

## Synthesize

Synthesize is the only model-mediated step. Either the configured LLM provider
(`gpt-6.3-astra` / `claude-opus-5-6` by default) or the active host agent
session reads the prepared bundle and writes `synthesized_facts.dl`.

The SDL schema consists of 11 relations:

- **Declarations**: `action(a, trigger)`, `call(c, a)`, `value(v, kind)`
- **Relations**: `data(x, y)`, `target(c, v, binding, location)`, `ctrl(c1, c2)`,
  `ctrl_condition(c1, c2, cond)`
- **Attributes**: `claim(k)`, `gate(a, g)`, `effect(c, e)`, `body(c, b)`

Operations are preceded by verbatim `// Related text: <quote>` comments copied
from `prepared_skill.md`. Semia's structural checker verifies identifier typing,
single-entry acyclic intra-action control flow, and vocabulary constraints,
while the CGRS scorer evaluates semantic coverage, dataflow coherence, and
structural completeness across a bounded 5-round refinement loop.

## Detect

Detect is 100% deterministic. From the validated SDL facts, Datalog rules
construct the Skill Behavior Graph (`dEdge`, `cEdge`, `cLabel`), compute
transitive data flow, taint, secret/sensitive provenance, target trust, and
conditionality, and evaluate 11 security policies (`MHG`, `UCI`, `DEP`, `IEC`,
`SLRO`, `SC`, `UDS`, `HCC`, `OBF`, `DMP`, `BCC`).

Two interchangeable backends are supported with identical semantics:

1. **Soufflé** (`souffle`), used automatically when found on `PATH` or
   `SEMIA_SOUFFLE_BIN`.
2. **Built-in pure-Python stratified Datalog evaluator** (`semia_core.datalog_eval`),
   used out of the box when Soufflé is not installed.

## Integration Packages

The repository ships three host integration packages:

- `packages/semia-plugins/codex`
- `packages/semia-plugins/claude-code`
- `packages/semia-plugins/openclaw`

All three share the canonical workflow in
`packages/semia-plugins/shared/skills/semia/SKILL.md`, assembled via
`make assemble-plugin-skills` and bundled into byte-reproducible `semia.pyz`
zipapps via `make bundle-plugins`.
