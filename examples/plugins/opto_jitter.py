# examples/plugins/opto_jitter.py
# -*- coding: utf-8 -*-
"""
Example Synaptipy Plugin: Optogenetic / Evoked Latency Jitter.

Measures the trial-to-trial variability (sample standard deviation, jitter) in
the latency from TTL stimulus pulses to evoked spikes or postsynaptic peak
deflections across sweeps (Sabatini & Regehr, 1999, Annu. Rev. Physiol.
61:521-542, doi:10.1146/annurev.physiol.61.1.521; Boyden et al., 2005, Nat.
Neurosci. 8:1263-1268, doi:10.1038/nn1525).

Usage
-----
This file is automatically discovered when placed in either:
- ``examples/plugins/`` (loaded out-of-the-box by Synaptipy)
- ``~/.synaptipy/plugins/`` (user copy, takes precedence over example)

The plugin requires a secondary channel carrying the TTL/digital stimulus
signal in addition to the primary signal channel.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from synaptipy.core.analysis.evoked_responses import _scan_evoked_pulse_peaks, extract_ttl_epochs
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.analysis.synaptic_events import (
    SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    build_blanked_spike_overlays,
    build_spike_exclusion_mask,
    characterize_detected_events,
    compute_baseline_curves_for_events,
)
from synaptipy.core.artifact_subtraction import subtract_stimulus_artifacts_analyseppr

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Part 1 - Pure analysis logic (no GUI imports)
# ---------------------------------------------------------------------------


def _first_spike_crossing_offset(
    v_trace: np.ndarray,
    win_start: int,
    win_end: int,
    spike_threshold: float,
) -> float:
    """Return sub-sample offset from ``win_start`` of first upward threshold crossing, or NaN."""
    window = v_trace[win_start:win_end]
    if window.size == 0:
        return float("nan")
    prev_val = float(v_trace[win_start - 1]) if win_start > 0 else float("-inf")
    padded = np.concatenate(([prev_val], window))
    upward = np.where((padded[:-1] <= spike_threshold) & (padded[1:] > spike_threshold))[0]
    if upward.size == 0:
        return float("nan")
    idx = int(upward[0])
    v0 = float(padded[idx])
    v1 = float(padded[idx + 1])
    if np.isfinite(v0) and v1 > v0:
        frac = (spike_threshold - v0) / (v1 - v0)
        return float(max(0.0, idx - 1.0 + frac))
    return float(idx)


def _peak_deflection_offset(
    v_trace: np.ndarray,
    ttl_onset_idx: int,
    win_start: int,
    win_end: int,
    sampling_rate: float,
) -> float:
    """Return sample offset from ``win_start`` of a prominent evoked EPSP/EPSC peak, or NaN."""
    window = v_trace[win_start:win_end]
    if window.size < 2:
        return float("nan")
    base_samples = max(5, int(round(0.010 * sampling_rate)))
    b0 = max(0, ttl_onset_idx - base_samples)
    b1 = max(b0 + 1, ttl_onset_idx)
    base_seg = v_trace[b0:b1]
    base_mean = float(np.mean(base_seg)) if base_seg.size > 0 else float(v_trace[0])
    base_sd = float(np.std(base_seg)) if base_seg.size > 1 else 0.0
    noise_floor = max(base_sd * 3.5, 0.25)

    centered = window - base_mean
    local_idx = int(np.argmax(np.abs(centered)))
    prominence = float(abs(centered[local_idx]))
    if not np.isfinite(prominence) or prominence < noise_floor:
        return float("nan")
    return float(local_idx)


def _resolve_time_vector(time: Any, n_samples: int, sampling_rate: float) -> np.ndarray:
    """Resolve 1-D time vector of length ``n_samples`` from ndarray or multi-trial list."""
    cand = None
    if isinstance(time, (list, tuple)) and len(time) > 0 and time[0] is not None:
        cand = np.asarray(time[0], dtype=float).ravel()
    elif time is not None:
        try:
            cand = np.asarray(time, dtype=float).ravel()
        except (TypeError, ValueError):
            cand = None
    if cand is not None and cand.size >= n_samples:
        return cand[:n_samples]
    return np.arange(n_samples, dtype=float) / float(sampling_rate)


def _detect_ttl_onset_indices(
    ttl_sweep: np.ndarray,
    t_vec: np.ndarray,
    ttl_threshold: float,
) -> np.ndarray:
    """Return sample indices of rising TTL edges using adaptive midpoint fallback."""
    onsets_s, _ = extract_ttl_epochs(ttl_sweep, t_vec, threshold=ttl_threshold, auto_threshold=True)
    if onsets_s is None or len(onsets_s) == 0:
        return np.array([], dtype=int)
    idx = np.searchsorted(t_vec, onsets_s, side="left")
    return np.clip(idx, 0, len(ttl_sweep) - 1).astype(int)


def _resolve_sweep_onset_indices(
    sweep_idx: int,
    secondary_data: Optional[np.ndarray],
    t_vec: np.ndarray,
    ttl_threshold: float,
    manual_onsets_s: Optional[np.ndarray],
    n_samples: int,
) -> np.ndarray:
    """Resolve sample indices of stimulus onsets for a single sweep from manual timestamps or TTL."""
    if manual_onsets_s is not None:
        return np.clip(np.searchsorted(t_vec, manual_onsets_s, side="left"), 0, n_samples - 1).astype(int)
    if secondary_data is not None:
        return _detect_ttl_onset_indices(secondary_data[sweep_idx], t_vec, ttl_threshold)
    return np.array([], dtype=int)


def _scan_mode_latencies(
    data: np.ndarray,
    secondary_data: Optional[np.ndarray],
    t_vec: np.ndarray,
    ttl_threshold: float,
    search_start_samples: int,
    search_end_samples: int,
    spike_threshold: float,
    sampling_rate: float,
    mode: str,
    manual_onsets_s: Optional[np.ndarray] = None,
    ignore_spikes: bool = False,
) -> Tuple[List[float], List[int], int, List[float]]:
    """Collect ``(latencies_ms, event_indices, n_stim_events, canonical_onsets_s)``."""
    n_sweeps, n_samples = data.shape
    dt = 1.0 / sampling_rate
    latencies_ms: List[float] = []
    event_numbers: List[int] = []
    canonical_onsets: List[float] = []
    n_stim_events = 0
    stim_counter = 0
    use_peak_offset = bool(mode == "Peak Deflection" or ignore_spikes)

    for sweep_idx in range(n_sweeps):
        onset_indices = _resolve_sweep_onset_indices(
            sweep_idx, secondary_data, t_vec, ttl_threshold, manual_onsets_s, n_samples
        )
        if onset_indices.size == 0:
            continue
        if not canonical_onsets:
            canonical_onsets = [float(t_vec[i]) for i in onset_indices]

        sp_mask = (
            build_spike_exclusion_mask(data[sweep_idx], sampling_rate, spike_cutoff=spike_threshold)[0]
            if ignore_spikes
            else None
        )
        for pos_i, ttl_onset_idx in enumerate(onset_indices):
            stim_counter += 1
            n_stim_events += 1
            next_onset_idx = int(onset_indices[pos_i + 1]) if pos_i + 1 < len(onset_indices) else n_samples
            win_start = max(0, int(ttl_onset_idx) + search_start_samples)
            win_end = min(n_samples, next_onset_idx, int(ttl_onset_idx) + search_end_samples)
            if win_end <= win_start or (sp_mask is not None and np.any(sp_mask[win_start:win_end])):
                continue

            offset = (
                _peak_deflection_offset(data[sweep_idx], int(ttl_onset_idx), win_start, win_end, sampling_rate)
                if use_peak_offset
                else _first_spike_crossing_offset(data[sweep_idx], win_start, win_end, spike_threshold)
            )
            if np.isnan(offset):
                continue
            latencies_ms.append(((win_start - int(ttl_onset_idx)) + offset) * dt * 1000.0)
            event_numbers.append(sweep_idx + 1 if onset_indices.size == 1 else stim_counter)

    return latencies_ms, event_numbers, n_stim_events, canonical_onsets


def _build_main_plot_overlays(
    mean_trace: np.ndarray,
    t_vec: np.ndarray,
    canonical_onsets: List[float],
    eff_start_s: float,
    search_end: float,
    spike_threshold: float,
    sampling_rate: float,
    mode_used: str,
    baseline_window_ms: float = 10.0,
    baseline_mode: str = "Extrapolated Decay",
    ignore_spikes: bool = False,
    spiked_event_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
    spike_pad_mode: str = "Auto (Derivative Knee)",
    spike_pad_ms: float = 8.0,
    extend_to_baseline: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Compute main-plot trigger lines, baseline curve, Matplotlib Orange overlays, and evoked kinetics."""
    if ignore_spikes and canonical_onsets:
        pol_guess = (
            "negative"
            if float(np.min(mean_trace) - np.median(mean_trace))
            < -abs(float(np.max(mean_trace) - np.median(mean_trace)))
            else "positive"
        )
        scan = _scan_evoked_pulse_peaks(
            data=mean_trace,
            time=t_vec,
            sampling_rate=sampling_rate,
            stim_onsets=np.asarray(canonical_onsets, dtype=float),
            eff_pol=pol_guess,
            window_ms=max(5.0, search_end * 1000.0),
            blank_ms=max(0.0, eff_start_s * 1000.0),
            pre_stim_ms=baseline_window_ms,
            baseline_mode=baseline_mode,
            ignore_spikes=True,
            spike_cutoff=spike_threshold,
            spike_pad_ms=spike_pad_ms,
            spiked_event_mode=spiked_event_mode,
            spike_pad_mode=spike_pad_mode,
            extend_to_baseline=extend_to_baseline,
        )
        char = scan["ev_char"]
        bl_bundle = scan["bl_bundle"]
        overlays = {
            "_stim_onsets": canonical_onsets,
            "_baseline_curve_x": bl_bundle["_baseline_curve_x"],
            "_baseline_curve_y": bl_bundle["_baseline_curve_y"],
            "_baseline_calc_windows": bl_bundle.get("_baseline_calc_windows"),
            "_window_starts_s": list(char["overlays"]["_event_window_starts_s"]),
            "_window_ends_s": list(char["overlays"]["_event_window_ends_s"]),
            "_detected_times": list(char["arrays"]["event_times"]),
            "_detected_amps": list(char["arrays"]["event_peaks"]),
            "_event_int_x": char["overlays"]["_event_int_x"],
            "_event_int_y": char["overlays"]["_event_int_y"],
            "_event_int_base": char["overlays"]["_event_int_base"],
            "_event_fit_times": char["overlays"]["_event_fit_times"],
            "_event_fit_values": char["overlays"]["_event_fit_values"],
            **scan["blanked_overlays"],
        }
        return overlays, char

    t_end = float(t_vec[-1]) if t_vec.size > 0 else 0.0
    win_starts: List[float] = []
    win_ends: List[float] = []
    det_times: List[float] = []
    det_amps: List[float] = []
    peak_indices: List[int] = []
    base_vals: List[float] = []
    matched_onsets: List[float] = []
    sp_mask, _, sp_eps = (np.zeros(len(mean_trace), dtype=bool), 0, [])
    bl_samples = max(5, int(round((abs(float(baseline_window_ms)) / 1000.0) * sampling_rate)))

    for i, onset_s in enumerate(canonical_onsets):
        next_s = canonical_onsets[i + 1] if i + 1 < len(canonical_onsets) else t_end
        ws = min(t_end, onset_s + eff_start_s)
        we = min(t_end, next_s, onset_s + search_end)
        if we <= ws:
            continue
        i_on = int(np.searchsorted(t_vec, onset_s, side="left"))
        i0 = int(np.searchsorted(t_vec, ws, side="left"))
        i1 = max(i0 + 1, min(len(mean_trace), int(np.searchsorted(t_vec, we, side="right"))))
        if ignore_spikes and np.any(sp_mask[i0:i1]):
            continue
        seg = mean_trace[i0:i1]
        if seg.size == 0:
            continue

        win_starts.append(float(ws))
        win_ends.append(float(we))
        b0 = max(0, i_on - bl_samples)
        base_val = float(np.mean(mean_trace[b0 : max(b0 + 1, i_on)]))
        pk_idx = i0 + int(np.argmax(np.abs(seg - base_val)))

        if mode_used == "Threshold Crossing" and not ignore_spikes:
            off = _first_spike_crossing_offset(mean_trace, i0, i1, spike_threshold)
            pick_idx = min(len(mean_trace) - 1, i0 + int(round(off))) if np.isfinite(off) else pk_idx
            pk_idx = i0 + int(np.argmax(seg))
        else:
            pick_idx = pk_idx

        det_times.append(float(t_vec[pick_idx]))
        det_amps.append(float(mean_trace[pick_idx]))
        peak_indices.append(int(pk_idx))
        base_vals.append(base_val)
        matched_onsets.append(float(onset_s))

    net_deflection = (
        float(np.mean([mean_trace[p] - b for p, b in zip(peak_indices, base_vals)])) if peak_indices else 1.0
    )
    pol = "negative" if net_deflection < 0.0 else "positive"
    pk_arr = np.asarray(peak_indices, dtype=int)
    on_arr = np.asarray(matched_onsets, dtype=float)
    first_canon = float(canonical_onsets[0]) if len(canonical_onsets) > 0 else None
    bl_bundle = compute_baseline_curves_for_events(
        data=mean_trace,
        time=t_vec,
        sampling_rate=sampling_rate,
        peak_indices=pk_arr,
        polarity=pol,
        baseline_mode=baseline_mode,
        stim_onsets_s=on_arr,
        paired_stim=True,
        pre_stim_ms=abs(baseline_window_ms),
        spike_episodes=sp_eps,
        exclusion_mask=(sp_mask if ignore_spikes else None),
        first_stim_s=first_canon,
    )
    char = characterize_detected_events(
        data=mean_trace,
        time=t_vec,
        sampling_rate=sampling_rate,
        peak_indices=pk_arr,
        polarity=pol,
        local_baselines=bl_bundle["local_baselines"],
        baseline_curves=bl_bundle["baseline_curves"],
        stim_onsets_s=on_arr,
        paired_stim=True,
        max_decay_ms=max(50.0, search_end * 1000.0),
        exclusion_mask=(sp_mask if ignore_spikes else None),
        extend_to_baseline=extend_to_baseline,
        baseline_bundle=bl_bundle,
    )
    blanked_ov = build_blanked_spike_overlays(mean_trace, t_vec, None)

    overlays: Dict[str, Any] = {
        "_stim_onsets": canonical_onsets,
        "_baseline_curve_x": bl_bundle["_baseline_curve_x"],
        "_baseline_curve_y": bl_bundle["_baseline_curve_y"],
        "_baseline_calc_windows": bl_bundle.get("_baseline_calc_windows"),
        "_window_starts_s": win_starts,
        "_window_ends_s": win_ends,
        "_detected_times": det_times,
        "_detected_amps": det_amps,
        "_event_int_x": char["overlays"]["_event_int_x"],
        "_event_int_y": char["overlays"]["_event_int_y"],
        "_event_int_base": char["overlays"]["_event_int_base"],
        "_event_fit_times": char["overlays"]["_event_fit_times"],
        "_event_fit_values": char["overlays"]["_event_fit_values"],
        **blanked_ov,
    }
    return overlays, char


def _coerce_sweep_matrix(raw: Any, label: str) -> tuple:
    """Convert a 1-D/2-D ndarray or list of 1-D sweeps into a 2-D float array without ValueError on ragged sweeps."""
    if raw is None:
        return None, f"Empty {label}", False
    if isinstance(raw, (list, tuple)):
        if len(raw) == 0:
            return np.array([], dtype=float), None, True
        sweeps = [np.asarray(sw, dtype=float).ravel() for sw in raw if sw is not None]
        if not sweeps:
            return np.array([], dtype=float), None, True
        lengths = [sw.size for sw in sweeps]
        min_len, max_len = min(lengths), max(lengths)
        if min_len == 0:
            return np.array([], dtype=float), None, True
        if min_len != max_len:
            if min_len < 2:
                return (
                    None,
                    f"Ragged sweep lengths in {label} have fewer than 2 common samples (min={min_len}, max={max_len})",
                    True,
                )
            log.warning(
                "Opto jitter: ragged sweep lengths in %s (min=%d, max=%d); truncating to %d samples.",
                label,
                min_len,
                max_len,
                min_len,
            )
            sweeps = [sw[:min_len] for sw in sweeps]
        return np.vstack(sweeps), None, True

    try:
        arr = np.asarray(raw, dtype=float)
    except ValueError as exc:
        return None, f"Invalid {label}: {exc}", False
    return arr, None, False


def calculate_opto_jitter(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    secondary_data: np.ndarray,
    ttl_threshold: float,
    search_start: float,
    search_end: float,
    spike_threshold: float,
    blanking_window: float = 1.0,
    detection_mode: str = "Threshold Crossing",
    use_ttl: bool = True,
    stim_start_s: float = 0.1,
    stim_frequency_hz: float = 10.0,
    n_pulses: int = 1,
    baseline_window_ms: float = 10.0,
    baseline_mode: str = "Extrapolated Decay",
    ignore_spikes: bool = False,
    spiked_event_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
    spike_pad_mode: str = "Auto (Derivative Knee)",
    spike_pad_ms: float = 8.0,
    extend_to_baseline: bool = True,
) -> Dict[str, Any]:
    """Compute per-stimulus response latencies from TTL or manual onset + frequency and return jitter."""
    data, data_err, data_was_list = _coerce_sweep_matrix(data, "data array")
    if data_err:
        return {"error": data_err}
    if data is None or data.size == 0:
        return {"error": "Empty data array"}
    if data.ndim == 1:
        data = data[np.newaxis, :]
    n_sweeps, n_samples = data.shape
    t_vec = _resolve_time_vector(time, n_samples, sampling_rate)

    manual_onsets: Optional[np.ndarray] = None
    if use_ttl:
        secondary_data, sec_err, sec_was_list = _coerce_sweep_matrix(secondary_data, "secondary (TTL) channel")
        if sec_err:
            return {"error": sec_err}
        if secondary_data is None or secondary_data.size == 0:
            return {"error": "Empty secondary (TTL) channel"}
        if secondary_data.ndim == 1:
            secondary_data = secondary_data[np.newaxis, :]
        if (
            (data_was_list or sec_was_list)
            and data.shape[0] == secondary_data.shape[0]
            and data.shape[1] != secondary_data.shape[1]
        ):
            common_samples = min(data.shape[1], secondary_data.shape[1])
            if common_samples < 2:
                return {"error": f"Shape mismatch: data {data.shape} vs TTL {secondary_data.shape}"}
            data = data[:, :common_samples]
            secondary_data = secondary_data[:, :common_samples]
            n_sweeps, n_samples = data.shape
            t_vec = t_vec[:n_samples]
        if secondary_data.shape != data.shape:
            return {"error": f"Shape mismatch: data {data.shape} vs TTL {secondary_data.shape}"}
    else:
        n_req = max(1, int(n_pulses))
        if n_req >= 2 and stim_frequency_hz <= 0.0:
            return {"error": "Stimulus frequency must be > 0 Hz"}
        isi = (1.0 / stim_frequency_hz) if (n_req >= 2 and stim_frequency_hz > 0.0) else 0.0
        cand_on = np.array([stim_start_s + i * isi for i in range(n_req)], dtype=float)
        manual_onsets = cand_on[cand_on < float(t_vec[-1])]
        if manual_onsets.size == 0:
            return {"error": "No manual stimulus onsets lie within the recording duration"}
        secondary_data = None

    effective_search_start_s = max(search_start, max(0.0, blanking_window / 1000.0))
    search_start_samples = int(round(effective_search_start_s * sampling_rate))
    search_end_samples = int(round(search_end * sampling_rate))

    primary_mode = "Peak Deflection" if (detection_mode == "Peak Deflection" or ignore_spikes) else "Threshold Crossing"
    latencies_ms, sweep_numbers, n_stim_events, canonical_onsets = _scan_mode_latencies(
        data,
        secondary_data,
        t_vec,
        ttl_threshold,
        search_start_samples,
        search_end_samples,
        spike_threshold,
        sampling_rate,
        primary_mode,
        manual_onsets_s=manual_onsets,
        ignore_spikes=ignore_spikes,
    )
    mode_used = primary_mode

    if len(latencies_ms) < 2 and detection_mode == "Auto (Spikes or Peak)" and n_stim_events > 0 and not ignore_spikes:
        peak_lat, peak_nums, _, peak_onsets = _scan_mode_latencies(
            data,
            secondary_data,
            t_vec,
            ttl_threshold,
            search_start_samples,
            search_end_samples,
            spike_threshold,
            sampling_rate,
            "Peak Deflection",
            manual_onsets_s=manual_onsets,
            ignore_spikes=ignore_spikes,
        )
        if len(peak_lat) >= 2:
            latencies_ms = peak_lat
            sweep_numbers = peak_nums
            canonical_onsets = peak_onsets or canonical_onsets
            mode_used = "Peak Deflection"

    denom_events = n_stim_events if n_stim_events > 0 else n_sweeps
    overlays, ev_char = _build_main_plot_overlays(
        np.mean(data, axis=0),
        t_vec,
        canonical_onsets,
        effective_search_start_s,
        search_end,
        spike_threshold,
        sampling_rate,
        mode_used,
        baseline_window_ms=baseline_window_ms,
        baseline_mode=baseline_mode,
        ignore_spikes=ignore_spikes,
        spiked_event_mode=spiked_event_mode,
        spike_pad_mode=spike_pad_mode,
        spike_pad_ms=spike_pad_ms,
        extend_to_baseline=extend_to_baseline,
    )

    if len(latencies_ms) < 2:
        n_detected = len(latencies_ms)
        n_failures = max(0, denom_events - n_detected)
        return {
            "error": (
                f"Too few stimuli with detected responses ({n_detected}/{denom_events}) "
                "to compute jitter - need at least 2."
            ),
            "metrics": {
                "Success Count": n_detected,
                "Failure Count": n_failures,
                "Response Probability (%)": (round(n_detected / denom_events * 100.0, 2) if n_stim_events > 0 else 0.0),
            },
            **overlays,
        }

    lat_arr = np.array(latencies_ms, dtype=float)
    jitter_val = float(np.std(lat_arr, ddof=1))
    mean_latency = float(np.mean(lat_arr))
    n_failures = max(0, denom_events - len(latencies_ms))
    resp_prob_pct = round(len(latencies_ms) / max(denom_events, 1) * 100.0, 2)

    cs = ev_char["summary"]
    return {
        "module_used": "opto_jitter",
        "metrics": {
            "Jitter_ms": round(jitter_val, 4),
            "Mean_Latency_ms": round(mean_latency, 4),
            "Mean_Stim_To_Peak_ms": (
                round(float(cs["mean_stim_to_peak_ms"]), 4)
                if np.isfinite(cs.get("mean_stim_to_peak_ms", np.nan))
                else None
            ),
            "Mean_Rise_Time_ms": (
                round(float(cs["mean_rise_time_ms"]), 4) if np.isfinite(cs["mean_rise_time_ms"]) else None
            ),
            "Mean_Tau_Rise_ms": (
                round(float(cs["mean_tau_rise_ms"]), 4) if np.isfinite(cs["mean_tau_rise_ms"]) else None
            ),
            "Mean_Decay_Time_ms": (
                round(float(cs["mean_decay_time_ms"]), 4) if np.isfinite(cs["mean_decay_time_ms"]) else None
            ),
            "Mean_Tau_Decay_ms": (
                round(float(cs["mean_tau_decay_ms"]), 4) if np.isfinite(cs["mean_tau_decay_ms"]) else None
            ),
            "Mean_FWHM_ms": round(float(cs["mean_fwhm_ms"]), 4) if np.isfinite(cs["mean_fwhm_ms"]) else None,
            "Mean_AUC": round(float(cs["mean_auc"]), 4) if np.isfinite(cs["mean_auc"]) else None,
            "N_Sweeps_Detected": len(latencies_ms),
            "Success Count": len(latencies_ms),
            "Failure Count": n_failures,
            "Response Probability (%)": resp_prob_pct,
            "Detection_Mode_Used": mode_used,
            **ev_char["arrays"],
        },
        "_sweep_numbers": np.array(sweep_numbers, dtype=float),
        "_latencies": lat_arr,
        **overlays,
    }


# ---------------------------------------------------------------------------
# Part 2 - Registry wrapper
# ---------------------------------------------------------------------------


def _resolve_jitter_onsets_for_subtraction(
    secondary_data: Any,
    t_vec: np.ndarray,
    n_samples: int,
    kwargs: Dict[str, Any],
) -> Optional[np.ndarray]:
    """Resolve TTL or manual stimulus onset times for pre-jitter AnalysePPR subtraction."""
    if bool(kwargs.get("use_ttl", True)):
        sec_0 = None
        if isinstance(secondary_data, (list, tuple)) and len(secondary_data) > 0:
            sec_0 = np.asarray(secondary_data[0], dtype=float)
        elif isinstance(secondary_data, np.ndarray) and secondary_data.size > 0:
            sec_0 = secondary_data[0] if secondary_data.ndim == 2 else secondary_data
        if sec_0 is not None and sec_0.size == n_samples:
            onsets_s, _ = extract_ttl_epochs(
                sec_0, t_vec, threshold=float(kwargs.get("ttl_threshold", 2.5)), auto_threshold=True
            )
            return onsets_s
        return None
    s0 = float(kwargs.get("stim_start_s", 0.1))
    fq = max(0.01, float(kwargs.get("stim_frequency_hz", 10.0)))
    npul = max(1, int(kwargs.get("n_pulses", 1)))
    return np.asarray([s0 + i / fq for i in range(npul)], dtype=float)


def _condition_opto_jitter_traces(
    data: Any,
    time: Any,
    sampling_rate: float,
    secondary_data: Any,
    kwargs: Dict[str, Any],
) -> Tuple[Any, Optional[np.ndarray]]:
    """Optionally apply AnalysePPR stimulus-artefact subtraction across single or multi-sweep jitter input."""
    if not bool(kwargs.get("reject_artifacts", False)):
        return data, None
    method = str(kwargs.get("artifact_rejection_method", "AnalysePPR (Wavelet + Bi-Exp Subtraction)")).lower()
    if "slope" in method:
        return data, None

    is_list = isinstance(data, (list, tuple))
    if is_list:
        if len(data) == 0 or len({len(np.asarray(tr)) for tr in data}) != 1:
            return data, None
        mat = np.vstack([np.asarray(tr, dtype=float) for tr in data])
    else:
        arr = np.asarray(data, dtype=float)
        mat = arr[None, :] if arr.ndim == 1 else arr
    n_samples = mat.shape[-1]
    t_vec = _resolve_time_vector(time, n_samples, sampling_rate)
    onsets_s = _resolve_jitter_onsets_for_subtraction(secondary_data, t_vec, n_samples, kwargs)

    sub_out = subtract_stimulus_artifacts_analyseppr(
        data=mat,
        time=t_vec,
        sampling_rate=sampling_rate,
        stim_onsets_s=onsets_s,
        upsampling=int(kwargs.get("artifact_upsampling", 10)),
        artefact_polarity=kwargs.get("artifact_polarity", "auto"),
        pass2_correction=("pass-2" in method or "pass2" in method),
        slope_threshold_for_auto=float(kwargs.get("artifact_slope_threshold", 20.0)),
    )
    if not bool(sub_out["applied"]):
        return data, None
    corr = sub_out["corrected_data"]
    if is_list:
        return [corr[i] for i in range(corr.shape[0])], sub_out["artifact_mask"]
    return (corr[0] if np.asarray(data).ndim == 1 else corr), sub_out["artifact_mask"]


@AnalysisRegistry.register(
    name="opto_jitter",
    label="Opto Latency Jitter",
    expects_list=True,
    requires_multi_trial=True,
    manual_stimulus_timing={"param": "use_ttl", "manual_value": False},
    requires_secondary_channel={
        "param_name": "secondary_data",
        "label": "TTL / Stimulus Channel:",
        "tooltip": "Select the TTL channel (or untick 'Detect Stim from TTL' for manual stimulus timing).",
    },
    protocol_requirements={
        "families": ("single_stim", "paired_pulse", "stimulus_train", "optogenetic"),
        "requires_stimulus_timing": True,
        "requires_multi_trial": True,
        "description": "Verified stimulus timing across repeated sweeps",
    },
    ui_params=[
        {
            "name": "use_ttl",
            "label": "Detect Stim from TTL:",
            "type": "bool",
            "default": True,
            "tooltip": "Detect stimulus onsets from the TTL channel above, or disable for manual onset + frequency.",
        },
        {
            "name": "ttl_threshold",
            "label": "TTL Threshold (V/mV):",
            "type": "float",
            "default": 2.5,
            "min": -10000.0,
            "max": 10000.0,
            "decimals": 3,
            "tooltip": "TTL rising-edge threshold (auto-scales to midpoint if channel is recorded in mV).",
            "visible_when": {"param": "use_ttl", "value": True},
        },
        {
            "name": "stim_start_s",
            "label": "First Stim Onset (s):",
            "type": "float",
            "default": 0.1,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "visible_when": {"param": "use_ttl", "value": False},
        },
        {
            "name": "stim_frequency_hz",
            "label": "Stim Frequency (Hz):",
            "type": "float",
            "default": 10.0,
            "min": 0.01,
            "max": 1000.0,
            "decimals": 2,
            "visible_when": {"param": "use_ttl", "value": False},
        },
        {
            "name": "n_pulses",
            "label": "Number of Pulses:",
            "type": "int",
            "default": 1,
            "min": 1,
            "max": 500,
            "visible_when": {"param": "use_ttl", "value": False},
        },
        {
            "name": "detection_mode",
            "label": "Detection Mode:",
            "type": "choice",
            "choices": ["Auto (Spikes or Peak)", "Threshold Crossing", "Peak Deflection"],
            "default": "Auto (Spikes or Peak)",
            "tooltip": (
                "Auto uses upward Spike Threshold crossing when suprathreshold spikes are present, "
                "falling back to evoked EPSP/EPSC peak latency for subthreshold responses."
            ),
        },
        {
            "name": "search_start",
            "label": "Search Window Start (s):",
            "type": "float",
            "default": 0.001,
            "min": 0.0,
            "max": 10.0,
            "decimals": 4,
            "tooltip": "Start of the response-search window relative to stimulus onset",
        },
        {
            "name": "search_end",
            "label": "Search Window End (s):",
            "type": "float",
            "default": 0.05,
            "min": 0.0,
            "max": 10.0,
            "decimals": 4,
            "tooltip": "End of the response-search window relative to stimulus onset",
        },
        {
            "name": "blanking_window",
            "label": "Artifact Blanking Window (ms):",
            "type": "float",
            "default": 1.0,
            "min": 0.0,
            "max": 50.0,
            "decimals": 2,
            "tooltip": "Duration (ms) immediately after stimulus onset ignored to exclude stimulus artifacts.",
        },
        {
            "name": "baseline_mode",
            "label": "Baseline Mode:",
            "type": "choice",
            "choices": ["Extrapolated Decay", "Individual (Pre-Pulse)", "Per-Trial (Recording Start)"],
            "default": "Extrapolated Decay",
        },
        {
            "name": "baseline_window_ms",
            "label": "Pre-Stim Baseline (ms):",
            "type": "float",
            "default": 10.0,
            "min": -5000.0,
            "max": 5000.0,
            "decimals": 1,
        },
        {
            "name": "extend_to_baseline",
            "label": "Extend Fit & AUC to Baseline",
            "type": "bool",
            "default": True,
        },
        {
            "name": "ignore_spikes",
            "label": "Ignore Spikes",
            "type": "bool",
            "default": False,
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
            "name": "spike_threshold",
            "label": "Spike Threshold / Cutoff (mV):",
            "type": "float",
            "default": -20.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 2,
            "tooltip": "Voltage crossing level used for Threshold Crossing or Ignore Spikes exclusion.",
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
        {"type": "vlines", "data": "_stim_onsets"},
        {"type": "blanked_spike_overlay"},
        {"type": "fill_between", "x": "_event_int_x", "y1": "_event_int_y", "y2": "_event_int_base"},
        {"type": "baseline_curve_overlay", "times_key": "_baseline_curve_x", "values_key": "_baseline_curve_y"},
        {"type": "trace_overlay", "start_time": "_window_starts_s", "end_time": "_window_ends_s"},
        {"type": "event_fit_overlay", "times_key": "_event_fit_times", "values_key": "_event_fit_values"},
        {"type": "markers", "x": "_detected_times", "y": "_detected_amps", "role": "primary", "symbol": "d"},
        {"type": "artifact_overlay"},
        {
            "type": "popup_xy",
            "title": "Response Latency per Stimulus",
            "x": "_sweep_numbers",
            "y": "_latencies",
            "x_label": "Stimulus / Sweep Index",
            "y_label": "Latency (ms)",
        },
    ],
)
def run_opto_jitter_wrapper(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    **kwargs,
) -> Dict[str, Any]:
    """Registry wrapper for opto_jitter."""
    secondary_data = kwargs.get("secondary_data", np.array([]))
    work_data, art_mask = _condition_opto_jitter_traces(data, time, sampling_rate, secondary_data, kwargs)
    out = calculate_opto_jitter(
        data=work_data,
        time=time,
        sampling_rate=sampling_rate,
        secondary_data=secondary_data,
        ttl_threshold=float(kwargs.get("ttl_threshold", 2.5)),
        search_start=float(kwargs.get("search_start", 0.001)),
        search_end=float(kwargs.get("search_end", 0.05)),
        spike_threshold=float(kwargs.get("spike_threshold", -20.0)),
        blanking_window=float(kwargs.get("blanking_window", 1.0)),
        detection_mode=str(kwargs.get("detection_mode", "Auto (Spikes or Peak)")),
        use_ttl=bool(kwargs.get("use_ttl", True)),
        stim_start_s=float(kwargs.get("stim_start_s", 0.1)),
        stim_frequency_hz=float(kwargs.get("stim_frequency_hz", 10.0)),
        n_pulses=int(kwargs.get("n_pulses", 1)),
        baseline_window_ms=float(kwargs.get("baseline_window_ms", 10.0)),
        baseline_mode=str(kwargs.get("baseline_mode", "Extrapolated Decay")),
        ignore_spikes=bool(kwargs.get("ignore_spikes", False)),
        spiked_event_mode=str(kwargs.get("spiked_event_mode", "Spike Tail Subtracted (Fit to Baseline)")),
        spike_pad_mode=str(kwargs.get("spike_pad_mode", "Auto (Derivative Knee)")),
        spike_pad_ms=float(kwargs.get("spike_pad_ms", 8.0)),
        extend_to_baseline=bool(kwargs.get("extend_to_baseline", True)),
    )
    if art_mask is not None:
        target_m = out["metrics"] if isinstance(out.get("metrics"), dict) else out
        target_m["artifact_mask"] = art_mask
    return out
