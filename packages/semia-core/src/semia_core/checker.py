# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 RiemaLabs
"""Structural checker for SDL facts and citation grounding (ICSE 2027 Sec. V-B).

Checks that a generated .dl file is a well-formed SDL program:
  (i) every referenced identifier is declared with its type and none is the
      reserved name "main";
  (ii) every call is declared by a unique call(c, a) naming a declared action;
  (iii) within each action, ctrl and ctrl_condition transitions connect only
        calls of that action, at most one transition relates any two calls,
        each call has at most one unconditional ctrl successor, and transitions
        are acyclic with exactly one entry call;
  (iv) attribute values belong to their vocabularies and each call has at most
       one execution mode (tool_exec, inline_exec, dynamic_exec).

Citation quality (// Related text: or *_evidence_text) is reported as advisory
warnings and evidence_support_coverage without invalidating a well-formed SDL
program unless the caller enforces an explicit taint threshold.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .artifacts import CheckIssue, CheckResult, Fact, FactProgram
from .facts import parse_facts
from .schema import (
    ALLOWED_BINDINGS,
    ALLOWED_BODIES,
    ALLOWED_CLAIMS,
    ALLOWED_EFFECTS,
    ALLOWED_GATES,
    ALLOWED_LOCATIONS,
    ALLOWED_TRIGGERS,
    ALLOWED_VALUE_KINDS,
    CORE_SCHEMA,
    EXECUTION_MODES,
    KNOWN_FACT_SCHEMA,
    MECHANICAL_FACT_RELATIONS,
    RESERVED_IDENTIFIER,
)
from .scorer import score_dataflow_coherence


@dataclass(frozen=True)
class CheckOptions:
    """Toggles for plugin/CLI consumers with different strictness needs."""

    require_include: bool = False
    require_evidence: bool = True


def build_constraints_text() -> str:
    """Render the checker's validation constraints as text for the synthesis prompt."""

    def fmt(values: frozenset[str]) -> str:
        return ", ".join(f'"{v}"' for v in sorted(values))

    return "\n".join(
        [
            "## Validation Constraints",
            "",
            "Your output is validated by an automated checker. Any violation forces a retry.",
            "",
            "### Allowed relations",
            "",
            "Only: " + ", ".join(CORE_SCHEMA) + ".",
            "",
            "### Allowed attribute values",
            "",
            f"- claim: {fmt(ALLOWED_CLAIMS)}",
            f"- trigger: {fmt(ALLOWED_TRIGGERS)}",
            f"- gate: {fmt(ALLOWED_GATES)}",
            f"- effect: {fmt(ALLOWED_EFFECTS)}",
            f"- body: {fmt(ALLOWED_BODIES)}",
            f"- kind: {fmt(ALLOWED_VALUE_KINDS)}",
            f"- binding: {fmt(ALLOWED_BINDINGS)}",
            f"- location: {fmt(ALLOWED_LOCATIONS)}",
            "",
            "### Well-formedness",
            "",
            '- Start complete SDL files with `#include "rules/sdl/skill_dl_static_analysis.dl"`.',
            "- Every identifier is declared by exactly one of `action(a, trigger)`, `call(c, a)`, "
            f'or `value(v, kind)`; an identifier never has two types, and none is named "{RESERVED_IDENTIFIER}".',
            "- Every call is declared once, by `call(c, a)` naming a declared action.",
            "- `data` connects only `(action, value)`, `(value, call)`, or `(call, value)`.",
            "- `target(c, v, binding, location)` is unique per call-value pair and implies `data(v, c)`.",
            "- `ctrl(c1, c2)` and `ctrl_condition(c1, c2, cond)` connect two calls of the same action.",
            "- Within an action: at most one transition relates any two calls, each call has at "
            "most one `ctrl` successor, the transitions have no cycle, and exactly one call has "
            "no predecessor (when the action has calls).",
            "- Use `gate` on actions, `effect` and `body` on calls, `claim` on the skill.",
            "- At most one of `tool_exec`, `inline_exec`, and `dynamic_exec` per call.",
            "- No duplicate facts.",
        ]
    )


def check_program(
    source_or_program: str | FactProgram,
    *,
    options: CheckOptions | None = None,
) -> CheckResult:
    """Run structural well-formedness and citation checks over an SDL candidate."""

    opts = options or CheckOptions()
    program = (
        parse_facts(source_or_program) if isinstance(source_or_program, str) else source_or_program
    )
    issues: list[CheckIssue] = []
    facts_by_rel = _index(program.core_facts)
    all_by_rel = _index(program.all_facts)

    _check_parse_and_schema(program, issues)
    _check_include(program, issues, required=opts.require_include)
    _check_non_empty(program, issues)
    _check_declarations_and_references(facts_by_rel, issues)
    _check_duplicates(program.all_facts, issues)
    _check_control_flow(facts_by_rel, issues)
    _check_execution_modes(facts_by_rel, issues)
    support_coverage = _check_evidence_support(
        program, all_by_rel, issues, required=opts.require_evidence
    )

    program_valid = not any(issue.severity == "error" for issue in issues)
    return CheckResult(
        issues=tuple(issues),
        program_valid=program_valid,
        evidence_support_coverage=support_coverage,
    )


def _index(facts: tuple[Fact, ...]) -> dict[str, list[Fact]]:
    by_rel: dict[str, list[Fact]] = defaultdict(list)
    for fact in facts:
        by_rel[fact.relation].append(fact)
    return by_rel


def _issue(
    issues: list[CheckIssue],
    code: str,
    message: str,
    *,
    fact: Fact | None = None,
    line: int = 0,
    severity: str = "error",
) -> None:
    resolved_line = fact.line if fact else line
    issues.append(CheckIssue(code=code, message=message, line=resolved_line, severity=severity))  # type: ignore[arg-type]


def _check_parse_and_schema(program: FactProgram, issues: list[CheckIssue]) -> None:
    for lineno, directive in program.review_directives:
        _issue(
            issues,
            "SDL044",
            f"review directive in complete SDL: {directive}",
            line=lineno,
        )

    for dd in program.preprocessor_directives:
        _issue(issues, "SDL004", f"unsupported preprocessor directive: {dd}")

    for fact in program.unknown_facts:
        if fact.relation == "__parse_error__":
            _issue(issues, "SDL001", fact.args[0], fact=fact)
        else:
            _issue(issues, "SDL002", f"unknown relation {fact.relation!r}", fact=fact)

    for fact in program.all_facts:
        if fact.relation not in KNOWN_FACT_SCHEMA:
            continue
        expected = KNOWN_FACT_SCHEMA[fact.relation]
        if len(fact.args) != expected:
            _issue(
                issues,
                "SDL003",
                f"{fact.relation} expects {expected} args, got {len(fact.args)}",
                fact=fact,
            )
            continue
        if fact.relation in CORE_SCHEMA and any(not arg.strip() for arg in fact.args):
            _issue(
                issues,
                "SDL003",
                f"{fact.relation} arguments must be non-empty strings",
                fact=fact,
            )


def _check_include(program: FactProgram, issues: list[CheckIssue], *, required: bool) -> None:
    if not required:
        return
    if not any("skill_dl_static_analysis.dl" in include for include in program.includes):
        _issue(issues, "SDL004", "missing #include for skill_dl_static_analysis.dl")


def _check_non_empty(program: FactProgram, issues: list[CheckIssue]) -> None:
    if not program.core_facts and not program.unknown_facts:
        _issue(issues, "SDL005", "no SDL facts found in source")


def _check_declarations_and_references(
    by_rel: dict[str, list[Fact]], issues: list[CheckIssue]
) -> None:
    node_type: dict[str, str] = {}
    call_action: dict[str, str] = {}

    for rel in ("action", "call", "value"):
        for fact in by_rel.get(rel, []):
            if len(fact.args) != 2:
                continue
            ident = fact.args[0]
            if ident == RESERVED_IDENTIFIER:
                _issue(
                    issues,
                    "SDL010",
                    f"{RESERVED_IDENTIFIER!r} is reserved for the skill root",
                    fact=fact,
                )
                continue
            if ident in node_type and node_type[ident] != rel:
                _issue(
                    issues,
                    "SDL011",
                    f"{ident!r} is declared as both {node_type[ident]} and {rel}",
                    fact=fact,
                )
            if rel in ("action", "value"):
                if ident in node_type and node_type[ident] == rel:
                    _issue(
                        issues,
                        "SDL011",
                        f"conflicting {rel} declarations for {ident!r}",
                        fact=fact,
                    )
                allowed = ALLOWED_TRIGGERS if rel == "action" else ALLOWED_VALUE_KINDS
                if fact.args[1] not in allowed:
                    code = "SDL021" if rel == "action" else "SDL023"
                    _issue(
                        issues,
                        code,
                        f"{rel}({ident!r}, ...) has invalid value {fact.args[1]!r}",
                        fact=fact,
                    )
            if rel == "call":
                if ident in call_action:
                    _issue(
                        issues,
                        "SDL011",
                        f"call {ident!r} is declared more than once",
                        fact=fact,
                    )
                    continue
                call_action[ident] = fact.args[1]
            node_type[ident] = rel

    def typed(ident: str, fact: Fact, where: str) -> str | None:
        if ident not in node_type:
            _issue(
                issues,
                "SDL010",
                f"undeclared identifier {ident!r} referenced in {where}",
                fact=fact,
            )
            return None
        return node_type[ident]

    for fact in by_rel.get("call", []):
        if len(fact.args) != 2:
            continue
        c, a = fact.args
        if a == RESERVED_IDENTIFIER or typed(a, fact, "call") not in ("action", None):
            _issue(
                issues,
                "SDL012",
                f"call({c!r}, {a!r}) must name a declared action",
                fact=fact,
            )

    for fact in by_rel.get("data", []):
        if len(fact.args) != 2:
            continue
        x, y = fact.args
        tx = typed(x, fact, "data")
        ty = typed(y, fact, "data")
        if (
            tx
            and ty
            and (tx, ty) not in {("action", "value"), ("value", "call"), ("call", "value")}
        ):
            _issue(
                issues,
                "SDL013",
                f"data({x!r}, {y!r}) connects ({tx}, {ty}); allowed are "
                "(action, value), (value, call), or (call, value)",
                fact=fact,
            )

    target_pairs: set[tuple[str, str]] = set()
    for fact in by_rel.get("target", []):
        if len(fact.args) != 4:
            continue
        c, v, binding, location = fact.args
        if (c, v) in target_pairs:
            _issue(
                issues,
                "SDL014",
                f"conflicting target declaration for ({c!r}, {v!r})",
                fact=fact,
            )
        target_pairs.add((c, v))
        if binding not in ALLOWED_BINDINGS:
            _issue(
                issues,
                "SDL020",
                f"target has invalid binding {binding!r}",
                fact=fact,
            )
        if location not in ALLOWED_LOCATIONS:
            _issue(
                issues,
                "SDL020",
                f"target has invalid location {location!r}",
                fact=fact,
            )
        tc = typed(c, fact, "target")
        tv = typed(v, fact, "target")
        if tc and tv and (tc, tv) != ("call", "value"):
            _issue(
                issues,
                "SDL014",
                f"target({c!r}, {v!r}, ...) requires (call, value), got ({tc}, {tv})",
                fact=fact,
            )

    for fact in by_rel.get("claim", []):
        if len(fact.args) == 1 and fact.args[0] not in ALLOWED_CLAIMS:
            _issue(
                issues,
                "SDL022",
                f"claim has invalid value {fact.args[0]!r}",
                fact=fact,
            )

    attr_specs: tuple[tuple[str, str, frozenset[str], str], ...] = (
        ("gate", "action", ALLOWED_GATES, "SDL025"),
        ("effect", "call", ALLOWED_EFFECTS, "SDL020"),
        ("body", "call", ALLOWED_BODIES, "SDL024"),
    )
    for rel, expected_type, allowed_values, enum_code in attr_specs:
        for fact in by_rel.get(rel, []):
            if len(fact.args) != 2:
                continue
            ident, val = fact.args
            actual = typed(ident, fact, rel)
            if actual and actual != expected_type:
                _issue(
                    issues,
                    "SDL015",
                    f"{rel}({ident!r}, ...) must attach to a {expected_type}, got {actual}",
                    fact=fact,
                )
            if val not in allowed_values:
                _issue(
                    issues,
                    enum_code,
                    f"{rel}({ident!r}, ...) has invalid value {val!r}",
                    fact=fact,
                )


def _check_duplicates(facts: tuple[Fact, ...], issues: list[CheckIssue]) -> None:
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for fact in facts:
        if fact.relation == "__parse_error__":
            continue
        key = fact.signature
        if key in seen:
            _issue(issues, "SDL030", f"duplicate fact {fact.render()}", fact=fact)
        seen.add(key)


def _check_control_flow(by_rel: dict[str, list[Fact]], issues: list[CheckIssue]) -> None:
    node_types: dict[str, str] = {}
    for rel in ("action", "call", "value"):
        for f in by_rel.get(rel, []):
            if f.args:
                node_types[f.args[0]] = rel

    call_action: dict[str, str] = {}
    calls_of: dict[str, set[str]] = defaultdict(set)
    for fact in by_rel.get("call", []):
        if len(fact.args) == 2 and fact.args[0] not in call_action:
            call_action[fact.args[0]] = fact.args[1]
            calls_of[fact.args[1]].add(fact.args[0])

    succ: dict[str, set[str]] = defaultdict(set)
    uncond: dict[str, list[str]] = defaultdict(list)
    has_pred: set[str] = set()
    related_pairs: set[frozenset[str]] = set()

    for rel in ("ctrl", "ctrl_condition"):
        expected_arity = CORE_SCHEMA[rel]
        for fact in by_rel.get(rel, []):
            if len(fact.args) != expected_arity:
                continue
            c1, c2 = fact.args[0], fact.args[1]
            t1, t2 = node_types.get(c1), node_types.get(c2)
            if t1 is None:
                _issue(
                    issues, "SDL010", f"undeclared identifier {c1!r} referenced in {rel}", fact=fact
                )
            if t2 is None:
                _issue(
                    issues, "SDL010", f"undeclared identifier {c2!r} referenced in {rel}", fact=fact
                )
            if not (t1 and t2):
                continue
            if t1 != "call" or t2 != "call":
                _issue(
                    issues,
                    "SDL014",
                    f"{rel}({c1!r}, {c2!r}) must connect two calls",
                    fact=fact,
                )
                continue
            if c1 == c2:
                _issue(
                    issues,
                    "SDL033",
                    f"{rel}({c1!r}, {c2!r}) forms a self-cycle",
                    fact=fact,
                )
                continue
            if call_action.get(c1) != call_action.get(c2):
                _issue(
                    issues,
                    "SDL031",
                    f"{rel}({c1!r}, {c2!r}) crosses action boundary",
                    fact=fact,
                )
                continue
            pair = frozenset((c1, c2))
            if pair in related_pairs:
                _issue(
                    issues,
                    "SDL031",
                    f"more than one control transition relates {c1!r} and {c2!r}",
                    fact=fact,
                )
                continue
            related_pairs.add(pair)
            succ[c1].add(c2)
            has_pred.add(c2)
            if rel == "ctrl":
                uncond[c1].append(c2)

    for c, nexts in uncond.items():
        if len(nexts) > 1:
            _issue(
                issues,
                "SDL031",
                f"call {c!r} has more than one unconditional ctrl successor: "
                f"{', '.join(sorted(nexts))}",
            )

    for action_id, calls in sorted(calls_of.items()):
        roots = sorted(c for c in calls if c not in has_pred)
        if len(roots) != 1:
            suffix = f": {', '.join(roots)}" if roots else ""
            _issue(
                issues,
                "SDL032",
                f"action {action_id!r} must have exactly one entry call "
                f"(call with no predecessor); found {len(roots)}{suffix}",
            )
        if _has_cycle(calls, succ):
            _issue(
                issues,
                "SDL033",
                f"control transitions of action {action_id!r} form a cycle",
            )


def _has_cycle(calls: set[str], succ: dict[str, set[str]]) -> bool:
    state: dict[str, int] = {}

    def visit(c: str) -> bool:
        state[c] = 1
        for nxt in succ[c] & calls:
            if state.get(nxt) == 1 or (nxt not in state and visit(nxt)):
                return True
        state[c] = 2
        return False

    return any(c not in state and visit(c) for c in sorted(calls))


def _check_execution_modes(by_rel: dict[str, list[Fact]], issues: list[CheckIssue]) -> None:
    modes_seen: set[str] = set()
    for fact in by_rel.get("effect", []):
        if len(fact.args) == 2 and fact.args[1] in EXECUTION_MODES:
            call_id = fact.args[0]
            if call_id in modes_seen:
                _issue(
                    issues,
                    "SDL034",
                    f"multiple execution modes declared for call {call_id!r}",
                    fact=fact,
                )
            modes_seen.add(call_id)


def _check_evidence_support(
    program: FactProgram,
    all_by_rel: dict[str, list[Fact]],
    issues: list[CheckIssue],
    *,
    required: bool,
) -> float:
    evidence_units = {fact.args[0] for fact in all_by_rel.get("evidence_unit", []) if fact.args}
    core_keys = {_support_key_for_core(fact) for fact in program.core_facts}

    for fact in program.evidence_facts:
        if (
            fact.args
            and fact.args[-1].startswith("su_")
            and evidence_units
            and fact.args[-1] not in evidence_units
        ):
            _issue(
                issues,
                "EVD010",
                f"{fact.relation} references unknown evidence handle {fact.args[-1]!r}",
                fact=fact,
                severity="warning",
            )

    supported_keys: set[tuple[str, tuple[str, ...]]] = set()
    for fact, quotes in program.fact_citations:
        if quotes:
            supported_keys.add(_support_key_for_core(fact))
    for fact in program.evidence_text_facts + program.evidence_facts:
        key = _support_key_for_evidence(fact)
        supported_keys.add(key)
        if key not in core_keys:
            _issue(
                issues,
                "EVD011",
                f"{fact.relation} does not target an existing core fact",
                fact=fact,
                severity="warning",
            )

    for fact in program.core_facts:
        if _support_key_for_core(fact) in supported_keys:
            continue
        if required and fact.relation not in MECHANICAL_FACT_RELATIONS:
            _issue(
                issues,
                "EVD012",
                f"core fact lacks citation or typed evidence: {fact.render()}",
                fact=fact,
                severity="warning",
            )

    required_facts = sum(
        1 for f in program.core_facts if f.relation not in MECHANICAL_FACT_RELATIONS
    )
    supported = sum(
        1
        for f in program.core_facts
        if f.relation not in MECHANICAL_FACT_RELATIONS
        and _support_key_for_core(f) in supported_keys
    )
    return supported / required_facts if required_facts else 1.0


def _support_key_for_core(fact: Fact) -> tuple[str, tuple[str, ...]]:
    if fact.relation in ("action", "call", "value") and len(fact.args) >= 1:
        return (fact.relation, fact.args[:1])
    return fact.signature


def _support_key_for_evidence(fact: Fact) -> tuple[str, tuple[str, ...]]:
    relation = fact.relation.removesuffix("_evidence_text").removesuffix("_evidence")
    return (relation, fact.args[:-1])


def compute_ssa_input_availability(program: FactProgram) -> float:
    """Return C_flow dataflow coherence (share of call inputs with a defined source)."""

    return score_dataflow_coherence(program)[0]
