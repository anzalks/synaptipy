# src/synaptipy/core/analysis/execution_kernel.py
# -*- coding: utf-8 -*-
"""
Unified Qt-free execution kernel for GUI, BatchAnalysisEngine, and Headless API.

Centralizes parameter resolution (including ``default_by_clamp_mode`` and
Parameter Templates), LJP provenance, Trial QC, per-sweep preprocessing order,
AnalysePPR ``_ensemble_traces`` construction, event-domain digital TTL
aggregation, cross-step waveform guards, pooled per-trial feature aggregation,
and step-aligned cross-file curve construction.
"""

from __future__ import annotations

import copy
import inspect
import logging
import math
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np

from synaptipy.core.analysis.protocol_averaging import (
    aggregate_ttl_traces,
    are_command_steps_uniform,
    cluster_step_indices,
    extract_sweep_command_levels,
    group_replicate_step_sweeps,
    infer_clamp_mode_from_units,
    is_likely_digital_ttl_channel,
)
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.averaging import TimeAlignedAverage, compute_time_aligned_average
from synaptipy.core.data_model import Channel
from synaptipy.core.trial_qc import assess_trial_eligibility
from synaptipy.shared.error_handling import AnalysisError, AnalysisNotConfigured

log = logging.getLogger(__name__)

PER_TRIAL_FEATURES = "per_trial_features"
PHASE_LOCKED_WAVEFORM = "phase_locked_waveform"
MULTI_SWEEP_CURVE = "multi_sweep_curve"

BUILTIN_AGGREGATION_POLICIES: Dict[str, str] = {
    "spike_detection": PER_TRIAL_FEATURES,
    "phase_plane_analysis": PER_TRIAL_FEATURES,
    "single_spike": PER_TRIAL_FEATURES,
    "burst_analysis": PER_TRIAL_FEATURES,
    "train_dynamics": PER_TRIAL_FEATURES,
    "event_detection_threshold": PER_TRIAL_FEATURES,
    "event_detection_deconvolution": PER_TRIAL_FEATURES,
    "synaptic_events": PER_TRIAL_FEATURES,
    "optogenetic_sync": PER_TRIAL_FEATURES,
    "rmp_analysis": PHASE_LOCKED_WAVEFORM,
    "rin_analysis": PHASE_LOCKED_WAVEFORM,
    "tau_analysis": PHASE_LOCKED_WAVEFORM,
    "capacitance_analysis": PHASE_LOCKED_WAVEFORM,
    "sag_ratio_analysis": PHASE_LOCKED_WAVEFORM,
    "passive_properties": PHASE_LOCKED_WAVEFORM,
    "paired_pulse_ratio": PER_TRIAL_FEATURES,
    "stimulus_train_stp": PER_TRIAL_FEATURES,
    "evoked_responses": PER_TRIAL_FEATURES,
    "iv_curve_analysis": MULTI_SWEEP_CURVE,
    "excitability_analysis": MULTI_SWEEP_CURVE,
    "ion_activation": MULTI_SWEEP_CURVE,
    "ion_inactivation": MULTI_SWEEP_CURVE,
    "ion_dynamic_kinetics": MULTI_SWEEP_CURVE,
    "ion_unitary_pharmacology": MULTI_SWEEP_CURVE,
}

_SUM_INT_KEYS: frozenset = frozenset(
    {
        "spike_count",
        "event_count",
        "burst_count",
        "spikes_ignored_count",
        "stimulus_count",
        "Success Count",
        "Failure Count",
        "failure_count",
        "valid_pulse_count",
        "pulse_count",
    }
)

_SUM_FLOAT_KEYS: frozenset = frozenset({"total_auc"})

_CONCAT_ARRAY_KEYS: Tuple[str, ...] = (
    "spike_indices",
    "spike_times",
    "spike_voltages",
    "spike_amplitudes",
    "thresholds",
    "half_widths",
    "max_dvdt",
    "min_dvdt",
    "rise_times",
    "decay_times",
    "fahp_depths",
    "mahp_depths",
    "adp_amplitudes",
    "overshoots",
    "_plot_spike_voltages",
    "_threshold_times",
    "_plot_threshold_voltages",
    "_ahp_times",
    "_plot_ahp_voltages",
    "threshold_vals",
    "_thresh_marker_v",
    "_thresh_marker_dvdt",
    "_max_dvdt_marker_v",
    "_max_dvdt_marker_dvdt",
    "event_times",
    "peak_times",
    "_event_times",
    "_event_peaks",
    "_ap_event_times",
    "_ap_event_peaks",
    "_peak_times",
    "_peak_amps",
    "event_peaks",
    "event_baselines",
    "event_amplitudes",
    "event_local_amplitudes",
    "event_fitted_amplitudes",
    "event_onset_times_s",
    "event_end_times_s",
    "event_onset_to_peak_ms",
    "event_stim_onsets_s",
    "event_stim_to_peak_ms",
    "event_rise_times_ms",
    "event_tau_rise_ms",
    "event_decay_times_ms",
    "event_tau_decay_ms",
    "event_tau_weighted_ms",
    "event_tau_fast_ms",
    "event_tau_slow_ms",
    "event_fwhm_ms",
    "event_aucs",
    "event_charges",
    "event_types",
    "_separated_spike_times",
    "_separated_spike_peaks",
    "separated_spike_times",
    "separated_spike_peaks",
    "separated_spike_thresholds",
    "separated_spike_amplitudes",
    "separated_spike_stim_to_peak_ms",
    "separated_spike_falloff_taus_ms",
    "separated_spike_half_widths_ms",
    "separated_spike_aucs",
    "response_amplitudes",
    "stimulus_onsets",
    "_stim_onsets",
)


def apply_builtin_aggregation_policies(registry_cls: Any) -> None:
    """Attach canonical ``aggregation_policy`` metadata to all supplied built-in analyses."""
    for name, policy in BUILTIN_AGGREGATION_POLICIES.items():
        if name in getattr(registry_cls, "_metadata", {}):
            meta = registry_cls._metadata[name]
            meta.setdefault("aggregation_policy", policy)
        if name in getattr(registry_cls, "_original_metadata", {}):
            registry_cls._original_metadata[name].setdefault("aggregation_policy", policy)


def expects_multi_trial_list(meta: Dict[str, Any]) -> bool:
    """Return True when registry metadata declares a multi-trial sweep-list contract."""
    batch_cfg = meta.get("batch_config") if isinstance(meta.get("batch_config"), dict) else {}
    return bool(
        meta.get("expects_list", False)
        or meta.get("requires_multi_trial", False)
        or batch_cfg.get("expects_list", False)
    )


def get_aggregation_policy(analysis_name: str, meta: Optional[Dict[str, Any]] = None) -> str:
    """Resolve the effective biophysical aggregation policy for *analysis_name*."""
    eff_meta = meta if isinstance(meta, dict) else (AnalysisRegistry.get_metadata(analysis_name) or {})
    declared = eff_meta.get("aggregation_policy") or BUILTIN_AGGREGATION_POLICIES.get(analysis_name)
    if declared in (PER_TRIAL_FEATURES, PHASE_LOCKED_WAVEFORM, MULTI_SWEEP_CURVE):
        return str(declared)
    return MULTI_SWEEP_CURVE if expects_multi_trial_list(eff_meta) else PHASE_LOCKED_WAVEFORM


def func_accepts_var_kwargs(func: Optional[Callable]) -> bool:
    """Return True when *func* accepts arbitrary ``**kwargs``."""
    if func is None:
        return False
    try:
        sig = inspect.signature(func)
        return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    except (TypeError, ValueError):
        return False


def _pipeline_steps_have_ljp(pipeline: Optional[Any]) -> bool:
    """Return True when an active ``SignalProcessingPipeline`` includes a non-zero LJP step."""
    if pipeline is None or not hasattr(pipeline, "get_steps"):
        return False
    for step in pipeline.get_steps():
        if not isinstance(step, dict):
            continue
        if str(step.get("type", "")).strip().lower() in ("ljp", "ljp_correction"):
            val = step.get("ljp_mv", step.get("ljp_correction_mv", step.get("offset_mv", 0.0)))
            if abs(float(val or 0.0)) > 1e-12:
                return True
    return False


def recording_has_upstream_ljp(
    recording: Optional[Any],
    pipeline: Optional[Any] = None,
    context: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return True when *recording*, *pipeline*, or batch *context* already subtracted LJP."""
    if isinstance(context, dict) and bool(context.get("ljp_applied")):
        return True
    if _pipeline_steps_have_ljp(pipeline):
        return True
    if recording is None:
        return False
    rec_meta = getattr(recording, "metadata", None)
    if isinstance(rec_meta, dict) and abs(float(rec_meta.get("ljp_applied_mv", 0.0) or 0.0)) > 1e-12:
        return True
    history = list(getattr(recording, "preprocessing_history", None) or [])
    if isinstance(rec_meta, dict) and isinstance(rec_meta.get("processing_history"), list):
        history.extend(rec_meta["processing_history"])
    for entry in history:
        if not isinstance(entry, dict):
            continue
        op = str(entry.get("operation") or entry.get("step_name") or entry.get("type") or "").strip().lower()
        sub = entry.get("parameters") if isinstance(entry.get("parameters"), dict) else entry
        val = sub.get("ljp_mv", sub.get("ljp_correction_mv", sub.get("offset_mv", 0.0)))
        if op in ("ljp", "ljp_correction", "apply_ljp_correction") or abs(float(val or 0.0)) > 1e-12:
            return True
    return False


def _factory_default_for_param(analysis_name: str, param_name: str) -> Tuple[bool, Any]:
    """Look up original factory default for *(analysis_name, param_name)* before template overrides."""
    orig_meta = getattr(AnalysisRegistry, "_original_metadata", {}).get(analysis_name, {})
    for item in orig_meta.get("ui_params", []) or []:
        if isinstance(item, dict) and item.get("name") == param_name and "default" in item:
            return True, item["default"]
    return False, None


def _apply_ui_and_clamp_defaults(
    analysis_name: str,
    meta: Dict[str, Any],
    clamp_mode: Optional[str],
    caller_keys: Set[str],
) -> Dict[str, Any]:
    """Populate registry ``ui_params`` defaults with clamp-mode-specific overrides when unedited."""
    resolved: Dict[str, Any] = {}
    for ui_p in meta.get("ui_params", []) or []:
        if not isinstance(ui_p, dict) or "name" not in ui_p or "default" not in ui_p:
            continue
        p_name = str(ui_p["name"])
        cur_default = copy.deepcopy(ui_p["default"])
        by_mode = ui_p.get("default_by_clamp_mode")
        if clamp_mode and p_name not in caller_keys and isinstance(by_mode, dict) and clamp_mode in by_mode:
            has_orig, orig_val = _factory_default_for_param(analysis_name, p_name)
            if not has_orig or cur_default == orig_val:
                cur_default = copy.deepcopy(by_mode[clamp_mode])
        resolved[p_name] = cur_default
    return resolved


def _should_forward_channel_units(
    analysis_func: Optional[Callable],
    meta: Dict[str, Any],
    accepts_kw: bool,
) -> bool:
    """Return True when *analysis_func* accepts ``channel_units`` explicitly or via ``**kwargs``."""
    if analysis_func is None:
        return False
    try:
        sig = inspect.signature(analysis_func)
        declares_u = bool(meta.get("ui_params") or meta.get("supported_channel_units"))
        return "channel_units" in sig.parameters or (accepts_kw and declares_u)
    except (TypeError, ValueError):
        return False


def _inject_units_and_provenance(
    analysis_name: str,
    analysis_func: Optional[Callable],
    meta: Dict[str, Any],
    run_params: Dict[str, Any],
    channel_units: str,
    recording: Optional[Any],
    pipeline: Optional[Any],
    context: Optional[Dict[str, Any]],
    session_ljp_mv: Optional[float],
    skip_plot_overlays: bool,
) -> None:
    """Inject physical units, LJP flags, session LJP, and batch overlay skip flags onto *run_params*."""
    units_clean = str(channel_units or "").strip()
    accepts_kw = func_accepts_var_kwargs(analysis_func)
    if units_clean and units_clean != "unknown":
        if analysis_name == "rin_analysis":
            run_params.setdefault("units", units_clean)
        if "channel_units" not in run_params and _should_forward_channel_units(analysis_func, meta, accepts_kw):
            run_params["channel_units"] = units_clean

    if not accepts_kw:
        return
    if recording_has_upstream_ljp(recording, pipeline=pipeline, context=context):
        run_params.setdefault("_ljp_already_applied", True)
    if session_ljp_mv is not None and math.isfinite(float(session_ljp_mv)):
        run_params.setdefault("_session_ljp_mv", float(session_ljp_mv))
    is_core_fn = getattr(analysis_func, "__module__", "").startswith("synaptipy.core.analysis.")
    if skip_plot_overlays and "_skip_plot_overlays" not in run_params and is_core_fn:
        run_params["_skip_plot_overlays"] = True


def resolve_execution_params(
    analysis_name: str,
    analysis_func: Optional[Callable],
    meta: Optional[Dict[str, Any]],
    channel_units: str,
    caller_params: Optional[Dict[str, Any]] = None,
    *,
    recording: Optional[Any] = None,
    pipeline: Optional[Any] = None,
    context: Optional[Dict[str, Any]] = None,
    session_ljp_mv: Optional[float] = None,
    skip_plot_overlays: bool = False,
) -> Dict[str, Any]:
    """Canonical parameter resolver shared across GUI, BatchAnalysisEngine, and Headless execution."""
    eff_meta = meta if isinstance(meta, dict) else (AnalysisRegistry.get_metadata(analysis_name) or {})
    caller_dict = dict(caller_params) if caller_params else {}
    clamp_mode = infer_clamp_mode_from_units(channel_units)
    run_params = _apply_ui_and_clamp_defaults(analysis_name, eff_meta, clamp_mode, set(caller_dict.keys()))
    for k, v in caller_dict.items():
        run_params[k] = copy.deepcopy(v)
    if (
        skip_plot_overlays
        and analysis_name == "ion_inactivation"
        and bool(run_params.get("use_cached_activation", True))
        and "act_v_half_mv" not in caller_dict
        and "act_k_mv" not in caller_dict
    ):
        run_params.pop("act_v_half_mv", None)
        run_params.pop("act_k_mv", None)
    _inject_units_and_provenance(
        analysis_name,
        analysis_func,
        eff_meta,
        run_params,
        channel_units,
        recording,
        pipeline,
        context,
        session_ljp_mv,
        skip_plot_overlays,
    )
    return run_params


def extract_recording_command_levels(
    channel: Any,
    trial_indices: Sequence[int],
    recording: Optional[Any] = None,
) -> Optional[np.ndarray]:
    """Extract canonical (`pA` or `mV`) command step levels for *trial_indices* from DAC or ABF epochs."""
    if len(trial_indices) < 2:
        return None
    raw_cmd = getattr(channel, "current_data_trials", None) or []
    times: List[np.ndarray] = []
    cmds: List[np.ndarray] = []
    if raw_cmd:
        for idx in trial_indices:
            if 0 <= idx < len(raw_cmd) and raw_cmd[idx] is not None:
                cmds.append(np.asarray(raw_cmd[idx], dtype=float))
                t_v = channel.get_relative_time_vector(idx) if hasattr(channel, "get_relative_time_vector") else None
                if t_v is not None:
                    times.append(np.asarray(t_v, dtype=float))
        if len(cmds) == len(trial_indices):
            t_arg = times if len(times) == len(cmds) else None
            return extract_sweep_command_levels(cmds, t_arg, units=getattr(channel, "current_units", None))

    rec_meta = getattr(recording, "metadata", None) if recording is not None else None
    if isinstance(rec_meta, dict) and rec_meta.get("abf_epochs"):
        from synaptipy.core.analysis.ion_channels.conditioning import _reconstruct_abf_epoch_trials

        t0 = (
            channel.get_relative_time_vector(trial_indices[0]) if hasattr(channel, "get_relative_time_vector") else None
        )
        n_pts = len(t0) if t0 is not None else 0
        max_idx = max(trial_indices) + 1
        ep_waves = _reconstruct_abf_epoch_trials(
            rec_meta["abf_epochs"],
            max_idx,
            n_pts,
            float(rec_meta.get("abf_holding_level", 0.0) or 0.0),
            int(rec_meta.get("abf_pre_epoch_samples", 0) or 0),
        )
        if len(ep_waves) >= max_idx:
            sel_ep = [ep_waves[i] for i in trial_indices]
            sel_t = [t0 for _ in trial_indices] if t0 is not None else None
            return extract_sweep_command_levels(sel_ep, sel_t)
    return None


def _extract_recording_holding_levels(
    channel: Any,
    trial_indices: Sequence[int],
    recording: Optional[Any] = None,
) -> Optional[np.ndarray]:
    """Extract canonical (`pA` or `mV`) pre-step holding levels (first 10% of each sweep) for RMP checks."""
    if len(trial_indices) < 2:
        return None
    raw_cmd = getattr(channel, "current_data_trials", None) or []
    if raw_cmd:
        u_low = str(getattr(channel, "current_units", "") or "").strip().lower()
        scale = 1000.0 if u_low in ("na", "v") else (1e6 if u_low in ("ua", "\u03bca", "kv") else 1.0)
        holds: List[float] = []
        for idx in trial_indices:
            if 0 <= idx < len(raw_cmd) and raw_cmd[idx] is not None:
                arr = np.asarray(raw_cmd[idx], dtype=float)
                n_pre = max(1, min(len(arr), int(round(0.10 * len(arr)))))
                fin = arr[:n_pre][np.isfinite(arr[:n_pre])]
                holds.append(float(np.median(fin)) * scale if fin.size > 0 else 0.0)
        if len(holds) == len(trial_indices):
            return np.asarray(holds, dtype=float)
    rec_meta = getattr(recording, "metadata", None) if recording is not None else None
    if isinstance(rec_meta, dict) and "abf_holding_level" in rec_meta:
        hold_v = float(rec_meta.get("abf_holding_level", 0.0) or 0.0)
        return np.full(len(trial_indices), hold_v, dtype=float)
    return None


def enforce_uniform_command_for_waveform_average(
    channel: Any,
    trial_indices: Sequence[int],
    recording: Optional[Any] = None,
    analysis_name: str = "",
) -> None:
    """Refuse single-trace waveform averaging across distinct stepped protocol commands."""
    if len(trial_indices) < 2:
        return
    if analysis_name == "rmp_analysis":
        levels = _extract_recording_holding_levels(channel, trial_indices, recording=recording)
    else:
        levels = extract_recording_command_levels(channel, trial_indices, recording=recording)
    clamp_mode = infer_clamp_mode_from_units(getattr(channel, "units", None))
    uniform, span, tol = are_command_steps_uniform(levels, clamp_mode=clamp_mode)
    if not uniform:
        unit_lbl = "pA" if clamp_mode == "current_clamp" else ("mV" if clamp_mode == "voltage_clamp" else "units")
        target_lbl = f" for '{analysis_name}'" if analysis_name else ""
        raise AnalysisNotConfigured(
            f"Cannot average waveforms across a stepped protocol{target_lbl} "
            f"(command step span {span:.2f} {unit_lbl} exceeds {tol:.2f} {unit_lbl} tolerance). "
            "Select an individual trial or use a multi-sweep curve analysis."
        )


def build_preprocessed_average(
    channel: Channel,
    candidate_indices: Sequence[int],
    *,
    excluded_trials: Optional[Iterable[int]] = None,
    pipeline: Optional[Any] = None,
    sampling_rate: Optional[float] = None,
    extend_ragged_tail: bool = False,
) -> Tuple[TimeAlignedAverage, List[Tuple[int, np.ndarray, np.ndarray]]]:
    """Run ``Trial QC -> Per-Sweep Preprocessing -> Time-Aligned Average`` without order inversion."""
    fs = float(sampling_rate or getattr(channel, "sampling_rate", 0.0) or 10000.0)
    excluded_set = {int(i) for i in (excluded_trials or ())}
    has_pipe = bool(pipeline is not None and hasattr(pipeline, "get_steps") and pipeline.get_steps())

    raw_traces: List[Any] = []
    raw_times: List[Any] = []
    indices: List[int] = []
    unloaded: List[int] = []
    is_lazy = getattr(channel, "loader", None) is not None

    try:
        for idx in candidate_indices:
            idx_i = int(idx)
            if is_lazy and (idx_i >= len(channel.data_trials) or channel.data_trials[idx_i] is None):
                unloaded.append(idx_i)
            d_raw = channel.get_data(idx_i)
            t_raw = channel.get_relative_time_vector(idx_i)
            decision = assess_trial_eligibility(d_raw, t_raw, idx_i, manually_excluded=excluded_set)
            if decision.included and d_raw is not None and t_raw is not None:
                d_arr = np.array(d_raw, dtype=float, copy=True)
                t_arr = np.array(t_raw, dtype=float, copy=True)
                if has_pipe and pipeline is not None:
                    try:
                        proc = pipeline.process(d_arr, fs, time_vector=t_arr, trial_index=idx_i, units=channel.units)
                    except TypeError:
                        proc = pipeline.process(d_arr, fs, time_vector=t_arr, trial_index=idx_i)
                    if proc is not None:
                        d_arr = np.asarray(proc, dtype=float)
                raw_traces.append(d_arr)
                raw_times.append(t_arr)
            else:
                raw_traces.append(d_raw)
                raw_times.append(t_raw)
            indices.append(idx_i)
    finally:
        for u_idx in unloaded:
            if hasattr(channel, "evict_loaded_trial"):
                channel.evict_loaded_trial(u_idx)

    avg = compute_time_aligned_average(
        raw_traces,
        raw_times,
        trial_indices=indices,
        manually_excluded=excluded_set,
        extend_ragged_tail=extend_ragged_tail,
    )
    included_set = set(avg.included_indices)
    conditioned_sweeps = [
        (idx_i, np.asarray(tr, dtype=float), np.asarray(tm, dtype=float))
        for idx_i, tr, tm in zip(indices, raw_traces, raw_times)
        if idx_i in included_set and tr is not None and tm is not None
    ]
    return avg, conditioned_sweeps


def _load_channel_traces_safe(
    channel: Channel,
    indices: Sequence[int],
) -> Tuple[List[np.ndarray], List[np.ndarray]]:
    """Load *(traces, times)* across *indices*, evicting transiently loaded lazy sweeps afterwards."""
    traces: List[np.ndarray] = []
    times: List[np.ndarray] = []
    unloaded: List[int] = []
    is_lazy = getattr(channel, "loader", None) is not None
    try:
        for idx in indices:
            idx_i = int(idx)
            if is_lazy and (idx_i >= len(channel.data_trials) or channel.data_trials[idx_i] is None):
                unloaded.append(idx_i)
            d_tr = channel.get_data(idx_i)
            t_tr = channel.get_relative_time_vector(idx_i)
            if d_tr is not None and t_tr is not None and len(d_tr) > 0:
                traces.append(np.array(d_tr, dtype=float, copy=True))
                times.append(np.array(t_tr, dtype=float, copy=True))
    finally:
        for u_idx in unloaded:
            if hasattr(channel, "evict_loaded_trial"):
                channel.evict_loaded_trial(u_idx)
    return traces, times


def build_secondary_average_or_ttl(
    sec_channel: Channel,
    included_indices: Sequence[int],
    target_time: np.ndarray,
    *,
    param_name: Optional[str] = None,
    ttl_threshold: float = 2.5,
    extend_ragged_tail: bool = False,
) -> Tuple[Optional[np.ndarray], List[str]]:
    """Aggregate a secondary channel across *included_indices* (event-domain for TTL, time-aligned for analog)."""
    if sec_channel is None or not included_indices:
        return None, []
    traces, times = _load_channel_traces_safe(sec_channel, included_indices)
    if not traces:
        return None, []
    if is_likely_digital_ttl_channel(getattr(sec_channel, "name", None), param_name, traces[0]):
        synth, _, warns = aggregate_ttl_traces(traces, times, target_time, threshold=ttl_threshold)
        return synth, warns

    avg_sec = compute_time_aligned_average(traces, times, extend_ragged_tail=extend_ragged_tail)
    if avg_sec.is_empty or avg_sec.data is None or avg_sec.time is None:
        return None, []
    if avg_sec.data.shape != target_time.shape and avg_sec.time.size >= 2 and target_time.size >= 1:
        return np.interp(target_time, avg_sec.time, avg_sec.data), []
    return avg_sec.data, []


def _slice_row_for_ensemble(arr: np.ndarray, target_len: int, win_offset: int) -> Optional[np.ndarray]:
    """Slice *arr* to *target_len* at *win_offset* when all samples are finite."""
    a_f = np.asarray(arr, dtype=np.float64)
    if len(a_f) == target_len and np.all(np.isfinite(a_f)):
        return a_f
    if win_offset >= 0 and (win_offset + target_len) <= len(a_f):
        sl = a_f[win_offset : win_offset + target_len]
        if np.all(np.isfinite(sl)):
            return sl
    return None


def _stack_preconditioned_ensemble(
    sweeps: Sequence[np.ndarray],
    target_len: int,
    win_offset: int,
    max_sweeps: int,
) -> Optional[np.ndarray]:
    """Stack preconditioned sweeps when at least two finite rows match *target_len*."""
    rows = []
    for arr in list(sweeps)[:max_sweeps]:
        if arr is None:
            continue
        sl = _slice_row_for_ensemble(arr, target_len, win_offset)
        if sl is not None:
            rows.append(sl)
    return np.vstack(rows) if len(rows) >= 2 else None


def _apply_pipeline_to_sweep(
    arr: np.ndarray,
    tv: Optional[np.ndarray],
    idx_i: int,
    fs: float,
    units: Any,
    pipeline: Optional[Any],
) -> np.ndarray:
    """Apply *pipeline* to one sweep when configured."""
    if pipeline is None or tv is None or not hasattr(pipeline, "get_steps") or not pipeline.get_steps():
        return arr
    try:
        proc = pipeline.process(arr, fs, time_vector=tv, trial_index=idx_i, units=units)
    except TypeError:
        proc = pipeline.process(arr, fs, time_vector=tv, trial_index=idx_i)
    return np.asarray(proc, dtype=np.float64) if proc is not None else arr


def _load_qc_ensemble_row(
    channel: Any,
    idx_i: int,
    fs: float,
    target_len: int,
    win_offset: int,
    pipeline: Optional[Any],
) -> Optional[np.ndarray]:
    """Load, QC-gate, preprocess, and window-slice one sweep for AnalysePPR."""
    tr = channel.get_data(idx_i)
    if tr is None:
        return None
    tv = channel.get_relative_time_vector(idx_i) if hasattr(channel, "get_relative_time_vector") else None
    tv_use = tv if tv is not None else np.arange(len(tr)) / fs
    if not assess_trial_eligibility(tr, tv_use, idx_i).included:
        return None
    arr = _apply_pipeline_to_sweep(
        np.array(tr, dtype=np.float64, copy=True), tv, idx_i, fs, getattr(channel, "units", None), pipeline
    )
    return _slice_row_for_ensemble(arr, target_len, win_offset)


def build_analyseppr_ensemble_matrix(
    channel: Any,
    candidate_indices: Sequence[int],
    target_len: int,
    *,
    win_offset: int = 0,
    pipeline: Optional[Any] = None,
    sampling_rate: Optional[float] = None,
    preconditioned_sweeps: Optional[Sequence[np.ndarray]] = None,
    max_sweeps: int = 32,
) -> Optional[np.ndarray]:
    """Construct up to *max_sweeps* QC-passing, preprocessed, window-aligned sibling traces for AnalysePPR."""
    if target_len <= 0:
        return None
    if preconditioned_sweeps:
        pre_mat = _stack_preconditioned_ensemble(preconditioned_sweeps, target_len, win_offset, max_sweeps)
        if pre_mat is not None:
            return pre_mat
    if channel is None:
        return None

    fs = float(sampling_rate or getattr(channel, "sampling_rate", 0.0) or 10000.0)
    rows: List[np.ndarray] = []
    unloaded: List[int] = []
    is_lazy = getattr(channel, "loader", None) is not None
    try:
        for idx in list(candidate_indices)[:max_sweeps]:
            idx_i = int(idx)
            if is_lazy and (idx_i >= len(channel.data_trials) or channel.data_trials[idx_i] is None):
                unloaded.append(idx_i)
            sl = _load_qc_ensemble_row(channel, idx_i, fs, target_len, win_offset, pipeline)
            if sl is not None:
                rows.append(sl)
    finally:
        for u_idx in unloaded:
            if hasattr(channel, "evict_loaded_trial"):
                channel.evict_loaded_trial(u_idx)
    return np.vstack(rows) if len(rows) >= 2 else None


def _pool_mean_std_pair_population(
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
    mean_key: str,
    std_key: str,
    count_key: str,
) -> Tuple[Optional[float], Optional[float]]:
    """Exact Huygens-Steiner pooled population mean & SD from per-trial ``(n_k, mu_k, sigma_k)``."""
    n_tot = 0
    weighted_mu = 0.0
    triples: List[Tuple[int, float, float]] = []
    for _, sw_m, _ in per_trial:
        nk = int(sw_m.get(count_key, 0) or 0)
        mu_v = sw_m.get(mean_key)
        sd_v = sw_m.get(std_key, 0.0)
        if nk <= 0 or not isinstance(mu_v, (int, float, np.floating)) or not math.isfinite(float(mu_v)):
            continue
        sd_f = float(sd_v) if (isinstance(sd_v, (int, float, np.floating)) and math.isfinite(float(sd_v))) else 0.0
        triples.append((nk, float(mu_v), sd_f))
        n_tot += nk
        weighted_mu += nk * float(mu_v)
    if n_tot <= 0:
        return None, None
    mu_pool = weighted_mu / float(n_tot)
    var_pool = sum(nk * (sd_f * sd_f + (mu_f - mu_pool) ** 2) for nk, mu_f, sd_f in triples) / float(n_tot)
    return float(mu_pool), float(math.sqrt(max(0.0, var_pool)))


def _recompute_pooled_spike_feature_pairs(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Pool ``{feature}_mean`` and ``{feature}_std`` across trials weighted by ``spike_count``."""
    mean_keys = [k for k in list(combined.keys()) if str(k).endswith("_mean") and not str(k).startswith("_")]
    for m_key in mean_keys:
        stem = str(m_key)[: -len("_mean")]
        s_key = f"{stem}_std"
        if s_key not in combined:
            continue
        mu_p, sd_p = _pool_mean_std_pair_population(per_trial, m_key, s_key, "spike_count")
        if mu_p is not None and sd_p is not None:
            combined[m_key] = mu_p
            combined[s_key] = sd_p
        else:
            combined[m_key] = float("nan")
            combined[s_key] = float("nan")

    # Recompute spike_detection window/intra-train rates and earliest latency
    sp_tot = int(combined.get("spike_count", 0) or 0)
    tot_dur = sum(max(0.0, float(dur)) for _, _, dur in per_trial)
    if "window_frequency_hz" in combined and tot_dur > 0:
        combined["window_frequency_hz"] = float(sp_tot) / tot_dur
    lats = [
        float(sw_m["first_spike_latency_s"])
        for _, sw_m, _ in per_trial
        if isinstance(sw_m.get("first_spike_latency_s"), (int, float, np.floating))
        and math.isfinite(float(sw_m["first_spike_latency_s"]))
    ]
    if "first_spike_latency_s" in combined:
        combined["first_spike_latency_s"] = float(np.mean(lats)) if lats else float("nan")


_EVENT_ARRAY_STAT_SPECS: Tuple[Tuple[str, Optional[str], Optional[str]], ...] = (
    ("event_amplitudes", "mean_amplitude", "amplitude_sd"),
    ("event_local_amplitudes", "mean_local_amplitude", None),
    ("event_fitted_amplitudes", "mean_fitted_amplitude", None),
    ("event_rise_times_ms", "mean_rise_time_ms", "rise_time_sd_ms"),
    ("event_tau_rise_ms", "mean_tau_rise_ms", "tau_rise_sd_ms"),
    ("event_decay_times_ms", "mean_decay_time_ms", "decay_time_sd_ms"),
    ("event_tau_decay_ms", "mean_tau_decay_ms", "tau_decay_sd_ms"),
    ("event_tau_weighted_ms", "mean_tau_weighted_ms", "tau_weighted_sd_ms"),
    ("event_tau_fast_ms", "tau_fast_ms", None),
    ("event_tau_slow_ms", "tau_slow_ms", None),
    ("event_fwhm_ms", "mean_fwhm_ms", None),
    ("event_onset_to_peak_ms", "mean_onset_to_peak_ms", None),
    ("event_stim_to_peak_ms", "mean_stim_to_peak_ms", "stim_to_peak_sd_ms"),
    ("event_aucs", "mean_auc", "auc_sd"),
    ("event_charges", "mean_event_charge", None),
)


def _sync_pooled_tau_and_median_aliases(combined: Dict[str, Any], finite_median_iqr: Callable) -> None:
    """Propagate pooled tau aliases and median/IQR amplitude fields on *combined*."""
    if "tau_mono_ms" in combined and "mean_tau_decay_ms" in combined:
        combined["tau_mono_ms"] = combined["mean_tau_decay_ms"]
    for alias_k, src_k in (("tau_decay_ms", "mean_tau_decay_ms"), ("tau_rise_ms", "mean_tau_rise_ms")):
        if alias_k in combined and src_k in combined and math.isfinite(float(combined[src_k])):
            combined[alias_k] = combined[src_k]
    for arr_k, med_k, iqr_k in (
        ("event_amplitudes", "median_amplitude", "amplitude_iqr"),
        ("event_local_amplitudes", "median_local_amplitude", "local_amplitude_iqr"),
    ):
        if isinstance(combined.get(arr_k), (list, np.ndarray)):
            combined[med_k], combined[iqr_k] = finite_median_iqr(combined[arr_k])


def _recompute_pooled_event_array_summaries(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Recompute synaptic and evoked summary means, SDs, medians, and IQRs from pooled event arrays."""
    from synaptipy.core.analysis.synaptic_events import _finite_mean_sd, _finite_median_iqr

    for arr_key, mean_k, sd_k in _EVENT_ARRAY_STAT_SPECS:
        raw_seq = combined.get(arr_key)
        if not isinstance(raw_seq, (list, tuple, np.ndarray)):
            continue
        m_val, s_val = _finite_mean_sd(list(raw_seq))
        if mean_k and mean_k in combined:
            combined[mean_k] = m_val
        if sd_k and sd_k in combined:
            combined[sd_k] = s_val

    _sync_pooled_tau_and_median_aliases(combined, _finite_median_iqr)

    within_trial_ieis_ms: List[np.ndarray] = []
    for _, sw_m, _ in per_trial:
        ev_t = sw_m.get("event_times")
        if isinstance(ev_t, (list, tuple, np.ndarray)) and len(ev_t) >= 2:
            t_s = np.sort(np.asarray(ev_t, dtype=float))
            t_s = t_s[np.isfinite(t_s)]
            if t_s.size >= 2:
                within_trial_ieis_ms.append(np.diff(t_s) * 1000.0)
    if "median_iei_ms" in combined:
        if within_trial_ieis_ms:
            combined["median_iei_ms"], combined["iei_iqr_ms"] = _finite_median_iqr(np.concatenate(within_trial_ieis_ms))
        else:
            combined["median_iei_ms"], combined["iei_iqr_ms"] = float("nan"), float("nan")


def _pool_train_dynamics_metrics(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Pool within-trial ISI distributions and pairwise CV2/LV/adaptation metrics."""
    from synaptipy.core.constants import EPSILON_ISI_SUM, EPSILON_ISI_SUM_SQ

    all_isis, all_cv2, all_lv, all_adapt = [], [], [], []
    for _, sw_m, _ in per_trial:
        isi_ms = sw_m.get("isi_ms")
        if not isinstance(isi_ms, (list, tuple, np.ndarray)) or len(isi_ms) == 0:
            continue
        arr_s = np.asarray(isi_ms, dtype=float) / 1000.0
        arr_s = arr_s[np.isfinite(arr_s) & (arr_s > 0.0)]
        if arr_s.size >= 1:
            all_isis.append(arr_s)
        if arr_s.size >= 2:
            a, b = arr_s[:-1], arr_s[1:]
            s_ab = a + b
            ok = s_ab > EPSILON_ISI_SUM
            if np.any(ok):
                all_cv2.append(2.0 * np.abs(b[ok] - a[ok]) / s_ab[ok])
                all_adapt.append((b[ok] - a[ok]) / s_ab[ok])
            ok_sq = (s_ab * s_ab) > EPSILON_ISI_SUM_SQ
            if np.any(ok_sq):
                all_lv.append(3.0 * ((a[ok_sq] - b[ok_sq]) ** 2) / (s_ab[ok_sq] ** 2))
    if all_isis:
        cat_isi = np.concatenate(all_isis)
        m_isi = float(np.mean(cat_isi))
        combined["mean_isi_s"] = m_isi
        combined["mean_isi_ms"] = m_isi * 1000.0
        combined["cv"] = float(np.std(cat_isi) / m_isi) if m_isi > 0 else float("nan")
        combined["isi_ms"] = (cat_isi * 1000.0).tolist()
        combined["isi_numbers"] = list(range(1, len(cat_isi) + 1))
    else:
        combined["mean_isi_s"] = float("nan")
        combined["cv"] = float("nan")
    combined["cv2"] = float(np.mean(np.concatenate(all_cv2))) if all_cv2 else float("nan")
    combined["lv"] = float(np.mean(np.concatenate(all_lv))) if all_lv else float("nan")
    combined["adaptation_index"] = float(np.mean(np.concatenate(all_adapt))) if all_adapt else float("nan")


def _pool_burst_analysis_metrics(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
    tot_dur: float,
) -> None:
    """Pool burst spike trains and sample-weighted quiescent inter-burst voltages across trials."""
    all_bursts: List[List[float]] = []
    all_burst_vs: List[List[float]] = []
    ib_weighted_sum = 0.0
    ib_weight_n = 0
    for _, sw_m, dur in per_trial:
        b_list = sw_m.get("bursts") or []
        bv_list = sw_m.get("_burst_spike_voltages") or []
        all_bursts.extend(b_list)
        if len(bv_list) == len(b_list):
            all_burst_vs.extend(bv_list)
        res_obj = sw_m.get("_result_obj")
        ib_v = getattr(res_obj, "inter_burst_voltage_mv", sw_m.get("inter_burst_voltage_mv"))
        if ib_v is not None and math.isfinite(float(ib_v)) and len(b_list) > 1:
            w_n = max(1, int(round(dur * 1000.0)))
            ib_weighted_sum += float(ib_v) * w_n
            ib_weight_n += w_n
    combined["burst_count"] = len(all_bursts)
    combined["bursts"] = all_bursts
    if len(all_burst_vs) == len(all_bursts):
        combined["_burst_spike_voltages"] = all_burst_vs
    combined["spikes_per_burst_avg"] = float(np.mean([len(b) for b in all_bursts])) if all_bursts else None
    combined["burst_duration_avg"] = float(np.mean([float(b[-1] - b[0]) for b in all_bursts])) if all_bursts else None
    combined["burst_freq_hz"] = (len(all_bursts) / tot_dur) if tot_dur > 0 else 0.0
    if ib_weight_n > 0:
        combined["inter_burst_voltage_mv"] = float(ib_weighted_sum / ib_weight_n)


def _concat_nan_separated_phase_loops(
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
    """Concatenate per-trial ``(voltage, dvdt)`` vectors with ``NaN`` separators so multi-trial loops do not jump."""
    v_parts: List[np.ndarray] = []
    dv_parts: List[np.ndarray] = []
    nan_sep = np.array([np.nan], dtype=float)
    for _, sw_m, _ in per_trial:
        v_raw, dv_raw = sw_m.get("voltage"), sw_m.get("dvdt")
        if v_raw is None or dv_raw is None:
            continue
        v_a = np.asarray(v_raw, dtype=float)
        dv_a = np.asarray(dv_raw, dtype=float)
        n_m = min(v_a.size, dv_a.size)
        if n_m < 2:
            continue
        if v_parts:
            v_parts.append(nan_sep)
            dv_parts.append(nan_sep)
        v_parts.append(v_a[:n_m])
        dv_parts.append(dv_a[:n_m])
    if not v_parts:
        return None, None
    return np.concatenate(v_parts), np.concatenate(dv_parts)


def _pool_phase_plane_metrics(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Pool phase-plane threshold potentials, peak upstroke velocities, and NaN-separated trajectories."""
    tv = combined.get("threshold_vals")
    if isinstance(tv, (list, np.ndarray)) and len(tv) > 0:
        t_arr = np.asarray(tv, dtype=float)
        fin = t_arr[np.isfinite(t_arr)]
        m_th = float(np.mean(fin)) if fin.size > 0 else float("nan")
        combined["threshold_v"] = m_th
        combined["threshold_mean"] = m_th
    plot_ths = [
        float(sw_m["_plot_threshold_v"])
        for _, sw_m, _ in per_trial
        if isinstance(sw_m.get("_plot_threshold_v"), (int, float, np.floating))
        and math.isfinite(float(sw_m["_plot_threshold_v"]))
    ]
    if plot_ths:
        combined["_plot_threshold_v"] = float(np.mean(plot_ths))
    for k_dv in ("max_dvdt", "trace_max_dvdt"):
        dvs = [
            float(sw_m[k_dv])
            for _, sw_m, _ in per_trial
            if isinstance(sw_m.get(k_dv), (int, float, np.floating)) and math.isfinite(float(sw_m[k_dv]))
        ]
        if dvs:
            combined[k_dv] = float(max(dvs))
    if len(per_trial) > 1:
        v_cat, dv_cat = _concat_nan_separated_phase_loops(per_trial)
        if v_cat is not None and dv_cat is not None:
            combined["voltage"] = v_cat
            combined["dvdt"] = dv_cat


def _collect_pooled_opto_latencies(per_trial: Sequence[Tuple[int, Dict[str, Any], float]]) -> List[float]:
    """Collect per-pulse optical latencies (ms) across all trials."""
    pooled_lats: List[float] = []
    for _, sw_m, _ in per_trial:
        ev_st2pk = sw_m.get("event_stim_to_peak_ms")
        onsets = sw_m.get("stimulus_onsets")
        ev_t = sw_m.get("event_times")
        if isinstance(onsets, (list, np.ndarray)) and isinstance(ev_t, (list, np.ndarray)) and len(onsets) > 0:
            ev_arr = np.asarray(ev_t, dtype=float)
            on_arr = np.asarray(onsets, dtype=float)
            win_s = max(
                0.005,
                float(sw_m.get("_first_window_end_s", 0.02) or 0.02) - float(sw_m.get("_first_onset_s", 0.0) or 0.0),
            )
            for idx_o, on_v in enumerate(on_arr):
                next_on = float(on_arr[idx_o + 1]) if idx_o + 1 < len(on_arr) else np.inf
                hits = ev_arr[(ev_arr >= on_v) & (ev_arr <= min(on_v + win_s + 0.005, next_on))]
                if hits.size > 0:
                    pooled_lats.append((float(hits[0]) - float(on_v)) * 1000.0)
        elif isinstance(ev_st2pk, (list, np.ndarray)):
            pooled_lats.extend(float(x) for x in ev_st2pk if math.isfinite(float(x)))
    return pooled_lats


def _pool_optogenetic_sync_metrics(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Pool stimulus counts, failure rates, latencies, jitter, and potency across opto-sync trials."""
    st_tot = int(combined.get("stimulus_count", 0) or 0)
    succ_tot = int(combined.get("Success Count", 0) or 0)
    fail_tot = int(combined.get("Failure Count", 0) or 0)
    if st_tot > 0:
        prob = float(succ_tot) / float(st_tot)
        combined["response_probability"] = prob
        combined["response_probability_pct"] = round(prob * 100.0, 2)
        combined["failure_rate"] = float(fail_tot) / float(st_tot)

    pooled_lats = _collect_pooled_opto_latencies(per_trial)
    if pooled_lats:
        combined["optical_latency_ms"] = float(np.mean(pooled_lats))
        combined["spike_jitter_ms"] = float(np.std(pooled_lats)) if len(pooled_lats) > 1 else 0.0
        combined["spike_jitter_sample_sd_ms"] = (
            float(np.std(pooled_lats, ddof=1)) if len(pooled_lats) > 1 else float("nan")
        )

    resp_amps = combined.get("response_amplitudes")
    if not isinstance(resp_amps, (list, np.ndarray)) or len(resp_amps) == 0:
        return
    r_arr = np.asarray(resp_amps, dtype=float)
    r_fin = r_arr[np.isfinite(r_arr)]
    if r_fin.size == 0:
        return
    combined["mean_response_amplitude"] = float(np.mean(r_fin))
    combined["response_amplitude_sd"] = float(np.std(r_fin, ddof=1)) if r_fin.size > 1 else 0.0
    pot = r_fin[np.abs(r_fin) > 0.0]
    combined["mean_potency"] = float(np.mean(pot)) if pot.size > 0 else float("nan")
    combined["potency_sd"] = (float(np.std(pot, ddof=1)) if pot.size > 1 else 0.0) if pot.size > 0 else float("nan")


def _recompute_pooled_train_burst_and_opto(
    analysis_name: str,
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Recompute exact pooled point-process ISI, burst, phase-plane, and opto-sync statistics."""
    tot_dur = sum(max(0.0, float(dur)) for _, _, dur in per_trial)
    if analysis_name == "train_dynamics":
        _pool_train_dynamics_metrics(combined, per_trial)
    elif analysis_name == "burst_analysis":
        _pool_burst_analysis_metrics(combined, per_trial, tot_dur)
    elif analysis_name == "phase_plane_analysis":
        _pool_phase_plane_metrics(combined, per_trial)
    elif analysis_name == "optogenetic_sync":
        _pool_optogenetic_sync_metrics(combined, per_trial)


def _attach_primary_count_per_trial_stats(
    analysis_name: str,
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Attach ``mean_count_per_trial`` and ``count_sd_per_trial`` for discrete event/spike/burst analyses."""
    primary_count_map = {
        "spike_detection": "spike_count",
        "train_dynamics": "spike_count",
        "burst_analysis": "burst_count",
        "event_detection_threshold": "event_count",
        "event_detection_deconvolution": "event_count",
        "optogenetic_sync": "Success Count",
    }
    ck = primary_count_map.get(analysis_name)
    if not ck:
        return
    counts = [
        float(sw_m[ck])
        for _, sw_m, _ in per_trial
        if isinstance(sw_m.get(ck), (int, float, np.integer, np.floating)) and math.isfinite(float(sw_m[ck]))
    ]
    if counts:
        combined["mean_count_per_trial"] = float(np.mean(counts))
        combined["count_sd_per_trial"] = float(np.std(counts, ddof=1)) if len(counts) > 1 else 0.0


def _attach_ensemble_rmp(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Attach cross-sweep RMP mean, population SD, and linear drift rate onto *combined*."""
    rmp_per_sweep: List[float] = []
    sweep_indices: List[int] = []
    valid_pos: List[float] = []
    valid_rmps: List[float] = []
    for pos, (sw_idx, sw_m, _) in enumerate(per_trial):
        val = sw_m.get("rmp_mv")
        sweep_indices.append(int(sw_idx))
        if isinstance(val, (int, float, np.integer, np.floating)) and math.isfinite(float(val)):
            vf = float(val)
            rmp_per_sweep.append(vf)
            valid_pos.append(float(pos))
            valid_rmps.append(vf)
        else:
            rmp_per_sweep.append(float("nan"))
    if not valid_rmps:
        return
    rmp_mean = float(np.mean(valid_rmps))
    rmp_std = float(np.std(valid_rmps))
    drift = (
        float(np.polyfit(np.asarray(valid_pos), np.asarray(valid_rmps), 1)[0])
        if len(valid_rmps) >= 2 and np.ptp(valid_pos) > 0
        else 0.0
    )
    combined["rmp_mv"] = rmp_mean
    combined["rmp_std"] = rmp_std
    combined["rmp_ensemble_std"] = rmp_std
    combined["rmp_drift_rate_mv_per_sweep"] = drift
    combined["rmp_per_sweep"] = rmp_per_sweep
    combined["sweep_indices"] = sweep_indices
    combined["rmp_mv_plus_sd"] = rmp_mean + rmp_std
    combined["rmp_mv_minus_sd"] = rmp_mean - rmp_std


def _attach_ensemble_ppr(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Attach Kim & Alger (2001) ratio-of-means ensemble PPR and spurious-facilitation warning."""
    r1_list: List[float] = []
    r2_list: List[float] = []
    per_tr_ratios: List[float] = []
    for _, sw_m, _ in per_trial:
        r1 = sw_m.get("amplitude_corrected_p1", sw_m.get("r1_amplitude"))
        r2 = sw_m.get("amplitude_corrected_p2", sw_m.get("r2_amplitude_corrected"))
        if not (isinstance(r1, (int, float, np.floating)) and isinstance(r2, (int, float, np.floating))):
            continue
        r1_f, r2_f = float(r1), float(r2)
        if not (math.isfinite(r1_f) and math.isfinite(r2_f)):
            continue
        r1_list.append(r1_f)
        r2_list.append(r2_f)
        if r1_f > 0.0:
            per_tr_ratios.append(r2_f / r1_f)
    if len(r1_list) < 2:
        return
    mean_r1 = float(np.mean(r1_list))
    if mean_r1 <= 0.0:
        return
    ens_ppr = float(np.mean(r2_list) / mean_r1)
    combined["ensemble_ppr_ratio_of_means"] = ens_ppr
    combined["paired_pulse_ratio"] = ens_ppr
    combined["ratio_p2"] = ens_ppr
    if per_tr_ratios:
        combined["mean_ppr_per_trial"] = float(np.mean(per_tr_ratios))
    r1_pos = np.asarray([v for v in r1_list if v > 0.0], dtype=float)
    cv_r1 = float(np.std(r1_pos, ddof=1) / np.mean(r1_pos)) if r1_pos.size >= 2 else 0.0
    if cv_r1 > 0.25:
        combined["ppr_spurious_facilitation_warning"] = (
            f"High R1 trial-to-trial variability (CV={cv_r1:.2f} > 0.25); prefer "
            f"ensemble_ppr_ratio_of_means ({ens_ppr:.3f}) over mean(R2/R1) (Kim & Alger, 2001)."
        )


def _collect_stp_amplitude_rows(
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> Tuple[List[np.ndarray], List[np.ndarray]]:
    """Extract finite corrected and raw pulse-amplitude vectors across trials for STP pooling."""
    rows: List[np.ndarray] = []
    raw_rows: List[np.ndarray] = []
    for _, sw_m, _ in per_trial:
        corr = sw_m.get("amplitudes_corrected")
        if not isinstance(corr, (list, tuple, np.ndarray)) or len(corr) == 0:
            corr = sw_m.get("amplitudes_raw")
        if not isinstance(corr, (list, tuple, np.ndarray)) or len(corr) == 0:
            continue
        c_arr = np.asarray(corr, dtype=float).ravel()
        if np.any(np.isfinite(c_arr)):
            rows.append(c_arr)
        r_seq = sw_m.get("amplitudes_raw")
        if isinstance(r_seq, (list, tuple, np.ndarray)) and len(r_seq) == c_arr.size:
            raw_rows.append(np.asarray(r_seq, dtype=float).ravel())
    return rows, raw_rows


def _attach_ensemble_stp(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Attach Kim & Alger (2001) pulse-wise ratio-of-means amplitudes and ratios for stimulus trains."""
    rows, raw_rows = _collect_stp_amplitude_rows(per_trial)
    if not rows:
        return
    min_p = min(r.size for r in rows)
    if min_p < 1:
        return
    mat = np.vstack([r[:min_p] for r in rows])
    mean_corr = np.nanmean(mat, axis=0)
    combined["pulse_numbers"] = list(range(1, min_p + 1))
    combined["amplitudes_corrected"] = mean_corr.tolist()
    if raw_rows and all(r.size >= min_p for r in raw_rows):
        combined["amplitudes_raw"] = np.nanmean(np.vstack([r[:min_p] for r in raw_rows]), axis=0).tolist()
    r1 = float(mean_corr[0])
    if math.isfinite(r1) and abs(r1) > 1e-12:
        norm = (mean_corr / r1).tolist()
        combined["amplitudes_norm"] = norm
        combined["ratios"] = norm
        combined["facilitation_index"] = float(norm[-1])
        if min_p >= 2:
            combined["p2_p1_ratio"] = float(norm[1])


def attach_cross_trial_ensemble_metrics(
    analysis_name: str,
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Populate cross-sweep RMP drift/SD and Kim & Alger (2001) ensemble PPR/STP ratio-of-means."""
    if len(per_trial) < 2:
        return
    if analysis_name == "rmp_analysis":
        _attach_ensemble_rmp(combined, per_trial)
    elif analysis_name == "paired_pulse_ratio":
        _attach_ensemble_ppr(combined, per_trial)
    elif analysis_name == "stimulus_train_stp":
        _attach_ensemble_stp(combined, per_trial)


_SEGMENTED_OVERLAY_KEYS: Tuple[str, ...] = (
    "_event_window_starts_s",
    "_event_window_ends_s",
    "_window_starts_s",
    "_window_ends_s",
    "_spike_window_starts_s",
    "_spike_window_ends_s",
    "_train_overlay_starts_s",
    "_train_overlay_ends_s",
    "_burst_starts_s",
    "_burst_ends_s",
    "_event_fit_times",
    "_event_fit_values",
    "_ppr_fit_times",
    "_ppr_fit_values",
    "_event_int_x",
    "_event_int_y",
    "_event_int_base",
    "_blanked_spike_x",
    "_blanked_spike_y",
    "_blanked_spike_base",
    "_blanked_spike_spans",
    "_baseline_calc_windows",
)


def _collect_pooled_baseline_curves(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Collect per-trial 1-D or multi-segment baseline curves so GUI overlays render every trial's baseline."""
    bx_segs: List[Any] = []
    by_segs: List[Any] = []
    for _, sw_m, _ in per_trial:
        bx = sw_m.get("_baseline_curve_x")
        by = sw_m.get("_baseline_curve_y")
        if bx is None or by is None:
            continue
        if isinstance(bx, list) and bx and isinstance(bx[0], (list, tuple, np.ndarray)):
            bx_segs.extend(bx)
            by_segs.extend(by if isinstance(by, list) else [])
        elif isinstance(bx, (list, tuple, np.ndarray)) and len(bx) >= 2:
            bx_segs.append(bx)
            by_segs.append(by)
    if bx_segs and len(bx_segs) == len(by_segs):
        combined["_baseline_curve_x"] = bx_segs
        combined["_baseline_curve_y"] = by_segs


def _merge_stimulus_window_clusters(combined: Dict[str, Any]) -> None:
    """Cluster pooled ``(_window_starts_s, _window_ends_s)`` by start timestamp proximity (<= 5 ms)."""
    ws_list = combined.get("_window_starts_s")
    we_list = combined.get("_window_ends_s")
    if not (isinstance(ws_list, list) and isinstance(we_list, list) and len(ws_list) == len(we_list) and ws_list):
        return
    valid_iv = sorted(
        (float(s_v), float(e_v))
        for s_v, e_v in zip(ws_list, we_list)
        if math.isfinite(float(s_v)) and math.isfinite(float(e_v)) and float(e_v) >= float(s_v)
    )
    merged_iv: List[Tuple[float, float]] = []
    anchor_s = -math.inf
    for s_v, e_v in valid_iv:
        if merged_iv and (s_v - anchor_s) <= 0.005:
            merged_iv[-1] = (min(merged_iv[-1][0], s_v), max(merged_iv[-1][1], e_v))
        else:
            merged_iv.append((s_v, e_v))
            anchor_s = s_v
    combined["_window_starts_s"] = [iv[0] for iv in merged_iv]
    combined["_window_ends_s"] = [iv[1] for iv in merged_iv]


def _collect_single_array_key_chunks(
    arr_key: str,
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> Tuple[List[Any], bool]:
    """Collect flattened values and ndarray flag for *arr_key* across *per_trial*."""
    chunks: List[Any] = []
    is_ndarray = False
    for _, sw_m, _ in per_trial:
        val = sw_m.get(arr_key)
        if isinstance(val, np.ndarray):
            is_ndarray = True
            if val.size > 0:
                chunks.extend(val.tolist())
        elif isinstance(val, (list, tuple)) and len(val) > 0:
            chunks.extend(val)
    return chunks, is_ndarray


def _dedupe_sorted_timestamps(chunks: Sequence[Any], is_ndarray: bool) -> Any:
    """Sort finite timestamps in *chunks* and collapse duplicates within 1 us."""
    s_arr = np.sort(np.asarray(chunks, dtype=float))
    s_arr = s_arr[np.isfinite(s_arr)]
    if s_arr.size > 1:
        s_arr = s_arr[np.concatenate([[True], np.diff(s_arr) > 1e-6])]
    return s_arr if is_ndarray else s_arr.tolist()


def _attach_pooled_trial_index_vectors(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Record 0-based trial index provenance aligned 1-to-1 with pooled event and spike vectors."""
    ev_trials: List[int] = []
    sp_trials: List[int] = []
    sep_trials: List[int] = []
    for tr_idx, sw_m, _ in per_trial:
        ev_seq = sw_m.get("event_times")
        if not isinstance(ev_seq, (list, tuple, np.ndarray)):
            ev_seq = sw_m.get("peak_times")
        if isinstance(ev_seq, (list, tuple, np.ndarray)) and len(ev_seq) > 0:
            ev_trials.extend([int(tr_idx)] * len(ev_seq))
        sp_seq = sw_m.get("spike_times")
        if isinstance(sp_seq, (list, tuple, np.ndarray)) and len(sp_seq) > 0:
            sp_trials.extend([int(tr_idx)] * len(sp_seq))
        sep_seq = sw_m.get("separated_spike_times")
        if isinstance(sep_seq, (list, tuple, np.ndarray)) and len(sep_seq) > 0:
            sep_trials.extend([int(tr_idx)] * len(sep_seq))
    if ev_trials:
        combined["event_trial_indices"] = ev_trials
    if sp_trials:
        combined["spike_trial_indices"] = sp_trials
    if sep_trials:
        combined["separated_spike_trial_indices"] = sep_trials


def _concatenate_pooled_arrays(
    combined: Dict[str, Any],
    per_trial: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Concatenate per-event & marker coordinate vectors across trials so GUI overlays match every sweep."""
    for arr_key in _CONCAT_ARRAY_KEYS:
        if arr_key not in combined or not isinstance(combined.get(arr_key), (list, tuple, np.ndarray)):
            continue
        chunks, is_ndarray = _collect_single_array_key_chunks(arr_key, per_trial)
        if arr_key in ("stimulus_onsets", "_stim_onsets") and chunks:
            combined[arr_key] = _dedupe_sorted_timestamps(chunks, is_ndarray)
        else:
            combined[arr_key] = np.asarray(chunks) if is_ndarray else chunks

    for seg_key in _SEGMENTED_OVERLAY_KEYS:
        acc_seg: List[Any] = []
        present = False
        for _, sw_m, _ in per_trial:
            if seg_key in sw_m:
                present = True
                if isinstance(sw_m.get(seg_key), list):
                    acc_seg.extend(sw_m[seg_key])
        if present:
            combined[seg_key] = acc_seg if acc_seg else None

    _attach_pooled_trial_index_vectors(combined, per_trial)
    _collect_pooled_baseline_curves(combined, per_trial)
    _merge_stimulus_window_clusters(combined)


def _reduce_baseline_scalar_metrics(
    combined: Dict[str, Any],
    first_raw: Dict[str, Any],
    per_trial_entries: Sequence[Tuple[int, Dict[str, Any], float]],
) -> None:
    """Apply baseline sum/mean reduction to public scalar metrics prior to exact pooled overrides."""
    for m_key, first_val in first_raw.items():
        if str(m_key).startswith("_") or isinstance(first_val, (bool, np.bool_)):
            continue
        if not isinstance(first_val, (int, float, np.integer, np.floating)):
            continue
        vals = [
            float(sw_m[m_key])
            for _, sw_m, _ in per_trial_entries
            if isinstance(sw_m.get(m_key), (int, float, np.integer, np.floating))
            and not isinstance(sw_m.get(m_key), (bool, np.bool_))
            and math.isfinite(float(sw_m[m_key]))
        ]
        if m_key in _SUM_INT_KEYS:
            combined[m_key] = int(round(sum(vals)))
        elif m_key in _SUM_FLOAT_KEYS:
            combined[m_key] = float(np.nansum(vals)) if vals else float("nan")
        elif vals:
            combined[m_key] = float(np.mean(vals))


def _attach_pooled_ap_ensemble_if_needed(
    combined: Dict[str, Any],
    per_trial_entries: Sequence[Tuple[int, Dict[str, Any], float]],
    traces_for_ap_ensemble: Optional[Sequence[np.ndarray]],
    sampling_rate: Optional[float],
) -> None:
    """Attach peak-aligned action potential waveform mean/SD onto *combined* for spike_detection."""
    if not (traces_for_ap_ensemble and sampling_rate and sampling_rate > 0):
        return
    from synaptipy.core.analysis.single_spike import compute_peak_aligned_spike_ensemble

    idx_lists = [
        np.asarray(sw_m.get("spike_indices") if sw_m.get("spike_indices") is not None else [], dtype=int)
        for _, sw_m, _ in per_trial_entries
    ]
    ap_t, ap_m, ap_sd = compute_peak_aligned_spike_ensemble(
        list(traces_for_ap_ensemble), idx_lists, float(sampling_rate)
    )
    if ap_t.size > 0:
        combined["_aligned_ap_time_ms"] = ap_t.tolist()
        combined["_aligned_ap_mean_mv"] = ap_m.tolist()
        combined["_aligned_ap_sd_mv"] = ap_sd.tolist()


def aggregate_per_trial_results(
    analysis_name: str,
    per_trial_entries: Sequence[Tuple[int, Dict[str, Any], float]],
    *,
    traces_for_ap_ensemble: Optional[Sequence[np.ndarray]] = None,
    sampling_rate: Optional[float] = None,
) -> Dict[str, Any]:
    """Scientifically pool per-trial analysis metrics without Simpson's paradox or ``mean(SD_k)`` errors."""
    if not per_trial_entries:
        raise AnalysisError("No eligible trial results available to aggregate.")

    first_idx, first_raw, _ = per_trial_entries[0]
    combined = dict(first_raw)
    per_trial_raw = [(int(idx), m) for idx, m, _ in per_trial_entries]

    if len(per_trial_entries) == 1:
        _attach_pooled_trial_index_vectors(combined, per_trial_entries)
        _attach_primary_count_per_trial_stats(analysis_name, combined, per_trial_entries)
        combined["trial_count_analyzed"] = 1
        combined["analyzed_trial_indices"] = [int(first_idx)]
        combined["_per_trial_raw"] = per_trial_raw
        combined["_effective_trial_index"] = int(first_idx)
        return combined

    _reduce_baseline_scalar_metrics(combined, first_raw, per_trial_entries)
    _concatenate_pooled_arrays(combined, per_trial_entries)

    tot_dur = sum(max(0.0, float(dur)) for _, _, dur in per_trial_entries)
    if analysis_name == "spike_detection":
        _recompute_pooled_spike_feature_pairs(combined, per_trial_entries)
        _attach_pooled_ap_ensemble_if_needed(combined, per_trial_entries, traces_for_ap_ensemble, sampling_rate)
        if tot_dur > 0 and "event_times" not in combined:
            combined["frequency_hz"] = float(combined.get("spike_count", 0)) / tot_dur

    _recompute_pooled_event_array_summaries(combined, per_trial_entries)
    _recompute_pooled_train_burst_and_opto(analysis_name, combined, per_trial_entries)
    _attach_primary_count_per_trial_stats(analysis_name, combined, per_trial_entries)
    attach_cross_trial_ensemble_metrics(analysis_name, combined, per_trial_entries)

    if "frequency_hz" in combined and "event_count" in combined and tot_dur > 0:
        combined["frequency_hz"] = float(combined["event_count"]) / tot_dur

    combined["trial_count_analyzed"] = len(per_trial_entries)
    combined["analyzed_trial_indices"] = [int(idx) for idx, _, _ in per_trial_entries]
    combined["_per_trial_raw"] = per_trial_raw
    combined["_effective_trial_index"] = int(first_idx)
    return combined


def _average_aux_clusters(
    aux_list: Optional[Sequence[np.ndarray]],
    times: Sequence[np.ndarray],
    clusters: Sequence[List[int]],
    n_traces: int,
    extend_ragged_tail: bool,
) -> Optional[List[Optional[np.ndarray]]]:
    """Average auxiliary (command or secondary) sweeps within replicate step *clusters*."""
    if not aux_list or len(aux_list) != n_traces:
        return None
    return [
        compute_time_aligned_average(
            [aux_list[i] for i in grp], [times[i] for i in grp], extend_ragged_tail=extend_ragged_tail
        ).data
        for grp in clusters
    ]


def _group_within_file_replicates(
    valid_files: Sequence[Dict[str, Any]],
    clamp_mode: Optional[str],
    extend_ragged_tail: bool,
) -> Tuple[List[Dict[str, Any]], bool]:
    """Average technical repeats per command step within each file first (equal cell weight)."""
    per_file_grouped: List[Dict[str, Any]] = []
    has_all_levels = True
    for entry in valid_files:
        trs = list(entry["traces"])
        tms = list(entry["times"])
        lvls = entry.get("command_levels")
        cmds = entry.get("command_trials")
        secs = entry.get("sec_traces")
        if lvls is None and cmds:
            lvls = extract_sweep_command_levels(cmds, tms)
        if lvls is not None and len(lvls) == len(trs):
            uniform, _, _ = are_command_steps_uniform(lvls, clamp_mode=clamp_mode)
            if not uniform:
                g_tr, g_tm, g_lv, clusters = group_replicate_step_sweeps(trs, tms, lvls, clamp_mode=clamp_mode)
                g_cmd = _average_aux_clusters(cmds, tms, clusters, len(trs), extend_ragged_tail)
                g_sec = _average_aux_clusters(secs, tms, clusters, len(trs), extend_ragged_tail)
                per_file_grouped.append({"traces": g_tr, "times": g_tm, "levels": g_lv, "cmds": g_cmd, "secs": g_sec})
                continue
        has_all_levels = False
        per_file_grouped.append({"traces": trs, "times": tms, "levels": None, "cmds": cmds, "secs": secs})
    return per_file_grouped, has_all_levels


def _match_single_anchor_across_files(
    per_file_grouped: Sequence[Dict[str, Any]],
    target_lv: float,
    tol: float,
    extend_ragged_tail: bool,
) -> Optional[Tuple[np.ndarray, np.ndarray, float, Optional[np.ndarray], Optional[np.ndarray]]]:
    """Collect and average the sweep matching *target_lv* across all files when every file matches."""
    f_trs, f_tms, f_cmds, f_secs, matched_lvs = [], [], [], [], []
    for fg in per_file_grouped:
        diffs = [abs(float(lv) - target_lv) for lv in fg["levels"]]
        best_k = int(np.argmin(diffs)) if diffs else -1
        if best_k < 0 or diffs[best_k] > 1.5 * tol:
            return None
        f_trs.append(fg["traces"][best_k])
        f_tms.append(fg["times"][best_k])
        matched_lvs.append(float(fg["levels"][best_k]))
        if fg["cmds"] and fg["cmds"][best_k] is not None:
            f_cmds.append(fg["cmds"][best_k])
        if fg["secs"] and fg["secs"][best_k] is not None:
            f_secs.append(fg["secs"][best_k])
    avg_step = compute_time_aligned_average(f_trs, f_tms, extend_ragged_tail=extend_ragged_tail)
    if avg_step.is_empty or avg_step.data is None or avg_step.time is None:
        return None
    c_out = (
        compute_time_aligned_average(f_cmds, f_tms, extend_ragged_tail=extend_ragged_tail).data
        if len(f_cmds) == len(f_trs)
        else None
    )
    s_out = (
        compute_time_aligned_average(f_secs, f_tms, extend_ragged_tail=extend_ragged_tail).data
        if len(f_secs) == len(f_trs)
        else None
    )
    return avg_step.data, avg_step.time, float(np.mean(matched_lvs)), c_out, s_out


def _align_cross_file_by_command_levels(
    per_file_grouped: Sequence[Dict[str, Any]],
    clamp_mode: Optional[str],
    extend_ragged_tail: bool,
) -> Optional[Dict[str, Any]]:
    """Align grouped per-file sweep families across files by physical command step level."""
    all_lvls = [lv for fg in per_file_grouped for lv in fg["levels"]]
    clusters_global, tol = cluster_step_indices(all_lvls, clamp_mode=clamp_mode)
    anchor_levels = sorted(float(np.mean([all_lvls[i] for i in grp])) for grp in clusters_global)
    out_tr, out_tm, out_cmd, out_sec, out_lv = [], [], [], [], []
    for target_lv in anchor_levels:
        hit = _match_single_anchor_across_files(per_file_grouped, target_lv, tol, extend_ragged_tail)
        if hit is None:
            continue
        d_s, t_s, lv_s, c_s, s_s = hit
        out_tr.append(d_s)
        out_tm.append(t_s)
        out_lv.append(lv_s)
        if c_s is not None:
            out_cmd.append(c_s)
        if s_s is not None:
            out_sec.append(s_s)
    if len(out_tr) < 2:
        return None
    return {
        "data_list": out_tr,
        "time_list": out_tm,
        "step_levels": out_lv,
        "command_trials": out_cmd if len(out_cmd) == len(out_tr) else None,
        "secondary_trials": out_sec if len(out_sec) == len(out_tr) else None,
        "contributing_file_count": len(per_file_grouped),
    }


def _align_cross_file_by_modal_sweep_index(
    per_file_grouped: Sequence[Dict[str, Any]],
    extend_ragged_tail: bool,
) -> Optional[Dict[str, Any]]:
    """Signal-only fallback: align sweep families by sweep index ``0..M-1`` across modal sweep count *M*."""
    counts = [len(fg["traces"]) for fg in per_file_grouped]
    uniq_m, freqs_m = np.unique(np.asarray(counts, dtype=int), return_counts=True)
    modal_m = int(uniq_m[int(np.argmax(freqs_m))])
    compat_files = [fg for fg in per_file_grouped if len(fg["traces"]) == modal_m]
    if modal_m < 1 or not compat_files:
        return None

    idx_tr, idx_tm, idx_cmd, idx_sec = [], [], [], []
    for k in range(modal_m):
        k_trs = [fg["traces"][k] for fg in compat_files]
        k_tms = [fg["times"][k] for fg in compat_files]
        avg_k = compute_time_aligned_average(k_trs, k_tms, extend_ragged_tail=extend_ragged_tail)
        if avg_k.is_empty or avg_k.data is None or avg_k.time is None:
            return None
        idx_tr.append(avg_k.data)
        idx_tm.append(avg_k.time)
        k_cmds = [fg["cmds"][k] for fg in compat_files if fg["cmds"] and fg["cmds"][k] is not None]
        if len(k_cmds) == len(compat_files):
            c_k = compute_time_aligned_average(k_cmds, k_tms, extend_ragged_tail=extend_ragged_tail).data
            if c_k is not None:
                idx_cmd.append(c_k)
        k_secs = [fg["secs"][k] for fg in compat_files if fg["secs"] and fg["secs"][k] is not None]
        if len(k_secs) == len(compat_files):
            s_k = compute_time_aligned_average(k_secs, k_tms, extend_ragged_tail=extend_ragged_tail).data
            if s_k is not None:
                idx_sec.append(s_k)
    return {
        "data_list": idx_tr,
        "time_list": idx_tm,
        "step_levels": None,
        "command_trials": idx_cmd if len(idx_cmd) == len(idx_tr) else None,
        "secondary_trials": idx_sec if len(idx_sec) == len(idx_tr) else None,
        "contributing_file_count": len(compat_files),
    }


def build_step_aligned_cross_file_family(
    file_entries: Sequence[Dict[str, Any]],
    *,
    clamp_mode: Optional[str] = None,
    extend_ragged_tail: bool = False,
) -> Optional[Dict[str, Any]]:
    """Align multi-sweep protocol families across files by command step (or sweep index when signal-only)."""
    valid_files = [e for e in file_entries if e.get("traces") and e.get("times")]
    if not valid_files:
        return None
    per_file_grouped, has_all_levels = _group_within_file_replicates(valid_files, clamp_mode, extend_ragged_tail)
    if has_all_levels and all(fg["levels"] is not None for fg in per_file_grouped):
        cmd_aligned = _align_cross_file_by_command_levels(per_file_grouped, clamp_mode, extend_ragged_tail)
        if cmd_aligned is not None:
            return cmd_aligned
    return _align_cross_file_by_modal_sweep_index(per_file_grouped, extend_ragged_tail)


def _extract_per_cell_fi_curves(
    file_entries: Sequence[Dict[str, Any]],
    sampling_rate: float,
    params: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Run ``excitability_analysis`` independently on each cell's sweep family."""
    per_cell: List[Dict[str, Any]] = []
    for entry in file_entries:
        trs = entry.get("traces")
        tms = entry.get("times")
        if not trs or not tms:
            continue
        p_cell = dict(params)
        if entry.get("command_trials") and "_command_trials" not in p_cell:
            p_cell["_command_trials"] = entry["command_trials"]
            if entry.get("command_units"):
                p_cell["_command_units"] = entry["command_units"]
        m_c = AnalysisRegistry.execute("excitability_analysis", trs, tms, sampling_rate, **p_cell).metrics
        if m_c.get("current_steps") and m_c.get("frequencies") is not None:
            per_cell.append(m_c)
    return per_cell


def _average_fi_anchor_step(
    per_cell_results: Sequence[Dict[str, Any]],
    target_i: float,
    tol: float,
) -> Optional[Tuple[float, float, float, float, float, float, float]]:
    """Average F-I metrics across cells at one matched current anchor *target_i*."""
    c_i, f_i, inst_i, cnt_i, ad_i, br_i = [], [], [], [], [], []
    for m in per_cell_results:
        steps_m = [float(s) for s in m["current_steps"]]
        diffs = [abs(s - target_i) for s in steps_m]
        best_k = int(np.argmin(diffs)) if diffs else -1
        if best_k < 0 or diffs[best_k] > 1.5 * tol:
            return None
        c_i.append(steps_m[best_k])
        f_i.append(float(m["frequencies"][best_k]))
        for seq_k, acc_l, req_fin in (
            ("instantaneous_isi_frequencies", inst_i, False),
            ("spike_counts", cnt_i, False),
            ("adaptation_ratios", ad_i, True),
            ("broadening_indices", br_i, True),
        ):
            seq = m.get(seq_k) or []
            if best_k < len(seq) and (not req_fin or math.isfinite(float(seq[best_k]))):
                acc_l.append(float(seq[best_k]))
    sem_v = float(np.std(f_i, ddof=1) / math.sqrt(len(f_i))) if len(f_i) > 1 else 0.0
    return (
        float(np.mean(c_i)),
        float(np.mean(f_i)),
        sem_v,
        float(np.mean(inst_i)) if inst_i else 0.0,
        float(np.mean(cnt_i)) if cnt_i else 0.0,
        float(np.mean(ad_i)) if ad_i else float("nan"),
        float(np.mean(br_i)) if br_i else float("nan"),
    )


def _fit_mean_fi_curve_regression(
    mean_steps: Sequence[float],
    mean_freqs: Sequence[float],
    mean_counts: Sequence[float],
) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float], Optional[float], Optional[float]]:
    """Locate rheobase and fit linear OLS F-I gain up to peak firing rate prior to depolarization block."""
    from scipy.stats import linregress

    has_non_neg = any(c >= -1e-9 for c in mean_steps)
    rheo_idx = next(
        (i for i, cnt in enumerate(mean_counts) if cnt > 0.0 and (not has_non_neg or mean_steps[i] >= -1e-9)),
        -1,
    )
    if rheo_idx == -1:
        return None, None, None, None, None, None
    rheo_pa = float(mean_steps[rheo_idx])
    if rheo_idx >= len(mean_steps) - 1:
        return rheo_pa, None, None, None, None, None
    x_arr = np.asarray(mean_steps[rheo_idx:], dtype=float)
    y_arr = np.asarray(mean_freqs[rheo_idx:], dtype=float)
    pk_i = int(np.argmax(y_arr)) + 1
    x_arr, y_arr = x_arr[:pk_i], y_arr[:pk_i]
    if len(x_arr) < 2 or np.ptp(x_arr) <= 1e-9:
        return rheo_pa, None, None, None, None, None
    sl, ic, rv, pv, se = linregress(x_arr, y_arr)
    return rheo_pa, float(sl), float(ic), float(rv * rv), float(pv), float(se)


def average_cross_file_excitability_curves(
    file_entries: Sequence[Dict[str, Any]],
    sampling_rate: float,
    params: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Extract F-I curves per cell first (preserving jittered spikes) and average step-aligned curves across cells."""
    per_cell_results = _extract_per_cell_fi_curves(file_entries, sampling_rate, params)
    if not per_cell_results:
        return None
    if len(per_cell_results) == 1:
        return dict(per_cell_results[0])

    all_steps = [float(c) for m in per_cell_results for c in m["current_steps"]]
    clusters, tol = cluster_step_indices(all_steps, clamp_mode="current_clamp")
    anchors = sorted(float(np.mean([all_steps[i] for i in grp])) for grp in clusters)

    rows = [r for r in (_average_fi_anchor_step(per_cell_results, t_i, tol) for t_i in anchors) if r is not None]
    if not rows:
        return dict(per_cell_results[0])

    mean_steps = [r[0] for r in rows]
    mean_freqs = [r[1] for r in rows]
    sem_freqs = [r[2] for r in rows]
    mean_inst = [r[3] for r in rows]
    mean_counts = [r[4] for r in rows]
    mean_adapt = [r[5] for r in rows]
    mean_broad = [r[6] for r in rows]
    rheo_pa, fi_slope, fi_int, fi_r2, fi_p, fi_se = _fit_mean_fi_curve_regression(mean_steps, mean_freqs, mean_counts)

    base_out = dict(per_cell_results[0])
    base_out.update(
        {
            "rheobase_pa": rheo_pa,
            "fi_slope": fi_slope,
            "_fi_intercept": fi_int,
            "fi_intercept": fi_int,
            "fi_r_squared": fi_r2,
            "fi_p_value": fi_p,
            "fi_slope_se": fi_se,
            "max_freq_hz": float(max(mean_freqs)),
            "max_instantaneous_freq_hz": float(max(mean_inst)),
            "spike_counts": mean_counts,
            "frequencies": mean_freqs,
            "frequencies_sem": sem_freqs,
            "window_frequencies": list(mean_freqs),
            "instantaneous_isi_frequencies": mean_inst,
            "adaptation_ratios": mean_adapt,
            "broadening_indices": mean_broad,
            "current_steps": mean_steps,
            "contributing_file_count": len(per_cell_results),
        }
    )
    return base_out
