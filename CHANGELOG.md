# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.0] - 2026-12-23

### Fixed
- Errored replay spans are no longer scored as healthy model signals. The
  exception branch now leaves all three breakage signals unmeasured (`null`)
  instead of synthesizing `refusal_detected: false` / `schema_violation: false`,
  `diff` carries the span error onto the `SpanDiff` and emits null deltas for
  every signal, and `report` excludes the pair from capability means and
  `n_tasks` while surfacing the excluded count.
- Unpaired spans — present on only one trajectory — are no longer compared
  against a fabricated healthy `Breakage()`. The missing side's breakage stays
  `null`, every delta is `null`, and the pair is excluded from `n_tasks`
  instead of reporting a fabricated improvement.
- `regatlas run` now loads every alias's recording/endpoint before replaying
  or writing, and stages each trajectory to a temp file before renaming all
  outputs into place. A missing later alias recording exits 2 and leaves
  pre-existing trajectories byte-for-byte untouched.
- Refusal detection normalizes NFKC compatibility forms and maps typographic
  apostrophes (U+2018, U+2019, U+02BC, U+FF07) to ASCII before matching, so
  curly-quote English refusals produce the same signal as straight quotes.
- The trajectory reader splits only on the newline the writer uses, so content
  containing U+2028, U+2029 or U+0085 round-trips through `diff` instead of
  producing malformed JSON fragments.
- CLI endpoint hints use the shared `env_name` normalization, so aliases with
  underscores or other punctuation name the same environment variable
  `resolve_endpoint` reads (e.g. `REGATLAS_MYMODEL_BASE_URL`).
- Recording validation rejects `tool_calls` entries without a nested `function`
  mapping, or with non-string/null names or non-string/mapping/null arguments,
  at load time with exit 2 instead of emitting exit-0 model-regression spans.

### Changed
- Version lockstep bump to 0.5.0 across every surface: `VERSION`,
  `pyproject.toml`, `regatlas.__version__` (drives `--version`), both README
  hero lines, and `web/site.json` (`meta.content_version` and footer tag).
  README and site prose now describe the corrected error/unpaired-span
  semantics and refusal apostrophe normalization.

## [0.4.0] - 2026-11-19

### Fixed
- `expected_schema` is now validated when a suite loads. A scalar `required`
  (which v0.3.0 expanded into single-character keys, flagging every valid
  response as a `schema_violation`), a non-string required entry, a property
  spec that is not a mapping, an unknown property `type` name, and a non-list
  `enum` now print one `error:` line naming `expected_schema` and exit 2.
  Previously an unknown type silently disabled the declared check.
- A recording fixture entry that is not a JSON object (or whose `content` /
  `tool_calls` has the wrong type) is rejected at load with exit 2. v0.3.0
  accepted it, turned every task into an error span, and exited 0 with a
  trajectory reporting `tool_call_success: false` — malformed input was
  misattributed to a model regression.
- `expected_no_refusal` now gates the refusal signal as documented: a task
  that permits or expects a refusal no longer reports `refusal_detected: true`
  and therefore no +1 refusal regression. Bundled suites declare `true`, so
  the recorded demo numbers are unchanged.
- A diff document carrying a signed delta outside `{-1, 0, +1, null}` is
  rejected with a one-line `error:` and exit 2. v0.3.0 rendered a hand-edited
  value of `7` as `✓ +700%` and embedded `7.0` in the DeltaMap JSON.
- Pydantic validation errors surfaced through the CLI now name the offending
  field path (`tasks.0.expected_schema: ...`) instead of only the generic
  "N validation errors for Suite" line.

### Changed
- Version lockstep bump to 0.4.0 across every surface: `VERSION`,
  `pyproject.toml`, `regatlas.__version__` (drives `--version`), both README
  hero lines, and `web/site.json` (`meta.content_version` and footer tag).
  README and site prose now describe the released validation behavior.

## [0.3.0] - 2026-10-16

### Fixed
- `regatlas report --diff` and `regatlas export --diff` no longer crash with a
  raw `TypeError` traceback (exit 1) on a diff document whose `span_diffs` is
  an explicit `null` or any other non-list JSON value; the document is now
  rejected with a one-line `error:` naming the field and exit 2, matching the
  v0.2.0 error contract. A *missing* `span_diffs` key still renders an empty
  atlas intentionally.
- Output-path failures no longer leak tracebacks: `replay --out`, `run
  --out-dir`, `diff --out`, `report --out`, and `export --out` under a missing
  or unwritable directory now print a one-line `error:` naming the destination
  and exit 2 instead of a raw `FileNotFoundError` traceback (exit 1).
- `regatlas diff` no longer silently aligns duplicate spans last-wins: a
  trajectory containing two spans with the same `(task_id, turn_idx)` — e.g.
  two replay runs concatenated into one file — now fails with a clean error
  naming the duplicated key and exit 2, instead of silently discarding a span
  that could carry contradicting breakage evidence.

### Added
- Richer validation semantics for `expected_schema` (README roadmap direction):
  suites may now declare `properties` with JSON types (`string`, `number`,
  `integer`, `boolean`, `object`, `array`, `null`) and per-property `enum`
  lists, and the `schema_violation` detector flags arguments whose parsed
  values contradict them. Strictly opt-in — suites declaring only `required`
  (all bundled suites) behave exactly as before.

### Changed
- Version lockstep bump to 0.3.0 across every surface: `VERSION`,
  `pyproject.toml`, `regatlas.__version__` (drives `--version`), both README
  hero lines, and `web/site.json` (`meta.content_version` and footer tag).

## [0.2.0] - 2026-09-11

### Fixed
- Bad input files no longer crash with a raw traceback and exit 1: missing or
  unreadable recordings / diff documents / trajectory files, non-object
  recording and diff documents, malformed suite YAML, and trajectory JSONL
  that fails `Span` validation now print a one-line `error:` to stderr and
  exit 2 across `replay`, `run`, `diff`, and `report` — matching the CLI's
  existing unconfigured-endpoint error contract.
- `regatlas report --diff` no longer raises `KeyError: 'tool_call_success'`
  on a schema-valid diff document whose span `deltas` omit a signal key
  (e.g. a hand-trimmed paste-into-PR artifact); missing keys now behave like
  an explicit null — excluded from the capability mean and rendered as an
  em-dash.

### Added
- `regatlas export --diff diff.json --format langsmith|langfuse|json` (v0.2
  roadmap item "export adapters"): converts a diff document into a LangSmith
  run-export JSONL (one run per span pair, one feedback entry per non-null
  signed delta, deterministic ids), a Langfuse ingestion batch (one trace per
  capability, one SPAN observation per span pair, score events for the
  deltas), or the standalone `DeltaMap` JSON artifact identical to the block
  `report` embeds in its markdown. All adapters emit offline static payloads.

### Changed
- Version lockstep bump to 0.2.0 across every surface: `VERSION`,
  `pyproject.toml`, `regatlas.__version__` (drives `--version`), both README
  hero lines, and `web/site.json` (`meta.content_version` and footer tag).

## [0.1.0] - 2026-08-15

### Added
- `regatlas replay --suite --model` — replays a fixed task-suite against an
  OpenAI-compatible `/v1/chat/completions` endpoint and emits one
  capability-tagged `Span` per task to JSONL, with machine-checkable breakage
  signals (`tool_call_success`, `refusal_detected`, `schema_violation`)
  populated by the `breakage` detectors.
- `regatlas run --suite --models` — convenience wrapper that replays a suite
  for multiple model versions and writes one trajectory file per model.
- `regatlas diff --from/--to` (aliases `--baseline/--candidate`) — aligns
  trajectories by `(task_id, turn_idx)` and emits a signed per-signal
  `SpanDiff` document.
- `regatlas report --diff` — aggregates `SpanDiff` records by capability into
  a per-capability delta map rendered as a markdown table plus the raw
  `DeltaMap` JSON.
- `regatlas --list-models` — lists configured model endpoints and the
  `REGATLAS_<NAME>_BASE_URL` / `_API_KEY` env-var resolution status.
- Bundled suites `suites/toolcalling.yaml` and `suites/refusal.yaml` ship
  in-repo so the happy path works with zero user authoring.
- Offline replay mode via `--recording` / `--recordings` reads canned model
  responses from a JSON fixture, so demos and CI run without API keys.
- Pytest suite covering each milestone (breakage, replay, align, delta, CLI
  integration) with offline recorded responses.
- GitHub Actions: `test.yml` (pytest on push/PR), `release.yml` (build dist on
  tag, opt-in PyPI trusted publishing), `demo.yml` (re-render the demo GIF).

[0.1.0]: https://github.com/SuperMarioYL/regatlas/releases/tag/v0.1.0
[0.2.0]: https://github.com/SuperMarioYL/regatlas/releases/tag/v0.2.0
[0.3.0]: https://github.com/SuperMarioYL/regatlas/releases/tag/v0.3.0
[0.4.0]: https://github.com/SuperMarioYL/regatlas/releases/tag/v0.4.0
[0.5.0]: https://github.com/SuperMarioYL/regatlas/releases/tag/v0.5.0
