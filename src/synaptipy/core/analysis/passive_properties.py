# src/synaptipy/core/analysis/passive_properties.py
# -*- coding: utf-8 -*-
"""
Core Protocol Module 1: Passive Membrane Properties.

Consolidates: Resting Membrane Potential (RMP), Input Resistance (Rin),
Membrane Time Constant (Tau), Sag Ratio, I-V Curve, and Capacitance analysis.

All registry wrapper functions return the standard namespaced schema::

    {
        "module_used": "passive_properties",
        "metrics": { ... flat result keys ... }
    }

References
----------
- Rall, W. (1969). Biophys. J., 9(12), 1483-1508. doi:10.1016/S0006-3495(69)86467-2
- Neher, E., & Sakmann, B. (1976). Nature, 260(5554), 799-802. doi:10.1038/260799a0
- Hamill, O. P., Marty, A., Neher, E., Sakmann, B., & Sigworth, F. J. (1981).
  Pflugers Arch., 391(2), 85-100. doi:10.1007/BF00656997
- Lindau, M., & Neher, E. (1988). Pflugers Arch., 411(2), 137-146. doi:10.1007/BF00582306
- Spruston, N., & Johnston, D. (1992). J. Neurophysiol., 67(3), 508-529.
  doi:10.1152/jn.1992.67.3.508
- Marty, A., & Neher, E. (1995). In Single-Channel Recording (2nd ed., pp. 31-52).
  Springer. doi:10.1007/978-1-4419-1229-9_2
- Robinson, R. B., & Siegelbaum, S. A. (2003). Annu. Rev. Physiol., 65, 453-480.
  doi:10.1146/annurev.physiol.65.092101.142734
- Golowasch, J., Thomas, G., Taylor, A. L., et al. (2009). J. Neurophysiol.,
  102(4), 2161-2175. doi:10.1152/jn.00160.2009
- Taylor, A. L. (2012). J. Comput. Neurosci., 32(1), 167-175.
  doi:10.1007/s10827-011-0346-8
"""

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import quantities as pq
from scipy.optimize import curve_fit
from scipy.stats import linregress

from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.results import RinResult, RmpResult

log = logging.getLogger(__name__)

_CC_UNITS: Tuple[str, ...] = (
    "mV",
    "V",
    "uV",
    "\u00b5V",
    "\u03bcV",
    "nV",
    "millivolt",
    "millivolts",
    "volt",
    "volts",
    "microvolt",
    "microvolts",
    "nanovolt",
    "nanovolts",
)

_VC_UNITS: Tuple[str, ...] = (
    "pA",
    "nA",
    "uA",
    "\u00b5A",
    "\u03bcA",
    "mA",
    "A",
    "picoampere",
    "picoamperes",
    "nanoampere",
    "nanoamperes",
    "microampere",
    "microamperes",
    "milliampere",
    "milliamperes",
    "amp",
    "amps",
    "ampere",
    "amperes",
)

_CLAMP_UNITS: Tuple[str, ...] = _CC_UNITS + _VC_UNITS


def _normalize_unit_token(units: Optional[str]) -> str:
    """Return lowercase ASCII-normalized unit token (mapping micro symbols to 'u')."""
    return str(units or "").strip().lower().replace(" ", "").replace("\u00b5", "u").replace("\u03bc", "u")


def _is_voltage_unit(units: Optional[str]) -> bool:
    """Return True if *units* represents an electrical voltage channel."""
    u_norm = _normalize_unit_token(units)
    return u_norm in (
        "mv",
        "millivolt",
        "millivolts",
        "v",
        "volt",
        "volts",
        "uv",
        "microvolt",
        "microvolts",
        "nv",
        "nanovolt",
        "nanovolts",
    )


def _is_current_unit(units: Optional[str]) -> bool:
    """Return True if *units* represents an electrical current channel."""
    u_norm = _normalize_unit_token(units)
    return u_norm in (
        "pa",
        "picoampere",
        "picoamperes",
        "na",
        "nanoampere",
        "nanoamperes",
        "ua",
        "microampere",
        "microamperes",
        "ma",
        "milliampere",
        "milliamperes",
        "a",
        "amp",
        "amps",
        "ampere",
        "amperes",
    )


def _voltage_scale_to_mv(units: Optional[str]) -> float:
    """Return multiplicative factor converting *units* into mV (1.0 when unspecified or already mV)."""
    u_norm = _normalize_unit_token(units)
    # Explicit physical conversions: 1 V = 1000 mV; 1 uV = 1e-3 mV; 1 nV = 1e-6 mV
    scales = {
        "v": 1000.0,
        "volt": 1000.0,
        "volts": 1000.0,
        "uv": 1e-3,
        "microvolt": 1e-3,
        "microvolts": 1e-3,
        "nv": 1e-6,
        "nanovolt": 1e-6,
        "nanovolts": 1e-6,
    }
    return scales.get(u_norm, 1.0)


def _current_scale_to_pa(units: Optional[str]) -> float:
    """Return multiplicative factor converting *units* into pA (1.0 when unspecified or already pA)."""
    u_norm = _normalize_unit_token(units)
    # Explicit physical conversions: 1 nA = 1e3 pA; 1 uA = 1e6 pA; 1 mA = 1e9 pA; 1 A = 1e12 pA
    scales = {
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
    return scales.get(u_norm, 1.0)


def _resolve_effective_ljp_mv(kwargs: Dict[str, Any]) -> Tuple[float, bool]:
    """Resolve effective LJP (mV) from explicit wrapper parameter or session fallback, plus upstream guard."""
    raw_ljp = kwargs.get("ljp_correction_mv")
    if raw_ljp is not None and abs(float(raw_ljp)) > 1e-12:
        ljp_mv = float(raw_ljp)
    else:
        ljp_mv = float(kwargs.get("_session_ljp_mv", 0.0) or 0.0) if "ljp_correction_mv" not in kwargs else 0.0
    return ljp_mv, bool(kwargs.get("_ljp_already_applied", False))


def _extract_pulse_from_command_array(
    cmd_trace: np.ndarray,
    time: np.ndarray,
    cmd_units: Optional[str],
    is_voltage_clamp: bool,
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """Detect step (start_s, end_s, scaled_delta) from a 1-D DAC command waveform."""
    if len(cmd_trace) != len(time) or len(time) < 8:
        return None, None, None
    cmd_arr = np.asarray(cmd_trace, dtype=np.float64)
    head_n = max(2, min(len(cmd_arr) // 10, 200))
    hold_raw = float(np.median(cmd_arr[:head_n]))
    dev = cmd_arr - hold_raw
    peak_abs = float(np.max(np.abs(dev)))
    if peak_abs <= 1e-9:
        return None, None, None
    active_idx = np.flatnonzero(np.abs(dev) >= 0.5 * peak_abs)
    if active_idx.size < 2:
        return None, None, None
    s0 = float(time[int(active_idx[0])])
    s1 = float(time[int(active_idx[-1])])
    if s1 <= s0:
        return None, None, None
    raw_delta = float(np.median(cmd_arr[active_idx]) - hold_raw)
    scale = _voltage_scale_to_mv(cmd_units) if is_voltage_clamp else _current_scale_to_pa(cmd_units)
    return s0, s1, raw_delta * scale


def _extract_pulse_from_abf_epochs(
    time: np.ndarray,
    kwargs: Dict[str, Any],
    trial_idx: int = 0,
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """Fallback step (start_s, end_s, raw_delta) from ABF EpochSections metadata."""
    epochs = kwargs.get("_abf_epochs")
    if not isinstance(epochs, (list, tuple)) or not epochs or len(time) < 8:
        return None, None, None
    hold = float(kwargs.get("_abf_holding_level", 0.0) or 0.0)
    cursor = max(0, min(int(kwargs.get("_abf_pre_epoch_samples", 0) or 0), len(time) - 1))
    best: Tuple[Optional[float], Optional[float], Optional[float]] = (None, None, None)
    best_abs = 0.0
    for ep in epochs:
        if not isinstance(ep, dict) or int(ep.get("nEpochType", 0)) == 0:
            continue
        dur = int(ep.get("lEpochInitDuration", 0)) + int(ep.get("lEpochDurationInc", 0)) * trial_idx
        if dur <= 0:
            continue
        level = float(ep.get("fEpochInitLevel", 0.0)) + float(ep.get("fEpochLevelInc", 0.0)) * trial_idx
        end_i = min(cursor + dur, len(time) - 1)
        delta = level - hold
        if int(ep.get("nEpochType", 0)) == 1 and end_i > cursor and abs(delta) > max(best_abs, 1e-9):
            best_abs = abs(delta)
            best = (float(time[cursor]), float(time[end_i]), delta)
        cursor = min(cursor + dur, len(time) - 1)
        if cursor >= len(time) - 1:
            break
    return best


def _detect_command_or_epoch_pulse(
    time: np.ndarray,
    kwargs: Dict[str, Any],
    is_voltage_clamp: bool = False,
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """Resolve hardware step (start_s, end_s, scaled_delta) from DAC command trace or ABF epochs."""
    cmd_trace = kwargs.get("command_data")
    if cmd_trace is None:
        cmd_trials = kwargs.get("_command_trials")
        if isinstance(cmd_trials, (list, tuple)) and len(cmd_trials) > 0:
            cmd_trace = cmd_trials[0]
    cmd_u = kwargs.get("command_units") or kwargs.get("_command_units")
    if cmd_trace is not None:
        s0, s1, delta = _extract_pulse_from_command_array(np.asarray(cmd_trace), time, cmd_u, is_voltage_clamp)
        if s0 is not None and s1 is not None:
            return s0, s1, delta
    return _extract_pulse_from_abf_epochs(time, kwargs)


def _detect_signal_step_bounds(
    probe_src: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    is_negative_step: bool,
) -> Optional[Tuple[float, float]]:
    """Detect rectangular/RC step (start_s, end_s) using edge-padded boxcar smoothing (zero edge-padding bias)."""
    if len(probe_src) < 16 or len(probe_src) != len(time) or sampling_rate <= 0:
        return None
    window_size = max(3, int(0.005 * sampling_rate))
    if window_size % 2 == 0:
        window_size += 1
    if len(probe_src) <= window_size + 4:
        return None
    pad_half = window_size // 2
    padded = np.pad(np.asarray(probe_src, dtype=np.float64), (pad_half, pad_half), mode="edge")
    kernel = np.ones(window_size, dtype=np.float64) / float(window_size)
    smoothed = np.convolve(padded, kernel, mode="valid")
    dv = np.diff(smoothed)
    min_step_samples = max(4, int(0.02 * sampling_rate))
    if len(dv) <= min_step_samples + 2:
        return None

    if is_negative_step:
        start_idx = int(np.argmin(dv[:-min_step_samples]))
        end_idx = start_idx + min_step_samples + int(np.argmax(dv[start_idx + min_step_samples :]))
    else:
        start_idx = int(np.argmax(dv[:-min_step_samples]))
        end_idx = start_idx + min_step_samples + int(np.argmin(dv[start_idx + min_step_samples :]))

    s0, s1 = float(time[start_idx]), float(time[min(end_idx, len(time) - 1)])
    if (s1 - s0) < 0.02 or start_idx < 2:
        return None
    pre_seg = smoothed[: max(2, start_idx - pad_half)]
    mid_seg = smoothed[start_idx + pad_half : max(start_idx + pad_half + 2, end_idx - pad_half)]
    if pre_seg.size == 0 or mid_seg.size == 0:
        return None
    signed_shift = (float(np.mean(mid_seg)) - float(np.mean(pre_seg))) * (-1.0 if is_negative_step else 1.0)
    noise_floor = max(1.5 * float(np.std(pre_seg)), 1e-6)
    if signed_shift <= noise_floor:
        return None
    return s0, s1


# ---------------------------------------------------------------------------
# LJP correction helper (shared across analysis wrappers)
# ---------------------------------------------------------------------------


def ljp_offset_in_units(ljp_mv: float, units: str = "mV") -> float:
    """Return the signed LJP shift expressed in *units* (0.0 for current traces)."""
    if ljp_mv == 0.0:
        return 0.0
    u_norm = str(units or "mV").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")
    if _is_current_unit(u_norm):
        return 0.0
    if u_norm in ("v", "volt", "volts"):
        return float(ljp_mv) * 1e-3
    if u_norm in ("uv", "microvolt", "microvolts"):
        return float(ljp_mv) * 1000.0
    return float(ljp_mv)


def apply_ljp_correction(
    voltage: np.ndarray,
    ljp_mv: float,
    units: str = "mV",
    *,
    already_corrected: bool = False,
) -> np.ndarray:
    """Return a copy of *voltage* with the Liquid Junction Potential subtracted.

    $V_{true} = V_{recorded} - LJP$

    When ``ljp_mv`` is 0.0 (or ``already_corrected=True``, indicating upstream
    preprocessing already applied LJP subtraction) the original array is returned
    unchanged to prevent silent double-subtraction.
    """
    if ljp_mv == 0.0:
        return voltage
    if already_corrected:
        log.warning(
            "apply_ljp_correction: trace already underwent upstream LJP subtraction; skipping duplicate %.3f mV shift.",
            ljp_mv,
        )
        return voltage
    from synaptipy.core.processing_pipeline import _apply_ljp_offset

    return _apply_ljp_offset(voltage, ljp_mv, units)


def _detect_ensemble_command_epoch(
    scaled_cmds: Sequence[np.ndarray],
    ref_t: np.ndarray,
) -> Optional[Tuple[float, float]]:
    """Detect active pulse epoch ``(start_s, end_s)`` across equal-length DAC command sweeps."""
    n_ref = len(ref_t)
    if n_ref < 4 or not all(len(c) == n_ref for c in scaled_cmds):
        return None
    head_n = max(2, min(n_ref // 10, 200))
    cmd_mat = np.vstack(scaled_cmds)
    holds = np.median(cmd_mat[:, :head_n], axis=1, keepdims=True)
    max_dev = np.max(np.abs(cmd_mat - holds), axis=0)
    peak_dev = float(np.max(max_dev))
    if peak_dev <= 1e-6:
        return None
    active_idx = np.flatnonzero(max_dev >= (0.5 * peak_dev))
    if active_idx.size < 2:
        return None
    s0, s1 = float(ref_t[int(active_idx[0])]), float(ref_t[int(active_idx[-1])])
    return (s0, s1) if s1 > s0 else None


def _resolve_command_baseline_mask(
    t_arr: np.ndarray,
    baseline_window: Optional[Tuple[float, float]],
    detected_epoch: Optional[Tuple[float, float]],
) -> np.ndarray:
    """Build boolean mask for measuring pre-step holding current on a DAC command sweep."""
    if baseline_window is not None and baseline_window[1] > baseline_window[0]:
        b_hi = min(baseline_window[1], detected_epoch[0]) if detected_epoch is not None else baseline_window[1]
        if b_hi > baseline_window[0]:
            mask = (t_arr >= baseline_window[0]) & (t_arr < b_hi)
            if np.any(mask):
                return mask
        if detected_epoch is not None and detected_epoch[0] > float(t_arr[0]):
            mask = t_arr < detected_epoch[0]
            if np.any(mask):
                return mask
        return (t_arr >= baseline_window[0]) & (t_arr < baseline_window[1])
    if detected_epoch is not None and detected_epoch[0] > float(t_arr[0]):
        return t_arr < detected_epoch[0]
    b_mask = np.zeros(len(t_arr), dtype=bool)
    b_mask[: max(2, len(t_arr) // 10)] = True
    return b_mask


def _resolve_command_step_mask(
    cmd_pa: np.ndarray,
    t_arr: np.ndarray,
    hold_pa: float,
    response_window: Optional[Tuple[float, float]],
    detected_epoch: Optional[Tuple[float, float]],
) -> np.ndarray:
    """Build boolean mask for measuring active step level on a DAC command sweep."""
    if response_window is not None and response_window[1] > response_window[0]:
        if detected_epoch is None:
            return (t_arr >= response_window[0]) & (t_arr <= response_window[1])
        ov_lo = max(response_window[0], detected_epoch[0])
        ov_hi = min(response_window[1], detected_epoch[1])
        resp_span = response_window[1] - response_window[0]
        if ov_hi > ov_lo and (ov_hi - ov_lo) >= 0.5 * resp_span:
            ov_mask = (t_arr >= ov_lo) & (t_arr <= ov_hi)
            if int(np.count_nonzero(ov_mask)) >= 2:
                return ov_mask
        return (t_arr >= detected_epoch[0]) & (t_arr <= detected_epoch[1])
    if detected_epoch is not None:
        return (t_arr >= detected_epoch[0]) & (t_arr <= detected_epoch[1])
    dev_idx = int(np.argmax(np.abs(cmd_pa - hold_pa)))
    lo_i = max(0, dev_idx - max(1, len(t_arr) // 20))
    hi_i = min(len(t_arr), dev_idx + max(2, len(t_arr) // 20))
    r_mask = np.zeros(len(t_arr), dtype=bool)
    r_mask[lo_i:hi_i] = True
    return r_mask


def extract_command_step_currents_pa(
    command_trials: Optional[Sequence[np.ndarray]],
    time_list: Sequence[np.ndarray],
    command_units: Optional[str] = None,
    *,
    baseline_window: Optional[Tuple[float, float]] = None,
    response_window: Optional[Tuple[float, float]] = None,
) -> Tuple[Optional[List[float]], Optional[Tuple[float, float]]]:
    """Extract per-sweep injected current steps (pA) and active pulse epoch (s) from recorded DAC command traces."""
    if not command_trials or len(command_trials) != len(time_list):
        return None, None
    eff_units = command_units or "pA"
    if not _is_current_unit(eff_units):
        return None, None
    scale = _current_scale_to_pa(eff_units)

    scaled_cmds: List[np.ndarray] = []
    for cmd, t_vec in zip(command_trials, time_list):
        if cmd is None or t_vec is None or len(cmd) < 4 or len(cmd) != len(t_vec):
            return None, None
        scaled_cmds.append(np.asarray(cmd, dtype=np.float64) * scale)

    ref_t = np.asarray(time_list[0], dtype=np.float64)
    detected_epoch = _detect_ensemble_command_epoch(scaled_cmds, ref_t)

    steps_pa: List[float] = []
    for cmd_pa, t_vec in zip(scaled_cmds, time_list):
        t_arr = np.asarray(t_vec, dtype=np.float64)
        b_mask = _resolve_command_baseline_mask(t_arr, baseline_window, detected_epoch)
        hold_pa = float(np.median(cmd_pa[b_mask])) if np.any(b_mask) else float(cmd_pa[0])
        r_mask = _resolve_command_step_mask(cmd_pa, t_arr, hold_pa, response_window, detected_epoch)
        step_val = float(np.median(cmd_pa[r_mask])) if np.any(r_mask) else float(cmd_pa[int(np.argmax(np.abs(cmd_pa)))])
        steps_pa.append(round(step_val - hold_pa, 6))

    if max((abs(x) for x in steps_pa), default=0.0) <= 1e-6 and len(set(steps_pa)) <= 1:
        return None, None
    return steps_pa, detected_epoch


def _extract_epoch_step_currents_pa(
    time_list: Sequence[np.ndarray],
    kwargs: Dict[str, Any],
) -> Tuple[Optional[List[float]], Optional[Tuple[float, float]]]:
    """Fallback per-sweep step currents (pA) and pulse epoch (s) from ABF EpochSections metadata."""
    epochs = kwargs.get("_abf_epochs")
    if not isinstance(epochs, (list, tuple)) or not epochs or not time_list:
        return None, None
    ref_t = np.asarray(time_list[0], dtype=np.float64)
    if len(ref_t) < 8:
        return None, None
    hold = float(kwargs.get("_abf_holding_level", 0.0) or 0.0)
    cursor = max(0, min(int(kwargs.get("_abf_pre_epoch_samples", 0) or 0), len(ref_t) - 1))
    num_sweeps = len(time_list)
    scale = _current_scale_to_pa(kwargs.get("_command_units") or "pA")

    best_steps: Optional[List[float]] = None
    best_epoch: Optional[Tuple[float, float]] = None
    best_span = 0.0
    for ep in epochs:
        if not isinstance(ep, dict) or int(ep.get("nEpochType", 0)) == 0:
            continue
        dur0 = int(ep.get("lEpochInitDuration", 0))
        if dur0 <= 0:
            continue
        end_i = min(cursor + dur0, len(ref_t) - 1)
        if int(ep.get("nEpochType", 0)) == 1 and end_i > cursor:
            init_lvl = float(ep.get("fEpochInitLevel", 0.0))
            inc_lvl = float(ep.get("fEpochLevelInc", 0.0))
            cand = [round((init_lvl + idx * inc_lvl - hold) * scale, 6) for idx in range(num_sweeps)]
            max_abs = max((abs(v) for v in cand), default=0.0)
            if max_abs > max(best_span, 1e-6):
                best_span = max_abs
                best_steps = cand
                best_epoch = (float(ref_t[cursor]), float(ref_t[end_i]))
        cursor = min(cursor + dur0, len(ref_t) - 1)
        if cursor >= len(ref_t) - 1:
            break
    return best_steps, best_epoch


# ---------------------------------------------------------------------------
# Helpers / internal constants
# ---------------------------------------------------------------------------


def _sag_nan_payload() -> Dict[str, float]:
    """Return sag fields as NaN when windows yield no samples (invalid user times)."""
    nan = float(np.nan)
    return {
        "sag_ratio": nan,
        "sag_percentage": nan,
        "v_peak": nan,
        "v_ss": nan,
        "v_baseline": nan,
        "rebound_depolarization": nan,
    }


def _exp_growth(t, V_ss, V_0, tau):
    """Mono-exponential growth/decay function for fitting."""
    return V_ss + (V_0 - V_ss) * np.exp(-t / tau)


def _bi_exp_growth(t, V_ss, A_fast, tau_fast, A_slow, tau_slow):
    """Bi-exponential growth/decay function."""
    return V_ss + A_fast * np.exp(-t / tau_fast) + A_slow * np.exp(-t / tau_slow)


# ---------------------------------------------------------------------------
# RMP
# ---------------------------------------------------------------------------


def calculate_rmp(data: np.ndarray, time: np.ndarray, baseline_window: Tuple[float, float]) -> RmpResult:  # noqa: C901
    """
    Calculate the Resting Membrane Potential (RMP) from a defined baseline window.

    Algorithm
    ---------
    1. Extract the voltage samples whose timestamps fall within
       ``baseline_window``.
    2. **RMP** = :func:`numpy.mean` of those samples (mV).
    3. **Drift estimate**: a uniform moving-average kernel of ~50 ms is applied
       to suppress high-frequency noise, then :func:`numpy.polyfit` (degree 1)
       fits a line to the smoothed segment.  The slope is the drift rate
       (mV s⁻¹).  The kernel width is capped at one-third of the baseline
       length to avoid boundary artefacts on short protocols.

    Parameters
    ----------
    data : np.ndarray
        1-D voltage array (mV).
    time : np.ndarray
        1-D time array aligned with *data* (s).
    baseline_window : tuple of float
        ``(start_time, end_time)`` defining the pre-stimulus baseline period
        (s).  Must satisfy ``start_time < end_time``.

    Returns
    -------
    RmpResult
        Attributes populated on success:

        * ``value`` (float) – mean baseline voltage (mV).
        * ``std_dev`` (float) – standard deviation of baseline (mV).
        * ``drift`` (float or None) – linear drift rate of the smoothed
          baseline (mV s⁻¹); ``None`` when estimation fails.
        * ``duration`` (float) – window duration (s).
        * ``unit`` (str) – always ``'mV'``.
        * ``is_valid`` (bool) – ``False`` when the window contains no
          samples or the data array is malformed.
    """
    if not isinstance(data, np.ndarray) or data.ndim != 1 or data.size == 0:
        log.warning("calculate_rmp: Invalid data array provided.")
        return RmpResult(value=None, unit="mV", is_valid=False, error_message="Invalid data array")
    if not isinstance(time, np.ndarray) or time.shape != data.shape:
        log.warning("calculate_rmp: Time and data array shapes mismatch.")
        return RmpResult(value=None, unit="mV", is_valid=False, error_message="Time and data mismatch")
    if not isinstance(baseline_window, tuple) or len(baseline_window) != 2:
        log.warning("calculate_rmp: baseline_window must be a tuple of (start, end).")
        return RmpResult(value=None, unit="mV", is_valid=False, error_message="Invalid baseline window format")

    start_t, end_t = baseline_window
    if not (isinstance(start_t, (int, float)) and isinstance(end_t, (int, float))):
        log.warning("calculate_rmp: baseline_window times must be numeric.")
        return RmpResult(value=None, unit="mV", is_valid=False, error_message="Non-numeric window times")
    if start_t >= end_t:
        log.warning(f"calculate_rmp: Baseline start time ({start_t}) >= end time ({end_t}).")
        return RmpResult(value=None, unit="mV", is_valid=False, error_message="Start time >= End time")

    try:
        start_idx = np.searchsorted(time, start_t, side="left")
        end_idx = np.searchsorted(time, end_t, side="right")

        if start_idx >= end_idx:
            log.warning(f"calculate_rmp: No data points found in baseline window {baseline_window}s.")
            return RmpResult(value=float(np.nan), unit="mV", is_valid=False, error_message="No data in window")

        baseline_data = data[start_idx:end_idx]
        if baseline_data.size == 0:
            return RmpResult(value=float(np.nan), unit="mV", is_valid=False, error_message="Empty data slice")

        rmp = np.mean(baseline_data)
        std_dev = np.std(baseline_data)
        duration = end_t - start_t

        try:
            window_time = time[start_idx:end_idx] - time[start_idx]
            # Pre-smooth with a ~50 ms uniform moving average before OLS to
            # isolate true biological drift from high-frequency electronic noise.
            # This prevents HF noise from inflating the polyfit slope estimate.
            dt_base = float(window_time[1] - window_time[0]) if len(window_time) > 1 else 1e-4
            smooth_n = max(3, int(round(0.050 / dt_base)))  # ~50 ms in samples
            # Cap at 1/3 of baseline length to prevent boundary artefacts on short protocols
            smooth_n = min(smooth_n, max(3, len(baseline_data) // 3))
            if smooth_n < len(baseline_data):
                kernel = np.ones(smooth_n) / smooth_n
                smoothed = np.convolve(baseline_data, kernel, mode="valid")
                # 'valid' output is shorter; align to centre of the original window
                trim = (len(baseline_data) - len(smoothed)) // 2
                fit_time = window_time[trim : trim + len(smoothed)]
                fit_data = smoothed
            else:
                fit_time = window_time
                fit_data = baseline_data
            # Validate sufficient unique points for linear fit
            if len(fit_time) >= 2 and np.ptp(fit_time) > 1e-9:
                slope, _ = np.polyfit(fit_time, fit_data, 1)
            else:
                slope = None
        except (ValueError, TypeError, np.linalg.LinAlgError):
            slope = None

        log.debug(f"Calculated RMP = {rmp:.3f} over {baseline_data.size} points.")
        return RmpResult(
            value=float(rmp),
            unit="mV",
            std_dev=float(std_dev),
            drift=float(slope) if slope is not None else None,
            duration=duration,
        )
    except IndexError as e:
        log.error(f"calculate_rmp: Indexing error: {e}")
        return RmpResult(value=None, unit="mV", is_valid=False, error_message=str(e))
    except (ValueError, TypeError, RuntimeError) as e:
        log.error(f"Error during RMP calculation: {e}", exc_info=True)
        return RmpResult(value=None, unit="mV", is_valid=False, error_message=str(e))


def calculate_baseline_stats(
    time: np.ndarray, voltage: np.ndarray, start_time: float, end_time: float
) -> Optional[Tuple[float, float]]:
    """Return (mean, std_dev) for a baseline window or None."""
    result = calculate_rmp(voltage, time, (start_time, end_time))
    if result.is_valid and result.value is not None:
        return (result.value, result.std_dev if result.std_dev is not None else 0.0)
    return None


def find_stable_baseline(
    data: np.ndarray,
    sample_rate: float,
    window_duration_s: float = 0.5,
    step_duration_s: float = 0.1,
    t_start: float = 0.0,
) -> Tuple[Optional[float], Optional[float], Optional[Tuple[float, float]]]:
    """Find the most stable (lowest variance) baseline segment by sliding window."""
    if len(data) == 0 or sample_rate <= 0:
        return None, None, None

    n_points = len(data)
    window_samples = max(2, int(window_duration_s * sample_rate))
    step_samples = max(1, int(step_duration_s * sample_rate))

    if window_samples >= n_points:
        segment_data = data
        return (
            float(np.mean(segment_data)),
            float(np.std(segment_data)),
            (float(t_start), float(t_start + n_points / sample_rate)),
        )

    finite_vals = data[np.isfinite(data)]
    if finite_vals.size == 0:
        return None, None, None
    trace_median = float(np.median(finite_vals))

    # First pass: check whether genuine low-noise physiological membrane signal exists
    has_physiological_noise = False
    for i in range(0, n_points - window_samples + 1, step_samples):
        seg = data[i : i + window_samples]
        if np.all(np.isfinite(seg)):
            v = float(np.var(seg))
            if 1e-15 < v <= 4.0:
                has_physiological_noise = True
                break

    min_valid_var = np.inf
    best_valid_idx = None
    min_any_var = np.inf
    best_any_idx = None

    for i in range(0, n_points - window_samples + 1, step_samples):
        segment = data[i : i + window_samples]
        if not np.all(np.isfinite(segment)):
            continue
        variance = float(np.var(segment))
        if variance < min_any_var:
            min_any_var = variance
            best_any_idx = i
        seg_val = float(segment[0])
        is_clipped_rail = variance <= 1e-15 and (
            abs(seg_val) >= 95.0 or (has_physiological_noise and abs(seg_val - trace_median) > 20.0)
        )
        if not is_clipped_rail and variance < min_valid_var:
            min_valid_var = variance
            best_valid_idx = i

    chosen_idx = best_valid_idx if best_valid_idx is not None else best_any_idx
    if chosen_idx is None:
        return None, None, None

    chosen_seg = data[chosen_idx : chosen_idx + window_samples]
    best_mean = float(np.mean(chosen_seg))
    best_sd = float(np.std(chosen_seg))
    start_time = float(t_start + chosen_idx / sample_rate)
    end_time = float(t_start + (chosen_idx + window_samples) / sample_rate)
    return best_mean, best_sd, (start_time, end_time)


# ---------------------------------------------------------------------------
# Input Resistance (Rin) / Conductance
# ---------------------------------------------------------------------------


def calculate_rin(  # noqa: C901
    voltage_trace: np.ndarray,
    time_vector: np.ndarray,
    current_amplitude: float,
    baseline_window: Tuple[float, float],
    response_window: Tuple[float, float],
    parameters: Dict[str, Any] = None,
    rs_artifact_blanking_ms: float = 0.5,
) -> RinResult:
    """
    Calculate Input Resistance (Rin) from a current-clamp voltage deflection.

    Algorithm
    ---------
    Uses Ohm's Law applied to the membrane voltage deflection:

    .. math::

        R_{in} = \\frac{|\\Delta V|}{|\\Delta I|}

    where :math:`\\Delta I` is *current_amplitude* converted from pA to nA
    (:math:`\\Delta I_{nA} = |I_{pA}| / 1000`).

    Three Rin estimates are returned:

    * **Mean Rin** (``value``): :math:`\\Delta V_{mean} / \\Delta I_{nA}`, where
      :math:`\\Delta V_{mean}` is the mean of the full (Rs-blanked) response
      window relative to the baseline mean.
    * **Peak Rin** (``rin_peak_mohm``): :math:`\\Delta V_{peak} / \\Delta I_{nA}`,
      where :math:`\\Delta V_{peak}` is the point of maximum absolute voltage
      deflection.  Most sensitive to Ih sag.
    * **Steady-state Rin** (``rin_steady_state_mohm``):
      :math:`\\Delta V_{ss} / \\Delta I_{nA}`, where :math:`\\Delta V_{ss}` is
      the mean of the **last 20 %** of the (blanked) response window, reflecting
      the true membrane resistance after Ih has settled.

    The first ``rs_artifact_blanking_ms`` ms of the response window are
    excluded from all three estimates to prevent the series-resistance jump
    from contaminating the measurement.

    Parameters
    ----------
    voltage_trace : np.ndarray
        1-D voltage array (mV).
    time_vector : np.ndarray
        1-D time array aligned with *voltage_trace* (s).
    current_amplitude : float
        Amplitude of the injected current step (pA).  Sign is preserved; a
        negative value indicates a hyperpolarising step.
    baseline_window : tuple of float
        ``(start, end)`` of the pre-stimulus baseline period (s).
    response_window : tuple of float
        ``(start, end)`` of the current-step response period (s).
    parameters : dict, optional
        Arbitrary parameter dict stored verbatim in the returned
        :class:`~synaptipy.core.results.RinResult` for provenance tracking.
    rs_artifact_blanking_ms : float, optional
        Duration (ms) to skip at the onset of the response window, excluding
        the fast series-resistance voltage jump from all Rin estimates
        (default 0.5 ms).

    Returns
    -------
    RinResult
        Attributes populated on success:

        * ``value`` (float) – mean Rin (MΩ).
        * ``rin_peak_mohm`` (float) – peak Rin from maximum deflection (MΩ).
        * ``rin_steady_state_mohm`` (float) – steady-state Rin from last 20 %
          of response window (MΩ).
        * ``conductance`` (float) – membrane conductance, 1/Rin (µS).
        * ``voltage_deflection`` (float) – mean ΔV (mV).
        * ``current_injection`` (float) – current step amplitude (pA).
        * ``baseline_voltage`` (float) – mean baseline voltage (mV).
        * ``steady_state_voltage`` (float) – mean steady-state voltage (mV).
        * ``is_valid`` (bool) – ``False`` when either window contains no
          samples or *current_amplitude* is zero.
    """
    try:
        delta_i_pa = float(current_amplitude)
    except (TypeError, ValueError):
        log.warning("Cannot calculate Rin: Invalid current amplitude.")
        return RinResult(
            value=float(np.nan),
            unit="MOhm",
            is_valid=False,
            error_message="Invalid current amplitude",
            parameters=parameters or {},
        )

    # Unit checks using quantities package
    if hasattr(voltage_trace, "units") and hasattr(current_amplitude, "units"):
        try:
            voltage_trace.rescale(pq.V)
            current_amplitude.rescale(pq.A)
        except ValueError as e:
            raise ValueError(
                f"Incompatible units passed: voltage must be in V (e.g. mV) and current in A (e.g. pA) when calculating resistance. Details: {e}"  # noqa: E501
            )

    if delta_i_pa == 0.0:
        log.warning("Cannot calculate Rin: Current amplitude is zero.")
        return RinResult(value=float(np.nan), unit="MOhm", is_valid=False, error_message="Current amplitude is zero")

    try:
        baseline_mask = (time_vector >= baseline_window[0]) & (time_vector < baseline_window[1])

        # Apply Rs artifact blanking: skip the first rs_artifact_blanking_ms of the response window.
        blanking_s = max(0.0, rs_artifact_blanking_ms) / 1000.0
        blanked_response_start = response_window[0] + blanking_s
        if blanked_response_start >= response_window[1]:
            blanked_response_start = response_window[0]
        response_mask = (time_vector >= blanked_response_start) & (time_vector < response_window[1])

        baseline_slice = voltage_trace[baseline_mask]
        response_slice = voltage_trace[response_mask]
        if baseline_slice.size == 0 or response_slice.size == 0:
            return RinResult(
                value=float(np.nan),
                unit="MOhm",
                is_valid=False,
                error_message="No data in windows",
                parameters=parameters or {},
            )

        baseline_voltage = float(np.mean(baseline_slice))

        # --- Mean response (backward-compatible primary value) ---
        response_voltage = float(np.mean(response_slice))
        delta_v = response_voltage - baseline_voltage

        delta_i_nA = abs(delta_i_pa) / 1000.0
        if delta_i_nA == 0.0:
            return RinResult(
                value=float(np.nan),
                unit="MOhm",
                is_valid=False,
                error_message="Current amplitude effectively zero",
                parameters=parameters or {},
            )

        rin = abs(delta_v) / delta_i_nA
        conductance_us = 1.0 / rin if rin != 0 else 0.0

        # --- Peak Rin: maximum absolute voltage deflection (captures Ih sag) ---
        abs_devs = np.abs(response_slice - baseline_voltage)
        peak_voltage = float(response_slice[int(np.argmax(abs_devs))])
        peak_delta_v = peak_voltage - baseline_voltage
        rin_peak = abs(peak_delta_v) / delta_i_nA if delta_i_nA != 0 else float(np.nan)

        # --- Steady-State Rin: mean of the last 20% of the (blanked) response window ---
        ss_start_idx = max(0, int(len(response_slice) * 0.8))
        ss_voltage = float(np.mean(response_slice[ss_start_idx:]))
        ss_delta_v = ss_voltage - baseline_voltage
        rin_ss = abs(ss_delta_v) / delta_i_nA if delta_i_nA != 0 else float(np.nan)

        log.debug(
            "Calculated Rin: dV=%.3f, dI=%.3f, Rin=%.3f, RinPeak=%.3f, RinSS=%.3f",
            delta_v,
            delta_i_pa,
            rin,
            rin_peak,
            rin_ss,
        )
        return RinResult(
            value=rin,
            unit="MOhm",
            conductance=conductance_us,
            voltage_deflection=delta_v,
            current_injection=delta_i_pa,
            baseline_voltage=baseline_voltage,
            steady_state_voltage=ss_voltage,
            rin_peak_mohm=rin_peak,
            rin_steady_state_mohm=rin_ss,
            parameters=parameters or {},
        )
    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.exception(f"Unexpected error during Rin calculation: {e}")
        return RinResult(value=None, unit="MOhm", is_valid=False, error_message=str(e), parameters=parameters or {})


def _fit_vc_transient_decay(
    decay_segment: np.ndarray,
    t_decay: np.ndarray,
    i_peak: float,
    rs_mohm: float,
    cm_charge_pf: float,
) -> tuple:
    """Fit a mono-exponential to the VC transient decay; return (tau_c_ms, cm_fit_pf)."""
    nan = float("nan")
    if len(decay_segment) < 4 or abs(i_peak) < 1e-12:
        return nan, nan

    def _mono_exp(t, A, tau, offset):
        return A * np.exp(-t / tau) + offset

    p0_exp = [float(i_peak), float(np.clip(rs_mohm * cm_charge_pf * 1e-6, 1e-6, 1.0)), 0.0]
    try:
        popt_exp, _ = curve_fit(
            _mono_exp,
            t_decay - t_decay[0],
            decay_segment,
            p0=p0_exp,
            bounds=([-np.inf, 1e-6, -np.inf], [np.inf, 1.0, np.inf]),
            maxfev=2000,
        )
        tau_c_s = float(popt_exp[1])
        rs_ohm = rs_mohm * 1e6
        cm_fit_pf = float(tau_c_s / rs_ohm * 1e12) if rs_ohm > 0 else nan
        return tau_c_s * 1000.0, cm_fit_pf
    except RuntimeError:
        log.debug("_fit_vc_transient_decay: mono-exp fit did not converge.")
        return nan, nan


def calculate_vc_transient_parameters(
    current_trace: np.ndarray,
    time_vector: np.ndarray,
    step_onset_time: float,
    voltage_step_mv: float,
    baseline_window_s: float = 0.005,
    transient_window_ms: float = 20.0,
) -> Dict[str, Any]:
    """Fit the capacitive transient from a VC step to extract Rs and Cm.

    In voltage-clamp, a command voltage step elicits a capacitive transient
    whose peak height and time-integral allow decomposition of series resistance
    (Rs) and whole-cell capacitance (Cm)::

        Rs = delta_V / I_peak
        Cm = Q_transient / delta_V    where Q is charge under the transient
        tau_c = Rs * Cm  (capacitive charging time constant)

    A mono-exponential is also fit to the transient decay to yield ``tau_c``
    and a refined ``Cm_fit`` estimate.

    Parameters
    ----------
    current_trace : np.ndarray
        1-D current array (pA).
    time_vector : np.ndarray
        1-D time array aligned with *current_trace* (seconds).
    step_onset_time : float
        Time of the voltage-clamp step onset (seconds).
    voltage_step_mv : float
        Amplitude of the voltage step (mV). Sign is preserved.
    baseline_window_s : float
        Duration of the pre-step baseline used to compute holding current (s).
    transient_window_ms : float
        Duration of the post-step window searched for the transient peak (ms).

    Returns
    -------
    dict
        Keys: ``rs_mohm``, ``cm_pf``, ``tau_c_ms``, ``cm_fit_pf``,
        ``transient_peak_pa``, ``transient_charge_pa_s``.
        All values are ``float(np.nan)`` when the fit fails.
    """
    nan = float(np.nan)
    result: Dict[str, Any] = {
        "rs_mohm": nan,
        "cm_pf": nan,
        "tau_c_ms": nan,
        "cm_fit_pf": nan,
        "transient_peak_pa": nan,
        "transient_charge_pa_s": nan,
    }

    if voltage_step_mv == 0.0:
        log.warning("calculate_vc_transient_parameters: voltage_step_mv is zero.")
        return result

    try:
        # Pre-step baseline current
        baseline_end = step_onset_time
        baseline_start = max(time_vector[0], baseline_end - baseline_window_s)
        base_mask = (time_vector >= baseline_start) & (time_vector < baseline_end)
        if not np.any(base_mask):
            log.warning("calculate_vc_transient_parameters: no baseline samples found.")
            return result
        i_baseline = float(np.mean(current_trace[base_mask]))

        # Transient window
        trans_end = step_onset_time + transient_window_ms / 1000.0
        trans_mask = (time_vector >= step_onset_time) & (time_vector < trans_end)
        if not np.any(trans_mask):
            log.warning("calculate_vc_transient_parameters: no transient samples found.")
            return result

        i_trans = current_trace[trans_mask] - i_baseline
        t_trans = time_vector[trans_mask] - step_onset_time

        # Peak capacitive current
        if voltage_step_mv > 0:
            peak_idx = int(np.argmax(i_trans))
        else:
            peak_idx = int(np.argmin(i_trans))
        i_peak = float(i_trans[peak_idx])

        if abs(i_peak) < 1e-12:
            log.warning("calculate_vc_transient_parameters: transient peak is negligible.")
            return result

        # Rs: mV/pA = (1e-3 V)/(1e-12 A) = 1e9 Ohm = 1000 MOhm
        rs_mohm = float(abs(voltage_step_mv) / abs(i_peak) * 1e3)

        # Steady-state: mean of the last 20% of the transient window
        n_trans = len(i_trans)
        ss_start = max(0, int(n_trans * 0.8))
        i_ss = float(np.mean(i_trans[ss_start:])) if ss_start < n_trans else float(i_trans[-1])
        delta_i = i_trans - i_ss

        # Charge = integral of purely capacitive transient
        q_total = float(np.trapezoid(delta_i, t_trans))  # pA*s = pC
        cm_charge_pf = float(abs(q_total) / abs(voltage_step_mv) * 1e3) if abs(voltage_step_mv) > 0 else nan

        # Mono-exponential fit to transient decay for tau_c and t=0 filter-compensated Rs
        decay_segment = i_trans[peak_idx:]
        t_decay = t_trans[peak_idx:]
        tau_c_ms, cm_fit_pf = _fit_vc_transient_decay(decay_segment, t_decay, i_peak, rs_mohm, cm_charge_pf)
        rs_extrap_mohm = nan
        cm_extrap_pf = nan
        if np.isfinite(tau_c_ms) and tau_c_ms > 0 and len(t_decay) > 0:
            t_peak_ms = float(t_decay[0]) * 1000.0
            i_t0_est = abs(i_peak) * float(np.exp(min(t_peak_ms / tau_c_ms, 5.0)))
            if i_t0_est > 1e-12:
                rs_extrap_mohm = float(abs(voltage_step_mv) / i_t0_est * 1e3)
                if rs_extrap_mohm > 0:
                    cm_extrap_pf = float((tau_c_ms * 1e-3) / (rs_extrap_mohm * 1e6) * 1e12)

        result.update(
            {
                "rs_mohm": rs_mohm,
                "rs_extrapolated_mohm": rs_extrap_mohm,
                "cm_pf": cm_charge_pf,
                "tau_c_ms": tau_c_ms,
                "cm_fit_pf": cm_fit_pf,
                "cm_fit_extrapolated_pf": cm_extrap_pf,
                "transient_peak_pa": i_peak,
                "transient_charge_pa_s": q_total,
            }
        )
    except (ValueError, TypeError, IndexError, np.linalg.LinAlgError) as e:
        log.warning("calculate_vc_transient_parameters: %s", e)

    return result


def _extrapolate_rs_at_t0(t_art: np.ndarray, v_art: np.ndarray, artifact_window_ms: float) -> float:
    """Fit V(t) = A*exp(-t/tau)+C to the artifact window and return V(0).

    Extrapolates the slow membrane-charging curve back to t=0 to recover the
    instantaneous resistive drop before the RC charging contaminates it.
    Falls back to ``np.mean(v_art)`` when the fit fails.
    """

    def _rc_charge(t: np.ndarray, A: float, tau: float, C: float) -> np.ndarray:
        return A * np.exp(-t / tau) + C

    if len(t_art) < 5:
        return float(np.mean(v_art))

    _v_scale = max(float(np.max(np.abs(v_art))), float(np.ptp(v_art)), 1.0)
    _win_s = max(float(artifact_window_ms / 1000.0), 1e-5)
    try:
        _popt_art, _ = curve_fit(
            _rc_charge,
            t_art,
            v_art,
            p0=[float(v_art[0] - v_art[-1]), _win_s, float(v_art[-1])],
            bounds=(
                [-_v_scale * 50.0, 1e-6, -_v_scale * 50.0],
                [_v_scale * 50.0, max(_win_s * 200.0, 0.5), _v_scale * 50.0],
            ),
            maxfev=3000,
        )
        return float(_rc_charge(0.0, *_popt_art))
    except (RuntimeError, ValueError):
        return float(np.mean(v_art))


def calculate_cc_series_resistance_fast(
    voltage_trace: np.ndarray,
    time_vector: np.ndarray,
    step_onset_time: float,
    current_step_pa: float,
    artifact_window_ms: float = 0.5,
    tau_ms: Optional[float] = None,
    rin_mohm: Optional[float] = None,
) -> Dict[str, Any]:
    """Estimate CC series resistance from the fast voltage artifact and derive Cm.

    In current clamp, the fast resistive drop at step onset reflects the
    series (pipette + access) resistance before the membrane charges::

        Rs = delta_V_fast / I_step   (first ``artifact_window_ms`` after onset)

    When *tau_ms* and *rin_mohm* are supplied, CC membrane capacitance is
    derived as::

        Cm = tau_CC / R_in

    Parameters
    ----------
    voltage_trace : np.ndarray
        1-D voltage array (mV).
    time_vector : np.ndarray
        1-D time array (s).
    step_onset_time : float
        Time of the current step onset (seconds).
    current_step_pa : float
        Amplitude of the injected current step (pA). Must be non-zero.
    artifact_window_ms : float
        Duration of the initial fast artifact window used to measure
        the instantaneous voltage drop (ms, default 0.5).
    tau_ms : float, optional
        Membrane time constant from exponential fit (ms).  Required to
        derive ``cm_derived_pf``.
    rin_mohm : float, optional
        Input resistance (MOhm).  Required to derive ``cm_derived_pf``.

    Returns
    -------
    dict
        Keys: ``rs_cc_mohm``, ``cm_derived_pf``.
        Values are ``float(np.nan)`` when the calculation fails.
    """
    nan = float(np.nan)
    result: Dict[str, Any] = {"rs_cc_mohm": nan, "cm_derived_pf": nan}

    if abs(float(current_step_pa)) < 1e-15:
        log.warning("calculate_cc_series_resistance_fast: current_step_pa is zero.")
        return result

    try:
        # Baseline: mean voltage in the 5 ms before step onset
        pre_duration_s = 0.005
        base_mask = (time_vector >= step_onset_time - pre_duration_s) & (time_vector < step_onset_time)
        if not np.any(base_mask):
            log.warning("calculate_cc_series_resistance_fast: no pre-step baseline samples.")
            return result
        v_baseline = float(np.mean(voltage_trace[base_mask]))

        # Fast artifact window (widen default 0.5 ms window at < 10 kHz so >= 5 samples allow t=0 extrapolation)
        dt_s = float(time_vector[1] - time_vector[0]) if len(time_vector) > 1 else 1e-4
        eff_win_s = float(artifact_window_ms) / 1000.0
        if dt_s > 1.05e-4 and np.isclose(float(artifact_window_ms), 0.5):
            tau_cap_s = (
                0.5 * (float(tau_ms) / 1000.0)
                if (tau_ms is not None and np.isfinite(float(tau_ms)) and float(tau_ms) > 0)
                else 0.005
            )
            eff_win_s = max(eff_win_s, min(6.0 * dt_s, max(eff_win_s, tau_cap_s)))

        art_end = step_onset_time + eff_win_s
        art_mask = (time_vector >= step_onset_time) & (time_vector < art_end)
        if not np.any(art_mask):
            log.warning("calculate_cc_series_resistance_fast: no artifact window samples.")
            return result

        # Estimate the instantaneous resistive drop by fitting a mono-exponential
        # to the slow membrane-charging curve and extrapolating back to t=0.
        t_art = time_vector[art_mask] - step_onset_time  # relative time (s)
        v_art = voltage_trace[art_mask] - v_baseline  # voltage relative to baseline
        delta_v_fast: float = _extrapolate_rs_at_t0(t_art, v_art, eff_win_s * 1000.0)
        log.debug(
            "calculate_cc_series_resistance_fast: delta_V=%.4f mV",
            delta_v_fast,
        )

        # Instantaneous ohmic drop must match step polarity; opposite-polarity residual is noise, not positive Rs.
        if delta_v_fast * float(current_step_pa) <= 0.0:
            rs_cc_mohm = 0.0
        else:
            rs_cc_mohm = float(abs(delta_v_fast) / abs(float(current_step_pa)) * 1e3)

        result["rs_cc_mohm"] = rs_cc_mohm

        # Derive Cm from tau and Rin
        if tau_ms is not None and rin_mohm is not None and rin_mohm > 0:
            tau_s = float(tau_ms) / 1000.0
            rin_ohm = float(rin_mohm) * 1e6
            cm_f = tau_s / rin_ohm
            cm_pf = cm_f * 1e12
            result["cm_derived_pf"] = float(cm_pf)

    except (ValueError, TypeError, IndexError) as e:
        log.warning("calculate_cc_series_resistance_fast: %s", e)

    return result


def calculate_conductance(
    current_trace: np.ndarray,
    time_vector: np.ndarray,
    voltage_step: float,
    baseline_window: Tuple[float, float],
    response_window: Tuple[float, float],
    parameters: Dict[str, Any] = None,
) -> RinResult:
    """Calculate Conductance (G = delta_I / delta_V) from a voltage-clamp current trace."""
    if voltage_step == 0:
        return RinResult(
            value=None,
            unit="MOhm",
            is_valid=False,
            error_message="Voltage step is zero",
            parameters=parameters or {},
        )

    # Unit checks using quantities package
    if hasattr(current_trace, "units") and hasattr(voltage_step, "units"):
        try:
            current_trace.rescale(pq.A)
            voltage_step.rescale(pq.V)
        except ValueError as e:
            raise ValueError(
                f"Incompatible units passed: voltage must be in V (e.g. mV) and current in A (e.g. pA) when calculating conductance. Details: {e}"  # noqa: E501
            )

    try:
        baseline_mask = (time_vector >= baseline_window[0]) & (time_vector < baseline_window[1])
        response_mask = (time_vector >= response_window[0]) & (time_vector < response_window[1])

        baseline_slice = current_trace[baseline_mask]
        response_slice = current_trace[response_mask]
        if baseline_slice.size == 0 or response_slice.size == 0:
            return RinResult(
                value=float(np.nan),
                unit="MOhm",
                is_valid=False,
                error_message="No data in windows",
                parameters=parameters or {},
            )

        baseline_current = np.mean(baseline_slice)
        response_current = np.mean(response_slice)
        delta_i = response_current - baseline_current  # pA

        conductance_ns = delta_i / voltage_step
        conductance_us = conductance_ns / 1000.0
        rin_megaohms = 1.0 / conductance_us if conductance_us != 0 else float("inf")

        return RinResult(
            value=rin_megaohms,
            unit="MOhm",
            conductance=conductance_us,
            voltage_deflection=voltage_step,
            current_injection=delta_i,
            baseline_voltage=None,
            steady_state_voltage=None,
            parameters=parameters or {},
        )
    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.exception(f"Unexpected error during Conductance calculation: {e}")
        return RinResult(value=None, unit="MOhm", is_valid=False, error_message=str(e), parameters=parameters or {})


def _compute_iv_rectification_index(
    valid_currents: Sequence[float],
    valid_delta_vs: Sequence[float],
) -> Optional[float]:
    """Compute inward rectification index across >= 2 distinct hyperpolarizing current levels."""
    neg_by_cmd: Dict[float, List[float]] = {}
    for c_val, dv_val in zip(valid_currents, valid_delta_vs):
        if float(c_val) < -1e-6 and np.isfinite(float(dv_val)):
            neg_by_cmd.setdefault(round(float(c_val), 3), []).append(float(dv_val))
    if len(neg_by_cmd) < 2:
        return None
    sorted_levels = sorted(neg_by_cmd.items(), key=lambda kv: kv[0])
    extreme_current, extreme_dvs = sorted_levels[0]
    small_current, small_dvs = sorted_levels[-1]
    if abs(extreme_current - small_current) <= 1e-3:
        return None
    extreme_dv = float(np.mean(extreme_dvs))
    small_dv = float(np.mean(small_dvs))
    # Both hyperpolarizing levels must evoke genuine hyperpolarizing voltage deflections (< -0.1 mV)
    if extreme_dv >= -0.1 or small_dv >= -0.1:
        return None
    g_extreme = abs(extreme_current) / abs(extreme_dv)
    g_small = abs(small_current) / abs(small_dv)
    return float(g_extreme / g_small) if g_small > 1e-12 else None


def _select_subthreshold_iv_indices(
    sweeps: Sequence[np.ndarray],
    time_vectors: Sequence[np.ndarray],
    valid_indices: Sequence[int],
    baseline_end: float,
    response_window: Tuple[float, float],
) -> List[int]:
    """Return sweep indices without suprathreshold action potentials (>= -15 mV after baseline)."""
    subthresh: List[int] = []
    for idx in valid_indices:
        post_base = sweeps[idx][time_vectors[idx] >= baseline_end]
        if post_base.size == 0:
            resp_m = (time_vectors[idx] >= response_window[0]) & (time_vectors[idx] < response_window[1])
            seg = sweeps[idx][resp_m]
        else:
            seg = post_base
        if seg.size > 0 and np.any(np.isfinite(seg)) and float(np.nanmax(seg)) < -15.0:
            subthresh.append(idx)
    return subthresh


def _build_iv_spike_ahp_mask(
    voltage_trace: np.ndarray,
    time_vector: np.ndarray,
    spike_cutoff_mv: float = -15.0,
) -> Tuple[np.ndarray, bool]:
    """Build boolean mask excising suprathreshold action potentials and fast AHP windows."""
    n = len(voltage_trace)
    mask = np.zeros(n, dtype=bool)
    above = np.isfinite(voltage_trace) & (voltage_trace >= float(spike_cutoff_mv))
    if not np.any(above):
        return mask, False

    dt = float(np.median(np.diff(time_vector))) if len(time_vector) > 1 else 1e-4
    fs = (1.0 / dt) if dt > 0 else 10000.0
    pre_pad = max(1, int(round(0.0015 * fs)))
    post_pad = max(2, int(round(0.0120 * fs)))

    padded = np.concatenate(([False], above, [False]))
    edges = np.diff(padded.astype(np.int8))
    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1) - 1
    for s_i, e_i in zip(starts, ends):
        lo = max(0, int(s_i) - pre_pad)
        hi = min(n, int(e_i) + post_pad + 1)
        mask[lo:hi] = True
    return mask, True


def _measure_iv_steady_state_voltage(
    voltage_trace: np.ndarray,
    time_vector: np.ndarray,
    baseline_end: float,
    response_mask: np.ndarray,
    spike_cutoff_mv: float = -15.0,
) -> Tuple[float, bool]:
    """Measure steady-state step voltage, excising spike + fast AHP excursions on spiking sweeps."""
    post_mask = time_vector >= float(baseline_end)
    check_seg = voltage_trace[post_mask] if np.any(post_mask) else voltage_trace[response_mask]
    has_spike = bool(
        check_seg.size > 0 and np.any(np.isfinite(check_seg)) and float(np.nanmax(check_seg)) >= spike_cutoff_mv
    )
    if not has_spike:
        return float(np.mean(voltage_trace[response_mask])), False

    spike_mask, _ = _build_iv_spike_ahp_mask(voltage_trace, time_vector, spike_cutoff_mv=spike_cutoff_mv)
    quiescent_resp = response_mask & (~spike_mask) & np.isfinite(voltage_trace)
    n_resp = int(np.count_nonzero(response_mask))
    if int(np.count_nonzero(quiescent_resp)) >= max(4, int(0.10 * n_resp)):
        return float(np.mean(voltage_trace[quiescent_resp])), True

    resp_vals = voltage_trace[response_mask]
    fin_vals = resp_vals[np.isfinite(resp_vals)]
    if fin_vals.size == 0:
        return float("nan"), True
    return float(np.median(np.clip(fin_vals, None, spike_cutoff_mv))), True


def _group_iv_replicate_steps(
    current_steps: Sequence[float],
    baseline_voltages: Sequence[float],
    steady_state_voltages: Sequence[float],
    delta_vs: Sequence[float],
    spiking_flags: Sequence[bool],
) -> Tuple[List[float], List[float], List[float], List[float], List[bool]]:
    """Group and average replicate I-V steps within physical command-step tolerance."""
    from synaptipy.core.analysis.protocol_averaging import cluster_step_indices

    clusters, _ = cluster_step_indices(current_steps, clamp_mode="current_clamp")
    if all(len(grp) == 1 for grp in clusters):
        return (
            [float(c) for c in current_steps],
            [float(b) for b in baseline_voltages],
            [float(s) for s in steady_state_voltages],
            [float(d) for d in delta_vs],
            [bool(f) for f in spiking_flags],
        )

    g_curr: List[float] = []
    g_base: List[float] = []
    g_ss: List[float] = []
    g_dv: List[float] = []
    g_spk: List[bool] = []
    for grp in clusters:
        c_vals = [float(current_steps[i]) for i in grp if np.isfinite(float(current_steps[i]))]
        b_vals = [float(baseline_voltages[i]) for i in grp if np.isfinite(float(baseline_voltages[i]))]
        s_vals = [float(steady_state_voltages[i]) for i in grp if np.isfinite(float(steady_state_voltages[i]))]
        d_vals = [float(delta_vs[i]) for i in grp if np.isfinite(float(delta_vs[i]))]
        g_curr.append(float(np.mean(c_vals)) if c_vals else float("nan"))
        g_base.append(float(np.mean(b_vals)) if b_vals else float("nan"))
        g_ss.append(float(np.mean(s_vals)) if s_vals else float("nan"))
        g_dv.append(float(np.mean(d_vals)) if d_vals else float("nan"))
        g_spk.append(any(bool(spiking_flags[i]) for i in grp))
    return g_curr, g_base, g_ss, g_dv, g_spk


def calculate_iv_curve(
    sweeps: List[np.ndarray],
    time_vectors: List[np.ndarray],
    current_steps: List[float],
    baseline_window: Tuple[float, float],
    response_window: Tuple[float, float],
) -> Dict[str, Any]:
    """Calculate the I-V relationship across multiple sweeps with spike excision and replicate grouping."""
    num_sweeps = len(sweeps)
    if num_sweeps == 0:
        return {"error": "No sweeps provided"}

    if len(current_steps) != num_sweeps:
        min_len = min(num_sweeps, len(current_steps))
        sweeps = sweeps[:min_len]
        time_vectors = time_vectors[:min_len]
        current_steps = current_steps[:min_len]

    raw_baselines: List[float] = []
    raw_steady: List[float] = []
    raw_dvs: List[float] = []
    raw_spiking: List[bool] = []
    spiking_sweep_indices: List[int] = []

    for sw_idx, (voltage_trace, time_vector) in enumerate(zip(sweeps, time_vectors)):
        baseline_mask = (time_vector >= baseline_window[0]) & (time_vector < baseline_window[1])
        response_mask = (time_vector >= response_window[0]) & (time_vector < response_window[1])
        if not np.any(baseline_mask) or not np.any(response_mask):
            raw_baselines.append(np.nan)
            raw_steady.append(np.nan)
            raw_dvs.append(np.nan)
            raw_spiking.append(False)
            continue
        v_base = float(np.mean(voltage_trace[baseline_mask]))
        v_resp, had_spikes = _measure_iv_steady_state_voltage(
            voltage_trace, time_vector, float(baseline_window[1]), response_mask
        )
        if had_spikes:
            spiking_sweep_indices.append(int(sw_idx))
        raw_baselines.append(v_base)
        raw_steady.append(v_resp)
        raw_dvs.append(v_resp - v_base)
        raw_spiking.append(had_spikes)

    (
        grouped_currents,
        baseline_voltages,
        steady_state_voltages,
        delta_vs,
        grouped_spiking,
    ) = _group_iv_replicate_steps(current_steps, raw_baselines, raw_steady, raw_dvs, raw_spiking)

    valid_indices = [i for i, dv in enumerate(delta_vs) if np.isfinite(dv) and np.isfinite(grouped_currents[i])]
    valid_currents = [grouped_currents[i] for i in valid_indices]
    valid_delta_vs = [delta_vs[i] for i in valid_indices]

    subthresh_indices = [i for i in valid_indices if not grouped_spiking[i]]
    spiking_fallback = len(subthresh_indices) < 2 and len(subthresh_indices) < len(valid_indices)
    if spiking_fallback:
        log.warning(
            "calculate_iv_curve: fewer than 2 subthreshold step levels (< -15 mV) found; "
            "regression includes spike-excised suprathreshold levels and may reflect active conductances."
        )
    reg_indices = subthresh_indices if len(subthresh_indices) >= 2 else valid_indices
    reg_currents = [float(grouped_currents[i]) for i in reg_indices]
    reg_delta_vs = [float(delta_vs[i]) for i in reg_indices]

    rin_mohm = None
    r_squared = None
    iv_intercept = None
    iv_fit_x: Optional[List[float]] = None
    iv_fit_y: Optional[List[float]] = None

    if len(reg_currents) >= 2 and np.ptp(reg_currents) > 1e-9:
        try:
            currents_na = np.array(reg_currents, dtype=np.float64) / 1000.0
            slope, intercept, r_value, _, _ = linregress(currents_na, reg_delta_vs)
            rin_mohm = float(slope)
            iv_intercept = float(intercept)
            r_squared = float(r_value**2)
            c_lo, c_hi = float(min(reg_currents)), float(max(reg_currents))
            iv_fit_x = [c_lo, c_hi]
            iv_fit_y = [rin_mohm * (c_lo * 1e-3) + iv_intercept, rin_mohm * (c_hi * 1e-3) + iv_intercept]
        except (ValueError, TypeError, FloatingPointError) as e:
            log.warning(f"Linear regression failed during I-V curve calculation: {e}", exc_info=True)

    rectification_index = _compute_iv_rectification_index(valid_currents, valid_delta_vs)

    return {
        "rin_aggregate_mohm": rin_mohm,
        "iv_intercept": iv_intercept,
        "iv_r_squared": r_squared,
        "rectification_index": rectification_index,
        "iv_spiking_contamination_warning": spiking_fallback,
        "spiking_sweep_indices": spiking_sweep_indices,
        "baseline_voltages": baseline_voltages,
        "steady_state_voltages": steady_state_voltages,
        "delta_vs": delta_vs,
        "current_steps": grouped_currents,
        "_iv_fit_x": iv_fit_x,
        "_iv_fit_y": iv_fit_y,
    }


# ---------------------------------------------------------------------------
# Tau (membrane time constant)
# ---------------------------------------------------------------------------


def calculate_tau(  # noqa: C901
    voltage_trace: np.ndarray,
    time_vector: np.ndarray,
    stim_start_time: float,
    fit_duration: float,
    model: str = "mono",
    tau_bounds: Optional[Tuple[float, float]] = None,
    artifact_blanking_ms: float = 0.5,
    min_r_squared: float = 0.80,
) -> Optional[Union[float, Dict[str, float]]]:
    """
    Calculate the membrane time constant (tau) by fitting an exponential model.

    Algorithm
    ---------
    1. Extract the fit window from
       ``stim_start_time + artifact_blanking_ms / 1000`` to
       ``stim_start_time + fit_duration``.
    2. **Sag detection** (Ih suppression): if the voltage peak (minimum for
       hyperpolarising steps, maximum for depolarising steps) falls in the
       second half of the window, the window is truncated at that peak to
       prevent Ih-sag rebound from contaminating the exponential fit.
    3. **Initial-guess estimation**: :func:`numpy.polyfit` (degree 1) is
       applied to ``log(|V - V_ss|)`` vs. time to obtain a robust tau seed,
       avoiding dependence on the (potentially noisy) first sample.
    4. **Curve fitting** via :func:`scipy.optimize.curve_fit` using the
       Trust-Region Reflective (TRF) algorithm (``maxfev=5000``) with
       amplitude bounds derived from the data range (±2× peak-to-peak):

       * **Mono-exponential** (``model='mono'``):

         .. math::

             V(t) = V_{ss} + (V_0 - V_{ss})\\,e^{-t/\\tau}

       * **Bi-exponential** (``model='bi'``):

         .. math::

             V(t) = V_{ss} + A_{fast}\\,e^{-t/\\tau_{fast}}
                    + A_{slow}\\,e^{-t/\\tau_{slow}}

    5. **Quality gate** (mono only): fits with R² < 0.80 are rejected and
       ``tau_ms`` is set to ``NaN`` to prevent physiologically implausible
       values from propagating silently.

    Parameters
    ----------
    voltage_trace : np.ndarray
        1-D voltage array (mV).
    time_vector : np.ndarray
        1-D time array aligned with *voltage_trace* (s).
    stim_start_time : float
        Onset time of the current step (s).
    fit_duration : float
        Duration of the fit window measured from *stim_start_time* (s).
    model : {'mono', 'bi'}, optional
        Exponential model to fit.  ``'mono'`` (default) is appropriate for
        most standard passive-properties protocols.  ``'bi'`` separates fast
        and slow time constants for multi-compartment cells.
    tau_bounds : tuple of float, optional
        ``(tau_min, tau_max)`` in seconds, passed directly as *bounds* to
        :func:`scipy.optimize.curve_fit`.  Defaults to ``(1e-4, 1.0)``
        (0.1 ms – 1 s), covering the physiological range of cortical and
        hippocampal neurons.
    artifact_blanking_ms : float, optional
        Duration to skip at the start of the fit window to exclude the fast
        capacitive artefact and the series-resistance voltage drop
        (ms, default 0.5 ms).

    Returns
    -------
    dict or None
        For ``model='mono'``:
        ``{'tau_ms': float, '_fit_time': list, '_fit_values': list,
        'r_squared': float}``.
        ``tau_ms`` is ``float('nan')`` when R² < 0.80 or the fit diverges.

        For ``model='bi'``:
        ``{'tau_fast_ms': float, 'tau_slow_ms': float, 'amplitude_fast': float,
        'amplitude_slow': float, 'V_ss': float, '_fit_time': list,
        '_fit_values': list}``.

        Returns ``None`` when fewer than 3 samples are available in the fit
        window after blanking.
    """
    if tau_bounds is None:
        tau_bounds = (1e-4, 1.0)
    tau_min, tau_max = tau_bounds

    try:
        fit_start_time = stim_start_time + (artifact_blanking_ms / 1000.0)
        fit_end_time = stim_start_time + fit_duration

        fit_mask = (time_vector >= fit_start_time) & (time_vector < fit_end_time)
        t_fit = time_vector[fit_mask] - fit_start_time
        V_fit = voltage_trace[fit_mask]

        # Dynamically truncate the fit window when genuine I_h sag rebound (or
        # a suprathreshold depolarising spike >= -15 mV) contaminates the tail,
        # while avoiding premature truncation on random plateau thermal noise.
        if len(V_fit) >= 6:
            _edge_n = min(5, max(1, len(V_fit) // 10))
            _v_head = float(np.mean(V_fit[:_edge_n]))
            _v_tail = float(np.mean(V_fit[-_edge_n:]))
            _is_depol = _v_tail > _v_head
            _min_pre_peak = max(4, len(V_fit) // 12)
            _trunc_idx: Optional[int] = None
            if _is_depol and _v_head < -30.0 and float(np.max(V_fit)) >= -15.0:
                _spk_idxs = np.flatnonzero(V_fit >= -15.0)
                if _spk_idxs.size > 0 and int(_spk_idxs[0]) >= 3:
                    _trunc_idx = int(_spk_idxs[0]) - 1
            if _trunc_idx is None:
                _peak_idx = int(np.argmax(V_fit)) if _is_depol else int(np.argmin(V_fit))
                if _min_pre_peak <= _peak_idx < len(V_fit) - 1:
                    _v_peak = float(V_fit[_peak_idx])
                    _step_span = abs(_v_peak - _v_head)
                    _rebound = (_v_peak - _v_tail) if _is_depol else (_v_tail - _v_peak)
                    _mad_diff = float(np.median(np.abs(np.diff(V_fit)))) if len(V_fit) > 2 else 0.0
                    _noise_sd = _mad_diff / 0.954 if _mad_diff > 1e-12 else 0.0
                    if _step_span > 1e-9 and _rebound > max(0.08 * _step_span, 2.5 * _noise_sd):
                        _trunc_idx = _peak_idx
            if _trunc_idx is not None:
                t_fit_truncated = t_fit[: _trunc_idx + 1]
                V_fit_truncated = V_fit[: _trunc_idx + 1]
                if len(t_fit_truncated) >= 3:
                    t_fit = t_fit_truncated
                    V_fit = V_fit_truncated
                    log.debug(
                        "Tau fit: sag/spike detected - window truncated at sample %d (%.1f ms into step)",
                        _trunc_idx,
                        float(t_fit[-1]) * 1000.0,
                    )

        if len(t_fit) < 3:
            log.warning("Not enough data points to fit for Tau.")
            return None

        V_ss_guess = np.mean(V_fit[-5:])

        # Robust initial guess for the time constant via log-linear regression.
        # Using V_fit[0] directly is unreliable when the first sample is noisy
        # or the artifact blanking window clips the true onset.
        # Strategy:
        #   1. Compute V_norm = V_fit - V_ss_guess (the decaying component).
        #   2. Fit a line to log(|V_norm| + epsilon) vs. t_fit using only
        #      samples where the signal is still decaying monotonically.
        #   3. tau_est = -1.0 / slope  (negative slope → positive tau).
        #   4. Fall back to a fixed 10 ms when the log-fit is degenerate.
        _V_norm = V_fit - V_ss_guess
        _valid_log = np.abs(_V_norm) > 1e-6
        tau_est = 0.01  # fallback 10 ms
        if np.sum(_valid_log) >= 2:
            try:
                _log_vals = np.log(np.abs(_V_norm[_valid_log]) + 1e-10)
                _slope_log, _ = np.polyfit(t_fit[_valid_log], _log_vals, 1)
                if _slope_log < 0:
                    tau_est = float(-1.0 / _slope_log)
                    tau_est = float(np.clip(tau_est, tau_min, tau_max))
            except (ValueError, np.linalg.LinAlgError):
                pass  # keep fallback
        V_0_est = float(V_fit[0])

        # Tight amplitude bounds derived from the data range.
        # Prevents curve_fit from wandering to biologically implausible voltages.
        _v_range = max(float(np.ptp(V_fit)), 1.0)
        _v_margin = _v_range * 2.0
        _v_lo = float(np.min(V_fit)) - _v_margin
        _v_hi = float(np.max(V_fit)) + _v_margin

        if model == "mono":
            lower_bounds = [_v_lo, _v_lo, tau_min]
            upper_bounds = [_v_hi, _v_hi, tau_max]
            p0 = [V_ss_guess, V_0_est, tau_est]

            try:
                popt, pcov = curve_fit(
                    _exp_growth, t_fit, V_fit, p0=p0, bounds=(lower_bounds, upper_bounds), maxfev=5000
                )
            except RuntimeError:
                log.warning("Optimal parameters not found for Tau (mono exponential fit).")
                return {"tau_ms": float(np.nan), "_fit_time": [], "_fit_values": [], "r_squared": 0.0}

            # R² quality-control gate: reject fits that explain < min_r_squared of variance.
            _V_fitted = _exp_growth(t_fit, *popt)
            _ss_res = np.sum((V_fit - _V_fitted) ** 2)
            _ss_tot = np.sum((V_fit - np.mean(V_fit)) ** 2)
            r_squared = float(1.0 - _ss_res / _ss_tot) if _ss_tot > 1e-12 else 0.0
            if r_squared < min_r_squared:
                log.warning(
                    "Tau (mono): R\u00b2=%.3f < %.3f -- fit quality insufficient; returning NaN.",
                    r_squared,
                    min_r_squared,
                )
                return {"tau_ms": float(np.nan), "_fit_time": [], "_fit_values": [], "r_squared": r_squared}

            tau_ms = popt[2] * 1000
            fit_values = _exp_growth(t_fit, *popt)
            fit_time = (t_fit + fit_start_time).tolist()

            # Confidence intervals from covariance matrix (95% CI = +/-1.96*SE)
            if np.all(np.isfinite(pcov)) and np.all(np.diag(pcov) >= 0):
                perr = np.sqrt(np.diag(pcov))
            else:
                perr = np.full(len(popt), np.nan)
            tau_se_s = float(perr[2])  # SE of tau in seconds
            tau_se_ms = tau_se_s * 1000.0
            tau_ci_lower = tau_ms - 1.96 * tau_se_ms
            tau_ci_upper = tau_ms + 1.96 * tau_se_ms

            log.debug(
                "Calculated Tau (mono): %.3f ms  R\u00b2=%.4f  95%%CI=[%.3f, %.3f]",
                tau_ms,
                r_squared,
                tau_ci_lower,
                tau_ci_upper,
            )
            return {
                "tau_ms": tau_ms,
                "_fit_time": fit_time,
                "_fit_values": fit_values.tolist(),
                "r_squared": r_squared,
                "tau_se_ms": tau_se_ms,
                "tau_ci_lower": tau_ci_lower,
                "tau_ci_upper": tau_ci_upper,
                "tau_ci_95_low": tau_ci_lower,
                "tau_ci_95_high": tau_ci_upper,
            }

        elif model == "bi":
            if len(t_fit) < 6:
                log.warning("Not enough data for bi-exponential fit (need >= 6).")
                return None

            A_fast_guess = 0.6 * (V_0_est - V_ss_guess)
            A_slow_guess = 0.4 * (V_0_est - V_ss_guess)
            tau_fast_guess = min(0.005, tau_max * 0.1)
            tau_slow_guess = min(0.05, tau_max * 0.5)
            p0 = [V_ss_guess, A_fast_guess, tau_fast_guess, A_slow_guess, tau_slow_guess]
            # Tight bounds for bi-exponential amplitudes and V_ss.
            lower_bounds = [_v_lo, -_v_range * 3, tau_min, -_v_range * 3, tau_min]
            upper_bounds = [_v_hi, _v_range * 3, tau_max, _v_range * 3, tau_max]

            try:
                popt, pcov = curve_fit(
                    _bi_exp_growth, t_fit, V_fit, p0=p0, bounds=(lower_bounds, upper_bounds), maxfev=10000
                )
            except RuntimeError:
                log.warning("Optimal parameters not found for Tau (bi-exponential fit).")
                nan = float(np.nan)
                return {
                    "tau_fast_ms": nan,
                    "tau_slow_ms": nan,
                    "amplitude_fast": nan,
                    "amplitude_slow": nan,
                    "V_ss": nan,
                    "_fit_time": [],
                    "_fit_values": [],
                    "r_squared": 0.0,
                }

            # R² quality-control gate for bi-exponential.
            _V_fitted_bi = _bi_exp_growth(t_fit, *popt)
            _ss_res_bi = np.sum((V_fit - _V_fitted_bi) ** 2)
            _ss_tot_bi = np.sum((V_fit - np.mean(V_fit)) ** 2)
            r_squared_bi = float(1.0 - _ss_res_bi / _ss_tot_bi) if _ss_tot_bi > 1e-12 else 0.0
            if r_squared_bi < min_r_squared:
                log.warning(
                    "Tau (bi): R\u00b2=%.3f < %.3f -- fit quality insufficient; returning NaN.",
                    r_squared_bi,
                    min_r_squared,
                )
                nan = float(np.nan)
                return {
                    "tau_fast_ms": nan,
                    "tau_slow_ms": nan,
                    "amplitude_fast": nan,
                    "amplitude_slow": nan,
                    "V_ss": nan,
                    "_fit_time": [],
                    "_fit_values": [],
                    "r_squared": r_squared_bi,
                }

            V_ss_fit, A_fast, tau_fast, A_slow, tau_slow = popt
            if tau_fast > tau_slow:
                tau_fast, tau_slow = tau_slow, tau_fast
                A_fast, A_slow = A_slow, A_fast

            fit_values = _bi_exp_growth(t_fit, *popt)
            fit_time = (t_fit + fit_start_time).tolist()

            # Confidence intervals from covariance matrix (95% CI = +/-1.96*SE)
            # popt order: [V_ss, A_fast, tau_fast, A_slow, tau_slow]
            if np.all(np.isfinite(pcov)) and np.all(np.diag(pcov) >= 0):
                perr_bi = np.sqrt(np.diag(pcov))
            else:
                perr_bi = np.full(len(popt), np.nan)
            tau_fast_se_s = float(perr_bi[2])
            tau_slow_se_s = float(perr_bi[4])
            # If params were swapped above, swap SE too
            if popt[2] > popt[4]:  # original tau_fast > tau_slow before swap
                tau_fast_se_s, tau_slow_se_s = tau_slow_se_s, tau_fast_se_s
            tau_fast_se_ms = tau_fast_se_s * 1000.0
            tau_slow_se_ms = tau_slow_se_s * 1000.0

            result = {
                "tau_fast_ms": tau_fast * 1000,
                "tau_slow_ms": tau_slow * 1000,
                "amplitude_fast": A_fast,
                "amplitude_slow": A_slow,
                "V_ss": V_ss_fit,
                "_fit_time": fit_time,
                "_fit_values": fit_values.tolist(),
                "r_squared": r_squared_bi,
                "tau_fast_se_ms": tau_fast_se_ms,
                "tau_fast_ci_lower": tau_fast * 1000 - 1.96 * tau_fast_se_ms,
                "tau_fast_ci_upper": tau_fast * 1000 + 1.96 * tau_fast_se_ms,
                "tau_slow_se_ms": tau_slow_se_ms,
                "tau_slow_ci_lower": tau_slow * 1000 - 1.96 * tau_slow_se_ms,
                "tau_slow_ci_upper": tau_slow * 1000 + 1.96 * tau_slow_se_ms,
            }
            log.debug(
                "Calculated Tau (bi): fast=%.3f ms, slow=%.3f ms  R\u00b2=%.4f",
                result["tau_fast_ms"],
                result["tau_slow_ms"],
                r_squared_bi,
            )
            return result
        else:
            log.error("Unknown model '%s'. Use 'mono' or 'bi'.", model)
            return None

    except RuntimeError:
        log.warning("Optimal parameters not found for Tau (model=%s).", model)
        return None
    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.exception("Unexpected error during Tau calculation: %s", e)
        return None


# ---------------------------------------------------------------------------
# Sag Ratio
# ---------------------------------------------------------------------------


def _resolve_sag_rebound_start(
    voltage_trace: np.ndarray,
    time_vector: np.ndarray,
    ss_end: float,
    v_baseline: float,
    v_ss: float,
    stim_end_time: Optional[float] = None,
) -> float:
    """Resolve the post-step start timestamp (s) for rebound depolarization measurement."""
    if stim_end_time is not None and np.isfinite(float(stim_end_time)) and float(stim_end_time) >= ss_end:
        return float(stim_end_time)
    post_mask = time_vector >= ss_end
    if not np.any(post_mask):
        return ss_end
    post_v = voltage_trace[post_mask]
    post_t = time_vector[post_mask]
    # Midpoint voltage between steady-state hyperpolarization and baseline resting potential
    v_mid = v_ss + 0.5 * (v_baseline - v_ss)
    if post_v.size >= 2 and float(post_v[0]) < v_mid:
        crossings = np.flatnonzero(post_v >= v_mid)
        if crossings.size > 0:
            return float(post_t[int(crossings[0])])
    return ss_end


def calculate_sag_ratio(  # noqa: C901
    voltage_trace: np.ndarray,
    time_vector: np.ndarray,
    baseline_window: Tuple[float, float],
    response_peak_window: Tuple[float, float],
    response_steady_state_window: Tuple[float, float],
    peak_smoothing_ms: float = 5.0,
    rebound_window_ms: float = 100.0,
    stim_end_time: Optional[float] = None,
) -> Optional[Dict[str, float]]:
    """
    Calculate Sag Potential Ratio from a hyperpolarising current step.

    The Sag Ratio is calculated as:
    (V_ss - V_baseline) / (V_peak - V_baseline)
    A value < 1.0 indicates the presence of hyperpolarisation-activated sag (I_h).

    Returns dict with keys sag_ratio, sag_percentage, v_peak, v_ss,
    v_baseline, rebound_depolarization.
    """
    try:
        dt = time_vector[1] - time_vector[0] if len(time_vector) > 1 else 1.0

        baseline_mask = (time_vector >= baseline_window[0]) & (time_vector < baseline_window[1])
        baseline_slice = voltage_trace[baseline_mask]
        if baseline_slice.size == 0:
            return _sag_nan_payload()
        v_baseline = float(np.mean(baseline_slice))

        peak_mask = (time_vector >= response_peak_window[0]) & (time_vector < response_peak_window[1])
        peak_data = voltage_trace[peak_mask]
        if peak_data.size == 0:
            return _sag_nan_payload()

        from scipy.signal import savgol_filter

        window_length = max(5, int((peak_smoothing_ms / 1000.0) / dt))
        if window_length % 2 == 0:
            window_length += 1

        if len(peak_data) >= window_length:
            smoothed_peak = savgol_filter(peak_data, window_length, 3)
            v_peak = float(np.min(smoothed_peak))
        else:
            v_peak = float(np.min(peak_data))

        ss_mask = (time_vector >= response_steady_state_window[0]) & (time_vector < response_steady_state_window[1])
        ss_slice = voltage_trace[ss_mask]
        if ss_slice.size == 0:
            return _sag_nan_payload()
        v_ss = float(np.mean(ss_slice))

        delta_v_peak = v_peak - v_baseline
        delta_v_ss = v_ss - v_baseline

        # Sag is only physiologically defined for hyperpolarizing deflections (delta_v_peak < 0, delta_v_ss < 0)
        if delta_v_peak >= -1e-9 or delta_v_ss >= 1e-6:
            return _sag_nan_payload()

        sag_ratio = float(delta_v_ss / delta_v_peak)
        sag_percentage = 0.0 if abs(delta_v_peak) < 1e-9 else float(100.0 * (v_peak - v_ss) / delta_v_peak)

        rebound_start = _resolve_sag_rebound_start(
            voltage_trace,
            time_vector,
            float(response_steady_state_window[1]),
            v_baseline,
            v_ss,
            stim_end_time=stim_end_time,
        )
        rebound_end = rebound_start + (rebound_window_ms / 1000.0)
        rebound_mask = (time_vector >= rebound_start) & (time_vector < rebound_end)

        if np.any(rebound_mask):
            rebound_data = voltage_trace[rebound_mask]
            if len(rebound_data) >= window_length:
                smoothed_rebound = savgol_filter(rebound_data, window_length, 3)
                v_rebound_max = float(np.max(smoothed_rebound))
            else:
                v_rebound_max = float(np.max(rebound_data))
            rebound_depolarization = v_rebound_max - v_baseline
        else:
            rebound_depolarization = float(np.nan)

        log.debug(
            "Sag Ratio=%.3f, Sag%%=%.1f%%, Rebound=%.3f mV",
            sag_ratio,
            sag_percentage,
            rebound_depolarization,
        )
        return {
            "sag_ratio": sag_ratio,
            "sag_percentage": sag_percentage,
            "v_peak": v_peak,
            "v_ss": v_ss,
            "v_baseline": v_baseline,
            "rebound_depolarization": rebound_depolarization,
        }
    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.exception("Error during Sag calculation: %s", e)
        return _sag_nan_payload()


# ---------------------------------------------------------------------------
# Capacitance
# ---------------------------------------------------------------------------


def calculate_capacitance_cc(
    tau_ms: float,
    rin_mohm: float,
    rs_mohm: Optional[float] = None,
) -> Optional[float]:
    """Calculate Cell Capacitance (Cm) from Current-Clamp data.

    When *rs_mohm* is provided, the series resistance is subtracted from the
    input resistance before computing capacitance, giving the corrected formula::

        Cm = tau / (Rin - Rs)

    Without *rs_mohm* (or when ``rs_mohm`` is ``None``), the simpler
    approximation ``Cm = tau / Rin`` is used and a warning is logged to remind
    the caller that the result may be over-estimated.

    Args:
        tau_ms:   Membrane time constant (ms).
        rin_mohm: Input resistance (MOhm).
        rs_mohm:  Series (access) resistance (MOhm), optional.

    Returns:
        Membrane capacitance in pF, or ``None`` when inputs are invalid.
    """
    if not np.isfinite(rin_mohm) or rin_mohm <= 0 or not np.isfinite(tau_ms) or tau_ms <= 0:
        return None
    if rs_mohm is not None and np.isfinite(rs_mohm) and rs_mohm >= 0.0:
        effective_r = rin_mohm - rs_mohm
        if effective_r <= 0:
            log.warning(
                "calculate_capacitance_cc: Rs (%.1f MOhm) >= Rin (%.1f MOhm); " "falling back to Cm = tau / Rin.",
                rs_mohm,
                rin_mohm,
            )
            effective_r = rin_mohm
        else:
            log.debug(
                "calculate_capacitance_cc: using Rs-corrected formula " "Cm = tau / (Rin - Rs) with Rs=%.1f MOhm.",
                rs_mohm,
            )
    else:
        log.warning(
            "calculate_capacitance_cc: rs_mohm not provided; "
            "using Cm = tau / Rin which may over-estimate Cm. "
            "Pass rs_mohm for a more accurate result."
        )
        effective_r = rin_mohm

    # Validate effective resistance is physiologically reasonable (> 0.1 MΩ = 100 kΩ)
    if effective_r < 0.1:
        log.warning(
            "Effective resistance too low (%.3f MOhm); cannot compute reliable Cm. "
            "This may indicate corrupted recording or incorrect Rs/Rin values.",
            effective_r,
        )
        return None

    cm_nf = tau_ms / effective_r
    return cm_nf * 1000.0


def _fit_cm_from_transient(
    t_decay: np.ndarray,
    i_decay: np.ndarray,
    delta_i: np.ndarray,
    t_trans: np.ndarray,
    rs_mohm: float,
    voltage_step_amplitude_mv: float,
    dt_offset_s: float = 0.0,
    i_ss_oriented_pa: float = 0.0,
) -> Tuple[float, float]:
    """Fit unrectified mono-exponential to capacitive transient; fall back to signed AUC.

    Back-extrapolates fitted amplitude to step onset ``t_trans[0]`` when filter
    delay ``dt_offset_s`` lies within ``[0, 2 * tau_c]`` (Marty & Neher, 1995;
    Taylor, 2012), adding steady-state current ``i_ss_oriented_pa`` so total
    instantaneous current ``I(0+) = delta_I(0+) + I_ss = delta_V / R_s``.
    Returns ``(cm_pf, rs_mohm)``.
    """
    from scipy import integrate, optimize

    def _mono_exp(t: np.ndarray, a: float, tau: float) -> np.ndarray:
        return a * np.exp(-t / tau)

    abs_dv_mv = abs(float(voltage_step_amplitude_mv))
    if len(t_decay) >= 4 and t_decay[-1] > 0:
        try:
            tau_guess = (t_decay[-1] - t_decay[0]) / 3.0
            p0 = [max(float(i_decay[0]), 1e-6), max(tau_guess, 1e-6)]
            bounds = ([0.0, 1e-6], [np.inf, float(t_decay[-1]) * 10.0])
            popt, _ = optimize.curve_fit(_mono_exp, t_decay, i_decay, p0=p0, bounds=bounds, maxfev=2000)
            a_fit = float(popt[0])
            tau_s = float(popt[1])
            if a_fit > 1e-3 and 0.0 <= dt_offset_s <= 2.0 * tau_s:
                delta_i0_pa = a_fit * float(np.exp(dt_offset_s / tau_s))
                i_total_0_pa = delta_i0_pa + max(0.0, float(i_ss_oriented_pa))
                rs_mohm = abs_dv_mv / i_total_0_pa * 1000.0
                # Exact two-resistor (Rs, Rm) circuit: tau_c = (Rs * Rm / (Rs + Rm)) * Cm,
                # where Rm / (Rs + Rm) = delta_I(0+) / I_total(0+) (Lindau & Neher, 1988).
                rm_fraction = max(delta_i0_pa / max(i_total_0_pa, 1e-12), 1e-6)
                return (tau_s / (rs_mohm * 1e6 * rm_fraction)) * 1e12, rs_mohm
            return tau_s / (rs_mohm * 1e6) * 1e12, rs_mohm
        except (RuntimeError, ValueError):
            pass

    # Signed AUC fallback (cancels zero-mean Gaussian noise before taking magnitude)
    q_pc = abs(float(integrate.trapezoid(delta_i, t_trans)))
    return q_pc / abs_dv_mv * 1000.0, rs_mohm


def calculate_capacitance_vc(
    current_trace: np.ndarray,
    time_vector: np.ndarray,
    baseline_window: Tuple[float, float],
    transient_window: Tuple[float, float],
    voltage_step_amplitude_mv: float,
) -> Optional[Dict[str, float]]:
    """
    Calculate Cm and Rs from a voltage-clamp capacitive transient.

    Method (Lindau & Neher, 1988; Marty & Neher, 1995; Taylor, 2012):

    1. Isolate baseline- and steady-state-subtracted transient ``delta_i(t)``.
    2. Fit an unrectified polarity-oriented mono-exponential decay from peak
       onward (avoiding positive noise-rectification bias in the tail) and
       back-extrapolate ``I_0`` to step onset when filter lag separates onset
       from peak: ``Rs = |delta_V| / |I_0|``, ``Cm = tau_transient / Rs``.
    3. Compute ``capacitance_charge_pf`` from the signed integral
       ``|integral(delta_i dt)| / |delta_V|`` so zero-mean thermal noise
       cancels rather than rectifying into spurious capacitance.

    Args:
        current_trace: 1-D current array (pA).
        time_vector: Corresponding time array (s).
        baseline_window: (start, end) in seconds for pre-step baseline.
        transient_window: (start, end) in seconds covering the capacitive transient.
        voltage_step_amplitude_mv: Voltage command step (mV). Sign is ignored.

    Returns:
        Dict with keys ``capacitance_pf`` (pF), ``capacitance_charge_pf`` (pF),
        and ``series_resistance_mohm`` (MOhm), or None on failure.
    """
    if voltage_step_amplitude_mv == 0:
        return None
    try:
        base_mask = (time_vector >= baseline_window[0]) & (time_vector < baseline_window[1])
        if not np.any(base_mask):
            return None
        i_baseline = float(np.mean(current_trace[base_mask]))

        trans_mask = (time_vector >= transient_window[0]) & (time_vector < transient_window[1])
        if not np.any(trans_mask):
            return None

        t_trans = time_vector[trans_mask]
        i_trans = current_trace[trans_mask] - i_baseline

        # Steady-state: mean of the last 20 % of the transient window
        n = len(i_trans)
        ss_start = max(0, int(n * 0.8))
        i_ss = float(np.mean(i_trans[ss_start:])) if ss_start < n else float(i_trans[-1])
        delta_i = i_trans - i_ss

        i_peak_idx = int(np.argmax(np.abs(delta_i)))
        i_peak_abs = float(abs(delta_i[i_peak_idx]))
        if i_peak_abs < 1e-3:  # guard: < 1 fA is non-physical
            return None
        abs_dv_mv = abs(float(voltage_step_amplitude_mv))

        # Polarity-oriented unrectified decay preserves zero-mean tail noise
        sign_pol = -1.0 if float(delta_i[i_peak_idx]) < 0.0 else 1.0
        i_ss_oriented = max(0.0, float(sign_pol * i_ss))
        i_total_peak_pa = i_peak_abs + i_ss_oriented
        rs_mohm_init = abs_dv_mv / i_total_peak_pa * 1000.0
        t_decay = t_trans[i_peak_idx:] - t_trans[i_peak_idx]
        i_decay = sign_pol * delta_i[i_peak_idx:]
        dt_offset_s = float(t_trans[i_peak_idx] - t_trans[0])

        cm_pf, rs_mohm = _fit_cm_from_transient(
            t_decay,
            i_decay,
            delta_i,
            t_trans,
            rs_mohm_init,
            voltage_step_amplitude_mv,
            dt_offset_s=dt_offset_s,
            i_ss_oriented_pa=i_ss_oriented,
        )
        charge_coulombs = abs(float(np.trapezoid(delta_i * 1e-12, t_trans))) if len(t_trans) >= 2 else 0.0
        cm_charge_pf = (charge_coulombs / (abs_dv_mv * 1e-3)) * 1e12

        return {
            "capacitance_pf": float(cm_pf),
            "capacitance_charge_pf": float(cm_charge_pf),
            "series_resistance_mohm": float(rs_mohm),
        }
    except Exception as e:
        log.error(f"Error calculating VC capacitance: {e}")
        return None


# ---------------------------------------------------------------------------
# Registry Wrappers
# ---------------------------------------------------------------------------


def _coerce_trial_lists(
    data_list: Union[np.ndarray, List[np.ndarray]],
    time_list: Union[np.ndarray, List[np.ndarray]],
) -> Tuple[List[np.ndarray], List[np.ndarray]]:
    """Normalise data/time inputs to flat Python lists for multi-trial processing."""
    if isinstance(data_list, np.ndarray):
        if data_list.ndim == 1:
            data_list = [data_list]
            time_list = [time_list] if isinstance(time_list, np.ndarray) else list(time_list)
        elif data_list.ndim == 2:
            data_list = [data_list[i] for i in range(data_list.shape[0])]
            if isinstance(time_list, np.ndarray) and time_list.ndim == 1:
                time_list = [time_list for _ in range(len(data_list))]
            elif isinstance(time_list, np.ndarray) and time_list.ndim == 2:
                time_list = [time_list[i] for i in range(time_list.shape[0])]
    if isinstance(time_list, np.ndarray):
        time_list = [time_list]
    return list(data_list), list(time_list)


def _resolve_sweep_baseline(
    sweep_data: np.ndarray,
    sweep_time: np.ndarray,
    sampling_rate: float,
    baseline_start: float,
    baseline_end: float,
    auto_detect: bool,
    window_duration: float,
    step_duration: float,
    rs_artifact_blanking_ms: float,
    window_restricted: bool = False,
) -> Tuple[float, float]:
    """Return the (effective_start, effective_end) baseline window for one sweep."""
    bl_start, bl_end = baseline_start, baseline_end
    if auto_detect:
        t0 = float(sweep_time[0]) if len(sweep_time) > 0 else 0.0
        _, _, window = find_stable_baseline(
            sweep_data,
            sampling_rate,
            window_duration_s=window_duration,
            step_duration_s=step_duration,
            t_start=t0,
        )
        if window:
            bl_start, bl_end = window
        else:
            bl_start = float(sweep_time[0]) if len(sweep_time) > 0 else 0.0
            bl_end = float(sweep_time[-1]) if len(sweep_time) > 0 else 0.1
    if len(sweep_time) > 0:
        t_lo, t_hi = float(sweep_time[0]), float(sweep_time[-1])
        clamped_start = max(bl_start, t_lo)
        clamped_end = min(bl_end, t_hi)
        if window_restricted and clamped_start >= clamped_end and t_hi > t_lo:
            bl_start, bl_end = t_lo, t_hi
        else:
            bl_start, bl_end = clamped_start, clamped_end
    blanking_s = rs_artifact_blanking_ms / 1000.0
    blanked_start = bl_start + blanking_s
    return (blanked_start if blanked_start < bl_end else bl_start), bl_end


@AnalysisRegistry.register(
    "rmp_analysis",
    label="Baseline (RMP)",
    requires_multi_trial=True,
    supported_channel_units=_CC_UNITS,
    ui_params=[
        {
            "name": "baseline_start",
            "label": "Start Time (s):",
            "type": "float",
            "default": 0.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "baseline_end",
            "label": "End Time (s):",
            "type": "float",
            "default": 0.1,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {"name": "auto_detect", "label": "Auto-Detect Stable Segment", "type": "bool", "default": False},
        {
            "name": "window_duration",
            "label": "Auto Window (s):",
            "type": "float",
            "default": 0.5,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "step_duration",
            "label": "Step Duration (s):",
            "type": "float",
            "default": 0.1,
            "min": 0.001,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "rs_artifact_blanking_ms",
            "label": "Rs Blanking (ms):",
            "type": "float",
            "default": 0.5,
            "min": 0.0,
            "max": 10.0,
            "decimals": 2,
            "tooltip": "Skip this many ms at the start of the baseline window to avoid Rs artifact contamination.",
        },
        {
            "name": "ljp_correction_mv",
            "label": "LJP Correction (mV):",
            "type": "float",
            "default": 0.0,
            "min": -100.0,
            "max": 100.0,
            "decimals": 2,
            "tooltip": "Liquid Junction Potential in mV. V_true = V_recorded - LJP.",
        },
    ],
    plots=[
        {"type": "trace_overlay", "start_time": "_rmp_start_s", "end_time": "_rmp_end_s"},
        {"type": "hlines", "data": ["_plot_rmp_mv"], "color": "r", "styles": ["solid"]},
        {
            "type": "hlines",
            "data": ["_plot_rmp_plus_sd", "_plot_rmp_minus_sd"],
            "color": "r",
            "styles": ["dash", "dash"],
        },
        {
            "type": "popup_xy",
            "title": "RMP Stability",
            "x": "sweep_indices",
            "y": "rmp_per_sweep",
            "x_label": "Sweep Index",
            "y_label": "RMP (mV)",
            "y_label_key": "_rmp_popup_ylabel",
        },
    ],
)
def run_rmp_analysis_wrapper(  # noqa: C901
    data_list: Union[np.ndarray, List[np.ndarray]],
    time_list: Union[np.ndarray, List[np.ndarray]],
    sampling_rate: float,
    **kwargs,
) -> Dict[str, Any]:
    """Wrapper for RMP analysis. Accepts single or multi-trial data. Returns namespaced schema."""
    try:
        data_list, time_list = _coerce_trial_lists(data_list, time_list)

        ch_units = str(kwargs.get("channel_units") or kwargs.get("units") or "mV")
        if _is_current_unit(ch_units):
            return {
                "module_used": "passive_properties",
                "metrics": {
                    "rmp_mv": None,
                    "rmp_std": None,
                    "rmp_error": f"Baseline (RMP) requires a voltage channel, not {ch_units}.",
                },
            }

        ljp_mv, ljp_already = _resolve_effective_ljp_mv(kwargs)
        eff_ljp_mv = 0.0 if ljp_already else ljp_mv
        ljp_plot_offset = ljp_offset_in_units(eff_ljp_mv, units=ch_units)
        # Apply unit-aware LJP: V_true = V_recorded - LJP (per-sweep, before any calculation)
        data_list = [apply_ljp_correction(d, ljp_mv, units=ch_units, already_corrected=ljp_already) for d in data_list]

        # Preserve native channel voltage units for baseline reporting (matching spike/phase-plane LJP contracts)
        u_norm = _normalize_unit_token(ch_units)
        metric_scale = 1.0
        popup_ylabel = "RMP (mV)" if u_norm in ("", "mv", "millivolt", "millivolts") else f"Baseline ({ch_units})"

        baseline_start = kwargs.get("baseline_start", 0.0)
        baseline_end = kwargs.get("baseline_end", 0.1)
        auto_detect = kwargs.get("auto_detect", False)
        rs_artifact_blanking_ms = float(kwargs.get("rs_artifact_blanking_ms", 0.5))
        window_duration = kwargs.get("window_duration", 0.5)
        step_duration = kwargs.get("step_duration", 0.1)
        win_restricted = bool(kwargs.get("_window_restricted", False))

        rmp_per_sweep: List[float] = []
        within_stds: List[float] = []
        within_drifts: List[float] = []
        used_starts: List[float] = []
        used_ends: List[float] = []
        for sweep_data, sweep_time in zip(data_list, time_list):
            eff_start, eff_end = _resolve_sweep_baseline(
                sweep_data,
                sweep_time,
                sampling_rate,
                baseline_start,
                baseline_end,
                auto_detect,
                window_duration,
                step_duration,
                rs_artifact_blanking_ms,
                window_restricted=win_restricted,
            )
            used_starts.append(float(eff_start))
            used_ends.append(float(eff_end))
            sweep_result = calculate_rmp(sweep_data, sweep_time, (eff_start, eff_end))
            if sweep_result.is_valid and sweep_result.value is not None:
                rmp_per_sweep.append(float(sweep_result.value) * metric_scale)
                if sweep_result.std_dev is not None:
                    within_stds.append(float(sweep_result.std_dev) * metric_scale)
                if sweep_result.drift is not None and np.isfinite(float(sweep_result.drift)):
                    within_drifts.append(float(sweep_result.drift) * metric_scale)
            else:
                rmp_per_sweep.append(float(np.nan))

        sweep_indices = list(range(len(rmp_per_sweep)))
        valid_rmps = [r for r in rmp_per_sweep if not np.isnan(r)]
        if not valid_rmps:
            return {
                "module_used": "passive_properties",
                "metrics": {"rmp_mv": None, "rmp_std": None, "rmp_error": "No valid RMP values computed"},
            }

        rmp_mean = float(np.mean(valid_rmps))
        rmp_std = float(np.std(valid_rmps))

        rmp_drift_rate = 0.0
        if len(valid_rmps) >= 2:
            valid_idxs = [i for i, r in enumerate(rmp_per_sweep) if not np.isnan(r)]
            try:
                slope, _, _, _, _ = linregress(valid_idxs, valid_rmps)
                rmp_drift_rate = float(slope)
            except (ValueError, TypeError):
                pass

        active_pos = int(kwargs.get("_active_trial_pos", 0) or 0)
        if active_pos < 0 or active_pos >= len(used_starts):
            active_pos = 0
        raw_mean = rmp_mean / metric_scale
        raw_sd = (rmp_std if len(valid_rmps) >= 2 else (within_stds[0] if within_stds else 0.0)) / metric_scale

        metrics: Dict[str, Any] = {
            "rmp_mv": rmp_mean,
            "rmp_std": rmp_std,
            "rmp_drift_rate_mv_per_sweep": rmp_drift_rate,
            "rmp_per_sweep": rmp_per_sweep,
            "sweep_indices": sweep_indices,
            "rmp_mv_plus_sd": rmp_mean + rmp_std,
            "rmp_mv_minus_sd": rmp_mean - rmp_std,
            "_rmp_popup_ylabel": popup_ylabel,
            "_plot_rmp_mv": raw_mean + ljp_plot_offset,
            "_plot_rmp_plus_sd": raw_mean + raw_sd + ljp_plot_offset,
            "_plot_rmp_minus_sd": raw_mean - raw_sd + ljp_plot_offset,
            "_rmp_start_s": used_starts[active_pos] if used_starts else float(baseline_start),
            "_rmp_end_s": used_ends[active_pos] if used_ends else float(baseline_end),
        }
        if within_stds:
            metrics["baseline_noise_sd"] = float(np.mean(within_stds))
        if within_drifts and len(valid_rmps) == 1:
            metrics["baseline_drift_per_s"] = float(within_drifts[0])
        return {"module_used": "passive_properties", "metrics": metrics}

    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.error(f"Error in run_rmp_analysis_wrapper: {e}", exc_info=True)
        return {"module_used": "passive_properties", "metrics": {"rmp_mv": None, "rmp_error": str(e)}}


def _locate_sag_peak_time(
    voltage_trace: np.ndarray,
    time_vector: np.ndarray,
    response_peak_window: Tuple[float, float],
    peak_smoothing_ms: float = 5.0,
) -> Optional[float]:
    """Return the timestamp (s) of the smoothed sag trough minimum inside *response_peak_window*."""
    if len(time_vector) == 0 or len(voltage_trace) != len(time_vector):
        return None
    peak_mask = (time_vector >= response_peak_window[0]) & (time_vector < response_peak_window[1])
    if not np.any(peak_mask):
        return None
    peak_times = time_vector[peak_mask]
    peak_data = voltage_trace[peak_mask]
    dt = float(time_vector[1] - time_vector[0]) if len(time_vector) > 1 else 1.0
    window_length = max(5, int((peak_smoothing_ms / 1000.0) / dt))
    if window_length % 2 == 0:
        window_length += 1
    if len(peak_data) >= window_length:
        from scipy.signal import savgol_filter

        smoothed = savgol_filter(peak_data, window_length, 3)
        min_idx = int(np.argmin(smoothed))
    else:
        min_idx = int(np.argmin(peak_data))
    return float(peak_times[min_idx])


@AnalysisRegistry.register(
    "sag_ratio_analysis",
    label="Sag Ratio (Ih)",
    supported_channel_units=_CC_UNITS,
    plots=[
        {"name": "Trace", "type": "trace"},
        {
            "type": "trace_overlay",
            "role": "baseline_overlay",
            "start_time": "_sag_baseline_start_s",
            "end_time": "_sag_baseline_end_s",
        },
        {"type": "trace_overlay", "start_time": "_sag_overlay_starts_s", "end_time": "_sag_overlay_ends_s"},
        {"type": "trace_overlay", "start_time": "_sag_rebound_start_s", "end_time": "_sag_rebound_end_s"},
        {
            "type": "markers",
            "x": "_sag_peak_time_s",
            "y": "_plot_v_peak",
            "color": "#c51b8a",
            "size": 10,
        },
        {
            "type": "result_hlines",
            "keys": ["_plot_v_baseline", "_plot_v_peak", "_plot_v_ss"],
            "colors": {"_plot_v_baseline": "b", "_plot_v_peak": "m", "_plot_v_ss": "r"},
        },
    ],
    ui_params=[
        {
            "name": "baseline_start",
            "label": "Baseline Start (s):",
            "type": "float",
            "default": 0.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "baseline_end",
            "label": "Baseline End (s):",
            "type": "float",
            "default": 0.1,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "peak_window_start",
            "label": "Peak Window Start (s):",
            "type": "float",
            "default": 0.1,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "peak_window_end",
            "label": "Peak Window End (s):",
            "type": "float",
            "default": 0.3,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "ss_window_start",
            "label": "Steady-State Start (s):",
            "type": "float",
            "default": 0.45,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "ss_window_end",
            "label": "Steady-State End (s):",
            "type": "float",
            "default": 0.55,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "peak_smoothing_ms",
            "label": "Peak Smoothing (ms):",
            "type": "float",
            "default": 5.0,
            "min": 0.0,
            "max": 50.0,
            "decimals": 1,
        },
        {
            "name": "rebound_window_ms",
            "label": "Rebound Window (ms):",
            "type": "float",
            "default": 100.0,
            "min": 0.0,
            "max": 1000.0,
            "decimals": 1,
        },
        {
            "name": "auto_detect_pulse",
            "label": "Auto-Detect Step:",
            "type": "bool",
            "default": False,
        },
        {
            "name": "ljp_correction_mv",
            "label": "LJP Correction (mV):",
            "type": "float",
            "default": 0.0,
            "min": -100.0,
            "max": 100.0,
            "decimals": 2,
            "tooltip": "Liquid Junction Potential in mV. V_true = V_recorded - LJP.",
        },
        {
            "name": "show_sag",
            "label": "Show Sag Analysis",
            "type": "bool",
            "default": True,
        },
    ],
)
def run_sag_ratio_wrapper(  # noqa: C901
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for Sag Ratio analysis. Returns namespaced schema."""
    try:
        ch_units = str(kwargs.get("channel_units") or kwargs.get("units") or "mV")
        if _is_current_unit(ch_units):
            return {
                "module_used": "passive_properties",
                "metrics": {"sag_ratio": None, "sag_error": f"Sag Ratio requires a voltage channel, not {ch_units}."},
            }
        v_scale = _voltage_scale_to_mv(ch_units)
        ljp_mv, ljp_already = _resolve_effective_ljp_mv(kwargs)
        eff_ljp_mv = 0.0 if ljp_already else ljp_mv
        data_ljp = apply_ljp_correction(data, ljp_mv, units=ch_units, already_corrected=ljp_already)
        data_mv = np.asarray(data_ljp, dtype=np.float64) * v_scale

        b_start = float(kwargs.get("baseline_start", 0.0))
        b_end = float(kwargs.get("baseline_end", 0.1))
        p_start = float(kwargs.get("peak_window_start", 0.1))
        p_end = float(kwargs.get("peak_window_end", 0.3))
        ss_start = float(kwargs.get("ss_window_start", 0.45))
        ss_end = float(kwargs.get("ss_window_end", 0.55))
        smooth_ms = float(kwargs.get("peak_smoothing_ms", 5.0))
        rebound_ms = float(kwargs.get("rebound_window_ms", 100.0))
        auto_detect = bool(kwargs.get("auto_detect_pulse", False))

        s0_hw, s1_hw, _ = _detect_command_or_epoch_pulse(time, kwargs, is_voltage_clamp=False)
        sag_auto_applied = False
        if auto_detect:
            s0_det, s1_det = s0_hw, s1_hw
            if s0_det is None or s1_det is None:
                sig_bounds = _detect_signal_step_bounds(data_mv, time, sampling_rate, is_negative_step=True)
                if sig_bounds is not None:
                    s0_det, s1_det = sig_bounds
            if s0_det is not None and s1_det is not None and (s1_det - s0_det) >= 0.04:
                step_dur = s1_det - s0_det
                b_end = max(float(time[0]) + 0.002, s0_det - 0.005)
                b_start = max(float(time[0]), b_end - 0.10)
                p_start = s0_det
                p_end = s0_det + min(0.20, 0.6 * step_dur)
                ss_end = max(p_start + 0.01, s1_det - 0.005)
                ss_start = max(s0_det, ss_end - min(0.10, 0.25 * step_dur))
                s1_hw = s1_det
                sag_auto_applied = True

        result = calculate_sag_ratio(
            voltage_trace=data_mv,
            time_vector=time,
            baseline_window=(b_start, b_end),
            response_peak_window=(p_start, p_end),
            response_steady_state_window=(ss_start, ss_end),
            peak_smoothing_ms=smooth_ms,
            rebound_window_ms=rebound_ms,
            stim_end_time=s1_hw,
        )

        if result is not None:
            metrics: Dict[str, Any] = dict(result)
            sr = metrics.get("sag_ratio")
            is_valid_sag = sr is not None and not (isinstance(sr, (float, np.floating)) and np.isnan(sr))
            if not is_valid_sag:
                metrics.setdefault("sag_error", "Invalid windows or insufficient data")
            show_sag = bool(kwargs.get("show_sag", True)) and is_valid_sag
            t_peak = _locate_sag_peak_time(data_mv, time, (p_start, p_end), smooth_ms) if show_sag else None
            dip_half_s = max(0.015, 2.5 * (smooth_ms / 1000.0))
            dip_s0 = max(p_start, t_peak - dip_half_s) if t_peak is not None else p_start
            dip_s1 = min(p_end, t_peak + dip_half_s) if t_peak is not None else p_end
            ljp_plot_off = ljp_offset_in_units(eff_ljp_mv, units=ch_units)

            def _to_plot_v(val_mv: Optional[float]) -> float:
                if not show_sag or val_mv is None or not np.isfinite(float(val_mv)):
                    return float("nan")
                return (float(val_mv) / v_scale) + ljp_plot_off

            metrics["_plot_v_baseline"] = _to_plot_v(metrics.get("v_baseline"))
            metrics["_plot_v_peak"] = _to_plot_v(metrics.get("v_peak"))
            metrics["_plot_v_ss"] = _to_plot_v(metrics.get("v_ss"))
            metrics["_sag_peak_time_s"] = float(t_peak) if t_peak is not None else float("nan")
            metrics["_sag_baseline_start_s"] = b_start if show_sag else float("nan")
            metrics["_sag_baseline_end_s"] = b_end if show_sag else float("nan")
            ov_starts = [dip_s0, ss_start] if show_sag else []
            ov_ends = [dip_s1, ss_end] if show_sag else []
            reb_start_val = float("nan")
            reb_end_val = float("nan")
            if show_sag and np.isfinite(float(metrics.get("rebound_depolarization", float("nan")))):
                reb_s0 = _resolve_sag_rebound_start(
                    data_mv,
                    time,
                    ss_end,
                    float(metrics["v_baseline"]),
                    float(metrics["v_ss"]),
                    stim_end_time=s1_hw,
                )
                reb_s1 = min(float(time[-1]), reb_s0 + (rebound_ms / 1000.0))
                if reb_s1 > reb_s0:
                    reb_start_val = float(reb_s0)
                    reb_end_val = float(reb_s1)
                if (
                    float(metrics["v_baseline"]) < -30.0
                    and (float(metrics["v_baseline"]) + float(metrics["rebound_depolarization"])) >= -15.0
                ):
                    metrics["rebound_spiking"] = True
            metrics["_sag_overlay_starts_s"] = ov_starts
            metrics["_sag_overlay_ends_s"] = ov_ends
            metrics["_sag_rebound_start_s"] = reb_start_val
            metrics["_sag_rebound_end_s"] = reb_end_val
            metrics["auto_detected"] = sag_auto_applied
            metrics["_used_baseline_start"] = b_start
            metrics["_used_baseline_end"] = b_end
            metrics["_used_peak_window_start"] = p_start
            metrics["_used_peak_window_end"] = p_end
            metrics["_used_ss_window_start"] = ss_start
            metrics["_used_ss_window_end"] = ss_end
        else:
            metrics = {"sag_ratio": None, "sag_error": "Sag ratio calculation failed (check windows)"}

        return {"module_used": "passive_properties", "metrics": metrics}

    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.error(f"Error in run_sag_ratio_wrapper: {e}", exc_info=True)
        return {"module_used": "passive_properties", "metrics": {"sag_ratio": None, "sag_error": str(e)}}


@AnalysisRegistry.register(
    "rin_analysis",
    label="Input Resistance",
    supported_channel_units=_CLAMP_UNITS,
    plots=[
        {"name": "Trace", "type": "trace"},
        {"type": "trace_overlay", "start_time": "_rin_overlay_starts_s", "end_time": "_rin_overlay_ends_s"},
        {
            "type": "result_hlines",
            "keys": ["baseline_voltage_mv", "steady_state_voltage_mv"],
            "colors": {"baseline_voltage_mv": "b", "steady_state_voltage_mv": "r"},
        },
    ],
    ui_params=[
        {
            "name": "current_amplitude",
            "label": "Current Step (pA):",
            "type": "float",
            "default": -50.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "visible_when": {"context": "clamp_mode", "value": "current_clamp"},
        },
        {
            "name": "voltage_step",
            "label": "Voltage Step (mV):",
            "type": "float",
            "default": -10.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "visible_when": {"context": "clamp_mode", "value": "voltage_clamp"},
        },
        {"name": "auto_detect_pulse", "label": "Auto-Detect Pulse", "type": "bool", "default": True},
        {
            "name": "baseline_start",
            "label": "Baseline Start (s):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "baseline_end",
            "label": "Baseline End (s):",
            "type": "float",
            "default": 0.1,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "response_start",
            "label": "Response Start (s):",
            "type": "float",
            "default": 0.3,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "response_end",
            "label": "Response End (s):",
            "type": "float",
            "default": 0.4,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "rs_artifact_blanking_ms",
            "label": "Rs Blanking (ms):",
            "type": "float",
            "default": 0.5,
            "min": 0.0,
            "max": 10.0,
            "decimals": 2,
            "tooltip": "Skip this many ms at the start of the response window to avoid Rs jump contamination.",
        },
        {
            "name": "ljp_correction_mv",
            "label": "LJP Correction (mV):",
            "type": "float",
            "default": 0.0,
            "min": -100.0,
            "max": 100.0,
            "decimals": 2,
            "tooltip": "Liquid Junction Potential in mV (current-clamp only). V_true = V_recorded - LJP.",
            "visible_when": {"context": "clamp_mode", "value": "current_clamp"},
        },
    ],
)
def run_rin_analysis_wrapper(  # noqa: C901
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for Input Resistance analysis. Returns namespaced schema."""
    try:
        units: Optional[str] = kwargs.get("units") or kwargs.get("channel_units")
        is_current_ch = _is_current_unit(units)
        has_current = "current_amplitude" in kwargs and kwargs["current_amplitude"] is not None
        has_voltage = "voltage_step" in kwargs and kwargs["voltage_step"] is not None

        current_amplitude = float(kwargs["current_amplitude"]) if has_current else 0.0
        voltage_step = float(kwargs["voltage_step"]) if has_voltage else 0.0

        if not has_current and not has_voltage:
            if is_current_ch:
                voltage_step = -10.0
            else:
                current_amplitude = -50.0
        elif is_current_ch and abs(current_amplitude) > 1e-15 and abs(voltage_step) > 1e-15:
            current_amplitude = 0.0

        auto_detect_pulse = bool(kwargs.get("auto_detect_pulse", True))
        baseline_start = float(kwargs.get("baseline_start", 0.0))
        baseline_end = float(kwargs.get("baseline_end", 0.1))
        response_start = float(kwargs.get("response_start", 0.3))
        response_end = float(kwargs.get("response_end", 0.4))
        rs_artifact_blanking_ms = float(kwargs.get("rs_artifact_blanking_ms", 0.5))

        if abs(current_amplitude) < 1e-15 and abs(voltage_step) < 1e-15:
            return {
                "module_used": "passive_properties",
                "metrics": {
                    "rin_mohm": None,
                    "conductance_us": None,
                    "rin_error": "Current amplitude and Voltage step are zero",
                },
            }

        is_voltage_clamp = abs(current_amplitude) < 1e-15 and abs(voltage_step) >= 1e-15
        v_scale = _voltage_scale_to_mv(units)
        i_scale = _current_scale_to_pa(units)
        ljp_mv, ljp_already = _resolve_effective_ljp_mv(kwargs)
        eff_ljp_mv = 0.0 if (ljp_already or is_voltage_clamp) else ljp_mv

        if is_voltage_clamp:
            scaled_trace = np.asarray(data, dtype=np.float64) * i_scale
        else:
            data_ljp = apply_ljp_correction(data, ljp_mv, units=units or "mV", already_corrected=ljp_already)
            scaled_trace = np.asarray(data_ljp, dtype=np.float64) * v_scale

        pulse_detected = False
        if auto_detect_pulse:
            s0_hw, s1_hw, delta_hw = _detect_command_or_epoch_pulse(time, kwargs, is_voltage_clamp=is_voltage_clamp)
            s0_use, s1_use = s0_hw, s1_hw
            if s0_use is None or s1_use is None:
                probe_src = (
                    np.clip(scaled_trace, -200.0, -15.0)
                    if (
                        not is_voltage_clamp
                        and current_amplitude < 0
                        and float(np.median(scaled_trace)) < -25.0
                        and float(np.max(scaled_trace)) > -10.0
                    )
                    else scaled_trace
                )
                is_neg = (current_amplitude < 0) or (is_voltage_clamp and voltage_step < 0)
                sig_bounds = _detect_signal_step_bounds(probe_src, time, sampling_rate, is_negative_step=is_neg)
                if sig_bounds is not None:
                    s0_use, s1_use = sig_bounds

            if s0_use is not None and s1_use is not None and (s1_use - s0_use) >= 0.02:
                cand_bl_end = s0_use - 0.005
                cand_bl_start = max(float(time[0]), cand_bl_end - 0.1)
                cand_rs_end = s1_use - 0.005
                cand_rs_start = max(s0_use, cand_rs_end - 0.1)
                bl_mask = (time >= cand_bl_start) & (time < cand_bl_end)
                resp_mask = (time >= cand_rs_start) & (time < cand_rs_end)
                if int(np.sum(bl_mask)) >= 2 and int(np.sum(resp_mask)) >= 2:
                    baseline_start, baseline_end = cand_bl_start, cand_bl_end
                    response_start, response_end = cand_rs_start, cand_rs_end
                    pulse_detected = True

            if delta_hw is not None and abs(delta_hw) > 1e-6 and not bool(kwargs.get("manual_step_override", False)):
                if is_voltage_clamp and (not has_voltage or abs(voltage_step - (-10.0)) < 1e-9):
                    voltage_step = float(delta_hw)
                elif not is_voltage_clamp and (not has_current or abs(current_amplitude - (-50.0)) < 1e-9):
                    current_amplitude = float(delta_hw)

        params = {
            "current_amplitude": current_amplitude,
            "voltage_step": voltage_step,
            "auto_detect_pulse": auto_detect_pulse,
            "baseline_window": (baseline_start, baseline_end),
            "response_window": (response_start, response_end),
            "rs_artifact_blanking_ms": rs_artifact_blanking_ms,
        }

        if is_voltage_clamp:
            result = calculate_conductance(
                scaled_trace,
                time,
                voltage_step,
                (baseline_start, baseline_end),
                (response_start, response_end),
                parameters=params,
            )
        else:
            result = calculate_rin(
                scaled_trace,
                time,
                current_amplitude,
                (baseline_start, baseline_end),
                (response_start, response_end),
                parameters=params,
                rs_artifact_blanking_ms=rs_artifact_blanking_ms,
            )

        if result.is_valid and result.value is not None:
            bl_m = (time >= baseline_start) & (time < baseline_end)
            rs_m = (time >= response_start) & (time < response_end)
            raw_bl_plot = float(np.mean(data[bl_m])) if np.any(bl_m) else float("nan")
            raw_ss_plot = (
                (float(result.steady_state_voltage) / v_scale + ljp_offset_in_units(eff_ljp_mv, units=units or "mV"))
                if (not is_voltage_clamp and result.steady_state_voltage is not None)
                else (float(np.mean(data[rs_m])) if np.any(rs_m) else float("nan"))
            )
            metrics: Dict[str, Any] = {
                "rin_mohm": result.value,
                "rin_peak_mohm": result.rin_peak_mohm,
                "rin_steady_state_mohm": result.rin_steady_state_mohm,
                "conductance_us": result.conductance if result.conductance is not None else 0.0,
                "voltage_deflection_mv": result.voltage_deflection if result.voltage_deflection is not None else 0.0,
                "current_injection_pa": result.current_injection if result.current_injection is not None else 0.0,
                "baseline_voltage_mv": result.baseline_voltage,
                "steady_state_voltage_mv": result.steady_state_voltage,
                "auto_detected": pulse_detected,
                "_plot_baseline_voltage_mv": raw_bl_plot,
                "_plot_steady_state_voltage_mv": raw_ss_plot,
                "_used_baseline_start": baseline_start,
                "_used_baseline_end": baseline_end,
                "_used_response_start": response_start,
                "_used_response_end": response_end,
                "_rin_overlay_starts_s": [float(baseline_start), float(response_start)],
                "_rin_overlay_ends_s": [float(baseline_end), float(response_end)],
            }
            if is_voltage_clamp:
                metrics["baseline_current_pa"] = raw_bl_plot * i_scale if np.isfinite(raw_bl_plot) else None
                metrics["steady_state_current_pa"] = raw_ss_plot * i_scale if np.isfinite(raw_ss_plot) else None
        else:
            metrics = {
                "rin_mohm": None,
                "conductance_us": None,
                "rin_error": result.error_message or "Unknown error",
            }

        return {"module_used": "passive_properties", "metrics": metrics}

    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.error(f"Error in run_rin_analysis_wrapper: {e}", exc_info=True)
        return {
            "module_used": "passive_properties",
            "metrics": {"rin_mohm": None, "conductance_us": None, "rin_error": str(e)},
        }


@AnalysisRegistry.register(
    "tau_analysis",
    label="Tau (Time Constant)",
    supported_channel_units=_CC_UNITS,
    plots=[
        {"name": "Trace", "type": "trace"},
        {
            "type": "overlay_fit",
            "x": "_fit_time",
            "y": "_fit_values",
            "tau_key": "tau_ms",
            "color": "r",
            "width": 2,
            "label": "Exp Fit",
        },
        {
            "type": "overlay_fit",
            "x": "_post_fit_time",
            "y": "_post_fit_values",
            "tau_key": "tau_decay_after_stimulus_ms",
            "role": "secondary_fit",
            "color": "#ff8c00",
            "width": 2,
            "label": "Post-Stim Decay Fit",
        },
        {
            "type": "trace_overlay",
            "start_time": "_tau_overlay_starts_s",
            "end_time": "_tau_overlay_ends_s",
        },
    ],
    ui_params=[
        {
            "name": "auto_detect_pulse",
            "label": "Auto-Detect Step:",
            "type": "bool",
            "default": True,
        },
        {
            "name": "stim_start_time",
            "label": "Stim Start (s):",
            "type": "float",
            "default": 0.1,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "fit_duration",
            "label": "Fit Duration (s):",
            "type": "float",
            "default": 0.05,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "stim_end_time",
            "label": "Stim End (s):",
            "type": "float",
            "default": 0.6,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "End of stimulus to calculate the decay time constant.",
        },
        {"name": "tau_model", "label": "Model:", "type": "choice", "default": "mono", "options": ["mono", "bi"]},
        {
            "name": "artifact_blanking_ms",
            "label": "Blanking (ms):",
            "type": "float",
            "default": 0.5,
            "min": 0.0,
            "max": 10.0,
            "decimals": 2,
        },
        {
            "name": "tau_bound_min",
            "label": "Tau Min (s):",
            "type": "float",
            "default": 0.0001,
            "min": 0.0,
            "max": 1.0,
            "decimals": 5,
        },
        {
            "name": "tau_bound_max",
            "label": "Tau Max (s):",
            "type": "float",
            "default": 1.0,
            "min": 0.001,
            "max": 100.0,
            "decimals": 4,
        },
        {
            "name": "min_r_squared",
            "label": "Min R²:",
            "type": "float",
            "default": 0.80,
            "min": 0.0,
            "max": 1.0,
            "decimals": 2,
        },
    ],
)
def run_tau_analysis_wrapper(  # noqa: C901
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for Tau analysis. Returns namespaced schema."""
    try:
        ch_units = str(kwargs.get("channel_units") or kwargs.get("units") or "mV")
        if _is_current_unit(ch_units):
            return {
                "module_used": "passive_properties",
                "metrics": {"tau_ms": None, "tau_error": f"Tau analysis requires a voltage channel, not {ch_units}."},
            }
        v_scale = _voltage_scale_to_mv(ch_units)
        stim_start_time = float(kwargs.get("stim_start_time", 0.1))
        stim_end_time = float(kwargs.get("stim_end_time", 0.6))
        fit_duration = float(kwargs.get("fit_duration", 0.05))
        model = kwargs.get("tau_model", "mono")
        tau_bounds = (kwargs.get("tau_bound_min", 0.0001), kwargs.get("tau_bound_max", 1.0))
        artifact_blanking_ms = kwargs.get("artifact_blanking_ms", 0.5)
        min_r_squared = kwargs.get("min_r_squared", 0.80)
        auto_detect_pulse = bool(kwargs.get("auto_detect_pulse", True))

        tau_auto_applied = False
        starts_at_default = np.isclose(stim_start_time, 0.1) and np.isclose(stim_end_time, 0.6)
        if auto_detect_pulse and starts_at_default:
            s0_hw, s1_hw, _ = _detect_command_or_epoch_pulse(time, kwargs, is_voltage_clamp=False)
            if s0_hw is None or s1_hw is None:
                neg_b = _detect_signal_step_bounds(data * v_scale, time, sampling_rate, is_negative_step=True)
                pos_b = (
                    _detect_signal_step_bounds(data * v_scale, time, sampling_rate, is_negative_step=False)
                    if neg_b is None
                    else None
                )
                chosen = neg_b or pos_b
                if chosen is not None:
                    s0_hw, s1_hw = chosen
            if s0_hw is not None and s1_hw is not None and (s1_hw - s0_hw) >= 0.02:
                stim_start_time = float(s0_hw)
                stim_end_time = float(s1_hw)
                step_span = stim_end_time - stim_start_time
                if ("fit_duration" not in kwargs or np.isclose(fit_duration, 0.05)) and step_span >= 0.10:
                    fit_duration = min(0.15, 0.5 * step_span)
                elif fit_duration > step_span:
                    fit_duration = max(0.01, 0.5 * step_span)
                tau_auto_applied = True

        data_mv = np.asarray(data, dtype=np.float64) * v_scale
        result = calculate_tau(
            data_mv,
            time,
            stim_start_time,
            fit_duration,
            model=model,
            tau_bounds=tau_bounds,
            artifact_blanking_ms=artifact_blanking_ms,
            min_r_squared=min_r_squared,
        )

        # Post-stimulus decay tau calculation
        decay_result = calculate_tau(
            data_mv,
            time,
            stim_end_time,
            fit_duration,
            model="mono",
            tau_bounds=tau_bounds,
            artifact_blanking_ms=artifact_blanking_ms,
            min_r_squared=min_r_squared,
        )
        tau_decay_ms = np.nan
        if isinstance(decay_result, dict) and "tau_ms" in decay_result:
            tau_decay_ms = decay_result["tau_ms"]

        params = {
            "stim_start_time": stim_start_time,
            "stim_end_time": stim_end_time,
            "fit_duration": fit_duration,
            "model": model,
            "tau_bounds": tau_bounds,
        }
        t0_trace = float(time[0]) if len(time) > 0 else 0.0
        _baseline_start_s = max(t0_trace, stim_start_time - 0.005)
        _baseline_end_s = stim_start_time

        def _scale_fit_to_raw(vals: Any) -> List[float]:
            if not vals:
                return []
            return (np.asarray(vals, dtype=np.float64) / v_scale).tolist()

        def _with_tau_fit_error(out: Dict[str, Any]) -> Dict[str, Any]:
            if model == "bi":
                tf = out.get("tau_fast_ms")
                if isinstance(tf, (float, np.floating)) and np.isnan(tf):
                    out["tau_error"] = "Fit failed"
            else:
                tm = out.get("tau_ms")
                if isinstance(tm, (float, np.floating)) and np.isnan(tm):
                    out["tau_error"] = "Fit failed"
            return out

        if result is not None:
            if model == "bi" and isinstance(result, dict) and "tau_fast_ms" in result:
                metrics = _with_tau_fit_error(
                    {
                        "tau_fast_ms": result["tau_fast_ms"],
                        "tau_slow_ms": result["tau_slow_ms"],
                        "amplitude_fast": result.get("amplitude_fast"),
                        "amplitude_slow": result.get("amplitude_slow"),
                        "v_ss_mv": result.get("V_ss"),
                        "r_squared": result.get("r_squared"),
                        "tau_fast_se_ms": result.get("tau_fast_se_ms"),
                        "tau_fast_ci_lower": result.get("tau_fast_ci_lower"),
                        "tau_fast_ci_upper": result.get("tau_fast_ci_upper"),
                        "tau_slow_se_ms": result.get("tau_slow_se_ms"),
                        "tau_slow_ci_lower": result.get("tau_slow_ci_lower"),
                        "tau_slow_ci_upper": result.get("tau_slow_ci_upper"),
                        "tau_model": model,
                        "tau_decay_after_stimulus_ms": tau_decay_ms,
                        "parameters": params,
                        "_fit_time": result.get("_fit_time", []),
                        "_fit_values": _scale_fit_to_raw(result.get("_fit_values", [])),
                    }
                )
            elif isinstance(result, dict) and "tau_ms" in result:
                metrics = _with_tau_fit_error(
                    {
                        "tau_ms": result["tau_ms"],
                        "r_squared": result["r_squared"],
                        "tau_ci_95_low": result.get("tau_ci_95_low", result.get("tau_ci_lower")),
                        "tau_ci_95_high": result.get("tau_ci_95_high", result.get("tau_ci_upper")),
                        "tau_model": model,
                        "tau_decay_after_stimulus_ms": tau_decay_ms,
                        "parameters": params,
                        "_fit_time": result.get("_fit_time", []),
                        "_fit_values": _scale_fit_to_raw(result.get("_fit_values", [])),
                    }
                )
            else:
                metrics = {
                    "tau_ms": result if isinstance(result, (int, float)) else None,
                    "tau_model": model,
                    "parameters": params,
                }
        else:
            metrics = {"tau_ms": None, "tau_error": "Tau calculation failed", "parameters": params}

        metrics["auto_detected"] = tau_auto_applied
        metrics["_used_stim_start_time"] = stim_start_time
        metrics["_used_stim_end_time"] = stim_end_time
        metrics["_used_fit_duration"] = fit_duration
        metrics["_baseline_start_s"] = _baseline_start_s
        metrics["_baseline_end_s"] = _baseline_end_s
        tau_starts = [float(_baseline_start_s), float(stim_start_time)]
        tau_ends = [float(_baseline_end_s), float(stim_start_time + fit_duration)]
        if isinstance(decay_result, dict):
            metrics["_post_fit_time"] = decay_result.get("_fit_time", [])
            metrics["_post_fit_values"] = _scale_fit_to_raw(decay_result.get("_fit_values", []))
            if metrics["_post_fit_time"] is not None and len(metrics["_post_fit_time"]) >= 2:
                tau_starts.append(float(stim_end_time))
                tau_ends.append(float(stim_end_time + fit_duration))
        metrics["_tau_overlay_starts_s"] = tau_starts
        metrics["_tau_overlay_ends_s"] = tau_ends
        return {"module_used": "passive_properties", "metrics": metrics}

    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.error(f"Error in run_tau_analysis_wrapper: {e}", exc_info=True)
        return {"module_used": "passive_properties", "metrics": {"tau_ms": None, "tau_error": str(e)}}


def _resolve_iv_command_and_windows(
    time_list: Sequence[np.ndarray],
    baseline_window: Tuple[float, float],
    response_window: Tuple[float, float],
    auto_detect_pulse: bool,
    manual_step_override: bool,
    kwargs: Dict[str, Any],
) -> Tuple[Optional[List[float]], Tuple[float, float], Tuple[float, float], bool]:
    """Extract DAC/epoch current steps and auto-align untouched default windows to the detected step."""
    cmd_steps: Optional[List[float]] = None
    detected_epoch: Optional[Tuple[float, float]] = None
    if "_command_trials" in kwargs:
        cmd_steps, detected_epoch = extract_command_step_currents_pa(
            kwargs.get("_command_trials"),
            time_list,
            kwargs.get("_command_units"),
            baseline_window=baseline_window,
            response_window=response_window,
        )
    if cmd_steps is None and "_abf_epochs" in kwargs:
        cmd_steps, detected_epoch = _extract_epoch_step_currents_pa(time_list, kwargs)

    auto_applied = False
    windows_at_default = (
        np.isclose(baseline_window[0], 0.0)
        and np.isclose(baseline_window[1], 0.1)
        and np.isclose(response_window[0], 0.3)
        and np.isclose(response_window[1], 0.4)
    )
    if auto_detect_pulse and windows_at_default and detected_epoch is not None and time_list:
        s0, s1 = detected_epoch
        if (s1 - s0) >= 0.02 and (baseline_window[1] > s0 or response_window[0] < s0 or response_window[1] > s1):
            t0 = float(time_list[0][0]) if len(time_list[0]) > 0 else 0.0
            b_end = max(t0 + 0.002, s0 - 0.002)
            b_start = max(t0, b_end - 0.10)
            r_end = max(s0 + 0.005, s1 - 0.002)
            r_start = max(s0, s0 + 0.5 * (r_end - s0))
            baseline_window = (b_start, b_end)
            response_window = (r_start, r_end)
            auto_applied = True
            if "_command_trials" in kwargs:
                refined, _ = extract_command_step_currents_pa(
                    kwargs.get("_command_trials"),
                    time_list,
                    kwargs.get("_command_units"),
                    baseline_window=baseline_window,
                    response_window=response_window,
                )
                if refined is not None:
                    cmd_steps = refined

    return (None if manual_step_override else cmd_steps), baseline_window, response_window, auto_applied


@AnalysisRegistry.register(
    "iv_curve_analysis",
    label="I-V Curve",
    requires_multi_trial=True,
    expects_list=True,
    supported_channel_units=_CC_UNITS,
    plots=[
        {"name": "Trace", "type": "trace"},
        {"type": "trace_overlay", "start_time": "_iv_overlay_starts_s", "end_time": "_iv_overlay_ends_s"},
        {
            "type": "popup_xy",
            "title": "I-V Curve",
            "x": "current_steps",
            "y": "delta_vs",
            "x_label": "Current (pA)",
            "y_label": "Voltage Response (mV)",
            "fit_x": "_iv_fit_x",
            "fit_y": "_iv_fit_y",
            "slope_key": "rin_aggregate_mohm",
            "intercept_key": "iv_intercept",
            "r2_key": "iv_r_squared",
            "x_scale": 0.001,
        },
    ],
    ui_params=[
        {
            "name": "start_current",
            "label": "Start Current (pA):",
            "type": "float",
            "default": -50.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "step_current",
            "label": "Step Current (pA):",
            "type": "float",
            "default": 10.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "auto_detect_pulse",
            "label": "Auto-Detect Step:",
            "type": "bool",
            "default": True,
        },
        {
            "name": "baseline_start",
            "label": "Baseline Start (s):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "baseline_end",
            "label": "Baseline End (s):",
            "type": "float",
            "default": 0.1,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "response_start",
            "label": "Response Start (s):",
            "type": "float",
            "default": 0.3,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "response_end",
            "label": "Response End (s):",
            "type": "float",
            "default": 0.4,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "ljp_correction_mv",
            "label": "LJP Correction (mV):",
            "type": "float",
            "default": 0.0,
            "min": -100.0,
            "max": 100.0,
            "decimals": 2,
            "tooltip": "Liquid Junction Potential in mV. V_true = V_recorded - LJP.",
        },
    ],
)
def run_iv_curve_wrapper(
    data_list: List[np.ndarray], time_list: List[np.ndarray], sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for multi-trial I-V Curve analysis. Returns namespaced schema."""
    try:
        ch_units = str(kwargs.get("channel_units") or kwargs.get("units") or "mV")
        if _is_current_unit(ch_units):
            return {
                "module_used": "passive_properties",
                "metrics": {
                    "rin_aggregate_mohm": None,
                    "iv_curve_error": f"I-V Curve requires voltage, not {ch_units}.",
                },
            }

        start_current = float(kwargs.get("start_current", -50.0))
        step_current = float(kwargs.get("step_current", 10.0))
        baseline_window = (float(kwargs.get("baseline_start", 0.0)), float(kwargs.get("baseline_end", 0.1)))
        response_window = (float(kwargs.get("response_start", 0.3)), float(kwargs.get("response_end", 0.4)))
        auto_detect_pulse = bool(kwargs.get("auto_detect_pulse", True))

        sweeps_raw, times_norm = _coerce_trial_lists(data_list, time_list)
        v_scale = _voltage_scale_to_mv(ch_units)
        ljp_mv, ljp_already = _resolve_effective_ljp_mv(kwargs)
        sweeps_mv = [
            np.asarray(
                apply_ljp_correction(sw, ljp_mv, units=ch_units, already_corrected=ljp_already), dtype=np.float64
            )
            * v_scale
            for sw in sweeps_raw
        ]

        num_sweeps = len(sweeps_mv)
        explicit_steps = kwargs.get("current_steps")
        manual_step_override = bool(kwargs.get("use_manual_steps", False)) or (
            ("start_current" in kwargs and not np.isclose(start_current, -50.0))
            or ("step_current" in kwargs and not np.isclose(step_current, 10.0))
        )
        cmd_steps, baseline_window, response_window, auto_applied = _resolve_iv_command_and_windows(
            times_norm,
            baseline_window,
            response_window,
            auto_detect_pulse,
            manual_step_override,
            kwargs,
        )

        if isinstance(explicit_steps, (list, tuple, np.ndarray)) and len(explicit_steps) == num_sweeps:
            current_steps = [float(c) for c in explicit_steps]
        elif cmd_steps is not None and len(cmd_steps) == num_sweeps:
            current_steps = cmd_steps
        else:
            current_steps = [start_current + i * step_current for i in range(num_sweeps)]

        results = calculate_iv_curve(
            sweeps=sweeps_mv,
            time_vectors=times_norm,
            current_steps=current_steps,
            baseline_window=baseline_window,
            response_window=response_window,
        )

        if "error" in results:
            return {"module_used": "passive_properties", "metrics": {"iv_curve_error": results["error"]}}

        metrics: Dict[str, Any] = {
            "rin_aggregate_mohm": results["rin_aggregate_mohm"],
            "iv_intercept": results["iv_intercept"],
            "iv_r_squared": results["iv_r_squared"],
            "rectification_index": results["rectification_index"],
            "baseline_voltages": results["baseline_voltages"],
            "steady_state_voltages": results["steady_state_voltages"],
            "delta_vs": results["delta_vs"],
            "current_steps": results["current_steps"],
            "spiking_sweep_indices": results.get("spiking_sweep_indices", []),
            "auto_detected": auto_applied,
            "_used_baseline_start": baseline_window[0],
            "_used_baseline_end": baseline_window[1],
            "_used_response_start": response_window[0],
            "_used_response_end": response_window[1],
            "_iv_fit_x": results.get("_iv_fit_x"),
            "_iv_fit_y": results.get("_iv_fit_y"),
            "_iv_overlay_starts_s": [float(baseline_window[0]), float(response_window[0])],
            "_iv_overlay_ends_s": [float(baseline_window[1]), float(response_window[1])],
        }
        if results.get("iv_spiking_contamination_warning"):
            metrics["iv_spiking_contamination_warning"] = results["iv_spiking_contamination_warning"]
        return {"module_used": "passive_properties", "metrics": metrics}

    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.error(f"Error in run_iv_curve_wrapper: {e}", exc_info=True)
        return {"module_used": "passive_properties", "metrics": {"iv_curve_error": str(e)}}


def _resolve_capacitance_clamp_mode(
    mode: str, raw_units: Optional[str], kwargs: Dict[str, Any]
) -> Tuple[str, Optional[str]]:
    """Resolve effective capacitance mode against physical channel units; return ``(mode, error_msg)``."""
    if mode not in ("Current-Clamp", "Voltage-Clamp"):
        return mode, "Unknown mode"
    if not raw_units:
        return mode, None
    if _is_current_unit(raw_units) and mode == "Current-Clamp":
        return "Voltage-Clamp", None
    if _is_voltage_unit(raw_units) and mode == "Voltage-Clamp":
        if "mode" not in kwargs:
            return "Current-Clamp", None
        return mode, f"Voltage-Clamp capacitance requires a current channel, not {raw_units}."
    return mode, None


def _auto_align_capacitance_pulse(
    scaled_trace: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    is_vc: bool,
    base_window: Tuple[float, float],
    resp_window: Tuple[float, float],
    step_amp: float,
    default_step_amp: float,
    step_key: str,
    kwargs: Dict[str, Any],
) -> Tuple[Tuple[float, float], Tuple[float, float], float, bool]:
    """Auto-align untouched default capacitance windows and step amplitude from DAC/epoch or signal."""
    auto_detect = bool(kwargs.get("auto_detect_pulse", True))
    if not auto_detect or len(time) < 8:
        return base_window, resp_window, step_amp, False

    s0_hw, s1_hw, delta_hw = _detect_command_or_epoch_pulse(time, kwargs, is_voltage_clamp=is_vc)
    step_not_overridden = (step_key not in kwargs) or np.isclose(step_amp, default_step_amp)
    if delta_hw is not None and abs(delta_hw) > 1e-6 and step_not_overridden:
        step_amp = float(delta_hw)

    windows_at_default = (
        np.isclose(base_window[0], 0.0)
        and np.isclose(base_window[1], 0.1)
        and np.isclose(resp_window[0], 0.1)
        and np.isclose(resp_window[1], 0.3)
    )
    if not windows_at_default:
        return base_window, resp_window, step_amp, False

    s0_use, s1_use = s0_hw, s1_hw
    from_hw = s0_use is not None and s1_use is not None
    if not from_hw:
        sig_bounds = _detect_signal_step_bounds(scaled_trace, time, sampling_rate, is_negative_step=(step_amp < 0))
        if sig_bounds is not None and abs(sig_bounds[0] - 0.1) > 0.015:
            s0_use, s1_use = sig_bounds

    if s0_use is None or s1_use is None or (s1_use - s0_use) < 0.02:
        return base_window, resp_window, step_amp, False

    t0 = float(time[0])
    cand_bl_end = max(t0 + 0.002, s0_use - 0.005)
    cand_bl_start = max(t0, cand_bl_end - 0.10)
    cand_rs_start = s0_use
    cand_rs_end = max(s0_use + 0.02, min(float(time[-1]), s1_use - 0.005))
    bl_ok = int(np.count_nonzero((time >= cand_bl_start) & (time < cand_bl_end))) >= 2
    rs_ok = int(np.count_nonzero((time >= cand_rs_start) & (time < cand_rs_end))) >= 4
    if not (bl_ok and rs_ok):
        return base_window, resp_window, step_amp, False
    return (cand_bl_start, cand_bl_end), (cand_rs_start, cand_rs_end), step_amp, True


def _run_capacitance_cc_mode(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    raw_units: Optional[str],
    base_window: Tuple[float, float],
    resp_window: Tuple[float, float],
    kwargs: Dict[str, Any],
) -> Dict[str, Any]:
    """Execute Current-Clamp membrane capacitance calculation using steady-state Rin and Rs compensation."""
    v_scale = _voltage_scale_to_mv(raw_units)
    data_mv = np.asarray(data, dtype=np.float64) * v_scale
    current_step = float(kwargs.get("current_amplitude_pa", -100.0))
    base_window, resp_window, current_step, auto_applied = _auto_align_capacitance_pulse(
        data_mv,
        time,
        sampling_rate,
        False,
        base_window,
        resp_window,
        current_step,
        -100.0,
        "current_amplitude_pa",
        kwargs,
    )

    rin_result = calculate_rin(data_mv, time, current_step, base_window, resp_window)
    if not rin_result.is_valid:
        return {
            "module_used": "passive_properties",
            "metrics": {"error": f"Rin calculation failed: {rin_result.error_message}"},
        }

    fit_duration = min(0.1, resp_window[1] - resp_window[0])
    tau_result = calculate_tau(data_mv, time, resp_window[0], fit_duration)
    if tau_result is None:
        return {"module_used": "passive_properties", "metrics": {"error": "Tau calculation failed (no fit)."}}

    fit_time: List[float] = []
    fit_vals_raw: List[float] = []
    if isinstance(tau_result, dict):
        tau_ms = tau_result.get("tau_ms", tau_result.get("tau_slow_ms", 0.0))
        fit_time = list(tau_result.get("_fit_time") or [])
        raw_fv = tau_result.get("_fit_values")
        if raw_fv:
            fit_vals_raw = (np.asarray(raw_fv, dtype=np.float64) / v_scale).tolist()
    else:
        tau_ms = tau_result

    if tau_ms is None or not np.isfinite(float(tau_ms)) or float(tau_ms) <= 0.0:
        return {"module_used": "passive_properties", "metrics": {"error": "Tau calculation failed (poor fit R^2)."}}

    rin_ss = getattr(rin_result, "rin_steady_state_mohm", None)
    eff_rin_mohm = (
        float(rin_ss)
        if (rin_ss is not None and np.isfinite(float(rin_ss)) and float(rin_ss) > 0.0)
        else float(rin_result.value)
    )

    rs_result = calculate_cc_series_resistance_fast(
        data_mv,
        time,
        resp_window[0],
        current_step,
        tau_ms=float(tau_ms),
        rin_mohm=eff_rin_mohm,
    )
    rs_mohm = rs_result.get("rs_cc_mohm")
    if isinstance(rs_mohm, (float, np.floating)) and not np.isfinite(float(rs_mohm)):
        rs_mohm = None

    cm_pf = calculate_capacitance_cc(float(tau_ms), eff_rin_mohm, rs_mohm=rs_mohm)
    if cm_pf is None:
        return {"module_used": "passive_properties", "metrics": {"error": "Failed to calculate Cm from Tau/Rin"}}

    metrics: Dict[str, Any] = {
        "capacitance_pf": cm_pf,
        "tau_ms": float(tau_ms),
        "rin_mohm": eff_rin_mohm,
        "current_injection_pa": current_step,
        "mode": "Current-Clamp",
        "auto_detected": auto_applied,
        "_used_baseline_start_s": base_window[0],
        "_used_baseline_end_s": base_window[1],
        "_used_response_start_s": resp_window[0],
        "_used_response_end_s": resp_window[1],
        "_cap_fit_time": fit_time,
        "_cap_fit_values": fit_vals_raw,
        "_cap_overlay_starts_s": [float(base_window[0]), float(resp_window[0])],
        "_cap_overlay_ends_s": [float(base_window[1]), float(resp_window[1])],
    }
    if rs_mohm is not None:
        metrics["rs_cc_mohm"] = float(rs_mohm)
    return {"module_used": "passive_properties", "metrics": metrics}


def _run_capacitance_vc_mode(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    raw_units: Optional[str],
    base_window: Tuple[float, float],
    resp_window: Tuple[float, float],
    kwargs: Dict[str, Any],
) -> Dict[str, Any]:
    """Execute Voltage-Clamp transient capacitance and series-resistance estimation."""
    i_scale = _current_scale_to_pa(raw_units)
    data_pa = np.asarray(data, dtype=np.float64) * i_scale
    voltage_step = float(kwargs.get("voltage_step_mv", -5.0))
    base_window, resp_window, voltage_step, auto_applied = _auto_align_capacitance_pulse(
        data_pa,
        time,
        sampling_rate,
        True,
        base_window,
        resp_window,
        voltage_step,
        -5.0,
        "voltage_step_mv",
        kwargs,
    )

    vc_result = calculate_capacitance_vc(data_pa, time, base_window, resp_window, voltage_step)
    if vc_result is None:
        return {
            "module_used": "passive_properties",
            "metrics": {"error": "Failed to calculate Cm from Voltage-Clamp transient"},
        }
    resp_mask = (time >= resp_window[0]) & (time <= resp_window[1])
    ss_tail_start = resp_window[0] + 0.7 * max(0.0, resp_window[1] - resp_window[0])
    ss_mask = (time >= ss_tail_start) & (time <= resp_window[1])
    i_ss_raw = float(np.mean(data[ss_mask])) if np.any(ss_mask) else float(np.median(data))
    cap_x = time[resp_mask].tolist() if int(np.sum(resp_mask)) >= 2 else None
    cap_y = data[resp_mask].tolist() if cap_x is not None else None
    return {
        "module_used": "passive_properties",
        "metrics": {
            "capacitance_pf": vc_result["capacitance_pf"],
            "capacitance_charge_pf": vc_result.get("capacitance_charge_pf"),
            "series_resistance_mohm": vc_result["series_resistance_mohm"],
            "voltage_step_mv": voltage_step,
            "mode": "Voltage-Clamp",
            "auto_detected": auto_applied,
            "_used_baseline_start_s": base_window[0],
            "_used_baseline_end_s": base_window[1],
            "_used_response_start_s": resp_window[0],
            "_used_response_end_s": resp_window[1],
            "_cap_overlay_starts_s": [float(base_window[0]), float(resp_window[0])],
            "_cap_overlay_ends_s": [float(base_window[1]), float(resp_window[1])],
            "_cap_int_x": cap_x,
            "_cap_int_y": cap_y,
            "_cap_int_base": i_ss_raw if cap_x is not None else None,
        },
    }


@AnalysisRegistry.register(
    "capacitance_analysis",
    label="Capacitance",
    supported_channel_units=_CLAMP_UNITS,
    plots=[
        {"name": "Trace", "type": "trace"},
        {"type": "fill_between", "x": "_cap_int_x", "y1": "_cap_int_y", "y2": "_cap_int_base"},
        {"type": "trace_overlay", "start_time": "_cap_overlay_starts_s", "end_time": "_cap_overlay_ends_s"},
        {
            "type": "overlay_fit",
            "x": "_cap_fit_time",
            "y": "_cap_fit_values",
            "tau_key": "tau_ms",
            "color": "r",
            "width": 2,
            "label": "CC Exp Fit",
        },
    ],
    ui_params=[
        {
            "name": "mode",
            "label": "Mode:",
            "type": "choice",
            "options": ["Current-Clamp", "Voltage-Clamp"],
            "default": "Current-Clamp",
            "default_by_clamp_mode": {"current_clamp": "Current-Clamp", "voltage_clamp": "Voltage-Clamp"},
        },
        {
            "name": "current_amplitude_pa",
            "label": "CC Step (pA):",
            "type": "float",
            "default": -100.0,
            "min": -10000.0,
            "max": 10000.0,
            "decimals": 1,
            "visible_when": {"param": "mode", "value": "Current-Clamp"},
        },
        {
            "name": "voltage_step_mv",
            "label": "VC Step (mV):",
            "type": "float",
            "default": -5.0,
            "min": -200.0,
            "max": 200.0,
            "decimals": 1,
            "visible_when": {"param": "mode", "value": "Voltage-Clamp"},
        },
        {
            "name": "auto_detect_pulse",
            "label": "Auto-Detect Step:",
            "type": "bool",
            "default": True,
        },
        {
            "name": "baseline_start_s",
            "label": "Baseline Start (s):",
            "type": "float",
            "default": 0.0,
            "min": -1e9,
            "max": 100.0,
            "decimals": 4,
        },
        {
            "name": "baseline_end_s",
            "label": "Baseline End (s):",
            "type": "float",
            "default": 0.1,
            "min": -1e9,
            "max": 100.0,
            "decimals": 4,
        },
        {
            "name": "response_start_s",
            "label": "Response Start (s):",
            "type": "float",
            "default": 0.1,
            "min": -1e9,
            "max": 100.0,
            "decimals": 4,
        },
        {
            "name": "response_end_s",
            "label": "Response End (s):",
            "type": "float",
            "default": 0.3,
            "min": -1e9,
            "max": 100.0,
            "decimals": 4,
        },
    ],
)
def run_capacitance_analysis_wrapper(
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for Capacitance analysis. Returns namespaced schema."""
    raw_units = kwargs.get("channel_units") or kwargs.get("units")
    mode, mode_err = _resolve_capacitance_clamp_mode(str(kwargs.get("mode", "Current-Clamp")), raw_units, kwargs)
    if mode_err is not None:
        return {"module_used": "passive_properties", "metrics": {"error": mode_err}}

    base_window = (float(kwargs.get("baseline_start_s", 0.0)), float(kwargs.get("baseline_end_s", 0.1)))
    resp_window = (float(kwargs.get("response_start_s", 0.1)), float(kwargs.get("response_end_s", 0.3)))
    if mode == "Current-Clamp":
        return _run_capacitance_cc_mode(data, time, sampling_rate, raw_units, base_window, resp_window, kwargs)
    return _run_capacitance_vc_mode(data, time, sampling_rate, raw_units, base_window, resp_window, kwargs)


# ---------------------------------------------------------------------------
# Module-level tab aggregator
# ---------------------------------------------------------------------------
@AnalysisRegistry.register(
    "passive_properties",
    label="Intrinsic Properties",
    method_selector={
        "Baseline (RMP)": "rmp_analysis",
        "Input Resistance": "rin_analysis",
        "Tau (Time Constant)": "tau_analysis",
        "Sag Ratio (Ih)": "sag_ratio_analysis",
        "I-V Curve": "iv_curve_analysis",
        "Capacitance": "capacitance_analysis",
    },
    ui_params=[],
    plots=[],
)
def passive_properties_module(*_args, **_kwargs):
    """Module-level aggregator tab for all passive membrane property analyses."""
    return {}
