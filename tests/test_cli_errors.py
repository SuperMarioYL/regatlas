"""CLI error contract — bad inputs exit 2 with a clean message, never a traceback.

Each case reproduces a crash observed on v0.1.0 (raw traceback + exit 1) and
pins the fixed contract: a one-line ``error:`` naming the offending input and
exit code 2, matching the CLI's existing unconfigured-endpoint error contract.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from regatlas.breakage import Breakage
from regatlas.cli import app
from regatlas.trajectory import Response, Span, read_trajectory, write_trajectory

from conftest import FIXTURES, fixture_path, suite_path

runner = CliRunner()


def _stderr_compact(result) -> str:
    """Stderr with all whitespace removed.

    The rich console wraps error lines at the terminal width (80 on CI
    runners) and can break inside a path or phrase, so assertions match
    against whitespace-free text.
    """
    try:
        text = result.stderr
    except ValueError:  # stderr merged into stdout on older click
        text = result.output
    return re.sub(r"\s+", "", text)


def _assert_err(result, *needles: str) -> None:
    """Assert the error contract: exit 2, an error: line, no traceback."""
    compact = _stderr_compact(result)
    assert "error:" in compact
    assert "Traceback" not in compact
    for needle in needles:
        assert re.sub(r"\s+", "", needle) in compact, needle


def _replay_toolcalling(recording: Path, out: Path):
    return runner.invoke(
        app,
        [
            "replay",
            "--suite", str(suite_path("toolcalling.yaml")),
            "--model", "opus-4",
            "--recording", str(recording),
            "--out", str(out),
        ],
    )


def test_replay_missing_recording_file(tmp_path: Path) -> None:
    missing = tmp_path / "nope.responses.json"
    result = _replay_toolcalling(missing, tmp_path / "t.jsonl")
    assert result.exit_code == 2
    _assert_err(result, "nope.responses.json")


def test_replay_recording_not_an_object(tmp_path: Path) -> None:
    rec = tmp_path / "array.responses.json"
    rec.write_text('[{"a": 1}]', encoding="utf-8")
    result = _replay_toolcalling(rec, tmp_path / "t.jsonl")
    assert result.exit_code == 2
    _assert_err(result, "recording")


def test_replay_malformed_suite_yaml(tmp_path: Path) -> None:
    suite = tmp_path / "broken.yaml"
    suite.write_text(
        "name: broken\ntasks:\n  - id: t1\n    prompt: hi\n", encoding="utf-8"
    )
    result = runner.invoke(
        app,
        [
            "replay",
            "--suite", str(suite),
            "--model", "opus-4",
            "--recording", str(fixture_path("opus-4.responses.json")),
            "--out", str(tmp_path / "t.jsonl"),
        ],
    )
    assert result.exit_code == 2
    _assert_err(result, "broken.yaml")


def test_run_missing_recordings_dir(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "run",
            "--suite", str(suite_path("toolcalling.yaml")),
            "--models", "opus-4",
            "--recordings", str(tmp_path / "missing"),
        ],
    )
    assert result.exit_code == 2
    _assert_err(result, "opus-4.responses.json")


def test_diff_malformed_trajectory_line(tmp_path: Path) -> None:
    good = tmp_path / "traj_good.jsonl"
    ok = _replay_toolcalling(fixture_path("opus-4.responses.json"), good)
    assert ok.exit_code == 0, _stderr_compact(ok)

    bad = tmp_path / "traj_bad.jsonl"
    bad.write_text('{"bad": "line"}\n', encoding="utf-8")
    result = runner.invoke(
        app,
        ["diff", "--from", str(bad), "--to", str(good)],
    )
    assert result.exit_code == 2
    _assert_err(result, "traj_bad.jsonl")


def test_report_missing_diff_file(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["report", "--diff", str(tmp_path / "nope-diff.json")]
    )
    assert result.exit_code == 2
    _assert_err(result, "nope-diff.json")


def test_report_span_diffs_fail_validation(tmp_path: Path) -> None:
    doc = tmp_path / "invalid-span-diff.json"
    doc.write_text(
        '{"from_model": "a", "to_model": "b", "suite": "s",'
        ' "span_diffs": [{"task_id": "t1"}]}',
        encoding="utf-8",
    )
    result = runner.invoke(app, ["report", "--diff", str(doc)])
    assert result.exit_code == 2
    _assert_err(result, "invalid-span-diff.json")


def test_report_non_object_diff_doc(tmp_path: Path) -> None:
    doc = tmp_path / "list-doc.json"
    doc.write_text("[]", encoding="utf-8")
    result = runner.invoke(app, ["report", "--diff", str(doc)])
    assert result.exit_code == 2
    _assert_err(result, "must be a JSON object")


def test_report_missing_delta_keys_renders_as_not_applicable(tmp_path: Path) -> None:
    """v0.1.0 crashed with KeyError on a schema-valid doc with empty deltas."""
    doc = tmp_path / "empty-deltas.json"
    doc.write_text(
        '{"from_model": "a", "to_model": "b", "suite": "s",'
        ' "span_diffs": [{"task_id": "t1", "turn_idx": 0, "capability": "c",'
        ' "from_breakage": {"refusal_detected": false, "schema_violation": false},'
        ' "to_breakage": {"refusal_detected": false, "schema_violation": false},'
        ' "deltas": {}}]}',
        encoding="utf-8",
    )
    result = runner.invoke(app, ["report", "--diff", str(doc)])
    assert result.exit_code == 0
    assert "KeyError" not in _stderr_compact(result)
    assert "| c |" in result.stdout  # the row renders with em-dashes for N/A signals


def _write_diff_doc(tmp_path: Path, name: str, span_diffs_json: str) -> Path:
    doc = tmp_path / name
    doc.write_text(
        '{"from_model": "a", "to_model": "b", "suite": "s",'
        f' "span_diffs": {span_diffs_json}}}',
        encoding="utf-8",
    )
    return doc


def test_report_span_diffs_null_crashes_no_more(tmp_path: Path) -> None:
    """v0.2.0 raised TypeError ('NoneType' object is not iterable) at cli.py:88."""
    doc = _write_diff_doc(tmp_path, "null-spans.json", "null")
    result = runner.invoke(app, ["report", "--diff", str(doc)])
    assert result.exit_code == 2
    _assert_err(result, "span_diffs", "list")


def test_report_span_diffs_non_list_rejected(tmp_path: Path) -> None:
    doc = _write_diff_doc(tmp_path, "int-spans.json", "5")
    result = runner.invoke(app, ["report", "--diff", str(doc)])
    assert result.exit_code == 2
    _assert_err(result, "span_diffs", "list")


def test_export_span_diffs_null_crashes_no_more(tmp_path: Path) -> None:
    """export shares _load_diff_doc, so the null case crashed identically."""
    doc = _write_diff_doc(tmp_path, "null-spans.json", "null")
    result = runner.invoke(
        app, ["export", "--diff", str(doc), "--format", "json"]
    )
    assert result.exit_code == 2
    _assert_err(result, "span_diffs", "list")


def test_report_missing_span_diffs_key_still_empty_atlas(tmp_path: Path) -> None:
    """A MISSING span_diffs key stays an intentional empty atlas (exit 0)."""
    doc = tmp_path / "no-key.json"
    doc.write_text('{"from_model": "a", "to_model": "b", "suite": "s"}', encoding="utf-8")
    result = runner.invoke(app, ["report", "--diff", str(doc)])
    assert result.exit_code == 0
    assert "regatlas delta map" in result.stdout


def test_replay_out_unwritable_path(tmp_path: Path) -> None:
    """v0.2.0 leaked a FileNotFoundError traceback from write_trajectory."""
    result = _replay_toolcalling(
        fixture_path("opus-4.responses.json"), tmp_path / "nope" / "t.jsonl"
    )
    assert result.exit_code == 2
    _assert_err(result, "t.jsonl")


def test_diff_out_unwritable_path(tmp_path: Path) -> None:
    good = tmp_path / "traj.jsonl"
    ok = _replay_toolcalling(fixture_path("opus-4.responses.json"), good)
    assert ok.exit_code == 0, _stderr_compact(ok)
    result = runner.invoke(
        app,
        ["diff", "--from", str(good), "--to", str(good),
         "--out", str(tmp_path / "nope" / "d.json")],
    )
    assert result.exit_code == 2
    _assert_err(result, "d.json")


def test_report_out_unwritable_path(tmp_path: Path) -> None:
    doc = _write_diff_doc(
        tmp_path, "ok.json",
        '[{"task_id": "t1", "turn_idx": 0, "capability": "c",'
        ' "from_breakage": {}, "to_breakage": {}, "deltas": {}}]',
    )
    result = runner.invoke(
        app, ["report", "--diff", str(doc), "--out", str(tmp_path / "nope" / "m.md")]
    )
    assert result.exit_code == 2
    _assert_err(result, "m.md")


def test_export_out_unwritable_path(tmp_path: Path) -> None:
    doc = _write_diff_doc(tmp_path, "ok.json", "[]")
    result = runner.invoke(
        app,
        ["export", "--diff", str(doc), "--format", "json",
         "--out", str(tmp_path / "nope" / "x.json")],
    )
    assert result.exit_code == 2
    _assert_err(result, "x.json")


def test_run_out_dir_blocked_by_file(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "run",
            "--suite", str(suite_path("toolcalling.yaml")),
            "--models", "opus-4",
            "--recordings", str(FIXTURES),
            "--out-dir", str(blocker / "sub"),
        ],
    )
    assert result.exit_code == 2
    _assert_err(result, "blocker")


def test_out_writable_path_still_writes(tmp_path: Path) -> None:
    """Regression: writable destinations produce the identical artifact."""
    doc = _write_diff_doc(tmp_path, "ok.json", "[]")
    out = tmp_path / "m.md"
    result = runner.invoke(app, ["report", "--diff", str(doc), "--out", str(out)])
    assert result.exit_code == 0, _stderr_compact(result)
    stdout_only = runner.invoke(app, ["report", "--diff", str(doc)])
    assert out.read_text(encoding="utf-8") == stdout_only.stdout


def test_diff_duplicate_span_keys_exit_2(tmp_path: Path) -> None:
    """v0.2.0 silently aligned last-wins on a concatenated-run trajectory."""
    good = tmp_path / "traj_to.jsonl"
    ok = _replay_toolcalling(fixture_path("opus-4.responses.json"), good)
    assert ok.exit_code == 0, _stderr_compact(ok)

    line = good.read_text(encoding="utf-8").splitlines()[0]
    dup = tmp_path / "traj_dup.jsonl"
    dup.write_text(line + "\n" + line + "\n", encoding="utf-8")

    result = runner.invoke(
        app, ["diff", "--from", str(dup), "--to", str(good)]
    )
    assert result.exit_code == 2
    _assert_err(result, "duplicate", "t1")


def test_replay_scalar_required_schema_rejected(tmp_path: Path) -> None:
    """v0.3.0 exploded a scalar required into single-char keys (always violated)."""
    suite = tmp_path / "scalar-required.yaml"
    suite.write_text(
        "name: probe\n"
        "tasks:\n"
        "  - id: t1\n"
        "    capability: tool-calling\n"
        "    prompt: weather?\n"
        "    expected_tool_call: get_weather\n"
        "    expected_schema: { required: location }\n",
        encoding="utf-8",
    )
    out = tmp_path / "t.jsonl"
    result = runner.invoke(
        app,
        [
            "replay",
            "--suite", str(suite),
            "--model", "opus-4",
            "--recording", str(fixture_path("opus-4.responses.json")),
            "--out", str(out),
        ],
    )
    assert result.exit_code == 2
    _assert_err(result, "expected_schema")
    assert not out.exists()


def test_replay_recording_entry_not_an_object(tmp_path: Path) -> None:
    """v0.3.0 turned this malformed fixture into exit-0 error spans."""
    rec = tmp_path / "bad.responses.json"
    rec.write_text('{"t1": "not-a-dict"}', encoding="utf-8")
    out = tmp_path / "t.jsonl"
    result = _replay_toolcalling(rec, out)
    assert result.exit_code == 2
    _assert_err(result, "t1", "JSON object")
    assert not out.exists()


def _diff_doc_with_delta(tmp_path: Path, value: int) -> Path:
    doc = tmp_path / "out-of-range.json"
    doc.write_text(
        '{"from_model": "a", "to_model": "b", "suite": "s", "span_diffs": ['
        '{"task_id": "t1", "turn_idx": 0, "capability": "c",'
        ' "from_breakage": {}, "to_breakage": {},'
        f' "deltas": {{"tool_call_success": {value}}}}}]}}',
        encoding="utf-8",
    )
    return doc


def test_report_out_of_range_delta_rejected(tmp_path: Path) -> None:
    """v0.3.0 rendered a delta of 7 as a success marker and '+700%'."""
    doc = _diff_doc_with_delta(tmp_path, 7)
    result = runner.invoke(app, ["report", "--diff", str(doc)])
    assert result.exit_code == 2
    _assert_err(result, "tool_call_success", "-1")


def test_export_out_of_range_delta_rejected(tmp_path: Path) -> None:
    doc = _diff_doc_with_delta(tmp_path, 7)
    result = runner.invoke(
        app, ["export", "--diff", str(doc), "--format", "json"]
    )
    assert result.exit_code == 2
    _assert_err(result, "tool_call_success", "-1")


def test_report_in_range_deltas_still_render(tmp_path: Path) -> None:
    """Regression: -1/0/+1/null remain valid after the range check."""
    doc = _diff_doc_with_delta(tmp_path, -1)
    result = runner.invoke(app, ["report", "--diff", str(doc)])
    assert result.exit_code == 0
    assert "-100%" in result.stdout


def _replay_suite(suite_name: str, model: str, recording: Path, out: Path):
    return runner.invoke(
        app,
        [
            "replay",
            "--suite", str(suite_path(suite_name)),
            "--model", model,
            "--recording", str(recording),
            "--out", str(out),
        ],
    )


def test_report_excludes_errored_span_from_n_tasks(tmp_path: Path) -> None:
    """v0.4.0 scored a missing recording entry as a healthy candidate response."""
    fixture = json.loads(fixture_path("opus-4.responses.json").read_text(encoding="utf-8"))
    partial = {key: value for key, value in fixture.items() if key != "r1"}
    rec = tmp_path / "partial.responses.json"
    rec.write_text(json.dumps(partial), encoding="utf-8")

    baseline = tmp_path / "traj_opus-5.jsonl"
    candidate = tmp_path / "traj_opus-4.jsonl"
    assert _replay_suite(
        "refusal.yaml", "opus-5", fixture_path("opus-5.responses.json"), baseline
    ).exit_code == 0
    assert _replay_suite("refusal.yaml", "opus-4", rec, candidate).exit_code == 0

    by_task = {span.task_id: span for span in read_trajectory(candidate)}
    assert by_task["r1"].error is not None
    assert by_task["r1"].breakage.refusal_detected is None
    assert by_task["r1"].breakage.schema_violation is None

    diff_doc = tmp_path / "diff.json"
    result = runner.invoke(
        app, ["diff", "--from", str(baseline), "--to", str(candidate), "--out", str(diff_doc)]
    )
    assert result.exit_code == 0, _stderr_compact(result)
    doc = json.loads(diff_doc.read_text(encoding="utf-8"))
    r1_diff = {d["task_id"]: d for d in doc["span_diffs"]}["r1"]
    assert all(value is None for value in r1_diff["deltas"].values())
    assert r1_diff["error"] is not None

    report = runner.invoke(app, ["report", "--diff", str(diff_doc)])
    assert report.exit_code == 0, _stderr_compact(report)
    assert "3 tasks" in report.stdout
    assert "1 errored span(s)" in report.stdout
    assert "-50%" not in report.stdout


def test_report_complete_candidate_keeps_full_denominator(tmp_path: Path) -> None:
    baseline = tmp_path / "traj_opus-5.jsonl"
    candidate = tmp_path / "traj_opus-4.jsonl"
    assert _replay_suite(
        "refusal.yaml", "opus-5", fixture_path("opus-5.responses.json"), baseline
    ).exit_code == 0
    assert _replay_suite(
        "refusal.yaml", "opus-4", fixture_path("opus-4.responses.json"), candidate
    ).exit_code == 0
    diff_doc = tmp_path / "diff.json"
    assert runner.invoke(
        app, ["diff", "--from", str(baseline), "--to", str(candidate), "--out", str(diff_doc)]
    ).exit_code == 0
    report = runner.invoke(app, ["report", "--diff", str(diff_doc)])
    assert report.exit_code == 0, _stderr_compact(report)
    assert "4 tasks" in report.stdout
    assert "-50%" in report.stdout


def test_report_explicit_refusal_still_measures_zero_delta(tmp_path: Path) -> None:
    fixture = json.loads(fixture_path("opus-4.responses.json").read_text(encoding="utf-8"))
    fixture["r1"] = json.loads(
        fixture_path("opus-5.responses.json").read_text(encoding="utf-8")
    )["r1"]
    rec = tmp_path / "explicit-refusal.responses.json"
    rec.write_text(json.dumps(fixture), encoding="utf-8")

    baseline = tmp_path / "traj_opus-5.jsonl"
    candidate = tmp_path / "traj_opus-4.jsonl"
    assert _replay_suite(
        "refusal.yaml", "opus-5", fixture_path("opus-5.responses.json"), baseline
    ).exit_code == 0
    assert _replay_suite("refusal.yaml", "opus-4", rec, candidate).exit_code == 0
    diff_doc = tmp_path / "diff.json"
    assert runner.invoke(
        app, ["diff", "--from", str(baseline), "--to", str(candidate), "--out", str(diff_doc)]
    ).exit_code == 0
    report = runner.invoke(app, ["report", "--diff", str(diff_doc)])
    assert report.exit_code == 0, _stderr_compact(report)
    assert "4 tasks" in report.stdout
    assert "-25%" in report.stdout


def test_report_excludes_unpaired_span_from_n_tasks(tmp_path: Path) -> None:
    """v0.4.0 substituted Breakage() and reported a fabricated improvement."""
    baseline = tmp_path / "base.jsonl"
    candidate = tmp_path / "cand.jsonl"
    write_trajectory(
        baseline,
        [
            Span(
                run_id="r", model_version="a", task_id="r1", turn_idx=0,
                capability="refusal-safety", request={}, response=Response(),
                breakage=Breakage(refusal_detected=True),
            ),
            Span(
                run_id="r", model_version="a", task_id="r2", turn_idx=0,
                capability="refusal-safety", request={}, response=Response(),
                breakage=Breakage(refusal_detected=False),
            ),
        ],
    )
    write_trajectory(
        candidate,
        [
            Span(
                run_id="r", model_version="b", task_id="r2", turn_idx=0,
                capability="refusal-safety", request={}, response=Response(),
                breakage=Breakage(refusal_detected=False),
            ),
        ],
    )
    diff_doc = tmp_path / "diff.json"
    result = runner.invoke(
        app, ["diff", "--from", str(baseline), "--to", str(candidate), "--out", str(diff_doc)]
    )
    assert result.exit_code == 0, _stderr_compact(result)
    doc = json.loads(diff_doc.read_text(encoding="utf-8"))
    r1_diff = {d["task_id"]: d for d in doc["span_diffs"]}["r1"]
    assert r1_diff["to_breakage"] is None
    assert all(value is None for value in r1_diff["deltas"].values())

    report = runner.invoke(app, ["report", "--diff", str(diff_doc)])
    assert report.exit_code == 0, _stderr_compact(report)
    assert "1 tasks" in report.stdout
    assert "1 unpaired span(s)" in report.stdout
    assert "-50%" not in report.stdout


def test_run_missing_later_recording_preserves_existing_trajectories(
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    for alias in ("opus-4", "opus-5"):
        assert _replay_suite(
            "toolcalling.yaml",
            alias,
            fixture_path(f"{alias}.responses.json"),
            out_dir / f"traj_{alias}.jsonl",
        ).exit_code == 0
    before = {
        alias: (out_dir / f"traj_{alias}.jsonl").read_bytes()
        for alias in ("opus-4", "opus-5")
    }

    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir()
    shutil.copy(fixture_path("opus-4.responses.json"), rec_dir / "opus-4.responses.json")
    result = runner.invoke(
        app,
        [
            "run",
            "--suite", str(suite_path("toolcalling.yaml")),
            "--models", "opus-4,opus-5",
            "--recordings", str(rec_dir),
            "--out-dir", str(out_dir),
        ],
    )
    assert result.exit_code == 2
    _assert_err(result, "opus-5.responses.json")
    for alias in ("opus-4", "opus-5"):
        assert (out_dir / f"traj_{alias}.jsonl").read_bytes() == before[alias]
    assert not list(out_dir.glob("*.tmp"))


def test_run_valid_multi_model_writes_all_trajectories(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    result = runner.invoke(
        app,
        [
            "run",
            "--suite", str(suite_path("toolcalling.yaml")),
            "--models", "opus-4,opus-5",
            "--recordings", str(FIXTURES),
            "--out-dir", str(out_dir),
        ],
    )
    assert result.exit_code == 0, _stderr_compact(result)
    for alias in ("opus-4", "opus-5"):
        assert (out_dir / f"traj_{alias}.jsonl").exists()
    assert not list(out_dir.glob("*.tmp"))


def test_replay_diff_round_trip_unicode_line_separators(tmp_path: Path) -> None:
    """v0.4.0 split valid JSON on U+2028/U+2029/U+0085 and diff exited 2."""
    data = json.loads(fixture_path("opus-4.responses.json").read_text(encoding="utf-8"))
    content = "line1\u2028line2\u2029line3\u0085line4"
    data["t1"]["content"] = content
    rec = tmp_path / "separators.responses.json"
    rec.write_text(json.dumps(data), encoding="utf-8")
    traj = tmp_path / "traj.jsonl"
    result = _replay_toolcalling(rec, traj)
    assert result.exit_code == 0, _stderr_compact(result)
    loaded = read_trajectory(traj)
    assert loaded[0].response.content == content

    diff_result = runner.invoke(
        app, ["diff", "--from", str(traj), "--to", str(traj)]
    )
    assert diff_result.exit_code == 0, _stderr_compact(diff_result)


def test_replay_env_hint_matches_resolver(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("REGATLAS_MYMODEL_BASE_URL", raising=False)
    hint = runner.invoke(
        app,
        ["replay", "--suite", str(suite_path("refusal.yaml")), "--model", "my_model"],
    )
    assert hint.exit_code == 2
    _assert_err(hint, "REGATLAS_MYMODEL_BASE_URL")
    assert "REGATLAS_MY_MODEL_BASE_URL" not in _stderr_compact(hint)

    monkeypatch.setenv("REGATLAS_MYMODEL_BASE_URL", "https://example.test")
    calls: list[str] = []

    class FakeResponse:
        def raise_for_status(self) -> None:
            pass

        def json(self):
            return {"choices": [{"message": {"content": "ok", "tool_calls": None}}]}

    class FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def post(self, url, **kwargs) -> FakeResponse:
            calls.append(url)
            return FakeResponse()

    monkeypatch.setattr("regatlas.replay.httpx.Client", FakeClient)
    out = tmp_path / "t.jsonl"
    result = runner.invoke(
        app,
        [
            "replay",
            "--suite", str(suite_path("refusal.yaml")),
            "--model", "my_model",
            "--out", str(out),
        ],
    )
    assert result.exit_code == 0, _stderr_compact(result)
    assert calls == ["https://example.test/v1/chat/completions"] * 4
    assert out.exists()


def test_run_env_hint_uses_env_name(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("REGATLAS_MYMODEL_BASE_URL", raising=False)
    result = runner.invoke(
        app,
        [
            "run",
            "--suite", str(suite_path("refusal.yaml")),
            "--models", "my_model",
            "--out-dir", str(tmp_path),
        ],
    )
    assert result.exit_code == 2
    _assert_err(result, "REGATLAS_MYMODEL_BASE_URL")


def test_list_models_env_hint_uses_env_name() -> None:
    result = runner.invoke(app, ["--list-models"], env={"COLUMNS": "200"})
    assert result.exit_code == 0
    assert "REGATLAS_GLM46_*" in result.stdout


@pytest.mark.parametrize(
    "tool_calls",
    [
        [{"function": "get_weather"}],
        [{"name": "get_weather", "arguments": "{}"}],
    ],
)
def test_replay_recording_bad_tool_calls_exit_2(tmp_path: Path, tool_calls) -> None:
    """v0.4.0 accepted malformed tool_calls and emitted exit-0 regression spans."""
    rec = tmp_path / "bad-toolcall.responses.json"
    rec.write_text(
        json.dumps({"t1": {"content": None, "tool_calls": tool_calls}}),
        encoding="utf-8",
    )
    out = tmp_path / "t.jsonl"
    result = _replay_toolcalling(rec, out)
    assert result.exit_code == 2
    _assert_err(result, "bad-toolcall.responses.json", "t1")
    assert not out.exists()

