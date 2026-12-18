"""The harness must pass on a correct server and must catch a broken one."""

import re

import pytest

from wikipulse_evals.graders import expected_values, grade_field
from wikipulse_evals.runner import RunConfig, run_evals
from wikipulse_evals.suite import Expect, extract


def test_extract_paths():
    data = {"pages": [{"title": "A", "n": 2}, {"title": "B", "n": 2}, {"title": "C", "n": 1}]}
    assert extract(data, "pages[0].title") == "A"
    assert extract(data, "pages[:2].title") == ["A", "B"]
    assert extract(data, "pages[9].title") is None
    assert extract({"summary": None}, "summary.edits") is None


def test_tie_aware_grading_accepts_any_tied_leader():
    ref = {"pages": [{"title": "A", "n": 2}, {"title": "B", "n": 2}, {"title": "C", "n": 1}]}
    exp = Expect(ref="r", path="pages[0].title", ties_on="n")
    value, accepted = expected_values(exp, ref)
    assert grade_field(exp, "b", value, accepted)[0]
    assert not grade_field(exp, "C", value, accepted)[0]


@pytest.mark.parametrize("target", ["inproc", "stdio"])
async def test_full_run_passes(fixture_path, tmp_path, target):
    res = await run_evals(RunConfig(suite="evals/suite.yaml", fixture=fixture_path, target=target, out=str(tmp_path)))
    assert res["gates"] == {"contract": True, "tools": True}
    assert res["agent"]["summary"]["mcp"]["pass_rate"] == 1.0
    assert (tmp_path / res["run_id"] / "report.md").exists()


async def test_harness_catches_regressions(fixture_path, tmp_path, monkeypatch):
    """Mutation test: a subtly wrong revert detector must fail the tool layer."""
    import wikipulse_mcp.events as events

    monkeypatch.setattr(events, "REVERT_RE", re.compile(r"\brevert\b", re.I))
    res = await run_evals(
        RunConfig(suite="evals/suite.yaml", fixture=fixture_path, target="inproc", layers=["tools"], out=str(tmp_path))
    )
    failed = {t["id"] for t in res["tools"] if not t["pass"]}
    assert "edit_wars_all_20m" in failed


def test_exact_grading_keeps_booleans_and_numbers_apart():
    from wikipulse_evals.suite import Expect

    exp = Expect(ref="page", path="found")
    assert grade_field(exp, False, False, [False])[0]
    assert not grade_field(exp, 0, False, [False])[0]
    assert not grade_field(exp, 1, True, [True])[0]
