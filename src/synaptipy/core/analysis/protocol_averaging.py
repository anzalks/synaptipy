# src/synaptipy/core/analysis/protocol_averaging.py
# -*- coding: utf-8 -*-
"""
Qt-free protocol step matching, replicate-step grouping, clamp-mode unit
inference, and event-domain digital TTL trigger aggregation.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from synaptipy.core.averaging import compute_time_aligned_average

log = logging.getLogger(__name__)

_VOLTAGE_UNIT_SCALE_TO_MV: Dict[str, float] = {
    "v": 1_000.0,
    "volt": 1_000.0,
    "volts": 1_000.0,
    "mv": 1.0,
    "millivolt": 1.0,
    "millivolts": 1.0,
    "uv": 1e-3,
    "microvolt": 1e-3,
    "microvolts": 1e-3,
    "nv": 1e-6,
    "nanovolt": 1e-6,
    "nanovolts": 1e-6,
}

_CURRENT_UNIT_SCALE_TO_PA: Dict[str, float] = {
    "a": 1e12,
    "amp": 1e12,
    "amps": 1e12,
    "ampere": 1e12,
    "amperes": 1e12,
    "ma": 1e9,
    "milliampere": 1e9,
    "milliamperes": 1e9,
    "ua": 1e6,
    "microampere": 1e6,
    "microamperes": 1e6,
    "na": 1e3,
    "nanoampere": 1e3,
    "nanoamperes": 1e3,
    "pa": 1.0,
    "picoampere": 1.0,
    "picoamperes": 1.0,
}

_TTL_NAME_HINTS: Tuple[str, ...] = ("ttl", "trig", "stim", "opto", "led", "laser", "pulse", "dig", "sync")


def _normalize_unit_token(units: Optional[str]) -> str:
    """Normalize unit token to lowercase ASCII."""
    return str(units or "").strip().lower().replace(" ", "").replace("\u00b5", "u").replace("\u03bc", "u")


def infer_clamp_mode_from_units(units: Optional[str]) -> Optional[str]:
    """Infer ``'current_clamp'`` (voltage signal) or ``'voltage_clamp'`` (current signal) from *units*."""
    tok = _normalize_unit_token(units)
    if tok in _VOLTAGE_UNIT_SCALE_TO_MV:
        return "current_clamp"
    if tok in _CURRENT_UNIT_SCALE_TO_PA:
        return "voltage_clamp"
    return None


def command_scale_to_canonical(units: Optional[str]) -> Tuple[float, Optional[str]]:
    """Return ``(scale_to_pa_or_mv, canonical_unit)`` for command units; defaults to ``(1.0, None)``."""
    tok = _normalize_unit_token(units)
    if tok in _CURRENT_UNIT_SCALE_TO_PA:
        return _CURRENT_UNIT_SCALE_TO_PA[tok], "pA"
    if tok in _VOLTAGE_UNIT_SCALE_TO_MV:
        return _VOLTAGE_UNIT_SCALE_TO_MV[tok], "mV"
    return 1.0, None


def is_likely_digital_ttl_channel(
    channel_name: Optional[str],
    param_name: Optional[str] = None,
    sample_trace: Optional[np.ndarray] = None,
) -> bool:
    """Return True when a secondary channel represents a digital TTL/trigger signal."""
    p_low = str(param_name or "").strip().lower()
    if "ttl" in p_low or "trig" in p_low:
        return True
    if "command_voltage" in p_low or "current" in p_low:
        return False
    n_low = str(channel_name or "").strip().lower()
    if any(h in n_low for h in _TTL_NAME_HINTS):
        return True
    if sample_trace is not None and sample_trace.size >= 10:
        finite = sample_trace[np.isfinite(sample_trace)]
        if finite.size >= 10:
            uniq = np.unique(np.round(finite, 2))
            span = float(np.max(finite) - np.min(finite))
            if 2 <= uniq.size <= 6 and 0.3 <= span <= 20.0:
                return True
    return False


def extract_ttl_epochs(
    ttl_data: np.ndarray,
    time: np.ndarray,
    threshold: float = 2.5,
    auto_threshold: bool = True,
) -> Tuple[np.ndarray, np.ndarray]:
    """Extract rising and falling edge timestamps (s) of a digital TTL signal."""
    if ttl_data is None or time is None or ttl_data.size == 0 or time.size == 0:
        return np.array([], dtype=float), np.array([], dtype=float)

    arr = np.asarray(ttl_data, dtype=float).ravel()
    t_arr = np.asarray(time, dtype=float).ravel()
    is_high = arr > float(threshold)

    if auto_threshold:
        n_high = int(np.count_nonzero(is_high))
        if n_high == 0 or n_high == len(is_high):
            finite = arr[np.isfinite(arr)]
            if finite.size >= 2:
                d_min, d_max = float(np.min(finite)), float(np.max(finite))
                if (d_max - d_min) > 0.3:
                    auto_thr = d_min + 0.5 * (d_max - d_min)
                    log.info(
                        "TTL threshold %.3f produced no edges; auto-adjusting to midpoint %.3f (range %.3f - %.3f).",
                        threshold,
                        auto_thr,
                        d_min,
                        d_max,
                    )
                    is_high = arr > auto_thr

    padded = np.insert(is_high, 0, False)
    diff_sig = np.diff(padded.astype(int))
    rising_idx = np.where(diff_sig == 1)[0]
    falling_idx = np.where(diff_sig == -1)[0]
    if len(rising_idx) > len(falling_idx):
        falling_idx = np.append(falling_idx, len(arr) - 1)

    if len(arr) == len(t_arr):
        ttl_time = t_arr
    elif len(arr) > 1 and len(t_arr) > 1:
        ttl_time = np.linspace(float(t_arr[0]), float(t_arr[-1]), len(arr))
    else:
        ttl_time = np.full(len(arr), float(t_arr[0]))

    rising_idx = rising_idx[(rising_idx >= 0) & (rising_idx < len(ttl_time))]
    falling_idx = falling_idx[(falling_idx >= 0) & (falling_idx < len(ttl_time))]
    return ttl_time[rising_idx], ttl_time[falling_idx]


def synthesize_ttl_waveform(
    target_time: np.ndarray,
    onsets_s: np.ndarray,
    offsets_s: np.ndarray,
    *,
    low_level: float = 0.0,
    high_level: float = 5.0,
) -> np.ndarray:
    """Synthesize a clean digital binary TTL trace on *target_time* from exact event timestamps."""
    t_arr = np.asarray(target_time, dtype=float).ravel()
    out = np.full(t_arr.size, float(low_level), dtype=float)
    if t_arr.size == 0 or onsets_s.size == 0:
        return out
    dt = float(np.median(np.diff(t_arr))) if t_arr.size > 1 else 1e-4
    n_ev = min(len(onsets_s), len(offsets_s))
    for k in range(n_ev):
        t0 = float(onsets_s[k])
        t1 = max(float(offsets_s[k]), t0 + dt)
        i0 = int(np.searchsorted(t_arr, t0, side="left"))
        i1 = int(np.searchsorted(t_arr, t1, side="right"))
        if i0 < t_arr.size:
            out[i0 : max(i0 + 1, min(t_arr.size, i1))] = float(high_level)
    return out


def _select_modal_ttl_epochs(
    per_sweep_epochs: List[Tuple[np.ndarray, np.ndarray]],
    strict_schedule: bool,
) -> Tuple[List[Tuple[np.ndarray, np.ndarray]], List[str]]:
    """Validate pulse-count consistency across sweeps, filtering to modal count when non-strict."""
    warnings: List[str] = []
    counts = [len(on) for on, _ in per_sweep_epochs]
    uniq_counts, freqs = np.unique(np.asarray(counts, dtype=int), return_counts=True)
    if uniq_counts.size <= 1:
        return per_sweep_epochs, warnings

    msg = f"TTL pulse count differs across sweeps (observed counts: {uniq_counts.tolist()})."
    if strict_schedule:
        raise ValueError(msg + " Cannot combine incompatible stimulus schedules.")
    modal_count = int(uniq_counts[int(np.argmax(freqs))])
    warnings.append(msg + f" Using modal pulse schedule ({modal_count} pulse(s)).")
    filtered = [(on, off) for on, off in per_sweep_epochs if len(on) == modal_count]
    return filtered, warnings


def aggregate_ttl_traces(
    ttl_traces: Sequence[np.ndarray],
    time_list: Sequence[np.ndarray],
    target_time: np.ndarray,
    *,
    threshold: float = 2.5,
    max_jitter_ms: float = 2.0,
    strict_schedule: bool = False,
) -> Tuple[np.ndarray, np.ndarray, List[str]]:
    """Aggregate digital TTL traces in the event domain rather than via analog sample averaging."""
    t_ref = np.asarray(target_time, dtype=float).ravel()
    if not ttl_traces or t_ref.size == 0:
        return np.zeros(t_ref.size, dtype=float), np.array([], dtype=float), []

    epochs: List[Tuple[np.ndarray, np.ndarray]] = []
    high_levels: List[float] = []
    low_levels: List[float] = []
    for tr, tv in zip(ttl_traces, time_list):
        if tr is None or tv is None or len(tr) == 0 or len(tv) == 0:
            continue
        arr = np.asarray(tr, dtype=float).ravel()
        fin = arr[np.isfinite(arr)]
        if fin.size > 0:
            low_levels.append(float(np.percentile(fin, 10)))
            high_levels.append(float(np.percentile(fin, 99)))
        on, off = extract_ttl_epochs(arr, np.asarray(tv, dtype=float).ravel(), threshold=threshold)
        epochs.append((on, off))

    if not epochs:
        return np.zeros(t_ref.size, dtype=float), np.array([], dtype=float), []

    matched_epochs, warnings = _select_modal_ttl_epochs(epochs, strict_schedule=strict_schedule)
    if not matched_epochs or len(matched_epochs[0][0]) == 0:
        lo_v = float(np.median(low_levels)) if low_levels else 0.0
        return np.full(t_ref.size, lo_v, dtype=float), np.array([], dtype=float), warnings

    onset_mat = np.vstack([on for on, _ in matched_epochs])
    offset_mat = np.vstack([off[: len(on)] for on, off in matched_epochs])
    med_onsets = np.median(onset_mat, axis=0)
    med_offsets = np.median(offset_mat, axis=0)

    if onset_mat.shape[0] > 1:
        max_jit_ms = float(np.max(np.abs(onset_mat - med_onsets[None, :])) * 1000.0)
        if max_jit_ms > float(max_jitter_ms):
            warnings.append(
                f"TTL stimulus onsets jitter by up to {max_jit_ms:.2f} ms across sweeps "
                f"(> {float(max_jitter_ms):.2f} ms tolerance); aligned to median onset timestamps."
            )

    lo_val = float(np.median(low_levels)) if low_levels else 0.0
    hi_est = float(np.median(high_levels)) if high_levels else 5.0
    hi_val = max(hi_est, float(threshold) + 2.5, lo_val + 5.0)
    synth = synthesize_ttl_waveform(t_ref, med_onsets, med_offsets, low_level=lo_val, high_level=hi_val)
    return synth, med_onsets, warnings


def _extract_single_command_step_level(
    cmd_wave: np.ndarray,
    time_vec: Optional[np.ndarray] = None,
    step_window_s: Optional[Tuple[float, float]] = None,
) -> float:
    """Measure one sweep's active command level (or step delta when unwindowed)."""
    arr = np.asarray(cmd_wave, dtype=float).ravel()
    if arr.size == 0 or not np.any(np.isfinite(arr)):
        return float("nan")
    if step_window_s is not None and time_vec is not None and len(time_vec) == arr.size:
        w0, w1 = float(step_window_s[0]), float(step_window_s[1])
        inner0 = w0 + 0.1 * max(w1 - w0, 0.0)
        mask = (time_vec >= inner0) & (time_vec <= w1)
        if not np.any(mask):
            mask = (time_vec >= w0) & (time_vec <= w1)
        if np.any(mask):
            return float(np.nanmean(arr[mask]))

    n_hold = max(1, min(arr.size // 10, 200))
    hold = float(np.nanmedian(arr[:n_hold]))
    dev = arr - hold
    max_pos = float(np.nanmax(dev))
    max_neg = float(np.nanmin(dev))
    if max(abs(max_pos), abs(max_neg)) < 1e-9:
        return hold

    target_dev = max_pos if abs(max_pos) >= abs(max_neg) else max_neg
    plateau_mask = np.abs(dev - target_dev) <= 0.15 * abs(target_dev)
    if np.count_nonzero(plateau_mask) >= max(2, arr.size // 100):
        return float(np.nanmean(arr[plateau_mask]))
    return float(hold + target_dev)


def detect_command_step_bounds(
    command_trials: Sequence[np.ndarray],
    time_list: Sequence[np.ndarray],
) -> Optional[Tuple[float, float]]:
    """Detect active stimulus-step ``(t_start_s, t_end_s)`` across a DAC command family."""
    best_span = 0.0
    best_bounds: Optional[Tuple[float, float]] = None
    for cmd, tv in zip(command_trials, time_list):
        if cmd is None or tv is None or len(cmd) < 10 or len(cmd) != len(tv):
            continue
        arr = np.asarray(cmd, dtype=float).ravel()
        n_hold = max(2, min(arr.size // 10, 200))
        hold = float(np.nanmedian(arr[:n_hold]))
        dev = np.abs(arr - hold)
        peak_dev = float(np.nanmax(dev))
        if not np.isfinite(peak_dev) or peak_dev <= 1e-6:
            continue
        active = np.flatnonzero(dev >= 0.4 * peak_dev)
        if active.size < 4:
            continue
        t0, t1 = float(tv[int(active[0])]), float(tv[int(active[-1])])
        if (t1 - t0) > 1e-3 and peak_dev > best_span:
            best_span = peak_dev
            best_bounds = (t0, t1)
    return best_bounds


def extract_sweep_command_levels(
    command_trials: Optional[Sequence[np.ndarray]],
    time_list: Optional[Sequence[np.ndarray]] = None,
    *,
    step_window_s: Optional[Tuple[float, float]] = None,
    units: Optional[str] = None,
) -> Optional[np.ndarray]:
    """Extract canonical (`pA` or `mV`) command step levels across sweeps, or ``None`` if unavailable."""
    if not command_trials:
        return None
    scale, _ = command_scale_to_canonical(units)
    eff_win = step_window_s
    if eff_win is None and time_list and len(time_list) == len(command_trials):
        eff_win = detect_command_step_bounds(command_trials, time_list)

    levels: List[float] = []
    for idx, cmd in enumerate(command_trials):
        if cmd is None:
            return None
        tv = time_list[idx] if (time_list and idx < len(time_list)) else None
        levels.append(_extract_single_command_step_level(cmd, tv, eff_win) * scale)
    out = np.asarray(levels, dtype=float)
    return out if np.any(np.isfinite(out)) else None


def compute_step_tolerance(levels: Sequence[float], clamp_mode: Optional[str] = None) -> float:
    """Return ``max(0.5 pA/mV, 1% of protocol step span)`` step-equivalence tolerance."""
    _ = clamp_mode  # canonical units are already pA or mV (both have 0.5 base tolerance)
    arr = np.asarray(levels, dtype=float).ravel()
    finite = arr[np.isfinite(arr)]
    span = float(np.max(finite) - np.min(finite)) if finite.size >= 2 else 0.0
    return max(0.5, 0.01 * span)


def are_command_steps_uniform(
    levels: Optional[Sequence[float]],
    clamp_mode: Optional[str] = None,
) -> Tuple[bool, float, float]:
    """Return ``(is_uniform, observed_span, tolerance)`` across sweep command *levels*."""
    if levels is None:
        return True, 0.0, 0.5
    arr = np.asarray(levels, dtype=float).ravel()
    finite = arr[np.isfinite(arr)]
    if finite.size <= 1:
        return True, 0.0, 0.5
    tol = compute_step_tolerance(finite, clamp_mode=clamp_mode)
    span = float(np.max(finite) - np.min(finite))
    return bool(span <= tol), span, tol


def cluster_step_indices(levels: Sequence[float], clamp_mode: Optional[str] = None) -> Tuple[List[List[int]], float]:
    """Partition sweep indices into replicate clusters within ``compute_step_tolerance``."""
    arr = np.asarray(levels, dtype=float).ravel()
    tol = compute_step_tolerance(arr, clamp_mode=clamp_mode)
    finite_pairs = [(idx, float(val)) for idx, val in enumerate(arr) if np.isfinite(val)]
    if not finite_pairs:
        return [[i] for i in range(len(arr))], tol

    sorted_pairs = sorted(finite_pairs, key=lambda item: item[1])
    clusters: List[List[int]] = [[sorted_pairs[0][0]]]
    cluster_vals: List[List[float]] = [[sorted_pairs[0][1]]]

    for idx, val in sorted_pairs[1:]:
        cur_mean = float(np.mean(cluster_vals[-1]))
        if abs(val - cur_mean) <= tol and abs(val - cluster_vals[-1][0]) <= 1.5 * tol:
            clusters[-1].append(idx)
            cluster_vals[-1].append(val)
        else:
            clusters.append([idx])
            cluster_vals.append([val])

    # Preserve original first-appearance sweep order of clusters; append any NaN indices individually
    clusters.sort(key=lambda grp: grp[0])
    nan_indices = [idx for idx, val in enumerate(arr) if not np.isfinite(val)]
    for n_idx in nan_indices:
        clusters.append([n_idx])
    return clusters, tol


def group_replicate_step_sweeps(
    sweeps: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    step_levels: Sequence[float],
    *,
    clamp_mode: Optional[str] = None,
) -> Tuple[List[np.ndarray], List[np.ndarray], List[float], List[List[int]]]:
    """Average replicate sweeps sharing an equivalent command step within physical tolerance.

    When every sweep already occupies a distinct step (all cluster sizes == 1),
    returns the original arrays without reallocation.
    """
    n = min(len(sweeps), len(times), len(step_levels))
    if n <= 1:
        return (
            list(sweeps[:n]),
            list(times[:n]),
            [float(x) for x in step_levels[:n]],
            [[i] for i in range(n)],
        )

    clusters, _ = cluster_step_indices(step_levels[:n], clamp_mode=clamp_mode)
    if all(len(grp) == 1 for grp in clusters):
        return (
            [sweeps[grp[0]] for grp in clusters],
            [times[grp[0]] for grp in clusters],
            [float(step_levels[grp[0]]) for grp in clusters],
            clusters,
        )

    out_sweeps: List[np.ndarray] = []
    out_times: List[np.ndarray] = []
    out_levels: List[float] = []
    kept_clusters: List[List[int]] = []

    for grp in clusters:
        if len(grp) == 1:
            i0 = grp[0]
            out_sweeps.append(np.asarray(sweeps[i0], dtype=float))
            out_times.append(np.asarray(times[i0], dtype=float))
            out_levels.append(float(step_levels[i0]))
            kept_clusters.append(grp)
            continue
        avg = compute_time_aligned_average([sweeps[i] for i in grp], [times[i] for i in grp], grp)
        if avg.is_empty or avg.data is None or avg.time is None:
            continue
        lvl_vals = [float(step_levels[i]) for i in avg.included_indices if np.isfinite(float(step_levels[i]))]
        out_sweeps.append(avg.data)
        out_times.append(avg.time)
        out_levels.append(float(np.mean(lvl_vals)) if lvl_vals else float("nan"))
        kept_clusters.append(list(avg.included_indices))

    return out_sweeps, out_times, out_levels, kept_clusters
