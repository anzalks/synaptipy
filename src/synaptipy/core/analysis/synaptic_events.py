# src/synaptipy/core/analysis/synaptic_events.py
# -*- coding: utf-8 -*-
"""
Core Protocol Module 4: Synaptic Events.

Consolidates spontaneous and miniature synaptic event detection methods
(adaptive prominence threshold, zero-mean multi-scale matched-filter template
matching, local foot baseline, dynamic charge integration, and mono-/bi-exponential
decay kinetics) into one self-contained module.

Registry execution normalises each wrapper output into the shared
``AnalysisResult`` schema before it reaches the GUI, batch engine, or exporter.

References
----------
- Clements, J. D., & Bekkers, J. M. (1997). Biophys. J., 73(1), 220-229.
  doi:10.1016/S0006-3495(97)78062-7
- Pernia-Andrade, A. J., Goswami, S. P., Stickler, Y., Frobe, U., Schlogl, A.,
  & Jonas, P. (2012). Biophys. J., 103(7), 1429-1439. doi:10.1016/j.bpj.2012.08.039
- Jonas, P., Major, G., & Sakmann, B. (1993). J. Physiol., 472(1), 615-663.
  doi:10.1113/jphysiol.1993.sp019965
- Rall, W. (1967). J. Neurophysiol., 30(5), 1138-1168. doi:10.1152/jn.1967.30.5.1138
- Major, G., Larkman, A. U., Jonas, P., Sakmann, B., & Jack, J. J. B. (1994).
  J. Neurosci., 14(8), 4613-4638. doi:10.1523/JNEUROSCI.14-08-04613.1994
- Hampel, F. R. (1974). J. Am. Stat. Assoc., 69(346), 383-393.
  doi:10.1080/01621459.1974.10482962
- Rousseeuw, P. J., & Croux, C. (1993). J. Am. Stat. Assoc., 88(424), 1273-1283.
  doi:10.1080/01621459.1993.10476408
"""

import logging
from bisect import bisect_left
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import signal
from scipy.optimize import curve_fit
from scipy.stats import median_abs_deviation

from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.artifact_subtraction import (
    find_onset_with_wavelet,
    interpolate_to_spline,
    matlab_movmedian,
    subtract_stimulus_artifacts_analyseppr,
    sym4_appcoef,
    sym4_wavedec,
)
from synaptipy.core.constants import NOISE_FLOOR_MIN_RMS
from synaptipy.core.results import EventDetectionResult
from synaptipy.core.signal_processor import find_artifact_windows

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Quiescent Noise Floor
# ---------------------------------------------------------------------------


def _compute_rolling_baseline_trace(
    clean_src: np.ndarray,
    window_samples: int,
    polarity: str = "negative",
    method: str = "median",
    quantile: float = 0.85,
) -> np.ndarray:
    """Compute a sliding-window baseline using either the 50th-percentile median or a polarity-aware quantile."""
    m_norm = str(method or "median").strip().lower()
    if "quantile" in m_norm or "barrage" in m_norm:
        from scipy.ndimage import percentile_filter

        q = float(np.clip(quantile, 0.50, 0.99))
        pct = (100.0 * q) if str(polarity).strip().lower() == "negative" else (100.0 * (1.0 - q))
        return percentile_filter(clean_src, percentile=pct, size=window_samples)

    from scipy.ndimage import median_filter

    return median_filter(clean_src, size=window_samples)


def _sliding_linear_detrend_var(arr: np.ndarray, window_len: int, step: int) -> np.ndarray:
    """Compute exact OLS linear-detrended variance across strided windows in vectorized C."""
    src = np.asarray(arr, dtype=float)
    n = len(src)
    if n < window_len or window_len < 2:
        return np.zeros(1, dtype=float)
    windows = np.lib.stride_tricks.sliding_window_view(src, window_len)[:: max(1, step)]
    x = np.arange(window_len, dtype=float) - 0.5 * float(window_len - 1)
    x_norm = float(np.linalg.norm(x))
    u = (x / x_norm) if x_norm > 0.0 else np.zeros(window_len, dtype=float)
    n_win = windows.shape[0]
    out = np.empty(n_win, dtype=float)
    inv_m = 1.0 / float(window_len)
    blk = 8192
    for k0 in range(0, n_win, blk):
        w_blk = windows[k0 : k0 + blk]
        centered = w_blk - np.mean(w_blk, axis=1, keepdims=True)
        tot_ss = np.einsum("ij,ij->i", centered, centered)
        slope_proj = centered @ u
        out[k0 : k0 + blk] = np.maximum(0.0, (tot_ss - slope_proj * slope_proj) * inv_m)
    return out


def find_quiescent_baseline_rms(
    data: np.ndarray,
    sample_rate: float,
    window_ms: float = 20.0,
    sigma_clip: bool = False,
    clip_sigma: float = 2.5,
    max_clip_iters: int = 4,
    event_oriented_positive: Optional[bool] = None,
) -> Tuple[float, Tuple[int, int]]:
    """
    Identify the quietest (minimum-variance) segment in a trace via a sliding
    window and return its RMS as the noise floor.

    When ``sigma_clip=True``, applies an iterative sigma-clipped and
    first-difference MAD fallback so dense continuous synaptic barrages with
    zero event-free windows do not inflate the estimated noise floor.

    Args:
        data: 1D signal array (mV, pA, or optical units).
        sample_rate: Sampling rate (Hz).
        window_ms: Duration of the sliding window (ms, default 20).
        sigma_clip: Enable iterative sigma-clipped noise fallback for continuous barrages.
        clip_sigma: Sigma multiplier for iterative outlier clipping (default 2.5).
        max_clip_iters: Number of sigma-clipping passes (default 4).
        event_oriented_positive: When True, clips predominantly positive excursions
            (used on polarity-oriented traces where events point upward).

    Returns:
        Tuple of (rms_noise_floor, (start_idx, end_idx)) where the indices
        define the quiescent window used for the sliding-window search.
    """
    if data is None or len(data) < 2 or sample_rate <= 0:
        return NOISE_FLOOR_MIN_RMS, (0, len(data) if data is not None else 0)

    n = len(data)
    window_samples = min(n, max(2, int(window_ms / 1000.0 * sample_rate)))
    step_samples = max(1, window_samples // 2)

    vars_main = _sliding_linear_detrend_var(data, window_samples, step_samples)
    best_start = int(np.argmin(vars_main)) * step_samples
    best_end = best_start + window_samples
    quiescent_chunk = signal.detrend(data[best_start:best_end], type="linear")
    rms = float(np.sqrt(np.mean(quiescent_chunk**2)))

    if sigma_clip and n >= 8:
        arr = signal.detrend(np.asarray(data, dtype=float), type="linear")
        diffs = np.diff(arr)
        diff_rms = float(median_abs_deviation(diffs, scale="normal")) / float(np.sqrt(2.0)) if diffs.size >= 2 else 0.0
        # Evaluate linearly detrended micro-windows (<= 4 ms) across the trace so
        # smooth inter-onset decay ramps between dense synaptic upstrokes isolate
        # low-frequency colored + thermal baseline noise without upstroke pollution.
        micro_ms = min(4.0, max(1.0, 0.25 * float(window_ms)))
        micro_n = min(n, max(4, int(round(micro_ms / 1000.0 * sample_rate))))
        micro_step = max(1, micro_n // 2)
        micro_vars = _sliding_linear_detrend_var(arr, micro_n, micro_step)
        micro_q_rms = float(np.percentile(np.sqrt(micro_vars), 10)) if micro_vars.size > 0 else rms
        rms = min(rms, max(micro_q_rms, diff_rms))

    # Add minimum floor to prevent zero RMS in completely flat traces
    rms = max(rms, NOISE_FLOOR_MIN_RMS)  # floor at 1 µV/pA
    return rms, (best_start, best_end)


# ---------------------------------------------------------------------------
# Dynamic AUC / Charge Integration
# ---------------------------------------------------------------------------


def calculate_event_charge_dynamic(
    data: np.ndarray,
    event_index: int,
    sample_rate: float,
    local_baseline: float,
    polarity: str = "negative",
    max_duration_ms: float = 100.0,
) -> float:
    """
    Integrate event charge (area under curve) with a dynamic boundary.

    The integration ends at whichever comes first:

    - The signal returns to ``local_baseline`` (event complete).
    - A large derivative transient indicates the onset of a subsequent
      summating event (onset detected as ``dV/dt`` > 3x the noise in the
      early derivative).

    Args:
        data: 1D signal array.
        event_index: Sample index of the event peak.
        sample_rate: Sampling rate (Hz).
        local_baseline: Local baseline voltage/current level.
        polarity: ``"negative"`` or ``"positive"``.
        max_duration_ms: Hard cap on integration window (ms).

    Returns:
        Signed charge (area under curve relative to baseline, in units of
        data * seconds, e.g. mV·s or pA·s).
    """
    dt = 1.0 / sample_rate
    max_samples = max(2, int(max_duration_ms / 1000.0 * sample_rate))
    start = int(event_index)
    end = min(start + max_samples, len(data))

    segment = data[start:end]
    if len(segment) < 2:
        return 0.0

    # Boundary 1: signal returns to local baseline
    if polarity == "negative":
        returned = np.where(segment >= local_baseline)[0]
    else:
        returned = np.where(segment <= local_baseline)[0]
    baseline_return_idx = int(returned[0]) if len(returned) > 0 else len(segment)

    # Boundary 2: onset of subsequent event (derivative transient)
    dvdt_seg = np.diff(segment[:baseline_return_idx]) if baseline_return_idx > 1 else np.array([])
    onset_idx = baseline_return_idx
    if len(dvdt_seg) > 4:
        # Estimate noise from the first quarter of the derivative
        n_noise = max(2, len(dvdt_seg) // 4)
        noise_std = float(np.std(dvdt_seg[:n_noise]))
        if noise_std > 0:
            min_pts = max(1, int(0.001 * sample_rate))  # skip first 1 ms
            if polarity == "negative":
                candidates = np.where(dvdt_seg < -3.0 * noise_std)[0]
            else:
                candidates = np.where(dvdt_seg > 3.0 * noise_std)[0]
            candidates = candidates[candidates >= min_pts]
            if len(candidates) > 0:
                onset_idx = min(baseline_return_idx, int(candidates[0]))

    integration_end = max(1, onset_idx)
    t_seg = np.arange(integration_end) * dt
    trace_slice = segment[:integration_end]
    charge = float(np.trapezoid(trace_slice - local_baseline, t_seg))
    return charge


# ---------------------------------------------------------------------------
# Bi-Exponential Decay Kinetics Fitting
# ---------------------------------------------------------------------------


def fit_biexponential_decay(  # noqa: C901
    data: np.ndarray,
    event_index: int,
    sample_rate: float,
    local_baseline: float,
    polarity: str = "negative",
    fit_window_ms: float = 80.0,
) -> Dict[str, Any]:
    """Fit mono- and bi-exponential decays to a synaptic event.

    Tries a bi-exponential fit first. Falls back to mono-exponential when the
    bi-exp fit does not converge or yields non-physical parameters (negative
    amplitudes or time constants).

    Bi-exponential model (relative to baseline)::

        f(t) = A_fast * exp(-t / tau_fast) + A_slow * exp(-t / tau_slow)

    with A_fast + A_slow normalised by the event peak amplitude at t=0.

    Args:
        data: 1-D signal array.
        event_index: Sample index of the event peak.
        sample_rate: Sampling rate (Hz).
        local_baseline: Local baseline level (same units as data).
        polarity: ``"negative"`` or ``"positive"``.
        fit_window_ms: Maximum duration of the decay segment to fit (ms).

    Returns:
        Dict with keys:

        - ``tau_mono_ms``    – mono-exp time constant (ms)
        - ``tau_fast_ms``    – fast component time constant (ms); ``None`` if
          bi-exp did not converge
        - ``tau_slow_ms``    – slow component time constant (ms); ``None`` if
          bi-exp did not converge
        - ``bi_exp_converged`` – True when bi-exp fit was accepted
        - ``decay_fit_error`` – ``None`` when fit succeeded; error message
          string otherwise
    """
    result: Dict[str, Any] = {
        "tau_mono_ms": None,
        "tau_fast_ms": None,
        "tau_slow_ms": None,
        "tau_weighted_ms": None,
        "bi_exp_converged": False,
        "decay_fit_error": None,
    }

    dt = 1.0 / sample_rate
    max_samples = max(4, int(fit_window_ms / 1000.0 * sample_rate))
    start = int(event_index)
    end = min(start + max_samples, len(data))
    segment = data[start:end]

    if len(segment) < 5:
        result["decay_fit_error"] = "Segment too short"
        return result

    # Build relative amplitude trace (positive, regardless of polarity)
    if polarity == "negative":
        y = local_baseline - segment
    else:
        y = segment - local_baseline

    peak_amp = float(y[0]) if y.size > 0 else 0.0
    if peak_amp <= 0:
        result["decay_fit_error"] = "Non-positive peak amplitude"
        return result

    # Find where signal returns to baseline (positive threshold cross)
    returned = np.where(y <= 0)[0]
    decay_end = int(returned[0]) if len(returned) > 0 else len(y)
    y_fit = y[:decay_end]
    t_fit = np.arange(len(y_fit)) * dt * 1000.0  # ms

    if len(t_fit) < 4:
        result["decay_fit_error"] = "Decay segment too short after baseline crossing"
        return result

    # --- Mono-exponential fit ---
    def mono_exp(t: np.ndarray, a: float, tau: float) -> np.ndarray:
        return a * np.exp(-t / tau)

    def mono_jac(t: np.ndarray, a: float, tau: float) -> np.ndarray:
        e = np.exp(-t / tau)
        jac = np.empty((len(t), 2), dtype=float)
        jac[:, 0] = e
        jac[:, 1] = (a / (tau * tau)) * t * e
        return jac

    tau_mono_ms = None
    try:
        p0_mono = [peak_amp, max(0.1, t_fit[-1] / 3.0)]
        bounds_mono = ([0.0, 0.01], [peak_amp * 10, t_fit[-1] * 20 + 1.0])
        popt_m, _ = curve_fit(mono_exp, t_fit, y_fit, p0=p0_mono, bounds=bounds_mono, jac=mono_jac, maxfev=2000)
        tau_mono_ms = float(popt_m[1])
        result["tau_mono_ms"] = tau_mono_ms
        result["tau_weighted_ms"] = tau_mono_ms
        result["_mono_params"] = (float(popt_m[0]), tau_mono_ms)
        y_hat = mono_exp(t_fit, *popt_m)
        sse_mono = float(np.sum((y_fit - y_hat) ** 2))
        result["_fit_rel_time_s"] = np.arange(len(y_fit)) * dt
        result["_fit_values"] = (local_baseline - y_hat) if polarity == "negative" else (local_baseline + y_hat)
    except (ValueError, TypeError, RuntimeError) as exc_m:
        result["decay_fit_error"] = f"Mono-exp failed: {exc_m}"
        return result

    # --- Bi-exponential fit ---
    def bi_exp(t: np.ndarray, a_f: float, tau_f: float, a_s: float, tau_s: float) -> np.ndarray:
        return a_f * np.exp(-t / tau_f) + a_s * np.exp(-t / tau_s)

    def bi_jac(t: np.ndarray, a_f: float, tau_f: float, a_s: float, tau_s: float) -> np.ndarray:
        ef = np.exp(-t / tau_f)
        es = np.exp(-t / tau_s)
        jac = np.empty((len(t), 4), dtype=float)
        jac[:, 0] = ef
        jac[:, 1] = (a_f / (tau_f * tau_f)) * t * ef
        jac[:, 2] = es
        jac[:, 3] = (a_s / (tau_s * tau_s)) * t * es
        return jac

    try:
        p0_bi = [peak_amp * 0.6, tau_mono_ms * 0.4, peak_amp * 0.4, tau_mono_ms * 2.0]
        bounds_bi = (
            [0.0, 0.01, 0.0, 0.01],
            [peak_amp * 5, tau_mono_ms * 5, peak_amp * 5, tau_mono_ms * 50 + 1.0],
        )
        popt_b, _ = curve_fit(bi_exp, t_fit, y_fit, p0=p0_bi, bounds=bounds_bi, jac=bi_jac, maxfev=4000)
        a_f, tau_f, a_s, tau_s = popt_b

        if a_f > 0 and a_s > 0 and tau_f > 0 and tau_s > 0 and abs(tau_f - tau_s) > 0.01:
            y_hat_bi = bi_exp(t_fit, *popt_b)
            sse_bi = float(np.sum((y_fit - y_hat_bi) ** 2))
            tot_amp_bi = float(a_f + a_s)
            min_frac = min(float(a_f), float(a_s)) / max(tot_amp_bi, 1e-12)
            tau_fast = min(float(tau_f), float(tau_s))
            tau_slow = max(float(tau_f), float(tau_s))
            well_separated = (tau_slow / max(tau_fast, 1e-6)) >= 1.20 and min_frac >= 0.02
            improves_fit = sse_bi <= 0.95 * max(sse_mono, 1e-18)
            if well_separated and improves_fit:
                tau_w = float((a_f * tau_f + a_s * tau_s) / max(tot_amp_bi, 1e-12))
                result["tau_fast_ms"] = tau_fast
                result["tau_slow_ms"] = tau_slow
                result["tau_weighted_ms"] = tau_w
                result["bi_exp_converged"] = True
                result["_bi_params"] = (float(a_f), float(tau_f), float(a_s), float(tau_s))
                result["_fit_values"] = (
                    (local_baseline - y_hat_bi) if polarity == "negative" else (local_baseline + y_hat_bi)
                )
    except (ValueError, TypeError, RuntimeError):
        pass

    return result


def _reject_post_mask_tail_peaks(
    peaks: np.ndarray,
    data: np.ndarray,
    artifact_mask: Optional[np.ndarray],
    is_negative: bool,
    fs: float,
    min_rise: float,
) -> Tuple[np.ndarray, int]:
    """Reject synthetic mask-boundary corner peaks while preserving genuine pre/post-spike synaptic events."""
    if artifact_mask is None or len(peaks) == 0:
        return peaks, 0
    runs = _merge_boolean_runs(np.asarray(artifact_mask, dtype=bool), 1)
    if not runs:
        return peaks, 0
    oriented = (-np.asarray(data, dtype=float)) if is_negative else np.asarray(data, dtype=float)
    clean_vals = oriented[~np.asarray(artifact_mask, dtype=bool)]
    rest_v = float(np.percentile(clean_vals if clean_vals.size > 0 else oriented, 15))
    fs_eff = max(1000.0, fs)
    pre_look = max(3, int(round(0.005 * fs_eff)))
    crest_win = max(4, int(round(0.050 * fs_eff)))
    lookback = max(4, int(round(0.180 * fs_eff)))
    min_edge_skip = max(2, int(round(0.0008 * fs_eff)))
    turn_gate = max(0.14 * float(min_rise), 0.22)
    rise_gate = max(0.35 * float(min_rise), 0.25)
    kept: List[int] = []
    rejected = 0
    start_arr = np.array([s for s, _ in runs], dtype=int)
    end_arr = np.array([e for _, e in runs], dtype=int)
    for pk in peaks.tolist():
        pk_i = int(pk)
        next_starts = start_arr[(start_arr > pk_i) & (start_arr <= pk_i + pre_look)]
        if next_starts.size > 0:
            first_s = int(next_starts[0])
            seg_to_sp = oriented[pk_i:first_s]
            if seg_to_sp.size <= 1 or float(oriented[pk_i] - np.min(seg_to_sp)) < turn_gate:
                rejected += 1
                continue
        prev_ends = end_arr[(end_arr < pk_i) & (end_arr >= pk_i - lookback)]
        if prev_ends.size > 0:
            last_e = int(prev_ends[-1])
            seg_after = oriented[last_e + 1 : pk_i + 1]
            if seg_after.size == 0 or (pk_i - last_e) <= min_edge_skip:
                rejected += 1
                continue
            exit_v = float(seg_after[0])
            min_rel = int(np.argmin(seg_after))
            min_v = float(seg_after[min_rel])
            raw_rise = float(oriented[pk_i] - min_v)
            has_post_spike_valley = (min_rel >= 1) and ((exit_v - min_v) >= 0.15)
            eff_gate = (
                rise_gate
                if (has_post_spike_valley or (pk_i - last_e) > crest_win)
                else max(rise_gate, 0.22 * max(0.0, exit_v - rest_v))
            )
            eff_rise = raw_rise
            if has_post_spike_valley and raw_rise >= 0.12:
                dt_samples = max(0, pk_i - (last_e + 1 + min_rel))
                tail_drop = max(0.0, min_v - rest_v) * (1.0 - float(np.exp(-dt_samples / max(4.0, 0.030 * fs_eff))))
                eff_rise = raw_rise + 0.85 * tail_drop
            if eff_rise < eff_gate:
                rejected += 1
                continue
        kept.append(pk_i)
    return np.asarray(kept, dtype=int), rejected


def compute_local_pre_event_baseline(
    data: np.ndarray,
    event_indices: np.ndarray,
    sample_rate: float,
    pre_event_window_ms: float = 2.0,
    polarity: str = "negative",
    baseline_method: str = "local_extrema",
    onset_guard_ms: float = 0.5,
) -> np.ndarray:
    """Compute a local pre-event baseline voltage/current for each detected event.

    ``baseline_method="local_extrema"`` preserves historical foot-of-event
    behaviour; ``baseline_method="mean"`` or ``"median"`` computes unbiased
    central tendencies over the pre-event window; ``"pre_onset_mean"`` excludes
    ``onset_guard_ms`` immediately before the peak to avoid slow rising phases
    and order-statistic extreme-value bias on small quantal events.
    """
    if len(event_indices) == 0:
        return np.array([], dtype=float)

    search_samples = max(1, int(pre_event_window_ms / 1000.0 * sample_rate))
    guard_samples = max(0, int(onset_guard_ms / 1000.0 * sample_rate))
    local_baselines = np.empty(len(event_indices), dtype=float)
    method_norm = str(baseline_method or "local_extrema").strip().lower()

    for k, idx in enumerate(event_indices):
        idx_i = int(idx)
        win_start = max(0, idx_i - search_samples)
        win_end = (
            max(win_start + 1, idx_i - guard_samples) if method_norm == "pre_onset_mean" else max(win_start + 1, idx_i)
        )
        segment = data[win_start : min(win_end, idx_i)]
        if segment.size == 0:
            local_baselines[k] = float(data[max(0, idx_i)])
        elif method_norm in ("mean", "pre_onset_mean"):
            local_baselines[k] = float(np.mean(segment))
        elif method_norm == "median":
            local_baselines[k] = float(np.median(segment))
        elif polarity == "negative":
            local_baselines[k] = float(np.max(segment))
        else:
            local_baselines[k] = float(np.min(segment))

    return local_baselines


# ---------------------------------------------------------------------------
# Spike Exclusion, Recording-Start / Extrapolated Baselines & Kinetics Engine
# ---------------------------------------------------------------------------


def _merge_boolean_runs(mask: np.ndarray, min_gap_samples: int) -> List[Tuple[int, int]]:
    """Return merged ``(start_idx, end_idx)`` inclusive runs of True samples in *mask*."""
    idx = np.flatnonzero(mask)
    if idx.size == 0:
        return []
    breaks = np.flatnonzero(np.diff(idx) > max(1, int(min_gap_samples)))
    starts = np.concatenate(([idx[0]], idx[breaks + 1]))
    ends = np.concatenate((idx[breaks], [idx[-1]]))
    return [(int(s), int(e)) for s, e in zip(starts, ends)]


def _rolling_std_1d(arr: np.ndarray, win_n: int) -> np.ndarray:
    """Fast O(N) sliding-window standard deviation across 1-D *arr*."""
    from scipy.ndimage import uniform_filter1d

    x = np.asarray(arr, dtype=float)
    if x.size < 3 or win_n <= 1:
        return np.zeros_like(x)
    w = max(3, int(win_n) | 1)
    m1 = uniform_filter1d(x, size=w, mode="nearest")
    m2 = uniform_filter1d(x * x, size=w, mode="nearest")
    return np.sqrt(np.maximum(0.0, m2 - m1 * m1))


def compute_trace_variance_profiles(oriented: np.ndarray, fs: float) -> Dict[str, Any]:
    """Decompose full-trace variance into fast spike-detail and ``sym4`` synaptic-envelope bands.

    Uses the orthogonal 8-tap Symlet-4 (``sym4``) 5-level discrete wavelet approximation
    (``AnalysePPR/find_onset_with_wavelet.m``) smoothed with sliding medians to separate
    the slow synaptic envelope from fast action potentials, baseline-zeroing each scale's
    rolling standard deviation at its 10th percentile.
    """
    from scipy.ndimage import median_filter

    x = np.asarray(oriented, dtype=float)
    n = x.size
    fs_eff = max(1000.0, float(fs))
    if n < 16:
        z = np.zeros(n, dtype=float)
        return {"v_syn": x, "fast_var": z, "syn_var": z, "fast_thr": 1.0, "syn_thr": 0.1}

    med_n = max(3, min(n // 2, int(round(0.0038 * fs_eff))) | 1)
    despiked = median_filter(x, size=med_n, mode="nearest")
    coeffs, lengths = sym4_wavedec(despiked, level=5)
    app3 = sym4_appcoef(coeffs, lengths, scale=3)
    v_syn = interpolate_to_spline(matlab_movmedian(app3, 3), n) if app3.size >= 4 else despiked

    fast_raw = _rolling_std_1d(x - v_syn, max(3, int(round(0.0010 * fs_eff)) | 1))
    fast_var = np.maximum(0.0, fast_raw - float(np.percentile(fast_raw, 10)))
    q_fast = fast_var[fast_var <= float(np.percentile(fast_var, 75))]
    fast_sd = float(np.std(q_fast, ddof=1)) if q_fast.size > 1 else 0.1
    fast_thr = max(4.0 * fast_sd, 0.35)

    syn_raw = _rolling_std_1d(v_syn, max(5, int(round(0.0040 * fs_eff)) | 1))
    syn_var = np.maximum(0.0, syn_raw - float(np.percentile(syn_raw, 10)))
    q_syn = syn_var[syn_var <= float(np.percentile(syn_var, 65))]
    syn_sd = float(np.std(q_syn, ddof=1)) if q_syn.size > 1 else 0.05
    syn_thr = max(3.0 * syn_sd, 0.05)

    return {
        "v_syn": v_syn,
        "fast_var": fast_var,
        "syn_var": syn_var,
        "fast_thr": fast_thr,
        "syn_thr": syn_thr,
    }


def _estimate_ensemble_spike_shoulder_n(oriented: np.ndarray, runs: List[Tuple[int, int]], fs: float) -> Optional[int]:
    """Estimate post-peak spike-to-event shoulder offset via ``sym4`` wavelet onset on cross-spike SD."""
    if len(runs) < 2 or len(oriented) < 16:
        return None
    fs_eff = max(1000.0, float(fs))
    n = len(oriented)
    win_n = max(16, int(round(0.015 * fs_eff)))
    pre_ref_n = max(2, int(round(0.003 * fs_eff)))
    aligned: List[np.ndarray] = []
    c1_offsets: List[int] = []
    for c0, c1 in runs:
        pk_sp = c0 + int(np.argmax(oriented[c0 : min(n, c1 + 1)]))
        if pk_sp + win_n >= n:
            continue
        ref_v = float(oriented[max(0, c0 - pre_ref_n)])
        aligned.append(oriented[pk_sp : pk_sp + win_n] - ref_v)
        c1_offsets.append(max(1, c1 - pk_sp))
    if len(aligned) < 2:
        return None
    mat = np.vstack(aligned)
    min_fast = min(win_n - 2, max(2, int(np.median(c1_offsets)) + max(1, int(round(0.0005 * fs_eff)))))
    ens_std = np.nanstd(mat, axis=0, ddof=1)
    ens_adj = np.maximum(0.0, ens_std - float(np.percentile(ens_std[min_fast:], 10)))
    post_slice = ens_adj[min_fast:]
    if post_slice.size < 4:
        return min_fast
    up = 10
    post_up = interpolate_to_spline(post_slice, post_slice.size * up)
    wav_onset_up = find_onset_with_wavelet(post_up, scale=3, minloc=0, smoothing_win=3 * up)
    wav_rel_n = max(1, int(round(wav_onset_up / float(up))))
    search_hi = max(3, min(post_slice.size, wav_rel_n + 1, int(round(0.005 * fs_eff))))
    min_rel = int(np.argmin(post_slice[:search_hi]))
    return int(np.clip(min_fast + min_rel, max(2, int(round(0.0012 * fs_eff))), int(round(0.008 * fs_eff))))


def _find_auto_spike_bounds(
    oriented: np.ndarray,
    c0: int,
    c1: int,
    fs: float,
    var_profiles: Optional[Dict[str, Any]] = None,
    ensemble_shoulder_n: Optional[int] = None,
) -> Tuple[int, int]:
    """Locate AP takeoff ``s_i`` and spike-to-event shoulder ``e_i`` via dV/dt and full-trace variance."""
    n = len(oriented)
    pk_sp = c0 + int(np.argmax(oriented[c0 : min(n, c1 + 1)]))
    max_pre = max(2, int(round(0.004 * fs)))
    max_post = max(4, int(round(0.015 * fs)))
    fast_var = var_profiles["fast_var"] if var_profiles is not None else None
    syn_var = var_profiles["syn_var"] if var_profiles is not None else None
    fast_thr = float(var_profiles["fast_thr"]) if var_profiles is not None else np.inf

    lo_pre = max(0, c0 - max_pre)
    dv_pre = np.diff(oriented[lo_pre : pk_sp + 1]) * (fs / 1000.0)
    max_up = max(float(np.max(dv_pre)) if dv_pre.size > 0 else 0.0, 1e-6)
    up_thr = min(10.0, max(4.0, 0.028 * max_up)) if max_up < 5000.0 else (0.028 * max_up)
    s_i = lo_pre
    for j in range(c0 - lo_pre, 0, -1):
        idx_cand = lo_pre + j
        var_ok = (
            True
            if (fast_var is None or syn_var is None)
            else (float(fast_var[max(0, idx_cand - 1)]) <= max(fast_thr * 1.5, 1.8 * float(syn_var[idx_cand])))
        )
        if j - 1 < len(dv_pre) and float(dv_pre[j - 1]) <= up_thr and var_ok:
            s_i = max(lo_pre, idx_cand - 1) if float(dv_pre[j - 1]) > 0.55 * up_thr else idx_cand
            break

    hi_post = min(n - 1, c1 + max_post)
    dv_post = np.diff(oriented[pk_sp : hi_post + 1]) * (fs / 1000.0)
    min_down = min(float(np.min(dv_post)) if dv_post.size > 0 else -1.0, -1e-6)
    down_thr = min(4.0, max(1.8, 0.018 * abs(min_down)))
    rel_c1 = max(0, c1 - pk_sp)
    i_repol = min(n - 1, c1 + max(2, int(round(0.0018 * fs))))
    for m in range(rel_c1, len(dv_post)):
        idx_m = min(n - 1, pk_sp + m + 1)
        var_settled = (
            True
            if (fast_var is None or syn_var is None)
            else (float(fast_var[idx_m]) <= max(fast_thr * 2.0, 2.2 * float(syn_var[idx_m])))
        )
        if float(dv_post[m]) >= -down_thr and var_settled:
            i_repol = idx_m
            break

    if ensemble_shoulder_n is not None:
        i_repol = max(i_repol, min(n - 1, pk_sp + min(ensemble_shoulder_n, max(2, int(round(0.0035 * fs))))))

    look_n = max(3, int(round(0.0045 * fs)))
    sh_seg = oriented[i_repol : min(n, i_repol + look_n)]
    e_i = min(n - 1, i_repol + max(1, int(round(0.0003 * fs))))
    if len(sh_seg) >= 4:
        sm = np.convolve(sh_seg, np.ones(3) / 3.0, mode="same") if len(sh_seg) >= 5 else sh_seg
        d_sm = np.diff(sm) * (fs / 1000.0)
        if np.any((d_sm > 0.05) & (d_sm < 8.0)):
            for r_j in range(1, len(sm) - 1):
                if sm[r_j] >= sm[r_j - 1] and sm[r_j] >= sm[r_j + 1] and float(d_sm[r_j - 1]) < 8.0:
                    e_i = min(n - 1, i_repol + r_j)
                    break
    return int(s_i), int(max(s_i + 1, e_i))


def _sanitize_nonfinite_trace(data: np.ndarray) -> Tuple[np.ndarray, Optional[np.ndarray]]:
    """Interpolate ``NaN`` / ``Inf`` samples linearly and return ``(finite_data, nonfinite_mask_or_None)``."""
    if data is None or len(data) == 0:
        return data, None
    arr = np.asarray(data, dtype=float)
    fin = np.isfinite(arr)
    if bool(np.all(fin)):
        return arr, None
    bad = ~fin
    if not bool(np.any(fin)):
        return np.zeros_like(arr), bad
    clean = arr.copy()
    fin_idx = np.flatnonzero(fin)
    clean[bad] = np.interp(np.flatnonzero(bad), fin_idx, arr[fin_idx])
    return clean, bad


def _align_manual_onsets_to_time_origin(
    onsets: np.ndarray,
    time: np.ndarray,
    warnings: Optional[List[str]] = None,
) -> np.ndarray:
    """Shift sweep-relative manual stimulus onsets by ``time[0]`` when ``time`` starts at ``t0 > 0``."""
    if len(time) < 2 or onsets.size == 0:
        return onsets
    t0 = float(time[0])
    if t0 > 1e-4 and 0.0 <= float(onsets[0]) < (t0 - 1e-4):
        shifted = onsets + t0
        if warnings is not None:
            warnings.append(f"Manual stimulus onset(s) offset by sweep start time ({t0:g} s).")
        return shifted
    return onsets


def build_spike_exclusion_mask(
    data: np.ndarray,
    sampling_rate: float,
    spike_cutoff: float = -20.0,
    polarity: str = "positive",
    pre_spike_ms: float = 2.5,
    post_spike_ms: float = 8.0,
    resting_baseline: Optional[float] = None,
    spike_pad_mode: str = "Auto (Derivative Knee)",
) -> Tuple[np.ndarray, int, List[Tuple[int, int]]]:
    """Identify suprathreshold action potentials / escape spikes and build a padded exclusion mask.

    When *spike_pad_mode* contains ``"auto"`` (default ``"Auto (Variance & Derivative Knee)"``),
    each spike's takeoff and post-spike transition onto the synaptic shoulder are determined
    from full-trace multi-scale variance and ``dV/dt`` knees.
    """
    n = len(data) if data is not None else 0
    if n < 2:
        return np.zeros(n, dtype=bool), 0, []
    data, _ = _sanitize_nonfinite_trace(data)
    fs = float(sampling_rate) if (sampling_rate and sampling_rate > 0) else 10000.0
    is_neg = str(polarity).strip().lower() == "negative"
    v_rest = (
        float(resting_baseline)
        if (resting_baseline is not None and np.isfinite(resting_baseline))
        else float(np.percentile(data, 85 if is_neg else 15))
    )
    cutoff = float(spike_cutoff)
    if abs(cutoff) <= 200.0:
        core = (data >= cutoff) if (cutoff > v_rest + 2.0) else ((data - v_rest) >= max(35.0, abs(cutoff)))
    else:
        core = np.abs(data - v_rest) >= abs(cutoff)

    runs = _merge_boolean_runs(core, max(2, int(round(0.0015 * fs))))
    if not runs:
        return np.zeros(n, dtype=bool), 0, []

    use_auto = "manual" not in str(spike_pad_mode or "auto").strip().lower()
    oriented = (-np.asarray(data, dtype=float)) if (abs(cutoff) > 200.0 and is_neg) else np.asarray(data, dtype=float)
    var_prof = compute_trace_variance_profiles(oriented, fs) if use_auto else None
    ens_sh_n = _estimate_ensemble_spike_shoulder_n(oriented, runs, fs) if use_auto else None
    pre_n = max(1, int(round((max(0.0, float(pre_spike_ms)) / 1000.0) * fs)))
    post_n = max(1, int(round((max(0.0, float(post_spike_ms)) / 1000.0) * fs)))
    slope_thr = 3.0 * (1000.0 / fs)
    mask = np.zeros(n, dtype=bool)

    for c0, c1 in runs:
        if use_auto:
            s_i, e_i = _find_auto_spike_bounds(
                oriented, c0, c1, fs, var_profiles=var_prof, ensemble_shoulder_n=ens_sh_n
            )
        else:
            s_i = max(0, c0 - pre_n)
            for j in range(c0, s_i, -1):
                if abs(float(data[j] - data[j - 1])) < slope_thr and abs(float(data[j] - v_rest)) < 0.35 * abs(
                    float(data[c0] - v_rest)
                ):
                    s_i = j
                    break
            e_i = min(n - 1, c1 + post_n)
        mask[s_i : e_i + 1] = True
    merged_eps = _merge_boolean_runs(mask, 1)
    return mask, len(runs), merged_eps


def extract_separated_spikes_summary(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    spike_episodes: Optional[List[Tuple[int, int]]],
    polarity: str = "positive",
    spike_cutoff: float = -20.0,
    stim_onsets_s: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """Extract independent Spike identities (times, peaks, takeoff thresholds, amplitudes, half-widths, cut bounds)."""
    nan = float("nan")
    empty: Dict[str, Any] = {
        "separated_spike_count": 0,
        "_separated_spike_times": None,
        "_separated_spike_peaks": None,
    }
    n = len(data) if data is not None else 0
    if not spike_episodes or n < 3 or len(time) != n:
        return empty

    is_vc_neg = abs(float(spike_cutoff)) > 200.0 and str(polarity).strip().lower() == "negative"
    oriented = (-np.asarray(data, dtype=float)) if is_vc_neg else np.asarray(data, dtype=float)
    stim_arr = (
        np.asarray(stim_onsets_s, dtype=float).ravel() if stim_onsets_s is not None else np.array([], dtype=float)
    )

    sp_times: List[float] = []
    sp_peaks: List[float] = []
    sp_thresh: List[float] = []
    sp_amps: List[float] = []
    sp_hws: List[float] = []
    sp_cuts: List[float] = []
    sp_shoulders: List[float] = []
    sp_st2pk: List[float] = []

    for s_raw, e_raw in spike_episodes:
        s_i = max(0, min(n - 1, int(s_raw)))
        e_i = max(s_i + 1, min(n - 1, int(e_raw)))
        pk_i = s_i + int(np.argmax(oriented[s_i : e_i + 1]))
        t_pk = float(time[pk_i])
        v_pk = float(data[pk_i])
        v_th = float(data[s_i])
        amp_sp = (v_th - v_pk) if is_vc_neg else (v_pk - v_th)

        y_up = oriented[s_i : pk_i + 1] - float(oriented[s_i])
        y_dn = oriented[pk_i : e_i + 1] - float(oriented[s_i])
        half_lvl = 0.5 * max(0.0, float(oriented[pk_i] - oriented[s_i]))
        t_u50 = _interp_upward_crossing(time[s_i : pk_i + 1], y_up, half_lvl) if len(y_up) >= 2 else nan
        t_d50 = _interp_downward_crossing(time[pk_i : e_i + 1], y_dn, half_lvl) if len(y_dn) >= 2 else nan
        hw_ms = (
            max(0.0, (t_d50 - t_u50) * 1000.0)
            if (np.isfinite(t_u50) and np.isfinite(t_d50) and t_d50 >= t_u50)
            else nan
        )

        _, st_lat = _resolve_event_stim_onset(len(sp_times), t_pk, stim_arr, False)
        sp_times.append(t_pk)
        sp_peaks.append(v_pk)
        sp_thresh.append(v_th)
        sp_amps.append(amp_sp)
        sp_hws.append(hw_ms)
        sp_cuts.append(float(time[s_i]))
        sp_shoulders.append(float(time[e_i]))
        sp_st2pk.append(st_lat)

    m_pk, _ = _finite_mean_sd(sp_peaks)
    m_th, _ = _finite_mean_sd(sp_thresh)
    m_am, _ = _finite_mean_sd(sp_amps)
    m_hw, _ = _finite_mean_sd(sp_hws)
    return {
        "separated_spike_count": len(sp_times),
        "mean_spike_peak": m_pk,
        "mean_spike_threshold": m_th,
        "mean_spike_amplitude": m_am,
        "mean_spike_half_width_ms": m_hw,
        "separated_spike_times": sp_times,
        "separated_spike_peaks": sp_peaks,
        "separated_spike_thresholds": sp_thresh,
        "separated_spike_amplitudes": sp_amps,
        "separated_spike_half_widths_ms": sp_hws,
        "separated_spike_cut_starts_s": sp_cuts,
        "separated_spike_shoulder_ends_s": sp_shoulders,
        "separated_spike_stim_to_peak_ms": sp_st2pk,
        "_separated_spike_times": sp_times if sp_times else None,
        "_separated_spike_peaks": sp_peaks if sp_peaks else None,
    }


def interpolate_masked_transients(data: np.ndarray, mask: Optional[np.ndarray]) -> np.ndarray:
    """Linearly bridge masked spike/artifact segments so median/matched filters do not ring."""
    if mask is None or data is None or len(data) < 2 or len(mask) != len(data) or not np.any(mask):
        return data
    out = np.asarray(data, dtype=float).copy()
    n = len(out)
    for s_i, e_i in _merge_boolean_runs(np.asarray(mask, dtype=bool), 1):
        left_v = float(out[s_i - 1]) if s_i > 0 else (float(out[e_i + 1]) if e_i + 1 < n else float(out[s_i]))
        right_v = float(out[e_i + 1]) if e_i + 1 < n else left_v
        out[s_i : e_i + 1] = np.linspace(left_v, right_v, e_i - s_i + 1)
    return out


def _quietest_initial_baseline_with_window(
    data: np.ndarray,
    time: np.ndarray,
    fs: float,
    clean_mask: np.ndarray,
    win_s: float,
    is_neg: bool,
) -> Tuple[float, float, float]:
    """Return ``(resting_voltage, win_start_s, win_end_s)`` from the quietest unmasked recording-start window."""
    n = len(data)
    has_t = len(time) == n and n > 0
    t0 = float(time[0]) if has_t else 0.0
    t_last = float(time[-1]) if has_t else float(max(0, n - 1)) / max(1.0, fs)
    start_span_s = max(win_s, 0.060)
    init_m = (time <= t0 + start_span_s) & clean_mask if has_t else clean_mask[: max(4, int(0.06 * fs))]
    cand_idx = np.flatnonzero(init_m)
    if cand_idx.size < 4:
        cand_idx = np.flatnonzero(clean_mask)
    if cand_idx.size == 0:
        cand_idx = np.arange(n, dtype=int)

    target_s = float(np.clip(win_s, 0.005, 0.030))
    chunk_n = max(4, min(int(cand_idx.size), int(round(target_s * fs))))
    if cand_idx.size >= chunk_n * 2:
        best_v = float(np.median(data[cand_idx[:chunk_n]]))
        best_i0, best_i1 = int(cand_idx[0]), int(cand_idx[chunk_n - 1])
        best_score = np.inf
        step = max(1, chunk_n // 3)
        for i in range(0, int(cand_idx.size) - chunk_n + 1, step):
            sub_idx = cand_idx[i : i + chunk_n]
            if has_t and (float(time[sub_idx[-1]]) - float(time[sub_idx[0]])) > target_s * 2.2:
                continue
            ch = data[sub_idx]
            med = float(np.median(ch))
            score = float(np.var(ch)) + 0.08 * (-med if is_neg else med)
            if score < best_score:
                best_score = score
                best_v = float(np.mean(ch))
                best_i0, best_i1 = int(sub_idx[0]), int(sub_idx[-1])
        w0 = float(time[best_i0]) if has_t else (best_i0 / max(1.0, fs))
        w1 = float(time[best_i1]) if has_t else (best_i1 / max(1.0, fs))
        return best_v, w0, max(w0 + 1e-4, min(t_last, w1))

    v_fb = float(np.percentile(data[cand_idx], 80 if is_neg else 20))
    w0 = float(time[int(cand_idx[0])]) if has_t else 0.0
    w1 = float(time[int(cand_idx[-1])]) if has_t else min(t_last, w0 + target_s)
    return v_fb, w0, max(w0 + 1e-4, w1)


def estimate_trial_resting_baseline_with_window(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    first_stim_s: Optional[float] = None,
    pre_stim_ms: float = 20.0,
    exclusion_mask: Optional[np.ndarray] = None,
    polarity: str = "positive",
    force_recording_start: bool = False,
) -> Tuple[float, float, float]:
    """Return ``(v_rest, win_start_s, win_end_s)`` anchored at recording start or clean pre-Stim-1."""
    if data is None or len(data) == 0:
        return 0.0, 0.0, 0.0
    fs = float(sampling_rate) if (sampling_rate and sampling_rate > 0) else 10000.0
    clean_mask = (
        ~np.asarray(exclusion_mask, dtype=bool)
        if (exclusion_mask is not None and len(exclusion_mask) == len(data))
        else np.ones(len(data), dtype=bool)
    )
    win_s = max(0.002, abs(float(pre_stim_ms)) / 1000.0)
    t0 = float(time[0]) if len(time) > 0 else 0.0
    is_neg = str(polarity).strip().lower() == "negative"
    v_start, ws0, ws1 = _quietest_initial_baseline_with_window(data, time, fs, clean_mask, win_s, is_neg)
    if force_recording_start:
        return v_start, ws0, ws1

    if (
        first_stim_s is not None
        and np.isfinite(first_stim_s)
        and len(time) == len(data)
        and float(first_stim_s) > t0 + 1e-4
    ):
        st0 = float(first_stim_s)
        b0 = max(t0, st0 - win_s)
        pre_spike_hit = bool(np.any((~clean_mask) & (time >= max(t0, st0 - 0.120)) & (time < st0)))
        m = (time >= b0) & (time < st0) & clean_mask
        if not pre_spike_hit and int(np.count_nonzero(m)) >= 2:
            v_pre = float(np.mean(data[m]))
            displaced = (v_start - v_pre) if is_neg else (v_pre - v_start)
            if displaced <= 0.85:
                return v_pre, float(b0), float(st0)

    return v_start, ws0, ws1


def estimate_trial_resting_baseline(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    first_stim_s: Optional[float] = None,
    pre_stim_ms: float = 20.0,
    exclusion_mask: Optional[np.ndarray] = None,
    polarity: str = "positive",
) -> float:
    """Estimate the cell's per-trial resting baseline anchored at recording start or pre-Stim-1."""
    v_rest, _, _ = estimate_trial_resting_baseline_with_window(
        data,
        time,
        sampling_rate,
        first_stim_s=first_stim_s,
        pre_stim_ms=pre_stim_ms,
        exclusion_mask=exclusion_mask,
        polarity=polarity,
    )
    return v_rest


def _fit_tail_component_to_rest(
    data: np.ndarray,
    time: np.ndarray,
    start_idx: int,
    end_idx: int,
    v_rest: float,
    polarity: str,
) -> Optional[Tuple[float, float, float]]:
    """Fit ``V(t) - v_rest = amp_signed * exp(-(t - t0) / tau_s)`` on ``[start_idx, end_idx]``."""
    if end_idx - start_idx < 4 or start_idx < 0 or end_idx >= len(data):
        return None
    is_neg = str(polarity).strip().lower() == "negative"
    y_raw = (v_rest - data[start_idx : end_idx + 1]) if is_neg else (data[start_idx : end_idx + 1] - v_rest)
    dt_s = float(time[start_idx + 1] - time[start_idx]) if end_idx > start_idx else 1e-4
    fs_est = (1.0 / dt_s) if dt_s > 1e-9 else 10000.0
    clean_end_rel = _find_clean_decay_limit(y_raw, 0, len(y_raw) - 1, fs_est, 0.25)
    if clean_end_rel < 4:
        return None
    t_seg = time[start_idx : start_idx + clean_end_rel + 1]
    y_pos = y_raw[: clean_end_rel + 1]
    t_rel_ms = (t_seg - float(t_seg[0])) * 1000.0
    amp0 = float(np.mean(y_pos[: min(3, len(y_pos))]))
    if not np.isfinite(amp0) or amp0 <= 1e-6:
        return None
    tau_ms = _fast_weighted_decay_tau_ms(t_rel_ms, np.maximum(0.0, y_pos), amp0)
    if not np.isfinite(tau_ms) or tau_ms <= 0.2:
        span_ms = max(2.0, float(t_rel_ms[-1]))
        end_y = max(0.0, float(np.mean(y_pos[-min(3, len(y_pos)) :])))
        if end_y <= 1e-6:
            return None
        if end_y < 0.95 * amp0:
            tau_ms = float(np.clip(-span_ms / np.log(end_y / amp0), 1.0, 2000.0))
        else:
            tau_ms = float(np.clip(span_ms * 1.5, 5.0, 500.0))
    signed_amp = -amp0 if is_neg else amp0
    return float(t_seg[0]), float(signed_amp), float(tau_ms) / 1000.0


def _downsample_xy_for_overlay(x: np.ndarray, y: np.ndarray, max_pts: int = 2500) -> Tuple[List[float], List[float]]:
    """Downsample continuous baseline trajectory arrays cleanly for responsive GUI plotting."""
    if len(x) <= max_pts:
        return x.tolist(), y.tolist()
    step = max(1, len(x) // max_pts)
    idx = np.arange(0, len(x), step, dtype=int)
    if idx[-1] != len(x) - 1:
        idx = np.append(idx, len(x) - 1)
    return x[idx].tolist(), y[idx].tolist()


class _AnalyticTailBaselineCurve:
    """Zero-allocation analytical baseline curve ``v_rest + amp * exp(-max(0, t - t0) / tau)``."""

    __slots__ = ("_time", "_v_rest", "_t0", "_amp", "_tau")

    def __init__(self, time: np.ndarray, v_rest: float, t0: float, amp: float, tau: float) -> None:
        self._time = time
        self._v_rest = float(v_rest)
        self._t0 = float(t0)
        self._amp = float(amp)
        self._tau = max(1e-4, float(tau))

    def __len__(self) -> int:
        return len(self._time)

    def __getitem__(self, idx: Any) -> Any:
        t_sub = self._time[idx]
        if isinstance(idx, (int, np.integer)):
            if abs(self._amp) <= 1e-12:
                return self._v_rest
            dt_s = max(0.0, float(t_sub) - self._t0)
            return float(self._v_rest + self._amp * np.exp(-dt_s / self._tau))
        if abs(self._amp) <= 1e-12:
            return np.full(t_sub.shape, self._v_rest, dtype=float)
        dt_s = np.maximum(0.0, t_sub - self._t0)
        return self._v_rest + self._amp * np.exp(-dt_s / self._tau)

    def __array__(self, dtype: Any = None) -> np.ndarray:
        arr = self[:]
        return arr.astype(dtype) if dtype is not None else arr

    def __sub__(self, other: Any) -> np.ndarray:
        return np.asarray(self) - other

    def __rsub__(self, other: Any) -> np.ndarray:
        return other - np.asarray(self)


class _WindowedBaselineCurve:
    """Compact baseline curve storing only the active non-resting window ``[offset : offset + len(values)]``."""

    __slots__ = ("_n_data", "_offset", "_values", "_default")

    def __init__(self, n_data: int, offset: int, values: np.ndarray, default_val: float) -> None:
        self._n_data = int(n_data)
        self._offset = int(offset)
        self._values = values
        self._default = float(default_val)

    def __len__(self) -> int:
        return self._n_data

    def _index_array(self, arr_i: np.ndarray) -> np.ndarray:
        if arr_i.dtype == bool:
            arr_i = np.flatnonzero(arr_i)
        if arr_i.size == 0:
            return np.empty(0, dtype=float)
        norm_i = np.where(arr_i < 0, arr_i + self._n_data, arr_i)
        rel = norm_i - self._offset
        n_win = len(self._values)
        in_win = (rel >= 0) & (rel < n_win)
        if np.all(in_win):
            return self._values[rel]
        out = np.full(norm_i.shape, self._default, dtype=float)
        if np.any(in_win):
            out[in_win] = self._values[rel[in_win]]
        return out

    def __getitem__(self, idx: Any) -> Any:
        n_win = len(self._values)
        if isinstance(idx, (int, np.integer)):
            i = int(idx)
            if i < 0:
                i += self._n_data
            rel = i - self._offset
            if 0 <= rel < n_win:
                return self._values[rel]
            return np.float64(self._default)
        if isinstance(idx, slice):
            start, stop, step = idx.indices(self._n_data)
            if step == 1:
                if stop <= start:
                    return np.empty(0, dtype=float)
                if start >= self._offset and stop <= self._offset + n_win:
                    return self._values[(start - self._offset) : (stop - self._offset)]
                out = np.full(stop - start, self._default, dtype=float)
                ov_lo = max(start, self._offset)
                ov_hi = min(stop, self._offset + n_win)
                if ov_hi > ov_lo:
                    out[(ov_lo - start) : (ov_hi - start)] = self._values[
                        (ov_lo - self._offset) : (ov_hi - self._offset)
                    ]
                return out
            return self._index_array(np.arange(start, stop, step, dtype=int))
        return self._index_array(np.asarray(idx))

    def __array__(self, dtype: Any = None) -> np.ndarray:
        arr = self[:]
        return arr.astype(dtype) if dtype is not None else arr

    def __sub__(self, other: Any) -> np.ndarray:
        return np.asarray(self) - other

    def __rsub__(self, other: Any) -> np.ndarray:
        return other - np.asarray(self)


def _build_extrapolated_baseline_segments(
    data: np.ndarray,
    time: np.ndarray,
    fs: float,
    pks: np.ndarray,
    v_rest: float,
    is_neg: bool,
    ev_curves: Sequence[Any],
    event_sp_overlap: Dict[int, Tuple[int, int]],
    exclusion_mask: Optional[np.ndarray],
) -> Tuple[List[List[float]], List[List[float]]]:
    """Build clean non-jumping extrapolated baseline display curves (resting floor + summating decay tails)."""
    n_data = len(time)
    seg_bx: List[List[float]] = [[float(time[0]), float(time[-1])]]
    seg_by: List[List[float]] = [[float(v_rest), float(v_rest)]]
    max_pre_n = max(4, int(round(0.025 * max(1000.0, fs))))
    max_post_n = max(10, int(round(0.400 * max(1000.0, fs))))
    excl = (
        np.asarray(exclusion_mask, dtype=bool)
        if (exclusion_mask is not None and len(exclusion_mask) == n_data)
        else None
    )

    for k, pk in enumerate(pks):
        pk_i = int(pk)
        ref_c = ev_curves[k]
        res_mag = abs(float(ref_c[pk_i]) - v_rest)
        if res_mag <= 0.12:
            continue
        anchor_i = max(0, event_sp_overlap[k][0] - 1) if k in event_sp_overlap else pk_i
        lo_i = max(0, anchor_i - max_pre_n)
        if k > 0:
            prev_end = event_sp_overlap[k - 1][1] + 1 if (k - 1) in event_sp_overlap else (int(pks[k - 1]) + 1)
            lo_i = max(lo_i, min(anchor_i, prev_end))
        if excl is not None and lo_i < anchor_i:
            hits = np.flatnonzero(excl[lo_i:anchor_i])
            if hits.size > 0:
                lo_i = min(anchor_i, lo_i + int(hits[-1]) + 1)
        ref_pre = ref_c[lo_i : anchor_i + 1]
        data_pre = data[lo_i : anchor_i + 1]
        y_ev_pre = (ref_pre - data_pre) if is_neg else (data_pre - ref_pre)
        on_rel, _ = _find_event_onset(
            y_ev_pre, time[lo_i : anchor_i + 1], anchor_i - lo_i, 0, max(float(y_ev_pre[-1]), 0.1)
        )
        on_i = lo_i + on_rel

        hi_cap = min(n_data - 1, pk_i + max_post_n)
        ref_post = ref_c[on_i : hi_cap + 1]
        tail_dev = np.abs(ref_post - v_rest)
        settled = np.flatnonzero(tail_dev <= max(0.02 * res_mag, 0.05))
        hi_i = min(hi_cap, on_i + int(settled[0])) if settled.size > 0 else hi_cap
        if hi_i > on_i:
            tx, ty = _downsample_xy_for_overlay(time[on_i : hi_i + 1], ref_post[: hi_i - on_i + 1], max_pts=350)
            seg_bx.append(tx)
            seg_by.append(ty)
    return seg_bx, seg_by


def _build_event_spike_overlap_map(
    pks: np.ndarray,
    sp_eps: List[Tuple[int, int]],
    reconstructed_map: Optional[Dict[int, Dict[str, Any]]],
    pre_guard_n: int,
) -> Tuple[Dict[int, Tuple[int, int]], set]:
    """Map event index ``k`` to its overlapping ``(s_i, e_i)`` spike episode."""
    n_ev = len(pks)
    event_sp_overlap: Dict[int, Tuple[int, int]] = {}
    claimed_sp: set = set()
    for k, rec in (reconstructed_map or {}).items():
        sp_ep = rec.get("_spike_ep")
        if isinstance(sp_ep, tuple) and len(sp_ep) == 2 and 0 <= int(k) < n_ev:
            s_r, e_r = int(sp_ep[0]), int(sp_ep[1])
            event_sp_overlap[int(k)] = (s_r, e_r)
            for ep_idx, (s_i, e_i) in enumerate(sp_eps):
                if int(s_i) == s_r and int(e_i) == e_r:
                    claimed_sp.add(ep_idx)
                    break
    for k, pk in enumerate(pks):
        if k in event_sp_overlap:
            continue
        pk_i = int(pk)
        for ep_idx, (s_i, e_i) in enumerate(sp_eps):
            if ep_idx not in claimed_sp and (s_i - pre_guard_n) <= pk_i <= (e_i + pre_guard_n):
                event_sp_overlap[k] = (int(s_i), int(e_i))
                claimed_sp.add(ep_idx)
                break
    return event_sp_overlap, claimed_sp


def _unmasked_pre_stim_mean(
    data: np.ndarray,
    time: np.ndarray,
    st_s: float,
    bl_s: float,
    excl: Optional[np.ndarray],
    fs: float,
    v_rest: float,
) -> Tuple[float, float, bool]:
    """Compute spike-safe pre-stimulus baseline mean over ``[st_s - bl_s, st_s)``."""
    n_data = len(data)
    i0 = max(0, int(np.searchsorted(time, max(float(time[0]), st_s - bl_s), side="left")))
    i1 = max(i0 + 1, min(n_data, int(np.searchsorted(time, st_s, side="left"))))
    seg = data[i0:i1]
    if excl is None:
        return (float(np.mean(seg)) if seg.size > 0 else v_rest), float(time[i0]), (seg.size > 0)

    clean_m = ~excl[i0:i1]
    if int(np.count_nonzero(clean_m)) >= 2:
        return float(np.mean(seg[clean_m])), float(time[i0]), True

    cur = i0
    while cur > 0 and bool(excl[cur - 1]):
        cur -= 1
    w_n = max(2, int(round(bl_s * max(1000.0, fs))))
    p0 = max(0, cur - w_n)
    if cur > p0:
        pre_clean = data[p0:cur][~excl[p0:cur]]
        if pre_clean.size > 0:
            return float(np.mean(pre_clean)), float(time[p0]), False
    return v_rest, float(time[i0]), False


def _locate_unmasked_event_foot(
    data: np.ndarray,
    oriented_sm: np.ndarray,
    var_prof: Dict[str, Any],
    anchor_i: int,
    lo_i: int,
    excl: Optional[np.ndarray],
    fs: float,
    noise_rms: float,
) -> Tuple[float, int]:
    """Locate the unmasked pre-event takeoff foot using variance onset and local trough."""
    cl_lo, _ = _clamp_bounds_against_mask(anchor_i, lo_i, anchor_i, excl)
    if anchor_i <= cl_lo:
        return float(data[anchor_i]), anchor_i

    pk_v = float(oriented_sm[anchor_i])
    min_v = pk_v
    min_i = anchor_i
    syn_var = var_prof["syn_var"]
    syn_thr = float(var_prof["syn_thr"])

    for i in range(anchor_i - 1, cl_lo - 1, -1):
        vi = float(oriented_sm[i])
        span_now = max(0.5, pk_v - min_v)
        rebound_gate = max(0.35, 3.0 * noise_rms, 0.16 * span_now)
        if vi < min_v:
            min_v = vi
            min_i = i
        elif (vi - min_v) > rebound_gate:
            break
        elif (
            (pk_v - min_v) >= max(0.5, 3.0 * noise_rms)
            and (vi - min_v) <= max(0.15, 1.2 * noise_rms)
            and float(syn_var[i]) <= syn_thr
        ):
            min_i = i
            min_v = min(min_v, vi)
            break

    foot_n = max(2, int(round(0.002 * max(1000.0, fs))))
    cand_idx = np.arange(max(cl_lo, min_i - foot_n), min_i + 1, dtype=int)
    if excl is not None and cand_idx.size > 0:
        cand_idx = cand_idx[~excl[cand_idx]]
    if cand_idx.size > 0:
        near_m = (oriented_sm[cand_idx] - min_v) <= max(0.25, 2.0 * noise_rms)
        use_idx = cand_idx[near_m] if np.any(near_m) else np.array([min_i], dtype=int)
        return float(np.mean(data[use_idx])), int(min_i)
    return float(data[min_i]), int(min_i)


def _compute_clean_individual_baselines(
    data: np.ndarray,
    time: np.ndarray,
    fs: float,
    pks: np.ndarray,
    polarity: str,
    stim_arr: np.ndarray,
    paired_stim: bool,
    pre_stim_ms: float,
    v_rest: float,
    sp_eps: List[Tuple[int, int]],
    excl: Optional[np.ndarray],
    reconstructed_map: Optional[Dict[int, Dict[str, Any]]],
) -> Tuple[np.ndarray, List[List[float]], List[List[float]], np.ndarray]:
    """Compute spike-safe per-event individual baselines and continuous piecewise baseline trace."""
    n_data = len(data)
    n_ev = len(pks)
    bl_s = max(1e-4, abs(float(pre_stim_ms)) / 1000.0)
    full_bl_trace = np.full(n_data, v_rest, dtype=float)
    if n_ev == 0:
        return np.array([], dtype=float), [], [], full_bl_trace, []

    if stim_arr.size == 0 and not sp_eps and excl is None and not reconstructed_map:
        eff_pre_ms = 2.0 if abs(abs(float(pre_stim_ms)) - 5.0) <= 1e-6 else max(0.5, abs(float(pre_stim_ms)))
        indiv_bl = compute_local_pre_event_baseline(
            data, pks, fs, pre_event_window_ms=eff_pre_ms, polarity=polarity, baseline_method="local_extrema"
        )
        pad_s = min(0.005, bl_s)
        seg_bx: List[List[float]] = []
        seg_by: List[List[float]] = []
        calc_wins: List[List[float]] = []
        for k, pk in enumerate(pks):
            tpk = float(time[pk])
            w0 = max(float(time[0]), tpk - eff_pre_ms / 1000.0)
            calc_wins.append([w0, tpk])
            seg_bx.append([max(float(time[0]), tpk - pad_s), min(float(time[-1]), tpk + pad_s)])
            seg_by.append([float(indiv_bl[k]), float(indiv_bl[k])])
        return indiv_bl, seg_bx, seg_by, full_bl_trace, calc_wins

    is_neg = str(polarity).strip().lower() == "negative"
    pre_guard_n = max(2, int(round(0.003 * max(1000.0, fs))))
    event_sp_overlap, _ = _build_event_spike_overlap_map(pks, sp_eps, reconstructed_map, pre_guard_n)
    clean_src = data[~excl] if (excl is not None and np.any(~excl)) else data
    noise_rms, _ = find_quiescent_baseline_rms(clean_src, fs)

    oriented = (-np.asarray(data, dtype=float)) if is_neg else np.asarray(data, dtype=float)
    k_sm = max(1, min(15, int(round(0.0006 * max(1000.0, fs)))))
    oriented_sm = _edge_padded_smooth(interpolate_masked_transients(oriented, excl), k_sm)
    var_prof = compute_trace_variance_profiles(oriented_sm, fs)

    indiv_bl = np.empty(n_ev, dtype=float)
    seg_bx = []
    seg_by = []
    calc_wins = []
    max_look_n = max(6, int(round(0.045 * max(1000.0, fs))))

    for k, pk in enumerate(pks):
        pk_i = int(pk)
        anchor_i = max(0, event_sp_overlap[k][0] - 1) if k in event_sp_overlap else pk_i
        lo_i = max(0, anchor_i - max_look_n)
        if k > 0:
            prev_lim = (event_sp_overlap[k - 1][1] + 1) if (k - 1) in event_sp_overlap else (int(pks[k - 1]) + 1)
            lo_i = max(lo_i, min(anchor_i, prev_lim))

        bl_foot, foot_i = _locate_unmasked_event_foot(data, oriented_sm, var_prof, anchor_i, lo_i, excl, fs, noise_rms)
        t_foot = float(time[foot_i])
        chosen_bl = bl_foot
        x0 = max(float(time[0]), t_foot - min(0.004, bl_s))

        if stim_arr.size > 0:
            st_s, _ = _resolve_event_stim_onset(k, float(time[pk_i]), stim_arr, paired_stim)
            if np.isfinite(st_s) and st_s > float(time[0]) + 1e-5:
                bl_st, st_t0, clean_win = _unmasked_pre_stim_mean(data, time, st_s, bl_s, excl, fs, v_rest)
                chk_v = float(data[anchor_i]) if k in event_sp_overlap else float(data[pk_i])
                amp_st = (bl_st - chk_v) if is_neg else (chk_v - bl_st)
                drift_above = (bl_foot - bl_st) if is_neg else (bl_st - bl_foot)
                stim_locked = clean_win and (st_s - 0.0015 <= t_foot <= st_s + 0.015)
                if stim_locked and amp_st > max(0.25, 2.0 * noise_rms) and drift_above <= max(0.35, 2.5 * noise_rms):
                    chosen_bl = bl_st
                    x0 = st_t0

        indiv_bl[k] = chosen_bl
        w_end = float(time[foot_i]) if chosen_bl == bl_foot else min(float(time[-1]), x0 + bl_s)
        if w_end <= x0 + 1e-5:
            w_end = min(float(time[-1]), x0 + max(0.002, min(0.005, bl_s)))
        calc_wins.append([float(x0), float(w_end)])
        seg_bx.append([x0, float(time[min(n_data - 1, pk_i)])])
        seg_by.append([chosen_bl, chosen_bl])
        hi_fill = int(pks[k + 1]) if (k + 1 < n_ev) else min(n_data, pk_i + max_look_n * 2)
        full_bl_trace[foot_i : max(foot_i + 1, hi_fill)] = chosen_bl

    return indiv_bl, seg_bx, seg_by, full_bl_trace, calc_wins


def compute_baseline_curves_for_events(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    peak_indices: np.ndarray,
    polarity: str = "negative",
    baseline_mode: str = "Individual (Pre-Event)",
    stim_onsets_s: Optional[np.ndarray] = None,
    paired_stim: bool = False,
    pre_stim_ms: float = 5.0,
    spike_episodes: Optional[List[Tuple[int, int]]] = None,
    exclusion_mask: Optional[np.ndarray] = None,
    reconstructed_map: Optional[Dict[int, Dict[str, Any]]] = None,
    first_stim_s: Optional[float] = None,
) -> Dict[str, Any]:
    """Build per-event reference baselines and display baseline overlay for the chosen *baseline_mode*.

    Modes:

    - ``"Extrapolated Decay"``: Anchors resting baseline at recording start / pre-Stim-1 and
      extrapolates fitted exponential decay tails of prior events AND post-spike tails smoothly
      underneath subsequent events and across masked spike intervals.
    - ``"Per-Trial (Recording Start)"``: Constant resting baseline across the entire trial.
    - ``"Individual (Pre-Event)"``: Independent spike-safe pre-stimulus or pre-event foot baseline.
    """
    n_data = len(data) if data is not None else 0
    pks = np.asarray(peak_indices if peak_indices is not None else [], dtype=int)
    n_ev = len(pks)
    fs = float(sampling_rate) if (sampling_rate and sampling_rate > 0) else 10000.0
    stim_arr = (
        np.asarray(stim_onsets_s, dtype=float).ravel() if stim_onsets_s is not None else np.array([], dtype=float)
    )
    first_st = (
        float(first_stim_s)
        if (first_stim_s is not None and np.isfinite(first_stim_s))
        else (float(stim_arr[0]) if stim_arr.size > 0 else None)
    )
    excl = (
        np.asarray(exclusion_mask, dtype=bool)
        if (exclusion_mask is not None and len(exclusion_mask) == n_data)
        else None
    )
    mode_low = str(baseline_mode or "Individual (Pre-Event)").strip().lower()
    is_pertrial = "per-trial" in mode_low or "recording start" in mode_low or "per_trial" in mode_low
    v_rest, bl_w0, bl_w1 = estimate_trial_resting_baseline_with_window(
        data,
        time,
        fs,
        first_stim_s=first_st,
        pre_stim_ms=max(5.0, abs(float(pre_stim_ms))),
        exclusion_mask=excl,
        polarity=polarity,
        force_recording_start=is_pertrial,
    )
    if n_data < 2:
        return {
            "resting_baseline": v_rest,
            "local_baselines": np.array([]),
            "baseline_curves": None,
            "continuous_baseline": np.array([], dtype=float),
            "_baseline_curve_x": None,
            "_baseline_curve_y": None,
            "_baseline_calc_windows": None,
        }

    anchor_win = [[float(bl_w0), float(bl_w1)]] if bl_w1 > bl_w0 else None
    if is_pertrial:
        flat_curve: Any = _AnalyticTailBaselineCurve(time, v_rest, 0.0, 0.0, 0.050)
        cont_flat = np.full(n_data, v_rest, dtype=float)
        bx, by = _downsample_xy_for_overlay(time, cont_flat)
        return {
            "resting_baseline": v_rest,
            "local_baselines": np.full(n_ev, v_rest, dtype=float),
            "baseline_curves": [flat_curve for _ in range(n_ev)],
            "continuous_baseline": cont_flat,
            "_baseline_curve_x": bx,
            "_baseline_curve_y": by,
            "_baseline_calc_windows": anchor_win,
        }

    sp_eps = list(spike_episodes or [])
    if "extrap" in mode_low:
        is_neg = str(polarity).strip().lower() == "negative"
        pre_guard_n = max(2, int(round(0.003 * fs)))
        event_sp_overlap, claimed_sp = _build_event_spike_overlap_map(pks, sp_eps, reconstructed_map, pre_guard_n)

        anchors: List[Tuple[int, str, int]] = [(int(pk), "event", k) for k, pk in enumerate(pks)]
        for ep_idx, (s_i, e_i) in enumerate(sp_eps):
            if ep_idx not in claimed_sp:
                anchors.append((int(e_i), "spike", int(s_i)))
        anchors.sort(key=lambda item: item[0])

        default_curve: Any = _AnalyticTailBaselineCurve(time, v_rest, 0.0, 0.0, 0.050)
        ev_curves: List[Any] = [default_curve for _ in range(n_ev)]
        ev_scalars = np.full(n_ev, v_rest, dtype=float)
        cont_bl = np.full(n_data, v_rest, dtype=float)
        active_t0, active_amp, active_tau = 0.0, 0.0, 0.050
        seg_start = 0

        for a_pos, (idx_pt, kind, aux_i) in enumerate(anchors):
            prior_curve = _AnalyticTailBaselineCurve(time, v_rest, active_t0, active_amp, active_tau)
            seg_end = min(n_data, idx_pt + 1)
            if seg_end > seg_start:
                cont_bl[seg_start:seg_end] = prior_curve[seg_start:seg_end]
            seg_start = seg_end
            tail_start = idx_pt
            prior_at_pt = float(prior_curve[idx_pt])
            if kind == "event":
                ev_curves[aux_i] = prior_curve
                ev_scalars[aux_i] = prior_at_pt
                if aux_i in event_sp_overlap:
                    _, ov_e = event_sp_overlap[aux_i]
                    tail_start = min(n_data - 1, ov_e + 1)

            next_start = n_data - 1
            if a_pos + 1 < len(anchors):
                nxt_idx, nxt_kind, nxt_aux = anchors[a_pos + 1]
                if nxt_kind == "spike":
                    next_start = max(tail_start + 1, nxt_aux)
                elif nxt_aux in event_sp_overlap:
                    next_start = max(tail_start + 1, event_sp_overlap[nxt_aux][0] - pre_guard_n)
                else:
                    next_start = max(tail_start + 1, nxt_idx - pre_guard_n)

            tail = None
            if kind == "event" and reconstructed_map and aux_i in reconstructed_map:
                rec = reconstructed_map[aux_i]
                amp_rec = float(rec.get("amplitude", 0.0))
                td_s = max(1e-3, float(rec.get("tau_decay_ms", 20.0)) / 1000.0)
                signed_rec = (-amp_rec if is_neg else amp_rec) + (prior_at_pt - v_rest)
                tail = (float(rec.get("peak_time_s", time[idx_pt])), float(signed_rec), td_s)
            if tail is None:
                tail = _fit_tail_component_to_rest(
                    data, time, tail_start, min(n_data - 1, next_start), v_rest, polarity
                )
            if tail is not None:
                active_t0, active_amp, active_tau = tail

        if seg_start < n_data:
            final_curve = _AnalyticTailBaselineCurve(time, v_rest, active_t0, active_amp, active_tau)
            cont_bl[seg_start:] = final_curve[seg_start:]

        seg_bx, seg_by = _build_extrapolated_baseline_segments(
            data, time, fs, pks, v_rest, is_neg, ev_curves, event_sp_overlap, excl
        )
        return {
            "resting_baseline": v_rest,
            "local_baselines": ev_scalars,
            "baseline_curves": ev_curves,
            "continuous_baseline": cont_bl,
            "_baseline_curve_x": seg_bx,
            "_baseline_curve_y": seg_by,
            "_baseline_calc_windows": anchor_win,
            "_is_extrapolated": True,
            "_spike_episodes": sp_eps,
        }

    indiv_bl, seg_bx, seg_by, cont_bl, indiv_wins = _compute_clean_individual_baselines(
        data, time, fs, pks, polarity, stim_arr, paired_stim, pre_stim_ms, v_rest, sp_eps, excl, reconstructed_map
    )
    return {
        "resting_baseline": v_rest,
        "local_baselines": indiv_bl,
        "baseline_curves": None,
        "continuous_baseline": cont_bl,
        "_baseline_curve_x": seg_bx if seg_bx else None,
        "_baseline_curve_y": seg_by if seg_by else None,
        "_baseline_calc_windows": indiv_wins[:40] if indiv_wins else anchor_win,
    }


def _interp_upward_crossing(t_seg: np.ndarray, y_seg: np.ndarray, level: float) -> float:
    """Sub-sample timestamp where rising *y_seg* last crosses *level* walking backward from peak."""
    for j in range(len(y_seg) - 1, 0, -1):
        y0, y1 = float(y_seg[j - 1]), float(y_seg[j])
        if y0 <= level <= y1:
            denom = y1 - y0
            frac = ((level - y0) / denom) if denom > 1e-12 else 0.0
            return float(t_seg[j - 1] + np.clip(frac, 0.0, 1.0) * (t_seg[j] - t_seg[j - 1]))
    return float("nan")


def _interp_downward_crossing(t_seg: np.ndarray, y_seg: np.ndarray, level: float) -> float:
    """Sub-sample timestamp where decaying *y_seg* first crosses *level* walking forward from peak."""
    for j in range(len(y_seg) - 1):
        y0, y1 = float(y_seg[j]), float(y_seg[j + 1])
        if y0 >= level >= y1:
            denom = y0 - y1
            frac = ((y0 - level) / denom) if denom > 1e-12 else 0.0
            return float(t_seg[j] + np.clip(frac, 0.0, 1.0) * (t_seg[j + 1] - t_seg[j]))
    return float("nan")


def _estimate_tau_rise_ms(
    t_rise: np.ndarray,
    y_rise: np.ndarray,
    y_foot: float,
    span: float,
    rise_10_90_ms: float,
    use_curve_fit: bool = True,
) -> float:
    """Estimate rising exponential time constant (ms), with exact ln(9) analytical fallback."""
    ln9 = float(np.log(9.0))
    fallback = (rise_10_90_ms / ln9) if (np.isfinite(rise_10_90_ms) and rise_10_90_ms > 0.0) else float("nan")
    if not use_curve_fit or len(t_rise) < 5 or span <= 1e-12:
        return fallback

    t_ms = (t_rise - t_rise[0]) * 1000.0
    if t_ms[-1] <= 0.0:
        return fallback

    def _rise_exp(tm: np.ndarray, amp_r: float, tau_r: float) -> np.ndarray:
        return y_foot + amp_r * (1.0 - np.exp(-tm / tau_r))

    p0_tau = fallback if (np.isfinite(fallback) and fallback > 0.01) else max(0.05, float(t_ms[-1]) * 0.4)
    upper_tau = max(50.0, float(t_ms[-1]) * 10.0)
    try:
        popt, _ = curve_fit(
            _rise_exp,
            t_ms,
            y_rise,
            p0=[span, min(p0_tau, upper_tau * 0.5)],
            bounds=([0.0, 0.005], [span * 5.0, upper_tau]),
            maxfev=600,
        )
        tau_fit = float(popt[1])
        if np.isfinite(tau_fit) and 0.005 < tau_fit < upper_tau * 0.98:
            return tau_fit
    except (RuntimeError, ValueError, TypeError):
        pass
    return fallback


def _interp_zero_crossing_at(y: np.ndarray, time: np.ndarray, idx: int) -> float:
    """Linearly interpolate sub-sample zero-crossing timestamp between ``idx`` (<= 0) and ``idx + 1``."""
    if idx + 1 >= len(y):
        return float(time[idx])
    yi = float(y[idx])
    y_next = float(y[idx + 1])
    denom = y_next - yi
    frac = (-yi / denom) if denom > 1e-12 else 0.0
    return float(time[idx] + np.clip(frac, 0.0, 1.0) * (time[idx + 1] - time[idx]))


def _refine_takeoff_knee(
    y: np.ndarray,
    time: np.ndarray,
    domain_lo: int,
    pk: int,
    t_zero_cand: Optional[float],
) -> Tuple[int, float]:
    """Prevent onset crawling across flat pre-event drift plateaus by anchoring to the active rise knee."""
    seg = y[domain_lo : pk + 1]
    s_seg = _edge_padded_smooth(seg, 3)
    y_base = max(0.0, float(np.min(s_seg)))
    span_eff = float(s_seg[-1]) - y_base
    if span_eff <= 1e-6:
        return domain_lo, (t_zero_cand if t_zero_cand is not None else float(time[domain_lo]))

    below_10 = np.flatnonzero(s_seg[:-1] <= y_base + 0.10 * span_eff)
    below_80 = np.flatnonzero(s_seg[:-1] <= y_base + 0.80 * span_eff)
    r10 = int(below_10[-1]) if below_10.size > 0 else 0
    r80 = int(below_80[-1]) if below_80.size > 0 else max(1, len(s_seg) - 2)
    r80 = max(r10 + 1, min(len(s_seg) - 1, r80))

    t_r10 = float(time[domain_lo + r10])
    t_r80 = float(time[domain_lo + r80])
    dt_10_80 = max(0.0012, t_r80 - t_r10, float(time[pk]) - t_r80)
    max_foot_s = max(0.0040, 1.45 * dt_10_80)
    slope_thr = 0.055 * ((0.70 * span_eff) / max(1e-5, dt_10_80))

    for j in range(r10, -1, -1):
        abs_j = domain_lo + j
        if float(y[abs_j]) <= 0.0:
            return abs_j, _interp_zero_crossing_at(y, time, abs_j)
        if (t_r10 - float(time[abs_j])) > max_foot_s:
            return abs_j, float(time[abs_j])
        hi_j = min(len(s_seg) - 1, j + max(1, min(4, r10 - j + 1)))
        dt_loc = max(1e-6, float(time[domain_lo + hi_j] - time[abs_j]))
        loc_slope = (float(s_seg[hi_j]) - float(s_seg[j])) / dt_loc
        if j < r10 and float(s_seg[j]) <= y_base + 0.03 * span_eff and loc_slope <= slope_thr:
            return abs_j, float(time[abs_j])

    return domain_lo, (t_zero_cand if t_zero_cand is not None else float(time[domain_lo]))


def _find_event_onset(y: np.ndarray, time: np.ndarray, pk: int, lo_bound: int, amp: float) -> Tuple[int, float]:
    """Locate event foot sample index and sub-sample onset timestamp walking backward from *pk*."""
    if pk <= lo_bound:
        return pk, float(time[pk])
    min_y = float(amp)
    min_idx = pk
    rebound_guard = 0.15 * max(float(amp), 1e-9)
    zero_idx: Optional[int] = None
    t_zero: Optional[float] = None
    for i in range(pk - 1, lo_bound - 1, -1):
        yi = float(y[i])
        if yi <= 0.0:
            zero_idx = i
            t_zero = _interp_zero_crossing_at(y, time, i)
            break
        if yi < min_y:
            min_y = yi
            min_idx = i
        elif (yi - min_y) > rebound_guard:
            break

    domain_lo = zero_idx if zero_idx is not None else min_idx
    if pk - domain_lo < 6:
        return domain_lo, (t_zero if t_zero is not None else float(time[domain_lo]))
    return _refine_takeoff_knee(y, time, domain_lo, pk, t_zero)


def _find_event_decay_end(y: np.ndarray, pk: int, hi_bound: int, sample_rate: float) -> int:
    """Locate decay termination index at baseline return or onset of a subsequent summating event."""
    if hi_bound <= pk:
        return pk
    seg = y[pk : hi_bound + 1]
    returned = np.flatnonzero(seg <= 0.0)
    ret_off = int(returned[0]) if returned.size > 0 else (len(seg) - 1)
    if ret_off > 4:
        dy = np.diff(seg[: ret_off + 1])
        n_noise = max(2, len(dy) // 4)
        noise_std = float(np.std(dy[:n_noise]))
        if noise_std > 0.0:
            min_pts = max(1, int(0.001 * sample_rate))
            cands = np.flatnonzero(dy > 3.0 * noise_std)
            cands = cands[cands >= min_pts]
            if cands.size > 0:
                ret_off = min(ret_off, int(cands[0]))
    return min(hi_bound, pk + max(1, ret_off))


def _fast_weighted_decay_tau_ms(t_dec_ms: np.ndarray, y_dec: np.ndarray, amp: float) -> float:
    """Closed-form y^2-weighted log-linear decay time constant estimate (ms)."""
    if len(t_dec_ms) < 3 or amp <= 1e-12:
        return float("nan")
    mask = y_dec > max(1e-9, 0.08 * amp)
    if int(np.count_nonzero(mask)) < 3:
        return float("nan")
    tm = t_dec_ms[mask]
    yv = y_dec[mask]
    w = yv * yv
    w_sum = float(np.sum(w))
    if w_sum <= 1e-18:
        return float("nan")
    ln_y = np.log(yv)
    t_bar = float(np.sum(w * tm) / w_sum)
    y_bar = float(np.sum(w * ln_y) / w_sum)
    var_t = float(np.sum(w * (tm - t_bar) ** 2))
    if var_t <= 1e-18:
        return float("nan")
    slope = float(np.sum(w * (tm - t_bar) * (ln_y - y_bar)) / var_t)
    if slope >= -1e-9:
        return float("nan")
    tau_est = -1.0 / slope
    return float(tau_est) if (np.isfinite(tau_est) and 0.01 <= tau_est <= 5000.0) else float("nan")


def _resolve_event_stim_onset(
    k: int,
    peak_time_s: float,
    stim_arr: np.ndarray,
    paired_stim: bool,
) -> Tuple[float, float]:
    """Match event *k* to its trigger timestamp and return ``(stim_onset_s, stim_to_peak_ms)``."""
    nan = float("nan")
    if stim_arr.size == 0:
        return nan, nan
    if paired_stim and k < stim_arr.size:
        st = float(stim_arr[k])
    else:
        preceding = stim_arr[stim_arr <= peak_time_s + 1e-9]
        st = float(preceding[-1]) if preceding.size > 0 else nan
    if np.isfinite(st) and peak_time_s >= st - 1e-9:
        return st, max(0.0, (peak_time_s - st) * 1000.0)
    return nan, nan


def _finite_median_iqr(values: Sequence[float]) -> Tuple[float, float]:
    """Return ``(median, iqr)`` across finite elements of *values*, or ``(nan, nan)`` when empty."""
    arr = np.asarray(values, dtype=float)
    fin = arr[np.isfinite(arr)]
    if fin.size == 0:
        return float("nan"), float("nan")
    q25, q50, q75 = np.percentile(fin, [25.0, 50.0, 75.0])
    return float(q50), float(q75 - q25)


def _compute_skewed_event_distribution_stats(
    amplitudes: Sequence[float],
    event_times_s: Sequence[float],
) -> Dict[str, float]:
    """Compute median and IQR metrics for skewed synaptic event amplitudes and inter-event intervals."""
    med_amp, iqr_amp = _finite_median_iqr(amplitudes)
    t_arr = np.asarray(event_times_s, dtype=float)
    t_fin = np.sort(t_arr[np.isfinite(t_arr)])
    if t_fin.size >= 2:
        iei_ms = np.diff(t_fin) * 1000.0
        med_iei, iqr_iei = _finite_median_iqr(iei_ms)
    else:
        med_iei, iqr_iei = float("nan"), float("nan")
    return {
        "median_amplitude": med_amp,
        "amplitude_iqr": iqr_amp,
        "median_iei_ms": med_iei,
        "iei_iqr_ms": iqr_iei,
    }


def _finite_mean_sd(values: List[float]) -> Tuple[float, float]:
    """Return ``(mean, sd)`` across finite elements of *values*, or ``(nan, nan)`` when empty."""
    arr = np.asarray(values, dtype=float)
    fin = arr[np.isfinite(arr)]
    if fin.size == 0:
        return float("nan"), float("nan")
    return float(np.mean(fin)), float(np.std(fin))


def _edge_padded_smooth(arr: np.ndarray, k_sm: int) -> np.ndarray:
    """Boxcar-smooth 1-D *arr* with edge-value padding so boundaries never dip toward zero."""
    if k_sm <= 1 or len(arr) <= k_sm:
        return arr
    pad_l = k_sm // 2
    pad_r = k_sm - 1 - pad_l
    padded = np.pad(arr, (pad_l, pad_r), mode="edge")
    return np.convolve(padded, np.ones(k_sm, dtype=float) / float(k_sm), mode="valid")


def _find_clean_decay_limit(y_pos: np.ndarray, start_idx: int, hard_hi: int, fs: float, noise_rms: float) -> int:
    """Follow *y_pos* decay until baseline return or the local trough preceding the next rising EPSP."""
    if hard_hi <= start_idx + 2:
        return max(start_idx, hard_hi)
    seg = y_pos[start_idx : hard_hi + 1]
    k_sm = max(1, min(17, int(round(0.0008 * max(1000.0, fs)))))
    s_y = _edge_padded_smooth(seg, k_sm)
    rebound_gate = max(4.0 * (noise_rms / np.sqrt(float(k_sm))), 0.35)
    min_skip = max(2, int(round(0.0012 * max(1000.0, fs))))

    n_sy = len(s_y)
    cum_min = np.minimum.accumulate(s_y)
    zero_hits = np.flatnonzero(s_y[2:] <= 0.0)
    j_zero = (int(zero_hits[0]) + 2) if zero_hits.size > 0 else n_sy
    reb_hits = (
        np.flatnonzero((s_y[min_skip:] - cum_min[min_skip:]) > rebound_gate)
        if n_sy > min_skip
        else np.empty(0, dtype=int)
    )
    j_reb = (int(reb_hits[0]) + min_skip) if reb_hits.size > 0 else n_sy
    if j_zero <= j_reb and j_zero < n_sy:
        return start_idx + j_zero
    if j_reb < n_sy:
        run_min_rel = int(np.argmin(s_y[: j_reb + 1]))
        return start_idx + max(1, run_min_rel)
    return hard_hi


def _biexp_unit_curve(dt_ms: np.ndarray, tau_r_ms: float, tau_d_ms: float) -> Tuple[np.ndarray, float, float]:
    """Return ``(unit_peak_waveform, peak_norm_factor, t_peak_rel_ms)`` for a bi-exponential PSP."""
    tr = max(0.05, float(tau_r_ms))
    td = max(tr * 1.08 + 0.05, float(tau_d_ms))
    t_pk_ms = (tr * td / (td - tr)) * float(np.log(td / tr))
    norm_m = max(1e-9, float(np.exp(-t_pk_ms / td) - np.exp(-t_pk_ms / tr)))
    pos = np.maximum(0.0, dt_ms)
    u = np.where(dt_ms > 0.0, (np.exp(-pos / td) - np.exp(-pos / tr)) / norm_m, 0.0)
    return u, norm_m, float(t_pk_ms)


_RISE_P_GRID = np.array([1.0, 1.3, 1.7, 2.2, 2.8, 3.6, 4.5], dtype=float)[:, None, None]
_RISE_Q_GRID = np.array([1.5, 1.9, 2.3, 2.8, 3.4], dtype=float)[None, :, None]


def _eval_sigmoidal_crest_rise(s_phase: np.ndarray, p_exp: float, q_exp: float) -> np.ndarray:
    """Evaluate C1-smooth rising unit curve ``(1 - (1 - s)^q)^p`` on ``s in [0, 1]`` (zero slope at peak ``s=1``)."""
    s_c = np.clip(s_phase, 0.0, 1.0)
    return (1.0 - (1.0 - s_c) ** float(q_exp)) ** float(p_exp)


def _fit_sigmoidal_crest_rise_exponents(
    s_obs: np.ndarray,
    y_norm_obs: np.ndarray,
    default_p: float = 1.8,
    default_q: float = 2.2,
) -> Tuple[float, float]:
    """Fit ``(p, q)`` of ``(1 - (1 - s)^q)^p`` to observed normalized rising samples via vectorized grid search."""
    if s_obs.size < 3 or y_norm_obs.size != s_obs.size:
        return default_p, default_q
    s_row = np.clip(s_obs, 0.0, 1.0)[None, None, :]
    y_row = np.clip(y_norm_obs, 0.0, 1.05)[None, None, :]
    pred = (1.0 - (1.0 - s_row) ** _RISE_Q_GRID) ** _RISE_P_GRID
    err = np.sum((pred - y_row) ** 2, axis=2)
    best_flat = int(np.argmin(err))
    pi, qi = divmod(best_flat, _RISE_Q_GRID.shape[1])
    return float(_RISE_P_GRID[pi, 0, 0]), float(_RISE_Q_GRID[0, qi, 0])


def _eval_rounded_decay_unit(dt_ms: np.ndarray, td_ms: float, rise_span_ms: float) -> Tuple[np.ndarray, float]:
    """Evaluate C1-rounded post-peak decay ``(td*exp(-t/td) - tc*exp(-t/tc))/(td - tc)`` with ``u(0)=1, u'(0)=0``."""
    td = max(0.25, float(td_ms))
    tc = float(np.clip(min(0.16 * td, 0.30 * max(0.5, rise_span_ms)), 0.04, min(2.0, 0.45 * td)))
    pos = np.maximum(0.0, dt_ms)
    u = (td * np.exp(-pos / td) - tc * np.exp(-pos / tc)) / max(1e-9, td - tc)
    return np.where(dt_ms >= 0.0, u, 0.0), tc


def _locate_post_spike_crest_and_decay(
    y_full: np.ndarray,
    post_start: int,
    clamped_hi: int,
    fs: float,
    noise_rms: float,
    time: Optional[np.ndarray] = None,
    spike_start_idx: Optional[int] = None,
    stim_onsets_s: Optional[np.ndarray] = None,
) -> Tuple[int, int]:
    """Return ``(crest_idx, dec_end)`` handling spikes that fired on the rising phase of a single broad PSP."""
    if clamped_hi - post_start < 4:
        return post_start, clamped_hi
    first_end = _find_clean_decay_limit(y_full, post_start, clamped_hi, fs, noise_rms)
    fs_eff = max(1000.0, float(fs))
    y_off = float(np.median(y_full[post_start : min(first_end + 1, post_start + 6)]))
    max_trough_delay = max(3, int(round(0.0045 * fs_eff)))
    crest_win = max(6, int(round(0.025 * fs_eff)))

    if (
        (first_end - post_start) <= max_trough_delay
        and first_end + 3 <= clamped_hi
        and y_off > max(3.0 * noise_rms, 0.35)
    ):
        hi_crest = min(clamped_hi, post_start + crest_win)
        k_sm = max(1, min(15, int(round(0.0008 * fs_eff))))
        seg_post = _edge_padded_smooth(y_full[post_start : hi_crest + 1], k_sm)
        if seg_post.size >= 4:
            rel_pk = int(np.argmax(seg_post))
            crest_idx = post_start + rel_pk
            min_before_rel = int(np.argmin(seg_post[: rel_pk + 1]))
            y_min_before = float(seg_post[min_before_rel])
            drop_before = float(seg_post[0]) - y_min_before
            y_crest = float(seg_post[rel_pk])
            rerise = y_crest - y_min_before
            intervening_stim = False
            if time is not None and stim_onsets_s is not None and len(stim_onsets_s) > 0:
                t_post0 = float(time[max(0, min(len(time) - 1, post_start))])
                t_cr = float(time[min(len(time) - 1, crest_idx)])
                st_arr = np.asarray(stim_onsets_s, dtype=float).ravel()
                strict_post_stim = bool(np.any((st_arr >= t_post0 + 0.0010) & (st_arr < t_cr - 0.0015)))
                trough_post_stim = min_before_rel >= max(2, int(round(0.0020 * fs_eff))) and bool(
                    np.any((st_arr >= t_post0 - 0.0005) & (st_arr < t_cr - 0.0020))
                )
                intervening_stim = strict_post_stim or trough_post_stim
            burst_look_hi = min(clamped_hi, crest_idx + max(8, int(round(0.032 * fs_eff))))
            has_second_burst_peak = False
            if burst_look_hi > crest_idx + 5:
                post_cr = _edge_padded_smooth(y_full[crest_idx : burst_look_hi + 1], k_sm)
                dip_rel = int(np.argmin(post_cr[:-2])) if len(post_cr) > 4 else 0
                re_pk = float(np.max(post_cr[dip_rel + 1 :])) if dip_rel + 1 < len(post_cr) else float(post_cr[-1])
                has_second_burst_peak = (float(post_cr[0] - post_cr[dip_rel]) >= max(0.35, 2.5 * noise_rms)) and (
                    (re_pk - float(post_cr[dip_rel])) >= max(0.45, 3.0 * noise_rms)
                )
            deep_valley_new_event = drop_before > max(0.55, 3.0 * noise_rms) and rel_pk >= max(
                6, int(round(0.0055 * fs_eff))
            )
            valid_single_psp_crest = (
                rel_pk >= 2
                and crest_idx > first_end
                and not intervening_stim
                and not has_second_burst_peak
                and not deep_valley_new_event
                and min_before_rel <= max_trough_delay
                and drop_before <= max(1.2, 4.0 * noise_rms)
                and max(0.15, noise_rms) < rerise <= max(4.8, 0.48 * max(y_off, 1.0))
            )
            if valid_single_psp_crest:
                dec_after = _find_clean_decay_limit(y_full, crest_idx, clamped_hi, fs, noise_rms)
                return int(crest_idx), int(max(crest_idx + 1, dec_after))
    return int(post_start), int(first_end)


def _taper_cut_shoulder_edge(seg: np.ndarray, at_end: bool, fs: float) -> np.ndarray:
    """Suppress 1-2 sample residual high-dV/dt action-potential skirt horns adjacent to ``[s_i, e_i]``."""
    if seg.size < 4:
        return seg
    out = seg.copy()
    max_syn_step = 7.5 * (1000.0 / max(1000.0, float(fs)))
    if at_end:
        for idx in (-2, -1):
            anchor = float(out[idx - 1])
            if float(out[idx]) - anchor > max_syn_step:
                out[idx] = anchor + 0.35 * max_syn_step
    else:
        for idx in (1, 0):
            anchor = float(out[idx + 1])
            if float(out[idx]) - anchor > max_syn_step:
                out[idx] = anchor + 0.35 * max_syn_step
    return out


def _build_sharp_vertical_cut_waveform(
    time: np.ndarray,
    y_full: np.ndarray,
    is_neg: bool,
    ref_curve: Optional[np.ndarray],
    bl_val: float,
    on_idx: int,
    s_i: int,
    e_i: int,
    crest_idx: int,
    dec_end: int,
    td_fit: float,
    tr_fit: float,
    fs: float,
    smooth_times: List[float],
    smooth_values: List[float],
) -> Dict[str, Any]:
    """Build a sharp-vertical-cut synaptic event ignoring everything left of ``e_i`` and taking post-cut rise/fall."""
    n_data = len(time)
    ext_s_i = max(0, min(on_idx, s_i))
    anchor_tail = max(min(n_data - 1, e_i + 1), crest_idx)
    t_ext_end_s = min(float(time[-1]), float(time[anchor_tail]) + 4.6 * (td_fit / 1000.0))
    ext_e_i = max(dec_end, min(n_data - 1, int(np.searchsorted(time, t_ext_end_s, side="right"))))
    ext_e_i = max(min(n_data - 1, max(ext_s_i + 2, e_i + 2)), ext_e_i)
    ext_idx = np.arange(ext_s_i, ext_e_i + 1, dtype=int)
    t_ext = time[ext_idx]

    k_sm = max(1, min(11, int(round(0.0005 * max(1000.0, fs)))))
    y_pos_dec = np.maximum(0.0, y_full[min(e_i + 1, dec_end) : dec_end + 1]) if dec_end >= e_i + 1 else np.empty(0)
    g_cut = np.zeros(len(ext_idx), dtype=float)
    dec_end_y = float(max(0.0, float(y_full[dec_end]))) if 0 <= dec_end < len(y_full) else 0.0
    for loc_j, g_i in enumerate(ext_idx.tolist()):
        if g_i <= e_i:
            g_cut[loc_j] = 0.0
        elif g_i <= dec_end:
            g_cut[loc_j] = float(y_pos_dec[g_i - min(e_i + 1, dec_end)])
        else:
            dt_ms = (float(time[g_i]) - float(time[dec_end])) * 1000.0
            g_cut[loc_j] = dec_end_y * float(np.exp(-dt_ms / max(0.5, td_fit)))

    post_rel = np.flatnonzero(ext_idx > e_i)
    if post_rel.size >= 4:
        p0 = int(post_rel[0])
        g_cut[p0:] = _taper_cut_shoulder_edge(g_cut[p0:], at_end=False, fs=fs)
        max_raw_post = max(1e-6, float(np.max(g_cut[p0:])))
        if post_rel.size >= k_sm and k_sm > 1:
            g_cut[p0:] = _edge_padded_smooth(g_cut[p0:], k_sm)
        dec_rel = min(len(g_cut) - 1, max(p0, dec_end - ext_s_i))
        if dec_rel + 1 < len(g_cut):
            dt_tail_ms = (t_ext[dec_rel + 1 :] - float(t_ext[dec_rel])) * 1000.0
            g_cut[dec_rel + 1 :] = float(g_cut[dec_rel]) * np.exp(-dt_tail_ms / max(0.5, td_fit))
        g_cut[p0:] = np.clip(g_cut[p0:], 0.0, 1.001 * max_raw_post)

    base_ext = ref_curve[ext_idx] if ref_curve is not None else np.full(len(ext_idx), bl_val, dtype=float)
    fit_abs = (base_ext - g_cut) if is_neg else (base_ext + g_cut)

    pk_rel = int(np.argmax(g_cut)) if len(g_cut) > 0 else 0
    pk_idx = int(ext_idx[pk_rel])
    amp_cut = max(1e-6, float(g_cut[pk_rel]))
    bl_at_pk = float(ref_curve[pk_idx]) if ref_curve is not None else float(bl_val)
    pk_val = (bl_at_pk - amp_cut) if is_neg else (bl_at_pk + amp_cut)

    rem_cut_ms = float(g_cut[-1] * td_fit) if (len(g_cut) > 0 and ext_e_i == n_data - 1) else 0.0
    auc_cut_ms = float(np.trapezoid(g_cut, t_ext) * 1000.0 + rem_cut_ms)
    signed_charge_s = (-auc_cut_ms if is_neg else auc_cut_ms) / 1000.0
    cut_on_idx = min(n_data - 1, max(ext_s_i, e_i + 1))
    on_t = float(time[cut_on_idx])
    t_pk_s = float(time[pk_idx])
    tail_anchor_idx = min(n_data - 1, max(e_i + 1, dec_end))
    tail_anchor_amp = float(g_cut[min(len(g_cut) - 1, max(0, tail_anchor_idx - ext_s_i))])

    return {
        "peak_idx": pk_idx,
        "peak_time_s": t_pk_s,
        "peak_value": pk_val,
        "baseline": bl_at_pk,
        "amplitude": amp_cut,
        "fitted_amplitude": amp_cut,
        "onset_time_s": on_t,
        "end_time_s": float(t_ext[-1]),
        "onset_to_peak_ms": max(0.0, (t_pk_s - on_t) * 1000.0),
        "rise_10_90_ms": float(tr_fit * np.log(9.0)),
        "tau_rise_ms": tr_fit,
        "decay_90_10_ms": float(td_fit * np.log(9.0)),
        "tau_decay_ms": td_fit,
        "fwhm_ms": float((td_fit + tr_fit) * 0.693),
        "auc_ms": auc_cut_ms,
        "charge_s": signed_charge_s,
        "fit_times": t_ext.tolist(),
        "fit_values": fit_abs.tolist(),
        "base_values": base_ext.tolist(),
        "event_subtype": "sharp_vertical_cut",
        "_smooth_bridge_times": smooth_times,
        "_smooth_bridge_values": smooth_values,
        "_spike_ep": (s_i, e_i),
        "_crest_end_idx": int(crest_idx),
        "_ext_idx": ext_idx,
        "_g_ext": g_cut,
        "_observed_end_idx": int(dec_end),
        "_tail_anchor_idx": int(tail_anchor_idx),
        "_tail_anchor_amp": tail_anchor_amp,
        "_tail_td_ms": float(td_fit),
        "_tail_rise_span_ms": 1.0,
    }


def _fit_post_spike_decay_tau(
    time: np.ndarray,
    y_full: np.ndarray,
    dec_anchor: int,
    dec_end: int,
    eff_off: float,
    fallback_tau_d_ms: float,
) -> Tuple[float, float]:
    """Fit post-peak decay ``(amp_anchor, tau_d_ms)`` strictly to observed samples ``[dec_anchor..dec_end]``."""
    fb = float(np.clip(fallback_tau_d_ms, 4.0, 300.0))
    if dec_end - dec_anchor < 4:
        return eff_off, fb
    raw_slice = y_full[dec_anchor : dec_end + 1]
    neg_hits = np.flatnonzero(raw_slice <= 0.0)
    if neg_hits.size > 0 and int(neg_hits[0]) >= 4:
        dec_end = dec_anchor + int(neg_hits[0])
    t_post_ms = (time[dec_anchor : dec_end + 1] - float(time[dec_anchor])) * 1000.0
    y_post = np.maximum(0.0, y_full[dec_anchor : dec_end + 1])
    amp0 = max(1e-6, float(np.median(y_post[: min(3, len(y_post))])))
    tau_init = _fast_weighted_decay_tau_ms(t_post_ms, y_post, max(amp0, eff_off))
    if not np.isfinite(tau_init) or tau_init <= 0.5:
        span_ms = max(2.0, float(t_post_ms[-1]))
        y_end = max(0.0, float(np.mean(y_post[-min(3, len(y_post)) :])))
        if 1e-6 < y_end < 0.94 * amp0:
            tau_init = float(np.clip(-span_ms / np.log(y_end / amp0), 1.5, 250.0))
        else:
            tau_init = fb
    if len(t_post_ms) < 6:
        return amp0, float(np.clip(tau_init, 1.0, 300.0))

    def _mono(tm: np.ndarray, a_p: float, td_p: float) -> np.ndarray:
        return a_p * np.exp(-tm / td_p)

    td_lo = max(0.8, 0.35 * tau_init)
    td_hi = max(18.0, min(320.0, 2.4 * tau_init))
    a_lo = max(1e-6, 0.65 * amp0)
    a_hi = max(a_lo * 1.2, 1.35 * max(amp0, eff_off) + 0.3)
    try:
        popt, _ = curve_fit(
            _mono,
            t_post_ms,
            y_post,
            p0=[float(np.clip(amp0, a_lo, a_hi)), float(np.clip(tau_init, td_lo * 1.02, td_hi * 0.95))],
            bounds=([a_lo, td_lo], [a_hi, td_hi]),
            maxfev=600,
        )
        return float(popt[0]), float(popt[1])
    except (RuntimeError, ValueError, TypeError):
        return amp0, float(np.clip(tau_init, td_lo, td_hi))


def reconstruct_spiked_synaptic_event(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    spike_ep: Tuple[int, int],
    polarity: str,
    ref_curve: Optional[np.ndarray],
    bl_val: float,
    lo_search: int,
    hi_search: int,
    noise_rms: float,
    fallback_tau_d_ms: float = 25.0,
    removal_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
    stim_onsets_s: Optional[np.ndarray] = None,
) -> Optional[Dict[str, Any]]:
    """Extract a spiked synaptic event via decoupled C1 spike-tail subtraction or sharp vertical cut."""
    n_data = len(data)
    fs = float(sampling_rate) if (sampling_rate and sampling_rate > 0) else 10000.0
    is_neg = str(polarity).strip().lower() == "negative"
    s_i, e_i = int(spike_ep[0]), int(spike_ep[1])
    post_start = min(n_data - 1, e_i + 1)

    clamped_hi = max(post_start, min(n_data - 1, hi_search))
    rec_lo = max(0, min(int(lo_search), max(0, s_i - 1), s_i - max(2, int(round(0.0025 * fs)))))
    data_loc = data[rec_lo : clamped_hi + 1]
    if ref_curve is not None:
        ref_loc = ref_curve[rec_lo : clamped_hi + 1]
        y_loc = (ref_loc - data_loc) if is_neg else (data_loc - ref_loc)
    else:
        y_loc = (bl_val - data_loc) if is_neg else (data_loc - bl_val)
    y_full: Any = _WindowedBaselineCurve(n_data, rec_lo, y_loc, 0.0)
    crest_rel, dec_end_rel = _locate_post_spike_crest_and_decay(
        y_loc,
        post_start - rec_lo,
        clamped_hi - rec_lo,
        fs,
        noise_rms,
        time=time[rec_lo : clamped_hi + 1],
        spike_start_idx=s_i - rec_lo,
        stim_onsets_s=stim_onsets_s,
    )
    crest_idx = rec_lo + crest_rel
    dec_end = rec_lo + dec_end_rel
    has_post_tail = (dec_end - post_start) >= 4
    y_off_raw = (
        float(np.median(y_full[post_start : min(dec_end + 1, post_start + 5)])) if post_start <= dec_end else 0.0
    )
    y_crest = float(y_full[crest_idx]) if crest_idx > post_start else y_off_raw
    y_off = max(y_off_raw, y_crest)
    pre_idx_last = max(0, s_i - 1)
    y_on = float(y_full[pre_idx_last]) if s_i > 0 else y_off
    min_gate = max(3.0 * noise_rms, 0.30)
    if (not has_post_tail and max(y_on, y_off) <= min_gate) or (
        has_post_tail and (not np.isfinite(y_off) or y_off <= min_gate)
    ):
        return None
    eff_off = y_off if (np.isfinite(y_off) and y_off > min_gate) else max(y_on, min_gate)

    pre_anchor = max(lo_search, pre_idx_last)
    if pre_anchor > lo_search and y_on > 0.0:
        on_rel, on_t = _find_event_onset(
            y_loc, time[rec_lo : clamped_hi + 1], pre_anchor - rec_lo, lo_search - rec_lo, max(y_on, eff_off)
        )
        on_idx = rec_lo + on_rel
    else:
        on_idx = max(lo_search, s_i - max(2, int(round(0.0025 * fs))))
        on_t = float(time[on_idx])

    post_fit_start = post_start
    if crest_idx > post_start + 2:
        ahp_dip = y_loc[(post_start - rec_lo) : (crest_idx - rec_lo)] < (0.94 * float(y_loc[post_start - rec_lo]))
        if np.any(ahp_dip):
            post_fit_start = min(crest_idx, post_start + int(np.flatnonzero(ahp_dip)[-1]) + 1)

    dec_anchor = crest_idx if crest_idx > post_start else post_fit_start
    amp_dec_anchor, td_fit = _fit_post_spike_decay_tau(
        time[rec_lo : clamped_hi + 1],
        y_loc,
        dec_anchor - rec_lo,
        dec_end - rec_lo,
        eff_off,
        fallback_tau_d_ms,
    )

    if crest_idx > post_start:
        pk_exp_idx = int(crest_idx)
        pk_exp_t = float(time[pk_exp_idx])
        amp_cap = 1.001 * max(1e-6, y_crest)
        amp_fit = float(np.clip(max(y_crest, min(amp_dec_anchor, amp_cap)), 0.96 * y_crest, amp_cap))
    else:
        t_pre_e = float(time[pre_idx_last])
        t_post_s = float(time[post_fit_start])
        y_p0 = max(0.0, float(amp_dec_anchor if has_post_tail else eff_off))
        y_obs_peak = max(max(0.0, y_on), max(0.0, y_off_raw), min_gate)
        y_hi = max(y_obs_peak, min(y_p0, 1.001 * y_obs_peak))
        frac_pk = float(np.clip(0.50 + 0.32 * (y_p0 - max(0.0, y_on)) / max(y_hi, 1.0), 0.15, 0.85))
        pk_exp_t = float(np.clip(t_pre_e + frac_pk * max(0.0, t_post_s - t_pre_e), float(time[0]), float(time[-1])))
        pk_exp_idx = min(n_data - 1, max(on_idx + 1, int(np.searchsorted(time, pk_exp_t))))
        dt_to_post_ms = max(0.0, (t_post_s - pk_exp_t) * 1000.0)
        rise_est_ms = max(0.8, (pk_exp_t - on_t) * 1000.0)
        u_at_post, _ = _eval_rounded_decay_unit(np.array([dt_to_post_ms]), td_fit, rise_est_ms)
        proj_amp = (y_p0 / max(0.35, float(u_at_post[0]))) if has_post_tail else y_obs_peak
        amp_cap = 1.001 * y_obs_peak
        amp_fit = float(np.clip(proj_amp, 0.97 * y_obs_peak, amp_cap))

    t0_fit = float(min(on_t, pk_exp_t - 0.0006))
    rise_span_ms = max(0.6, (pk_exp_t - t0_fit) * 1000.0)
    pre_obs_idx = np.arange(on_idx, max(on_idx + 1, s_i), dtype=int) if s_i > on_idx else np.array([], dtype=int)
    if crest_idx > post_fit_start:
        rise_post_idx = np.arange(post_fit_start, crest_idx + 1, dtype=int)
        rise_obs_idx = np.concatenate((pre_obs_idx, rise_post_idx)) if pre_obs_idx.size > 0 else rise_post_idx
    else:
        rise_obs_idx = pre_obs_idx

    if rise_obs_idx.size >= 3:
        s_obs = (time[rise_obs_idx] - t0_fit) / max(1e-6, pk_exp_t - t0_fit)
        y_foot_r = max(0.0, float(y_full[on_idx])) if on_idx < n_data else 0.0
        y_norm_obs = (np.maximum(0.0, y_full[rise_obs_idx]) - y_foot_r) / max(1e-6, amp_fit - y_foot_r)
        p_rise, q_rise = _fit_sigmoidal_crest_rise_exponents(s_obs, y_norm_obs, default_p=1.6, default_q=2.2)
    else:
        y_foot_r = 0.0
        p_rise, q_rise = 1.6, 2.2

    t_ext_end_s = min(float(time[-1]), pk_exp_t + 4.6 * (td_fit / 1000.0))
    ext_s_i = max(0, min(on_idx, int(np.searchsorted(time, t0_fit, side="left"))))
    ext_e_i = max(dec_end, ext_s_i + 2, min(n_data - 1, int(np.searchsorted(time, t_ext_end_s, side="right"))))
    ext_idx = np.arange(ext_s_i, ext_e_i + 1, dtype=int)
    t_ext = time[ext_idx]

    is_rise = t_ext < pk_exp_t
    g_ext = np.empty(len(t_ext), dtype=float)
    if np.any(is_rise):
        s_ext_r = (t_ext[is_rise] - t0_fit) / max(1e-6, pk_exp_t - t0_fit)
        g_ext[is_rise] = y_foot_r + max(0.0, amp_fit - y_foot_r) * _eval_sigmoidal_crest_rise(s_ext_r, p_rise, q_rise)
    if np.any(~is_rise):
        dt_ext_ms = (t_ext[~is_rise] - pk_exp_t) * 1000.0
        u_dec, _ = _eval_rounded_decay_unit(dt_ext_ms, td_fit, rise_span_ms)
        g_ext[~is_rise] = amp_fit * u_dec
    g_ext = np.clip(g_ext, 0.0, amp_cap)

    base_ext = ref_curve[ext_idx] if ref_curve is not None else np.full(len(ext_idx), bl_val, dtype=float)
    fit_abs = (base_ext - g_ext) if is_neg else (base_ext + g_ext)
    smooth_times_list = t_ext.tolist()
    smooth_vals_list = fit_abs.tolist()

    pk_rel_in_ext = int(np.argmax(g_ext))
    t_r_seg, y_r_seg = t_ext[: pk_rel_in_ext + 1], g_ext[: pk_rel_in_ext + 1]
    t_d_seg, y_d_seg = t_ext[pk_rel_in_ext:], g_ext[pk_rel_in_ext:]
    t_r10 = _interp_upward_crossing(t_r_seg, y_r_seg, 0.10 * amp_fit) if len(t_r_seg) >= 2 else float("nan")
    t_r50 = _interp_upward_crossing(t_r_seg, y_r_seg, 0.50 * amp_fit) if len(t_r_seg) >= 2 else float("nan")
    t_r90 = _interp_upward_crossing(t_r_seg, y_r_seg, 0.90 * amp_fit) if len(t_r_seg) >= 2 else float("nan")
    r_10_90 = (
        max(0.1, (t_r90 - t_r10) * 1000.0)
        if (np.isfinite(t_r10) and np.isfinite(t_r90) and t_r90 > t_r10)
        else max(0.2, rise_span_ms * 0.58)
    )
    tr_fit = max(0.1, float(r_10_90 / np.log(9.0)))

    mode_low = str(removal_mode or "").strip().lower()
    if "cut" in mode_low or "vertical" in mode_low:
        cut_out = _build_sharp_vertical_cut_waveform(
            time,
            y_full,
            is_neg,
            ref_curve,
            bl_val,
            on_idx,
            s_i,
            e_i,
            crest_idx,
            dec_end,
            td_fit,
            tr_fit,
            fs,
            smooth_times_list,
            smooth_vals_list,
        )
        cut_out["_lo_search"] = int(lo_search)
        cut_out["_hi_search"] = int(hi_search)
        cut_out["_noise_rms"] = float(noise_rms)
        cut_out["_fallback_tau_d_ms"] = float(fallback_tau_d_ms)
        cut_out["_removal_mode"] = str(removal_mode)
        return cut_out

    bl_at_pk = float(ref_curve[pk_exp_idx]) if ref_curve is not None else float(bl_val)
    pk_exp_val = (bl_at_pk - amp_fit) if is_neg else (bl_at_pk + amp_fit)
    rem_tail_ms = float(g_ext[-1] * td_fit) if (len(g_ext) > 0 and ext_e_i == n_data - 1) else 0.0
    auc_expected_ms = float(np.trapezoid(g_ext, t_ext) * 1000.0 + rem_tail_ms)
    signed_charge_s = (-auc_expected_ms if is_neg else auc_expected_ms) / 1000.0

    t_d90 = _interp_downward_crossing(t_d_seg, y_d_seg, 0.90 * amp_fit) if len(t_d_seg) >= 2 else float("nan")
    t_d50 = _interp_downward_crossing(t_d_seg, y_d_seg, 0.50 * amp_fit) if len(t_d_seg) >= 2 else float("nan")
    t_d10 = _interp_downward_crossing(t_d_seg, y_d_seg, 0.10 * amp_fit) if len(t_d_seg) >= 2 else float("nan")
    d_90_10 = (
        max(0.0, (t_d10 - t_d90) * 1000.0)
        if (np.isfinite(t_d90) and np.isfinite(t_d10) and t_d10 >= t_d90)
        else float(td_fit * np.log(9.0))
    )
    fwhm = (
        float((t_d50 - t_r50) * 1000.0)
        if (np.isfinite(t_r50) and np.isfinite(t_d50) and t_d50 >= t_r50)
        else float((td_fit + tr_fit) * 0.693)
    )

    return {
        "peak_idx": pk_exp_idx,
        "peak_time_s": pk_exp_t,
        "peak_value": pk_exp_val,
        "baseline": bl_at_pk,
        "amplitude": amp_fit,
        "fitted_amplitude": amp_fit,
        "onset_time_s": float(t0_fit),
        "end_time_s": float(t_ext[-1]),
        "onset_to_peak_ms": max(0.0, rise_span_ms),
        "rise_10_90_ms": r_10_90,
        "tau_rise_ms": tr_fit,
        "decay_90_10_ms": d_90_10,
        "tau_decay_ms": td_fit,
        "fwhm_ms": fwhm,
        "auc_ms": auc_expected_ms,
        "charge_s": signed_charge_s,
        "fit_times": smooth_times_list,
        "fit_values": smooth_vals_list,
        "base_values": base_ext.tolist(),
        "event_subtype": "spike_tail_subtracted",
        "_smooth_bridge_times": smooth_times_list,
        "_smooth_bridge_values": smooth_vals_list,
        "_spike_ep": (s_i, e_i),
        "_crest_end_idx": int(crest_idx),
        "_post_fit_start": int(post_fit_start),
        "_ext_idx": ext_idx,
        "_g_ext": g_ext,
        "_observed_end_idx": int(dec_end),
        "_tail_anchor_idx": int(pk_exp_idx),
        "_tail_anchor_amp": float(amp_fit),
        "_tail_td_ms": float(td_fit),
        "_tail_rise_span_ms": float(rise_span_ms),
        "_lo_search": int(lo_search),
        "_hi_search": int(hi_search),
        "_noise_rms": float(noise_rms),
        "_fallback_tau_d_ms": float(fallback_tau_d_ms),
        "_removal_mode": str(removal_mode),
    }


def compute_cleaned_event_traces(
    data: np.ndarray,
    time: np.ndarray,
    spike_episodes: Optional[List[Tuple[int, int]]],
    reconstructed_map: Optional[Dict[int, Dict[str, Any]]] = None,
    baseline_bundle: Optional[Dict[str, Any]] = None,
    removal_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
) -> Dict[str, np.ndarray]:
    """Build continuous baseline-aligned, spike-tail-subtracted, and sharp-vertical-cut event traces."""
    n_data = len(data) if data is not None else 0
    if n_data == 0 or len(time) != n_data:
        empty = np.array([], dtype=float)
        return {
            "time_s": empty,
            "raw_trace": empty,
            "baseline_trace": empty,
            "spike_tail_subtracted_trace": empty,
            "sharp_vertical_cut_trace": empty,
            "extracted_events_baseline_aligned": empty,
            "spike_mask": np.array([], dtype=int),
        }

    raw_arr = np.asarray(data, dtype=float)
    t_arr = np.asarray(time, dtype=float)
    cont_bl = (baseline_bundle or {}).get("continuous_baseline")
    if cont_bl is not None and len(cont_bl) == n_data:
        bl_trace = np.asarray(cont_bl, dtype=float).copy()
    else:
        v_rest = float((baseline_bundle or {}).get("resting_baseline", np.median(raw_arr)))
        bl_trace = np.full(n_data, v_rest, dtype=float)

    tail_sub = raw_arr.copy()
    sharp_cut = raw_arr.copy()
    sp_mask = np.zeros(n_data, dtype=int)

    ep_to_rec: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for rec in (reconstructed_map or {}).values():
        sp_ep = rec.get("_spike_ep")
        if isinstance(sp_ep, tuple) and len(sp_ep) == 2:
            ep_to_rec[(int(sp_ep[0]), int(sp_ep[1]))] = rec

    for s_raw, e_raw in spike_episodes or []:
        s_i = max(0, min(n_data - 1, int(s_raw)))
        e_i = max(s_i, min(n_data - 1, int(e_raw)))
        sp_mask[s_i : e_i + 1] = 1
        rec = ep_to_rec.get((s_i, e_i))
        if rec is not None and len(rec.get("base_values", ())) >= 2 and len(rec.get("fit_times", ())) >= 2:
            b_seg = np.interp(
                t_arr[s_i : e_i + 1],
                np.asarray(rec["fit_times"], dtype=float),
                np.asarray(rec["base_values"], dtype=float),
            )
            bl_trace[s_i : e_i + 1] = b_seg
        sharp_cut[s_i : e_i + 1] = bl_trace[s_i : e_i + 1]

        sm_t = rec.get("_smooth_bridge_times") if rec is not None else None
        sm_v = rec.get("_smooth_bridge_values") if rec is not None else None
        if sm_t and sm_v and len(sm_t) >= 2:
            end_sub = max(e_i, min(n_data - 1, int(rec.get("_post_fit_start", e_i))))
            tail_sub[s_i : end_sub + 1] = np.interp(
                t_arr[s_i : end_sub + 1], np.asarray(sm_t, dtype=float), np.asarray(sm_v, dtype=float)
            )
        else:
            tail_sub[s_i : e_i + 1] = bl_trace[s_i : e_i + 1]

    active_src = (
        sharp_cut if ("cut" in str(removal_mode).lower() or "vertical" in str(removal_mode).lower()) else tail_sub
    )
    aligned = active_src - bl_trace
    return {
        "time_s": t_arr,
        "raw_trace": raw_arr,
        "baseline_trace": bl_trace,
        "spike_tail_subtracted_trace": tail_sub,
        "sharp_vertical_cut_trace": sharp_cut,
        "extracted_events_baseline_aligned": aligned,
        "spike_mask": sp_mask,
    }


def _estimate_intrinsic_spike_adp_cap(
    data: np.ndarray,
    spike_episodes: Sequence[Tuple[int, int]],
    v_rest: float,
    pol_sign: float,
    noise_rms: float,
) -> float:
    """Estimate intrinsic bare-spike ADP ceiling so compound EPSP+spikes do not swallow underlying EPSPs."""
    n_data = len(data)
    min_adp = max(2.5, 4.0 * noise_rms)
    iso_gate = max(3.5, 8.0 * noise_rms)
    iso_decaying: List[float] = []
    all_decaying: List[float] = []
    all_crests: List[float] = []
    prev_e = 0
    for s_raw, e_raw in spike_episodes:
        s_i = max(0, min(n_data - 1, int(s_raw)))
        e_i = max(s_i, min(n_data - 1, int(e_raw)))
        pre_lo = max(prev_e, s_i - 600)
        local_floor = (
            max(0.0, float(np.percentile(pol_sign * (data[pre_lo:s_i] - v_rest), 15))) if s_i > pre_lo + 4 else 0.0
        )
        adp_e = pol_sign * (float(data[e_i]) - v_rest) - local_floor
        hi_cr = min(n_data, e_i + 350)
        crest_e = float(np.max(pol_sign * (data[e_i:hi_cr] - v_rest))) - local_floor if hi_cr > e_i else adp_e
        prev_e = min(n_data, e_i + 1)
        if crest_e < min_adp:
            continue
        all_crests.append(crest_e)
        is_rising_after = (crest_e - adp_e) > max(0.45, 4.0 * noise_rms)
        if is_rising_after or adp_e < min_adp:
            continue
        all_decaying.append(adp_e)
        pre_h = pol_sign * (float(data[max(0, s_i - 2)]) - v_rest) - local_floor
        if pre_h <= iso_gate:
            iso_decaying.append(adp_e)
    if len(iso_decaying) >= 1 and len(all_crests) >= 2:
        bare_ref = float(np.percentile(iso_decaying, 25))
        if float(np.max(all_crests)) > 1.32 * bare_ref:
            return 1.15 * bare_ref
    if len(all_decaying) >= 2 and float(np.max(all_decaying)) > 1.55 * float(np.min(all_decaying)):
        return 1.15 * float(np.min(all_decaying))
    return float("inf")


def _estimate_spike_falloff_taus_ms(
    data: np.ndarray,
    time: np.ndarray,
    fs: float,
    spike_episodes: Sequence[Tuple[int, int]],
    v_rest: float,
    is_neg: bool,
    noise_rms: float,
) -> Tuple[List[float], float]:
    """Estimate per-spike intrinsic post-shoulder exponential fall-off taus (ms) and cell baseline tau."""
    n_data = len(data)
    fs_eff = max(1000.0, float(fs))
    pol_sign = -1.0 if is_neg else 1.0
    max_look = max(10, int(round(0.220 * fs_eff)))
    min_clean = max(5, int(round(0.0055 * fs_eff)))
    raw_taus: List[Optional[float]] = []
    valid_taus: List[float] = []

    for idx_ep, (_, e_raw) in enumerate(spike_episodes):
        e_i = max(0, min(n_data - 1, int(e_raw)))
        hi_i = min(n_data - 1, e_i + max_look)
        if idx_ep + 1 < len(spike_episodes):
            hi_i = min(hi_i, max(e_i + 1, int(spike_episodes[idx_ep + 1][0]) - 1))
        if hi_i - e_i < min_clean:
            raw_taus.append(None)
            continue
        y_seg_all = pol_sign * (data[e_i : hi_i + 1] - v_rest)
        skirt_off = min(max(0, len(y_seg_all) // 4), int(round(0.0012 * fs_eff)))
        y_seg = y_seg_all[skirt_off:]
        e_fit = e_i + skirt_off
        clean_rel = _find_clean_decay_limit(y_seg, 0, len(y_seg) - 1, fs_eff, max(0.20, noise_rms))
        amp0 = float(np.median(y_seg[: min(3, clean_rel + 1)])) if clean_rel >= min_clean else 0.0
        if clean_rel >= min_clean and amp0 > max(0.40, 2.5 * noise_rms):
            t_rel_ms = (time[e_fit : e_fit + clean_rel + 1] - float(time[e_fit])) * 1000.0
            tau_k = _fast_weighted_decay_tau_ms(t_rel_ms, np.maximum(0.0, y_seg[: clean_rel + 1]), amp0)
            if np.isfinite(tau_k) and 2.5 <= float(tau_k) <= 220.0:
                t_clamped = float(np.clip(tau_k, 4.0, 180.0))
                raw_taus.append(t_clamped)
                valid_taus.append(t_clamped)
                continue
        raw_taus.append(None)

    base_tau = (
        float(np.percentile(valid_taus, 35))
        if len(valid_taus) >= 3
        else (float(np.median(valid_taus)) if valid_taus else 28.0)
    )
    tau_cap = 1.18 * base_tau
    return [min(tau_cap, t_val) if t_val is not None else base_tau for t_val in raw_taus], base_tau


def _build_reconstructed_spike_polygon(
    data: np.ndarray,
    time: np.ndarray,
    s_i: int,
    e_i: int,
    rec: Dict[str, Any],
    pol_sign: float,
    tau_sp_ms: float,
    is_sharp_cut: bool,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Build purple polygon & AUC for a spike paired with a tail-subtracted or sharp-cut PSP."""
    n_data = len(data)
    rec_ft = np.asarray(rec["fit_times"], dtype=float)
    if is_sharp_cut:
        ext_arr = rec.get("_ext_idx")
        idx_s = max(0, min(s_i - 1, int(ext_arr[0]) if (ext_arr is not None and len(ext_arr) > 0) else (s_i - 1)))
        tx = time[idx_s : e_i + 1]
        ty = data[idx_s : e_i + 1]
        rec_bv = np.asarray(rec.get("base_values", rec["fit_values"]), dtype=float)
        tb = np.interp(tx, rec_ft, rec_bv)
        auc_ms = float(np.trapezoid(np.maximum(0.0, pol_sign * (ty - tb)), tx) * 1000.0) if len(tx) >= 2 else 0.0
        return tx, ty, tb, auc_ms

    idx_s = max(0, s_i - 1)
    rec_fv = np.asarray(rec["fit_values"], dtype=float)
    tx_c = time[idx_s : e_i + 1]
    ty_c = data[idx_s : e_i + 1]
    tb_c = np.interp(tx_c, rec_ft, rec_fv)
    ex_e = max(0.0, pol_sign * (float(data[e_i]) - float(tb_c[-1]))) if len(tb_c) > 0 else 0.0
    if ex_e > 0.10 and e_i + 1 < n_data:
        tau_gl_s = max(0.001, min(0.012, 0.35 * tau_sp_ms / 1000.0))
        t_gl_end = min(float(time[-1]), float(rec_ft[-1]), float(time[e_i]) + 4.0 * tau_gl_s)
        end_gl = max(e_i + 1, min(n_data - 1, int(np.searchsorted(time, t_gl_end, side="right"))))
        p_idx = np.arange(e_i + 1, end_gl + 1, dtype=int)
        tb_p = np.interp(time[p_idx], rec_ft, rec_fv)
        ty_p = tb_p + pol_sign * ex_e * np.exp(-(time[p_idx] - float(time[e_i])) / tau_gl_s)
        tx = np.concatenate((tx_c, time[p_idx]))
        ty = np.concatenate((ty_c, ty_p))
        tb = np.concatenate((tb_c, tb_p))
    else:
        tx, ty, tb = tx_c, ty_c, tb_c
    auc_ms = float(np.trapezoid(np.maximum(0.0, pol_sign * (ty - tb)), tx) * 1000.0) if len(tx) >= 2 else 0.0
    return tx, ty, tb, auc_ms


def _refine_excess_spike_tau_ms(
    data: np.ndarray,
    time: np.ndarray,
    live_sp_floor: np.ndarray,
    e_i: int,
    hi_chk: int,
    pol_sign: float,
    amp_e: float,
    tau_sp_ms: float,
) -> float:
    """Shorten ``tau_sp_ms`` when observed excess above ``live_sp_floor`` decays faster (e.g. K+ reset)."""
    if hi_chk < e_i + 6 or amp_e <= 0.25:
        return float(tau_sp_ms)
    y_ex = pol_sign * (data[e_i : hi_chk + 1] - live_sp_floor[e_i : hi_chk + 1])
    dt_chk = max(1e-5, float(time[e_i + 1] - time[e_i]))
    cl_r = _find_clean_decay_limit(y_ex, 0, len(y_ex) - 1, 1.0 / dt_chk, 0.20)
    if cl_r < 5:
        return float(tau_sp_ms)
    t_ex_ms = (time[e_i : e_i + cl_r + 1] - float(time[e_i])) * 1000.0
    tau_ex = _fast_weighted_decay_tau_ms(t_ex_ms, np.maximum(0.0, y_ex[: cl_r + 1]), max(amp_e, y_ex[0]))
    if np.isfinite(tau_ex) and 2.0 <= float(tau_ex) < float(tau_sp_ms):
        return float(tau_ex)
    return float(tau_sp_ms)


def _sync_live_spike_floor_with_cont_bl(
    live_sp_floor: np.ndarray,
    cont_bl: Optional[np.ndarray],
    time: np.ndarray,
    idx_s: int,
    v_rest: float,
    pol_sign: float,
    tau_s: float,
) -> None:
    """Raise ``live_sp_floor`` from ``idx_s`` onward when prior continuous event baseline sits higher."""
    if cont_bl is None or len(cont_bl) != len(live_sp_floor):
        return
    h_cont = pol_sign * (float(cont_bl[idx_s]) - v_rest)
    h_live = pol_sign * (float(live_sp_floor[idx_s]) - v_rest)
    if h_cont <= h_live + 0.08:
        return
    prior_tail = v_rest + pol_sign * h_cont * np.exp(-np.maximum(0.0, time[idx_s:] - float(time[idx_s])) / tau_s)
    live_sp_floor[idx_s:] = np.where(
        pol_sign * (prior_tail - live_sp_floor[idx_s:]) > 0.0, prior_tail, live_sp_floor[idx_s:]
    )


def _build_unclaimed_spike_falloff_polygon(
    data: np.ndarray,
    time: np.ndarray,
    s_i: int,
    e_i: int,
    live_sp_floor: np.ndarray,
    cont_bl: Optional[np.ndarray],
    v_rest: float,
    pol_sign: float,
    tau_sp_ms: float,
    is_sharp_cut: bool,
    ev_onset_idx: np.ndarray,
    adp_cap: float = float("inf"),
    next_spike_s: Optional[int] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Build smooth purple spike + fitted exponential fall-off polygon & AUC (truncated at event cut in sharp-cut)."""
    n_data = len(data)
    idx_s = max(0, s_i - 1)
    tau_s = max(1e-3, float(tau_sp_ms) / 1000.0)
    _sync_live_spike_floor_with_cont_bl(live_sp_floor, cont_bl, time, idx_s, v_rest, pol_sign, tau_s)

    tx_c, ty_c, tb_c = time[idx_s : e_i + 1], data[idx_s : e_i + 1], live_sp_floor[idx_s : e_i + 1].copy()
    raw_amp_e = max(0.0, pol_sign * (float(data[e_i]) - float(live_sp_floor[e_i])))
    amp_e = min(raw_amp_e, adp_cap) if np.isfinite(adp_cap) else raw_amp_e
    hi_chk = min(n_data - 1, (next_spike_s - 1) if next_spike_s is not None else (n_data - 1))
    tau_sp_ms = _refine_excess_spike_tau_ms(data, time, live_sp_floor, e_i, hi_chk, pol_sign, amp_e, tau_sp_ms)
    tau_s = max(1e-3, tau_sp_ms / 1000.0)

    t_fall_end = min(float(time[-1]), float(time[e_i]) + 4.6 * tau_s)
    end_i = max(e_i, min(n_data - 1, int(np.searchsorted(time, t_fall_end, side="right"))))
    hits = ev_onset_idx[(ev_onset_idx > e_i) & (ev_onset_idx <= end_i)] if is_sharp_cut else np.empty(0, dtype=int)
    cut_truncated = hits.size > 0
    if cut_truncated:
        end_i = max(e_i, int(hits[0]))

    if amp_e <= 0.05 or end_i <= e_i:
        auc_c = float(np.trapezoid(np.maximum(0.0, pol_sign * (ty_c - tb_c)), tx_c) * 1000.0) if len(tx_c) >= 2 else 0.0
        return tx_c, ty_c, tb_c, auc_c

    p_idx = np.arange(e_i + 1, end_i + 1, dtype=int)
    delta_p = amp_e * np.exp(-(time[p_idx] - float(time[e_i])) / tau_s)
    tb_p = live_sp_floor[p_idx].copy()
    ty_p = tb_p + pol_sign * delta_p
    rem_ms = float(delta_p[-1] * tau_sp_ms) if (not cut_truncated and end_i == n_data - 1) else 0.0
    tx_full = np.concatenate((tx_c, time[p_idx]))
    ty_full = np.concatenate((ty_c, ty_p))
    tb_full = np.concatenate((tb_c, tb_p))
    auc_ms = float(np.trapezoid(np.maximum(0.0, pol_sign * (ty_full - tb_full)), tx_full) * 1000.0 + rem_ms)

    if not is_sharp_cut:
        dt_all = np.maximum(0.0, time[e_i + 1 :] - float(time[e_i]))
        live_sp_floor[e_i + 1 :] = live_sp_floor[e_i + 1 :] + pol_sign * (amp_e * np.exp(-dt_all / tau_s))

    if len(p_idx) > 220:
        sub_p = p_idx[:: max(1, len(p_idx) // 180)]
        if sub_p[-1] != p_idx[-1]:
            sub_p = np.append(sub_p, p_idx[-1])
        rel_sub = sub_p - (e_i + 1)
        return (
            np.concatenate((tx_c, time[sub_p])),
            np.concatenate((ty_c, ty_p[rel_sub])),
            np.concatenate((tb_c, tb_p[rel_sub])),
            auc_ms,
        )
    return tx_full, ty_full, tb_full, auc_ms


def build_blanked_spike_overlays(
    data: np.ndarray,
    time: np.ndarray,
    spike_episodes: Optional[List[Tuple[int, int]]],
    reconstructed_map: Optional[Dict[int, Dict[str, Any]]] = None,
    sampling_rate: float = 10000.0,
    polarity: str = "positive",
    spike_cutoff: float = -20.0,
    stim_onsets_s: Optional[np.ndarray] = None,
    baseline_bundle: Optional[Dict[str, Any]] = None,
    removal_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
    event_onsets_s: Optional[Sequence[float]] = None,
) -> Dict[str, Any]:
    """Build purple spike + fitted exponential fall-off curves, purple AUCs, and separated Spike identities."""
    n_data = len(data) if data is not None else 0
    sep_spikes = extract_separated_spikes_summary(
        data=data,
        time=time,
        sampling_rate=sampling_rate,
        spike_episodes=spike_episodes,
        polarity=polarity,
        spike_cutoff=spike_cutoff,
        stim_onsets_s=stim_onsets_s,
    )
    cleaned_bundle = (
        compute_cleaned_event_traces(data, time, spike_episodes, reconstructed_map, baseline_bundle, removal_mode)
        if (0 < n_data <= 250_000 and len(time) == n_data)
        else None
    )
    if not spike_episodes or n_data < 2 or len(time) != n_data:
        return {
            **sep_spikes,
            "_blanked_spike_x": None,
            "_blanked_spike_y": None,
            "_blanked_spike_base": None,
            "_blanked_spike_spans": None,
            "_cleaned_trace_bundle": cleaned_bundle,
            "blanked_spike_auc": 0.0,
        }

    is_vc_neg = abs(float(spike_cutoff)) > 200.0 and str(polarity).strip().lower() == "negative"
    pol_sign = -1.0 if is_vc_neg else 1.0
    mode_low = str(removal_mode or "").strip().lower()
    is_sharp_cut = ("cut" in mode_low) or ("vertical" in mode_low)
    v_rest = float((baseline_bundle or {}).get("resting_baseline", np.percentile(data, 80 if is_vc_neg else 20)))
    noise_rms, _ = find_quiescent_baseline_rms(data, max(1000.0, float(sampling_rate)))
    sp_taus_ms, _ = _estimate_spike_falloff_taus_ms(
        data, time, sampling_rate, spike_episodes, v_rest, is_vc_neg, noise_rms
    )
    adp_cap = _estimate_intrinsic_spike_adp_cap(data, spike_episodes, v_rest, pol_sign, noise_rms)
    ev_onset_idx = (
        np.clip(np.searchsorted(time, np.asarray(event_onsets_s, dtype=float), side="left"), 0, n_data - 1).astype(int)
        if (event_onsets_s is not None and len(event_onsets_s) > 0)
        else np.array([], dtype=int)
    )
    cont_bl = (baseline_bundle or {}).get("continuous_baseline")
    live_sp_floor = np.full(n_data, v_rest, dtype=float)

    ep_to_rec: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for rec in (reconstructed_map or {}).values():
        sp_ep = rec.get("_spike_ep")
        if isinstance(sp_ep, tuple) and len(sp_ep) == 2:
            ep_to_rec[(int(sp_ep[0]), int(sp_ep[1]))] = rec

    x_segs: List[List[float]] = []
    y_segs: List[List[float]] = []
    b_segs: List[List[float]] = []
    spans: List[List[float]] = []
    sp_aucs: List[float] = []
    blanked_auc_ms = 0.0

    for ep_i, (s_raw, e_raw) in enumerate(spike_episodes):
        s_i = max(0, min(n_data - 1, int(s_raw)))
        e_i = max(s_i, min(n_data - 1, int(e_raw)))
        rec = ep_to_rec.get((s_i, e_i))
        tau_k = sp_taus_ms[ep_i] if ep_i < len(sp_taus_ms) else 28.0
        if rec is not None and len(rec.get("fit_times", ())) >= 2:
            tx, ty, tb, ep_auc = _build_reconstructed_spike_polygon(
                data, time, s_i, e_i, rec, pol_sign, tau_k, is_sharp_cut
            )
        else:
            nxt_sp_s = int(spike_episodes[ep_i + 1][0]) if (ep_i + 1 < len(spike_episodes)) else None
            tx, ty, tb, ep_auc = _build_unclaimed_spike_falloff_polygon(
                data,
                time,
                s_i,
                e_i,
                live_sp_floor,
                cont_bl,
                v_rest,
                pol_sign,
                tau_k,
                is_sharp_cut,
                ev_onset_idx,
                adp_cap=adp_cap,
                next_spike_s=nxt_sp_s,
            )
        if len(tx) >= 2:
            x_segs.append(tx.tolist())
            y_segs.append(ty.tolist())
            b_segs.append(tb.tolist())
        spans.append([float(time[s_i]), float(time[e_i])])
        sp_aucs.append(ep_auc)
        blanked_auc_ms += ep_auc

    m_sp_auc, _ = _finite_mean_sd(sp_aucs)
    return {
        **sep_spikes,
        "separated_spike_aucs": sp_aucs,
        "mean_spike_auc": m_sp_auc,
        "separated_spike_falloff_taus_ms": sp_taus_ms,
        "_blanked_spike_x": x_segs if x_segs else None,
        "_blanked_spike_y": y_segs if y_segs else None,
        "_blanked_spike_base": b_segs if b_segs else None,
        "_blanked_spike_spans": spans if spans else None,
        "_cleaned_trace_bundle": cleaned_bundle,
        "blanked_spike_auc": blanked_auc_ms,
    }


def resolve_optional_event_stim_onsets(
    time: np.ndarray, kwargs: Dict[str, Any]
) -> Tuple[Optional[np.ndarray], List[str]]:
    """Resolve optional stimulus timestamps (None / Manual Onset+Frequency / TTL) for event tabs."""
    warnings: List[str] = []
    explicit = kwargs.get("stim_onsets")
    if explicit is not None:
        arr = np.asarray(explicit, dtype=float).ravel()
        return (arr if arr.size > 0 else None), warnings

    mode = str(kwargs.get("stim_timing_mode", "None (Spontaneous)") or "None (Spontaneous)").strip().lower()
    if "none" in mode or "spont" in mode or len(time) < 2:
        return None, warnings

    if "ttl" in mode:
        ttl_data = kwargs.get("ttl_data")
        if ttl_data is None or len(ttl_data) == 0:
            warnings.append(
                "Stimulus Timing is set to 'From TTL Channel' but no TTL channel is selected; "
                "select a TTL channel above or switch to 'Manual (Onset + Frequency)'."
            )
            return None, warnings
        from synaptipy.core.analysis.evoked_responses import extract_ttl_epochs

        ttl_thr = float(kwargs.get("ttl_threshold", 2.5))
        detected, _ = extract_ttl_epochs(np.asarray(ttl_data, dtype=float), time, ttl_thr, auto_threshold=True)
        if detected is None or len(detected) == 0:
            warnings.append(f"No TTL rising edges found above {ttl_thr:g}; check TTL channel or threshold.")
            return None, warnings
        return detected, warnings

    s0 = float(kwargs.get("stim_start_s", 0.1))
    freq = float(kwargs.get("stim_frequency_hz", 10.0))
    n_req = max(1, int(kwargs.get("n_pulses", 20)))
    isi = (1.0 / freq) if (n_req >= 2 and freq > 0.0) else 0.0
    cand = _align_manual_onsets_to_time_origin(
        np.array([s0 + i * isi for i in range(n_req)], dtype=float), time, warnings
    )
    valid = cand[(cand >= float(time[0]) - 1e-6) & (cand < float(time[-1]))]
    return (valid if valid.size > 0 else None), warnings


def _clamp_bounds_against_mask(pk: int, lo_b: int, hi_b: int, excl: Optional[np.ndarray]) -> Tuple[int, int]:
    """Shrink ``(lo_b, hi_b)`` around *pk* so neither side crosses a True sample in *excl*."""
    if excl is None or len(excl) == 0:
        return lo_b, hi_b
    if lo_b < pk:
        left_hits = np.flatnonzero(excl[lo_b:pk])
        if left_hits.size > 0:
            lo_b = max(lo_b, lo_b + int(left_hits[-1]) + 1)
    if hi_b > pk + 1:
        right_hits = np.flatnonzero(excl[pk + 1 : hi_b + 1])
        if right_hits.size > 0:
            hi_b = min(hi_b, pk + 1 + int(right_hits[0]) - 1)
    return lo_b, max(pk, hi_b)


def _solve_matched_biexp_rise_tau(t_pk_ms: float, td_ms: float) -> Optional[float]:
    """Solve ``(tr * td / (td - tr)) * ln(td / tr) == t_pk_ms`` for ``tr`` when ``0 < t_pk_ms < 0.88 * td``."""
    if not (np.isfinite(t_pk_ms) and np.isfinite(td_ms)) or td_ms <= 0.1 or t_pk_ms <= 0.05:
        return None
    ratio = float(t_pk_ms) / float(td_ms)
    if ratio >= 0.88:
        return None
    lo, hi = 1e-4, 0.992
    for _ in range(16):
        mid = 0.5 * (lo + hi)
        val = -mid * float(np.log(mid)) / (1.0 - mid)
        if val < ratio:
            lo = mid
        else:
            hi = mid
    return float(0.5 * (lo + hi) * td_ms)


def _eval_rounded_crest_kernel(dt_ms: np.ndarray, td_ms: float, tc_ms: float) -> np.ndarray:
    """Evaluate C1-smooth rounded-crest unit decay ``(td*exp(-t/td) - tc*exp(-t/tc)) / (td - tc)`` in ``[0, 1]``."""
    td = max(0.15, float(td_ms))
    tc = max(0.02, float(tc_ms))
    t_pos = np.maximum(0.0, dt_ms)
    if abs(td - tc) <= 1e-4 * max(td, 1.0):
        return (1.0 + t_pos / td) * np.exp(-t_pos / td)
    return np.clip((td * np.exp(-t_pos / td) - tc * np.exp(-t_pos / tc)) / (td - tc), 0.0, 1.0)


def _rounded_crest_jac(tm: np.ndarray, a_p: float, td_p: float, tc_p: float) -> np.ndarray:
    """Analytical Jacobian of ``a_p * _eval_rounded_crest_kernel(tm, td_p, tc_p)``."""
    td = max(0.15, float(td_p))
    tc = max(0.02, float(tc_p))
    t_pos = np.maximum(0.0, tm)
    ed = np.exp(-t_pos / td)
    diff = td - tc
    jac = np.zeros((len(t_pos), 3), dtype=float)
    if abs(diff) <= 1e-4 * max(td, 1.0):
        raw_u = (1.0 + t_pos / td) * ed
        jac[:, 0] = np.clip(raw_u, 0.0, 1.0)
        mask = (raw_u > 0.0) & (raw_u < 1.0)
        dg = 0.5 * (t_pos[mask] ** 2) / (td * td * td) * ed[mask]
        jac[mask, 1] = a_p * dg
        jac[mask, 2] = a_p * dg
        return jac
    ec = np.exp(-t_pos / tc)
    raw_u = (td * ed - tc * ec) / diff
    jac[:, 0] = np.clip(raw_u, 0.0, 1.0)
    mask = (raw_u > 0.0) & (raw_u < 1.0)
    if np.any(mask):
        tm_m = t_pos[mask]
        u_m = raw_u[mask]
        jac[mask, 1] = a_p * (ed[mask] * (1.0 + tm_m / td) - u_m) / diff
        jac[mask, 2] = a_p * (-ec[mask] * (1.0 + tm_m / tc) + u_m) / diff
    return jac


def _fit_rounded_crest_decay(
    t_dec_ms: np.ndarray,
    y_dec_obs: np.ndarray,
    amp: float,
    init_tau_ms: float,
) -> Optional[Tuple[float, float, float, float]]:
    """Fit ``A * u(t; td, tc)`` with ``A <= 1.001 * amp``; return ``(A, td_ms, tc_ms, rmse)``."""
    if len(t_dec_ms) < 5 or amp <= 1e-12:
        return None
    y_obs = np.maximum(0.0, np.asarray(y_dec_obs, dtype=float))
    span_ms = max(1.0, float(t_dec_ms[-1]))
    t0_d = float(np.clip(init_tau_ms if (np.isfinite(init_tau_ms) and init_tau_ms > 0.2) else 20.0, 0.4, 320.0))
    a_lo, a_hi = max(1e-9, 0.96 * amp), 1.001 * amp
    td_lo = max(0.25, min(2.0, 0.25 * t0_d))
    end_frac = float(np.mean(y_obs[-min(3, len(y_obs)) :])) / max(1e-9, float(amp))
    if end_frac > 0.35 and span_ms < 45.0:
        td_hi = max(td_lo * 1.5, min(48.0, 1.45 * max(t0_d, 16.0)))
    else:
        td_hi = max(45.0, min(420.0, 3.2 * max(t0_d, span_ms)))
    tc_hi = max(0.35, min(24.0, 0.72 * span_ms, 0.80 * td_hi))

    def _model(tm: np.ndarray, a_p: float, td_p: float, tc_p: float) -> np.ndarray:
        return a_p * _eval_rounded_crest_kernel(tm, td_p, tc_p)

    p0 = [
        min(a_hi, max(a_lo, float(amp))),
        float(np.clip(t0_d, td_lo * 1.05, td_hi * 0.92)),
        float(np.clip(min(1.5, 0.14 * t0_d), 0.05, tc_hi * 0.85)),
    ]
    try:
        popt, _ = curve_fit(
            _model,
            t_dec_ms,
            y_obs,
            p0=p0,
            bounds=([a_lo, td_lo, 0.02], [a_hi, td_hi, tc_hi]),
            jac=_rounded_crest_jac,
            ftol=1e-5,
            xtol=1e-5,
            maxfev=150,
        )
        a_f, td_f, tc_f = float(popt[0]), float(popt[1]), float(popt[2])
        if tc_f > td_f:
            td_f, tc_f = tc_f, td_f
        pred = _model(t_dec_ms, a_f, td_f, tc_f)
        rmse = float(np.sqrt(np.mean((y_obs - pred) ** 2)))
        return min(a_hi, a_f), td_f, tc_f, rmse
    except (RuntimeError, ValueError, TypeError):
        return None


def _build_full_event_fit_curve(  # noqa: C901
    time: np.ndarray,
    on_idx: int,
    pk: int,
    end_idx: int,
    is_neg: bool,
    bl_val: float,
    ref_curve: Optional[np.ndarray],
    y_foot: float,
    span: float,
    amp: float,
    tau_r_ms: float,
    tau_mono_ms: float,
    kin_rel_t: Optional[np.ndarray],
    kin_fit_v: Optional[np.ndarray],
    extend_to_baseline: bool = False,
    mono_params: Optional[Tuple[float, float]] = None,
    bi_params: Optional[Tuple[float, float, float, float]] = None,
    y_rise_obs: Optional[np.ndarray] = None,
    y_dec_obs: Optional[np.ndarray] = None,
    include_overlays: bool = True,
) -> Tuple[List[float], List[float], float, Optional[np.ndarray], Optional[np.ndarray], float, float]:
    """Assemble C1-smooth sigmoidal-foot rising + rounded-crest decaying curve capped at ``<= 1.001 * amp``."""
    nan = float("nan")
    if end_idx <= on_idx or amp <= 1e-12:
        return [], [], nan, None, None, 0.0, nan
    n_data = len(time)
    fit_amp_pos = nan
    rem_tail_auc_ms = 0.0
    amp_ceiling = 1.001 * float(amp)
    refined_tau_d = nan

    obs_dec_ms = max(0.0, (float(time[end_idx]) - float(time[pk])) * 1000.0)
    t_obs_dec_ms = (time[pk : end_idx + 1] - float(time[pk])) * 1000.0 if end_idx >= pk else np.array([], dtype=float)
    init_td = float(tau_mono_ms) if (np.isfinite(tau_mono_ms) and tau_mono_ms > 0.0) else 20.0
    rc_fit = (
        _fit_rounded_crest_decay(t_obs_dec_ms, y_dec_obs, float(amp), init_td)
        if (y_dec_obs is not None and len(y_dec_obs) == len(t_obs_dec_ms) and len(t_obs_dec_ms) >= 5)
        else None
    )
    if rc_fit is not None and y_dec_obs is not None:
        a_m0, t_m0 = mono_params if mono_params is not None else (float(amp), init_td)
        mono_pred = min(amp_ceiling, float(a_m0)) * np.exp(-t_obs_dec_ms / max(0.2, float(t_m0)))
        mono_rmse = float(np.sqrt(np.mean((np.maximum(0.0, y_dec_obs) - mono_pred) ** 2)))
        if rc_fit[3] < 0.88 * mono_rmse:
            refined_tau_d = float(rc_fit[1])

    use_bi_ext = bool(
        extend_to_baseline
        and bi_params is not None
        and min(float(bi_params[0]), float(bi_params[2])) >= 0.0
        and (float(bi_params[0]) + float(bi_params[2])) <= 1.02 * float(amp)
        and obs_dec_ms >= 1.5 * max(float(bi_params[1]), float(bi_params[3]))
        and max(float(bi_params[1]), float(bi_params[3])) <= max(250.0, 4.0 * obs_dec_ms)
    )
    if use_bi_ext and rc_fit is not None and bi_params is not None and y_dec_obs is not None:
        bi_pred = bi_params[0] * np.exp(-t_obs_dec_ms / bi_params[1]) + bi_params[2] * np.exp(
            -t_obs_dec_ms / bi_params[3]
        )
        bi_rmse = float(np.sqrt(np.mean((np.maximum(0.0, y_dec_obs) - bi_pred) ** 2)))
        if rc_fit[3] <= 1.03 * bi_rmse:
            use_bi_ext = False

    eff_end = end_idx
    if extend_to_baseline:
        tail_tau_ms = (
            max(bi_params[1], bi_params[3])
            if (use_bi_ext and bi_params is not None)
            else (
                rc_fit[1]
                if rc_fit is not None
                else (tau_mono_ms if (np.isfinite(tau_mono_ms) and tau_mono_ms > 0) else nan)
            )
        )
        if np.isfinite(tail_tau_ms) and tail_tau_ms > 0.0:
            t_target = min(float(time[-1]), float(time[pk]) + 4.6 * (float(tail_tau_ms) / 1000.0))
            eff_end = max(end_idx, min(n_data - 1, int(np.searchsorted(time, t_target, side="right"))))
        if pk < n_data - 1:
            eff_end = max(eff_end, pk + 1)

    # Decay segment [pk .. eff_end]
    dt_ms = np.array([], dtype=float)
    eff_td_ms = init_td
    used_rc_branch = False
    if use_bi_ext and bi_params is not None:
        dec_idx = np.arange(pk, eff_end + 1, dtype=int)
        dt_ms = (time[dec_idx] - float(time[pk])) * 1000.0
        a_f, t_f, a_s, t_s = bi_params
        y_dec_pos = a_f * np.exp(-dt_ms / t_f) + a_s * np.exp(-dt_ms / t_s)
        fit_amp_pos = float(y_dec_pos[0])
        eff_td_ms = max(float(t_f), float(t_s))
        if eff_end == n_data - 1 and len(dt_ms) > 0:
            dt_end = float(dt_ms[-1])
            rem_tail_auc_ms = float(a_f * t_f * np.exp(-dt_end / t_f) + a_s * t_s * np.exp(-dt_end / t_s))
    elif rc_fit is not None and (extend_to_baseline or eff_end > pk):
        used_rc_branch = True
        dec_idx = np.arange(pk, eff_end + 1, dtype=int)
        dt_ms = (time[dec_idx] - float(time[pk])) * 1000.0
        a_rc, td_rc, tc_rc, _ = rc_fit
        y_dec_pos = a_rc * _eval_rounded_crest_kernel(dt_ms, td_rc, tc_rc)
        fit_amp_pos = float(a_rc)
        eff_td_ms = float(td_rc)
        if extend_to_baseline and eff_end == n_data - 1 and len(dt_ms) > 0:
            te = float(dt_ms[-1])
            denom = max(1e-4, td_rc - tc_rc)
            rem_tail_auc_ms = float(
                max(0.0, a_rc * (td_rc * td_rc * np.exp(-te / td_rc) - tc_rc * tc_rc * np.exp(-te / tc_rc)) / denom)
            )
    elif extend_to_baseline and (mono_params is not None or (np.isfinite(tau_mono_ms) and tau_mono_ms > 0.0)):
        dec_idx = np.arange(pk, eff_end + 1, dtype=int)
        dt_ms = (time[dec_idx] - float(time[pk])) * 1000.0
        a_m, t_m = mono_params if mono_params is not None else (float(amp), float(tau_mono_ms))
        t_m = float(np.clip(t_m, 0.2, max(350.0, 5.0 * max(obs_dec_ms, 10.0))))
        y_dec_pos = a_m * np.exp(-dt_ms / t_m)
        fit_amp_pos = float(a_m)
        eff_td_ms = t_m
        if eff_end == n_data - 1 and len(dt_ms) > 0:
            rem_tail_auc_ms = float(y_dec_pos[-1] * t_m)
    elif kin_rel_t is not None and kin_fit_v is not None and len(kin_fit_v) >= 2:
        dec_len = min(len(kin_fit_v), n_data - pk)
        dec_idx = np.arange(pk, pk + dec_len, dtype=int)
        dt_ms = (time[dec_idx] - float(time[pk])) * 1000.0
        y_dec_pos = (bl_val - kin_fit_v[:dec_len]) if is_neg else (kin_fit_v[:dec_len] - bl_val)
        fit_amp_pos = float(y_dec_pos[0])
    elif np.isfinite(tau_mono_ms) and tau_mono_ms > 0.0 and eff_end > pk:
        dec_idx = np.arange(pk, eff_end + 1, dtype=int)
        dt_ms = (time[dec_idx] - float(time[pk])) * 1000.0
        y_dec_pos = amp * np.exp(-dt_ms / float(tau_mono_ms))
        fit_amp_pos = float(amp)
    else:
        return [], [], nan, None, None, 0.0, nan

    if np.isfinite(fit_amp_pos) and fit_amp_pos > 1e-12:
        clamped_a = float(np.clip(fit_amp_pos, 0.90 * amp, amp_ceiling))
        scale_a = clamped_a / fit_amp_pos
        y_dec_pos = y_dec_pos * scale_a
        rem_tail_auc_ms *= scale_a
        fit_amp_pos = clamped_a

    # Fit C1-smooth rising phase [on_idx .. pk] directly to observed rising trajectory (zero pre-takeoff dome)
    if pk > on_idx and span > 1e-12:
        rise_idx = np.arange(on_idx, pk, dtype=int)
        t_pk_ms = max(1e-6, (float(time[pk]) - float(time[on_idx])) * 1000.0)
        t_r_ms = (time[rise_idx] - float(time[on_idx])) * 1000.0
        s_phase = np.clip(t_r_ms / t_pk_ms, 0.0, 1.0)
        if y_rise_obs is not None and len(y_rise_obs) == (pk - on_idx + 1) and len(y_rise_obs) >= 4:
            s_full = np.clip(((time[on_idx : pk + 1] - float(time[on_idx])) * 1000.0) / t_pk_ms, 0.0, 1.0)
            y_norm = (np.maximum(0.0, y_rise_obs) - y_foot) / max(1e-9, fit_amp_pos - y_foot)
            p_best, q_best = _fit_sigmoidal_crest_rise_exponents(s_full, y_norm)
        else:
            q_best = (
                float(np.clip(t_pk_ms / max(0.4, float(tau_r_ms)), 1.6, 3.4))
                if (np.isfinite(tau_r_ms) and tau_r_ms > 0.0)
                else 2.2
            )
            p_best = 1.6
        y_rise_pos = y_foot + max(0.0, fit_amp_pos - y_foot) * _eval_sigmoidal_crest_rise(s_phase, p_best, q_best)
        if not used_rc_branch and len(dt_ms) >= 2:
            u_corner, _ = _eval_rounded_decay_unit(dt_ms, eff_td_ms, t_pk_ms)
            w_d = np.exp(-dt_ms / max(0.30, min(1.6, 0.22 * t_pk_ms)))
            y_dec_pos = w_d * (fit_amp_pos * u_corner) + (1.0 - w_d) * y_dec_pos
        full_idx = np.concatenate((rise_idx, dec_idx))
        y_pos_full = np.concatenate((y_rise_pos, y_dec_pos))
    else:
        full_idx = dec_idx
        y_pos_full = y_dec_pos

    y_pos_full = np.clip(y_pos_full, 0.0, amp_ceiling)
    if not include_overlays:
        return ([], [], fit_amp_pos, full_idx, y_pos_full, rem_tail_auc_ms, refined_tau_d)
    base_seg = ref_curve[full_idx] if ref_curve is not None else np.full(len(full_idx), bl_val, dtype=float)
    fit_abs = (base_seg - y_pos_full) if is_neg else (base_seg + y_pos_full)
    return (
        time[full_idx].tolist(),
        fit_abs.tolist(),
        fit_amp_pos,
        full_idx,
        y_pos_full,
        rem_tail_auc_ms,
        refined_tau_d,
    )


def _fit_excess_tail_above_curve(
    data: np.ndarray,
    time: np.ndarray,
    base_curve: np.ndarray,
    start_idx: int,
    end_idx: int,
    is_neg: bool,
    fallback_tau_ms: Optional[float] = None,
    adp_cap: float = float("inf"),
) -> Optional[np.ndarray]:
    """Fit post-spike exponential excess above *base_curve* on ``[start_idx, end_idx]`` and evaluate to trace end."""
    n_data = len(data)
    if start_idx < 0 or start_idx >= n_data:
        return None
    pol_sign = -1.0 if is_neg else 1.0
    raw_edge = pol_sign * (float(data[start_idx]) - float(base_curve[start_idx]))
    amp_edge = min(raw_edge, adp_cap) if np.isfinite(adp_cap) else raw_edge
    if not np.isfinite(amp_edge) or amp_edge <= 0.05:
        return None

    tau_ms = float("nan")
    if end_idx >= start_idx + 4 and end_idx < n_data:
        y_raw = pol_sign * (data[start_idx : end_idx + 1] - base_curve[start_idx : end_idx + 1])
        dt_s = float(time[start_idx + 1] - time[start_idx]) if end_idx > start_idx else 1e-4
        fs_est = (1.0 / dt_s) if dt_s > 1e-9 else 10000.0
        clean_rel = _find_clean_decay_limit(y_raw, 0, len(y_raw) - 1, fs_est, 0.25)
        if clean_rel >= 5:
            y_pos = y_raw[: clean_rel + 1]
            t_rel_ms = (time[start_idx : start_idx + clean_rel + 1] - float(time[start_idx])) * 1000.0
            amp0 = max(amp_edge, float(np.mean(y_pos[: min(3, len(y_pos))])))
            tau_ms = _fast_weighted_decay_tau_ms(t_rel_ms, np.maximum(0.0, y_pos), amp0)
            if fallback_tau_ms is not None and np.isfinite(fallback_tau_ms) and np.isfinite(tau_ms):
                tau_ms = min(float(tau_ms), 1.18 * float(fallback_tau_ms))

    if not np.isfinite(tau_ms) or tau_ms <= 0.2:
        if fallback_tau_ms is not None and np.isfinite(fallback_tau_ms) and fallback_tau_ms > 0.5:
            tau_ms = float(fallback_tau_ms)
        else:
            return None
    tau_s = max(1e-4, float(tau_ms) / 1000.0)
    t_cut = float(time[start_idx]) + 50.0 * tau_s
    end_tail = min(n_data, max(start_idx + 1, int(np.searchsorted(time, t_cut, side="right"))))
    dt_all = np.maximum(0.0, time[start_idx:end_tail] - float(time[start_idx]))
    return amp_edge * np.exp(-dt_all / tau_s)


def _clamp_state_to_live_envelope(
    time: np.ndarray,
    live_bl: np.ndarray,
    is_neg: bool,
    pull_start: int,
    state: Dict[str, Any],
    fit_vals_list: List[List[float]],
    int_y_list: List[List[float]],
    ev_aucs_ms: List[float],
    ev_charges_s: List[float],
    reconstructed_map: Optional[Dict[int, Dict[str, Any]]],
) -> None:
    """Ensure a prior event's unobserved extrapolated tail never floats above the updated *live_bl* envelope."""
    ext_idx = state["ext_idx"]
    pol_sign = -1.0 if is_neg else 1.0
    fit_abs = state["fit_abs"].copy()
    mask_pull = (ext_idx >= max(pull_start, int(state["pk_idx"]))) & (pol_sign * (fit_abs - live_bl[ext_idx]) > 1e-6)
    if not np.any(mask_pull):
        return
    base_arr = state["base_arr"]
    fit_abs[mask_pull] = live_bl[ext_idx[mask_pull]]
    g_new = np.maximum(0.0, pol_sign * (fit_abs - base_arr))
    fit_abs = base_arr + pol_sign * g_new
    state["fit_abs"] = fit_abs

    t_seg = time[ext_idx]
    td_rem = float(state["td_ms"])
    rem_ms = float(g_new[-1] * td_rem) if (len(g_new) > 0 and int(ext_idx[-1]) == len(time) - 1) else 0.0
    new_auc = float(np.trapezoid(g_new, t_seg) * 1000.0 + rem_ms)
    new_chg = (-new_auc if is_neg else new_auc) / 1000.0

    p_fit_pos = state.get("fit_list_pos")
    p_int_pos = state.get("int_list_pos")
    p_ev_k = int(state["ev_k"])
    need_list = (
        (p_fit_pos is not None and 0 <= p_fit_pos < len(fit_vals_list))
        or (p_int_pos is not None and 0 <= p_int_pos < len(int_y_list))
        or bool(reconstructed_map and p_ev_k in reconstructed_map)
    )
    new_list = fit_abs.tolist() if need_list else []
    if p_fit_pos is not None and 0 <= p_fit_pos < len(fit_vals_list):
        fit_vals_list[p_fit_pos] = new_list
    if p_int_pos is not None and 0 <= p_int_pos < len(int_y_list):
        int_y_list[p_int_pos] = new_list
    if 0 <= p_ev_k < len(ev_aucs_ms):
        ev_aucs_ms[p_ev_k] = new_auc
        ev_charges_s[p_ev_k] = new_chg
    if reconstructed_map and p_ev_k in reconstructed_map:
        reconstructed_map[p_ev_k]["fit_values"] = new_list
        reconstructed_map[p_ev_k]["auc_ms"] = new_auc
        reconstructed_map[p_ev_k]["charge_s"] = new_chg


def _pull_live_baseline_and_prior_fit_to_trough(
    time: np.ndarray,
    live_bl: np.ndarray,
    v_rest: float,
    is_neg: bool,
    foot_idx: int,
    h_obs: float,
    h_pred: float,
    prev_state: Optional[Dict[str, Any]],
    fit_vals_list: List[List[float]],
    int_y_list: List[List[float]],
    ev_aucs_ms: List[float],
    ev_charges_s: List[float],
    reconstructed_map: Optional[Dict[int, Dict[str, Any]]],
    dirty_hi: Optional[int] = None,
) -> None:
    """Attenuate unobserved extrapolated decay tail so prior orange curve and next green baseline meet at trough."""
    pull_start = int(prev_state["pk_idx"]) if prev_state is not None else max(0, foot_idx - 25)
    if foot_idx <= pull_start or h_pred <= 1e-6:
        return
    dt_span = max(1e-4, float(time[foot_idx] - time[pull_start]))
    ratio = max(0.015, min(1.0, float(h_obs) / float(h_pred)))
    d_lam = -float(np.log(ratio)) / dt_span
    pull_end = len(live_bl) if dirty_hi is None else min(len(live_bl), max(foot_idx + 1, int(dirty_hi)))
    if pull_end > pull_start:
        atten = np.exp(-d_lam * np.maximum(0.0, time[pull_start:pull_end] - float(time[pull_start])))
        live_bl[pull_start:pull_end] = v_rest + (live_bl[pull_start:pull_end] - v_rest) * atten

    if prev_state is None:
        return
    ext_idx = prev_state["ext_idx"]
    base_arr = prev_state["base_arr"]
    fit_abs = prev_state["fit_abs"].copy()
    mask_pull = ext_idx >= pull_start
    if not np.any(mask_pull):
        return
    fit_abs[mask_pull] = live_bl[ext_idx[mask_pull]]
    g_new = np.maximum(0.0, (base_arr - fit_abs) if is_neg else (fit_abs - base_arr))
    fit_abs = (base_arr - g_new) if is_neg else (base_arr + g_new)
    prev_state["fit_abs"] = fit_abs

    t_seg = time[ext_idx]
    td_rem = float(prev_state["td_ms"])
    rem_ms = float(g_new[-1] * td_rem) if (len(g_new) > 0 and int(ext_idx[-1]) == len(time) - 1) else 0.0
    new_auc = float(np.trapezoid(g_new, t_seg) * 1000.0 + rem_ms)
    new_chg = (-new_auc if is_neg else new_auc) / 1000.0

    p_fit_pos = prev_state.get("fit_list_pos")
    p_int_pos = prev_state.get("int_list_pos")
    p_ev_k = int(prev_state["ev_k"])
    need_list = (
        (p_fit_pos is not None and 0 <= p_fit_pos < len(fit_vals_list))
        or (p_int_pos is not None and 0 <= p_int_pos < len(int_y_list))
        or bool(reconstructed_map and p_ev_k in reconstructed_map)
    )
    new_list = fit_abs.tolist() if need_list else []
    if p_fit_pos is not None and 0 <= p_fit_pos < len(fit_vals_list):
        fit_vals_list[p_fit_pos] = new_list
    if p_int_pos is not None and 0 <= p_int_pos < len(int_y_list):
        int_y_list[p_int_pos] = new_list
    if 0 <= p_ev_k < len(ev_aucs_ms):
        ev_aucs_ms[p_ev_k] = new_auc
        ev_charges_s[p_ev_k] = new_chg
    if reconstructed_map and p_ev_k in reconstructed_map:
        reconstructed_map[p_ev_k]["fit_values"] = new_list
        reconstructed_map[p_ev_k]["auc_ms"] = new_auc
        reconstructed_map[p_ev_k]["charge_s"] = new_chg


def _truncate_prior_sharp_cut_at_foot(
    time: np.ndarray,
    live_bl: np.ndarray,
    is_neg: bool,
    foot_idx: int,
    prev_state: Optional[Dict[str, Any]],
    fit_vals_list: List[List[float]],
    int_y_list: List[List[float]],
    ev_aucs_ms: List[float],
    ev_charges_s: List[float],
    reconstructed_map: Optional[Dict[int, Dict[str, Any]]],
) -> None:
    """In Sharp Vertical Cut mode, drop baseline to floor at *foot_idx* so the next event overrides full AUC."""
    if prev_state is None or not prev_state.get("is_sharp_cut", False):
        return
    if foot_idx <= int(prev_state["pk_idx"]):
        return
    ref_floor = prev_state.get("ref_c_full")
    if ref_floor is not None and foot_idx < len(live_bl):
        restore_hi = min(len(live_bl), max(foot_idx + 1, int(prev_state.get("dirty_hi", len(live_bl)))))
        live_bl[foot_idx:restore_hi] = ref_floor[foot_idx:restore_hi]

    ext_idx = prev_state["ext_idx"]
    mask_after = ext_idx > foot_idx
    if not np.any(mask_after):
        return
    base_arr = prev_state["base_arr"]
    fit_abs = prev_state["fit_abs"].copy()
    fit_abs[mask_after] = base_arr[mask_after]
    g_new = np.maximum(0.0, (base_arr - fit_abs) if is_neg else (fit_abs - base_arr))
    fit_abs = (base_arr - g_new) if is_neg else (base_arr + g_new)
    prev_state["fit_abs"] = fit_abs

    new_auc = float(np.trapezoid(g_new, time[ext_idx]) * 1000.0)
    new_chg = (-new_auc if is_neg else new_auc) / 1000.0
    new_list = fit_abs.tolist()
    p_fit_pos = prev_state.get("fit_list_pos")
    p_int_pos = prev_state.get("int_list_pos")
    p_ev_k = int(prev_state["ev_k"])
    if p_fit_pos is not None and 0 <= p_fit_pos < len(fit_vals_list):
        fit_vals_list[p_fit_pos] = new_list
    if p_int_pos is not None and 0 <= p_int_pos < len(int_y_list):
        int_y_list[p_int_pos] = new_list
    if 0 <= p_ev_k < len(ev_aucs_ms):
        ev_aucs_ms[p_ev_k] = new_auc
        ev_charges_s[p_ev_k] = new_chg
    if reconstructed_map and p_ev_k in reconstructed_map:
        reconstructed_map[p_ev_k]["fit_values"] = new_list
        reconstructed_map[p_ev_k]["auc_ms"] = new_auc
        reconstructed_map[p_ev_k]["charge_s"] = new_chg


def _build_full_trace_post_peak_tail(
    time: np.ndarray,
    pk_idx: int,
    ext_idx: np.ndarray,
    g_ext: np.ndarray,
    tail_td_ms: float,
    bounded: bool = False,
) -> np.ndarray:
    """Extend an event's baseline-subtracted post-peak positive curve ``g >= 0`` from ``pk_idx``."""
    n_data = len(time)
    if n_data <= pk_idx or ext_idx.size == 0:
        return np.empty(0, dtype=float)
    post_m = ext_idx >= pk_idx
    if np.any(post_m):
        last_abs = min(n_data - 1, int(ext_idx[post_m][-1]))
        last_val = float(max(0.0, g_ext[post_m][-1]))
    else:
        last_abs = pk_idx
        last_val = float(max(0.0, g_ext[-1]))
    td_eff = max(0.4, float(tail_td_ms))
    if bounded:
        if last_abs + 1 < n_data and last_val > 1e-12:
            t_cut = float(time[last_abs]) + 50.0 * (td_eff / 1000.0)
            end_hi = min(n_data, max(last_abs + 1, int(np.searchsorted(time, t_cut, side="right"))))
        else:
            end_hi = min(n_data, last_abs + 1)
    else:
        end_hi = n_data
    out = np.zeros(max(0, end_hi - pk_idx), dtype=float)
    if out.size == 0:
        return out
    if np.any(post_m):
        rel = ext_idx[post_m] - pk_idx
        valid = (rel >= 0) & (rel < out.size)
        out[rel[valid]] = np.maximum(0.0, g_ext[post_m][valid])
    if last_abs + 1 < end_hi and last_val > 1e-12:
        dt_ms = (time[last_abs + 1 : end_hi] - float(time[last_abs])) * 1000.0
        out[(last_abs + 1 - pk_idx) :] = last_val * np.exp(-dt_ms / td_eff)
    return out


class _LiveExtrapSynchronizer:
    """Keep ``Extrapolated Decay`` baseline curves identical to prior events' fitted decay trajectories."""

    def __init__(
        self,
        data: np.ndarray,
        time: np.ndarray,
        fs: float,
        idx_arr: np.ndarray,
        is_neg: bool,
        excl_arr: Optional[np.ndarray],
        clean_rms: float,
        baseline_bundle: Optional[Dict[str, Any]],
        reconstructed_map: Optional[Dict[int, Dict[str, Any]]],
        stim_arr: np.ndarray,
    ) -> None:
        self.active = bool(
            baseline_bundle is not None
            and baseline_bundle.get("_is_extrapolated", False)
            and len(data) >= 4
            and idx_arr.size > 0
            and baseline_bundle.get("baseline_curves") is not None
        )
        if not self.active:
            return
        assert baseline_bundle is not None
        self.data = data
        self.time = time
        self.fs = fs
        self.idx_arr = idx_arr
        self.is_neg = is_neg
        self.excl_arr = excl_arr
        self.clean_rms = clean_rms
        self.bundle = baseline_bundle
        self.rec_map = reconstructed_map
        self.stim_arr = stim_arr
        self.v_rest = float(baseline_bundle["resting_baseline"])
        self.live_bl = np.full(len(data), self.v_rest, dtype=float)
        self.cont_bl = np.full(len(data), self.v_rest, dtype=float)
        self.seg_cursor = 0
        pre_guard_n = max(2, int(round(0.003 * fs)))
        sp_eps = list(baseline_bundle.get("_spike_episodes") or [])
        rem_mode = str(baseline_bundle.get("_removal_mode", "")).strip().lower()
        self.sharp_cut = ("cut" in rem_mode) or ("vertical" in rem_mode)
        _, self.median_sp_tau_ms = (
            _estimate_spike_falloff_taus_ms(data, time, fs, sp_eps, self.v_rest, is_neg, clean_rms)
            if sp_eps
            else ([], 28.0)
        )
        self.adp_cap = (
            _estimate_intrinsic_spike_adp_cap(data, sp_eps, self.v_rest, -1.0 if is_neg else 1.0, clean_rms)
            if sp_eps
            else float("inf")
        )
        self.event_sp_ov, claimed = _build_event_spike_overlap_map(idx_arr, sp_eps, reconstructed_map, pre_guard_n)
        self.unclaimed_spikes = sorted(
            [(int(s_i), int(e_i)) for ep_i, (s_i, e_i) in enumerate(sp_eps) if ep_i not in claimed],
            key=lambda item: item[1],
        )
        self.sp_cursor = 0
        self.prev_state: Optional[Dict[str, Any]] = None
        self.history_states: List[Dict[str, Any]] = []
        self._dirty_hi: int = 0
        self.raw_summated_indices: List[int] = [int(x) for x in idx_arr.tolist()]

    def _advance_unclaimed_spikes_before(self, limit_idx: int) -> None:
        n_data = len(self.data)
        while self.sp_cursor < len(self.unclaimed_spikes) and self.unclaimed_spikes[self.sp_cursor][1] < limit_idx:
            _, u_e = self.unclaimed_spikes[self.sp_cursor]
            self.sp_cursor += 1
            end_seg = min(n_data, u_e + 1)
            if end_seg > self.seg_cursor:
                self.cont_bl[self.seg_cursor : end_seg] = self.live_bl[self.seg_cursor : end_seg]
                self.seg_cursor = end_seg
            if self.sharp_cut:
                continue
            nxt_sp = (
                self.unclaimed_spikes[self.sp_cursor][0] if self.sp_cursor < len(self.unclaimed_spikes) else n_data - 1
            )
            hi_fit = min(n_data - 1, max(u_e + 1, min(limit_idx, nxt_sp)))
            ex = _fit_excess_tail_above_curve(
                self.data,
                self.time,
                self.live_bl,
                u_e,
                hi_fit,
                self.is_neg,
                fallback_tau_ms=self.median_sp_tau_ms,
                adp_cap=self.adp_cap,
            )
            if ex is not None and ex.size > 0:
                ex_end = min(n_data, u_e + len(ex))
                self.live_bl[u_e:ex_end] = self.live_bl[u_e:ex_end] + (
                    -ex[: ex_end - u_e] if self.is_neg else ex[: ex_end - u_e]
                )
                self._dirty_hi = max(self._dirty_hi, ex_end)
                if self.prev_state is not None:
                    self.prev_state["ref_c_full"] = None
                self.prev_state = None

    def _relocalize_peeled_peak(self, k: int, pk: int, foot_k: int, ref_c: np.ndarray) -> int:
        """Re-localize subthreshold peak on sequentially subtracted ``data - ref_c`` when riding on a falling tail."""
        if k in self.event_sp_ov or (self.rec_map and k in self.rec_map):
            return pk
        if abs(float(ref_c[pk]) - self.v_rest) <= 0.25:
            return pk
        n_data = len(self.data)
        pol_sign = -1.0 if self.is_neg else 1.0
        peel_lo = max(foot_k, pk - max(2, int(round(0.0025 * self.fs))))
        peel_hi = min(n_data - 1, pk + max(4, int(round(0.0120 * self.fs))))
        if k + 1 < len(self.idx_arr):
            nxt_anchor = (
                max(0, self.event_sp_ov[k + 1][0] - 1) if (k + 1) in self.event_sp_ov else int(self.idx_arr[k + 1])
            )
            peel_hi = min(peel_hi, max(pk, (pk + nxt_anchor) // 2))
        peel_lo, peel_hi = _clamp_bounds_against_mask(pk, peel_lo, peel_hi, self.excl_arr)
        if peel_hi <= peel_lo:
            return pk
        y_peeled = pol_sign * (self.data[peel_lo : peel_hi + 1] - ref_c[peel_lo : peel_hi + 1])
        best_idx = peel_lo + int(np.argmax(y_peeled))
        cur_val = pol_sign * (float(self.data[pk]) - float(ref_c[pk]))
        return best_idx if float(np.max(y_peeled)) > cur_val + 0.02 else pk

    def _pull_and_prune_active_history(
        self,
        foot_k: int,
        h_obs: float,
        h_pred: float,
        fit_vals_list: List[List[float]],
        int_y_list: List[List[float]],
        ev_aucs_ms: List[float],
        ev_charges_s: List[float],
    ) -> None:
        """Pull unobserved tail envelope down to *foot_k* and prune expired non-overlapping history states."""
        pull_anchor = int(self.prev_state["pk_idx"]) if self.prev_state is not None else max(0, foot_k - 25)
        _pull_live_baseline_and_prior_fit_to_trough(
            self.time,
            self.live_bl,
            self.v_rest,
            self.is_neg,
            foot_k,
            h_obs,
            h_pred,
            self.prev_state,
            fit_vals_list,
            int_y_list,
            ev_aucs_ms,
            ev_charges_s,
            self.rec_map,
            dirty_hi=self._dirty_hi,
        )
        if not self.history_states:
            return
        active_prior: List[Dict[str, Any]] = []
        for st_old in self.history_states[:-1]:
            ext_old = st_old["ext_idx"]
            if len(ext_old) > 0 and int(ext_old[-1]) >= pull_anchor:
                _clamp_state_to_live_envelope(
                    self.time,
                    self.live_bl,
                    self.is_neg,
                    pull_anchor,
                    st_old,
                    fit_vals_list,
                    int_y_list,
                    ev_aucs_ms,
                    ev_charges_s,
                    self.rec_map,
                )
                active_prior.append(st_old)
        self.history_states = active_prior + [self.history_states[-1]]

    def _snapshot_event_baseline_curve(self, k: int, pk: int, foot_k: int, anchor_k: int) -> Any:
        """Return a compact ``_WindowedBaselineCurve`` covering the active non-resting window for event *k*."""
        n_data = len(self.data)
        snap_lo = max(0, min(foot_k, anchor_k) - int(round(0.500 * self.fs)) - 64)
        if self.rec_map and k in self.rec_map and "_lo_search" in self.rec_map[k]:
            snap_lo = min(snap_lo, max(0, int(self.rec_map[k]["_lo_search"]) - 16))
        snap_lo = min(snap_lo, self.seg_cursor)
        snap_hi = max(snap_lo, min(n_data, max(self._dirty_hi, pk + 1)))
        return _WindowedBaselineCurve(n_data, snap_lo, self.live_bl[snap_lo:snap_hi].copy(), self.v_rest)

    def prepare_event_baseline(
        self,
        k: int,
        fit_vals_list: List[List[float]],
        int_y_list: List[List[float]],
        ev_aucs_ms: List[float],
        ev_charges_s: List[float],
    ) -> Tuple[int, Any, float]:
        n_data = len(self.data)
        pk = int(self.idx_arr[k])
        anchor_k = max(0, self.event_sp_ov[k][0] - 1) if k in self.event_sp_ov else pk
        self._advance_unclaimed_spikes_before(anchor_k)

        lo_f = max(0, anchor_k - max(4, int(round(0.030 * self.fs))))
        if k > 0:
            prev_lim = (
                (self.event_sp_ov[k - 1][1] + 1) if (k - 1) in self.event_sp_ov else (int(self.idx_arr[k - 1]) + 1)
            )
            lo_f = max(lo_f, min(anchor_k, prev_lim))
        lo_f, _ = _clamp_bounds_against_mask(anchor_k, lo_f, anchor_k, self.excl_arr)
        pol_sign = -1.0 if self.is_neg else 1.0
        peel_seg = pol_sign * (self.data[lo_f : anchor_k + 1] - self.live_bl[lo_f : anchor_k + 1])
        foot_k = (lo_f + int(np.argmin(peel_seg))) if peel_seg.size > 0 else anchor_k
        if self.sharp_cut:
            _truncate_prior_sharp_cut_at_foot(
                self.time,
                self.live_bl,
                self.is_neg,
                foot_k,
                self.prev_state,
                fit_vals_list,
                int_y_list,
                ev_aucs_ms,
                ev_charges_s,
                self.rec_map,
            )
        h_obs = max(0.0, float(pol_sign * (self.data[foot_k] - self.v_rest)))
        h_pred = float(pol_sign * (self.live_bl[foot_k] - self.v_rest))
        if h_pred > h_obs + max(0.15, 0.6 * self.clean_rms):
            self._pull_and_prune_active_history(
                foot_k, h_obs, h_pred, fit_vals_list, int_y_list, ev_aucs_ms, ev_charges_s
            )

        ref_c = self._snapshot_event_baseline_curve(k, pk, foot_k, anchor_k)
        if self.rec_map and k in self.rec_map and "_lo_search" in self.rec_map[k]:
            rec_old = self.rec_map[k]
            rec_new = reconstruct_spiked_synaptic_event(
                self.data,
                self.time,
                self.fs,
                rec_old["_spike_ep"],
                "negative" if self.is_neg else "positive",
                ref_c,
                float(ref_c[pk]),
                int(rec_old["_lo_search"]),
                int(rec_old["_hi_search"]),
                float(rec_old.get("_noise_rms", self.clean_rms)),
                fallback_tau_d_ms=float(rec_old.get("_fallback_tau_d_ms", 25.0)),
                removal_mode=str(rec_old.get("_removal_mode", "Spike Tail Subtracted (Fit to Baseline)")),
                stim_onsets_s=self.stim_arr,
            )
            if rec_new is not None:
                self.rec_map[k] = rec_new
                pk = int(rec_new["peak_idx"])
                self.idx_arr[k] = pk
        else:
            raw_r = max(2, int(round(0.004 * self.fs)))
            r_lo, r_hi = _clamp_bounds_against_mask(
                pk, max(foot_k, pk - raw_r), min(n_data - 1, pk + raw_r), self.excl_arr
            )
            if r_hi >= r_lo:
                self.raw_summated_indices[k] = r_lo + int(np.argmax(pol_sign * self.data[r_lo : r_hi + 1]))
            pk = self._relocalize_peeled_peak(k, pk, foot_k, ref_c)
            self.idx_arr[k] = pk

        self.bundle["baseline_curves"][k] = ref_c
        self.bundle["local_baselines"][k] = float(ref_c[pk])
        end_seg = min(n_data, pk + 1)
        if end_seg > self.seg_cursor:
            self.cont_bl[self.seg_cursor : end_seg] = ref_c[self.seg_cursor : end_seg]
            self.seg_cursor = end_seg
        return pk, ref_c, float(ref_c[pk])

    def commit_event_tail(
        self,
        k: int,
        pk_idx: int,
        ref_c: Any,
        ext_idx: Optional[np.ndarray],
        g_ext: Optional[np.ndarray],
        td_ms: float,
        fit_list_pos: Optional[int],
        int_list_pos: Optional[int],
    ) -> None:
        if self.prev_state is not None:
            self.prev_state["ref_c_full"] = None
        if ext_idx is None or g_ext is None or len(ext_idx) < 2:
            self.prev_state = None
            return
        n_data = len(self.data)
        td_eff = float(td_ms) if (np.isfinite(td_ms) and td_ms > 0.2) else 20.0
        tail_start = int(pk_idx)
        is_prev_sharp = bool(
            self.rec_map and k in self.rec_map and self.rec_map[k].get("event_subtype") == "sharp_vertical_cut"
        )
        if is_prev_sharp and self.rec_map is not None:
            sp_ep = self.rec_map[k].get("_spike_ep", (0, pk_idx))
            tail_start = min(n_data - 1, max(tail_start, int(sp_ep[1]) + 1))
        g_tail = _build_full_trace_post_peak_tail(self.time, tail_start, ext_idx, g_ext, td_eff, bounded=True)
        tail_end = min(n_data, tail_start + len(g_tail))
        if tail_end > tail_start:
            delta_tail = -g_tail[: tail_end - tail_start] if self.is_neg else g_tail[: tail_end - tail_start]
            self.live_bl[tail_start:tail_end] = ref_c[tail_start:tail_end] + delta_tail
            self._dirty_hi = max(self._dirty_hi, tail_end)
        base_arr = ref_c[ext_idx]
        fit_abs = (base_arr - g_ext) if self.is_neg else (base_arr + g_ext)
        self.prev_state = {
            "ev_k": k,
            "pk_idx": tail_start,
            "ext_idx": ext_idx,
            "base_arr": base_arr,
            "fit_abs": fit_abs,
            "td_ms": td_eff,
            "fit_list_pos": fit_list_pos,
            "int_list_pos": int_list_pos,
            "is_sharp_cut": is_prev_sharp,
            "ref_c_full": ref_c if is_prev_sharp else None,
            "dirty_hi": self._dirty_hi,
        }
        self.history_states.append(self.prev_state)

    def finalize(self, include_overlays: bool = True) -> None:
        n_data = len(self.data)
        self._advance_unclaimed_spikes_before(n_data)
        if self.seg_cursor < n_data:
            self.cont_bl[self.seg_cursor :] = self.live_bl[self.seg_cursor :]
        self.bundle["continuous_baseline"] = self.cont_bl
        if include_overlays:
            seg_bx, seg_by = _build_extrapolated_baseline_segments(
                self.data,
                self.time,
                self.fs,
                self.idx_arr,
                self.v_rest,
                self.is_neg,
                self.bundle["baseline_curves"],
                self.event_sp_ov,
                self.excl_arr,
            )
            self.bundle["_baseline_curve_x"] = seg_bx
            self.bundle["_baseline_curve_y"] = seg_by
        else:
            self.bundle["_baseline_curve_x"] = None
            self.bundle["_baseline_curve_y"] = None


def characterize_detected_events(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    peak_indices: np.ndarray,
    polarity: str = "negative",
    local_baselines: Optional[np.ndarray] = None,
    baseline_curves: Optional[List[np.ndarray]] = None,
    stim_onsets_s: Optional[np.ndarray] = None,
    paired_stim: bool = False,
    max_rise_ms: float = 40.0,
    max_decay_ms: float = 100.0,
    fit_biexp: bool = True,
    exclusion_mask: Optional[np.ndarray] = None,
    extend_to_baseline: bool = False,
    reconstructed_map: Optional[Dict[int, Dict[str, Any]]] = None,
    baseline_bundle: Optional[Dict[str, Any]] = None,
    include_overlays: bool = True,
) -> Dict[str, Any]:
    """Compute complete per-event kinetics, AUCs, and Matplotlib Orange overlay segments.

    Characterises every detected synaptic event, evoked pulse, or waveform peak:
    peak time, raw peak, local baseline, baseline-subtracted amplitude, onset time,
    onset-to-peak latency, stimulus-to-peak latency (when ``stim_onsets_s`` is given),
    10-90% rise time, exponential ``tau_rise_ms``, 90-10% decay time, mono-/bi-exponential
    ``tau_decay_ms`` (``tau_fast_ms``, ``tau_slow_ms``), FWHM, AUC (``<unit>*ms``),
    and signed charge integral (``<unit>*s``), plus multi-event ``trace_overlay`` and
    ``fill_between`` coordinates so every detected event is highlighted on the plot.
    """
    nan = float("nan")
    n_data = len(data) if data is not None else 0
    idx_arr = np.asarray(peak_indices if peak_indices is not None else [], dtype=int)
    if n_data >= 2 and len(time) == n_data and idx_arr.size > 0:
        idx_arr = idx_arr[(idx_arr >= 0) & (idx_arr < n_data)]
    else:
        idx_arr = np.array([], dtype=int)

    n_ev = int(idx_arr.size)
    fs = float(sampling_rate) if (sampling_rate and sampling_rate > 0) else 10000.0
    is_neg = str(polarity).strip().lower() == "negative"
    stim_arr = (
        np.asarray(stim_onsets_s, dtype=float).ravel() if stim_onsets_s is not None else np.array([], dtype=float)
    )

    if local_baselines is not None and len(local_baselines) == n_ev:
        bl_arr = np.asarray(local_baselines, dtype=float)
    elif n_ev > 0:
        bl_mean = compute_local_pre_event_baseline(
            data, idx_arr, fs, pre_event_window_ms=3.0, polarity=polarity, baseline_method="pre_onset_mean"
        )
        bl_ext = compute_local_pre_event_baseline(
            data, idx_arr, fs, pre_event_window_ms=2.0, polarity=polarity, baseline_method="local_extrema"
        )
        raw_pks = data[idx_arr]
        amp_try = (bl_mean - raw_pks) if is_neg else (raw_pks - bl_mean)
        bl_arr = np.where(amp_try > 0.0, bl_mean, bl_ext)
    else:
        bl_arr = np.array([], dtype=float)

    max_rise_n = max(2, int(round((max_rise_ms / 1000.0) * fs)))
    max_decay_n = max(4, int(round((max_decay_ms / 1000.0) * fs)))
    use_nonlinear_fits = bool(fit_biexp) and (n_ev <= 500)
    ln9 = float(np.log(9.0))

    excl_arr = (
        np.asarray(exclusion_mask, dtype=bool)
        if (exclusion_mask is not None and len(exclusion_mask) == n_data)
        else None
    )
    clean_rms = 0.0
    if extend_to_baseline and n_data >= 4:
        clean_src = data[~excl_arr] if (excl_arr is not None and np.any(~excl_arr)) else data
        clean_rms, _ = find_quiescent_baseline_rms(clean_src, fs)
    ev_times: List[float] = []
    ev_peaks: List[float] = []
    ev_baselines: List[float] = []
    ev_amps: List[float] = []
    ev_fit_amps: List[float] = []
    ev_onsets_s: List[float] = []
    ev_ends_s: List[float] = []
    ev_stim_s: List[float] = []
    ev_stim_to_pk_ms: List[float] = []
    ev_onset_to_pk_ms: List[float] = []
    ev_rise_ms: List[float] = []
    ev_tau_rise_ms: List[float] = []
    ev_decay_ms: List[float] = []
    ev_tau_decay_ms: List[float] = []
    ev_tau_weighted_ms: List[float] = []
    ev_tau_fast_ms: List[float] = []
    ev_tau_slow_ms: List[float] = []
    ev_fwhm_ms: List[float] = []
    ev_aucs_ms: List[float] = []
    ev_charges_s: List[float] = []
    ev_types: List[str] = []

    win_starts_s: List[float] = []
    win_ends_s: List[float] = []
    int_x_list: List[List[float]] = []
    int_y_list: List[List[float]] = []
    int_base_list: List[List[float]] = []
    fit_times_list: List[List[float]] = []
    fit_vals_list: List[List[float]] = []
    running_taus: List[float] = [
        float(r["tau_decay_ms"])
        for r in (reconstructed_map or {}).values()
        if np.isfinite(float(r.get("tau_decay_ms", nan))) and float(r.get("tau_decay_ms", 0.0)) > 0.0
    ]

    sync_engine = _LiveExtrapSynchronizer(
        data, time, fs, idx_arr, is_neg, excl_arr, clean_rms, baseline_bundle, reconstructed_map, stim_arr
    )

    for k in range(n_ev):
        if sync_engine.active:
            pk, sync_ref, sync_bl = sync_engine.prepare_event_baseline(
                k, fit_vals_list, int_y_list, ev_aucs_ms, ev_charges_s
            )
            bl_arr[k] = sync_bl
            if baseline_curves is not None and k < len(baseline_curves):
                baseline_curves[k] = sync_ref
        else:
            pk = int(idx_arr[k])
        pk_t = float(time[pk])
        if reconstructed_map and k in reconstructed_map:
            rec = reconstructed_map[k]
            st_s, st_to_pk = _resolve_event_stim_onset(k, float(rec["peak_time_s"]), stim_arr, paired_stim)
            fit_pos_k: Optional[int] = None
            int_pos_k: Optional[int] = None
            if include_overlays:
                fit_pos_k = len(fit_vals_list)
                fit_times_list.append(rec["fit_times"])
                fit_vals_list.append(rec["fit_values"])
                if len(rec["fit_times"]) >= 2:
                    int_pos_k = len(int_y_list)
                    win_starts_s.append(float(rec["fit_times"][0]))
                    win_ends_s.append(float(rec["fit_times"][-1]))
                    int_x_list.append(rec["fit_times"])
                    int_y_list.append(rec["fit_values"])
                    int_base_list.append(rec["base_values"])
            elif len(rec["fit_times"]) >= 2:
                win_starts_s.append(float(rec["fit_times"][0]))
                win_ends_s.append(float(rec["fit_times"][-1]))
            ev_times.append(float(rec["peak_time_s"]))
            ev_peaks.append(float(rec["peak_value"]))
            ev_baselines.append(float(rec["baseline"]))
            ev_amps.append(float(rec["amplitude"]))
            ev_fit_amps.append(float(rec["fitted_amplitude"]))
            ev_onsets_s.append(float(rec["onset_time_s"]))
            ev_ends_s.append(float(rec["end_time_s"]))
            ev_stim_s.append(st_s)
            ev_stim_to_pk_ms.append(st_to_pk)
            ev_onset_to_pk_ms.append(float(rec["onset_to_peak_ms"]))
            ev_rise_ms.append(float(rec["rise_10_90_ms"]))
            ev_tau_rise_ms.append(float(rec["tau_rise_ms"]))
            ev_decay_ms.append(float(rec["decay_90_10_ms"]))
            ev_tau_decay_ms.append(float(rec["tau_decay_ms"]))
            ev_tau_weighted_ms.append(float(rec["tau_decay_ms"]))
            ev_tau_fast_ms.append(nan)
            ev_tau_slow_ms.append(nan)
            ev_fwhm_ms.append(float(rec["fwhm_ms"]))
            ev_aucs_ms.append(float(rec["auc_ms"]))
            ev_charges_s.append(float(rec["charge_s"]))
            ev_types.append(str(rec.get("event_subtype", "spike_tail_subtracted")))
            if sync_engine.active and baseline_curves is not None:
                sync_engine.commit_event_tail(
                    k,
                    int(rec["peak_idx"]),
                    baseline_curves[k],
                    rec.get("_ext_idx"),
                    rec.get("_g_ext"),
                    float(rec["tau_decay_ms"]),
                    fit_pos_k,
                    int_pos_k,
                )
            continue

        pk_raw = float(data[pk])
        bl_val = float(bl_arr[k])

        has_ref_curve = (
            baseline_curves is not None
            and k < len(baseline_curves)
            and baseline_curves[k] is not None
            and len(baseline_curves[k]) == n_data
        )
        ref_curve: Any = baseline_curves[k] if has_ref_curve else None
        ref_at_pk = float(ref_curve[pk]) if ref_curve is not None else bl_val
        amp = (ref_at_pk - pk_raw) if is_neg else (pk_raw - ref_at_pk)

        st_s, st_to_pk = _resolve_event_stim_onset(k, pk_t, stim_arr, paired_stim)

        lo_b = max(0, pk - max_rise_n)
        if k > 0:
            lo_b = max(lo_b, int(idx_arr[k - 1]) + 1)
        if np.isfinite(st_s):
            st_idx = min(n_data - 1, max(0, int(np.searchsorted(time, st_s, side="left"))))
            ref_at_st = float(ref_curve[st_idx]) if ref_curve is not None else bl_val
            y_at_st = (ref_at_st - float(data[st_idx])) if is_neg else (float(data[st_idx]) - ref_at_st)
            if y_at_st <= 0.20 * max(amp, 0.0):
                lo_b = max(lo_b, st_idx)

        hi_b = min(n_data - 1, pk + max_decay_n)
        if k + 1 < n_ev:
            hi_b = min(hi_b, max(pk + 1, int(idx_arr[k + 1]) - 1))
        if not extend_to_baseline and paired_stim and (k + 1) < stim_arr.size:
            next_st_idx = int(np.searchsorted(time, float(stim_arr[k + 1]), side="left"))
            if next_st_idx > pk:
                hi_b = min(hi_b, next_st_idx)
        lo_b, hi_b = _clamp_bounds_against_mask(pk, lo_b, hi_b, excl_arr)

        data_win = data[lo_b : hi_b + 1]
        time_win = time[lo_b : hi_b + 1]
        if ref_curve is not None:
            ref_win = ref_curve[lo_b : hi_b + 1]
            y_win = (ref_win - data_win) if is_neg else (data_win - ref_win)
        else:
            y_win = (bl_val - data_win) if is_neg else (data_win - bl_val)
        pk_rel = pk - lo_b
        hi_rel = hi_b - lo_b

        on_rel, on_t = _find_event_onset(y_win, time_win, pk_rel, 0, max(amp, 0.0))
        on_idx = lo_b + on_rel
        end_rel = (
            _find_clean_decay_limit(y_win, pk_rel, hi_rel, fs, clean_rms)
            if extend_to_baseline
            else _find_event_decay_end(y_win, pk_rel, hi_rel, fs)
        )
        end_idx = lo_b + end_rel
        end_t = float(time[end_idx])
        on_to_pk_ms = max(0.0, (pk_t - on_t) * 1000.0)

        t_rise = time[on_idx : pk + 1]
        y_rise = y_win[on_rel : pk_rel + 1]
        y_foot = max(0.0, float(y_rise[0])) if y_rise.size > 0 else 0.0
        span = amp - y_foot
        if y_rise.size >= 2 and span > 1e-12:
            t_r10 = _interp_upward_crossing(t_rise, y_rise, y_foot + 0.10 * span)
            t_r50 = _interp_upward_crossing(t_rise, y_rise, y_foot + 0.50 * span)
            t_r90 = _interp_upward_crossing(t_rise, y_rise, y_foot + 0.90 * span)
            r_10_90 = max(0.0, (t_r90 - t_r10) * 1000.0) if (np.isfinite(t_r10) and np.isfinite(t_r90)) else nan
            tau_r = _estimate_tau_rise_ms(t_rise, y_rise, y_foot, span, r_10_90, use_curve_fit=use_nonlinear_fits)
        else:
            t_r50, r_10_90, tau_r = nan, nan, nan

        t_dec = time[pk : end_idx + 1]
        y_dec = y_win[pk_rel : end_rel + 1]
        t_dec_ms = (t_dec - pk_t) * 1000.0 if t_dec.size > 0 else np.array([], dtype=float)
        if y_dec.size >= 2 and amp > 1e-12:
            t_d90 = _interp_downward_crossing(t_dec, y_dec, 0.90 * amp)
            t_d50 = _interp_downward_crossing(t_dec, y_dec, 0.50 * amp)
            t_d10 = _interp_downward_crossing(t_dec, y_dec, 0.10 * amp)
        else:
            t_d90, t_d50, t_d10 = nan, nan, nan

        tau_mono, tau_fast, tau_slow, tau_w_ev = nan, nan, nan, nan
        kin_rel_t: Optional[np.ndarray] = None
        kin_fit_v: Optional[np.ndarray] = None
        mono_p: Optional[Tuple[float, float]] = None
        bi_p: Optional[Tuple[float, float, float, float]] = None
        if use_nonlinear_fits and (end_idx - pk) >= 4 and amp > 1e-12:
            bound_end = min(n_data, (end_idx + 2) if float(y_win[end_rel]) <= 0.0 else (end_idx + 1))
            if bound_end <= hi_b + 1:
                y_fit_slice = y_win[pk_rel : (bound_end - lo_b)]
            else:
                d_fit = data[pk:bound_end]
                if ref_curve is not None:
                    r_fit = ref_curve[pk:bound_end]
                    y_fit_slice = (r_fit - d_fit) if is_neg else (d_fit - r_fit)
                else:
                    y_fit_slice = (bl_val - d_fit) if is_neg else (d_fit - bl_val)
            iso_seg = (bl_val - y_fit_slice) if is_neg else (bl_val + y_fit_slice)
            fit_win_ms = max(5.0, (end_t - pk_t) * 1000.0 + 1.0)
            kin = fit_biexponential_decay(iso_seg, 0, fs, bl_val, polarity=polarity, fit_window_ms=fit_win_ms)
            if kin["tau_mono_ms"] is not None and np.isfinite(kin["tau_mono_ms"]):
                tau_mono = float(kin["tau_mono_ms"])
                tau_w_ev = tau_mono
                mono_p = kin.get("_mono_params")
                if "_fit_rel_time_s" in kin and "_fit_values" in kin:
                    kin_rel_t = np.asarray(kin["_fit_rel_time_s"], dtype=float)
                    kin_fit_v = np.asarray(kin["_fit_values"], dtype=float)
            if kin["bi_exp_converged"]:
                tau_fast = float(kin["tau_fast_ms"])
                tau_slow = float(kin["tau_slow_ms"])
                if kin.get("tau_weighted_ms") is not None and np.isfinite(kin["tau_weighted_ms"]):
                    tau_w_ev = float(kin["tau_weighted_ms"])
                bi_p = kin.get("_bi_params")
        if not np.isfinite(tau_mono):
            tau_mono = _fast_weighted_decay_tau_ms(t_dec_ms, y_dec, amp)
        if not np.isfinite(tau_w_ev):
            tau_w_ev = tau_mono
        if np.isfinite(tau_mono) and tau_mono > 0.0:
            running_taus.append(float(tau_mono))

        tau_curve = (
            tau_mono
            if (np.isfinite(tau_mono) and tau_mono > 0.0)
            else ((float(np.median(running_taus)) if running_taus else 20.0) if extend_to_baseline else nan)
        )
        tau_r_curve = (
            tau_r
            if (np.isfinite(tau_r) and tau_r > 0.0)
            else (max(0.3, min(10.0, on_to_pk_ms * 0.45)) if extend_to_baseline else nan)
        )

        ft_seg, fv_seg, fit_amp_val, fit_idx_arr, fit_ypos_arr, rem_tail_ms, refined_td = _build_full_event_fit_curve(
            time,
            on_idx,
            pk,
            end_idx,
            is_neg,
            bl_val,
            ref_curve,
            y_foot,
            span,
            amp,
            tau_r_curve,
            tau_curve,
            kin_rel_t,
            kin_fit_v,
            extend_to_baseline=extend_to_baseline,
            mono_params=mono_p,
            bi_params=bi_p,
            y_rise_obs=(y_rise if (use_nonlinear_fits or n_ev <= 200) else None),
            y_dec_obs=(y_dec if use_nonlinear_fits else None),
            include_overlays=include_overlays,
        )
        if np.isfinite(refined_td) and refined_td > 0.0:
            tau_curve = float(refined_td)
        sub_fit_pos: Optional[int] = None
        if include_overlays and ft_seg:
            sub_fit_pos = len(fit_vals_list)
            fit_times_list.append(ft_seg)
            fit_vals_list.append(fv_seg)

        if np.isfinite(t_d90) and np.isfinite(t_d10) and t_d10 >= t_d90:
            d_90_10 = float((t_d10 - t_d90) * 1000.0)
        elif np.isfinite(tau_mono) and tau_mono > 0.0:
            d_90_10 = float(tau_mono * ln9)
        else:
            d_90_10 = nan

        fwhm = (
            float((t_d50 - t_r50) * 1000.0) if (np.isfinite(t_r50) and np.isfinite(t_d50) and t_d50 >= t_r50) else nan
        )

        sub_int_pos: Optional[int] = None
        if extend_to_baseline and fit_idx_arr is not None and fit_ypos_arr is not None and len(fit_idx_arr) >= 2:
            t_ext_arr = time[fit_idx_arr]
            auc_pos_ms = float(np.trapezoid(fit_ypos_arr, t_ext_arr) * 1000.0 + rem_tail_ms)
            signed_charge_s = (-auc_pos_ms if is_neg else auc_pos_ms) / 1000.0
            end_t = float(t_ext_arr[-1])
            win_starts_s.append(float(time[min(on_idx, end_idx)]))
            win_ends_s.append(float(time[max(on_idx, end_idx)]))
            if include_overlays:
                ref_ext_arr = (
                    ref_curve[fit_idx_arr] if ref_curve is not None else np.full(len(fit_idx_arr), bl_val, dtype=float)
                )
                sub_int_pos = len(int_y_list)
                int_x_list.append(ft_seg)
                int_y_list.append(fv_seg)
                int_base_list.append(ref_ext_arr.tolist())
        else:
            s_i = min(on_idx, end_idx)
            e_i = max(s_i + 1, min(n_data - 1, end_idx))
            seg_t = time[s_i : e_i + 1]
            seg_raw = data[s_i : e_i + 1]
            seg_ref = ref_curve[s_i : e_i + 1] if ref_curve is not None else np.full(len(seg_t), bl_val, dtype=float)
            if amp > 0.0 and len(seg_t) >= 2:
                signed_charge_s = float(np.trapezoid(seg_raw - seg_ref, seg_t))
                seg_y_pos = (seg_ref - seg_raw) if is_neg else (seg_raw - seg_ref)
                auc_pos_ms = float(np.trapezoid(np.maximum(0.0, seg_y_pos), seg_t) * 1000.0)
                win_starts_s.append(float(seg_t[0]))
                win_ends_s.append(float(seg_t[-1]))
                if include_overlays:
                    int_x_list.append(seg_t.tolist())
                    int_y_list.append(seg_raw.tolist())
                    int_base_list.append(seg_ref.tolist())
            else:
                signed_charge_s, auc_pos_ms = 0.0, 0.0

        ev_times.append(pk_t)
        ev_peaks.append(pk_raw)
        ev_baselines.append(ref_at_pk)
        ev_amps.append(amp)
        ev_fit_amps.append(fit_amp_val)
        ev_onsets_s.append(on_t)
        ev_ends_s.append(end_t)
        ev_stim_s.append(st_s)
        ev_stim_to_pk_ms.append(st_to_pk)
        ev_onset_to_pk_ms.append(on_to_pk_ms)
        ev_rise_ms.append(r_10_90)
        ev_tau_rise_ms.append(tau_r)
        ev_decay_ms.append(d_90_10)
        ev_tau_decay_ms.append(tau_mono)
        ev_tau_weighted_ms.append(tau_w_ev)
        ev_tau_fast_ms.append(tau_fast)
        ev_tau_slow_ms.append(tau_slow)
        ev_fwhm_ms.append(fwhm)
        ev_aucs_ms.append(auc_pos_ms)
        ev_charges_s.append(signed_charge_s)
        ev_types.append("subthreshold")
        if sync_engine.active and ref_curve is not None:
            sync_engine.commit_event_tail(
                k, pk, ref_curve, fit_idx_arr, fit_ypos_arr, tau_curve, sub_fit_pos, sub_int_pos
            )

    if sync_engine.active:
        sync_engine.finalize(include_overlays=include_overlays)

    m_rise, sd_rise = _finite_mean_sd(ev_rise_ms)
    m_trise, sd_trise = _finite_mean_sd(ev_tau_rise_ms)
    m_dec, sd_dec = _finite_mean_sd(ev_decay_ms)
    m_tdec, sd_tdec = _finite_mean_sd(ev_tau_decay_ms)
    m_tw, sd_tw = _finite_mean_sd(ev_tau_weighted_ms)
    m_tfast, _ = _finite_mean_sd(ev_tau_fast_ms)
    m_tslow, _ = _finite_mean_sd(ev_tau_slow_ms)
    m_fwhm, _ = _finite_mean_sd(ev_fwhm_ms)
    m_on2pk, _ = _finite_mean_sd(ev_onset_to_pk_ms)
    m_st2pk, sd_st2pk = _finite_mean_sd(ev_stim_to_pk_ms)
    m_auc, sd_auc = _finite_mean_sd(ev_aucs_ms)
    m_chg, _ = _finite_mean_sd(ev_charges_s)
    m_loc_amp, _ = _finite_mean_sd(ev_amps)
    med_loc_amp, iqr_loc_amp = _finite_median_iqr(ev_amps)
    m_fit_amp, _ = _finite_mean_sd(ev_fit_amps)
    tot_auc = float(np.nansum(ev_aucs_ms)) if ev_aucs_ms else nan

    summary: Dict[str, Any] = {
        "mean_local_amplitude": m_loc_amp,
        "median_local_amplitude": med_loc_amp,
        "local_amplitude_iqr": iqr_loc_amp,
        "mean_fitted_amplitude": m_fit_amp,
        "mean_onset_to_peak_ms": m_on2pk,
        "mean_rise_time_ms": m_rise,
        "rise_time_sd_ms": sd_rise,
        "mean_tau_rise_ms": m_trise,
        "tau_rise_sd_ms": sd_trise,
        "mean_decay_time_ms": m_dec,
        "decay_time_sd_ms": sd_dec,
        "mean_tau_decay_ms": m_tdec,
        "tau_decay_sd_ms": sd_tdec,
        "mean_tau_weighted_ms": m_tw,
        "tau_weighted_sd_ms": sd_tw,
        "tau_mono_ms": m_tdec,
        "tau_fast_ms": m_tfast,
        "tau_slow_ms": m_tslow,
        "mean_fwhm_ms": m_fwhm,
        "mean_auc": m_auc,
        "auc_sd": sd_auc,
        "total_auc": tot_auc,
        "mean_event_charge": m_chg,
    }
    if np.isfinite(m_st2pk):
        summary["mean_stim_to_peak_ms"] = m_st2pk
        summary["stim_to_peak_sd_ms"] = sd_st2pk

    v_rest_ref = float((baseline_bundle or {}).get("resting_baseline", bl_arr[0] if n_ev > 0 else 0.0))
    pol_sign = -1.0 if is_neg else 1.0
    raw_sum_times: List[float] = []
    raw_sum_peaks: List[float] = []
    peeled_rest_peaks: List[float] = []
    for k_i in range(n_ev):
        raw_i = (
            int(sync_engine.raw_summated_indices[k_i])
            if (sync_engine.active and k_i < len(sync_engine.raw_summated_indices))
            else int(idx_arr[k_i])
        )
        raw_i = max(0, min(n_data - 1, raw_i))
        if reconstructed_map and k_i in reconstructed_map:
            raw_sum_times.append(float(ev_times[k_i]))
            raw_sum_peaks.append(float(ev_peaks[k_i]))
        else:
            raw_sum_times.append(float(time[raw_i]))
            raw_sum_peaks.append(float(data[raw_i]))
        peeled_rest_peaks.append(float(v_rest_ref + pol_sign * float(ev_amps[k_i])))

    arrays_dict: Dict[str, Any] = {
        "event_times": ev_times,
        "event_peaks": ev_peaks,
        "event_raw_summated_times_s": raw_sum_times,
        "event_raw_summated_peaks": raw_sum_peaks,
        "event_peeled_rest_peaks": peeled_rest_peaks,
        "event_baselines": ev_baselines,
        "event_local_amplitudes": ev_amps,
        "event_fitted_amplitudes": ev_fit_amps,
        "event_onset_times_s": ev_onsets_s,
        "event_end_times_s": ev_ends_s,
        "event_onset_to_peak_ms": ev_onset_to_pk_ms,
        "event_rise_times_ms": ev_rise_ms,
        "event_tau_rise_ms": ev_tau_rise_ms,
        "event_decay_times_ms": ev_decay_ms,
        "event_tau_decay_ms": ev_tau_decay_ms,
        "event_tau_weighted_ms": ev_tau_weighted_ms,
        "event_fwhm_ms": ev_fwhm_ms,
        "event_aucs": ev_aucs_ms,
        "event_charges": ev_charges_s,
        "event_types": ev_types,
    }
    if any(np.isfinite(v) for v in ev_tau_fast_ms):
        arrays_dict["event_tau_fast_ms"] = ev_tau_fast_ms
        arrays_dict["event_tau_slow_ms"] = ev_tau_slow_ms
    if any(np.isfinite(v) for v in ev_stim_to_pk_ms):
        arrays_dict["event_stim_onsets_s"] = ev_stim_s
        arrays_dict["event_stim_to_peak_ms"] = ev_stim_to_pk_ms

    overlays_dict: Dict[str, Any] = {
        "_event_times": ev_times,
        "_event_peaks": ev_peaks,
        "_event_types": ev_types,
        "_local_baselines": ev_baselines,
        "_local_amplitudes": ev_amps,
        "_event_charges": ev_charges_s,
        "_event_window_starts_s": win_starts_s,
        "_event_window_ends_s": win_ends_s,
        "_event_int_x": int_x_list if int_x_list else None,
        "_event_int_y": int_y_list if int_y_list else None,
        "_event_int_base": int_base_list if int_base_list else None,
        "_event_fit_times": fit_times_list if fit_times_list else None,
        "_event_fit_values": fit_vals_list if fit_vals_list else None,
    }
    return {"summary": summary, "arrays": arrays_dict, "overlays": overlays_dict}


# ---------------------------------------------------------------------------
# Paired-Pulse Ratio with Residual Decay Subtraction
# ---------------------------------------------------------------------------


def _fit_p1_decay_residual(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    peak1_idx: int,
    s2_t: float,
    global_baseline: float,
    sample_rate: float,
    eval_t: Optional[float] = None,
) -> Tuple[float, float]:
    """Fit P1 decay tail (bi-exp, mono-exp fallback) and predict residual at P2 peak (*eval_t*, fallback *s2_t*)."""
    nan = float("nan")
    # Guard against negative max_decay_samples when stim2 is very close to peak1
    time_to_s2_samples = int((s2_t - time[peak1_idx]) * sample_rate) - 1
    max_decay_samples = min(int(0.2 * sample_rate), max(4, time_to_s2_samples))
    decay_end_idx = min(peak1_idx + max_decay_samples, len(data) - 1)

    if decay_end_idx <= peak1_idx + 3:
        return 0.0, nan

    t_decay = time[peak1_idx:decay_end_idx] - time[peak1_idx]
    i_decay = data[peak1_idx:decay_end_idx] - global_baseline
    target_t = float(eval_t) if (eval_t is not None and np.isfinite(eval_t) and eval_t >= s2_t) else float(s2_t)
    t_at_eval = max(0.0, target_t - float(time[peak1_idx]))

    A0 = float(i_decay[0]) if i_decay.size > 0 else 1.0
    tau_guess = float(t_decay[-1] / 3.0) if t_decay[-1] > 0 else 0.01

    # ------------------------------------------------------------------
    # Attempt 1: bi-exponential  A_f*exp(-t/tau_f) + A_s*exp(-t/tau_s)
    # ------------------------------------------------------------------
    def _bi_exp_ppr(t, A_f, tau_f, A_s, tau_s):
        return A_f * np.exp(-t / tau_f) + A_s * np.exp(-t / tau_s)

    if len(t_decay) >= 8:
        tau_fast_guess = tau_guess * 0.2
        tau_slow_guess = tau_guess
        p0_bi = [A0 * 0.6, tau_fast_guess, A0 * 0.4, tau_slow_guess]
        amp_lim = max(abs(A0) * 5.0, 1.0)
        if A0 >= 0.0:
            bounds_bi = (
                [0.0, 1e-5, 0.0, 1e-4],
                [amp_lim, max(tau_guess * 2.0, 2e-5), amp_lim, 2.0],
            )
        else:
            bounds_bi = (
                [-amp_lim, 1e-5, -amp_lim, 1e-4],
                [0.0, max(tau_guess * 2.0, 2e-5), 0.0, 2.0],
            )
        try:
            popt_bi, _ = curve_fit(
                _bi_exp_ppr,
                t_decay,
                i_decay,
                p0=p0_bi,
                bounds=bounds_bi,
                maxfev=4000,
            )
            A_f, tau_f, A_s, tau_s = popt_bi
            residual_at_p2 = float(_bi_exp_ppr(t_at_eval, *popt_bi))
            total_amp = abs(A_f) + abs(A_s)
            if total_amp > 1e-12:
                tau_dominant_ms = (abs(A_f) * tau_f + abs(A_s) * tau_s) / total_amp * 1000.0
            else:
                tau_dominant_ms = tau_guess * 1000.0
            log.debug("PPR: bi-exp decay fit converged (tau_f=%.2f ms, tau_s=%.2f ms).", tau_f * 1000, tau_s * 1000)
            return residual_at_p2, float(tau_dominant_ms)
        except (RuntimeError, ValueError):
            log.debug("PPR: bi-exp decay fit did not converge; falling back to mono-exp.")

    # ------------------------------------------------------------------
    # Attempt 2 (fallback): mono-exponential  A*exp(-t/tau)
    # ------------------------------------------------------------------
    def _mono_exp_ppr(t, A, tau):
        return A * np.exp(-t / tau)

    p0 = [A0, tau_guess]
    try:
        popt, _ = curve_fit(
            _mono_exp_ppr,
            t_decay,
            i_decay,
            p0=p0,
            bounds=([-np.inf, 1e-4], [np.inf, 2.0]),
            maxfev=2000,
        )
        tau_p1_ms = float(popt[1]) * 1000.0
        residual_at_p2 = float(_mono_exp_ppr(t_at_eval, *popt))
        return residual_at_p2, tau_p1_ms
    except (RuntimeError, ValueError):
        log.debug("PPR: mono-exp decay fit did not converge; using zero residual.")
        return 0.0, nan


def _measure_ppr_peak(
    data: np.ndarray,
    time: np.ndarray,
    onset_s: float,
    baseline: float,
    resp_samples: int,
    polarity: str,
) -> Tuple[float, int]:
    """Return (amplitude, peak_index) relative to *baseline* in a post-onset window."""
    nan = float("nan")
    onset_idx = int(np.searchsorted(time, onset_s, side="left"))
    end_idx = min(onset_idx + resp_samples, len(data))
    if onset_idx >= end_idx:
        return nan, onset_idx
    segment = data[onset_idx:end_idx]
    if polarity == "negative":
        rel_idx = int(np.argmin(segment))
    else:
        rel_idx = int(np.argmax(segment))
    peak_idx = onset_idx + rel_idx
    amp = float(data[peak_idx]) - float(baseline)
    return amp, peak_idx


def calculate_paired_pulse_ratio(
    data: np.ndarray,
    time: np.ndarray,
    stimulus_onsets_s: np.ndarray,
    sample_rate: float,
    response_window_ms: float = 20.0,
    polarity: str = "negative",
) -> Dict[str, Any]:
    """Calculate the Paired-Pulse Ratio (PPR) with residual decay correction.

    A naive amplitude ratio (P2/P1) is contaminated by the unresolved decay
    tail of the first response.  This function:

    1. Fits a mono-exponential decay to the P1 tail.
    2. Evaluates the fitted tail at the P2 onset to obtain the *residual*
       baseline offset.
    3. Measures P2 amplitude relative to the corrected (residual-subtracted)
       baseline instead of the global baseline.

    PPR = A2_corrected / A1

    Parameters
    ----------
    data : np.ndarray
        1-D signal array (pA or mV).
    time : np.ndarray
        1-D time array (seconds), same length as *data*.
    stimulus_onsets_s : np.ndarray
        1-D array of stimulus onset times (seconds).  At least two are required.
    sample_rate : float
        Sampling rate (Hz).
    response_window_ms : float
        Duration (ms) of the post-stimulus window searched for the peak.
    polarity : str
        ``"negative"`` for inward currents/hyperpolarisations;
        ``"positive"`` for depolarisations.

    Returns
    -------
    dict
        Keys:

        - ``ppr``                  – corrected P2/P1 amplitude ratio
        - ``ppr_naive``            – uncorrected P2/P1 ratio (no residual subtraction)
        - ``amplitude_p1``         – P1 amplitude relative to pre-stimulus baseline
        - ``amplitude_p2_corrected`` – P2 amplitude after residual subtraction
        - ``amplitude_p2_naive``   – P2 amplitude relative to global baseline
        - ``residual_at_p2``       – predicted P1 tail amplitude at P2 onset
        - ``tau_p1_ms``            – time constant of the P1 decay fit (ms)
        - ``interpulse_interval_ms`` – interval between S1 and S2 (ms)
        - ``error``                – error message string when calculation fails
    """
    nan = float(np.nan)
    result: Dict[str, Any] = {
        "ppr": nan,
        "ppr_naive": nan,
        "amplitude_p1": nan,
        "amplitude_p2_corrected": nan,
        "amplitude_p2_naive": nan,
        "residual_at_p2": nan,
        "tau_p1_ms": nan,
        "interpulse_interval_ms": nan,
        "error": None,
    }

    if len(stimulus_onsets_s) < 2:
        result["error"] = "Need at least 2 stimulus onsets for PPR."
        return result

    resp_samples = max(2, int(response_window_ms / 1000.0 * sample_rate))

    def _measure_peak(onset_s: float, baseline: float, max_samples: Optional[int] = None) -> Tuple[float, int]:
        eff_samples = min(resp_samples, max_samples) if (max_samples is not None and max_samples > 0) else resp_samples
        return _measure_ppr_peak(data, time, onset_s, baseline, eff_samples, polarity)

    try:
        s1_t = float(stimulus_onsets_s[0])
        s2_t = float(stimulus_onsets_s[1])
        isi_ms = (s2_t - s1_t) * 1000.0
        result["interpulse_interval_ms"] = isi_ms

        # Pre-S1 baseline (5 ms before S1)
        base_mask = (time >= s1_t - 0.005) & (time < s1_t)
        if not np.any(base_mask):
            result["error"] = "No pre-S1 baseline samples."
            return result
        global_baseline = float(np.mean(data[base_mask]))

        # P1 amplitude (clamped strictly before S2 onset so short-ISI P2 never contaminates P1)
        s1_idx = int(np.searchsorted(time, s1_t, side="left"))
        s2_idx = int(np.searchsorted(time, s2_t, side="left"))
        p1_cap = max(1, s2_idx - s1_idx) if s2_idx > s1_idx else resp_samples
        amp_p1, peak1_idx = _measure_peak(s1_t, global_baseline, max_samples=p1_cap)
        if np.isnan(amp_p1) or abs(amp_p1) < 1e-12:
            result["error"] = "P1 amplitude is zero or NaN."
            return result
        result["amplitude_p1"] = amp_p1

        # Naive P2 amplitude (no correction)
        amp_p2_naive, peak2_idx = _measure_peak(s2_t, global_baseline)
        result["amplitude_p2_naive"] = amp_p2_naive
        if abs(amp_p1) >= 1e-12:
            result["ppr_naive"] = float(amp_p2_naive / amp_p1)

        # ------------------------------------------------------------------ #
        # Fit exponential decay to P1 tail to predict residual at P2 peak    #
        # ------------------------------------------------------------------ #
        eval_t_p2 = float(time[peak2_idx]) if 0 <= peak2_idx < len(time) else s2_t
        residual_at_p2, tau_p1_ms = _fit_p1_decay_residual(
            data, time, peak1_idx, s2_t, global_baseline, sample_rate, eval_t=eval_t_p2
        )
        if not np.isnan(tau_p1_ms):
            result["tau_p1_ms"] = tau_p1_ms

        result["residual_at_p2"] = residual_at_p2

        # Corrected P2 amplitude: subtract the predicted residual at P2 peak
        amp_p2_corrected = float(amp_p2_naive - residual_at_p2)
        result["amplitude_p2_corrected"] = amp_p2_corrected

        if abs(amp_p1) >= 1e-12:
            result["ppr"] = float(amp_p2_corrected / amp_p1)

    except (ValueError, TypeError, IndexError) as e:
        result["error"] = str(e)
        log.warning("calculate_paired_pulse_ratio: %s", e)

    return result


def _merge_slow_floor_burst_peaks(
    peaks: np.ndarray,
    clean_src: np.ndarray,
    fs: float,
    rolling_baseline_window_ms: Optional[float],
    is_negative: bool,
    min_prominence: float,
    abs_threshold: float,
    distance_samples: int,
    min_width_samples: int,
) -> np.ndarray:
    """Recover summating burst events suppressed when a short rolling median rises into the burst."""
    if rolling_baseline_window_ms is None or not (0.0 < float(rolling_baseline_window_ms) < 400.0):
        return peaks
    if len(clean_src) < 7:
        return peaks
    from scipy.ndimage import median_filter

    fast_n = max(3, int((float(rolling_baseline_window_ms) / 1000.0) * fs) | 1)
    slow_n = min(
        len(clean_src) if len(clean_src) % 2 == 1 else len(clean_src) - 1, max(fast_n * 5, int(0.500 * fs)) | 1
    )
    if slow_n <= fast_n or slow_n < 5:
        return peaks
    slow_bl = median_filter(clean_src, size=slow_n)
    slow_work = -(clean_src - slow_bl) if is_negative else (clean_src - slow_bl)
    slow_pks, _ = signal.find_peaks(
        slow_work,
        prominence=min_prominence,
        height=abs_threshold,
        distance=distance_samples,
        width=min_width_samples,
    )
    if len(slow_pks) == 0:
        return peaks
    aux_merge_dist = max(distance_samples, int(round(0.0035 * max(1000.0, float(fs)))))
    merged = list(peaks.tolist())
    for sp in slow_pks.tolist():
        if not merged or int(np.min(np.abs(np.asarray(merged, dtype=int) - int(sp)))) >= aux_merge_dist:
            merged.append(int(sp))
    return np.asarray(sorted(merged), dtype=int)


def _discover_inflection_candidates(
    seg_raw: np.ndarray,
    r0: int,
    kept_raw: List[int],
    min_edge: int,
    snap_r: int,
    fs_eff: float,
    abs_threshold: float,
    cand_dist: int,
) -> List[Tuple[int, int, int, str]]:
    """Find non-reversing concave-downward inflection domes via prominent positive peaks in ``dV/dt``."""
    n_seg = len(seg_raw)
    if n_seg < max(12, int(round(0.012 * fs_eff))):
        return []
    k_dv = max(5, int(round(0.0022 * fs_eff)) | 1)
    seg_dv = _edge_padded_smooth(_edge_padded_smooth(seg_raw, k_dv), k_dv)
    dv_ms = np.gradient(seg_dv) * (fs_eff / 1000.0)
    noise_dv, _ = find_quiescent_baseline_rms(dv_ms, fs_eff, window_ms=20.0)
    if noise_dv <= 0.0:
        noise_dv = max(1e-6, float(median_abs_deviation(dv_ms, scale="normal")))
    dv_prom = max(6.0 * noise_dv, 0.025 * abs_threshold)
    flat_pks, _ = signal.find_peaks(dv_ms, prominence=dv_prom, distance=cand_dist)
    if len(flat_pks) == 0:
        return []

    d2v = np.gradient(dv_ms)
    look_st = max(6, int(round(0.026 * fs_eff)))
    min_plunge_n = max(3, int(round(0.0020 * fs_eff)))
    inflections: List[Tuple[int, int, int, str]] = []
    for f_val in flat_pks.tolist():
        i_flat = int(f_val)
        hi_st = min(n_seg, i_flat + look_st)
        if hi_st <= i_flat + min_plunge_n:
            continue
        i_steep = i_flat + int(np.argmin(dv_ms[i_flat:hi_st]))
        if i_steep < i_flat + min_plunge_n or float(dv_ms[i_flat] - dv_ms[i_steep]) < dv_prom:
            continue
        if any((i_flat - snap_r) <= pr <= (i_steep + snap_r) for pr in kept_raw):
            continue
        i_dome = i_flat + int(np.argmin(d2v[i_flat : i_steep + 1]))
        if i_dome >= min_edge:
            inflections.append((r0 + i_dome, r0 + i_flat, r0 + i_steep, "inflection"))
    return inflections


def _discover_segment_candidates(
    seg_raw: np.ndarray,
    r0: int,
    has_left_mask: bool,
    fs_eff: float,
    noise_sd: float,
    abs_threshold: float,
    cand_dist: int,
    min_width_samples: int,
) -> List[Tuple[int, int, int, str]]:
    """Find all local raw maxima and non-reversing concave-downward inflection domes in ``seg_raw``."""
    n_seg = len(seg_raw)
    if n_seg < max(5, min_width_samples + 2):
        return []
    k_sm = max(1, min(11, int(round(0.0005 * fs_eff))))
    seg_sm = _edge_padded_smooth(seg_raw, k_sm)
    snap_r = max(2, int(round(0.0009 * fs_eff)))
    min_edge = max(3, int(round(0.0017 * fs_eff))) if has_left_mask else 0
    low_prom = max(2.2 * noise_sd, min(0.08 * abs_threshold, 0.15))

    raw_pks, _ = signal.find_peaks(seg_sm, prominence=low_prom, distance=cand_dist, width=min_width_samples)
    out: List[Tuple[int, int, int, str]] = []
    kept_raw: List[int] = []
    for p_val in raw_pks.tolist():
        p_rel = int(p_val)
        if p_rel >= min_edge:
            kept_raw.append(p_rel)
            out.append((r0 + p_rel, r0 + max(0, p_rel - snap_r), r0 + min(n_seg - 1, p_rel + snap_r), "raw_max"))
    out.extend(
        _discover_inflection_candidates(seg_raw, r0, kept_raw, min_edge, snap_r, fs_eff, abs_threshold, cand_dist)
    )
    return out


def _advance_spike_tails_into_bg(
    runs: List[Tuple[int, int]],
    sp_cursor: int,
    upto_idx: int,
    sm_or: np.ndarray,
    bg_exc: np.ndarray,
    sp_taus_ms: List[float],
    adp_cap: float,
    rest_v: float,
    fs_eff: float,
) -> Tuple[int, float]:
    """Commit intrinsic bare-spike exponential fall-off curves for all spikes ending before ``upto_idx``."""
    n_data = len(sm_or)
    pre_win = max(8, int(round(0.045 * fs_eff)))
    last_pre_floor = rest_v
    while sp_cursor < len(runs) and runs[sp_cursor][1] < upto_idx:
        s_j, e_j = runs[sp_cursor]
        prev_e = (runs[sp_cursor - 1][1] + 1) if sp_cursor > 0 else 0
        pre_lo = max(0, prev_e, s_j - pre_win)
        if s_j > pre_lo + 2:
            peeled_pre = sm_or[pre_lo:s_j] - bg_exc[pre_lo:s_j]
            last_pre_floor = float(np.percentile(peeled_pre, 15))
        else:
            last_pre_floor = rest_v
        post_s = min(n_data - 1, e_j + 1)
        raw_sh = max(0.0, float(sm_or[post_s]) - last_pre_floor)
        y_sh = min(raw_sh, adp_cap) if np.isfinite(adp_cap) else raw_sh
        exc_sp = max(0.0, y_sh - float(bg_exc[post_s]))
        if exc_sp > 0.0:
            tau_n = max(8.0, (sp_taus_ms[sp_cursor] / 1000.0) * fs_eff)
            span_n = min(n_data - post_s, max(16, int(round(5.5 * tau_n))))
            bg_exc[post_s : post_s + span_n] += exc_sp * np.exp(-np.arange(span_n, dtype=float) / tau_n)
        sp_cursor += 1
    return sp_cursor, last_pre_floor


def _localize_candidate_peak_and_foot(
    cand: Tuple[int, int, int, str],
    seg_lo: int,
    seg_hi: int,
    raw_or: np.ndarray,
    sm_or: np.ndarray,
    bg_exc: np.ndarray,
    prev_acc_pk: int,
    fs_eff: float,
    noise_sd: float,
    foot_look_n: int,
    snap_r: int,
) -> Tuple[int, int, int, bool]:
    """Return ``(pk_idx, foot_idx, raw_tr, has_interior_tr)`` on ``sm_or - bg_exc``."""
    _, ref_lo, ref_hi, kind = cand
    c_lo = max(seg_lo, min(seg_hi, ref_lo))
    c_hi = max(c_lo, min(seg_hi, ref_hi))
    if kind == "seed" and float(bg_exc[cand[0]]) <= 2.5 * noise_sd:
        pk_idx = int(cand[0])
    elif kind == "inflection":
        p_sm = c_lo + int(np.argmax(sm_or[c_lo : c_hi + 1] - bg_exc[c_lo : c_hi + 1]))
        s0, s1 = max(c_lo, p_sm - snap_r), min(c_hi + 1, p_sm + snap_r + 1)
        pk_idx = s0 + int(np.argmax(raw_or[s0:s1] - bg_exc[s0:s1]))
    else:
        pk_idx = c_lo + int(np.argmax(raw_or[c_lo : c_hi + 1] - bg_exc[c_lo : c_hi + 1]))

    prev_floor = (prev_acc_pk + 1) if (prev_acc_pk >= seg_lo and prev_acc_pk < pk_idx) else seg_lo
    left_b = min(pk_idx, max(seg_lo, prev_floor, pk_idx - foot_look_n))
    raw_tr = left_b + int(np.argmin(sm_or[left_b : pk_idx + 1])) if pk_idx > left_b + 2 else left_b
    has_interior_tr = False
    if kind == "raw_max" and raw_tr > seg_lo + max(3, int(round(0.0025 * fs_eff))):
        has_interior_tr = True
        left_b = min(pk_idx, max(left_b, raw_tr - max(4, int(round(0.0040 * fs_eff)))))
    elif kind == "inflection" and c_lo > seg_lo + max(6, int(round(0.011 * fs_eff))):
        has_interior_tr = True
        raw_tr = c_lo
        left_b = min(pk_idx, max(left_b, c_lo - max(6, int(round(0.0075 * fs_eff)))))
    foot_idx = left_b + int(np.argmin(sm_or[left_b : pk_idx + 1] - bg_exc[left_b : pk_idx + 1]))
    return pk_idx, foot_idx, raw_tr, has_interior_tr


def _cap_interior_local_rise(
    local_rise: float,
    has_interior_tr: bool,
    raw_tr: int,
    seg_lo: int,
    foot_idx: int,
    pk_idx: int,
    sm_or: np.ndarray,
    fs_eff: float,
) -> float:
    """Bound post-trough rise using pre-foot downward slope so slow tail mismatches cannot inflate wobbles."""
    if not has_interior_tr or raw_tr <= seg_lo + max(6, int(round(0.005 * fs_eff))):
        return local_rise
    sl_hi = max(seg_lo + 1, foot_idx)
    sl_lo = max(seg_lo, sl_hi - max(4, int(round(0.006 * fs_eff))))
    if sl_hi <= sl_lo:
        return local_rise
    pre_drop_per_samp = max(0.0, (float(sm_or[sl_lo]) - float(sm_or[sl_hi])) / float(sl_hi - sl_lo))
    raw_rise_tr = max(0.0, float(sm_or[pk_idx] - sm_or[raw_tr]))
    return min(local_rise, raw_rise_tr + 1.20 * pre_drop_per_samp * float(pk_idx - foot_idx))


def _fit_peeled_event_tail(
    y_dec_seg: np.ndarray,
    dec_rel: int,
    dt_dec_ms: float,
    pk_idx: int,
    foot_idx: int,
    n_data: int,
    fs_eff: float,
) -> np.ndarray:
    """Fit regularized post-peak rounded-crest decay tail ``g_tail`` for sequential peeling."""
    y_fit = y_dec_seg[: dec_rel + 1]
    t_fit_ms = np.arange(len(y_fit), dtype=float) * (1000.0 / fs_eff)
    amp_fit = max(1e-6, float(y_fit[0]))
    tau_ev = _fast_weighted_decay_tau_ms(t_fit_ms, y_fit, amp_fit) if len(y_fit) >= 5 else 22.0
    if not np.isfinite(tau_ev) or tau_ev <= 0.5:
        tau_ev = 22.0
    if len(y_fit) >= 4 and float(y_fit[-1]) > 0.35 * amp_fit and dt_dec_ms < 45.0:
        tau_ev = min(float(tau_ev), 38.0)
    tau_ev = float(np.clip(tau_ev, 1.5, 160.0))
    rise_ms = max(0.6, (pk_idx - foot_idx) * 1000.0 / fs_eff)
    tail_n = min(n_data - pk_idx, max(12, int(round(5.0 * (tau_ev / 1000.0) * fs_eff))))
    dt_tail_ms = np.arange(tail_n, dtype=float) * (1000.0 / fs_eff)
    return amp_fit * _eval_rounded_crest_kernel(dt_tail_ms, tau_ev, rise_ms)


def _check_peeled_amplitude_gate(
    kind: str,
    touch_sp: bool,
    pk_idx: int,
    seg_lo: int,
    local_rise: float,
    peeled_pk_sm: float,
    peeled_pk_raw: float,
    peeled_foot: float,
    pre_sp_floor: float,
    abs_threshold: float,
    noise_sd: float,
    fs_eff: float,
) -> Optional[float]:
    """Return sequentially peeled amplitude if candidate passes threshold gates, else ``None``."""
    if kind == "seed":
        return max(local_rise, peeled_pk_raw - peeled_foot, abs_threshold)
    req_amp = max(abs_threshold, 3.0 * noise_sd)
    if touch_sp:
        if (pk_idx - seg_lo) < max(3, int(round(0.0018 * fs_eff))):
            return None
        if local_rise < max(0.32 * abs_threshold, 5.0 * noise_sd):
            return None
        amp_p = max(local_rise, peeled_pk_sm - pre_sp_floor)
        return amp_p if amp_p >= req_amp else None
    return local_rise if local_rise >= req_amp else None


def _evaluate_peeled_candidate(
    cand: Tuple[int, int, int, str],
    seg_bounds: Tuple[int, int],
    raw_or: np.ndarray,
    sm_or: np.ndarray,
    bg_exc: np.ndarray,
    mask_b: np.ndarray,
    rolling_bl: Optional[np.ndarray],
    prev_acc_pk: int,
    pre_sp_floor: float,
    ctx: Tuple[float, float, float, int, int],
) -> Optional[Tuple[int, float, np.ndarray]]:
    """Verify one candidate peak on ``sm_or - bg_exc`` and return ``(pk_idx, amp_peeled, g_tail)`` if valid."""
    kind = cand[3]
    seg_lo, seg_hi = seg_bounds
    fs_eff, abs_threshold, noise_sd, foot_look_n, snap_r = ctx
    n_data = len(raw_or)

    pk_idx, foot_idx, raw_tr, has_interior_tr = _localize_candidate_peak_and_foot(
        cand, seg_lo, seg_hi, raw_or, sm_or, bg_exc, prev_acc_pk, fs_eff, noise_sd, foot_look_n, snap_r
    )
    if bool(mask_b[pk_idx]):
        return None

    has_left_sp = seg_lo > 0 and bool(mask_b[seg_lo - 1])
    has_right_sp = seg_hi < n_data - 1 and bool(mask_b[seg_hi + 1])
    floor_ref = pre_sp_floor if has_left_sp else float(np.min(sm_or[foot_idx : pk_idx + 1]))
    max_bg_foot = max(0.0, float(sm_or[foot_idx]) - floor_ref)
    if float(bg_exc[foot_idx]) > max_bg_foot + 1e-9 and float(bg_exc[foot_idx]) > 1e-9:
        bg_exc[foot_idx : min(n_data, foot_idx + int(round(0.350 * fs_eff)))] *= max_bg_foot / float(bg_exc[foot_idx])

    if kind != "seed":
        near_mask = (has_left_sp and (pk_idx - seg_lo) <= int(round(0.110 * fs_eff))) or (
            has_right_sp and (seg_hi - pk_idx) <= int(round(0.060 * fs_eff))
        )
        bg_active = max(float(bg_exc[foot_idx]), float(bg_exc[pk_idx])) > 1.5 * noise_sd
        med_supp = rolling_bl is not None and (float(rolling_bl[pk_idx]) - float(sm_or[foot_idx])) > 2.0 * noise_sd
        if not (near_mask or bg_active or med_supp):
            return None

    peeled_pk_sm = float(sm_or[pk_idx] - bg_exc[pk_idx])
    peeled_pk_raw = float(raw_or[pk_idx] - bg_exc[pk_idx])
    peeled_foot = float(sm_or[foot_idx] - bg_exc[foot_idx])
    opp_pol_repol = has_left_sp and float(sm_or[seg_lo]) < (pre_sp_floor - 1.5 * noise_sd)
    if opp_pol_repol:
        peeled_foot = max(peeled_foot, pre_sp_floor - 1.5 * noise_sd)
    local_rise = _cap_interior_local_rise(
        peeled_pk_sm - peeled_foot, has_interior_tr, raw_tr, seg_lo, foot_idx, pk_idx, sm_or, fs_eff
    )
    touch_sp = (not opp_pol_repol) and has_left_sp and (foot_idx - seg_lo) <= max(3, int(round(0.0022 * fs_eff)))
    amp_peeled = _check_peeled_amplitude_gate(
        kind,
        touch_sp,
        pk_idx,
        seg_lo,
        local_rise,
        peeled_pk_sm,
        peeled_pk_raw,
        peeled_foot,
        pre_sp_floor,
        abs_threshold,
        noise_sd,
        fs_eff,
    )
    if amp_peeled is None:
        return None

    right_hi = min(seg_hi, pk_idx + max(12, int(round(0.085 * fs_eff))))
    base_for_dec = min(peeled_foot, pre_sp_floor) if touch_sp else peeled_foot
    y_dec_seg = np.maximum(0.0, (sm_or[pk_idx : right_hi + 1] - bg_exc[pk_idx : right_hi + 1]) - base_for_dec)
    dec_rel = _find_clean_decay_limit(y_dec_seg, 0, len(y_dec_seg) - 1, fs_eff, noise_sd)
    dt_dec_ms = max(0.5, dec_rel * 1000.0 / fs_eff)
    if kind != "seed":
        drop_peeled = float(
            peeled_pk_sm
            - np.min(sm_or[pk_idx : pk_idx + max(1, dec_rel) + 1] - bg_exc[pk_idx : pk_idx + max(1, dec_rel) + 1])
        )
        right_trunc = has_right_sp and (seg_hi - pk_idx) <= max(4, int(round(0.008 * fs_eff)))
        exp_frac = min(0.35, 0.55 * (1.0 - float(np.exp(-dt_dec_ms / 25.0))))
        req_drop = (
            max(2.2 * noise_sd, min(0.18 * abs_threshold, 0.35))
            if right_trunc
            else max(3.0 * noise_sd, exp_frac * abs_threshold)
        )
        if drop_peeled < req_drop:
            return None

    g_tail = _fit_peeled_event_tail(y_dec_seg, dec_rel, dt_dec_ms, pk_idx, foot_idx, n_data, fs_eff)
    return pk_idx, amp_peeled, g_tail


def _unmasked_segment_ranges(mask_b: np.ndarray, n_data: int) -> List[Tuple[int, int]]:
    """Return inclusive ``(seg_lo, seg_hi)`` index pairs for all unmasked intervals in ``mask_b``."""
    unmasked = ~mask_b
    padded = np.concatenate(([False], unmasked, [False]))
    starts = np.flatnonzero(padded[1:] & ~padded[:-1])
    ends = np.flatnonzero(~padded[1:] & padded[:-1]) - 1
    if len(starts) == 0:
        return [] if np.all(mask_b) else [(0, n_data - 1)]
    return [(int(s), int(e)) for s, e in zip(starts.tolist(), ends.tolist()) if int(e) >= int(s)]


def _build_sorted_peeling_candidates(
    raw_or: np.ndarray,
    sm_or: np.ndarray,
    mask_b: np.ndarray,
    segs: List[Tuple[int, int]],
    seed_peaks: np.ndarray,
    fs_eff: float,
    noise_sd: float,
    abs_threshold: float,
    distance_samples: int,
    min_width_samples: int,
) -> List[Tuple[int, int, int, str]]:
    """Smooth unmasked segments in ``sm_or`` and merge Stage-1 discovered peaks/inflections with ``seed_peaks``."""
    n_data = len(raw_or)
    k_sm = max(1, min(11, int(round(0.0005 * fs_eff))))
    cand_dist = max(2, min(distance_samples, int(round(0.0025 * fs_eff))))
    all_cands: List[Tuple[int, int, int, str]] = []
    for s_lo, s_hi in segs:
        if s_hi - s_lo >= 2:
            sm_or[s_lo : s_hi + 1] = _edge_padded_smooth(raw_or[s_lo : s_hi + 1], k_sm)
        all_cands.extend(
            _discover_segment_candidates(
                raw_or[s_lo : s_hi + 1],
                s_lo,
                s_lo > 0 and bool(mask_b[s_lo - 1]),
                fs_eff,
                noise_sd,
                abs_threshold,
                cand_dist,
                min_width_samples,
            )
        )
    snap_r = max(2, int(round(0.0009 * fs_eff)))
    merge_tol = max(2, int(round(0.0018 * fs_eff)))
    disc_pos = np.asarray([c[0] for c in all_cands], dtype=int) if all_cands else np.empty(0, dtype=int)
    for spk in seed_peaks.tolist():
        p_i = int(spk)
        near = np.flatnonzero(np.abs(disc_pos - p_i) <= merge_tol) if disc_pos.size > 0 else np.empty(0, dtype=int)
        entry = (p_i, max(0, p_i - snap_r), min(n_data - 1, p_i + snap_r), "seed")
        if near.size > 0:
            idx_n = int(near[0])
            all_cands[idx_n] = entry
            disc_pos[idx_n] = p_i
        else:
            all_cands.append(entry)
    all_cands.sort(key=lambda item: item[0])
    return all_cands


def _commit_or_replace_accepted_event(
    accepted: List[Tuple[int, float, np.ndarray]],
    bg_exc: np.ndarray,
    ev_out: Tuple[int, float, np.ndarray],
    req_sep: int,
) -> None:
    """Append accepted event ``(pk_i, amp_i, g_tail)`` or replace a smaller neighbor within ``req_sep``."""
    pk_i, amp_i, g_tail = ev_out
    if accepted and (pk_i - accepted[-1][0]) < req_sep:
        old_pk, old_amp, old_tail = accepted[-1]
        if amp_i > old_amp:
            bg_exc[old_pk : old_pk + len(old_tail)] = np.maximum(
                0.0, bg_exc[old_pk : old_pk + len(old_tail)] - old_tail
            )
            accepted[-1] = (pk_i, amp_i, g_tail)
            bg_exc[pk_i : pk_i + len(g_tail)] += g_tail
        return
    accepted.append((pk_i, amp_i, g_tail))
    bg_exc[pk_i : pk_i + len(g_tail)] += g_tail


def _recover_pre_and_post_spike_events(
    peaks: np.ndarray,
    data: np.ndarray,
    artifact_mask: Optional[np.ndarray],
    is_negative: bool,
    fs: float,
    abs_threshold: float,
    noise_sd: float,
    distance_samples: int,
    min_width_samples: int = 2,
    rolling_baseline: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Find all candidate peaks/inflections first, then sequentially peel spike & event curves to account for all."""
    n_data = len(data)
    if n_data < 8:
        return peaks
    fs_eff = max(1000.0, float(fs))
    sign = -1.0 if is_negative else 1.0
    raw_or = np.asarray(data, dtype=float) * sign
    roll_or = (np.asarray(rolling_baseline, dtype=float) * sign) if rolling_baseline is not None else None
    mask_b = np.asarray(artifact_mask, dtype=bool) if artifact_mask is not None else np.zeros(n_data, dtype=bool)
    runs = _merge_boolean_runs(mask_b, max(2, int(round(0.0015 * fs_eff)))) if bool(np.any(mask_b)) else []
    segs = _unmasked_segment_ranges(mask_b, n_data)
    if not segs:
        return peaks

    sm_or = raw_or.copy()
    all_cands = _build_sorted_peeling_candidates(
        raw_or,
        sm_or,
        mask_b,
        segs,
        peaks,
        fs_eff,
        float(noise_sd),
        float(abs_threshold),
        distance_samples,
        min_width_samples,
    )
    if not all_cands:
        return peaks

    clean_vals = raw_or[~mask_b]
    rest_v = float(np.percentile(clean_vals if clean_vals.size > 0 else raw_or, 15))
    sp_taus_ms, adp_cap = ([], float("inf"))
    if runs:
        t_synth = np.arange(n_data, dtype=float) / fs_eff
        sp_taus_ms, _ = _estimate_spike_falloff_taus_ms(raw_or, t_synth, fs_eff, runs, rest_v, False, float(noise_sd))
        adp_cap = _estimate_intrinsic_spike_adp_cap(raw_or, runs, rest_v, 1.0, float(noise_sd))

    bg_exc = np.zeros(n_data, dtype=float)
    sp_cursor, seg_ptr, pre_sp_floor = 0, 0, rest_v
    snap_r = max(2, int(round(0.0009 * fs_eff)))
    foot_look_n = max(10, int(round(max(0.065 * fs_eff, 1.5 * distance_samples))))
    ctx = (fs_eff, float(abs_threshold), float(noise_sd), foot_look_n, snap_r)
    min_ev_sep = max(distance_samples, int(round(0.0028 * fs_eff)))
    accepted: List[Tuple[int, float, np.ndarray]] = []

    for cand in all_cands:
        while seg_ptr + 1 < len(segs) and segs[seg_ptr][1] < cand[0]:
            seg_ptr += 1
        s_lo, s_hi = segs[seg_ptr]
        if not (s_lo <= cand[0] <= s_hi):
            continue
        if runs:
            sp_cursor, pre_sp_floor = _advance_spike_tails_into_bg(
                runs, sp_cursor, cand[0], sm_or, bg_exc, sp_taus_ms, adp_cap, rest_v, fs_eff
            )
        prev_pk = accepted[-1][0] if accepted else -1
        ev_out = _evaluate_peeled_candidate(
            cand, (s_lo, s_hi), raw_or, sm_or, bg_exc, mask_b, roll_or, prev_pk, pre_sp_floor, ctx
        )
        if ev_out is not None:
            req_sep = distance_samples if (cand[3] == "seed" and accepted) else min_ev_sep
            _commit_or_replace_accepted_event(accepted, bg_exc, ev_out, req_sep)

    return np.asarray([a[0] for a in accepted], dtype=int)


def detect_events_threshold(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    threshold: float,
    polarity: str = "negative",
    refractory_period: float = 0.002,
    rolling_baseline_window_ms: Optional[float] = 100.0,
    artifact_mask: Optional[np.ndarray] = None,
    use_quiescent_noise_floor: bool = True,
    quiescent_window_ms: float = 20.0,
    rolling_baseline_method: str = "median",
    rolling_baseline_quantile: float = 0.85,
    barrage_sigma_clip: bool = False,
) -> EventDetectionResult:
    """
    Detect events using topological prominence to handle shifting baselines.

    By default uses a quiescent-noise-floor estimate: the RMS of the
    minimum-variance 20 ms chunk in the trace is used to set a dynamic
    noise threshold, preventing false positives even when spontaneous
    activity dominates the beginning of the recording.
    """
    if data.size < 2 or time.shape != data.shape:
        return EventDetectionResult(value=0, unit="Hz", is_valid=False, error_message="Invalid data/time shape")

    try:
        fs = 1.0 / (time[1] - time[0]) if len(time) > 1 else 10000.0
        data, nan_mask = _sanitize_nonfinite_trace(data)
        clean_src = interpolate_masked_transients(data, artifact_mask) if artifact_mask is not None else data

        baseline: Optional[np.ndarray] = None
        if rolling_baseline_window_ms is not None and rolling_baseline_window_ms > 0:
            window_samples = int((rolling_baseline_window_ms / 1000.0) * fs)
            if window_samples % 2 == 0:
                window_samples += 1
            if window_samples >= 3:
                baseline = _compute_rolling_baseline_trace(
                    clean_src,
                    window_samples,
                    polarity=polarity,
                    method=rolling_baseline_method,
                    quantile=rolling_baseline_quantile,
                )
                baseline_corrected_data = clean_src - baseline
            else:
                baseline_corrected_data = clean_src
        else:
            baseline_corrected_data = clean_src

        is_negative = polarity == "negative"
        work_data = -baseline_corrected_data if is_negative else baseline_corrected_data

        if use_quiescent_noise_floor:
            # Dynamic noise floor: RMS of the quietest window in the trace
            # (with optional sigma-clipped fallback for continuous barrages).
            quiescent_rms, _ = find_quiescent_baseline_rms(
                work_data,
                fs,
                window_ms=quiescent_window_ms,
                sigma_clip=bool(barrage_sigma_clip),
                event_oriented_positive=True,
            )
            noise_sd = quiescent_rms if quiescent_rms > 0 else 1e-12
        else:
            noise_sd = median_abs_deviation(work_data, scale="normal")
            if noise_sd == 0:
                noise_sd = 1e-12

        abs_threshold = abs(threshold)
        min_prominence = max(abs_threshold, 2.0 * noise_sd)

        distance_samples = max(1, int(refractory_period * fs))
        min_width_samples = max(2, int(0.0002 * fs))

        peaks, _ = signal.find_peaks(
            work_data,
            prominence=min_prominence,
            height=abs_threshold,
            distance=distance_samples,
            width=min_width_samples,
        )
        peaks = _merge_slow_floor_burst_peaks(
            peaks,
            clean_src,
            fs,
            rolling_baseline_window_ms,
            is_negative,
            min_prominence,
            abs_threshold,
            distance_samples,
            min_width_samples,
        )

        n_artifacts_rejected = 0
        if artifact_mask is not None and len(peaks) > 0:
            valid_idx_mask = peaks < len(artifact_mask)
            peaks = peaks[valid_idx_mask]
            not_artifact_mask = ~artifact_mask[peaks]
            n_artifacts_rejected = int(np.sum(~not_artifact_mask))
            peaks = peaks[not_artifact_mask]

        # Refine each detected peak to the true raw-data extremum in a tight local
        # +/-1 ms peak-tip neighborhood (bounded halfway to neighboring events) so
        # rolling-median plateau jitter is corrected without drifting along slow
        # baseline slopes over wide refractory windows.
        if len(peaks) > 0:
            _refine_r = min(max(3, int(0.001 * fs)), max(1, distance_samples // 2))
            _search = clean_src if not is_negative else -clean_src
            _corr = np.empty_like(peaks)
            for _i, _pk in enumerate(peaks):
                _left_lim = (int(peaks[_i - 1]) + int(_pk)) // 2 + 1 if _i > 0 else 0
                _right_lim = (int(_pk) + int(peaks[_i + 1])) // 2 + 1 if _i + 1 < len(peaks) else len(data)
                _ws = max(_left_lim, max(0, int(_pk) - _refine_r))
                _we = min(_right_lim, min(len(data), int(_pk) + _refine_r + 1))
                _corr[_i] = int(_pk) if _we <= _ws else (_ws + int(np.argmax(_search[_ws:_we])))
            peaks = np.unique(_corr)
            if artifact_mask is not None and len(peaks) > 0:
                valid_post = peaks < len(artifact_mask)
                peaks = peaks[valid_post]
                clean_post = ~artifact_mask[peaks]
                n_artifacts_rejected += int(np.sum(~clean_post))
                peaks = peaks[clean_post]
                peaks, n_tail_rej = _reject_post_mask_tail_peaks(
                    peaks, data, artifact_mask, is_negative, fs, min_prominence
                )
                n_artifacts_rejected += n_tail_rej

        peaks = _recover_pre_and_post_spike_events(
            peaks,
            data,
            artifact_mask,
            is_negative,
            fs,
            abs_threshold,
            noise_sd,
            distance_samples,
            min_width_samples=min_width_samples,
            rolling_baseline=baseline,
        )

        event_indices = peaks.astype(int)
        if nan_mask is not None and len(event_indices) > 0:
            long_nan = _merge_boolean_runs(nan_mask, 1)
            for n0, n1 in long_nan:
                if (n1 - n0 + 1) >= max(8, int(round(0.003 * fs))):
                    event_indices = event_indices[(event_indices < n0) | (event_indices > n1)]
        if len(event_indices) > 0:
            event_times = time[event_indices]
            event_amplitudes = baseline_corrected_data[event_indices]
        else:
            event_times = np.array([])
            event_amplitudes = np.array([])

        num_events = len(event_indices)
        duration = time[-1] - time[0] if len(time) > 0 else 0
        frequency = num_events / duration if duration > 0 else 0.0
        mean_amplitude = float(np.mean(event_amplitudes)) if num_events > 0 else float("nan")
        std_amplitude = float(np.std(event_amplitudes)) if num_events > 0 else float("nan")

        return EventDetectionResult(
            value=frequency,
            unit="Hz",
            is_valid=True,
            event_count=num_events,
            frequency_hz=frequency,
            mean_amplitude=mean_amplitude,
            amplitude_sd=std_amplitude,
            event_indices=event_indices,
            event_times=event_times,
            event_amplitudes=event_amplitudes,
            detection_method="threshold_adaptive_prominence",
            threshold_value=threshold,
            direction=polarity,
            n_artifacts_rejected=n_artifacts_rejected,
            artifact_mask=artifact_mask,
            summary_stats={"noise_sd": float(noise_sd), "min_prominence_used": float(min_prominence)},
        )

    except (ValueError, TypeError, IndexError, RuntimeError) as e:
        log.error(f"Error during adaptive threshold event detection: {e}", exc_info=True)
        return EventDetectionResult(value=0, unit="Hz", is_valid=False, error_message=str(e))


SHARED_ARTIFACT_REJECTION_UI_PARAMS: List[Dict[str, Any]] = [
    {
        "name": "reject_artifacts",
        "label": "Reject Stimulus Artifacts",
        "type": "bool",
        "default": False,
        "tooltip": (
            "Subtract or mask electrical stimulation artefacts before baseline and event detection. "
            "Defaults to the AnalysePPR Symlet-4 wavelet + Tukey bisquare bi-exponential template solver."
        ),
    },
    {
        "name": "artifact_rejection_method",
        "label": "Artifact Method:",
        "type": "choice",
        "choices": [
            "AnalysePPR (Wavelet + Bi-Exp Subtraction)",
            "AnalysePPR + Pass-2 Residual",
            "Slope Threshold Masking",
        ],
        "default": "AnalysePPR (Wavelet + Bi-Exp Subtraction)",
        "tooltip": (
            "AnalysePPR (Wavelet + Bi-Exp Subtraction): 10x cubic-spline upsampling, Symlet-4 level-5 wavelet "
            "event-onset detection on ensemble variance, IRLS Tukey bisquare bi-exponential slow-tail fit, and "
            "per-sweep least-squares fast-core rescaling.\n"
            "AnalysePPR + Pass-2 Residual: adds second-pass pre-onset residual template subtraction.\n"
            "Slope Threshold Masking: masks high-dV/dt transients without subtracting capacitive decay tails."
        ),
        "visible_when": {"param": "reject_artifacts", "value": True},
    },
    {
        "name": "artifact_polarity",
        "label": "Artifact Polarity:",
        "type": "choice",
        "choices": ["auto", "negative (-1)", "positive (+1)"],
        "default": "auto",
        "tooltip": "Polarity of the slow capacitive artefact tail (-1 for negative tail, +1 for positive tail).",
        "visible_when": {"param": "reject_artifacts", "value": True},
    },
    {
        "name": "artifact_upsampling",
        "label": "Artifact Upsampling:",
        "type": "int",
        "default": 10,
        "min": 1,
        "max": 50,
        "tooltip": (
            "Cubic spline upsampling factor for sub-sample artefact alignment and template fitting (default 10x)."
        ),
        "visible_when": {"param": "reject_artifacts", "value": True},
    },
    {
        "name": "artifact_slope_threshold",
        "label": "Artifact Slope Thresh:",
        "type": "float",
        "default": 20.0,
        "min": 0.0,
        "max": 1e6,
        "decimals": 1,
        "tooltip": "Slope threshold (units/ms) used for auto-locating artefacts when no stimulus times are given.",
        "visible_when": {"param": "reject_artifacts", "value": True},
    },
    {
        "name": "artifact_padding_ms",
        "label": "Artifact Padding (ms):",
        "type": "float",
        "default": 2.0,
        "min": 0.0,
        "max": 100.0,
        "decimals": 1,
        "tooltip": "Padding window around slope transients (Slope Threshold Masking mode only).",
        "visible_when": [
            {"param": "reject_artifacts", "value": True},
            {"param": "artifact_rejection_method", "value": "Slope Threshold Masking"},
        ],
    },
]


def prepare_artifact_corrected_trace_and_masks(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    direction: str,
    kwargs: Dict[str, Any],
    stim_onsets_s: Optional[Sequence[float]] = None,
) -> Tuple[np.ndarray, Optional[np.ndarray], Optional[np.ndarray], int, List[Tuple[int, int]], Dict[str, Any]]:
    """Run optional ``AnalysePPR`` artefact subtraction or slope masking, then spike exclusion on ``work_data``."""
    clean_in, _ = _sanitize_nonfinite_trace(data)
    work_data = clean_in
    art_mask: Optional[np.ndarray] = None
    art_diag: Dict[str, Any] = {}

    if bool(kwargs.get("reject_artifacts", False)):
        slope_thr = float(kwargs.get("artifact_slope_threshold", 20.0))
        pad_ms = float(kwargs.get("artifact_padding_ms", 2.0))
        method = str(kwargs.get("artifact_rejection_method", "AnalysePPR (Wavelet + Bi-Exp Subtraction)"))
        m_low = method.strip().lower()
        if "slope" in m_low:
            art_mask = find_artifact_windows(clean_in, sampling_rate, slope_thr, pad_ms)
            art_diag = {"artifact_method_applied": "slope_masking"}
        else:
            pass2 = ("pass-2" in m_low) or ("pass2" in m_low) or bool(kwargs.get("artifact_pass2", False))
            sub_out = subtract_stimulus_artifacts_analyseppr(
                data=clean_in,
                time=time,
                sampling_rate=sampling_rate,
                stim_onsets_s=stim_onsets_s,
                ensemble_traces=kwargs.get("_ensemble_traces"),
                upsampling=int(kwargs.get("artifact_upsampling", 10)),
                artefact_polarity=kwargs.get("artifact_polarity", "auto"),
                pass2_correction=pass2,
                slope_threshold_for_auto=slope_thr,
            )
            if bool(sub_out["applied"]):
                work_data = sub_out["corrected_data"]
                art_mask = sub_out["artifact_mask"]
                diag = sub_out["diagnostics"]
                art_diag = {
                    "artifact_method_applied": "analyseppr_pass2" if pass2 else "analyseppr",
                    "artifact_event_onset_ms": diag.get("event_onset_ms_from_peak"),
                    "artifact_fast_core_ms": diag.get("artefact_min_ms_from_peak"),
                    "artifact_fit_params": diag.get("fit_params"),
                    "artifact_rescaling": diag.get("rescaling_per_sweep"),
                    "_artifact_cleaned_trace": work_data,
                }
            else:
                art_mask = find_artifact_windows(clean_in, sampling_rate, slope_thr, pad_ms)
                art_diag = {"artifact_method_applied": "slope_fallback"}

    n_spikes = 0
    spike_eps: List[Tuple[int, int]] = []
    spike_mask: Optional[np.ndarray] = None
    if bool(kwargs.get("ignore_spikes", False)):
        cutoff = float(kwargs.get("spike_cutoff", -20.0))
        post_ms = float(kwargs.get("spike_pad_ms", 8.0))
        pad_mode = str(kwargs.get("spike_pad_mode", "Auto (Derivative Knee)"))
        spike_mask, n_spikes, spike_eps = build_spike_exclusion_mask(
            work_data,
            sampling_rate,
            spike_cutoff=cutoff,
            polarity=direction,
            post_spike_ms=post_ms,
            spike_pad_mode=pad_mode,
        )
        if n_spikes == 0:
            spike_mask = None

    if art_mask is not None and spike_mask is not None:
        combined: Optional[np.ndarray] = np.asarray(art_mask, dtype=bool) | np.asarray(spike_mask, dtype=bool)
    else:
        combined = spike_mask if spike_mask is not None else art_mask
    return work_data, combined, art_mask, n_spikes, spike_eps, art_diag


def _prepare_event_exclusion_masks(
    data: np.ndarray, sampling_rate: float, direction: str, kwargs: Dict[str, Any]
) -> Tuple[Optional[np.ndarray], Optional[np.ndarray], int, List[Tuple[int, int]]]:
    """Backward-compatible wrapper returning ``(combined_mask, art_mask, n_spikes, spike_eps)``."""
    t_synth = np.arange(len(data), dtype=float) / max(1.0, float(sampling_rate))
    _, combined, art_mask, n_spikes, spike_eps, _ = prepare_artifact_corrected_trace_and_masks(
        data, t_synth, sampling_rate, direction, kwargs
    )
    return combined, art_mask, n_spikes, spike_eps


def _spike_episode_search_bounds(
    sp_j: int,
    s_i: int,
    e_i: int,
    spike_eps: List[Tuple[int, int]],
    sub_list: List[int],
    n_data: int,
    pre_look: int,
    max_look: int,
    pre_abs: int,
) -> Tuple[int, int]:
    """Compute non-overlapping ``(lo_s, hi_s)`` search bounds around spike episode ``sp_j``."""
    lo_s = max(0, s_i - pre_look)
    if sp_j > 0:
        lo_s = max(lo_s, spike_eps[sp_j - 1][1] + 1)
    prev_subs = [int(p) for p in sub_list if int(p) < s_i - pre_abs]
    if prev_subs:
        lo_s = max(lo_s, prev_subs[-1] + 1)
    hi_s = min(n_data - 1, e_i + max_look)
    if sp_j + 1 < len(spike_eps):
        hi_s = min(hi_s, max(e_i + 2, spike_eps[sp_j + 1][0] - 1))
    return lo_s, hi_s


def _merge_reconstructed_spiked_events(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    sub_indices: np.ndarray,
    spike_eps: List[Tuple[int, int]],
    direction: str,
    baseline_mode: str,
    stim_onsets_s: Any,
    combined_mask: Optional[np.ndarray],
    pre_stim_ms: float = 5.0,
    removal_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
) -> Tuple[np.ndarray, Dict[str, Any], Dict[int, Dict[str, Any]]]:
    """Augment subthreshold event peaks with spike-tail-subtracted or sharp-cut PSPs across spiked episodes."""
    if not spike_eps:
        bl_b = compute_baseline_curves_for_events(
            data=data,
            time=time,
            sampling_rate=sampling_rate,
            peak_indices=sub_indices,
            polarity=direction,
            baseline_mode=baseline_mode,
            stim_onsets_s=stim_onsets_s,
            pre_stim_ms=pre_stim_ms,
            spike_episodes=spike_eps,
            exclusion_mask=combined_mask,
        )
        return sub_indices, bl_b, {}

    fs_eff = max(1000.0, float(sampling_rate))
    clean_slice = data[~combined_mask] if (combined_mask is not None and np.any(~combined_mask)) else data
    noise_rms, _ = find_quiescent_baseline_rms(clean_slice, sampling_rate)
    mid_pks = [int((s_i + e_i) // 2) for s_i, e_i in spike_eps]
    cand_all = sorted(
        [(int(p), "sub", -1) for p in sub_indices.tolist()] + [(mp, "sp", j) for j, mp in enumerate(mid_pks)]
    )
    cand_pks = np.asarray([c[0] for c in cand_all], dtype=int)

    bl_try = compute_baseline_curves_for_events(
        data=data,
        time=time,
        sampling_rate=sampling_rate,
        peak_indices=cand_pks,
        polarity=direction,
        baseline_mode=baseline_mode,
        stim_onsets_s=stim_onsets_s,
        pre_stim_ms=pre_stim_ms,
        spike_episodes=spike_eps,
        exclusion_mask=combined_mask,
    )
    sp_pos_map = {sp_j: pos for pos, (_, kind, sp_j) in enumerate(cand_all) if kind == "sp"}
    n_data = len(data)
    max_look = max(10, int(round(0.250 * fs_eff)))
    pre_look = max(6, int(round(0.040 * fs_eff)))
    pre_abs = max(2, int(round(0.005 * fs_eff)))
    post_abs = max(3, int(round(0.006 * fs_eff)))

    sub_list = [int(p) for p in sub_indices.tolist()]
    sp_recs: List[Tuple[int, Dict[str, Any], int, int]] = []
    absorbed_spans: List[Tuple[int, int]] = []
    for sp_j, (s_i, e_i) in enumerate(spike_eps):
        pos = sp_pos_map[sp_j]
        lo_s, hi_s = _spike_episode_search_bounds(
            sp_j, s_i, e_i, spike_eps, sub_list, n_data, pre_look, max_look, pre_abs
        )
        ref_c = bl_try["baseline_curves"][pos] if bl_try["baseline_curves"] is not None else None
        bl_v = (
            float(bl_try["local_baselines"][pos])
            if pos < len(bl_try["local_baselines"])
            else bl_try["resting_baseline"]
        )
        rec = reconstruct_spiked_synaptic_event(
            data,
            time,
            sampling_rate,
            (s_i, e_i),
            direction,
            ref_c,
            bl_v,
            lo_s,
            hi_s,
            noise_rms,
            removal_mode=removal_mode,
            stim_onsets_s=stim_onsets_s,
        )
        if rec is not None:
            crest_end = max(e_i, int(rec.get("_crest_end_idx", e_i)), int(rec["peak_idx"]))
            absorbed_spans.append(
                (max(0, min(s_i, int(rec["peak_idx"])) - pre_abs), min(n_data - 1, crest_end + post_abs))
            )
            sp_recs.append((int(rec["peak_idx"]), rec, lo_s, hi_s))

    merged_entries: List[Tuple[int, Optional[Dict[str, Any]], int, int]] = []
    for p_sub in sub_indices.tolist():
        p_i = int(p_sub)
        if any(a_lo <= p_i <= a_hi for a_lo, a_hi in absorbed_spans):
            continue
        merged_entries.append((p_i, None, 0, 0))
    for pk_r, rec_r, lo_s, hi_s in sp_recs:
        merged_entries.append((pk_r, rec_r, lo_s, hi_s))
    merged_entries.sort(key=lambda item: item[0])

    final_idx = np.asarray([m[0] for m in merged_entries], dtype=int)
    rec_map: Dict[int, Dict[str, Any]] = {k: m[1] for k, m in enumerate(merged_entries) if m[1] is not None}
    bl_final = compute_baseline_curves_for_events(
        data=data,
        time=time,
        sampling_rate=sampling_rate,
        peak_indices=final_idx,
        polarity=direction,
        baseline_mode=baseline_mode,
        stim_onsets_s=stim_onsets_s,
        pre_stim_ms=pre_stim_ms,
        spike_episodes=spike_eps,
        exclusion_mask=combined_mask,
        reconstructed_map=rec_map,
    )
    _refit_merged_spiked_entries(
        data,
        time,
        sampling_rate,
        merged_entries,
        bl_final,
        final_idx,
        rec_map,
        direction,
        noise_rms,
        removal_mode,
        stim_onsets_s=stim_onsets_s,
    )
    return final_idx, bl_final, rec_map


def _refit_merged_spiked_entries(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    merged_entries: List[Tuple[int, Optional[Dict[str, Any]], int, int]],
    bl_final: Dict[str, Any],
    final_idx: np.ndarray,
    rec_map: Dict[int, Dict[str, Any]],
    direction: str,
    noise_rms: float,
    removal_mode: str,
    stim_onsets_s: Optional[np.ndarray] = None,
) -> None:
    """Re-fit merged spiked-event waveforms against the finalized baseline curves in-place."""
    for k, (_, rec_old, lo_s, hi_s) in enumerate(merged_entries):
        if rec_old is None:
            continue
        ref_f = bl_final["baseline_curves"][k] if bl_final["baseline_curves"] is not None else None
        bl_f = (
            float(bl_final["local_baselines"][k])
            if k < len(bl_final["local_baselines"])
            else bl_final["resting_baseline"]
        )
        rec_refit = reconstruct_spiked_synaptic_event(
            data,
            time,
            sampling_rate,
            rec_old["_spike_ep"],
            direction,
            ref_f,
            bl_f,
            lo_s,
            hi_s,
            noise_rms,
            removal_mode=removal_mode,
            stim_onsets_s=stim_onsets_s,
        )
        if rec_refit is not None:
            rec_map[k] = rec_refit
            final_idx[k] = int(rec_refit["peak_idx"])

    if len(final_idx) > 1 and np.any(np.diff(final_idx) < 0):
        order = np.argsort(final_idx, kind="mergesort")
        final_idx[:] = final_idx[order]
        remapped = {new_pos: rec_map[int(old_pos)] for new_pos, old_pos in enumerate(order) if int(old_pos) in rec_map}
        rec_map.clear()
        rec_map.update(remapped)
        lbs = bl_final.get("local_baselines")
        if isinstance(lbs, np.ndarray) and len(lbs) == len(order):
            bl_final["local_baselines"] = lbs[order]
        bcs = bl_final.get("baseline_curves")
        if isinstance(bcs, list) and len(bcs) == len(order):
            bl_final["baseline_curves"] = [bcs[int(old_pos)] for old_pos in order]


def _resolve_aligned_wrapper_amplitudes(
    result: Any,
    char_arrays: Dict[str, Any],
    peak_indices: np.ndarray,
    direction: str,
    *,
    has_reconstructed_spikes: bool = False,
    explicit_baseline_mode: bool = False,
) -> Tuple[List[float], float, float]:
    """Return ``(event_amplitudes_list, mean_amplitude, amplitude_sd)`` aligned to *peak_indices* with stable sign."""
    local_amps = np.asarray(char_arrays.get("event_local_amplitudes", []), dtype=float)
    raw_idx = getattr(result, "event_indices", None)
    raw_amps = getattr(result, "event_amplitudes", None)
    if (
        not has_reconstructed_spikes
        and not explicit_baseline_mode
        and raw_idx is not None
        and raw_amps is not None
        and len(raw_amps) == len(peak_indices)
    ):
        amps_arr = np.asarray(raw_amps, dtype=float)
        return amps_arr.tolist(), float(result.mean_amplitude), float(result.amplitude_sd)

    sign = -1.0 if str(direction or "negative").strip().lower() == "negative" else 1.0
    signed = sign * local_amps
    finite = signed[np.isfinite(signed)]
    mean_v = float(np.mean(finite)) if finite.size > 0 else float("nan")
    sd_v = float(np.std(finite)) if finite.size > 0 else float("nan")
    return signed.tolist(), mean_v, sd_v


_OPTIONAL_EVENT_TTL_CHANNEL: Dict[str, Any] = {
    "param_name": "ttl_data",
    "label": "TTL / Stimulus Channel (optional):",
    "optional": True,
    "tooltip": (
        "Optional TTL/trigger channel. Leave as (None) for spontaneous events or manual stimulus frequency, "
        "or choose a TTL channel when Stimulus Timing is set to 'From TTL Channel'."
    ),
}

_SHARED_EVENT_BASELINE_SPIKE_UI_PARAMS: List[Dict[str, Any]] = [
    {
        "name": "stim_timing_mode",
        "label": "Stimulus Timing:",
        "type": "choice",
        "choices": ["None (Spontaneous)", "Manual (Onset + Frequency)", "From TTL Channel"],
        "default": "None (Spontaneous)",
        "tooltip": (
            "None (Spontaneous): pure event detection with no stimulus markers.\n"
            "Manual (Onset + Frequency): generate stimulus markers from onset, frequency, and pulse count.\n"
            "From TTL Channel: detect stimulus onsets from the optional TTL channel above."
        ),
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
        "name": "baseline_mode",
        "label": "Baseline Mode:",
        "type": "choice",
        "choices": ["Individual (Pre-Event)", "Extrapolated Decay", "Per-Trial (Recording Start)"],
        "default": "Individual (Pre-Event)",
        "tooltip": (
            "Individual (Pre-Event): local foot/pre-stimulus baseline before each event.\n"
            "Extrapolated Decay: starts at recording-start rest and extrapolates prior event/post-spike decay.\n"
            "Per-Trial (Recording Start): flat resting baseline anchored at recording start."
        ),
    },
    {
        "name": "baseline_window_ms",
        "label": "Pre-Baseline Window (ms):",
        "type": "float",
        "default": 5.0,
        "min": -5000.0,
        "max": 5000.0,
        "decimals": 1,
        "tooltip": (
            "Duration (ms) immediately BEFORE stimulus/event onset averaged as baseline "
            "(both +5 and -5 use the 5 ms preceding onset)."
        ),
    },
    {
        "name": "extend_to_baseline",
        "label": "Extend Fit & AUC to Baseline",
        "type": "bool",
        "default": True,
        "tooltip": "Extend each fitted synaptic decay curve smoothly down to baseline and integrate full fitted AUC.",
    },
    {
        "name": "ignore_spikes",
        "label": "Ignore Spikes",
        "type": "bool",
        "default": False,
        "tooltip": (
            "Mask suprathreshold spikes and either reconstruct expected underlying PSPs "
            "or keep subthreshold events only."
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
        "tooltip": (
            "Spike Tail Subtracted (Fit to Baseline): separates each spike with its own identity, subtracts the fast "
            "spike and repolarization dip, fits the underlying PSP curve to baseline, and computes AUC.\n"
            "Sharp Vertical Cut: excises each spike window with a sharp vertical drop directly to the active baseline "
            "(zero bridged area across the spike cut) while preserving pre-spike foot and post-spike decay.\n"
            "Exclude Spiked Windows (Subthreshold Only): omits spiked windows and measures non-spiking PSPs/PSCs only."
        ),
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
        "tooltip": (
            "Voltage ceiling (e.g. -20 mV in CC) or excursion threshold "
            "(e.g. -1000 pA escape spike in VC) treated as a spike."
        ),
        "visible_when": {"param": "ignore_spikes", "value": True},
    },
    {
        "name": "spike_pad_mode",
        "label": "Post-Spike Window:",
        "type": "choice",
        "choices": ["Auto (Derivative Knee)", "Manual (ms)"],
        "default": "Auto (Derivative Knee)",
        "tooltip": (
            "Auto (Derivative Knee): locates spike takeoff and post-repolarization transition onto the "
            "synaptic shoulder using full-trace multi-scale variance and dV/dt knees.\n"
            "Manual (ms): uses a fixed post-spike exclusion duration."
        ),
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
        "tooltip": "Manual post-spike exclusion duration after downward crossing.",
        "visible_when": [
            {"param": "ignore_spikes", "value": True},
            {"param": "spike_pad_mode", "value": "Manual (ms)"},
        ],
    },
]


@AnalysisRegistry.register(
    "event_detection_threshold",
    label="Event (Amplitude)",
    requires_secondary_channel=_OPTIONAL_EVENT_TTL_CHANNEL,
    plots=[
        {"name": "Trace", "type": "trace"},
        {"type": "vlines", "data": "_stim_onsets"},
        {"type": "blanked_spike_overlay"},
        {"type": "fill_between", "x": "_event_int_x", "y1": "_event_int_y", "y2": "_event_int_base"},
        {"type": "baseline_curve_overlay", "times_key": "_baseline_curve_x", "values_key": "_baseline_curve_y"},
        {"type": "trace_overlay", "start_time": "_event_window_starts_s", "end_time": "_event_window_ends_s"},
        {"type": "markers", "x": "_event_times", "y": "_event_peaks", "role": "primary", "symbol": "o"},
        {"type": "event_fit_overlay", "times_key": "_event_fit_times", "values_key": "_event_fit_values"},
        {"type": "threshold_line", "param": "threshold"},
        {"type": "artifact_overlay"},
    ],
    ui_params=[
        {
            "name": "threshold",
            "label": "Threshold (pA/mV):",
            "type": "float",
            "default": 5.0,
            "default_by_clamp_mode": {"voltage_clamp": 5.0, "current_clamp": 2.0},
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "direction",
            "label": "Direction:",
            "type": "choice",
            "choices": ["negative", "positive"],
            "default": "negative",
            "default_by_clamp_mode": {"voltage_clamp": "negative", "current_clamp": "positive"},
        },
        {
            "name": "refractory_period",
            "label": "Refractory (s):",
            "type": "float",
            "default": 0.005,
            "min": 0.0,
            "max": 1.0,
            "decimals": 4,
        },
        {
            "name": "rolling_baseline_window_ms",
            "label": "Rolling Baseline (ms):",
            "type": "float",
            "default": 100.0,
            "min": 0.0,
            "max": 5000.0,
            "decimals": 1,
        },
        {
            "name": "rolling_baseline_method",
            "label": "Rolling Baseline Estimator:",
            "type": "choice",
            "choices": ["Median (50th Percentile)", "Polarity Quantile (Dense Barrage)"],
            "default": "Median (50th Percentile)",
            "tooltip": (
                "Median (50th Percentile): standard sliding median detrending.\n"
                "Polarity Quantile (Dense Barrage): tracks the resting inter-event envelope "
                "(e.g. 85th percentile for negative events, 15th for positive) when dense event "
                "barrages occupy >50% of the rolling window."
            ),
        },
        {
            "name": "rolling_baseline_quantile",
            "label": "Barrage Quantile (0.5-0.98):",
            "type": "float",
            "default": 0.85,
            "min": 0.50,
            "max": 0.98,
            "decimals": 2,
            "visible_when": {"param": "rolling_baseline_method", "value": "Polarity Quantile (Dense Barrage)"},
        },
        *_SHARED_EVENT_BASELINE_SPIKE_UI_PARAMS,
        {
            "name": "use_quiescent_noise_floor",
            "label": "Quiescent Noise Floor",
            "type": "bool",
            "default": True,
            "tooltip": "Use minimum-variance sliding window to estimate noise, ignoring bursts at recording start.",
        },
        {
            "name": "quiescent_window_ms",
            "label": "Quiescent Window (ms):",
            "type": "float",
            "default": 20.0,
            "min": 1.0,
            "max": 500.0,
            "decimals": 1,
            "visible_when": {"param": "use_quiescent_noise_floor", "value": True},
        },
        {
            "name": "barrage_sigma_clip",
            "label": "Sigma-Clipped Noise (Dense Barrage)",
            "type": "bool",
            "default": False,
            "tooltip": (
                "Enable iterative asymmetric sigma-clipping + first-difference MAD noise fallback "
                "when continuous high-frequency barrages leave zero event-free quiescent windows."
            ),
            "visible_when": {"param": "use_quiescent_noise_floor", "value": True},
        },
        {
            "name": "compute_kinetics",
            "label": "Compute Kinetics",
            "type": "bool",
            "default": True,
            "tooltip": "Fit rise/decay kinetics and AUC for every detected event and draw overlays.",
        },
        *SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    ],
)
def run_event_detection_threshold_wrapper(
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for adaptive threshold event detection."""
    threshold = kwargs.get("threshold", 5.0)
    direction = kwargs.get("direction", "negative")
    refractory_period = kwargs.get("refractory_period", 0.005)
    rolling_baseline_window_ms = kwargs.get("rolling_baseline_window_ms", 100.0)
    use_quiescent_noise_floor = kwargs.get("use_quiescent_noise_floor", True)
    quiescent_window_ms = float(kwargs.get("quiescent_window_ms", 20.0))
    compute_kinetics = kwargs.get("compute_kinetics", True)
    baseline_mode = str(kwargs.get("baseline_mode", "Individual (Pre-Event)"))

    stim_arr, stim_warnings = resolve_optional_event_stim_onsets(time, kwargs)
    work_data, combined_mask, artifact_mask, n_spikes_ignored, spike_eps, art_diag = (
        prepare_artifact_corrected_trace_and_masks(data, time, sampling_rate, direction, kwargs, stim_onsets_s=stim_arr)
    )

    result = detect_events_threshold(
        work_data,
        time,
        threshold,
        direction,
        refractory_period,
        rolling_baseline_window_ms=rolling_baseline_window_ms,
        artifact_mask=combined_mask,
        use_quiescent_noise_floor=use_quiescent_noise_floor,
        quiescent_window_ms=quiescent_window_ms,
        rolling_baseline_method=str(kwargs.get("rolling_baseline_method", "median")),
        rolling_baseline_quantile=float(kwargs.get("rolling_baseline_quantile", 0.85)),
        barrage_sigma_clip=bool(kwargs.get("barrage_sigma_clip", False)),
    )

    if not result.is_valid:
        return {"module_used": "synaptic_events", "metrics": {"event_error": result.error_message}}

    _sub_idx = np.asarray(result.event_indices if result.event_indices is not None else [], dtype=int)
    ignore_sp = bool(kwargs.get("ignore_spikes", False))
    extend_bl = bool(kwargs.get("extend_to_baseline", True) or ignore_sp)
    bl_win_ms = float(kwargs.get("baseline_window_ms", 5.0))
    sp_mode = str(kwargs.get("spiked_event_mode", "Spike Tail Subtracted (Fit to Baseline)"))
    sp_low = sp_mode.strip().lower()
    do_reconstruct = ignore_sp and ("exclude" not in sp_low and "subthreshold only" not in sp_low)
    if do_reconstruct and spike_eps:
        _idx, bl_bundle, rec_map = _merge_reconstructed_spiked_events(
            work_data,
            time,
            sampling_rate,
            _sub_idx,
            spike_eps,
            direction,
            baseline_mode,
            stim_arr,
            combined_mask,
            pre_stim_ms=bl_win_ms,
            removal_mode=sp_mode,
        )
    else:
        _idx = _sub_idx
        rec_map = {}
        bl_bundle = compute_baseline_curves_for_events(
            data=work_data,
            time=time,
            sampling_rate=sampling_rate,
            peak_indices=_idx,
            polarity=direction,
            baseline_mode=baseline_mode,
            stim_onsets_s=stim_arr,
            pre_stim_ms=bl_win_ms,
            spike_episodes=spike_eps,
            exclusion_mask=combined_mask,
        )
    bl_bundle["_removal_mode"] = sp_mode
    local_baselines = bl_bundle["local_baselines"]
    include_ov = not bool(kwargs.get("_skip_plot_overlays", False))
    char = characterize_detected_events(
        data=work_data,
        time=time,
        sampling_rate=sampling_rate,
        peak_indices=_idx,
        polarity=direction,
        local_baselines=local_baselines,
        baseline_curves=bl_bundle["baseline_curves"],
        stim_onsets_s=stim_arr,
        fit_biexp=bool(compute_kinetics),
        exclusion_mask=combined_mask,
        extend_to_baseline=extend_bl,
        reconstructed_map=rec_map,
        baseline_bundle=bl_bundle,
        include_overlays=include_ov,
    )
    blanked_ov = (
        build_blanked_spike_overlays(
            work_data,
            time,
            spike_eps if ignore_sp else None,
            rec_map,
            sampling_rate=sampling_rate,
            polarity=direction,
            spike_cutoff=float(kwargs.get("spike_cutoff", -20.0)),
            stim_onsets_s=stim_arr,
            baseline_bundle=bl_bundle,
            removal_mode=sp_mode,
            event_onsets_s=char["arrays"]["event_onset_times_s"],
        )
        if include_ov
        else {
            "_blanked_spike_x": None,
            "_blanked_spike_y": None,
            "_blanked_spike_base": None,
            "_blanked_spike_spans": [],
        }
    )

    event_charges = (
        list(char["arrays"]["event_charges"])
        if ignore_sp
        else [
            calculate_event_charge_dynamic(
                work_data, int(idx), sampling_rate, float(local_baselines[k]), polarity=direction
            )
            for k, idx in enumerate(_idx)
        ]
    )
    mean_charge = float(np.mean(event_charges)) if event_charges else float("nan")

    clean_for_med = work_data[~combined_mask] if (combined_mask is not None and np.any(~combined_mask)) else work_data
    baseline_median = float(np.median(clean_for_med)) if len(clean_for_med) > 0 else 0.0
    abs_thr = abs(float(threshold))
    plot_thr_level = (baseline_median - abs_thr) if direction == "negative" else (baseline_median + abs_thr)
    dur_s = float(time[-1] - time[0]) if len(time) > 1 else 0.0
    eff_count = len(char["arrays"]["event_times"])
    eff_freq = (eff_count / dur_s) if dur_s > 0 else 0.0
    eff_amps, eff_mean_amp, eff_amp_sd = _resolve_aligned_wrapper_amplitudes(
        result,
        char["arrays"],
        _idx,
        direction,
        has_reconstructed_spikes=bool(rec_map),
        explicit_baseline_mode=(
            bool(stim_arr is not None and len(stim_arr) > 0)
            or not str(baseline_mode).strip().lower().startswith(("rolling", "individual"))
        ),
    )

    skew_stats = _compute_skewed_event_distribution_stats(eff_amps, char["arrays"]["event_times"])

    metrics_out: Dict[str, Any] = {
        "event_count": eff_count,
        "frequency_hz": eff_freq,
        "mean_amplitude": eff_mean_amp,
        "amplitude_sd": eff_amp_sd,
        **skew_stats,
        "resting_baseline": bl_bundle["resting_baseline"],
        "baseline_mode": baseline_mode,
        "spikes_ignored_count": n_spikes_ignored,
        **char["summary"],
        "mean_event_charge": mean_charge,
        **char["arrays"],
        "event_amplitudes": eff_amps,
        "event_charges": event_charges,
        **char["overlays"],
        **blanked_ov,
        "_stim_onsets": (stim_arr.tolist() if stim_arr is not None and len(stim_arr) > 0 else None),
        "_baseline_curve_x": bl_bundle["_baseline_curve_x"],
        "_baseline_curve_y": bl_bundle["_baseline_curve_y"],
        "_baseline_calc_windows": bl_bundle.get("_baseline_calc_windows"),
        "_event_charges": event_charges,
        "_baseline_median": baseline_median,
        "_plot_threshold_level": plot_thr_level,
        "artifact_mask": artifact_mask,
        **art_diag,
        "_result_obj": result,
    }
    return {
        "module_used": "synaptic_events",
        "metrics": metrics_out,
        "warnings": stim_warnings,
    }


# ---------------------------------------------------------------------------
# 2. Parametric Template Matching
# ---------------------------------------------------------------------------


def detect_events_template(  # noqa: C901
    data: np.ndarray,
    sampling_rate: float,
    threshold_std: float,
    tau_rise: float,
    tau_decay: float,
    polarity: str = "negative",
    rolling_baseline_window_ms: Optional[float] = 100.0,
    artifact_mask: Optional[np.ndarray] = None,
    time: Optional[np.ndarray] = None,
    min_event_distance_ms: float = 0.0,
    kernel_multipliers: Optional[List[float]] = None,
    kernel_shape: str = "bi-exponential",
    rolling_baseline_method: str = "median",
    rolling_baseline_quantile: float = 0.85,
    barrage_sigma_clip: bool = False,
) -> EventDetectionResult:
    """Detect events using a multi-kernel matched-filter bank.

    Kernels are built using *tau_rise* and *tau_decay* scaled by each value in
    *kernel_multipliers* (default ``[1.0, 2.0, 3.0]``) to tolerate dendritic
    filtering that prolongs event decay (Cable theory predicts a ~2-3x slowdown
    for distal inputs).  A combined z-score trace (pointwise maximum across all
    filtered traces) is used for peak detection, improving sensitivity to both
    somatic and dendritic events.
    """
    try:
        if data is None or len(data) < 2:
            return EventDetectionResult(
                value=0,
                unit="Hz",
                is_valid=False,
                error_message="Insufficient data samples for template detection",
            )
        if sampling_rate <= 0:
            return EventDetectionResult(
                value=0,
                unit="Hz",
                is_valid=False,
                error_message="sampling_rate must be positive",
            )
        if tau_decay <= 0:
            return EventDetectionResult(
                value=0,
                unit="Hz",
                is_valid=False,
                error_message="tau_decay must be positive",
            )

        dt = 1.0 / sampling_rate
        data, nan_mask_tpl = _sanitize_nonfinite_trace(data)
        n_points = len(data)

        def _build_kernel(td: float) -> np.ndarray:
            """Build normalised kernel: mono-exponential or bi-exponential (alpha-function)."""
            if td <= 0:
                raise ValueError("tau_decay must be positive")
            if kernel_shape == "mono-exponential" or tau_rise <= 0:
                t_k = np.arange(0, max(dt, 5.0 * td), dt)
                k = np.exp(-t_k / td)
            elif td == tau_rise:
                t_k = np.arange(0, max(dt, 5.0 * td), dt)
                k = t_k * np.exp(-t_k / td)  # alpha function
            else:
                t_k = np.arange(0, max(dt, 5.0 * max(td, tau_rise)), dt)
                k = np.exp(-t_k / td) - np.exp(-t_k / tau_rise)  # bi-exponential
            max_abs = np.max(np.abs(k))
            if max_abs > 0:
                k = k / max_abs
            return k

        _multipliers: List[float] = kernel_multipliers if kernel_multipliers else [1.0, 2.0, 3.0]
        kernels = [_build_kernel(tau_decay * scale) for scale in _multipliers]
        if tau_decay > 0.012:
            burst_td = max(2.2 * max(tau_rise, dt), min(0.28 * tau_decay, 0.007))
            if burst_td < tau_decay * min(_multipliers) * 0.85:
                kernels.append(_build_kernel(burst_td))
        clean_src = interpolate_masked_transients(data, artifact_mask) if artifact_mask is not None else data

        if rolling_baseline_window_ms is not None and rolling_baseline_window_ms > 0:
            eff_roll_ms = max(float(rolling_baseline_window_ms), 8.0 * float(tau_decay) * 1000.0)
            window_samples = int((eff_roll_ms / 1000.0) * sampling_rate)
            if window_samples % 2 == 0:
                window_samples += 1
            if window_samples >= 3:
                baseline = _compute_rolling_baseline_trace(
                    clean_src,
                    window_samples,
                    polarity=polarity,
                    method=rolling_baseline_method,
                    quantile=rolling_baseline_quantile,
                )
                baseline_corrected_data = clean_src - baseline
            else:
                baseline_corrected_data = clean_src
        else:
            baseline_corrected_data = clean_src

        is_negative = polarity == "negative"
        work_data = -baseline_corrected_data if is_negative else baseline_corrected_data

        raw_q_rms = 0.0
        if artifact_mask is not None or barrage_sigma_clip:
            unmasked_w = (
                work_data[~artifact_mask] if (artifact_mask is not None and np.any(~artifact_mask)) else work_data
            )
            raw_q_rms, _ = find_quiescent_baseline_rms(
                unmasked_w,
                sampling_rate,
                window_ms=25.0,
                sigma_clip=bool(barrage_sigma_clip),
                event_oriented_positive=True,
            )

        n_kernels = len(kernels)
        z_primary: Optional[np.ndarray] = None
        z_last: Optional[np.ndarray] = None
        z_score_trace: Optional[np.ndarray] = None
        primary_mad = 1e-12
        for k_idx, k in enumerate(kernels):
            # Zero-mean causal cross-correlation aligned directly to each kernel's peak index
            # so events near the end of the recording are never truncated by mode="same" shifts.
            k_zm = k - float(np.mean(k))
            matched_k = k_zm[::-1]
            padded_w = np.pad(work_data, (0, max(0, len(k_zm) - 1)), mode="constant")
            filtered = signal.fftconvolve(padded_w, matched_k, mode="valid")[:n_points]
            del padded_w
            mad_k = float(median_abs_deviation(filtered, scale="normal"))
            if k_idx == 0:
                primary_mad = mad_k if mad_k > 0 else 1e-12
            if (artifact_mask is not None or barrage_sigma_clip) and raw_q_rms > 0.0:
                theo_sd = float(raw_q_rms) * float(np.linalg.norm(matched_k))
                mad_k = min(mad_k, max(1.35 * theo_sd, 1e-12))
            if mad_k == 0:
                mad_k = 1e-12
            med_f = float(np.median(filtered))
            filtered -= med_f
            filtered /= mad_k
            k_pk = int(np.argmax(k))
            if 0 < k_pk < n_points:
                filtered[k_pk:] = filtered[: n_points - k_pk]
                filtered[:k_pk] = 0.0
            z = filtered
            if z_score_trace is None:
                z_score_trace = z.copy()
            else:
                np.maximum(z_score_trace, z, out=z_score_trace)
            if k_idx == 0:
                z_primary = z
            elif k_idx == n_kernels - 1 and n_kernels > 1:
                z_last = z

        assert z_primary is not None and z_score_trace is not None
        mad = primary_mad

        if min_event_distance_ms > 0:
            min_dist_samples = int((min_event_distance_ms / 1000.0) * sampling_rate)
        else:
            eff_min_s = max(1.8 * max(0.0, float(tau_rise)), min(float(tau_decay), 0.006))
            min_dist_samples = int(eff_min_s * sampling_rate)
        if min_dist_samples < 1:
            min_dist_samples = 1

        prom_z = max(0.8, 0.30 * float(threshold_std))
        # Seed with the sharp primary (1x) and burst kernels first so their unstretched
        # peak timestamps take precedence over 2x/3x dendritic kernels.
        seed_peaks, _ = signal.find_peaks(
            z_primary,
            height=threshold_std,
            prominence=prom_z,
            distance=min_dist_samples,
        )
        merged_z = sorted(int(p) for p in seed_peaks.tolist())
        extra_traces = [z_last, z_score_trace] if (n_kernels > 1 and z_last is not None) else [z_score_trace]
        for extra_z in extra_traces:
            cand_p, _ = signal.find_peaks(
                extra_z,
                height=threshold_std,
                prominence=prom_z,
                distance=min_dist_samples,
            )
            for p_raw in cand_p.tolist():
                p_cand = int(p_raw)
                if not merged_z:
                    merged_z.append(p_cand)
                    continue
                pos = bisect_left(merged_z, p_cand)
                too_close = False
                if pos < len(merged_z) and (merged_z[pos] - p_cand) < min_dist_samples:
                    too_close = True
                if pos > 0 and (p_cand - merged_z[pos - 1]) < min_dist_samples:
                    too_close = True
                if not too_close:
                    merged_z.insert(pos, p_cand)
        peak_indices = np.asarray(merged_z, dtype=int)

        # Peak refinement: z_score peaks are already aligned to kernel_peak_idx (template_offset = 0).
        template_offset = 0
        refine_radius = max(
            10, int(min(tau_decay * max(_multipliers), max(5.0 * tau_rise, 0.5 * tau_decay, 0.015)) * sampling_rate)
        )
        _refine_search = (-clean_src if is_negative else clean_src) if tau_decay >= 0.015 else work_data

        if artifact_mask is not None and len(peak_indices) > 0:
            sh_check = np.clip(peak_indices + template_offset, 0, n_points - 1)
            peak_indices = peak_indices[(sh_check < len(artifact_mask)) & (~artifact_mask[sh_check])]

        eff_refine_r = (
            min(refine_radius, max(12, int(max(5.0 * tau_rise, 0.45 * tau_decay, 0.008) * sampling_rate)))
            if artifact_mask is not None
            else refine_radius
        )
        if len(peak_indices) > 0:
            corrected_indices = np.empty_like(peak_indices)
            for i, idx in enumerate(peak_indices):
                shifted = int(np.clip(int(idx) + template_offset, 0, n_points - 1))
                left_lim = max(0, (int(peak_indices[i - 1]) + int(idx)) // 2 + template_offset) if i > 0 else 0
                right_lim = (
                    min(n_points, (int(idx) + int(peak_indices[i + 1])) // 2 + template_offset + 1)
                    if i + 1 < len(peak_indices)
                    else n_points
                )
                win_start = max(left_lim, max(0, shifted - eff_refine_r))
                win_end = min(right_lim, min(n_points, shifted + eff_refine_r + 1))
                if artifact_mask is not None and win_end > win_start:
                    cl_lo, cl_hi = _clamp_bounds_against_mask(shifted, win_start, win_end - 1, artifact_mask)
                    win_start, win_end = cl_lo, cl_hi + 1
                if win_end <= win_start:
                    corrected_indices[i] = shifted
                else:
                    local_peak = int(np.argmax(_refine_search[win_start:win_end]))
                    corrected_indices[i] = win_start + local_peak
            uniq_corr = np.unique(corrected_indices)
            if len(uniq_corr) > 1 and min_dist_samples > 1:
                dedup_pks: List[int] = [int(uniq_corr[0])]
                for nxt_p in uniq_corr[1:].tolist():
                    p_cur = int(nxt_p)
                    if p_cur - dedup_pks[-1] < min_dist_samples:
                        if float(_refine_search[p_cur]) > float(_refine_search[dedup_pks[-1]]):
                            dedup_pks[-1] = p_cur
                    else:
                        dedup_pks.append(p_cur)
                peak_indices = np.asarray(dedup_pks, dtype=int)
            else:
                peak_indices = uniq_corr

        if artifact_mask is not None and len(peak_indices) > 0:
            n_mask = len(artifact_mask)
            valid_mask = peak_indices < n_mask
            not_artifact = ~artifact_mask[peak_indices[valid_mask]]
            peak_indices = peak_indices[valid_mask][not_artifact]
            q_rms = raw_q_rms if raw_q_rms > 0.0 else find_quiescent_baseline_rms(work_data, sampling_rate)[0]
            peak_indices, _ = _reject_post_mask_tail_peaks(
                peak_indices, data, artifact_mask, is_negative, sampling_rate, max(3.5 * q_rms, 0.45)
            )
            if len(peak_indices) > 0:
                k_r = max(1, min(15, int(round(0.0006 * max(1000.0, float(sampling_rate))))))
                oriented_raw = _edge_padded_smooth(
                    (-np.asarray(data, dtype=float)) if is_negative else np.asarray(data, dtype=float), k_r
                )
                rise_look = max(4, int(round(max(0.020, 4.0 * tau_rise) * sampling_rate)))
                rise_gate = max(4.0 * q_rms, 0.45)
                kept_tpl: List[int] = []
                for pk_c in peak_indices.tolist():
                    p_i = int(pk_c)
                    lo_r, hi_r = _clamp_bounds_against_mask(
                        p_i, max(0, p_i - rise_look), min(len(oriented_raw) - 1, p_i + k_r), artifact_mask
                    )
                    seg_r = oriented_raw[lo_r : p_i + 1]
                    near_right_mask = bool(np.any(artifact_mask[p_i : min(len(artifact_mask), p_i + k_r + 2)]))
                    not_rising_into_mask = (
                        (not near_right_mask)
                        or (hi_r <= p_i)
                        or (float(oriented_raw[p_i]) >= float(oriented_raw[hi_r]) - 0.5 * q_rms)
                    )
                    if (
                        seg_r.size >= 2
                        and not_rising_into_mask
                        and float(oriented_raw[p_i] - np.min(seg_r)) >= rise_gate
                    ):
                        kept_tpl.append(p_i)
                peak_indices = np.asarray(kept_tpl, dtype=int)
            clean_sl = data[~artifact_mask] if np.any(~artifact_mask) else data
            t_span = float(np.percentile(clean_sl, 98) - np.percentile(clean_sl, 2)) if len(clean_sl) >= 4 else 1.0
            sp_fl = min(2.2, max(0.35, 0.085 * t_span)) if t_span > 8.0 else 0.35
            eff_tpl_thr = max(float(threshold_std) * max(q_rms, 1e-6) * 2.5, 1.45 * sp_fl)
            peak_indices = _recover_pre_and_post_spike_events(
                peak_indices,
                data,
                artifact_mask,
                is_negative,
                sampling_rate,
                eff_tpl_thr,
                max(q_rms, 1e-6),
                min_dist_samples,
            )

        event_indices = peak_indices.astype(int)
        if nan_mask_tpl is not None and len(event_indices) > 0:
            for n0, n1 in _merge_boolean_runs(nan_mask_tpl, 1):
                if (n1 - n0 + 1) >= max(8, int(round(0.003 * sampling_rate))):
                    event_indices = event_indices[(event_indices < n0) | (event_indices > n1)]
        event_count = len(event_indices)
        if event_count > 0:
            guard_ms_tpl = max(0.8, min(15.0, float(tau_rise) * 1000.0 * 3.0))
            pre_win_ms_tpl = guard_ms_tpl + 2.5
            loc_bl_tpl = compute_local_pre_event_baseline(
                clean_src,
                event_indices,
                sampling_rate,
                pre_event_window_ms=pre_win_ms_tpl,
                polarity=polarity,
                baseline_method="pre_onset_mean",
                onset_guard_ms=guard_ms_tpl,
            )
            loc_ext_tpl = compute_local_pre_event_baseline(
                clean_src,
                event_indices,
                sampling_rate,
                pre_event_window_ms=pre_win_ms_tpl,
                polarity=polarity,
                baseline_method="local_extrema",
            )
            raw_pks_tpl = clean_src[event_indices]
            oriented_try = (loc_bl_tpl - raw_pks_tpl) if is_negative else (raw_pks_tpl - loc_bl_tpl)
            eff_bl_tpl = np.where(oriented_try > 0.0, loc_bl_tpl, loc_ext_tpl)
            event_amplitudes = raw_pks_tpl - eff_bl_tpl
        else:
            event_amplitudes = np.array([])

        if time is not None and len(time) == n_points:
            time_axis = time
        else:
            time_axis = np.arange(n_points) * dt
        event_times = time_axis[event_indices] if event_count > 0 else np.array([])
        duration = float(time_axis[-1] - time_axis[0]) if len(time_axis) > 1 else 0.0
        freq_hz = (event_count / duration) if duration > 0 else 0.0
        mean_amp = float(np.mean(event_amplitudes)) if event_count > 0 else float("nan")
        amp_sd = float(np.std(event_amplitudes)) if event_count > 0 else float("nan")

        return EventDetectionResult(
            value=event_count,
            unit="counts",
            is_valid=True,
            event_count=event_count,
            frequency_hz=freq_hz,
            mean_amplitude=mean_amp,
            amplitude_sd=amp_sd,
            event_indices=event_indices,
            event_times=event_times,
            event_amplitudes=event_amplitudes,
            detection_method="template_matching",
            tau_rise_ms=tau_rise * 1000.0,
            tau_decay_ms=tau_decay * 1000.0,
            threshold_sd=threshold_std,
            summary_stats={"noise_mad": mad},
            direction=polarity,
            artifact_mask=artifact_mask,
        )

    except (ValueError, TypeError, IndexError, RuntimeError, ZeroDivisionError) as e:
        log.error(f"Error during template event detection: {e}", exc_info=True)
        return EventDetectionResult(value=0, unit="Hz", is_valid=False, error_message=str(e))


def _snap_filtered_peaks_to_raw(
    data: np.ndarray,
    detection_data: np.ndarray,
    indices: np.ndarray,
    direction: str,
    sampling_rate: float,
) -> np.ndarray:
    """Snap peak indices found on a pre-filtered trace to local extrema of raw *data*."""
    if detection_data is data or len(indices) == 0:
        return indices
    raw_search = -data if direction == "negative" else data
    r_tip = max(2, int(0.0005 * sampling_rate)) if sampling_rate > 0 else 2
    snapped = np.empty_like(indices)
    for k, pi in enumerate(indices):
        lo = max(0, int(pi) - r_tip)
        hi = min(len(data), int(pi) + r_tip + 1)
        snapped[k] = lo + int(np.argmax(raw_search[lo:hi])) if hi > lo else int(pi)
    return np.unique(snapped)


@AnalysisRegistry.register(
    "event_detection_deconvolution",
    label="Event (Template)",
    requires_secondary_channel=_OPTIONAL_EVENT_TTL_CHANNEL,
    plots=[
        {"name": "Trace", "type": "trace"},
        {"type": "vlines", "data": "_stim_onsets"},
        {"type": "blanked_spike_overlay"},
        {"type": "fill_between", "x": "_event_int_x", "y1": "_event_int_y", "y2": "_event_int_base"},
        {"type": "baseline_curve_overlay", "times_key": "_baseline_curve_x", "values_key": "_baseline_curve_y"},
        {"type": "trace_overlay", "start_time": "_event_window_starts_s", "end_time": "_event_window_ends_s"},
        {"type": "markers", "x": "_event_times", "y": "_event_peaks", "role": "primary", "symbol": "o"},
        {"type": "event_fit_overlay", "times_key": "_event_fit_times", "values_key": "_event_fit_values"},
        {"type": "artifact_overlay"},
    ],
    ui_params=[
        {
            "name": "kernel_shape",
            "label": "Kernel Shape:",
            "type": "choice",
            "choices": ["bi-exponential", "mono-exponential"],
            "default": "bi-exponential",
            "tooltip": (
                "bi-exponential uses distinct tau_rise and tau_decay (alpha-function shape). "
                "mono-exponential ignores tau_rise and uses only tau_decay."
            ),
        },
        {
            "name": "tau_rise_ms",
            "label": "Tau Rise (ms):",
            "type": "float",
            "default": 0.5,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "visible_when": {"param": "kernel_shape", "value": "bi-exponential"},
        },
        {
            "name": "tau_decay_ms",
            "label": "Tau Decay (ms):",
            "type": "float",
            "default": 5.0,
            "min": 0.05,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "threshold_sd",
            "label": "Threshold (SD):",
            "type": "float",
            "default": 4.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "direction",
            "label": "Direction:",
            "type": "choice",
            "choices": ["negative", "positive"],
            "default": "negative",
            "default_by_clamp_mode": {"voltage_clamp": "negative", "current_clamp": "positive"},
        },
        {
            "name": "rolling_baseline_window_ms",
            "label": "Rolling Baseline (ms):",
            "type": "float",
            "default": 100.0,
            "min": 0.0,
            "max": 5000.0,
            "decimals": 1,
        },
        {
            "name": "rolling_baseline_method",
            "label": "Rolling Baseline Estimator:",
            "type": "choice",
            "choices": ["Median (50th Percentile)", "Polarity Quantile (Dense Barrage)"],
            "default": "Median (50th Percentile)",
            "tooltip": (
                "Median (50th Percentile): standard sliding median detrending.\n"
                "Polarity Quantile (Dense Barrage): tracks the resting inter-event envelope "
                "(e.g. 85th percentile for negative events, 15th for positive) when dense event "
                "barrages occupy >50% of the rolling window."
            ),
        },
        {
            "name": "rolling_baseline_quantile",
            "label": "Barrage Quantile (0.5-0.98):",
            "type": "float",
            "default": 0.85,
            "min": 0.50,
            "max": 0.98,
            "decimals": 2,
            "visible_when": {"param": "rolling_baseline_method", "value": "Polarity Quantile (Dense Barrage)"},
        },
        {
            "name": "barrage_sigma_clip",
            "label": "Sigma-Clipped Noise (Dense Barrage)",
            "type": "bool",
            "default": False,
            "tooltip": (
                "Enable iterative asymmetric sigma-clipping + first-difference MAD noise fallback "
                "when continuous high-frequency barrages leave zero event-free quiescent windows."
            ),
        },
        *_SHARED_EVENT_BASELINE_SPIKE_UI_PARAMS,
        {
            "name": "min_event_distance_ms",
            "label": "Min Event Distance (ms):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 1000.0,
            "decimals": 1,
            "tooltip": "Minimum distance between events (ms). 0 = use tau_decay.",
        },
        {
            "name": "kernel_multipliers",
            "label": "Kernel Multipliers:",
            "type": "string",
            "default": "1.0, 2.0, 3.0",
            "tooltip": (
                "Comma-separated scaling factors for tau_decay to handle dendritic "
                "filtering. E.g. '1.0, 2.0, 3.0' (Cable theory predicts ~2-3x "
                "slowdown for distal inputs)."
            ),
        },
        *SHARED_ARTIFACT_REJECTION_UI_PARAMS,
        {
            "name": "filter_freq_hz",
            "label": "Filter Freq (Hz):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 100000.0,
            "decimals": 1,
            "hidden": True,
        },
    ],
)
def run_event_detection_template_wrapper(
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for template-matching event detection."""
    tau_rise_ms = kwargs.get("tau_rise_ms", 0.5)
    tau_decay_ms = kwargs.get("tau_decay_ms", 5.0)
    threshold_sd = kwargs.get("threshold_sd", 4.0)
    direction = kwargs.get("direction", "negative")
    baseline_mode = str(kwargs.get("baseline_mode", "Individual (Pre-Event)"))

    tau_rise = tau_rise_ms / 1000.0
    tau_decay = tau_decay_ms / 1000.0

    raw_multipliers: str = kwargs.get("kernel_multipliers", "1.0, 2.0, 3.0")
    try:
        kernel_multipliers: List[float] = [float(x.strip()) for x in raw_multipliers.split(",") if x.strip()]
        if not kernel_multipliers:
            raise ValueError("Empty multipliers list")
    except (ValueError, AttributeError):
        log.warning(
            "kernel_multipliers '%s' could not be parsed; using default [1.0, 2.0, 3.0].",
            raw_multipliers,
        )
        kernel_multipliers = [1.0, 2.0, 3.0]

    stim_arr, stim_warnings = resolve_optional_event_stim_onsets(time, kwargs)
    work_data, combined_mask, artifact_mask, n_spikes_ignored, spike_eps, art_diag = (
        prepare_artifact_corrected_trace_and_masks(data, time, sampling_rate, direction, kwargs, stim_onsets_s=stim_arr)
    )

    filter_freq_hz = float(kwargs.get("filter_freq_hz", 0.0) or 0.0)
    if work_data is not None and sampling_rate > 0 and 0.0 < filter_freq_hz < 0.5 * sampling_rate:
        from synaptipy.core import signal_processor

        src_for_lp = interpolate_masked_transients(work_data, combined_mask) if combined_mask is not None else work_data
        detection_data = signal_processor.lowpass_filter(src_for_lp.copy(), cutoff=filter_freq_hz, fs=sampling_rate)
    else:
        detection_data = work_data

    result = detect_events_template(
        data=detection_data,
        sampling_rate=sampling_rate,
        threshold_std=threshold_sd,
        tau_rise=tau_rise,
        tau_decay=tau_decay,
        polarity=direction,
        rolling_baseline_window_ms=kwargs.get("rolling_baseline_window_ms", 100.0),
        artifact_mask=combined_mask,
        time=time,
        min_event_distance_ms=kwargs.get("min_event_distance_ms", 0.0),
        kernel_multipliers=kernel_multipliers,
        kernel_shape=kwargs.get("kernel_shape", "bi-exponential"),
        rolling_baseline_method=str(kwargs.get("rolling_baseline_method", "median")),
        rolling_baseline_quantile=float(kwargs.get("rolling_baseline_quantile", 0.85)),
        barrage_sigma_clip=bool(kwargs.get("barrage_sigma_clip", False)),
    )

    if not result.is_valid:
        return {"module_used": "synaptic_events", "metrics": {"event_error": result.error_message}}

    _idx = np.asarray(result.event_indices if result.event_indices is not None else [], dtype=int)
    if len(_idx) > 0 and sampling_rate > 0 and 0.0 < filter_freq_hz < 0.5 * sampling_rate:
        clean_raw = interpolate_masked_transients(work_data, combined_mask) if combined_mask is not None else work_data
        _idx = _snap_filtered_peaks_to_raw(
            clean_raw, detection_data, _idx[(_idx >= 0) & (_idx < len(work_data))], direction, sampling_rate
        )
        if combined_mask is not None and len(_idx) > 0:
            _idx = _idx[~combined_mask[_idx]]

    ignore_sp = bool(kwargs.get("ignore_spikes", False))
    extend_bl = bool(kwargs.get("extend_to_baseline", True) or ignore_sp)
    bl_win_ms = float(kwargs.get("baseline_window_ms", 5.0))
    sp_mode = str(kwargs.get("spiked_event_mode", "Spike Tail Subtracted (Fit to Baseline)"))
    sp_low = sp_mode.strip().lower()
    do_reconstruct = ignore_sp and ("exclude" not in sp_low and "subthreshold only" not in sp_low)
    if do_reconstruct and spike_eps:
        _idx, bl_bundle, rec_map = _merge_reconstructed_spiked_events(
            work_data,
            time,
            sampling_rate,
            _idx,
            spike_eps,
            direction,
            baseline_mode,
            stim_arr,
            combined_mask,
            pre_stim_ms=bl_win_ms,
            removal_mode=sp_mode,
        )
    else:
        rec_map = {}
        bl_bundle = compute_baseline_curves_for_events(
            data=work_data,
            time=time,
            sampling_rate=sampling_rate,
            peak_indices=_idx,
            polarity=direction,
            baseline_mode=baseline_mode,
            stim_onsets_s=stim_arr,
            pre_stim_ms=bl_win_ms,
            spike_episodes=spike_eps,
            exclusion_mask=combined_mask,
        )
    bl_bundle["_removal_mode"] = sp_mode
    include_ov = not bool(kwargs.get("_skip_plot_overlays", False))
    char = characterize_detected_events(
        data=work_data,
        time=time,
        sampling_rate=sampling_rate,
        peak_indices=_idx,
        polarity=direction,
        local_baselines=bl_bundle["local_baselines"],
        baseline_curves=bl_bundle["baseline_curves"],
        stim_onsets_s=stim_arr,
        fit_biexp=bool(kwargs.get("compute_kinetics", True)),
        exclusion_mask=combined_mask,
        extend_to_baseline=extend_bl,
        reconstructed_map=rec_map,
        baseline_bundle=bl_bundle,
        include_overlays=include_ov,
    )
    blanked_ov = (
        build_blanked_spike_overlays(
            work_data,
            time,
            spike_eps if ignore_sp else None,
            rec_map,
            sampling_rate=sampling_rate,
            polarity=direction,
            spike_cutoff=float(kwargs.get("spike_cutoff", -20.0)),
            stim_onsets_s=stim_arr,
            baseline_bundle=bl_bundle,
            removal_mode=sp_mode,
            event_onsets_s=char["arrays"]["event_onset_times_s"],
        )
        if include_ov
        else {
            "_blanked_spike_x": None,
            "_blanked_spike_y": None,
            "_blanked_spike_base": None,
            "_blanked_spike_spans": [],
        }
    )
    meas_tr = char["summary"]["mean_tau_rise_ms"]
    meas_td = char["summary"]["mean_tau_decay_ms"]
    dur_s = float(time[-1] - time[0]) if len(time) > 1 else 0.0
    eff_count = len(char["arrays"]["event_times"])
    eff_freq = (eff_count / dur_s) if dur_s > 0 else 0.0
    eff_amps, eff_mean_amp, eff_amp_sd = _resolve_aligned_wrapper_amplitudes(
        result,
        char["arrays"],
        _idx,
        direction,
        has_reconstructed_spikes=bool(rec_map),
        explicit_baseline_mode=(
            bool(stim_arr is not None and len(stim_arr) > 0)
            or not str(baseline_mode).strip().lower().startswith(("rolling", "individual"))
        ),
    )

    skew_stats_tpl = _compute_skewed_event_distribution_stats(eff_amps, char["arrays"]["event_times"])

    metrics_out: Dict[str, Any] = {
        "event_count": eff_count,
        "frequency_hz": eff_freq,
        "mean_amplitude": eff_mean_amp,
        "amplitude_sd": eff_amp_sd,
        **skew_stats_tpl,
        "resting_baseline": bl_bundle["resting_baseline"],
        "baseline_mode": baseline_mode,
        "spikes_ignored_count": n_spikes_ignored,
        "template_tau_rise_ms": result.tau_rise_ms,
        "template_tau_decay_ms": result.tau_decay_ms,
        "tau_rise_ms": meas_tr if np.isfinite(meas_tr) else result.tau_rise_ms,
        "tau_decay_ms": meas_td if np.isfinite(meas_td) else result.tau_decay_ms,
        "threshold_sd": result.threshold_sd,
        **char["summary"],
        **char["arrays"],
        "event_amplitudes": eff_amps,
        **char["overlays"],
        **blanked_ov,
        "_stim_onsets": (stim_arr.tolist() if stim_arr is not None and len(stim_arr) > 0 else None),
        "_baseline_curve_x": bl_bundle["_baseline_curve_x"],
        "_baseline_curve_y": bl_bundle["_baseline_curve_y"],
        "_baseline_calc_windows": bl_bundle.get("_baseline_calc_windows"),
        "artifact_mask": artifact_mask,
        **art_diag,
        "_result_obj": result,
    }
    return {
        "module_used": "synaptic_events",
        "metrics": metrics_out,
        "warnings": stim_warnings,
    }


# ---------------------------------------------------------------------------
# Module-level tab aggregator
# ---------------------------------------------------------------------------
@AnalysisRegistry.register(
    "synaptic_events",
    label="Synaptic Events",
    requires_secondary_channel=_OPTIONAL_EVENT_TTL_CHANNEL,
    method_selector={
        "Amplitude": "event_detection_threshold",
        "Template": "event_detection_deconvolution",
    },
    ui_params=[],
    plots=[],
)
def synaptic_events_module(*_args, **_kwargs):
    """Module-level aggregator tab for synaptic event detection analyses."""
    return {}
