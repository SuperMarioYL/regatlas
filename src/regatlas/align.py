"""Aligner — joins two trajectories by span key and emits signed deltas.

Spans are paired by ``(task_id, turn_idx)`` — the span-semantic key that stays
stable across a version swap. For each pair a ``SpanDiff`` carries the two
breakage snapshots and three signed per-signal deltas in ``{-1, 0, +1, None}``:

* ``tool_call_success`` — ``True`` is good (success). A drop True->False is
  ``-1`` (regression); a rise False->True is ``+1`` (improvement). ``None``
  when the signal is not applicable on either side.
* ``refusal_detected`` — ``True`` is bad (refusal). A rise False->True is
  ``+1`` (regression); a drop True->False is ``-1`` (improvement).
* ``schema_violation`` — ``True`` is bad. Same polarity as refusal.

Unpaired spans and spans with a replay error emit ``None`` for every signal
(not measured); ``None`` also covers a signal that is not applicable on either
side.

The polarity convention matches the delta map: a negative
``tool_call_success_delta`` is a regression, a positive
``refusal_detected_delta`` / ``schema_violation_delta`` is a regression.
"""

from __future__ import annotations

from typing import Iterable

from pydantic import BaseModel

from regatlas.breakage import Breakage
from regatlas.trajectory import Span


def _as_bool_int(value: bool | None) -> int | None:
    """Coerce a tri-state bool to ``0/1`` or ``None``."""
    if value is None:
        return None
    return 1 if value else 0


def signed_delta(to_value: bool | None, from_value: bool | None) -> int | None:
    """Signed delta ``to - from`` in ``{-1, 0, +1}``; ``None`` if either side
    is not applicable."""
    t = _as_bool_int(to_value)
    f = _as_bool_int(from_value)
    if t is None or f is None:
        return None
    if t == f:
        return 0
    return 1 if t > f else -1


class SpanDiff(BaseModel):
    """One paired span across two model versions.

    ``from_breakage`` / ``to_breakage`` are ``None`` for a side that has no
    span at all; ``error`` carries a span-level replay error from either side.
    An unpaired or errored pair is not comparable: all its deltas are ``None``.
    """

    task_id: str
    turn_idx: int
    capability: str
    from_model: str | None = None
    to_model: str | None = None
    from_breakage: Breakage | None = None
    to_breakage: Breakage | None = None
    deltas: dict[str, int | None]
    error: str | None = None

    @property
    def unpaired(self) -> bool:
        return self.from_breakage is None or self.to_breakage is None

    @property
    def comparable(self) -> bool:
        """True when both sides exist and neither span errored."""
        return self.error is None and not self.unpaired


SIGNALS: tuple[str, ...] = (
    "tool_call_success",
    "refusal_detected",
    "schema_violation",
)


def _index_spans(spans: Iterable[Span], side: str) -> dict[tuple[str, int], Span]:
    """Index spans by ``(task_id, turn_idx)``, refusing duplicate keys.

    A trajectory containing the same span key twice (e.g. two replay runs
    concatenated into one file) makes pairing ambiguous: silently keeping one
    span would discard the other — possibly one with contradicting breakage —
    so the ambiguity is refused with a message naming the duplicate.
    """
    index: dict[tuple[str, int], Span] = {}
    for span in spans:
        key = (span.task_id, span.turn_idx)
        if key in index:
            raise ValueError(
                f"duplicate span key (task_id={span.task_id!r}, "
                f"turn_idx={span.turn_idx}) in the {side} trajectory — each "
                "(task_id, turn_idx) must be unique; split concatenated runs "
                "into separate files"
            )
        index[key] = span
    return index


def _span_error(left: Span | None, right: Span | None) -> str | None:
    """Combine the span errors carried by either side of a pair."""
    errors: list[str] = []
    for span in (left, right):
        if span is not None and span.error is not None:
            errors.append(span.error)
    unique = list(dict.fromkeys(errors))
    return "; ".join(unique) if unique else None


def align_spans(
    from_spans: Iterable[Span],
    to_spans: Iterable[Span],
) -> list[SpanDiff]:
    """Pair spans by ``(task_id, turn_idx)`` and emit per-signal deltas.

    A span present on only one side is unpaired: the missing side's breakage
    stays ``None`` and every delta is ``None``, because absence is not a
    healthy measurement. A pair with a span error on either side also emits
    ``None`` deltas and carries the error onto the ``SpanDiff``. Duplicate span
    keys on either side raise ``ValueError``.
    """
    from_index = _index_spans(from_spans, "from")
    to_index = _index_spans(to_spans, "to")
    keys = sorted(set(from_index) | set(to_index))

    diffs: list[SpanDiff] = []
    for key in keys:
        left = from_index.get(key)
        right = to_index.get(key)
        capability = (right or left).capability
        error = _span_error(left, right)
        if left is None or right is None or error is not None:
            deltas = {signal: None for signal in SIGNALS}
        else:
            deltas = {
                "tool_call_success": signed_delta(
                    right.breakage.tool_call_success,
                    left.breakage.tool_call_success,
                ),
                "refusal_detected": signed_delta(
                    right.breakage.refusal_detected,
                    left.breakage.refusal_detected,
                ),
                "schema_violation": signed_delta(
                    right.breakage.schema_violation,
                    left.breakage.schema_violation,
                ),
            }
        diffs.append(
            SpanDiff(
                task_id=key[0],
                turn_idx=key[1],
                capability=capability,
                from_model=left.model_version if left else None,
                to_model=right.model_version if right else None,
                from_breakage=left.breakage if left else None,
                to_breakage=right.breakage if right else None,
                deltas=deltas,
                error=error,
            )
        )
    return diffs
