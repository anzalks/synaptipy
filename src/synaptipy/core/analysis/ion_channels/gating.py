# src/synaptipy/core/analysis/ion_channels/gating.py
# -*- coding: utf-8 -*-
"""
Steady-state voltage-clamp gating analyses:
1. Step Activation (I-V, chord G-V, Single/Double Boltzmann, Boltzmann-GHK, optional step Tau)
2. Steady-State Inactivation (two-pulse h_inf, non-inactivating pedestal, Window Current)
3. Continuous Voltage Ramp (I-V and G-V transformation across single or averaged ramps)
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

import numpy as np
from scipy.optimize import curve_fit

from synaptipy.core.analysis.ion_channels.conditioning import (
    apply_clamp_corrections,
    apply_pn_subpulse_sweeps,
    apply_subthreshold_linear_leak,
    compute_chord_conductance,
    current_scale_to_pa,
    estimate_reversal_potential,
    extract_window_currents,
    normalize_sweep_lists,
    resolve_command_waveforms,
    resolve_effective_ljp_mv,
    resolve_step_command_voltages,
    sample_sweeps_at_times,
)
from synaptipy.core.analysis.ion_channels.models import (
    boltzmann_inactivation,
    compute_window_current_metrics,
    double_boltzmann_inactivation,
    fit_boltzmann_activation,
    fit_boltzmann_ghk_current,
    fit_boltzmann_inactivation,
    fit_step_gating_kinetics,
)
from synaptipy.core.analysis.protocol_averaging import group_replicate_step_sweeps


def _format_gv_badge(fit_res: Dict[str, Any], g_unit: str, e_rev_mv: float) -> str:
    """Format multi-line draggable text badge for Activation G-V popup."""
    if not fit_res.get("fit_valid"):
        return ""
    model = fit_res.get("model", "single_boltzmann")
    if model == "double_boltzmann":
        g1_line = (
            f"Gmax1 = {fit_res['g_max_1']:.2f} {g_unit} "
            f"(V0.5 = {fit_res['v_half_1_mv']:.1f} mV, k = {fit_res['slope_k_1_mv']:.1f} mV)"
        )
        g2_line = (
            f"Gmax2 = {fit_res['g_max_2']:.2f} {g_unit} "
            f"(V0.5 = {fit_res['v_half_2_mv']:.1f} mV, k = {fit_res['slope_k_2_mv']:.1f} mV)"
        )
        return f"{g1_line}\n{g2_line}\nE_rev = {e_rev_mv:.1f} mV | R^2 = {fit_res['r_squared']:.3f}"
    label_g = "P_scale" if model == "boltzmann_ghk" else "Gmax"
    return (
        f"{label_g} = {fit_res['g_max']:.2f} {g_unit}\n"
        f"V0.5 = {fit_res['v_half_mv']:.1f} mV | k = {fit_res['slope_k_mv']:.1f} mV\n"
        f"E_rev = {e_rev_mv:.1f} mV | R^2 = {fit_res['r_squared']:.3f}"
    )


def _run_optional_step_kinetics(
    v_true_mv: np.ndarray,
    i_scaled: np.ndarray,
    step_segments: Sequence[Tuple[np.ndarray, np.ndarray]],
    measure_mode: str,
    kinetic_model: str,
    hh_power: int,
) -> Dict[str, Any]:
    """Fit activation/inactivation time constants across suprathreshold active voltage steps."""
    n = len(v_true_mv)
    tau_act = np.full(n, np.nan, dtype=np.float64)
    tau_inact = np.full(n, np.nan, dtype=np.float64)
    tau_slow = np.full(n, np.nan, dtype=np.float64)
    pers = np.full(n, np.nan, dtype=np.float64)

    finite_i = np.abs(i_scaled[np.isfinite(i_scaled)])
    amp_thresh = 0.15 * float(np.max(finite_i)) if finite_i.size else np.inf
    pol = (
        "inward"
        if "inward" in str(measure_mode).lower()
        else ("outward" if "outward" in str(measure_mode).lower() else "auto")
    )

    fit_trace_map: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
    for idx, (seg_t, seg_i) in enumerate(step_segments):
        if seg_t.size < 8 or not np.isfinite(i_scaled[idx]) or abs(float(i_scaled[idx])) < amp_thresh:
            continue
        k_out = fit_step_gating_kinetics(
            seg_t,
            seg_i,
            polarity=pol,
            kinetic_model=kinetic_model,
            hh_power=hh_power,
        )
        tau_act[idx] = k_out["tau_act_ms"]
        tau_inact[idx] = k_out["tau_inact_fast_ms"]
        tau_slow[idx] = k_out["tau_inact_slow_ms"]
        pers[idx] = k_out["persistent_ratio"]
        if "_fit_time_s" in k_out and "_fit_current_pa" in k_out:
            fit_trace_map[idx] = (np.asarray(k_out["_fit_time_s"]), np.asarray(k_out["_fit_current_pa"]))

    primary_tau = np.where(np.isfinite(tau_inact), tau_inact, tau_act)
    pk_i = int(np.nanargmax(np.abs(i_scaled))) if np.any(np.isfinite(i_scaled)) else 0
    best_fit = fit_trace_map.get(pk_i) or (next(iter(fit_trace_map.values())) if fit_trace_map else None)
    return {
        "step_tau_act_ms": tau_act,
        "step_tau_inact_fast_ms": tau_inact,
        "step_tau_inact_slow_ms": tau_slow,
        "step_tau_primary_ms": primary_tau,
        "step_persistent_ratio": pers,
        "peak_step_tau_act_ms": float(tau_act[pk_i]) if pk_i < n else float("nan"),
        "peak_step_tau_inact_ms": float(tau_inact[pk_i]) if pk_i < n else float("nan"),
        "peak_persistent_pct": 100.0 * float(pers[pk_i]) if (pk_i < n and np.isfinite(pers[pk_i])) else float("nan"),
        "best_fit_idx": pk_i if pk_i in fit_trace_map else (next(iter(fit_trace_map)) if fit_trace_map else -1),
        "best_fit_pair": best_fit,
    }


def _prepare_activation_sweeps(
    sweeps_pa: List[np.ndarray],
    times: List[np.ndarray],
    leak_mode: str,
    kwargs: Dict[str, Any],
    warnings: List[str],
) -> Tuple[List[np.ndarray], List[np.ndarray], Any, Any, int]:
    """Apply optional P/N sub-pulse subtraction and trim aligned command lists."""
    sec_trials = kwargs.get("command_voltage_data")
    dac_trials = kwargs.get("_command_trials")
    if leak_mode != "pn_subpulse":
        return sweeps_pa, times, sec_trials, dac_trials, 0

    n_sub = max(1, int(kwargs.get("pn_sub_sweeps", 4)))
    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.02)))
    cleaned, pn_warn = apply_pn_subpulse_sweeps(
        sweeps_pa,
        n_sub,
        float(kwargs.get("pn_scale", 4.0)),
        times=times,
        baseline_window_s=base_win,
    )
    if pn_warn:
        warnings.append(pn_warn)
        return sweeps_pa, times, sec_trials, dac_trials, 0
    sec_out = sec_trials[n_sub:] if (isinstance(sec_trials, list) and len(sec_trials) > n_sub) else sec_trials
    dac_out = dac_trials[n_sub:] if (isinstance(dac_trials, list) and len(dac_trials) > n_sub) else dac_trials
    return cleaned, times[n_sub:], sec_out, dac_out, n_sub


def _fit_activation_model(
    fit_model: str,
    v_true: np.ndarray,
    i_scaled: np.ndarray,
    g_chord: np.ndarray,
    e_rev_mv: float,
    fit_v_min: float,
    fit_v_max: float,
    kwargs: Dict[str, Any],
) -> Tuple[Dict[str, Any], float, np.ndarray]:
    """Dispatch single Boltzmann, double Boltzmann, or Boltzmann-GHK activation curve fit."""
    if fit_model == "boltzmann_ghk":
        fit_res = fit_boltzmann_ghk_current(
            v_true,
            i_scaled,
            z_ion=int(kwargs.get("ghk_valence", 2)),
            c_in_mm=float(kwargs.get("ghk_c_in_mm", 0.0001)),
            c_out_mm=float(kwargs.get("ghk_c_out_mm", 2.0)),
            temp_c=float(kwargs.get("temperature_c", 34.0)),
            fit_v_min=fit_v_min,
            fit_v_max=fit_v_max,
        )
        if fit_res.get("fit_valid"):
            e_rev_mv = float(fit_res["e_rev_nernst_mv"])
            g_chord = compute_chord_conductance(v_true, i_scaled, e_rev_mv, deadband_mv=2.0)
        return fit_res, e_rev_mv, g_chord

    fit_res = fit_boltzmann_activation(
        v_true,
        g_chord,
        fit_v_min=fit_v_min,
        fit_v_max=fit_v_max,
        double=(fit_model == "double_boltzmann"),
    )
    return fit_res, e_rev_mv, g_chord


def _attach_activation_extras(
    metrics: Dict[str, Any],
    fit_model: str,
    fit_res: Dict[str, Any],
    v_true: np.ndarray,
    i_scaled: np.ndarray,
    step_segments: Sequence[Tuple[np.ndarray, np.ndarray]],
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    base_win: Tuple[float, float],
    meas_mode: str,
    kwargs: Dict[str, Any],
) -> None:
    """Populate optional double-Boltzmann components and per-step kinetic time constants on *metrics*."""
    if fit_model == "double_boltzmann" and fit_res.get("fit_valid"):
        for k_dbl in ("g_max_1", "v_half_1_mv", "slope_k_1_mv", "g_max_2", "v_half_2_mv", "slope_k_2_mv", "fraction_1"):
            metrics[k_dbl] = float(fit_res[k_dbl])

    if not bool(kwargs.get("fit_step_kinetics", False)):
        metrics["step_tau_primary_ms"] = []
        return

    kin = _run_optional_step_kinetics(
        v_true,
        i_scaled,
        step_segments,
        meas_mode,
        str(kwargs.get("kinetic_model", "mono_decay")),
        int(kwargs.get("hh_power", 3)),
    )
    metrics["peak_step_tau_act_ms"] = kin["peak_step_tau_act_ms"]
    metrics["peak_step_tau_inact_ms"] = kin["peak_step_tau_inact_ms"]
    metrics["peak_persistent_pct"] = kin["peak_persistent_pct"]
    metrics["step_tau_primary_ms"] = kin["step_tau_primary_ms"].tolist()
    metrics["_raw_arrays"]["tau_act_ms"] = kin["step_tau_act_ms"]
    metrics["_raw_arrays"]["tau_inact_fast_ms"] = kin["step_tau_inact_fast_ms"]
    metrics["_raw_arrays"]["tau_inact_slow_ms"] = kin["step_tau_inact_slow_ms"]
    metrics["_raw_arrays"]["persistent_ratio"] = kin["step_persistent_ratio"]
    fit_pair = kin.get("best_fit_pair")
    b_idx = int(kin.get("best_fit_idx", -1))
    if fit_pair is not None and 0 <= b_idx < len(sweeps_pa):
        bl_off = 0.0
        if bool(kwargs.get("subtract_holding_baseline", True)) and base_win[1] > base_win[0]:
            bm = (times[b_idx] >= base_win[0]) & (times[b_idx] <= base_win[1])
            if np.any(bm):
                bl_off = float(np.mean(sweeps_pa[b_idx][bm]))
        inv_sc = 1.0 / max(current_scale_to_pa(kwargs.get("channel_units", "pA")), 1e-18)
        metrics["_fit_time"] = fit_pair[0].tolist()
        metrics["_fit_values"] = ((fit_pair[1] + bl_off) * inv_sc).tolist()


def analyze_step_activation(
    data_list: Any,
    time_list: Any,
    sampling_rate: float,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Compute voltage-clamp Step Activation I-V, chord G-V, Boltzmann/GHK fit, and optional step kinetics."""
    sweeps_pa, times = normalize_sweep_lists(data_list, time_list, kwargs.get("channel_units", "pA"))
    if len(sweeps_pa) < 4:
        return {"error": f"Step Activation requires at least 4 voltage-step sweeps (got {len(sweeps_pa)})."}

    warnings: List[str] = []
    leak_mode = str(kwargs.get("leak_mode", "none")).strip().lower()
    sweeps_pa, times, sec_trials, dac_trials, abf_offset = _prepare_activation_sweeps(
        sweeps_pa, times, leak_mode, kwargs, warnings
    )

    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.02)))
    resp_win = (float(kwargs.get("response_start_s", 0.025)), float(kwargs.get("response_end_s", 0.10)))
    blank_ms = float(kwargs.get("artifact_blanking_ms", 0.25))
    meas_mode = str(kwargs.get("measure_mode", "inward_peak"))

    v_cmd, v_src, _ = resolve_step_command_voltages(
        len(sweeps_pa),
        times,
        resp_win,
        v_source=str(kwargs.get("v_cmd_source", "auto")),
        secondary_v_trials=sec_trials if isinstance(sec_trials, list) else None,
        secondary_v_units=kwargs.get("_secondary_units", "mV"),
        dac_cmd_trials=dac_trials if isinstance(dac_trials, list) else None,
        dac_cmd_units=kwargs.get("_command_units"),
        abf_epochs=kwargs.get("_abf_epochs"),
        abf_holding_level=float(kwargs.get("_abf_holding_level", 0.0) or 0.0),
        abf_pre_epoch_samples=int(kwargs.get("_abf_pre_epoch_samples", 0) or 0),
        abf_sweep_offset=abf_offset,
        start_v_mv=float(kwargs.get("start_v_mv", -80.0)),
        step_v_mv=float(kwargs.get("step_v_mv", 10.0)),
    )
    sweeps_pa, times, v_cmd_list, _ = group_replicate_step_sweeps(sweeps_pa, times, v_cmd, clamp_mode="voltage_clamp")
    v_cmd = np.asarray(v_cmd_list, dtype=np.float64)
    if len(sweeps_pa) < 4:
        return {"error": f"Step Activation requires >= 4 distinct voltage steps after grouping (got {len(sweeps_pa)})."}

    i_raw_pa, peak_times_s, step_segments = extract_window_currents(
        sweeps_pa, times, base_win, resp_win, artifact_blanking_ms=blank_ms, measure_mode=meas_mode
    )

    r_leak_gohm = float("nan")
    i_work_pa = i_raw_pa.copy()
    if leak_mode == "linear_subthreshold":
        leak_out = apply_subthreshold_linear_leak(
            v_cmd,
            i_raw_pa,
            leak_v_min_mv=float(kwargs.get("leak_v_min_mv", -110.0)),
            leak_v_max_mv=float(kwargs.get("leak_v_max_mv", -65.0)),
        )
        i_work_pa = leak_out["i_corrected_pa"]
        r_leak_gohm = float(leak_out["r_leak_gohm"])
        if leak_out["warning"]:
            warnings.append(leak_out["warning"])

    ljp_eff = resolve_effective_ljp_mv(kwargs)
    ljp_applied = float(ljp_eff if v_src != "recorded_channel" else 0.0)
    corr = apply_clamp_corrections(
        v_cmd,
        i_work_pa,
        ljp_mv=ljp_applied,
        apply_rs_correction=bool(kwargs.get("apply_rs_correction", False)),
        rs_mohm=float(kwargs.get("rs_mohm", 0.0)),
        rs_comp_pct=float(kwargs.get("rs_comp_pct", 0.0)),
        normalize_cm=bool(kwargs.get("normalize_cm", False)),
        cm_pf=float(kwargs.get("cm_pf", 25.0)),
    )
    warnings.extend(corr["warnings"])
    v_true, i_scaled = corr["v_true_mv"], corr["i_scaled"]
    i_unit, g_unit = corr["i_unit"], corr["g_unit"]

    fit_model = str(kwargs.get("fit_model", "single_boltzmann")).strip().lower()
    e_rev_mv, erev_warn = estimate_reversal_potential(
        v_true,
        i_scaled,
        e_rev_mode=str(kwargs.get("e_rev_mode", "auto_zero_crossing")),
        fixed_e_rev_mv=float(kwargs.get("fixed_e_rev_mv", 65.0)),
    )
    if erev_warn and fit_model != "boltzmann_ghk":
        warnings.append(erev_warn)

    g_chord = compute_chord_conductance(
        v_true, i_scaled, e_rev_mv, deadband_mv=float(kwargs.get("erev_deadband_mv", 2.0))
    )
    fit_v_min = float(kwargs.get("fit_v_min_mv", -120.0))
    fit_v_max = float(kwargs.get("fit_v_max_mv", 45.0))
    fit_res, e_rev_mv, g_chord = _fit_activation_model(
        fit_model, v_true, i_scaled, g_chord, e_rev_mv, fit_v_min, fit_v_max, kwargs
    )
    if not fit_res.get("fit_valid") and fit_res.get("error"):
        warnings.append(str(fit_res["error"]))
    elif fit_res.get("fit_quality_warning"):
        warnings.append(str(fit_res["fit_quality_warning"]))

    g_max_val = float(fit_res.get("g_max", np.nan))
    g_norm = g_chord / g_max_val if (np.isfinite(g_max_val) and g_max_val > 1e-12) else np.full_like(g_chord, np.nan)
    pk_curr_idx = int(np.nanargmax(np.abs(i_scaled))) if np.any(np.isfinite(i_scaled)) else 0
    iv_badge = f"Peak I = {float(i_scaled[pk_curr_idx]):.1f} {i_unit} @ {float(v_true[pk_curr_idx]):.1f} mV"
    if np.isfinite(r_leak_gohm):
        iv_badge += f"\nR_leak = {r_leak_gohm:.2f} GOhm"

    metrics: Dict[str, Any] = {
        "g_max": g_max_val,
        "g_unit": g_unit,
        "i_unit": i_unit,
        "v_half_mv": float(fit_res.get("v_half_mv", np.nan)),
        "slope_k_mv": float(fit_res.get("slope_k_mv", np.nan)),
        "e_rev_mv": float(e_rev_mv),
        "boltzmann_r2": float(fit_res.get("r_squared", np.nan)),
        "fit_at_bounds": bool(fit_res.get("fit_at_bounds", False)),
        "peak_current": float(i_scaled[pk_curr_idx]) if len(i_scaled) else float("nan"),
        "v_at_peak_current_mv": float(v_true[pk_curr_idx]) if len(v_true) else float("nan"),
        "r_leak_gohm": r_leak_gohm,
        "ljp_applied_mv": ljp_applied,
        "max_rs_error_mv": corr["max_rs_error_mv"],
        "v_cmd_source_used": v_src,
        "fit_model_used": fit_model,
        "voltage_steps_mv": v_true.tolist(),
        "current_responses": i_scaled.tolist(),
        "conductance_values": g_chord.tolist(),
        "conductance_normalized": g_norm.tolist(),
        "_fit_v_mv": fit_res["fit_v_mv"].tolist() if fit_res.get("fit_valid") else [],
        "_fit_g": fit_res["fit_g"].tolist() if fit_res.get("fit_valid") else [],
        "_fit_iv_v_mv": fit_res["fit_v_mv"].tolist() if (fit_res.get("fit_valid") and "fit_i" in fit_res) else [],
        "_fit_iv_i": fit_res["fit_i"].tolist() if (fit_res.get("fit_valid") and "fit_i" in fit_res) else [],
        "_fit_v_min_mv": fit_v_min,
        "_fit_v_max_mv": fit_v_max,
        "_iv_y_label": f"Current Density ({i_unit})" if corr["i_unit"] == "pA/pF" else f"Current ({i_unit})",
        "_gv_y_label": f"Conductance Density ({g_unit})" if corr["g_unit"] == "nS/pF" else f"Conductance ({g_unit})",
        "_iv_badge_text": iv_badge,
        "_gv_badge_text": _format_gv_badge(fit_res, g_unit, e_rev_mv),
        "_overlay_starts_s": [base_win[0], resp_win[0] + blank_ms * 1e-3],
        "_overlay_ends_s": [base_win[1], resp_win[1]],
        "_raw_arrays": {
            "sweep_index": np.arange(len(v_true), dtype=int),
            "voltage_mv": v_true,
            "current_raw_pa": i_raw_pa,
            "current_analyzed": i_scaled,
            "peak_time_s": peak_times_s,
            "conductance": g_chord,
            "conductance_norm": g_norm,
        },
    }
    pk_t_disp, pk_y_disp = sample_sweeps_at_times(sweeps_pa, times, peak_times_s, kwargs.get("channel_units", "pA"))
    metrics["_peak_times_s"] = pk_t_disp
    metrics["_peak_trace_y"] = pk_y_disp
    _attach_activation_extras(
        metrics, fit_model, fit_res, v_true, i_scaled, step_segments, sweeps_pa, times, base_win, meas_mode, kwargs
    )
    if warnings:
        metrics["warnings"] = warnings
    return metrics


def _normalize_inactivation_availability(
    v_pre: np.ndarray,
    mag: np.ndarray,
    fit_model: str,
    allow_pedestal: bool,
    fit_v_min: float,
    fit_v_max: float,
) -> Tuple[np.ndarray, float, Dict[str, Any]]:
    """Normalize test-pulse current against fitted Boltzmann upper asymptote (fallback: hyperpolarized plateau)."""
    fin_mask = np.isfinite(v_pre) & np.isfinite(mag)
    order = np.argsort(v_pre[fin_mask])
    m_sorted = mag[fin_mask][order]
    n_plat = max(1, min(3, len(m_sorted) // 4))
    plateau_ref = float(np.mean(m_sorted[:n_plat]))
    raw_max = float(np.nanmax(mag))
    denom_ref = plateau_ref if (np.isfinite(plateau_ref) and plateau_ref > 0.5 * raw_max) else raw_max

    h_seed = np.clip(mag / max(denom_ref, 1e-12), -0.1, 1.35)
    is_dbl = fit_model == "double_boltzmann"
    fit_seed = fit_boltzmann_inactivation(
        v_pre, h_seed, allow_pedestal=allow_pedestal, double=is_dbl, fit_v_min=fit_v_min, fit_v_max=fit_v_max
    )
    if not fit_seed.get("fit_valid"):
        return np.clip(mag / max(denom_ref, 1e-12), -0.1, 1.25), denom_ref, fit_seed

    # Refine upper asymptote I_max jointly so single-sweep noise spikes on the peak step do not bias h_inf(V) downward
    in_range = fin_mask & (v_pre >= fit_v_min) & (v_pre <= fit_v_max)
    vf, mf = v_pre[in_range], mag[in_range]
    try:
        if not is_dbl:
            c_0 = float(fit_seed["c_pedestal"])
            vh_0, k_0 = float(fit_seed["v_half_mv"]), float(fit_seed["slope_k_mv"])
            c_hi = 0.95 if allow_pedestal else 1e-9
            popt, _ = curve_fit(
                lambda vv, a_top, vh, kk, cc: a_top * boltzmann_inactivation(vv, vh, kk, cc),
                vf,
                mf,
                p0=[denom_ref, vh_0, k_0, c_0],
                bounds=(
                    [0.5 * denom_ref, float(np.min(vf)) - 40.0, 0.2, 0.0],
                    [2.0 * raw_max + 1e-6, float(np.max(vf)) + 40.0, 60.0, c_hi],
                ),
                maxfev=8000,
            )
            asymp_mag = float(popt[0])
        else:
            popt_d, _ = curve_fit(
                lambda vv, a_top: a_top
                * double_boltzmann_inactivation(
                    vv,
                    float(fit_seed["fraction_1"]),
                    float(fit_seed["v_half_1_mv"]),
                    float(fit_seed["slope_k_1_mv"]),
                    float(fit_seed["v_half_2_mv"]),
                    float(fit_seed["slope_k_2_mv"]),
                    float(fit_seed["c_pedestal"]),
                ),
                vf,
                mf,
                p0=[denom_ref],
                bounds=([0.5 * denom_ref], [2.0 * raw_max + 1e-6]),
                maxfev=4000,
            )
            asymp_mag = float(popt_d[0])
        if np.isfinite(asymp_mag) and asymp_mag > 1e-12:
            h_final = np.clip(mag / asymp_mag, -0.1, 1.35)
            fit_final = fit_boltzmann_inactivation(
                v_pre, h_final, allow_pedestal=allow_pedestal, double=is_dbl, fit_v_min=fit_v_min, fit_v_max=fit_v_max
            )
            if fit_final.get("fit_valid"):
                return h_final, asymp_mag, fit_final
    except Exception:
        pass
    return h_seed, denom_ref, fit_seed


def analyze_steady_state_inactivation(
    data_list: Any,
    time_list: Any,
    sampling_rate: float,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Compute Two-Pulse Steady-State Inactivation h_inf(V_pre), pedestal NonInact %, and Window Current."""
    sweeps_pa, times = normalize_sweep_lists(data_list, time_list, kwargs.get("channel_units", "pA"))
    if len(sweeps_pa) < 4:
        return {"error": f"Steady-State Inactivation requires at least 4 sweeps (got {len(sweeps_pa)})."}

    warnings: List[str] = []
    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.02)))
    pre_win = (float(kwargs.get("prepulse_start_s", 0.025)), float(kwargs.get("prepulse_end_s", 0.22)))
    test_win = (float(kwargs.get("test_start_s", 0.222)), float(kwargs.get("test_end_s", 0.26)))
    blank_ms = float(kwargs.get("artifact_blanking_ms", 0.25))
    meas_mode = str(kwargs.get("measure_mode", "inward_peak"))

    v_pre_cmd, v_src, _ = resolve_step_command_voltages(
        len(sweeps_pa),
        times,
        pre_win,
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
        start_v_mv=float(kwargs.get("prepulse_start_v_mv", -120.0)),
        step_v_mv=float(kwargs.get("prepulse_step_v_mv", 10.0)),
    )
    sweeps_pa, times, v_pre_list, _ = group_replicate_step_sweeps(
        sweeps_pa, times, v_pre_cmd, clamp_mode="voltage_clamp"
    )
    v_pre_cmd = np.asarray(v_pre_list, dtype=np.float64)
    if len(sweeps_pa) < 4:
        return {"error": f"Steady-State Inactivation requires >= 4 distinct prepulse steps (got {len(sweeps_pa)})."}

    i_test_pa, peak_times_s, _ = extract_window_currents(
        sweeps_pa, times, base_win, test_win, artifact_blanking_ms=blank_ms, measure_mode=meas_mode
    )

    ljp_eff = resolve_effective_ljp_mv(kwargs)
    ljp_applied = float(ljp_eff if v_src != "recorded_channel" else 0.0)
    corr = apply_clamp_corrections(
        v_pre_cmd,
        i_test_pa,
        ljp_mv=ljp_applied,
        apply_rs_correction=False,
        rs_mohm=float(kwargs.get("rs_mohm", 0.0)),
        rs_comp_pct=float(kwargs.get("rs_comp_pct", 0.0)),
        normalize_cm=bool(kwargs.get("normalize_cm", False)),
        cm_pf=float(kwargs.get("cm_pf", 25.0)),
    )
    warnings.extend(corr["warnings"])
    v_pre = corr["v_true_mv"]
    i_scaled = corr["i_scaled"]

    # Normalize test-pulse current against Boltzmann upper asymptote (fallback: hyperpolarized plateau mean)
    is_inward = "inward" in meas_mode.lower() or (
        "abs" in meas_mode.lower() and abs(float(np.nanmin(i_scaled))) >= abs(float(np.nanmax(i_scaled)))
    )
    mag = -i_scaled if is_inward else i_scaled
    max_mag = float(np.nanmax(mag)) if np.any(np.isfinite(mag)) else float("nan")
    if not np.isfinite(max_mag) or max_mag <= 1e-12:
        return {"error": "Test-pulse current amplitude is zero or non-finite across all sweeps."}

    fit_model = str(kwargs.get("fit_model", "single_boltzmann")).strip().lower()
    h_norm, asymp_mag, fit_res = _normalize_inactivation_availability(
        v_pre,
        mag,
        fit_model,
        bool(kwargs.get("allow_pedestal", True)),
        float(kwargs.get("fit_v_min_mv", -140.0)),
        float(kwargs.get("fit_v_max_mv", 20.0)),
    )
    max_mag = asymp_mag
    if not fit_res.get("fit_valid") and fit_res.get("error"):
        warnings.append(str(fit_res["error"]))
    elif fit_res.get("fit_quality_warning"):
        warnings.append(str(fit_res["fit_quality_warning"]))

    badge_lines = []
    if fit_res.get("fit_valid"):
        badge_lines.append(f"NonInact = {fit_res['non_inactivating_pct']:.1f} %")
        badge_lines.append(f"V0.5 = {fit_res['v_half_mv']:.1f} mV | k = {fit_res['slope_k_mv']:.1f} mV")
        badge_lines.append(f"R^2 = {fit_res['r_squared']:.3f}")

    win_v: List[float] = []
    win_m_inf: List[float] = []
    win_prob: List[float] = []
    win_peak_v = float("nan")
    win_peak_p = float("nan")
    win_area = float("nan")
    if bool(kwargs.get("show_window_current", False)) and fit_res.get("fit_valid"):
        act_vh = kwargs.get("act_v_half_mv")
        act_k = kwargs.get("act_k_mv")
        if act_vh is not None and act_k is not None and np.isfinite(float(act_vh)) and float(act_k) > 0:
            w_out = compute_window_current_metrics(
                float(act_vh),
                float(act_k),
                float(fit_res["v_half_mv"]),
                float(fit_res["slope_k_mv"]),
                c_pedestal=float(fit_res["c_pedestal"]),
                v_min_mv=float(np.min(v_pre)) - 10.0,
                v_max_mv=max(float(np.max(v_pre)) + 30.0, float(act_vh) + 40.0),
            )
            win_v = w_out["v_grid_mv"].tolist()
            win_m_inf = w_out["m_inf"].tolist()
            win_prob = w_out["window_prob"].tolist()
            win_peak_v = w_out["window_peak_v_mv"]
            win_peak_p = w_out["window_peak_prob"]
            win_area = w_out["window_area_mv"]
            badge_lines.append(f"Window Peak = {win_peak_p:.3f} @ {win_peak_v:.1f} mV")

    metrics: Dict[str, Any] = {
        "v_half_mv": float(fit_res.get("v_half_mv", np.nan)),
        "slope_k_mv": float(fit_res.get("slope_k_mv", np.nan)),
        "non_inactivating_pct": float(fit_res.get("non_inactivating_pct", np.nan)),
        "boltzmann_r2": float(fit_res.get("r_squared", np.nan)),
        "fit_at_bounds": bool(fit_res.get("fit_at_bounds", False)),
        "i_test_max": float(-max_mag if is_inward else max_mag),
        "i_unit": corr["i_unit"],
        "ljp_applied_mv": ljp_applied,
        "window_peak_v_mv": win_peak_v,
        "window_peak_prob": win_peak_p,
        "window_area_mv": win_area,
        "v_cmd_source_used": v_src,
        "prepulse_voltages_mv": v_pre.tolist(),
        "test_currents": i_scaled.tolist(),
        "availability_h": h_norm.tolist(),
        "_fit_v_mv": fit_res["fit_v_mv"].tolist() if fit_res.get("fit_valid") else [],
        "_fit_h": fit_res["fit_h"].tolist() if fit_res.get("fit_valid") else [],
        "_win_v_mv": win_v,
        "_win_m_inf": win_m_inf,
        "_win_prob": win_prob,
        "_iv_y_label": (
            f"Test Current Density ({corr['i_unit']})"
            if corr["i_unit"] == "pA/pF"
            else f"Test Current ({corr['i_unit']})"
        ),
        "_h_badge_text": "\n".join(badge_lines),
        "_overlay_starts_s": [base_win[0], pre_win[0], test_win[0] + blank_ms * 1e-3],
        "_overlay_ends_s": [base_win[1], pre_win[1], test_win[1]],
        "_raw_arrays": {
            "sweep_index": np.arange(len(v_pre), dtype=int),
            "prepulse_voltage_mv": v_pre,
            "test_current": i_scaled,
            "peak_time_s": peak_times_s,
            "availability_h": h_norm,
        },
    }
    pk_t_in, pk_y_in = sample_sweeps_at_times(sweeps_pa, times, peak_times_s, kwargs.get("channel_units", "pA"))
    metrics["_peak_times_s"] = pk_t_in
    metrics["_peak_trace_y"] = pk_y_in
    if warnings:
        metrics["warnings"] = warnings
    return metrics


def _extract_binned_ramp_vectors(
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    cmd_waves: List[np.ndarray],
    v_src: str,
    base_win: Tuple[float, float],
    r_mask: np.ndarray,
    kwargs: Dict[str, Any],
) -> Tuple[List[np.ndarray], np.ndarray, np.ndarray, str]:
    """Average holding-corrected ramp segments and bin monotonically to <= 500 voltage points."""
    t_ref = times[0]
    subtract_hold = bool(kwargs.get("subtract_holding_baseline", True))
    ramp_segments: List[np.ndarray] = []
    for tr, tv in zip(sweeps_pa, times):
        if len(tr) != len(t_ref):
            continue
        offset = 0.0
        if subtract_hold and base_win[1] > base_win[0]:
            bm = (tv >= base_win[0]) & (tv <= base_win[1])
            if np.any(bm):
                offset = float(np.mean(tr[bm]))
        ramp_segments.append((tr - offset)[r_mask])
    if not ramp_segments:
        return [], np.array([]), np.array([]), v_src

    i_ramp_pa = np.mean(np.vstack(ramp_segments), axis=0)
    t_ramp = t_ref[r_mask]
    if cmd_waves and len(cmd_waves[0]) == len(t_ref):
        v_ramp_cmd = np.mean(np.vstack([cw[r_mask] for cw in cmd_waves if len(cw) == len(t_ref)]), axis=0)
    else:
        v0 = float(kwargs.get("ramp_v_start_mv", -100.0))
        v1 = float(kwargs.get("ramp_v_end_mv", 80.0))
        v_ramp_cmd = np.linspace(v0, v1, len(t_ramp))
        v_src = "manual"

    order = np.argsort(v_ramp_cmd)
    v_sorted, i_sorted = v_ramp_cmd[order], i_ramp_pa[order]
    max_bins = min(500, len(v_sorted))
    if len(v_sorted) > max_bins:
        edges = np.linspace(0, len(v_sorted), max_bins + 1, dtype=int)
        v_sorted = np.array([np.mean(v_sorted[edges[k] : edges[k + 1]]) for k in range(max_bins)], dtype=np.float64)
        i_sorted = np.array([np.mean(i_sorted[edges[k] : edges[k + 1]]) for k in range(max_bins)], dtype=np.float64)
    return ramp_segments, v_sorted, i_sorted, v_src


def analyze_voltage_ramp(
    data_list: Any,
    time_list: Any,
    sampling_rate: float,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Extract continuous I-V and G-V relationships from single or multi-sweep voltage-ramp recordings."""
    sweeps_pa, times = normalize_sweep_lists(data_list, time_list, kwargs.get("channel_units", "pA"))
    if not sweeps_pa:
        return {"error": "No sweeps available for Voltage Ramp analysis."}

    warnings: List[str] = []
    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.05)))
    ramp_start_s = (
        float(kwargs.get("ramp_start_s", 0.10)) + max(0.0, float(kwargs.get("artifact_blanking_ms", 1.0))) * 1e-3
    )
    ramp_end_s = float(kwargs.get("ramp_end_s", 1.10))
    if ramp_end_s <= ramp_start_s:
        return {"error": "Ramp End (s) must be greater than Ramp Start (s)."}

    cmd_waves, v_src, _ = resolve_command_waveforms(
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

    t_ref = times[0]
    r_mask = (t_ref >= ramp_start_s) & (t_ref <= ramp_end_s)
    if np.count_nonzero(r_mask) < 10:
        return {"error": "Fewer than 10 samples found inside [Ramp Start, Ramp End] window."}

    ramp_segments, v_sorted, i_sorted, v_src = _extract_binned_ramp_vectors(
        sweeps_pa, times, cmd_waves, v_src, base_win, r_mask, kwargs
    )
    if not ramp_segments:
        return {"error": "Ramp sweeps had mismatched lengths."}

    r_leak_gohm = float("nan")
    if str(kwargs.get("leak_mode", "none")).strip().lower() == "linear_subthreshold":
        leak_out = apply_subthreshold_linear_leak(
            v_sorted,
            i_sorted,
            leak_v_min_mv=float(kwargs.get("leak_v_min_mv", -110.0)),
            leak_v_max_mv=float(kwargs.get("leak_v_max_mv", -65.0)),
        )
        i_sorted = leak_out["i_corrected_pa"]
        r_leak_gohm = float(leak_out["r_leak_gohm"])
        if leak_out["warning"]:
            warnings.append(leak_out["warning"])

    ljp_eff = resolve_effective_ljp_mv(kwargs)
    ljp_applied = float(ljp_eff if v_src != "recorded_channel" else 0.0)
    corr = apply_clamp_corrections(
        v_sorted,
        i_sorted,
        ljp_mv=ljp_applied,
        apply_rs_correction=bool(kwargs.get("apply_rs_correction", False)),
        rs_mohm=float(kwargs.get("rs_mohm", 0.0)),
        rs_comp_pct=float(kwargs.get("rs_comp_pct", 0.0)),
        normalize_cm=bool(kwargs.get("normalize_cm", False)),
        cm_pf=float(kwargs.get("cm_pf", 25.0)),
    )
    warnings.extend(corr["warnings"])
    v_true = corr["v_true_mv"]
    i_scaled = corr["i_scaled"]

    e_rev_mv, erev_warn = estimate_reversal_potential(
        v_true,
        i_scaled,
        e_rev_mode=str(kwargs.get("e_rev_mode", "auto_zero_crossing")),
        fixed_e_rev_mv=float(kwargs.get("fixed_e_rev_mv", 0.0)),
    )
    if erev_warn:
        warnings.append(erev_warn)

    g_ramp = compute_chord_conductance(
        v_true, i_scaled, e_rev_mv, deadband_mv=float(kwargs.get("erev_deadband_mv", 2.5))
    )
    fit_boltz = bool(kwargs.get("fit_boltzmann_on_ramp", True))
    fit_res = (
        fit_boltzmann_activation(
            v_true,
            g_ramp,
            fit_v_min=float(kwargs.get("fit_v_min_mv", float(np.min(v_true)))),
            fit_v_max=float(kwargs.get("fit_v_max_mv", float(np.max(v_true)))),
        )
        if fit_boltz
        else {"fit_valid": False}
    )

    g_max_ramp = (
        float(fit_res["g_max"])
        if fit_res.get("fit_valid")
        else (float(np.nanmax(g_ramp)) if np.any(np.isfinite(g_ramp)) else float("nan"))
    )
    metrics: Dict[str, Any] = {
        "e_rev_mv": float(e_rev_mv),
        "g_max": g_max_ramp,
        "g_unit": corr["g_unit"],
        "i_unit": corr["i_unit"],
        "v_half_mv": float(fit_res.get("v_half_mv", np.nan)),
        "slope_k_mv": float(fit_res.get("slope_k_mv", np.nan)),
        "boltzmann_r2": float(fit_res.get("r_squared", np.nan)),
        "min_ramp_current": float(np.nanmin(i_scaled)),
        "max_ramp_current": float(np.nanmax(i_scaled)),
        "r_leak_gohm": r_leak_gohm,
        "ljp_applied_mv": ljp_applied,
        "v_cmd_source_used": v_src,
        "ramp_voltage_mv": v_true.tolist(),
        "ramp_current": i_scaled.tolist(),
        "ramp_conductance": g_ramp.tolist(),
        "_fit_v_mv": fit_res["fit_v_mv"].tolist() if fit_res.get("fit_valid") else [],
        "_fit_g": fit_res["fit_g"].tolist() if fit_res.get("fit_valid") else [],
        "_iv_y_label": (
            f"Current Density ({corr['i_unit']})" if corr["i_unit"] == "pA/pF" else f"Current ({corr['i_unit']})"
        ),
        "_gv_y_label": (
            f"Conductance Density ({corr['g_unit']})"
            if corr["g_unit"] == "nS/pF"
            else f"Conductance ({corr['g_unit']})"
        ),
        "_iv_badge_text": f"E_rev = {e_rev_mv:.1f} mV",
        "_gv_badge_text": (
            _format_gv_badge(fit_res, corr["g_unit"], e_rev_mv)
            if fit_res.get("fit_valid")
            else f"G_peak = {g_max_ramp:.2f} {corr['g_unit']}"
        ),
        "_overlay_starts_s": [base_win[0], ramp_start_s],
        "_overlay_ends_s": [base_win[1], ramp_end_s],
        "_raw_arrays": {
            "voltage_mv": v_true,
            "ramp_current": i_scaled,
            "ramp_conductance": g_ramp,
        },
    }
    raw_aligned = [tr[r_mask] for tr in sweeps_pa if len(tr) == len(t_ref)]
    if raw_aligned:
        inv_sc_r = 1.0 / max(current_scale_to_pa(kwargs.get("channel_units", "pA")), 1e-18)
        mean_raw_r = np.mean(np.vstack(raw_aligned), axis=0) * inv_sc_r
        t_rmp_seg = t_ref[r_mask]
        i_min_r, i_max_r = int(np.argmin(mean_raw_r)), int(np.argmax(mean_raw_r))
        metrics["_peak_times_s"] = [float(t_rmp_seg[i_min_r]), float(t_rmp_seg[i_max_r])]
        metrics["_peak_trace_y"] = [float(mean_raw_r[i_min_r]), float(mean_raw_r[i_max_r])]
    if warnings:
        metrics["warnings"] = warnings
    return metrics
