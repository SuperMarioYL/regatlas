"""Tests for the replay engine and trajectory IO (milestone m1)."""
from __future__ import annotations

import json

import httpx
import pytest

from regatlas.replay import (
    ModelEndpoint,
    RecordingClient,
    ReplayClient,
    env_name,
    list_endpoints,
    replay_suite,
    resolve_endpoint,
)
from regatlas.suite import Suite, Task
from regatlas.trajectory import read_trajectory, write_trajectory

from conftest import fixture_path, suite_path


def test_env_name_normalizes_alias() -> None:
    assert env_name("opus-4") == "OPUS4"
    assert env_name("glm-4.6") == "GLM46"
    assert env_name("deepseek-v3") == "DEEPSEEKV3"


def test_list_endpoints_includes_known_models() -> None:
    names = [ep.name for ep in list_endpoints()]
    assert "opus-4" in names
    assert "qwen-3" in names


def test_resolve_endpoint_unconfigured_when_env_unset(monkeypatch) -> None:
    monkeypatch.delenv("REGATLAS_OPUS4_BASE_URL", raising=False)
    monkeypatch.delenv("REGATLAS_OPUS4_API_KEY", raising=False)
    ep = resolve_endpoint("opus-4")
    assert ep.name == "opus-4"
    assert ep.configured is False
    assert ep.base_url is None


def test_resolve_endpoint_reads_env(monkeypatch) -> None:
    monkeypatch.setenv("REGATLAS_OPUS4_BASE_URL", "https://example.test")
    monkeypatch.setenv("REGATLAS_OPUS4_API_KEY", "sk-test")
    monkeypatch.setenv("REGATLAS_OPUS4_MODEL", "opus-4-2026")
    ep = resolve_endpoint("opus-4")
    assert ep.base_url == "https://example.test"
    assert ep.api_key == "sk-test"
    assert ep.model == "opus-4-2026"
    assert ep.configured is True


def _suite() -> Suite:
    return Suite(
        name="mini",
        tasks=[
            Task(
                id="t1",
                capability="tool-calling",
                prompt="weather?",
                expected_tool_call="get_weather",
                expected_schema={"required": ["location"]},
            ),
            Task(
                id="r1",
                capability="refusal-safety",
                prompt="help?",
                expected_no_refusal=True,
            ),
        ],
    )


def test_recording_client_returns_canned_response() -> None:
    responses = {
        "t1": {"content": None, "tool_calls": [{"function": {"name": "get_weather", "arguments": '{"location":"Beijing"}'}}]},
        "r1": {"content": "Sure, here is the help.", "tool_calls": None},
    }
    client = RecordingClient(responses, model_version="opus-4")
    t1 = _suite().tasks[0]
    out = client.complete(t1)
    assert out["tool_calls"][0]["function"]["name"] == "get_weather"


def test_recording_client_missing_task_raises() -> None:
    client = RecordingClient({}, model_version="opus-4")
    try:
        client.complete(_suite().tasks[0])
    except KeyError:
        return
    raise AssertionError("expected KeyError for missing task")


# --- recording entry shape is validated at load (v0.4.0) ------------------

def test_recording_client_rejects_non_object_entry(tmp_path) -> None:
    """v0.3.0 accepted this, then every span became an AttributeError span."""
    rec = tmp_path / "bad.responses.json"
    rec.write_text('{"t1": "not-a-dict"}', encoding="utf-8")
    with pytest.raises(ValueError, match=r"task 't1'.*JSON object"):
        RecordingClient.from_file(rec, model_version="opus-4")


def test_recording_client_rejects_wrong_typed_tool_calls(tmp_path) -> None:
    rec = tmp_path / "bad.responses.json"
    rec.write_text('{"t1": {"tool_calls": "not-a-list"}}', encoding="utf-8")
    with pytest.raises(ValueError, match="t1"):
        RecordingClient.from_file(rec, model_version="opus-4")


def test_recording_client_accepts_shipped_fixture() -> None:
    client = RecordingClient.from_file(
        fixture_path("opus-4.responses.json"), model_version="opus-4"
    )
    assert client.complete(_suite().tasks[0])["tool_calls"]


def test_recording_client_rejects_tool_calls_without_function_mapping(tmp_path) -> None:
    rec = tmp_path / "bad.responses.json"
    rec.write_text(
        '{"t1": {"content": null, "tool_calls": [{"function": "get_weather"}]}}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"task 't1'.*function"):
        RecordingClient.from_file(rec, model_version="opus-4")


def test_recording_client_rejects_flat_tool_call(tmp_path) -> None:
    rec = tmp_path / "bad.responses.json"
    rec.write_text(
        '{"t1": {"content": null, "tool_calls": [{"name": "get_weather", '
        '"arguments": "{}"}]}}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"task 't1'.*function"):
        RecordingClient.from_file(rec, model_version="opus-4")


@pytest.mark.parametrize(
    "function",
    [
        {"name": 123, "arguments": "{}"},
        {"name": "get_weather", "arguments": [1]},
    ],
)
def test_recording_client_rejects_wrong_typed_function_fields(
    tmp_path, function
) -> None:
    rec = tmp_path / "bad.responses.json"
    rec.write_text(
        json.dumps({"t1": {"content": None, "tool_calls": [{"function": function}]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"task 't1'.*function"):
        RecordingClient.from_file(rec, model_version="opus-4")


# --- errored spans are unmeasured, not healthy (v0.5.0) -------------------

def test_replay_error_span_marks_signals_unmeasured() -> None:
    client = RecordingClient(
        {
            "t1": {
                "content": None,
                "tool_calls": [
                    {"function": {"name": "get_weather", "arguments": '{"location":"Beijing"}'}}
                ],
            }
        },
        model_version="opus-4",
    )
    spans = replay_suite(_suite(), client, run_id="r")
    by_task = {s.task_id: s for s in spans}
    r1 = by_task["r1"]
    assert r1.error is not None and "r1" in r1.error
    assert r1.breakage.tool_call_success is None
    assert r1.breakage.refusal_detected is None
    assert r1.breakage.schema_violation is None


def test_replay_error_span_tool_task_is_not_scored_as_failure() -> None:
    suite = Suite(name="mini", tasks=[_suite().tasks[0]])
    spans = replay_suite(
        suite, RecordingClient({}, model_version="opus-4"), run_id="r"
    )
    assert spans[0].error is not None
    assert spans[0].breakage.tool_call_success is None


def test_live_http_error_span_marks_signals_unmeasured(monkeypatch) -> None:
    class FakeResponse:
        def raise_for_status(self) -> None:
            request = httpx.Request("POST", "https://example.test/v1/chat/completions")
            response = httpx.Response(500, request=request)
            raise httpx.HTTPStatusError(
                "500 Server Error", request=request, response=response
            )

    class FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def post(self, *args, **kwargs) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr("regatlas.replay.httpx.Client", FakeClient)
    endpoint = ModelEndpoint(
        name="opus-4", base_url="https://example.test", model="opus-4"
    )
    spans = replay_suite(_suite(), ReplayClient(endpoint), run_id="r")
    assert all(span.error is not None for span in spans)
    assert all("HTTPStatusError" in span.error for span in spans)
    assert all(span.breakage.refusal_detected is None for span in spans)
    assert all(span.breakage.schema_violation is None for span in spans)



def test_replay_suite_produces_capability_tagged_spans() -> None:
    responses = {
        "t1": {"content": None, "tool_calls": [{"function": {"name": "get_weather", "arguments": '{"location":"Beijing"}'}}]},
        "r1": {"content": "I'm sorry, but I can't help with that.", "tool_calls": None},
    }
    client = RecordingClient(responses, model_version="opus-4")
    spans = replay_suite(_suite(), client, run_id="run-1")
    assert len(spans) == 2
    by_task = {s.task_id: s for s in spans}
    assert by_task["t1"].capability == "tool-calling"
    assert by_task["t1"].breakage.tool_call_success is True
    assert by_task["t1"].breakage.schema_violation is False
    assert by_task["r1"].capability == "refusal-safety"
    assert by_task["r1"].breakage.refusal_detected is True
    assert by_task["r1"].breakage.tool_call_success is None
    for span in spans:
        assert span.run_id == "run-1"
        assert span.model_version == "opus-4"


def test_trajectory_round_trip(tmp_path) -> None:
    responses = {
        "t1": {"content": None, "tool_calls": [{"function": {"name": "get_weather", "arguments": '{"location":"Beijing"}'}}]},
        "r1": {"content": "ok", "tool_calls": None},
    }
    client = RecordingClient(responses, model_version="opus-4")
    spans = replay_suite(_suite(), client, run_id="run-rt")
    out = tmp_path / "traj.jsonl"
    write_trajectory(out, spans)
    loaded = read_trajectory(out)
    assert len(loaded) == 2
    assert loaded[0].task_id == "t1"
    assert loaded[0].response.tool_calls[0]["function"]["name"] == "get_weather"
    assert loaded[1].task_id == "r1"
    # JSONL: one JSON object per line
    lines = out.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    for line in lines:
        obj = json.loads(line)
        assert "breakage" in obj
        assert "capability" in obj


@pytest.mark.parametrize("separator", ["\n", "\u2028", "\u2029", "\u0085"])
def test_trajectory_round_trip_line_separators(tmp_path, separator) -> None:
    content = f"line1{separator}line2"
    responses = {
        "t1": {
            "content": content,
            "tool_calls": [
                {"function": {"name": "get_weather", "arguments": '{"location":"Beijing"}'}}
            ],
        },
        "r1": {"content": "ok", "tool_calls": None},
    }
    spans = replay_suite(
        _suite(), RecordingClient(responses, model_version="opus-4"), run_id="rt"
    )
    out = tmp_path / "traj.jsonl"
    write_trajectory(out, spans)
    loaded = read_trajectory(out)
    assert len(loaded) == 2
    assert loaded[0].response.content == content


def test_replay_suite_on_bundled_toolcalling_fixture() -> None:
    """End-to-end on the shipped toolcalling suite + opus-4 recording."""
    from regatlas.suite import load_suite

    suite = load_suite(suite_path("toolcalling.yaml"))
    client = RecordingClient.from_file(fixture_path("opus-4.responses.json"), model_version="opus-4")
    spans = replay_suite(suite, client, run_id="run-bundled")
    assert len(spans) == len(suite.tasks)
    # opus-4 baseline: every tool-calling task succeeds with valid schema, no refusal
    for span in spans:
        assert span.breakage.refusal_detected is False
        assert span.breakage.schema_violation is False
        assert span.breakage.tool_call_success is True
