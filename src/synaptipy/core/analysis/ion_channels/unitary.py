# src/synaptipy/core/analysis/ion_channels/unitary.py
# -*- coding: utf-8 -*-
"""
Pharmacology time-course & unitary ion-channel analyses:
1. Wash-In Diary & 4-Parameter Hill Concentration-Response (IC50 / EC50, Hill n_H, R_leak stability)
2. Non-Stationary Fluctuation (Noise) Analysis (Heinemann & Conti, 1992 pairwise-difference variance-mean)
3. Microscopic Single-Channel Patch Analysis:
   - All-Points Amplitude Histogram + fast 1-D Multi-Gaussian EM
   - Vectorized 50% Half-Amplitude Threshold Idealization with Colquhoun-Sigworth dead-time resolution
   - Sigworth-Sine Log-Binned Dwell-Time Histograms (sqrt(count) vs log10(duration_ms))

References
----------
- Sigworth, F. J., & Sine, S. M. (1987). Biophys. J., 52(6), 1047-1054.
- Heinemann, S. H., & Conti, F. (1992). Methods Enzymol., 207, 131-148.
- Colquhoun, D., & Sigworth, F. J. (1995). Fitting and Statistical Analysis of Single-Channel Records.
  In Single-Channel Recording (2nd ed., pp. 483-587). Plenum Press.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy.optimize import curve_fit

from synaptipy.core.analysis.ion_channels.conditioning import (
    current_scale_to_pa,
    extract_window_currents,
    normalize_sweep_lists,
    sample_sweeps_at_times,
)
from synaptipy.core.analysis.ion_channels.models import (
    fit_hill_equation,
    fit_nonstationary_parabola,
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


def _parse_sweep_range_clause(rng_str: str, total_sweeps: int) -> List[int]:
    """Parse ``'1-5+8'`` (1-based sweep numbers) into sorted unique 0-based indices."""
    idxs: List[int] = []
    for raw_sub in rng_str.strip().split("+"):
        sub = raw_sub.strip()
        if not sub:
            continue
        try:
            if "-" in sub:
                a_s, b_s = sub.split("-", 1)
                start_0 = max(0, int(a_s.strip()) - 1)
                end_0 = min(total_sweeps - 1, int(b_s.strip()) - 1)
                idxs.extend(range(start_0, end_0 + 1))
            else:
                idx_0 = max(0, int(sub) - 1)
                if idx_0 < total_sweeps:
                    idxs.append(idx_0)
        except ValueError:
            continue
    return sorted(set(idxs))


def parse_dose_epoch_spec(spec_text: str, total_sweeps: int) -> List[Tuple[float, List[int]]]:
    """Parse ``'0:1-5, 0.3:6-10, 1:11-15, 10:16-20'`` (1-based sweep numbers) into *(conc_um, 0_based_indices)*."""
    raw = str(spec_text or "").strip()
    if not raw or total_sweeps <= 0:
        return []
    epochs: List[Tuple[float, List[int]]] = []
    for token in raw.split(","):
        part = token.strip()
        if ":" not in part:
            continue
        c_str, rng_str = part.split(":", 1)
        try:
            conc = float(c_str.strip())
        except ValueError:
            continue
        idxs = _parse_sweep_range_clause(rng_str, total_sweeps)
        if idxs:
            epochs.append((conc, idxs))
    return epochs


def _compute_holding_currents(
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    base_win: Tuple[float, float],
) -> np.ndarray:
    """Compute per-sweep holding baseline mean over *base_win* (or sweep median when window is empty)."""
    holding_vals: List[float] = []
    for tr, tv in zip(sweeps_pa, times):
        b0, b1 = _sorted_window_bounds(tv, base_win[0], base_win[1])
        holding_vals.append(float(np.mean(tr[b0:b1])) if b1 > b0 else float(np.median(tr)))
    return np.asarray(holding_vals, dtype=np.float64)


def analyze_wash_in_diary_and_hill(
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    **kwargs: Any,
) -> Dict[str, Any]:
    """Track test-pulse current and holding/leak stability across recording time, with optional Hill IC50 fit."""
    if len(sweeps_pa) < 2:
        return {"error": "Wash-In Diary requires at least 2 sweeps."}

    warnings: List[str] = []
    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.02)))
    resp_win = (float(kwargs.get("response_start_s", 0.025)), float(kwargs.get("response_end_s", 0.10)))
    blank_ms = float(kwargs.get("artifact_blanking_ms", 0.25))
    meas_mode = str(kwargs.get("measure_mode", "inward_peak"))

    i_amps, peak_times_s, _ = extract_window_currents(
        sweeps_pa, times, base_win, resp_win, artifact_blanking_ms=blank_ms, measure_mode=meas_mode
    )
    holding_pa = _compute_holding_currents(sweeps_pa, times, base_win)

    raw_ts = kwargs.get("_trial_t_starts_s")
    interval_s = max(0.01, float(kwargs.get("sweep_interval_s", 5.0)))
    if isinstance(raw_ts, (list, tuple, np.ndarray)) and len(raw_ts) == len(sweeps_pa) and float(np.ptp(raw_ts)) > 1e-6:
        elapsed_s = np.asarray(raw_ts, dtype=np.float64) - float(raw_ts[0])
        time_src = "recorded_t_starts"
    else:
        elapsed_s = np.arange(len(sweeps_pa), dtype=np.float64) * interval_s
        time_src = "uniform_interval"

    n_base = min(max(1, len(i_amps) // 5), 5)
    ctrl_mean = float(np.nanmean(i_amps[:n_base]))
    end_mean = float(np.nanmean(i_amps[-n_base:]))
    wash_change_pct = 100.0 * (1.0 - end_mean / ctrl_mean) if abs(ctrl_mean) > 1e-9 else float("nan")
    diary_badge = f"Initial = {ctrl_mean:.1f} pA | Final = {end_mean:.1f} pA"
    if np.isfinite(wash_change_pct):
        diary_badge += f"\nInhibition = {wash_change_pct:.1f} %"

    dose_spec = str(kwargs.get("dose_epochs", "") or "").strip()
    epochs = parse_dose_epoch_spec(dose_spec, len(sweeps_pa))
    hill_concs: List[float] = []
    hill_resps: List[float] = []
    fit_c: List[float] = []
    fit_y: List[float] = []
    ic50_um, hill_n, hill_r2 = float("nan"), float("nan"), float("nan")
    hill_badge = ""

    if epochs:
        for conc, idxs in epochs:
            # Use steady-state second half of each wash-in epoch when >= 4 sweeps exist
            ss_idxs = idxs[len(idxs) // 2 :] if len(idxs) >= 4 else idxs
            vals = np.abs(i_amps[ss_idxs])
            if np.any(np.isfinite(vals)):
                hill_concs.append(float(conc))
                hill_resps.append(float(np.nanmean(vals)))
        hill_res = fit_hill_equation(np.asarray(hill_concs), np.asarray(hill_resps))
        if hill_res.get("fit_valid"):
            ic50_um = hill_res["ic50_um"]
            hill_n = hill_res["hill_slope"]
            hill_r2 = hill_res["r_squared"]
            fit_c = hill_res["fit_conc_um"].tolist()
            fit_y = hill_res["fit_response"].tolist()
            hill_badge = f"IC50 = {ic50_um:.3g} uM | n_H = {hill_n:.2f}\nR^2 = {hill_r2:.3f}"
        elif hill_res.get("error"):
            warnings.append(str(hill_res["error"]))

    out: Dict[str, Any] = {
        "sub_mode_used": "wash_in_diary_hill",
        "control_amplitude_pa": ctrl_mean,
        "final_amplitude_pa": end_mean,
        "inhibition_pct": wash_change_pct,
        "holding_drift_pa": float(holding_pa[-1] - holding_pa[0]),
        "ic50_um": ic50_um,
        "hill_slope": hill_n,
        "hill_r2": hill_r2,
        "diary_time_source": time_src,
        "primary_x": elapsed_s.tolist(),
        "primary_y": i_amps.tolist(),
        "secondary_x": hill_concs if hill_concs else elapsed_s.tolist(),
        "secondary_y": hill_resps if hill_resps else holding_pa.tolist(),
        "_fit_x": [],
        "_fit_y": [],
        "_sec_fit_x": fit_c,
        "_sec_fit_y": fit_y,
        "_primary_x_label": "Elapsed Time (s)",
        "_primary_y_label": "Response Current (pA)",
        "_secondary_x_label": "Concentration (uM)" if hill_concs else "Elapsed Time (s)",
        "_secondary_y_label": "|Response| (pA)" if hill_concs else "Holding Baseline (pA)",
        "_primary_badge_text": diary_badge,
        "_secondary_badge_text": (
            hill_badge if hill_concs else f"Holding Drift = {float(holding_pa[-1] - holding_pa[0]):.1f} pA"
        ),
        "_overlay_starts_s": [base_win[0], resp_win[0] + blank_ms * 1e-3],
        "_overlay_ends_s": [base_win[1], resp_win[1]],
        "_raw_arrays": {
            "sweep_index": np.arange(len(sweeps_pa), dtype=int),
            "elapsed_time_s": elapsed_s,
            "response_current_pa": i_amps,
            "holding_current_pa": holding_pa,
        },
    }
    pk_t_d, pk_y_d = sample_sweeps_at_times(sweeps_pa, times, peak_times_s, kwargs.get("channel_units", "pA"))
    out["_peak_times_s"] = pk_t_d
    out["_peak_trace_y"] = pk_y_d
    if warnings:
        out["warnings"] = warnings
    return out


def _bin_variance_against_mean(
    m_decay: np.ndarray, v_decay: np.ndarray, requested_bins: int
) -> Tuple[List[float], List[float]]:
    """Bin pairwise variance *v_decay* against ensemble mean magnitude *m_decay*."""
    n_bins = min(max(10, int(requested_bins)), max(10, m_decay.size // 2))
    edges = np.linspace(float(np.min(m_decay)), float(np.max(m_decay)), n_bins + 1)
    bin_m: List[float] = []
    bin_v: List[float] = []
    for b_i in range(n_bins):
        upper_ok = m_decay <= edges[b_i + 1] if b_i == n_bins - 1 else m_decay < edges[b_i + 1]
        in_bin = (m_decay >= edges[b_i]) & upper_ok
        if np.any(in_bin):
            bin_m.append(float(np.mean(m_decay[in_bin])))
            bin_v.append(float(np.mean(v_decay[in_bin])))
    return bin_m, bin_v


def _compute_nsfa_mean_and_variance(
    mat: np.ndarray,
    nsfa_scaling: str,
) -> Tuple[np.ndarray, np.ndarray, List[str]]:
    """Compute pair-weighted or peak-scaled NSFA ensemble mean, pairwise variance, and rundown warnings."""
    warnings: List[str] = []
    sweep_peaks = np.max(np.abs(mat), axis=1)
    q_n = max(1, mat.shape[0] // 4)
    early_pk = float(np.mean(sweep_peaks[:q_n]))
    late_pk = float(np.mean(sweep_peaks[-q_n:]))
    if early_pk > 1e-9:
        rundown_pct = 100.0 * abs(late_pk - early_pk) / early_pk
        if rundown_pct > 15.0:
            warnings.append(
                f"Peak response amplitude drifted by {rundown_pct:.1f}% across sweeps (> 15.0% threshold); "
                "consider restricting to stationary sweeps or using nsfa_scaling='peak_scaled'."
            )

    raw_mean = np.mean(mat, axis=0)
    if str(nsfa_scaling).strip().lower() == "peak_scaled":
        denom = float(np.dot(raw_mean, raw_mean))
        if denom > 1e-12:
            scales = np.array([max(0.1, float(np.dot(row, raw_mean) / denom)) for row in mat], dtype=np.float64)
            scaled_rows = mat / scales[:, None]
            diffs = np.diff(scaled_rows, axis=0)
            var_wave = np.sum(diffs * diffs, axis=0) / (2.0 * float(mat.shape[0] - 1))
            return raw_mean, var_wave, warnings

    # Pair-expectation-matched local mean: weights adjacent pairs (I_k + I_{k+1})/2 identically to var_wave
    pair_means = 0.5 * (mat[:-1] + mat[1:])
    mean_wave = np.mean(pair_means, axis=0)
    diffs = np.diff(mat, axis=0)
    var_wave = np.sum(diffs * diffs, axis=0) / (2.0 * float(mat.shape[0] - 1))
    return mean_wave, var_wave, warnings


def analyze_nonstationary_noise(
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    **kwargs: Any,
) -> Dict[str, Any]:
    """Pairwise-difference non-stationary fluctuation analysis (Heinemann & Conti, 1992)."""
    if len(sweeps_pa) < 5:
        return {"error": f"Non-Stationary Noise Analysis requires at least 5 repeated sweeps (got {len(sweeps_pa)})."}

    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.02)))
    resp_win = (float(kwargs.get("response_start_s", 0.025)), float(kwargs.get("response_end_s", 0.125)))
    r0 = resp_win[0] + max(0.0, float(kwargs.get("artifact_blanking_ms", 0.25))) * 1e-3

    t_ref = times[0]
    r_i0, r_i1 = _sorted_window_bounds(t_ref, r0, resp_win[1])
    if (r_i1 - r_i0) < 20:
        return {"error": "Need >= 20 time points inside [Response Start, Response End] for variance-mean binning."}
    t_resp = t_ref[r_i0:r_i1]

    aligned: List[np.ndarray] = []
    raw_win_aligned: List[np.ndarray] = []
    for tr, tv in zip(sweeps_pa, times):
        if len(tr) == len(t_ref):
            b0, b1 = _sorted_window_bounds(tv, base_win[0], base_win[1])
            bl_val = float(np.mean(tr[b0:b1])) if b1 > b0 else 0.0
            win_tr = tr[r_i0:r_i1]
            aligned.append(win_tr - bl_val)
            raw_win_aligned.append(win_tr)
    if len(aligned) < 5:
        return {"error": "Fewer than 5 equal-length sweeps available for Non-Stationary Noise Analysis."}

    mat = np.vstack(aligned)
    nsfa_scaling = str(kwargs.get("nsfa_scaling", "unscaled"))
    mean_wave, var_wave, nsfa_warnings = _compute_nsfa_mean_and_variance(mat, nsfa_scaling)

    abs_mean = np.abs(mean_wave)
    pk_idx = int(np.argmax(abs_mean))
    m_decay = abs_mean[pk_idx:] if (abs_mean.size - pk_idx) >= 12 else abs_mean
    v_decay = var_wave[pk_idx:] if (abs_mean.size - pk_idx) >= 12 else var_wave
    bin_m, bin_v = _bin_variance_against_mean(m_decay, v_decay, int(kwargs.get("nsfa_bins", 35)))

    fit_res = fit_nonstationary_parabola(np.asarray(bin_m), np.asarray(bin_v))
    if not fit_res.get("fit_valid"):
        return {"error": str(fit_res.get("error", "NSFA fit failed."))}

    driving_mv = abs(float(kwargs.get("patch_voltage_mv", -20.0)) - float(kwargs.get("fixed_e_rev_mv", 65.0)))
    gamma_ps = (1000.0 * fit_res["unitary_current_pa"] / driving_mv) if driving_mv >= 1.0 else float("nan")
    signed_unitary_pa = (-1.0 if float(mean_wave[pk_idx]) < 0 else 1.0) * fit_res["unitary_current_pa"]

    badge = (
        f"i = {signed_unitary_pa:.3f} pA"
        + (f" ({gamma_ps:.1f} pS)" if np.isfinite(gamma_ps) else "")
        + f"\nN = {fit_res['channel_count_n']:.1f} | Po,max = {fit_res['po_max']:.3f}\nR^2 = {fit_res['r_squared']:.3f}"
    )
    out_nsfa: Dict[str, Any] = {
        "sub_mode_used": "nonstationary_noise",
        "nsfa_scaling_used": nsfa_scaling,
        "unitary_current_pa": signed_unitary_pa,
        "unitary_conductance_ps": gamma_ps,
        "channel_count_n": fit_res["channel_count_n"],
        "po_max": fit_res["po_max"],
        "background_variance_pa2": fit_res["background_variance_pa2"],
        "nsfa_r2": fit_res["r_squared"],
        "primary_x": bin_m,
        "primary_y": bin_v,
        "secondary_x": t_resp.tolist(),
        "secondary_y": var_wave.tolist(),
        "_fit_x": fit_res["fit_mean_pa"].tolist(),
        "_fit_y": fit_res["fit_var_pa2"].tolist(),
        "_sec_fit_x": [],
        "_sec_fit_y": [],
        "_primary_x_label": "Ensemble Mean |I| (pA)",
        "_primary_y_label": "Pairwise Variance sigma^2 (pA^2)",
        "_secondary_x_label": "Time (s)",
        "_secondary_y_label": "Ensemble Variance (pA^2)",
        "_primary_badge_text": badge,
        "_secondary_badge_text": f"M = {mat.shape[0]} sweeps",
        "_overlay_starts_s": [base_win[0], r0],
        "_overlay_ends_s": [base_win[1], resp_win[1]],
        "_fit_time": t_resp.tolist(),
        "_fit_values": (
            np.mean(np.vstack(raw_win_aligned), axis=0)
            / max(current_scale_to_pa(kwargs.get("channel_units", "pA")), 1e-18)
        ).tolist(),
        "_raw_arrays": {
            "bin_mean_current_abs_pa": np.asarray(bin_m, dtype=np.float64),
            "bin_variance_pa2": np.asarray(bin_v, dtype=np.float64),
        },
    }
    if nsfa_warnings:
        out_nsfa["warnings"] = nsfa_warnings
    return out_nsfa


def _fit_histogram_gaussian_em(
    bin_centers: np.ndarray,
    counts: np.ndarray,
    n_components: int = 2,
    polarity: str = "inward",
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Fast 1-D weighted EM Gaussian Mixture on histogram bins -> *(means, stds, weights, total_pdf_counts)*."""
    k_comp = max(2, min(4, int(n_components)))
    total_n = max(float(np.sum(counts)), 1.0)
    probs = counts.astype(np.float64) / total_n

    # Initialize means across empirical percentiles ordered from closed (near 0) toward opening polarity
    pcts = np.linspace(15.0, 85.0, k_comp)
    cdf = np.cumsum(probs)
    means = np.array([float(bin_centers[np.searchsorted(cdf, p / 100.0)]) for p in pcts], dtype=np.float64)
    overall_std = max(float(np.sqrt(np.sum(probs * (bin_centers - np.sum(probs * bin_centers)) ** 2))), 1e-3)
    stds = np.full(k_comp, max(overall_std / k_comp, 1e-3), dtype=np.float64)
    weights = np.full(k_comp, 1.0 / k_comp, dtype=np.float64)

    x_col = bin_centers[:, np.newaxis]  # (B, 1)
    for _ in range(60):
        s_safe = np.maximum(stds[np.newaxis, :], 1e-4)
        z = (x_col - means[np.newaxis, :]) / s_safe
        comp = weights[np.newaxis, :] * np.exp(-0.5 * np.clip(z * z, 0.0, 120.0)) / (s_safe * np.sqrt(2.0 * np.pi))
        denom = np.maximum(np.sum(comp, axis=1, keepdims=True), 1e-30)
        resp = comp / denom  # (B, K)
        weighted_resp = resp * probs[:, np.newaxis]
        nk = np.maximum(np.sum(weighted_resp, axis=0), 1e-12)
        new_means = np.sum(weighted_resp * x_col, axis=0) / nk
        diff_sq = (x_col - new_means[np.newaxis, :]) ** 2
        new_stds = np.sqrt(np.maximum(np.sum(weighted_resp * diff_sq, axis=0) / nk, 1e-6))
        new_weights = nk / np.sum(nk)
        if float(np.max(np.abs(new_means - means))) < 1e-5:
            means, stds, weights = new_means, new_stds, new_weights
            break
        means, stds, weights = new_means, new_stds, new_weights

    # Order component 0 = closed (closest to 0 pA, or highest/lowest depending on polarity)
    is_inward = str(polarity).lower().startswith("inward")
    order = np.argsort(-means if is_inward else means)
    means, stds, weights = means[order], stds[order], weights[order]

    bin_w = float(bin_centers[1] - bin_centers[0]) if len(bin_centers) > 1 else 1.0
    z_f = (x_col - means[np.newaxis, :]) / np.maximum(stds[np.newaxis, :], 1e-4)
    pdf_total = np.sum(
        weights[np.newaxis, :]
        * np.exp(-0.5 * np.clip(z_f * z_f, 0.0, 120.0))
        / (np.maximum(stds[np.newaxis, :], 1e-4) * np.sqrt(2.0 * np.pi)),
        axis=1,
    )
    return means, stds, weights, pdf_total * total_n * bin_w


def _idealize_50pct_with_deadtime(
    signal_pa: np.ndarray,
    level_means: np.ndarray,
    min_samples: int,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized 50% midpoint state assignment + dead-time filter -> *(states, starts, durations, levels)*."""
    # Midpoints between ordered levels (level 0 = closed, level 1..K-1 = open states)
    sorted_asc_idx = np.argsort(level_means)
    sorted_means = level_means[sorted_asc_idx]
    midpoints = 0.5 * (sorted_means[:-1] + sorted_means[1:])
    asc_bins = np.digitize(signal_pa, midpoints)
    inv_map = np.empty_like(sorted_asc_idx)
    inv_map[sorted_asc_idx] = np.arange(len(level_means))
    states = inv_map[asc_bins]

    # Iteratively absorb runs shorter than Colquhoun-Sigworth dead time into flanking state
    for _ in range(4):
        transitions = np.flatnonzero(np.diff(states) != 0) + 1
        starts = np.concatenate(([0], transitions))
        ends = np.concatenate((transitions, [len(states)]))
        lengths = ends - starts
        if len(lengths) <= 1 or not np.any(lengths < min_samples):
            break
        for r_i in np.flatnonzero(lengths < min_samples):
            replacement = states[starts[r_i - 1]] if r_i > 0 else states[starts[min(r_i + 1, len(starts) - 1)]]
            states[starts[r_i] : ends[r_i]] = replacement

    transitions = np.flatnonzero(np.diff(states) != 0) + 1
    starts = np.concatenate(([0], transitions))
    ends = np.concatenate((transitions, [len(states)]))
    return states, starts, ends - starts, states[starts]


def _sigworth_sine_dwell_histogram(
    dwell_ms: np.ndarray,
    dead_time_ms: float = 0.0,
) -> Tuple[np.ndarray, np.ndarray, float, np.ndarray, np.ndarray]:
    """Build Sigworth-Sine sqrt(count) vs log10(duration_ms) histogram + dead-time-corrected exponential fit."""
    t_dead = max(0.0, float(dead_time_ms))
    valid = dwell_ms[np.isfinite(dwell_ms) & (dwell_ms > 0.0)]
    if valid.size < 5:
        if valid.size > 0:
            tau_small = max(float(np.mean(valid)) - t_dead, 1e-3)
            return np.array([]), np.array([]), tau_small, np.array([]), np.array([])
        return np.array([]), np.array([]), float("nan"), np.array([]), np.array([])
    log_t = np.log10(valid)
    lo, hi = float(np.min(log_t)) - 0.1, float(np.max(log_t)) + 0.1
    n_bins = min(30, max(8, int(np.sqrt(valid.size))))
    counts, edges = np.histogram(log_t, bins=n_bins, range=(lo, hi))
    centers = 0.5 * (edges[:-1] + edges[1:])
    sqrt_counts = np.sqrt(counts.astype(np.float64))
    # Exact left-truncated exponential MLE for events >= t_dead (Colquhoun & Sigworth, 1995)
    tau_mle_ms = max(float(np.mean(valid)) - t_dead, 1e-3)
    bin_dx = float(edges[1] - edges[0]) * np.log(10.0)  # d(ln t)

    def _ss_sqrt_pdf(x_log10: np.ndarray, n_scale: float, tau_ms: float) -> np.ndarray:
        t_val = np.power(10.0, x_log10)
        tau_safe = max(tau_ms, 1e-4)
        z_shift = np.maximum(t_val - t_dead, 0.0) / tau_safe
        expected = np.where(
            t_val >= max(t_dead * 0.999, 0.0),
            max(n_scale, 1e-6) * bin_dx * (t_val / tau_safe) * np.exp(-np.clip(z_shift, 0.0, 60.0)),
            0.0,
        )
        return np.sqrt(np.maximum(expected, 0.0))

    x_dense = np.linspace(lo, hi, 150)
    try:
        fit_mask = np.power(10.0, centers) >= max(t_dead * 0.999, 0.0)
        if int(np.count_nonzero(fit_mask)) >= 3:
            popt, _ = curve_fit(
                _ss_sqrt_pdf,
                centers[fit_mask],
                sqrt_counts[fit_mask],
                p0=[float(valid.size), tau_mle_ms],
                bounds=([1.0, 1e-3], [float(valid.size) * 10.0 + 100.0, max(float(np.max(valid)) * 5.0, 10.0)]),
                maxfev=4000,
            )
            return centers, sqrt_counts, float(popt[1]), x_dense, _ss_sqrt_pdf(x_dense, *popt)
    except Exception:
        pass
    return centers, sqrt_counts, tau_mle_ms, x_dense, _ss_sqrt_pdf(x_dense, float(valid.size), tau_mle_ms)


def analyze_single_channel_patch(  # noqa: C901
    sweeps_pa: Sequence[np.ndarray],
    times: Sequence[np.ndarray],
    sampling_rate: float,
    **kwargs: Any,
) -> Dict[str, Any]:
    """All-points Gaussian EM, 50% threshold dead-time idealization, NPo, and Sigworth-Sine dwell-time analysis."""
    from synaptipy.core.analysis.ion_channels.conditioning import normalize_sweep_lists

    sweeps_pa, times = normalize_sweep_lists(sweeps_pa, times, kwargs.get("channel_units", "pA"))
    fs = max(float(sampling_rate), 1.0)
    base_win = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.02)))
    r0, r1 = float(kwargs.get("response_start_s", 0.0)), float(kwargs.get("response_end_s", 0.0))
    use_window = r1 > r0

    segments: List[np.ndarray] = []
    seg_times_list: List[np.ndarray] = []
    first_t: Optional[np.ndarray] = None
    first_seg: Optional[np.ndarray] = None
    first_bl: float = 0.0
    for tr, tv in zip(sweeps_pa, times):
        bl = 0.0
        if base_win[1] > base_win[0]:
            b0, b1 = _sorted_window_bounds(tv, base_win[0], base_win[1])
            if b1 > b0:
                bl = float(np.mean(tr[b0:b1]))
        if use_window:
            w0, w1 = _sorted_window_bounds(tv, r0, r1)
            if w1 <= w0:
                continue
            seg = tr[w0:w1] - bl
            seg_t = tv[w0:w1]
        else:
            seg = tr - bl
            seg_t = tv
        segments.append(seg)
        seg_times_list.append(seg_t)
        if first_seg is None:
            first_seg, first_t, first_bl = seg, seg_t, bl

    if not segments or first_seg is None or first_t is None:
        return {"error": "No valid patch samples found in selected single-channel window."}

    concat_pa = np.concatenate(segments)
    if concat_pa.size < 50:
        return {"error": "Single-channel analysis requires at least 50 samples."}

    n_open_levels = max(1, min(3, int(kwargs.get("max_open_levels", 1))))
    polarity = str(kwargs.get("channel_polarity", "inward"))
    counts, edges = np.histogram(concat_pa, bins=200)
    centers = 0.5 * (edges[:-1] + edges[1:])
    means, stds, weights, fit_counts = _fit_histogram_gaussian_em(
        centers, counts, n_components=n_open_levels + 1, polarity=polarity
    )

    unitary_i_pa = float(means[1] - means[0])
    fc_hz = max(10.0, float(kwargs.get("filter_cutoff_hz", 2000.0)))
    user_dead_us = float(kwargs.get("dead_time_us", 0.0))
    dead_time_s = max(user_dead_us * 1e-6, 0.179 / fc_hz)
    min_samples = max(1, int(round(dead_time_s * fs)))

    # Idealize each sweep independently so discontinuous inter-sweep boundaries never fuse states
    all_states: List[np.ndarray] = []
    all_starts: List[np.ndarray] = []
    all_onsets_s: List[np.ndarray] = []
    all_lens: List[np.ndarray] = []
    all_levels: List[np.ndarray] = []
    uncensored_lens: List[np.ndarray] = []
    uncensored_levels: List[np.ndarray] = []
    sample_cursor = 0
    for seg_k, seg_t_k in zip(segments, seg_times_list):
        st_k, rs_k, rl_k, rlv_k = _idealize_50pct_with_deadtime(seg_k, means, min_samples)
        all_states.append(st_k)
        all_starts.append(rs_k + sample_cursor)
        t0_k = float(seg_t_k[0]) if len(seg_t_k) > 0 else 0.0
        onsets_k = (
            np.array([float(seg_t_k[i]) if 0 <= i < len(seg_t_k) else (t0_k + i / fs) for i in rs_k], dtype=np.float64)
            if len(rs_k) > 0
            else np.array([], dtype=np.float64)
        )
        all_onsets_s.append(onsets_k)
        all_lens.append(rl_k)
        all_levels.append(rlv_k)
        if len(rl_k) >= 3:
            uncensored_lens.append(rl_k[1:-1])
            uncensored_levels.append(rlv_k[1:-1])
        sample_cursor += len(seg_k)

    states = np.concatenate(all_states) if all_states else np.array([], dtype=int)
    run_starts = np.concatenate(all_starts) if all_starts else np.array([], dtype=int)
    onset_times_s = np.concatenate(all_onsets_s) if all_onsets_s else np.array([], dtype=np.float64)
    run_lens = np.concatenate(all_lens) if all_lens else np.array([], dtype=int)
    run_levels = np.concatenate(all_levels) if all_levels else np.array([], dtype=int)
    total_dur_s = float(len(concat_pa)) / fs
    npo = float(np.sum(states)) / float(len(states))
    obs_max_level = max(1, int(np.max(states)))
    po_est = float(np.clip(npo / float(obs_max_level), 0.0, 1.0))

    dwell_ms = (run_lens.astype(np.float64) / fs) * 1000.0
    if uncensored_lens:
        unc_dwell_ms = (np.concatenate(uncensored_lens).astype(np.float64) / fs) * 1000.0
        unc_levels = np.concatenate(uncensored_levels)
    else:
        unc_dwell_ms, unc_levels = dwell_ms, run_levels
    open_dwells = unc_dwell_ms[unc_levels >= 1]
    if open_dwells.size == 0:
        open_dwells = dwell_ms[run_levels >= 1]
    closed_dwells = unc_dwell_ms[unc_levels == 0]
    if closed_dwells.size == 0:
        closed_dwells = dwell_ms[run_levels == 0]
    mean_open_ms = float(np.mean(open_dwells)) if open_dwells.size else float("nan")
    mean_closed_ms = float(np.mean(closed_dwells)) if closed_dwells.size else float("nan")
    opening_freq_hz = float(np.sum(run_levels >= 1)) / max(total_dur_s, 1e-9)

    dead_time_ms = dead_time_s * 1000.0
    ss_x, ss_y, tau_open_ms, ss_fit_x, ss_fit_y = _sigworth_sine_dwell_histogram(open_dwells, dead_time_ms=dead_time_ms)
    _, _, tau_closed_ms, _, _ = _sigworth_sine_dwell_histogram(closed_dwells, dead_time_ms=dead_time_ms)

    # Idealized step trace for sweep 0 overlaid directly on the main canvas (capped to <= 8000 vertices)
    states_0, _, _, _ = _idealize_50pct_with_deadtime(first_seg, means, min_samples)
    inv_sc_sc = 1.0 / max(current_scale_to_pa(kwargs.get("channel_units", "pA")), 1e-18)
    ideal_y0 = (means[states_0] + first_bl) * inv_sc_sc
    step_stride = max(1, len(first_t) // 4000)
    fit_t_canvas = first_t[::step_stride].tolist()
    fit_y_canvas = ideal_y0[::step_stride].tolist()

    v_patch = float(kwargs.get("patch_voltage_mv", -80.0))
    e_rev = float(kwargs.get("fixed_e_rev_mv", 0.0))
    gamma_ps = (1000.0 * abs(unitary_i_pa) / abs(v_patch - e_rev)) if abs(v_patch - e_rev) >= 1.0 else float("nan")

    hist_badge = (
        f"i = {unitary_i_pa:.3f} pA"
        + (f" ({gamma_ps:.1f} pS)" if np.isfinite(gamma_ps) else "")
        + f"\nNPo = {npo:.4f} | sigma_c = {float(stds[0]):.3f} pA"
    )
    dwell_badge = (
        f"Tau_open = {tau_open_ms:.2f} ms ({len(open_dwells)} openings)"
        if np.isfinite(tau_open_ms)
        else f"Openings = {len(open_dwells)}"
    )
    if np.isfinite(tau_closed_ms):
        dwell_badge += f"\nTau_closed = {tau_closed_ms:.2f} ms | t_dead = {dead_time_s * 1e6:.0f} us"

    return {
        "sub_mode_used": "single_channel_patch",
        "unitary_current_pa": unitary_i_pa,
        "unitary_conductance_ps": gamma_ps,
        "closed_level_pa": float(means[0]),
        "open_level_1_pa": float(means[1]),
        "baseline_rms_pa": float(stds[0]),
        "npo": npo,
        "po_estimate": po_est,
        "opening_frequency_hz": opening_freq_hz,
        "mean_open_time_ms": mean_open_ms,
        "mean_closed_time_ms": mean_closed_ms,
        "tau_open_ms": tau_open_ms,
        "tau_closed_ms": tau_closed_ms,
        "dead_time_us_applied": dead_time_s * 1e6,
        "primary_x": centers.tolist(),
        "primary_y": counts.astype(float).tolist(),
        "secondary_x": ss_x.tolist(),
        "secondary_y": ss_y.tolist(),
        "_fit_x": centers.tolist(),
        "_fit_y": fit_counts.tolist(),
        "_sec_fit_x": ss_fit_x.tolist(),
        "_sec_fit_y": ss_fit_y.tolist(),
        "_fit_time": fit_t_canvas,
        "_fit_values": fit_y_canvas,
        "_primary_x_label": "Current Amplitude (pA)",
        "_primary_y_label": "Sample Count",
        "_secondary_x_label": "log10(Open Dwell Time [ms])",
        "_secondary_y_label": "sqrt(Event Count)",
        "_primary_badge_text": hist_badge,
        "_secondary_badge_text": dwell_badge,
        "_primary_plot_style": "histogram",
        "_secondary_plot_style": "histogram",
        "_raw_arrays": {
            "transition_onset_sample": run_starts.astype(int),
            "onset_time_s": onset_times_s,
            "state_level": run_levels.astype(int),
            "amplitude_pa": means[run_levels],
            "dwell_time_ms": dwell_ms,
        },
    }


def analyze_unitary_and_pharmacology(
    data_list: Any,
    time_list: Any,
    sampling_rate: float,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Dispatch Unitary & Pharmacology to Wash-In Diary/Hill, Non-Stationary Noise, or Single-Channel Patch."""
    sweeps_pa, times = normalize_sweep_lists(data_list, time_list, kwargs.get("channel_units", "pA"))
    if not sweeps_pa:
        return {"error": "No sweeps available for Unitary & Pharmacology analysis."}
    sub_mode = str(kwargs.get("sub_mode", "wash_in_diary_hill")).strip().lower()
    if sub_mode == "nonstationary_noise":
        return analyze_nonstationary_noise(sweeps_pa, times, **kwargs)
    if sub_mode == "single_channel_patch":
        return analyze_single_channel_patch(sweeps_pa, times, sampling_rate, **kwargs)
    return analyze_wash_in_diary_and_hill(sweeps_pa, times, **kwargs)
