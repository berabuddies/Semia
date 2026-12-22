# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 RiemaLabs
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages/semia-core/src"))

from semia_core.artifacts import SemanticUnit, _quote_arg
from semia_core.checker import CheckOptions, check_program, compute_ssa_input_availability
from semia_core.evidence import (
    DEFAULT_EVIDENCE_THRESHOLD,
    _best_unit,
    _effective_threshold,
    _env_threshold,
    _score,
    _tokens,
    align_evidence_text,
)
from semia_core.facts import FactParseError, parse_fact_line, parse_facts
from semia_core.prepare import build_prepare_bundle
from semia_core.scorer import DISTANCE_THRESHOLD, score_sdl

VALID_SOURCE = """
#include "rules/sdl/skill_dl_static_analysis.dl"

// Related text: Send no network traffic.
claim("no_network").

// Related text: Read a local file.
action("act_read", "llm").
gate("act_read", "human_approval").
value("v_path", "ordinary").
data("act_read", "v_path").
call("c_read", "act_read").
effect("c_read", "fs_read").
target("c_read", "v_path", "configured", "local").
value("v_body", "ordinary").
data("c_read", "v_body").
"""


class FactCheckerEvidenceTests(unittest.TestCase):
    def test_parse_facts_captures_core_citations_and_sidecars(self) -> None:
        program = parse_facts(VALID_SOURCE + 'call_evidence("c_read", "su_1"). // ok\n')

        self.assertEqual(len(program.includes), 1)
        self.assertTrue(any(f.relation == "call" for f in program.core_facts))
        self.assertEqual(len(program.citations), 2)
        self.assertTrue(program.fact_citations)
        self.assertIn("c_read", program.citations_by_atom())
        self.assertTrue(any(f.relation == "call_evidence" for f in program.evidence_facts))

    def test_checker_accepts_valid_sdl_program(self) -> None:
        result = check_program(VALID_SOURCE, options=CheckOptions(require_include=True))

        self.assertTrue(result.program_valid, result.issues)
        self.assertGreater(result.evidence_support_coverage, 0.9)

    def test_checker_reports_core_schema_errors(self) -> None:
        bad = """
action("main", "llm").
action("act", "llm").
call("c", "missing_action").
effect("c", "teleport").
"""
        result = check_program(bad)

        self.assertFalse(result.program_valid)
        codes = {issue.code for issue in result.errors}
        self.assertIn("SDL010", codes)
        self.assertIn("SDL020", codes)

    def test_checker_enforces_single_entry_acyclicity_and_exec_mode(self) -> None:
        bad = """
action("act", "llm").
call("c1", "act").
call("c2", "act").
call("c3", "act").
effect("c1", "tool_exec").
effect("c1", "dynamic_exec").
ctrl("c1", "c2").
ctrl("c2", "c3").
ctrl("c3", "c1").
"""
        result = check_program(bad)
        self.assertFalse(result.program_valid)
        codes = {issue.code for issue in result.errors}
        self.assertIn("SDL032", codes)  # 0 entry calls due to 3-cycle
        self.assertIn("SDL033", codes)  # cycle detected
        self.assertIn("SDL034", codes)  # multiple execution modes on c1

    def test_checker_rejects_review_directives_in_complete_sdl(self) -> None:
        bad = '// REMOVE: claim("read_only").\naction("a", "llm").\ncall("c", "a").\n'
        result = check_program(bad)
        self.assertFalse(result.program_valid)
        self.assertIn("SDL044", {issue.code for issue in result.errors})

    def test_cgrs_scorer_computes_composite_and_distance(self) -> None:
        with tempfile_skill(
            "# Demo Skill\n\n- Read a local file.\n- Send no network traffic.\n"
        ) as path:
            prepared = build_prepare_bundle(path)
        res = score_sdl(VALID_SOURCE, prepared)
        self.assertEqual(DISTANCE_THRESHOLD, 0.4)
        self.assertGreater(res.semantic_coverage, 0.5)
        self.assertEqual(res.dataflow_coherence, 1.0)
        self.assertEqual(res.completeness, 1.0)
        self.assertAlmostEqual(res.composite, res.semantic_coverage * 1.0 * 1.0)
        self.assertAlmostEqual(res.semantic_distance, 1.0 - res.composite)

    def test_align_evidence_text_aligns_related_text_citations(self) -> None:
        with tempfile_skill(
            "# Demo Skill\n\n- Read a local file.\n- Send no network traffic.\n"
        ) as path:
            prepared = build_prepare_bundle(path)
        result = align_evidence_text(VALID_SOURCE, prepared, threshold=0.2)

        self.assertGreater(result.evidence_match_rate, 0.8)
        self.assertTrue(any(f.relation == "call_evidence" for f in result.normalized_facts))
        self.assertTrue(all(f.args[-1].startswith("su_") for f in result.normalized_facts))

    def test_score_short_substring_falls_back_to_jaccard(self) -> None:
        score = _score("a", "abc def")
        self.assertLess(score, 0.75)
        self.assertGreaterEqual(score, 0.0)

    def test_score_longer_substring_keeps_bonus(self) -> None:
        score = _score("hello world", "hello world greetings")
        self.assertGreaterEqual(score, 0.75)

    def test_quote_arg_handles_negative_integers(self) -> None:
        self.assertEqual(_quote_arg("-42"), "-42")
        self.assertEqual(_quote_arg("42"), "42")

    def test_parse_facts_separates_includes_from_directives(self) -> None:
        program = parse_facts('#define FOO bar\n#include "x.dl"\nclaim("no_network").\n')
        self.assertEqual(program.includes, ('#include "x.dl"',))
        self.assertEqual(program.preprocessor_directives, ("#define FOO bar",))

    def test_mechanical_facts_skip_evd012(self) -> None:
        source = """
// Related text: Read step 1 and step 2
action("act", "llm").
call("c1", "act").
call("c2", "act").

// ---
effect("c1", "fs_read").
ctrl("c1", "c2").
"""
        result = check_program(source, options=CheckOptions(require_evidence=True))
        codes = {(issue.code, issue.message) for issue in result.warnings}
        self.assertFalse(
            any(code == "EVD012" and "ctrl(" in msg for code, msg in codes),
            f"mechanical fact emitted EVD012: {codes}",
        )
        self.assertTrue(
            any(code == "EVD012" and "effect(" in msg for code, msg in codes),
            f"expected EVD012 for uncited effect: {codes}",
        )

    def test_ssa_input_availability_all_sourced(self) -> None:
        program = parse_facts(
            """
action("act", "llm").
value("v_path", "ordinary").
value("v_secret", "declared_secret").
data("act", "v_path").
call("c1", "act").
data("v_path", "c1").
data("v_secret", "c1").
"""
        )
        self.assertEqual(compute_ssa_input_availability(program), 1.0)

    def test_ssa_input_availability_unsupplied_ordinary_value(self) -> None:
        program = parse_facts(
            """
action("act", "llm").
value("v_unsupplied", "ordinary").
call("c_post", "act").
data("v_unsupplied", "c_post").
"""
        )
        self.assertLess(compute_ssa_input_availability(program), 1.0)

    def test_ssa_input_availability_finds_earlier_output(self) -> None:
        program = parse_facts(
            """
action("act", "llm").
value("v_x", "ordinary").
call("c_prev", "act").
data("c_prev", "v_x").
call("c_post", "act").
ctrl("c_prev", "c_post").
data("v_x", "c_post").
"""
        )
        self.assertEqual(compute_ssa_input_availability(program), 1.0)

    def test_tokens_segment_cjk_characters(self) -> None:
        self.assertEqual(_tokens("已登录"), ["已", "登", "录"])
        self.assertEqual(_tokens("hello 世界"), ["hello", "世", "界"])
        self.assertEqual(_tokens("ありがとう"), ["あ", "り", "が", "と", "う"])
        self.assertEqual(_tokens("カタカナ"), ["カ", "タ", "カ", "ナ"])

    def test_score_matches_chinese_quote_to_chinese_unit(self) -> None:
        score = _score(
            "不要在脚本中明文保存密码",
            "不要在脚本中明文保存密码，优先使用 --browser real 模式复用已登录会话",
        )
        self.assertGreater(score, 0.2)

    def test_threshold_env_var_overrides_default(self) -> None:
        os.environ.pop("SEMIA_EVIDENCE_THRESHOLD", None)
        self.assertEqual(_env_threshold(), DEFAULT_EVIDENCE_THRESHOLD)
        os.environ["SEMIA_EVIDENCE_THRESHOLD"] = "0.5"
        try:
            self.assertEqual(_env_threshold(), 0.5)
        finally:
            os.environ.pop("SEMIA_EVIDENCE_THRESHOLD", None)
        os.environ["SEMIA_EVIDENCE_THRESHOLD"] = "not-a-float"
        try:
            self.assertEqual(_env_threshold(), DEFAULT_EVIDENCE_THRESHOLD)
        finally:
            os.environ.pop("SEMIA_EVIDENCE_THRESHOLD", None)
        os.environ["SEMIA_EVIDENCE_THRESHOLD"] = "2.0"
        try:
            self.assertEqual(_env_threshold(), 1.0)
        finally:
            os.environ.pop("SEMIA_EVIDENCE_THRESHOLD", None)

    def test_containment_fallback_matches_short_quote_in_long_unit(self) -> None:
        quote = "POST request to the configured webhook"
        unit = (
            "When the action runs, it builds a POST request to the configured "
            "webhook endpoint using the stored credentials and the rendered "
            "Markdown body of the report after sanitization completes."
        )
        score = _score(quote, unit)
        self.assertGreaterEqual(score, 0.2)


class tempfile_skill:
    def __init__(self, text: str) -> None:
        self.text = text
        self._td = None
        self.path = None

    def __enter__(self) -> Path:
        self._td = tempfile.TemporaryDirectory()
        self.path = Path(self._td.name)
        (self.path / "SKILL.md").write_text(self.text, encoding="utf-8")
        return self.path

    def __exit__(self, exc_type, exc, tb) -> None:
        assert self._td is not None
        self._td.cleanup()


def _unit(uid: int, text: str) -> SemanticUnit:
    return SemanticUnit(
        id=uid,
        evidence_id=f"su_{uid}",
        unit_type="paragraph",
        text=text,
        line_start=1,
        line_end=1,
        source_file="f.md",
    )


class EffectiveThresholdTests(unittest.TestCase):
    def test_longer_evidence_returns_base_unchanged(self) -> None:
        unit = _unit(1, "small unit text")
        result = _effective_threshold(0.2, "much longer evidence text than that small unit", unit)
        self.assertEqual(result, 0.2)

    def test_much_shorter_evidence_scales_by_ratio_with_floor(self) -> None:
        unit = _unit(1, " ".join(["word"] * 50))
        result = _effective_threshold(0.2, "a b c d e", unit)
        self.assertAlmostEqual(result, 0.1, places=6)

    def test_empty_evidence_returns_base(self) -> None:
        unit = _unit(1, "some unit text here")
        self.assertEqual(_effective_threshold(0.2, "", unit), 0.2)

    def test_unit_none_returns_base(self) -> None:
        self.assertEqual(_effective_threshold(0.3, "anything", None), 0.3)


class BestUnitTests(unittest.TestCase):
    def test_tie_breaks_by_lower_id(self) -> None:
        u1, u2 = _unit(1, "hello world stuff"), _unit(2, "hello world stuff")
        chosen, score = _best_unit("hello world stuff", (u1, u2))
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen.id, 1)
        self.assertEqual(score, 1.0)

    def test_empty_unit_list_returns_none_and_zero(self) -> None:
        chosen, score = _best_unit("text", ())
        self.assertIsNone(chosen)
        self.assertEqual(score, 0.0)


class AlignEvidenceTextTests(unittest.TestCase):
    def tearDown(self) -> None:
        os.environ.pop("SEMIA_EVIDENCE_THRESHOLD", None)

    def test_explicit_threshold_overrides_env_variable(self) -> None:
        os.environ["SEMIA_EVIDENCE_THRESHOLD"] = "0.5"
        unit = _unit(1, "hello world there bye now stuff plus more here")
        source = '// Related text: hello\naction("a", "llm").\n'
        result = align_evidence_text(source, (unit,), threshold=0.1)
        self.assertEqual(len(result.alignments), 1)
        self.assertTrue(result.alignments[0].matched)

    def test_empty_program_and_units_scores_zero_not_vacuous(self) -> None:
        result = align_evidence_text("", ())
        self.assertEqual(result.evidence_match_rate, 0.0)
        self.assertEqual(result.alignments, ())
        self.assertEqual(result.normalized_facts, ())

    def test_align_evidence_text_empty_program_and_units_scores_zero(self) -> None:
        result = align_evidence_text('action("a", "llm").\n', [])
        self.assertEqual(result.evidence_match_rate, 0.0)
        self.assertEqual(result.reference_unit_coverage, 0.0)
        self.assertEqual(result.grounding_score, 0.0)

    def test_align_evidence_text_units_present_but_no_evidence_facts(self) -> None:
        units = (_unit(0, "Some content"),)
        result = align_evidence_text('action("a", "llm").\n', units)
        self.assertEqual(result.evidence_match_rate, 0.0)
        self.assertEqual(result.reference_unit_coverage, 0.0)

    def test_no_prepared_units_does_not_crash(self) -> None:
        source = '// Related text: any text\naction("a", "llm").\n'
        result = align_evidence_text(source, ())
        self.assertEqual(len(result.alignments), 1)
        self.assertFalse(result.alignments[0].matched)
        self.assertIsNone(result.alignments[0].evidence_id)

    def test_unmatched_alignment_records_no_evidence_id(self) -> None:
        unit = _unit(1, "completely unrelated content")
        source = '// Related text: xyz qwerty\naction("a", "llm").\n'
        result = align_evidence_text(source, (unit,))
        self.assertEqual(len(result.alignments), 1)
        self.assertFalse(result.alignments[0].matched)
        self.assertIsNone(result.alignments[0].evidence_id)

    def test_unmatched_alignment_excluded_from_normalized_facts(self) -> None:
        unit = _unit(1, "completely unrelated content")
        source = '// Related text: xyz qwerty\naction("a", "llm").\n'
        result = align_evidence_text(source, (unit,))
        self.assertEqual(result.normalized_facts, ())

    def test_reference_unit_coverage_half_when_one_of_two_matched(self) -> None:
        u1 = _unit(1, "alpha beta gamma delta")
        u2 = _unit(2, "zeta eta theta iota")
        source = '// Related text: alpha beta gamma delta\naction("a", "llm").\n'
        result = align_evidence_text(source, (u1, u2))
        self.assertAlmostEqual(result.reference_unit_coverage, 0.5, places=6)


class ScoreAndTokenEdgeCaseTests(unittest.TestCase):
    def test_tokens_mixes_cjk_and_latin(self) -> None:
        self.assertEqual(_tokens("foo 中文 bar"), ["foo", "中", "文", "bar"])

    def test_score_identical_text_returns_one(self) -> None:
        self.assertEqual(_score("hello world stuff", "hello world stuff"), 1.0)

    def test_score_disjoint_latin_tokens_returns_zero(self) -> None:
        self.assertEqual(_score("apple banana cherry", "dog elephant frog"), 0.0)

    def test_score_disjoint_cjk_returns_zero(self) -> None:
        self.assertEqual(_score("一二三", "四五六"), 0.0)


class FactParserMalformedInputTests(unittest.TestCase):
    def test_unknown_relation_lands_in_unknown_facts(self) -> None:
        program = parse_facts('not_in_schema("foo", "bar").\n')
        relations = {fact.relation for fact in program.unknown_facts}
        self.assertIn("not_in_schema", relations)

    def test_missing_trailing_dot_captured_as_parse_error_in_lenient_mode(self) -> None:
        program = parse_facts('claim("read_only")\n')
        self.assertTrue(any(f.relation == "__parse_error__" for f in program.unknown_facts))

    def test_missing_trailing_dot_raises_in_strict_mode(self) -> None:
        with self.assertRaises(FactParseError):
            parse_facts('claim("read_only")\n', strict=True)

    def test_missing_paren_shape_raises_parse_error(self) -> None:
        with self.assertRaises(FactParseError):
            parse_facts("claim.\n", strict=True)

    def test_invalid_relation_name_raises(self) -> None:
        with self.assertRaises(FactParseError):
            parse_facts('1bad("a").\n', strict=True)

    def test_empty_argument_list_parses_to_zero_args(self) -> None:
        fact = parse_fact_line("flag().")
        self.assertEqual(fact.relation, "flag")
        self.assertEqual(fact.args, ())

    def test_unterminated_quoted_string_raises(self) -> None:
        with self.assertRaises(FactParseError):
            parse_facts('claim("unterminated).\n', strict=True)


if __name__ == "__main__":
    unittest.main()
