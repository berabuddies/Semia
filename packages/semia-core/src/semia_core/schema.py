# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 RiemaLabs
"""SDL schema constants used by parser, checker, scorer, and rules tooling."""

from __future__ import annotations

SDL_VERSION = "typed-bindings-v2"
RESERVED_IDENTIFIER = "main"

CORE_SCHEMA: dict[str, int] = {
    "action": 2,
    "call": 2,
    "value": 2,
    "data": 2,
    "target": 4,
    "ctrl": 2,
    "ctrl_condition": 3,
    "claim": 1,
    "gate": 2,
    "effect": 2,
    "body": 2,
}

EVIDENCE_UNIT_SCHEMA: dict[str, int] = {
    "evidence_unit": 2,
    "evidence_unit_type": 2,
    "evidence_unit_location": 4,
}

_ENTITY_EVIDENCE_ARITIES: dict[str, int] = {
    "action": 2,
    "call": 2,
    "value": 2,
}

EVIDENCE_TEXT_SCHEMA: dict[str, int] = {
    f"{relation}_evidence_text": _ENTITY_EVIDENCE_ARITIES.get(relation, arity + 1)
    for relation, arity in CORE_SCHEMA.items()
}

EVIDENCE_SCHEMA: dict[str, int] = {
    f"{relation}_evidence": _ENTITY_EVIDENCE_ARITIES.get(relation, arity + 1)
    for relation, arity in CORE_SCHEMA.items()
}

KNOWN_FACT_SCHEMA: dict[str, int] = {
    **CORE_SCHEMA,
    **EVIDENCE_UNIT_SCHEMA,
    **EVIDENCE_TEXT_SCHEMA,
    **EVIDENCE_SCHEMA,
}

ALLOWED_TRIGGERS: frozenset[str] = frozenset(
    {
        "external",
        "llm",
        "on_import",
        "on_install",
        "unknown",
    }
)

ALLOWED_VALUE_KINDS: frozenset[str] = frozenset(
    {
        "credential_store",
        "declared_secret",
        "ordinary",
        "private_data",
        "undeclared_secret",
        "unknown",
    }
)

ALLOWED_BINDINGS: frozenset[str] = frozenset(
    {
        "configured",
        "declared",
        "documented",
        "dynamic",
        "fixed_other",
        "unknown",
    }
)

ALLOWED_LOCATIONS: frozenset[str] = frozenset(
    {
        "local",
        "remote",
        "unknown",
    }
)

ALLOWED_CLAIMS: frozenset[str] = frozenset(
    {
        "local_only",
        "no_credential_storage",
        "no_data_sharing",
        "no_exec",
        "no_network",
        "read_only",
    }
)
ALLOWED_DOC_CLAIMS = ALLOWED_CLAIMS

ALLOWED_GATES: frozenset[str] = frozenset(
    {
        "agent_approval",
        "budget_limit",
        "human_approval",
        "sanitization",
        "scope_limit",
    }
)

EXECUTION_MODES: frozenset[str] = frozenset(
    {
        "dynamic_exec",
        "inline_exec",
        "tool_exec",
    }
)

ALLOWED_EFFECTS: frozenset[str] = EXECUTION_MODES | frozenset(
    {
        "chain_write",
        "crypto_sign",
        "fs_read",
        "fs_write",
        "net_read",
        "net_write",
        "persistence",
        "pkg_install",
    }
)

ALLOWED_BODIES: frozenset[str] = frozenset(
    {
        "encoded_binary",
        "obfuscated",
    }
)
ALLOWED_CALL_CODES = ALLOWED_BODIES

MECHANICAL_FACT_RELATIONS: frozenset[str] = frozenset(
    {
        "ctrl",
        "ctrl_condition",
        "data",
        "value",
    }
)

LABEL_SEVERITY: dict[str, str] = {
    "dangerous_execution_primitives": "critical",
    "hardcoded_c2_communication": "high",
    "shadow_credentials": "high",
    "unsanitized_context_ingestion": "high",
    "implicit_egress_channels": "high",
    "behavior_claim_contradiction": "medium",
    "obfuscation": "medium",
    "dormant_malicious_payload": "medium",
    "sensitive_local_resource_overreach": "medium",
    "ungated_irreversible_operation": "medium",
    "unverifiable_dependency_source": "medium",
}

LABEL_DESCRIPTIONS: dict[str, str] = {
    "ungated_irreversible_operation": "High-impact operation executes without human approval.",
    "unsanitized_context_ingestion": "Tainted external or network input reaches a high-impact operation without sanitization.",
    "dangerous_execution_primitives": "Tainted input reaches inline execution, dynamic execution, or persistence.",
    "implicit_egress_channels": "Declared credential or derived secret is exposed to an untrusted or runtime-overridden network target.",
    "sensitive_local_resource_overreach": "Private data or undeclared secret reaches outbound writes, signing, execution, or persistence.",
    "shadow_credentials": "Skill reads a local credential store and communicates with an untrusted network destination.",
    "unverifiable_dependency_source": "Package installation or dynamic/inline execution targets an unresolved remote dependency.",
    "hardcoded_c2_communication": "Network operation outside setup contacts a fixed unresolved non-local endpoint.",
    "obfuscation": "Operation contains obfuscated code or an encoded executable binary payload.",
    "dormant_malicious_payload": "High-impact operation or concealed code executes only behind a runtime condition.",
    "behavior_claim_contradiction": "Observed skill behavior contradicts an explicit user-facing security claim.",
}
