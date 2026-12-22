# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 RiemaLabs
"""CGRS quality metrics for generated SDL behavior maps (ICSE 2027 Sec. V-C).

Implements the four scoring dimensions:
  1. semantic_coverage (C_sem)   — fraction of semantic units covered by cited text
  2. dataflow_coherence (C_flow) — fraction of call inputs supplied by a defined source
  3. completeness (C_struct)     — populated actions weighted with intra-action chains
  4. density                     — richness of relation/attribute facts relative to nodes

Composite = C_sem * C_flow * C_struct
Semantic distance d = 1 - Composite (converges when d < DISTANCE_THRESHOLD = 0.4).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .artifacts import Fact, FactProgram, PrepareBundle, SemanticUnit
from .facts import CITATION_PREFIX, parse_facts

DISTANCE_THRESHOLD = 0.4
TARGET_COMPOSITE_SCORE = 1.0 - DISTANCE_THRESHOLD
DENSITY_TARGET_RATIO = 2.0
_NGRAM_LEN = 12
_STRIP_MD_RE = re.compile(r"[*_`#>|]")


def normalize_for_coverage(text: str) -> str:
    text = text.lower()
    text = _STRIP_MD_RE.sub("", text)
    return " ".join(text.split()).strip()


@dataclass(frozen=True)
class ScoreResult:
    semantic_coverage: float
    dataflow_coherence: float
    completeness: float
    density: float
    composite: float
    semantic_distance: float
    matched_units: int
    total_units: int
    action_count: int
    call_count: int
    total_facts: int
    unsupplied_inputs: tuple[tuple[str, str], ...] = ()
    empty_actions: tuple[str, ...] = ()
    unlinked_calls: tuple[str, ...] = ()


def score_sdl(
    program_or_source: str | FactProgram,
    prepared_or_units: PrepareBundle | Sequence[SemanticUnit | dict[str, Any]] = (),
) -> ScoreResult:
    """Score an SDL program against prepared semantic units."""

    program = (
        parse_facts(program_or_source) if isinstance(program_or_source, str) else program_or_source
    )
    units: Sequence[SemanticUnit | dict[str, Any]] = (
        prepared_or_units.semantic_units
        if isinstance(prepared_or_units, PrepareBundle)
        else prepared_or_units
    )

    by_relation: dict[str, list[Fact]] = defaultdict(list)
    for fact in program.core_facts:
        by_relation[fact.relation].append(fact)

    action_count = len(by_relation.get("action", []))
    call_count = len(by_relation.get("call", []))
    total_facts = len(program.core_facts)

    sc_cov, matched, total = score_semantic_coverage(program, units)
    dc, unsupplied = score_dataflow_coherence(program)
    comp, empty_actions, unlinked_calls = score_completeness(program)
    dens = score_density(program)

    composite = sc_cov * dc * comp
    distance = max(0.0, 1.0 - composite)

    return ScoreResult(
        semantic_coverage=sc_cov,
        dataflow_coherence=dc,
        completeness=comp,
        density=dens,
        composite=composite,
        semantic_distance=distance,
        matched_units=matched,
        total_units=total,
        action_count=action_count,
        call_count=call_count,
        total_facts=total_facts,
        unsupplied_inputs=unsupplied,
        empty_actions=empty_actions,
        unlinked_calls=unlinked_calls,
    )


def score_semantic_coverage(
    program_or_source: str | FactProgram,
    units: Sequence[SemanticUnit | dict[str, Any]],
) -> tuple[float, int, int]:
    total = len(units)
    if total == 0:
        return 1.0, 0, 0
    missing = unmatched_units(program_or_source, units)
    matched = total - len(missing)
    return matched / total, matched, total


def unmatched_units(
    program_or_source: str | FactProgram,
    units: Sequence[SemanticUnit | dict[str, Any]],
) -> list[SemanticUnit | dict[str, Any]]:
    """Return semantic units without a matching citation, in source order."""

    program = (
        parse_facts(program_or_source) if isinstance(program_or_source, str) else program_or_source
    )
    citations: list[str] = []
    ngram_index: set[str] = set()

    raw_quotes = [q for _, q in program.citations]
    if not raw_quotes and program.source:
        for line in program.source.splitlines():
            trimmed = line.lstrip()
            if trimmed.startswith(CITATION_PREFIX):
                raw_quotes.append(trimmed[len(CITATION_PREFIX) :])
    for fact in program.evidence_text_facts:
        if fact.args:
            raw_quotes.append(fact.args[-1])

    for raw in raw_quotes:
        citation = normalize_for_coverage(raw)
        if citation:
            citations.append(citation)
            for i in range(len(citation) - _NGRAM_LEN + 1):
                ngram_index.add(citation[i : i + _NGRAM_LEN])

    missing: list[SemanticUnit | dict[str, Any]] = []
    for unit in units:
        raw_text = unit.text if isinstance(unit, SemanticUnit) else str(unit.get("text", ""))
        text = normalize_for_coverage(raw_text)
        if len(text) < _NGRAM_LEN:
            covered = bool(text) and any(text in citation for citation in citations)
        else:
            covered = any(
                text[i : i + _NGRAM_LEN] in ngram_index for i in range(len(text) - _NGRAM_LEN + 1)
            )
        if not covered:
            missing.append(unit)
    return missing


def score_dataflow_coherence(
    program_or_source: str | FactProgram,
) -> tuple[float, tuple[tuple[str, str], ...]]:
    """Share of call inputs supplied by a defined source (C_flow, ICSE 2027 Eq. 2)."""

    program = (
        parse_facts(program_or_source) if isinstance(program_or_source, str) else program_or_source
    )
    by_rel: dict[str, list[Fact]] = defaultdict(list)
    for fact in program.core_facts:
        by_rel[fact.relation].append(fact)

    call_action = {f.args[0]: f.args[1] for f in by_rel.get("call", []) if len(f.args) == 2}
    actions = {f.args[0] for f in by_rel.get("action", []) if f.args}
    kinded = {
        f.args[0]
        for f in by_rel.get("value", [])
        if len(f.args) == 2 and f.args[1] not in {"ordinary", "unknown"}
    }
    bound = {
        (f.args[1], f.args[0])
        for f in by_rel.get("target", [])
        if len(f.args) == 4 and f.args[2] in {"configured", "declared", "documented", "fixed_other"}
    }
    params: dict[str, set[str]] = defaultdict(set)
    produced: dict[str, set[str]] = defaultdict(set)
    inputs: set[tuple[str, str]] = {
        (f.args[1], f.args[0])
        for f in by_rel.get("target", [])
        if len(f.args) == 4 and f.args[0] in call_action
    }
    for f in by_rel.get("data", []):
        if len(f.args) != 2:
            continue
        x, y = f.args
        if x in actions:
            params[x].add(y)
        elif x in call_action:
            produced[x].add(y)
        elif y in call_action:
            inputs.add((x, y))

    if not inputs:
        return 1.0, ()

    owners: dict[str, set[str]] = defaultdict(set)
    for action_id, values in params.items():
        for v in values:
            owners[v].add(action_id)
    for producer, values in produced.items():
        if producer in call_action:
            for v in values:
                owners[v].add(call_action[producer])

    pred: dict[str, set[str]] = defaultdict(set)
    for rel in ("ctrl", "ctrl_condition"):
        for f in by_rel.get(rel, []):
            if len(f.args) >= 2:
                pred[f.args[1]].add(f.args[0])

    def ancestors(c: str) -> set[str]:
        seen: set[str] = set()
        stack = list(pred[c])
        while stack:
            n = stack.pop()
            if n not in seen:
                seen.add(n)
                stack.extend(pred[n])
        return seen

    def supplied(v: str, c: str) -> bool:
        action_id = call_action.get(c, "")
        if v in kinded or (v, c) in bound or v in params[action_id]:
            return True
        if owners[v] and action_id not in owners[v]:
            return True
        return any(v in produced[p] for p in ancestors(c))

    missing = tuple(sorted((v, c) for v, c in inputs if not supplied(v, c)))
    return (len(inputs) - len(missing)) / len(inputs), missing


def score_completeness(
    program_or_source: str | FactProgram,
) -> tuple[float, tuple[str, ...], tuple[str, ...]]:
    """Actions with calls weighted with intra-action control-chain coverage (C_struct)."""

    program = (
        parse_facts(program_or_source) if isinstance(program_or_source, str) else program_or_source
    )
    by_rel: dict[str, list[Fact]] = defaultdict(list)
    for fact in program.core_facts:
        by_rel[fact.relation].append(fact)

    actions = {f.args[0] for f in by_rel.get("action", []) if f.args}
    if not actions:
        return 0.0, (), ()
    call_action = {f.args[0]: f.args[1] for f in by_rel.get("call", []) if len(f.args) == 2}
    per_action: dict[str, int] = defaultdict(int)
    for a in call_action.values():
        per_action[a] += 1

    need_chain = {c for c, a in call_action.items() if per_action[a] > 1}
    chained: set[str] = set()
    for rel in ("ctrl", "ctrl_condition"):
        for f in by_rel.get(rel, []):
            if len(f.args) >= 2:
                chained.update(f.args[:2])
    chain_coverage = len(need_chain & chained) / len(need_chain) if need_chain else 1.0

    empty = actions - set(call_action.values())
    base = (len(actions) - len(empty)) / len(actions)
    return (
        base * 0.7 + chain_coverage * 0.3,
        tuple(sorted(empty)),
        tuple(sorted(need_chain - chained)),
    )


def score_density(program_or_source: str | FactProgram) -> float:
    """Ratio of edge and attribute facts to structural node facts."""

    program = (
        parse_facts(program_or_source) if isinstance(program_or_source, str) else program_or_source
    )
    by_rel: dict[str, list[Fact]] = defaultdict(list)
    for fact in program.core_facts:
        by_rel[fact.relation].append(fact)

    structural = sum(len(by_rel.get(rel, [])) for rel in ("action", "call"))
    annotation = sum(
        len(by_rel.get(rel, []))
        for rel in (
            "data",
            "target",
            "ctrl",
            "ctrl_condition",
            "claim",
            "gate",
            "effect",
            "body",
        )
    )
    if structural == 0:
        return 0.0
    return min(1.0, annotation / (structural * DENSITY_TARGET_RATIO))
