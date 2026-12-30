# src/synaptipy/core/analysis/firing_dynamics.py
# -*- coding: utf-8 -*-
"""
Core Protocol Module 3: Firing Dynamics.

Consolidates: Excitability (F-I curve), Burst Analysis, and Spike Train
Dynamics into one self-contained module.

All registry wrapper functions return::

    {
        "module_used": "firing_dynamics",
        "metrics": { ... flat result keys ... }
    }

References
----------
- Grace, A. A., & Bunney, B. S. (1984). J. Neurosci., 4(11), 2877-2890.
  doi:10.1523/JNEUROSCI.04-11-02877.1984
- Connors, B. W., & Gutnick, M. J. (1990). Trends Neurosci., 13(3), 99-104.
  doi:10.1016/0166-2236(90)90185-D
- Holt, G. R., Softky, W. R., Koch, C., & Douglas, R. J. (1996). J. Neurophysiol.,
  75(5), 1806-1814. doi:10.1152/jn.1996.75.5.1806
- Shao, L.-R., Halvorsrud, R., Borg-Graham, L., & Storm, J. F. (1999).
  J. Physiol., 521(1), 135-146. doi:10.1111/j.1469-7793.1999.00135.x
- Harris, K. D., Hirase, H., Leinekugel, X., Henze, D. A., & Buzsaki, G. (2001).
  Neuron, 32(1), 141-149. doi:10.1016/S0896-6273(01)00447-0
- Shinomoto, S., Shima, K., & Tanji, J. (2003). Neural Comput., 15(12), 2823-2842.
  doi:10.1162/089976603322518759
- Gouwens, N. W., Sorensen, S. A., Berg, J., et al. (2019). Nat. Neurosci.,
  22(7), 1182-1195. doi:10.1038/s41593-019-0417-0
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.stats import linregress

from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.analysis.single_spike import (
    calculate_spike_broadening_ratio,
    calculate_spike_features,
    detect_spikes_threshold,
)
from synaptipy.core.constants import EPSILON_ISI_SUM, EPSILON_ISI_SUM_SQ
from synaptipy.core.results import AnalysisResult, BurstResult

_ORIG_CALCULATE_SPIKE_FEATURES = calculate_spike_features


def _feature_half_width(feature: Any) -> Optional[float]:
    """Extract ``half_width`` from either a ``SingleSpikeResult`` object or a dict."""
    val = feature.get("half_width") if isinstance(feature, dict) else getattr(feature, "half_width", None)
    return float(val) if val is not None else None


log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Excitability (F-I Curve)
# ---------------------------------------------------------------------------


def _extract_single_fi_sweep_metrics(
    data: np.ndarray,
    time: np.ndarray,
    threshold: float,
    refractory_ms: float,
    step_duration_s: Optional[float] = None,
) -> Tuple[int, float, float, float, float]:
    """Extract ``(count, step_freq_hz, inst_isi_freq_hz, adaptation_ratio, broadening_index)`` for one sweep."""
    dt = float(time[1] - time[0]) if len(time) > 1 else 1e-4
    sampling_rate = 1.0 / dt if dt > 0 else 10000.0
    refractory_samples = int((refractory_ms / 1000.0) * sampling_rate)
    result = detect_spikes_threshold(data, time, threshold, refractory_samples)
    count = len(result.spike_indices) if result.spike_indices is not None else 0

    sweep_dur = (
        float(step_duration_s)
        if (step_duration_s is not None and float(step_duration_s) > 0.0)
        else (float(time[-1] - time[0]) if len(time) > 1 else 0.0)
    )
    step_freq = (count / sweep_dur) if sweep_dur > 0.0 else 0.0
    inst_freq = (
        float(result.mean_frequency)
        if (count >= 2 and result.mean_frequency is not None and np.isfinite(result.mean_frequency))
        else 0.0
    )

    adapt_ratio = float("nan")
    if count >= 3 and result.spike_times is not None:
        isis = np.diff(result.spike_times)
        if isis[0] > 1e-6:
            adapt_ratio = float(np.clip(isis[-1] / isis[0], 0.0, 1000.0))

    broadening_idx = float("nan")
    if count >= 2 and result.spike_indices is not None and len(result.spike_indices) >= 2:
        try:
            if calculate_spike_features is _ORIG_CALCULATE_SPIKE_FEATURES:
                broadening_idx = calculate_spike_broadening_ratio(data, time, result.spike_indices)
            else:
                features = calculate_spike_features(data, time, result.spike_indices)
                widths = [_feature_half_width(f) for f in features]
                valid_widths = [w for w in widths if w is not None and not np.isnan(w) and w > 0]
                if len(valid_widths) >= 2:
                    broadening_idx = float(valid_widths[-1] / valid_widths[0])
        except (ValueError, TypeError, IndexError):
            pass
    return count, step_freq, inst_freq, adapt_ratio, broadening_idx


def _group_fi_replicate_steps(
    current_steps: List[float],
    spike_counts: List[int],
    frequencies: List[float],
    inst_frequencies: List[float],
    adaptation_ratios: List[float],
    broadening_indices: List[float],
) -> Tuple[List[float], List[Any], List[float], List[float], List[float], List[float]]:
    """Group and average replicate F-I sweeps sharing an equivalent current step."""
    from synaptipy.core.analysis.protocol_averaging import cluster_step_indices

    clusters, _ = cluster_step_indices(current_steps, clamp_mode="current_clamp")
    if all(len(grp) == 1 for grp in clusters):
        return (
            [float(c) for c in current_steps],
            list(spike_counts),
            list(frequencies),
            list(inst_frequencies),
            list(adaptation_ratios),
            list(broadening_indices),
        )

    g_curr: List[float] = []
    g_cnt: List[Any] = []
    g_freq: List[float] = []
    g_inst: List[float] = []
    g_adapt: List[float] = []
    g_broad: List[float] = []
    for grp in clusters:
        c_vals = [float(current_steps[i]) for i in grp if np.isfinite(float(current_steps[i]))]
        cnt_vals = [spike_counts[i] for i in grp]
        mean_cnt = float(np.mean(cnt_vals))
        g_curr.append(float(np.mean(c_vals)) if c_vals else float("nan"))
        g_cnt.append(int(round(mean_cnt)) if abs(mean_cnt - round(mean_cnt)) < 1e-9 else mean_cnt)
        g_freq.append(float(np.mean([frequencies[i] for i in grp])))
        g_inst.append(float(np.mean([inst_frequencies[i] for i in grp])))
        ad_v = [adaptation_ratios[i] for i in grp if np.isfinite(adaptation_ratios[i])]
        br_v = [broadening_indices[i] for i in grp if np.isfinite(broadening_indices[i])]
        g_adapt.append(float(np.mean(ad_v)) if ad_v else float("nan"))
        g_broad.append(float(np.mean(br_v)) if br_v else float("nan"))
    return g_curr, g_cnt, g_freq, g_inst, g_adapt, g_broad


def calculate_fi_curve(  # noqa: C901
    sweeps: List[np.ndarray],
    time_vectors: List[np.ndarray],
    current_steps: Optional[List[float]] = None,
    threshold: float = -20.0,
    refractory_ms: float = 2.0,
    step_duration_s: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Calculate F-I Curve properties from a set of sweeps using uniform stimulus-step rate.

    Primary ``frequencies`` and ``fi_slope`` use uniform stimulus-epoch rate
    ``count / step_duration_s`` across all steps (0, 1, >=2, and depolarization
    block), while ``instantaneous_isi_frequencies`` reports ``(count - 1)/(t_last - t_first)``
    separately without mixing estimators.
    """
    num_sweeps = len(sweeps)
    if num_sweeps == 0:
        return {"error": "No sweeps provided"}

    if current_steps is None:
        log.warning("Current steps not provided. Using sweep indices as proxy for current steps.")
        current_steps = list(range(num_sweeps))

    if len(current_steps) != num_sweeps:
        log.warning(f"Mismatch between sweeps ({num_sweeps}) and current_steps ({len(current_steps)}). Truncating.")
        min_len = min(num_sweeps, len(current_steps))
        sweeps = sweeps[:min_len]
        time_vectors = time_vectors[:min_len]
        current_steps = current_steps[:min_len]

    raw_counts: List[int] = []
    raw_step_freqs: List[float] = []
    raw_inst_freqs: List[float] = []
    raw_adapt: List[float] = []
    raw_broad: List[float] = []

    for data, time in zip(sweeps, time_vectors):
        cnt, step_f, inst_f, ad_r, br_i = _extract_single_fi_sweep_metrics(
            data, time, threshold, refractory_ms, step_duration_s=step_duration_s
        )
        raw_counts.append(cnt)
        raw_step_freqs.append(step_f)
        raw_inst_freqs.append(inst_f)
        raw_adapt.append(ad_r)
        raw_broad.append(br_i)

    (
        grouped_currents,
        spike_counts,
        frequencies,
        inst_frequencies,
        adaptation_ratios,
        broadening_indices,
    ) = _group_fi_replicate_steps(list(current_steps), raw_counts, raw_step_freqs, raw_inst_freqs, raw_adapt, raw_broad)
    window_frequencies = list(frequencies)

    sorted_indices = np.argsort(grouped_currents)
    sorted_currents = np.array(grouped_currents, dtype=float)[sorted_indices]
    sorted_counts = np.array(spike_counts, dtype=float)[sorted_indices]
    sorted_freqs = np.array(frequencies, dtype=float)[sorted_indices]

    rheobase_pa = None
    rheobase_idx = -1
    has_non_negative_steps = bool(len(sorted_currents) > 0 and np.any(sorted_currents >= -1e-9))
    for i, count in enumerate(sorted_counts):
        if count > 0 and (not has_non_negative_steps or float(sorted_currents[i]) >= -1e-9):
            rheobase_pa = float(sorted_currents[i])
            rheobase_idx = i
            break

    fi_slope = None
    fi_intercept = None
    r_squared = None
    fi_p_value = None
    fi_slope_se = None
    if rheobase_idx != -1 and rheobase_idx < len(sorted_counts) - 1:
        valid_slice = slice(rheobase_idx, None)
        x = sorted_currents[valid_slice]
        y = sorted_freqs[valid_slice]
        peak_idx = int(np.argmax(y)) + 1
        x = x[:peak_idx]
        y = y[:peak_idx]
        if len(x) >= 2 and np.ptp(x) > 1e-9:
            try:
                slope, _intercept, r_value, p_value, std_err = linregress(x, y)
                fi_slope = float(slope)
                fi_intercept = float(_intercept)
                r_squared = float(r_value**2)
                fi_p_value = float(p_value)
                fi_slope_se = float(std_err)
            except (ValueError, TypeError) as e:
                log.warning(f"Linear regression failed: {e}")

    return {
        "rheobase_pa": rheobase_pa,
        "fi_slope": fi_slope,
        "fi_intercept": fi_intercept,
        "fi_r_squared": r_squared,
        "fi_p_value": fi_p_value,
        "fi_slope_se": fi_slope_se,
        "max_freq": float(np.max(frequencies)) if frequencies else 0.0,
        "max_instantaneous_freq_hz": float(np.max(inst_frequencies)) if inst_frequencies else 0.0,
        "spike_counts": spike_counts,
        "frequencies": frequencies,
        "window_frequencies": window_frequencies,
        "instantaneous_isi_frequencies": inst_frequencies,
        "adaptation_ratios": adaptation_ratios,
        "broadening_indices": broadening_indices,
        "current_steps": grouped_currents,
    }


def _collect_fi_spike_markers(
    sweeps: List[np.ndarray],
    time_vectors: List[np.ndarray],
    threshold: float,
    refractory_ms: float,
) -> tuple:
    """Collect pooled per-sweep detected spike peak timestamps and voltages for main-plot F-I display."""
    sp_times: List[float] = []
    sp_peaks: List[float] = []
    for d_sw, t_sw in zip(sweeps, time_vectors):
        if d_sw is None or t_sw is None or len(d_sw) < 2 or len(t_sw) != len(d_sw):
            continue
        dt = float(t_sw[1] - t_sw[0])
        fs = 1.0 / dt if dt > 0 else 10000.0
        ref_samples = int((float(refractory_ms) / 1000.0) * fs)
        res = detect_spikes_threshold(d_sw, t_sw, float(threshold), ref_samples)
        if res.spike_times is not None and res.spike_indices is not None and len(res.spike_indices) > 0:
            sp_times.extend(np.asarray(res.spike_times, dtype=float).tolist())
            sp_peaks.extend(np.asarray(d_sw, dtype=float)[np.asarray(res.spike_indices, dtype=int)].tolist())
    return sp_times, sp_peaks


@AnalysisRegistry.register(
    "excitability_analysis",
    label="Excitability",
    requires_multi_trial=True,
    expects_list=True,
    plots=[
        {"type": "vlines", "data": "_fi_window_bounds_s", "color": "#2ca02c", "alpha": 165, "width": 1.4},
        {"type": "hlines", "data": ["_fi_threshold_mv"], "color": "#d62728", "styles": ["dash"]},
        {"type": "markers", "x": "_fi_spike_times", "y": "_fi_spike_peaks", "role": "primary"},
        {
            "type": "popup_xy",
            "title": "F-I Curve",
            "x": "current_steps",
            "y": "frequencies",
            "x_label": "Current (pA)",
            "y_label": "Frequency (Hz)",
            "slope_key": "fi_slope",
            "intercept_key": "fi_intercept",
            "r2_key": "fi_r_squared",
        },
    ],
    ui_params=[
        {
            "name": "threshold",
            "label": "Threshold (mV):",
            "type": "float",
            "default": -20.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "start_current",
            "label": "Start Current (pA):",
            "type": "float",
            "default": 0.0,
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
            "name": "refractory_ms",
            "label": "Refractory (ms):",
            "type": "float",
            "default": 2.0,
            "min": 0.0,
            "max": 1000.0,
            "decimals": 2,
        },
        {
            "name": "analysis_start_s",
            "label": "Analysis Start (s):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Clip each sweep to this start time before counting spikes.",
        },
        {
            "name": "analysis_end_s",
            "label": "Analysis End (s):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Clip each sweep to this end time before counting spikes (0.0 = full sweep).",
        },
    ],
)
def run_excitability_analysis_wrapper(  # noqa: C901
    data_list: List[np.ndarray], time_list: List[np.ndarray], sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for Excitability Analysis (F-I Curve)."""
    try:
        threshold = kwargs.get("threshold", -20.0)
        start_current = kwargs.get("start_current", 0.0)
        step_current = kwargs.get("step_current", 10.0)
        refractory_ms = kwargs.get("refractory_ms", 2.0)
        analysis_start_s = float(kwargs.get("analysis_start_s", 0.0))
        analysis_end_s = float(kwargs.get("analysis_end_s", 0.0))

        if isinstance(data_list, np.ndarray):
            if data_list.ndim == 1:
                data_list = [data_list]
                time_list = [time_list] if isinstance(time_list, np.ndarray) else time_list
            elif data_list.ndim == 2:
                data_list = [data_list[i] for i in range(data_list.shape[0])]
                if isinstance(time_list, np.ndarray) and time_list.ndim == 1:
                    time_list = [time_list for _ in range(len(data_list))]
                elif isinstance(time_list, np.ndarray) and time_list.ndim == 2:
                    time_list = [time_list[i] for i in range(time_list.shape[0])]

        if isinstance(time_list, np.ndarray):
            time_list = [time_list]

        num_sweeps = len(data_list)
        provided_steps = kwargs.get("current_steps")
        manual_step_override = bool(kwargs.get("use_manual_steps", False)) or (
            ("start_current" in kwargs and not np.isclose(float(start_current), 0.0))
            or ("step_current" in kwargs and not np.isclose(float(step_current), 10.0))
        )
        cmd_steps: Optional[List[float]] = None
        cmd_epoch: Optional[tuple] = None
        if "_command_trials" in kwargs:
            from synaptipy.core.analysis.passive_properties import extract_command_step_currents_pa

            cmd_steps, cmd_epoch = extract_command_step_currents_pa(
                kwargs.get("_command_trials"),
                time_list,
                kwargs.get("_command_units"),
            )

        # If no explicit window was set and recorded DAC command waveforms define an active
        # current-injection pulse epoch (< 95% of sweep duration), restrict F-I spike counting
        # and rate normalization to the stimulus pulse epoch rather than silent baseline flanks.
        if (
            analysis_end_s <= analysis_start_s
            and analysis_start_s == 0.0
            and analysis_end_s == 0.0
            and cmd_epoch is not None
            and time_list
            and len(time_list[0]) > 1
        ):
            full_dur = float(time_list[0][-1] - time_list[0][0])
            ep_dur = float(cmd_epoch[1] - cmd_epoch[0])
            if full_dur > 0 and 0.01 <= ep_dur < 0.95 * full_dur:
                analysis_start_s, analysis_end_s = float(cmd_epoch[0]), float(cmd_epoch[1])

        # Clip each sweep to the analysis window when a valid window is set.
        if analysis_end_s > analysis_start_s:
            clipped_data: List[np.ndarray] = []
            clipped_time: List[np.ndarray] = []
            for d, t in zip(data_list, time_list):
                mask = (t >= analysis_start_s) & (t <= analysis_end_s)
                clipped_data.append(d[mask])
                clipped_time.append(t[mask])
            data_list = clipped_data
            time_list = clipped_time

        if provided_steps is not None and len(provided_steps) == num_sweeps:
            current_steps = [float(c) for c in provided_steps]
        elif not manual_step_override and cmd_steps is not None and len(cmd_steps) == num_sweeps:
            current_steps = cmd_steps
        else:
            current_steps = [start_current + i * step_current for i in range(num_sweeps)]

        results = calculate_fi_curve(
            sweeps=data_list,
            time_vectors=time_list,
            current_steps=current_steps,
            threshold=threshold,
            refractory_ms=refractory_ms,
        )

        if "error" in results:
            return {"module_used": "firing_dynamics", "metrics": {"excitability_error": results["error"]}}

        fi_t0 = float(time_list[0][0]) if (time_list and len(time_list[0]) > 0) else 0.0
        fi_t1 = float(time_list[0][-1]) if (time_list and len(time_list[0]) > 0) else 0.0
        skip_ov = bool(kwargs.get("_skip_plot_overlays", False))
        sp_times, sp_peaks = (
            ([], []) if skip_ov else _collect_fi_spike_markers(data_list, time_list, float(threshold), refractory_ms)
        )
        return {
            "module_used": "firing_dynamics",
            "metrics": {
                "rheobase_pa": results["rheobase_pa"],
                "fi_slope": results["fi_slope"],
                "_fi_intercept": results.get("fi_intercept"),
                "fi_intercept": results.get("fi_intercept"),
                "fi_r_squared": results["fi_r_squared"],
                "fi_p_value": results.get("fi_p_value"),
                "fi_slope_se": results.get("fi_slope_se"),
                "max_freq_hz": results["max_freq"],
                "max_instantaneous_freq_hz": results.get("max_instantaneous_freq_hz", 0.0),
                "spike_counts": results["spike_counts"],
                "frequencies": results["frequencies"],
                "window_frequencies": results.get("window_frequencies", results["frequencies"]),
                "instantaneous_isi_frequencies": results.get("instantaneous_isi_frequencies", []),
                "adaptation_ratios": results["adaptation_ratios"],
                "broadening_indices": results.get("broadening_indices", []),
                "current_steps": results["current_steps"],
                "_fi_overlay_starts_s": [fi_t0] if fi_t1 > fi_t0 else [],
                "_fi_overlay_ends_s": [fi_t1] if fi_t1 > fi_t0 else [],
                "_fi_window_bounds_s": [fi_t0, fi_t1] if fi_t1 > fi_t0 else [],
                "_fi_threshold_mv": float(threshold),
                "_fi_spike_times": sp_times,
                "_fi_spike_peaks": sp_peaks,
            },
        }

    except (ValueError, TypeError, KeyError, IndexError) as e:
        log.error(f"Error in run_excitability_analysis_wrapper: {e}", exc_info=True)
        return {"module_used": "firing_dynamics", "metrics": {"excitability_error": str(e)}}


# ---------------------------------------------------------------------------
# Burst Analysis
# ---------------------------------------------------------------------------


def calculate_bursts_logic(
    spike_times: np.ndarray,
    max_isi_start: float = 0.01,
    max_isi_end: float = 0.2,
    min_spikes: int = 2,
    dynamic_burst: bool = False,
    burst_isi_fraction: float = 0.3,
    parameters: Optional[Dict[str, Any]] = None,
    data: Optional[np.ndarray] = None,
    time: Optional[np.ndarray] = None,
) -> BurstResult:
    """
    Detect bursts in a spike train.

    Args:
        spike_times: 1D array of spike times (seconds).
        max_isi_start: Max ISI to start a burst (s). Ignored when dynamic_burst=True.
        max_isi_end: Max ISI to continue a burst (s). Ignored when dynamic_burst=True.
        min_spikes: Minimum spikes per burst.
        dynamic_burst: When True, compute the mean ISI of the whole train and
            define the burst boundary as ``burst_isi_fraction * mean_isi``.
            This abandons hardcoded thresholds in favour of the train's own
            temporal structure.
        burst_isi_fraction: Fraction of mean ISI used as burst boundary when
            ``dynamic_burst=True`` (default 0.3, i.e. 30%).

    Returns:
        BurstResult object.
    """
    if spike_times is None or len(spike_times) < min_spikes:
        return BurstResult(
            value=0,
            unit="bursts",
            is_valid=True,
            burst_count=0,
            spikes_per_burst_avg=0.0,
            burst_duration_avg=0.0,
            burst_freq_hz=0.0,
            bursts=[],
            parameters=parameters or {},
        )

    isis = np.diff(spike_times)

    # Dynamic threshold: fraction of the global mean ISI
    if dynamic_burst and len(isis) >= 1:
        mean_isi = float(np.mean(isis))
        dyn_threshold = burst_isi_fraction * mean_isi
        max_isi_start = dyn_threshold
        max_isi_end = dyn_threshold

    bursts = []
    current_burst: List[float] = []
    in_burst = False

    for i, isi in enumerate(isis):
        if not in_burst:
            if isi <= max_isi_start:
                in_burst = True
                current_burst = [spike_times[i], spike_times[i + 1]]
        else:
            if isi <= max_isi_end:
                current_burst.append(spike_times[i + 1])
            else:
                in_burst = False
                if len(current_burst) >= min_spikes:
                    bursts.append(current_burst)
                current_burst = []

    if in_burst and len(current_burst) >= min_spikes:
        bursts.append(current_burst)

    num_bursts = len(bursts)
    if num_bursts == 0:
        return BurstResult(
            value=0,
            unit="bursts",
            is_valid=True,
            burst_count=0,
            bursts=[],
            parameters=parameters or {},
        )

    spikes_per_burst = [len(b) for b in bursts]
    burst_durations = [b[-1] - b[0] for b in bursts]
    if time is not None and len(time) > 1:
        duration = float(time[-1] - time[0])
    else:
        duration = float(spike_times[-1] - spike_times[0]) if len(spike_times) > 0 else 0.0
    burst_freq = num_bursts / duration if duration > 0 else 0.0

    intra_burst_freqs = []
    for b in bursts:
        dur = b[-1] - b[0]
        if dur > 0:
            intra_burst_freqs.append((len(b) - 1) / dur)
    burst_mean_frequency_hz = float(np.mean(intra_burst_freqs)) if intra_burst_freqs else None

    inter_burst_voltage_mv = _compute_quiescent_inter_burst_voltage(data, time, bursts)

    return BurstResult(
        value=num_bursts,
        unit="bursts",
        is_valid=True,
        burst_count=num_bursts,
        spikes_per_burst_avg=float(np.mean(spikes_per_burst)),
        burst_duration_avg=float(np.mean(burst_durations)),
        burst_freq_hz=burst_freq,
        burst_mean_frequency_hz=burst_mean_frequency_hz,
        inter_burst_voltage_mv=inter_burst_voltage_mv,
        bursts=bursts,
        parameters=parameters or {},
    )


def _compute_quiescent_inter_burst_voltage(
    data: Optional[np.ndarray],
    time: Optional[np.ndarray],
    bursts: List[List[float]],
) -> Optional[float]:
    """Compute sample-count-weighted resting inter-burst potential excluding post-burst spike/AHP tails."""
    if data is None or time is None or len(bursts) <= 1 or len(data) != len(time):
        return None
    weighted_sum = 0.0
    total_samples = 0
    for i in range(len(bursts) - 1):
        end_burst1 = float(bursts[i][-1])
        start_burst2 = float(bursts[i + 1][0])
        gap_s = start_burst2 - end_burst1
        if gap_s <= 0.0:
            continue
        post_ahp_guard = min(0.015, 0.25 * gap_s)
        pre_onset_guard = min(0.005, 0.15 * gap_s)
        q_start = end_burst1 + post_ahp_guard
        q_end = start_burst2 - pre_onset_guard
        mask = (time >= q_start) & (time <= q_end)
        if not np.any(mask):
            mask = (time > end_burst1) & (time < start_burst2)
        if np.any(mask):
            seg = data[mask]
            fin = seg[np.isfinite(seg)]
            if fin.size > 0:
                weighted_sum += float(np.sum(fin))
                total_samples += int(fin.size)
    return float(weighted_sum / total_samples) if total_samples > 0 else None


def analyze_spikes_and_bursts(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    threshold: float,
    max_isi_start: float,
    max_isi_end: float,
    refractory_ms: float = 2.0,
    dynamic_burst: bool = False,
    burst_isi_fraction: float = 0.3,
    parameters: Optional[Dict[str, Any]] = None,
    min_spikes: int = 2,
) -> BurstResult:
    """Detect spikes then detect bursts."""
    refractory_samples = int((refractory_ms / 1000.0) * sampling_rate)
    spike_result = detect_spikes_threshold(data, time, threshold, refractory_samples, parameters=parameters)
    if not spike_result.is_valid:
        return BurstResult(value=0, unit="bursts", is_valid=False, error_message=spike_result.error_message)
    if spike_result.spike_times is None:
        return BurstResult(value=0, unit="bursts", is_valid=True, burst_count=0, bursts=[])
    return calculate_bursts_logic(
        spike_result.spike_times,
        max_isi_start=max_isi_start,
        max_isi_end=max_isi_end,
        min_spikes=min_spikes,
        dynamic_burst=dynamic_burst,
        burst_isi_fraction=burst_isi_fraction,
        parameters=parameters,
        data=data,
        time=time,
    )


@AnalysisRegistry.register(
    "burst_analysis",
    label="Burst",
    ui_params=[
        {
            "name": "threshold",
            "label": "Threshold (mV):",
            "type": "float",
            "default": -20.0,
            "min": -1e9,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "max_isi_start",
            "label": "Max ISI Start (s):",
            "type": "float",
            "default": 0.01,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {
            "name": "max_isi_end",
            "label": "Max ISI End (s):",
            "type": "float",
            "default": 0.1,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
        },
        {"name": "min_spikes", "label": "Min Spikes:", "type": "int", "default": 2, "min": 2, "max": 1000},
        {"name": "dynamic_burst", "label": "Dynamic ISI Threshold", "type": "bool", "default": False},
        {
            "name": "burst_isi_fraction",
            "label": "Burst ISI Fraction:",
            "type": "float",
            "default": 0.3,
            "min": 0.01,
            "max": 1.0,
            "decimals": 2,
            "tooltip": "Spikes are in a burst if ISI < this fraction of the train mean ISI.",
            "visible_when": {"param": "dynamic_burst", "value": True},
        },
        {
            "name": "analysis_start_s",
            "label": "Analysis Start (s):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Clip the trace to this start time before detecting spikes.",
        },
        {
            "name": "analysis_end_s",
            "label": "Analysis End (s):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Clip the trace to this end time before detecting spikes (0.0 = full trace).",
        },
    ],
    plots=[
        {"type": "trace_overlay", "start_time": "_burst_starts_s", "end_time": "_burst_ends_s"},
        {"type": "brackets", "data": "bursts", "color": "r"},
    ],
)
def run_burst_analysis_wrapper(data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs) -> Dict[str, Any]:
    """Wrapper for Burst Analysis."""
    threshold = kwargs.get("threshold", -20.0)
    max_isi_start = kwargs.get("max_isi_start", 0.01)
    max_isi_end = kwargs.get("max_isi_end", 0.1)
    min_spikes = int(kwargs.get("min_spikes", 2))
    dynamic_burst = kwargs.get("dynamic_burst", False)
    burst_isi_fraction = float(kwargs.get("burst_isi_fraction", 0.3))
    analysis_start_s = float(kwargs.get("analysis_start_s", 0.0))
    analysis_end_s = float(kwargs.get("analysis_end_s", 0.0))

    # Clip to analysis window when a valid window is specified.
    if analysis_end_s > analysis_start_s:
        mask = (time >= analysis_start_s) & (time <= analysis_end_s)
        data = data[mask]
        time = time[mask]

    result = analyze_spikes_and_bursts(
        data=data,
        time=time,
        sampling_rate=sampling_rate,
        threshold=threshold,
        max_isi_start=max_isi_start,
        max_isi_end=max_isi_end,
        dynamic_burst=dynamic_burst,
        burst_isi_fraction=burst_isi_fraction,
        parameters=kwargs,
        min_spikes=min_spikes,
    )

    if not result.is_valid:
        return {
            "module_used": "firing_dynamics",
            "metrics": {"burst_count": 0, "bursts": [], "burst_error": result.error_message},
        }

    burst_starts = [float(b[0]) for b in (result.bursts or []) if len(b) >= 2]
    burst_ends = [float(b[-1]) for b in (result.bursts or []) if len(b) >= 2]
    burst_spike_voltages: List[List[float]] = []
    if len(time) > 0 and len(data) == len(time):
        for b in result.bursts or []:
            bs_arr = np.asarray(b, dtype=float)
            si = np.clip(np.searchsorted(time, bs_arr, side="left"), 0, len(time) - 1)
            prev = np.clip(si - 1, 0, len(time) - 1)
            si = np.where(np.abs(time[prev] - bs_arr) < np.abs(time[si] - bs_arr), prev, si)
            burst_spike_voltages.append([float(v) for v in data[si]])
    return {
        "module_used": "firing_dynamics",
        "metrics": {
            "burst_count": result.burst_count,
            "spikes_per_burst_avg": result.spikes_per_burst_avg,
            "burst_duration_avg": result.burst_duration_avg,
            "burst_freq_hz": result.burst_freq_hz,
            "bursts": result.bursts,
            "_burst_spike_voltages": burst_spike_voltages,
            "_burst_starts_s": burst_starts,
            "_burst_ends_s": burst_ends,
            "_result_obj": result,
        },
    }


# ---------------------------------------------------------------------------
# Spike Train Dynamics
# ---------------------------------------------------------------------------


@dataclass
class TrainDynamicsResult(AnalysisResult):
    """Result object for spike train dynamics analysis."""

    spike_count: int = 0
    mean_isi_s: Optional[float] = None
    cv: Optional[float] = None
    cv2: Optional[float] = None
    lv: Optional[float] = None
    adaptation_index: Optional[float] = None
    first_spike_delay_s: Optional[float] = None
    isis: Optional[np.ndarray] = None
    parameters: Dict[str, Any] = field(default_factory=dict)

    def __repr__(self):
        if self.is_valid:
            cv_str = f"{self.cv:.3f}" if self.cv is not None else "N/A"
            lv_str = f"{self.lv:.3f}" if self.lv is not None else "N/A"
            return f"TrainDynamicsResult(Spikes={self.spike_count}, CV={cv_str}, LV={lv_str})"
        return f"TrainDynamicsResult(Error: {self.error_message})"


def calculate_train_dynamics(spike_times: np.ndarray, analysis_start_s: float = 0.0) -> TrainDynamicsResult:
    """
    Compute native spike train statistical metrics.

    Includes Spike Frequency Adaptation (SFA) logic that mirrors established methodologies
    adaptation index methodologies (normalized differences between consecutive ISIs).

    Args:
        spike_times: 1D NumPy array of spike times in seconds.
        analysis_start_s: float, start time of stimulus/analysis window in seconds.

    Returns:
        TrainDynamicsResult object encapsulating calculated dynamics metrics.
    """
    spike_count = len(spike_times)
    first_spike_delay_s = float(spike_times[0] - analysis_start_s) if spike_count > 0 else float(np.nan)

    if spike_count < 2:
        return TrainDynamicsResult(
            value=None,
            unit="",
            is_valid=False,
            error_message="Requires at least 2 spikes for ISI calculations.",
            spike_count=spike_count,
            first_spike_delay_s=first_spike_delay_s,
        )

    raw_isis = np.diff(spike_times)
    isis = raw_isis[raw_isis > 0]
    if len(isis) < 1:
        return TrainDynamicsResult(
            value=None,
            unit="",
            is_valid=False,
            error_message="Requires at least 2 distinct spike timestamps for ISI calculations.",
            spike_count=spike_count,
            first_spike_delay_s=first_spike_delay_s,
        )

    mean_isi = float(np.mean(isis))
    cv = float(np.std(isis) / mean_isi) if mean_isi > 0 else np.nan

    if len(isis) < 2:
        return TrainDynamicsResult(
            value=mean_isi,
            unit="s",
            is_valid=True,
            spike_count=spike_count,
            mean_isi_s=mean_isi,
            cv=cv,
            cv2=np.nan,
            lv=np.nan,
            adaptation_index=np.nan,
            first_spike_delay_s=first_spike_delay_s,
            isis=isis,
        )

    isi_i = isis[:-1]
    isi_next = isis[1:]

    # Guard against division by zero with epsilon comparison
    cv2_denominator = isi_next + isi_i
    cv2_safe_mask = cv2_denominator > EPSILON_ISI_SUM
    cv2_array = np.where(cv2_safe_mask, 2.0 * np.abs(isi_next - isi_i) / cv2_denominator, np.nan)
    cv2_val = float(np.nanmean(cv2_array)) if cv2_safe_mask.any() else np.nan

    lv_denominator_sq = (isi_i + isi_next) ** 2
    lv_safe_mask = lv_denominator_sq > EPSILON_ISI_SUM_SQ
    lv_array = np.where(lv_safe_mask, 3.0 * ((isi_i - isi_next) ** 2) / lv_denominator_sq, np.nan)
    lv_val = float(np.nanmean(lv_array)) if lv_safe_mask.any() else np.nan

    # Adaptation index: mean of (ISI[i+1] - ISI[i]) / (ISI[i+1] + ISI[i])
    adapt_denominator = isi_next + isi_i
    adapt_safe_mask = adapt_denominator > EPSILON_ISI_SUM
    adapt_array = np.where(adapt_safe_mask, (isi_next - isi_i) / adapt_denominator, np.nan)
    adaptation_index = float(np.nanmean(adapt_array)) if adapt_safe_mask.any() else np.nan

    return TrainDynamicsResult(
        value=cv,
        unit="",
        is_valid=True,
        spike_count=spike_count,
        mean_isi_s=mean_isi,
        cv=cv,
        cv2=cv2_val,
        lv=lv_val,
        adaptation_index=adaptation_index,
        first_spike_delay_s=first_spike_delay_s,
        isis=isis,
    )


@AnalysisRegistry.register(
    name="train_dynamics",
    label="Spike Train Dynamics",
    ui_params=[
        {
            "name": "spike_threshold",
            "type": "float",
            "label": "AP Threshold (mV)",
            "default": -20.0,
            "min": -100.0,
            "max": 50.0,
            "step": 1.0,
            "tooltip": "Threshold to detect action potentials. Lower this for blunted or dendritic spikes.",
        },
        {
            "name": "analysis_start_s",
            "label": "Analysis Start (s):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Clip the trace to this start time before detecting spikes.",
        },
        {
            "name": "analysis_end_s",
            "label": "Analysis End (s):",
            "type": "float",
            "default": 0.0,
            "min": 0.0,
            "max": 1e9,
            "decimals": 4,
            "tooltip": "Clip the trace to this end time before detecting spikes (0.0 = full trace).",
        },
    ],
    plots=[
        {"name": "Trace", "type": "trace", "show_spikes": True},
        {"type": "trace_overlay", "start_time": "_train_overlay_starts_s", "end_time": "_train_overlay_ends_s"},
        {
            "type": "popup_xy",
            "title": "ISI Plot",
            "x": "isi_numbers",
            "y": "isi_ms",
            "x_label": "ISI Number",
            "y_label": "ISI (ms)",
        },
    ],
)
def run_train_dynamics_wrapper(  # noqa: C901
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs
) -> Dict[str, Any]:
    """Wrapper for Spike Train Dynamics."""
    from synaptipy.core.analysis.single_spike import _extract_ahp_window_kwargs

    ap_threshold = kwargs.get("spike_threshold", -20.0)
    ap_times = kwargs.get("action_potential_times", None)
    raw_start_s = kwargs.get("analysis_start_s")
    analysis_start_s = float(raw_start_s if raw_start_s is not None else 0.0)
    analysis_end_s = float(kwargs.get("analysis_end_s", 0.0))
    spike_indices = None
    # start_idx tracks the offset of the clipped window within the original
    # time array.  spike_indices returned by detect_spikes_threshold are
    # relative to the clipped subarray; adding start_idx converts them to
    # absolute indices so that show_spikes overlays land on actual peaks.
    start_idx = 0

    full_time = time
    full_data = data
    if analysis_end_s > analysis_start_s:
        mask = (time >= analysis_start_s) & (time <= analysis_end_s)
        start_idx = int(np.searchsorted(time, analysis_start_s)) if mask.any() else 0
        data = data[mask]
        time = time[mask]
        delay_ref_s = analysis_start_s
    else:
        delay_ref_s = (
            analysis_start_s
            if (raw_start_s is not None and analysis_start_s > 0.0)
            else (float(time[0]) if time is not None and len(time) > 0 else 0.0)
        )

    if ap_times is None:
        refractory_samples = max(1, int(0.002 * sampling_rate))
        spike_result = detect_spikes_threshold(
            data, time, threshold=ap_threshold, refractory_samples=refractory_samples
        )
        if spike_result.spike_indices is not None and len(spike_result.spike_indices) > 0:
            spike_indices = spike_result.spike_indices
            ap_times = time[spike_indices]
        else:
            spike_indices = np.array([], dtype=int)
            ap_times = np.array([])
    elif analysis_end_s > analysis_start_s:
        ap_arr = np.asarray(ap_times, dtype=float)
        ap_times = ap_arr[(ap_arr >= analysis_start_s) & (ap_arr <= analysis_end_s)]

    result = calculate_train_dynamics(ap_times, analysis_start_s=delay_ref_s)
    if not result.is_valid:
        delay_ms = (
            float(result.first_spike_delay_s * 1000.0)
            if result.first_spike_delay_s is not None and not np.isnan(result.first_spike_delay_s)
            else float(np.nan)
        )
        return {
            "module_used": "firing_dynamics",
            "metrics": {
                "spike_count": result.spike_count,
                "first_spike_delay_s": result.first_spike_delay_s,
                "first_spike_delay_ms": delay_ms,
                "train_dynamics_error": result.error_message,
            },
        }

    isi_ms = (result.isis * 1000.0).tolist() if result.isis is not None and len(result.isis) > 0 else []
    isi_numbers = list(range(1, len(isi_ms) + 1))

    # Spike broadening index: half_width_last / half_width_first for trains >= 3 spikes
    spike_broadening_index = float(np.nan)
    if spike_indices is not None and len(spike_indices) >= 3:
        try:
            features_list = calculate_spike_features(data, time, spike_indices, **_extract_ahp_window_kwargs(kwargs))
            widths = [_feature_half_width(f) for f in features_list]
            valid_widths = [w for w in widths if w is not None and not np.isnan(w)]
            if len(valid_widths) >= 3:
                spike_broadening_index = (
                    float(valid_widths[-1] / valid_widths[0]) if valid_widths[0] > 0 else float(np.nan)
                )
        except Exception as e:
            log.warning(f"Could not compute spike broadening index: {e}")

    metrics: Dict[str, Any] = {
        "spike_count": result.spike_count,
        "mean_isi_s": result.mean_isi_s,
        "cv": result.cv,
        "cv2": result.cv2,
        "lv": result.lv,
        "adaptation_index": float(result.adaptation_index) if result.adaptation_index is not None else float(np.nan),
        "first_spike_delay_ms": (
            result.first_spike_delay_s * 1000.0 if result.first_spike_delay_s is not None else float(np.nan)
        ),
        "first_isi_ms": float(isi_ms[0]) if len(isi_ms) > 0 else float(np.nan),
        "spike_broadening_index": spike_broadening_index,
        "isi_numbers": isi_numbers,
        "isi_ms": isi_ms,
    }
    if spike_indices is not None:
        # Convert relative (clipped) indices to absolute (full-array) indices
        # so that the show_spikes overlay in metadata_driven.py lands on the
        # actual spike peaks rather than the start of the recording.
        abs_spk = spike_indices + start_idx
        metrics["spike_indices"] = abs_spk
        if full_time is not None and len(full_time) > 1 and len(abs_spk) > 0:
            valid_abs = [int(si) for si in abs_spk if 0 <= int(si) < len(full_time)]
            metrics["spike_times"] = [float(full_time[si]) for si in valid_abs]
            if full_data is not None and len(full_data) == len(full_time):
                metrics["_plot_spike_voltages"] = [float(full_data[si]) for si in valid_abs]
            ft0, ft1 = float(full_time[0]), float(full_time[-1])
            metrics["_train_overlay_starts_s"] = [max(ft0, float(full_time[si]) - 0.002) for si in valid_abs]
            metrics["_train_overlay_ends_s"] = [min(ft1, float(full_time[si]) + 0.004) for si in valid_abs]

    return {"module_used": "firing_dynamics", "metrics": metrics}


# ---------------------------------------------------------------------------
# Module-level tab aggregator
# ---------------------------------------------------------------------------
@AnalysisRegistry.register(
    "firing_dynamics",
    label="Excitability",
    method_selector={
        "Excitability": "excitability_analysis",
        "Burst Analysis": "burst_analysis",
        "Spike Train Dynamics": "train_dynamics",
    },
    ui_params=[],
    plots=[],
)
def firing_dynamics_module(*_args, **_kwargs):
    """Module-level aggregator tab for firing-dynamics analyses."""
    return {}
