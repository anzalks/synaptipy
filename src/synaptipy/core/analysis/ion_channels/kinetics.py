# src/synaptipy/core/analysis/ion_channels/kinetics.py
# -*- coding: utf-8 -*-
"""
Dynamic voltage-clamp gating protocols:
1. Tail Currents (constant-V_tail Boltzmann activation G-V, variable-V_tail deactivation Tau & E_rev)
2. Recovery from Inactivation (two-pulse variable-Delta-t protocol with automatic Pulse-2 onset tracking)
3. Use-Dependence / Frequency-Dependent Block (intra-sweep or multi-sweep pulse train I_n / I_1)
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy.optimize import curve_fit

from synaptipy.core.analysis.ion_channels.conditioning import (
    apply_clamp_corrections,
    current_scale_to_pa,
    estimate_reversal_potential,
    normalize_sweep_lists,
    resolve_command_waveforms,
    resolve_effective_ljp_mv,
    resolve_step_command_voltages,
    sample_sweeps_at_times,
)
from synaptipy.core.analysis.ion_channels.models import (
    compute_r_squared,
    fit_boltzmann_activation,
)


def _sorted_window_bounds(t_vec: np.ndarray, t0: float, t1: float) -> Tuple[int, int]:
    """Return zero-copy ``(start_idx, end_idx)`` bounds for ``t0 <= t_vec <= t1`` on monotonic time vectors."""
    if t_vec.ndim == 1 and t_vec.size > 0 and np.isfinite(t_vec[0]) and np.isfinite(t_vec[-1]):
        if t_vec.size == 1 or (t_vec[-1] >= t_vec[0] and t_vec[1] >= t_vec[0]):
            i0 = int(np.searchsorted(t_vec, t0, side="left"))
            i1 = int(np.searchsorted(t_vec, t1, side="right"))
            return i0, max(i0, i1)
    idx = np.flatnonzero((t_vec >= t0) & (t_vec <= t1))
    return (int(idx[0]), int(idx[-1]) + 1) if idx.size else (0, 0)


def _window_mean_or_default(
    trace: np.ndarray, t_vec: np.ndarray, win: Tuple[float, float], default: float = 0.0
) -> float:
    """Compute baseline mean over ``win`` using zero-copy slice bounds on monotonic time vectors."""
    i0, i1 = _sorted_window_bounds(t_vec, float(win[0]), float(win[1]))
    if i1 > i0:
        return float(np.mean(trace[i0:i1]))
    return default


def _fit_single_tail_trace(
    t_vec: np.ndarray,
    trace_pa: np.ndarray,
    tail_onset_s: float,
    tail_end_s: float,
    blanking_ms: float,
    baseline_pa: float = 0.0,
) -> Tuple[float, float, float, Optional[np.ndarray], Optional[np.ndarray]]:
    """Back-extrapolate mono-exponential tail decay to exact *tail_onset_s* without full-sweep copies."""
    fit_t0 = float(tail_onset_s) + max(0.0, float(blanking_ms)) * 1e-3
    i0, i1 = _sorted_window_bounds(t_vec, fit_t0, float(tail_end_s))
    if (i1 - i0) < 6:
        return float("nan"), float("nan"), float("nan"), None, None

    # Measure time relative to exact step-offset (tail_onset_s) so amplitude A0 + C0 is I_tail(t_offset)
    t_seg = t_vec[i0:i1]
    t_rel = t_seg - float(tail_onset_s)
    y_seg = trace_pa[i0:i1] - baseline_pa if baseline_pa != 0.0 else trace_pa[i0:i1]
    c_ss = float(np.mean(y_seg[-max(2, len(y_seg) // 5) :]))
    a_guess = float(y_seg[0] - c_ss)
    span = max(float(t_rel[-1] - t_rel[0]), 1e-4)
    if abs(a_guess) < 1e-6:
        return float(np.mean(y_seg[:3])), float("nan"), float("nan"), None, None

    def _mono_tail(tv: np.ndarray, amp: float, tau_s: float, c0: float) -> np.ndarray:
        return amp * np.exp(-np.clip(tv / max(tau_s, 1e-6), 0.0, 60.0)) + c0

    y_span = max(float(np.ptp(y_seg)), abs(a_guess), 1.0)
    try:
        popt, _ = curve_fit(
            _mono_tail,
            t_rel,
            y_seg,
            p0=[a_guess, 0.25 * span, c_ss],
            bounds=(
                [-y_span * 8.0, 2e-5, float(np.min(y_seg)) - y_span * 2.0],
                [y_span * 8.0, span * 15.0, float(np.max(y_seg)) + y_span * 2.0],
            ),
            maxfev=6000,
        )
        pred = _mono_tail(t_rel, *popt)
        i_inst = float(popt[0] + popt[2])
        return i_inst, float(popt[1]) * 1000.0, compute_r_squared(y_seg, pred), t_seg, pred
    except Exception:
        return float(y_seg[0]), float("nan"), float("nan"), None, None


def _compute_gated_mean_tau_deact(
    tau_deact_ms: np.ndarray,
    i_tail_inst: np.ndarray,
    tail_r2: np.ndarray,
    baseline_rms_pa: float,
    v_true: Optional[np.ndarray] = None,
    e_rev_mv: Optional[float] = None,
    deadband_mv: float = 2.0,
) -> float:
    """Average deactivation time constants only over active, well-fit tail sweeps outside E_rev deadband."""
    fin_i = np.abs(i_tail_inst[np.isfinite(i_tail_inst)])
    max_abs_i = float(np.max(fin_i)) if fin_i.size > 0 else 0.0
    min_amp_pa = max(3.0 * float(baseline_rms_pa), 0.10 * max_abs_i)
    gate = (
        np.isfinite(tau_deact_ms)
        & np.isfinite(i_tail_inst)
        & (np.abs(i_tail_inst) >= min_amp_pa)
        & (np.isnan(tail_r2) | (tail_r2 >= 0.50))
    )
    if v_true is not None and e_rev_mv is not None and np.isfinite(float(e_rev_mv)):
        gate &= np.abs(v_true - float(e_rev_mv)) >= max(float(deadband_mv), 0.5)
    if np.any(gate):
        return float(np.mean(tau_deact_ms[gate]))
    return float(np.nanmean(tau_deact_ms)) if np.any(np.isfinite(tau_deact_ms)) else float("nan")


def analyze_tail_currents(  # noqa: C901
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    **kwargs: Any,
) -> Dict[str, Any]:
    """Analyze constant-V_tail activation G-V or variable-V_tail deactivation kinetics & E_rev."""
    if len(sweeps_pa) < 4:
        return {"error": f"Tail-current analysis requires at least 4 sweeps (got {len(sweeps_pa)})."}

    warnings: List[str] = []
    tail_variant = str(kwargs.get("tail_mode", "constant_tail_gv")).strip().lower()
    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.02)))
    step_win = (float(kwargs.get("response_start_s", 0.025)), float(kwargs.get("response_end_s", 0.125)))
    tail_win = (float(kwargs.get("tail_start_s", 0.125)), float(kwargs.get("tail_end_s", 0.20)))
    blank_ms = float(kwargs.get("artifact_blanking_ms", 0.25))

    target_win = step_win if tail_variant == "constant_tail_gv" else tail_win
    v_cmd, v_src, _ = resolve_step_command_voltages(
        len(sweeps_pa),
        times,
        target_win,
        v_source=str(kwargs.get("v_cmd_source", "auto")),
        secondary_v_trials=(
            kwargs.get("command_voltage_data") if isinstance(kwargs.get("command_voltage_data"), list) else None
        ),
        secondary_v_units=kwargs.get("_secondary_units", "mV"),
        dac_cmd_trials=kwargs.get("_command_trials") if isinstance(kwargs.get("_command_trials"), list) else None,
        dac_cmd_units=kwargs.get("_command_units"),
        abf_epochs=kwargs.get("_abf_epochs"),
        abf_holding_level=float(kwargs.get("_abf_holding_level", 0.0) or 0.0),
        abf_pre_epoch_samples=int(kwargs.get("_abf_pre_epoch_samples", 0) or 0),
        start_v_mv=float(kwargs.get("start_v_mv", -100.0)),
        step_v_mv=float(kwargs.get("step_v_mv", 10.0)),
    )

    n = len(sweeps_pa)
    i_tail_inst = np.full(n, np.nan, dtype=np.float64)
    tau_deact_ms = np.full(n, np.nan, dtype=np.float64)
    tail_r2 = np.full(n, np.nan, dtype=np.float64)
    inv_sc_t = 1.0 / max(current_scale_to_pa(kwargs.get("channel_units", "pA")), 1e-18)
    best_tail_amp = -1.0
    best_tail_fit_t: List[float] = []
    best_tail_fit_y: List[float] = []
    bl_rms_list: List[float] = []

    for idx, (tr, tv) in enumerate(zip(sweeps_pa, times)):
        b0_i, b1_i = _sorted_window_bounds(tv, base_win[0], base_win[1])
        bl = float(np.mean(tr[b0_i:b1_i])) if b1_i > b0_i else 0.0
        if (b1_i - b0_i) >= 3:
            bl_rms_list.append(float(np.std(tr[b0_i:b1_i])))
        i0, t_ms, r2, ft_s, fy_pa = _fit_single_tail_trace(tv, tr, tail_win[0], tail_win[1], blank_ms, baseline_pa=bl)
        i_tail_inst[idx] = i0
        tau_deact_ms[idx] = t_ms
        tail_r2[idx] = r2
        if ft_s is not None and fy_pa is not None and np.isfinite(i0) and abs(i0) > best_tail_amp:
            best_tail_amp = abs(i0)
            best_tail_fit_t = ft_s.tolist()
            best_tail_fit_y = ((fy_pa + bl) * inv_sc_t).tolist()
    med_bl_rms = float(np.median(bl_rms_list)) if bl_rms_list else 0.0

    tail_sample_t = [tail_win[0] + max(0.0, blank_ms) * 1e-3] * n
    tail_mk_t, tail_mk_y = sample_sweeps_at_times(sweeps_pa, times, tail_sample_t, kwargs.get("channel_units", "pA"))

    ljp_eff = resolve_effective_ljp_mv(kwargs)
    corr = apply_clamp_corrections(
        v_cmd,
        i_tail_inst,
        ljp_mv=ljp_eff if v_src != "recorded_channel" else 0.0,
        normalize_cm=bool(kwargs.get("normalize_cm", False)),
        cm_pf=float(kwargs.get("cm_pf", 25.0)),
    )
    v_true = corr["v_true_mv"]
    i_scaled = corr["i_scaled"]
    warnings.extend(corr["warnings"])

    if tail_variant == "constant_tail_gv":
        # Normalize instantaneous tail amplitude into [0, 1] open probability
        span_i = float(np.nanmax(i_scaled) - np.nanmin(i_scaled)) if np.any(np.isfinite(i_scaled)) else 0.0
        if span_i <= 1e-9:
            return {"error": "Instantaneous tail current has zero dynamic range across sweeps."}
        # Determine whether depolarized steps make tail more negative (e.g. inward tail at -80 mV) or positive
        order = np.argsort(v_true)
        inward_grow = (
            abs(float(i_scaled[order[-1]])) > abs(float(i_scaled[order[0]])) and float(i_scaled[order[-1]]) < 0
        )
        mag = -i_scaled if inward_grow else i_scaled
        m_lo = min(0.0, float(np.nanmin(mag)))
        p_norm = (mag - m_lo) / max(float(np.nanmax(mag) - m_lo), 1e-12)
        fit_res = fit_boltzmann_activation(
            v_true,
            p_norm,
            fit_v_min=float(kwargs.get("fit_v_min_mv", -130.0)),
            fit_v_max=float(kwargs.get("fit_v_max_mv", 50.0)),
        )
        if not fit_res.get("fit_valid") and fit_res.get("error"):
            warnings.append(str(fit_res["error"]))
        elif fit_res.get("fit_quality_warning"):
            warnings.append(str(fit_res["fit_quality_warning"]))
        badge = (
            f"V0.5,tail = {fit_res['v_half_mv']:.1f} mV | k = {fit_res['slope_k_mv']:.1f} mV\n"
            f"R^2 = {fit_res['r_squared']:.3f}"
            if fit_res.get("fit_valid")
            else ""
        )
        gated_mean_tau = _compute_gated_mean_tau_deact(tau_deact_ms, i_tail_inst, tail_r2, med_bl_rms)
        out: Dict[str, Any] = {
            "protocol_mode_used": "tail_constant_gv",
            "v_half_mv": float(fit_res.get("v_half_mv", np.nan)),
            "slope_k_mv": float(fit_res.get("slope_k_mv", np.nan)),
            "boltzmann_r2": float(fit_res.get("r_squared", np.nan)),
            "mean_tau_deact_ms": gated_mean_tau,
            "e_rev_tail_mv": float("nan"),
            "primary_x": v_true.tolist(),
            "primary_y": p_norm.tolist(),
            "secondary_x": v_true.tolist(),
            "secondary_y": i_scaled.tolist(),
            "_fit_x": fit_res["fit_v_mv"].tolist() if fit_res.get("fit_valid") else [],
            "_fit_y": fit_res["fit_g"].tolist() if fit_res.get("fit_valid") else [],
            "_primary_x_label": "Prepulse Potential (mV)",
            "_primary_y_label": "Normalized Tail Activation (I_tail / I_max)",
            "_secondary_x_label": "Prepulse Potential (mV)",
            "_secondary_y_label": f"Instantaneous Tail ({corr['i_unit']})",
            "_primary_badge_text": badge,
            "_secondary_badge_text": "",
            "_overlay_starts_s": [base_win[0], step_win[0], tail_win[0] + blank_ms * 1e-3],
            "_overlay_ends_s": [base_win[1], step_win[1], tail_win[1]],
            "_peak_times_s": tail_mk_t,
            "_peak_trace_y": tail_mk_y,
            "_fit_time": best_tail_fit_t,
            "_fit_values": best_tail_fit_y,
            "_raw_arrays": {
                "sweep_index": np.arange(n, dtype=int),
                "voltage_mv": v_true,
                "tail_current_inst": i_scaled,
                "tail_activation_norm": p_norm,
                "tau_deact_ms": tau_deact_ms,
                "tail_fit_r2": tail_r2,
            },
        }
        if warnings:
            out["warnings"] = warnings
        return out

    # Variable-V_tail mode: deactivation Tau(V_tail) and empirical tail reversal potential
    e_rev_tail, erev_warn = estimate_reversal_potential(
        v_true, i_scaled, e_rev_mode="auto_zero_crossing", fixed_e_rev_mv=float(kwargs.get("fixed_e_rev_mv", -85.0))
    )
    if erev_warn:
        warnings.append(erev_warn)
    gated_var_tau = _compute_gated_mean_tau_deact(
        tau_deact_ms,
        i_tail_inst,
        tail_r2,
        med_bl_rms,
        v_true=v_true,
        e_rev_mv=float(e_rev_tail),
        deadband_mv=float(kwargs.get("erev_deadband_mv", 2.0)),
    )
    out_var: Dict[str, Any] = {
        "protocol_mode_used": "tail_deactivation",
        "e_rev_tail_mv": float(e_rev_tail),
        "mean_tau_deact_ms": gated_var_tau,
        "min_tau_deact_ms": float(np.nanmin(tau_deact_ms)) if np.any(np.isfinite(tau_deact_ms)) else float("nan"),
        "max_tau_deact_ms": float(np.nanmax(tau_deact_ms)) if np.any(np.isfinite(tau_deact_ms)) else float("nan"),
        "primary_x": v_true.tolist(),
        "primary_y": tau_deact_ms.tolist(),
        "secondary_x": v_true.tolist(),
        "secondary_y": i_scaled.tolist(),
        "_fit_x": [],
        "_fit_y": [],
        "_primary_x_label": "Tail Potential (mV)",
        "_primary_y_label": "Deactivation Tau (ms)",
        "_secondary_x_label": "Tail Potential (mV)",
        "_secondary_y_label": f"Instantaneous Tail ({corr['i_unit']})",
        "_primary_badge_text": (f"Mean Tau_deact = {gated_var_tau:.2f} ms" if np.isfinite(gated_var_tau) else ""),
        "_secondary_badge_text": f"E_rev,tail = {e_rev_tail:.1f} mV",
        "_overlay_starts_s": [base_win[0], tail_win[0] + blank_ms * 1e-3],
        "_overlay_ends_s": [base_win[1], tail_win[1]],
        "_peak_times_s": tail_mk_t,
        "_peak_trace_y": tail_mk_y,
        "_fit_time": best_tail_fit_t,
        "_fit_values": best_tail_fit_y,
        "_raw_arrays": {
            "sweep_index": np.arange(n, dtype=int),
            "tail_voltage_mv": v_true,
            "tail_current_inst": i_scaled,
            "tau_deact_ms": tau_deact_ms,
            "tail_fit_r2": tail_r2,
        },
    }
    if warnings:
        out_var["warnings"] = warnings
    return out_var


def _detect_two_pulse_windows_from_cmd(
    cmd_wave: np.ndarray,
    t_vec: np.ndarray,
) -> Optional[Tuple[Tuple[float, float], Tuple[float, float], float]]:
    """Detect (pulse1_win_s, pulse2_win_s, delta_t_ms) from a 1-D command voltage waveform."""
    if cmd_wave.size < 20 or cmd_wave.size != t_vec.size:
        return None
    v_hold = float(np.median(cmd_wave[: max(5, len(cmd_wave) // 25)]))
    v_max_dev = float(np.max(cmd_wave - v_hold))
    v_min_dev = float(np.min(cmd_wave - v_hold))
    depol = abs(v_max_dev) >= abs(v_min_dev)
    active = (cmd_wave - v_hold) > (0.4 * v_max_dev) if depol else (cmd_wave - v_hold) < (0.4 * v_min_dev)
    if not np.any(active):
        return None
    padded = np.concatenate(([False], active, [False]))
    diff = np.diff(padded.astype(np.int8))
    starts = np.flatnonzero(diff == 1)
    ends = np.flatnonzero(diff == -1) - 1
    epochs = [(int(s), int(e)) for s, e in zip(starts, ends) if e > s + 2]
    if len(epochs) < 2:
        return None
    (s1, e1), (s2, e2) = epochs[0], epochs[1]
    p1 = (float(t_vec[s1]), float(t_vec[e1]))
    p2 = (float(t_vec[s2]), float(t_vec[e2]))
    dt_ms = max(0.0, (p2[0] - p1[1]) * 1000.0)
    return p1, p2, dt_ms


def _measure_pulse_peak_with_time(
    trace_pa: np.ndarray,
    t_vec: np.ndarray,
    win_s: Tuple[float, float],
    blank_ms: float,
    measure_mode: str,
    baseline_pa: float = 0.0,
) -> Tuple[float, float]:
    """Measure ``(peak_amplitude, peak_time_s)`` inside *win_s* after *blank_ms* without full-sweep copies."""
    w0 = float(win_s[0]) + max(0.0, float(blank_ms)) * 1e-3
    i0, i1 = _sorted_window_bounds(t_vec, w0, float(win_s[1]))
    if i1 <= i0:
        return float("nan"), float("nan")
    raw_seg = trace_pa[i0:i1]
    seg = raw_seg - baseline_pa if baseline_pa != 0.0 else raw_seg
    t_seg = t_vec[i0:i1]
    m = str(measure_mode).lower()
    if "outward" in m:
        loc = int(np.argmax(seg))
    elif "inward" in m:
        loc = int(np.argmin(seg))
    else:
        loc = int(np.argmax(np.abs(seg)))
    return float(seg[loc]), float(t_seg[loc])


def _measure_pulse_peak(
    trace_pa: np.ndarray,
    t_vec: np.ndarray,
    win_s: Tuple[float, float],
    blank_ms: float,
    measure_mode: str,
) -> float:
    """Measure peak amplitude inside *win_s* after *blank_ms*."""
    return _measure_pulse_peak_with_time(trace_pa, t_vec, win_s, blank_ms, measure_mode)[0]


def _fit_recovery_curve(
    dt_f: np.ndarray,
    r_f: np.ndarray,
    bi_exp: bool,
    warnings: List[str],
) -> Tuple[float, float, float, float, List[float], List[float]]:
    """Fit mono- or bi-exponential recovery time constants to sorted *(dt_f, r_f)*."""
    tau_fast, tau_slow, plateau, r2 = float("nan"), float("nan"), float(np.max(r_f)), float("nan")
    fit_dt: List[float] = []
    fit_r: List[float] = []
    span_dt = max(float(dt_f[-1]), 1.0)

    if bi_exp:

        def _rec_bi(dtv: np.ndarray, plat: float, a1: float, t1: float, a2: float, t2: float) -> np.ndarray:
            return plat - a1 * np.exp(-np.clip(dtv / t1, 0.0, 60.0)) - a2 * np.exp(-np.clip(dtv / t2, 0.0, 60.0))

        try:
            popt, _ = curve_fit(
                _rec_bi,
                dt_f,
                r_f,
                p0=[1.0, 0.6, 0.12 * span_dt, 0.4, 0.5 * span_dt],
                bounds=([0.3, 0.0, 0.05, 0.0, 0.1], [1.5, 2.0, span_dt * 10.0, 2.0, span_dt * 25.0]),
                maxfev=8000,
            )
            plateau = float(popt[0])
            tau_fast, tau_slow = sorted((float(popt[2]), float(popt[4])))
            r2 = compute_r_squared(r_f, _rec_bi(dt_f, *popt))
            dt_dense = np.linspace(float(dt_f[0]), float(dt_f[-1]), 200)
            return tau_fast, tau_slow, plateau, r2, dt_dense.tolist(), _rec_bi(dt_dense, *popt).tolist()
        except Exception as exc:
            warnings.append(f"Bi-exponential recovery fit fell back to mono-exponential: {exc}")

    def _rec_mono(dtv: np.ndarray, plat: float, amp: float, tau_m: float) -> np.ndarray:
        return plat - amp * np.exp(-np.clip(dtv / tau_m, 0.0, 60.0))

    try:
        popt, _ = curve_fit(
            _rec_mono,
            dt_f,
            r_f,
            p0=[max(0.8, float(r_f[-1])), max(0.2, float(r_f[-1] - r_f[0])), 0.25 * span_dt],
            bounds=([0.2, 0.0, 0.05], [1.5, 2.0, span_dt * 15.0]),
            maxfev=6000,
        )
        plateau, tau_fast = float(popt[0]), float(popt[2])
        r2 = compute_r_squared(r_f, _rec_mono(dt_f, *popt))
        dt_dense = np.linspace(float(dt_f[0]), float(dt_f[-1]), 200)
        fit_dt, fit_r = dt_dense.tolist(), _rec_mono(dt_dense, *popt).tolist()
    except Exception as exc:
        warnings.append(f"Recovery exponential fit did not converge: {exc}")
    return tau_fast, tau_slow, plateau, r2, fit_dt, fit_r


def _extract_recovery_sweep_points(
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    cmd_waves: Sequence[np.ndarray],
    base_win: Tuple[float, float],
    blank_ms: float,
    meas_mode: str,
    kwargs: Dict[str, Any],
) -> Dict[str, Any]:
    """Measure per-sweep (Delta-t, I1, I2, I2/I1) and canvas marker coordinates."""
    p1_start = float(kwargs.get("pulse1_start_s", 0.025))
    p1_dur = float(kwargs.get("pulse1_duration_s", 0.10))
    p2_dur = float(kwargs.get("pulse2_duration_s", 0.025))
    dt0_ms = float(kwargs.get("initial_delta_t_ms", 2.0))
    ddt_ms = float(kwargs.get("step_delta_t_ms", 5.0))
    auto_track = bool(kwargs.get("auto_track_pulses", True))

    n = len(sweeps_pa)
    delta_t_ms = np.full(n, np.nan, dtype=np.float64)
    i1_amps = np.full(n, np.nan, dtype=np.float64)
    i2_amps = np.full(n, np.nan, dtype=np.float64)
    ratio_i2_i1 = np.full(n, np.nan, dtype=np.float64)
    tracked_source = "manual_schedule"
    inv_sc_rec = 1.0 / max(current_scale_to_pa(kwargs.get("channel_units", "pA")), 1e-18)
    rec_mk_t: List[float] = []
    rec_mk_y: List[float] = []
    first_w1: Tuple[float, float] = (p1_start, p1_start + p1_dur)

    for idx, (tr, tv) in enumerate(zip(sweeps_pa, times)):
        bl_val = _window_mean_or_default(tr, tv, base_win, 0.0)
        detected = (
            _detect_two_pulse_windows_from_cmd(cmd_waves[idx], tv) if (auto_track and idx < len(cmd_waves)) else None
        )
        if detected is not None:
            w1, w2, dt_val = detected
            tracked_source = "command_epochs"
        else:
            dt_val = max(0.1, dt0_ms + idx * ddt_ms)
            w1 = (p1_start, p1_start + p1_dur)
            w2 = (w1[1] + dt_val * 1e-3, w1[1] + dt_val * 1e-3 + p2_dur)
        if idx == 0:
            first_w1 = w1
        delta_t_ms[idx] = dt_val
        a1, t1_pk = _measure_pulse_peak_with_time(tr, tv, w1, blank_ms, meas_mode, baseline_pa=bl_val)
        a2, t2_pk = _measure_pulse_peak_with_time(tr, tv, w2, blank_ms, meas_mode, baseline_pa=bl_val)
        i1_amps[idx], i2_amps[idx] = a1, a2
        if idx == 0 and np.isfinite(a1) and np.isfinite(t1_pk):
            rec_mk_t.append(t1_pk)
            rec_mk_y.append((a1 + bl_val) * inv_sc_rec)
        if np.isfinite(a2) and np.isfinite(t2_pk):
            rec_mk_t.append(t2_pk)
            rec_mk_y.append((a2 + bl_val) * inv_sc_rec)
        if np.isfinite(a1) and abs(a1) > 1e-9 and np.isfinite(a2):
            ratio_i2_i1[idx] = float(a2 / a1)

    return {
        "n": n,
        "delta_t_ms": delta_t_ms,
        "i1_amps": i1_amps,
        "i2_amps": i2_amps,
        "ratio_i2_i1": ratio_i2_i1,
        "tracked_source": tracked_source,
        "rec_mk_t": rec_mk_t,
        "rec_mk_y": rec_mk_y,
        "first_w1": first_w1,
    }


def analyze_recovery_from_inactivation(
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    **kwargs: Any,
) -> Dict[str, Any]:
    """Analyze variable-Delta-t Two-Pulse Recovery from Inactivation (I_2 / I_1 vs Delta-t)."""
    if len(sweeps_pa) < 4:
        return {"error": f"Recovery from Inactivation requires at least 4 sweeps (got {len(sweeps_pa)})."}

    warnings: List[str] = []
    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.02)))
    blank_ms = float(kwargs.get("artifact_blanking_ms", 0.25))
    meas_mode = str(kwargs.get("measure_mode", "inward_peak"))

    cmd_waves, _, _ = resolve_command_waveforms(
        len(sweeps_pa),
        times,
        v_source=str(kwargs.get("v_cmd_source", "auto")),
        secondary_v_trials=(
            kwargs.get("command_voltage_data") if isinstance(kwargs.get("command_voltage_data"), list) else None
        ),
        secondary_v_units=kwargs.get("_secondary_units", "mV"),
        dac_cmd_trials=kwargs.get("_command_trials") if isinstance(kwargs.get("_command_trials"), list) else None,
        dac_cmd_units=kwargs.get("_command_units"),
        abf_epochs=kwargs.get("_abf_epochs"),
        abf_holding_level=float(kwargs.get("_abf_holding_level", 0.0) or 0.0),
        abf_pre_epoch_samples=int(kwargs.get("_abf_pre_epoch_samples", 0) or 0),
    )

    pts = _extract_recovery_sweep_points(sweeps_pa, times, cmd_waves, base_win, blank_ms, meas_mode, kwargs)
    n = pts["n"]
    delta_t_ms = pts["delta_t_ms"]
    i1_amps = pts["i1_amps"]
    i2_amps = pts["i2_amps"]
    ratio_i2_i1 = pts["ratio_i2_i1"]
    tracked_source = pts["tracked_source"]
    rec_mk_t = pts["rec_mk_t"]
    rec_mk_y = pts["rec_mk_y"]
    first_w1 = pts["first_w1"]

    valid = np.isfinite(delta_t_ms) & np.isfinite(ratio_i2_i1)
    if np.count_nonzero(valid) < 4:
        return {"error": "Fewer than 4 valid (Delta-t, I_2/I_1) points extracted for recovery fit."}

    order = np.argsort(delta_t_ms[valid])
    dt_f, r_f = delta_t_ms[valid][order], ratio_i2_i1[valid][order]
    bi_exp = str(kwargs.get("recovery_fit_model", "mono_exp")).strip().lower() == "bi_exp" and len(dt_f) >= 6
    tau_fast, tau_slow, plateau, r2, fit_dt, fit_r = _fit_recovery_curve(dt_f, r_f, bi_exp, warnings)

    badge = f"Tau_rec = {tau_fast:.2f} ms" if np.isfinite(tau_fast) else ""
    if np.isfinite(tau_slow):
        badge += f" | Tau_slow = {tau_slow:.2f} ms"
    if np.isfinite(r2):
        badge += f"\nPlateau = {plateau:.2f} | R^2 = {r2:.3f}"

    out: Dict[str, Any] = {
        "protocol_mode_used": "recovery_inactivation",
        "tau_recovery_fast_ms": tau_fast,
        "tau_recovery_slow_ms": tau_slow,
        "recovery_plateau": plateau,
        "recovery_r2": r2,
        "pulse_tracking_source": tracked_source,
        "primary_x": delta_t_ms.tolist(),
        "primary_y": ratio_i2_i1.tolist(),
        "secondary_x": delta_t_ms.tolist(),
        "secondary_y": i2_amps.tolist(),
        "_fit_x": fit_dt,
        "_fit_y": fit_r,
        "_primary_x_label": "Recovery Interval Delta-t (ms)",
        "_primary_y_label": "Fractional Recovery (I_2 / I_1)",
        "_secondary_x_label": "Recovery Interval Delta-t (ms)",
        "_secondary_y_label": "Test Pulse I_2 (pA)",
        "_primary_badge_text": badge,
        "_secondary_badge_text": "",
        "_overlay_starts_s": [base_win[0], first_w1[0]],
        "_overlay_ends_s": [base_win[1], first_w1[1]],
        "_peak_times_s": rec_mk_t,
        "_peak_trace_y": rec_mk_y,
        "_raw_arrays": {
            "sweep_index": np.arange(n, dtype=int),
            "delta_t_ms": delta_t_ms,
            "pulse1_current_pa": i1_amps,
            "pulse2_current_pa": i2_amps,
            "recovery_ratio_i2_i1": ratio_i2_i1,
        },
    }
    if warnings:
        out["warnings"] = warnings
    return out


def _extract_train_pulse_amplitudes(
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    base_win: Tuple[float, float],
    blank_ms: float,
    meas_mode: str,
    kwargs: Dict[str, Any],
) -> Tuple[np.ndarray, List[float], List[float], List[float], List[float]]:
    """Extract per-pulse peak currents + marker coordinates and highlight windows."""
    train_layout = str(kwargs.get("train_layout", "auto")).strip().lower()
    use_across_sweeps = train_layout == "one_pulse_per_sweep" or (train_layout == "auto" and len(sweeps_pa) >= 5)
    inv_sc_u = 1.0 / max(current_scale_to_pa(kwargs.get("channel_units", "pA")), 1e-18)
    pulse_amps: List[float] = []
    mk_t: List[float] = []
    mk_y: List[float] = []
    ov_s: List[float] = [base_win[0]]
    ov_e: List[float] = [base_win[1]]
    if use_across_sweeps:
        resp_win = (float(kwargs.get("response_start_s", 0.025)), float(kwargs.get("response_end_s", 0.075)))
        ov_s.append(resp_win[0] + max(0.0, blank_ms) * 1e-3)
        ov_e.append(resp_win[1])
        for tr, tv in zip(sweeps_pa, times):
            bl = _window_mean_or_default(tr, tv, base_win, 0.0)
            amp, pk_t = _measure_pulse_peak_with_time(tr, tv, resp_win, blank_ms, meas_mode, baseline_pa=bl)
            pulse_amps.append(amp)
            if np.isfinite(amp) and np.isfinite(pk_t):
                mk_t.append(pk_t)
                mk_y.append((amp + bl) * inv_sc_u)
        return np.asarray(pulse_amps, dtype=np.float64), mk_t, mk_y, ov_s, ov_e

    tr, tv = sweeps_pa[0], times[0]
    bl0 = _window_mean_or_default(tr, tv, base_win, 0.0)
    t_start = float(kwargs.get("train_start_s", 0.05))
    isi_s = 1.0 / max(0.1, float(kwargs.get("train_freq_hz", 10.0)))
    p_dur_s = float(kwargs.get("train_pulse_dur_s", 0.02))
    for p_i in range(max(2, int(kwargs.get("train_pulse_count", 10)))):
        ps = t_start + p_i * isi_s
        if ps >= float(tv[-1]):
            break
        pe = min(ps + p_dur_s, float(tv[-1]))
        amp, pk_t = _measure_pulse_peak_with_time(tr, tv, (ps, pe), blank_ms, meas_mode, baseline_pa=bl0)
        pulse_amps.append(amp)
        ov_s.append(ps + max(0.0, blank_ms) * 1e-3)
        ov_e.append(pe)
        if np.isfinite(amp) and np.isfinite(pk_t):
            mk_t.append(pk_t)
            mk_y.append((amp + bl0) * inv_sc_u)
    return np.asarray(pulse_amps, dtype=np.float64), mk_t, mk_y, ov_s, ov_e


def analyze_use_dependence(
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    **kwargs: Any,
) -> Dict[str, Any]:
    """Analyze cumulative inactivation or state-dependent block (I_n / I_1 vs pulse index n)."""
    warnings: List[str] = []
    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.02)))
    blank_ms = float(kwargs.get("artifact_blanking_ms", 0.25))
    meas_mode = str(kwargs.get("measure_mode", "inward_peak"))
    amps, mk_t, mk_y, ov_s, ov_e = _extract_train_pulse_amplitudes(
        sweeps_pa, times, base_win, blank_ms, meas_mode, kwargs
    )
    if amps.size < 3 or not np.isfinite(amps[0]) or abs(float(amps[0])) <= 1e-9:
        return {"error": "Use-dependence requires >= 3 valid pulses with non-zero Pulse 1 amplitude."}

    pulse_idx = np.arange(1, amps.size + 1, dtype=float)
    norm_ratios = amps / float(amps[0])
    ss_ratio = float(norm_ratios[-1])
    attenuation_pct = 100.0 * (1.0 - ss_ratio)

    tau_pulses, r2 = float("nan"), float("nan")
    fit_n: List[float] = []
    fit_ratio: List[float] = []

    def _train_decay(nv: np.ndarray, a_dec: float, tau_n: float, c_ss: float) -> np.ndarray:
        return c_ss + a_dec * np.exp(-np.clip((nv - 1.0) / max(tau_n, 1e-3), 0.0, 60.0))

    if abs(1.0 - ss_ratio) > 0.03 and amps.size >= 4:
        try:
            popt, _ = curve_fit(
                _train_decay,
                pulse_idx,
                norm_ratios,
                p0=[1.0 - ss_ratio, max(1.5, 0.3 * len(amps)), ss_ratio],
                bounds=([-1.5, 0.1, -0.2], [1.5, len(amps) * 10.0, 2.0]),
                maxfev=5000,
            )
            tau_pulses = float(popt[1])
            r2 = compute_r_squared(norm_ratios, _train_decay(pulse_idx, *popt))
            n_dense = np.linspace(1.0, float(amps.size), 150)
            fit_n, fit_ratio = n_dense.tolist(), _train_decay(n_dense, *popt).tolist()
        except Exception as exc:
            warnings.append(f"Pulse-train exponential fit skipped: {exc}")

    badge = f"I_N / I_1 = {ss_ratio:.3f} ({attenuation_pct:.1f}% block)"
    if np.isfinite(tau_pulses):
        badge += f"\nTau_train = {tau_pulses:.2f} pulses | R^2 = {r2:.3f}"

    out: Dict[str, Any] = {
        "protocol_mode_used": "use_dependence",
        "pulse_count_analyzed": int(amps.size),
        "steady_state_ratio_in_i1": ss_ratio,
        "use_dependent_block_pct": attenuation_pct,
        "tau_train_pulses": tau_pulses,
        "train_fit_r2": r2,
        "primary_x": pulse_idx.tolist(),
        "primary_y": norm_ratios.tolist(),
        "secondary_x": pulse_idx.tolist(),
        "secondary_y": amps.tolist(),
        "_fit_x": fit_n,
        "_fit_y": fit_ratio,
        "_primary_x_label": "Pulse Number (n)",
        "_primary_y_label": "Normalized Amplitude (I_n / I_1)",
        "_secondary_x_label": "Pulse Number (n)",
        "_secondary_y_label": "Pulse Peak Current (pA)",
        "_primary_badge_text": badge,
        "_secondary_badge_text": "",
        "_overlay_starts_s": ov_s,
        "_overlay_ends_s": ov_e,
        "_peak_times_s": mk_t,
        "_peak_trace_y": mk_y,
        "_raw_arrays": {
            "pulse_number": pulse_idx.astype(int),
            "peak_current_pa": amps,
            "normalized_in_i1": norm_ratios,
        },
    }
    if warnings:
        out["warnings"] = warnings
    return out


def analyze_dynamic_kinetics(
    data_list: Any,
    time_list: Any,
    sampling_rate: float,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Dispatch Dynamic Kinetics to Tail Currents, Recovery from Inactivation, or Use-Dependence."""
    sweeps_pa, times = normalize_sweep_lists(data_list, time_list, kwargs.get("channel_units", "pA"))
    if not sweeps_pa:
        return {"error": "No sweeps available for Dynamic Kinetics analysis."}
    mode = str(kwargs.get("protocol_mode", "tail_currents")).strip().lower()
    if mode == "recovery_inactivation":
        return analyze_recovery_from_inactivation(sweeps_pa, times, **kwargs)
    if mode == "use_dependence":
        return analyze_use_dependence(sweeps_pa, times, **kwargs)
    return analyze_tail_currents(sweeps_pa, times, **kwargs)
