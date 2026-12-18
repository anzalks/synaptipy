# src/synaptipy/core/artifact_subtraction.py
# -*- coding: utf-8 -*-
"""
Stimulus-artefact template subtraction and wavelet-variance onset solvers.

Implements the mathematical pipeline and solvers of ``AnalysePPR``
(``measure_PPR_v2.m``, ``find_onset_with_wavelet.m``, ``interpolate_to.m``):

1. Not-a-knot cubic spline upsampling and downsampling (``interpolate_to_spline``).
2. Orthogonal 8-tap Symlet-4 (``sym4``) 5-level discrete wavelet decomposition
   (``wavedec`` / ``appcoef`` with half-point symmetric extension) and sliding
   median + ``3 * std`` (with ``20%`` peak-rise fallback) onset detection
   (``find_onset_with_wavelet``).
3. Iteratively Reweighted Least Squares (IRLS) leverage-adjusted Tukey bisquare
   bounded bi-exponential solver (``fit_exp2_tukey_bisquare``) matching
   ``fit(t, y, 'exp2', 'Robust', 'bisquare', 'Upper', [0, 0, 0, 0])`` via
   Trust-Region Reflective nonlinear least squares with analytic Jacobians.
4. Ensemble median fast-core + fitted slow-tail stitching (including ``5x``
   extended final-stimulus decay tail), per-sweep block-median least-squares
   access-resistance rescaling (``m \\ x``), and optional Pass-2 pre-onset
   residual refinement (``subtract_stimulus_artifacts_analyseppr``).
"""

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.interpolate import CubicSpline
from scipy.optimize import least_squares
from scipy.signal import find_peaks, peak_prominences

log = logging.getLogger(__name__)

# Exact IEEE double-precision Daubechies least-asymmetric N=4 (Symlet-4, 'sym4')
# normalized orthogonal decomposition low-pass filter (wfilters('sym4', 'd')).
SYM4_LO_D: np.ndarray = np.array(
    [
        -0.07576571478950243,
        -0.02963552764600246,
        0.49761866763277585,
        0.80373875180513199,
        0.29785779560530501,
        -0.09921954357663322,
        -0.01260396726203086,
        0.03222310060405123,
    ],
    dtype=np.float64,
)

# Quadrature mirror high-pass decomposition filter: Hi_D[k] = (-1)^(k+1) * Lo_D[7 - k]
SYM4_HI_D: np.ndarray = np.array(
    [((-1.0) ** (k + 1)) * SYM4_LO_D[7 - k] for k in range(8)],
    dtype=np.float64,
)

# Orthogonal reconstruction filters (time-reversed decomposition filters)
SYM4_LO_R: np.ndarray = SYM4_LO_D[::-1].copy()
SYM4_HI_R: np.ndarray = SYM4_HI_D[::-1].copy()


# ---------------------------------------------------------------------------
# 1. Cubic Spline Resampling (exact match to interpolate_to(..., 'spline'))
# ---------------------------------------------------------------------------


def _interpolate_1d_spline(vec: np.ndarray, n_points: int) -> np.ndarray:
    """Interpolate a 1-D vector to ``n_points`` with not-a-knot cubic spline."""
    arr = np.asarray(vec, dtype=np.float64)
    m = arr.size
    if m == 0 or n_points <= 0:
        return np.empty(0, dtype=np.float64)
    if n_points == m:
        return arr.copy()
    if np.all(np.isnan(arr)):
        return np.full(n_points, np.nan, dtype=np.float64)
    if m == 1:
        return np.full(n_points, float(arr[0]), dtype=np.float64)

    finite = np.isfinite(arr)
    if not np.all(finite):
        if int(np.sum(finite)) < 2:
            val = float(arr[finite][0]) if np.any(finite) else np.nan
            return np.full(n_points, val, dtype=np.float64)
        idx_all = np.arange(m, dtype=np.float64)
        arr = np.interp(idx_all, idx_all[finite], arr[finite])

    x_src = np.arange(m, dtype=np.float64)
    x_dst = np.linspace(0.0, float(m - 1), int(n_points))
    if m < 4:
        return np.interp(x_dst, x_src, arr)
    cs = CubicSpline(x_src, arr, bc_type="not-a-knot")
    return np.asarray(cs(x_dst), dtype=np.float64)


def interpolate_to_spline(source: np.ndarray, n_points: int) -> np.ndarray:
    """Resample 1-D vector or 2-D ``[n_traces, n_samples]`` matrix via not-a-knot cubic spline.

    Matches ``interpolate_to(source, n_points, 'spline')`` from ``AnalysePPR``.
    """
    arr = np.asarray(source, dtype=np.float64)
    n_pts = int(n_points)
    if arr.ndim == 1:
        return _interpolate_1d_spline(arr, n_pts)
    if arr.ndim != 2:
        raise ValueError(f"interpolate_to_spline expects 1-D or 2-D array, got {arr.ndim}-D.")
    n_rows = arr.shape[0]
    out = np.empty((n_rows, n_pts), dtype=np.float64)
    for r in range(n_rows):
        out[r] = _interpolate_1d_spline(arr[r], n_pts)
    return out


# ---------------------------------------------------------------------------
# 2. Symlet-4 ('sym4') 5-Level DWT & Wavelet Onset Solver
# ---------------------------------------------------------------------------


def sym4_dwt(signal: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Single-level 1-D Symlet-4 DWT with half-point symmetric extension (``dwtmode('sym')``)."""
    x = np.asarray(signal, dtype=np.float64).ravel()
    if x.size == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
    if not np.all(np.isfinite(x)):
        finite = np.isfinite(x)
        if np.any(finite):
            idx = np.arange(x.size, dtype=np.float64)
            x = np.interp(idx, idx[finite], x[finite])
        else:
            x = np.zeros_like(x)
    lf = SYM4_LO_D.size  # 8
    x_ext = np.pad(x, lf - 1, mode="symmetric")
    z_a = np.convolve(x_ext, SYM4_LO_D, mode="valid")
    z_d = np.convolve(x_ext, SYM4_HI_D, mode="valid")
    last = 2 * (z_a.size // 2)
    return z_a[1:last:2].copy(), z_d[1:last:2].copy()


def sym4_idwt(ca: np.ndarray, cd: np.ndarray, target_len: int) -> np.ndarray:
    """Single-level 1-D Symlet-4 inverse DWT matching ``idwt(cA, cD, 'sym4', L)``."""
    a = np.asarray(ca, dtype=np.float64).ravel()
    d = np.asarray(cd, dtype=np.float64).ravel()
    n_c = min(a.size, d.size)
    if n_c == 0 or target_len <= 0:
        return np.zeros(max(0, int(target_len)), dtype=np.float64)
    up_len = 2 * n_c - 1
    u_a = np.zeros(up_len, dtype=np.float64)
    u_d = np.zeros(up_len, dtype=np.float64)
    u_a[0::2] = a[:n_c]
    u_d[0::2] = d[:n_c]
    rec = np.convolve(u_a, SYM4_LO_R, mode="full") + np.convolve(u_d, SYM4_HI_R, mode="full")
    lf = SYM4_LO_R.size
    start = lf - 2
    end = start + int(target_len)
    if end <= rec.size:
        return rec[start:end].copy()
    out = np.zeros(int(target_len), dtype=np.float64)
    avail = max(0, rec.size - start)
    if avail > 0:
        out[:avail] = rec[start : start + avail]
    return out


def sym4_wavedec(signal: np.ndarray, level: int = 5) -> Tuple[np.ndarray, List[int]]:
    """Multi-level 1-D ``sym4`` decomposition matching ``[C, L] = wavedec(signal, level, 'sym4')``."""
    cur = np.asarray(signal, dtype=np.float64).ravel()
    n_orig = int(cur.size)
    lvl = max(1, int(level))
    details: List[np.ndarray] = []
    for _ in range(lvl):
        ca, cd = sym4_dwt(cur)
        details.append(cd)
        cur = ca
    parts = [cur] + list(reversed(details))
    lengths = [int(p.size) for p in parts] + [n_orig]
    coeffs = np.concatenate(parts) if parts else np.empty(0, dtype=np.float64)
    return coeffs, lengths


def sym4_appcoef(coeffs: np.ndarray, lengths: Sequence[int], scale: int = 3) -> np.ndarray:
    """Extract level-``scale`` approximation coefficients matching ``appcoef(C, L, 'sym4', scale)``."""
    c_arr = np.asarray(coeffs, dtype=np.float64).ravel()
    l_list = [int(v) for v in lengths]
    n_max = len(l_list) - 2
    sc = max(0, min(int(scale), n_max))

    offsets = np.cumsum([0] + l_list[:-1])
    ca = c_arr[offsets[0] : offsets[1]].copy()
    # Reconstruct from level n_max down to sc via idwt
    for step in range(n_max - sc):
        cd_idx = 1 + step
        cd = c_arr[offsets[cd_idx] : offsets[cd_idx + 1]]
        if cd_idx + 1 < len(l_list) - 1:
            target_len = l_list[cd_idx + 1]
        else:
            target_len = l_list[-1]
        ca = sym4_idwt(ca, cd, target_len)
    return ca


def _movmedian_finite_fast(x: np.ndarray, k: int, half_left: int, half_right: int) -> np.ndarray:
    """Bit-identical vectorized sliding median for finite 1-D float64 arrays with shrinking edges."""
    n = x.size
    out = np.empty(n, dtype=np.float64)
    for i in range(half_left):
        out[i] = float(np.median(x[0 : i + half_right + 1]))
    n_int = n - k + 1
    chunk = max(1, min(n_int, max(256, (2 * 1024 * 1024) // (8 * k))))
    for s0 in range(0, n_int, chunk):
        s1 = min(n_int, s0 + chunk)
        win_view = sliding_window_view(x[s0 : s1 + k - 1], k)
        out[half_left + s0 : half_left + s1] = np.median(win_view, axis=-1)
    for i in range(n - half_right, n):
        out[i] = float(np.median(x[i - half_left : n]))
    return out


def matlab_movmedian(arr: np.ndarray, window: int) -> np.ndarray:
    """Sliding median with shrinking edge windows and ``omitnan`` matching MATLAB ``movmedian(A, k)``."""
    x = np.asarray(arr, dtype=np.float64).ravel()
    n = x.size
    k = max(1, int(window))
    if n == 0 or k == 1:
        return x.copy()
    half_left = k // 2
    half_right = (k - 1) // 2
    if n >= k and bool(np.all(np.isfinite(x))):
        return _movmedian_finite_fast(x, k, half_left, half_right)
    out = np.empty(n, dtype=np.float64)
    for i in range(n):
        lo = max(0, i - half_left)
        hi = min(n, i + half_right + 1)
        seg = x[lo:hi]
        finite = seg[np.isfinite(seg)]
        out[i] = float(np.median(finite)) if finite.size > 0 else np.nan
    return out


def _wavelet_onset_fallback_1based(coefs: np.ndarray, min_coef_idx_1: int, smoothing_win: int) -> int:
    """20% baseline-to-peak rise fallback matching lines 35-53 of ``find_onset_with_wavelet.m``."""
    m = coefs.size
    search_end_1 = m
    search_start_1 = min(min_coef_idx_1, search_end_1)
    seg = coefs[search_start_1 - 1 : search_end_1]
    if seg.size == 0 or not np.any(np.isfinite(seg)):
        return search_start_1

    peak_rel_0 = int(np.nanargmax(seg))
    peak_coef_idx_1 = search_start_1 + peak_rel_0
    bl_lo_1 = max(1, search_start_1 - max(1, int(smoothing_win)))
    bl_seg = coefs[bl_lo_1 - 1 : search_start_1]
    finite_bl = bl_seg[np.isfinite(bl_seg)]
    baseline = float(np.median(finite_bl)) if finite_bl.size > 0 else 0.0
    onset_level = baseline + 0.2 * (float(coefs[peak_coef_idx_1 - 1]) - baseline)
    rise_seg = coefs[search_start_1 - 1 : peak_coef_idx_1]
    rise_hits = np.flatnonzero(rise_seg >= onset_level)
    if rise_hits.size == 0:
        return search_start_1
    return search_start_1 + int(rise_hits[0])


def _find_onset_with_wavelet_1based(
    signal: np.ndarray,
    scale: int = 3,
    minloc: int = 0,
    smoothing_win: int = 3,
) -> int:
    """Exact 1-based index translation of ``find_onset_with_wavelet.m``."""
    sig = np.asarray(signal, dtype=np.float64).ravel()
    n_sig = sig.size
    if n_sig <= 1:
        return 1

    sc = 3 if scale is None else max(1, min(5, int(scale)))
    s_win = max(1, int(smoothing_win))
    coeffs, lengths = sym4_wavedec(sig, level=5)
    coefs = sym4_appcoef(coeffs, lengths, scale=sc)
    if coefs.size == 0:
        return 1

    coefs = matlab_movmedian(coefs, s_win)
    c_min = float(np.nanmin(coefs)) if np.any(np.isfinite(coefs)) else 0.0
    coefs = coefs - c_min

    min_coef_idx_1 = max(1, int(np.floor(float(minloc) / 5.0)) + 1)
    finite_c = coefs[np.isfinite(coefs)]
    c_std = float(np.std(finite_c, ddof=1)) if finite_c.size > 1 else 0.0
    threshold = 3.0 * c_std
    onset = coefs > threshold

    if onset.size > 0 and bool(onset[0]):
        false_locs = np.flatnonzero(~onset)
        if false_locs.size > 0:
            onset[: int(false_locs[0]) + 1] = False
        else:
            onset[:] = False

    clear_n = min(min_coef_idx_1 - 1, onset.size)
    if clear_n > 0:
        onset[:clear_n] = False

    hits = np.flatnonzero(onset)
    if hits.size > 0:
        onset_coef_idx_1 = int(hits[0]) + 1
    else:
        onset_coef_idx_1 = _wavelet_onset_fallback_1based(coefs, min_coef_idx_1, s_win)

    onset_index_1 = (onset_coef_idx_1 - 1) * 5
    return max(1, min(n_sig, int(round(onset_index_1))))


def find_onset_with_wavelet(
    signal: np.ndarray,
    scale: int = 3,
    minloc: int = 0,
    smoothing_win: int = 3,
) -> int:
    """Detect signal/variance rise onset using 5-level ``sym4`` DWT approximation coefficients.

    Returns the 0-based onset sample index into ``signal`` (``0 .. len(signal) - 1``).
    Matches ``AnalysePPR/find_onset_with_wavelet.m``.
    """
    sig = np.asarray(signal, dtype=np.float64).ravel()
    if sig.size == 0:
        return 0
    return _find_onset_with_wavelet_1based(sig, scale=scale, minloc=minloc, smoothing_win=smoothing_win) - 1


# ---------------------------------------------------------------------------
# 3. IRLS Leverage-Adjusted Tukey Bisquare Bounded Bi-Exponential Solver
# ---------------------------------------------------------------------------


def _exp2_model_and_jac(theta: np.ndarray, tau: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Evaluate ``f(tau) = a * exp(b * tau) + c * exp(d * tau)`` and analytic N x 4 Jacobian."""
    a, b, c, d = float(theta[0]), float(theta[1]), float(theta[2]), float(theta[3])
    eb = np.exp(np.clip(b * tau, -700.0, 50.0))
    ed = np.exp(np.clip(d * tau, -700.0, 50.0))
    f_val = a * eb + c * ed
    jac = np.column_stack((eb, a * tau * eb, ed, c * tau * ed))
    return f_val, jac


def _exp2_initial_guess(tau: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Construct sign-consistent negative two-timescale starting guess ``(a0, b0, c0, d0) <= 0``."""
    y_neg = np.minimum(y, -1e-12)
    y_peak = float(np.min(y_neg))
    n = tau.size
    q1 = max(2, n // 4)

    # Early fast decay estimate
    t_early = tau[:q1]
    l_early = np.log(np.maximum(-y_neg[:q1], 1e-12))
    dt_e = max(float(t_early[-1] - t_early[0]), 1e-9)
    slope_fast = min(-0.5, float((l_early[-1] - l_early[0]) / dt_e))

    # Late slow decay estimate
    t_late = tau[-q1:]
    l_late = np.log(np.maximum(-y_neg[-q1:], 1e-12))
    dt_l = max(float(t_late[-1] - t_late[0]), 1e-9)
    slope_slow = min(-0.02, max(slope_fast * 0.25, float((l_late[-1] - l_late[0]) / dt_l)))

    a0 = min(-1e-9, 0.65 * y_peak)
    c0 = min(-1e-9, 0.35 * y_peak)
    b0 = float(np.clip(slope_fast, -200.0, -1e-4))
    d0 = float(np.clip(slope_slow, -50.0, -1e-6))
    return np.array([a0, b0, c0, d0], dtype=np.float64)


def _tukey_bisquare_weights(residuals: np.ndarray, jac: np.ndarray) -> np.ndarray:
    """Compute leverage-adjusted Tukey bisquare weights (``c = 4.685``, MATLAB ``cfrobnlinfit``)."""
    n = residuals.size
    p = jac.shape[1]
    if n <= p:
        return np.ones(n, dtype=np.float64)

    try:
        q_mat, _ = np.linalg.qr(jac, mode="reduced")
        h = np.sum(q_mat * q_mat, axis=1)
    except np.linalg.LinAlgError:
        h = np.zeros(n, dtype=np.float64)

    h = np.clip(h, 0.0, 0.9999)
    adj_res = residuals / np.sqrt(1.0 - h)
    abs_adj = np.sort(np.abs(adj_res))
    # Exclude p smallest residuals when estimating MAD scale (exact MATLAB madsigma)
    tail = abs_adj[min(p, n - 1) :]
    sigma = float(np.median(tail)) / 0.6745
    tiny_s = 1e-6 * max(float(np.std(residuals)), 1e-12)
    sigma = max(sigma, tiny_s)

    u = adj_res / (4.685 * sigma)
    w = np.zeros(n, dtype=np.float64)
    inside = np.abs(u) < 1.0
    w[inside] = (1.0 - u[inside] ** 2) ** 2
    return w


def _solve_weighted_trf_step(
    tau: np.ndarray,
    y_work: np.ndarray,
    sqrt_w: np.ndarray,
    theta_init: np.ndarray,
    lower_b: np.ndarray,
    upper_b: np.ndarray,
) -> np.ndarray:
    """Run one bounded Trust-Region Reflective nonlinear least-squares step with analytic Jacobian."""

    def _fun(th: np.ndarray) -> np.ndarray:
        f_v, _ = _exp2_model_and_jac(th, tau)
        return sqrt_w * (f_v - y_work)

    def _jac(th: np.ndarray) -> np.ndarray:
        _, j_m = _exp2_model_and_jac(th, tau)
        return j_m * sqrt_w[:, None]

    x0 = np.clip(theta_init, lower_b + 1e-15, upper_b)
    res = least_squares(
        _fun,
        x0,
        jac=_jac,
        bounds=(lower_b, upper_b),
        method="trf",
        ftol=1e-10,
        xtol=1e-10,
        gtol=1e-10,
        max_nfev=400,
    )
    return np.asarray(res.x, dtype=np.float64)


def fit_exp2_tukey_bisquare(
    t_fit: np.ndarray,
    y_fit: np.ndarray,
    upper: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
    max_irls_iter: int = 25,
) -> Dict[str, Any]:
    """Fit ``f(t) = a * exp(b * t) + c * exp(d * t)`` via IRLS Tukey bisquare + TRF bounds.

    Matches ``fit(t, y, 'exp2', 'Robust', 'bisquare', 'Upper', [0, 0, 0, 0])`` from
    ``AnalysePPR/measure_PPR_v2.m``.
    """
    t_arr = np.asarray(t_fit, dtype=np.float64).ravel()
    y_arr = np.asarray(y_fit, dtype=np.float64).ravel()
    mask = np.isfinite(t_arr) & np.isfinite(y_arr)
    t_v = t_arr[mask]
    y_v = y_arr[mask]

    if t_v.size < 4:
        val = float(np.nanmedian(y_v)) if y_v.size > 0 else 0.0
        c_val = min(float(upper[0]), val)
        return {"a": c_val, "b": 0.0, "c": 0.0, "d": 0.0, "converged": False, "iterations": 0}

    t_scale = max(float(np.max(np.abs(t_v))), 1.0)
    tau = t_v / t_scale
    upper_scaled = np.array(
        [float(upper[0]), float(upper[1]) * t_scale, float(upper[2]), float(upper[3]) * t_scale],
        dtype=np.float64,
    )
    amp_bound = max(abs(float(np.min(y_v))), abs(float(np.max(y_v))), 1.0) * 50.0
    lower_scaled = np.array([-amp_bound, -500.0, -amp_bound, -500.0], dtype=np.float64)

    theta = np.minimum(_exp2_initial_guess(tau, y_v), upper_scaled)
    theta = _solve_weighted_trf_step(tau, y_v, np.ones_like(y_v), theta, lower_scaled, upper_scaled)

    converged = False
    n_iter = 0
    for it in range(max(1, int(max_irls_iter))):
        n_iter = it + 1
        f_cur, j_cur = _exp2_model_and_jac(theta, tau)
        residuals = y_v - f_cur
        weights = _tukey_bisquare_weights(residuals, j_cur)
        if int(np.sum(weights > 1e-12)) < 4:
            break
        theta_next = _solve_weighted_trf_step(tau, y_v, np.sqrt(weights), theta, lower_scaled, upper_scaled)
        step_norm = float(np.linalg.norm(theta_next - theta))
        ref_norm = float(np.linalg.norm(theta))
        theta = theta_next
        if step_norm <= 1e-7 * (1.0 + ref_norm):
            converged = True
            break

    a_out = float(theta[0])
    b_out = float(theta[1]) / t_scale
    c_out = float(theta[2])
    d_out = float(theta[3]) / t_scale
    # Order (a, b) as faster decay and (c, d) as slower decay for deterministic diagnostics
    if b_out > d_out:
        a_out, c_out = c_out, a_out
        b_out, d_out = d_out, b_out

    return {
        "a": a_out,
        "b": b_out,
        "c": c_out,
        "d": d_out,
        "converged": converged,
        "iterations": n_iter,
    }


def evaluate_exp2(params: Dict[str, Any], t_eval: np.ndarray) -> np.ndarray:
    """Evaluate fitted ``exp2`` parameter dictionary at ``t_eval``."""
    t_arr = np.asarray(t_eval, dtype=np.float64)
    a = float(params["a"])
    b = float(params["b"])
    c = float(params["c"])
    d = float(params["d"])
    return a * np.exp(np.clip(b * t_arr, -700.0, 50.0)) + c * np.exp(np.clip(d * t_arr, -700.0, 50.0))


# ---------------------------------------------------------------------------
# 4. Prominence Local Minima & Variance Peak Helpers
# ---------------------------------------------------------------------------


def prominence_local_minima(arr: np.ndarray, max_num_extrema: int = 3) -> np.ndarray:
    """Return sorted 0-based indices of top-``K`` most prominent local minima (MATLAB ``islocalmin``)."""
    x = np.asarray(arr, dtype=np.float64).ravel()
    if x.size < 3:
        return np.empty(0, dtype=int)
    finite = np.isfinite(x)
    if not np.all(finite):
        if not np.any(finite):
            return np.empty(0, dtype=int)
        idx = np.arange(x.size, dtype=np.float64)
        x = np.interp(idx, idx[finite], x[finite])
    peaks, _ = find_peaks(-x)
    if peaks.size == 0:
        return np.empty(0, dtype=int)
    proms = peak_prominences(-x, peaks)[0]
    if peaks.size > max_num_extrema:
        # Rank descending by prominence, tie-break by earlier index
        order = np.lexsort((peaks, -proms))[: int(max_num_extrema)]
        peaks = np.sort(peaks[order])
    return np.asarray(peaks, dtype=int)


def _find_variance_event_peak(event_variance: np.ndarray, min_width_pts: int) -> int:
    """Iteratively relax ``MinPeakProminence = max / 1.1^k`` matching lines 162-168 of ``measure_PPR_v2.m``."""
    ev = np.asarray(event_variance, dtype=np.float64).ravel()
    finite = np.isfinite(ev)
    if not np.any(finite):
        return max(0, ev.size // 4)
    ev_clean = ev.copy()
    ev_clean[~finite] = 0.0
    max_v = float(np.max(ev_clean))
    if max_v <= 0.0:
        return int(np.argmax(ev_clean))

    fgain = 1.0
    width_cur = float(max(1, int(min_width_pts)))
    for _ in range(80):
        fgain *= 1.1
        pks, _ = find_peaks(ev_clean, prominence=max_v / fgain, width=width_cur)
        if pks.size > 0:
            return int(pks[0])
    # Width relaxation fallback for ultra-fast miniatures or short windows
    pks, _ = find_peaks(ev_clean, prominence=max_v * 0.05)
    if pks.size > 0:
        return int(pks[0])
    return int(np.argmax(ev_clean))


# ---------------------------------------------------------------------------
# 5. Header DT Calibration & Episode Extraction Helpers
# ---------------------------------------------------------------------------


def calibrate_sampling_dt_from_artifacts(
    reference_trace: np.ndarray,
    dt_header: float,
    t_stim_s: float,
    stim_frequency_hz: float,
    n_stim: int,
) -> Dict[str, float]:
    """Estimate actual sampling interval ``DT`` from inter-artefact peak spacing (``measure_PPR_v2.m`` L55-85)."""
    ref = np.asarray(reference_trace, dtype=np.float64).ravel()
    if n_stim < 2 or stim_frequency_hz <= 0.0 or dt_header <= 0.0 or ref.size < 10:
        return {"header_dt": dt_header, "estimated_dt": dt_header, "correction_pct": 0.0}

    expected_interval = int(round((1.0 / stim_frequency_hz) / dt_header))
    first_peak = int(round(t_stim_s / dt_header))
    search_win = max(1, int(round(expected_interval * 0.1)))

    actual_locs: List[int] = []
    for pk in range(int(n_stim)):
        exp_loc = first_peak + pk * expected_interval
        s_lo = max(0, exp_loc - search_win)
        s_hi = min(ref.size, exp_loc + search_win + 1)
        if s_hi <= s_lo:
            break
        local_max = int(np.nanargmax(np.abs(ref[s_lo:s_hi])))
        actual_locs.append(s_lo + local_max)

    if len(actual_locs) < 2:
        return {"header_dt": dt_header, "estimated_dt": dt_header, "correction_pct": 0.0}
    diffs = np.diff(np.asarray(actual_locs, dtype=np.float64))
    mean_iv = float(np.mean(diffs))
    if mean_iv <= 0.0:
        return {"header_dt": dt_header, "estimated_dt": dt_header, "correction_pct": 0.0}

    dt_est = (1.0 / stim_frequency_hz) / mean_iv
    corr_pct = (dt_est - dt_header) / dt_header * 100.0
    return {"header_dt": float(dt_header), "estimated_dt": float(dt_est), "correction_pct": float(corr_pct)}


def _align_stimulus_peaks_on_reference(
    reference_trace: np.ndarray,
    time_up: np.ndarray,
    stim_onsets_s: np.ndarray,
    max_lag_up: int,
) -> np.ndarray:
    """Refine stimulus peak indices within ``+-max_lag_up`` on the ensemble median trace."""
    ref = np.asarray(reference_trace, dtype=np.float64).ravel()
    n_up = ref.size
    t0 = float(time_up[0])
    dt_up = float(time_up[1] - time_up[0]) if time_up.size > 1 else 1e-5
    raw_locs = np.clip(np.ceil((stim_onsets_s - t0) / dt_up).astype(int), 0, n_up - 1)

    # Determine whether the primary fast artefact deflection on reference_trace is positive or negative
    pos_peaks: List[float] = []
    neg_peaks: List[float] = []
    for loc in raw_locs:
        lo = max(0, int(loc) - max_lag_up)
        hi = min(n_up, int(loc) + max_lag_up + 1)
        seg = ref[lo:hi]
        finite = seg[np.isfinite(seg)]
        if finite.size > 0:
            pos_peaks.append(float(np.max(finite)))
            neg_peaks.append(float(-np.min(finite)))
    use_positive_max = (np.median(pos_peaks) >= np.median(neg_peaks)) if pos_peaks else True

    aligned = np.empty(raw_locs.size, dtype=int)
    for idx, loc in enumerate(raw_locs):
        lo = max(0, int(loc) - max_lag_up)
        hi = min(n_up, int(loc) + max_lag_up + 1)
        seg = ref[lo:hi]
        if not np.any(np.isfinite(seg)):
            aligned[idx] = int(loc)
        elif use_positive_max:
            aligned[idx] = lo + int(np.nanargmax(seg))
        else:
            aligned[idx] = lo + int(np.nanargmax(np.abs(seg)))
    return aligned


def _extract_aligned_episodes(
    data_zeroed: np.ndarray,
    peak_locs: np.ndarray,
    tp_per_ev: int,
    pre_peak_up: int,
) -> Tuple[np.ndarray, List[Tuple[int, int]]]:
    """Extract ``[n_pts_ev, n_sweeps * n_stim]`` matrix of stimulus-aligned episodes."""
    n_sweeps, n_up = data_zeroed.shape
    n_stim = peak_locs.size
    n_pts = int(tp_per_ev) + 1
    extracted = np.full((n_pts, n_sweeps * n_stim), np.nan, dtype=np.float64)
    ranges: List[Tuple[int, int]] = []

    for idx in range(n_stim):
        start = int(peak_locs[idx]) - int(pre_peak_up)
        ranges.append((start, start + n_pts))

    col = 0
    for sw in range(n_sweeps):
        trace = data_zeroed[sw]
        for start, stop in ranges:
            src_lo = max(0, start)
            src_hi = min(n_up, stop)
            if src_hi > src_lo:
                dst_lo = src_lo - start
                dst_hi = dst_lo + (src_hi - src_lo)
                extracted[dst_lo:dst_hi, col] = trace[src_lo:src_hi]
            col += 1
    return extracted, ranges


def _compute_episode_variance(temp_extracted: np.ndarray, artefact_min_1: int, upsampling: int) -> np.ndarray:
    """Compute cross-episode sample SD ``nanstd(..., ddof=1)``, with temporal SD fallback for 1 episode."""
    n_pts, n_cols = temp_extracted.shape
    if n_cols >= 2:
        valid_counts = np.sum(np.isfinite(temp_extracted), axis=1)
        out = np.full(n_pts, np.nan, dtype=np.float64)
        ok = valid_counts >= 2
        if np.any(ok):
            out[ok] = np.nanstd(temp_extracted[ok], axis=1, ddof=1)
        if np.any(np.isfinite(out)):
            return out

    # Single-episode fallback: local temporal sliding SD after artefact_min_1
    col0 = temp_extracted[:, 0]
    win = max(3, int(2 * upsampling))
    out = np.full(n_pts, np.nan, dtype=np.float64)
    half = win // 2
    for i in range(max(0, artefact_min_1), n_pts):
        lo = max(artefact_min_1, i - half)
        hi = min(n_pts, i + half + 1)
        seg = col0[lo:hi]
        fin = seg[np.isfinite(seg)]
        if fin.size >= 2:
            out[i] = float(np.std(fin, ddof=1))
    return out


def _resolve_artefact_polarity(
    raw_median: np.ndarray,
    pre_peak_up: int,
    dt_up: float,
    requested: Any,
) -> int:
    """Resolve ``ARTEFACT_POLARITY`` (``-1`` when slow capacitive tail < 0, ``+1`` when slow tail > 0)."""
    if isinstance(requested, (int, float, np.integer)) and int(requested) in (-1, 1):
        return int(requested)
    req_s = str(requested or "auto").strip().lower()
    if "-1" in req_s or req_s.startswith("neg"):
        return -1
    if "+1" in req_s or req_s.startswith("pos") or req_s == "1":
        return 1

    # Auto-detect sign of the early capacitive shoulder (0.25..0.90 ms post-peak, prior to synaptic delay)
    off_lo = max(2, int(round(0.00025 / max(dt_up, 1e-9))))
    off_hi = max(off_lo + 4, int(round(0.00090 / max(dt_up, 1e-9))))
    s_lo = min(raw_median.size - 1, int(pre_peak_up) + off_lo)
    s_hi = min(raw_median.size, int(pre_peak_up) + off_hi)
    shoulder = raw_median[s_lo:s_hi]
    fin = shoulder[np.isfinite(shoulder)]
    if fin.size > 0 and float(np.median(fin)) > 0.0:
        return 1
    return -1


def _refine_biphasic_artefact_min(
    median_art: np.ndarray,
    artefact_max_0: int,
    event_maxloc_1: int,
) -> int:
    """Locate post-fast-peak rebound minimum and 0.9x recovery point (``measure_PPR_v2.m`` L171-176)."""
    n_pts = median_art.size
    hi_search = min(n_pts, event_maxloc_1 + 100)
    tf_0 = prominence_local_minima(median_art[:hi_search], max_num_extrema=3)
    post_peak_tf = tf_0[tf_0 >= artefact_max_0]
    if post_peak_tf.size >= 1:
        art_min_1 = int(post_peak_tf[0]) + 1
    elif tf_0.size >= 1:
        art_min_1 = int(tf_0[0]) + 1
    else:
        sub = median_art[artefact_max_0:event_maxloc_1]
        art_min_1 = artefact_max_0 + (int(np.nanargmin(sub)) if np.any(np.isfinite(sub)) else 1) + 1

    art_min_1 = max(2, min(event_maxloc_1 - 1, art_min_1))
    art_val = float(median_art[art_min_1 - 1])
    rise_seg = median_art[art_min_1 - 1 : event_maxloc_1]
    above = np.flatnonzero(rise_seg > art_val * 0.9)
    if above.size > 0:
        art_min_1 = art_min_1 + int(above[0]) + 1
    return art_min_1


def _detect_artefact_bounds_and_onset(
    extracted_event: np.ndarray,
    raw_median: np.ndarray,
    polarity: int,
    upsampling: int,
    bigger_than_artefact: int = 10,
) -> Tuple[np.ndarray, int, int, np.ndarray]:
    """Execute lines 148-190 of ``measure_PPR_v2.m`` returning ``(median_art, artefact_min_1, event_onset_1, var)``."""
    n_pts = raw_median.size
    median_art = raw_median * float(np.sign(polarity)) * -1.0
    fin_m = median_art[np.isfinite(median_art)]
    max_pos = float(np.max(fin_m)) if fin_m.size > 0 else 0.0
    min_neg = float(np.min(fin_m)) if fin_m.size > 0 else 0.0
    is_biphasic = (polarity == -1 and max_pos > 0.0) or (max_pos > 0.25 * abs(min_neg))

    if is_biphasic:
        artefact_max_0 = int(np.nanargmax(median_art)) if fin_m.size > 0 else 0
        neg_cross = np.flatnonzero(median_art[artefact_max_0:] < 0.0)
        if neg_cross.size > 0:
            init_min_1 = int(neg_cross[0]) + (artefact_max_0 + 1) + 25
        else:
            init_min_1 = min(n_pts - 4, artefact_max_0 + 1 + max(5, 3 * upsampling))
    else:
        artefact_max_0 = int(np.nanargmin(median_art)) if fin_m.size > 0 else 0
        init_min_1 = artefact_max_0 + 1 + max(25, 2 * upsampling)

    init_min_1 = max(2, min(n_pts - 4, init_min_1))
    temp_ext = extracted_event.copy()
    temp_ext[:init_min_1, :] = np.nan
    event_variance = _compute_episode_variance(temp_ext, init_min_1, upsampling)
    event_maxloc_0 = _find_variance_event_peak(event_variance, bigger_than_artefact * upsampling)
    event_maxloc_1 = max(init_min_1 + 2, min(n_pts - 1, event_maxloc_0 + 1))

    if is_biphasic:
        art_min_1 = _refine_biphasic_artefact_min(median_art, artefact_max_0, event_maxloc_1)
        fin_v = event_variance[np.isfinite(event_variance)]
        if fin_v.size > 0:
            event_variance = event_variance - float(np.percentile(fin_v, 10))
        onset_thr = 3
    else:
        sub = median_art[:event_maxloc_1]
        art_min_1 = (int(np.nanargmin(sub)) + 1 if np.any(np.isfinite(sub)) else 2) + upsampling
        onset_thr = 4

    art_min_1 = max(2, min(n_pts - 4, int(art_min_1)))
    non_nan = np.flatnonzero(np.isfinite(event_variance))
    pre_nan_1 = int(non_nan[0]) + 1 if non_nan.size > 0 else art_min_1
    smoothing_win = 3 * upsampling
    onset_rel_1 = _find_onset_with_wavelet_1based(
        event_variance[pre_nan_1 - 1 :],
        scale=onset_thr,
        minloc=art_min_1 - pre_nan_1,
        smoothing_win=smoothing_win,
    )
    event_onset_1 = max(art_min_1 + 2, min(n_pts, onset_rel_1 + pre_nan_1))
    return median_art, art_min_1, event_onset_1, event_variance


def _compute_block_median_rescaling(
    extracted_event: np.ndarray,
    artefact_min_1: int,
    n_stim_per_sweep: int,
) -> np.ndarray:
    """Least-squares fast-core rescaling ``m \\ x`` smoothed by block median per sweep (L203-206)."""
    fast_mat = extracted_event[:artefact_min_1, :]
    m_ref = np.nanmedian(fast_mat, axis=1)
    n_cols = fast_mat.shape[1]
    rescaling = np.ones(n_cols, dtype=np.float64)

    for col in range(n_cols):
        x_col = fast_mat[:, col]
        valid = np.isfinite(m_ref) & np.isfinite(x_col)
        if int(np.sum(valid)) >= 2:
            denom = float(np.dot(m_ref[valid], m_ref[valid]))
            if denom > 1e-18:
                alpha = float(np.dot(m_ref[valid], x_col[valid]) / denom)
                if np.isfinite(alpha) and alpha > 0.0:
                    rescaling[col] = float(np.clip(alpha, 0.1, 10.0))

    step = max(1, int(n_stim_per_sweep))
    for el in range(0, n_cols, step):
        blk = rescaling[el : el + step]
        fin = blk[np.isfinite(blk)]
        if fin.size > 0:
            rescaling[el : el + step] = float(np.median(fin))
    return rescaling


def _build_valid_fit_mask(n_pts: int, artefact_min_1: int, event_onset_1: int, final_pts_up: int) -> np.ndarray:
    """Build fit inclusion mask excluding ``[1:artefact_min, event_onset:final_range, end-100:end]`` (L191-197)."""
    tp_per_ev = n_pts - 1
    final_range_1 = tp_per_ev - int(final_pts_up)
    valid = np.ones(n_pts, dtype=bool)
    valid[:artefact_min_1] = False

    if final_range_1 >= event_onset_1:
        valid[event_onset_1 - 1 : min(n_pts, final_range_1)] = False
    else:
        valid[event_onset_1 - 1 :] = False

    tail_guard_start = max(artefact_min_1 + 2, tp_per_ev - 100 - 1)
    if np.sum(valid[:tail_guard_start]) >= 6:
        valid[tail_guard_start:] = False

    # Guarantee enough pre-event shoulder points if event_onset landed right on artefact_min
    if int(np.sum(valid)) < 6:
        fallback_hi = min(n_pts, max(event_onset_1, artefact_min_1 + 8))
        valid[artefact_min_1:fallback_hi] = True
    return valid


def _auto_detect_artifact_onsets_s(
    traces_2d: np.ndarray,
    time_1d: np.ndarray,
    sampling_rate: float,
    slope_threshold: float = 20.0,
) -> np.ndarray:
    """Locate repeating sharp stimulus-artefact peak times when no stimulus times were provided."""
    ref = np.nanmedian(traces_2d, axis=0)
    if ref.size < 5 or sampling_rate <= 0.0:
        return np.empty(0, dtype=np.float64)
    dt_ms = 1000.0 / float(sampling_rate)
    abs_slope = np.abs(np.diff(ref)) / dt_ms
    fin_s = abs_slope[np.isfinite(abs_slope)]
    if fin_s.size == 0:
        return np.empty(0, dtype=np.float64)
    mad_slope = float(np.median(fin_s)) / 0.6745
    eff_thr = max(1e-6, float(slope_threshold), 12.0 * mad_slope)
    min_dist = max(3, int(round(0.004 * sampling_rate)))
    pks, _ = find_peaks(abs_slope, height=eff_thr, distance=min_dist)
    if pks.size == 0:
        return np.empty(0, dtype=np.float64)
    max_pk_slope = float(np.max(abs_slope[pks]))
    pks = pks[abs_slope[pks] >= 0.20 * max_pk_slope]
    return np.asarray(time_1d[np.clip(pks, 0, time_1d.size - 1)], dtype=np.float64)


def _subtract_templates_from_upsampled(
    data_up: np.ndarray,
    ranges: Sequence[Tuple[int, int]],
    tp_per_ev: int,
    pre_peak_up: int,
    peak_locs: np.ndarray,
    templates_short: np.ndarray,
    templates_final: np.ndarray,
    n_stim: int,
) -> np.ndarray:
    """Subtract rescaled short and 5x-final-stimulus templates from every sweep (L249-260)."""
    corrected = data_up.copy()
    n_sweeps, n_up = corrected.shape
    n_pts_short = templates_short.shape[0]
    n_pts_final = templates_final.shape[0]
    last_start = int(peak_locs[-1]) - int(pre_peak_up)
    last_stop = last_start + (5 * int(tp_per_ev) + 1)

    for sw in range(n_sweeps):
        col_idx = sw * n_stim
        for s_i in range(n_stim):
            if s_i < n_stim - 1:
                start, stop = ranges[s_i]
                tmpl = templates_short[:, col_idx]
                t_len = n_pts_short
            else:
                start, stop = last_start, last_stop
                tmpl = templates_final[:, col_idx]
                t_len = n_pts_final

            src_lo = max(0, start)
            src_hi = min(n_up, min(stop, start + t_len))
            if src_hi > src_lo:
                t_lo = src_lo - start
                t_hi = t_lo + (src_hi - src_lo)
                corrected[sw, src_lo:src_hi] = data_up[sw, src_lo:src_hi] - tmpl[t_lo:t_hi]
    return corrected


def _no_op_subtraction_result(raw_arr: np.ndarray, n_native: int) -> Dict[str, Any]:
    """Return un-modified trace bundle when artefact subtraction is inapplicable."""
    return {
        "corrected_data": raw_arr.copy(),
        "artifact_template_trace": np.zeros_like(raw_arr),
        "artifact_mask": np.zeros(n_native, dtype=bool),
        "applied": False,
        "diagnostics": {},
    }


def _prepare_ensemble_matrix(
    raw_arr: np.ndarray,
    ensemble_traces: Optional[np.ndarray],
) -> Tuple[np.ndarray, int]:
    """Assemble ``[n_sweeps, n_native]`` working ensemble matrix and locate target sweep row."""
    if raw_arr.ndim != 1:
        return raw_arr.copy(), 0
    n_native = raw_arr.size
    if ensemble_traces is None:
        return raw_arr[None, :].copy(), 0
    ens = np.asarray(ensemble_traces, dtype=np.float64)
    if ens.ndim != 2 or ens.shape[1] != n_native or ens.shape[0] < 1:
        return raw_arr[None, :].copy(), 0
    diffs = np.nanmean(np.abs(ens - raw_arr[None, :]), axis=1)
    if np.any(np.isfinite(diffs)) and float(np.nanmin(diffs)) < 1e-9:
        return ens.copy(), int(np.nanargmin(diffs))
    return np.vstack([raw_arr[None, :], ens]), 0


def _resolve_onsets_array(
    stim_onsets_s: Optional[Sequence[float]],
    work_2d: np.ndarray,
    t_arr: np.ndarray,
    sampling_rate: float,
    slope_threshold_for_auto: float,
) -> np.ndarray:
    """Resolve explicit stimulus onset times or auto-detect sharp artefact transients."""
    if stim_onsets_s is not None and len(stim_onsets_s) > 0:
        onsets = np.asarray([float(v) for v in stim_onsets_s], dtype=np.float64)
        return onsets[(onsets >= float(t_arr[0])) & (onsets <= float(t_arr[-1]))]
    return _auto_detect_artifact_onsets_s(work_2d, t_arr, sampling_rate, slope_threshold_for_auto)


def _build_native_fast_core_mask(
    peak_locs: np.ndarray,
    pre_peak_up: int,
    art_min_1: int,
    event_onset_1: int,
    up: int,
    n_native: int,
) -> np.ndarray:
    """Project pre-synaptic artefact windows ``[peak - pre_peak : peak - pre_peak + event_onset - 2]`` to native."""
    mask_native = np.zeros(n_native, dtype=bool)
    core_end_1 = max(int(art_min_1), int(event_onset_1) - 2)
    for p_up in peak_locs:
        lo_nat = max(0, int(np.floor((int(p_up) - pre_peak_up) / float(up))))
        hi_nat = min(n_native, int(np.floor((int(p_up) - pre_peak_up + core_end_1) / float(up))) + 1)
        if hi_nat > lo_nat:
            mask_native[lo_nat:hi_nat] = True
    return mask_native


# ---------------------------------------------------------------------------
# 6. Public End-to-End AnalysePPR Artefact Subtraction Pipeline
# ---------------------------------------------------------------------------


def subtract_stimulus_artifacts_analyseppr(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    stim_onsets_s: Optional[Sequence[float]] = None,
    ensemble_traces: Optional[np.ndarray] = None,
    upsampling: int = 10,
    artefact_polarity: Union[int, str] = "auto",
    pass2_correction: bool = False,
    calibrate_dt: bool = False,
    max_lag_samples: int = 10,
    pre_peak_samples: int = 5,
    final_pts_samples: int = 50,
    bigger_than_artefact: int = 10,
    slope_threshold_for_auto: float = 20.0,
) -> Dict[str, Any]:
    """Subtract electrical stimulus artefacts using the exact ``AnalysePPR`` mathematical pipeline.

    Supports both single 1-D traces and multi-sweep 2-D ``[n_sweeps, n_samples]`` ensembles.
    When ``data`` is 1-D and ``ensemble_traces`` (2-D ``[n_sweeps, n_samples]``) is supplied,
    the ensemble median, cross-episode variance, wavelet onset, bi-exponential fit, and Pass-2
    residual template are estimated across the full multi-sweep ensemble before subtracting
    the target trace's rescaled template.
    """
    raw_arr = np.asarray(data, dtype=np.float64)
    t_arr = np.asarray(time, dtype=np.float64).ravel()
    was_1d = raw_arr.ndim == 1
    n_native = raw_arr.shape[-1] if raw_arr.size > 0 else 0

    if n_native < 16 or t_arr.size != n_native or sampling_rate <= 0.0:
        return _no_op_subtraction_result(raw_arr, n_native)

    work_2d, target_idx_in_ens = _prepare_ensemble_matrix(raw_arr, ensemble_traces)
    onsets = _resolve_onsets_array(stim_onsets_s, work_2d, t_arr, sampling_rate, slope_threshold_for_auto)
    if onsets.size == 0:
        return _no_op_subtraction_result(raw_arr, n_native)

    up = max(1, int(upsampling))
    dt_header = 1.0 / float(sampling_rate)
    cal_info = {"header_dt": dt_header, "estimated_dt": dt_header, "correction_pct": 0.0}
    if calibrate_dt and onsets.size >= 2:
        est_freq = 1.0 / max(float(np.median(np.diff(onsets))), 1e-6)
        cal_info = calibrate_sampling_dt_from_artifacts(
            np.nanmedian(work_2d, axis=0), dt_header, float(onsets[0]), est_freq, int(onsets.size)
        )

    n_up = n_native * up
    work_up = interpolate_to_spline(work_2d, n_up)
    time_up = interpolate_to_spline(t_arr, n_up)

    sweep_offsets = np.nanmedian(np.round(work_up), axis=1, keepdims=True)
    sweep_offsets = np.where(np.isfinite(sweep_offsets), sweep_offsets, 0.0)
    zeroed_up = work_up - sweep_offsets
    ref_up = np.nanmedian(zeroed_up, axis=0)

    pre_peak_up = max(1, int(pre_peak_samples) * up)
    max_lag_up = max(1, int(max_lag_samples) * up)
    peak_locs = _align_stimulus_peaks_on_reference(ref_up, time_up, onsets, max_lag_up)

    if peak_locs.size >= 2:
        tp_per_ev = max(20 * up, int(np.min(np.diff(peak_locs))))
    else:
        tp_per_ev = min(int(round(0.050 * sampling_rate * up)), max(25 * up, n_up - int(peak_locs[0]) - 2))

    extracted_event, ranges = _extract_aligned_episodes(zeroed_up, peak_locs, tp_per_ev, pre_peak_up)
    raw_median = np.nanmedian(extracted_event, axis=1)
    if not np.any(np.isfinite(raw_median)):
        return _no_op_subtraction_result(raw_arr, n_native)

    dt_up = dt_header / float(up)
    eff_polarity = _resolve_artefact_polarity(raw_median, pre_peak_up, dt_up, artefact_polarity)
    median_art, art_min_1, event_onset_1, event_variance = _detect_artefact_bounds_and_onset(
        extracted_event, raw_median, eff_polarity, up, bigger_than_artefact=int(bigger_than_artefact)
    )

    valid_fit = _build_valid_fit_mask(median_art.size, art_min_1, event_onset_1, int(final_pts_samples) * up)
    t_fit = np.arange(1, median_art.size + 1, dtype=np.float64)
    t_fit_final = np.arange(1, 5 * tp_per_ev + 2, dtype=np.float64)

    fit_params = fit_exp2_tukey_bisquare(t_fit[valid_fit], median_art[valid_fit], upper=(0.0, 0.0, 0.0, 0.0))
    fit_result = evaluate_exp2(fit_params, t_fit)
    fit_result_long = evaluate_exp2(fit_params, t_fit_final)

    n_stim = int(peak_locs.size)
    rescaling = _compute_block_median_rescaling(extracted_event, art_min_1, n_stim)

    stitched_short = median_art.copy()
    stitched_short[art_min_1 - 1 :] = fit_result[art_min_1 - 1 :]

    stitched_final = np.zeros(t_fit_final.size, dtype=np.float64)
    stitched_final[: art_min_1 - 1] = median_art[: art_min_1 - 1]
    stitched_final[art_min_1 - 1 :] = fit_result_long[art_min_1 - 1 :]

    templates_short = stitched_short[:, None] * rescaling[None, :]
    templates_final = stitched_final[:, None] * rescaling[None, :]
    if eff_polarity == 1:
        templates_short = -templates_short
        templates_final = -templates_final

    residual_median = np.nanmedian(extracted_event - templates_short, axis=1)
    residual_artifact = np.where(np.isfinite(residual_median), residual_median, 0.0)
    residual_artifact[event_onset_1 - 1 :] = 0.0

    if bool(pass2_correction):
        templates_short = templates_short + residual_artifact[:, None]
        templates_final[: residual_artifact.size, :] += residual_artifact[:, None]

    corrected_up = _subtract_templates_from_upsampled(
        work_up, ranges, tp_per_ev, pre_peak_up, peak_locs, templates_short, templates_final, n_stim
    )
    corrected_2d = interpolate_to_spline(corrected_up, n_native)
    mask_native = _build_native_fast_core_mask(peak_locs, pre_peak_up, art_min_1, event_onset_1, up, n_native)

    out_corrected = corrected_2d[target_idx_in_ens] if was_1d else corrected_2d
    art_wave = raw_arr - out_corrected
    diagnostics = {
        "calibration": cal_info,
        "polarity": eff_polarity,
        "upsampling": up,
        "artefact_min_upsampled": int(art_min_1),
        "event_onset_upsampled": int(event_onset_1),
        "event_onset_ms_from_peak": float((event_onset_1 - pre_peak_up - 1) * dt_up * 1000.0),
        "artefact_min_ms_from_peak": float((art_min_1 - pre_peak_up - 1) * dt_up * 1000.0),
        "fit_params": {k: fit_params[k] for k in ("a", "b", "c", "d")},
        "fit_converged": bool(fit_params["converged"]),
        "fit_iterations": int(fit_params["iterations"]),
        "rescaling_per_sweep": rescaling[::n_stim].copy(),
        "residual_pass1": residual_artifact,
        "pass2_applied": bool(pass2_correction),
        "event_variance": event_variance,
        "peak_times_s": time_up[peak_locs].copy(),
    }
    return {
        "corrected_data": out_corrected,
        "artifact_template_trace": art_wave,
        "artifact_mask": mask_native,
        "applied": True,
        "diagnostics": diagnostics,
    }
