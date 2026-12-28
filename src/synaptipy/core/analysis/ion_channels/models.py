# src/synaptipy/core/analysis/ion_channels/models.py
# -*- coding: utf-8 -*-
"""
Biophysical curve-fitting models for voltage-clamp ion-channel analysis.

References
----------
- Hodgkin, A. L., & Huxley, A. F. (1952). J. Physiol., 117(4), 500-544.
- Goldman, D. E. (1943). J. Gen. Physiol., 27(1), 37-60.
- Hodgkin, A. L., & Katz, B. (1949). J. Physiol., 108(1), 37-77.
- Heinemann, S. H., & Conti, F. (1992). Methods Enzymol., 207, 131-148.
- Hille, B. (2001). Ion Channels of Excitable Membranes (3rd ed.). Sinauer.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np
from scipy.optimize import curve_fit

FARADAY_C_MOL: float = 96485.33212331002
GAS_CONSTANT_J_MOL_K: float = 8.31446261815324


def _evaluate_fit_qc(
    popt: np.ndarray,
    lower_bounds: Sequence[float],
    upper_bounds: Sequence[float],
    r2: float,
    min_r2: float = 0.50,
) -> Tuple[bool, Optional[str]]:
    """Detect parameter boundary pinning or poor R^2 on bounded nonlinear curve fits."""
    at_bounds = False
    for val, lo, hi in zip(popt, lower_bounds, upper_bounds):
        span = max(abs(float(hi) - float(lo)), 1e-9)
        if abs(float(val) - float(lo)) <= 1e-4 * span or abs(float(hi) - float(val)) <= 1e-4 * span:
            at_bounds = True
            break
    reasons: list[str] = []
    if at_bounds:
        reasons.append("one or more fitted parameters pinned to box bounds")
    if not np.isfinite(r2) or float(r2) < min_r2:
        reasons.append(f"low goodness-of-fit (R^2={r2:.3f} < {min_r2:.2f})")
    return at_bounds, ("; ".join(reasons) if reasons else None)


def compute_r_squared(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    """Return coefficient of determination R^2 for finite residuals."""
    mask = np.isfinite(y_true) & np.isfinite(y_pred)
    if np.count_nonzero(mask) < 2:
        return float("nan")
    yt = y_true[mask]
    yp = y_pred[mask]
    ss_res = float(np.sum((yt - yp) ** 2))
    ss_tot = float(np.sum((yt - np.mean(yt)) ** 2))
    if ss_tot <= 1e-15:
        return 1.0 if ss_res <= 1e-15 else 0.0
    return float(1.0 - ss_res / ss_tot)


def boltzmann_activation(v_mv: np.ndarray, g_max: float, v_half_mv: float, k_mv: float) -> np.ndarray:
    """Single Boltzmann activation conductance curve G(V) = G_max / (1 + exp((V_0.5 - V) / k))."""
    v = np.asarray(v_mv, dtype=np.float64)
    k_safe = max(abs(float(k_mv)), 1e-6)
    arg = np.clip((float(v_half_mv) - v) / k_safe, -60.0, 60.0)
    return float(g_max) / (1.0 + np.exp(arg))


def _boltzmann_activation_jac(v_mv: np.ndarray, g_max: float, v_half_mv: float, k_mv: float) -> np.ndarray:
    """Analytical Jacobian for single Boltzmann activation curve_fit."""
    v = np.asarray(v_mv, dtype=np.float64)
    k_safe = max(abs(float(k_mv)), 1e-6)
    arg = np.clip((float(v_half_mv) - v) / k_safe, -60.0, 60.0)
    exp_a = np.exp(arg)
    denom = 1.0 + exp_a
    sig = 1.0 / denom
    d_gmax = sig
    common = -float(g_max) * exp_a / (denom * denom)
    d_vhalf = common / k_safe
    d_k = -common * (float(v_half_mv) - v) / (k_safe * k_safe)
    return np.column_stack((d_gmax, d_vhalf, d_k))


def double_boltzmann_activation(
    v_mv: np.ndarray,
    g_max_1: float,
    v_half_1: float,
    k_1: float,
    g_max_2: float,
    v_half_2: float,
    k_2: float,
) -> np.ndarray:
    """Sum of two Boltzmann activation components (e.g., low- and high-voltage-activated populations)."""
    return boltzmann_activation(v_mv, g_max_1, v_half_1, k_1) + boltzmann_activation(v_mv, g_max_2, v_half_2, k_2)


def _select_fit_mask(
    x_vals: np.ndarray,
    y_vals: np.ndarray,
    x_min: Optional[float] = None,
    x_max: Optional[float] = None,
) -> np.ndarray:
    """Boolean mask of finite (x, y) pairs within optional [x_min, x_max] bounds."""
    mask = np.isfinite(x_vals) & np.isfinite(y_vals)
    if x_min is not None and np.isfinite(x_min):
        mask &= x_vals >= float(x_min)
    if x_max is not None and np.isfinite(x_max):
        mask &= x_vals <= float(x_max)
    return mask


def fit_boltzmann_activation(
    v_mv: np.ndarray,
    g_vals: np.ndarray,
    *,
    fit_v_min: Optional[float] = None,
    fit_v_max: Optional[float] = None,
    double: bool = False,
) -> Dict[str, Any]:
    """Fit single or double Boltzmann activation isotherm over [fit_v_min, fit_v_max]."""
    v_arr = np.asarray(v_mv, dtype=np.float64)
    g_arr = np.asarray(g_vals, dtype=np.float64)
    mask = _select_fit_mask(v_arr, g_arr, fit_v_min, fit_v_max)
    vf, gf = v_arr[mask], g_arr[mask]
    min_pts = 6 if double else 4
    if vf.size < min_pts:
        return {"fit_valid": False, "error": f"Need >= {min_pts} finite G-V points in fit range (got {vf.size})."}

    order = np.argsort(vf)
    vf, gf = vf[order], gf[order]
    g_peak = max(float(np.max(gf)), 1e-9)
    half_idx = int(np.argmin(np.abs(gf - 0.5 * g_peak)))
    vh_init = float(vf[half_idx])
    v_lo, v_hi = float(np.min(vf)) - 40.0, float(np.max(vf)) + 40.0

    if not double:
        p0 = [g_peak, vh_init, 6.5]
        bounds = ([0.0, v_lo, 0.2], [g_peak * 4.0 + 1e-6, v_hi, 60.0])
        try:
            popt, _ = curve_fit(
                boltzmann_activation,
                vf,
                gf,
                p0=p0,
                bounds=bounds,
                jac=_boltzmann_activation_jac,
                maxfev=8000,
            )
        except Exception as exc:
            return {"fit_valid": False, "error": f"Single Boltzmann fit did not converge: {exc}"}
        pred = boltzmann_activation(vf, *popt)
        r2_val = compute_r_squared(gf, pred)
        at_bounds, qc_warn = _evaluate_fit_qc(popt, bounds[0], bounds[1], r2_val)
        v_dense = np.linspace(float(np.min(vf)), float(np.max(vf)), 200)
        g_dense = boltzmann_activation(v_dense, *popt)
        return {
            "fit_valid": True,
            "model": "single_boltzmann",
            "g_max": float(popt[0]),
            "v_half_mv": float(popt[1]),
            "slope_k_mv": float(popt[2]),
            "r_squared": r2_val,
            "fit_at_bounds": at_bounds,
            "fit_quality_warning": qc_warn,
            "fit_v_mv": v_dense,
            "fit_g": g_dense,
            "fit_g_norm": g_dense / max(float(popt[0]), 1e-12),
        }

    v_span = max(float(vf[-1] - vf[0]), 10.0)
    p0_dbl = [0.45 * g_peak, vh_init - 0.18 * v_span, 5.5, 0.55 * g_peak, vh_init + 0.15 * v_span, 7.5]
    bounds_dbl = ([0.0, v_lo, 0.2, 0.0, v_lo, 0.2], [g_peak * 3.0, v_hi, 50.0, g_peak * 3.0, v_hi, 50.0])
    try:
        popt, _ = curve_fit(double_boltzmann_activation, vf, gf, p0=p0_dbl, bounds=bounds_dbl, maxfev=12000)
    except Exception as exc:
        return {"fit_valid": False, "error": f"Double Boltzmann fit did not converge: {exc}"}

    if popt[1] > popt[4]:
        popt = np.array([popt[3], popt[4], popt[5], popt[0], popt[1], popt[2]], dtype=float)
    pred = double_boltzmann_activation(vf, *popt)
    g_tot = float(popt[0] + popt[3])
    v_dense = np.linspace(float(np.min(vf)), float(np.max(vf)), 200)
    g_dense = double_boltzmann_activation(v_dense, *popt)
    frac_1 = float(popt[0] / max(g_tot, 1e-12))
    return {
        "fit_valid": True,
        "model": "double_boltzmann",
        "g_max": g_tot,
        "v_half_mv": float(popt[1] if frac_1 >= 0.5 else popt[4]),
        "slope_k_mv": float(popt[2] if frac_1 >= 0.5 else popt[5]),
        "g_max_1": float(popt[0]),
        "v_half_1_mv": float(popt[1]),
        "slope_k_1_mv": float(popt[2]),
        "g_max_2": float(popt[3]),
        "v_half_2_mv": float(popt[4]),
        "slope_k_2_mv": float(popt[5]),
        "fraction_1": frac_1,
        "r_squared": compute_r_squared(gf, pred),
        "fit_v_mv": v_dense,
        "fit_g": g_dense,
        "fit_g_norm": g_dense / max(g_tot, 1e-12),
    }


def ghk_driving_term(
    v_mv: np.ndarray,
    *,
    z_ion: int = 2,
    c_in_mm: float = 0.0001,
    c_out_mm: float = 2.0,
    temp_c: float = 34.0,
) -> np.ndarray:
    """Dimensionless-scaled GHK constant-field flux factor avoiding 0/0 at V = 0 mV (Goldman, 1943)."""
    if int(z_ion) == 0:
        raise ValueError("GHK ion valence z_ion must be non-zero.")
    v_volts = np.asarray(v_mv, dtype=np.float64) * 1e-3
    rt_zf = (GAS_CONSTANT_J_MOL_K * (float(temp_c) + 273.15)) / (float(z_ion) * FARADAY_C_MOL)
    u = v_volts / rt_zf  # dimensionless zFV / RT
    exp_neg_u = np.exp(np.clip(-u, -60.0, 60.0))
    # Use smooth Taylor series u / (1 - exp(-u)) ~= 1 + u/2 + u^2/12 near u = 0
    near_zero = np.abs(u) < 1e-5
    u_safe = np.where(near_zero, 1e-5, u)
    ratio = np.where(
        near_zero,
        1.0 + 0.5 * u + (u * u) / 12.0,
        u_safe / (1.0 - np.exp(np.clip(-u_safe, -60.0, 60.0))),
    )
    # Return driving factor in mV-equivalent scale so p_scale has conductance-like units (nS-equiv)
    return float(rt_zf * 1000.0) * ratio * (float(c_in_mm) - float(c_out_mm) * exp_neg_u) / max(float(c_out_mm), 1e-9)


def fit_boltzmann_ghk_current(
    v_mv: np.ndarray,
    i_vals: np.ndarray,
    *,
    z_ion: int = 2,
    c_in_mm: float = 0.0001,
    c_out_mm: float = 2.0,
    temp_c: float = 34.0,
    fit_v_min: Optional[float] = None,
    fit_v_max: Optional[float] = None,
) -> Dict[str, Any]:
    """Fit Boltzmann open probability multiplied by GHK constant-field current directly to I(V)."""
    if int(z_ion) == 0:
        return {"fit_valid": False, "error": "GHK ion valence z_ion must be non-zero."}
    v_arr = np.asarray(v_mv, dtype=np.float64)
    i_arr = np.asarray(i_vals, dtype=np.float64)
    mask = _select_fit_mask(v_arr, i_arr, fit_v_min, fit_v_max)
    vf, ic = v_arr[mask], i_arr[mask]
    if vf.size < 4:
        return {"fit_valid": False, "error": f"Need >= 4 finite I-V points for Boltzmann-GHK fit (got {vf.size})."}

    order = np.argsort(vf)
    vf, ic = vf[order], ic[order]

    def _model(v_in: np.ndarray, p_scale: float, vh: float, k_s: float) -> np.ndarray:
        p_open = boltzmann_activation(v_in, 1.0, vh, k_s)
        drive = ghk_driving_term(v_in, z_ion=z_ion, c_in_mm=c_in_mm, c_out_mm=c_out_mm, temp_c=temp_c)
        return float(p_scale) * p_open * drive

    pk_idx = int(np.argmax(np.abs(ic)))
    vh_guess = float(vf[max(0, pk_idx - 1)]) - 8.0
    drv_at_pk = float(
        abs(ghk_driving_term(np.array([vf[pk_idx]]), z_ion=z_ion, c_in_mm=c_in_mm, c_out_mm=c_out_mm, temp_c=temp_c)[0])
    )
    p_init = max(abs(float(ic[pk_idx])) / max(drv_at_pk, 1.0), 0.1)
    v_lo, v_hi = float(np.min(vf)) - 40.0, float(np.max(vf)) + 40.0
    try:
        popt, _ = curve_fit(
            _model,
            vf,
            ic,
            p0=[p_init, vh_guess, 5.5],
            bounds=([0.0, v_lo, 0.2], [p_init * 25.0 + 1e4, v_hi, 50.0]),
            maxfev=10000,
        )
    except Exception as exc:
        return {"fit_valid": False, "error": f"Boltzmann-GHK fit did not converge: {exc}"}

    pred_i = _model(vf, *popt)
    r2_ghk = compute_r_squared(ic, pred_i)
    ghk_bounds = ([0.0, v_lo, 0.2], [p_init * 25.0 + 1e4, v_hi, 50.0])
    at_bounds_ghk, qc_warn_ghk = _evaluate_fit_qc(popt, ghk_bounds[0], ghk_bounds[1], r2_ghk)
    v_dense = np.linspace(float(np.min(vf)), float(np.max(vf)), 200)
    i_dense = _model(v_dense, *popt)
    p_open_dense = boltzmann_activation(v_dense, 1.0, float(popt[1]), float(popt[2]))
    rt_zf_mv = 1000.0 * (GAS_CONSTANT_J_MOL_K * (float(temp_c) + 273.15)) / (float(z_ion) * FARADAY_C_MOL)
    nernst_mv = float(rt_zf_mv * np.log(max(float(c_out_mm), 1e-12) / max(float(c_in_mm), 1e-12)))
    return {
        "fit_valid": True,
        "model": "boltzmann_ghk",
        "g_max": float(popt[0]),
        "v_half_mv": float(popt[1]),
        "slope_k_mv": float(popt[2]),
        "e_rev_nernst_mv": nernst_mv,
        "r_squared": r2_ghk,
        "fit_at_bounds": at_bounds_ghk,
        "fit_quality_warning": qc_warn_ghk,
        "fit_v_mv": v_dense,
        "fit_i": i_dense,
        "fit_g": float(popt[0]) * p_open_dense,
        "fit_g_norm": p_open_dense,
    }


def boltzmann_inactivation(v_mv: np.ndarray, v_half_mv: float, k_mv: float, c_pedestal: float = 0.0) -> np.ndarray:
    """Steady-state inactivation availability h(V) = c + (1 - c) / (1 + exp((V - V_0.5) / k))."""
    v = np.asarray(v_mv, dtype=np.float64)
    k_safe = max(abs(float(k_mv)), 1e-6)
    c_clamped = float(np.clip(c_pedestal, 0.0, 1.0))
    arg = np.clip((v - float(v_half_mv)) / k_safe, -60.0, 60.0)
    return c_clamped + (1.0 - c_clamped) / (1.0 + np.exp(arg))


def double_boltzmann_inactivation(
    v_mv: np.ndarray,
    frac_1: float,
    vh_1: float,
    k_1: float,
    vh_2: float,
    k_2: float,
    c_pedestal: float,
) -> np.ndarray:
    """Two-component steady-state inactivation with non-inactivating pedestal c."""
    v = np.asarray(v_mv, dtype=np.float64)
    c = float(np.clip(c_pedestal, 0.0, 0.95))
    f1 = float(np.clip(frac_1, 0.0, 1.0))
    s1 = 1.0 / (1.0 + np.exp(np.clip((v - float(vh_1)) / max(abs(float(k_1)), 1e-6), -60.0, 60.0)))
    s2 = 1.0 / (1.0 + np.exp(np.clip((v - float(vh_2)) / max(abs(float(k_2)), 1e-6), -60.0, 60.0)))
    return c + (1.0 - c) * (f1 * s1 + (1.0 - f1) * s2)


def fit_boltzmann_inactivation(
    v_pre_mv: np.ndarray,
    h_norm: np.ndarray,
    *,
    allow_pedestal: bool = True,
    double: bool = False,
    fit_v_min: Optional[float] = None,
    fit_v_max: Optional[float] = None,
) -> Dict[str, Any]:
    """Fit single or double steady-state inactivation Boltzmann isotherm to normalized availability h(V)."""
    v_arr = np.asarray(v_pre_mv, dtype=np.float64)
    h_arr = np.asarray(h_norm, dtype=np.float64)
    mask = _select_fit_mask(v_arr, h_arr, fit_v_min, fit_v_max)
    vf, hf = v_arr[mask], h_arr[mask]
    min_pts = 6 if double else 4
    if vf.size < min_pts:
        return {"fit_valid": False, "error": f"Need >= {min_pts} finite h-V points in fit range (got {vf.size})."}

    order = np.argsort(vf)
    vf, hf = vf[order], hf[order]
    c_hi = 0.95 if allow_pedestal else 1e-9
    c_guess = float(np.clip(np.min(hf[-max(1, len(hf) // 5) :]), 0.0, 0.5)) if allow_pedestal else 0.0
    mid_target = 0.5 * (1.0 + c_guess)
    vh_init = float(vf[int(np.argmin(np.abs(hf - mid_target)))])
    v_lo, v_hi = float(np.min(vf)) - 40.0, float(np.max(vf)) + 40.0

    if not double:
        try:
            popt, _ = curve_fit(
                boltzmann_inactivation,
                vf,
                hf,
                p0=[vh_init, 6.5, c_guess],
                bounds=([v_lo, 0.2, 0.0], [v_hi, 60.0, c_hi]),
                maxfev=8000,
            )
        except Exception as exc:
            return {"fit_valid": False, "error": f"Inactivation Boltzmann fit did not converge: {exc}"}
        pred = boltzmann_inactivation(vf, *popt)
        r2_in = compute_r_squared(hf, pred)
        in_bounds = ([v_lo, 0.2, 0.0], [v_hi, 60.0, c_hi])
        at_bounds_in, qc_warn_in = _evaluate_fit_qc(popt, in_bounds[0], in_bounds[1], r2_in)
        v_dense = np.linspace(float(np.min(vf)), float(np.max(vf)), 200)
        h_dense = boltzmann_inactivation(v_dense, *popt)
        c_val = float(popt[2]) if allow_pedestal else 0.0
        return {
            "fit_valid": True,
            "model": "single_boltzmann",
            "v_half_mv": float(popt[0]),
            "slope_k_mv": float(popt[1]),
            "non_inactivating_pct": 100.0 * c_val,
            "c_pedestal": c_val,
            "r_squared": r2_in,
            "fit_at_bounds": at_bounds_in,
            "fit_quality_warning": qc_warn_in,
            "fit_v_mv": v_dense,
            "fit_h": h_dense,
        }

    v_span = max(float(vf[-1] - vf[0]), 10.0)
    p0_d = [0.55, vh_init - 0.15 * v_span, 5.5, vh_init + 0.15 * v_span, 8.0, c_guess]
    b_d = ([0.02, v_lo, 0.2, v_lo, 0.2, 0.0], [0.98, v_hi, 50.0, v_hi, 50.0, c_hi])
    try:
        popt, _ = curve_fit(double_boltzmann_inactivation, vf, hf, p0=p0_d, bounds=b_d, maxfev=12000)
    except Exception as exc:
        return {"fit_valid": False, "error": f"Double inactivation Boltzmann fit did not converge: {exc}"}
    if popt[1] > popt[3]:
        popt = np.array([1.0 - popt[0], popt[3], popt[4], popt[1], popt[2], popt[5]], dtype=float)
    pred = double_boltzmann_inactivation(vf, *popt)
    v_dense = np.linspace(float(np.min(vf)), float(np.max(vf)), 200)
    h_dense = double_boltzmann_inactivation(v_dense, *popt)
    dom_first = float(popt[0]) >= 0.5
    return {
        "fit_valid": True,
        "model": "double_boltzmann",
        "v_half_mv": float(popt[1] if dom_first else popt[3]),
        "slope_k_mv": float(popt[2] if dom_first else popt[4]),
        "fraction_1": float(popt[0]),
        "v_half_1_mv": float(popt[1]),
        "slope_k_1_mv": float(popt[2]),
        "v_half_2_mv": float(popt[3]),
        "slope_k_2_mv": float(popt[4]),
        "non_inactivating_pct": 100.0 * float(popt[5]),
        "c_pedestal": float(popt[5]),
        "r_squared": compute_r_squared(hf, pred),
        "fit_v_mv": v_dense,
        "fit_h": h_dense,
    }


def compute_window_current_metrics(
    act_v_half_mv: float,
    act_k_mv: float,
    inact_v_half_mv: float,
    inact_k_mv: float,
    c_pedestal: float = 0.0,
    v_min_mv: float = -130.0,
    v_max_mv: float = 60.0,
) -> Dict[str, Any]:
    """Evaluate steady-state window current probability P_win(V) = m_inf(V) * h_inf(V)."""
    v_grid = np.linspace(float(v_min_mv), float(v_max_mv), 400)
    m_curve = boltzmann_activation(v_grid, 1.0, float(act_v_half_mv), float(act_k_mv))
    h_curve = boltzmann_inactivation(v_grid, float(inact_v_half_mv), float(inact_k_mv), float(c_pedestal))
    h_transient = boltzmann_inactivation(v_grid, float(inact_v_half_mv), float(inact_k_mv), 0.0)
    p_win = m_curve * h_curve
    p_overlap = m_curve * h_transient
    pk_idx = int(np.argmax(p_overlap))
    cross_idx = int(np.argmin(np.abs(m_curve - h_transient)))
    area_mv = float(np.trapezoid(p_overlap, v_grid))
    return {
        "v_grid_mv": v_grid,
        "m_inf": m_curve,
        "h_inf": h_curve,
        "window_prob": p_win,
        "window_peak_v_mv": float(v_grid[pk_idx]),
        "window_peak_prob": float(p_win[pk_idx]),
        "window_crossover_v_mv": float(v_grid[cross_idx]),
        "window_area_mv": area_mv,
    }


def _empty_step_kinetics(pers_ratio: float = float("nan")) -> Dict[str, float]:
    """Return default NaN dictionary for single-step gating kinetics."""
    return {
        "tau_act_ms": float("nan"),
        "tau_inact_fast_ms": float("nan"),
        "tau_inact_slow_ms": float("nan"),
        "persistent_ratio": pers_ratio,
        "kinetics_r2": float("nan"),
    }


def _fit_hh_mph_envelope(
    t0: np.ndarray,
    s_trace: np.ndarray,
    pk_idx: int,
    s_peak: float,
    s_ss: float,
    pers_ratio: float,
    hh_power: int,
) -> Optional[Dict[str, float]]:
    """Fit Hodgkin-Huxley m^p * h step envelope; return None on non-convergence."""
    dur = max(float(t0[-1]), 1e-4)
    p_exp = max(1, int(hh_power))

    def _hh_env(tv: np.ndarray, amp: float, tm: float, th: float, ss: float) -> np.ndarray:
        m_term = np.power(1.0 - np.exp(-np.clip(tv / max(tm, 1e-6), 0.0, 60.0)), p_exp)
        h_term = np.exp(-np.clip(tv / max(th, 1e-5), 0.0, 60.0))
        return amp * m_term * h_term + ss

    tm_g = max(float(t0[pk_idx]) / max(1.2, float(p_exp)), 5e-5)
    th_g = max(0.25 * dur, tm_g * 2.5)
    try:
        popt, _ = curve_fit(
            _hh_env,
            t0,
            s_trace,
            p0=[s_peak * 1.4, tm_g, th_g, s_ss],
            bounds=([0.0, 1e-5, 5e-5, -0.2 * s_peak], [s_peak * 10.0, dur * 2.0, dur * 20.0, s_peak * 1.2]),
            maxfev=6000,
        )
        pred = _hh_env(t0, *popt)
        return {
            "tau_act_ms": float(popt[1]) * 1000.0,
            "tau_inact_fast_ms": float(popt[2]) * 1000.0,
            "tau_inact_slow_ms": float("nan"),
            "persistent_ratio": pers_ratio,
            "kinetics_r2": compute_r_squared(s_trace, pred),
            "_fit_rel_t": t0,
            "_fit_pos_y": pred,
        }
    except Exception:
        return None


def _fit_post_peak_inact_decay(
    t_post: np.ndarray,
    s_post: np.ndarray,
    s_peak: float,
    s_ss: float,
    pers_ratio: float,
    bi_decay: bool,
) -> Optional[Dict[str, float]]:
    """Fit post-peak mono- or bi-exponential inactivation decay; return None on non-convergence."""
    span = max(float(t_post[-1]), 1e-4)
    amp = max(s_peak - s_ss, 1e-6)
    if bi_decay and t_post.size >= 10:

        def _bi(tv: np.ndarray, a1: float, t1: float, a2: float, t2: float, c0: float) -> np.ndarray:
            return a1 * np.exp(-np.clip(tv / t1, 0.0, 60.0)) + a2 * np.exp(-np.clip(tv / t2, 0.0, 60.0)) + c0

        try:
            popt, _ = curve_fit(
                _bi,
                t_post,
                s_post,
                p0=[0.65 * amp, 0.15 * span, 0.35 * amp, 0.6 * span, s_ss],
                bounds=(
                    [0.0, 2e-5, 0.0, 5e-5, -0.2 * s_peak],
                    [amp * 3.0, span * 5.0, amp * 3.0, span * 15.0, s_peak * 1.2],
                ),
                maxfev=8000,
            )
            tf, ts = sorted((float(popt[1]) * 1000.0, float(popt[3]) * 1000.0))
            pred_bi = _bi(t_post, *popt)
            return {
                "tau_act_ms": float("nan"),
                "tau_inact_fast_ms": tf,
                "tau_inact_slow_ms": ts,
                "persistent_ratio": pers_ratio,
                "kinetics_r2": compute_r_squared(s_post, pred_bi),
                "_fit_rel_t": t_post,
                "_fit_pos_y": pred_bi,
            }
        except Exception:
            pass

    def _mono(tv: np.ndarray, a1: float, t1: float, c0: float) -> np.ndarray:
        return a1 * np.exp(-np.clip(tv / t1, 0.0, 60.0)) + c0

    try:
        popt, _ = curve_fit(
            _mono,
            t_post,
            s_post,
            p0=[amp, 0.25 * span, s_ss],
            bounds=([0.0, 1e-5, -0.2 * s_peak], [amp * 3.0, span * 15.0, s_peak * 1.2]),
            maxfev=5000,
        )
        pred_m = _mono(t_post, *popt)
        return {
            "tau_act_ms": float("nan"),
            "tau_inact_fast_ms": float(popt[1]) * 1000.0,
            "tau_inact_slow_ms": float("nan"),
            "persistent_ratio": pers_ratio,
            "kinetics_r2": compute_r_squared(s_post, pred_m),
            "_fit_rel_t": t_post,
            "_fit_pos_y": pred_m,
        }
    except Exception:
        return None


def fit_step_gating_kinetics(
    t_step_s: np.ndarray,
    i_step_pa: np.ndarray,
    *,
    polarity: str = "inward",
    kinetic_model: str = "mono_decay",
    hh_power: int = 3,
) -> Dict[str, float]:
    """Fit single-step gating kinetics (post-peak mono/bi-exp decay or Hodgkin-Huxley m^p*h envelope)."""
    t = np.asarray(t_step_s, dtype=np.float64)
    y = np.asarray(i_step_pa, dtype=np.float64)
    if t.size < 8:
        return _empty_step_kinetics()

    t0 = t - float(t[0])
    is_inward = polarity == "inward" or (polarity == "auto" and abs(float(np.min(y))) >= abs(float(np.max(y))))
    s_trace = -y if is_inward else y
    pk_idx = int(np.argmax(s_trace))
    s_peak = float(s_trace[pk_idx])
    if s_peak <= 1e-9:
        return _empty_step_kinetics()

    tail_slice = s_trace[max(pk_idx, int(0.8 * len(s_trace))) :]
    s_ss = max(0.0, float(np.mean(tail_slice))) if tail_slice.size else 0.0
    pers_ratio = float(np.clip(s_ss / s_peak, 0.0, 1.5))

    if kinetic_model == "hh_mph":
        hh_res = _fit_hh_mph_envelope(t0, s_trace, pk_idx, s_peak, s_ss, pers_ratio, hh_power)
        if hh_res is not None:
            rel_t = hh_res.pop("_fit_rel_t")
            pos_y = hh_res.pop("_fit_pos_y")
            hh_res["_fit_time_s"] = t[0] + rel_t
            hh_res["_fit_current_pa"] = -pos_y if is_inward else pos_y
            return hh_res

    t_post = t0[pk_idx:] - float(t0[pk_idx])
    s_post = s_trace[pk_idx:]
    if t_post.size >= 6 and (s_peak - s_ss) > 0.12 * s_peak:
        dec_res = _fit_post_peak_inact_decay(t_post, s_post, s_peak, s_ss, pers_ratio, kinetic_model == "bi_decay")
        if dec_res is not None:
            rel_t = dec_res.pop("_fit_rel_t")
            pos_y = dec_res.pop("_fit_pos_y")
            dec_res["_fit_time_s"] = t[pk_idx] + rel_t
            dec_res["_fit_current_pa"] = -pos_y if is_inward else pos_y
            return dec_res

    t_rise = t0[: max(pk_idx + 1, 6)]
    s_rise = s_trace[: max(pk_idx + 1, 6)]

    def _rise(tv: np.ndarray, amp: float, tm: float, y0: float) -> np.ndarray:
        return y0 + amp * (1.0 - np.exp(-np.clip(tv / tm, 0.0, 60.0)))

    try:
        span_r = max(float(t_rise[-1]), 1e-4)
        popt, _ = curve_fit(
            _rise,
            t_rise,
            s_rise,
            p0=[s_peak, 0.25 * span_r, float(s_rise[0])],
            bounds=([0.0, 1e-5, -0.5 * s_peak], [s_peak * 3.0, span_r * 10.0, s_peak]),
            maxfev=5000,
        )
        return {
            "tau_act_ms": float(popt[1]) * 1000.0,
            "tau_inact_fast_ms": float("nan"),
            "tau_inact_slow_ms": float("nan"),
            "persistent_ratio": pers_ratio,
            "kinetics_r2": compute_r_squared(s_rise, _rise(t_rise, *popt)),
        }
    except Exception:
        return _empty_step_kinetics(pers_ratio)


def hill_equation(conc: np.ndarray, y_min: float, y_max: float, ec50: float, hill_n: float) -> np.ndarray:
    """4-parameter Hill-Langmuir concentration-response curve."""
    c = np.maximum(np.asarray(conc, dtype=np.float64), 0.0)
    ec_safe = max(float(ec50), 1e-12)
    ratio = np.power(np.maximum(c / ec_safe, 0.0), float(hill_n))
    return float(y_min) + (float(y_max) - float(y_min)) / (1.0 + ratio)


def fit_hill_equation(conc_um: np.ndarray, responses: np.ndarray) -> Dict[str, Any]:
    """Fit 4-parameter Hill equation to concentration-response pairs (conc >= 0 uM)."""
    c_arr = np.asarray(conc_um, dtype=np.float64)
    y_arr = np.asarray(responses, dtype=np.float64)
    mask = np.isfinite(c_arr) & np.isfinite(y_arr) & (c_arr >= 0.0)
    cf, yf = c_arr[mask], y_arr[mask]
    pos_c = cf[cf > 0.0]
    if cf.size < 3 or pos_c.size < 2:
        return {"fit_valid": False, "error": "Need >= 3 dose levels (with >= 2 non-zero concentrations) for Hill fit."}

    y_hi = float(np.max(yf))
    y_lo = float(np.min(yf))
    span = max(y_hi - y_lo, 1e-9)
    # Determine whether drug inhibits (response drops with concentration) or activates
    order = np.argsort(cf)
    inhibits = float(yf[order[-1]]) <= float(yf[order[0]])
    p0 = [y_lo if inhibits else y_hi, y_hi if inhibits else y_lo, float(np.median(pos_c)), 1.0]
    c_min_pos, c_max_pos = float(np.min(pos_c)), float(np.max(pos_c))
    bounds = (
        [y_lo - 0.5 * span, y_lo - 0.5 * span, c_min_pos * 1e-3, 0.1],
        [y_hi + 0.5 * span, y_hi + 0.5 * span, c_max_pos * 1e3, 8.0],
    )
    try:
        popt, _ = curve_fit(hill_equation, cf, yf, p0=p0, bounds=bounds, maxfev=8000)
    except Exception as exc:
        return {"fit_valid": False, "error": f"Hill equation fit did not converge: {exc}"}

    pred = hill_equation(cf, *popt)
    c_dense = np.geomspace(max(c_min_pos * 0.2, 1e-6), c_max_pos * 2.5, 200)
    if np.any(cf == 0.0):
        c_dense = np.concatenate(([0.0], c_dense))
    y_dense = hill_equation(c_dense, *popt)
    max_block_pct = 100.0 * (
        1.0 - min(float(popt[0]), float(popt[1])) / max(abs(max(float(popt[0]), float(popt[1]))), 1e-12)
    )
    return {
        "fit_valid": True,
        "ic50_um": float(popt[2]),
        "hill_slope": float(popt[3]),
        "response_bottom": float(popt[0]),
        "response_top": float(popt[1]),
        "max_effect_pct": float(np.clip(max_block_pct, 0.0, 100.0)),
        "r_squared": compute_r_squared(yf, pred),
        "fit_conc_um": c_dense,
        "fit_response": y_dense,
    }


def nonstationary_parabola(mean_i: np.ndarray, unitary_i: float, n_channels: float, var_bg: float) -> np.ndarray:
    """Variance-mean relationship var(I) = i * <I> - <I>^2 / N + var_0 (Heinemann & Conti, 1992)."""
    m = np.asarray(mean_i, dtype=np.float64)
    return float(unitary_i) * m - (m * m) / max(float(n_channels), 1e-6) + float(var_bg)


def fit_nonstationary_parabola(mean_i_abs: np.ndarray, var_i: np.ndarray) -> Dict[str, Any]:
    """Fit non-stationary fluctuation variance-mean parabola to estimate unitary current i and channel count N."""
    m_arr = np.asarray(mean_i_abs, dtype=np.float64)
    v_arr = np.asarray(var_i, dtype=np.float64)
    mask = np.isfinite(m_arr) & np.isfinite(v_arr) & (m_arr >= 0.0) & (v_arr >= 0.0)
    mf, vf = m_arr[mask], v_arr[mask]
    if mf.size < 5 or float(np.ptp(mf)) <= 1e-9:
        return {"fit_valid": False, "error": "Insufficient variance-mean dynamic range for parabolic NSFA fit."}

    order = np.argsort(mf)
    mf, vf = mf[order], vf[order]
    m_max = float(np.max(mf))
    v_bg_guess = max(0.0, float(np.percentile(vf[: max(2, len(vf) // 6)], 25)))
    # Initial slope d(var)/d(<I>) at low <I> estimates unitary current i
    low_n = max(3, len(mf) // 3)
    slope_init, _ = np.polyfit(mf[:low_n], vf[:low_n], 1)
    i_guess = max(float(slope_init), float(np.max(vf) - v_bg_guess) / max(0.25 * m_max, 1e-6), 0.02)
    n_guess = max(m_max / max(i_guess * 0.6, 1e-6), 2.0)

    try:
        popt, _ = curve_fit(
            nonstationary_parabola,
            mf,
            vf,
            p0=[i_guess, n_guess, v_bg_guess],
            bounds=([1e-4, 1.0, 0.0], [max(m_max * 2.0, 100.0), 1e7, max(float(np.max(vf)), 1.0)]),
            maxfev=8000,
        )
    except Exception as exc:
        return {"fit_valid": False, "error": f"Non-stationary fluctuation parabola fit failed: {exc}"}

    unitary_i, n_chan, var_bg = float(popt[0]), float(popt[1]), float(popt[2])
    pred = nonstationary_parabola(mf, *popt)
    po_max = float(np.clip(m_max / max(unitary_i * n_chan, 1e-12), 0.0, 1.0))
    m_dense = np.linspace(0.0, m_max, 200)
    v_dense = nonstationary_parabola(m_dense, *popt)
    return {
        "fit_valid": True,
        "unitary_current_pa": unitary_i,
        "channel_count_n": n_chan,
        "po_max": po_max,
        "background_variance_pa2": var_bg,
        "r_squared": compute_r_squared(vf, pred),
        "fit_mean_pa": m_dense,
        "fit_var_pa2": v_dense,
    }
