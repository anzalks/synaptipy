# -*- coding: utf-8 -*-
"""
Qt-free analysis discovery, min-max trace decimation, per-event pagination,
and low-RAM streaming execution over Synaptipy Recording objects.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from __future__ import annotations

import copy
import inspect
import logging
import math
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np

from synaptipy.core.analysis.contracts import PER_EVENT_COLUMN_SPECS
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline
from synaptipy.core.protocols import ProtocolMap, requirement_for_analysis, resolve_protocols
from synaptipy.core.trial_qc import TrialQCDecision, assess_trial_eligibility, summarise_trial_qc
from synaptipy.shared.error_handling import AnalysisError, AnalysisNotConfigured, UnitError

log = logging.getLogger(__name__)

_ARRAY_INLINE_LIMIT = 16
_ARRAY_PREVIEW_COUNT = 8


def _ensure_core_analyses_imported() -> None:
    """Ensure built-in analysis modules have registered with AnalysisRegistry."""
    import synaptipy.core.analysis  # noqa: F401


def _is_pure_method_selector(meta: Dict[str, Any]) -> bool:
    """Return True when a registry entry is a UI tab aggregator without direct parameters."""
    return bool(meta.get("method_selector")) and not meta.get("ui_params")


def _method_selector_error(analysis_name: str, meta: Dict[str, Any]) -> str:
    """Format a descriptive message when a UI aggregator entry is invoked directly."""
    selector_map = meta.get("method_selector")
    methods = [str(m) for m in selector_map.values()] if isinstance(selector_map, dict) else []
    hint = f" Choose one of: {', '.join(methods)}." if methods else ""
    return f"'{analysis_name}' is a UI method aggregator, not a standalone analysis.{hint}"


def _clean_float(val: float) -> Optional[float]:
    """Return finite Python float or None for NaN/Inf."""
    return val if math.isfinite(val) else None


def _json_safe_scalar(value: Any) -> Tuple[bool, Any]:
    """Attempt scalar JSON coercion, returning (handled, coerced_value)."""
    if value is None or isinstance(value, (str, bool)):
        return True, value
    if isinstance(value, np.bool_):
        return True, bool(value)
    if isinstance(value, (int, np.integer)):
        return True, int(value)
    if isinstance(value, (float, np.floating)):
        return True, _clean_float(float(value))
    if isinstance(value, Path):
        return True, str(value)
    return False, value


def _json_safe(value: Any) -> Any:
    """Recursively coerce arbitrary registry/metric values into strict JSON-safe types."""
    handled, coerced = _json_safe_scalar(value)
    if handled:
        return coerced
    if isinstance(value, Enum):
        return _json_safe(value.value)
    if isinstance(value, np.ndarray):
        return _json_safe(value.tolist())
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


def _is_core_analysis_entry(name: str) -> bool:
    """Determine whether *name* belongs to Synaptipy's built-in core analysis set."""
    if AnalysisRegistry._core_analyses:
        return name in AnalysisRegistry._core_analyses
    func = AnalysisRegistry.get_function(name)
    return bool(func is not None and getattr(func, "__module__", "").startswith("synaptipy.core.analysis"))


def _expects_list_flag(meta: Dict[str, Any]) -> bool:
    """Extract effective expects_list flag from top-level metadata or batch_config."""
    batch_cfg = meta.get("batch_config") if isinstance(meta.get("batch_config"), dict) else {}
    return bool(meta.get("expects_list", False) or batch_cfg.get("expects_list", False))


def _build_analysis_summary_entry(
    name: str,
    meta: Dict[str, Any],
    is_core: bool,
    compact: bool,
) -> Dict[str, Any]:
    """Serialize one executable analysis summary in either compact or full verbose form."""
    req_dict = _json_safe(requirement_for_analysis(name).as_dict())
    expects_list = _expects_list_flag(meta)
    units = list(meta.get("supported_channel_units", ()) or ())
    sec_req = _json_safe(meta.get("requires_secondary_channel"))
    if not compact:
        return {
            "name": name,
            "label": str(meta.get("label") or name),
            "description": str(meta.get("description") or ""),
            "expects_list": expects_list,
            "supported_channel_units": units,
            "protocol_requirements": req_dict,
            "requires_secondary_channel": sec_req,
            "is_plugin": not is_core,
        }

    if isinstance(req_dict, dict):
        compact_req: Dict[str, Any] = {"families": req_dict.get("families", ["signal_only"])}
        for flag_key in ("requires_command", "requires_stimulus_timing", "requires_multi_trial"):
            if req_dict.get(flag_key):
                compact_req[flag_key] = True
        req_dict = compact_req
    summary: Dict[str, Any] = {
        "name": name,
        "label": str(meta.get("label") or name),
        "expects_list": expects_list,
        "protocol_requirements": req_dict,
        "is_plugin": not is_core,
    }
    if units:
        summary["supported_channel_units"] = units
    if sec_req:
        summary["requires_secondary_channel"] = sec_req
    return summary


def list_executable_analyses(include_plugins: bool = True, *, compact: bool = False) -> List[Dict[str, Any]]:
    """Return sorted JSON-safe summaries of runnable analyses (excluding pure UI aggregators)."""
    _ensure_core_analyses_imported()
    summaries: List[Dict[str, Any]] = []
    for name in sorted(AnalysisRegistry.list_analysis()):
        is_core = _is_core_analysis_entry(name)
        if not include_plugins and not is_core:
            continue
        meta = AnalysisRegistry.get_metadata(name)
        if _is_pure_method_selector(meta):
            continue
        summaries.append(_build_analysis_summary_entry(name, meta, is_core, compact))
    return summaries


def get_analysis_schema_dict(analysis_name: str) -> Dict[str, Any]:
    """Return the full JSON-safe schema and parameter specification for *analysis_name*."""
    _ensure_core_analyses_imported()
    func = AnalysisRegistry.get_function(analysis_name)
    if func is None:
        raise KeyError(f"Analysis '{analysis_name}' is not registered.")
    meta = AnalysisRegistry.get_metadata(analysis_name)
    return {
        "name": str(analysis_name),
        "label": str(meta.get("label") or analysis_name),
        "type": str(meta.get("type", "analysis")),
        "description": str(meta.get("description") or ""),
        "expects_list": _expects_list_flag(meta),
        "supported_channel_units": list(meta.get("supported_channel_units", ()) or ()),
        "protocol_requirements": _json_safe(requirement_for_analysis(analysis_name).as_dict()),
        "requires_secondary_channel": _json_safe(meta.get("requires_secondary_channel")),
        "ui_params": _json_safe(meta.get("ui_params", []) or []),
        "plots": _json_safe(meta.get("plots", []) or []),
    }


def _minmax_bin_indices(y: np.ndarray, max_points: int) -> np.ndarray:
    """Compute sorted unique sample indices preserving per-bin minima, maxima, and endpoints."""
    n_samples = int(y.size)
    reserve_endpoints = 2 if max_points >= 6 else 0
    n_bins = max(1, (max_points - reserve_endpoints) // 2)
    bin_size = max(1, (n_samples + n_bins - 1) // n_bins)
    full_bins = n_samples // bin_size
    main_len = full_bins * bin_size

    parts: List[np.ndarray] = []
    if reserve_endpoints:
        parts.append(np.array([0], dtype=np.intp))

    if full_bins > 0:
        y_2d = y[:main_len].reshape(full_bins, bin_size)
        offsets = np.arange(full_bins, dtype=np.intp) * bin_size
        idx_min = offsets + np.argmin(y_2d, axis=1)
        idx_max = offsets + np.argmax(y_2d, axis=1)
        first = np.minimum(idx_min, idx_max)
        second = np.maximum(idx_min, idx_max)
        parts.append(np.column_stack((first, second)).ravel())

    if main_len < n_samples:
        rem = y[main_len:]
        r_min = main_len + int(np.argmin(rem))
        r_max = main_len + int(np.argmax(rem))
        parts.append(np.array([min(r_min, r_max), max(r_min, r_max)], dtype=np.intp))

    if reserve_endpoints:
        parts.append(np.array([n_samples - 1], dtype=np.intp))

    unique_idx = np.unique(np.concatenate(parts))
    if unique_idx.size > max_points:
        keep = np.linspace(0, unique_idx.size - 1, max_points, dtype=np.intp)
        unique_idx = unique_idx[keep]
    return unique_idx


def downsample_trace_minmax(
    data: np.ndarray,
    time: np.ndarray,
    max_points: int = 600,
) -> Tuple[np.ndarray, np.ndarray]:
    """Decimate a 1-D trace with a vectorized peak-preserving min-max envelope."""
    y = np.asarray(data, dtype=float)
    t = np.asarray(time, dtype=float)
    if y.ndim != 1 or t.ndim != 1 or y.size != t.size:
        raise ValueError("data and time must be 1-D arrays of equal length.")
    budget = max(2, int(max_points))
    if y.size <= budget:
        return y.copy(), t.copy()

    if bool(np.isnan(y).any() or np.isnan(t).any()):
        finite_idx = np.flatnonzero(np.isfinite(y) & np.isfinite(t))
        if finite_idx.size == 0:
            return y[:budget].copy(), t[:budget].copy()
        if finite_idx.size <= budget:
            return y[finite_idx].copy(), t[finite_idx].copy()
        chosen = finite_idx[_minmax_bin_indices(y[finite_idx], budget)]
        return y[chosen].copy(), t[chosen].copy()

    chosen = _minmax_bin_indices(y, budget)
    return y[chosen].copy(), t[chosen].copy()


def _shift_index_metrics(metrics: Dict[str, Any], win_offset: int) -> None:
    """Shift sample-index arrays in *metrics* (and optional _result_obj) by *win_offset*."""
    for idx_k in ("spike_indices", "event_indices", "threshold_indices"):
        if idx_k in metrics and metrics[idx_k] is not None:
            try:
                metrics[idx_k] = np.asarray(metrics[idx_k], dtype=int) + win_offset
            except (TypeError, ValueError, AttributeError):
                pass
    res_obj = metrics.get("_result_obj")
    if res_obj is not None and getattr(res_obj, "event_indices", None) is not None:
        try:
            res_obj.event_indices = np.asarray(res_obj.event_indices, dtype=int) + win_offset
        except (TypeError, ValueError, AttributeError):
            pass


def _expand_mask_and_cleaned_trace(metrics: Dict[str, Any], win_offset: int, full_trace: np.ndarray) -> None:
    """Expand window-local artifact_mask and _artifact_cleaned_trace back to full-sweep length."""
    full_arr = np.asarray(full_trace)
    full_len = int(len(full_arr))
    res_obj = metrics.get("_result_obj")

    am_raw = metrics.get("artifact_mask")
    if am_raw is None and res_obj is not None:
        am_raw = getattr(res_obj, "artifact_mask", None)
    if am_raw is not None and 0 <= win_offset and full_len > len(am_raw) and (win_offset + len(am_raw)) <= full_len:
        full_mask = np.zeros(full_len, dtype=bool)
        full_mask[win_offset : win_offset + len(am_raw)] = np.asarray(am_raw, dtype=bool)
        metrics["artifact_mask"] = full_mask
        if res_obj is not None and hasattr(res_obj, "artifact_mask"):
            res_obj.artifact_mask = full_mask

    ac_raw = metrics.get("_artifact_cleaned_trace")
    if ac_raw is not None and 0 <= win_offset and full_len > len(ac_raw) and (win_offset + len(ac_raw)) <= full_len:
        full_clean = np.asarray(full_arr, dtype=float).copy()
        full_clean[win_offset : win_offset + len(ac_raw)] = np.asarray(ac_raw, dtype=float)
        metrics["_artifact_cleaned_trace"] = full_clean


def remap_window_sliced_metrics(
    metrics: Dict[str, Any],
    win_offset: int,
    full_trace: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """Restore window-sliced index arrays, artifact masks, and cleaned traces to full-sweep coordinates."""
    if not isinstance(metrics, dict):
        return metrics
    offset = int(win_offset or 0)
    if offset > 0:
        _shift_index_metrics(metrics, offset)
    if full_trace is not None:
        _expand_mask_and_cleaned_trace(metrics, offset, full_trace)
    return metrics


def _detect_event_count(metrics: Dict[str, Any]) -> int:
    """Infer aligned discrete event count from standard event/spike metric arrays."""
    raw_auc = metrics.get("event_aucs")
    if isinstance(raw_auc, (list, tuple, np.ndarray)) and len(raw_auc) > 0:
        return len(raw_auc)
    for time_key in ("peak_times", "event_times", "spike_times", "_event_times", "_peak_times"):
        raw_t = metrics.get(time_key)
        if not isinstance(raw_t, (list, tuple, np.ndarray)) or len(raw_t) == 0:
            continue
        try:
            t_arr = np.asarray(raw_t, dtype=float)
        except (TypeError, ValueError):
            continue
        if t_arr.ndim == 1 and np.any(np.isfinite(t_arr)):
            return int(t_arr.size)
    return 0


def _collect_aligned_event_columns(metrics: Dict[str, Any], n_events: int) -> List[Tuple[str, np.ndarray]]:
    """Collect aligned 1-D float arrays matching PER_EVENT_COLUMN_SPECS of length *n_events*."""
    cols: List[Tuple[str, np.ndarray]] = []
    for header, cand_keys in PER_EVENT_COLUMN_SPECS:
        for ck in cand_keys:
            raw_v = metrics.get(ck)
            if not isinstance(raw_v, (list, tuple, np.ndarray)) or len(raw_v) != n_events:
                continue
            try:
                v_arr = np.asarray(raw_v, dtype=float)
            except (TypeError, ValueError):
                continue
            if v_arr.ndim == 1 and np.any(np.isfinite(v_arr)):
                cols.append((header, v_arr))
                break
    return cols


def extract_per_event_rows(  # noqa: C901
    metrics: Dict[str, Any],
    offset: int = 0,
    limit: int = 100,
) -> Dict[str, Any]:
    """Align PER_EVENT_COLUMN_SPECS arrays into a paginated JSON-safe event table."""
    safe_offset = max(0, int(offset))
    req_limit = max(0, int(limit))
    empty = {"total_events": 0, "offset": safe_offset, "limit": req_limit, "columns": [], "rows": []}
    if not isinstance(metrics, dict):
        return empty

    per_trial_raw = metrics.get("_per_trial_raw")
    if isinstance(per_trial_raw, list) and per_trial_raw:
        all_rows: List[Dict[str, Any]] = []
        col_order: List[str] = ["trial_index", "event_index"]
        for sw_idx, sw_m in per_trial_raw:
            if not isinstance(sw_m, dict):
                continue
            sub = extract_per_event_rows(sw_m, offset=0, limit=1_000_000)
            for c_name in sub["columns"]:
                if c_name not in col_order:
                    col_order.append(c_name)
            for r_item in sub["rows"]:
                all_rows.append({"trial_index": int(sw_idx), **r_item})
        total_ev = len(all_rows)
        if total_ev == 0:
            return empty
        start = min(safe_offset, total_ev)
        end = min(start + req_limit, total_ev)
        return {
            "total_events": total_ev,
            "offset": safe_offset,
            "limit": req_limit,
            "columns": col_order,
            "rows": all_rows[start:end],
        }

    n_events = _detect_event_count(metrics)
    cols = _collect_aligned_event_columns(metrics, n_events) if n_events > 0 else []
    if n_events == 0 or not cols:
        return empty

    raw_types = metrics.get("event_types")
    has_types = isinstance(raw_types, (list, tuple, np.ndarray)) and len(raw_types) == n_events
    columns = ["event_index"] + (["event_type"] if has_types else []) + [h for h, _ in cols]

    start = min(safe_offset, n_events)
    end = min(start + req_limit, n_events)
    rows: List[Dict[str, Any]] = []
    for idx in range(start, end):
        row: Dict[str, Any] = {"event_index": idx}
        if has_types:
            row["event_type"] = str(raw_types[idx])
        for header, arr in cols:
            row[header] = _clean_float(float(arr[idx]))
        rows.append(row)

    return {
        "total_events": n_events,
        "offset": safe_offset,
        "limit": req_limit,
        "columns": columns,
        "rows": rows,
    }


def _summarize_numeric_1d(num_arr: np.ndarray, length: int) -> Dict[str, Any]:
    """Summarize a long 1-D numeric array into count, min/max/mean, and preview."""
    finite = num_arr[np.isfinite(num_arr)]
    return {
        "count": int(length),
        "finite_count": int(finite.size),
        "min": float(np.min(finite)) if finite.size else None,
        "max": float(np.max(finite)) if finite.size else None,
        "mean": float(np.mean(finite)) if finite.size else None,
        "preview": [_clean_float(float(x)) for x in num_arr[:_ARRAY_PREVIEW_COUNT]],
    }


def _summarize_1d_sequence(seq: Sequence[Any] | np.ndarray) -> Any:
    """Keep short 1-D arrays inline and summarize larger arrays into compact JSON metadata."""
    arr_obj = np.asarray(seq) if isinstance(seq, np.ndarray) else None
    if arr_obj is not None and arr_obj.ndim > 1:
        return {"shape": list(arr_obj.shape), "dtype": str(arr_obj.dtype)}

    length = len(seq)
    if length <= _ARRAY_INLINE_LIMIT:
        return [_json_safe(item) for item in seq]

    if arr_obj is not None and arr_obj.dtype == np.bool_:
        return {
            "count": int(length),
            "true_count": int(np.count_nonzero(arr_obj)),
            "preview": arr_obj[:_ARRAY_PREVIEW_COUNT].astype(bool).tolist(),
        }

    try:
        num_arr = np.asarray(seq, dtype=float)
        if num_arr.ndim == 1:
            return _summarize_numeric_1d(num_arr, length)
    except (TypeError, ValueError):
        pass

    return {"count": int(length), "preview": [_json_safe(item) for item in list(seq)[:_ARRAY_PREVIEW_COUNT]]}


def _sanitize_metric_value(value: Any) -> Any:
    """Sanitize a single metric value into a compact, strict-JSON representation."""
    handled, coerced = _json_safe_scalar(value)
    if handled:
        return coerced
    if isinstance(value, np.ndarray):
        return _sanitize_metric_value(value.item()) if value.ndim == 0 else _summarize_1d_sequence(value)
    if isinstance(value, (list, tuple)):
        return _summarize_1d_sequence(value)
    if isinstance(value, dict):
        return sanitize_public_metrics(value)
    return _json_safe(value)


def sanitize_public_metrics(metrics: Dict[str, Any]) -> Dict[str, Any]:
    """Strip private '_' keys, replace NaN/Inf with None, and summarize large 1-D arrays."""
    if not isinstance(metrics, dict):
        return {}
    out: Dict[str, Any] = {}
    for key, val in metrics.items():
        k_str = str(key)
        if k_str.startswith("_") or k_str == "plot_payload":
            continue
        if k_str == "per_trial_metrics" and isinstance(val, list):
            out[k_str] = [
                (
                    {"trial_index": int(item["trial_index"]), "metrics": sanitize_public_metrics(item["metrics"])}
                    if isinstance(item, dict) and "trial_index" in item and isinstance(item.get("metrics"), dict)
                    else _json_safe(item)
                )
                for item in val
            ]
        else:
            out[k_str] = _sanitize_metric_value(val)
    return out


def _resolve_channel_entry(recording: Recording, selector: str) -> Tuple[str, Channel]:
    """Resolve a channel from *recording* by dict key, channel.id, or channel.name."""
    sel = str(selector)
    if sel in recording.channels:
        return sel, recording.channels[sel]
    for ch_key, candidate in recording.channels.items():
        if sel in (str(ch_key), str(getattr(candidate, "id", "") or ""), str(getattr(candidate, "name", "") or "")):
            return str(ch_key), candidate
    raise KeyError(f"Channel '{selector}' not found in recording.")


def _is_manual_stimulus_timing_active(meta: Dict[str, Any], params: Dict[str, Any]) -> bool:
    """Return True when registry manual_stimulus_timing mode is active in *params*."""
    manual_cfg = meta.get("manual_stimulus_timing")
    if not isinstance(manual_cfg, dict) or not manual_cfg.get("param"):
        return False
    param_name = str(manual_cfg["param"])
    default_val = None
    for ui_p in meta.get("ui_params", []) or []:
        if isinstance(ui_p, dict) and ui_p.get("name") == param_name:
            default_val = ui_p.get("default")
            break
    return params.get(param_name, default_val) == manual_cfg.get("manual_value")


def _forward_channel_units(
    analysis_func: Callable,
    analysis_name: str,
    meta: Dict[str, Any],
    run_params: Dict[str, Any],
    channel_units: str,
) -> None:
    """Inject physical channel_units into *run_params* when accepted by *analysis_func*."""
    units_clean = channel_units.strip()
    if not units_clean or units_clean == "unknown":
        return
    if analysis_name == "rin_analysis":
        run_params.setdefault("units", units_clean)
    if "channel_units" in run_params:
        return
    try:
        sig = inspect.signature(analysis_func)
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        declares_units = bool(meta.get("ui_params") or meta.get("supported_channel_units"))
        if "channel_units" in sig.parameters or (accepts_kw and declares_units):
            run_params["channel_units"] = units_clean
    except (TypeError, ValueError):
        pass


def _prepare_run_params(
    analysis_func: Callable,
    analysis_name: str,
    meta: Dict[str, Any],
    channel_units: str,
    caller_params: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Merge UI parameter defaults, caller overrides, and unit forwarding."""
    run_params: Dict[str, Any] = {}
    for ui_p in meta.get("ui_params", []) or []:
        if isinstance(ui_p, dict) and "name" in ui_p and "default" in ui_p:
            run_params[str(ui_p["name"])] = copy.deepcopy(ui_p["default"])
    if caller_params:
        run_params.update(copy.deepcopy(caller_params))
    _forward_channel_units(analysis_func, analysis_name, meta, run_params, channel_units)
    return run_params


def _resolve_secondary_requirement(
    recording: Recording,
    analysis_name: str,
    meta: Dict[str, Any],
    run_params: Dict[str, Any],
    secondary_channel_id: Optional[str],
) -> Tuple[Optional[Channel], str, bool]:
    """Validate secondary channel declarations and return (channel, param_name, stimulus_timing_supplied)."""
    manual_timing = _is_manual_stimulus_timing_active(meta, run_params)
    sec_cfg = meta.get("requires_secondary_channel")
    selector = secondary_channel_id or run_params.pop("secondary_channel", None)
    if not isinstance(sec_cfg, dict):
        return None, "", manual_timing

    param_name = str(sec_cfg.get("param_name", "secondary_data"))
    if param_name in run_params:
        return None, param_name, True

    if selector:
        try:
            _, sec_ch = _resolve_channel_entry(recording, str(selector))
        except KeyError as exc:
            msg = f"Secondary channel '{selector}' was not found in this recording."
            raise AnalysisNotConfigured(msg) from exc
        return sec_ch, param_name, True

    if not manual_timing and not bool(sec_cfg.get("optional")):
        raise AnalysisNotConfigured(
            f"Analysis '{analysis_name}' requires a secondary channel (provide secondary_channel_id)."
        )
    return None, param_name, manual_timing


def _validate_trial_bounds(indices: Sequence[int], n_trials: int) -> List[int]:
    """Ensure all trial indices lie in [0, n_trials)."""
    out: List[int] = []
    for raw_idx in indices:
        idx = int(raw_idx)
        if idx < 0 or idx >= n_trials:
            raise IndexError(f"Trial index {idx} out of range for channel with {n_trials} trials.")
        out.append(idx)
    return out


def _determine_candidate_indices(
    channel: Channel,
    scope: str,
    trial_index: int,
    trial_indices: Optional[Sequence[int]],
    expects_list: bool,
    requires_multi_trial: bool,
) -> Tuple[str, List[int]]:
    """Determine normalized execution scope and candidate trial indices."""
    n_trials = int(channel.num_trials)
    if n_trials <= 0:
        raise AnalysisError(f"Channel '{channel.id}' contains no trials.")

    norm_scope = str(scope or "first_trial").strip().lower()
    if norm_scope == "first_trial" and expects_list and requires_multi_trial and n_trials > 1:
        norm_scope = "channel_set"

    if norm_scope in ("first_trial", "single", "trial", "specific_trial"):
        chosen = int(trial_indices[0]) if (norm_scope == "first_trial" and trial_indices) else int(trial_index)
        return norm_scope, _validate_trial_bounds([chosen], n_trials)

    if norm_scope in ("average", "all_trials", "channel_set", "selected_trials", "multi_trial"):
        if trial_indices is not None:
            return norm_scope, _validate_trial_bounds(trial_indices, n_trials)
        return norm_scope, list(range(n_trials))

    raise ValueError(f"Unsupported analysis scope '{scope}'.")


def _enforce_protocol_compatibility(
    recording: Recording,
    channel: Channel,
    analysis_name: str,
    candidate_indices: Sequence[int],
    combine_trials: bool,
    stimulus_timing_supplied: bool,
) -> None:
    """Verify ProtocolMap compatibility across candidate trials using core.protocols.resolve_protocols."""
    if not isinstance(getattr(recording, "protocol_map", None), ProtocolMap):
        return
    fingerprints: Set[str] = set()
    for idx in candidate_indices:
        _, t_vec, was_unloaded = _read_sweep_streaming(channel, idx)
        try:
            duration = float(t_vec[-1]) if (t_vec is not None and len(t_vec) > 0) else None
        finally:
            _release_if_streamed(channel, idx, was_unloaded)
        resolved_list = resolve_protocols(
            recording,
            idx,
            duration,
            analysis_name,
            stimulus_timing_supplied=stimulus_timing_supplied,
        )
        for ctx in resolved_list:
            if ctx.status == "incompatible":
                reason = "; ".join(ctx.missing) or "incompatible protocol segment"
                msg = f"Protocol incompatible for '{analysis_name}' on trial {idx}: {reason}."
                raise AnalysisNotConfigured(msg)
            if not ctx.assignment.assignment_id.startswith("implicit-signal-only-"):
                fingerprints.add(ctx.protocol_fingerprint)

    if combine_trials and len(fingerprints) > 1:
        raise AnalysisNotConfigured("Cannot combine explicit mixed-protocol segments; select one protocol group.")


def _read_sweep_streaming(channel: Channel, idx: int) -> Tuple[Optional[np.ndarray], Optional[np.ndarray], bool]:
    """Fetch one sweep thread-safely and record whether it was lazily loaded on demand."""
    if channel.loader is None:
        return channel.get_data(idx), channel.get_relative_time_vector(idx), False
    with channel._load_lock:
        was_unloaded = idx >= len(channel.data_trials) or channel.data_trials[idx] is None
        d_raw = channel.get_data(idx)
        t_raw = channel.get_relative_time_vector(idx)
        if was_unloaded and d_raw is not None:
            d_raw = np.array(d_raw, dtype=float, copy=True)
    return d_raw, t_raw, was_unloaded


def _release_if_streamed(channel: Channel, idx: int, was_unloaded: bool) -> None:
    """Evict a transiently loaded lazy sweep thread-safely so multi-sweep streaming stays O(1) in RAM."""
    if was_unloaded:
        if hasattr(channel, "evict_loaded_trial"):
            channel.evict_loaded_trial(idx)
        elif 0 <= idx < len(channel.data_trials):
            channel.data_trials[idx] = None


def _accumulate_sweep_sum(
    running_sum: Optional[np.ndarray],
    running_counts: Optional[np.ndarray],
    ref_time: Optional[np.ndarray],
    d_arr: np.ndarray,
    t_arr: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Accumulate *d_arr* into running sum/count buffers, extending length if needed."""
    if running_sum is None or running_counts is None or ref_time is None:
        return d_arr.copy(), np.ones(d_arr.size, dtype=np.int64), t_arr.copy()
    if d_arr.size > running_sum.size:
        ext_sum = np.zeros(d_arr.size, dtype=np.float64)
        ext_cnt = np.zeros(d_arr.size, dtype=np.int64)
        ext_sum[: running_sum.size] = running_sum
        ext_cnt[: running_counts.size] = running_counts
        running_sum, running_counts, ref_time = ext_sum, ext_cnt, t_arr.copy()
    running_sum[: d_arr.size] += d_arr
    running_counts[: d_arr.size] += 1
    return running_sum, running_counts, ref_time


def _stream_average_trace(
    channel: Channel,
    candidate_indices: Sequence[int],
    excluded_set: Set[int],
    pipeline: Optional[SignalProcessingPipeline],
    sampling_rate: float,
    *,
    context_traces_out: Optional[List[Tuple[np.ndarray, np.ndarray]]] = None,
    context_max_sweeps: int = 10,
    context_max_points: int = 1000,
) -> Tuple[np.ndarray, np.ndarray, List[TrialQCDecision], List[int]]:
    """Stream sweeps one at a time into a running average without allocating a full N x M matrix."""
    has_steps = bool(pipeline is not None and pipeline.get_steps())
    running_sum: Optional[np.ndarray] = None
    running_counts: Optional[np.ndarray] = None
    ref_time: Optional[np.ndarray] = None
    decisions: List[TrialQCDecision] = []
    included_indices: List[int] = []

    for idx in candidate_indices:
        raw_d, raw_t, was_unloaded = _read_sweep_streaming(channel, idx)
        try:
            decision = assess_trial_eligibility(raw_d, raw_t, idx, manually_excluded=excluded_set)
            decisions.append(decision)
            if not decision.included:
                continue
            d_arr = np.asarray(raw_d, dtype=np.float64)
            t_arr = np.asarray(raw_t, dtype=np.float64)
            if has_steps and pipeline is not None:
                try:
                    proc = pipeline.process(
                        d_arr, sampling_rate, time_vector=t_arr, trial_index=idx, units=channel.units
                    )
                except TypeError:
                    proc = pipeline.process(d_arr, sampling_rate, time_vector=t_arr, trial_index=idx)
                if proc is not None:
                    d_arr = np.asarray(proc, dtype=np.float64)
            if context_traces_out is not None and len(context_traces_out) < context_max_sweeps:
                ctx_y, ctx_x = downsample_trace_minmax(d_arr, t_arr, max_points=context_max_points)
                context_traces_out.append((ctx_x, ctx_y))
            running_sum, running_counts, ref_time = _accumulate_sweep_sum(
                running_sum, running_counts, ref_time, d_arr, t_arr
            )
            included_indices.append(idx)
        finally:
            _release_if_streamed(channel, idx, was_unloaded)

    if running_sum is None or running_counts is None or ref_time is None or not included_indices:
        raise AnalysisError(f"No eligible trials available for averaging on channel '{channel.id}'.")

    return running_sum / np.maximum(running_counts, 1), ref_time, decisions, included_indices


def _slice_trace_window(
    data: np.ndarray,
    time: np.ndarray,
    time_window: Optional[Tuple[float, float]],
) -> Tuple[np.ndarray, np.ndarray, int]:
    """Slice 1-D *data* and *time* to *time_window*, returning ``(sliced_data, sliced_time, win_offset)``."""
    if time_window is None:
        return data, time, 0
    t_start, t_end = float(time_window[0]), float(time_window[1])
    if t_end <= t_start:
        raise ValueError(f"time_window end ({t_end}) must be greater than start ({t_start}).")
    mask = (time >= t_start) & (time <= t_end)
    if not np.any(mask):
        raise AnalysisError(f"No samples fall within time_window ({t_start}, {t_end}).")
    win_offset = int(np.flatnonzero(mask)[0])
    return data[mask], time[mask], win_offset


def _func_accepts_var_kwargs(analysis_func: Callable) -> bool:
    """Return True when *analysis_func* accepts arbitrary **kwargs."""
    try:
        sig = inspect.signature(analysis_func)
        return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    except (TypeError, ValueError):
        return False


def _inject_command_waveforms(
    run_params: Dict[str, Any],
    channel: Channel,
    included_indices: Sequence[int],
    win_slice: Optional[Tuple[int, int]],
) -> None:
    """Inject aligned _command_trials and _trial_t_starts_s when available on *channel*."""
    raw_cmd = getattr(channel, "current_data_trials", None) or []
    if raw_cmd and "_command_trials" not in run_params:
        cmd_sel: List[np.ndarray] = []
        for idx in included_indices:
            if 0 <= idx < len(raw_cmd) and raw_cmd[idx] is not None:
                cmd_sel.append(np.asarray(raw_cmd[idx]))
        if len(cmd_sel) == len(included_indices):
            if win_slice is not None:
                w0, w1 = win_slice
                cmd_sel = [arr[w0:w1] if len(arr) >= w1 else arr for arr in cmd_sel]
            run_params["_command_trials"] = cmd_sel
            run_params["_command_units"] = getattr(channel, "current_units", None)

    raw_ts = getattr(channel, "t_starts", None) or []
    if raw_ts and "_trial_t_starts_s" not in run_params:
        ts_sel = [float(raw_ts[i]) for i in included_indices if 0 <= i < len(raw_ts) and raw_ts[i] is not None]
        if len(ts_sel) == len(included_indices):
            run_params["_trial_t_starts_s"] = ts_sel


def _inject_multi_trial_context(
    analysis_func: Callable,
    run_params: Dict[str, Any],
    recording: Recording,
    channel: Channel,
    included_indices: Sequence[int],
    win_slice: Optional[Tuple[int, int]] = None,
) -> None:
    """Forward command trials, trial start timestamps, ABF epochs, and ProtocolMap to list-based analyses."""
    if not _func_accepts_var_kwargs(analysis_func):
        return
    _inject_command_waveforms(run_params, channel, included_indices, win_slice)
    rec_meta = getattr(recording, "metadata", None)
    if isinstance(rec_meta, dict) and "abf_epochs" in rec_meta:
        run_params.setdefault("_abf_epochs", rec_meta["abf_epochs"])
        run_params.setdefault("_abf_holding_level", rec_meta.get("abf_holding_level", 0.0))
        run_params.setdefault("_abf_pre_epoch_samples", rec_meta.get("abf_pre_epoch_samples", 0))
    if getattr(recording, "protocol_map", None) is not None:
        run_params.setdefault("_protocol_map", recording.protocol_map)


def _ensure_raw_arrays_attached(raw_metrics: Dict[str, Any]) -> None:
    """Populate ``_raw_arrays`` on *raw_metrics* when 1-D event/spike/curve vectors are present."""
    if not isinstance(raw_metrics, dict):
        return
    existing = raw_metrics.get("_raw_arrays")
    if isinstance(existing, dict) and existing:
        return
    candidate_keys = (
        "spike_times",
        "spike_voltages",
        "spike_amplitudes",
        "event_times",
        "peak_times",
        "event_amplitudes",
        "event_local_amplitudes",
        "event_fitted_amplitudes",
        "event_peaks",
        "event_raw_summated_peaks",
        "event_peeled_rest_peaks",
        "event_raw_summated_times_s",
        "event_baselines",
        "event_onset_times_s",
        "event_end_times_s",
        "event_stim_onsets_s",
        "event_stim_to_peak_ms",
        "event_onset_to_peak_ms",
        "event_rise_times_ms",
        "event_tau_rise_ms",
        "event_decay_times_ms",
        "event_tau_decay_ms",
        "event_tau_fast_ms",
        "event_tau_slow_ms",
        "event_fwhm_ms",
        "event_aucs",
        "event_charges",
        "event_types",
        "separated_spike_times",
        "separated_spike_peaks",
        "separated_spike_thresholds",
        "separated_spike_amplitudes",
        "separated_spike_half_widths_ms",
        "separated_spike_cut_starts_s",
        "separated_spike_shoulder_ends_s",
        "separated_spike_stim_to_peak_ms",
        "separated_spike_falloff_taus_ms",
        "separated_spike_aucs",
    )
    extracted: Dict[str, Any] = {}
    for k in candidate_keys:
        val = raw_metrics.get(k)
        if isinstance(val, (list, tuple, np.ndarray)) and len(val) > 0:
            extracted[k] = np.asarray(val)
    if extracted:
        raw_metrics["_raw_arrays"] = extracted


def _execute_single_or_average(
    analysis_name: str,
    full_data: np.ndarray,
    full_time: np.ndarray,
    sampling_rate: float,
    run_params: Dict[str, Any],
    sec_channel: Optional[Channel],
    sec_param_name: str,
    sec_indices: Sequence[int],
    average_sec: bool,
    time_window: Optional[Tuple[float, float]],
) -> Tuple[Dict[str, Any], List[str]]:
    """Execute a 1-D trace analysis with optional window slicing and coordinate remapping."""
    d_exec, t_exec, win_offset = _slice_trace_window(full_data, full_time, time_window)
    call_params = dict(run_params)

    if sec_channel is not None and sec_param_name and sec_param_name not in call_params:
        if average_sec:
            sec_d, _, _, _ = _stream_average_trace(sec_channel, sec_indices, set(), None, sampling_rate)
        else:
            sec_raw, _, sec_unloaded = _read_sweep_streaming(sec_channel, sec_indices[0])
            try:
                if sec_raw is None:
                    raise AnalysisError(f"Secondary channel '{sec_channel.id}' has no data at trial {sec_indices[0]}.")
                sec_d = np.array(sec_raw, dtype=float, copy=sec_unloaded)
            finally:
                _release_if_streamed(sec_channel, sec_indices[0], sec_unloaded)
        if len(sec_d) == len(full_time) and len(t_exec) < len(sec_d):
            sec_d = sec_d[win_offset : win_offset + len(t_exec)]
        call_params[sec_param_name] = sec_d

    res = AnalysisRegistry.execute(analysis_name, d_exec, t_exec, sampling_rate, **call_params)
    raw_metrics = dict(res.metrics)
    for pk, pv in res.plot_payload.items():
        raw_metrics.setdefault(pk, pv)

    if win_offset > 0 or len(d_exec) < len(full_data):
        remap_window_sliced_metrics(raw_metrics, win_offset, full_trace=full_data)
    _ensure_raw_arrays_attached(raw_metrics)

    return raw_metrics, list(res.warnings)


def _collect_eligible_trials(  # noqa: C901
    channel: Channel,
    candidate_indices: Sequence[int],
    excluded_set: Set[int],
    pipeline: Optional[SignalProcessingPipeline],
    sampling_rate: float,
    time_window: Optional[Tuple[float, float]],
) -> Tuple[List[np.ndarray], List[np.ndarray], List[TrialQCDecision], List[int], Optional[Tuple[int, int]]]:
    """Load, QC-filter, preprocess, and optionally window-slice multiple sweeps."""
    has_steps = bool(pipeline is not None and pipeline.get_steps())
    data_list: List[np.ndarray] = []
    time_list: List[np.ndarray] = []
    decisions: List[TrialQCDecision] = []
    included: List[int] = []
    first_win_bounds: Optional[Tuple[int, int]] = None

    for idx in candidate_indices:
        raw_d, raw_t, was_unloaded = _read_sweep_streaming(channel, idx)
        try:
            decision = assess_trial_eligibility(raw_d, raw_t, idx, manually_excluded=excluded_set)
            decisions.append(decision)
            if not decision.included:
                continue
            d_arr = np.asarray(raw_d, dtype=float)
            t_arr = np.asarray(raw_t, dtype=float)
            if has_steps and pipeline is not None:
                try:
                    proc = pipeline.process(
                        d_arr, sampling_rate, time_vector=t_arr, trial_index=idx, units=channel.units
                    )
                except TypeError:
                    proc = pipeline.process(d_arr, sampling_rate, time_vector=t_arr, trial_index=idx)
                if proc is not None:
                    d_arr = np.asarray(proc, dtype=float)
            d_win, t_win, win_off = _slice_trace_window(d_arr, t_arr, time_window)
            if was_unloaded:
                d_win = np.array(d_win, dtype=float, copy=True)
                t_win = np.array(t_win, dtype=float, copy=True)
            if time_window is not None and first_win_bounds is None:
                first_win_bounds = (win_off, win_off + len(d_win))
            data_list.append(d_win)
            time_list.append(t_win)
            included.append(idx)
        finally:
            _release_if_streamed(channel, idx, was_unloaded)

    if not included:
        raise AnalysisError(f"No eligible trials available on channel '{channel.id}' after trial QC.")
    return data_list, time_list, decisions, included, first_win_bounds


def _execute_multi_trial_list(
    recording: Recording,
    channel: Channel,
    analysis_func: Callable,
    analysis_name: str,
    data_list: List[np.ndarray],
    time_list: List[np.ndarray],
    included: List[int],
    win_bounds: Optional[Tuple[int, int]],
    sampling_rate: float,
    run_params: Dict[str, Any],
    sec_channel: Optional[Channel],
    sec_param_name: str,
) -> Tuple[Dict[str, Any], List[str]]:
    """Execute a list-expecting multi-trial analysis across *included* sweeps."""
    call_params = dict(run_params)
    if sec_channel is not None and sec_param_name and sec_param_name not in call_params:
        sec_list: List[np.ndarray] = []
        for idx in included:
            sec_raw, _, sec_unloaded = _read_sweep_streaming(sec_channel, idx)
            try:
                if sec_raw is None:
                    raise AnalysisError(f"Secondary channel '{sec_channel.id}' missing trial {idx}.")
                sec_arr = np.asarray(sec_raw, dtype=float)
                if win_bounds is not None and len(sec_arr) >= win_bounds[1]:
                    sec_arr = sec_arr[win_bounds[0] : win_bounds[1]]
                if sec_unloaded:
                    sec_arr = np.array(sec_arr, dtype=float, copy=True)
                sec_list.append(sec_arr)
            finally:
                _release_if_streamed(sec_channel, idx, sec_unloaded)
        call_params[sec_param_name] = sec_list
        call_params.setdefault("_secondary_units", getattr(sec_channel, "units", None))

    _inject_multi_trial_context(analysis_func, call_params, recording, channel, included, win_slice=win_bounds)
    res = AnalysisRegistry.execute(analysis_name, data_list, time_list, sampling_rate, **call_params)
    raw_metrics = dict(res.metrics)
    for pk, pv in res.plot_payload.items():
        raw_metrics.setdefault(pk, pv)
    _ensure_raw_arrays_attached(raw_metrics)
    return raw_metrics, list(res.warnings)


def _execute_per_trial_loop(  # noqa: C901
    analysis_name: str,
    channel: Channel,
    candidate_indices: Sequence[int],
    excluded_set: Set[int],
    pipeline: Optional[SignalProcessingPipeline],
    sampling_rate: float,
    run_params: Dict[str, Any],
    sec_channel: Optional[Channel],
    sec_param_name: str,
    time_window: Optional[Tuple[float, float]],
) -> Tuple[Dict[str, Any], List[str], List[TrialQCDecision]]:
    """Stream per-trial 1-D execution for expects_list=False under scope='all_trials'."""
    has_steps = bool(pipeline is not None and pipeline.get_steps())
    decisions: List[TrialQCDecision] = []
    trial_summaries: List[Dict[str, Any]] = []
    per_trial_raw: List[Tuple[int, Dict[str, Any]]] = []
    warnings_acc: List[str] = []
    first_raw: Optional[Dict[str, Any]] = None
    first_idx: int = 0

    for idx in candidate_indices:
        raw_d, raw_t, was_unloaded = _read_sweep_streaming(channel, idx)
        try:
            decision = assess_trial_eligibility(raw_d, raw_t, idx, manually_excluded=excluded_set)
            decisions.append(decision)
            if not decision.included:
                continue
            d_arr = np.asarray(raw_d, dtype=float)
            t_arr = np.asarray(raw_t, dtype=float)
            if has_steps and pipeline is not None:
                try:
                    proc = pipeline.process(
                        d_arr, sampling_rate, time_vector=t_arr, trial_index=idx, units=channel.units
                    )
                except TypeError:
                    proc = pipeline.process(d_arr, sampling_rate, time_vector=t_arr, trial_index=idx)
                if proc is not None:
                    d_arr = np.asarray(proc, dtype=float)
            raw_m, warns = _execute_single_or_average(
                analysis_name,
                d_arr,
                t_arr,
                sampling_rate,
                run_params,
                sec_channel,
                sec_param_name,
                [idx],
                False,
                time_window,
            )
            warnings_acc.extend(warns)
            if first_raw is None:
                first_raw = raw_m
                first_idx = int(idx)
            per_trial_raw.append((int(idx), raw_m))
            trial_summaries.append({"trial_index": int(idx), "metrics": sanitize_public_metrics(raw_m)})
        finally:
            _release_if_streamed(channel, idx, was_unloaded)

    if not trial_summaries or first_raw is None:
        raise AnalysisError(f"No eligible trials available on channel '{channel.id}' after trial QC.")

    combined_raw = dict(first_raw)
    if len(per_trial_raw) > 1:
        for m_key, first_val in first_raw.items():
            if str(m_key).startswith("_") or isinstance(first_val, (bool, np.bool_)):
                continue
            if isinstance(first_val, (int, float, np.integer, np.floating)):
                vals = [
                    float(sw_m[m_key])
                    for _, sw_m in per_trial_raw
                    if isinstance(sw_m.get(m_key), (int, float, np.integer, np.floating))
                    and not isinstance(sw_m.get(m_key), (bool, np.bool_))
                    and math.isfinite(float(sw_m[m_key]))
                ]
                if m_key in ("spike_count", "event_count", "burst_count", "spikes_ignored_count"):
                    combined_raw[m_key] = int(sum(vals))
                elif vals:
                    combined_raw[m_key] = float(np.mean(vals))
    combined_raw["trial_count_analyzed"] = len(trial_summaries)
    combined_raw["analyzed_trial_indices"] = [int(idx) for idx, _ in per_trial_raw]
    combined_raw["per_trial_metrics"] = trial_summaries
    combined_raw["_per_trial_raw"] = per_trial_raw
    combined_raw["_effective_trial_index"] = first_idx
    return combined_raw, warnings_acc, decisions


def _execute_single_sweep_trial(
    analysis_name: str,
    channel: Channel,
    idx: int,
    excluded_set: Set[int],
    pipeline: Optional[SignalProcessingPipeline],
    sampling_rate: float,
    run_params: Dict[str, Any],
    sec_channel: Optional[Channel],
    sec_param_name: str,
    time_window: Optional[Tuple[float, float]],
) -> Tuple[Dict[str, Any], List[str], List[TrialQCDecision]]:
    """Load, QC, preprocess, and execute a single 1-D sweep at *idx*."""
    raw_d, raw_t, was_unloaded = _read_sweep_streaming(channel, idx)
    try:
        decision = assess_trial_eligibility(raw_d, raw_t, idx, manually_excluded=excluded_set)
        if not decision.included:
            raise AnalysisError(f"Trial {idx} excluded by QC: {decision.reason}")
        d_arr = np.asarray(raw_d, dtype=float)
        t_arr = np.asarray(raw_t, dtype=float)
        if pipeline is not None and pipeline.get_steps():
            try:
                proc = pipeline.process(d_arr, sampling_rate, time_vector=t_arr, trial_index=idx, units=channel.units)
            except TypeError:
                proc = pipeline.process(d_arr, sampling_rate, time_vector=t_arr, trial_index=idx)
            if proc is not None:
                d_arr = np.asarray(proc, dtype=float)
        raw_metrics, warnings = _execute_single_or_average(
            analysis_name,
            d_arr,
            t_arr,
            sampling_rate,
            run_params,
            sec_channel,
            sec_param_name,
            [idx],
            False,
            time_window,
        )
        raw_metrics["_effective_trial_index"] = int(idx)
        return raw_metrics, warnings, [decision]
    finally:
        _release_if_streamed(channel, idx, was_unloaded)


def _has_upstream_ljp(recording: Recording, pipeline: Optional[SignalProcessingPipeline]) -> bool:  # noqa: C901
    """Return True when *recording* metadata/history or *pipeline* steps already subtracted LJP."""
    if pipeline is not None:
        for step in pipeline.get_steps():
            if not isinstance(step, dict):
                continue
            if (
                str(step.get("type", "")).strip().lower() == "ljp"
                and float(step.get("ljp_mv", step.get("ljp_correction_mv", step.get("offset_mv", 0.0))) or 0.0) != 0.0
            ):
                return True
    rec_meta = getattr(recording, "metadata", None)
    if isinstance(rec_meta, dict) and float(rec_meta.get("ljp_applied_mv", 0.0) or 0.0) != 0.0:
        return True
    history_sources = []
    if isinstance(rec_meta, dict) and isinstance(rec_meta.get("processing_history"), list):
        history_sources.extend(rec_meta["processing_history"])
    if isinstance(getattr(recording, "preprocessing_history", None), list):
        history_sources.extend(getattr(recording, "preprocessing_history"))
    for entry in history_sources:
        if not isinstance(entry, dict):
            continue
        step_name = str(entry.get("operation") or entry.get("step_name") or entry.get("type") or "").strip().lower()
        params = entry.get("parameters") if isinstance(entry.get("parameters"), dict) else entry
        if (
            step_name in ("ljp", "ljp_correction", "apply_ljp_correction")
            or float(params.get("ljp_mv", params.get("ljp_correction_mv", 0.0)) or 0.0) != 0.0
        ):
            return True
    return False


def _dispatch_scoped_execution(
    recording: Recording,
    channel: Channel,
    analysis_func: Callable,
    analysis_name: str,
    expects_list: bool,
    norm_scope: str,
    cand_indices: Sequence[int],
    excluded_set: Set[int],
    pipeline: Optional[SignalProcessingPipeline],
    sampling_rate: float,
    run_params: Dict[str, Any],
    sec_channel: Optional[Channel],
    sec_param_name: str,
    time_window: Optional[Tuple[float, float]],
) -> Tuple[Dict[str, Any], List[str], List[TrialQCDecision]]:
    """Route validated recording execution to average, multi-trial list, per-trial, or single-sweep paths."""
    if _has_upstream_ljp(recording, pipeline) and _func_accepts_var_kwargs(analysis_func):
        run_params = dict(run_params)
        run_params.setdefault("_ljp_already_applied", True)

    if norm_scope == "average" and not expects_list:
        avg_d, avg_t, decisions, included = _stream_average_trace(
            channel, cand_indices, excluded_set, pipeline, sampling_rate
        )
        raw_m, warns = _execute_single_or_average(
            analysis_name,
            avg_d,
            avg_t,
            sampling_rate,
            run_params,
            sec_channel,
            sec_param_name,
            included,
            True,
            time_window,
        )
        return raw_m, warns, decisions

    if expects_list:
        d_list, t_list, decisions, included, win_bounds = _collect_eligible_trials(
            channel, cand_indices, excluded_set, pipeline, sampling_rate, time_window
        )
        raw_m, warns = _execute_multi_trial_list(
            recording,
            channel,
            analysis_func,
            analysis_name,
            d_list,
            t_list,
            included,
            win_bounds,
            sampling_rate,
            run_params,
            sec_channel,
            sec_param_name,
        )
        return raw_m, warns, decisions

    if norm_scope in ("all_trials", "selected_trials", "channel_set", "multi_trial"):
        return _execute_per_trial_loop(
            analysis_name,
            channel,
            cand_indices,
            excluded_set,
            pipeline,
            sampling_rate,
            run_params,
            sec_channel,
            sec_param_name,
            time_window,
        )

    return _execute_single_sweep_trial(
        analysis_name,
        channel,
        cand_indices[0],
        excluded_set,
        pipeline,
        sampling_rate,
        run_params,
        sec_channel,
        sec_param_name,
        time_window,
    )


def execute_recording_analysis(
    recording: Recording,
    analysis_name: str,
    channel_id: str,
    *,
    scope: str = "first_trial",
    trial_index: int = 0,
    trial_indices: Optional[Sequence[int]] = None,
    excluded_trials: Optional[Iterable[int]] = None,
    pipeline: Optional[SignalProcessingPipeline] = None,
    params: Optional[Dict[str, Any]] = None,
    secondary_channel_id: Optional[str] = None,
    time_window: Optional[Tuple[float, float]] = None,
) -> Dict[str, Any]:
    """Execute a registered analysis on *recording* with full unit, protocol, and trial-QC enforcement."""
    _ensure_core_analyses_imported()
    analysis_func = AnalysisRegistry.get_function(analysis_name)
    if analysis_func is None:
        raise KeyError(f"Analysis '{analysis_name}' is not registered.")
    meta = AnalysisRegistry.get_metadata(analysis_name)
    if _is_pure_method_selector(meta):
        raise ValueError(_method_selector_error(analysis_name, meta))

    resolved_cid, channel = _resolve_channel_entry(recording, channel_id)
    sampling_rate = float(channel.sampling_rate or recording.sampling_rate or 0.0)
    if sampling_rate <= 0.0:
        raise UnitError(f"Invalid sampling rate ({sampling_rate}) on channel '{resolved_cid}'.")

    channel_units = str(getattr(channel, "units", "") or "")
    supported_units = tuple(meta.get("supported_channel_units", ()) or ())
    if supported_units and channel_units not in supported_units:
        raise UnitError(
            f"{meta.get('label', analysis_name)} requires channel units "
            f"{', '.join(supported_units)}, not {channel_units or 'unknown units'}."
        )

    run_params = _prepare_run_params(analysis_func, analysis_name, meta, channel_units, params)
    sec_channel, sec_param_name, stim_supplied = _resolve_secondary_requirement(
        recording, analysis_name, meta, run_params, secondary_channel_id
    )

    expects_list = _expects_list_flag(meta)
    requirement = requirement_for_analysis(analysis_name)
    norm_scope, cand_indices = _determine_candidate_indices(
        channel, scope, trial_index, trial_indices, expects_list, requirement.requires_multi_trial
    )
    is_multi_list = expects_list and len(cand_indices) > 1
    combine_trials = norm_scope in ("average", "channel_set", "multi_trial") or is_multi_list
    _enforce_protocol_compatibility(recording, channel, analysis_name, cand_indices, combine_trials, stim_supplied)

    excluded_set: Set[int] = {int(i) for i in (excluded_trials or ())}
    raw_metrics, warnings, decisions = _dispatch_scoped_execution(
        recording,
        channel,
        analysis_func,
        analysis_name,
        expects_list,
        norm_scope,
        cand_indices,
        excluded_set,
        pipeline,
        sampling_rate,
        run_params,
        sec_channel,
        sec_param_name,
        time_window,
    )
    if warnings:
        raw_metrics.setdefault("_warnings", warnings)

    qc_summary = summarise_trial_qc(decisions)
    qc_summary["decisions"] = [d.as_dict() for d in decisions]
    total_events = int(extract_per_event_rows(raw_metrics, offset=0, limit=1)["total_events"])
    eff_trial_idx = int(
        raw_metrics.get(
            "_effective_trial_index",
            (-1 if (expects_list or norm_scope == "average") else (cand_indices[0] if cand_indices else trial_index)),
        )
    )
    eff_public_params = {
        str(k): copy.deepcopy(v) for k, v in run_params.items() if not str(k).startswith("_") and k != "channel_units"
    }

    return {
        "analysis_name": str(analysis_name),
        "channel_id": resolved_cid,
        "channel_name": str(getattr(channel, "name", "") or resolved_cid),
        "channel_units": channel_units,
        "scope": norm_scope,
        "effective_trial_index": eff_trial_idx,
        "effective_params": eff_public_params,
        "sampling_rate": sampling_rate,
        "public_metrics": sanitize_public_metrics(raw_metrics),
        "raw_metrics": raw_metrics,
        "total_events": total_events,
        "qc_summary": qc_summary,
    }
