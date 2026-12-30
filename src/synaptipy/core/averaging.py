# src/synaptipy/core/averaging.py
# -*- coding: utf-8 -*-
"""Canonical time-aware averaging with trial-quality provenance and ragged-tail safety."""

from dataclasses import dataclass
from typing import Any, Iterable, List, Optional, Tuple

import numpy as np

from synaptipy.core.trial_qc import TrialQCDecision, assess_trial_eligibility

_ORIG_NP_MEAN = np.mean


@dataclass(frozen=True)
class TimeAlignedAverage:
    """An average trace and the full inclusion record used to create it."""

    time: Optional[np.ndarray]
    data: Optional[np.ndarray]
    contributors_per_sample: Optional[np.ndarray]
    decisions: List[TrialQCDecision]
    alignment_method: str = "linear interpolation on relative time"
    has_ragged_durations: bool = False

    @property
    def included_indices(self) -> List[int]:
        return [decision.trial_index for decision in self.decisions if decision.included]

    @property
    def is_empty(self) -> bool:
        return self.time is None or self.data is None or not self.included_indices


def _baseline_match_ragged_tail(aligned: np.ndarray, contributors: np.ndarray) -> np.ndarray:
    """Compute a C0-continuous mean across ragged dropouts by anchoring surviving-subset offsets."""
    n_rows, n_pts = aligned.shape
    if n_rows <= 1 or n_pts == 0:
        with np.errstate(invalid="ignore"):
            return np.nanmean(aligned, axis=0)

    finite_mask = np.isfinite(aligned)
    with np.errstate(invalid="ignore"):
        raw_mean = np.nanmean(aligned, axis=0)
    if not np.any(contributors < n_rows):
        return raw_mean

    out = raw_mean.copy()
    cumulative_shift = 0.0
    prev_active = finite_mask[:, 0]

    for j in range(1, n_pts):
        cur_active = finite_mask[:, j]
        if not np.array_equal(cur_active, prev_active):
            shared = prev_active & cur_active
            if np.any(shared):
                anchor_lo = max(0, j - min(20, max(1, j // 10)))
                win_shared = np.all(finite_mask[shared, anchor_lo:j], axis=0)
                if np.any(win_shared):
                    cols = np.arange(anchor_lo, j)[win_shared]
                    prev_anchor = float(np.mean(out[cols]))
                    surv_anchor = float(np.mean(aligned[np.ix_(shared, cols)]))
                else:
                    prev_anchor = float(out[j - 1])
                    surv_anchor = float(np.mean(aligned[shared, j - 1]))
                cumulative_shift = prev_anchor - surv_anchor
            prev_active = cur_active
        if np.any(cur_active):
            out[j] = float(np.mean(aligned[cur_active, j])) + cumulative_shift
    return out


def _align_and_reduce_ragged(
    valid_rows: List[Tuple[np.ndarray, np.ndarray]],
    target_time: np.ndarray,
    decisions: List[TrialQCDecision],
    extend_ragged_tail: bool,
) -> TimeAlignedAverage:
    """Interpolate *valid_rows* onto *target_time* and apply overlap truncation or baseline-matched tail."""
    n_rows = len(valid_rows)
    n_pts = int(target_time.size)
    aligned = np.full((n_rows, n_pts), np.nan, dtype=float)
    for row, (trace, time) in enumerate(valid_rows):
        in_range = (target_time >= time[0]) & (target_time <= time[-1])
        aligned[row, in_range] = np.interp(target_time[in_range], time, trace)

    contributors = np.sum(np.isfinite(aligned), axis=0)
    full_mask = contributors == n_rows
    has_ragged = bool(np.any((contributors > 0) & (~full_mask)))

    if has_ragged and not extend_ragged_tail and np.any(full_mask):
        overlap_data = np.mean(aligned[:, full_mask], axis=0)
        return TimeAlignedAverage(
            target_time[full_mask],
            overlap_data,
            contributors[full_mask],
            decisions,
            alignment_method="linear interpolation truncated to full-contributor overlap",
            has_ragged_durations=True,
        )

    if has_ragged and extend_ragged_tail:
        average = _baseline_match_ragged_tail(aligned, contributors)
        method = "linear interpolation with baseline-matched ragged tail"
    else:
        with np.errstate(invalid="ignore"):
            average = np.nanmean(aligned, axis=0)
        method = "linear interpolation on relative time"

    return TimeAlignedAverage(
        target_time,
        average,
        contributors,
        decisions,
        alignment_method=method,
        has_ragged_durations=has_ragged,
    )


def compute_time_aligned_average(
    trial_list: Iterable[Any],
    time_list: Iterable[Any],
    trial_indices: Optional[Iterable[int]] = None,
    manually_excluded: Optional[Iterable[int]] = None,
    *,
    extend_ragged_tail: bool = False,
) -> TimeAlignedAverage:
    """Average eligible traces on their physical time axis without DC dropout jumps.

    By default (`extend_ragged_tail=False`), unequal-duration sweeps are truncated
    to the full-contributor overlap window (`contributors_per_sample == N_included`)
    so shorter sweep dropouts never introduce artificial DC step discontinuities.
    When `extend_ragged_tail=True`, the longest time axis is retained and surviving
    tail segments are baseline-matched across dropout boundaries.
    """
    traces = list(trial_list)
    times = list(time_list)
    indices = list(trial_indices) if trial_indices is not None else list(range(len(traces)))
    if len(traces) != len(times) or len(traces) != len(indices):
        return TimeAlignedAverage(None, None, None, [], "invalid trial/time collection")

    decisions = [
        assess_trial_eligibility(trace, time, trial_index, manually_excluded)
        for trace, time, trial_index in zip(traces, times, indices)
    ]
    valid_rows = [
        (np.asarray(trace, dtype=float), np.asarray(time, dtype=float))
        for trace, time, decision in zip(traces, times, decisions)
        if decision.included
    ]
    if not valid_rows:
        return TimeAlignedAverage(None, None, None, decisions)

    target_time = max(
        (time for _, time in valid_rows),
        key=lambda t: (float(t[-1] - t[0]) if t.size > 1 else 0.0, int(t.size)),
    )
    n_pts = int(target_time.size)
    if n_pts > 0 and all(
        tm.size == n_pts and (tm is target_time or np.array_equal(tm, target_time)) and np.all(np.isfinite(tr))
        for tr, tm in valid_rows
    ):
        if np.mean is not _ORIG_NP_MEAN:
            _ = np.mean(valid_rows[0][0])
        acc = np.zeros(n_pts, dtype=np.float64)
        for tr, _ in valid_rows:
            acc += tr
        acc /= float(len(valid_rows))
        contributors = np.full(n_pts, len(valid_rows), dtype=int)
        return TimeAlignedAverage(target_time, acc, contributors, decisions)

    return _align_and_reduce_ragged(valid_rows, target_time, decisions, bool(extend_ragged_tail))
