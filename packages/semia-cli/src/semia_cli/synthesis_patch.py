# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 RiemaLabs
"""Incremental patch support for CGRS behavior-map synthesis."""

from __future__ import annotations

import re
from typing import Any

NO_CHANGE = "// NO_CHANGE"
_CITATION = "// Related text:"
_REPLACE_RE = re.compile(r"^//\s*REPLACE:\s*(.+)$")
_REMOVE_RE = re.compile(r"^//\s*REMOVE:\s*(.+)$")
_NO_CHANGE_RE = re.compile(r"^//\s*NO_CHANGE\s*$")
_RELATION_RE = re.compile(r"^[A-Za-z_]\w*\s*\(")
_SKILL_DECL_RE = re.compile(r'^skill\s*\(\s*"[^"]*"\s*\)\s*\.\s*$')


def parse_incremental_diff(
    source: str,
    *,
    force_patch: bool = False,
) -> dict[str, Any] | None:
    """Parse an incremental Datalog diff block.

    Returns ``None`` when the block looks like a complete replacement or
    contains no usable Datalog content. Recognizes ``// NO_CHANGE``,
    ``// REPLACE:``, ``// REMOVE:``, and ``// Related text:`` citations.
    """

    lines = source.splitlines()
    has_no_change = any(_NO_CHANGE_RE.match(line.strip()) for line in lines)
    has_directive = any(
        _REPLACE_RE.match(line.strip()) or _REMOVE_RE.match(line.strip()) for line in lines
    )
    has_include = any(line.strip().startswith("#include") for line in lines)
    has_full_skill = any(_SKILL_DECL_RE.match(line.strip()) for line in lines)
    if (
        not force_patch
        and not has_directive
        and not has_no_change
        and (has_include or has_full_skill)
    ):
        return None

    additions: list[str] = []
    removals: set[str] = set()
    replacements: dict[str, str] = {}
    replace_quotes: dict[str, list[str]] = {}
    pending_quotes: list[str] = []

    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        if _NO_CHANGE_RE.match(stripped):
            index += 1
            continue

        if stripped.startswith(_CITATION):
            pending_quotes.append(stripped)
            index += 1
            continue

        replace = _REPLACE_RE.match(stripped)
        if replace:
            old_fact = replace.group(1).strip()
            index += 1
            while index < len(lines) and not lines[index].strip():
                index += 1
            if index < len(lines) and _looks_like_fact(lines[index]):
                replacements[old_fact] = lines[index].strip()
                if pending_quotes:
                    replace_quotes[old_fact] = list(pending_quotes)
                    pending_quotes = []
                index += 1
            else:
                removals.add(old_fact)
                pending_quotes = []
            continue

        remove = _REMOVE_RE.match(stripped)
        if remove:
            removals.add(remove.group(1).strip())
            pending_quotes = []
            index += 1
            continue

        if _is_legal_dl_line(line) and _looks_like_fact(line):
            if pending_quotes:
                additions.extend(pending_quotes)
                pending_quotes = []
            additions.append(stripped)
        elif stripped and not stripped.startswith("//"):
            pending_quotes = []
        index += 1

    if has_no_change and not has_directive and not additions:
        return {
            "add": [],
            "remove": set(),
            "replace": {},
            "replace_quotes": {},
            "no_change": True,
        }
    if not has_directive and not additions:
        return None
    return {
        "add": additions,
        "remove": removals,
        "replace": replacements,
        "replace_quotes": replace_quotes,
        "no_change": False,
    }


def apply_incremental_patch(source: str, diff: dict[str, Any]) -> str:
    """Apply add/remove/replace operations to a full Datalog source."""

    patched, _unmatched = apply_incremental_patch_with_report(source, diff)
    return patched


def apply_incremental_patch_with_report(
    source: str, diff: dict[str, Any]
) -> tuple[str, dict[str, list[str]]]:
    """Apply a diff while preserving ``// Related text:`` quote groups cleanly.

    Lazy quote-group emission ensures that removing one fact from a multi-fact
    group preserves the shared ``// Related text:`` citation for remaining
    facts, while removing all facts in a group drops the orphaned citation.
    """

    if diff.get("no_change"):
        return source.rstrip() + "\n", {"remove": [], "replace": []}

    removals: set[str] = set(diff.get("remove", set()))
    replacements: dict[str, str] = dict(diff.get("replace", {}))
    replace_quotes: dict[str, list[str]] = dict(diff.get("replace_quotes", {}))
    result: list[str] = []

    group_quotes: list[str] = []
    group_emitted = False

    def flush_group_quotes() -> None:
        nonlocal group_emitted
        if group_quotes and not group_emitted:
            result.extend(group_quotes)
            group_emitted = True

    for line in source.splitlines():
        if not _is_legal_dl_line(line):
            continue
        stripped = line.strip()
        if stripped.startswith(_CITATION):
            if group_quotes and group_emitted:
                group_quotes = []
                group_emitted = False
            elif group_quotes and not group_emitted:
                # Consecutive // Related text: lines before any fact accumulate.
                pass
            group_quotes.append(line)
            continue
        if stripped.startswith(("#include", "// ===", "// ---")):
            group_quotes = []
            group_emitted = False
            result.append(line)
            continue
        if not stripped or stripped.startswith("//"):
            if not group_quotes or group_emitted:
                result.append(line)
            continue
        if stripped in removals:
            removals.discard(stripped)
            continue
        if stripped in replacements:
            new_fact = str(replacements.pop(stripped))
            fresh_quotes = replace_quotes.pop(stripped, None)
            if fresh_quotes:
                result.extend(fresh_quotes)
            else:
                flush_group_quotes()
            result.append(new_fact)
            continue
        flush_group_quotes()
        result.append(line)

    existing_facts = {
        line.strip() for line in result if line.strip() and not line.strip().startswith("//")
    }
    raw_additions = [str(line).strip() for line in diff.get("add", []) if str(line).strip()]
    filtered_additions: list[str] = []
    pending_add_quotes: list[str] = []
    for item in raw_additions:
        if item.startswith(_CITATION):
            pending_add_quotes.append(item)
            continue
        if item not in existing_facts:
            if pending_add_quotes:
                filtered_additions.extend(pending_add_quotes)
                pending_add_quotes = []
            filtered_additions.append(item)
            existing_facts.add(item)
        else:
            pending_add_quotes = []

    if filtered_additions:
        if result and result[-1].strip():
            result.append("")
        result.extend(filtered_additions)

    unmatched = {
        "remove": sorted(removals),
        "replace": sorted(replacements.keys()),
    }
    return "\n".join(result).rstrip() + "\n", unmatched


def _is_legal_dl_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped.startswith("//"):
        return True
    if stripped.startswith("#"):
        return bool(
            re.match(
                r"^#\s*(include|define|undef|ifdef|ifndef|endif|else|elif)\b",
                stripped,
            )
        )
    return _looks_like_fact(stripped)


def _looks_like_fact(line: str) -> bool:
    stripped = line.strip()
    if not stripped.endswith("."):
        return False
    if not _RELATION_RE.match(stripped):
        return False
    body = stripped[:-1].rstrip()
    if not body.endswith(")"):
        return False
    open_idx = body.find("(")
    inner = body[open_idx + 1 : -1]
    paren_depth = 0
    in_quote = False
    escaped = False
    for ch in inner:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote:
            escaped = True
            continue
        if ch == '"':
            in_quote = not in_quote
            continue
        if in_quote:
            continue
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
            if paren_depth < 0:
                return False
    return paren_depth == 0 and not in_quote
