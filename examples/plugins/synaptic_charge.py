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
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy import signal
from scipy.stats import median_abs_deviation

from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.analysis.synaptic_events import (
    _OPTIONAL_EVENT_TTL_CHANNEL,
    SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    _merge_reconstructed_spiked_events,
    _reject_post_mask_tail_peaks,
    build_blanked_spike_overlays,
    build_spike_exclusion_mask,
    characterize_detected_events,
    compute_baseline_curves_for_events,
    estimate_trial_resting_baseline,
    find_quiescent_baseline_rms,
    interpolate_masked_transients,
    prepare_artifact_corrected_trace_and_masks,
    resolve_optional_event_stim_onsets,
)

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
    q_rms, _ = find_quiescent_baseline_rms(oriented, max(float(sampling_rate), 100.0))
    if q_rms > 0.0:
        noise_sd = min(noise_sd, float(q_rms))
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


def _resolve_charge_pre_baseline(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    window_start: float,
    window_end: float,
    baseline_method: str,
    local_baseline_window_ms: float,
    spike_mask: np.ndarray,
    ignore_spikes: bool,
    pol_hint: str,
) -> float:
    """Resolve initial baseline level for Synaptic Charge / AUC analysis."""
    excl = spike_mask if ignore_spikes else None
    m_low = str(baseline_method or "Pre-Window").strip().lower()
    if m_low == "global":
        clean = data[~spike_mask] if (ignore_spikes and np.any(~spike_mask)) else data
        return float(np.mean(clean))
    if "per-trial" in m_low or "recording start" in m_low or "extrap" in m_low:
        return estimate_trial_resting_baseline(
            data,
            time,
            sampling_rate,
            first_stim_s=window_start,
            pre_stim_ms=max(5.0, abs(local_baseline_window_ms)),
            exclusion_mask=excl,
            polarity=pol_hint,
        )
    local_win_s = max(1e-4, abs(float(local_baseline_window_ms)) / 1000.0)
    pre_start = max(float(time[0]), window_start - local_win_s)
    pre_mask = (time >= pre_start) & (time < window_start)
    if ignore_spikes:
        pre_mask = pre_mask & (~spike_mask)
    pre_slice = data[pre_mask]
    if pre_slice.size > 0:
        return float(np.mean(pre_slice))
    fallback_end = min(window_end, float(time[0]) + min(local_win_s, 0.15 * (window_end - window_start)))
    fb_mask = (time >= float(time[0])) & (time <= fallback_end)
    if ignore_spikes:
        fb_mask = fb_mask & (~spike_mask)
    fb_slice = data[fb_mask]
    return float(np.mean(fb_slice)) if fb_slice.size > 0 else float(np.mean(data))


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
    ignore_spikes: bool = False,
    spike_cutoff: float = -20.0,
    spike_pad_ms: float = 8.0,
    spiked_event_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
    spike_pad_mode: str = "Auto (Derivative Knee)",
    extend_to_baseline: bool = False,
    stim_onsets: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """Compute synaptic charge / postsynaptic AUC with 3-mode baseline and optional spike exclusion."""
    if data.size == 0:
        return {"error": "Empty data array"}
    if window_start >= window_end:
        return {"error": "window_start must be less than window_end"}

    pol_hint = "negative" if detection_method == "Negative Peak" else "positive"
    if ignore_spikes:
        spike_mask, n_spikes, spike_eps = build_spike_exclusion_mask(
            data,
            sampling_rate,
            spike_cutoff=spike_cutoff,
            polarity=pol_hint,
            post_spike_ms=spike_pad_ms,
            spike_pad_mode=spike_pad_mode,
        )
    else:
        spike_mask, n_spikes, spike_eps = np.zeros(len(data), dtype=bool), 0, []

    baseline_val = _resolve_charge_pre_baseline(
        data,
        time,
        sampling_rate,
        window_start,
        window_end,
        baseline_method,
        local_baseline_window_ms,
        spike_mask,
        ignore_spikes,
        pol_hint,
    )

    win_i0 = max(0, min(int(np.searchsorted(time, window_start, side="left")), len(data) - 1))
    win_i1 = max(win_i0 + 1, min(int(np.searchsorted(time, window_end, side="right")), len(data)))
    win_time = time[win_i0:win_i1]
    win_data = data[win_i0:win_i1]
    if win_time.size < 2:
        return {"error": "Search window too narrow (need >= 2 samples)"}

    clean_full = interpolate_masked_transients(data, spike_mask) if (ignore_spikes and n_spikes > 0) else data
    win_clean_bs = clean_full[win_i0:win_i1] - baseline_val
    peak_rels, eff_polarity = _detect_window_peaks(
        win_bs=win_clean_bs,
        sampling_rate=sampling_rate,
        detection_method=detection_method,
        detect_all_events=bool(detect_all_events),
        min_prominence_sd=float(min_prominence_sd),
    )
    abs_peak_indices = np.asarray(
        [win_i0 + p for p in peak_rels if not (ignore_spikes and spike_mask[win_i0 + p])], dtype=int
    )
    if ignore_spikes and n_spikes > 0 and len(abs_peak_indices) > 0:
        abs_peak_indices, _ = _reject_post_mask_tail_peaks(
            abs_peak_indices, data, spike_mask, eff_polarity == "negative", sampling_rate, 0.35
        )
    use_curve_bl = any(tok in str(baseline_method).lower() for tok in ("extrap", "per-trial", "recording start"))
    win_spike_eps = [(s_i, e_i) for s_i, e_i in spike_eps if e_i >= win_i0 and s_i < win_i1]
    sp_low = str(spiked_event_mode or "").strip().lower()
    do_reconstruct = ignore_spikes and ("exclude" not in sp_low and "subthreshold only" not in sp_low)

    stim_ref = (
        np.asarray(stim_onsets, dtype=float)
        if (stim_onsets is not None and len(stim_onsets) > 0)
        else np.array([float(window_start)], dtype=float)
    )
    if do_reconstruct and win_spike_eps:
        abs_peak_indices, bl_bundle, rec_map = _merge_reconstructed_spiked_events(
            data,
            time,
            sampling_rate,
            abs_peak_indices,
            win_spike_eps,
            eff_polarity,
            baseline_method if use_curve_bl else "Per-Trial (Recording Start)",
            stim_ref,
            spike_mask,
            pre_stim_ms=abs(local_baseline_window_ms),
            removal_mode=spiked_event_mode,
        )
    else:
        rec_map = {}
        if ignore_spikes and len(abs_peak_indices) == 0:
            return {
                "error": (
                    "All candidate deflections in the search window were suprathreshold spikes "
                    "(excluded by 'Ignore Spikes')."
                )
            }
        bl_bundle = compute_baseline_curves_for_events(
            data=data,
            time=time,
            sampling_rate=sampling_rate,
            peak_indices=abs_peak_indices,
            polarity=eff_polarity,
            baseline_mode=baseline_method if use_curve_bl else "Per-Trial (Recording Start)",
            stim_onsets_s=stim_ref,
            paired_stim=False,
            pre_stim_ms=abs(local_baseline_window_ms),
            spike_episodes=spike_eps,
            exclusion_mask=(spike_mask if ignore_spikes else None),
        )
    if len(abs_peak_indices) == 0:
        return {"error": "No valid synaptic events detected inside the search window."}
    if not use_curve_bl:
        bl_bundle["local_baselines"] = np.full(len(abs_peak_indices), baseline_val, dtype=float)
        bl_bundle["baseline_curves"] = None
        bl_bundle["_baseline_curve_x"] = [float(time[0]), float(time[-1])]
        bl_bundle["_baseline_curve_y"] = [baseline_val, baseline_val]

    bl_bundle["_removal_mode"] = spiked_event_mode
    eff_extend = bool(extend_to_baseline or ignore_spikes)
    char = characterize_detected_events(
        data=data,
        time=time,
        sampling_rate=sampling_rate,
        peak_indices=abs_peak_indices,
        polarity=eff_polarity,
        local_baselines=bl_bundle["local_baselines"],
        baseline_curves=bl_bundle["baseline_curves"],
        stim_onsets_s=stim_ref,
        paired_stim=False,
        max_decay_ms=max(100.0, (window_end - window_start) * 1000.0),
        exclusion_mask=(spike_mask if ignore_spikes else None),
        extend_to_baseline=eff_extend,
        reconstructed_map=rec_map,
        baseline_bundle=bl_bundle if use_curve_bl else None,
    )
    blanked_ov = build_blanked_spike_overlays(
        data,
        time,
        win_spike_eps if ignore_spikes else None,
        rec_map,
        sampling_rate=sampling_rate,
        polarity=eff_polarity,
        spike_cutoff=spike_cutoff,
        stim_onsets_s=stim_onsets,
        baseline_bundle=bl_bundle,
        removal_mode=spiked_event_mode,
        event_onsets_s=char["arrays"]["event_onset_times_s"],
    )

    if use_curve_bl or eff_extend:
        int_x_segs = [np.asarray(s, dtype=float) for s in (char["overlays"]["_event_int_x"] or [])]
        int_y_segs = [np.asarray(s, dtype=float) for s in (char["overlays"]["_event_int_y"] or [])]
        base_segs = [np.asarray(s, dtype=float) for s in (char["overlays"]["_event_int_base"] or [])]
        seg_starts_s = list(char["overlays"]["_event_window_starts_s"])
        seg_ends_s = list(char["overlays"]["_event_window_ends_s"])
        raw_aucs_s = list(char["arrays"]["event_charges"])
    else:
        win_bs = win_data - baseline_val
        spans = _bounded_event_spans(win_bs, peak_rels)
        int_x_segs, int_y_segs, base_segs, seg_starts_s, seg_ends_s, raw_aucs_s = [], [], [], [], [], []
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

    ca = char["arrays"]
    best_ev_i = int(np.argmax(np.abs(ca["event_local_amplitudes"]))) if ca["event_local_amplitudes"] else 0
    peak_v_abs = float(ca["event_peaks"][best_ev_i]) if ca["event_peaks"] else float(win_data[0])
    ref_primary = float(ca["event_baselines"][best_ev_i]) if ca["event_baselines"] else baseline_val
    peak_v_bs = peak_v_abs - ref_primary
    raw_auc_s = float(np.sum(raw_aucs_s))

    metrics = _build_unit_aware_auc_metrics(
        raw_auc_s=raw_auc_s,
        peak_raw_abs=peak_v_abs,
        peak_raw_bs=peak_v_bs,
        baseline_val=ref_primary,
        int_start_s=float(seg_starts_s[0]),
        int_end_s=float(seg_ends_s[-1]),
        channel_units=channel_units,
    )
    cs = char["summary"]
    primary_t_s = float(ca["event_times"][best_ev_i]) if ca["event_times"] else float(win_time[0])
    n_ev_out = len(ca["event_times"])
    metrics.update(
        {
            "Event_Count": n_ev_out,
            "Spikes_Ignored_Count": n_spikes if ignore_spikes else 0,
            "Peak_Time_s": round(primary_t_s, 6),
            "Window_To_Peak_ms": round(float((primary_t_s - window_start) * 1000.0), 4),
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

    peak_t_arr = np.asarray(ca["event_times"], dtype=float)
    peak_v_arr = np.asarray(ca["event_peaks"], dtype=float)
    single_seg = len(int_x_segs) == 1
    out_int_x: Any = int_x_segs[0] if single_seg else [s.tolist() for s in int_x_segs]
    out_int_y: Any = int_y_segs[0] if single_seg else [s.tolist() for s in int_y_segs]
    out_base: Any = base_segs[0] if single_seg else [s.tolist() for s in base_segs]

    log.info("Synaptic charge / AUC: %d event(s), raw integral = %.6f (%s*s)", n_ev_out, raw_auc_s, channel_units)

    metrics.update(blanked_ov)
    return {
        "module_used": "synaptic_charge",
        "metrics": metrics,
        "_stim_onsets": (stim_onsets.tolist() if stim_onsets is not None and len(stim_onsets) > 0 else None),
        "_int_x": out_int_x,
        "_int_y": out_int_y,
        "_baseline": out_base,
        "_baseline_curve_x": bl_bundle["_baseline_curve_x"],
        "_baseline_curve_y": bl_bundle["_baseline_curve_y"],
        "_baseline_calc_windows": bl_bundle.get("_baseline_calc_windows"),
        "_peak_t": peak_t_arr,
        "_peak_v": peak_v_arr,
        "_event_window_starts_s": seg_starts_s,
        "_event_window_ends_s": seg_ends_s,
        "_event_fit_times": char["overlays"]["_event_fit_times"],
        "_event_fit_values": char["overlays"]["_event_fit_values"],
        **blanked_ov,
    }


# ---------------------------------------------------------------------------
# Registry wrapper
# ---------------------------------------------------------------------------


@AnalysisRegistry.register(
    name="synaptic_charge",
    label="Synaptic Charge (AUC)",
    expects_list=False,
    supported_channel_units=("pA", "nA", "uA", "A", "mV", "V", "uV"),
    requires_secondary_channel=_OPTIONAL_EVENT_TTL_CHANNEL,
    ui_params=[
        {
            "name": "stim_timing_mode",
            "label": "Stimulus Timing:",
            "type": "choice",
            "choices": ["None (Spontaneous)", "Manual (Onset + Frequency)", "From TTL Channel"],
            "default": "None (Spontaneous)",
        },
        {
            "name": "ttl_threshold",
            "label": "TTL Threshold (V):",
            "type": "float",
            "default": 2.5,
            "min": -1e9,
            "max": 1e9,
            "decimals": 3,
            "visible_when": {"param": "stim_timing_mode", "value": "From TTL Channel"},
        },
        {
            "name": "stim_start_s",
            "label": "First Stim Onset (s):",
            "type": "float",
            "default": 0.1,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "visible_when": {"param": "stim_timing_mode", "value": "Manual (Onset + Frequency)"},
        },
        {
            "name": "stim_frequency_hz",
            "label": "Stim Frequency (Hz):",
            "type": "float",
            "default": 10.0,
            "min": 0.01,
            "max": 1000.0,
            "decimals": 2,
            "visible_when": {"param": "stim_timing_mode", "value": "Manual (Onset + Frequency)"},
        },
        {
            "name": "n_pulses",
            "label": "Number of Pulses:",
            "type": "int",
            "default": 20,
            "min": 1,
            "max": 1000,
            "visible_when": {"param": "stim_timing_mode", "value": "Manual (Onset + Frequency)"},
        },
        {
            "name": "baseline_method",
            "label": "Baseline Method:",
            "type": "choice",
            "choices": ["Pre-Window", "Extrapolated Decay", "Per-Trial (Recording Start)", "Global"],
            "default": "Pre-Window",
            "tooltip": (
                "Pre-Window uses a local pre-window segment before Search Window Start; "
                "Extrapolated Decay extrapolates prior event/post-spike exponential decay; "
                "Per-Trial (Recording Start) anchors at recording start; Global uses trace mean."
            ),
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
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Start of the event search window in seconds.",
        },
        {
            "name": "window_end",
            "label": "Search Window End (s):",
            "type": "float",
            "default": 0.25,
            "min": -1e9,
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
            "tooltip": "Legacy: full pre-window duration (superseded by Pre-Window Baseline).",
            "hidden": True,
        },
        {
            "name": "local_baseline_window_ms",
            "label": "Pre-Window Baseline (ms):",
            "type": "float",
            "default": 10.0,
            "min": -5000.0,
            "max": 5000.0,
            "decimals": 1,
            "tooltip": (
                "Duration (ms) immediately BEFORE Search Window Start averaged as local baseline "
                "(both +10 and -10 use the 10 ms preceding window start)."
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
        {
            "name": "extend_to_baseline",
            "label": "Extend Fit & AUC to Baseline",
            "type": "bool",
            "default": False,
            "tooltip": "Extend each fitted synaptic decay curve down to baseline and integrate full fitted AUC.",
        },
        {
            "name": "ignore_spikes",
            "label": "Ignore Spikes",
            "type": "bool",
            "default": False,
            "tooltip": (
                "Mask suprathreshold action potentials / escape spikes and either reconstruct "
                "underlying PSPs or keep subthreshold events."
            ),
        },
        {
            "name": "spiked_event_mode",
            "label": "Spiked Responses:",
            "type": "choice",
            "choices": [
                "Spike Tail Subtracted (Fit to Baseline)",
                "Sharp Vertical Cut",
                "Exclude Spiked Windows (Subthreshold Only)",
            ],
            "default": "Spike Tail Subtracted (Fit to Baseline)",
            "visible_when": {"param": "ignore_spikes", "value": True},
        },
        {
            "name": "spike_cutoff",
            "label": "Spike Cutoff (mV/pA):",
            "type": "float",
            "default": -20.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 2,
            "default_by_clamp_mode": {"current_clamp": -20.0, "voltage_clamp": -1000.0},
            "visible_when": {"param": "ignore_spikes", "value": True},
        },
        {
            "name": "spike_pad_mode",
            "label": "Post-Spike Window:",
            "type": "choice",
            "choices": ["Auto (Derivative Knee)", "Manual (ms)"],
            "default": "Auto (Derivative Knee)",
            "visible_when": {"param": "ignore_spikes", "value": True},
        },
        {
            "name": "spike_pad_ms",
            "label": "Spike Post-Mask (ms):",
            "type": "float",
            "default": 8.0,
            "min": 0.5,
            "max": 100.0,
            "decimals": 1,
            "visible_when": [
                {"param": "ignore_spikes", "value": True},
                {"param": "spike_pad_mode", "value": "Manual (ms)"},
            ],
        },
        *SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    ],
    plots=[
        {
            "type": "interactive_region",
            "data": ["window_start", "window_end"],
            "color": "blue",
        },
        {"type": "vlines", "data": "_stim_onsets"},
        {"type": "blanked_spike_overlay"},
        {
            "type": "fill_between",
            "x": "_int_x",
            "y1": "_int_y",
            "y2": "_baseline",
        },
        {
            "type": "baseline_curve_overlay",
            "times_key": "_baseline_curve_x",
            "values_key": "_baseline_curve_y",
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
            "role": "primary",
            "symbol": "star",
            "size": 13,
        },
        {"type": "artifact_overlay"},
    ],
)
def run_synaptic_charge_wrapper(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Registry wrapper for synaptic charge / postsynaptic AUC analysis."""
    stim_arr, stim_warnings = resolve_optional_event_stim_onsets(time, kwargs)
    det_m = str(kwargs.get("detection_method", "Absolute Peak"))
    pol_hint = "negative" if det_m == "Negative Peak" else "positive"
    work_data, _, art_mask, _, _, art_diag = prepare_artifact_corrected_trace_and_masks(
        data, time, sampling_rate, pol_hint, kwargs, stim_onsets_s=stim_arr
    )
    out = calculate_synaptic_charge(
        data=work_data,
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
        ignore_spikes=bool(kwargs.get("ignore_spikes", False)),
        spike_cutoff=float(kwargs.get("spike_cutoff", -20.0)),
        spike_pad_ms=float(kwargs.get("spike_pad_ms", 8.0)),
        spiked_event_mode=str(kwargs.get("spiked_event_mode", "Spike Tail Subtracted (Fit to Baseline)")),
        spike_pad_mode=str(kwargs.get("spike_pad_mode", "Auto (Derivative Knee)")),
        extend_to_baseline=bool(kwargs.get("extend_to_baseline", False)),
        stim_onsets=stim_arr,
    )
    if art_mask is not None or art_diag:
        target_m = out["metrics"] if isinstance(out.get("metrics"), dict) else out
        target_m["artifact_mask"] = art_mask
        target_m.update(art_diag)
    if stim_warnings:
        out["warnings"] = list(out.get("warnings", [])) + stim_warnings
    return out
