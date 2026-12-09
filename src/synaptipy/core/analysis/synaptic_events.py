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
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy import signal
from scipy.optimize import curve_fit
from scipy.stats import median_abs_deviation

from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.constants import NOISE_FLOOR_MIN_RMS
from synaptipy.core.results import EventDetectionResult
from synaptipy.core.signal_processor import find_artifact_windows

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Quiescent Noise Floor
# ---------------------------------------------------------------------------


def find_quiescent_baseline_rms(
    data: np.ndarray,
    sample_rate: float,
    window_ms: float = 20.0,
) -> Tuple[float, Tuple[int, int]]:
    """
    Identify the quietest (minimum-variance) segment in a trace via a sliding
    window and return its RMS as the noise floor.

    Unlike a fixed pre-trace window (e.g. ``trace[0:50]``), this approach is
    robust to recordings with spontaneous activity at the start: the search
    considers the *entire* trace, selecting the 20 ms chunk with the smallest
    variance regardless of its position.

    Args:
        data: 1D signal array (mV or pA).
        sample_rate: Sampling rate (Hz).
        window_ms: Duration of the sliding window (ms, default 20).

    Returns:
        Tuple of (rms_noise_floor, (start_idx, end_idx)) where the indices
        define the quiescent window used for the RMS calculation.
    """
    if data is None or len(data) < 2 or sample_rate <= 0:
        return NOISE_FLOOR_MIN_RMS, (0, len(data) if data is not None else 0)

    n = len(data)
    window_samples = min(n, max(2, int(window_ms / 1000.0 * sample_rate)))
    step_samples = max(1, window_samples // 2)

    min_var = np.inf
    best_start = 0

    for i in range(0, n - window_samples + 1, step_samples):
        chunk = data[i : i + window_samples]
        # Detrend each chunk to remove slow drift before computing variance so
        # that only high-frequency thermal noise is assessed.
        chunk_detrended = signal.detrend(chunk, type="linear")
        var = float(np.var(chunk_detrended))
        if var < min_var:
            min_var = var
            best_start = i

    best_end = best_start + window_samples
    quiescent_chunk = signal.detrend(data[best_start:best_end], type="linear")
    rms = float(np.sqrt(np.mean(quiescent_chunk**2)))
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

    tau_mono_ms = None
    try:
        p0_mono = [peak_amp, max(0.1, t_fit[-1] / 3.0)]
        bounds_mono = ([0.0, 0.01], [peak_amp * 10, t_fit[-1] * 20 + 1.0])
        popt_m, _ = curve_fit(mono_exp, t_fit, y_fit, p0=p0_mono, bounds=bounds_mono, maxfev=2000)
        tau_mono_ms = float(popt_m[1])
        result["tau_mono_ms"] = tau_mono_ms
        y_hat = mono_exp(t_fit, *popt_m)
        result["_fit_rel_time_s"] = np.arange(len(y_fit)) * dt
        result["_fit_values"] = (local_baseline - y_hat) if polarity == "negative" else (local_baseline + y_hat)
    except (ValueError, TypeError, RuntimeError) as exc_m:
        result["decay_fit_error"] = f"Mono-exp failed: {exc_m}"
        return result

    # --- Bi-exponential fit ---
    def bi_exp(t: np.ndarray, a_f: float, tau_f: float, a_s: float, tau_s: float) -> np.ndarray:
        return a_f * np.exp(-t / tau_f) + a_s * np.exp(-t / tau_s)

    try:
        p0_bi = [peak_amp * 0.6, tau_mono_ms * 0.4, peak_amp * 0.4, tau_mono_ms * 2.0]
        bounds_bi = (
            [0.0, 0.01, 0.0, 0.01],
            [peak_amp * 5, tau_mono_ms * 5, peak_amp * 5, tau_mono_ms * 50 + 1.0],
        )
        popt_b, _ = curve_fit(bi_exp, t_fit, y_fit, p0=p0_bi, bounds=bounds_bi, maxfev=4000)
        a_f, tau_f, a_s, tau_s = popt_b

        if a_f > 0 and a_s > 0 and tau_f > 0 and tau_s > 0 and abs(tau_f - tau_s) > 0.01:
            tau_fast = min(tau_f, tau_s)
            tau_slow = max(tau_f, tau_s)
            result["tau_fast_ms"] = float(tau_fast)
            result["tau_slow_ms"] = float(tau_slow)
            result["bi_exp_converged"] = True
            y_hat_bi = bi_exp(t_fit, *popt_b)
            result["_fit_values"] = (
                (local_baseline - y_hat_bi) if polarity == "negative" else (local_baseline + y_hat_bi)
            )
    except (ValueError, TypeError, RuntimeError):
        pass

    return result


# ---------------------------------------------------------------------------
# 1. Adaptive Threshold Detection
# ---------------------------------------------------------------------------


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
# Paired-Pulse Ratio with Residual Decay Subtraction
# ---------------------------------------------------------------------------


def _fit_p1_decay_residual(
    data: np.ndarray,
    time: np.ndarray,
    peak1_idx: int,
    s2_t: float,
    global_baseline: float,
    sample_rate: float,
) -> Tuple[float, float]:
    """Fit P1 decay tail; attempt bi-exponential first, fall back to mono-exp.

    A bi-exponential model captures both fast and slow decay components
    (e.g., AMPA fast-deactivation + NMDA slow-deactivation) and yields a
    more accurate residual estimate at P2 onset when two components are
    present.  If bi-exp optimisation fails to converge, the function falls
    back gracefully to a mono-exponential fit.

    Returns:
        Tuple of (residual_at_p2, tau_dominant_ms) where ``tau_dominant_ms``
        is the amplitude-weighted mean time constant for the bi-exp case or
        the single tau for the mono-exp case.
    """
    nan = float("nan")
    # Guard against negative max_decay_samples when stim2 is very close to peak1
    time_to_s2_samples = int((s2_t - time[peak1_idx]) * sample_rate) - 1
    max_decay_samples = min(int(0.2 * sample_rate), max(4, time_to_s2_samples))
    decay_end_idx = min(peak1_idx + max_decay_samples, len(data) - 1)

    if decay_end_idx <= peak1_idx + 3:
        return 0.0, nan

    t_decay = time[peak1_idx:decay_end_idx] - time[peak1_idx]
    i_decay = data[peak1_idx:decay_end_idx] - global_baseline
    t_at_s2 = s2_t - time[peak1_idx]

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
        bounds_bi = (
            [-np.inf, 1e-5, -np.inf, 1e-4],
            [np.inf, tau_guess * 2.0, np.inf, 2.0],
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
            residual_at_p2 = float(_bi_exp_ppr(t_at_s2, *popt_bi))
            # Amplitude-weighted dominant tau for reporting
            total_amp = abs(A_f) + abs(A_s)
            if total_amp > 0:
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
        residual_at_p2 = float(_mono_exp_ppr(t_at_s2, *popt))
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

    def _measure_peak(onset_s: float, baseline: float) -> Tuple[float, int]:
        return _measure_ppr_peak(data, time, onset_s, baseline, resp_samples, polarity)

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

        # P1 amplitude
        amp_p1, peak1_idx = _measure_peak(s1_t, global_baseline)
        if np.isnan(amp_p1) or amp_p1 == 0.0:
            result["error"] = "P1 amplitude is zero or NaN."
            return result
        result["amplitude_p1"] = amp_p1

        # Naive P2 amplitude (no correction)
        amp_p2_naive, peak2_idx = _measure_peak(s2_t, global_baseline)
        result["amplitude_p2_naive"] = amp_p2_naive
        if amp_p1 != 0.0:
            result["ppr_naive"] = float(amp_p2_naive / amp_p1)

        # ------------------------------------------------------------------ #
        # Fit mono-exponential decay to P1 tail to predict residual at S2    #
        # ------------------------------------------------------------------ #
        residual_at_p2, tau_p1_ms = _fit_p1_decay_residual(data, time, peak1_idx, s2_t, global_baseline, sample_rate)
        if not np.isnan(tau_p1_ms):
            result["tau_p1_ms"] = tau_p1_ms

        result["residual_at_p2"] = residual_at_p2

        # Corrected P2 amplitude: subtract the predicted residual from the baseline
        corrected_p2_baseline = global_baseline + residual_at_p2
        amp_p2_corrected, _ = _measure_peak(s2_t, corrected_p2_baseline)
        result["amplitude_p2_corrected"] = amp_p2_corrected

        if amp_p1 != 0.0:
            result["ppr"] = float(amp_p2_corrected / amp_p1)

    except (ValueError, TypeError, IndexError) as e:
        result["error"] = str(e)
        log.warning("calculate_paired_pulse_ratio: %s", e)

    return result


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

        if rolling_baseline_window_ms is not None and rolling_baseline_window_ms > 0:
            from scipy.ndimage import median_filter

            window_samples = int((rolling_baseline_window_ms / 1000.0) * fs)
            if window_samples % 2 == 0:
                window_samples += 1
            if window_samples >= 3:
                baseline = median_filter(data, size=window_samples)
                baseline_corrected_data = data - baseline
            else:
                baseline_corrected_data = data
        else:
            baseline_corrected_data = data

        is_negative = polarity == "negative"
        work_data = -baseline_corrected_data if is_negative else baseline_corrected_data

        if use_quiescent_noise_floor:
            # Dynamic noise floor: RMS of the quietest window in the trace
            quiescent_rms, _ = find_quiescent_baseline_rms(work_data, fs, window_ms=quiescent_window_ms)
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
            _search = data if not is_negative else -data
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

        event_indices = peaks.astype(int)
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


@AnalysisRegistry.register(
    "event_detection_threshold",
    label="Event (Amplitude)",
    plots=[
        {"name": "Trace", "type": "trace"},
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
            "name": "compute_kinetics",
            "label": "Compute Kinetics",
            "type": "bool",
            "default": False,
            "tooltip": "Fit exponential decays to every detected event and draw decay overlays.",
        },
        {
            "name": "reject_artifacts",
            "label": "Reject Slope Artifacts",
            "type": "bool",
            "default": False,
            "tooltip": "Detect and mask sharp stimulation or hardware slope artifacts before event detection.",
        },
        {
            "name": "artifact_slope_threshold",
            "label": "Artifact Slope Thresh:",
            "type": "float",
            "default": 20.0,
            "min": 0.0,
            "max": 1e6,
            "decimals": 1,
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
            "visible_when": {"param": "reject_artifacts", "value": True},
        },
    ],
)
def run_event_detection_threshold_wrapper(  # noqa: C901
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for adaptive threshold event detection."""
    threshold = kwargs.get("threshold", 5.0)
    direction = kwargs.get("direction", "negative")
    refractory_period = kwargs.get("refractory_period", 0.005)
    rolling_baseline_window_ms = kwargs.get("rolling_baseline_window_ms", 100.0)
    use_quiescent_noise_floor = kwargs.get("use_quiescent_noise_floor", True)
    quiescent_window_ms = float(kwargs.get("quiescent_window_ms", 20.0))
    compute_kinetics = kwargs.get("compute_kinetics", False)

    reject_artifacts = kwargs.get("reject_artifacts", False)
    artifact_mask = None
    if reject_artifacts:
        slope_thresh = kwargs.get("artifact_slope_threshold", 20.0)
        padding_ms = kwargs.get("artifact_padding_ms", 2.0)
        artifact_mask = find_artifact_windows(data, sampling_rate, slope_thresh, padding_ms)

    result = detect_events_threshold(
        data,
        time,
        threshold,
        direction,
        refractory_period,
        rolling_baseline_window_ms=rolling_baseline_window_ms,
        artifact_mask=artifact_mask,
        use_quiescent_noise_floor=use_quiescent_noise_floor,
        quiescent_window_ms=quiescent_window_ms,
    )

    if not result.is_valid:
        return {"module_used": "synaptic_events", "metrics": {"event_error": result.error_message}}

    _idx = np.asarray(result.event_indices if result.event_indices is not None else [], dtype=int)

    # Compute local pre-event baseline for each detected event (handles summating events).
    local_baselines = compute_local_pre_event_baseline(data, _idx, sampling_rate, polarity=direction)
    if len(_idx) > 0:
        if direction == "negative":
            local_amplitudes = local_baselines - data[_idx]
        else:
            local_amplitudes = data[_idx] - local_baselines
    else:
        local_amplitudes = np.array([], dtype=float)

    # Dynamic AUC: integrate each event charge with a dynamic boundary
    event_charges = []
    for k, idx in enumerate(_idx):
        lb = float(local_baselines[k]) if k < len(local_baselines) else float(np.mean(data))
        charge = calculate_event_charge_dynamic(data, idx, sampling_rate, lb, polarity=direction)
        event_charges.append(charge)
    mean_charge = float(np.mean(event_charges)) if event_charges else float("nan")

    # Bi-exponential decay kinetics (aggregate over all detected events)
    tau_fast_list = []
    tau_slow_list = []
    tau_mono_list = []
    event_fit_times: List[List[float]] = []
    event_fit_values: List[List[float]] = []

    if compute_kinetics:
        fit_baselines = compute_local_pre_event_baseline(
            data, _idx, sampling_rate, polarity=direction, baseline_method="pre_onset_mean"
        )
        for k, idx in enumerate(_idx):
            lb = float(fit_baselines[k]) if k < len(fit_baselines) else float(np.median(data))
            kin = fit_biexponential_decay(data, idx, sampling_rate, lb, polarity=direction)
            if kin["tau_mono_ms"] is not None:
                tau_mono_list.append(kin["tau_mono_ms"])
                if "_fit_rel_time_s" in kin and "_fit_values" in kin and int(idx) < len(time):
                    event_fit_times.append((float(time[int(idx)]) + kin["_fit_rel_time_s"]).tolist())
                    event_fit_values.append(np.asarray(kin["_fit_values"], dtype=float).tolist())
            if kin["bi_exp_converged"]:
                tau_fast_list.append(kin["tau_fast_ms"])
                tau_slow_list.append(kin["tau_slow_ms"])

    mean_tau_mono = float(np.mean(tau_mono_list)) if tau_mono_list else float("nan")
    mean_tau_fast = float(np.mean(tau_fast_list)) if tau_fast_list else float("nan")
    mean_tau_slow = float(np.mean(tau_slow_list)) if tau_slow_list else float("nan")

    baseline_median = float(np.median(data)) if len(data) > 0 else 0.0
    abs_thr = abs(float(threshold))
    plot_thr_level = (baseline_median - abs_thr) if direction == "negative" else (baseline_median + abs_thr)

    return {
        "module_used": "synaptic_events",
        "metrics": {
            "event_count": result.event_count,
            "frequency_hz": result.frequency_hz,
            "mean_amplitude": result.mean_amplitude,
            "amplitude_sd": result.amplitude_sd,
            "mean_local_amplitude": float(np.mean(local_amplitudes)) if local_amplitudes.size > 0 else float("nan"),
            "mean_event_charge": mean_charge,
            "tau_mono_ms": mean_tau_mono,
            "tau_fast_ms": mean_tau_fast,
            "tau_slow_ms": mean_tau_slow,
            "_baseline_median": baseline_median,
            "_plot_threshold_level": plot_thr_level,
            "_event_charges": event_charges,
            "_event_times": time[_idx].tolist() if len(_idx) > 0 else [],
            "_event_peaks": data[_idx].tolist() if len(_idx) > 0 else [],
            "_event_fit_times": event_fit_times if event_fit_times else None,
            "_event_fit_values": event_fit_values if event_fit_values else None,
            "_local_baselines": local_baselines.tolist() if local_baselines.size > 0 else [],
            "_local_amplitudes": local_amplitudes.tolist() if local_amplitudes.size > 0 else [],
            "artifact_mask": artifact_mask,
            "_result_obj": result,
        },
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

        if rolling_baseline_window_ms is not None and rolling_baseline_window_ms > 0:
            from scipy.ndimage import median_filter

            window_samples = int((rolling_baseline_window_ms / 1000.0) * sampling_rate)
            if window_samples % 2 == 0:
                window_samples += 1
            if window_samples >= 3:
                baseline = median_filter(data, size=window_samples)
                baseline_corrected_data = data - baseline
            else:
                baseline_corrected_data = data
        else:
            baseline_corrected_data = data

        is_negative = polarity == "negative"
        work_data = -baseline_corrected_data if is_negative else baseline_corrected_data

        # Compute filtered traces and z-scores for each kernel.
        # Each kernel's matched-filter peak is shifted from the true event time by
        # (kernel_peak_idx - kernel_center) samples; align all z-score traces to
        # the primary (1x) kernel reference so that the max-combination produces a
        # single sharp peak per event rather than multiple spread-out humps.
        primary_kernel = kernels[0]
        kernel_center_0 = (len(primary_kernel) - 1) // 2
        ref_offset = int(np.argmax(primary_kernel)) - kernel_center_0  # 1x shift

        z_traces = []
        for k in kernels:
            # Zero-mean template projection (Clements & Bekkers, 1997): subtracting
            # the template mean makes cross-correlation invariant to DC offsets and
            # eliminates zero-padded edge ramps in fftconvolve(..., mode="same").
            k_zm = k - float(np.mean(k))
            matched_k = k_zm[::-1]
            filtered = signal.fftconvolve(work_data, matched_k, mode="same")
            mad = median_abs_deviation(filtered, scale="normal")
            if mad == 0:
                mad = 1e-12
            z = (filtered - np.median(filtered)) / mad
            # Align this kernel's peak to the primary kernel's reference
            k_offset = int(np.argmax(k)) - (len(k) - 1) // 2
            relative_shift = k_offset - ref_offset
            if relative_shift != 0:
                z = np.roll(z, relative_shift)
                if relative_shift > 0:
                    z[:relative_shift] = 0.0
                else:
                    z[relative_shift:] = 0.0
            z_traces.append(z)

        z_score_trace = np.max(np.stack(z_traces, axis=0), axis=0)
        # Noise estimate from the primary (unscaled) zero-mean kernel for return metadata
        primary_zm = kernels[0] - float(np.mean(kernels[0]))
        mad = float(median_abs_deviation(signal.fftconvolve(work_data, primary_zm[::-1], mode="same"), scale="normal"))
        if mad == 0:
            mad = 1e-12

        if min_event_distance_ms > 0:
            min_dist_samples = int((min_event_distance_ms / 1000.0) * sampling_rate)
        else:
            min_dist_samples = int(tau_decay * sampling_rate)
        if min_dist_samples < 1:
            min_dist_samples = 1

        peak_indices, _ = signal.find_peaks(
            z_score_trace,
            height=threshold_std,
            prominence=max(1.0, 0.5 * float(threshold_std)),
            distance=min_dist_samples,
        )

        # Peak refinement: z_score peaks are aligned to the primary kernel reference,
        # so apply only the primary kernel's offset when searching for the raw data peak.
        kernel_peak_idx = int(np.argmax(primary_kernel))
        template_offset = kernel_peak_idx - kernel_center_0
        refine_radius = max(20, int(tau_decay * sampling_rate * max(_multipliers)))
        # Search polarity-oriented work_data within a Voronoi-bounded radius so argmax
        # locates the true inward (negative) or outward (positive) event extremum.
        _refine_search = work_data

        if len(peak_indices) > 0:
            corrected_indices = np.empty_like(peak_indices)
            for i, idx in enumerate(peak_indices):
                shifted = idx + template_offset
                left_lim = max(0, (int(peak_indices[i - 1]) + int(idx)) // 2 + template_offset) if i > 0 else 0
                right_lim = (
                    min(n_points, (int(idx) + int(peak_indices[i + 1])) // 2 + template_offset + 1)
                    if i + 1 < len(peak_indices)
                    else n_points
                )
                win_start = max(left_lim, max(0, shifted - refine_radius))
                win_end = min(right_lim, min(n_points, shifted + refine_radius + 1))
                if win_end <= win_start:
                    corrected_indices[i] = np.clip(shifted, 0, n_points - 1)
                else:
                    local_peak = int(np.argmax(_refine_search[win_start:win_end]))
                    corrected_indices[i] = win_start + local_peak
            peak_indices = np.unique(corrected_indices)

        if artifact_mask is not None and len(peak_indices) > 0:
            n_mask = len(artifact_mask)
            valid_mask = peak_indices < n_mask
            not_artifact = ~artifact_mask[peak_indices[valid_mask]]
            peak_indices = peak_indices[valid_mask][not_artifact]

        event_count = len(peak_indices)
        event_indices = peak_indices.astype(int)
        event_amplitudes = baseline_corrected_data[event_indices] if event_count > 0 else np.array([])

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
    plots=[
        {"name": "Trace", "type": "trace"},
        {"type": "markers", "x": "_event_times", "y": "_event_peaks", "role": "primary", "symbol": "o"},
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
        {
            "name": "reject_artifacts",
            "label": "Reject Slope Artifacts",
            "type": "bool",
            "default": False,
            "tooltip": "Detect and mask sharp stimulation or hardware slope artifacts before template matching.",
        },
        {
            "name": "artifact_slope_threshold",
            "label": "Artifact Slope Thresh:",
            "type": "float",
            "default": 20.0,
            "min": 0.0,
            "max": 1e6,
            "decimals": 1,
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
            "visible_when": {"param": "reject_artifacts", "value": True},
        },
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

    tau_rise = tau_rise_ms / 1000.0
    tau_decay = tau_decay_ms / 1000.0

    # Parse kernel_multipliers from the comma-separated string provided by the UI.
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

    reject_artifacts = kwargs.get("reject_artifacts", False)
    artifact_mask = None
    if reject_artifacts:
        slope_thresh = kwargs.get("artifact_slope_threshold", 20.0)
        padding_ms = kwargs.get("artifact_padding_ms", 2.0)
        artifact_mask = find_artifact_windows(data, sampling_rate, slope_thresh, padding_ms)

    filter_freq_hz = float(kwargs.get("filter_freq_hz", 0.0) or 0.0)
    if data is not None and sampling_rate > 0 and 0.0 < filter_freq_hz < 0.5 * sampling_rate:
        from synaptipy.core import signal_processor

        detection_data = signal_processor.lowpass_filter(data.copy(), cutoff=filter_freq_hz, fs=sampling_rate)
    else:
        detection_data = data

    result = detect_events_template(
        data=detection_data,
        sampling_rate=sampling_rate,
        threshold_std=threshold_sd,
        tau_rise=tau_rise,
        tau_decay=tau_decay,
        polarity=direction,
        rolling_baseline_window_ms=kwargs.get("rolling_baseline_window_ms", 100.0),
        artifact_mask=artifact_mask,
        time=time,
        min_event_distance_ms=kwargs.get("min_event_distance_ms", 0.0),
        kernel_multipliers=kernel_multipliers,
        kernel_shape=kwargs.get("kernel_shape", "bi-exponential"),
    )

    if not result.is_valid:
        return {"module_used": "synaptic_events", "metrics": {"event_error": result.error_message}}

    _idx = np.asarray(result.event_indices if result.event_indices is not None else [], dtype=int)
    if len(_idx) > 0:
        _idx = _snap_filtered_peaks_to_raw(
            data, detection_data, _idx[(_idx >= 0) & (_idx < len(data))], direction, sampling_rate
        )

    # Compute local pre-event baseline for each event (handles summating events).
    local_baselines = compute_local_pre_event_baseline(data, _idx, sampling_rate, polarity=direction)
    if len(_idx) > 0:
        if direction == "negative":
            local_amplitudes = local_baselines - data[_idx]
        else:
            local_amplitudes = data[_idx] - local_baselines
    else:
        local_amplitudes = np.array([], dtype=float)

    return {
        "module_used": "synaptic_events",
        "metrics": {
            "event_count": result.event_count,
            "frequency_hz": result.frequency_hz,
            "mean_amplitude": result.mean_amplitude,
            "amplitude_sd": result.amplitude_sd,
            "template_tau_rise_ms": result.tau_rise_ms,
            "template_tau_decay_ms": result.tau_decay_ms,
            "tau_rise_ms": result.tau_rise_ms,
            "tau_decay_ms": result.tau_decay_ms,
            "threshold_sd": result.threshold_sd,
            "mean_local_amplitude": float(np.mean(local_amplitudes)) if local_amplitudes.size > 0 else float("nan"),
            "_event_times": time[_idx].tolist() if len(_idx) > 0 else [],
            "_event_peaks": data[_idx].tolist() if len(_idx) > 0 else [],
            "_local_baselines": local_baselines.tolist() if local_baselines.size > 0 else [],
            "_local_amplitudes": local_amplitudes.tolist() if local_amplitudes.size > 0 else [],
            "artifact_mask": artifact_mask,
            "_result_obj": result,
        },
    }


# ---------------------------------------------------------------------------
# Module-level tab aggregator
# ---------------------------------------------------------------------------
@AnalysisRegistry.register(
    "synaptic_events",
    label="Synaptic Events",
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
