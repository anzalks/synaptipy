# src/synaptipy/core/processing_pipeline.py
# -*- coding: utf-8 -*-
"""
Signal Processing Pipeline.

Formalizes the order of operations for signal processing (e.g., LJP -> P/N ->
Baseline -> Artifact Interpolation -> Digital Filter) so both interactive
visualization and headless batch analysis execute the identical sequence.

References
----------
- Armstrong, C. M., & Bezanilla, F. (1977). J. Gen. Physiol., 70(5), 567-590. doi:10.1085/jgp.70.5.567
- Bezanilla, F., & Armstrong, C. M. (1977). J. Gen. Physiol., 70(5), 549-566. doi:10.1085/jgp.70.5.549
- Barry, P. H., & Lynch, J. W. (1991). J. Membr. Biol., 121(2), 101-117. doi:10.1007/BF01870526
- Neher, E. (1992). Methods Enzymol., 207, 123-131. doi:10.1016/0076-6879(92)07008-C
"""

import logging
from typing import Any, Dict, List, Optional

import numpy as np

from synaptipy.core import signal_processor

log = logging.getLogger(__name__)


class SignalProcessingPipeline:
    """
    Manages an ordered list of signal processing steps.
    """

    def __init__(self):
        self._steps: List[Dict[str, Any]] = []
        self.last_warnings: List[str] = []

    def add_step(self, step_config: Dict[str, Any], index: Optional[int] = None):
        """
        Add a processing step to the pipeline.

        Args:
            step_config: Dictionary defining the step (e.g., {'type': 'baseline', 'method': 'mean'})
            index: Optional index to insert at. If None, appends to end.
        """
        if index is not None:
            self._steps.insert(index, step_config)
        else:
            self._steps.append(step_config)
        log.debug(f"Added pipeline step: {step_config}")

    def remove_step_by_type(self, step_type: str):
        """Remove all steps of a specific type (e.g. 'baseline')."""
        original_count = len(self._steps)
        self._steps = [s for s in self._steps if s.get("type") != step_type]
        if len(self._steps) < original_count:
            log.debug(f"Removed steps of type '{step_type}'")

    def clear(self):
        """Clear all steps."""
        self._steps.clear()
        log.debug("Pipeline cleared")

    def get_steps(self) -> List[Dict[str, Any]]:
        """Return a copy of the current steps."""
        return [s.copy() for s in self._steps]

    def set_steps(self, steps: List[Dict[str, Any]]):
        """Replace all steps."""
        self._steps = [s.copy() for s in steps]
        log.debug(f"Pipeline steps set to: {self._steps}")

    @staticmethod
    def _apply_reference_step(result: np.ndarray, step: Dict[str, Any], trial_index: int) -> np.ndarray:
        """Subtract a paired reference/blocker recording sweep-by-sweep or by reference mean."""
        method = str(step.get("method") or step.get("mode") or "sweep_by_sweep").strip().lower()
        if method in ("none", "off", ""):
            return result
        ref_trials = step.get("_reference_trials")
        if ref_trials is None:
            ref_trials = step.get("reference_trials")
        if not ref_trials:
            return result
        from synaptipy.core.analysis.preprocessing import subtract_reference_trace

        return subtract_reference_trace(result, ref_trials, trial_index=trial_index, mode=method)

    @staticmethod
    def _apply_mode_baseline(
        result: np.ndarray,
        decimals: int,
        time_vector: Optional[np.ndarray],
        start_t: Any,
        end_t: Any,
    ) -> np.ndarray:
        """Apply global or region-bounded mode baseline subtraction."""
        if start_t is not None and end_t is not None and time_vector is not None:
            mask = (time_vector >= float(start_t)) & (time_vector <= float(end_t))
            if np.any(mask):
                rounded = np.round(result[mask], decimals)
                if len(rounded):
                    vals, counts = np.unique(rounded, return_counts=True)
                    return result - float(vals[np.argmax(counts)])
        return signal_processor.subtract_baseline_mode(result, decimals=decimals)

    @staticmethod
    def _apply_median_baseline(
        result: np.ndarray,
        time_vector: Optional[np.ndarray],
        start_t: Any,
        end_t: Any,
    ) -> np.ndarray:
        """Apply global or region-bounded median baseline subtraction."""
        if start_t is not None and end_t is not None and time_vector is not None:
            mask = (time_vector >= float(start_t)) & (time_vector <= float(end_t))
            if np.any(mask):
                return result - float(np.median(result[mask]))
        return signal_processor.subtract_baseline_median(result)

    @classmethod
    def _apply_baseline_step(
        cls,
        result: np.ndarray,
        step: Dict[str, Any],
        time_vector: Optional[np.ndarray],
    ) -> np.ndarray:
        """Apply a baseline subtraction step without mutating *result* in-place."""
        method = step.get("method", "mode")
        start_t = step.get("start_t")
        end_t = step.get("end_t")
        if method == "mode":
            return cls._apply_mode_baseline(result, int(step.get("decimals", 1)), time_vector, start_t, end_t)
        if method == "mean":
            if start_t is not None and end_t is not None and time_vector is not None:
                return signal_processor.subtract_baseline_region(result, time_vector, float(start_t), float(end_t))
            return signal_processor.subtract_baseline_mean(result)
        if method == "median":
            return cls._apply_median_baseline(result, time_vector, start_t, end_t)
        if method == "linear":
            return signal_processor.subtract_baseline_linear(result)
        if method == "region":
            if time_vector is not None:
                return signal_processor.subtract_baseline_region(
                    result, time_vector, float(step.get("start_t", 0.0)), float(step.get("end_t", 0.0))
                )
            log.warning("Region baseline requested but no time vector provided. Skipping.")
        return result

    @staticmethod
    def _require_step_param(step: Dict[str, Any], key: str, message: str) -> float:
        """Return ``float(step[key])`` or raise ``ValueError(message)`` when missing."""
        val = step.get(key)
        if val is None:
            raise ValueError(message)
        return float(val)

    @classmethod
    def _apply_filter_step(cls, result: np.ndarray, step: Dict[str, Any], fs: float) -> np.ndarray:
        """Apply a digital filter step without mutating *result* in-place."""
        method = step.get("method")
        order = int(step.get("order", 5))
        filter_type = str(step.get("filter_type", "butterworth"))
        if method in ("lowpass", "highpass"):
            cutoff = cls._require_step_param(step, "cutoff", f"{method} filter requires 'cutoff'")
            fn = signal_processor.lowpass_filter if method == "lowpass" else signal_processor.highpass_filter
            return fn(result, cutoff, fs, order=order, filter_type=filter_type)
        if method == "bandpass":
            if step.get("low_cut") is None or step.get("high_cut") is None:
                raise ValueError("bandpass filter requires 'low_cut' and 'high_cut'")
            return signal_processor.bandpass_filter(
                result, float(step["low_cut"]), float(step["high_cut"]), fs, order=order, filter_type=filter_type
            )
        if method == "notch":
            if step.get("freq") is None or step.get("q_factor") is None:
                raise ValueError("notch filter requires 'freq' and 'q_factor'")
            return signal_processor.notch_filter(result, float(step["freq"]), float(step["q_factor"]), fs)
        if method == "comb":
            freq = step.get("freq", step.get("fundamental_hz"))
            if freq is None:
                raise ValueError("comb filter requires 'freq'")
            q_factor = float(step.get("q_factor", step.get("Q", 30.0)))
            raw_h = step.get("max_harmonics")
            max_h = int(raw_h) if raw_h is not None and int(raw_h) > 0 else None
            return signal_processor.multi_harmonic_notch(result, float(freq), fs, max_harmonics=max_h, Q=q_factor)
        return result

    @staticmethod
    def _apply_artifact_step(
        result: np.ndarray,
        step: Dict[str, Any],
        fs: float,
        time_vector: Optional[np.ndarray],
    ) -> np.ndarray:
        """Apply an artifact blanking or subtraction step without mutating *result* in-place."""
        if time_vector is None:
            log.warning("Artifact blanking requested but no time vector provided. Skipping.")
            return result
        method = str(step.get("method", "hold"))
        if method.strip().lower().startswith("analyseppr"):
            onsets = step.get("stim_onsets_s")
            if onsets is None and "onset_time" in step:
                onsets = [float(step["onset_time"])]
            sub_out = signal_processor.subtract_stimulus_artifacts_analyseppr(
                result,
                time_vector,
                fs,
                stim_onsets_s=onsets,
                ensemble_traces=step.get("ensemble_traces"),
                upsampling=int(step.get("upsampling", 10)),
                artefact_polarity=step.get("artefact_polarity", "auto"),
                pass2_correction=bool(
                    step.get("pass2_correction", "pass2" in method.lower() or "pass-2" in method.lower())
                ),
            )
            return sub_out["corrected_data"]
        onset = float(step.get("onset_time", 0.0))
        duration = float(step.get("duration_ms", 0.5))
        return signal_processor.blank_artifact(result, time_vector, onset, duration, method=method)

    def _execute_single_step(
        self,
        result: np.ndarray,
        step: Dict[str, Any],
        fs: float,
        time_vector: Optional[np.ndarray],
        trial_index: int,
        units: Optional[str] = None,
    ) -> np.ndarray:
        """Dispatch one pipeline step and return a newly allocated output array (or *result* if no-op)."""
        op_type = step.get("type")
        if op_type == "ljp":
            ljp_val = float(step.get("ljp_mv", step.get("ljp_correction_mv", step.get("offset_mv", 0.0))) or 0.0)
            eff_units = str(step.get("units") or units or "mV")
            return _apply_ljp_offset(result.copy(), ljp_val, eff_units) if abs(ljp_val) > 1e-12 else result
        if op_type == "reference":
            return self._apply_reference_step(result, step, trial_index)
        if op_type == "baseline":
            return self._apply_baseline_step(result, step, time_vector)
        if op_type == "filter":
            return self._apply_filter_step(result, step, fs)
        if op_type == "artifact":
            return self._apply_artifact_step(result, step, fs, time_vector)
        return result

    def process(
        self,
        data: np.ndarray,
        fs: float,
        time_vector: Optional[np.ndarray] = None,
        trial_index: int = 0,
        units: Optional[str] = None,
    ) -> np.ndarray:
        """
        Apply all steps in order to the data without redundant per-step rollback copies.

        Args:
            data: Input signal array
            fs: Sampling rate in Hz
            time_vector: Optional time vector (required for region-based baseline)
            trial_index: Optional 0-based sweep index for paired reference subtraction
            units: Optional physical channel units (e.g. ``"mV"``, ``"pA"``) for unit-gated steps

        Returns:
            Processed data array (always a distinct array from *data*)
        """
        if data is None or len(data) == 0:
            return data

        self.last_warnings = []
        if not self._steps:
            return data.copy()

        result = data
        for step in self._steps:
            pre_step = result
            try:
                candidate = self._execute_single_step(result, step, fs, time_vector, trial_index, units=units)
                if candidate is not None and not np.all(np.isfinite(candidate)):
                    msg = f"Preprocessing step '{step.get('type')}/{step.get('method')}' produced NaN/Inf - reverted"
                    log.warning(msg)
                    self.last_warnings.append(msg)
                    result = pre_step
                else:
                    result = candidate
            except Exception as e:  # noqa: BLE001
                msg = f"Preprocessing step '{step.get('type')}/{step.get('method')}' failed ({e}) - skipped"
                log.warning(msg)
                self.last_warnings.append(msg)
                result = pre_step

        return result.copy() if result is data else result


# ---------------------------------------------------------------------------
# Immutable Trace Correction Pipeline
# ---------------------------------------------------------------------------


def _apply_ljp_offset(result: np.ndarray, ljp_mv: float, units: str) -> np.ndarray:
    """Step A: unit-aware liquid junction potential subtraction (strictly voltage channels only)."""
    u_norm = str(units or "mV").strip().lower().replace(" ", "").replace("\u00b5", "u").replace("\u03bc", "u")
    if u_norm in ("mv", "millivolt", "millivolts"):
        log.debug("apply_trace_corrections: Step A - LJP %.4f mV subtracted.", ljp_mv)
        return result - float(ljp_mv)
    if u_norm in ("v", "volt", "volts"):
        return result - float(ljp_mv) * 1e-3
    if u_norm in ("uv", "microvolt", "microvolts"):
        return result - float(ljp_mv) * 1000.0
    if u_norm in ("nv", "nanovolt", "nanovolts"):
        return result - float(ljp_mv) * 1e6
    log.warning("apply_trace_corrections: skipping LJP subtraction on non-voltage trace (%s).", units)
    return result


def _apply_pn_subtraction(
    result: np.ndarray,
    pn_traces,
    pn_scale: float,
    time: Optional[np.ndarray] = None,
    pn_baseline_window_s: Optional[tuple] = None,
) -> np.ndarray:
    """Step B: P/N leak subtraction helper (Armstrong & Bezanilla, 1977)."""
    pn_arr = np.asarray(pn_traces, dtype=float)
    if pn_arr.ndim == 1:
        pn_arr = pn_arr[np.newaxis, :]
    if pn_arr.shape[1] == result.shape[0]:
        pn_mean = pn_arr.mean(axis=0)
        if pn_baseline_window_s is not None and time is not None and time.size == result.shape[0]:
            b0, b1 = float(pn_baseline_window_s[0]), float(pn_baseline_window_s[1])
            b_mask = (time >= b0) & (time < b1)
            if np.any(b_mask):
                hold_test = float(np.mean(result[b_mask]))
                hold_pn = float(np.mean(pn_mean[b_mask]))
                result = (result - hold_test) - (pn_mean - hold_pn) * float(pn_scale) + hold_test
                log.debug(
                    "apply_trace_corrections: Step B - holding-zeroed P/N leak subtracted (%d sweeps, scale=%.3f).",
                    pn_arr.shape[0],
                    pn_scale,
                )
                return result
        result = result - pn_mean * float(pn_scale)
        log.debug(
            "apply_trace_corrections: Step B - P/N leak subtracted (%d sweeps, scale=%.3f).",
            pn_arr.shape[0],
            pn_scale,
        )
    else:
        log.warning(
            "apply_trace_corrections: Step B skipped - pn_traces length %d != data length %d.",
            pn_arr.shape[1],
            result.shape[0],
        )
    return result


def _apply_noise_floor_zeroing(result: np.ndarray, time: np.ndarray, pre_event_window_s: tuple) -> np.ndarray:
    """Step C: scalar pre-event noise-floor zeroing helper."""
    t0, t1 = float(pre_event_window_s[0]), float(pre_event_window_s[1])
    mask = (time >= t0) & (time < t1)
    if np.any(mask):
        floor_offset = float(np.median(result[mask]))
        result = result - floor_offset
        log.debug(
            "apply_trace_corrections: Step C - noise floor zeroed (%.4f mV, window %.3f-%.3f s).",
            floor_offset,
            t0,
            t1,
        )
    else:
        log.warning(
            "apply_trace_corrections: Step C skipped - no samples in window %.3f-%.3f s.",
            t0,
            t1,
        )
    return result


def _apply_step_d_artifact_corrections(
    result: np.ndarray,
    time: np.ndarray,
    fs: float,
    artifact_interp_steps: List[Dict[str, Any]],
) -> np.ndarray:
    """Step D: apply AnalysePPR bi-exponential subtraction and/or linear/hold blanking steps."""
    analyseppr_steps = [
        art for art in artifact_interp_steps if str(art.get("method", "")).strip().lower().startswith("analyseppr")
    ]
    legacy_steps = [
        art for art in artifact_interp_steps if not str(art.get("method", "")).strip().lower().startswith("analyseppr")
    ]
    if analyseppr_steps:
        ap_onsets: List[float] = []
        for art in analyseppr_steps:
            if art.get("stim_onsets_s") is not None:
                ap_onsets.extend(float(v) for v in art["stim_onsets_s"])
            elif "onset_time" in art:
                ap_onsets.append(float(art["onset_time"]))
        first_ap = analyseppr_steps[0]
        m_low = str(first_ap.get("method", "")).strip().lower()
        sub_out = signal_processor.subtract_stimulus_artifacts_analyseppr(
            result,
            time,
            fs,
            stim_onsets_s=ap_onsets if ap_onsets else None,
            ensemble_traces=first_ap.get("ensemble_traces"),
            upsampling=int(first_ap.get("upsampling", 10)),
            artefact_polarity=first_ap.get("artefact_polarity", "auto"),
            pass2_correction=bool(first_ap.get("pass2_correction", "pass2" in m_low or "pass-2" in m_low)),
        )
        result = sub_out["corrected_data"]
    for art in legacy_steps:
        onset = float(art.get("onset_time", 0.0))
        duration_ms = float(art.get("duration_ms", 0.5))
        method = str(art.get("method", "linear"))
        result = signal_processor.blank_artifact(result, time, onset, duration_ms, method=method)
    return result


def apply_trace_corrections(
    data: np.ndarray,
    time: np.ndarray,
    fs: float,
    *,
    ljp_mv: float = 0.0,
    units: str = "mV",
    pn_traces: Optional[np.ndarray] = None,
    pn_scale: float = 1.0,
    pn_baseline_window_s: Optional[tuple] = None,
    pre_event_window_s: Optional[tuple] = None,
    artifact_interp_steps: Optional[List[Dict[str, Any]]] = None,
    filter_steps: Optional[List[Dict[str, Any]]] = None,
) -> np.ndarray:
    """Apply the immutable five-step trace correction in a guaranteed order.

    Regardless of the order the user toggles settings in the GUI, **this
    function must be used as the single entry point for all backend
    corrections** so that the execution order is always:

    Step A - LJP Voltage Offset
        ``V_true = V_recorded - ljp_mv``

    Step B - P/N Leak Subtraction
        If *pn_traces* is supplied, compute the per-sample mean across the
        sub-threshold repetitions, scale by *pn_scale*, and subtract from the
        corrected trace.  This removes capacitive transients and steady-state
        leak currents without affecting the signal of interest.

    Step C - Scalar Noise-Floor Zeroing
        Subtract the median of the user-specified pre-event window
        ``pre_event_window_s = (t_start, t_end)``.  Because the LJP and
        P/N corrections have already been applied, this median reflects only
        the residual noise floor, not a physiological offset.

    Step D - Pre-filter Artifact Interpolation
        Linearly interpolate across each stimulus artifact defined in
        *artifact_interp_steps*.  Running this **after** A-C and **before**
        filtering prevents Gibbs ringing: the DSP filter operates on an
        already-flat waveform without sharp transient edges.

    Step E - DSP Filtering
        Apply any filters listed in *filter_steps* (same dict schema as
        ``SignalProcessingPipeline``: ``{'type': 'filter', 'method': 'lowpass',
        'cutoff': 1000, 'order': 5}``).  Running filters **after** A-D
        prevents edge artefacts from the transient subtraction from being
        smeared across the waveform.

    Args:
        data:                Raw (uncorrected) signal array.
        time:                Time vector aligned with *data* (seconds).
        fs:                  Sampling rate in Hz.
        ljp_mv:              Liquid Junction Potential in mV.  Step A only
                             runs when ``ljp_mv != 0.0``.
        pn_traces:           2-D array of shape ``(n_sweeps, n_samples)``
                             containing the sub-threshold P/N sweeps.  Step B
                             is skipped when *pn_traces* is ``None``.
        pn_scale:            Scalar factor applied to the averaged P/N
                             template before subtraction (default 1.0).
        pre_event_window_s:  ``(t_start, t_end)`` tuple in seconds.  Step C
                             is skipped when this is ``None``.
        artifact_interp_steps: List of artifact dicts with keys
                             ``onset_time`` (s) and ``duration_ms`` (ms).
                             Each defines a stimulus artifact to linearly
                             interpolate.  Step D is skipped when ``None``.
        filter_steps:        List of filter dicts consumed by
                             ``SignalProcessingPipeline.process()``.  Step E
                             is skipped when the list is empty or ``None``.

    Returns:
        Corrected signal array (always a copy - the input is never mutated).
    """
    if data is None or data.size == 0:
        return data

    result: np.ndarray = data.copy()

    # ------------------------------------------------------------------
    # Step A - Liquid Junction Potential subtraction (voltage channels only)
    # ------------------------------------------------------------------
    if ljp_mv != 0.0:
        result = _apply_ljp_offset(result, ljp_mv, units)

    # ------------------------------------------------------------------
    # Step B - P/N Leak Subtraction
    # ------------------------------------------------------------------
    if pn_traces is not None:
        result = _apply_pn_subtraction(
            result, pn_traces, pn_scale, time=time, pn_baseline_window_s=pn_baseline_window_s
        )

    # ------------------------------------------------------------------
    # Step C - Pre-event Scalar Zeroing (median of pre-event window)
    # ------------------------------------------------------------------
    if pre_event_window_s is not None and time is not None and time.size == result.size:
        result = _apply_noise_floor_zeroing(result, time, pre_event_window_s)

    # ------------------------------------------------------------------
    # Step D - Pre-filter Artifact Interpolation
    # Linear interpolation across stimulus artifacts must occur AFTER
    # baseline zeroing (Step C) and BEFORE filtering (Step E).  This
    # ordering prevents Gibbs ringing: the filter operates on an already
    # flat waveform without the sharp transient edges of the artifact.
    # ------------------------------------------------------------------
    if artifact_interp_steps and time is not None:
        result = _apply_step_d_artifact_corrections(result, time, fs, artifact_interp_steps)
        log.debug(
            "apply_trace_corrections: Step D - %d artifact interpolation step(s) applied.",
            len(artifact_interp_steps),
        )
    elif artifact_interp_steps:
        log.warning("apply_trace_corrections: Step D skipped - no time vector provided.")

    # ------------------------------------------------------------------
    # Step E - Signal Filtering
    # ------------------------------------------------------------------
    if filter_steps:
        pipeline = SignalProcessingPipeline()
        pipeline.set_steps(filter_steps)
        result = pipeline.process(result, fs, time_vector=time)
        log.debug("apply_trace_corrections: Step E - %d filter step(s) applied.", len(filter_steps))

    return result
