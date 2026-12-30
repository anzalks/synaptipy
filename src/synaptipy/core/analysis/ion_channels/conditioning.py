# src/synaptipy/core/analysis/ion_channels/conditioning.py
# -*- coding: utf-8 -*-
"""
Command-voltage resolution, leak subtraction, clamp voltage-drop corrections,
and current-density normalization for voltage-clamp ion-channel analyses.

References
----------
- Armstrong, C. M., & Bezanilla, F. (1974). J. Gen. Physiol., 63(5), 533-552.
- Armstrong, C. M., & Gilly, W. F. (1992). Methods Enzymol., 207, 109-122.
- Neher, E. (1992). Methods Enzymol., 207, 123-131.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from synaptipy.core.analysis.ion_channels.models import compute_r_squared

_CURRENT_SCALE_TO_PA: Dict[str, float] = {
    "pa": 1.0,
    "picoampere": 1.0,
    "picoamperes": 1.0,
    "na": 1e3,
    "nanoampere": 1e3,
    "nanoamperes": 1e3,
    "ua": 1e6,
    "microampere": 1e6,
    "microamperes": 1e6,
    "ma": 1e9,
    "milliampere": 1e9,
    "milliamperes": 1e9,
    "a": 1e12,
    "amp": 1e12,
    "amps": 1e12,
    "ampere": 1e12,
    "amperes": 1e12,
}

_VOLTAGE_SCALE_TO_MV: Dict[str, float] = {
    "mv": 1.0,
    "millivolt": 1.0,
    "millivolts": 1.0,
    "v": 1e3,
    "volt": 1e3,
    "volts": 1e3,
    "uv": 1e-3,
    "microvolt": 1e-3,
    "microvolts": 1e-3,
}


def current_scale_to_pa(units: Optional[str]) -> float:
    """Return multiplier converting *units* into picoamperes (pA); defaults to 1.0."""
    u = str(units or "pA").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")
    return _CURRENT_SCALE_TO_PA.get(u, 1.0)


def voltage_scale_to_mv(units: Optional[str]) -> float:
    """Return multiplier converting *units* into millivolts (mV); defaults to 1.0."""
    u = str(units or "mV").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")
    return _VOLTAGE_SCALE_TO_MV.get(u, 1.0)


def normalize_sweep_lists(
    data_list: Any,
    time_list: Any,
    channel_units: Optional[str] = "pA",
) -> Tuple[List[np.ndarray], List[np.ndarray]]:
    """Coerce single/2-D/list sweep inputs into matching lists of 1-D float64 arrays in pA and seconds."""
    scale = current_scale_to_pa(channel_units)
    if isinstance(data_list, np.ndarray):
        sweeps = (
            [np.asarray(data_list, dtype=np.float64).ravel() * scale]
            if data_list.ndim == 1
            else [np.asarray(data_list[i], dtype=np.float64).ravel() * scale for i in range(data_list.shape[0])]
        )
    else:
        sweeps = [np.asarray(tr, dtype=np.float64).ravel() * scale for tr in (data_list or []) if tr is not None]

    if isinstance(time_list, np.ndarray):
        times = (
            [np.asarray(time_list, dtype=np.float64).ravel() for _ in range(len(sweeps))]
            if time_list.ndim == 1
            else [np.asarray(time_list[i], dtype=np.float64).ravel() for i in range(time_list.shape[0])]
        )
    else:
        raw_t = [np.asarray(t, dtype=np.float64).ravel() for t in (time_list or []) if t is not None]
        times = raw_t * len(sweeps) if len(raw_t) == 1 and len(sweeps) > 1 else raw_t

    n_common = min(len(sweeps), len(times))
    return sweeps[:n_common], times[:n_common]


def sample_sweeps_at_times(
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    sample_times_s: Sequence[float],
    channel_units: Optional[str] = "pA",
) -> Tuple[List[float], List[float]]:
    """Return ``(valid_times_s, raw_display_currents)`` sampled on each sweep in native *channel_units*."""
    inv_scale = 1.0 / max(current_scale_to_pa(channel_units), 1e-18)
    out_t: List[float] = []
    out_y: List[float] = []
    for tr, tv, ts in zip(sweeps_pa, times, sample_times_s):
        if tr.size == 0 or tv.size == 0 or not np.isfinite(float(ts)):
            continue
        idx = int(np.clip(np.searchsorted(tv, float(ts), side="left"), 0, len(tv) - 1))
        if idx > 0 and abs(float(tv[idx - 1]) - float(ts)) < abs(float(tv[idx]) - float(ts)):
            idx -= 1
        y_val = float(tr[idx]) * inv_scale
        if np.isfinite(y_val):
            out_t.append(float(tv[idx]))
            out_y.append(y_val)
    return out_t, out_y


def _mean_in_window(wave: np.ndarray, time_vec: np.ndarray, win_s: Tuple[float, float]) -> float:
    """Mean value of *wave* inside [win_s[0], win_s[1]], skipping initial 10% transient edge."""
    w0, w1 = float(win_s[0]), float(win_s[1])
    span = max(w1 - w0, 0.0)
    inner0 = w0 + 0.1 * span
    mask = (time_vec >= inner0) & (time_vec <= w1)
    if not np.any(mask):
        mask = (time_vec >= w0) & (time_vec <= w1)
    if not np.any(mask):
        return float(np.median(wave)) if wave.size else float("nan")
    return float(np.mean(wave[mask]))


def _reconstruct_abf_epoch_trials(
    abf_epochs: Any,
    num_sweeps: int,
    n_samples: int,
    holding_level: float = 0.0,
    pre_epoch_samples: int = 0,
    sweep_offset: int = 0,
) -> List[np.ndarray]:
    """Synthesize per-trial DAC waveforms from cached ABF EpochSections when available."""
    if not abf_epochs or num_sweeps <= 0 or n_samples <= 0:
        return []
    try:
        from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

        out: List[np.ndarray] = []
        start_idx = max(0, int(sweep_offset))
        for idx in range(start_idx, start_idx + num_sweeps):
            arr = NWBExporter._build_stim_from_abf_epochs(
                abf_epochs,
                idx,
                n_samples,
                holding_level=float(holding_level),
                pre_epoch_samples=int(pre_epoch_samples),
            )
            if arr is None:
                return []
            out.append(np.asarray(arr, dtype=np.float64))
        return out
    except Exception:
        return []


def resolve_command_waveforms(
    num_sweeps: int,
    time_list: Sequence[np.ndarray],
    *,
    v_source: str = "auto",
    secondary_v_trials: Optional[Sequence[np.ndarray]] = None,
    secondary_v_units: Optional[str] = "mV",
    dac_cmd_trials: Optional[Sequence[np.ndarray]] = None,
    dac_cmd_units: Optional[str] = None,
    abf_epochs: Any = None,
    abf_holding_level: float = 0.0,
    abf_pre_epoch_samples: int = 0,
    abf_sweep_offset: int = 0,
) -> Tuple[List[np.ndarray], str, bool]:
    """Return *(command_waveforms_mv, source_label, already_ljp_corrected)* using 3-tier priority."""
    src_req = str(v_source or "auto").strip().lower()

    if src_req in ("auto", "secondary_channel", "recorded_channel") and secondary_v_trials:
        if len(secondary_v_trials) == num_sweeps:
            v_scale = voltage_scale_to_mv(secondary_v_units)
            waves = [np.asarray(w, dtype=np.float64).ravel() * v_scale for w in secondary_v_trials]
            max_abs_mv = max((float(np.nanmax(np.abs(w))) for w in waves if w.size), default=0.0)
            if src_req != "auto" or max_abs_mv <= 500.0:
                return waves, "recorded_channel", False

    dac_is_voltage = str(dac_cmd_units or "mV").strip().lower() in _VOLTAGE_SCALE_TO_MV
    if src_req in ("auto", "dac_protocol", "file_protocol"):
        if dac_cmd_trials and len(dac_cmd_trials) == num_sweeps and dac_is_voltage:
            d_scale = voltage_scale_to_mv(dac_cmd_units)
            waves = [np.asarray(w, dtype=np.float64).ravel() * d_scale for w in dac_cmd_trials]
            return waves, "dac_protocol", False
        n_pts = len(time_list[0]) if time_list else 0
        epoch_waves = _reconstruct_abf_epoch_trials(
            abf_epochs,
            num_sweeps,
            n_pts,
            abf_holding_level,
            abf_pre_epoch_samples,
            sweep_offset=abf_sweep_offset,
        )
        if len(epoch_waves) == num_sweeps:
            return epoch_waves, "abf_epochs", False

    return [], "manual", False


def resolve_step_command_voltages(
    num_sweeps: int,
    time_list: Sequence[np.ndarray],
    step_window_s: Tuple[float, float],
    *,
    v_source: str = "auto",
    secondary_v_trials: Optional[Sequence[np.ndarray]] = None,
    secondary_v_units: Optional[str] = "mV",
    dac_cmd_trials: Optional[Sequence[np.ndarray]] = None,
    dac_cmd_units: Optional[str] = None,
    abf_epochs: Any = None,
    abf_holding_level: float = 0.0,
    abf_pre_epoch_samples: int = 0,
    abf_sweep_offset: int = 0,
    start_v_mv: float = -80.0,
    step_v_mv: float = 10.0,
) -> Tuple[np.ndarray, str, List[np.ndarray]]:
    """Resolve one command step potential (mV) per sweep inside *step_window_s*."""
    waves, src_label, _ = resolve_command_waveforms(
        num_sweeps,
        time_list,
        v_source=v_source,
        secondary_v_trials=secondary_v_trials,
        secondary_v_units=secondary_v_units,
        dac_cmd_trials=dac_cmd_trials,
        dac_cmd_units=dac_cmd_units,
        abf_epochs=abf_epochs,
        abf_holding_level=abf_holding_level,
        abf_pre_epoch_samples=abf_pre_epoch_samples,
        abf_sweep_offset=abf_sweep_offset,
    )
    if waves:
        v_steps = np.array([_mean_in_window(w, t, step_window_s) for w, t in zip(waves, time_list)], dtype=np.float64)
        return v_steps, src_label, waves

    manual_v = np.array([float(start_v_mv) + k * float(step_v_mv) for k in range(num_sweeps)], dtype=np.float64)
    return manual_v, "manual", []


def extract_window_currents(
    sweeps_pa: Sequence[np.ndarray],
    time_list: Sequence[np.ndarray],
    baseline_window_s: Tuple[float, float],
    response_window_s: Tuple[float, float],
    *,
    artifact_blanking_ms: float = 0.25,
    measure_mode: str = "inward_peak",
    subtract_pre_baseline: bool = True,
) -> Tuple[np.ndarray, np.ndarray, List[Tuple[np.ndarray, np.ndarray]]]:
    """Extract baseline-subtracted current amplitudes (pA) and peak timestamps (s) across sweeps."""
    b0, b1 = float(baseline_window_s[0]), float(baseline_window_s[1])
    r0 = float(response_window_s[0]) + max(0.0, float(artifact_blanking_ms)) * 1e-3
    r1 = float(response_window_s[1])
    mode = str(measure_mode or "inward_peak").strip().lower()

    amps = np.full(len(sweeps_pa), np.nan, dtype=np.float64)
    peak_times = np.full(len(sweeps_pa), np.nan, dtype=np.float64)
    step_segments: List[Tuple[np.ndarray, np.ndarray]] = []

    for idx, (trace, t_vec) in enumerate(zip(sweeps_pa, time_list)):
        bl_val = 0.0
        if subtract_pre_baseline and b1 > b0:
            b_mask = (t_vec >= b0) & (t_vec <= b1)
            if np.any(b_mask):
                bl_val = float(np.mean(trace[b_mask]))
        corr_trace = trace - bl_val
        r_mask = (t_vec >= r0) & (t_vec <= r1)
        if not np.any(r_mask):
            step_segments.append((np.array([], dtype=np.float64), np.array([], dtype=np.float64)))
            continue
        seg_t = t_vec[r_mask]
        seg_i = corr_trace[r_mask]
        step_segments.append((seg_t, seg_i))

        if mode in ("inward_peak", "min", "inward"):
            k = int(np.argmin(seg_i))
            amps[idx], peak_times[idx] = float(seg_i[k]), float(seg_t[k])
        elif mode in ("outward_peak", "max", "outward"):
            k = int(np.argmax(seg_i))
            amps[idx], peak_times[idx] = float(seg_i[k]), float(seg_t[k])
        elif mode in ("abs_peak", "extreme"):
            k = int(np.argmax(np.abs(seg_i)))
            amps[idx], peak_times[idx] = float(seg_i[k]), float(seg_t[k])
        else:
            # Steady-state mean over final 25% of response window
            tail_start = max(0, int(0.75 * len(seg_i)) - 1)
            amps[idx] = float(np.mean(seg_i[tail_start:]))
            peak_times[idx] = float(0.5 * (seg_t[tail_start] + seg_t[-1]))
    return amps, peak_times, step_segments


def apply_subthreshold_linear_leak(
    v_mv: np.ndarray,
    i_pa: np.ndarray,
    *,
    leak_v_min_mv: float = -110.0,
    leak_v_max_mv: float = -65.0,
) -> Dict[str, Any]:
    """Fit ohmic subthreshold leak I_leak(V) = slope * V + I_0 and subtract across all sweeps."""
    v = np.asarray(v_mv, dtype=np.float64)
    i_raw = np.asarray(i_pa, dtype=np.float64)
    lo, hi = min(float(leak_v_min_mv), float(leak_v_max_mv)), max(float(leak_v_min_mv), float(leak_v_max_mv))
    mask = np.isfinite(v) & np.isfinite(i_raw) & (v >= lo) & (v <= hi)
    if np.count_nonzero(mask) < 2 or float(np.ptp(v[mask])) < 1.0:
        return {
            "leak_applied": False,
            "i_corrected_pa": i_raw.copy(),
            "r_leak_gohm": float("nan"),
            "leak_intercept_pa": float("nan"),
            "leak_r2": float("nan"),
            "warning": f"Linear leak fit skipped: need >= 2 distinct voltage steps inside [{lo:.1f}, {hi:.1f}] mV.",
        }

    # slope in pA / mV == nS; R_leak (GOhm) = 1 / G_leak (nS)
    slope_ns, intercept_pa = np.polyfit(v[mask], i_raw[mask], 1)
    leak_pred = slope_ns * v + intercept_pa
    r_leak_gohm = float(1.0 / slope_ns) if abs(float(slope_ns)) > 1e-6 else float("inf")
    return {
        "leak_applied": True,
        "i_corrected_pa": i_raw - leak_pred,
        "r_leak_gohm": r_leak_gohm,
        "leak_slope_ns": float(slope_ns),
        "leak_intercept_pa": float(intercept_pa),
        "leak_r2": compute_r_squared(i_raw[mask], leak_pred[mask]),
        "warning": "",
    }


def apply_pn_subpulse_sweeps(
    sweeps_pa: Sequence[np.ndarray],
    pn_sweep_count: int = 4,
    pn_scale_factor: float = 4.0,
    *,
    times: Optional[Sequence[np.ndarray]] = None,
    baseline_window_s: Optional[Tuple[float, float]] = None,
) -> Tuple[List[np.ndarray], str]:
    """Subtract the averaged first *pn_sweep_count* sub-pulses scaled by *pn_scale_factor* from remaining sweeps."""
    n_sub = max(1, int(pn_sweep_count))
    if len(sweeps_pa) <= n_sub:
        return list(sweeps_pa), f"P/N subtraction skipped: total sweeps ({len(sweeps_pa)}) <= P/N sub-sweeps ({n_sub})."
    min_len = min(len(s) for s in sweeps_pa)
    use_win = (
        times is not None
        and len(times) >= n_sub
        and baseline_window_s is not None
        and float(baseline_window_s[1]) > float(baseline_window_s[0])
    )
    sub_rows: List[np.ndarray] = []
    for idx in range(n_sub):
        s_trim = sweeps_pa[idx][:min_len]
        offset = float(np.mean(s_trim[: max(2, min_len // 20)]))
        if use_win and times is not None and baseline_window_s is not None:
            tv = times[idx][:min_len]
            b_mask = (tv >= float(baseline_window_s[0])) & (tv <= float(baseline_window_s[1]))
            if np.any(b_mask):
                offset = float(np.mean(s_trim[b_mask]))
        sub_rows.append(s_trim - offset)
    template = np.mean(np.vstack(sub_rows), axis=0)
    corrected = []
    for s in sweeps_pa[n_sub:]:
        out = s.copy()
        out[:min_len] = out[:min_len] - template * float(pn_scale_factor)
        corrected.append(out)
    return corrected, ""


def resolve_effective_ljp_mv(kwargs: Dict[str, Any]) -> float:
    """Resolve effective LJP (mV) from ``ljp_mv`` or ``_session_ljp_mv``, respecting ``_ljp_already_applied``."""
    if bool(kwargs.get("_ljp_already_applied", False)) or not bool(kwargs.get("apply_ljp", True)):
        return 0.0
    raw = kwargs.get("ljp_mv")
    if raw is not None and abs(float(raw or 0.0)) > 1e-12:
        return float(raw)
    return float(kwargs.get("_session_ljp_mv", 0.0) or 0.0)


def apply_clamp_corrections(
    v_cmd_mv: np.ndarray,
    i_pa: np.ndarray,
    *,
    ljp_mv: float = 0.0,
    apply_rs_correction: bool = False,
    rs_mohm: float = 0.0,
    rs_comp_pct: float = 0.0,
    normalize_cm: bool = False,
    cm_pf: float = 25.0,
    clamp_error_warn_mv: float = 5.0,
) -> Dict[str, Any]:
    """Apply LJP command shift, residual Rs voltage-drop correction, and Cm current-density scaling."""
    warnings: List[str] = []
    v_true = np.asarray(v_cmd_mv, dtype=np.float64) - float(ljp_mv or 0.0)
    i_raw_pa = np.asarray(i_pa, dtype=np.float64)

    rs_uncomp_mohm = max(0.0, float(rs_mohm or 0.0)) * (1.0 - float(np.clip(rs_comp_pct or 0.0, 0.0, 100.0)) / 100.0)
    # I (pA) * R (MOhm) * 1e-3 -> mV (1000 pA = 1 nA; 1 nA * 1 MOhm = 1 mV)
    v_drop_mv = i_raw_pa * rs_uncomp_mohm * 1e-3
    finite_drops = np.abs(v_drop_mv[np.isfinite(v_drop_mv)])
    max_rs_error_mv = float(np.max(finite_drops)) if finite_drops.size else 0.0

    if rs_uncomp_mohm > 0.0 and max_rs_error_mv > float(clamp_error_warn_mv):
        warnings.append(
            f"Uncompensated series-resistance voltage error reaches {max_rs_error_mv:.1f} mV "
            f"(> {clamp_error_warn_mv:.1f} mV threshold; Rs_uncomp = {rs_uncomp_mohm:.2f} MOhm)."
        )
    if apply_rs_correction and rs_uncomp_mohm > 0.0:
        v_true = v_true - v_drop_mv

    if normalize_cm and float(cm_pf or 0.0) > 0.0:
        cm_val = float(cm_pf)
        i_scaled = i_raw_pa / cm_val
        i_unit, g_unit = "pA/pF", "nS/pF"
    else:
        cm_val = float(cm_pf or 0.0)
        i_scaled = i_raw_pa.copy()
        i_unit, g_unit = "pA", "nS"

    return {
        "v_true_mv": v_true,
        "i_scaled": i_scaled,
        "i_pa": i_raw_pa,
        "max_rs_error_mv": max_rs_error_mv,
        "rs_uncomp_mohm": rs_uncomp_mohm,
        "cm_pf_used": cm_val if normalize_cm else float("nan"),
        "i_unit": i_unit,
        "g_unit": g_unit,
        "warnings": warnings,
    }


def estimate_reversal_potential(
    v_mv: np.ndarray,
    i_vals: np.ndarray,
    *,
    e_rev_mode: str = "auto_zero_crossing",
    fixed_e_rev_mv: float = 65.0,
) -> Tuple[float, str]:
    """Return *(e_rev_mv, warning_msg)* via post-peak zero-crossing interpolation or fixed Nernst potential."""
    if str(e_rev_mode or "").strip().lower() in ("fixed", "fixed_nernst", "manual"):
        return float(fixed_e_rev_mv), ""

    mask = np.isfinite(v_mv) & np.isfinite(i_vals)
    if np.count_nonzero(mask) < 3:
        return float(fixed_e_rev_mv), f"Insufficient I-V points for E_rev zero-crossing; using {fixed_e_rev_mv:.1f} mV."
    v = np.asarray(v_mv[mask], dtype=np.float64)
    y = np.asarray(i_vals[mask], dtype=np.float64)
    order = np.argsort(v)
    v, y = v[order], y[order]

    # Search outward from the dominant current extremum; require an active ohmic span (>= 5% of |I_peak|)
    # so closed-channel subthreshold noise hovering near 0 pA is never misidentified as E_rev.
    pk_idx = int(np.argmax(np.abs(y)))
    min_span = max(0.05 * abs(float(y[pk_idx])), 1e-9)
    search_slices = [range(pk_idx, len(v) - 1), range(0, max(0, pk_idx))]
    for idx_range in search_slices:
        for k in idx_range:
            y0, y1 = float(y[k]), float(y[k + 1])
            if (y0 <= 0.0 < y1) or (y0 >= 0.0 > y1):
                denom = y1 - y0
                if abs(denom) >= min_span:
                    frac = -y0 / denom
                    return float(v[k] + frac * (v[k + 1] - v[k])), ""
    return (
        float(fixed_e_rev_mv),
        f"No post-peak I-V zero-crossing detected; falling back to fixed E_rev = {fixed_e_rev_mv:.1f} mV.",
    )


def compute_chord_conductance(
    v_mv: np.ndarray,
    i_scaled: np.ndarray,
    e_rev_mv: float,
    *,
    deadband_mv: float = 2.0,
) -> np.ndarray:
    """Compute chord conductance ``G(V) = I(V) / (V - E_rev)`` (nS or nS/pF), masking ``|V - E_rev| < deadband_mv``."""
    v = np.asarray(v_mv, dtype=np.float64)
    curr = np.asarray(i_scaled, dtype=np.float64)
    driving = v - float(e_rev_mv)
    g = np.full_like(curr, np.nan, dtype=np.float64)
    valid = np.isfinite(v) & np.isfinite(curr) & (np.abs(driving) >= max(float(deadband_mv), 0.1))
    # 1 pA / 1 mV = 1e-12 A / 1e-3 V = 1e-9 S = 1 nS
    g[valid] = curr[valid] / driving[valid]
    return g
