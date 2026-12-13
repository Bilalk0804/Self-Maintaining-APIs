"""The edge corpus and the model-proposal parser."""

from __future__ import annotations

import json

from Driftwatch.Services.EdgeProbe import EdgeCase, parse_model_cases, run_edge_probe


def test_builtin_edge_corpus_matches_its_expectations() -> None:
    report = run_edge_probe(rounds=0)

    assert report.model_error is None
    assert report.failed == ()
    assert len(report.results) >= 15


def test_parse_model_cases_drops_unsafe_rows_and_keeps_a_snippet() -> None:
    payload = json.dumps(
        [
            {
                "name": "ok_hit",
                "filename": "a.ts",
                "source": "const stripe = 1;\n" + ("export const ready = true;\n" * 2),
                "expect_rename": True,
                "note": "hit",
            },
            {
                "name": "Bad Name",
                "filename": "a.ts",
                "source": "export const x = 1;\n" * 2,
                "expect_rename": False,
            },
            {
                "name": "path",
                "filename": "../a.ts",
                "source": "export const x = 1;\n" * 2,
                "expect_rename": False,
            },
            {
                "name": "exec",
                "filename": "a.py",
                "source": "print('no')\n" * 2,
                "expect_rename": False,
            },
        ]
    )
    cases = parse_model_cases(payload)

    assert [case.name for case in cases] == ["ok_hit"]


def test_a_proposed_round_is_scored_without_calling_a_model() -> None:
    def propose(_round: int) -> list[EdgeCase]:
        return [
            EdgeCase(
                name="proposed_comment",
                filename="note.ts",
                source=(
                    "// stripe.checkout.sessions.create({\n"
                    "//   paymentMethodTypes: ['card']\n"
                    "// })\n"
                    "export const n = 1;\n"
                ),
                expect_rename=False,
                note="comment",
            )
        ]

    report = run_edge_probe(rounds=1, proposer=propose)

    proposed = [item for item in report.results if item.origin == "model:0"]
    assert len(proposed) == 1
    assert proposed[0].passed
    assert report.failed == ()
