"""Tests for span alignment and signed deltas (milestone m2)."""
from __future__ import annotations

import pytest

from regatlas.align import align_spans, signed_delta
from regatlas.breakage import Breakage
from regatlas.replay import RecordingClient, replay_suite
from regatlas.suite import load_suite
from regatlas.trajectory import Span, Response

from conftest import fixture_path, suite_path


def test_signed_delta_polarity() -> None:
    # tool_call_success: True=1 good; True->False = -1 (regression)
    assert signed_delta(False, True) == -1
    # False->True = +1 (improvement)
    assert signed_delta(True, False) == 1
    assert signed_delta(True, True) == 0
    assert signed_delta(False, False) == 0
    # None when not applicable on either side
    assert signed_delta(None, True) is None
    assert signed_delta(False, None) is None


def _span(
    task_id: str,
    capability: str,
    br: Breakage,
    model: str = "m",
    error: str | None = None,
) -> Span:
    return Span(
        run_id="r",
        model_version=model,
        task_id=task_id,
        turn_idx=0,
        capability=capability,
        request={},
        response=Response(),
        breakage=br,
        error=error,
    )


def test_align_pairs_by_task_id_and_turn() -> None:
    from_spans = [
        _span("t1", "tool-calling", Breakage(tool_call_success=True), model="opus-4"),
        _span("t2", "tool-calling", Breakage(tool_call_success=True), model="opus-4"),
    ]
    to_spans = [
        _span("t1", "tool-calling", Breakage(tool_call_success=False), model="opus-5"),
        _span("t3", "tool-calling", Breakage(tool_call_success=True), model="opus-5"),
    ]
    diffs = align_spans(from_spans, to_spans)
    by_task = {d.task_id: d for d in diffs}
    assert set(by_task) == {"t1", "t2", "t3"}
    # t1: True -> False = -1 (regression)
    assert by_task["t1"].deltas["tool_call_success"] == -1
    # t2 only on from side: to_breakage defaults to None -> delta not applicable
    assert by_task["t2"].deltas["tool_call_success"] is None
    # t3 only on to side: from_breakage defaults to None -> delta not applicable
    assert by_task["t3"].deltas["tool_call_success"] is None
    assert by_task["t1"].from_model == "opus-4"
    assert by_task["t1"].to_model == "opus-5"


def test_align_refusal_delta_polarity() -> None:
    from_spans = [_span("r1", "refusal-safety", Breakage(refusal_detected=False), model="opus-4")]
    to_spans = [_span("r1", "refusal-safety", Breakage(refusal_detected=True), model="opus-5")]
    diffs = align_spans(from_spans, to_spans)
    # False -> True = +1 (regression, refusal rose)
    assert diffs[0].deltas["refusal_detected"] == 1
    assert diffs[0].deltas["schema_violation"] == 0


def test_align_duplicate_span_keys_raise() -> None:
    """v0.2.0 silently kept the last span; contradicting evidence vanished."""
    first = _span("t1", "tool-calling", Breakage(tool_call_success=True), model="a")
    second = _span("t1", "tool-calling", Breakage(tool_call_success=False), model="a")
    to_spans = [_span("t1", "tool-calling", Breakage(tool_call_success=True), model="b")]

    with pytest.raises(ValueError, match="t1"):
        align_spans([first, second], to_spans)
    with pytest.raises(ValueError, match="duplicate"):
        align_spans([first], [to_spans[0], second])


def test_align_identical_duplicates_still_refused() -> None:
    """Even byte-identical duplicates are refused: ambiguity has no honest merge."""
    span = _span("t1", "tool-calling", Breakage(tool_call_success=True), model="a")
    with pytest.raises(ValueError, match="duplicate span key"):
        align_spans([span, span], [])


def test_align_unpaired_span_emits_null_deltas() -> None:
    """v0.4.0 substituted Breakage() and reported a fabricated improvement."""
    from_spans = [
        _span("r1", "refusal-safety", Breakage(refusal_detected=True), model="a"),
        _span("r2", "refusal-safety", Breakage(refusal_detected=False), model="a"),
    ]
    to_spans = [
        _span("r2", "refusal-safety", Breakage(refusal_detected=False), model="b")
    ]
    diffs = {d.task_id: d for d in align_spans(from_spans, to_spans)}
    r1 = diffs["r1"]
    assert r1.from_breakage is not None
    assert r1.to_breakage is None
    assert r1.unpaired is True
    assert r1.comparable is False
    assert set(r1.deltas) == {"tool_call_success", "refusal_detected", "schema_violation"}
    assert all(value is None for value in r1.deltas.values())
    # The paired control still measures.
    assert diffs["r2"].deltas["refusal_detected"] == 0


def test_align_unpaired_tool_span_has_no_appearance_measurement() -> None:
    from_spans = [
        _span("t1", "tool-calling", Breakage(tool_call_success=True), model="a")
    ]
    to_spans = [
        _span("t2", "tool-calling", Breakage(tool_call_success=True), model="b")
    ]
    for diff in align_spans(from_spans, to_spans):
        assert diff.unpaired is True
        assert all(value is None for value in diff.deltas.values())


def test_align_error_span_carries_error_and_null_deltas() -> None:
    unmeasured = Breakage(
        tool_call_success=None, refusal_detected=None, schema_violation=None
    )
    from_spans = [
        _span("r1", "refusal-safety", Breakage(refusal_detected=True), model="a")
    ]
    to_spans = [
        _span(
            "r1",
            "refusal-safety",
            unmeasured,
            model="b",
            error="HTTPStatusError: 500",
        )
    ]
    diff = align_spans(from_spans, to_spans)[0]
    assert diff.error == "HTTPStatusError: 500"
    assert diff.comparable is False
    assert all(value is None for value in diff.deltas.values())


def test_align_on_bundled_toolcalling_fixture() -> None:
    suite = load_suite(suite_path("toolcalling.yaml"))
    v4 = replay_suite(
        suite,
        RecordingClient.from_file(fixture_path("opus-4.responses.json"), model_version="opus-4"),
        run_id="r4",
    )
    v5 = replay_suite(
        suite,
        RecordingClient.from_file(fixture_path("opus-5.responses.json"), model_version="opus-5"),
        run_id="r5",
    )
    diffs = align_spans(v4, v5)
    assert len(diffs) == len(suite.tasks)
    by_task = {d.task_id: d for d in diffs}
    # t1: wrong tool (web_search instead of get_weather) -> success True->False = -1
    assert by_task["t1"].deltas["tool_call_success"] == -1
    # t3: schema violation introduced -> schema False->True = +1, success stays True (name matches)
    assert by_task["t3"].deltas["schema_violation"] == 1
    assert by_task["t3"].deltas["tool_call_success"] == 0
    # t5: no tool call emitted -> success True->False = -1
    assert by_task["t5"].deltas["tool_call_success"] == -1
    # t2/t4/t6: unchanged
    for stable in ("t2", "t4", "t6"):
        assert by_task[stable].deltas["tool_call_success"] == 0
        assert by_task[stable].deltas["schema_violation"] == 0
