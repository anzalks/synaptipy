# examples/plugins/synaptic_charge.py
# -*- coding: utf-8 -*-
"""
Advanced Synaptipy Plugin: Synaptic Charge Transfer (AUC) with Baseline Correction.

Measures the total charge delivered by a postsynaptic current (Jonas, Major, &
Sakmann, 1993, J. Physiol. 472:615-663, doi:10.1113/jphysiol.1993.sp019965;
Clements & Bekkers, 1997, Biophys. J. 73:220-229,
doi:10.1016/S0006-3495(97)78062-7) by:
1. Slicing the trace to a user-defined search window.
2. Computing the baseline using a pre-window average or global mean.
3. Subtracting the baseline and locating the peak (largest or most-negative).
4. Walking outward from the peak to find zero-crossing bounds.
5. Integrating strictly between those bounds with the trapezoidal rule.

Visual overlays
---------------
* Draggable LinearRegionItem marks the search window.
* Shaded FillBetweenItem shows the integrated area above zero-baseline.
* Star marker indicates the detected peak.
* Dashed h-line shows the computed baseline level.

Usage
-----
Place in ``examples/plugins/`` or ``~/.synaptipy/plugins/`` for auto-discovery.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import logging
from typing import Any, Dict, List, Tuple

import numpy as np
from scipy import signal
from scipy.stats import median_abs_deviation

from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.analysis.synaptic_events import characterize_detected_events

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pure analysis logic
# ---------------------------------------------------------------------------


def _find_zero_crossing_left(baseline_subtracted: np.ndarray, peak_idx: int) -> int:
    """
    Step backward from *peak_idx* until the trace crosses zero (baseline).

    Returns the index of the last sample still on the same side as the peak,
    i.e. the sample just before the crossing, clamped to 0.

    Args:
        baseline_subtracted: 1-D baseline-subtracted trace.
        peak_idx: Index of the detected peak.

    Returns:
        Left-bound index (>= 0).
    """
    if peak_idx <= 0 or len(baseline_subtracted) == 0:
        return 0
    peak_sign = np.sign(baseline_subtracted[peak_idx])
    if peak_sign == 0:
        return peak_idx
    for i in range(peak_idx - 1, -1, -1):
        if np.sign(baseline_subtracted[i]) != peak_sign:
            return i + 1
    return 0


def _find_zero_crossing_right(baseline_subtracted: np.ndarray, peak_idx: int) -> int:
    """
    Step forward from *peak_idx* until the trace crosses zero (baseline).

    Returns the index of the last sample still on the same side as the peak,
    clamped to len - 1.

    Args:
        baseline_subtracted: 1-D baseline-subtracted trace.
        peak_idx: Index of the detected peak.

    Returns:
        Right-bound index (<= len - 1).
    """
    n = len(baseline_subtracted)
    if peak_idx >= n - 1 or n == 0:
        return n - 1
    peak_sign = np.sign(baseline_subtracted[peak_idx])
    if peak_sign == 0:
        return peak_idx
    for i in range(peak_idx + 1, n):
        if np.sign(baseline_subtracted[i]) != peak_sign:
            return i - 1
    return n - 1


_CURRENT_TO_PA = {"pa": 1.0, "na": 1e3, "ua": 1e6, "a": 1e9}
_VOLTAGE_TO_MV = {"mv": 1.0, "v": 1e3, "uv": 1e-3}


def _build_unit_aware_auc_metrics(
    raw_auc_s: float,
    peak_raw_abs: float,
    peak_raw_bs: float,
    baseline_val: float,
    int_start_s: float,
    int_end_s: float,
    channel_units: str,
) -> Dict[str, Any]:
    """Build unit-accurate metrics for voltage-clamp (Charge in pC) or current-clamp (AUC in mV*ms)."""
    u_norm = str(channel_units or "pA").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")
    if u_norm in _VOLTAGE_TO_MV:
        scale_mv = _VOLTAGE_TO_MV[u_norm]
        auc_mv_s = raw_auc_s * scale_mv
        auc_mv_ms = auc_mv_s * 1000.0
        return {
            "AUC (mV*ms)": round(auc_mv_ms, 4),
            "AUC (mV*s)": round(auc_mv_s, 6),
            "Peak_Amp_mV": round(peak_raw_abs * scale_mv, 4),
            "Peak_Amp_Baseline_Subtracted_mV": round(peak_raw_bs * scale_mv, 4),
            "Baseline_mV": round(baseline_val * scale_mv, 4),
            "Integration_Start_s": round(int_start_s, 6),
            "Integration_End_s": round(int_end_s, 6),
            "_baseline_level": float(baseline_val),
        }

    scale_pa = _CURRENT_TO_PA.get(u_norm, 1.0)
    charge_pc = raw_auc_s * scale_pa
    return {
        "Charge_pC": round(charge_pc, 6),
        "Peak_Amp": round(peak_raw_abs, 4),
        "Peak_Amp_Baseline_Subtracted": round(peak_raw_bs, 4),
        "Baseline_pA": round(baseline_val * scale_pa, 4),
        "Integration_Start_s": round(int_start_s, 6),
        "Integration_End_s": round(int_end_s, 6),
        "_baseline_level": float(baseline_val),
    }


def _detect_window_peaks(
    win_bs: np.ndarray,
    sampling_rate: float,
    detection_method: str,
    detect_all_events: bool,
    min_prominence_sd: float,
) -> Tuple[List[int], str]:
    """Locate one or all prominent event peaks inside *win_bs* and resolve effective polarity."""
    if detection_method == "Negative Peak":
        pol = "negative"
        primary_rel = int(np.argmin(win_bs))
    elif detection_method == "Positive Peak":
        pol = "positive"
        primary_rel = int(np.argmax(win_bs))
    else:
        primary_rel = int(np.argmax(np.abs(win_bs)))
        pol = "negative" if float(win_bs[primary_rel]) < 0.0 else "positive"

    if not detect_all_events or len(win_bs) < 6:
        return [primary_rel], pol

    oriented = -win_bs if pol == "negative" else win_bs
    primary_amp = float(oriented[primary_rel])
    if primary_amp <= 1e-12:
        return [primary_rel], pol

    noise_sd = float(median_abs_deviation(oriented, scale="normal"))
    prom_floor = max(float(min_prominence_sd) * noise_sd, 0.15 * primary_amp, 1e-9)
    min_dist = max(2, int(round(0.005 * max(float(sampling_rate), 100.0))))
    pks, _ = signal.find_peaks(oriented, height=prom_floor, prominence=prom_floor, distance=min_dist)
    if len(pks) <= 1:
        return [primary_rel], pol
    return [int(p) for p in pks], pol


def _bounded_event_spans(win_bs: np.ndarray, peak_rels: List[int]) -> List[Tuple[int, int]]:
    """Compute non-overlapping zero-crossing ``(left_idx, right_idx)`` bounds for each peak in *peak_rels*."""
    spans: List[Tuple[int, int]] = []
    n_pts = len(win_bs)
    for k, pk_rel in enumerate(peak_rels):
        li = _find_zero_crossing_left(win_bs, pk_rel)
        ri = _find_zero_crossing_right(win_bs, pk_rel)
        if k > 0:
            prev_pk = peak_rels[k - 1]
            trough_off = int(np.argmin(np.abs(win_bs[prev_pk : pk_rel + 1])))
            li = max(li, prev_pk + trough_off)
        if k + 1 < len(peak_rels):
            next_pk = peak_rels[k + 1]
            trough_off = int(np.argmin(np.abs(win_bs[pk_rel : next_pk + 1])))
            ri = min(ri, pk_rel + trough_off)
        if ri <= li:
            ri = min(li + 1, n_pts - 1)
        spans.append((li, ri))
    return spans


def calculate_synaptic_charge(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    window_start: float,
    window_end: float,
    baseline_method: str = "Pre-Window",
    detection_method: str = "Absolute Peak",
    pre_window_duration: float = 0.05,
    local_baseline_window_ms: float = 10.0,
    channel_units: str = "pA",
    detect_all_events: bool = True,
    min_prominence_sd: float = 3.5,
) -> Dict[str, Any]:
    """
    Compute synaptic charge using peak-to-baseline zero-crossing integration.

    The algorithm:
    1. Slice the trace to ``[window_start, window_end]``.
    2. Calculate the baseline (Pre-Window average or Global mean).
       When ``baseline_method`` is ``"Pre-Window"`` a *local dynamic* baseline
       is computed from the ``local_baseline_window_ms`` immediately preceding
       the search window.  Using a short local window (default 10 ms) avoids
       slow holding-current drift being counted as synaptic charge.
    3. Subtract the baseline.
    4. Find the peak (largest absolute amplitude, or most-negative).
    5. Walk backward and forward from the peak to find zero-crossing bounds.
    6. Integrate the baseline-subtracted trace between bounds with
       ``np.trapz`` (result in pA*s = pC).

    Args:
        data: 1-D current trace (pA or any linear signal units).
        time: 1-D time array (seconds), same length as ``data``.
        sampling_rate: Sampling rate in Hz.
        window_start: Start of the search window in seconds.
        window_end: End of the search window in seconds.
        baseline_method: "Pre-Window" or "Global".
        detection_method: "Absolute Peak" or "Negative Peak".
        pre_window_duration: Legacy parameter - duration of the full pre-window
            baseline period (s).  Superseded by ``local_baseline_window_ms``
            for the Pre-Window method.
        local_baseline_window_ms: Duration (ms) of the dynamic local baseline
            window immediately preceding the search window.  A short window
            (default 10 ms) tracks slow holding-current drift and prevents it
            from inflating the measured charge.  Used when
            ``baseline_method == "Pre-Window"``.

    Returns:
        Dict following ``{"module_used": ..., "metrics": {...}}`` schema, or
        ``{"error": ...}`` on failure.
    """
    if data.size == 0:
        return {"error": "Empty data array"}
    if window_start >= window_end:
        return {"error": "window_start must be less than window_end"}

    log.info("Synaptic charge: %d samples at %.0f Hz", data.size, sampling_rate)

    # ---- 1. Compute baseline ----
    if baseline_method == "Pre-Window":
        # Local dynamic baseline: use a short window (local_baseline_window_ms)
        # immediately before the search window onset. When window_start sits at
        # the very start of the trace, use the initial quiescent slice inside the
        # window rather than averaging across the entire evoked response.
        local_win_s = max(1e-4, local_baseline_window_ms / 1000.0)
        pre_start = max(time[0], window_start - local_win_s)
        pre_end = window_start
        pre_mask = (time >= pre_start) & (time < pre_end)
        pre_slice = data[pre_mask]
        if pre_slice.size > 0:
            baseline_val = float(np.mean(pre_slice))
        else:
            fallback_end = min(window_end, time[0] + min(local_win_s, 0.15 * (window_end - window_start)))
            fb_mask = (time >= time[0]) & (time <= fallback_end)
            fb_slice = data[fb_mask]
            baseline_val = float(np.mean(fb_slice)) if fb_slice.size > 0 else float(np.mean(data))
    else:
        baseline_val = float(np.mean(data))

    log.info("Synaptic charge: baseline subtracted")

    # ---- 2. Slice the search window ----
    win_i0 = int(np.searchsorted(time, window_start, side="left"))
    win_i1 = int(np.searchsorted(time, window_end, side="right"))
    # Clamp to valid range
    win_i0 = max(0, min(win_i0, len(data) - 1))
    win_i1 = max(win_i0 + 1, min(win_i1, len(data)))

    win_time = time[win_i0:win_i1]
    win_data = data[win_i0:win_i1]

    if win_time.size < 2:
        return {"error": "Search window too narrow (need >= 2 samples)"}

    # ---- 3. Baseline-subtract the window ----
    win_bs = win_data - baseline_val

    # ---- 4. Detect one or all prominent event peaks inside the window ----
    peak_rels, eff_polarity = _detect_window_peaks(
        win_bs=win_bs,
        sampling_rate=sampling_rate,
        detection_method=detection_method,
        detect_all_events=bool(detect_all_events),
        min_prominence_sd=float(min_prominence_sd),
    )
    spans = _bounded_event_spans(win_bs, peak_rels)

    int_x_segs: List[np.ndarray] = []
    int_y_segs: List[np.ndarray] = []
    base_segs: List[np.ndarray] = []
    seg_starts_s: List[float] = []
    seg_ends_s: List[float] = []
    raw_aucs_s: List[float] = []

    for li, ri in spans:
        sx = win_time[li : ri + 1]
        sy_bs = win_bs[li : ri + 1]
        sy_abs = win_data[li : ri + 1]
        if sx.size >= 2:
            int_x_segs.append(sx)
            int_y_segs.append(sy_abs)
            base_segs.append(np.full(len(sx), baseline_val, dtype=float))
            seg_starts_s.append(float(sx[0]))
            seg_ends_s.append(float(sx[-1]))
            raw_aucs_s.append(float(np.trapezoid(sy_bs, sx)))

    if not int_x_segs:
        return {"error": "Integration region too narrow after zero-crossing search"}

    primary_rel = peak_rels[int(np.argmax([abs(float(win_bs[p])) for p in peak_rels]))]
    peak_v_abs = float(win_data[primary_rel])
    peak_v_bs = float(win_bs[primary_rel])
    raw_auc_s = float(np.sum(raw_aucs_s))

    abs_peak_indices = np.asarray([win_i0 + p for p in peak_rels], dtype=int)
    char = characterize_detected_events(
        data=data,
        time=time,
        sampling_rate=sampling_rate,
        peak_indices=abs_peak_indices,
        polarity=eff_polarity,
        local_baselines=np.full(len(abs_peak_indices), baseline_val, dtype=float),
        stim_onsets_s=np.array([float(window_start)], dtype=float),
        paired_stim=False,
        max_decay_ms=max(100.0, (window_end - window_start) * 1000.0),
    )

    metrics = _build_unit_aware_auc_metrics(
        raw_auc_s=raw_auc_s,
        peak_raw_abs=peak_v_abs,
        peak_raw_bs=peak_v_bs,
        baseline_val=baseline_val,
        int_start_s=float(seg_starts_s[0]),
        int_end_s=float(seg_ends_s[-1]),
        channel_units=channel_units,
    )
    cs = char["summary"]
    ca = char["arrays"]
    metrics.update(
        {
            "Event_Count": len(peak_rels),
            "Peak_Time_s": round(float(win_time[primary_rel]), 6),
            "Window_To_Peak_ms": round(float((win_time[primary_rel] - window_start) * 1000.0), 4),
            "Onset_To_Peak_ms": (
                round(float(cs["mean_onset_to_peak_ms"]), 4)
                if np.isfinite(cs["mean_onset_to_peak_ms"])
                else float("nan")
            ),
            "Rise_Time_10_90_ms": (
                round(float(cs["mean_rise_time_ms"]), 4) if np.isfinite(cs["mean_rise_time_ms"]) else float("nan")
            ),
            "Tau_Rise_ms": (
                round(float(cs["mean_tau_rise_ms"]), 4) if np.isfinite(cs["mean_tau_rise_ms"]) else float("nan")
            ),
            "Decay_Time_90_10_ms": (
                round(float(cs["mean_decay_time_ms"]), 4) if np.isfinite(cs["mean_decay_time_ms"]) else float("nan")
            ),
            "Tau_Decay_ms": (
                round(float(cs["mean_tau_decay_ms"]), 4) if np.isfinite(cs["mean_tau_decay_ms"]) else float("nan")
            ),
            "FWHM_ms": round(float(cs["mean_fwhm_ms"]), 4) if np.isfinite(cs["mean_fwhm_ms"]) else float("nan"),
            **ca,
        }
    )

    peak_t_arr = np.asarray([float(win_time[p]) for p in peak_rels], dtype=float)
    peak_v_arr = np.asarray([float(win_data[p]) for p in peak_rels], dtype=float)
    single_seg = len(int_x_segs) == 1
    out_int_x: Any = int_x_segs[0] if single_seg else [s.tolist() for s in int_x_segs]
    out_int_y: Any = int_y_segs[0] if single_seg else [s.tolist() for s in int_y_segs]
    out_base: Any = base_segs[0] if single_seg else [s.tolist() for s in base_segs]

    log.info("Synaptic charge / AUC: %d event(s), raw integral = %.6f (%s*s)", len(peak_rels), raw_auc_s, channel_units)

    return {
        "module_used": "synaptic_charge",
        "metrics": metrics,
        # Private arrays at top level for plot overlays (1-D when 1 event; multi-segment list when >1 event)
        "_int_x": out_int_x,
        "_int_y": out_int_y,
        "_baseline": out_base,
        "_peak_t": peak_t_arr,
        "_peak_v": peak_v_arr,
        "_event_window_starts_s": seg_starts_s,
        "_event_window_ends_s": seg_ends_s,
        "_event_fit_times": char["overlays"]["_event_fit_times"],
        "_event_fit_values": char["overlays"]["_event_fit_values"],
    }


# ---------------------------------------------------------------------------
# Registry wrapper
# ---------------------------------------------------------------------------


@AnalysisRegistry.register(
    name="synaptic_charge",
    label="Synaptic Charge (AUC)",
    expects_list=False,
    supported_channel_units=("pA", "nA", "uA", "A", "mV", "V", "uV"),
    ui_params=[
        {
            "name": "baseline_method",
            "label": "Baseline Method:",
            "type": "choice",
            "choices": ["Pre-Window", "Global"],
            "default": "Pre-Window",
            "tooltip": "Pre-Window uses a short window before the search window; Global uses the entire trace mean.",
        },
        {
            "name": "detection_method",
            "label": "Detection Method:",
            "type": "choice",
            "choices": ["Absolute Peak", "Negative Peak", "Positive Peak"],
            "default": "Absolute Peak",
            "tooltip": (
                "Absolute Peak finds the largest-magnitude deflection; "
                "Negative Peak targets inward currents/IPSPs; Positive Peak targets EPSPs/outward currents."
            ),
        },
        {
            "name": "window_start",
            "label": "Search Window Start (s):",
            "type": "float",
            "default": 0.02,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Start of the event search window in seconds.",
        },
        {
            "name": "window_end",
            "label": "Search Window End (s):",
            "type": "float",
            "default": 0.25,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "End of the event search window in seconds.",
        },
        {
            "name": "pre_window_duration",
            "label": "Pre-Window Duration (s):",
            "type": "float",
            "default": 0.05,
            "min": 0.001,
            "max": 10.0,
            "decimals": 4,
            "tooltip": "Legacy: full pre-window duration (superseded by Local Baseline Window).",
            "hidden": True,
        },
        {
            "name": "local_baseline_window_ms",
            "label": "Local Baseline Window (ms):",
            "type": "float",
            "default": 10.0,
            "min": 0.5,
            "max": 500.0,
            "decimals": 1,
            "tooltip": (
                "Duration (ms) of the window immediately before the search window used to "
                "compute the local dynamic baseline. A short window (default 10 ms) "
                "subtracts slow holding-current drift before integrating charge."
            ),
            "visible_when": {"param": "baseline_method", "value": "Pre-Window"},
        },
        {
            "name": "detect_all_events",
            "label": "Detect All Events in Window",
            "type": "bool",
            "default": True,
            "tooltip": "Detect, shade, and compute rise/decay/AUC kinetics for every event inside the search window.",
        },
        {
            "name": "min_prominence_sd",
            "label": "Multi-Event Prominence (x SD):",
            "type": "float",
            "default": 3.5,
            "min": 0.5,
            "max": 50.0,
            "decimals": 1,
            "visible_when": {"param": "detect_all_events", "value": True},
        },
    ],
    plots=[
        {
            "type": "interactive_region",
            "data": ["window_start", "window_end"],
            "color": "blue",
        },
        {
            "type": "fill_between",
            "x": "_int_x",
            "y1": "_int_y",
            "y2": "_baseline",
        },
        {
            "type": "trace_overlay",
            "start_time": "_event_window_starts_s",
            "end_time": "_event_window_ends_s",
        },
        {
            "type": "event_fit_overlay",
            "times_key": "_event_fit_times",
            "values_key": "_event_fit_values",
        },
        {
            "type": "markers",
            "x": "_peak_t",
            "y": "_peak_v",
            "color": "r",
            "symbol": "star",
            "size": 13,
        },
        {
            "type": "hlines",
            "data": ["_baseline_level"],
            "color": "b",
            "styles": ["dash"],
        },
    ],
)
def run_synaptic_charge_wrapper(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Registry wrapper for synaptic charge / postsynaptic AUC analysis."""
    return calculate_synaptic_charge(
        data=data,
        time=time,
        sampling_rate=sampling_rate,
        window_start=kwargs.get("window_start", 0.0),
        window_end=kwargs.get("window_end", 0.1),
        baseline_method=kwargs.get("baseline_method", "Pre-Window"),
        detection_method=kwargs.get("detection_method", "Absolute Peak"),
        pre_window_duration=kwargs.get("pre_window_duration", 0.05),
        local_baseline_window_ms=float(kwargs.get("local_baseline_window_ms", 10.0)),
        channel_units=str(kwargs.get("channel_units", "pA") or "pA"),
        detect_all_events=bool(kwargs.get("detect_all_events", True)),
        min_prominence_sd=float(kwargs.get("min_prominence_sd", 3.5)),
    )
