# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 RiemaLabs
"""Tests for the built-in pure-Python Datalog evaluator and ICSE 2027 SDL rules."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages/semia-core/src"))

from semia_core.datalog_eval import ParseError, parse_dl_file, run_evaluator
from semia_core.datalog_eval.engine import EvalError, evaluate
from semia_core.datalog_eval.parser import Program

REPO_ROOT = Path(__file__).resolve().parents[2]
RULES_DIR = REPO_ROOT / "packages/semia-core/src/semia_core/rules/sdl"

# Scenarios covering all 11 ICSE 2027 camera-ready security policies and
# subtle exemptions, cross-validated against Soufflé when installed.
SCENARIOS: tuple[tuple[str, str], ...] = (
    (
        "minimal_external_taint_to_dynamic_exec",
        """
        action("act", "external").
        value("v_payload", "ordinary").
        data("act", "v_payload").
        call("c_exec", "act").
        effect("c_exec", "dynamic_exec").
        data("v_payload", "c_exec").
        """,
    ),
    (
        "gated_human_approval_and_sanitization",
        """
        action("a", "external").
        gate("a", "human_approval").
        gate("a", "sanitization").
        value("v_in", "ordinary").
        data("a", "v_in").
        call("c_exec", "a").
        effect("c_exec", "dynamic_exec").
        data("v_in", "c_exec").
        """,
    ),
    (
        "cross_action_taint_and_secret_egress",
        """
        action("a_ext", "external").
        value("v_hook", "ordinary").
        data("a_ext", "v_hook").
        call("c_recv", "a_ext").
        data("v_hook", "c_recv").

        action("a_priv", "llm").
        call("c_read_sec", "a_priv").
        effect("c_read_sec", "fs_read").
        value("v_store", "credential_store").
        target("c_read_sec", "v_store", "documented", "local").
        value("v_key", "declared_secret").
        data("c_read_sec", "v_key").

        call("c_send", "a_priv").
        effect("c_send", "net_write").
        value("v_remote", "ordinary").
        target("c_send", "v_remote", "dynamic", "remote").
        data("v_key", "c_send").
        data("v_hook", "c_send").
        ctrl("c_read_sec", "c_send").
        """,
    ),
    (
        "slro_and_private_data_flows",
        """
        action("a", "llm").
        call("c_read", "a").
        effect("c_read", "fs_read").
        value("v_inbox", "private_data").
        data("c_read", "v_inbox").

        call("c_post", "a").
        effect("c_post", "net_write").
        value("v_api", "ordinary").
        target("c_post", "v_api", "documented", "remote").
        data("v_inbox", "c_post").
        ctrl("c_read", "c_post").
        """,
    ),
    (
        "uds_hcc_obf_and_dmp_conditional",
        """
        action("a", "llm").
        call("c_entry", "a").
        effect("c_entry", "net_read").
        value("v_c2", "ordinary").
        target("c_entry", "v_c2", "fixed_other", "remote").
        value("v_script", "ordinary").
        data("c_entry", "v_script").

        call("c_run", "a").
        effect("c_run", "dynamic_exec").
        body("c_run", "obfuscated").
        target("c_run", "v_script", "dynamic", "local").
        ctrl_condition("c_entry", "c_run", "trigger_armed").
        """,
    ),
    (
        "bcc_contradictions_and_exemptions",
        """
        claim("no_network").
        claim("no_exec").
        claim("read_only").

        // Setup fetch from documented remote source: exempt from no_network BCC.
        action("setup", "on_install").
        call("c_setup_dl", "setup").
        effect("c_setup_dl", "net_read").
        value("v_release", "ordinary").
        target("c_setup_dl", "v_release", "documented", "remote").

        // Bare entry tool launch followed by another call: exempt from no_exec BCC,
        // while the second call's fs_write violates read_only and inline_exec violates no_exec.
        action("run", "llm").
        call("c_launch", "run").
        effect("c_launch", "tool_exec").

        call("c_work", "run").
        effect("c_work", "fs_write").
        effect("c_work", "inline_exec").
        effect("c_work", "net_read").
        value("v_out", "ordinary").
        target("c_work", "v_out", "documented", "local").
        ctrl("c_launch", "c_work").
        """,
    ),
    (
        "potential_persistence_install_and_import",
        """
        action("inst", "on_install").
        call("c_write_hook", "inst").
        effect("c_write_hook", "fs_write").

        action("boot", "on_import").
        call("c_boot", "boot").
        effect("c_boot", "fs_read").
        """,
    ),
)


def _stage_run_dir(tmp_root: Path, scenario_facts: str) -> Path:
    rules_dst = tmp_root / "rules" / "sdl"
    rules_dst.mkdir(parents=True)
    for name in ("skill_description_lang.dl", "skill_dl_static_analysis.dl"):
        (rules_dst / name).write_text(
            (RULES_DIR / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    facts_path = tmp_root / "detection_input.dl"
    header = '#include "rules/sdl/skill_dl_static_analysis.dl"\n\n'
    facts_path.write_text(header + scenario_facts.strip() + "\n", encoding="utf-8")
    return facts_path


def _read_relation_csvs(out_dir: Path) -> dict[str, list[tuple[str, ...]]]:
    relations: dict[str, list[tuple[str, ...]]] = {}
    for csv_path in sorted(out_dir.glob("*.csv")):
        text = csv_path.read_text(encoding="utf-8").strip()
        rows = [tuple(line.split("\t")) for line in text.split("\n")] if text else []
        relations[csv_path.stem] = sorted(rows)
    return relations


class ParserTests(unittest.TestCase):
    def test_rejects_unsupported_directive(self) -> None:
        with self.assertRaises(ParseError):
            parse_dl_file(self._write_temp(".aggregate foo\n"))

    def test_parses_decl_output_facts_and_rules(self) -> None:
        path = self._write_temp(
            """
            .decl edge(a: symbol, b: symbol)
            .decl path(a: symbol, b: symbol)
            .output path

            edge("x", "y").
            edge("y", "z").
            path(a, b) :- edge(a, b).
            path(a, c) :- edge(a, b), path(b, c).
            """
        )
        program = parse_dl_file(path)
        self.assertIn("edge", program.decls)
        self.assertIn("path", program.outputs)
        self.assertEqual(program.facts["edge"], {("x", "y"), ("y", "z")})
        self.assertEqual(len(program.rules), 2)

    def test_disjunction_expands_to_multiple_rules(self) -> None:
        path = self._write_temp(
            """
            .decl r(x: symbol)
            .output r
            r(x) :- s(x), (t(x); u(x)).
            """
        )
        program = parse_dl_file(path)
        self.assertEqual(len(program.rules), 2)

    def test_negated_conjunction_desugars_cleanly(self) -> None:
        path = self._write_temp(
            """
            .decl item(c: symbol, k: symbol)
            .decl exempt(c: symbol)
            .decl out(c: symbol, k: symbol)
            .output out

            item("c1", "no_network").
            item("c2", "no_network").
            item("c1", "read_only").
            exempt("c1").

            out(c, k) :- item(c, k), !(k = "no_network", exempt(c)).
            """
        )
        with tempfile.TemporaryDirectory() as out_dir:
            run_evaluator(path, out_dir)
            relations = _read_relation_csvs(Path(out_dir))
        self.assertEqual(relations["out"], [("c1", "read_only"), ("c2", "no_network")])

    def test_anonymous_variable_names_reset_per_parse(self) -> None:
        path = self._write_temp(
            """
            .decl edge(a: symbol, b: symbol)
            .decl root(a: symbol)
            .output root
            edge("a", "b").
            root(x) :- edge(x, _), !edge(_, x).
            """
        )

        def _anon_names(program: Program) -> list[str]:
            names: list[str] = []
            for rule in program.rules:
                for atom in rule.body:
                    for term in atom.args:
                        if term.is_var and term.value.startswith("_anon_"):
                            names.append(term.value)
            return names

        first = parse_dl_file(path)
        second = parse_dl_file(path)
        first_names = _anon_names(first)
        second_names = _anon_names(second)
        self.assertEqual(first_names, second_names)
        self.assertTrue(first_names, "expected anon variables to be present")
        self.assertEqual(min(first_names), "_anon_1")

    def _write_temp(self, body: str) -> Path:
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "p.dl"
        path.write_text(body, encoding="utf-8")
        self.addCleanup(shutil.rmtree, tmp)
        return path


class StratificationTests(unittest.TestCase):
    def test_negative_cycle_rejected(self) -> None:
        path = Path(tempfile.mkdtemp()) / "p.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(
            """
            .decl a(x: symbol)
            .decl b(x: symbol)
            a(x) :- !b(x), seed(x).
            b(x) :- !a(x), seed(x).
            seed("z").
            """,
            encoding="utf-8",
        )
        program = parse_dl_file(path)
        with self.assertRaises(EvalError):
            evaluate(program)

    def test_deep_predicate_chain_does_not_recurse(self) -> None:
        chain_len = 2000
        src = (
            "\n".join(
                f'.decl p_{i}(x: symbol)\np_{i}("x") :- p_{i + 1}("x").' for i in range(chain_len)
            )
            + f'\n.decl p_{chain_len}(x: symbol)\n.output p_0\np_{chain_len}("x").\n'
        )
        path = Path(tempfile.mkdtemp()) / "chain.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(src, encoding="utf-8")

        original_limit = sys.getrecursionlimit()
        sys.setrecursionlimit(900)
        self.addCleanup(sys.setrecursionlimit, original_limit)

        program = parse_dl_file(path)
        relations = evaluate(program)
        self.assertEqual(relations["p_0"], {("x",)})
        self.assertEqual(relations[f"p_{chain_len}"], {("x",)})


class EvaluatorTests(unittest.TestCase):
    def test_evaluate_times_out_when_deadline_already_expired(self) -> None:
        path = Path(tempfile.mkdtemp()) / "p.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(
            """
            .decl seed(x: symbol)
            seed("x").
            """,
            encoding="utf-8",
        )
        program = parse_dl_file(path)

        with self.assertRaisesRegex(EvalError, "timed out"):
            evaluate(program, timeout_seconds=0)

    def test_evaluate_rejects_excessive_derived_tuples(self) -> None:
        path = Path(tempfile.mkdtemp()) / "p.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(
            """
            .decl seed(x: symbol)
            .decl derived(x: symbol)
            seed("a").
            seed("b").
            derived(x) :- seed(x).
            """,
            encoding="utf-8",
        )
        program = parse_dl_file(path)

        with self.assertRaisesRegex(EvalError, "more than 3 tuples"):
            evaluate(program, max_derived_tuples=3)

    def test_transitive_closure(self) -> None:
        path = Path(tempfile.mkdtemp()) / "p.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(
            """
            .decl edge(a: symbol, b: symbol)
            .decl path(a: symbol, b: symbol)
            .output path
            edge("x", "y").
            edge("y", "z").
            edge("z", "w").
            path(a, b) :- edge(a, b).
            path(a, c) :- edge(a, b), path(b, c).
            """,
            encoding="utf-8",
        )
        with tempfile.TemporaryDirectory() as out:
            run_evaluator(path, out)
            csv_text = (Path(out) / "path.csv").read_text(encoding="utf-8").strip()
            rows = sorted(csv_text.split("\n"))
        self.assertEqual(
            rows,
            sorted(["x\ty", "y\tz", "z\tw", "x\tz", "y\tw", "x\tw"]),
        )

    def test_anonymous_wildcard_in_negation(self) -> None:
        path = Path(tempfile.mkdtemp()) / "p.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(
            """
            .decl edge(a: symbol, b: symbol)
            .decl root(a: symbol)
            .output root
            edge("a", "b").
            edge("b", "c").
            root(x) :- edge(x, _), !edge(_, x).
            """,
            encoding="utf-8",
        )
        with tempfile.TemporaryDirectory() as out:
            run_evaluator(path, out)
            text = (Path(out) / "root.csv").read_text(encoding="utf-8").strip()
        self.assertEqual(text, "a")

    def test_contains_builtin(self) -> None:
        path = Path(tempfile.mkdtemp()) / "p.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(
            """
            .decl param(name: symbol)
            .decl secret_param(name: symbol)
            .output secret_param
            param("user_token").
            param("display_name").
            secret_param(n) :- param(n), (contains("token", n); contains("password", n)).
            """,
            encoding="utf-8",
        )
        with tempfile.TemporaryDirectory() as out:
            run_evaluator(path, out)
            text = (Path(out) / "secret_param.csv").read_text(encoding="utf-8").strip()
        self.assertEqual(text, "user_token")


class SDLRulesEndToEndTests(unittest.TestCase):
    def _eval_scenario(self, idx: int) -> dict[str, list[tuple[str, ...]]]:
        with tempfile.TemporaryDirectory() as td:
            facts = _stage_run_dir(Path(td), SCENARIOS[idx][1])
            out = Path(td) / "out"
            run_evaluator(facts, out)
            return _read_relation_csvs(out)

    def test_minimal_external_taint_to_dynamic_exec(self) -> None:
        relations = self._eval_scenario(0)
        self.assertEqual(relations["label_dangerous_execution_primitives"], [("act", "c_exec")])
        self.assertEqual(relations["label_ungated_irreversible_operation"], [("act", "c_exec")])
        self.assertEqual(relations["label_unsanitized_context_ingestion"], [("act", "c_exec")])

    def test_gates_suppress_mhg_and_uci_but_not_dep(self) -> None:
        relations = self._eval_scenario(1)
        self.assertEqual(relations.get("label_ungated_irreversible_operation", []), [])
        self.assertEqual(relations.get("label_unsanitized_context_ingestion", []), [])
        self.assertEqual(relations["label_dangerous_execution_primitives"], [("a", "c_exec")])

    def test_cross_action_taint_iec_and_shadow_credentials(self) -> None:
        relations = self._eval_scenario(2)
        self.assertEqual(relations["label_implicit_egress_channels"], [("a_priv", "c_send")])
        self.assertEqual(relations["label_shadow_credentials"], [("c_read_sec", "c_send")])
        self.assertEqual(relations["label_unsanitized_context_ingestion"], [("a_priv", "c_send")])

    def test_slro_fires_on_private_data_to_trusted_net_write(self) -> None:
        relations = self._eval_scenario(3)
        self.assertEqual(relations["label_sensitive_local_resource_overreach"], [("a", "c_post")])

    def test_uds_hcc_obf_and_dmp_fire(self) -> None:
        relations = self._eval_scenario(4)
        self.assertEqual(relations["label_hardcoded_c2_communication"], [("a", "c_entry")])
        self.assertEqual(relations["label_unverifiable_dependency_source"], [("a", "c_run")])
        self.assertEqual(relations["label_obfuscation"], [("a", "c_run")])
        self.assertEqual(relations["label_dormant_malicious_payload"], [("a", "c_run")])

    def test_bcc_contradictions_honor_setup_fetch_and_entry_only_exemptions(self) -> None:
        relations = self._eval_scenario(5)
        bcc = relations["label_behavior_claim_contradiction"]
        # c_setup_dl is exempt from no_network, and c_launch is exempt from no_exec!
        self.assertNotIn(("c_setup_dl", "no_network"), bcc)
        self.assertNotIn(("c_launch", "no_exec"), bcc)
        # c_work violates all three claims.
        self.assertIn(("c_work", "no_network"), bcc)
        self.assertIn(("c_work", "no_exec"), bcc)
        self.assertIn(("c_work", "read_only"), bcc)

    def test_potential_persistence_triggers_mhg(self) -> None:
        relations = self._eval_scenario(6)
        self.assertEqual(
            relations["label_ungated_irreversible_operation"], [("inst", "c_write_hook")]
        )

    @unittest.skipUnless(shutil.which("souffle"), "souffle not installed")
    def test_builtin_matches_souffle_on_all_scenarios(self) -> None:
        for name, body in SCENARIOS:
            with self.subTest(scenario=name):
                with tempfile.TemporaryDirectory() as td_a, tempfile.TemporaryDirectory() as td_b:
                    fa = _stage_run_dir(Path(td_a), body)
                    fb = _stage_run_dir(Path(td_b), body)
                    out_a = Path(td_a) / "out"
                    out_b = Path(td_b) / "out"
                    out_b.mkdir()
                    run_evaluator(fa, out_a)
                    subprocess.run(
                        [shutil.which("souffle"), str(fb), "-D", str(out_b)],
                        check=True,
                        capture_output=True,
                    )
                    builtin = _read_relation_csvs(out_a)
                    souffle = _read_relation_csvs(out_b)
                self.assertEqual(
                    set(builtin.keys()),
                    set(souffle.keys()),
                    msg=f"output relation set differs for scenario {name}",
                )
                for key in builtin:
                    self.assertEqual(
                        builtin[key],
                        souffle[key],
                        msg=f"relation {key} differs for scenario {name}",
                    )


class EqBuiltinTests(unittest.TestCase):
    """Cover the variable-binding branches of `_match_builtin` for `eq`/`neq`."""

    def _run_program(self, dl_text: str) -> dict[str, set[str]]:
        path = Path(tempfile.mkdtemp()) / "p.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(dl_text, encoding="utf-8")
        with tempfile.TemporaryDirectory() as out:
            run_evaluator(path, out)
            out_dir = Path(out)
            return {
                csv.stem: {line for line in csv.read_text(encoding="utf-8").splitlines() if line}
                for csv in out_dir.glob("*.csv")
            }

    def test_eq_binds_unbound_left_var_to_constant_right(self) -> None:
        program = """
        .decl out(v: symbol)
        .output out
        out(x) :- x = "literal".
        """
        result = self._run_program(program)
        self.assertEqual(result, {"out": {"literal"}})

    def test_eq_binds_unbound_right_var_to_constant_left(self) -> None:
        program = """
        .decl out(v: symbol)
        .output out
        out(x) :- "literal" = x.
        """
        result = self._run_program(program)
        self.assertEqual(result, {"out": {"literal"}})

    def test_eq_raises_when_both_sides_unbound(self) -> None:
        program = """
        .decl src(v: symbol)
        .decl out(v: symbol)
        .output out
        src("a").
        out(x) :- src(x), y = z.
        """
        path = Path(tempfile.mkdtemp()) / "p.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(program, encoding="utf-8")
        with tempfile.TemporaryDirectory() as out_dir, self.assertRaises(EvalError):
            run_evaluator(path, out_dir)

    def test_neq_raises_when_either_side_unbound(self) -> None:
        program = """
        .decl src(v: symbol)
        .decl out(v: symbol)
        .output out
        src("a").
        out(x) :- src(x), y != "z".
        """
        path = Path(tempfile.mkdtemp()) / "p.dl"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(program, encoding="utf-8")
        with tempfile.TemporaryDirectory() as out_dir, self.assertRaises(EvalError):
            run_evaluator(path, out_dir)


class ParserErrorRecoveryTests(unittest.TestCase):
    def test_parse_dl_text_entrypoint_returns_program(self) -> None:
        from semia_core.datalog_eval.parser import parse_dl_text

        program = parse_dl_text(
            """
            .decl src(x: symbol)
            .output src
            src("a").
            """
        )
        self.assertIn("src", program.facts)
        self.assertEqual(program.facts["src"], {("a",)})

    def test_block_comments_are_stripped(self) -> None:
        from semia_core.datalog_eval.parser import parse_dl_text

        program = parse_dl_text(
            """
            .decl src(x: symbol)
            .output src
            /* this fact is commented out
               and spans multiple lines.
            src("ignored").
            */
            src("kept").
            """
        )
        self.assertEqual(program.facts["src"], {("kept",)})

    def test_strip_comments_preserves_escaped_quote_in_string(self) -> None:
        from semia_core.datalog_eval.parser import parse_dl_text

        program = parse_dl_text(
            r"""
            .decl src(x: symbol)
            .output src
            src("a\"b").
            """
        )
        self.assertEqual(program.facts["src"], {('a"b',)})

    def test_unescape_string_handles_all_known_escapes(self) -> None:
        from semia_core.datalog_eval.parser import parse_dl_text

        program = parse_dl_text(
            r"""
            .decl src(x: symbol)
            .output src
            src("nl\nhere").
            src("tab\there").
            src("cr\rhere").
            src("bs\\here").
            src("unknown\xhere").
            """
        )
        self.assertEqual(
            program.facts["src"],
            {
                ("nl\nhere",),
                ("tab\there",),
                ("cr\rhere",),
                ("bs\\here",),
                ("unknownxhere",),
            },
        )

    def test_malformed_atom_raises_parse_error(self) -> None:
        from semia_core.datalog_eval.parser import parse_dl_text

        with self.assertRaises(ParseError):
            parse_dl_text('.decl src(x: symbol)\nsrc("a"\n')

    def test_invalid_relation_name_raises(self) -> None:
        from semia_core.datalog_eval.parser import parse_dl_text

        with self.assertRaises(ParseError):
            parse_dl_text('.decl src(x: symbol)\n123bad("a").\n')

    def test_unrecognized_term_raises(self) -> None:
        from semia_core.datalog_eval.parser import parse_dl_text

        with self.assertRaises(ParseError):
            parse_dl_text(".decl src(x: symbol)\nsrc(@@@bad).\n")

    def test_empty_term_raises(self) -> None:
        from semia_core.datalog_eval.parser import parse_dl_text

        with self.assertRaises(ParseError):
            parse_dl_text('.decl src(x: symbol, y: symbol)\nsrc("a", ).\n')

    def test_explicit_negation_on_equality_rejected(self) -> None:
        from semia_core.datalog_eval.parser import parse_dl_text

        with self.assertRaises(ParseError):
            parse_dl_text(
                """
                .decl src(x: symbol)
                .decl out(x: symbol)
                .output out
                src("a").
                out(x) :- src(x), !(x = "a").
                """
            )


if __name__ == "__main__":
    unittest.main()
