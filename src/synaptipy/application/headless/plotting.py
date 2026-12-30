# -*- coding: utf-8 -*-
"""
Qt-free, pyplot-free headless plot overlay resolution and FigureCanvasAgg rendering.

Uses matplotlib.figure.Figure and matplotlib.backends.backend_agg.FigureCanvasAgg
directly so matplotlib.pyplot, PySide6, and pyqtgraph are never imported.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from __future__ import annotations

import copy
import io
import json
import logging
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import numpy as np

from synaptipy import __version__
from synaptipy.application.headless.execution import (
    _ensure_core_analyses_imported,
    _json_safe,
    _read_sweep_streaming,
    _release_if_streamed,
    _resolve_channel_entry,
    _stream_average_trace,
    downsample_trace_minmax,
)
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline
from synaptipy.shared.error_handling import PlottingError

log = logging.getLogger(__name__)

_SYMBOL_MAP: Dict[str, str] = {
    "o": "o",
    "s": "s",
    "t": "^",
    "t1": "v",
    "d": "D",
    "+": "+",
    "x": "x",
    "star": "*",
}


def _normalize_mpl_color(color_spec: Any, default: str = "#1f77b4") -> Any:
    """Convert registry color strings or RGB(A) tuples into Matplotlib-compatible colors."""
    if color_spec is None:
        return default
    if isinstance(color_spec, str) and color_spec.strip():
        return color_spec.strip()
    if isinstance(color_spec, (list, tuple)) and len(color_spec) in (3, 4):
        try:
            vals = [float(c) for c in color_spec]
            scale = 255.0 if any(v > 1.0 for v in vals) else 1.0
            return tuple(max(0.0, min(1.0, v / scale)) for v in vals)
        except (TypeError, ValueError):
            return default
    return default


def _metric_lookup(raw_metrics: Optional[Dict[str, Any]], key: Optional[str]) -> Any:
    """Fetch *key* from *raw_metrics*, nested 'metrics'/'plot_payload', or _result_obj."""
    if not raw_metrics or not key:
        return None
    if key in raw_metrics and raw_metrics[key] is not None:
        return raw_metrics[key]
    for sub in ("metrics", "plot_payload"):
        nested = raw_metrics.get(sub)
        if isinstance(nested, dict) and key in nested and nested[key] is not None:
            return nested[key]
    res_obj = raw_metrics.get("_result_obj")
    if res_obj is not None and hasattr(res_obj, key):
        return getattr(res_obj, key)
    return None


def _coerce_finite_floats(val: Any) -> List[float]:
    """Coerce a scalar or 1-D sequence into a list of finite Python floats."""
    if val is None or isinstance(val, bool):
        return []
    if isinstance(val, (int, float, np.number)):
        f_val = float(val)
        return [f_val] if math.isfinite(f_val) else []
    try:
        arr = np.asarray(val, dtype=float).ravel()
    except (TypeError, ValueError):
        return []
    return arr[np.isfinite(arr)].tolist()


def _effective_params_map(
    analysis_name: Optional[str],
    raw_metrics: Optional[Dict[str, Any]],
    params: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Merge registry ui_params defaults, caller params, and auto-detected windows."""
    merged: Dict[str, Any] = {}
    if analysis_name:
        _ensure_core_analyses_imported()
        meta = AnalysisRegistry.get_metadata(analysis_name)
        for ui_p in meta.get("ui_params", []) or []:
            if isinstance(ui_p, dict) and "name" in ui_p and "default" in ui_p:
                merged[str(ui_p["name"])] = copy.deepcopy(ui_p["default"])
    if params:
        merged.update(copy.deepcopy(params))
    if isinstance(raw_metrics, dict) and raw_metrics.get("auto_detected"):
        auto_map = {
            "_used_baseline_start": "baseline_start",
            "_used_baseline_end": "baseline_end",
            "_used_response_start": "response_start",
            "_used_response_end": "response_end",
        }
        for src_k, dst_k in auto_map.items():
            val = _metric_lookup(raw_metrics, src_k)
            if val is not None:
                merged[dst_k] = val
    return merged


def _resolve_hlines_cfg(cfg: Dict[str, Any], raw_metrics: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Resolve 'hlines' plot metadata into horizontal line overlay dicts."""
    keys = cfg.get("data", [])
    if isinstance(keys, str):
        keys = [keys]
    color = _normalize_mpl_color(cfg.get("color"), "#d62728")
    styles = cfg.get("styles", ["solid"] * len(keys))
    out: List[Dict[str, Any]] = []
    for idx, key in enumerate(keys):
        vals = _coerce_finite_floats(_metric_lookup(raw_metrics, str(key)))
        if vals:
            style = "--" if (idx < len(styles) and styles[idx] == "dash") else "-"
            out.append({"type": "hline", "y": vals[0], "color": color, "linestyle": style, "label": str(key)})
    return out


def _resolve_result_hlines_cfg(cfg: Dict[str, Any], raw_metrics: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Resolve 'result_hlines' plot metadata into horizontal line overlay dicts."""
    keys = cfg.get("keys", []) or []
    colors = cfg.get("colors", {}) if isinstance(cfg.get("colors"), dict) else {}
    out: List[Dict[str, Any]] = []
    for key in keys:
        vals = _coerce_finite_floats(_metric_lookup(raw_metrics, str(key)))
        if vals:
            color = _normalize_mpl_color(colors.get(key), "#1f77b4")
            out.append({"type": "hline", "y": vals[0], "color": color, "linestyle": "--", "label": str(key)})
    return out


def _resolve_vlines_cfg(cfg: Dict[str, Any], raw_metrics: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Resolve 'vlines' plot metadata into vertical line overlay dicts."""
    key = str(cfg.get("data") or "")
    xs = _coerce_finite_floats(_metric_lookup(raw_metrics, key))
    if not xs:
        return []
    return [
        {
            "type": "vlines",
            "x": xs,
            "color": _normalize_mpl_color(cfg.get("color"), "#555555"),
            "linestyle": "--",
            "label": key or "vlines",
        }
    ]


def _make_threshold_spec(y_val: float, color: Any) -> Dict[str, Any]:
    """Construct a uniform threshold horizontal-line overlay specification."""
    return {
        "type": "hline",
        "role": "threshold",
        "y": y_val,
        "color": color,
        "linestyle": "--",
        "label": "Threshold",
    }


def _resolve_threshold_cfg(
    cfg: Dict[str, Any],
    raw_metrics: Optional[Dict[str, Any]],
    params_map: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Resolve 'threshold_line' plot metadata into a horizontal line overlay dict."""
    color = _normalize_mpl_color(cfg.get("color"), "#d62728")
    for candidate_key in ("_plot_threshold_level", "threshold", "threshold_value"):
        vals = _coerce_finite_floats(_metric_lookup(raw_metrics, candidate_key))
        if vals:
            return [_make_threshold_spec(vals[0], color)]
    param_key = str(cfg.get("param") or "threshold")
    p_vals = _coerce_finite_floats(params_map.get(param_key))
    if p_vals:
        return [_make_threshold_spec(p_vals[0], color)]
    return []


def _resolve_region_pair(
    start_val: Any,
    end_val: Any,
    color: Any,
    role: str,
    label: str,
) -> Optional[Dict[str, Any]]:
    """Build a shaded vertical region spec when start_val < end_val are finite."""
    s_list = _coerce_finite_floats(start_val)
    e_list = _coerce_finite_floats(end_val)
    if not s_list or not e_list or e_list[0] <= s_list[0]:
        return None
    return {
        "type": "region",
        "role": role,
        "start_s": s_list[0],
        "end_s": e_list[0],
        "color": _normalize_mpl_color(color, "#3264c8"),
        "alpha": 0.16,
        "label": label,
    }


def _resolve_markers_cfg(cfg: Dict[str, Any], raw_metrics: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Resolve 'markers' plot metadata into finite (x, y) scatter coordinates."""
    x_raw = _metric_lookup(raw_metrics, cfg.get("x"))
    y_raw = _metric_lookup(raw_metrics, cfg.get("y"))
    if x_raw is None or y_raw is None:
        return []
    try:
        x_arr = np.atleast_1d(np.asarray(x_raw, dtype=float)).ravel()
        y_arr = np.atleast_1d(np.asarray(y_raw, dtype=float)).ravel()
    except (TypeError, ValueError):
        return []
    n_pts = min(x_arr.size, y_arr.size)
    if n_pts == 0:
        return []
    x_arr, y_arr = x_arr[:n_pts], y_arr[:n_pts]
    valid = np.isfinite(x_arr) & np.isfinite(y_arr)
    if not np.any(valid):
        return []
    return [
        {
            "type": "markers",
            "x": x_arr[valid].tolist(),
            "y": y_arr[valid].tolist(),
            "color": _normalize_mpl_color(cfg.get("color"), "#d62728"),
            "marker": _SYMBOL_MAP.get(str(cfg.get("symbol", "o")), "o"),
            "size": float(cfg.get("size", 28.0)),
            "label": str(cfg.get("label") or cfg.get("y") or "markers"),
        }
    ]


def _nearest_time_indices(trace_time: np.ndarray, target_times: np.ndarray) -> np.ndarray:
    """Map 1-D *target_times* onto their nearest sample indices in *trace_time*."""
    idx = np.clip(np.searchsorted(trace_time, target_times, side="left"), 0, len(trace_time) - 1)
    prev = np.clip(idx - 1, 0, len(trace_time) - 1)
    return np.where(np.abs(trace_time[prev] - target_times) < np.abs(trace_time[idx] - target_times), prev, idx)


def _resolve_event_markers_cfg(
    raw_metrics: Optional[Dict[str, Any]],
    y_source: np.ndarray,
    trace_time: np.ndarray,
) -> List[Dict[str, Any]]:
    """Resolve 'event_markers' from event_indices or event_times onto the trace."""
    if trace_time.size == 0 or y_source.size != trace_time.size:
        return []
    ev_idx = _metric_lookup(raw_metrics, "event_indices")
    valid_idx: Optional[np.ndarray] = None
    if ev_idx is not None:
        try:
            arr = np.asarray(ev_idx, dtype=int).ravel()
            valid_idx = arr[(arr >= 0) & (arr < y_source.size)]
        except (TypeError, ValueError):
            valid_idx = None
    if valid_idx is None or valid_idx.size == 0:
        for t_key in ("event_times", "peak_times", "_event_times"):
            t_vals = _coerce_finite_floats(_metric_lookup(raw_metrics, t_key))
            if t_vals:
                valid_idx = _nearest_time_indices(trace_time, np.asarray(t_vals, dtype=float))
                break
    if valid_idx is None or valid_idx.size == 0:
        return []
    return [
        {
            "type": "event_markers",
            "x": trace_time[valid_idx].tolist(),
            "y": y_source[valid_idx].tolist(),
            "color": "#e63946",
            "marker": "v",
            "size": 32.0,
            "label": f"Events ({int(valid_idx.size)})",
        }
    ]


def _resolve_trace_flags_cfg(
    cfg: Dict[str, Any],
    raw_metrics: Optional[Dict[str, Any]],
    y_source: np.ndarray,
    trace_time: np.ndarray,
) -> List[Dict[str, Any]]:
    """Resolve optional show_spikes / show_events markers declared on a 'trace' entry."""
    out: List[Dict[str, Any]] = []
    if trace_time.size == 0 or y_source.size != trace_time.size:
        return out
    if cfg.get("show_spikes"):
        sp_idx = _metric_lookup(raw_metrics, "spike_indices")
        if sp_idx is not None:
            try:
                arr = np.asarray(sp_idx, dtype=int).ravel()
                valid = arr[(arr >= 0) & (arr < y_source.size)]
                if valid.size > 0:
                    out.append(
                        {
                            "type": "markers",
                            "x": trace_time[valid].tolist(),
                            "y": y_source[valid].tolist(),
                            "color": "#d62728",
                            "marker": "o",
                            "size": 28.0,
                            "label": "Spikes",
                        }
                    )
            except (TypeError, ValueError):
                pass
    if cfg.get("show_events"):
        ev_key = str(cfg.get("events_key") or "event_times")
        ev_t = _coerce_finite_floats(_metric_lookup(raw_metrics, ev_key))
        if ev_t:
            idx = _nearest_time_indices(trace_time, np.asarray(ev_t, dtype=float))
            out.append(
                {
                    "type": "markers",
                    "x": trace_time[idx].tolist(),
                    "y": y_source[idx].tolist(),
                    "color": "#e63946",
                    "marker": "^",
                    "size": 28.0,
                    "label": "Events",
                }
            )
    return out


def _split_finite_curve_segments(x_arr: np.ndarray, y_arr: np.ndarray) -> List[Tuple[np.ndarray, np.ndarray]]:
    """Split 1-D (x, y) arrays at non-finite boundaries into contiguous >=2-point segments."""
    finite = np.isfinite(x_arr) & np.isfinite(y_arr)
    if not np.any(finite):
        return []
    padded = np.concatenate(([False], finite, [False]))
    starts = np.flatnonzero(padded[1:] & ~padded[:-1])
    ends = np.flatnonzero(~padded[1:] & padded[:-1])
    return [(x_arr[s_i:e_i], y_arr[s_i:e_i]) for s_i, e_i in zip(starts, ends) if (e_i - s_i) >= 2]


def _resolve_overlay_fit_cfg(cfg: Dict[str, Any], raw_metrics: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Resolve 'overlay_fit' or 'fit_curve' metadata into finite curve overlay dicts."""
    x_raw = _metric_lookup(raw_metrics, cfg.get("x"))
    y_raw = _metric_lookup(raw_metrics, cfg.get("y"))
    if x_raw is None or y_raw is None:
        return []
    try:
        x_arr = np.asarray(x_raw, dtype=float).ravel()
        y_arr = np.asarray(y_raw, dtype=float).ravel()
    except (TypeError, ValueError):
        return []
    n_len = min(x_arr.size, y_arr.size)
    if n_len < 2:
        return []
    is_sec = cfg.get("role") == "secondary_fit"
    color = _normalize_mpl_color(cfg.get("color"), "#ff8c00" if is_sec else "#d62728")
    style = "--" if is_sec else "-"
    out: List[Dict[str, Any]] = []
    for seg_x, seg_y in _split_finite_curve_segments(x_arr[:n_len], y_arr[:n_len]):
        if seg_x.size > 1200:
            seg_y, seg_x = downsample_trace_minmax(seg_y, seg_x, max_points=1200)
        out.append(
            {
                "type": "overlay_fit",
                "x": seg_x.tolist(),
                "y": seg_y.tolist(),
                "color": color,
                "linestyle": style,
                "linewidth": float(cfg.get("width", 1.8)),
                "label": str(cfg.get("label") or "Fit"),
            }
        )
    return out


def _coerce_time_bounds_pairs(start: Any, end: Any) -> List[Tuple[float, float]]:
    """Normalize scalar or sequence (start, end) values into finite (s, e) pairs."""
    if start is None or end is None:
        return []
    if isinstance(start, (list, tuple, np.ndarray)) and isinstance(end, (list, tuple, np.ndarray)):
        pairs: List[Tuple[float, float]] = []
        for s_item, e_item in zip(np.asarray(start, dtype=object).ravel(), np.asarray(end, dtype=object).ravel()):
            try:
                sf, ef = float(s_item), float(e_item)
                if math.isfinite(sf) and math.isfinite(ef) and ef >= sf:
                    pairs.append((sf, ef))
            except (TypeError, ValueError):
                continue
        return pairs
    try:
        sf, ef = float(start), float(end)
        return [(sf, ef)] if (math.isfinite(sf) and math.isfinite(ef) and ef >= sf) else []
    except (TypeError, ValueError):
        return []


def _resolve_trace_overlay_cfg(
    cfg: Dict[str, Any],
    raw_metrics: Optional[Dict[str, Any]],
    y_source: np.ndarray,
    trace_time: np.ndarray,
) -> List[Dict[str, Any]]:
    """Resolve 'trace_overlay' highlighted waveform segments."""
    if trace_time.size == 0 or y_source.size != trace_time.size:
        return []
    s_key, e_key = cfg.get("start_time"), cfg.get("end_time")
    start = _metric_lookup(raw_metrics, s_key) if isinstance(s_key, str) else s_key
    end = _metric_lookup(raw_metrics, e_key) if isinstance(e_key, str) else e_key
    pairs = _coerce_time_bounds_pairs(s_key if start is None else start, e_key if end is None else end)
    if not pairs:
        return []

    is_base = cfg.get("role") == "baseline_overlay"
    color = "#2ca02c" if is_base else "#ff7f0e"
    out: List[Dict[str, Any]] = []
    for s_val, e_val in pairs:
        mask = (trace_time >= s_val) & (trace_time <= e_val)
        if np.count_nonzero(mask) < 2:
            continue
        t_seg, y_seg = trace_time[mask], y_source[mask]
        if t_seg.size > 1000:
            y_seg, t_seg = downsample_trace_minmax(y_seg, t_seg, max_points=1000)
        out.append(
            {
                "type": "trace_overlay",
                "role": "baseline_overlay" if is_base else "trace_overlay",
                "x": t_seg.tolist(),
                "y": y_seg.tolist(),
                "color": color,
                "linewidth": 2.0,
            }
        )
    return out


def _coerce_y2_array(y2_item: Any, ref_arr: np.ndarray) -> np.ndarray:
    """Coerce scalar, array, or None *y2_item* into a 1-D float array."""
    if y2_item is None:
        return np.zeros_like(ref_arr)
    try:
        return np.full_like(ref_arr, float(y2_item))
    except (TypeError, ValueError):
        pass
    try:
        return np.asarray(y2_item, dtype=float).ravel()
    except (TypeError, ValueError):
        return np.zeros_like(ref_arr)


def _prepare_single_fill(
    x_item: Any,
    y1_item: Any,
    y2_item: Any,
) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Validate and NaN-filter one (x, y1, y2) fill_between segment."""
    try:
        x_arr = np.asarray(x_item, dtype=float).ravel()
        y1_arr = np.asarray(y1_item, dtype=float).ravel()
    except (TypeError, ValueError):
        return None
    if x_arr.size < 2 or x_arr.size != y1_arr.size:
        return None
    y2_arr = _coerce_y2_array(y2_item, y1_arr)
    if y2_arr.size != y1_arr.size:
        return None
    valid = np.isfinite(x_arr) & np.isfinite(y1_arr) & np.isfinite(y2_arr)
    if np.count_nonzero(valid) < 2:
        return None
    return x_arr[valid], y1_arr[valid], y2_arr[valid]


def _resolve_fill_between_cfg(cfg: Dict[str, Any], raw_metrics: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Resolve single- or multi-segment 'fill_between' (AUC/charge) shaded areas."""
    x_data = _metric_lookup(raw_metrics, cfg.get("x"))
    y1_data = _metric_lookup(raw_metrics, cfg.get("y1"))
    y2_data = _metric_lookup(raw_metrics, cfg.get("y2"))
    if x_data is None or y1_data is None:
        return []

    is_multi = (isinstance(x_data, np.ndarray) and x_data.dtype == object and x_data.size > 0) or (
        isinstance(x_data, (list, tuple)) and len(x_data) > 0 and isinstance(x_data[0], (list, tuple, np.ndarray))
    )
    triples: List[Tuple[np.ndarray, np.ndarray, np.ndarray]] = []
    if is_multi and isinstance(y1_data, (list, tuple, np.ndarray)):
        n_segs = min(len(x_data), len(y1_data))
        y2_seq = isinstance(y2_data, (list, tuple, np.ndarray)) and len(y2_data) == n_segs
        for idx in range(n_segs):
            seg = _prepare_single_fill(x_data[idx], y1_data[idx], y2_data[idx] if y2_seq else y2_data)
            if seg is not None:
                triples.append(seg)
    else:
        seg = _prepare_single_fill(x_data, y1_data, y2_data)
        if seg is not None:
            triples.append(seg)

    color = _normalize_mpl_color(cfg.get("color") or cfg.get("brush"), "#1f77b4")
    return [
        {
            "type": "fill_between",
            "x": xa.tolist(),
            "y1": y1a.tolist(),
            "y2": y2a.tolist(),
            "color": color,
            "alpha": 0.25,
        }
        for xa, y1a, y2a in triples
    ]


def _resolve_brackets_cfg(
    cfg: Dict[str, Any],
    raw_metrics: Optional[Dict[str, Any]],
    y_source: np.ndarray,
) -> List[Dict[str, Any]]:
    """Resolve burst 'brackets' plot metadata into horizontal bracket paths."""
    bursts = _metric_lookup(raw_metrics, cfg.get("data"))
    if not isinstance(bursts, (list, tuple)) or not bursts:
        return []
    finite_y = y_source[np.isfinite(y_source)] if y_source.size else np.array([0.0])
    y_max = float(np.max(finite_y)) if finite_y.size else 0.0
    y_span = float(np.max(finite_y) - np.min(finite_y)) if finite_y.size else 1.0
    if not math.isfinite(y_span) or y_span <= 0.0:
        y_span = max(abs(y_max) * 0.1, 1.0)
    y_offset = y_max + 0.06 * y_span
    tick_h = 0.03 * y_span
    color = _normalize_mpl_color(cfg.get("color"), "#d62728")

    out: List[Dict[str, Any]] = []
    for burst in bursts:
        times = _coerce_finite_floats(burst)
        if len(times) >= 2:
            b0, b1 = times[0], times[-1]
            out.append(
                {
                    "type": "bracket",
                    "x": [b0, b0, b1, b1],
                    "y": [y_offset - tick_h, y_offset, y_offset, y_offset - tick_h],
                    "color": color,
                    "spike_times": times,
                }
            )
    return out


_METRIC_ONLY_HANDLERS: Dict[str, Callable[[Dict[str, Any], Optional[Dict[str, Any]]], List[Dict[str, Any]]]] = {
    "hlines": _resolve_hlines_cfg,
    "result_hlines": _resolve_result_hlines_cfg,
    "vlines": _resolve_vlines_cfg,
    "markers": _resolve_markers_cfg,
    "overlay_fit": _resolve_overlay_fit_cfg,
    "fit_curve": _resolve_overlay_fit_cfg,
    "fill_between": _resolve_fill_between_cfg,
}

_TRACE_AWARE_HANDLERS: Dict[
    str, Callable[[Dict[str, Any], Optional[Dict[str, Any]], np.ndarray, np.ndarray], List[Dict[str, Any]]]
] = {
    "trace_overlay": _resolve_trace_overlay_cfg,
    "trace": _resolve_trace_flags_cfg,
}


def _dispatch_single_plot_cfg(
    cfg: Dict[str, Any],
    raw_metrics: Optional[Dict[str, Any]],
    y_source: np.ndarray,
    trace_time: np.ndarray,
    params_map: Dict[str, Any],
    seen_regions: Set[Tuple[str, str]],
) -> List[Dict[str, Any]]:
    """Convert one registry 'plots' entry into zero or more JSON-ready overlay specs."""
    p_type = str(cfg.get("type") or "trace")
    if p_type in _METRIC_ONLY_HANDLERS:
        return _METRIC_ONLY_HANDLERS[p_type](cfg, raw_metrics)
    if p_type in _TRACE_AWARE_HANDLERS:
        return _TRACE_AWARE_HANDLERS[p_type](cfg, raw_metrics, y_source, trace_time)
    if p_type == "threshold_line":
        return _resolve_threshold_cfg(cfg, raw_metrics, params_map)
    if p_type == "event_markers":
        return _resolve_event_markers_cfg(raw_metrics, y_source, trace_time)
    if p_type == "brackets":
        return _resolve_brackets_cfg(cfg, raw_metrics, y_source)
    if p_type == "interactive_region":
        p_keys = cfg.get("data", ["baseline_start", "baseline_end"])
        if isinstance(p_keys, (list, tuple)) and len(p_keys) >= 2:
            k0, k1 = str(p_keys[0]), str(p_keys[1])
            seen_regions.add((k0, k1))
            reg = _resolve_region_pair(
                params_map.get(k0), params_map.get(k1), cfg.get("color"), "interactive_region", f"{k0}..{k1}"
            )
            return [reg] if reg is not None else []
    return []


def _select_overlay_trace(
    raw_metrics: Optional[Dict[str, Any]],
    trace_data: np.ndarray,
    trace_time: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """Return 1-D (y_arr, t_arr), preferring _artifact_cleaned_trace when aligned."""
    y_arr = np.asarray(trace_data, dtype=float).ravel()
    t_arr = np.asarray(trace_time, dtype=float).ravel()
    clean_tr = _metric_lookup(raw_metrics, "_artifact_cleaned_trace")
    if clean_tr is not None:
        try:
            c_arr = np.asarray(clean_tr, dtype=float).ravel()
            if c_arr.size == t_arr.size:
                y_arr = c_arr
        except (TypeError, ValueError):
            pass
    return y_arr, t_arr


def _append_implicit_regions(
    overlays: List[Dict[str, Any]],
    seen_regions: Set[Tuple[str, str]],
    params_map: Dict[str, Any],
) -> None:
    """Append implicit baseline_start/end and response_start/end shaded windows when present."""
    implicit_pairs = (
        ("baseline_start", "baseline_end", "#3264c8", "baseline_window", "Baseline"),
        ("response_start", "response_end", "#e07b20", "response_window", "Response"),
    )
    for k0, k1, col, role, lbl in implicit_pairs:
        if (k0, k1) not in seen_regions and k0 in params_map and k1 in params_map:
            reg = _resolve_region_pair(params_map.get(k0), params_map.get(k1), col, role, lbl)
            if reg is not None:
                overlays.append(reg)


def resolve_plot_overlays(
    analysis_name: Optional[str],
    raw_metrics: Optional[Dict[str, Any]],
    trace_data: np.ndarray,
    trace_time: np.ndarray,
    params: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Resolve registry 'plots' declarations and window pairs into pure NumPy/JSON-ready overlay specs."""
    y_arr, t_arr = _select_overlay_trace(raw_metrics, trace_data, trace_time)
    params_map = _effective_params_map(analysis_name, raw_metrics, params)
    plots_meta: List[Dict[str, Any]] = []
    if analysis_name:
        _ensure_core_analyses_imported()
        raw_plots = AnalysisRegistry.get_metadata(analysis_name).get("plots", [])
        if isinstance(raw_plots, list):
            plots_meta = [p for p in raw_plots if isinstance(p, dict)]

    overlays: List[Dict[str, Any]] = []
    seen_regions: Set[Tuple[str, str]] = set()
    for cfg in plots_meta:
        overlays.extend(_dispatch_single_plot_cfg(cfg, raw_metrics, y_arr, t_arr, params_map, seen_regions))

    _append_implicit_regions(overlays, seen_regions, params_map)
    return overlays


def _draw_single_overlay(ax: Any, spec: Dict[str, Any]) -> None:
    """Draw one resolved overlay specification onto Matplotlib Axes *ax*."""
    kind = spec.get("type")
    color = spec.get("color", "#d62728")
    if kind == "hline":
        ax.axhline(float(spec["y"]), color=color, linestyle=spec.get("linestyle", "-"), linewidth=1.3, zorder=11)
    elif kind == "vlines":
        for x_val in spec.get("x", []):
            ax.axvline(float(x_val), color=color, linestyle=spec.get("linestyle", "--"), linewidth=1.1, zorder=11)
    elif kind == "region":
        ax.axvspan(
            float(spec["start_s"]),
            float(spec["end_s"]),
            color=color,
            alpha=float(spec.get("alpha", 0.16)),
            zorder=1,
        )
    elif kind in ("markers", "event_markers"):
        ax.scatter(
            spec["x"],
            spec["y"],
            s=float(spec.get("size", 28.0)),
            c=[color],
            marker=spec.get("marker", "o"),
            edgecolors="#222222",
            linewidths=0.6,
            zorder=15,
        )
    elif kind in ("overlay_fit", "trace_overlay"):
        ax.plot(
            spec["x"],
            spec["y"],
            color=color,
            linestyle=spec.get("linestyle", "-"),
            linewidth=float(spec.get("linewidth", 1.8)),
            zorder=13,
        )
    elif kind == "fill_between":
        ax.fill_between(
            spec["x"],
            spec["y1"],
            spec["y2"],
            color=color,
            alpha=float(spec.get("alpha", 0.25)),
            zorder=3,
        )
    elif kind == "bracket":
        ax.plot(spec["x"], spec["y"], color=color, linewidth=2.2, zorder=14)


def _should_suppress_headless_waveform_avg(
    analysis_name: Optional[str],
    params: Optional[Dict[str, Any]],
) -> Tuple[bool, str]:
    """Return ``(suppress_avg_line, label_prefix)`` based on biophysical aggregation policy."""
    if not analysis_name:
        return False, "Average"
    from synaptipy.core.analysis.execution_kernel import (
        MULTI_SWEEP_CURVE,
        PER_TRIAL_FEATURES,
        get_aggregation_policy,
    )

    _ensure_core_analyses_imported()
    if analysis_name == "ion_unitary_pharmacology":
        sub_m = str((params or {}).get("sub_mode", "nonstationary_noise")).strip().lower()
        if sub_m == "nonstationary_noise":
            return False, "Ensemble Mean"
    policy = get_aggregation_policy(analysis_name, AnalysisRegistry.get_metadata(analysis_name))
    if policy == PER_TRIAL_FEATURES:
        return True, "All Trials"
    if policy == MULTI_SWEEP_CURVE:
        return True, "Step Family"
    return False, "Average"


def _extract_main_and_context_traces(
    channel: Channel,
    sampling_rate: float,
    trial_index: int,
    show_average: bool,
    excluded_set: Set[int],
    pipeline: Optional[SignalProcessingPipeline],
    max_plot_points: int,
    *,
    suppress_avg_line: bool = False,
    summary_prefix: str = "Average",
) -> Tuple[np.ndarray, np.ndarray, str, List[Tuple[np.ndarray, np.ndarray]]]:
    """Load main trace and optional decimated background sweeps in a single O(1)-RAM pass."""
    n_trials = int(channel.num_trials)
    if n_trials <= 0:
        raise PlottingError(f"Channel '{channel.id}' contains no trials to render.")

    if show_average:
        ctx_traces: List[Tuple[np.ndarray, np.ndarray]] = []
        ctx_max = 24 if suppress_avg_line else 10
        ctx_pts = max(800, max_plot_points // 2) if suppress_avg_line else max(300, max_plot_points // 4)
        avg_d, avg_t, _, included = _stream_average_trace(
            channel,
            list(range(n_trials)),
            excluded_set,
            pipeline,
            sampling_rate,
            context_traces_out=ctx_traces,
            context_max_sweeps=ctx_max,
            context_max_points=ctx_pts,
        )
        return avg_d, avg_t, f"{summary_prefix} (N={len(included)})", ctx_traces

    if trial_index < 0 or trial_index >= n_trials:
        raise IndexError(f"Trial index {trial_index} out of range for channel with {n_trials} trials.")
    raw_d, raw_t, was_unloaded = _read_sweep_streaming(channel, trial_index)
    try:
        if raw_d is None or raw_t is None or len(raw_d) == 0:
            raise PlottingError(f"Channel '{channel.id}' trial {trial_index} has no trace samples.")
        d_arr = np.array(raw_d, dtype=float, copy=was_unloaded)
        t_arr = np.array(raw_t, dtype=float, copy=was_unloaded)
        if pipeline is not None and pipeline.get_steps():
            proc = pipeline.process(d_arr, sampling_rate, time_vector=t_arr, trial_index=trial_index)
            if proc is not None:
                d_arr = np.asarray(proc, dtype=float)
        return d_arr, t_arr, f"Trial {trial_index}", []
    finally:
        _release_if_streamed(channel, trial_index, was_unloaded)


def _crop_visible_window(
    data: np.ndarray,
    time: np.ndarray,
    start_s: Optional[float],
    end_s: Optional[float],
) -> Tuple[np.ndarray, np.ndarray, Tuple[float, float]]:
    """Restrict trace to [start_s, end_s] prior to decimation so zoomed views retain sharp detail."""
    x0 = float(start_s) if start_s is not None else float(time[0])
    x1 = float(end_s) if end_s is not None else float(time[-1])
    if x1 <= x0:
        raise ValueError(f"end_s ({x1}) must be greater than start_s ({x0}).")
    mask = (time >= x0) & (time <= x1)
    if not np.any(mask):
        raise PlottingError(f"No trace samples fall within requested window [{x0}, {x1}] s.")
    return data[mask], time[mask], (x0, x1)


def _write_agg_canvas_to_tiff(fig: Any, out: Path, export_dpi: int) -> None:
    """Write a lossless 24-bit RGB Baseline TIFF 6.0 directly from a FigureCanvasAgg buffer (Qt/PIL-free)."""
    import struct

    fig.canvas.draw()
    rgba = np.asarray(fig.canvas.buffer_rgba(), dtype=np.uint8)
    height, width = int(rgba.shape[0]), int(rgba.shape[1])
    rgb_bytes = np.ascontiguousarray(rgba[:, :, :3]).tobytes()
    n_tags = 12
    ifd_offset = 8
    bps_offset = ifd_offset + 2 + n_tags * 12 + 4
    xres_offset = bps_offset + 6
    yres_offset = xres_offset + 8
    pixel_offset = yres_offset + 8
    dpi_num = max(72, int(export_dpi))
    entries = [
        struct.pack("<HHII", 256, 4, 1, width),
        struct.pack("<HHII", 257, 4, 1, height),
        struct.pack("<HHII", 258, 3, 3, bps_offset),
        struct.pack("<HHII", 259, 3, 1, 1),
        struct.pack("<HHII", 262, 3, 1, 2),
        struct.pack("<HHII", 273, 4, 1, pixel_offset),
        struct.pack("<HHII", 277, 3, 1, 3),
        struct.pack("<HHII", 278, 4, 1, height),
        struct.pack("<HHII", 279, 4, 1, len(rgb_bytes)),
        struct.pack("<HHII", 282, 5, 1, xres_offset),
        struct.pack("<HHII", 283, 5, 1, yres_offset),
        struct.pack("<HHII", 296, 3, 1, 2),
    ]
    header = struct.pack("<2sHI", b"II", 42, ifd_offset)
    ifd = struct.pack("<H", n_tags) + b"".join(entries) + struct.pack("<I", 0)
    aux = struct.pack("<HHH", 8, 8, 8) + struct.pack("<II", dpi_num, 1) + struct.pack("<II", dpi_num, 1)
    out.write_bytes(header + ifd + aux + rgb_bytes)


def _save_figure_and_provenance(
    fig: Any,
    png_bytes: bytes,
    output_path: Path,
    export_dpi: int,
    recording: Recording,
    context: Dict[str, Any],
) -> None:
    """Persist figure to disk (.png/.svg/.pdf/.tiff/.jpg) and write companion .provenance.json sidecar."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    ext = out.suffix.lower().lstrip(".") or "png"
    if ext == "png":
        out.write_bytes(png_bytes)
    elif ext in ("tif", "tiff"):
        _write_agg_canvas_to_tiff(fig, out, export_dpi)
    elif ext in ("jpg", "jpeg"):
        try:
            fig.savefig(
                out,
                format="jpeg",
                dpi=export_dpi,
                facecolor="white",
                transparent=False,
                pil_kwargs={"quality": 95},
            )
        except Exception:
            fig.savefig(out, format=ext, dpi=export_dpi, facecolor="white", transparent=False)
    else:
        fig.savefig(out, format=ext, dpi=export_dpi, facecolor="white", transparent=False)

    source_file = getattr(recording, "source_file", None)
    provenance = {
        "schema_version": 1,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "synaptipy_version": __version__,
        "figure_file": out.name,
        "format": ext,
        "dpi": export_dpi,
        "source_file": str(source_file) if source_file is not None else None,
        "recording_metadata": _json_safe(getattr(recording, "metadata", {}) or {}),
        "analysis_context": _json_safe(context),
    }
    sidecar = out.with_suffix(out.suffix + ".provenance.json")
    sidecar.write_text(json.dumps(provenance, indent=2), encoding="utf-8")


def render_trace_figure(
    recording: Recording,
    channel_id: str,
    *,
    trial_index: int = 0,
    show_average: bool = False,
    excluded_trials: Optional[Iterable[int]] = None,
    pipeline: Optional[SignalProcessingPipeline] = None,
    analysis_name: Optional[str] = None,
    raw_metrics: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    start_s: Optional[float] = None,
    end_s: Optional[float] = None,
    output_path: Optional[Path] = None,
    dpi: Optional[int] = None,
    max_plot_points: int = 4000,
) -> bytes:
    """Render a publication-grade trace figure via FigureCanvasAgg without importing matplotlib.pyplot."""
    import matplotlib
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    matplotlib.rcParams["pdf.fonttype"] = 42
    matplotlib.rcParams["ps.fonttype"] = 42
    matplotlib.rcParams["svg.fonttype"] = "none"

    resolved_cid, channel = _resolve_channel_entry(recording, channel_id)
    sampling_rate = float(channel.sampling_rate or recording.sampling_rate or 1.0)
    excluded_set: Set[int] = {int(i) for i in (excluded_trials or ())}
    budget = max(64, int(max_plot_points))
    default_dpi = 150 if output_path is not None else 100
    export_dpi = max(72, min(int(dpi) if dpi is not None else default_dpi, 600))
    fig_size = (8.2, 4.2) if output_path is not None else (7.5, 3.8)

    suppress_avg_line, summary_prefix = (
        _should_suppress_headless_waveform_avg(analysis_name, params) if show_average else (False, "Average")
    )
    full_data, full_time, trace_label, ctx_traces = _extract_main_and_context_traces(
        channel,
        sampling_rate,
        trial_index,
        show_average,
        excluded_set,
        pipeline,
        budget,
        suppress_avg_line=suppress_avg_line,
        summary_prefix=summary_prefix,
    )
    overlays = resolve_plot_overlays(analysis_name, raw_metrics, full_data, full_time, params=params)
    vis_data, vis_time, x_bounds = _crop_visible_window(full_data, full_time, start_s, end_s)
    dec_y, dec_x = downsample_trace_minmax(vis_data, vis_time, max_points=budget)

    fig = Figure(figsize=fig_size, dpi=export_dpi, facecolor="white")
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    ax.set_facecolor("white")

    ctx_color = "#1f77b4" if (show_average and suppress_avg_line) else "#9aa5b1"
    ctx_alpha = 0.72 if (show_average and suppress_avg_line) else 0.35
    ctx_lw = 1.0 if (show_average and suppress_avg_line) else 0.8
    for ctx_x, ctx_y in ctx_traces:
        ax.plot(ctx_x, ctx_y, color=ctx_color, alpha=ctx_alpha, linewidth=ctx_lw, zorder=2)

    if not (show_average and suppress_avg_line and ctx_traces):
        main_color = "#111827" if show_average else "#1f77b4"
        main_lw = 1.5 if show_average else 1.1
        ax.plot(dec_x, dec_y, color=main_color, linewidth=main_lw, zorder=8, label=trace_label)

    for spec in overlays:
        _draw_single_overlay(ax, spec)

    ax.set_xlim(x_bounds)
    chan_label = channel.name or f"Channel {resolved_cid}"
    units_label = f" ({channel.units})" if channel.units and channel.units != "unknown" else ""
    ax.set_xlabel("Time (s)")
    ax.set_ylabel(f"{chan_label}{units_label}")

    src_name = recording.source_file.name if getattr(recording, "source_file", None) else "Recording"
    title_parts = [src_name, chan_label, trace_label] + ([analysis_name] if analysis_name else [])
    ax.set_title(" | ".join(title_parts), fontsize=10)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(True, alpha=0.25)
    fig.subplots_adjust(left=0.11, right=0.98, top=0.90, bottom=0.14)

    png_buffer = io.BytesIO()
    fig.savefig(png_buffer, format="png", dpi=export_dpi, facecolor="white", transparent=False)
    png_bytes = png_buffer.getvalue()

    if output_path is not None:
        _save_figure_and_provenance(
            fig,
            png_bytes,
            Path(output_path),
            export_dpi,
            recording,
            {
                "channel_id": resolved_cid,
                "trial_index": trial_index,
                "show_average": show_average,
                "analysis_name": analysis_name,
                "params": params or {},
                "start_s": start_s,
                "end_s": end_s,
                "overlay_count": len(overlays),
            },
        )

    fig.clear()
    return png_bytes


_SUMMARY_XY_SPECS: Tuple[Tuple[str, str, str, str, str, str], ...] = (
    ("current_steps", "delta_vs", "I-V Relationship", "Current (pA)", "Voltage Response (mV)", "scatter_ols"),
    ("iv_currents", "iv_voltages", "I-V Relationship", "Current (pA)", "Voltage (mV)", "scatter_ols"),
    ("current_steps", "frequencies", "F-I Excitability Curve", "Current (pA)", "Firing Rate (Hz)", "fi_fit"),
    (
        "voltage_steps_mv",
        "conductance_values",
        "Boltzmann Activation (G-V)",
        "Command Voltage (mV)",
        "Conductance (nS)",
        "boltzmann_act",
    ),
    ("command_voltages_mv", "g_norm", "Boltzmann Activation", "Command Voltage (mV)", "G / G_max", "boltzmann_act"),
    (
        "voltage_steps_mv",
        "current_responses",
        "Activation I-V Curve",
        "Command Voltage (mV)",
        "Current (pA)",
        "precomputed_fit",
    ),
    (
        "prepulse_voltages_mv",
        "availability_h",
        "Steady-State Inactivation",
        "Prepulse Voltage (mV)",
        "I / I_max",
        "boltzmann_inact",
    ),
    (
        "prepulse_voltages_mv",
        "inactivation_norm",
        "Steady-State Inactivation",
        "Prepulse Voltage (mV)",
        "I / I_max",
        "boltzmann_inact",
    ),
    (
        "ramp_voltage_mv",
        "ramp_conductance",
        "Ramp G-V Curve",
        "Membrane Potential (mV)",
        "Conductance (nS)",
        "line_fit",
    ),
    ("ramp_voltage_mv", "ramp_current", "Ramp I-V Curve", "Membrane Potential (mV)", "Current (pA)", "line_fit"),
    ("voltage", "dvdt", "Phase-Plane Portrait", "Membrane Potential (mV)", "dV/dt (V/s)", "phase_loop"),
    ("_nsfa_mean_i", "_nsfa_var_i", "Non-Stationary Noise (NSFA)", "Mean Current (pA)", "Variance (pA^2)", "nsfa"),
    ("mean_current_pa", "variance_pa2", "Non-Stationary Noise (NSFA)", "Mean Current (pA)", "Variance (pA^2)", "nsfa"),
    (
        "_dwell_log10_ms",
        "_dwell_sqrt_counts",
        "Single-Channel Dwell-Time Distribution",
        "Log10 Dwell Time (ms)",
        "Count (sqrt-scaled Sigworth-Sine)",
        "dwell_binned",
    ),
    ("primary_x", "primary_y", "Derived Biophysical Profile", "X", "Y", "precomputed_fit"),
    ("concentrations", "responses_norm", "Dose-Response Curve", "Concentration", "Normalized Response", "hill"),
    ("concentrations", "responses", "Dose-Response Curve", "Concentration", "Response", "hill"),
    ("pulse_numbers", "amplitudes_norm", "Short-Term Plasticity Profile", "Pulse Number", "R_n / R_1", "line_markers"),
    ("isi_numbers", "isi_ms", "Inter-Spike Interval Profile", "Interval Index", "ISI (ms)", "line_markers"),
    ("sweep_indices", "rmp_per_sweep", "Baseline Stability Across Sweeps", "Sweep Index", "RMP (mV)", "line_markers"),
    ("diary_times_s", "diary_amplitudes", "Pharmacology Diary", "Time (s)", "Amplitude", "line_markers"),
    ("_aligned_ap_time_ms", "_aligned_ap_mean_mv", "Peak-Aligned AP Ensemble", "Time (ms)", "Voltage (mV)", "ap_band"),
)


def _lookup_summary_array(raw_metrics: Optional[Dict[str, Any]], key: str) -> Optional[np.ndarray]:
    """Fetch a 1-D float array *key* (preserving NaNs for phase-plane separators) when >= 2 finite samples exist."""
    val = _metric_lookup(raw_metrics, key)
    if not isinstance(val, (list, tuple, np.ndarray)):
        return None
    try:
        arr = np.asarray(val, dtype=float).ravel()
    except (TypeError, ValueError):
        return None
    min_req = 1 if "dwell" in key else 2
    return arr if int(np.count_nonzero(np.isfinite(arr))) >= min_req else None


def _resolve_summary_figure_spec(raw_metrics: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Resolve the best matching derived 2-D curve or dwell-histogram spec from *raw_metrics*."""
    if not isinstance(raw_metrics, dict):
        return None
    for x_k, y_k, title, x_lbl, y_lbl, style in _SUMMARY_XY_SPECS:
        xa = _lookup_summary_array(raw_metrics, x_k)
        ya = _lookup_summary_array(raw_metrics, y_k)
        if xa is not None and ya is not None and len(xa) == len(ya):
            dyn_x = _metric_lookup(raw_metrics, "_primary_x_label") if x_k == "primary_x" else None
            dyn_y = _metric_lookup(raw_metrics, "_primary_y_label") if y_k == "primary_y" else None
            dyn_t = _metric_lookup(raw_metrics, "_primary_title") if x_k == "primary_x" else None
            return {
                "x": xa,
                "y": ya,
                "title": str(dyn_t) if dyn_t else title,
                "xlabel": str(dyn_x) if dyn_x else x_lbl,
                "ylabel": str(dyn_y) if dyn_y else y_lbl,
                "style": style,
            }
    for dw_k in ("dwell_times_ms", "open_dwell_times_ms", "closed_dwell_times_ms"):
        da = _lookup_summary_array(raw_metrics, dw_k)
        if da is not None and int(np.count_nonzero(np.isfinite(da) & (da > 0))) >= 2:
            return {
                "x": da[np.isfinite(da) & (da > 0)],
                "y": None,
                "title": "Single-Channel Dwell-Time Distribution",
                "xlabel": "Log10 Dwell Time (ms)",
                "ylabel": "Count (sqrt-scaled Sigworth-Sine)",
                "style": "dwell_hist",
            }
    return None


def has_summary_figure_data(analysis_name: Optional[str], raw_metrics: Optional[Dict[str, Any]]) -> bool:
    """Return True when *raw_metrics* contains plot-ready derived relationship or dwell-histogram arrays."""
    _ = analysis_name
    return _resolve_summary_figure_spec(raw_metrics) is not None


def _draw_linear_or_fi_summary_fit(ax: Any, style: str, grid: np.ndarray, raw_m: Dict[str, Any]) -> None:
    """Draw linear I-V or rheobase-anchored F-I gain regression lines onto *ax*."""
    if style == "scatter_ols":
        sl = _metric_lookup(raw_m, "rin_aggregate_mohm")
        ic = _metric_lookup(raw_m, "iv_intercept")
        if sl is not None and ic is not None and math.isfinite(float(sl)) and math.isfinite(float(ic)):
            ax.plot(grid, float(ic) + (float(sl) * 1e-3) * grid, color="#d62728", lw=1.6, label="Linear Fit")
        return
    sl = _metric_lookup(raw_m, "fi_slope")
    ic = _metric_lookup(raw_m, "fi_intercept")
    rh = _metric_lookup(raw_m, "rheobase_pa")
    if sl is not None and ic is not None and math.isfinite(float(sl)) and math.isfinite(float(ic)):
        g_sub = grid[grid >= float(rh)] if (rh is not None and math.isfinite(float(rh))) else grid
        if g_sub.size >= 2:
            ax.plot(g_sub, float(ic) + float(sl) * g_sub, color="#d62728", lw=1.6, label="F-I Gain Fit")


def _try_draw_precomputed_fit(ax: Any, raw_m: Dict[str, Any]) -> bool:
    """Draw precomputed core fit vectors (e.g. `_fit_v_mv`/`_fit_g`, `_fit_x`/`_fit_y`, `_nsfa_fit_var`) if present."""
    for fx_k, fy_k in (
        ("_fit_v_mv", "_fit_g"),
        ("_fit_v_mv", "_fit_h"),
        ("_fit_iv_v_mv", "_fit_iv_i"),
        ("_fit_x", "_fit_y"),
        ("_nsfa_mean_i", "_nsfa_fit_var"),
        ("_dwell_log10_ms", "_dwell_fit_counts"),
    ):
        fx = _lookup_summary_array(raw_m, fx_k)
        fy = _lookup_summary_array(raw_m, fy_k)
        if fx is not None and fy is not None and len(fx) == len(fy):
            fin = np.isfinite(fx) & np.isfinite(fy)
            if int(np.count_nonzero(fin)) >= 2:
                order = np.argsort(fx[fin])
                ax.plot(fx[fin][order], fy[fin][order], color="#d62728", lw=1.7, label="Model Fit", zorder=9)
                return True
    return False


def _draw_summary_fit_curve(ax: Any, style: str, xa: np.ndarray, ya: np.ndarray, raw_m: Dict[str, Any]) -> None:
    """Overlay precomputed, analytical, or regression fit curves (I-V, F-I, Boltzmann, NSFA) onto *ax*."""
    if _try_draw_precomputed_fit(ax, raw_m):
        return
    fin = np.isfinite(xa) & np.isfinite(ya)
    xf = xa[fin]
    if xf.size < 2:
        return
    grid = np.linspace(float(np.min(xf)), float(np.max(xf)), 200)
    if style in ("scatter_ols", "fi_fit"):
        _draw_linear_or_fi_summary_fit(ax, style, grid, raw_m)
    elif style in ("boltzmann_act", "boltzmann_inact"):
        vh = _metric_lookup(raw_m, "v_half_mv")
        sk = _metric_lookup(raw_m, "k_mv")
        if sk is None:
            sk = _metric_lookup(raw_m, "slope_k_mv")
        gmax = _metric_lookup(raw_m, "g_max_ns") if style == "boltzmann_act" else None
        scale = float(gmax) if (gmax is not None and math.isfinite(float(gmax)) and float(np.nanmax(ya)) > 1.2) else 1.0
        if vh is not None and sk is not None and math.isfinite(float(vh)) and abs(float(sk)) > 1e-6:
            sign = -1.0 if style == "boltzmann_act" else 1.0
            fit_y = scale / (1.0 + np.exp(sign * (grid - float(vh)) / abs(float(sk))))
            ax.plot(grid, fit_y, color="#d62728", lw=1.7, label="Boltzmann Fit")
    elif style == "nsfa":
        u_i = _metric_lookup(raw_m, "unitary_current_pa")
        n_ch = _metric_lookup(raw_m, "channel_count_n")
        bg_v = _metric_lookup(raw_m, "background_variance_pa2") or 0.0
        if u_i is not None and n_ch is not None and math.isfinite(float(u_i)) and float(n_ch) > 0:
            fit_y = float(u_i) * grid - (grid * grid) / float(n_ch) + float(bg_v)
            ax.plot(grid, fit_y, color="#d62728", lw=1.7, label="NSFA Parabola")


def _draw_summary_primary_series(ax: Any, spec: Dict[str, Any], raw_metrics: Dict[str, Any]) -> None:
    """Plot the primary derived data series or histogram onto *ax*."""
    style = spec["style"]
    xa = spec["x"]
    ya = spec["y"]
    if style == "dwell_hist":
        log_d = np.log10(np.maximum(xa, 1e-9))
        n_bins = max(8, min(30, int(np.sqrt(len(log_d)) * 2)))
        counts, edges = np.histogram(log_d, bins=n_bins)
        centers = 0.5 * (edges[:-1] + edges[1:])
        widths = np.diff(edges) * 0.88
        ax.bar(centers, np.sqrt(counts.astype(float)), width=widths, color="#1f77b4", alpha=0.75, edgecolor="#111827")
        return
    if style == "dwell_binned":
        fin = np.isfinite(xa) & np.isfinite(ya)
        xf, yf = xa[fin], ya[fin]
        bw = float(np.median(np.diff(xf))) * 0.88 if xf.size >= 2 else 0.18
        ax.bar(xf, yf, width=max(0.05, bw), color="#1f77b4", alpha=0.75, edgecolor="#111827", label="Dwell Histogram")
        _try_draw_precomputed_fit(ax, raw_metrics)
        return
    if style == "phase_loop":
        ax.plot(xa, ya, color="#1f77b4", lw=1.2, alpha=0.85, label="dV/dt vs V")
        th_v = _metric_lookup(raw_metrics, "_plot_threshold_v") or _metric_lookup(raw_metrics, "threshold_v")
        if isinstance(th_v, (int, float, np.number)) and math.isfinite(float(th_v)):
            ax.axvline(float(th_v), color="#d62728", ls="--", lw=1.1, label="Threshold")
        return
    if style == "ap_band":
        ax.plot(xa, ya, color="#111827", lw=1.6, label="Mean AP")
        sd_a = _lookup_summary_array(raw_metrics, "_aligned_ap_sd_mv")
        if sd_a is not None and len(sd_a) == len(ya):
            ax.fill_between(xa, ya - sd_a, ya + sd_a, color="#1f77b4", alpha=0.25, label="Mean +/- SD")
        return
    fin = np.isfinite(xa) & np.isfinite(ya)
    if style == "line_fit":
        ax.plot(xa[fin], ya[fin], color="#1f77b4", lw=1.2, alpha=0.85, label="Ramp")
        _try_draw_precomputed_fit(ax, raw_metrics)
    elif style == "line_markers":
        ax.plot(xa[fin], ya[fin], color="#1f77b4", marker="o", ms=5.0, lw=1.4)
    else:
        ax.scatter(xa[fin], ya[fin], color="#1f77b4", edgecolor="#111827", s=34, zorder=6, label="Measured")
        _draw_summary_fit_curve(ax, style, xa, ya, raw_metrics)


def render_summary_figure(
    recording: Recording,
    channel_id: str,
    analysis_name: Optional[str],
    raw_metrics: Optional[Dict[str, Any]],
    *,
    params: Optional[Dict[str, Any]] = None,
    output_path: Optional[Path] = None,
    dpi: Optional[int] = None,
) -> bytes:
    """Render a derived 2-D relationship or dwell-histogram figure (I-V, F-I, Boltzmann, phase-plane, NSFA, dwell)."""
    import matplotlib
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    matplotlib.rcParams["pdf.fonttype"] = 42
    matplotlib.rcParams["ps.fonttype"] = 42
    matplotlib.rcParams["svg.fonttype"] = "none"

    spec = _resolve_summary_figure_spec(raw_metrics)
    if spec is None:
        raise PlottingError(
            f"Analysis '{analysis_name or 'unknown'}' has no derived summary curve data; "
            "run a multi-sweep/phase-plane/dwell analysis first or pass figure_type='trace'."
        )

    resolved_cid, channel = _resolve_channel_entry(recording, channel_id)
    default_dpi = 150 if output_path is not None else 100
    export_dpi = max(72, min(int(dpi) if dpi is not None else default_dpi, 600))
    fig_size = (6.8, 4.4) if output_path is not None else (6.2, 4.0)

    fig = Figure(figsize=fig_size, dpi=export_dpi, facecolor="white")
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    ax.set_facecolor("white")

    _draw_summary_primary_series(ax, spec, raw_metrics or {})
    if spec["style"] == "hill" and np.all(spec["x"][np.isfinite(spec["x"])] > 0):
        ax.set_xscale("log")

    ax.set_xlabel(spec["xlabel"])
    ax.set_ylabel(spec["ylabel"])
    src_name = recording.source_file.name if getattr(recording, "source_file", None) else "Recording"
    chan_label = channel.name or f"Channel {resolved_cid}"
    ax.set_title(f"{src_name} | {chan_label} | {spec['title']}", fontsize=10)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(True, alpha=0.25)
    handles, labels = ax.get_legend_handles_labels()
    if handles and labels:
        ax.legend(frameon=False, fontsize=8)
    fig.subplots_adjust(left=0.13, right=0.97, top=0.90, bottom=0.15)

    png_buffer = io.BytesIO()
    fig.savefig(png_buffer, format="png", dpi=export_dpi, facecolor="white", transparent=False)
    png_bytes = png_buffer.getvalue()

    if output_path is not None:
        _save_figure_and_provenance(
            fig,
            png_bytes,
            Path(output_path),
            export_dpi,
            recording,
            {
                "channel_id": resolved_cid,
                "figure_type": "summary",
                "summary_style": spec["style"],
                "analysis_name": analysis_name,
                "params": params or {},
            },
        )

    fig.clear()
    return png_bytes
