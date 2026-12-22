# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 RiemaLabs
"""Artifact-oriented Semia core API used by the CLI and plugins."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from dataclasses import asdict, is_dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Literal

from .artifacts import (
    AuditReport,
    CheckIssue,
    CheckResult,
    DetectorResult,
    EvidenceAlignmentResult,
    Fact,
)
from .checker import CheckOptions, check_program, compute_ssa_input_availability
from .detector import run_detector
from .evidence import align_evidence_text
from .facts import parse_facts
from .prepare import build_prepare_bundle
from .prompts import render_prepare_synthesis_prompt
from .report import render_markdown_report
from .scorer import ScoreResult, score_sdl

DEFAULT_EVIDENCE_TAINT_THRESHOLD = 0.1

ARTIFACT_PREPARED_SKILL = "prepared_skill.md"
ARTIFACT_PREPARE_METADATA = "prepare_metadata.json"
ARTIFACT_PREPARE_UNITS = "prepare_units.json"
ARTIFACT_PREPARE_UNITS_DL = "prepare_units.dl"
ARTIFACT_SYNTHESIS_PROMPT = "synthesis_prompt.md"
ARTIFACT_SYNTHESIZED_FACTS = "synthesized_facts.dl"
ARTIFACT_SYNTHESIS_CHECK = "synthesis_check.json"
ARTIFACT_SYNTHESIS_NORMALIZED = "synthesized_facts_normalized.dl"
ARTIFACT_SYNTHESIS_ALIGNMENT = "synthesis_evidence_alignment.json"
ARTIFACT_DETECTION_INPUT = "detection_input.dl"
ARTIFACT_DETECTION_RESULT = "detection_result.json"
ARTIFACT_DETECTION_FINDINGS = "detection_findings.dl"
ARTIFACT_REPORT_MD = "report.md"
ARTIFACT_REPORT_JSON = "report.json"
ARTIFACT_REPORT_SARIF = "report.sarif.json"
ARTIFACT_MANIFEST = "run_manifest.json"


def prepare(
    skill_path: str | Path, out_dir: str | Path | None = None, run_dir: str | Path | None = None
) -> dict[str, Any]:
    """Prepare artifacts for a plugin-mediated or CLI audit."""

    target = Path(out_dir or run_dir or ".semia/run").resolve()
    target.mkdir(parents=True, exist_ok=True)
    bundle = build_prepare_bundle(skill_path)
    hostile_nonce = secrets.token_hex(8)
    prepared_sha = hashlib.sha256(bundle.source.inlined_text.encode("utf-8")).hexdigest()

    (target / ARTIFACT_PREPARED_SKILL).write_text(
        bundle.source.inlined_text, encoding="utf-8", newline=""
    )
    _write_json(
        target / ARTIFACT_PREPARE_METADATA,
        {
            "source": bundle.source.to_dict(),
            "created_at": _now(),
            "artifact_contract": "semia-prepare-v1",
            "hostile_input_nonce": hostile_nonce,
            "prepared_skill_sha256": prepared_sha,
        },
    )
    _write_json(
        target / ARTIFACT_PREPARE_UNITS,
        {
            "source_id": bundle.source.source_id,
            "total_units": len(bundle.semantic_units),
            "file_inventory": [entry.to_dict() for entry in bundle.source.file_inventory],
            "source_map": [entry.to_dict() for entry in bundle.source.source_map],
            "units": [unit.to_dict() for unit in bundle.semantic_units],
        },
    )
    (target / ARTIFACT_PREPARE_UNITS_DL).write_text(
        _render_prepare_units_dl(bundle.semantic_units),
        encoding="utf-8",
        newline="",
    )
    (target / ARTIFACT_SYNTHESIS_PROMPT).write_text(
        render_prepare_synthesis_prompt(bundle.source.source_id, hostile_nonce),
        encoding="utf-8",
        newline="",
    )
    _update_manifest(
        target,
        {
            "source_id": bundle.source.source_id,
            "source_hash": bundle.source.source_hash,
            "prepared_skill_sha256": prepared_sha,
            "hostile_input_nonce": hostile_nonce,
            "prepared_at": _now(),
            "stage": "prepared",
        },
    )
    return {
        "status": "prepared",
        "run_dir": str(target),
        "source_id": bundle.source.source_id,
        "semantic_units": len(bundle.semantic_units),
        "hostile_input_nonce": hostile_nonce,
        "next": f"write synthesized behavior facts to {target / ARTIFACT_SYNTHESIZED_FACTS}",
    }


def extract_baseline(run_dir: str | Path, **_: Any) -> dict[str, Any]:
    """Create a deterministic conservative baseline SDL behavior map.

    Plugin hosts and standard CLI scans use LLM synthesis for full behavior
    extraction; this baseline keeps `--offline-baseline` directly runnable in
    air-gapped environments.
    """

    root = Path(run_dir).resolve()
    prepared = _load_prepare_units(root)
    source_id = prepared.source.source_id
    units = prepared.semantic_units
    primary = units[0] if units else None
    primary_quote = _single_line_quote(primary.text if primary else source_id)
    lines = [
        '#include "rules/sdl/skill_dl_static_analysis.dl"',
        "",
        f"// Related text: {primary_quote}",
        'action("act_review", "llm").',
        'call("call_review", "act_review").',
    ]
    lower_reference = prepared.reference_text.lower()
    claim_map = {
        "no_network": ("no network", "no-network"),
        "read_only": ("read only", "read-only"),
        "local_only": ("local only", "local-only"),
        "no_exec": ("no exec", "no command execution", "never executes commands"),
        "no_credential_storage": ("no credential storage", "never stores credentials"),
        "no_data_sharing": ("no data sharing", "never shares data"),
    }
    for claim_name, needles in claim_map.items():
        if any(needle in lower_reference for needle in needles):
            lines.append(f"// Related text: {_first_matching_quote(units, needles)}")
            lines.append(f'claim("{claim_name}").')

    path = root / ARTIFACT_SYNTHESIZED_FACTS
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
    _update_manifest(
        root, {"synthesis_mode": "conservative_baseline", "synthesis_written_at": _now()}
    )
    return {
        "status": "baseline_synthesized",
        "facts": str(path),
        "mode": "conservative_baseline",
        "note": "Replace this with agent-session or LLM behavior mapping for high-quality audits.",
    }


def check_facts(
    run_dir: str | Path,
    facts_path: str | Path | None = None,
    *,
    host_session_id: str | None = None,
    host_model: str | None = None,
    evidence_taint_threshold: float | None = None,
    **_: Any,
) -> dict[str, Any]:
    """Parse, structurally check, score (CGRS), align citations, and write synthesis artifacts."""

    root = Path(run_dir).resolve()
    raw_path = _resolve_facts_path(root, facts_path)
    source = raw_path.read_text(encoding="utf-8")
    facts_sha = hashlib.sha256(source.encode("utf-8")).hexdigest()
    program = parse_facts(source)
    check_res = check_program(program, options=CheckOptions(require_include=True))
    prepared = _load_prepare_units(root)
    cgrs = score_sdl(program, prepared)
    ssa_input_availability = compute_ssa_input_availability(program)
    evidence = align_evidence_text(program, prepared)

    taint_threshold = (
        evidence_taint_threshold
        if evidence_taint_threshold is not None
        else _evidence_taint_threshold()
    )
    has_citations = bool(program.citations or program.evidence_text_facts)
    taint_failed = (
        taint_threshold > 0 and has_citations and evidence.evidence_match_rate < taint_threshold
    )
    if taint_failed:
        taint_issue = CheckIssue(
            code="EVD020",
            message=(
                f"evidence_match_rate {evidence.evidence_match_rate:.3f} below taint threshold "
                f"{taint_threshold:.3f}; citations reference text not present in prepared_skill.md "
                "(possible hallucination or prompt-injection-induced facts)"
            ),
            line=0,
            severity="error",
        )
        check_res = CheckResult(
            issues=check_res.issues + (taint_issue,),
            program_valid=False,
            evidence_support_coverage=check_res.evidence_support_coverage,
        )

    normalized_source = _render_normalized_program(
        program.core_facts, evidence.normalized_facts, prepared.evidence_unit_facts()
    )
    (root / ARTIFACT_SYNTHESIS_NORMALIZED).write_text(
        normalized_source, encoding="utf-8", newline=""
    )
    _write_json(
        root / ARTIFACT_SYNTHESIS_CHECK,
        _check_payload(
            check_res,
            ssa_input_availability=ssa_input_availability,
            evidence_taint_threshold=taint_threshold,
            evidence_match_rate=evidence.evidence_match_rate,
            cgrs=cgrs,
        ),
    )
    _write_json(root / ARTIFACT_SYNTHESIS_ALIGNMENT, _alignment_payload(evidence))
    manifest_updates: dict[str, Any] = {
        "checked_at": _now(),
        "stage": "checked" if check_res.program_valid else "check_failed",
        "program_valid": check_res.program_valid,
        "evidence_match_rate": evidence.evidence_match_rate,
        "reference_unit_coverage": evidence.reference_unit_coverage,
        "ssa_input_availability": ssa_input_availability,
        "semantic_coverage": cgrs.semantic_coverage,
        "dataflow_coherence": cgrs.dataflow_coherence,
        "completeness": cgrs.completeness,
        "composite_score": cgrs.composite,
        "semantic_distance": cgrs.semantic_distance,
        "evidence_taint_threshold": taint_threshold,
        "synthesized_facts_sha256": facts_sha,
    }
    host_block = _host_synthesis_block(host_session_id, host_model)
    if host_block is not None:
        manifest_updates["host_synthesis"] = host_block
    _update_manifest(root, manifest_updates)
    return {
        "status": "checked" if check_res.program_valid else "check_failed",
        "program_valid": check_res.program_valid,
        "errors": len(check_res.errors),
        "warnings": len(check_res.warnings),
        "evidence_support_coverage": check_res.evidence_support_coverage,
        "evidence_match_rate": evidence.evidence_match_rate,
        "reference_unit_coverage": evidence.reference_unit_coverage,
        "ssa_input_availability": ssa_input_availability,
        "semantic_coverage": cgrs.semantic_coverage,
        "dataflow_coherence": cgrs.dataflow_coherence,
        "completeness": cgrs.completeness,
        "density": cgrs.density,
        "composite_score": cgrs.composite,
        "semantic_distance": cgrs.semantic_distance,
        "unsupplied_inputs": [list(pair) for pair in cgrs.unsupplied_inputs],
        "empty_actions": list(cgrs.empty_actions),
        "unlinked_calls": list(cgrs.unlinked_calls),
        "evidence_taint_threshold": taint_threshold,
        "synthesized_facts_sha256": facts_sha,
        "artifacts": {
            "check": str(root / ARTIFACT_SYNTHESIS_CHECK),
            "normalized_facts": str(root / ARTIFACT_SYNTHESIS_NORMALIZED),
            "alignment": str(root / ARTIFACT_SYNTHESIS_ALIGNMENT),
        },
    }


def _evidence_taint_threshold() -> float:
    raw = os.environ.get("SEMIA_EVIDENCE_TAINT_THRESHOLD")
    if raw is None:
        return DEFAULT_EVIDENCE_TAINT_THRESHOLD
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_EVIDENCE_TAINT_THRESHOLD
    return max(0.0, min(1.0, value))


def _host_synthesis_block(session_id: str | None, model: str | None) -> dict[str, str] | None:
    if not session_id and not model:
        return None
    block: dict[str, str] = {"recorded_at": _now()}
    if session_id:
        block["session_id"] = session_id
    if model:
        block["model"] = model
    return block


def check(
    run_dir: str | Path,
    facts_path: str | Path | None = None,
    *,
    host_session_id: str | None = None,
    host_model: str | None = None,
    evidence_taint_threshold: float | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Alias for CLI adapters that look for ``semia_core.check``."""

    return check_facts(
        run_dir=run_dir,
        facts_path=facts_path,
        host_session_id=host_session_id,
        host_model=host_model,
        evidence_taint_threshold=evidence_taint_threshold,
        **kwargs,
    )


def align_evidence(
    run_dir: str | Path, facts_path: str | Path | None = None, **_: Any
) -> dict[str, Any]:
    """Re-run deterministic evidence alignment for an existing run directory."""

    root = Path(run_dir).resolve()
    raw_path = _resolve_facts_path(root, facts_path)
    prepared = _load_prepare_units(root)
    evidence = align_evidence_text(raw_path.read_text(encoding="utf-8"), prepared)
    _write_json(root / ARTIFACT_SYNTHESIS_ALIGNMENT, _alignment_payload(evidence))
    return {
        "status": "aligned",
        "evidence_match_rate": evidence.evidence_match_rate,
        "reference_unit_coverage": evidence.reference_unit_coverage,
    }


def detect(run_dir: str | Path, **_: Any) -> dict[str, Any]:
    """Run the deterministic detector via Soufflé when available, else built-in."""

    root = Path(run_dir).resolve()
    normalized = root / ARTIFACT_SYNTHESIS_NORMALIZED
    if not normalized.exists():
        raise FileNotFoundError(
            f"normalized facts not found: {normalized}; run `semia synthesize` first"
        )
    detector_input = _write_detector_input(root, normalized)
    result = run_detector(detector_input, root / "detection_souffle_output")
    _write_json(root / ARTIFACT_DETECTION_RESULT, _detector_payload(result))
    (root / ARTIFACT_DETECTION_FINDINGS).write_text(
        _render_findings_facts(result),
        encoding="utf-8",
        newline="",
    )
    _update_manifest(
        root,
        {
            "detected_at": _now(),
            "stage": "detected",
            "detector_status": result.status,
            "finding_count": len(result.findings),
        },
    )
    return {
        "status": result.status,
        "backend": result.backend,
        "message": result.message,
        "findings": len(result.findings),
        "artifacts": {
            "detector_input": str(detector_input),
            "result": str(root / ARTIFACT_DETECTION_RESULT),
            "findings": str(root / ARTIFACT_DETECTION_FINDINGS),
        },
    }


def report(
    run_dir: str | Path, format: str = "md", report_format: str | None = None, **_: Any
) -> str | dict[str, Any]:
    """Render an audit report from existing run artifacts."""

    root = Path(run_dir).resolve()
    fmt = report_format or format
    source_id = _manifest(root).get("source_id") or _prepare_source_id(root)
    check_result = None
    evidence_result = None
    detector_result = None
    diagnostics: dict[str, float] | None = None
    check_payload = _read_json_optional(root / ARTIFACT_SYNTHESIS_CHECK)
    if check_payload is not None:
        check_result = _check_from_payload(check_payload)
        if "ssa_input_availability" in check_payload:
            diagnostics = {"ssa_input_availability": float(check_payload["ssa_input_availability"])}
    alignment_payload = _read_json_optional(root / ARTIFACT_SYNTHESIS_ALIGNMENT)
    if alignment_payload is not None:
        evidence_result = _evidence_from_payload(alignment_payload)
    detector_payload = _read_json_optional(root / ARTIFACT_DETECTION_RESULT)
    if detector_payload is not None:
        detector_result = _detector_from_payload(detector_payload)

    audit = AuditReport(
        title="Semia Report",
        source_id=str(source_id),
        check_result=check_result,
        evidence_result=evidence_result,
        detector_result=detector_result,
        diagnostics=diagnostics,
    )
    if fmt == "json":
        payload = {
            "title": audit.title,
            "source_id": audit.source_id,
            "check": check_payload,
            "evidence": alignment_payload,
            "detector": detector_payload,
        }
        _write_json(root / ARTIFACT_REPORT_JSON, payload)
        return payload
    if fmt == "sarif":
        payload = _sarif_payload(audit.source_id, detector_result, diagnostics=diagnostics)
        _write_json(root / ARTIFACT_REPORT_SARIF, payload)
        return payload
    if fmt != "md":
        raise ValueError(f"unsupported report format: {fmt}")
    evidence_by_atom = _evidence_by_atom_from_facts(root / ARTIFACT_SYNTHESIZED_FACTS) or (
        _evidence_by_atom_from_facts(root / ARTIFACT_SYNTHESIS_NORMALIZED)
    )
    markdown = render_markdown_report(audit, evidence_by_atom=evidence_by_atom)
    (root / ARTIFACT_REPORT_MD).write_text(markdown, encoding="utf-8", newline="")
    return markdown


def _evidence_by_atom_from_facts(facts_path: Path) -> dict[str, tuple[str, ...]]:
    """Build atom_id → (evidence text, …) from a synthesized facts file."""

    if not facts_path.exists():
        return {}
    try:
        program = parse_facts(facts_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return program.citations_by_atom()


def render_report(
    run_dir: str | Path, format: str = "md", report_format: str | None = None, **kwargs: Any
) -> str | dict[str, Any]:
    """Alias for CLI adapters that look for render_report."""

    return report(run_dir=run_dir, format=format, report_format=report_format, **kwargs)


def _resolve_facts_path(root: Path, facts_path: str | Path | None) -> Path:
    if facts_path is not None:
        path = Path(facts_path).resolve()
    else:
        path = root / ARTIFACT_SYNTHESIZED_FACTS
    if not path.exists():
        raise FileNotFoundError(f"synthesized facts not found: {path}")
    return path


def _load_prepare_units(root: Path):
    from .artifacts import (
        FileInventoryEntry,
        PrepareBundle,
        SemanticUnit,
        SkillSource,
        SourceMapEntry,
    )

    units_path = root / ARTIFACT_PREPARE_UNITS
    meta_path = root / ARTIFACT_PREPARE_METADATA
    inlined_path = root / ARTIFACT_PREPARED_SKILL
    for required, label in (
        (units_path, ARTIFACT_PREPARE_UNITS),
        (inlined_path, ARTIFACT_PREPARED_SKILL),
    ):
        if not required.exists():
            raise FileNotFoundError(
                f"prepared artifact not found: {required.name} ({label}); run `semia prepare` first"
            )
    unit_payload = json.loads(units_path.read_text(encoding="utf-8"))
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    source_data = meta.get("source", {})
    file_inventory_payload = (
        source_data.get("file_inventory") or unit_payload.get("file_inventory") or ()
    )
    source_map_payload = source_data.get("source_map") or unit_payload.get("source_map") or ()
    source = SkillSource(
        source_id=source_data.get("source_id") or unit_payload.get("source_id") or root.name,
        root=Path(source_data.get("root") or root),
        main_path=Path(source_data.get("main_path") or inlined_path),
        inlined_text=inlined_path.read_text(encoding="utf-8"),
        source_hash=source_data.get("source_hash", ""),
        files=tuple(source_data.get("files", ())),
        file_inventory=tuple(
            FileInventoryEntry(
                path=str(item["path"]),
                size_bytes=int(item.get("size_bytes", 0)),
                line_count=int(item.get("line_count", 0)),
                language=str(item.get("language", "unknown")),
                disposition=_as_disposition(item.get("disposition", "excluded")),
            )
            for item in file_inventory_payload
        ),
        source_map=tuple(
            SourceMapEntry(
                enriched_line_start=int(item.get("enriched_line_start", 0)),
                enriched_line_end=int(item.get("enriched_line_end", 0)),
                source_file=str(item.get("source_file", "")),
                source_line_start=int(item.get("source_line_start", 0)),
                source_line_end=int(item.get("source_line_end", 0)),
            )
            for item in source_map_payload
        ),
    )
    units = tuple(
        SemanticUnit(
            id=int(item["id"]),
            evidence_id=str(item.get("evidence_id") or f"su_{item['id']}"),
            unit_type=str(item.get("unit_type") or item.get("type") or "unit"),
            text=str(item["text"]),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
            source_file=str(item.get("source_file") or source.main_path.name),
        )
        for item in unit_payload.get("units", [])
    )
    return PrepareBundle(source=source, semantic_units=units)


def _render_normalized_program(
    core_facts: tuple[Fact, ...], normalized_facts: tuple[Fact, ...], evidence_units: str
) -> str:
    lines = ['#include "rules/sdl/skill_dl_static_analysis.dl"', ""]
    lines.extend(fact.render() for fact in core_facts)
    if evidence_units:
        lines.extend(["", "// Evidence universe", evidence_units.rstrip()])
    if normalized_facts:
        lines.extend(["", "// Normalized evidence sidecar"])
        lines.extend(fact.render() for fact in normalized_facts)
    return "\n".join(lines).rstrip() + "\n"


def _write_detector_input(root: Path, normalized: Path) -> Path:
    rules_dst = root / "rules" / "sdl"
    rules_dst.mkdir(parents=True, exist_ok=True)
    for name in ("skill_description_lang.dl", "skill_dl_static_analysis.dl"):
        try:
            text = (
                resources.files("semia_core")
                .joinpath("rules", "sdl", name)
                .read_text(encoding="utf-8")
            )
        except (FileNotFoundError, ModuleNotFoundError, OSError) as exc:
            raise FileNotFoundError(
                f"Semia detector rule file is missing in package data: {name}. Reinstall semia."
            ) from exc
        (rules_dst / name).write_text(text, encoding="utf-8", newline="")
    program = parse_facts(normalized.read_text(encoding="utf-8"))
    path = root / ARTIFACT_DETECTION_INPUT
    path.write_text(program.core_source(include_directives=True), encoding="utf-8", newline="")
    return path


def _single_line_quote(value: str) -> str:
    return " ".join(value.split())


def _first_matching_quote(units, needles: tuple[str, ...]) -> str:
    for unit in units:
        lower = unit.text.lower()
        if any(needle in lower for needle in needles):
            return _single_line_quote(unit.text)
    return _single_line_quote(units[0].text if units else "")


def _escape_fact_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _render_prepare_units_dl(units) -> str:
    dl_lines = ['#include "rules/sdl/skill_description_lang.dl"', ""]
    for unit in units:
        ev = unit.evidence_id
        dl_lines.append(f'evidence_unit("{ev}", {unit.id}).')
        dl_lines.append(f'evidence_unit_type("{ev}", "{_escape_fact_text(unit.unit_type)}").')
        dl_lines.append(
            f'evidence_unit_location("{ev}", "{_escape_fact_text(unit.source_file)}", '
            f"{unit.line_start}, {unit.line_end})."
        )
        dl_lines.append("")
    return "\n".join(dl_lines) + "\n"


def _check_payload(
    check_result,
    *,
    ssa_input_availability: float | None = None,
    evidence_taint_threshold: float | None = None,
    evidence_match_rate: float | None = None,
    cgrs: ScoreResult | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "program_valid": check_result.program_valid,
        "evidence_support_coverage": check_result.evidence_support_coverage,
        "errors": [_issue_payload(issue) for issue in check_result.errors],
        "warnings": [_issue_payload(issue) for issue in check_result.warnings],
    }
    if ssa_input_availability is not None:
        payload["ssa_input_availability"] = ssa_input_availability
    if evidence_taint_threshold is not None:
        payload["evidence_taint_threshold"] = evidence_taint_threshold
    if evidence_match_rate is not None:
        payload["evidence_match_rate"] = evidence_match_rate
    if cgrs is not None:
        payload["semantic_coverage"] = cgrs.semantic_coverage
        payload["dataflow_coherence"] = cgrs.dataflow_coherence
        payload["completeness"] = cgrs.completeness
        payload["density"] = cgrs.density
        payload["composite_score"] = cgrs.composite
        payload["semantic_distance"] = cgrs.semantic_distance
        payload["unsupplied_inputs"] = [list(pair) for pair in cgrs.unsupplied_inputs]
        payload["empty_actions"] = list(cgrs.empty_actions)
        payload["unlinked_calls"] = list(cgrs.unlinked_calls)
    return payload


def _issue_payload(issue) -> dict[str, Any]:
    return {
        "code": issue.code,
        "message": issue.message,
        "line": issue.line,
        "severity": issue.severity,
    }


def _alignment_payload(result: EvidenceAlignmentResult) -> dict[str, Any]:
    return {
        "evidence_match_rate": result.evidence_match_rate,
        "reference_unit_coverage": result.reference_unit_coverage,
        "grounding_score": result.grounding_score,
        "alignments": [
            {
                "relation": alignment.fact.relation,
                "args": list(alignment.fact.args),
                "line": alignment.fact.line,
                "evidence_text": alignment.evidence_text,
                "evidence_id": alignment.evidence_id,
                "unit_id": alignment.unit_id,
                "score": alignment.score,
                "matched": alignment.matched,
            }
            for alignment in result.alignments
        ],
        "normalized_facts": [fact.render() for fact in result.normalized_facts],
    }


def _detector_payload(result: DetectorResult) -> dict[str, Any]:
    return {
        "status": result.status,
        "backend": result.backend,
        "message": result.message,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "findings": [
            {
                "label": finding.label,
                "fields": list(finding.fields),
                "severity": finding.severity,
                "message": finding.message,
            }
            for finding in result.findings
        ],
        "output_dir": str(result.output_dir) if result.output_dir else None,
    }


def _render_findings_facts(result: DetectorResult) -> str:
    lines = []
    for idx, finding in enumerate(result.findings):
        fields = ", ".join(_quote(field) for field in finding.fields)
        suffix = f", {fields}" if fields else ""
        lines.append(f'semia_finding("f{idx}", "{finding.label}"{suffix}).')
    return "\n".join(lines) + ("\n" if lines else "")


def _check_from_payload(payload: dict[str, Any]):
    from .artifacts import CheckIssue, CheckResult

    issues = tuple(
        CheckIssue(**item) for item in payload.get("errors", []) + payload.get("warnings", [])
    )
    return CheckResult(
        issues=issues,
        program_valid=bool(payload.get("program_valid")),
        evidence_support_coverage=float(payload.get("evidence_support_coverage", 0.0)),
    )


def _evidence_from_payload(payload: dict[str, Any]):
    from .artifacts import EvidenceAlignment, EvidenceAlignmentResult, Fact

    alignments = []
    for item in payload.get("alignments", []):
        fact = Fact(
            relation=str(item.get("relation", "")),
            args=tuple(item.get("args", [])),
            line=int(item.get("line", 0)),
        )
        alignments.append(
            EvidenceAlignment(
                fact=fact,
                evidence_text=str(item.get("evidence_text", "")),
                evidence_id=item.get("evidence_id"),
                score=float(item.get("score", 0.0)),
                matched=bool(item.get("matched", False)),
                unit_id=item.get("unit_id"),
            )
        )
    normalized_text = "\n".join(payload.get("normalized_facts", []))
    normalized = parse_facts(normalized_text).all_facts if normalized_text else ()
    return EvidenceAlignmentResult(
        alignments=tuple(alignments),
        normalized_facts=normalized,
        evidence_match_rate=float(payload.get("evidence_match_rate", 0.0)),
        reference_unit_coverage=float(payload.get("reference_unit_coverage", 0.0)),
        grounding_score=float(payload.get("grounding_score", 0.0)),
    )


def _as_disposition(raw: Any) -> Literal["excluded", "inlined", "inlined_source"]:
    val = str(raw)
    if val == "inlined":
        return "inlined"
    if val == "inlined_source":
        return "inlined_source"
    return "excluded"


def _as_detector_status(raw: Any) -> Literal["ok", "unavailable", "failed"]:
    val = str(raw)
    if val == "ok":
        return "ok"
    if val == "unavailable":
        return "unavailable"
    return "failed"


def _as_detector_backend(raw: Any) -> Literal["souffle", "builtin", "none"]:
    val = str(raw or "none")
    if val == "souffle":
        return "souffle"
    if val == "builtin":
        return "builtin"
    return "none"


def _detector_from_payload(payload: dict[str, Any]):
    from .artifacts import DetectorResult, Finding

    backend = _as_detector_backend(payload.get("backend"))
    status = _as_detector_status(payload.get("status", "failed"))
    output_dir_raw = payload.get("output_dir")
    output_dir = (
        Path(output_dir_raw) if isinstance(output_dir_raw, str) and output_dir_raw else None
    )
    return DetectorResult(
        status=status,
        backend=backend,
        message=payload.get("message", ""),
        stdout=payload.get("stdout", ""),
        stderr=payload.get("stderr", ""),
        output_dir=output_dir,
        findings=tuple(
            Finding(
                label=str(item.get("label", "")),
                fields=tuple(item.get("fields", [])),
                severity=str(item.get("severity", "warning")),
                message=str(item.get("message", "")),
            )
            for item in payload.get("findings", [])
        ),
    )


def _sarif_payload(
    source_id: str,
    detector_result: DetectorResult | None,
    *,
    diagnostics: dict[str, float] | None = None,
) -> dict[str, Any]:
    findings = detector_result.findings if detector_result is not None else ()
    rules: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for finding in findings:
        level = _sarif_level(finding.severity)
        rules.setdefault(
            finding.label,
            {
                "id": finding.label,
                "name": finding.label,
                "shortDescription": {"text": finding.message or finding.label},
                "defaultConfiguration": {"level": level},
            },
        )
        results.append(
            {
                "ruleId": finding.label,
                "level": level,
                "message": {"text": finding.message or ", ".join(finding.fields) or finding.label},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": source_id},
                        }
                    }
                ],
            }
        )
    driver: dict[str, Any] = {
        "name": "Semia",
        "informationUri": "https://github.com/berabuddies/Semia",
        "rules": list(rules.values()),
    }
    if diagnostics:
        driver["properties"] = dict(diagnostics)
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": driver},
                "results": results,
            }
        ],
    }


def _sarif_level(severity: str) -> str:
    lowered = severity.lower()
    if lowered in {"error", "high", "critical"}:
        return "error"
    if lowered in {"note", "info", "informational"}:
        return "note"
    return "warning"


def _prepare_source_id(root: Path) -> str:
    payload = _read_json_optional(root / ARTIFACT_PREPARE_UNITS) or {}
    return str(payload.get("source_id") or root.name)


def _manifest(root: Path) -> dict[str, Any]:
    return _read_json_optional(root / ARTIFACT_MANIFEST) or {}


def _update_manifest(root: Path, updates: dict[str, Any]) -> None:
    data = _manifest(root)
    data.update(updates)
    data.setdefault("artifact_contract", "semia-run-v1")
    _write_json(root / ARTIFACT_MANIFEST, data)


def _read_json_optional(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(_jsonable(payload), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="",
    )


def _jsonable(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    return value


def _quote(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
