# src/synaptipy/core/analysis/evoked_responses.py
# -*- coding: utf-8 -*-
"""
Core Protocol Module 5: Evoked Responses.

Consolidates optogenetic/electrical stimulus synchronization (TTL-gated latency,
response probability, and trial-to-trial jitter), N-pulse Paired-Pulse Ratio
with iterative cumulative residual decay subtraction, and stimulus-train
short-term synaptic plasticity (STP).

All registry wrapper functions return::

    {
        "module_used": "evoked_responses",
        "metrics": { ... flat result keys ... }
    }

References
----------
- Sabatini, B. L., & Regehr, W. G. (1999). Annu. Rev. Physiol., 61, 521-542.
  doi:10.1146/annurev.physiol.61.1.521
- Kim, J., & Alger, B. E. (2001). J. Neurosci., 21(24), 9608-9618.
  doi:10.1523/JNEUROSCI.21-24-09608.2001
- Zucker, R. S., & Regehr, W. G. (2002). Annu. Rev. Physiol., 64, 355-405.
  doi:10.1146/annurev.physiol.64.092501.114547
- Wesseling, J. F., & Lo, D. C. (2002). J. Neurosci., 22(22), 9708-9720.
  doi:10.1523/JNEUROSCI.22-22-09708.2002
- Boyden, E. S., Zhang, F., Bamberg, E., Nagel, G., & Deisseroth, K. (2005).
  Nat. Neurosci., 8(9), 1263-1268. doi:10.1038/nn1525
- Regehr, W. G. (2012). Cold Spring Harb. Perspect. Biol., 4(7), a005702.
  doi:10.1101/cshperspect.a005702
- Thanawala, M. S., & Regehr, W. G. (2013). J. Neurosci., 33(11), 4625-4633.
  doi:10.1523/JNEUROSCI.4031-12.2013
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy import signal
from scipy.optimize import curve_fit

from synaptipy.core.analysis.protocol_averaging import extract_ttl_epochs
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.analysis.single_spike import detect_spikes_threshold
from synaptipy.core.analysis.synaptic_events import (
    SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    _align_manual_onsets_to_time_origin,
    _edge_padded_smooth,
    _estimate_intrinsic_spike_adp_cap,
    _estimate_spike_falloff_taus_ms,
    _fit_tail_component_to_rest,
    _locate_post_spike_crest_and_decay,
    _sanitize_nonfinite_trace,
    _unmasked_pre_stim_mean,
    build_blanked_spike_overlays,
    build_spike_exclusion_mask,
    characterize_detected_events,
    compute_baseline_curves_for_events,
    detect_events_template,
    detect_events_threshold,
    estimate_trial_resting_baseline,
    find_quiescent_baseline_rms,
    prepare_artifact_corrected_trace_and_masks,
    reconstruct_spiked_synaptic_event,
)
from synaptipy.core.results import AnalysisResult

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------


@dataclass
class OptoSyncResult(AnalysisResult):
    """Result object for optogenetic synchronization analysis."""

    optical_latency_ms: Optional[float] = None
    response_probability: Optional[float] = None
    spike_jitter_ms: Optional[float] = None
    spike_jitter_sample_sd_ms: Optional[float] = None
    stimulus_count: int = 0
    success_count: int = 0
    failure_count: int = 0
    stimulus_onsets: Optional[np.ndarray] = None
    stimulus_offsets: Optional[np.ndarray] = None
    responding_spikes: List[List[float]] = field(default_factory=list)
    parameters: Dict[str, Any] = field(default_factory=dict)

    def __repr__(self):
        if self.is_valid:
            lat = f"{self.optical_latency_ms:.2f}" if self.optical_latency_ms is not None else "N/A"
            prob = f"{self.response_probability:.2f}" if self.response_probability is not None else "N/A"
            jit = f"{self.spike_jitter_ms:.2f}" if self.spike_jitter_ms is not None else "N/A"
            return (
                f"OptoSyncResult(Latency={lat} ms, Prob={prob}, "
                f"Success={self.success_count}/{self.stimulus_count}, "
                f"Jitter={jit} ms)"
            )
        return f"OptoSyncResult(Error: {self.error_message})"


# ---------------------------------------------------------------------------
# TTL Extraction (canonical implementation imported from protocol_averaging)
# ---------------------------------------------------------------------------


def _find_spikes_in_window(spikes: np.ndarray, t_start: float, t_end: float) -> np.ndarray:
    """Vectorised helper: return spikes within [t_start, t_end]."""
    if spikes.size == 0:
        return np.array([])
    mask = (spikes >= t_start) & (spikes <= t_end)
    return spikes[mask]


# ---------------------------------------------------------------------------
# Core Analysis
# ---------------------------------------------------------------------------


def calculate_optogenetic_sync(
    ttl_data: Optional[np.ndarray],
    action_potential_times: np.ndarray,
    time: np.ndarray,
    ttl_threshold: float = 2.5,
    response_window_ms: float = 20.0,
    artifact_blanking_ms: float = 0.0,
    stimulus_onsets: Optional[np.ndarray] = None,
) -> OptoSyncResult:
    """
    Correlate TTL or manual stimulus onsets with action potential or synaptic event times.

    Args:
        ttl_data: Digital signal data trace (optional when *stimulus_onsets* is provided).
        action_potential_times: Pre-calculated spike/event times (seconds).
        time: Timestamps of the trace.
        ttl_threshold: Voltage threshold for TTL edge detection.
        response_window_ms: Search window for APs after stimulus onset (ms).
        artifact_blanking_ms: Post-onset window excluded from latency matching
            to reject photoelectric or electrical stimulus artifacts (ms).
        stimulus_onsets: Explicit stimulus onset timestamps (seconds) when no TTL channel was recorded.

    Returns:
        OptoSyncResult.
    """
    if stimulus_onsets is not None:
        onsets = np.asarray(stimulus_onsets, dtype=float).ravel()
        offsets = onsets.copy()
    else:
        if ttl_data is None or ttl_data.size == 0:
            return OptoSyncResult(value=None, unit="", is_valid=False, error_message="Empty TTL Data")
        onsets, offsets = extract_ttl_epochs(ttl_data, time, ttl_threshold)

    stimulus_count = len(onsets)

    if stimulus_count == 0:
        return OptoSyncResult(
            value=None,
            unit="",
            is_valid=False,
            error_message="No TTL stimuli detected above threshold",
        )

    window_s = response_window_ms / 1000.0
    blank_s = max(0.0, float(artifact_blanking_ms) / 1000.0)
    latencies = []
    responding_spikes = []
    response_count = 0

    for idx, onset in enumerate(onsets):
        win_start = float(onset) + blank_s
        win_end = float(onset) + window_s
        if idx + 1 < stimulus_count:
            win_end = min(win_end, float(onsets[idx + 1]) - 1e-9)
        valid_spikes = (
            _find_spikes_in_window(action_potential_times, win_start, win_end) if win_end >= win_start else np.array([])
        )
        responding_spikes.append(valid_spikes.tolist())
        if valid_spikes.size > 0:
            response_count += 1
            latencies.append((valid_spikes[0] - onset) * 1000.0)

    failure_count = stimulus_count - response_count

    # Latency and jitter are computed only over *successful* trials to prevent
    # NaN propagation from failure trials. Both population SD (spike_jitter_ms)
    # and Bessel-corrected sample SD (spike_jitter_sample_sd_ms, N-1) are stored.
    if response_count > 0:
        optical_latency_ms = float(np.mean(latencies))
        spike_jitter_ms = float(np.std(latencies)) if len(latencies) > 1 else 0.0
        spike_jitter_sample_sd_ms = float(np.std(latencies, ddof=1)) if len(latencies) > 1 else np.nan
        response_probability = float(response_count / stimulus_count)
    else:
        optical_latency_ms = np.nan
        spike_jitter_ms = np.nan
        spike_jitter_sample_sd_ms = np.nan
        response_probability = 0.0

    return OptoSyncResult(
        value=optical_latency_ms,
        unit="ms",
        is_valid=True,
        optical_latency_ms=optical_latency_ms,
        response_probability=response_probability,
        spike_jitter_ms=spike_jitter_ms,
        spike_jitter_sample_sd_ms=spike_jitter_sample_sd_ms,
        stimulus_count=stimulus_count,
        success_count=response_count,
        failure_count=failure_count,
        stimulus_onsets=onsets,
        stimulus_offsets=offsets,
        responding_spikes=responding_spikes,
        parameters={
            "ttl_threshold": ttl_threshold,
            "response_window_ms": response_window_ms,
            "artifact_blanking_ms": artifact_blanking_ms,
        },
    )


# ---------------------------------------------------------------------------
# Shared scatter-marker helper
# ---------------------------------------------------------------------------


def _peak_pos_s(
    data: np.ndarray,
    time: np.ndarray,
    onset_s: float,
    polarity: str,
    blank_s: float,
    win_s: float,
) -> Tuple[float, float]:
    """Return ``(peak_time, peak_raw_value)`` for scatter-plot overlays.

    Searches a post-stimulus window (after artifact blanking) for the extremum
    matching *polarity* and returns its time and raw signal value.  On failure
    (e.g. window out of range) falls back to the onset time and the signal
    value at that sample.

    Args:
        data: 1-D signal trace.
        time: 1-D time vector (same length as *data*).
        onset_s: Stimulus onset time in seconds.
        polarity: ``"negative"`` or ``"positive"``.
        blank_s: Artifact-blanking duration in seconds.
        win_s: Response-search window duration in seconds.

    Returns:
        Tuple of ``(peak_time_s, peak_raw_value)``.
    """
    i0 = int(np.searchsorted(time, onset_s + blank_s))
    i1 = min(int(np.searchsorted(time, onset_s + win_s)) + 1, len(data))
    if i1 <= i0:
        fallback = min(int(np.searchsorted(time, onset_s)), len(data) - 1)
        return float(time[fallback]), float(data[fallback])
    seg = data[i0:i1]
    off = int(np.argmin(seg) if polarity == "negative" else np.argmax(seg))
    return float(time[i0 + off]), float(seg[off])


# ---------------------------------------------------------------------------
# Paired-Pulse Ratio with Residual Subtraction
# ---------------------------------------------------------------------------


def calculate_paired_pulse_ratio(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    stim1_onset_s: float,
    stim2_onset_s: float,
    response_window_ms: float = 20.0,
    baseline_window_ms: float = 5.0,
    fit_decay_from_ms: float = 5.0,
    fit_decay_window_ms: float = 30.0,
    polarity: str = "negative",
    artifact_blanking_ms: float = 1.0,
    min_response_amplitude: float = 0.0,
) -> Dict[str, Any]:
    """Calculate Paired-Pulse Ratio with residual decay subtraction.

    Without subtracting the residual exponential decay of the first event
    under the second stimulus window, the measured amplitude of the second
    response is artificially inflated (facilitation) or deflated (depression),
    yielding biologically invalid PPR values.

    Algorithm:

    1. Measure amplitude of response 1 (R1) relative to its local pre-stimulus
       baseline.
    2. Fit a mono-exponential decay to the *tail* of R1 (from
       ``fit_decay_from_ms`` to ``fit_decay_window_ms`` after stim1_onset).
    3. Extrapolate the decay curve to estimate the residual baseline level at
       stim2_onset.
    4. Measure amplitude of response 2 (R2_raw) relative to its own pre-stimulus
       sample.
    5. Subtract the residual decay value from R2_raw to obtain R2_corrected.
    6. Return ``paired_pulse_ratio = R2_corrected / R1``.

    Args:
        data: 1-D voltage/current array (mV or pA).
        time: 1-D time array (s).
        stim1_onset_s: Time of first stimulus onset (s).
        stim2_onset_s: Time of second stimulus onset (s).
        response_window_ms: Duration after each stimulus to search for peak (ms).
        baseline_window_ms: Pre-stimulus baseline window (ms) to compute local
            baseline for each response.
        fit_decay_from_ms: Offset from stim1_onset to start fitting decay (ms).
            Should be after the initial transient.
        fit_decay_window_ms: Window duration for decay fit (ms).
        polarity: ``"negative"`` (inward/downward events, e.g. EPSCs) or
            ``"positive"``.
        artifact_blanking_ms: Duration (ms) after each stimulus onset to ignore
            when searching for the peak response (default 1.0).  Prevents the
            stimulus shock-wave artefact from being identified as the biological
            response peak.

    Returns:
        Dict with keys:

        - ``r1_amplitude``         – amplitude of first response (baseline-subtracted)
        - ``r2_amplitude_raw``     – raw amplitude of second response
        - ``r2_amplitude_corrected`` – R2 after subtracting residual decay
        - ``residual_at_stim2``    – estimated residual baseline at stim2_onset
        - ``paired_pulse_ratio``   – R2_corrected / R1
        - ``decay_tau_ms``         – time constant of first event decay (ms)
        - ``ppr_error``            – None on success; error string on failure
    """
    out: Dict[str, Any] = {
        "r1_amplitude": None,
        "r2_amplitude_raw": None,
        "r2_amplitude_corrected": None,
        "residual_at_stim2": None,
        "paired_pulse_ratio": None,
        "decay_tau_ms": None,
        "ppr_error": None,
    }

    if data.size < 2 or time.shape != data.shape:
        out["ppr_error"] = "Invalid data or time array"
        return out

    fs = 1.0 / float(time[1] - time[0])  # noqa: F841

    def _nearest_idx(t: float) -> int:
        return int(np.searchsorted(time, t))

    def _local_baseline(stim_onset_s: float) -> float:
        bl_dur_s = abs(float(baseline_window_ms)) / 1000.0
        if stim_onset_s <= float(time[0]) + 1e-5:
            fs_loc = 1.0 / float(time[1] - time[0]) if len(time) > 1 else 10000.0
            return estimate_trial_resting_baseline(
                data, time, fs_loc, pre_stim_ms=max(5.0, abs(baseline_window_ms)), polarity=polarity
            )
        bl_start_s = max(stim_onset_s - bl_dur_s, float(time[0]))
        i0 = _nearest_idx(bl_start_s)
        i1 = _nearest_idx(stim_onset_s)
        i1 = max(i0 + 1, i1)
        segment = data[i0:i1]
        return float(np.mean(segment)) if segment.size > 0 else float(data[_nearest_idx(stim_onset_s)])

    def _response_peak(
        stim_onset_s: float, baseline: float, max_end_s: Optional[float] = None
    ) -> Tuple[float, float, float]:
        """Return (peak_amplitude, raw_peak_value, peak_time_s) relative to baseline.

        Data within ``artifact_blanking_ms`` of the stimulus onset are excluded
        so that the stimulus artefact is never mistaken for the biological peak.
        """
        blank_s = artifact_blanking_ms / 1000.0
        win_start = _nearest_idx(stim_onset_s + blank_s)
        target_end_s = stim_onset_s + response_window_ms / 1000.0
        if max_end_s is not None and max_end_s > stim_onset_s:
            win_end = min(_nearest_idx(target_end_s) + 1, _nearest_idx(max_end_s), len(data))
        else:
            win_end = min(_nearest_idx(target_end_s) + 1, len(data))
        if win_end <= win_start:
            return 0.0, baseline, float(stim_onset_s)
        segment = data[win_start:win_end]
        if polarity == "negative":
            rel_idx = int(np.argmin(segment))
            peak_raw = float(segment[rel_idx])
            return baseline - peak_raw, peak_raw, float(time[win_start + rel_idx])
        rel_idx = int(np.argmax(segment))
        peak_raw = float(segment[rel_idx])
        return peak_raw - baseline, peak_raw, float(time[win_start + rel_idx])

    # --- R1 ---
    bl1 = _local_baseline(stim1_onset_s)
    r1_amp, _, _ = _response_peak(stim1_onset_s, bl1, max_end_s=stim2_onset_s)
    out["r1_amplitude"] = r1_amp

    if r1_amp <= 0:
        out["ppr_error"] = "R1 amplitude <= 0; cannot compute PPR"
        return out

    # --- Exponential decay fit on R1 tail ---
    def _mono_exp(t: np.ndarray, a: float, tau: float, c: float) -> np.ndarray:
        return a * np.exp(-t / tau) + c

    fit_start_s = stim1_onset_s + fit_decay_from_ms / 1000.0
    fit_end_s = stim1_onset_s + (fit_decay_from_ms + fit_decay_window_ms) / 1000.0
    fit_end_s = min(fit_end_s, stim2_onset_s)

    i_fit0 = _nearest_idx(fit_start_s)
    i_fit1 = _nearest_idx(fit_end_s)
    if i_fit1 - i_fit0 < 4:
        # Fallback: no residual correction
        bl2 = _local_baseline(stim2_onset_s)
        r2_amp_raw, _, _ = _response_peak(stim2_onset_s, bl2)
        out["r2_amplitude_raw"] = r2_amp_raw
        out["r2_amplitude_corrected"] = r2_amp_raw
        out["residual_at_stim2"] = 0.0
        out["decay_tau_ms"] = None
        if r1_amp > 0:
            out["paired_pulse_ratio"] = r2_amp_raw / r1_amp
        out["ppr_error"] = "Decay fit window too short; no residual correction applied"
        return out

    t_fit = (time[i_fit0:i_fit1] - time[i_fit0]) * 1000.0  # ms
    y_fit = data[i_fit0:i_fit1]
    # Amplitude at fit start relative to long-run asymptote (approx bl1)
    a0 = float(y_fit[0] - bl1) if polarity == "positive" else float(bl1 - y_fit[0])
    a0 = max(a0, 1e-6)
    tau0 = max(1.0, float(t_fit[-1]) / 3.0)

    residual_at_stim2 = 0.0
    tau_ms = None

    def _bi_exp(t: np.ndarray, a_f: float, tau_f: float, a_s: float, tau_s: float, c: float) -> np.ndarray:
        return a_f * np.exp(-t / tau_f) + a_s * np.exp(-t / tau_s) + c

    try:
        t_at_stim2_ms = (stim2_onset_s - time[i_fit0]) * 1000.0
        t_fit_abs = time[i_fit0:i_fit1]
        # Strict amplitude bound: ±3x R1 amplitude prevents parameter explosion.
        amp_bound = max(a0 * 3.0, abs(r1_amp) * 2.0, 1e-6)

        _fit_func = None
        _popt = None

        # ── Attempt bi-exponential fit (requires >= 8 samples for 5 params) ──
        if len(t_fit) >= 8:
            try:
                if polarity == "negative":
                    bi_p0 = [-a0 * 0.7, tau0 * 0.3, -a0 * 0.3, tau0, bl1]
                    bi_lower = [-amp_bound, 0.1, -amp_bound, 0.1, bl1 - abs(r1_amp) * 2]
                    bi_upper = [0.0, tau0 * 100, 0.0, tau0 * 100, bl1 + abs(r1_amp)]
                else:
                    bi_p0 = [a0 * 0.7, tau0 * 0.3, a0 * 0.3, tau0, bl1]
                    bi_lower = [0.0, 0.1, 0.0, 0.1, bl1 - abs(r1_amp)]
                    bi_upper = [amp_bound, tau0 * 100, amp_bound, tau0 * 100, bl1 + abs(r1_amp) * 2]
                popt_bi, pcov_bi = curve_fit(_bi_exp, t_fit, y_fit, p0=bi_p0, bounds=(bi_lower, bi_upper), maxfev=4000)
                # Fall back if covariance matrix cannot be estimated (degenerate fit).
                if np.any(~np.isfinite(pcov_bi)):
                    raise ValueError("Infinite covariance: bi-exp degenerate")
                a_f_fit, tau_f_fit, a_s_fit, tau_s_fit, _ = popt_bi
                total_amp = abs(a_f_fit) + abs(a_s_fit)
                if total_amp < 1e-12:
                    raise ValueError("Bi-exp amplitudes effectively zero")
                # Amplitude-weighted dominant time constant (section 15.5).
                tau_ms = (abs(a_f_fit) * tau_f_fit + abs(a_s_fit) * tau_s_fit) / total_amp
                _fit_func = _bi_exp
                _popt = popt_bi
            except (RuntimeError, ValueError) as _bi_exc:
                log.debug("PPR bi-exp failed (%s); falling back to mono-exp.", _bi_exc)

        # ── Mono-exponential fallback ──
        if _popt is None:
            try:
                if polarity == "negative":
                    popt_mono, _ = curve_fit(
                        _mono_exp,
                        t_fit,
                        y_fit,
                        p0=[-a0, tau0, bl1],
                        bounds=([-amp_bound, 0.1, bl1 - abs(r1_amp) * 2], [0.0, tau0 * 50, bl1 + abs(r1_amp)]),
                        maxfev=3000,
                    )
                else:
                    popt_mono, _ = curve_fit(
                        _mono_exp,
                        t_fit,
                        y_fit,
                        p0=[a0, tau0, bl1],
                        bounds=([0.0, 0.1, bl1 - abs(r1_amp)], [amp_bound, tau0 * 50, bl1 + abs(r1_amp) * 2]),
                        maxfev=3000,
                    )
                tau_ms = float(popt_mono[1])
                _fit_func = _mono_exp
                _popt = popt_mono
            except (RuntimeError, ValueError) as _mono_exc:
                log.debug("PPR mono-exp fallback failed (%s); tau_ms stays NaN.", _mono_exc)

        out["decay_tau_ms"] = tau_ms
        if _fit_func is not None and _popt is not None:
            residual_at_stim2 = float(_fit_func(t_at_stim2_ms, *_popt)) - bl1
            out["residual_at_stim2"] = residual_at_stim2
            # Store fitted curve for visual overlay (private keys hidden from results table).
            out["_ppr_fit_times"] = t_fit_abs.tolist()
            out["_ppr_fit_values"] = [float(_fit_func(tv, *_popt)) for tv in t_fit]
        else:
            residual_at_stim2 = 0.0
            out["residual_at_stim2"] = 0.0
            out["ppr_error"] = "Decay fit did not converge; no residual correction applied"
    except Exception as exc:
        log.warning("PPR decay fit failed: %s", exc)
        out["ppr_error"] = f"Decay fit failed: {exc}"

    # --- R2 ---
    bl2 = _local_baseline(stim2_onset_s)
    r2_amp_raw, r2_peak_raw, r2_peak_time_s = _response_peak(stim2_onset_s, bl2)
    out["r2_amplitude_raw"] = r2_amp_raw

    # Subtract the extrapolated R1 decay tail evaluated at R2's peak timestamp
    # (Zucker & Regehr 2002; Thanawala & Regehr 2013):
    #   v_tail_at_r2 = bl1 + residual(t_peak2)
    #   Negative polarity: r2_corrected = v_tail_at_r2 - r2_peak_raw
    #   Positive polarity: r2_corrected = r2_peak_raw - v_tail_at_r2
    if "_fit_func" in locals() and _fit_func is not None and _popt is not None:
        t_at_r2_peak_ms = (r2_peak_time_s - float(time[i_fit0])) * 1000.0
        v_tail_at_r2 = float(_fit_func(t_at_r2_peak_ms, *_popt))
    else:
        v_tail_at_r2 = bl1 + residual_at_stim2

    if polarity == "negative":
        r2_corrected = v_tail_at_r2 - r2_peak_raw
    else:
        r2_corrected = r2_peak_raw - v_tail_at_r2

    out["r2_amplitude_corrected"] = float(r2_corrected)

    if r1_amp > 0:
        ppr_val = float(r2_corrected) / r1_amp
        out["paired_pulse_ratio"] = ppr_val
        out["ppr"] = ppr_val

    return out


# ---------------------------------------------------------------------------
# N-Pulse Paired-Pulse Ratio
# ---------------------------------------------------------------------------


def calculate_n_pulse_ratio(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    stim_onsets: np.ndarray,
    response_window_ms: float = 20.0,
    baseline_window_ms: float = 5.0,
    fit_decay_from_ms: float = 5.0,
    fit_decay_window_ms: float = 30.0,
    polarity: str = "negative",
    artifact_blanking_ms: float = 1.0,
    min_response_amplitude: float = 0.0,
) -> Dict[str, Any]:
    """N-pulse PPR with iterative cumulative decay subtraction.

    For each pulse *i* the cumulative residual from all prior pulses'
    fitted decays is subtracted before measuring amplitude and fitting
    the current pulse's isolated decay (Thanawala & Regehr 2013;
    Wesseling & Lo 2002).

    Algorithm:

    1. Measure bl1 (resting baseline before stim 1).
    2. For pulse *i*:

       a. Find the peak in the raw trace.
       b. Evaluate the cumulative residual from all prior decay fits at the peak time.
       c. amplitude_corrected = (bl1 - peak) - cumulative_residual (per polarity).
       d. Subtract the cumulative residual from the raw trace in the decay-fit window.
       e. Fit mono-/bi-exponential to the isolated decay.
       f. Store the fit for use in subsequent pulses' corrections.

    3. ratio_i = amplitude_corrected_i / amplitude_corrected_1.

    The overlay curves shown on the raw trace are the isolated fits with
    the prior cumulative residual added back, so they visually align with
    the actual data.
    """
    n = len(stim_onsets)
    out: Dict[str, Any] = {
        "n_pulses": n,
        "amplitudes_raw": [],
        "amplitudes_corrected": [],
        "ratios": [],
        "decay_taus_ms": [],
        "residuals": [],
        "_all_fit_times": [],
        "_all_fit_values": [],
        "ppr_error": None,
    }

    if data.size < 2 or time.shape != data.shape:
        out["ppr_error"] = "Invalid data or time array"
        return out
    if n < 2:
        out["ppr_error"] = "Need at least 2 stimulus onsets"
        return out

    def _nearest_idx(t: float) -> int:
        return int(np.searchsorted(time, t))

    def _local_baseline(stim_onset_s: float) -> float:
        bl_dur_s = abs(float(baseline_window_ms)) / 1000.0
        if stim_onset_s <= float(time[0]) + 1e-5:
            fs_loc = 1.0 / float(time[1] - time[0]) if len(time) > 1 else 10000.0
            return estimate_trial_resting_baseline(
                data, time, fs_loc, pre_stim_ms=max(5.0, abs(baseline_window_ms)), polarity=polarity
            )
        bl_start_s = max(stim_onset_s - bl_dur_s, float(time[0]))
        i0 = _nearest_idx(bl_start_s)
        i1 = max(i0 + 1, _nearest_idx(stim_onset_s))
        seg = data[i0:i1]
        if seg.size > 0:
            return float(np.mean(seg))
        return float(data[_nearest_idx(stim_onset_s)])

    bl1 = _local_baseline(stim_onsets[0])
    fs_n = float(1.0 / (time[1] - time[0])) if len(time) > 1 and float(time[1] - time[0]) > 0 else 10000.0
    q_rms_n, _ = find_quiescent_baseline_rms(data, fs_n)
    failure_gate = max(3.5 * float(q_rms_n), max(0.0, float(min_response_amplitude)))

    # Fix asymptote to resting baseline bl1 so independent c_k offsets cannot
    # accumulate unboundedly across multi-pulse stimulus trains.
    def _mono_exp(t, a, tau):
        return a * np.exp(-t / tau) + bl1

    def _bi_exp(t, a_f, tau_f, a_s, tau_s):
        return a_f * np.exp(-t / tau_f) + a_s * np.exp(-t / tau_s) + bl1

    # Each entry: (fit_func, popt, t_ref_s) where t_ref_s is the absolute
    # time corresponding to t_rel=0 in the fit.  Evaluating at absolute
    # time t_abs: fit_func((t_abs - t_ref_s) * 1000, *popt).
    _decay_fits: list = []

    def _cumulative_residual_scalar(t_abs: float) -> float:
        total = 0.0
        for ff, pp, tr in _decay_fits:
            t_rel = (t_abs - tr) * 1000.0
            if t_rel >= 0:
                total += ff(t_rel, *pp) - bl1
        return total

    def _cumulative_residual_array(t_abs_arr: np.ndarray) -> np.ndarray:
        res = np.zeros(len(t_abs_arr))
        for ff, pp, tr in _decay_fits:
            t_rel = (t_abs_arr - tr) * 1000.0
            mask = t_rel >= 0
            if np.any(mask):
                res[mask] += ff(t_rel[mask], *pp) - bl1
        return res

    def _response_peak(onset_s: float, next_onset_s: Optional[float] = None) -> Tuple[float, float]:
        blank_s = artifact_blanking_ms / 1000.0
        win_s = response_window_ms / 1000.0
        end_s = onset_s + win_s
        if next_onset_s is not None:
            end_s = min(end_s, next_onset_s)
        i0 = _nearest_idx(onset_s + blank_s)
        i1 = min(_nearest_idx(end_s) + 1, len(data))
        if i1 <= i0:
            fb_idx = max(0, min(_nearest_idx(onset_s), len(data) - 1))
            return float(data[fb_idx]), float(time[fb_idx])
        seg = data[i0:i1]
        # Search on the residual-subtracted waveform so steep prior decay tails
        # do not shift peak detection onto the stimulus onset boundary.
        iso_seg = seg - _cumulative_residual_array(time[i0:i1]) if _decay_fits else seg
        idx = int(np.argmin(iso_seg)) if polarity == "negative" else int(np.argmax(iso_seg))
        return float(seg[idx]), float(time[i0 + idx])

    out["_peak_times"] = []
    out["_peak_amps"] = []
    out["_peak_indices"] = []
    out["_prior_ref_curves"] = []

    for i in range(n):
        next_onset = float(stim_onsets[i + 1]) if i < n - 1 else None
        peak_raw, peak_time = _response_peak(float(stim_onsets[i]), next_onset)
        out["_peak_times"].append(float(peak_time))
        out["_peak_amps"].append(float(peak_raw))
        pk_sample = min(len(data) - 1, max(0, _nearest_idx(float(peak_time))))
        out["_peak_indices"].append(int(pk_sample))
        prior_curve = (bl1 + _cumulative_residual_array(time)) if _decay_fits else np.full(len(data), bl1, dtype=float)
        out["_prior_ref_curves"].append(prior_curve)

        cum_res = _cumulative_residual_scalar(peak_time) if _decay_fits else 0.0

        bl_local = _local_baseline(stim_onsets[i])
        if polarity == "negative":
            amp_raw = bl_local - peak_raw
            amp_corrected = (bl1 - peak_raw) + cum_res
        else:
            amp_raw = peak_raw - bl_local
            amp_corrected = (peak_raw - bl1) - cum_res

        is_failure = bool(failure_gate > 0.0 and amp_corrected < failure_gate)
        if is_failure:
            amp_raw = 0.0
            amp_corrected = 0.0

        out["amplitudes_raw"].append(float(amp_raw))
        out["amplitudes_corrected"].append(float(amp_corrected))
        out["residuals"].append(float(cum_res))

        # --- Fit this pulse's isolated decay (skip noise fitting on synaptic failures) ---
        if i < n - 1:
            fit_end_s = float(stim_onsets[i + 1])
        else:
            fit_end_s = float(stim_onsets[i]) + (fit_decay_from_ms + fit_decay_window_ms) / 1000.0
        fit_end_s = min(fit_end_s, float(time[-1]))

        nominal_fit_start_s = float(stim_onsets[i]) + fit_decay_from_ms / 1000.0
        fit_start_s = max(nominal_fit_start_s, peak_time) if nominal_fit_start_s < fit_end_s else nominal_fit_start_s
        i_fit0 = _nearest_idx(fit_start_s)
        i_fit1 = _nearest_idx(fit_end_s)

        tau_ms = None
        if not is_failure and i_fit1 - i_fit0 >= 4:
            t_fit_abs = time[i_fit0:i_fit1]
            t_fit = (t_fit_abs - t_fit_abs[0]) * 1000.0

            # Subtract cumulative prior residual to isolate this pulse.
            y_raw = data[i_fit0:i_fit1].copy()
            if _decay_fits:
                y_fit = y_raw - _cumulative_residual_array(t_fit_abs)
            else:
                y_fit = y_raw

            a0 = float(y_fit[0] - bl1) if polarity == "positive" else float(bl1 - y_fit[0])
            a0 = max(a0, 1e-6)
            tau0 = max(1.0, float(t_fit[-1]) / 3.0)
            amp_bound = max(a0 * 3.0, abs(amp_corrected) * 2.0, 1e-6)

            _fit_func = None
            _popt = None

            if len(t_fit) >= 8:
                try:
                    if polarity == "negative":
                        bi_p0 = [-a0 * 0.7, tau0 * 0.3, -a0 * 0.3, tau0]
                        bi_lb = [-amp_bound, 0.1, -amp_bound, 0.1]
                        bi_ub = [0.0, tau0 * 100, 0.0, tau0 * 100]
                    else:
                        bi_p0 = [a0 * 0.7, tau0 * 0.3, a0 * 0.3, tau0]
                        bi_lb = [0.0, 0.1, 0.0, 0.1]
                        bi_ub = [amp_bound, tau0 * 100, amp_bound, tau0 * 100]
                    popt_bi, pcov_bi = curve_fit(
                        _bi_exp,
                        t_fit,
                        y_fit,
                        p0=bi_p0,
                        bounds=(bi_lb, bi_ub),
                        maxfev=4000,
                    )
                    if np.any(~np.isfinite(pcov_bi)):
                        raise ValueError("degenerate")
                    a_f, tau_f, a_s, tau_s = popt_bi
                    total = abs(a_f) + abs(a_s)
                    if total > 1e-12:
                        tau_ms = (abs(a_f) * tau_f + abs(a_s) * tau_s) / total
                    _fit_func = _bi_exp
                    _popt = popt_bi
                except (RuntimeError, ValueError):
                    pass

            if _popt is None:
                try:
                    if polarity == "negative":
                        popt_m, _ = curve_fit(
                            _mono_exp,
                            t_fit,
                            y_fit,
                            p0=[-a0, tau0],
                            bounds=([-amp_bound, 0.1], [0.0, tau0 * 50]),
                            maxfev=3000,
                        )
                    else:
                        popt_m, _ = curve_fit(
                            _mono_exp,
                            t_fit,
                            y_fit,
                            p0=[a0, tau0],
                            bounds=([0.0, 0.1], [amp_bound, tau0 * 50]),
                            maxfev=3000,
                        )
                    tau_ms = float(popt_m[1])
                    _fit_func = _mono_exp
                    _popt = popt_m
                except (RuntimeError, ValueError):
                    pass

            if _fit_func is not None and _popt is not None:
                _decay_fits.append((_fit_func, _popt, float(t_fit_abs[0])))

                # Overlay on the raw trace: isolated fit + prior residual.
                fit_isolated = np.array([_fit_func(tv, *_popt) for tv in t_fit])
                if len(_decay_fits) > 1:
                    prior_res = np.zeros(len(t_fit_abs))
                    for ff, pp, tr in _decay_fits[:-1]:
                        t_rel = (t_fit_abs - tr) * 1000.0
                        mask = t_rel >= 0
                        if np.any(mask):
                            prior_res[mask] += ff(t_rel[mask], *pp) - bl1
                    overlay = fit_isolated + prior_res
                else:
                    overlay = fit_isolated

                out["_all_fit_times"].append(t_fit_abs.tolist())
                out["_all_fit_values"].append(overlay.tolist())
            else:
                out["_all_fit_times"].append([])
                out["_all_fit_values"].append([])
        else:
            out["_all_fit_times"].append([])
            out["_all_fit_values"].append([])

        out["decay_taus_ms"].append(tau_ms)

    r1 = out["amplitudes_corrected"][0]
    if r1 > 0:
        out["ratios"] = [float(a) / r1 for a in out["amplitudes_corrected"]]
    else:
        out["ratios"] = [float("nan")] * n
        out["ppr_error"] = "R1 amplitude <= 0; cannot compute ratios"

    return out


def _collect_opto_pulse_amplitudes(
    scan: Dict[str, Any],
    potency_amps: List[float],
    peak_times: List[float],
    n_stim_eff: int,
    sp_excl_only: bool,
    opto_fail_gate: float,
) -> Tuple[List[float], List[float], List[float]]:
    """Partition per-pulse evoked amplitudes into total responses (0.0 on failures), potency, and hit peak times."""
    spiked_pos_set = set(scan.get("spiked_pulse_positions", []))
    pos_map = scan["pos_to_primary_k"]
    resp_with_fail: List[float] = []
    hit_potency: List[float] = []
    verified_hits: set = set()
    for p_idx in range(n_stim_eff):
        if p_idx in pos_map and pos_map[p_idx] < len(potency_amps):
            val_p = float(potency_amps[pos_map[p_idx]])
            if opto_fail_gate > 0.0 and abs(val_p) < opto_fail_gate:
                resp_with_fail.append(0.0)
            else:
                resp_with_fail.append(val_p)
                hit_potency.append(val_p)
                verified_hits.add(p_idx)
        elif sp_excl_only and p_idx in spiked_pos_set:
            continue
        else:
            resp_with_fail.append(0.0)
    resp_out = resp_with_fail if resp_with_fail else potency_amps
    primary_times = [
        float(peak_times[k_ev])
        for pos_p, k_ev in sorted(pos_map.items())
        if k_ev < len(peak_times) and (opto_fail_gate <= 0.0 or pos_p in verified_hits)
    ]
    return resp_out, hit_potency, primary_times


_SHARED_EVOKED_BASELINE_SPIKE_UI_PARAMS: List[Dict[str, Any]] = [
    {
        "name": "baseline_mode",
        "label": "Baseline Mode:",
        "type": "choice",
        "choices": ["Extrapolated Decay", "Individual (Pre-Pulse)", "Per-Trial (Recording Start)"],
        "default": "Extrapolated Decay",
        "tooltip": (
            "Extrapolated Decay (field standard): starts at recording-start / pre-train rest and extrapolates "
            "prior response or post-spike exponential decay under subsequent pulses.\n"
            "Individual (Pre-Pulse): averages Pre-Stim Baseline immediately before each stimulus.\n"
            "Per-Trial (Recording Start): flat resting baseline anchored at recording start / pre-Stim-1."
        ),
    },
    {
        "name": "baseline_window_ms",
        "label": "Pre-Stim Baseline (ms):",
        "type": "float",
        "default": 5.0,
        "min": -5000.0,
        "max": 5000.0,
        "decimals": 2,
        "tooltip": (
            "Duration (ms) immediately BEFORE stimulus onset [t_stim - duration, t_stim] averaged as baseline "
            "(both +5 and -5 use the 5 ms preceding stim; falls back to recording start if stim is at t=0)."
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
            "Mask suprathreshold action potentials / escape spikes, extrapolate underlying decay baseline, "
            "and either reconstruct expected underlying PSPs or keep subthreshold responses only."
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
            "Exclude Spiked Windows (Subthreshold Only): omits spiked pulses and measures non-spiking PSPs/PSCs only."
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
            "Voltage ceiling (e.g. -20 mV in CC) or excursion threshold (e.g. -1000 pA in VC) treated as a spike."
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
        "tooltip": (
            "Manual duration after downward spike crossing excluded before fitting/extrapolating "
            "the subthreshold tail."
        ),
        "visible_when": [
            {"param": "ignore_spikes", "value": True},
            {"param": "spike_pad_mode", "value": "Manual (ms)"},
        ],
    },
]

_SHARED_EVOKED_DETECTION_MODE_UI_PARAMS: List[Dict[str, Any]] = [
    {
        "name": "detection_mode",
        "label": "Detection Mode:",
        "type": "choice",
        "choices": ["Window Peak", "Events (Threshold)", "Events (Template)"],
        "default": "Window Peak",
        "tooltip": (
            "Window Peak: measure post-stimulus response peak inside each stimulus window.\n"
            "Events (Threshold): match adaptive-prominence detected synaptic events inside each stimulus window.\n"
            "Events (Template): match multi-scale template-filtered synaptic events inside each stimulus window."
        ),
    },
    {
        "name": "event_threshold",
        "label": "Event Threshold (pA/mV):",
        "type": "float",
        "default": 5.0,
        "default_by_clamp_mode": {"voltage_clamp": 5.0, "current_clamp": 2.0},
        "min": 0.0,
        "max": 1e9,
        "decimals": 3,
        "visible_when": {"param": "detection_mode", "value": "Events (Threshold)"},
    },
    {
        "name": "event_refractory_s",
        "label": "Refractory (s):",
        "type": "float",
        "default": 0.002,
        "min": 0.0,
        "max": 10.0,
        "decimals": 4,
        "visible_when": {"param": "detection_mode", "value": "Events (Threshold)"},
    },
    {
        "name": "template_tau_rise_ms",
        "label": "Tau Rise (ms):",
        "type": "float",
        "default": 0.5,
        "min": 0.0,
        "max": 1e9,
        "decimals": 3,
        "visible_when": {"param": "detection_mode", "value": "Events (Template)"},
    },
    {
        "name": "template_tau_decay_ms",
        "label": "Tau Decay (ms):",
        "type": "float",
        "default": 5.0,
        "min": 0.05,
        "max": 1e9,
        "decimals": 3,
        "visible_when": {"param": "detection_mode", "value": "Events (Template)"},
    },
    {
        "name": "template_threshold_sd",
        "label": "Template Threshold (SD):",
        "type": "float",
        "default": 4.0,
        "min": 0.0,
        "max": 1e9,
        "decimals": 2,
        "visible_when": {"param": "detection_mode", "value": "Events (Template)"},
    },
]


def _select_window_candidate_peaks(
    candidate_peak_indices: np.ndarray,
    idx_onset: int,
    idx_start: int,
    idx_end: int,
    full_spike_mask: np.ndarray,
    ignore_spikes: bool,
) -> Tuple[List[int], bool]:
    """Return all pre-detected subthreshold event candidate peaks inside ``[idx_start, idx_end)``."""
    in_win = candidate_peak_indices[(candidate_peak_indices >= idx_start) & (candidate_peak_indices < idx_end)]
    if ignore_spikes and in_win.size > 0:
        in_win = in_win[~full_spike_mask[in_win]]
    has_sp = bool(ignore_spikes and np.any(full_spike_mask[idx_onset:idx_end]))
    return [int(x) for x in in_win.tolist()], has_sp


def _resolve_candidate_peak_indices_for_mode(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    eff_pol: str,
    detection_mode: str,
    exclusion_mask: Optional[np.ndarray],
    kwargs: Dict[str, Any],
) -> Optional[np.ndarray]:
    """Run Threshold or Template event detection when requested by *detection_mode*, else return None."""
    mode = str(detection_mode or "Window Peak")
    if mode == "Events (Threshold)":
        ev_res = detect_events_threshold(
            data,
            time,
            threshold=float(kwargs.get("event_threshold", 5.0)),
            polarity=eff_pol,
            refractory_period=float(kwargs.get("event_refractory_s", 0.002)),
            artifact_mask=exclusion_mask,
        )
        return (
            np.asarray(ev_res.event_indices, dtype=int)
            if (ev_res.is_valid and ev_res.event_indices is not None)
            else np.array([], dtype=int)
        )
    if mode == "Events (Template)":
        ev_res = detect_events_template(
            data=data,
            sampling_rate=sampling_rate,
            threshold_std=float(kwargs.get("template_threshold_sd", 4.0)),
            tau_rise=float(kwargs.get("template_tau_rise_ms", 0.5)) / 1000.0,
            tau_decay=float(kwargs.get("template_tau_decay_ms", 5.0)) / 1000.0,
            polarity=eff_pol,
            time=time,
            artifact_mask=exclusion_mask,
        )
        return (
            np.asarray(ev_res.event_indices, dtype=int)
            if (ev_res.is_valid and ev_res.event_indices is not None)
            else np.array([], dtype=int)
        )
    return None


def _find_unmasked_pulse_peaks(  # noqa: C901
    data: np.ndarray,
    sampling_rate: float,
    idx_onset: int,
    idx_start: int,
    idx_end: int,
    ref_seg: np.ndarray,
    full_spike_mask: np.ndarray,
    eff_pol: str,
    ignore_spikes: bool,
    noise_rms: float,
    amp_floor: float,
    prev_peak_idx: int = -1,
    candidate_peak_indices: Optional[np.ndarray] = None,
) -> Tuple[List[int], bool]:
    """Return ``(sorted_abs_peak_indices, was_spiked)`` for a single post-stimulus window.

    When *ignore_spikes* is True (or *candidate_peak_indices* is supplied), detects all
    distinct prominent subthreshold synaptic events inside ``[idx_start, idx_end)``,
    including events whose rising foot began slightly before *idx_start*, while rejecting
    monotonic post-spike decay tails and flat baseline noise ripples.
    """
    seg = data[idx_start:idx_end]
    if seg.size == 0:
        return [], False
    is_neg = eff_pol == "negative"
    iso = (ref_seg - seg) if is_neg else (seg - ref_seg)

    if candidate_peak_indices is not None:
        return _select_window_candidate_peaks(
            candidate_peak_indices, idx_onset, idx_start, idx_end, full_spike_mask, ignore_spikes
        )

    if not ignore_spikes:
        return [idx_start + int(np.argmax(iso))], False

    seg_spike_mask = full_spike_mask[idx_start:idx_end]
    has_spike = bool(np.any(full_spike_mask[idx_onset:idx_end]))
    if int(np.sum(~seg_spike_mask)) < 4:
        return [], has_spike

    fs_eff = max(1000.0, float(sampling_rate))
    k_smooth = max(1, min(15, int(round(0.0006 * fs_eff))))
    trim_pad = max(1, int(round(0.0015 * fs_eff)))
    min_dist = max(2, int(round(0.005 * fs_eff)))
    oriented_seg = (-seg if is_neg else seg).astype(float)

    pre_lo = max(0, prev_peak_idx + 1, idx_start - max(4, int(round(0.035 * fs_eff))))
    if pre_lo < idx_start:
        sp_pre = np.flatnonzero(full_spike_mask[pre_lo:idx_start])
        if sp_pre.size > 0:
            pre_lo = min(idx_start, pre_lo + int(sp_pre[-1]) + 1)
    has_clean_pre = pre_lo < idx_start and not bool(full_spike_mask[idx_start - 1])
    pre_slice = (-data[pre_lo:idx_start] if is_neg else data[pre_lo:idx_start]).astype(float)
    pre_foot_min = float(np.min(pre_slice)) if (has_clean_pre and pre_slice.size > 0) else np.inf
    recent_sp_win = max(4, int(round(0.050 * fs_eff)))

    unmasked = ~seg_spike_mask
    padded = np.concatenate(([False], unmasked, [False]))
    starts = np.flatnonzero(padded[1:] & ~padded[:-1])
    ends = np.flatnonzero(~padded[1:] & padded[:-1])

    found_abs: List[int] = []
    for r0, r1 in zip(starts.tolist(), ends.tolist()):
        t0 = min(r1, r0 + trim_pad) if (r0 > 0 and seg_spike_mask[r0 - 1]) else r0
        t1 = max(t0, r1 - trim_pad) if (r1 < len(seg_spike_mask) and seg_spike_mask[r1]) else r1
        if t1 - t0 < 4:
            continue

        s_run = _edge_padded_smooth(oriented_seg[t0:t1], k_smooth)
        s_iso = _edge_padded_smooth(iso[t0:t1], k_smooth)
        prefix_min = np.minimum.accumulate(s_run)
        if r0 == 0 and t0 == 0 and np.isfinite(pre_foot_min):
            prefix_min = np.minimum(prefix_min, pre_foot_min)

        ext_hi = idx_start + t1
        if r1 == len(seg) and ext_hi < len(data) and not bool(full_spike_mask[ext_hi]):
            max_ext = min(len(data), ext_hi + max(4, int(round(0.030 * fs_eff))))
            sp_after = np.flatnonzero(full_spike_mask[ext_hi:max_ext])
            ext_end = (ext_hi + int(sp_after[0])) if sp_after.size > 0 else max_ext
            ext_raw = (-data[idx_start + t0 : ext_end] if is_neg else data[idx_start + t0 : ext_end]).astype(float)
            s_ext = _edge_padded_smooth(ext_raw, k_smooth)
        else:
            s_ext = s_run

        cand_j, _ = signal.find_peaks(s_ext, prominence=0.70 * amp_floor, distance=min_dist)
        for j_pos in cand_j.tolist():
            j = int(j_pos)
            if j >= len(s_run):
                continue
            abs_cand = idx_start + t0 + j
            after_recent_sp = bool(np.any(full_spike_mask[max(0, abs_cand - recent_sp_win) : abs_cand]))
            actual_rise = float(s_run[j] - prefix_min[j])
            req_rise = max(amp_floor * 1.15, 4.5 * noise_rms) if after_recent_sp else amp_floor
            req_iso = (amp_floor * 1.10) if after_recent_sp else amp_floor
            iso_trough = min(float(np.min(s_iso[: j + 1])), 0.0)
            if actual_rise < req_rise or float(s_iso[j] - iso_trough) < req_iso:
                continue
            lo = max(t0, t0 + j - k_smooth)
            hi = min(t1, t0 + j + k_smooth + 1)
            abs_pk = idx_start + lo + int(np.argmax(iso[lo:hi]))
            if not found_abs or (abs_pk - found_abs[-1]) >= min_dist:
                found_abs.append(abs_pk)

    return found_abs, (has_spike and len(found_abs) == 0)


def _compute_uncovered_excluded_crest_spans(
    data: np.ndarray,
    time: np.ndarray,
    fs: float,
    eff_pol: str,
    v_rest: float,
    noise_rms: float,
    spike_eps: List[Tuple[int, int]],
    full_stim_onsets: Optional[np.ndarray],
) -> List[Tuple[int, int]]:
    """Exclude single-PSP continuation crests only when covered by the spike's purple fall-off envelope."""
    if not spike_eps or len(data) < 8:
        return []
    is_neg = eff_pol == "negative"
    s_pol = -1.0 if is_neg else 1.0
    y_rest = s_pol * (data - v_rest)
    adp_cap = _estimate_intrinsic_spike_adp_cap(data, spike_eps, v_rest, s_pol, noise_rms)
    sp_taus_ms, _ = _estimate_spike_falloff_taus_ms(data, time, fs, spike_eps, v_rest, is_neg, noise_rms)
    fs_eff = max(1000.0, float(fs))
    n_data = len(data)
    max_look = max(10, int(round(0.060 * fs_eff)))
    pre_abs = max(2, int(round(0.004 * fs_eff)))
    post_abs = max(3, int(round(0.005 * fs_eff)))
    protrude_gate = max(4.5 * noise_rms, 1.5)
    spans: List[Tuple[int, int]] = []
    for idx_ep, (s_i, e_i) in enumerate(spike_eps):
        post_s = min(n_data - 1, int(e_i) + 1)
        hi_s = min(n_data - 1, int(e_i) + max_look)
        if idx_ep + 1 < len(spike_eps):
            hi_s = min(hi_s, max(post_s, int(spike_eps[idx_ep + 1][0]) - 1))
        crest_idx, _ = _locate_post_spike_crest_and_decay(
            y_rest,
            post_s,
            hi_s,
            fs,
            noise_rms,
            time=time,
            spike_start_idx=int(s_i),
            stim_onsets_s=full_stim_onsets,
        )
        if crest_idx <= post_s:
            continue
        if np.isfinite(adp_cap):
            y_sh = min(max(0.0, float(y_rest[post_s])), adp_cap)
            dt_ms = max(0.0, (float(time[crest_idx]) - float(time[post_s])) * 1000.0)
            purple_at_crest = y_sh * float(np.exp(-dt_ms / max(1.0, sp_taus_ms[idx_ep])))
            if float(y_rest[crest_idx]) - purple_at_crest >= protrude_gate:
                continue
        spans.append((max(0, int(s_i) - pre_abs), min(n_data - 1, int(crest_idx) + post_abs)))
    return spans


def _resolve_spiked_pulse_reconstructions(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    fs: float,
    eff_pol: str,
    baseline_mode: str,
    pre_stim_ms: float,
    spike_eps: List[Tuple[int, int]],
    excl: Optional[np.ndarray],
    noise_rms: float,
    cand_positions: List[int],
    cand_pks: List[int],
    cand_onsets: List[float],
    cand_sp_eps: List[Optional[Tuple[int, int]]],
    removal_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
    first_stim_s: Optional[float] = None,
    full_stim_onsets: Optional[np.ndarray] = None,
) -> Tuple[List[int], np.ndarray, np.ndarray, Dict[str, Any], Dict[int, Dict[str, Any]]]:
    """Extract spiked underlying PSPs (tail-subtracted or sharp-cut) and absorb continuation crests."""
    if not any(ep is not None for ep in cand_sp_eps):
        v_r = estimate_trial_resting_baseline(
            data,
            time,
            fs,
            first_stim_s=first_stim_s,
            pre_stim_ms=max(5.0, abs(pre_stim_ms)),
            exclusion_mask=excl,
            polarity=eff_pol,
        )
        excl_crests = _compute_uncovered_excluded_crest_spans(
            data, time, fs, eff_pol, v_r, noise_rms, spike_eps, full_stim_onsets
        )
        filt = [
            (pos, pk, on)
            for pos, pk, on in zip(cand_positions, cand_pks, cand_onsets)
            if (excl is None or not bool(excl[int(pk)]))
            and not any(lo_c <= int(pk) <= hi_c for lo_c, hi_c in excl_crests)
        ]
        cand_positions = [f[0] for f in filt]
        cand_pks = [f[1] for f in filt]
        cand_onsets = [f[2] for f in filt]

    pk_try = np.asarray(cand_pks, dtype=int)
    on_try = np.asarray(cand_onsets, dtype=float)
    bl_try = compute_baseline_curves_for_events(
        data=data,
        time=time,
        sampling_rate=fs,
        peak_indices=pk_try,
        polarity=eff_pol,
        baseline_mode=baseline_mode,
        stim_onsets_s=on_try,
        paired_stim=True,
        pre_stim_ms=pre_stim_ms,
        spike_episodes=spike_eps,
        exclusion_mask=excl,
        first_stim_s=first_stim_s,
    )
    if not any(ep is not None for ep in cand_sp_eps):
        return cand_positions, pk_try, on_try, bl_try, {}

    n_data = len(data)
    fs_eff = max(1000.0, float(fs))
    max_look = max(10, int(round(0.300 * fs_eff)))
    pre_look = max(6, int(round(0.040 * fs_eff)))
    pre_abs = max(2, int(round(0.005 * fs_eff)))
    post_abs = max(3, int(round(0.006 * fs_eff)))

    sub_pks_only = [int(pk) for pk, ep in zip(cand_pks, cand_sp_eps) if ep is None]
    rec_by_cand: Dict[int, Tuple[Dict[str, Any], int, int]] = {}
    absorbed_spans: List[Tuple[int, int]] = []
    rec_taus: List[float] = []

    for k, sp_ep in enumerate(cand_sp_eps):
        if sp_ep is None:
            continue
        s_i, e_i = sp_ep
        lo_s = max(0, s_i - pre_look)
        for sp_s_prev, sp_e_prev in spike_eps:
            if sp_e_prev < s_i:
                lo_s = max(lo_s, sp_e_prev + 1)
        prev_subs = [p for p in sub_pks_only if p < s_i - pre_abs]
        if prev_subs:
            lo_s = max(lo_s, prev_subs[-1] + 1)

        hi_s = min(n_data - 1, e_i + max_look)
        for sp_s, _ in spike_eps:
            if sp_s > e_i:
                hi_s = min(hi_s, sp_s - 1)
                break
        ref_c = bl_try["baseline_curves"][k] if bl_try["baseline_curves"] is not None else None
        bl_v = float(bl_try["local_baselines"][k]) if k < len(bl_try["local_baselines"]) else bl_try["resting_baseline"]
        fb_tau = float(np.median(rec_taus)) if rec_taus else 25.0
        rec = reconstruct_spiked_synaptic_event(
            data,
            time,
            fs,
            (s_i, e_i),
            eff_pol,
            ref_c,
            bl_v,
            lo_s,
            hi_s,
            noise_rms,
            fallback_tau_d_ms=fb_tau,
            removal_mode=removal_mode,
            stim_onsets_s=full_stim_onsets,
        )
        if rec is not None:
            rec_by_cand[k] = (rec, lo_s, hi_s)
            crest_end = max(e_i, int(rec.get("_crest_end_idx", e_i)), int(rec["peak_idx"]))
            absorbed_spans.append(
                (max(0, min(s_i, int(rec["peak_idx"])) - pre_abs), min(n_data - 1, crest_end + post_abs))
            )
            if np.isfinite(float(rec.get("tau_decay_ms", np.nan))):
                rec_taus.append(float(rec["tau_decay_ms"]))

    kept_entries: List[Tuple[int, int, float, Optional[Tuple[Dict[str, Any], int, int]]]] = []
    for k, sp_ep in enumerate(cand_sp_eps):
        if sp_ep is None:
            p_i = int(cand_pks[k])
            if any(a_lo <= p_i <= a_hi for a_lo, a_hi in absorbed_spans):
                continue
            kept_entries.append((p_i, cand_positions[k], float(cand_onsets[k]), None))
        elif k in rec_by_cand:
            rec_k, lo_s, hi_s = rec_by_cand[k]
            kept_entries.append((int(rec_k["peak_idx"]), cand_positions[k], float(cand_onsets[k]), (rec_k, lo_s, hi_s)))

    kept_entries.sort(key=lambda item: item[0])
    kept_pos = [m[1] for m in kept_entries]
    pk_final = np.asarray([m[0] for m in kept_entries], dtype=int)
    on_final = np.asarray([m[2] for m in kept_entries], dtype=float)
    rec_map: Dict[int, Dict[str, Any]] = {idx_k: m[3][0] for idx_k, m in enumerate(kept_entries) if m[3] is not None}
    bl_final = compute_baseline_curves_for_events(
        data=data,
        time=time,
        sampling_rate=fs,
        peak_indices=pk_final,
        polarity=eff_pol,
        baseline_mode=baseline_mode,
        stim_onsets_s=on_final,
        paired_stim=True,
        pre_stim_ms=pre_stim_ms,
        spike_episodes=spike_eps,
        exclusion_mask=excl,
        reconstructed_map=rec_map,
        first_stim_s=first_stim_s,
    )
    fb_tau_f = float(np.median(rec_taus)) if rec_taus else 25.0
    for idx_k, (_, _, _, rec_pack) in enumerate(kept_entries):
        if rec_pack is None:
            continue
        rec_old, lo_s, hi_s = rec_pack
        ref_f = bl_final["baseline_curves"][idx_k] if bl_final["baseline_curves"] is not None else None
        bl_f = (
            float(bl_final["local_baselines"][idx_k])
            if idx_k < len(bl_final["local_baselines"])
            else bl_final["resting_baseline"]
        )
        rec_refit = reconstruct_spiked_synaptic_event(
            data,
            time,
            fs,
            rec_old["_spike_ep"],
            eff_pol,
            ref_f,
            bl_f,
            lo_s,
            hi_s,
            noise_rms,
            fallback_tau_d_ms=fb_tau_f,
            removal_mode=removal_mode,
            stim_onsets_s=full_stim_onsets,
        )
        if rec_refit is not None:
            rec_map[idx_k] = rec_refit
            pk_final[idx_k] = int(rec_refit["peak_idx"])
    return kept_pos, pk_final, on_final, bl_final, rec_map


def _scan_evoked_pulse_peaks(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    stim_onsets: np.ndarray,
    eff_pol: str,
    window_ms: float,
    blank_ms: float,
    pre_stim_ms: float,
    baseline_mode: str,
    ignore_spikes: bool,
    spike_cutoff: float,
    spike_pad_ms: float,
    spiked_event_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
    spike_pad_mode: str = "Auto (Derivative Knee)",
    extend_to_baseline: bool = True,
    candidate_peak_indices: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """Extract subthreshold or reconstructed evoked peaks, 3-mode baseline curves, and per-pulse kinetics."""
    n_data = len(data)
    data, _ = _sanitize_nonfinite_trace(data)
    fs = float(sampling_rate) if (sampling_rate and sampling_rate > 0) else 10000.0
    if ignore_spikes:
        spike_mask, n_spikes_trace, spike_eps = build_spike_exclusion_mask(
            data,
            fs,
            spike_cutoff=spike_cutoff,
            polarity=eff_pol,
            post_spike_ms=spike_pad_ms,
            spike_pad_mode=spike_pad_mode,
        )
    else:
        spike_mask, n_spikes_trace, spike_eps = np.zeros(n_data, dtype=bool), 0, []

    clean_slice = data[~spike_mask] if (ignore_spikes and np.any(~spike_mask)) else data
    noise_rms, _ = find_quiescent_baseline_rms(clean_slice, fs)
    amp_floor = max(3.5 * noise_rms, 0.35)
    first_st = float(stim_onsets[0]) if len(stim_onsets) > 0 else None
    v_rest = estimate_trial_resting_baseline(
        data,
        time,
        fs,
        first_stim_s=first_st,
        pre_stim_ms=max(5.0, abs(pre_stim_ms)),
        exclusion_mask=(spike_mask if ignore_spikes else None),
        polarity=eff_pol,
    )

    win_s = max(0.0, float(window_ms)) / 1000.0
    blank_s = max(0.0, float(blank_ms)) / 1000.0
    bl_s = max(1e-4, abs(float(pre_stim_ms)) / 1000.0)
    mode_low = str(baseline_mode or "Extrapolated Decay").strip().lower()
    use_extrap = "extrap" in mode_low
    use_pertrial = "per-trial" in mode_low or "recording start" in mode_low
    sp_low = str(spiked_event_mode or "").strip().lower()
    do_reconstruct = ignore_spikes and ("exclude" not in sp_low and "subthreshold only" not in sp_low)
    peeled_win_aux: Optional[np.ndarray] = None
    if candidate_peak_indices is None and ignore_spikes:
        fin_sl = clean_slice[np.isfinite(clean_slice)]
        trace_span = float(np.ptp(fin_sl)) if fin_sl.size > 1 else 0.0
        aux_thr = max(amp_floor * 1.85, 6.0 * noise_rms, min(1.8, 0.16 * trace_span))
        aux_res = detect_events_threshold(
            data,
            time,
            threshold=aux_thr,
            polarity=eff_pol,
            refractory_period=0.0045,
            artifact_mask=spike_mask,
        )
        if aux_res.is_valid and aux_res.event_indices is not None and len(aux_res.event_indices) > 0:
            peeled_win_aux = np.asarray(aux_res.event_indices, dtype=int)
    min_merge_dist = max(2, int(round(0.005 * max(1000.0, fs))))

    active_t0, active_amp, active_tau = 0.0, 0.0, 0.050
    ep_cursor = 0
    cand_positions: List[int] = []
    cand_pk_indices: List[int] = []
    cand_onsets: List[float] = []
    cand_sp_eps: List[Optional[Tuple[int, int]]] = []
    claimed_ep_ids = set()
    spiked_pulse_positions: List[int] = []

    for i, onset in enumerate(stim_onsets):
        onset_f = float(onset)
        idx_on = min(n_data - 1, max(0, int(np.searchsorted(time, onset_f, side="left"))))
        while use_extrap and ep_cursor < len(spike_eps) and spike_eps[ep_cursor][1] < idx_on:
            _, ep_end = spike_eps[ep_cursor]
            tail = _fit_tail_component_to_rest(data, time, ep_end, max(ep_end + 1, idx_on - 1), v_rest, eff_pol)
            if tail is not None:
                active_t0, active_amp, active_tau = tail
            ep_cursor += 1

        idx_start = max(0, min(n_data - 1, int(np.searchsorted(time, onset_f + blank_s, side="left"))))
        has_next = (i + 1) < len(stim_onsets)
        next_s = float(stim_onsets[i + 1]) if has_next else float(time[-1])
        win_end_s = min(onset_f + win_s, next_s) if has_next else (onset_f + win_s)
        side = "left" if (has_next and (onset_f + win_s) >= next_s) else "right"
        idx_end = max(idx_start + 1, min(n_data, int(np.searchsorted(time, win_end_s, side=side))))

        t_seg = time[idx_start:idx_end]
        if use_extrap and abs(active_amp) > 1e-12:
            ref_seg = v_rest + active_amp * np.exp(-np.maximum(0.0, t_seg - active_t0) / max(1e-4, active_tau))
        elif use_extrap or use_pertrial or onset_f <= float(time[0]) + 1e-5:
            ref_seg = np.full(len(t_seg), v_rest, dtype=float)
        else:
            bl_loc, _, _ = _unmasked_pre_stim_mean(
                data, time, onset_f, bl_s, (spike_mask if ignore_spikes else None), fs, v_rest
            )
            ref_seg = np.full(len(t_seg), bl_loc, dtype=float)

        prev_pk = cand_pk_indices[-1] if cand_pk_indices else -1
        win_pks, was_spiked = _find_unmasked_pulse_peaks(
            data,
            fs,
            idx_on,
            idx_start,
            idx_end,
            ref_seg,
            spike_mask,
            eff_pol,
            ignore_spikes,
            noise_rms,
            amp_floor,
            prev_peak_idx=prev_pk,
            candidate_peak_indices=candidate_peak_indices,
        )
        if peeled_win_aux is not None:
            aux_in = peeled_win_aux[
                (peeled_win_aux >= idx_start) & (peeled_win_aux < idx_end) & (~spike_mask[peeled_win_aux])
            ]
            if aux_in.size > 0:
                merged_w = list(win_pks)
                for ap_i in aux_in.tolist():
                    if (
                        not merged_w
                        or int(np.min(np.abs(np.asarray(merged_w, dtype=int) - int(ap_i)))) >= min_merge_dist
                    ):
                        merged_w.append(int(ap_i))
                win_pks = sorted(merged_w)
        win_has_spike = bool(ignore_spikes and np.any(spike_mask[idx_on:idx_end]))
        if was_spiked or win_has_spike:
            spiked_pulse_positions.append(int(i))

        win_entries: List[Tuple[int, Optional[Tuple[int, int]]]] = [(int(p), None) for p in win_pks]
        if do_reconstruct and win_has_spike:
            for ep_id, (s_ep, e_ep) in enumerate(spike_eps):
                if ep_id not in claimed_ep_ids and e_ep >= idx_on and s_ep < idx_end:
                    claimed_ep_ids.add(ep_id)
                    win_entries.append((int((s_ep + e_ep) // 2), (s_ep, e_ep)))

        if not win_entries:
            continue
        win_entries.sort(key=lambda item: item[0])
        for entry_pk, entry_ep in win_entries:
            cand_positions.append(i)
            cand_pk_indices.append(int(entry_pk))
            cand_onsets.append(onset_f)
            cand_sp_eps.append(entry_ep)

        last_sub = [p for p, ep in win_entries if ep is None]
        if use_extrap and last_sub:
            pk_tail = int(last_sub[-1])
            nxt_i = int(np.searchsorted(time, next_s, side="left")) if has_next else (n_data - 1)
            if ignore_spikes and pk_tail + 1 < nxt_i:
                sp_hits = np.flatnonzero(spike_mask[pk_tail + 1 : min(n_data, nxt_i + 1)])
                if sp_hits.size > 0:
                    nxt_i = pk_tail + 1 + int(sp_hits[0]) - 1
            tail = _fit_tail_component_to_rest(data, time, pk_tail, min(n_data - 1, nxt_i), v_rest, eff_pol)
            if tail is not None:
                active_t0, active_amp, active_tau = tail

    excl = spike_mask if ignore_spikes else None
    kept_positions, pk_arr, on_arr, bl_bundle, rec_map = _resolve_spiked_pulse_reconstructions(
        data,
        time,
        fs,
        eff_pol,
        baseline_mode,
        pre_stim_ms,
        spike_eps,
        excl,
        noise_rms,
        cand_positions,
        cand_pk_indices,
        cand_onsets,
        cand_sp_eps,
        removal_mode=spiked_event_mode,
        first_stim_s=first_st,
        full_stim_onsets=stim_onsets,
    )
    bl_bundle["_removal_mode"] = spiked_event_mode
    ev_char = characterize_detected_events(
        data=data,
        time=time,
        sampling_rate=fs,
        peak_indices=pk_arr,
        polarity=eff_pol,
        local_baselines=bl_bundle["local_baselines"],
        baseline_curves=bl_bundle["baseline_curves"],
        stim_onsets_s=on_arr,
        paired_stim=True,
        max_decay_ms=max(window_ms * 1.5, 30.0),
        exclusion_mask=excl,
        extend_to_baseline=bool(extend_to_baseline or ignore_spikes),
        reconstructed_map=rec_map,
        baseline_bundle=bl_bundle,
    )
    blanked_ov = build_blanked_spike_overlays(
        data,
        time,
        spike_eps if ignore_spikes else None,
        rec_map,
        sampling_rate=fs,
        polarity=eff_pol,
        spike_cutoff=spike_cutoff,
        stim_onsets_s=stim_onsets,
        baseline_bundle=bl_bundle,
        removal_mode=spiked_event_mode,
        event_onsets_s=ev_char["arrays"]["event_onset_times_s"],
    )
    loc_amps = ev_char["arrays"].get("event_local_amplitudes", [])
    pos_to_primary_k: Dict[int, int] = {}
    for k_ev, pos_i in enumerate(kept_positions):
        amp_k = float(loc_amps[k_ev]) if k_ev < len(loc_amps) else 0.0
        if pos_i not in pos_to_primary_k or amp_k > float(loc_amps[pos_to_primary_k[pos_i]]):
            pos_to_primary_k[pos_i] = k_ev

    return {
        "kept_positions": kept_positions,
        "pos_to_primary_k": pos_to_primary_k,
        "kept_pk_indices": pk_arr,
        "kept_onsets": on_arr,
        "n_spikes_trace": n_spikes_trace,
        "n_spiked_pulses": len(spiked_pulse_positions),
        "spiked_pulse_positions": spiked_pulse_positions,
        "n_reconstructed": len(rec_map),
        "spike_mask": spike_mask,
        "bl_bundle": bl_bundle,
        "ev_char": ev_char,
        "blanked_overlays": blanked_ov,
    }


def _resolve_evoked_stim_onsets(
    time: np.ndarray, kwargs: Dict[str, Any], min_pulses: int = 1
) -> Tuple[Optional[np.ndarray], Optional[str], List[str]]:
    """Resolve stimulus onset timestamps from TTL channel or manual onset + frequency parameters."""
    warnings: List[str] = []
    use_ttl = bool(kwargs.get("use_ttl", True))
    n_pulses_raw = kwargs.get("n_pulses", None)
    n_pulses = int(n_pulses_raw) if n_pulses_raw is not None else None

    if use_ttl:
        ttl_data = kwargs.get("ttl_data", None)
        if ttl_data is None or len(ttl_data) == 0:
            return (
                None,
                (
                    "'Detect Stim from TTL' requires a recorded TTL channel. "
                    "Choose the TTL / stimulus channel above, or disable TTL detection "
                    "to use the manual stimulus timing parameters."
                ),
                warnings,
            )
        ttl_threshold = float(kwargs.get("ttl_threshold", 2.5))
        detected, _ = extract_ttl_epochs(ttl_data, time, ttl_threshold)
        if detected is None or len(detected) < min_pulses:
            return (
                None,
                (
                    f"TTL detection found {0 if detected is None else len(detected)} stimulus onset(s) "
                    f"above {ttl_threshold:g} V. Check the TTL channel and threshold, or disable TTL "
                    "detection to enter stimulus timing manually."
                ),
                warnings,
            )
        stim_onsets = detected
    else:
        stim_start_s = float(kwargs.get("stim_start_s", 0.1))
        n_req = max(min_pulses, int(n_pulses if n_pulses is not None else 1))
        stim_freq_hz = float(kwargs.get("stim_frequency_hz", 10.0))
        if n_req >= 2 and stim_freq_hz <= 0.0:
            return None, "Stimulus frequency must be > 0 Hz", warnings
        isi = (1.0 / stim_freq_hz) if (n_req >= 2 and stim_freq_hz > 0.0) else 0.0
        stim_onsets = _align_manual_onsets_to_time_origin(
            np.array([stim_start_s + i * isi for i in range(n_req)], dtype=float), time, warnings
        )
        if n_req == 1:
            warnings.append(
                f"Stimulus onset generated from manual parameters ({stim_start_s:g} s, 1 pulse); "
                "not verified against a recorded TTL channel."
            )
        else:
            warnings.append(
                f"Stimulus onsets generated from manual parameters ({stim_start_s:g} s, "
                f"{stim_freq_hz:g} Hz, {n_req} pulses); not verified against a recorded TTL channel."
            )

    n_before_clip = len(stim_onsets)
    t_min, t_max = float(time[0]), float(time[-1])
    stim_onsets = stim_onsets[(stim_onsets >= t_min) & (stim_onsets < t_max)]
    if len(stim_onsets) < min_pulses:
        return None, "No stimulus onsets lie within the recording duration", warnings
    if len(stim_onsets) < n_before_clip:
        warnings.append(
            f"{n_before_clip - len(stim_onsets)} stimulus onset(s) fall outside the recording window "
            f"[{t_min:.4g}, {t_max:.4g}) s and were dropped."
        )
    return stim_onsets, None, warnings


# ---------------------------------------------------------------------------
# Registry Wrapper: Evoked (optogenetic_sync)
# ---------------------------------------------------------------------------


def _resolve_opto_effective_polarity(
    data: np.ndarray,
    event_detection_type: str,
    response_polarity: str,
    kwargs: Dict[str, Any],
) -> str:
    """Resolve unified negative/positive polarity across Spikes, Threshold, and Template modes."""
    if event_detection_type == "Events (Threshold)":
        return str(kwargs.get("event_direction", "negative"))
    if event_detection_type == "Events (Template)":
        return str(kwargs.get("template_direction", "negative"))
    if response_polarity == "min":
        return "negative"
    if response_polarity == "abs" and len(data) > 0:
        med = float(np.median(data))
        return "negative" if abs(float(np.min(data)) - med) > abs(float(np.max(data)) - med) else "positive"
    return "positive"


def _detect_evoked_candidates(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    event_detection_type: str,
    combined_mask: Optional[np.ndarray],
    kwargs: Dict[str, Any],
) -> np.ndarray:
    """Detect response candidate timestamps for Evoked synchronization metrics."""
    if event_detection_type == "Spikes":
        if bool(kwargs.get("ignore_spikes", False)):
            return np.array([])
        ap_threshold = kwargs.get("spike_threshold", 0.0)
        refractory_samples = max(1, int(0.002 * sampling_rate))
        spike_result = detect_spikes_threshold(
            data, time, threshold=ap_threshold, refractory_samples=refractory_samples
        )
        has_spikes = spike_result.spike_indices is not None and len(spike_result.spike_indices) > 0
        return time[spike_result.spike_indices] if has_spikes else np.array([])

    if event_detection_type == "Events (Threshold)":
        ev_result = detect_events_threshold(
            data,
            time,
            threshold=kwargs.get("event_threshold", 5.0),
            polarity=kwargs.get("event_direction", "negative"),
            refractory_period=kwargs.get("event_refractory_s", 0.002),
            artifact_mask=combined_mask,
        )
        return (
            ev_result.event_times
            if (ev_result.is_valid and ev_result.event_times is not None and len(ev_result.event_times) > 0)
            else np.array([])
        )

    if event_detection_type == "Events (Template)":
        _raw_km = kwargs.get("template_kernel_multipliers", "1.0, 2.0, 3.0")
        try:
            _km = [float(x.strip()) for x in _raw_km.split(",") if x.strip()]
            if not _km:
                raise ValueError("empty")
        except (ValueError, AttributeError):
            _km = [1.0, 2.0, 3.0]
        ev_result = detect_events_template(
            data=data,
            sampling_rate=sampling_rate,
            threshold_std=kwargs.get("template_threshold_sd", 4.0),
            tau_rise=kwargs.get("template_tau_rise_ms", 0.5) / 1000.0,
            tau_decay=kwargs.get("template_tau_decay_ms", 5.0) / 1000.0,
            polarity=kwargs.get("template_direction", "negative"),
            time=time,
            artifact_mask=combined_mask,
            kernel_multipliers=_km,
            kernel_shape=kwargs.get("template_kernel_shape", "bi-exponential"),
        )
        return (
            ev_result.event_times
            if (ev_result.is_valid and ev_result.event_times is not None and len(ev_result.event_times) > 0)
            else np.array([])
        )

    if event_detection_type == "Window Peak":
        return np.array([])

    log.warning("Unknown event_detection_type '%s'; defaulting to no events.", event_detection_type)
    return np.array([])


def _apply_evoked_artifact_conditioning(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    polarity: str,
    stim_onsets: Any,
    artifact_blanking_ms: float,
    kwargs: Dict[str, Any],
) -> Tuple[np.ndarray, float, Optional[np.ndarray], Optional[np.ndarray], Dict[str, Any]]:
    """Apply optional AnalysePPR template subtraction or slope masking for evoked analyses."""
    work_data, combined_mask, art_mask, _, _, art_diag = prepare_artifact_corrected_trace_and_masks(
        data, time, sampling_rate, polarity, kwargs, stim_onsets_s=stim_onsets
    )
    eff_blank_ms = float(artifact_blanking_ms)
    fast_ms = art_diag.get("artifact_fast_core_ms")
    if str(art_diag.get("artifact_method_applied", "")).startswith("analyseppr") and fast_ms is not None:
        eff_blank_ms = min(eff_blank_ms, max(0.15, float(fast_ms)))
    return work_data, eff_blank_ms, combined_mask, art_mask, art_diag


@AnalysisRegistry.register(
    name="optogenetic_sync",
    label="Evoked",
    manual_stimulus_timing={"param": "use_ttl", "manual_value": False},
    requires_secondary_channel={
        "param_name": "ttl_data",
        "label": "TTL / Stimulus Channel:",
        "tooltip": "Select the digital/TTL or stimulus channel (or untick 'Detect Stim from TTL' for manual timing).",
    },
    ui_params=[
        {
            "name": "use_ttl",
            "label": "Detect Stim from TTL:",
            "type": "bool",
            "default": True,
            "tooltip": (
                "When enabled, stimulus onsets are detected from the TTL channel above. "
                "Disable when trigger states were not recorded to enter onset and stimulation frequency manually."
            ),
        },
        {
            "name": "ttl_threshold",
            "type": "float",
            "label": "TTL Threshold (V):",
            "default": 2.5,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Voltage threshold to define stimulus ON state.",
            "visible_when": {"param": "use_ttl", "value": True},
        },
        {
            "name": "stim_start_s",
            "type": "float",
            "label": "First Stim Onset (s):",
            "default": 0.1,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Onset time of the first stimulus pulse (used when TTL detection is disabled).",
            "visible_when": {"param": "use_ttl", "value": False},
        },
        {
            "name": "stim_frequency_hz",
            "type": "float",
            "label": "Stim Frequency (Hz):",
            "default": 10.0,
            "min": 0.01,
            "max": 1000.0,
            "decimals": 2,
            "tooltip": "Stimulation frequency in Hz when Number of Pulses >= 2 (used when TTL detection is disabled).",
            "visible_when": {"param": "use_ttl", "value": False},
        },
        {
            "name": "n_pulses",
            "type": "int",
            "label": "Number of Pulses:",
            "default": 1,
            "min": 1,
            "max": 500,
            "tooltip": (
                "Number of stimulus pulses (1 for single evoked stimulus; >=2 generates a train at Stim Frequency)."
            ),
            "visible_when": {"param": "use_ttl", "value": False},
        },
        {
            "name": "response_window_ms",
            "type": "float",
            "label": "Response Window (ms)",
            "default": 20.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 2,
            "tooltip": "Time window after stimulus onset to search for events.",
        },
        {
            "name": "event_detection_type",
            "type": "choice",
            "label": "Event Type:",
            "choices": ["Spikes", "Window Peak", "Events (Threshold)", "Events (Template)"],
            "default": "Spikes",
            "tooltip": (
                "Spikes: detect action potentials by threshold crossing.\n"
                "Window Peak: detect subthreshold / reconstructed PSP peaks per stimulus window.\n"
                "Events (Threshold): detect synaptic events by adaptive prominence.\n"
                "Events (Template): detect events by template/matched-filter."
            ),
        },
        {
            "name": "spike_threshold",
            "type": "float",
            "label": "AP Threshold (mV)",
            "default": 0.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 2,
            "tooltip": "Voltage threshold to detect action potentials (hidden when Ignore Spikes is active).",
            "visible_when": [
                {"param": "event_detection_type", "value": "Spikes"},
                {"param": "ignore_spikes", "value": False},
            ],
        },
        {
            "name": "event_threshold",
            "type": "float",
            "label": "Event Threshold (pA/mV)",
            "default": 5.0,
            "default_by_clamp_mode": {"voltage_clamp": 5.0, "current_clamp": 2.0},
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Prominence threshold for event detection.",
            "visible_when": {"param": "event_detection_type", "value": "Events (Threshold)"},
        },
        {
            "name": "event_direction",
            "type": "choice",
            "label": "Event Direction:",
            "choices": ["negative", "positive"],
            "default": "negative",
            "tooltip": (
                "Direction of the evoked response. Defaults to negative for "
                "voltage-clamp (inward currents) and positive for current-clamp "
                "(depolarising potentials); change it to override."
            ),
            "default_by_clamp_mode": {"voltage_clamp": "negative", "current_clamp": "positive"},
            "visible_when": {"param": "event_detection_type", "value": "Events (Threshold)"},
        },
        {
            "name": "event_refractory_s",
            "type": "float",
            "label": "Refractory (s)",
            "default": 0.002,
            "min": 0.0,
            "max": 10.0,
            "decimals": 4,
            "visible_when": {"param": "event_detection_type", "value": "Events (Threshold)"},
        },
        {
            "name": "template_tau_rise_ms",
            "type": "float",
            "label": "Tau Rise (ms)",
            "default": 0.5,
            "min": 0.0,
            "max": 1e9,
            "decimals": 3,
            "visible_when": {"param": "event_detection_type", "value": "Events (Template)"},
        },
        {
            "name": "template_tau_decay_ms",
            "type": "float",
            "label": "Tau Decay (ms)",
            "default": 5.0,
            "min": 0.05,
            "max": 1e9,
            "decimals": 3,
            "visible_when": {"param": "event_detection_type", "value": "Events (Template)"},
        },
        {
            "name": "template_threshold_sd",
            "type": "float",
            "label": "Template Threshold (SD)",
            "default": 4.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 2,
            "visible_when": {"param": "event_detection_type", "value": "Events (Template)"},
        },
        {
            "name": "template_direction",
            "type": "choice",
            "label": "Template Direction:",
            "choices": ["negative", "positive"],
            "default": "negative",
            "tooltip": (
                "Direction of the evoked response. Defaults to negative for "
                "voltage-clamp (inward currents) and positive for current-clamp "
                "(depolarising potentials); change it to override."
            ),
            "default_by_clamp_mode": {"voltage_clamp": "negative", "current_clamp": "positive"},
            "visible_when": {"param": "event_detection_type", "value": "Events (Template)"},
        },
        {
            "name": "template_kernel_shape",
            "label": "Template Kernel Shape:",
            "type": "choice",
            "choices": ["bi-exponential", "mono-exponential"],
            "default": "bi-exponential",
            "tooltip": (
                "bi-exponential uses distinct tau_rise and tau_decay. " "mono-exponential uses only tau_decay."
            ),
            "visible_when": {"param": "event_detection_type", "value": "Events (Template)"},
        },
        {
            "name": "template_kernel_multipliers",
            "label": "Template Multipliers:",
            "type": "string",
            "default": "1.0, 2.0, 3.0",
            "tooltip": (
                "Comma-separated tau_decay scaling factors for the kernel bank. "
                "E.g. '1.0, 2.0, 3.0' (Cable theory predicts ~2-3x slowdown for distal inputs)."
            ),
            "visible_when": {"param": "event_detection_type", "value": "Events (Template)"},
        },
        {
            "name": "response_polarity",
            "type": "choice",
            "label": "Peak Polarity:",
            "choices": ["max", "min", "abs"],
            "default": "max",
            "tooltip": (
                "Direction to search for the peak response within the window. Defaults "
                "to min for voltage-clamp (inward currents) and max for current-clamp "
                "(depolarising potentials); change it to override."
            ),
            "default_by_clamp_mode": {"voltage_clamp": "min", "current_clamp": "max"},
            "visible_when": {"param": "event_detection_type", "value": ["Spikes", "Window Peak"]},
        },
        {
            "name": "amplitude_window_ms",
            "type": "float",
            "label": "Amplitude Window (ms):",
            "default": 100.0,
            "min": 0.0,
            "max": 10000.0,
            "decimals": 1,
            "tooltip": (
                "Window (ms after stimulus onset) used to find the peak response amplitude. "
                "Independent of the event-detection Response Window. Should be wide enough "
                "to cover the full response (e.g. 100 ms for slow EPSPs/EPSCs)."
            ),
        },
        *_SHARED_EVOKED_BASELINE_SPIKE_UI_PARAMS,
        {
            "name": "artifact_blanking_ms",
            "type": "float",
            "label": "Artifact Blanking (ms):",
            "default": 1.0,
            "min": 0.0,
            "max": 50.0,
            "decimals": 2,
            "tooltip": "Data within this window after each stimulus onset are excluded from peak detection.",
        },
        *SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    ],
    plots=[
        {"name": "Trace", "type": "trace", "show_events": True, "events_key": "_ap_event_times"},
        {"type": "vlines", "data": "stimulus_onsets"},
        {"type": "blanked_spike_overlay"},
        {"type": "fill_between", "x": "_event_int_x", "y1": "_event_int_y", "y2": "_event_int_base"},
        {"type": "baseline_curve_overlay", "times_key": "_baseline_curve_x", "values_key": "_baseline_curve_y"},
        {"type": "trace_overlay", "start_time": "_window_starts_s", "end_time": "_window_ends_s"},
        {"type": "event_fit_overlay", "times_key": "_event_fit_times", "values_key": "_event_fit_values"},
        {"type": "markers", "x": "_peak_times", "y": "_peak_amps", "role": "primary", "symbol": "d"},
        {"type": "artifact_overlay"},
    ],
)
def run_opto_sync_wrapper(data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs) -> Dict[str, Any]:
    """Wrapper for Evoked response analysis (TTL-triggered or manual onset + frequency)."""
    ttl_threshold = kwargs.get("ttl_threshold", 2.5)
    response_window_ms = float(kwargs.get("response_window_ms", 20.0))
    amplitude_window_ms = float(kwargs.get("amplitude_window_ms", 100.0))
    event_detection_type = kwargs.get("event_detection_type", "Spikes")
    response_polarity = kwargs.get("response_polarity", "max")
    artifact_blanking_ms = float(kwargs.get("artifact_blanking_ms", 1.0))
    baseline_window_ms = float(kwargs.get("baseline_window_ms", 5.0))
    baseline_mode = str(kwargs.get("baseline_mode", "Extrapolated Decay"))
    extend_to_baseline = bool(kwargs.get("extend_to_baseline", True))
    ignore_spikes = bool(kwargs.get("ignore_spikes", False))
    spike_cutoff = float(kwargs.get("spike_cutoff", -20.0))
    spike_pad_ms = float(kwargs.get("spike_pad_ms", 8.0))

    stim_onsets, stim_err, warnings = _resolve_evoked_stim_onsets(time, kwargs, min_pulses=1)
    if stim_err is not None:
        return {"module_used": "evoked_responses", "metrics": {"error": stim_err}, "warnings": warnings}

    eff_pol = _resolve_opto_effective_polarity(data, event_detection_type, response_polarity, kwargs)
    spiked_event_mode = str(kwargs.get("spiked_event_mode", "Spike Tail Subtracted (Fit to Baseline)"))
    spike_pad_mode = str(kwargs.get("spike_pad_mode", "Auto (Derivative Knee)"))

    work_data, eff_blank_ms, _combined_mask, _artifact_mask, art_diag = _apply_evoked_artifact_conditioning(
        data, time, sampling_rate, eff_pol, stim_onsets, artifact_blanking_ms, kwargs
    )

    ap_times = kwargs.get("action_potential_times", None)
    if ap_times is None:
        ap_times = _detect_evoked_candidates(
            work_data, time, sampling_rate, event_detection_type, _combined_mask, kwargs
        )

    use_ttl = bool(kwargs.get("use_ttl", True))
    result = calculate_optogenetic_sync(
        ttl_data=kwargs.get("ttl_data", None) if use_ttl else None,
        action_potential_times=ap_times,
        time=time,
        ttl_threshold=ttl_threshold,
        response_window_ms=response_window_ms,
        artifact_blanking_ms=eff_blank_ms,
        stimulus_onsets=None if use_ttl else stim_onsets,
    )
    if not result.is_valid:
        return {"module_used": "evoked_responses", "metrics": {"error": result.error_message}, "warnings": warnings}

    eff_onsets = result.stimulus_onsets if result.stimulus_onsets is not None else stim_onsets
    cand_pk_idx = (
        np.clip(np.searchsorted(time, np.asarray(ap_times, dtype=float)), 0, max(0, len(time) - 1)).astype(int)
        if event_detection_type in ("Events (Threshold)", "Events (Template)")
        else None
    )
    scan = _scan_evoked_pulse_peaks(
        data=work_data,
        time=time,
        sampling_rate=sampling_rate,
        stim_onsets=eff_onsets,
        eff_pol=eff_pol,
        window_ms=amplitude_window_ms,
        blank_ms=eff_blank_ms,
        pre_stim_ms=baseline_window_ms,
        baseline_mode=baseline_mode,
        ignore_spikes=ignore_spikes,
        spike_cutoff=spike_cutoff,
        spike_pad_ms=spike_pad_ms,
        spiked_event_mode=spiked_event_mode,
        spike_pad_mode=spike_pad_mode,
        extend_to_baseline=extend_to_baseline,
        candidate_peak_indices=cand_pk_idx,
    )
    n_ignored_ev = max(scan["n_spikes_trace"], scan["n_spiked_pulses"]) if ignore_spikes else 0
    if ignore_spikes and n_ignored_ev > 0:
        warnings.append(
            f"Ignored {n_ignored_ev} suprathreshold spike(s) across {scan['n_spiked_pulses']} stimulus window(s) "
            f"(Spike Cutoff {spike_cutoff:g})."
        )

    _ev_char = scan["ev_char"]
    _bl_bundle = scan["bl_bundle"]
    _char_arrays = dict(_ev_char["arrays"])
    _peak_times = list(_char_arrays.pop("event_times", []))
    _peak_amps = list(_char_arrays.get("event_peaks", []))
    _unsigned_amps = _char_arrays.get("event_local_amplitudes", [])
    _potency_amps = [(-float(a) if eff_pol == "negative" else float(a)) for a in _unsigned_amps]

    n_stim_eff = len(eff_onsets) if eff_onsets is not None else 0
    sp_excl_only = bool(
        ignore_spikes and ("exclude" in spiked_event_mode.lower() or "subthreshold only" in spiked_event_mode.lower())
    )
    q_rms_opto, _ = find_quiescent_baseline_rms(work_data, sampling_rate)
    opto_fail_gate = 3.5 * float(q_rms_opto) if event_detection_type == "Window Peak" else 0.0
    _response_amps, _hit_potency_amps, primary_times = _collect_opto_pulse_amplitudes(
        scan, _potency_amps, _peak_times, n_stim_eff, sp_excl_only, opto_fail_gate
    )

    if ignore_spikes or event_detection_type == "Window Peak":
        sync_view = calculate_optogenetic_sync(
            ttl_data=None,
            action_potential_times=np.asarray(primary_times, dtype=float),
            time=time,
            response_window_ms=max(response_window_ms, amplitude_window_ms),
            artifact_blanking_ms=artifact_blanking_ms,
            stimulus_onsets=eff_onsets,
        )
        if sync_view.is_valid:
            result = sync_view

    _mean_amp = float(np.mean(_response_amps)) if _response_amps else np.nan
    _sd_amp = (float(np.std(_response_amps, ddof=1)) if len(_response_amps) > 1 else 0.0) if _response_amps else np.nan
    _mean_pot = float(np.mean(_hit_potency_amps)) if _hit_potency_amps else np.nan
    _sd_pot = (
        (float(np.std(_hit_potency_amps, ddof=1)) if len(_hit_potency_amps) > 1 else 0.0)
        if _hit_potency_amps
        else np.nan
    )
    _fail_rate = (
        float(result.failure_count / result.stimulus_count)
        if (result.stimulus_count and result.stimulus_count > 0)
        else np.nan
    )

    _window_starts_s = list(_ev_char["overlays"]["_event_window_starts_s"])
    _window_ends_s = list(_ev_char["overlays"]["_event_window_ends_s"])
    if not _window_starts_s and eff_onsets is not None and len(eff_onsets) > 0:
        t_max = float(time[-1]) if len(time) > 0 else np.inf
        b_s = max(0.0, float(eff_blank_ms) / 1000.0)
        w_s = max(b_s, float(amplitude_window_ms) / 1000.0)
        n_on = len(eff_onsets)
        _window_starts_s = [float(eff_onsets[i]) + b_s for i in range(n_on)]
        _window_ends_s = [
            float(min(float(eff_onsets[i]) + w_s, float(eff_onsets[i + 1]) if i + 1 < n_on else t_max, t_max))
            for i in range(n_on)
        ]
    resp_prob_pct = round(result.response_probability * 100.0, 2) if result.response_probability is not None else np.nan
    _ap_list = ap_times.tolist() if hasattr(ap_times, "tolist") else list(ap_times)
    _ap_peaks_list: List[float] = []
    if event_detection_type == "Spikes" and not ignore_spikes and _ap_list and len(time) > 0 and len(data) == len(time):
        ap_arr_t = np.asarray(_ap_list, dtype=float)
        idx_ap = np.clip(np.searchsorted(time, ap_arr_t, side="left"), 0, len(time) - 1)
        prev_ap = np.clip(idx_ap - 1, 0, len(time) - 1)
        idx_ap = np.where(np.abs(time[prev_ap] - ap_arr_t) < np.abs(time[idx_ap] - ap_arr_t), prev_ap, idx_ap)
        _ap_peaks_list = [float(data[int(i_p)]) for i_p in idx_ap]
    use_scan_events = bool(ignore_spikes or event_detection_type == "Window Peak")

    return {
        "module_used": "evoked_responses",
        "warnings": warnings,
        "metrics": {
            "optical_latency_ms": result.optical_latency_ms,
            "response_probability": result.response_probability,
            "response_probability_pct": resp_prob_pct,
            "spike_jitter_ms": result.spike_jitter_ms,
            "spike_jitter_sample_sd_ms": result.spike_jitter_sample_sd_ms,
            "mean_response_amplitude": _mean_amp,
            "response_amplitude_sd": _sd_amp,
            "mean_potency": _mean_pot,
            "potency_sd": _sd_pot,
            "failure_rate": _fail_rate,
            "resting_baseline": _bl_bundle["resting_baseline"],
            "baseline_mode": baseline_mode,
            "spikes_ignored_count": n_ignored_ev,
            **_ev_char["summary"],
            "stimulus_count": result.stimulus_count,
            "Success Count": result.success_count,
            "Failure Count": result.failure_count,
            "event_count": len(_peak_times) if use_scan_events else max(len(ap_times), len(_peak_times)),
            "event_times": (list(_peak_times) if (use_scan_events or len(_peak_times) >= len(_ap_list)) else _ap_list),
            "peak_times": list(_peak_times),
            "stimulus_onsets": (eff_onsets.tolist() if eff_onsets is not None else []),
            "response_amplitudes": _response_amps,
            **_char_arrays,
            **scan["blanked_overlays"],
            "_ap_event_times": (_ap_list if (event_detection_type == "Spikes" and not ignore_spikes) else []),
            "_ap_event_peaks": _ap_peaks_list,
            "_baseline_curve_x": _bl_bundle["_baseline_curve_x"],
            "_baseline_curve_y": _bl_bundle["_baseline_curve_y"],
            "_baseline_calc_windows": _bl_bundle.get("_baseline_calc_windows"),
            "_peak_times": _peak_times,
            "_peak_amps": _peak_amps,
            "_window_starts_s": _window_starts_s,
            "_window_ends_s": _window_ends_s,
            "_event_int_x": _ev_char["overlays"]["_event_int_x"],
            "_event_int_y": _ev_char["overlays"]["_event_int_y"],
            "_event_int_base": _ev_char["overlays"]["_event_int_base"],
            "_event_fit_times": _ev_char["overlays"]["_event_fit_times"],
            "_event_fit_values": _ev_char["overlays"]["_event_fit_values"],
            "_first_onset_s": (_window_starts_s[0] if _window_starts_s else None),
            "_first_window_end_s": (_window_ends_s[0] if _window_ends_s else None),
            "artifact_mask": _artifact_mask,
            **art_diag,
        },
    }


# ---------------------------------------------------------------------------
# PPR Registry Wrapper
# ---------------------------------------------------------------------------


def _build_manual_ppr_onsets(n_pulses: int, kwargs: dict, warnings: Optional[List[str]]) -> "np.ndarray | str":
    """Generate manual paired-pulse / train onset array from onset timestamps or onset + frequency."""
    s1 = float(kwargs.get("stim1_onset_s", kwargs.get("stim_start_s", 0.1)))
    timing_mode = str(kwargs.get("manual_timing_mode", "Stim 1 & Stim 2 Onsets (s)"))
    use_freq = ("frequency" in timing_mode.lower()) or ("stim_frequency_hz" in kwargs and "stim2_onset_s" not in kwargs)
    if use_freq:
        freq_hz = float(kwargs.get("stim_frequency_hz", 20.0))
        if freq_hz <= 0.0:
            return "Stimulus frequency must be > 0 Hz"
        isi = 1.0 / freq_hz
    else:
        s2 = float(kwargs.get("stim2_onset_s", 0.2))
        isi = s2 - s1
        if isi <= 0:
            return "Stim2 must be after Stim1"
    onsets = np.array([s1 + i * isi for i in range(n_pulses)])
    if warnings is not None:
        warnings.append(
            f"Stimulus onsets entered manually (first at {s1:g} s, ISI {isi * 1000.0:g} ms); "
            "not verified against a recorded TTL channel."
        )
    return onsets


def _build_stim_onsets(
    time: np.ndarray,
    n_pulses: int,
    kwargs: dict,
    warnings: Optional[List[str]] = None,
) -> "np.ndarray | str":
    """Build stim onset array from TTL or manual parameters."""
    if bool(kwargs.get("use_ttl", False)):
        ttl_data = kwargs.get("ttl_data", None)
        if ttl_data is None or len(ttl_data) == 0:
            return (
                "'Detect Stim from TTL' is enabled but no TTL channel is selected. "
                "Choose the TTL / stimulus channel above, or disable TTL detection "
                "to enter stimulus onsets manually."
            )
        ttl_threshold = float(kwargs.get("ttl_threshold", 2.5))
        detected, _ = extract_ttl_epochs(ttl_data, time, ttl_threshold)
        if detected is None or len(detected) < 2:
            found = 0 if detected is None else len(detected)
            return (
                f"TTL detection found {found} stimulus onset(s) above {ttl_threshold:g} V; "
                "at least 2 are needed. Check the TTL channel and threshold, or "
                "disable TTL detection to enter onsets manually."
            )
        if len(detected) < n_pulses and warnings is not None:
            warnings.append(
                f"TTL detection found {len(detected)} onsets but {n_pulses} pulses were "
                f"requested; analysing {len(detected)} pulses."
            )
        stim_onsets: "np.ndarray | str" = detected[:n_pulses]
    else:
        stim_onsets = _build_manual_ppr_onsets(n_pulses, kwargs, warnings)
        if isinstance(stim_onsets, str):
            return stim_onsets
        stim_onsets = _align_manual_onsets_to_time_origin(stim_onsets, time, warnings)

    n_requested = len(stim_onsets)
    t_min, t_max = float(time[0]), float(time[-1])
    stim_onsets = stim_onsets[(stim_onsets >= t_min) & (stim_onsets < t_max)]
    if len(stim_onsets) < 2:
        return "Need at least 2 onsets within recording"
    if len(stim_onsets) < n_requested and warnings is not None:
        warnings.append(
            f"{n_requested - len(stim_onsets)} stimulus onset(s) fall outside the recording window "
            f"[{t_min:.4g}, {t_max:.4g}) s and were dropped."
        )
    return stim_onsets


def _populate_ppr_per_pulse_metrics(
    metrics: Dict[str, Any],
    n_actual: int,
    pos_to_event: Dict[int, int],
    result: Dict[str, Any],
    c_arr: Dict[str, Any],
    use_scan_mapping: bool,
    censored_positions: Optional[set] = None,
) -> None:
    """Populate ``_p1 .. _pN`` scalar metrics for N-pulse PPR, distinguishing 0.0 failures from censored pulses."""
    censored_positions = censored_positions or set()
    nan = float("nan")
    ref_amp = nan
    ev_p1 = pos_to_event.get(0)
    local_amps = c_arr.get("event_local_amplitudes")
    if use_scan_mapping and ev_p1 is not None and local_amps is not None and ev_p1 < len(local_amps):
        ref_amp = float(local_amps[ev_p1])
    rest_bl = float(metrics.get("resting_baseline", 0.0) or 0.0)
    ev_peaks = c_arr.get("event_peaks")
    for i in range(n_actual):
        suffix = f"_p{i + 1}"
        ev_k = pos_to_event.get(i)
        if use_scan_mapping:
            if ev_k is None:
                is_censored = bool(i in censored_positions)
                amp_zero_or_nan = nan if is_censored else 0.0
                metrics[f"amplitude_raw{suffix}"] = amp_zero_or_nan
                metrics[f"amplitude_corrected{suffix}"] = amp_zero_or_nan
                metrics[f"ratio{suffix}"] = (
                    (0.0 if not is_censored else nan) if (np.isfinite(ref_amp) and ref_amp > 0) else nan
                )
                metrics[f"residual{suffix}"] = nan
                metrics[f"decay_tau_ms{suffix}"] = nan
                continue
            amp_c = float(c_arr["event_local_amplitudes"][ev_k])
            if ev_peaks is not None and ev_k < len(ev_peaks) and np.isfinite(ev_peaks[ev_k]) and np.isfinite(rest_bl):
                amp_raw = abs(float(ev_peaks[ev_k]) - rest_bl)
            else:
                amp_raw = amp_c
            metrics[f"amplitude_raw{suffix}"] = amp_raw
            metrics[f"amplitude_corrected{suffix}"] = amp_c
            metrics[f"ratio{suffix}"] = (amp_c / ref_amp) if (np.isfinite(ref_amp) and ref_amp > 0) else nan
            metrics[f"residual{suffix}"] = float(c_arr["event_baselines"][ev_k] - rest_bl)
            metrics[f"decay_tau_ms{suffix}"] = c_arr["event_tau_decay_ms"][ev_k]
        else:
            metrics[f"amplitude_raw{suffix}"] = result["amplitudes_raw"][i]
            metrics[f"amplitude_corrected{suffix}"] = result["amplitudes_corrected"][i]
            metrics[f"ratio{suffix}"] = result["ratios"][i]
            metrics[f"residual{suffix}"] = result["residuals"][i]
            p_tau = result["decay_taus_ms"][i]
            if p_tau is None and ev_k is not None and ev_k < len(c_arr["event_tau_decay_ms"]):
                p_tau = c_arr["event_tau_decay_ms"][ev_k]
            metrics[f"decay_tau_ms{suffix}"] = p_tau

        if ev_k is not None and ev_k < len(c_arr["event_times"]):
            metrics[f"peak_time_s{suffix}"] = c_arr["event_times"][ev_k]
            metrics[f"peak_value{suffix}"] = c_arr["event_peaks"][ev_k]
            if "event_fitted_amplitudes" in c_arr and ev_k < len(c_arr["event_fitted_amplitudes"]):
                metrics[f"fitted_amplitude{suffix}"] = c_arr["event_fitted_amplitudes"][ev_k]
            metrics[f"stim_to_peak_ms{suffix}"] = (
                c_arr["event_stim_to_peak_ms"][ev_k] if "event_stim_to_peak_ms" in c_arr else nan
            )
            metrics[f"onset_to_peak_ms{suffix}"] = c_arr["event_onset_to_peak_ms"][ev_k]
            metrics[f"rise_time_ms{suffix}"] = c_arr["event_rise_times_ms"][ev_k]
            metrics[f"tau_rise_ms{suffix}"] = c_arr["event_tau_rise_ms"][ev_k]
            metrics[f"decay_time_ms{suffix}"] = c_arr["event_decay_times_ms"][ev_k]
            metrics[f"fwhm_ms{suffix}"] = c_arr["event_fwhm_ms"][ev_k]
            metrics[f"auc{suffix}"] = c_arr["event_aucs"][ev_k]


@AnalysisRegistry.register(
    "paired_pulse_ratio",
    label="Paired-Pulse Ratio",
    # Unticking "Detect Stim from TTL" hands stimulus timing to the onset
    # spinboxes below.  That is the user declaring the timing explicitly, so it
    # satisfies the stimulus-timing requirement the same way a TTL channel does;
    # the result carries a warning recording that the timing was manual.
    manual_stimulus_timing={"param": "use_ttl", "manual_value": False},
    requires_secondary_channel={
        "param_name": "ttl_data",
        "label": "TTL / Stimulus Channel:",
        "tooltip": "Optional TTL channel.  When 'Detect Stim from TTL' is enabled, "
        "stimulus times are read from this channel instead of the manual spinboxes.",
    },
    plots=[
        {"name": "Trace", "type": "trace"},
        {"type": "vlines", "data": "_stim_onsets"},
        {"type": "blanked_spike_overlay"},
        {"type": "fill_between", "x": "_event_int_x", "y1": "_event_int_y", "y2": "_event_int_base"},
        {"type": "baseline_curve_overlay", "times_key": "_baseline_curve_x", "values_key": "_baseline_curve_y"},
        {
            "type": "trace_overlay",
            "start_time": "_window_starts_s",
            "end_time": "_window_ends_s",
        },
        {
            "type": "event_fit_overlay",
            "times_key": "_ppr_fit_times",
            "values_key": "_ppr_fit_values",
        },
        {"type": "markers", "x": "_peak_times", "y": "_peak_amps", "role": "primary", "symbol": "d"},
        {"type": "artifact_overlay"},
    ],
    ui_params=[
        {
            "name": "use_ttl",
            "label": "Detect Stim from TTL:",
            "type": "bool",
            "default": True,
            "tooltip": "When enabled, stimulus onsets are detected automatically "
            "from the TTL channel.  Select the TTL channel in the secondary-channel "
            "dropdown above.  Disable to enter stimulus onsets or stimulation frequency manually.",
        },
        {
            "name": "ttl_threshold",
            "label": "TTL Threshold (V):",
            "type": "float",
            "default": 2.5,
            "min": -100.0,
            "max": 100.0,
            "decimals": 3,
            "tooltip": "Binarisation threshold for TTL edge detection.",
            "visible_when": {"param": "use_ttl", "value": True},
        },
        {
            "name": "n_pulses",
            "label": "Number of Pulses:",
            "type": "int",
            "default": 2,
            "min": 2,
            "max": 500,
            "tooltip": "Number of stimulus pulses.  All ratios are normalised to R1.",
        },
        {
            "name": "manual_timing_mode",
            "label": "Manual Timing Mode:",
            "type": "choice",
            "choices": ["Stim 1 & Stim 2 Onsets (s)", "Onset + Frequency (Hz)"],
            "default": "Stim 1 & Stim 2 Onsets (s)",
            "tooltip": (
                "Specify manual pulse spacing either via Stim 1 & Stim 2 timestamps "
                "or First Stim Onset + Stim Frequency (Hz)."
            ),
            "visible_when": {"param": "use_ttl", "value": False},
        },
        {
            "name": "stim1_onset_s",
            "label": "Stim 1 Onset (s):",
            "type": "float",
            "default": 0.1,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "visible_when": {"param": "use_ttl", "value": False},
        },
        {
            "name": "stim2_onset_s",
            "label": "Stim 2 Onset (s):",
            "type": "float",
            "default": 0.2,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Time of the second stimulus (used when Manual Timing Mode is 'Stim 1 & Stim 2 Onsets (s)').",
            "visible_when": [
                {"param": "use_ttl", "value": False},
                {"param": "manual_timing_mode", "value": "Stim 1 & Stim 2 Onsets (s)"},
            ],
        },
        {
            "name": "stim_frequency_hz",
            "label": "Stim Frequency (Hz):",
            "type": "float",
            "default": 20.0,
            "min": 0.01,
            "max": 1000.0,
            "decimals": 2,
            "tooltip": "Stimulation frequency in Hz (used when Manual Timing Mode is 'Onset + Frequency (Hz)').",
            "visible_when": [
                {"param": "use_ttl", "value": False},
                {"param": "manual_timing_mode", "value": "Onset + Frequency (Hz)"},
            ],
        },
        {
            "name": "polarity",
            "label": "Event Polarity:",
            "type": "choice",
            "choices": ["negative", "positive"],
            "default": "negative",
            "tooltip": (
                "Direction of the evoked response. Defaults to negative for "
                "voltage-clamp (inward currents) and positive for current-clamp "
                "(depolarising potentials); change it to override."
            ),
            "default_by_clamp_mode": {"voltage_clamp": "negative", "current_clamp": "positive"},
        },
        {
            "name": "response_window_ms",
            "label": "Response Window (ms):",
            "type": "float",
            "default": 20.0,
            "min": 1.0,
            "max": 1000.0,
            "decimals": 1,
        },
        *_SHARED_EVOKED_DETECTION_MODE_UI_PARAMS,
        *_SHARED_EVOKED_BASELINE_SPIKE_UI_PARAMS,
        {
            "name": "fit_decay_from_ms",
            "label": "Decay Fit Start (ms):",
            "type": "float",
            "default": 5.0,
            "min": 0.0,
            "max": 100.0,
            "decimals": 1,
            "tooltip": "Offset from each stimulus onset to begin fitting the decay (skip initial transient).",
        },
        {
            "name": "fit_decay_window_ms",
            "label": "Decay Fit Window (ms):",
            "type": "float",
            "default": 30.0,
            "min": 5.0,
            "max": 500.0,
            "decimals": 1,
        },
        {
            "name": "artifact_blanking_ms",
            "label": "Artifact Blanking (ms):",
            "type": "float",
            "default": 1.0,
            "min": 0.0,
            "max": 50.0,
            "decimals": 2,
            "tooltip": "Data within this window after each stimulus onset are excluded from peak detection.",
        },
        *SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    ],
)
def run_ppr_wrapper(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    **kwargs,
) -> Dict[str, Any]:
    """Wrapper for N-pulse Paired-Pulse Ratio analysis."""
    warnings: List[str] = []
    n_pulses = int(kwargs.get("n_pulses", 2))
    stim_onsets = _build_stim_onsets(time, n_pulses, kwargs, warnings)
    if isinstance(stim_onsets, str):
        return {
            "module_used": "evoked_responses",
            "metrics": {"ppr_error": stim_onsets},
            "warnings": warnings,
        }

    polarity = kwargs.get("polarity", "negative")
    response_window_ms = float(kwargs.get("response_window_ms", 20.0))
    baseline_window_ms = float(kwargs.get("baseline_window_ms", 5.0))
    baseline_mode = str(kwargs.get("baseline_mode", "Extrapolated Decay"))
    extend_to_baseline = bool(kwargs.get("extend_to_baseline", True))
    detection_mode = str(kwargs.get("detection_mode", "Window Peak"))
    fit_decay_from_ms = float(kwargs.get("fit_decay_from_ms", 5.0))
    fit_decay_window_ms = float(kwargs.get("fit_decay_window_ms", 30.0))
    artifact_blanking_ms = float(kwargs.get("artifact_blanking_ms", 1.0))
    ignore_spikes = bool(kwargs.get("ignore_spikes", False))
    spike_cutoff = float(kwargs.get("spike_cutoff", -20.0))
    spike_pad_ms = float(kwargs.get("spike_pad_ms", 8.0))
    spiked_event_mode = str(kwargs.get("spiked_event_mode", "Spike Tail Subtracted (Fit to Baseline)"))
    spike_pad_mode = str(kwargs.get("spike_pad_mode", "Auto (Derivative Knee)"))
    n_actual = len(stim_onsets)

    work_data, eff_blank_ms, sp_mask_cand, _artifact_mask, art_diag = _apply_evoked_artifact_conditioning(
        data, time, sampling_rate, polarity, stim_onsets, artifact_blanking_ms, kwargs
    )

    use_scan_branch = bool(ignore_spikes or "extrap" not in baseline_mode.lower() or detection_mode != "Window Peak")
    blanked_ov: Dict[str, Any] = {}
    if use_scan_branch:
        cand_pk_idx = _resolve_candidate_peak_indices_for_mode(
            work_data, time, sampling_rate, polarity, detection_mode, sp_mask_cand, kwargs
        )
        scan = _scan_evoked_pulse_peaks(
            data=work_data,
            time=time,
            sampling_rate=sampling_rate,
            stim_onsets=stim_onsets,
            eff_pol=polarity,
            window_ms=response_window_ms,
            blank_ms=eff_blank_ms,
            pre_stim_ms=baseline_window_ms,
            baseline_mode=baseline_mode,
            ignore_spikes=ignore_spikes,
            spike_cutoff=spike_cutoff,
            spike_pad_ms=spike_pad_ms,
            spiked_event_mode=spiked_event_mode,
            spike_pad_mode=spike_pad_mode,
            extend_to_baseline=extend_to_baseline,
            candidate_peak_indices=cand_pk_idx,
        )
        blanked_ov = scan["blanked_overlays"]
        n_spiked = max(scan["n_spikes_trace"], scan["n_spiked_pulses"]) if ignore_spikes else 0
        if ignore_spikes and n_spiked > 0:
            warnings.append(
                f"Ignored {n_spiked} suprathreshold spike(s) across {scan['n_spiked_pulses']} stimulus window(s) "
                f"(Spike Cutoff {spike_cutoff:g})."
            )
        ppr_char = scan["ev_char"]
        bl_bundle = scan["bl_bundle"]
        pos_to_ev = dict(scan["pos_to_primary_k"])
        result = {
            "ppr_error": None,
            "amplitudes_raw": [],
            "amplitudes_corrected": [],
            "ratios": [],
            "residuals": [],
            "decay_taus_ms": [],
            "_all_fit_times": [],
            "_all_fit_values": [],
        }
        peak_times = list(ppr_char["arrays"]["event_times"])
        peak_amps = list(ppr_char["arrays"]["event_peaks"])
        ppr_win_starts = list(ppr_char["overlays"]["_event_window_starts_s"])
        ppr_win_ends = list(ppr_char["overlays"]["_event_window_ends_s"])
        bx_ov, by_ov = bl_bundle["_baseline_curve_x"], bl_bundle["_baseline_curve_y"]
        bl_calc_wins = bl_bundle.get("_baseline_calc_windows")
        v_rest_out = bl_bundle["resting_baseline"]
    else:
        result = calculate_n_pulse_ratio(
            data=work_data,
            time=time,
            stim_onsets=stim_onsets,
            response_window_ms=response_window_ms,
            baseline_window_ms=abs(baseline_window_ms),
            fit_decay_from_ms=fit_decay_from_ms,
            fit_decay_window_ms=fit_decay_window_ms,
            polarity=polarity,
            artifact_blanking_ms=eff_blank_ms,
        )
        peak_times = list(result.get("_peak_times") or [])
        peak_amps = list(result.get("_peak_amps") or [])
        ppr_blank_s = eff_blank_ms / 1000.0
        ppr_win_s = response_window_ms / 1000.0
        t_end_max = float(time[-1]) if len(time) > 0 else np.inf
        ppr_win_starts = [float(stim_onsets[i]) + ppr_blank_s for i in range(n_actual)]
        ppr_win_ends = [
            float(
                min(
                    float(stim_onsets[i]) + ppr_win_s,
                    float(stim_onsets[i + 1]) if i + 1 < n_actual else t_end_max,
                    t_end_max,
                )
            )
            for i in range(n_actual)
        ]
        pk_idx_list = result.get("_peak_indices") or [
            min(len(work_data) - 1, max(0, int(np.searchsorted(time, pt)))) for pt in peak_times
        ]
        prior_refs = result.get("_prior_ref_curves")
        v_rest_out = float(prior_refs[0][0]) if (prior_refs and len(prior_refs[0]) > 0) else float(np.median(work_data))
        ppr_char = characterize_detected_events(
            data=work_data,
            time=time,
            sampling_rate=sampling_rate,
            peak_indices=np.asarray(pk_idx_list, dtype=int),
            polarity=polarity,
            local_baselines=np.full(len(pk_idx_list), v_rest_out, dtype=float),
            baseline_curves=prior_refs,
            stim_onsets_s=stim_onsets,
            paired_stim=True,
            max_decay_ms=max(response_window_ms, fit_decay_from_ms + fit_decay_window_ms, 30.0),
            exclusion_mask=sp_mask_cand,
            extend_to_baseline=extend_to_baseline,
        )
        pos_to_ev = {i: i for i in range(len(pk_idx_list))}
        full_b_curve = prior_refs[-1] if (prior_refs and len(prior_refs) > 0) else np.full(len(time), v_rest_out)
        step = max(1, len(time) // 2500)
        bx_ov, by_ov = time[::step].tolist(), full_b_curve[::step].tolist()
        bl_calc_wins = [
            [max(float(time[0]), float(stim_onsets[0]) - abs(baseline_window_ms) / 1000.0), float(stim_onsets[0])]
        ]
        n_spiked = 0

    metrics: Dict[str, Any] = {
        "n_pulses": n_actual,
        "resting_baseline": v_rest_out,
        "baseline_mode": baseline_mode,
        "spikes_ignored_count": n_spiked,
        "ppr_error": result["ppr_error"],
        **ppr_char["summary"],
        **ppr_char["arrays"],
        **blanked_ov,
        "_stim_onsets": stim_onsets.tolist(),
        "_baseline_curve_x": bx_ov,
        "_baseline_curve_y": by_ov,
        "_baseline_calc_windows": bl_calc_wins,
        "_baseline_start_s": float(stim_onsets[0]) - abs(baseline_window_ms) / 1000.0,
        "_baseline_end_s": float(stim_onsets[0]),
        "_window_starts_s": ppr_win_starts,
        "_window_ends_s": ppr_win_ends,
        "_peak_times": peak_times,
        "_peak_amps": peak_amps,
        "_event_int_x": ppr_char["overlays"]["_event_int_x"],
        "_event_int_y": ppr_char["overlays"]["_event_int_y"],
        "_event_int_base": ppr_char["overlays"]["_event_int_base"],
        "artifact_mask": _artifact_mask,
        **art_diag,
    }
    sp_excl_ppr = bool(
        ignore_spikes and ("exclude" in spiked_event_mode.lower() or "subthreshold only" in spiked_event_mode.lower())
    )
    censored_ppr = set(scan.get("spiked_pulse_positions", [])) if (use_scan_branch and sp_excl_ppr) else set()
    _populate_ppr_per_pulse_metrics(
        metrics, n_actual, pos_to_ev, result, ppr_char["arrays"], use_scan_branch, censored_positions=censored_ppr
    )
    p1_c = metrics.get("amplitude_corrected_p1")
    p2_c = metrics.get("amplitude_corrected_p2")
    if (
        isinstance(p1_c, (int, float, np.floating))
        and isinstance(p2_c, (int, float, np.floating))
        and np.isfinite(float(p1_c))
        and float(p1_c) > 0.0
        and np.isfinite(float(p2_c))
    ):
        metrics["paired_pulse_ratio"] = float(p2_c) / float(p1_c)
        metrics["ensemble_ppr_ratio_of_means"] = float(p2_c) / float(p1_c)
    p_amps = [
        float(metrics[f"amplitude_corrected_p{i + 1}"])
        for i in range(n_actual)
        if f"amplitude_corrected_p{i + 1}" in metrics and np.isfinite(float(metrics[f"amplitude_corrected_p{i + 1}"]))
    ]
    pot_ppr = [a for a in p_amps if a > 0.0]
    metrics["mean_potency"] = float(np.mean(pot_ppr)) if pot_ppr else float("nan")
    metrics["failure_count"] = int(sum(1 for a in p_amps if a <= 0.0))
    metrics["failure_rate"] = float(metrics["failure_count"] / len(p_amps)) if p_amps else float("nan")

    all_fit_t = ppr_char["overlays"]["_event_fit_times"] or []
    all_fit_v = ppr_char["overlays"]["_event_fit_values"] or []
    if not all_fit_t:
        for ft, fv in zip(result["_all_fit_times"], result["_all_fit_values"]):
            if ft:
                all_fit_t.append(ft)
                all_fit_v.append(fv)
    metrics["_ppr_fit_times"] = all_fit_t if all_fit_t else None
    metrics["_ppr_fit_values"] = all_fit_v if all_fit_v else None

    return {"module_used": "evoked_responses", "metrics": metrics, "warnings": warnings}


# ---------------------------------------------------------------------------
# Stimulus Train STP
# ---------------------------------------------------------------------------


def _classify_stp_profile(valid_amps: List[float]) -> str:
    """Classify valid subthreshold train amplitudes into none / facilitation / depression / biphasic."""
    if len(valid_amps) < 2:
        return "none"
    rel_tol = max(1e-12, 0.02 * abs(valid_amps[0]))
    d2 = valid_amps[1] - valid_amps[0]
    dn = valid_amps[-1] - valid_amps[0]
    if abs(d2) <= rel_tol and abs(dn) <= rel_tol:
        return "none"
    if len(valid_amps) >= 4 and abs(d2) > rel_tol and abs(dn) > rel_tol and ((d2 > 0) != (dn > 0)):
        return "biphasic"
    if d2 > rel_tol or (abs(d2) <= rel_tol and dn > rel_tol):
        return "facilitation"
    return "depression"


def calculate_stimulus_train_stp(
    data: np.ndarray,
    time: np.ndarray,
    stim_onsets: np.ndarray,
    polarity: str = "negative",
    response_window_ms: float = 20.0,
    baseline_window_ms: float = 5.0,
    artifact_blanking_ms: float = 1.0,
    baseline_mode: str = "Extrapolated Decay",
    ignore_spikes: bool = False,
    spike_cutoff: float = -20.0,
    spike_pad_ms: float = 8.0,
    spiked_event_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
    spike_pad_mode: str = "Auto (Derivative Knee)",
    extend_to_baseline: bool = True,
    candidate_peak_indices: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """Compute short-term plasticity (STP) amplitudes, baselines, and kinetics for a stimulus train."""
    if data.size < 2 or time.shape != data.shape:
        return {"stp_error": "Invalid data or time array"}

    fs_est = float(1.0 / (time[1] - time[0])) if len(time) > 1 and time[1] > time[0] else 10000.0
    scan = _scan_evoked_pulse_peaks(
        data=data,
        time=time,
        sampling_rate=fs_est,
        stim_onsets=np.asarray(stim_onsets, dtype=float),
        eff_pol=polarity,
        window_ms=response_window_ms,
        blank_ms=artifact_blanking_ms,
        pre_stim_ms=baseline_window_ms,
        baseline_mode=baseline_mode,
        ignore_spikes=ignore_spikes,
        spike_cutoff=spike_cutoff,
        spike_pad_ms=spike_pad_ms,
        spiked_event_mode=spiked_event_mode,
        spike_pad_mode=spike_pad_mode,
        extend_to_baseline=extend_to_baseline,
        candidate_peak_indices=candidate_peak_indices,
    )
    stp_char = scan["ev_char"]
    bl_bundle = scan["bl_bundle"]
    ca = stp_char["arrays"]
    pos_to_k = dict(scan["pos_to_primary_k"])

    n = len(stim_onsets)
    nan = float("nan")
    sp_excl_stp = bool(
        ignore_spikes and ("exclude" in spiked_event_mode.lower() or "subthreshold only" in spiked_event_mode.lower())
    )
    censored_stp = set(scan.get("spiked_pulse_positions", [])) if sp_excl_stp else set()
    q_rms_stp, _ = find_quiescent_baseline_rms(data, fs_est)
    failure_gate_stp = 3.5 * float(q_rms_stp)
    amplitudes: List[float] = []
    for i in range(n):
        if i in pos_to_k:
            amp_i = float(ca["event_local_amplitudes"][pos_to_k[i]])
            amplitudes.append(0.0 if (failure_gate_stp > 0.0 and amp_i < failure_gate_stp) else amp_i)
        else:
            amplitudes.append(nan if i in censored_stp else 0.0)
    valid_amps = [a for a in amplitudes if np.isfinite(a)]
    potency_amps = [a for a in valid_amps if a > 0.0]
    failure_count = int(sum(1 for a in valid_amps if a <= 0.0))
    failure_rate = float(failure_count / len(valid_amps)) if valid_amps else nan
    mean_potency = float(np.mean(potency_amps)) if potency_amps else nan
    potency_sd = (float(np.std(potency_amps, ddof=1)) if len(potency_amps) > 1 else 0.0) if potency_amps else nan
    pulse_numbers = list(range(1, n + 1))
    r1 = amplitudes[0] if (len(amplitudes) > 0 and np.isfinite(amplitudes[0])) else nan
    amplitudes_norm = [
        (a / r1 if (np.isfinite(a) and np.isfinite(r1) and abs(r1) > 1e-12) else nan) for a in amplitudes
    ]

    ratios: Dict[str, Any] = {}
    for i in range(1, n):
        ratios[f"R{i + 1}/R1"] = float(amplitudes_norm[i])

    valid_norms = [v for v in amplitudes_norm[1:] if np.isfinite(v)]
    steady_tail = valid_norms[-min(3, len(valid_norms)) :] if valid_norms else []
    steady_state_ratio = float(np.nanmean(steady_tail)) if steady_tail else nan
    stp_type = _classify_stp_profile(valid_amps)

    per_pulse_kinetics: Dict[str, Any] = {}
    if n <= 25:
        for i in range(n):
            if i not in pos_to_k:
                continue
            k_ev = pos_to_k[i]
            sfx = f"_p{i + 1}"
            per_pulse_kinetics[f"peak_time_s{sfx}"] = ca["event_times"][k_ev]
            per_pulse_kinetics[f"peak_value{sfx}"] = ca["event_peaks"][k_ev]
            if "event_stim_to_peak_ms" in ca:
                per_pulse_kinetics[f"stim_to_peak_ms{sfx}"] = ca["event_stim_to_peak_ms"][k_ev]
            per_pulse_kinetics[f"rise_time_ms{sfx}"] = ca["event_rise_times_ms"][k_ev]
            per_pulse_kinetics[f"tau_rise_ms{sfx}"] = ca["event_tau_rise_ms"][k_ev]
            per_pulse_kinetics[f"decay_time_ms{sfx}"] = ca["event_decay_times_ms"][k_ev]
            per_pulse_kinetics[f"tau_decay_ms{sfx}"] = ca["event_tau_decay_ms"][k_ev]
            per_pulse_kinetics[f"auc{sfx}"] = ca["event_aucs"][k_ev]

    stp_win_starts = list(stp_char["overlays"]["_event_window_starts_s"])
    stp_win_ends = list(stp_char["overlays"]["_event_window_ends_s"])
    if not stp_win_starts and n > 0:
        t_max = float(time[-1]) if len(time) > 0 else np.inf
        b_s = max(0.0, float(artifact_blanking_ms) / 1000.0)
        w_s = max(b_s, float(response_window_ms) / 1000.0)
        stp_win_starts = [float(stim_onsets[i]) + b_s for i in range(n)]
        stp_win_ends = [
            float(min(float(stim_onsets[i]) + w_s, float(stim_onsets[i + 1]) if i + 1 < n else t_max, t_max))
            for i in range(n)
        ]

    return {
        "pulse_count": n,
        "valid_pulse_count": len(potency_amps),
        "failure_count": failure_count,
        "failure_rate": failure_rate,
        "mean_potency": mean_potency,
        "potency_sd": potency_sd,
        "mean_response_amplitude": float(np.mean(valid_amps)) if valid_amps else nan,
        "spikes_ignored_count": max(scan["n_spikes_trace"], scan["n_spiked_pulses"]) if ignore_spikes else 0,
        "resting_baseline": bl_bundle["resting_baseline"],
        "baseline_mode": baseline_mode,
        "r1_amplitude": float(r1) if np.isfinite(r1) else None,
        "steady_state_ratio": steady_state_ratio,
        "stp_type": stp_type,
        **ratios,
        **stp_char["summary"],
        **per_pulse_kinetics,
        "amplitudes": [float(a) for a in amplitudes],
        "amplitudes_norm": amplitudes_norm,
        "pulse_numbers": pulse_numbers,
        **ca,
        **scan["blanked_overlays"],
        "_stim_onsets": np.asarray(stim_onsets, dtype=float).tolist(),
        "_baseline_curve_x": bl_bundle["_baseline_curve_x"],
        "_baseline_curve_y": bl_bundle["_baseline_curve_y"],
        "_baseline_calc_windows": bl_bundle.get("_baseline_calc_windows"),
        "_window_starts_s": stp_win_starts,
        "_window_ends_s": stp_win_ends,
        "_peak_times": list(ca["event_times"]),
        "_peak_amps": list(ca["event_peaks"]),
        "_event_int_x": stp_char["overlays"]["_event_int_x"],
        "_event_int_y": stp_char["overlays"]["_event_int_y"],
        "_event_int_base": stp_char["overlays"]["_event_int_base"],
        "_event_fit_times": stp_char["overlays"]["_event_fit_times"],
        "_event_fit_values": stp_char["overlays"]["_event_fit_values"],
    }


@AnalysisRegistry.register(
    "stimulus_train_stp",
    label="Stimulus Train (STP)",
    manual_stimulus_timing={"param": "use_ttl", "manual_value": False},
    requires_secondary_channel={
        "param_name": "ttl_data",
        "label": "TTL / Stimulus Channel:",
        "tooltip": "Select the TTL/trigger channel to auto-detect stimulus times.  "
        "Leave unset to use the manual frequency and start-time parameters.",
    },
    ui_params=[
        {
            "name": "use_ttl",
            "label": "Detect Stim from TTL:",
            "type": "bool",
            "default": True,
            "tooltip": "When enabled, stimulus times are detected from the TTL channel.  "
            "When disabled, times are generated from the frequency and start-time "
            "parameters below.",
        },
        {
            "name": "ttl_threshold",
            "label": "TTL Threshold (V):",
            "type": "float",
            "default": 2.5,
            "min": -100.0,
            "max": 100.0,
            "decimals": 3,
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
            "tooltip": "Time of the first stimulus pulse. Used when TTL detection is disabled.",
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
            "tooltip": "Stimulation frequency in Hz. Used when TTL detection is disabled.",
            "visible_when": {"param": "use_ttl", "value": False},
        },
        {
            "name": "n_pulses",
            "label": "Number of Pulses:",
            "type": "int",
            "default": 5,
            "min": 2,
            "max": 500,
            "tooltip": "Maximum number of stimulus pulses to include.",
        },
        {
            "name": "polarity",
            "label": "Event Polarity:",
            "type": "choice",
            "choices": ["negative", "positive"],
            "default": "negative",
            "tooltip": (
                "Direction of the evoked response. Defaults to negative for "
                "voltage-clamp (inward currents) and positive for current-clamp "
                "(depolarising potentials); change it to override."
            ),
            "default_by_clamp_mode": {"voltage_clamp": "negative", "current_clamp": "positive"},
        },
        {
            "name": "response_window_ms",
            "label": "Response Window (ms):",
            "type": "float",
            "default": 100.0,
            "min": 1.0,
            "max": 1000.0,
            "decimals": 1,
            "tooltip": (
                "Post-stimulus window (ms) searched for each pulse response (automatically clamped "
                "at the next stimulus onset for faster trains)."
            ),
        },
        *_SHARED_EVOKED_DETECTION_MODE_UI_PARAMS,
        *_SHARED_EVOKED_BASELINE_SPIKE_UI_PARAMS,
        {
            "name": "artifact_blanking_ms",
            "label": "Artifact Blanking (ms):",
            "type": "float",
            "default": 1.0,
            "min": 0.0,
            "max": 50.0,
            "decimals": 2,
            "tooltip": "Data within this window after each stimulus onset are excluded from peak detection.",
        },
        *SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    ],
    plots=[
        {"name": "Trace", "type": "trace"},
        {"type": "vlines", "data": "_stim_onsets"},
        {"type": "blanked_spike_overlay"},
        {"type": "fill_between", "x": "_event_int_x", "y1": "_event_int_y", "y2": "_event_int_base"},
        {"type": "baseline_curve_overlay", "times_key": "_baseline_curve_x", "values_key": "_baseline_curve_y"},
        {"type": "trace_overlay", "start_time": "_window_starts_s", "end_time": "_window_ends_s"},
        {"type": "event_fit_overlay", "times_key": "_event_fit_times", "values_key": "_event_fit_values"},
        {"type": "markers", "x": "_peak_times", "y": "_peak_amps", "role": "primary", "symbol": "d"},
        {"type": "artifact_overlay"},
        {
            "type": "popup_xy",
            "title": "STP Profile",
            "x": "pulse_numbers",
            "y": "amplitudes_norm",
            "x_label": "Pulse Number",
            "y_label": "Normalised Amplitude (R_n / R_1)",
        },
    ],
)
def run_stimulus_train_stp_wrapper(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    **kwargs,
) -> Dict[str, Any]:
    """Wrapper for Stimulus Train STP analysis."""
    use_ttl = bool(kwargs.get("use_ttl", True))
    ttl_threshold = float(kwargs.get("ttl_threshold", 2.5))
    stim_start_s = float(kwargs.get("stim_start_s", 0.1))
    stim_frequency_hz = float(kwargs.get("stim_frequency_hz", 10.0))
    n_pulses = int(kwargs.get("n_pulses", 5))
    polarity = str(kwargs.get("polarity", "negative"))
    response_window_ms = float(kwargs.get("response_window_ms", 100.0))
    baseline_window_ms = float(kwargs.get("baseline_window_ms", 5.0))
    artifact_blanking_ms = float(kwargs.get("artifact_blanking_ms", 1.0))
    baseline_mode = str(kwargs.get("baseline_mode", "Extrapolated Decay"))
    extend_to_baseline = bool(kwargs.get("extend_to_baseline", True))
    detection_mode = str(kwargs.get("detection_mode", "Window Peak"))
    ignore_spikes = bool(kwargs.get("ignore_spikes", False))
    spike_cutoff = float(kwargs.get("spike_cutoff", -20.0))
    spike_pad_ms = float(kwargs.get("spike_pad_ms", 8.0))
    spiked_event_mode = str(kwargs.get("spiked_event_mode", "Spike Tail Subtracted (Fit to Baseline)"))
    spike_pad_mode = str(kwargs.get("spike_pad_mode", "Auto (Derivative Knee)"))

    stim_onsets: Optional[np.ndarray] = None
    warnings: List[str] = []

    if use_ttl:
        ttl_data = kwargs.get("ttl_data", None)
        if ttl_data is None or len(ttl_data) == 0:
            return {
                "module_used": "evoked_responses",
                "metrics": {
                    "stp_error": (
                        "'Detect Stim from TTL' is enabled but no TTL channel is selected. "
                        "Choose the TTL / stimulus channel above, or disable TTL detection "
                        "to use the manual frequency parameters."
                    )
                },
            }
        detected, _ = extract_ttl_epochs(ttl_data, time, ttl_threshold)
        if detected is None or len(detected) == 0:
            return {
                "module_used": "evoked_responses",
                "metrics": {
                    "stp_error": (
                        f"TTL detection found no stimulus onsets above {ttl_threshold:g} V. "
                        "Check the TTL channel and threshold, or disable TTL detection "
                        "to use the manual frequency parameters."
                    )
                },
            }
        if len(detected) < n_pulses:
            warnings.append(
                f"TTL detection found {len(detected)} onsets but {n_pulses} pulses were "
                f"requested; analysing {len(detected)} pulses."
            )
        stim_onsets = detected[:n_pulses]
        log.debug("STP: TTL detected %d onsets, using first %d", len(detected), len(stim_onsets))
    else:
        if stim_frequency_hz <= 0.0:
            return {
                "module_used": "evoked_responses",
                "metrics": {"stp_error": "Stimulus frequency must be > 0 Hz"},
            }
        isi = 1.0 / stim_frequency_hz
        stim_onsets = _align_manual_onsets_to_time_origin(
            np.array([stim_start_s + i * isi for i in range(n_pulses)], dtype=float), time, warnings
        )
        warnings.append(
            f"Stimulus onsets generated from manual parameters ({stim_start_s:g} s, "
            f"{stim_frequency_hz:g} Hz, {n_pulses} pulses); not verified against a "
            "recorded TTL channel."
        )

    n_requested = len(stim_onsets)
    t_min, t_max = float(time[0]), float(time[-1])
    stim_onsets = stim_onsets[(stim_onsets >= t_min) & (stim_onsets < t_max)]
    if len(stim_onsets) == 0:
        return {
            "module_used": "evoked_responses",
            "metrics": {"stp_error": "No stimulus onsets lie within the recording duration"},
        }
    if len(stim_onsets) < n_requested:
        warnings.append(
            f"{n_requested - len(stim_onsets)} stimulus onset(s) fall outside the recording window "
            f"[{t_min:.4g}, {t_max:.4g}) s and were dropped."
        )

    work_data, eff_blank_ms, sp_mask_cand, _artifact_mask, art_diag = _apply_evoked_artifact_conditioning(
        data, time, sampling_rate, polarity, stim_onsets, artifact_blanking_ms, kwargs
    )
    cand_pk_idx = _resolve_candidate_peak_indices_for_mode(
        work_data, time, sampling_rate, polarity, detection_mode, sp_mask_cand, kwargs
    )
    result = calculate_stimulus_train_stp(
        data=work_data,
        time=time,
        stim_onsets=stim_onsets,
        polarity=polarity,
        response_window_ms=response_window_ms,
        baseline_window_ms=baseline_window_ms,
        artifact_blanking_ms=eff_blank_ms,
        baseline_mode=baseline_mode,
        ignore_spikes=ignore_spikes,
        spike_cutoff=spike_cutoff,
        spike_pad_ms=spike_pad_ms,
        spiked_event_mode=spiked_event_mode,
        spike_pad_mode=spike_pad_mode,
        extend_to_baseline=extend_to_baseline,
        candidate_peak_indices=cand_pk_idx,
    )
    result["artifact_mask"] = _artifact_mask
    result.update(art_diag)
    if ignore_spikes and result.get("spikes_ignored_count", 0) > 0:
        warnings.append(
            f"Ignored {result['spikes_ignored_count']} stimulus window(s) containing suprathreshold spikes "
            f"(Spike Cutoff {spike_cutoff:g})."
        )

    return {"module_used": "evoked_responses", "metrics": result, "warnings": warnings}


# ---------------------------------------------------------------------------
# Module-level tab aggregator
# ---------------------------------------------------------------------------
@AnalysisRegistry.register(
    "evoked_responses",
    label="Evoked Responses",
    requires_secondary_channel={
        "param_name": "ttl_data",
        "label": "TTL / Stimulus Channel:",
        "tooltip": "Select the digital/TTL or stimulus channel (optical or electrical).",
    },
    method_selector={
        "Evoked": "optogenetic_sync",
        "Paired-Pulse Ratio": "paired_pulse_ratio",
        "Stimulus Train (STP)": "stimulus_train_stp",
    },
    ui_params=[],
    plots=[],
)
def evoked_responses_module(*_args, **_kwargs):
    """Module-level aggregator tab for evoked-response analyses."""
    return {}
