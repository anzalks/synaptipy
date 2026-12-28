"""
Batch Analysis Engine for synaptipy.
Handles processing multiple files and aggregating results using a flexible registry-based pipeline.

The engine uses a registry-based architecture where analysis functions register
themselves via decorators, and the pipeline configuration defines what analyses
to run on which data scopes.

Output Design Principles
------------------------
1. Every row is fully traceable to its source (file, channel, trial, analysis).
2. Metadata columns appear first; analysis results in the middle; internal/debug last.
3. Scalar results live in their own columns; array values are summarised for tabular
   compatibility (Excel, Origin, R, MATLAB) and the raw arrays are kept under
   private ``_``-prefixed keys that are stripped during CSV export.
4. Channel physical units are always recorded so downstream scripts can auto-label axes.
5. Recording-level metadata (protocol, duration, session time) is propagated when available.

Author: Anzal K Shahul <anzal.ks@gmail.com>
"""

import gc
import inspect
import logging
import multiprocessing
import traceback  # Added for stack trace logging
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple, Union

import numpy as np
import pandas as pd

# Import analysis package to trigger all registrations
import synaptipy.core.analysis  # noqa: F401 - Import triggers all registrations
from synaptipy.core.analysis.cross_file_utils import (
    average_time_aligned_trials,
    canonical_unit_and_scale,
    sampling_rate_from_timebase,
    time_bases_compatible,
)
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.averaging import compute_time_aligned_average
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.protocols import ProtocolMap, ResolvedProtocol, resolve_protocols, slice_segment
from synaptipy.core.trial_qc import summarise_trial_qc

if TYPE_CHECKING:
    from synaptipy.infrastructure.file_readers import NeoAdapter

log = logging.getLogger(__name__)


def __getattr__(name: str) -> Any:
    """Lazily expose ``NeoAdapter`` for backward compatibility without importing ``neo`` at startup."""
    if name == "NeoAdapter":
        from synaptipy.infrastructure.file_readers import NeoAdapter as _NeoAdapter

        return _NeoAdapter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _batch_should_lazy_load(file_path: Path) -> bool:
    """Return True when *file_path* exceeds the hardware-aware lazy-loading byte threshold."""
    try:
        from synaptipy.application.headless.loader import should_lazy_load
        from synaptipy.application.headless.settings import recommended_low_end_limits

        threshold = int(recommended_low_end_limits()["lazy_threshold_bytes"])
        return should_lazy_load(file_path, lazy_load=False, threshold_bytes=threshold)
    except (ImportError, OSError, KeyError, TypeError, ValueError):
        return False


def _read_recording_with_lazy_guard(
    adapter: Any,
    file_path: Path,
    channel_whitelist: Optional[List[str]] = None,
) -> Optional[Recording]:
    """Read *file_path* via *adapter*, enabling lazy mode only when file size exceeds the RAM threshold."""
    if _batch_should_lazy_load(file_path):
        try:
            return adapter.read_recording(file_path, lazy=True, channel_whitelist=channel_whitelist)
        except TypeError:
            pass
    return adapter.read_recording(file_path, channel_whitelist=channel_whitelist)


# ---------------------------------------------------------------------------
# Column ordering constants - metadata first, results middle, debug last
# ---------------------------------------------------------------------------
_METADATA_COLUMNS_ORDER = [
    "subject_id",
    "cell_id",
    "file_name",
    "file_path",
    "protocol",
    "protocol_family",
    "protocol_fingerprint",
    "protocol_source",
    "protocol_status",
    "protocol_assignment_id",
    "segment_start_s",
    "segment_end_s",
    "recording_duration_s",
    "channel",
    "channel_units",
    "analysis",
    "scope",
    "trial_index",
    "trial_count",
    "sampling_rate",
]
_TRAILING_COLUMNS = [
    "batch_timestamp",
    "error",
    "debug_trace",
]

# Human-readable aliases for result keys that lack biological context.
# Only applied as *additional* columns; originals are preserved for scripting.
_HUMAN_READABLE_ALIASES: Dict[str, str] = {
    "cv": "coeff_of_variation",
    "cv2": "local_cv2_holt",
    "lv": "local_variation_shinomoto",
    "fi_slope": "fi_gain_hz_per_pa",
    "fi_r_squared": "fi_fit_r_squared",
    "iv_r_squared": "iv_fit_r_squared",
    "mean_frequency": "intra_train_isi_rate_hz",
    "mean_freq_hz": "intra_train_isi_rate_hz",
}


def _channel_matches_filter(channel_key: Any, channel: Any, channel_filter: Optional[List[str]]) -> bool:
    """Return True if *channel* matches *channel_filter* by dict key, .id, or .name."""
    if not channel_filter:
        return True
    filter_set = {str(item) for item in channel_filter if item is not None}
    candidates = {
        str(channel_key),
        str(getattr(channel, "id", "") or ""),
        str(getattr(channel, "name", "") or ""),
    }
    candidates.discard("")
    return bool(candidates & filter_set)


def _build_read_whitelist(
    channel_filter: Optional[List[str]], pipeline_config: List[Dict[str, Any]]
) -> Optional[List[str]]:
    """Build reader whitelist unioning primary *channel_filter* with secondary channels."""
    if not channel_filter:
        return None
    whitelist: List[str] = []
    seen = set()
    for ch in channel_filter:
        if ch is not None and str(ch) not in seen:
            whitelist.append(str(ch))
            seen.add(str(ch))
    for task in pipeline_config or []:
        if not isinstance(task, dict):
            continue
        sec = task.get("secondary_channel") or (task.get("params") or {}).get("secondary_channel")
        if sec and str(sec) not in seen:
            whitelist.append(str(sec))
            seen.add(str(sec))
    return whitelist


def _resolve_secondary_channel(recording: Optional[Recording], selector: Any):
    """Resolve a secondary channel from *recording* by key, .id, or .name."""
    if recording is None or not selector:
        return None
    sel = str(selector)
    direct = recording.channels.get(selector) or recording.channels.get(sel)
    if direct is not None:
        return direct
    for ch_key, candidate in recording.channels.items():
        if (
            str(ch_key) == sel
            or str(getattr(candidate, "id", "") or "") == sel
            or str(getattr(candidate, "name", "") or "") == sel
        ):
            return candidate
    return None


def _is_manual_stimulus_timing_active(meta: Dict[str, Any], params: Dict[str, Any]) -> bool:
    """Return True when registry *manual_stimulus_timing* mode is active in *params*."""
    manual_cfg = meta.get("manual_stimulus_timing")
    if not isinstance(manual_cfg, dict):
        return False
    param_name = manual_cfg.get("param")
    if not param_name:
        return False
    manual_val = manual_cfg.get("manual_value")
    default_val = None
    for ui_p in meta.get("ui_params", []) or []:
        if isinstance(ui_p, dict) and ui_p.get("name") == param_name:
            default_val = ui_p.get("default")
            break
    actual_val = params.get(param_name, default_val)
    return actual_val == manual_val


def _is_pure_method_selector(meta: Dict[str, Any]) -> bool:
    """Return True when an entry is a UI module aggregator rather than a runnable analysis."""
    return bool(meta.get("method_selector")) and not meta.get("ui_params")


def _method_selector_error(analysis_name: Any, meta: Dict[str, Any]) -> str:
    """Build a descriptive error message when a UI aggregator is invoked in batch."""
    selector_map = meta.get("method_selector")
    methods = list(selector_map.values()) if isinstance(selector_map, dict) else []
    hint = f" Use one of: {', '.join(methods)}." if methods else ""
    return f"'{analysis_name}' is a UI group aggregator, not a standalone analysis.{hint}"


def _inject_channel_units_param(
    analysis_func: Optional[Callable],
    analysis_name: Any,
    params_dict: Dict[str, Any],
    channel_units: Optional[str],
) -> None:
    """Forward physical channel units identically to MetadataDrivenAnalysisTab."""
    units_str = str(channel_units or "").strip()
    if not units_str or units_str == "unknown":
        return
    if analysis_name == "rin_analysis":
        params_dict.setdefault("units", units_str)
    if "channel_units" in params_dict or analysis_func is None:
        return
    try:
        sig = inspect.signature(analysis_func)
        if "channel_units" in sig.parameters:
            params_dict["channel_units"] = units_str
            return
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if has_var_kw:
            meta = AnalysisRegistry.get_metadata(str(analysis_name)) or {}
            if meta.get("ui_params") or meta.get("supported_channel_units"):
                params_dict["channel_units"] = units_str
    except (TypeError, ValueError):
        pass


_WORKER_PLUGINS_LOADED = False


def _seed_trial_rng(base_seed: Optional[int], file_idx: int, trial_idx: int = 0) -> None:
    """Deterministically seed Python and NumPy RNGs for *(file_idx, trial_idx)*."""
    if base_seed is None:
        return
    import random as _py_random

    seq = np.random.SeedSequence([int(base_seed) & 0xFFFFFFFF, max(0, int(file_idx)), max(0, int(trial_idx))])
    u32_seed = int(seq.generate_state(1, dtype=np.uint32)[0])
    _py_random.seed(u32_seed)
    np.random.seed(u32_seed)


def _compute_sweep_parallel_plan(
    total_items: int,
    item_est_bytes: int,
    requested_workers: int,
    max_ram_gb: Optional[float],
) -> Tuple[int, int]:
    """Return *(worker_count, chunk_size)* respecting item count and RAM budget."""
    if total_items <= 1 or requested_workers <= 1:
        return 1, max(1, total_items)

    workers = min(int(requested_workers), int(total_items))
    if max_ram_gb is not None and item_est_bytes > 0:
        budget_bytes = int(float(max_ram_gb) * (1024**3))
        workers = min(workers, max(1, budget_bytes // max(1, item_est_bytes)))
        max_chunk_items = max(1, budget_bytes // max(1, workers * item_est_bytes))
    else:
        max_chunk_items = total_items

    balanced_chunk = max(1, (total_items + workers - 1) // workers)
    chunk_size = max(1, min(balanced_chunk, max_chunk_items))
    return workers, chunk_size


def _ensure_worker_registry_loaded(require_explicit_trust: bool = True) -> None:
    """Import built-in analyses and optional user plugins once per spawned worker."""
    global _WORKER_PLUGINS_LOADED
    if _WORKER_PLUGINS_LOADED:
        return
    import synaptipy.core.analysis  # noqa: F401,F811
    from synaptipy.application.plugin_manager import PluginManager

    for failure in PluginManager.load_plugins(require_explicit_trust=require_explicit_trust):
        log.warning("Worker did not load plugin %s: %s", failure.path.name, failure.reason)
    _WORKER_PLUGINS_LOADED = True


def _inject_batch_overlay_skip(analysis_func: Optional[Callable], params_dict: Dict[str, Any]) -> None:
    """Signal built-in core analyses to omit multi-megabyte GUI plot-overlay curve lists during batch runs."""
    if analysis_func is None or "_skip_plot_overlays" in params_dict:
        return
    if getattr(analysis_func, "__module__", "").startswith("synaptipy.core.analysis.") and _func_accepts_var_kw(
        analysis_func
    ):
        params_dict["_skip_plot_overlays"] = True


def _func_accepts_var_kw(func: Callable) -> bool:
    """Return True if *func* accepts arbitrary ``**kwargs``."""
    try:
        sig = inspect.signature(func)
        return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    except (TypeError, ValueError):
        return False


def _recording_has_ljp_applied(recording: Optional[Any], context: Optional[Dict[str, Any]] = None) -> bool:
    """Return True when upstream preprocessing or recording provenance already subtracted LJP."""
    if isinstance(context, dict) and bool(context.get("ljp_applied")):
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
        step_name = str(entry.get("operation") or entry.get("step_name") or entry.get("type") or "").strip().lower()
        params = entry.get("parameters") if isinstance(entry.get("parameters"), dict) else entry
        ljp_val = params.get("ljp_mv", params.get("ljp_correction_mv", params.get("offset_mv", 0.0)))
        if step_name in ("ljp", "ljp_correction") or abs(float(ljp_val or 0.0)) > 1e-12:
            return True
    return False


def _forward_recording_epoch_metadata(recording: Optional[Any], target_params: Dict[str, Any]) -> None:
    """Copy ABF epoch metadata and ProtocolMap from *recording* onto *target_params*."""
    if recording is None:
        return
    rec_meta = getattr(recording, "metadata", None)
    if isinstance(rec_meta, dict) and "abf_epochs" in rec_meta:
        target_params.setdefault("_abf_epochs", rec_meta["abf_epochs"])
        target_params.setdefault("_abf_holding_level", rec_meta.get("abf_holding_level", 0.0))
        target_params.setdefault("_abf_pre_epoch_samples", rec_meta.get("abf_pre_epoch_samples", 0))
    proto_map = getattr(recording, "protocol_map", None)
    if proto_map is not None:
        target_params.setdefault("_protocol_map", proto_map)


def _inject_multi_trial_context_params(
    analysis_func: Callable,
    target_params: Dict[str, Any],
    recording: Optional[Any],
    channel: Any,
    selected_trial_indices: Optional[List[int]],
    context: Optional[Dict[str, Any]] = None,
) -> None:
    """Forward embedded command waveforms, per-trial timestamps, and epoch metadata to multi-trial analyses."""
    if not _func_accepts_var_kw(analysis_func):
        return
    if _recording_has_ljp_applied(recording, context):
        target_params.setdefault("_ljp_already_applied", True)
    n_total = getattr(channel, "num_trials", 0) or len(getattr(channel, "data_trials", []))
    idxs = selected_trial_indices if selected_trial_indices is not None else list(range(n_total))

    raw_cmd = getattr(channel, "current_data_trials", None) or []
    if raw_cmd and "_command_trials" not in target_params:
        cmd_sel = [raw_cmd[i] for i in idxs if 0 <= i < len(raw_cmd) and raw_cmd[i] is not None]
        if len(cmd_sel) == len(idxs):
            target_params["_command_trials"] = cmd_sel
            target_params["_command_units"] = getattr(channel, "current_units", None)

    raw_ts = getattr(channel, "t_starts", None) or []
    if raw_ts and "_trial_t_starts_s" not in target_params:
        ts_sel = [float(raw_ts[i]) for i in idxs if 0 <= i < len(raw_ts) and raw_ts[i] is not None]
        if len(ts_sel) == len(idxs):
            target_params["_trial_t_starts_s"] = ts_sel

    _forward_recording_epoch_metadata(recording, target_params)


def _match_reference_channel(ref_rec: Any, channel: Any, channel_name: str) -> Any:
    """Select the matching channel from *ref_rec* by ID, name, physical units, or first channel."""
    ch_id = getattr(channel, "id", None)
    if ch_id in ref_rec.channels:
        return ref_rec.channels[ch_id]
    for cand in ref_rec.channels.values():
        if getattr(cand, "name", "") == channel_name:
            return cand
    t_u = str(getattr(channel, "units", "")).strip().lower()
    for cand in ref_rec.channels.values():
        if str(getattr(cand, "units", "")).strip().lower() == t_u:
            return cand
    return next(iter(ref_rec.channels.values()))


def _resolve_batch_reference_trials(
    neo_adapter: Any,
    file_path: Path,
    channel: Any,
    channel_name: str,
    params: Dict[str, Any],
    candidate_files: Optional[List[Path]],
    recording: Optional[Any],
) -> List[np.ndarray]:
    """Load the paired blocker/reference file and return trial arrays for *channel*."""
    from synaptipy.core.analysis.preprocessing import resolve_reference_file_path

    partner_path = resolve_reference_file_path(
        file_path,
        candidate_files,
        control_token=str(params.get("control_token", "_ctrl") or ""),
        reference_token=str(params.get("reference_token", "_blocker") or ""),
        pair_manifest_csv=str(params.get("pair_manifest_csv", "") or ""),
        explicit_reference_file=str(params.get("reference_file", "") or ""),
    )
    if partner_path is None:
        raise ValueError(
            f"Reference subtraction could not find a paired blocker file for '{file_path.name}' "
            f"(control_token={params.get('control_token', '_ctrl')!r}, "
            f"reference_token={params.get('reference_token', '_blocker')!r})."
        )
    ref_rec = neo_adapter.read_recording(partner_path)
    if ref_rec is None or not getattr(ref_rec, "channels", None):
        raise ValueError(f"Paired reference file '{partner_path.name}' contained no readable channels.")
    try:
        ref_ch = _match_reference_channel(ref_rec, channel, channel_name)
        n_tr = getattr(ref_ch, "num_trials", 0) or len(getattr(ref_ch, "data_trials", []))
        trials = [
            np.asarray(ref_ch.get_data(i), dtype=np.float64) for i in range(n_tr) if ref_ch.get_data(i) is not None
        ]
    finally:
        if hasattr(ref_rec, "close"):
            try:
                ref_rec.close()
            except Exception:  # noqa: BLE001
                pass
    if recording is not None and hasattr(recording, "add_preprocessing_step"):
        recording.add_preprocessing_step(
            "reference_subtraction",
            {"reference_file": partner_path.name, "mode": str(params.get("method", "sweep_by_sweep"))},
        )
    return trials


def _normalize_cell_prefix(file_name: str) -> str:
    """Strip common activation/inactivation protocol suffixes to match same-cell recordings."""
    stem = Path(str(file_name)).stem.lower()
    for tok in ("_activation", "-activation", "_inactivation", "-inactivation", "_inact", "-inact", "_act", "-act"):
        if stem.endswith(tok):
            return stem[: -len(tok)]
        stem = stem.replace(tok + "_", "_")
    return stem


def _build_batch_activation_lookup(df: pd.DataFrame) -> Dict[Tuple[str, str], Tuple[float, float]]:
    """Build ``{(cell_prefix, channel): (v_half_mv, slope_k_mv)}`` from QC-passing ``ion_activation`` rows."""
    act_lookup: Dict[Tuple[str, str], Tuple[float, float]] = {}
    for _, row in df[df["analysis"] == "ion_activation"].iterrows():
        if bool(row.get("fit_at_bounds", False)):
            continue
        r2_val = row.get("boltzmann_r2")
        if r2_val is None or pd.isna(r2_val):
            r2_val = row.get("r_squared")
        if r2_val is not None and pd.notna(r2_val) and float(r2_val) < 0.50:
            continue
        vh, sk = row.get("v_half_mv"), row.get("slope_k_mv")
        if vh is not None and sk is not None and pd.notna(vh) and pd.notna(sk) and float(sk) > 0:
            key = (_normalize_cell_prefix(str(row.get("file_name", ""))), str(row.get("channel", "")))
            act_lookup[key] = (float(vh), float(sk))
    return act_lookup


def _resolve_inactivation_window_bounds(df: pd.DataFrame, idx: Any, vh_act: float) -> Tuple[float, float, float]:
    """Return *(c_pedestal, v_min_grid, v_max_grid)* for an ``ion_inactivation`` DataFrame row."""
    c_ped = (
        float(df.at[idx, "non_inactivating_pct"]) / 100.0
        if ("non_inactivating_pct" in df.columns and pd.notna(df.at[idx, "non_inactivating_pct"]))
        else 0.0
    )
    raw_d = df.at[idx, "_raw_arrays"] if "_raw_arrays" in df.columns else None
    v_pre_arr = raw_d.get("prepulse_voltage_mv") if isinstance(raw_d, dict) else None
    if v_pre_arr is not None and len(v_pre_arr) > 0:
        return c_ped, float(np.min(v_pre_arr)) - 10.0, max(float(np.max(v_pre_arr)) + 30.0, vh_act + 40.0)
    return c_ped, -130.0, 60.0


def _find_same_cell_activation_pair(
    act_lookup: Dict[Tuple[str, str], Tuple[float, float]],
    file_name: str,
    channel: str,
) -> Optional[Tuple[float, float]]:
    """Look up ``(v_half_mv, slope_k_mv)`` strictly within the same normalized cell prefix."""
    cell_prefix = _normalize_cell_prefix(file_name)
    exact = act_lookup.get((cell_prefix, channel))
    if exact is not None:
        return exact
    same_cell = [val for (act_prefix, _), val in act_lookup.items() if act_prefix == cell_prefix]
    return same_cell[0] if len(same_cell) == 1 else None


def _row_is_eligible_inactivation(df: pd.DataFrame, idx: Any) -> bool:
    """Return True when an ``ion_inactivation`` row is valid, unbounded, and not yet window-paired."""
    if "window_peak_v_mv" in df.columns and pd.notna(df.at[idx, "window_peak_v_mv"]):
        return False
    if "fit_at_bounds" in df.columns and pd.notna(df.at[idx, "fit_at_bounds"]) and bool(df.at[idx, "fit_at_bounds"]):
        return False
    vh_in = df.at[idx, "v_half_mv"] if "v_half_mv" in df.columns else np.nan
    sk_in = df.at[idx, "slope_k_mv"] if "slope_k_mv" in df.columns else np.nan
    return not (pd.isna(vh_in) or pd.isna(sk_in) or float(sk_in) <= 0)


def _pair_batch_window_currents(df: pd.DataFrame) -> pd.DataFrame:
    """Populate Window Current metrics on batch ``ion_inactivation`` rows from same-cell ``ion_activation`` rows."""
    if df.empty or "analysis" not in df.columns:
        return df
    analyses = set(df["analysis"].dropna().astype(str))
    if "ion_activation" not in analyses or "ion_inactivation" not in analyses:
        return df

    act_lookup = _build_batch_activation_lookup(df)
    if not act_lookup:
        return df

    from synaptipy.core.analysis.ion_channels.models import compute_window_current_metrics

    for idx in df.index[df["analysis"] == "ion_inactivation"]:
        if not _row_is_eligible_inactivation(df, idx):
            continue
        pair = _find_same_cell_activation_pair(act_lookup, str(df.at[idx, "file_name"]), str(df.at[idx, "channel"]))
        if pair is None:
            continue
        vh_act, sk_act = pair
        c_ped, v_min_g, v_max_g = _resolve_inactivation_window_bounds(df, idx, vh_act)
        w_out = compute_window_current_metrics(
            vh_act,
            sk_act,
            float(df.at[idx, "v_half_mv"]),
            float(df.at[idx, "slope_k_mv"]),
            c_pedestal=c_ped,
            v_min_mv=v_min_g,
            v_max_mv=v_max_g,
        )
        df.loc[idx, "act_v_half_mv"] = vh_act
        df.loc[idx, "act_k_mv"] = sk_act
        df.loc[idx, "window_peak_v_mv"] = w_out["window_peak_v_mv"]
        df.loc[idx, "window_peak_prob"] = w_out["window_peak_prob"]
        df.loc[idx, "window_area_mv"] = w_out["window_area_mv"]
    return df


def _annotate_ensemble_ppr_ratio_of_means(df: pd.DataFrame) -> pd.DataFrame:
    """Compute Kim & Alger (2001) unbiased ensemble ``mean(R2_corrected)/mean(R1)`` across multi-sweep PPR rows."""
    if df.empty or "analysis" not in df.columns:
        return df
    ppr_mask = df["analysis"] == "paired_pulse_ratio"
    if not bool(ppr_mask.any()):
        return df
    r1_col = next((c for c in ("amplitude_corrected_p1", "amplitude_raw_p1", "r1_amplitude") if c in df.columns), None)
    r2_col = next(
        (
            c
            for c in ("amplitude_corrected_p2", "r2_amplitude_corrected", "amplitude_raw_p2", "r2_amplitude_raw")
            if c in df.columns
        ),
        None,
    )
    if r1_col is None or r2_col is None:
        return df

    group_cols = [c for c in ("file_path", "file_name", "channel") if c in df.columns]
    if not group_cols:
        return df

    for _, grp in df.loc[ppr_mask].groupby(group_cols, dropna=False):
        if len(grp) < 2:
            continue
        r1_vals = pd.to_numeric(grp[r1_col], errors="coerce")
        r2_vals = pd.to_numeric(grp[r2_col], errors="coerce")
        valid = r1_vals.notna() & r2_vals.notna() & (r1_vals > 0.0)
        if int(valid.sum()) < 2:
            continue
        r1_arr = r1_vals[valid].to_numpy(dtype=float)
        r2_arr = r2_vals[valid].to_numpy(dtype=float)
        mean_r1 = float(np.mean(r1_arr))
        if mean_r1 <= 0.0:
            continue
        ensemble_ppr = float(np.mean(r2_arr) / mean_r1)
        df.loc[grp.index, "ensemble_ppr_ratio_of_means"] = ensemble_ppr
        cv_r1 = float(np.std(r1_arr, ddof=1) / mean_r1) if r1_arr.size >= 2 else 0.0
        if cv_r1 > 0.25:
            df.loc[grp.index, "ppr_spurious_facilitation_warning"] = (
                f"High R1 trial-to-trial variability (CV={cv_r1:.2f} > 0.25); prefer "
                f"ensemble_ppr_ratio_of_means ({ensemble_ppr:.3f}) over mean(R2/R1) (Kim & Alger, 2001)."
            )
    return df


def _postprocess_batch_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Apply cross-row scientific post-processing (same-cell window currents and ensemble PPR)."""
    df = _pair_batch_window_currents(df)
    return _annotate_ensemble_ppr_ratio_of_means(df)


def _format_sweep_export_row(
    analysis_result: Any,
    export_ctx: Dict[str, Any],
    trial_idx: Optional[int],
    proto_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a standardised export row dictionary for a single sweep or segment."""
    res = analysis_result.export_row(
        file_name=export_ctx["file_name"],
        file_path=export_ctx["file_path"],
        channel=export_ctx["channel_name"],
        analysis=export_ctx["analysis_name"],
        scope=export_ctx["scope"],
        sampling_rate=export_ctx["sampling_rate"],
        trial_count=export_ctx["trial_count_for_row"],
    )
    sel_indices = export_ctx.get("selected_trial_indices")
    if sel_indices is not None:
        res["selected_trial_indices"] = ",".join(str(index) for index in sel_indices)
        res["selected_trial_count"] = len(sel_indices)
    res.update(export_ctx.get("average_qc_metadata") or {})
    if export_ctx.get("secondary_label"):
        res["secondary_channel"] = export_ctx["secondary_label"]
    if trial_idx is not None:
        res["trial_index"] = trial_idx
    if proto_meta:
        res.update(proto_meta)
    return res


class BatchAnalysisEngine:
    """
    Engine for running analysis across multiple files/recordings using a flexible pipeline.

    The engine uses a registry-based architecture where analysis functions register
    themselves via decorators, and the pipeline configuration defines what analyses
    to run on which data scopes.

    Example::

        engine = BatchAnalysisEngine()
        files = [Path("file1.abf"), Path("file2.abf")]
        pipeline = [
            {
                'analysis': 'spike_detection',
                'scope': 'all_trials',
                'params': {'threshold': -15.0, 'refractory_period': 0.002}
            },
            {
                'analysis': 'rmp_analysis',
                'scope': 'average',
                'params': {'baseline_start': 0.0, 'baseline_end': 0.1}
            }
        ]
        results_df = engine.run_batch(files, pipeline)
    """

    # Raw electrophysiology files routinely expand while Neo/NumPy objects,
    # trial arrays, and analysis intermediates are created.  This conservative
    # multiplier keeps the configured RAM budget meaningful without assuming a
    # particular file format or compression ratio.
    _RAM_ESTIMATE_MULTIPLIER = 4

    # Minimum file-set byte footprint (2 MB) below which 'auto' worker selection
    # prefers single-process execution to avoid spawn/import overhead dominating
    # lightweight batches on macOS/Windows.
    _AUTO_PARALLEL_MIN_BYTES = 2 * 1024 * 1024

    def __init__(
        self,
        neo_adapter: Optional["NeoAdapter"] = None,
        max_workers: Union[int, str] = 1,
        max_ram_allocation_gb: Optional[float] = None,
        random_seed: Optional[int] = None,
        parallelize_sweeps: bool = False,
        require_explicit_plugin_trust: bool = True,
    ):
        """
        Initialize the batch analysis engine.

        Args:
            neo_adapter: Optional NeoAdapter instance. If None, creates a new one.
            max_workers: Number of parallel worker processes for :meth:`run_batch`.
                         1 (default) means fully sequential execution.
                         Values > 1 enable :class:`~concurrent.futures.ProcessPoolExecutor`
                         parallelism.  Pass ``-1`` to use all available CPU cores, or
                         ``"auto"`` to automatically choose between sequential execution
                         (for small/lightweight file sets) and multi-core execution.
            max_ram_allocation_gb: Optional total memory budget used to cap
                concurrent file or sweep-chunk workers conservatively.
            random_seed: Optional base integer seed propagated deterministically per
                ``(file_index, trial_index)`` via :class:`numpy.random.SeedSequence`
                across sequential, file-parallel, and sweep-parallel runs.
            parallelize_sweeps: When ``True`` and ``max_workers > 1``, distribute
                per-trial analyses (``scope="all_trials"`` or ``"selected_trials"``
                with ``expects_list=False``) across worker processes in memory-bounded
                sweep chunks whenever file count alone does not saturate ``max_workers``.
        """
        self._neo_adapter: Optional["NeoAdapter"] = neo_adapter
        self._cancelled = False
        self._auto_workers = False
        self.random_seed: Optional[int] = int(random_seed) if random_seed is not None else None
        self.parallelize_sweeps: bool = bool(parallelize_sweeps)
        self.require_explicit_plugin_trust: bool = bool(require_explicit_plugin_trust)
        self._sweep_executor: Optional[ProcessPoolExecutor] = None
        self._active_parallelize_sweeps: bool = False
        cpu_count = multiprocessing.cpu_count()
        if isinstance(max_workers, str) and max_workers.strip().lower() == "auto":
            self._auto_workers = True
            self.max_workers: int = max(1, min(cpu_count, 6))
        elif int(max_workers) < 0:
            self.max_workers = cpu_count
        else:
            self.max_workers = max(1, int(max_workers))
        self.max_ram_allocation_gb = (
            max(0.5, float(max_ram_allocation_gb)) if max_ram_allocation_gb is not None else None
        )

    @property
    def neo_adapter(self) -> "NeoAdapter":
        """Lazily instantiate :class:`NeoAdapter` on first file I/O access."""
        if self._neo_adapter is None:
            from synaptipy.infrastructure.file_readers import NeoAdapter as _NeoAdapter

            self._neo_adapter = _NeoAdapter()
        return self._neo_adapter

    @neo_adapter.setter
    def neo_adapter(self, adapter: Optional["NeoAdapter"]) -> None:
        self._neo_adapter = adapter

    def cancel(self):
        """Request cancellation of the current batch run."""
        self._cancelled = True
        log.debug("Batch analysis cancellation requested.")

    def update_performance_settings(self, settings: Dict[str, Any]) -> None:
        """Dynamically update performance limits without restarting.

        Reads ``max_cpu_cores`` from *settings* and updates :attr:`max_workers`
        immediately so the next :meth:`run_batch` call picks up the new value.
        This is the subscriber side of the pub/sub ``preferences_changed`` signal.

        Args:
            settings: Dict that may contain ``"max_cpu_cores"`` (int) and/or
                      ``"max_ram_allocation_gb"`` (float, logged but not enforced here).
        """
        if "max_cpu_cores" in settings:
            requested = int(settings["max_cpu_cores"])
            cpu_count = multiprocessing.cpu_count()
            self.max_workers = max(1, min(requested, cpu_count))
            log.info("BatchAnalysisEngine: max_workers updated to %d.", self.max_workers)

        if "max_ram_allocation_gb" in settings:
            self.max_ram_allocation_gb = max(0.5, float(settings["max_ram_allocation_gb"]))
            log.info("BatchAnalysisEngine: RAM budget updated to %.2f GB.", self.max_ram_allocation_gb)

        if "parallelize_sweeps" in settings:
            self.parallelize_sweeps = bool(settings["parallelize_sweeps"])
            log.info("BatchAnalysisEngine: parallelize_sweeps updated to %s.", self.parallelize_sweeps)

        if "random_seed" in settings:
            raw_seed = settings["random_seed"]
            self.random_seed = None if (raw_seed is None or int(raw_seed) < 0) else int(raw_seed)
            log.info("BatchAnalysisEngine: random_seed updated to %s.", self.random_seed)

    def _effective_worker_count(self, files: List[Union[Path, "Recording"]]) -> int:
        """Return a worker count that respects file count, workload size, and RAM budget."""
        if not files or len(files) <= 1 or self.max_workers <= 1:
            return 1

        effective = min(self.max_workers, len(files))

        sizes = []
        for item in files:
            if not isinstance(item, (str, Path)):
                continue
            try:
                phys_path = Path(str(item).split("::", 1)[0])
                sizes.append(phys_path.stat().st_size)
            except OSError:
                # Unknown size is handled by the configured CPU limit rather
                # than preventing a valid batch from running.
                continue

        if self._auto_workers and sizes:
            if sum(sizes) < self._AUTO_PARALLEL_MIN_BYTES and len(files) <= 4:
                log.debug(
                    "BatchAnalysisEngine: auto_workers selected sequential fast-path (%d files, %d bytes).",
                    len(files),
                    sum(sizes),
                )
                return 1

        if self.max_ram_allocation_gb is None or not sizes:
            return effective

        estimated_per_worker = max(sizes) * self._RAM_ESTIMATE_MULTIPLIER
        budget_bytes = int(self.max_ram_allocation_gb * 1024**3)
        budget_workers = max(1, budget_bytes // max(1, estimated_per_worker))
        ram_capped = min(effective, budget_workers)
        if ram_capped < effective:
            log.warning(
                "BatchAnalysisEngine: reducing parallelism from %d to %d to respect the %.2f GB RAM budget.",
                effective,
                ram_capped,
                self.max_ram_allocation_gb,
            )
        return ram_capped

    @staticmethod
    def list_available_analyses() -> List[str]:
        """
        Get a list of all registered analysis function names.

        Returns:
            List of available analysis names.
        """
        return AnalysisRegistry.list_registered()

    @staticmethod
    def get_analysis_info(name: str) -> Optional[Dict[str, Any]]:
        """
        Get information about a registered analysis function.

        Args:
            name: The registered name of the analysis function.

        Returns:
            Dictionary with function info (docstring, etc.) or None if not found.
        """
        func = AnalysisRegistry.get_function(name)
        if func is None:
            return None

        return {
            "name": name,
            "docstring": func.__doc__ or "No documentation available.",
            "module": func.__module__,
        }

    # ------------------------------------------------------------------
    # Output post-processing helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _sanitise_value(key: str, value: Any) -> Tuple[Any, Optional[Tuple[str, Any]]]:
        """Sanitise a single result value for export.

        Returns:
            Tuple of (replacement_value, optional (stash_key, stash_value)).
        """
        if isinstance(value, np.ndarray):
            return BatchAnalysisEngine._sanitise_ndarray(key, value)
        if isinstance(value, list) and len(value) > 5:
            return BatchAnalysisEngine._sanitise_long_list(key, value)
        if not isinstance(value, (int, float, str, bool, type(None))):
            return f"{type(value).__name__}", (f"_{key}_obj", value)
        return value, None

    @staticmethod
    def _sanitise_ndarray(key: str, value: np.ndarray) -> Tuple[Any, Optional[Tuple[str, Any]]]:
        """Summarise numpy arrays for CSV-friendly output."""
        if value.size <= 5:
            return value.tolist(), None
        summary = f"n={value.size}"
        if np.issubdtype(value.dtype, np.floating):
            summary = (
                f"n={value.size}, "
                f"mean={np.nanmean(value):.4g}, "
                f"min={np.nanmin(value):.4g}, "
                f"max={np.nanmax(value):.4g}"
            )
        return summary, (f"_{key}_raw", value)

    @staticmethod
    def _sanitise_long_list(key: str, value: list) -> Tuple[Any, Optional[Tuple[str, Any]]]:
        """Summarise long lists for CSV-friendly output."""
        try:
            arr = np.asarray(value, dtype=float)
            summary = (
                f"n={arr.size}, "
                f"mean={np.nanmean(arr):.4g}, "
                f"min={np.nanmin(arr):.4g}, "
                f"max={np.nanmax(arr):.4g}"
            )
            return summary, (f"_{key}_raw", arr)
        except (ValueError, TypeError):
            return f"[{len(value)} items]", None

    # Keys whose arrays represent discrete events (spike times, PSP amplitudes,
    # etc.) and should be preserved verbatim inside ``_raw_arrays`` for downstream
    # plotting and long-format CSV export.  Full continuous trace arrays (fitting
    # curves, 10 kHz voltage traces) must NOT appear here to avoid memory spikes.
    _EVENT_ARRAY_KEYS: frozenset = frozenset(
        {
            "peak_times",
            "event_times",
            "event_peaks",
            "event_baselines",
            "event_amplitudes",
            "event_local_amplitudes",
            "event_fitted_amplitudes",
            "event_raw_summated_peaks",
            "event_raw_summated_times_s",
            "event_peeled_rest_peaks",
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
            "event_iei",
            "spike_times",
            "spike_voltages",
            "spike_amplitudes",
            "spike_counts",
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
            "frequencies",
            "current_steps",
            "adaptation_ratios",
            "broadening_indices",
            "isi_array",
            "event_rise_times",
            "event_decay_times",
        }
    )

    _GUI_ONLY_OVERLAY_KEYS: frozenset = frozenset(
        {
            "_cleaned_trace_bundle",
            "_artifact_cleaned_trace",
            "_event_fit_times",
            "_event_fit_values",
            "_event_int_x",
            "_event_int_y",
            "_event_int_base",
            "_ppr_fit_times",
            "_ppr_fit_values",
            "_baseline_curve_x",
            "_baseline_curve_y",
            "_blanked_spike_x",
            "_blanked_spike_y",
            "_blanked_spike_base",
            "_result_obj",
        }
    )

    @staticmethod
    def _sanitise_result_for_export(result: Dict[str, Any]) -> Dict[str, Any]:
        """
        Make a single result row export-friendly.

        Dual-representation architecture
        ---------------------------------
        1. Public array keys whose names appear in ``_EVENT_ARRAY_KEYS`` produce
           both a human-readable summary string (kept in the main dict so UI
           tables render correctly) *and* a copy of the raw NumPy array stored
           under ``result["_raw_arrays"][key]``.  Only discrete-event arrays
           (spike times, PSP amplitudes, …) are stored this way; continuous
           10 kHz trace buffers are excluded to avoid memory spikes.
        2. All other non-scalar values are summarised as strings and the raw
           object moved to a ``_``-prefixed key (existing behaviour).
        3. Human-readable aliases are added for cryptic algorithm names.
        4. Transient GUI-only plot-curve overlay buffers are stripped so
           multi-worker IPC and batch DataFrames stay compact.

        Returns:
            Cleaned result dict (modified in-place for efficiency).
        """
        raw_arrays: Dict[str, Any] = result.get("_raw_arrays", {})  # may already exist
        for transient_key in BatchAnalysisEngine._GUI_ONLY_OVERLAY_KEYS:
            result.pop(transient_key, None)
        keys_to_add: Dict[str, Any] = {}

        for key, value in list(result.items()):
            if key.startswith("_"):
                continue
            new_value, stash = BatchAnalysisEngine._sanitise_value(key, value)
            result[key] = new_value

            # For discrete-event arrays: also store raw data under _raw_arrays.
            if key in BatchAnalysisEngine._EVENT_ARRAY_KEYS and isinstance(value, (np.ndarray, list)):
                arr = np.asarray(value) if isinstance(value, list) else value
                # Only store compact discrete-event arrays (<= 50 000 elements)
                # to guard against accidentally persisting continuous traces.
                if arr.ndim <= 2 and arr.size <= 50_000:
                    raw_arrays[key] = arr

            if stash is not None:
                keys_to_add[stash[0]] = stash[1]

        if raw_arrays:
            result["_raw_arrays"] = raw_arrays

        result.update(keys_to_add)

        # Add human-readable aliases for cryptic keys
        for orig_key, alias in _HUMAN_READABLE_ALIASES.items():
            if orig_key in result and alias not in result:
                result[alias] = result[orig_key]

        return result

    @staticmethod
    def _recording_metadata(recording: "Recording") -> Dict[str, Any]:
        """Extract recording-level metadata for result rows.

        Includes ``subject_id`` and ``cell_id`` when set on the Recording so
        that downstream hierarchical mixed-effects analyses can distinguish
        between-subject (N) from within-subject (n) observations.
        """
        meta: Dict[str, Any] = {}
        if recording is None:
            return meta
        if getattr(recording, "imported_protocol_label", None):
            meta["imported_protocol_label"] = recording.imported_protocol_label
        if hasattr(recording, "duration") and recording.duration is not None:
            meta["recording_duration_s"] = round(float(recording.duration), 4)
        if hasattr(recording, "subject_id"):
            meta["subject_id"] = recording.subject_id
        if hasattr(recording, "cell_id"):
            meta["cell_id"] = recording.cell_id
        return meta

    @staticmethod
    def _order_columns(df: pd.DataFrame) -> pd.DataFrame:
        """Reorder DataFrame columns: metadata → results → trailing/debug."""
        if df.empty:
            return df

        all_cols = list(df.columns)

        # 1. Leading metadata columns (in defined order)
        leading = [c for c in _METADATA_COLUMNS_ORDER if c in all_cols]

        # 2. Trailing debug/internal columns
        trailing = [c for c in _TRAILING_COLUMNS if c in all_cols]

        # 3. Private columns (underscore-prefixed)
        private = sorted(c for c in all_cols if c.startswith("_"))

        # 4. Everything else = result columns, alphabetically
        used = set(leading) | set(trailing) | set(private)
        results = sorted(c for c in all_cols if c not in used)

        ordered = leading + results + trailing + private
        return df[[c for c in ordered if c in all_cols]]

    @staticmethod
    def _append_batch_error_log(file_name: str, file_path_str: str, exc: Exception) -> None:
        """Append a one-line error entry to ``~/.synaptipy/logs/batch_errors.log``.

        Writing errors to a dedicated log file ensures a 100-file batch is never
        aborted by a single corrupted recording.  Each line is ISO-8601 timestamped
        so the analyst can correlate entries with their batch run.

        Args:
            file_name:     Base name of the failed file.
            file_path_str: Full path string for the failed file.
            exc:           The exception that caused the failure.
        """
        try:
            log_dir = Path.home() / ".synaptipy" / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            error_log_path = log_dir / "batch_errors.log"
            timestamp = datetime.now().isoformat(timespec="seconds")
            entry = f"{timestamp} | {file_name} | {file_path_str} | {type(exc).__name__}: {exc}\n"
            with open(error_log_path, "a", encoding="utf-8") as fh:
                fh.write(entry)
        except Exception as write_exc:  # noqa: BLE001
            log.warning("Could not write to batch_errors.log: %s", write_exc)

    # ------------------------------------------------------------------
    # Parallel execution helpers
    # ------------------------------------------------------------------

    def _run_batch_parallel(  # noqa: C901
        self,
        files: List[Union[Path, "Recording"]],
        pipeline_config: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str], None]],
        channel_filter: Optional[List[str]],
        worker_count: Optional[int] = None,
        rs_tolerance: float = 0.20,
    ) -> pd.DataFrame:
        """Distribute file-level processing across :attr:`max_workers` worker processes.

        Each worker process receives a single file path (in-memory Recording objects
        are serialised via pickle), imports the full analysis package to populate the
        registry, and returns a list of result-row dicts.  Progress signals are emitted
        through the optional *progress_callback* as each future completes.

        OOM safety: every worker calls ``gc.collect()`` after processing its file.
        """
        total_files = len(files)
        batch_start_time = datetime.now()

        # Separate paths from pre-loaded Recording objects.
        # Pre-loaded Recording objects are processed sequentially (pickle cost not worth it).
        path_tasks: List[Tuple[int, Path]] = []
        inline_recordings: List[Tuple[int, Any]] = []

        for idx, item in enumerate(files):
            if isinstance(item, (str, Path)):
                path_tasks.append((idx, Path(item)))
            else:
                inline_recordings.append((idx, item))

        all_rows: List[List[Dict[str, Any]]] = [[] for _ in range(total_files)]
        completed_count = 0

        # Submit path-based tasks to the pool
        future_to_idx: Dict[Any, int] = {}
        pool_kwargs: Dict[str, Any] = {"max_workers": worker_count or self.max_workers}
        # Use spawn context on all platforms for process-safety with Qt/numpy
        ctx = multiprocessing.get_context("spawn")
        pool_kwargs["mp_context"] = ctx

        with ProcessPoolExecutor(**pool_kwargs) as executor:
            for orig_idx, file_path in path_tasks:
                future = executor.submit(
                    _worker_process_file,
                    str(file_path),
                    pipeline_config,
                    channel_filter,
                    rs_tolerance,
                    self.random_seed,
                    orig_idx,
                    self.require_explicit_plugin_trust,
                )
                future_to_idx[future] = orig_idx

            for future in as_completed(future_to_idx):
                orig_idx = future_to_idx[future]
                file_path = files[orig_idx]
                file_name = Path(str(file_path)).name
                completed_count += 1

                try:
                    rows = future.result()
                    all_rows[orig_idx] = rows
                except Exception as exc:  # noqa: BLE001
                    log.error("Worker failed for %s: %s", file_path, exc, exc_info=True)
                    self._append_batch_error_log(file_name, str(file_path), exc)
                    all_rows[orig_idx] = [
                        {
                            "file_name": file_name,
                            "file_path": str(file_path),
                            "error": str(exc),
                            "debug_trace": traceback.format_exc(),
                        }
                    ]
                finally:
                    if progress_callback:
                        progress_callback(completed_count, total_files, f"Processed {file_name}")

                if self._cancelled:
                    executor.shutdown(wait=False, cancel_futures=True)
                    break

        # Process in-memory recordings sequentially (they can't be pickled reliably)
        for orig_idx, recording in inline_recordings:
            if self._cancelled:
                break
            completed_count += 1
            file_name = getattr(getattr(recording, "source_file", None), "name", f"InMemory_{orig_idx}")
            if progress_callback:
                progress_callback(completed_count, total_files, f"Processing {file_name}...")
            try:
                df_inline = self._run_batch_sequential(
                    [recording],
                    pipeline_config,
                    None,
                    channel_filter,
                    rs_tolerance=rs_tolerance,
                    base_file_index=orig_idx,
                )
                all_rows[orig_idx] = df_inline.to_dict("records") if not df_inline.empty else []
            except Exception as exc:  # noqa: BLE001
                log.error("Inline recording failed: %s", exc, exc_info=True)
                all_rows[orig_idx] = [
                    {"file_name": file_name, "error": str(exc), "debug_trace": traceback.format_exc()}
                ]

        if progress_callback:
            msg = "Batch cancelled." if self._cancelled else "Batch analysis complete."
            progress_callback(total_files, total_files, msg)

        flat_rows = [row for rows in all_rows for row in rows]
        df = pd.DataFrame(flat_rows)
        if not df.empty:
            df["batch_timestamp"] = batch_start_time.isoformat()
            df = self._order_columns(df)
        return df

    def run_batch(  # noqa: C901
        self,
        files: List[Union[Path, "Recording"]],
        pipeline_config: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        channel_filter: Optional[List[str]] = None,
        rs_tolerance: float = 0.20,
        cross_file_average: bool = False,
        parallelize_sweeps: Optional[bool] = None,
    ) -> pd.DataFrame:
        """
        Run analysis on a list of files/recordings using a flexible pipeline configuration.

        When :attr:`max_workers` > 1 **and** *files* contains at least two items, the
        file-level loop is distributed across worker processes via
        :class:`~concurrent.futures.ProcessPoolExecutor`.  When *parallelize_sweeps*
        (or :attr:`parallelize_sweeps`) is ``True`` and *files* has fewer items than
        :attr:`max_workers` (including single-recording multi-sweep runs or in-memory
        :class:`~synaptipy.core.data_model.Recording` objects), per-trial analyses are
        distributed across a shared worker pool in memory-bounded sweep chunks.
        The GUI thread is never blocked in either mode - callers should wrap this in a
        :class:`~synaptipy.application.gui.analysis_worker.BatchWorker` QThread.

        Args:
            files: List of file paths OR Recording objects to process.
            pipeline_config: List of task dictionaries.
            progress_callback: Optional callback (current, total, status_msg).
            channel_filter: Optional list of channel names/IDs to process.
            rs_tolerance: Maximum fractional increase in series resistance compared
                to the first valid Rs measurement before a sweep is flagged with
                ``rs_qc_warning``.  Default 0.20 (20 %).  Set to ``float('inf')``
                to disable the check.
            cross_file_average: When ``True``, compute protocol-aware cross-file
                averages before executing analysis tasks.
            parallelize_sweeps: Optional per-call override for :attr:`parallelize_sweeps`.

        Returns:
            pandas DataFrame containing aggregated results with metadata.
        """
        self._cancelled = False
        total_files = len(files)

        # Validate pipeline config
        if not pipeline_config:
            log.warning("Empty pipeline_config provided. No analyses will be run.")
            return pd.DataFrame()

        # Exclude standalone reference/blocker partner files from duplicate primary execution
        from synaptipy.core.analysis.preprocessing import find_standalone_reference_partners

        self._batch_candidate_files = [Path(f) for f in files if isinstance(f, (str, Path))]
        partner_set = find_standalone_reference_partners(files, pipeline_config)
        if partner_set:
            filtered_files = [
                item
                for item in files
                if not (isinstance(item, (str, Path)) and Path(item).exists() and Path(item).resolve() in partner_set)
            ]
            if filtered_files:
                log.info(
                    "BatchAnalysisEngine: skipping %d standalone reference partner file(s).",
                    len(files) - len(filtered_files),
                )
                files = filtered_files
                total_files = len(files)

        # Route to cross-file average mode when requested
        if cross_file_average:
            log.info("BatchAnalysisEngine: cross-file average mode enabled (%d files).", total_files)
            return _postprocess_batch_dataframe(
                self._run_cross_file_average(files, pipeline_config, progress_callback, channel_filter)
            )

        use_sweep_parallel = self.parallelize_sweeps if parallelize_sweeps is None else bool(parallelize_sweeps)
        all_paths = bool(files) and all(isinstance(item, (str, Path)) for item in files)
        effective_workers = self._effective_worker_count(files)

        if use_sweep_parallel and self.max_workers > 1 and (not all_paths or total_files < self.max_workers):
            return _postprocess_batch_dataframe(
                self._run_with_sweep_pool(
                    files,
                    pipeline_config,
                    progress_callback,
                    channel_filter,
                    rs_tolerance=rs_tolerance,
                )
            )

        # Route to file-level parallel executor when CPU and RAM limits allow it.
        if effective_workers > 1 and total_files > 1:
            log.info(
                "BatchAnalysisEngine: starting parallel batch (%d workers, %d files).", effective_workers, total_files
            )
            return _postprocess_batch_dataframe(
                self._run_batch_parallel(
                    files,
                    pipeline_config,
                    progress_callback,
                    channel_filter,
                    worker_count=effective_workers,
                    rs_tolerance=rs_tolerance,
                )
            )

        return _postprocess_batch_dataframe(
            self._run_batch_sequential(files, pipeline_config, progress_callback, channel_filter, rs_tolerance)
        )

    def _run_with_sweep_pool(
        self,
        files: List[Union[Path, "Recording"]],
        pipeline_config: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str], None]],
        channel_filter: Optional[List[str]],
        rs_tolerance: float = 0.20,
    ) -> pd.DataFrame:
        """Execute sequential file traversal backed by a reusable sweep-chunk worker pool."""
        ctx = multiprocessing.get_context("spawn")
        executor = ProcessPoolExecutor(max_workers=self.max_workers, mp_context=ctx)
        self._sweep_executor = executor
        self._active_parallelize_sweeps = True
        try:
            log.info(
                "BatchAnalysisEngine: starting sweep-parallel batch (up to %d workers, %d recording(s)).",
                self.max_workers,
                len(files),
            )
            return self._run_batch_sequential(
                files,
                pipeline_config,
                progress_callback,
                channel_filter,
                rs_tolerance=rs_tolerance,
            )
        finally:
            self._active_parallelize_sweeps = False
            self._sweep_executor = None
            executor.shutdown(wait=True, cancel_futures=self._cancelled)

    def _run_cross_file_average(  # noqa: C901
        self,
        files: List[Union[Path, "Recording"]],
        pipeline_config: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str], None]],
        channel_filter: Optional[List[str]],
    ) -> pd.DataFrame:
        """Build protocol-compatible, file-balanced cross-file averages.

        It honours selected-trial scopes, keeps protocol groups separate, and first
        averages technical repeats within each file so a file with many sweeps
        does not dominate the cross-file result.
        """
        return self._run_protocol_aware_cross_file_average(files, pipeline_config, progress_callback, channel_filter)

    @staticmethod
    def _build_cross_file_plans(pipeline_config: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Compile *pipeline_config* into streaming cross-file execution plans and static error slots."""
        plans: List[Dict[str, Any]] = []
        active_preprocessors: List[Tuple[Callable, Dict[str, Any]]] = []
        for task in pipeline_config:
            analysis_name = task.get("analysis")
            analysis_func = AnalysisRegistry.get_function(analysis_name)
            task_meta = AnalysisRegistry.get_metadata(analysis_name)
            scope = task.get("scope") or ("all_trials" if task_meta.get("type") == "preprocessing" else "average")
            params = dict(task.get("params", {}))
            if analysis_func is None:
                plans.append(
                    {
                        "kind": "error",
                        "row": {"analysis": analysis_name, "scope": scope, "error": "Analysis is not registered"},
                    }
                )
                continue
            if _is_pure_method_selector(task_meta):
                plans.append(
                    {
                        "kind": "error",
                        "row": {
                            "analysis": analysis_name,
                            "scope": scope,
                            "error": _method_selector_error(analysis_name, task_meta),
                        },
                    }
                )
                continue
            if task_meta.get("type") == "preprocessing":
                active_preprocessors.append((analysis_func, params))
                continue

            secondary_meta = task_meta.get("requires_secondary_channel")
            secondary_key = (
                str(secondary_meta.get("param_name", "secondary_data")) if isinstance(secondary_meta, dict) else ""
            )
            secondary_selector = task.get("secondary_channel") or params.get("secondary_channel")
            manual_timing_active = _is_manual_stimulus_timing_active(task_meta, params)
            if (
                isinstance(secondary_meta, dict)
                and not bool(secondary_meta.get("optional"))
                and secondary_key not in params
                and not secondary_selector
                and not manual_timing_active
            ):
                plans.append(
                    {
                        "kind": "error",
                        "row": {
                            "analysis": analysis_name,
                            "scope": scope,
                            "error": (
                                "This analysis requires a secondary channel. "
                                "Set secondary_channel to its ID or name."
                            ),
                        },
                    }
                )
                continue

            timing_supplied = manual_timing_active or (
                bool(secondary_key) and bool(secondary_selector or params.get(secondary_key) is not None)
            )
            plans.append(
                {
                    "kind": "task",
                    "analysis_name": analysis_name,
                    "analysis_func": analysis_func,
                    "scope": scope,
                    "params": params,
                    "preprocessors": tuple(active_preprocessors),
                    "secondary_key": secondary_key,
                    "secondary_selector": secondary_selector,
                    "timing_supplied": timing_supplied,
                    "file_errors": [],
                    "groups": {},
                    "excluded": {},
                }
            )
        return plans

    @staticmethod
    def _resolve_cross_file_trial_indices(scope: str, params: Dict[str, Any], num_trials: int) -> List[int]:
        """Resolve trial indices for one channel inside a cross-file average plan."""
        if scope == "specific_trial":
            return [int(params.get("trial_index", 0))]
        if scope in ("selected_trials", "selected_trials_average") and params.get("trial_indices"):
            from synaptipy.shared.utils import parse_trial_selection_string

            return sorted(parse_trial_selection_string(params["trial_indices"], num_trials, strict=True))
        if scope == "first_trial":
            return [0]
        return list(range(num_trials))

    @classmethod
    def _accumulate_recording_into_cross_file_plan(  # noqa: C901
        cls,
        plan: Dict[str, Any],
        file_name: str,
        file_path: str,
        source_key: str,
        recording: Recording,
        channel_filter: Optional[List[str]],
    ) -> None:
        """Extract and immediately collapse one recording's technical repeats into *plan*."""
        analysis_name = plan["analysis_name"]
        scope = plan["scope"]
        params = plan["params"]
        secondary_key = plan["secondary_key"]
        secondary_selector = plan["secondary_selector"]
        sec_channel = (
            _resolve_secondary_channel(recording, secondary_selector)
            if (secondary_selector and secondary_key and secondary_key not in params)
            else None
        )
        file_buckets: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        for channel_key, channel in recording.channels.items():
            if not _channel_matches_filter(channel_key, channel, channel_filter):
                continue
            if sec_channel is not None and channel is sec_channel and not channel_filter:
                continue
            channel_name = getattr(channel, "name", None) or str(channel_key)
            units, scale = canonical_unit_and_scale(getattr(channel, "units", ""))
            if units is None or scale is None:
                continue
            if secondary_selector and secondary_key and secondary_key not in params and sec_channel is None:
                plan["file_errors"].append(
                    {
                        "file_name": file_name,
                        "file_path": file_path,
                        "channel": channel_name,
                        "analysis": analysis_name,
                        "scope": scope,
                        "error": f"Secondary channel '{secondary_selector}' was not found in this recording.",
                    }
                )
                continue
            try:
                indices = cls._resolve_cross_file_trial_indices(scope, params, channel.num_trials)
            except ValueError as exc:
                plan["file_errors"].append(
                    {
                        "file_name": file_name,
                        "file_path": file_path,
                        "channel": channel_name,
                        "analysis": analysis_name,
                        "scope": scope,
                        "error": str(exc),
                    }
                )
                continue

            fs_ch = float(getattr(channel, "sampling_rate", 0.0) or 0.0)
            for trial_index in indices:
                was_unloaded = bool(
                    getattr(channel, "loader", None) is not None
                    and (trial_index >= len(channel.data_trials) or channel.data_trials[trial_index] is None)
                )
                sec_was_unloaded = bool(
                    sec_channel is not None
                    and getattr(sec_channel, "loader", None) is not None
                    and (trial_index >= len(sec_channel.data_trials) or sec_channel.data_trials[trial_index] is None)
                )
                data = channel.get_data(trial_index)
                time = channel.get_relative_time_vector(trial_index)
                try:
                    if data is None or time is None:
                        continue
                    sec_raw_data = sec_channel.get_data(trial_index) if sec_channel is not None else None
                    sec_raw_time = (
                        sec_channel.get_relative_time_vector(trial_index) if sec_channel is not None else None
                    )
                    if sec_channel is not None and (sec_raw_data is None or sec_raw_time is None):
                        continue
                    duration = float(time[-1]) if len(time) else None
                    for protocol in resolve_protocols(
                        recording,
                        trial_index,
                        duration,
                        analysis_name,
                        stimulus_timing_supplied=plan["timing_supplied"],
                    ):
                        key = (channel_name, units, protocol.protocol_fingerprint)
                        if protocol.status == "incompatible":
                            plan["excluded"].setdefault(key, []).append(
                                f"{file_name}: trial {trial_index} ({'; '.join(protocol.missing)})"
                            )
                            continue
                        segment_data, segment_time = slice_segment(data, time, protocol)
                        if len(segment_data) == 0:
                            plan["excluded"].setdefault(key, []).append(
                                f"{file_name}: trial {trial_index} has no segment samples"
                            )
                            continue
                        plan["groups"].setdefault(key, [])
                        bucket = file_buckets.setdefault(
                            key,
                            {
                                "file_name": file_name,
                                "file_path": file_path,
                                "traces": [],
                                "times": [],
                                "sec_traces": [],
                                "sec_times": [],
                                "sec_name": getattr(sec_channel, "name", None) if sec_channel else None,
                                "protocol": protocol,
                            },
                        )
                        scaled_seg = np.asarray(segment_data, dtype=float) * scale
                        seg_t = np.asarray(segment_time, dtype=float)
                        for prep_fn, prep_params in plan["preprocessors"]:
                            scaled_seg = np.asarray(prep_fn(scaled_seg, seg_t, fs_ch, **prep_params), dtype=float)
                        bucket["traces"].append(scaled_seg)
                        bucket["times"].append(seg_t)
                        if sec_channel is not None and sec_raw_data is not None and sec_raw_time is not None:
                            sec_seg_d, sec_seg_t = slice_segment(sec_raw_data, sec_raw_time, protocol)
                            if len(sec_seg_d) > 0:
                                bucket["sec_traces"].append(np.asarray(sec_seg_d, dtype=float))
                                bucket["sec_times"].append(np.asarray(sec_seg_t, dtype=float))
                finally:
                    if was_unloaded:
                        if hasattr(channel, "evict_loaded_trial"):
                            channel.evict_loaded_trial(trial_index)
                        elif trial_index < len(channel.data_trials):
                            channel.data_trials[trial_index] = None
                    if sec_was_unloaded and sec_channel is not None:
                        if hasattr(sec_channel, "evict_loaded_trial"):
                            sec_channel.evict_loaded_trial(trial_index)
                        elif trial_index < len(sec_channel.data_trials):
                            sec_channel.data_trials[trial_index] = None

        for key, bucket in file_buckets.items():
            avg_t, avg_tr = average_time_aligned_trials(bucket["traces"], bucket["times"])
            if avg_t is None or avg_tr is None:
                continue
            sec_t, sec_tr = (None, None)
            if bucket["sec_traces"]:
                sec_t, sec_tr = average_time_aligned_trials(bucket["sec_traces"], bucket["sec_times"])
            plan["groups"][key].append(
                {
                    "source_key": source_key,
                    "file_name": bucket["file_name"],
                    "file_path": bucket["file_path"],
                    "time": avg_t,
                    "trace": avg_tr,
                    "n_segments": len(bucket["traces"]),
                    "sec_time": sec_t,
                    "sec_trace": sec_tr,
                    "sec_name": bucket["sec_name"],
                    "protocol": bucket["protocol"],
                }
            )

    @staticmethod
    def _resolve_master_secondary_trace(
        master_time: np.ndarray,
        master_trace: np.ndarray,
        per_file_sec_traces: List[np.ndarray],
        per_file_sec_times: List[np.ndarray],
    ) -> Optional[np.ndarray]:
        """Average per-file secondary traces and align onto *master_time* if needed."""
        if not per_file_sec_traces:
            return None
        sec_master_t, sec_master_tr = average_time_aligned_trials(per_file_sec_traces, per_file_sec_times)
        if sec_master_tr is None or sec_master_t is None:
            return None
        if sec_master_tr.shape == master_trace.shape:
            return sec_master_tr
        if sec_master_t.size >= 2:
            return np.interp(master_time, sec_master_t, sec_master_tr)
        return None

    @staticmethod
    def _collect_compatible_cross_file_entries(
        group_key: Tuple[str, str, str],
        entries: List[Dict[str, Any]],
        excluded: Dict[Tuple[str, str, str], List[str]],
    ) -> Tuple[
        List[np.ndarray],
        List[np.ndarray],
        List[np.ndarray],
        List[np.ndarray],
        Optional[str],
        Optional[ResolvedProtocol],
        List[Dict[str, Any]],
    ]:
        """Filter *entries* to compatible timebases and collect primary/secondary file averages."""
        per_file_traces: List[np.ndarray] = []
        per_file_times: List[np.ndarray] = []
        per_file_sec_traces: List[np.ndarray] = []
        per_file_sec_times: List[np.ndarray] = []
        sec_display_name: Optional[str] = None
        used_protocol: Optional[ResolvedProtocol] = None
        contributor_rows: List[Dict[str, Any]] = []
        for entry in entries:
            if per_file_times and not time_bases_compatible(per_file_times[0], entry["time"]):
                excluded.setdefault(group_key, []).append(f"{entry['file_name']}: incompatible segment time base")
                continue
            per_file_times.append(entry["time"])
            per_file_traces.append(entry["trace"])
            if entry["sec_time"] is not None and entry["sec_trace"] is not None:
                per_file_sec_times.append(entry["sec_time"])
                per_file_sec_traces.append(entry["sec_trace"])
                sec_display_name = sec_display_name or entry["sec_name"]
            used_protocol = entry["protocol"]
            contributor_rows.append(
                {
                    "file_name": entry["file_name"],
                    "file_path": entry["file_path"],
                    "n_segments": entry["n_segments"],
                }
            )
        return (
            per_file_traces,
            per_file_times,
            per_file_sec_traces,
            per_file_sec_times,
            sec_display_name,
            used_protocol,
            contributor_rows,
        )

    def _finalize_cross_file_plan(self, plan: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Execute cross-file master averaging for one compiled task plan."""
        out_rows: List[Dict[str, Any]] = list(plan["file_errors"])
        analysis_name = plan["analysis_name"]
        analysis_func = plan["analysis_func"]
        scope = plan["scope"]
        params = plan["params"]
        secondary_key = plan["secondary_key"]
        secondary_selector = plan["secondary_selector"]
        excluded = plan["excluded"]

        for group_key, entries in plan["groups"].items():
            if not entries:
                continue
            channel_name, units, _ = group_key
            (
                per_file_traces,
                per_file_times,
                per_file_sec_traces,
                per_file_sec_times,
                sec_display_name,
                used_protocol,
                contributor_rows,
            ) = self._collect_compatible_cross_file_entries(group_key, entries, excluded)

            master_time, master_trace = average_time_aligned_trials(per_file_traces, per_file_times)
            if master_time is None or master_trace is None or used_protocol is None:
                continue
            master_secondary_trace = self._resolve_master_secondary_trace(
                master_time, master_trace, per_file_sec_traces, per_file_sec_times
            )
            sampling_rate = sampling_rate_from_timebase(master_time)
            clean_params = {
                k: v for k, v in params.items() if k not in {"trial_index", "trial_indices", "secondary_channel"}
            }
            if secondary_key and master_secondary_trace is not None and secondary_key not in clean_params:
                clean_params[secondary_key] = master_secondary_trace
            _inject_channel_units_param(analysis_func, analysis_name, clean_params, units)
            _inject_batch_overlay_skip(analysis_func, clean_params)
            meta = {
                "file_name": "CROSS_FILE_MASTER_AVERAGE",
                "file_path": f"CROSS_FILE_PROTOCOL_AVERAGE ({len(per_file_traces)} files)",
                "channel": channel_name,
                "channel_units": units,
                "analysis": analysis_name,
                "scope": scope,
                "sampling_rate": sampling_rate,
                "trial_count": sum(row["n_segments"] for row in contributor_rows),
                "contributing_file_count": len(per_file_traces),
                "cross_file_weighting": "equal file weight",
                "cross_file_contributors": contributor_rows,
                "cross_file_exclusions": excluded.get(group_key, []),
                **used_protocol.as_result_metadata(),
            }
            if master_secondary_trace is not None:
                meta["secondary_channel"] = sec_display_name or str(secondary_selector or secondary_key)
            try:
                analysis_result = AnalysisRegistry.execute(
                    analysis_name, master_trace, master_time, sampling_rate, **clean_params
                )
                result = analysis_result.export_row(**meta)
                self._sanitise_result_for_export(result)
                out_rows.append(result)
            except Exception as exc:  # noqa: BLE001
                out_rows.append({**meta, "error": str(exc), "debug_trace": traceback.format_exc()})
        return out_rows

    def _open_cross_file_item(
        self,
        index: int,
        total_files: int,
        item: Union[Path, "Recording"],
        read_whitelist: Optional[List[str]],
        progress_callback: Optional[Callable[[int, int, str], None]],
    ) -> Tuple[Optional[Recording], bool, str, str, str]:
        """Open or unwrap one cross-file item, returning ``(rec, from_disk, file_name, file_path, source_key)``."""
        if isinstance(item, (str, Path)):
            path = Path(item)
            if progress_callback:
                progress_callback(index, total_files, f"Loading {path.name}...")
            rec = _read_recording_with_lazy_guard(self.neo_adapter, path, channel_whitelist=read_whitelist)
            return rec, True, path.name, str(path), f"{path}::{index}"
        source = getattr(item, "source_file", None)
        file_name = source.name if source else f"InMemory_{index}"
        file_path = str(source or file_name)
        return item, False, file_name, file_path, f"{source or file_name}::{index}"

    @staticmethod
    def _close_cross_file_recording(recording: Optional[Recording]) -> None:
        """Close a disk-backed recording without raising."""
        if recording is not None and hasattr(recording, "close"):
            try:
                recording.close()
            except Exception as close_exc:  # noqa: BLE001
                log.debug("Error closing cross-file recording: %s", close_exc)

    def _stream_single_cross_file_item(
        self,
        index: int,
        total_files: int,
        item: Union[Path, "Recording"],
        active_task_plans: List[Dict[str, Any]],
        read_whitelist: Optional[List[str]],
        channel_filter: Optional[List[str]],
        progress_callback: Optional[Callable[[int, int, str], None]],
    ) -> None:
        """Open one cross-file item, accumulate into active plans, and close disk handles immediately."""
        disk_rec: Optional[Recording] = None
        try:
            rec, from_disk, f_name, f_path, s_key = self._open_cross_file_item(
                index, total_files, item, read_whitelist, progress_callback
            )
            if rec is None:
                return
            if from_disk:
                disk_rec = rec
            for plan in active_task_plans:
                if not self._cancelled:
                    self._accumulate_recording_into_cross_file_plan(plan, f_name, f_path, s_key, rec, channel_filter)
        except Exception as exc:  # noqa: BLE001
            log.warning("Cross-file planner could not load %r: %s", item, exc)
        finally:
            self._close_cross_file_recording(disk_rec)

    def _run_protocol_aware_cross_file_average(
        self,
        files: List[Union[Path, "Recording"]],
        pipeline_config: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str], None]],
        channel_filter: Optional[List[str]],
    ) -> pd.DataFrame:
        """Plan, stream one file at a time into per-file averages, and execute one master average per protocol group."""
        batch_start_time = datetime.now()
        total_files = len(files)
        read_whitelist = _build_read_whitelist(channel_filter, pipeline_config)
        plans = self._build_cross_file_plans(pipeline_config)
        active_task_plans = [p for p in plans if p["kind"] == "task"]

        for index, item in enumerate(files):
            if self._cancelled:
                break
            self._stream_single_cross_file_item(
                index, total_files, item, active_task_plans, read_whitelist, channel_filter, progress_callback
            )

        results = [
            row
            for plan in plans
            if not self._cancelled
            for row in ([plan["row"]] if plan["kind"] == "error" else self._finalize_cross_file_plan(plan))
        ]
        if progress_callback:
            progress_callback(total_files, total_files, "Cross-file average complete.")
        df = pd.DataFrame(results)
        if not df.empty:
            df["batch_timestamp"] = batch_start_time.isoformat()
            df = self._order_columns(df)
        return df

    def _run_batch_sequential(  # noqa: C901
        self,
        files: List[Union[Path, "Recording"]],
        pipeline_config: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str], None]],
        channel_filter: Optional[List[str]],
        rs_tolerance: float = 0.20,
        base_file_index: int = 0,
    ) -> pd.DataFrame:
        """Sequential (single-process) file traversal, optionally fanning sweeps across a pool."""
        results_list = []
        total_files = len(files)

        # Add batch metadata
        batch_start_time = datetime.now()
        read_whitelist = _build_read_whitelist(channel_filter, pipeline_config)

        for i, item in enumerate(files):
            orig_file_idx = base_file_index + i
            # Check for cancellation
            if self._cancelled:
                log.debug("Batch analysis cancelled by user.")
                if progress_callback:
                    progress_callback(i, total_files, "Cancelled")
                break

            _seed_trial_rng(self.random_seed, orig_file_idx, 0)

            file_name = "Unknown"
            file_path_str = "InMemory"
            file_path = None  # Initialize file_path
            recording = None
            loaded_from_disk = False

            try:
                # Determine if item is Path or Recording
                if isinstance(item, (str, Path)):
                    file_path = Path(item)
                    file_name = file_path.name
                    file_path_str = str(file_path)

                    if progress_callback:
                        progress_callback(i, total_files, f"Processing {file_name}...")

                    import time

                    t0_io = time.perf_counter()
                    # Load recording from disk with whitelist and hardware-aware lazy threshold
                    recording = _read_recording_with_lazy_guard(
                        self.neo_adapter, file_path, channel_whitelist=read_whitelist
                    )
                    file_io_time = time.perf_counter() - t0_io
                    if not recording:
                        log.warning(f"Failed to load {file_path}")
                        results_list.append(
                            {"file_name": file_name, "file_path": file_path_str, "error": "Failed to load recording"}
                        )
                        continue
                    loaded_from_disk = True

                else:
                    # Assume it is a Recording object
                    recording = item
                    if hasattr(recording, "source_file") and recording.source_file:
                        file_path = recording.source_file
                        file_name = recording.source_file.name
                        file_path_str = str(recording.source_file)
                    else:
                        # Fallback for purely in-memory recordings
                        file_path = Path(f"InMemory_Recording_{i}")
                        file_name = file_path.name
                        file_path_str = str(file_path)

                    if progress_callback:
                        progress_callback(i, total_files, f"Processing {file_name}...")
                    file_io_time = 0.0

                # Filter channels if specified; when unfiltered, skip auxiliary channels configured as secondary_channel
                channels_to_process = list(recording.channels.items())
                if channel_filter:
                    log.debug(f"Applying channel filter: {channel_filter}")
                    channels_to_process = [
                        (name, ch)
                        for name, ch in recording.channels.items()
                        if _channel_matches_filter(name, ch, channel_filter)
                    ]
                    if not channels_to_process:
                        log.warning(f"Channel filter {channel_filter} matched no channels in {file_name}.")
                elif len(recording.channels) > 1:
                    sec_objs = set()
                    for t_cfg in pipeline_config:
                        if not isinstance(t_cfg, dict):
                            continue
                        sec_sel = t_cfg.get("secondary_channel") or (t_cfg.get("params") or {}).get("secondary_channel")
                        if sec_sel:
                            resolved_sec = _resolve_secondary_channel(recording, sec_sel)
                            if resolved_sec is not None:
                                sec_objs.add(resolved_sec)
                    if sec_objs and len(sec_objs) < len(channels_to_process):
                        channels_to_process = [(name, ch) for name, ch in channels_to_process if ch not in sec_objs]

                log.debug(f"Processing {len(channels_to_process)} channels: {[n for n, c in channels_to_process]}")

                # Extract recording-level metadata once per file
                rec_meta = self._recording_metadata(recording)

                import time

                t0_compute = time.perf_counter()

                # Iterate through channels
                for channel_key, channel in channels_to_process:
                    # Check for cancellation
                    if self._cancelled:
                        break

                    # Prefer the native channel name from the acquisition file header.
                    # Fall back to the channel key (ID) only when no name is available.
                    native_channel_name = getattr(channel, "name", None)
                    channel_name = native_channel_name if native_channel_name else channel_key

                    # Per-channel metadata available to every result row
                    ch_meta = {
                        "channel_units": getattr(channel, "units", "unknown"),
                        "trial_count": getattr(channel, "num_trials", 0),
                    }
                    ch_meta.update(rec_meta)

                    # Data Buffer for the pipeline (stores (data, time) tuples or lists)
                    pipeline_context = {
                        "scope": None,  # Current scope of data in context
                        "data": None,  # The data (array or list)
                        "time": None,  # The time (array or list)
                    }

                    # Series-resistance stability tracker: reset for each new channel.
                    # rs_reference_mohm stores the Rs from the first valid sweep so
                    # all subsequent sweeps can be checked for drift.
                    rs_reference_mohm: Optional[float] = None

                    # Process each task in the pipeline
                    for task in pipeline_config:
                        if self._cancelled:
                            break

                        try:
                            # Pass the context to allow tasks to use/modify it
                            task_results, updated_context = self._process_task(
                                task=task,
                                recording=recording,
                                channel=channel,
                                channel_name=channel_name,
                                file_path=file_path,
                                context=pipeline_context,
                                file_idx=orig_file_idx,
                            )

                            # Update context if the task modified it (e.g. preprocessing)
                            if updated_context:
                                pipeline_context = updated_context

                            # Enrich each result row with channel/recording metadata
                            for res in task_results:
                                for mk, mv in ch_meta.items():
                                    res.setdefault(mk, mv)
                                # Sanitise for export (arrays → summaries, aliases)
                                self._sanitise_result_for_export(res)

                            # --- Series-Resistance Stability QC ---
                            # Track rs_mohm across trials.  If Rs increases by more
                            # than rs_tolerance relative to Sweep 1, flag the row with
                            # a warning so analysts can exclude unstable patches.
                            for res in task_results:
                                rs_val = (
                                    res.get("rs_mohm")
                                    if res.get("rs_mohm") is not None
                                    else (
                                        res.get("series_resistance_mohm")
                                        if res.get("series_resistance_mohm") is not None
                                        else res.get("rs_cc_mohm")
                                    )
                                )
                                if rs_val is None:
                                    continue
                                try:
                                    rs_float = float(rs_val)
                                except (TypeError, ValueError):
                                    continue
                                if rs_float != rs_float:  # NaN guard
                                    continue
                                if rs_reference_mohm is None:
                                    rs_reference_mohm = rs_float
                                    log.debug(
                                        "Rs reference %.2f MOhm set for %s / %s.",
                                        rs_float,
                                        file_name,
                                        channel_name,
                                    )
                                elif rs_float > rs_reference_mohm * (1.0 + rs_tolerance):
                                    delta_pct = (rs_float - rs_reference_mohm) / rs_reference_mohm * 100.0
                                    log.warning(
                                        "Series resistance destabilized: Rs=%.2f MOhm "
                                        "(ref=%.2f MOhm, +%.1f%%) in %s / %s trial %s "
                                        "(tolerance=%.0f%%).",
                                        rs_float,
                                        rs_reference_mohm,
                                        delta_pct,
                                        file_name,
                                        channel_name,
                                        res.get("trial_index", "?"),
                                        rs_tolerance * 100.0,
                                    )
                                    res["rs_qc_warning"] = (
                                        f"Series resistance destabilized: "
                                        f"Rs={rs_float:.1f} MOhm (ref={rs_reference_mohm:.1f} "
                                        f"MOhm, +{delta_pct:.1f}%)"
                                    )

                            # Extend results list with all results from this task
                            results_list.extend(task_results)
                        except Exception as e:  # noqa: BLE001 - broad catch intentional for fault-tolerance
                            log.error(
                                f"Error processing task {task.get('analysis', 'unknown')} on "
                                f"{file_path.name}/{channel_name}: {e}",
                                exc_info=True,
                            )
                            # Add error row - include full metadata for filtering
                            error_row = {
                                "file_name": file_path.name,
                                "file_path": str(file_path),
                                "channel": channel_name,
                                "analysis": task.get("analysis", "unknown"),
                                "scope": task.get("scope", "unknown"),
                                "sampling_rate": getattr(channel, "sampling_rate", None),
                                "error": str(e),
                                "debug_trace": traceback.format_exc(),
                            }
                            error_row.update(ch_meta)
                            results_list.append(error_row)
                            continue

                    # Explicitly release the per-channel data buffer so NumPy arrays
                    # held in pipeline_context (which can be 10–200 MB for a long ABF)
                    # are freed before processing the next channel in this file.
                    pipeline_context = {"scope": None, "data": None, "time": None}

                file_compute_time = time.perf_counter() - t0_compute

                # Append the IO and compute times to all rows generated for this file
                for row in results_list:
                    if row.get("file_path") == file_path_str:
                        row["io_time_s"] = file_io_time
                        row["compute_time_s"] = file_compute_time

            except Exception as e:  # noqa: BLE001 - broad catch intentional; Domino Defense
                # A single corrupted or unreadable file must never abort the entire batch run.
                # Log the full traceback to batch_errors.log and continue to the next file.
                log.error(f"Error processing batch file {file_path}: {e}", exc_info=True)
                self._append_batch_error_log(file_name, file_path_str, e)
                results_list.append(
                    {
                        "file_name": file_name,
                        "file_path": file_path_str,
                        "error": str(e),
                        "debug_trace": traceback.format_exc(),
                    }
                )
                continue
            finally:
                if loaded_from_disk and recording is not None and hasattr(recording, "close"):
                    try:
                        recording.close()
                    except Exception as close_exc:  # noqa: BLE001
                        log.debug("Error closing recording %s: %s", file_name, close_exc)
                # Release the Recording object and collected data immediately after
                # each file to prevent cumulative PySide6 / NumPy OOM in headless batch
                # runs.  gc.collect() ensures cyclic references are broken even when
                # GC is otherwise disabled for test-mode offscreen stability.
                recording = None  # noqa: F841  # drop reference

                # Aggressive memory management: collect garbage every 10 files and after each file
                # if the results list is large (>500 rows), to prevent OOM on 8GB systems.
                if (i + 1) % 10 == 0 or len(results_list) > 500:
                    gc.collect()
                    log.debug("gc.collect() called after processing item %d (results: %d rows).", i, len(results_list))

        if progress_callback:
            if self._cancelled:
                progress_callback(i, total_files, "Batch analysis cancelled.")
            else:
                progress_callback(total_files, total_files, "Batch analysis complete.")

        # Create DataFrame and add batch metadata
        df = pd.DataFrame(results_list)
        if not df.empty:
            df["batch_timestamp"] = batch_start_time.isoformat()
            df = self._order_columns(df)

        return df

    def _process_task(  # noqa: C901
        self,
        task: Dict[str, Any],
        channel,
        channel_name: str,
        file_path: Path,
        context: Dict[str, Any],
        recording: Optional[Recording] = None,
        file_idx: int = 0,
    ) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """
        Process a single analysis task on a channel, supporting preprocessing.

        Args:
            task: Task configuration dict
            channel: Channel object
            channel_name: Name/ID
            file_path: Path
            context: Current data context from previous steps

        Returns:
            Tuple: (List of results, Updated context or None)
        """
        analysis_name = task.get("analysis")
        params = dict(task.get("params", {}))

        # Check metadata for type and batch-dispatch flags
        meta = AnalysisRegistry.get_metadata(analysis_name)
        is_preprocessing = meta.get("type") == "preprocessing"
        scope = task.get("scope") or ("all_trials" if is_preprocessing else "first_trial")
        batch_cfg = meta.get("batch_config") if isinstance(meta.get("batch_config"), dict) else {}
        expects_list = bool(meta.get("expects_list", False) or batch_cfg.get("expects_list", False))

        # Get the registered analysis function
        analysis_func = AnalysisRegistry.get_function(analysis_name)
        if analysis_func is None:
            # Provide helpful suggestions using fuzzy string matching
            available_analyses = AnalysisRegistry.list_analysis()
            error_msg = f"Analysis function '{analysis_name}' not registered"

            from difflib import get_close_matches

            suggestions = get_close_matches(str(analysis_name), available_analyses, n=3, cutoff=0.6)

            if suggestions:
                error_msg += f". Did you mean: {', '.join(suggestions)}?"
            else:
                error_msg += f". Available analyses: {', '.join(sorted(available_analyses)[:10])}"
                if len(available_analyses) > 10:
                    error_msg += f" (and {len(available_analyses) - 10} more)"

            log.error(error_msg)
            return [
                {
                    "file_name": file_path.name,
                    "file_path": str(file_path),
                    "channel": channel_name,
                    "analysis": analysis_name,
                    "scope": scope,
                    "error": error_msg,
                }
            ], None

        if _is_pure_method_selector(meta):
            return [
                {
                    "file_name": file_path.name,
                    "file_path": str(file_path),
                    "channel": channel_name,
                    "analysis": analysis_name,
                    "scope": scope,
                    "error": _method_selector_error(analysis_name, meta),
                }
            ], None

        supported_units = tuple(meta.get("supported_channel_units", ()))
        channel_units = str(getattr(channel, "units", ""))
        if supported_units and channel_units not in supported_units:
            return [
                {
                    "file_name": file_path.name,
                    "file_path": str(file_path),
                    "channel": channel_name,
                    "analysis": analysis_name,
                    "scope": scope,
                    "error": (
                        f"{meta.get('label', analysis_name)} requires channel units "
                        f"{', '.join(supported_units)}, not {channel_units or 'unknown units'}."
                    ),
                }
            ], None

        manual_timing_active = _is_manual_stimulus_timing_active(meta, params)
        secondary_config = meta.get("requires_secondary_channel")
        secondary_channel = None
        secondary_param_name = ""
        if isinstance(secondary_config, dict):
            secondary_param_name = str(secondary_config.get("param_name", "secondary_data"))
            secondary_selector = task.get("secondary_channel", params.pop("secondary_channel", None))
            if secondary_param_name not in params:
                if secondary_selector:
                    if recording is None:
                        return [
                            {
                                "file_name": file_path.name,
                                "file_path": str(file_path),
                                "channel": channel_name,
                                "analysis": analysis_name,
                                "scope": scope,
                                "error": (
                                    "This analysis requires a secondary channel. "
                                    "Set secondary_channel to its ID or name."
                                ),
                            }
                        ], None
                    secondary_channel = _resolve_secondary_channel(recording, secondary_selector)
                    if secondary_channel is None:
                        return [
                            {
                                "file_name": file_path.name,
                                "file_path": str(file_path),
                                "channel": channel_name,
                                "analysis": analysis_name,
                                "scope": scope,
                                "error": f"Secondary channel '{secondary_selector}' was not found in this recording.",
                            }
                        ], None
                elif not manual_timing_active and not bool(secondary_config.get("optional")):
                    return [
                        {
                            "file_name": file_path.name,
                            "file_path": str(file_path),
                            "channel": channel_name,
                            "analysis": analysis_name,
                            "scope": scope,
                            "error": (
                                "This analysis requires a secondary channel. "
                                "Set secondary_channel to its ID or name."
                            ),
                        }
                    ], None

        results = []
        sampling_rate = channel.sampling_rate
        protocol_enabled = isinstance(getattr(recording, "protocol_map", None), ProtocolMap)

        # A task that names a secondary channel, passes its payload directly, or
        # activates explicit manual stimulus timing satisfies timing requirements.
        stimulus_timing_supplied = manual_timing_active or (
            bool(secondary_param_name) and (secondary_channel is not None or secondary_param_name in params)
        )

        def protocols_for_trial(trial_idx: int, trial_time: Any) -> List[ResolvedProtocol]:
            """Resolve protocol context without making incomplete maps invisible."""
            if not protocol_enabled:
                return []
            try:
                duration = float(np.asarray(trial_time)[-1]) if trial_time is not None and len(trial_time) else None
                return resolve_protocols(
                    recording,
                    trial_idx,
                    duration,
                    analysis_name,
                    stimulus_timing_supplied=stimulus_timing_supplied,
                )
            except Exception as exc:  # noqa: BLE001 - a bad map must not crash a batch
                log.warning("Could not resolve protocol for %s trial %d: %s", file_path.name, trial_idx, exc)
                return []

        # --- Data Retrieval Strategy ---
        # 1. If context matches requested scope, use it.
        # 2. If context exists but scope differs, try to adapt (e.g. average existing trials).
        # 3. If no context, load from channel.

        data = None
        time = None
        selected_trial_indices: Optional[List[int]] = None
        average_qc_metadata: Dict[str, Any] = {}

        # Check if we can use context
        if context["data"] is not None:
            ctx_scope = context.get("scope")
            ctx_sel = context.get("selected_trial_indices")
            if ctx_scope == scope:
                if scope == "specific_trial":
                    req_idx = int(params.get("trial_index", 0))
                    if context.get("trial_index") == req_idx:
                        data = context["data"]
                        time = context["time"]
                elif scope == "selected_trials":
                    trial_indices_str = params.get("trial_indices", "")
                    if trial_indices_str:
                        from synaptipy.shared.utils import parse_trial_selection_string

                        try:
                            req_sel = sorted(
                                parse_trial_selection_string(trial_indices_str, channel.num_trials, strict=True)
                            )
                        except ValueError as exc:
                            return [
                                {
                                    "file_name": file_path.name,
                                    "file_path": str(file_path),
                                    "channel": channel_name,
                                    "analysis": analysis_name,
                                    "scope": scope,
                                    "error": str(exc),
                                }
                            ], None
                    else:
                        req_sel = list(range(channel.num_trials))
                    if ctx_sel == req_sel:
                        data = context["data"]
                        time = context["time"]
                        selected_trial_indices = list(req_sel)
                    elif isinstance(ctx_sel, list) and set(req_sel).issubset(set(ctx_sel)):
                        pos_map = {orig_i: pos for pos, orig_i in enumerate(ctx_sel)}
                        data = [context["data"][pos_map[idx]] for idx in req_sel]
                        time = [context["time"][pos_map[idx]] for idx in req_sel]
                        selected_trial_indices = list(req_sel)
                else:
                    data = context["data"]
                    time = context["time"]
                    if scope == "selected_trials_average" and isinstance(ctx_sel, list):
                        selected_trial_indices = list(ctx_sel)

            elif ctx_scope == "selected_trials" and scope in ("average", "selected_trials_average"):
                trial_indices_str = params.get("trial_indices", "") if scope == "selected_trials_average" else ""
                can_adapt = not trial_indices_str
                sub_data = context["data"]
                sub_time = context["time"]
                sub_indices = list(ctx_sel) if isinstance(ctx_sel, list) else list(range(len(sub_data)))
                if trial_indices_str and isinstance(ctx_sel, list):
                    from synaptipy.shared.utils import parse_trial_selection_string

                    try:
                        req_sel = sorted(
                            parse_trial_selection_string(trial_indices_str, channel.num_trials, strict=True)
                        )
                        if set(req_sel).issubset(set(ctx_sel)):
                            pos_map = {orig_i: pos for pos, orig_i in enumerate(ctx_sel)}
                            sub_data = [context["data"][pos_map[idx]] for idx in req_sel]
                            sub_time = [context["time"][pos_map[idx]] for idx in req_sel]
                            sub_indices = req_sel
                            can_adapt = True
                    except ValueError as exc:
                        return [
                            {
                                "file_name": file_path.name,
                                "file_path": str(file_path),
                                "channel": channel_name,
                                "analysis": analysis_name,
                                "scope": scope,
                                "error": str(exc),
                            }
                        ], None
                if can_adapt and len(sub_data) > 0:
                    average = compute_time_aligned_average(sub_data, sub_time, sub_indices)
                    if not average.is_empty:
                        data = average.data
                        time = average.time
                        selected_trial_indices = sub_indices
                        average_qc_metadata = summarise_trial_qc(average.decisions)
                        average_qc_metadata["average_alignment_method"] = average.alignment_method

            # Adaptation: If we have 'all_trials' data but need 'average'
            elif context["scope"] == "all_trials" and scope == "average":
                try:
                    if len(context["data"]) > 0:
                        average = compute_time_aligned_average(context["data"], context["time"])
                        if not average.is_empty:
                            data = average.data
                            time = average.time
                            average_qc_metadata = summarise_trial_qc(average.decisions)
                            average_qc_metadata["average_alignment_method"] = average.alignment_method
                        else:
                            log.warning("No eligible trials in context for averaging.")
                    else:
                        log.warning("Context data empty, cannot average.")
                except Exception as e:
                    log.warning(
                        "Could not average trials from context (%s/%s): %s. Reloading from source.",
                        file_path.name,
                        channel_name,
                        e,
                    )

            # Adaptation: If we have 'all_trials' data but need 'selected_trials_average'
            elif context["scope"] == "all_trials" and scope == "selected_trials_average":
                try:
                    # Extract list of indices from task params, or default to all
                    trial_indices_str = params.get("trial_indices", "")
                    if trial_indices_str:
                        from synaptipy.shared.utils import parse_trial_selection_string

                        try:
                            parsed_indices = parse_trial_selection_string(
                                trial_indices_str, len(context["data"]), strict=True
                            )
                            selected_indices = sorted(list(parsed_indices))
                        except ValueError as e:
                            log.error(f"Invalid trial selection string in {file_path.name}/{channel_name}: {e}")
                            return [
                                {
                                    "file_name": file_path.name,
                                    "file_path": str(file_path),
                                    "channel": channel_name,
                                    "analysis": analysis_name,
                                    "scope": scope,
                                    "error": str(e),
                                }
                            ], None
                    else:
                        selected_indices = list(range(len(context["data"])))

                    if selected_indices:
                        selected_trial_indices = selected_indices
                        selected_data = [context["data"][i] for i in selected_indices if i < len(context["data"])]
                        selected_time = [context["time"][i] for i in selected_indices if i < len(context["time"])]
                        average = compute_time_aligned_average(selected_data, selected_time, selected_indices)
                        if not average.is_empty:
                            data = average.data
                            time = average.time
                            average_qc_metadata = summarise_trial_qc(average.decisions)
                            average_qc_metadata["average_alignment_method"] = average.alignment_method
                    else:
                        log.warning("No valid trials selected for averaging from context.")
                except Exception as exc:
                    log.warning(
                        "Could not average selected trials from context (%s/%s): %s. Reloading from source.",
                        file_path.name,
                        channel_name,
                        exc,
                    )

            elif context["scope"] == "all_trials" and scope == "selected_trials":
                trial_indices_str = params.get("trial_indices", "")
                try:
                    if trial_indices_str:
                        from synaptipy.shared.utils import parse_trial_selection_string

                        selected_trial_indices = sorted(
                            parse_trial_selection_string(trial_indices_str, len(context["data"]), strict=True)
                        )
                    else:
                        selected_trial_indices = list(range(len(context["data"])))
                    data = [context["data"][index] for index in selected_trial_indices]
                    time = [context["time"][index] for index in selected_trial_indices]
                except ValueError as exc:
                    return [
                        {
                            "file_name": file_path.name,
                            "file_path": str(file_path),
                            "channel": channel_name,
                            "analysis": analysis_name,
                            "scope": scope,
                            "error": str(exc),
                        }
                    ], None
                except (IndexError, KeyError, TypeError) as exc:
                    log.warning(
                        "Could not select trials from context (%s/%s): %s. Reloading from source.",
                        file_path.name,
                        channel_name,
                        exc,
                    )

            elif context["scope"] == "all_trials" and scope == "channel_set":
                data = context["data"]
                time = context["time"]

            elif context["scope"] == "all_trials" and scope == "first_trial":
                if len(context["data"]) > 0:
                    data = context["data"][0]
                    time = context["time"][0]

            elif context["scope"] == "all_trials" and scope == "specific_trial":
                t_idx = int(params.get("trial_index", 0))
                if 0 <= t_idx < len(context["data"]):
                    data = context["data"][t_idx]
                    time = context["time"][t_idx]

        unloaded_lazy_trials: List[int] = []
        is_lazy_ch = getattr(channel, "loader", None) is not None

        # If data is still None, load from channel
        if data is None:
            # Validate scope against available data
            if scope in ("all_trials", "selected_trials", "channel_set") and channel.num_trials == 0:
                log.error(
                    f"Scope '{scope}' requires trials, but channel {channel_name} in "
                    f"{file_path.name} has no trials loaded."
                )
                return [
                    {
                        "file_name": file_path.name,
                        "file_path": str(file_path),
                        "channel": channel_name,
                        "analysis": analysis_name,
                        "scope": scope,
                        "error": f"Scope '{scope}' requires trials but channel has no trials",
                    }
                ], None

            if scope == "average":
                if isinstance(channel, Channel):
                    average = channel.get_time_aligned_average()
                    data = average.data
                    time = average.time
                    average_qc_metadata = summarise_trial_qc(average.decisions)
                    average_qc_metadata["average_alignment_method"] = average.alignment_method
                else:
                    data = channel.get_averaged_data()
                    time = channel.get_relative_averaged_time_vector()
            elif scope == "all_trials":
                data = []
                time = []
                for i in range(channel.num_trials):
                    if (
                        is_lazy_ch
                        and not is_preprocessing
                        and (i >= len(channel.data_trials) or channel.data_trials[i] is None)
                    ):
                        unloaded_lazy_trials.append(i)
                    d = channel.get_data(i)
                    t = channel.get_relative_time_vector(i)
                    if d is not None:
                        data.append(np.array(d, copy=True) if i in unloaded_lazy_trials else d)
                        time.append(t)
                    if i in unloaded_lazy_trials and hasattr(channel, "evict_loaded_trial"):
                        channel.evict_loaded_trial(i)

            elif scope == "selected_trials":
                data = []
                time = []
                trial_indices_str = params.get("trial_indices", "")
                if trial_indices_str:
                    from synaptipy.shared.utils import parse_trial_selection_string

                    try:
                        parsed_indices = parse_trial_selection_string(
                            trial_indices_str, channel.num_trials, strict=True
                        )
                        selected_indices = sorted(list(parsed_indices))
                    except ValueError as e:
                        log.error(f"Invalid trial selection string in {file_path.name}/{channel_name}: {e}")
                        return [
                            {
                                "file_name": file_path.name,
                                "file_path": str(file_path),
                                "channel": channel_name,
                                "analysis": analysis_name,
                                "scope": scope,
                                "error": str(e),
                            }
                        ], None
                else:
                    selected_indices = list(range(channel.num_trials))

                for i in selected_indices:
                    was_unloaded_i = (
                        is_lazy_ch
                        and not is_preprocessing
                        and (i >= len(channel.data_trials) or channel.data_trials[i] is None)
                    )
                    d = channel.get_data(i)
                    t = channel.get_relative_time_vector(i)
                    if d is not None:
                        data.append(np.array(d, copy=True) if was_unloaded_i else d)
                        time.append(t)
                    if was_unloaded_i and hasattr(channel, "evict_loaded_trial"):
                        channel.evict_loaded_trial(i)
                selected_trial_indices = selected_indices

            elif scope == "selected_trials_average":
                trial_indices_str = params.get("trial_indices", "")
                if trial_indices_str:
                    from synaptipy.shared.utils import parse_trial_selection_string

                    try:
                        parsed_indices = parse_trial_selection_string(
                            trial_indices_str, channel.num_trials, strict=True
                        )
                        selected_indices = sorted(list(parsed_indices))
                    except ValueError as e:
                        log.error(f"Invalid trial selection string in {file_path.name}/{channel_name}: {e}")
                        return [
                            {
                                "file_name": file_path.name,
                                "file_path": str(file_path),
                                "channel": channel_name,
                                "analysis": analysis_name,
                                "scope": scope,
                                "error": str(e),
                            }
                        ], None
                else:
                    selected_indices = None

                if isinstance(channel, Channel):
                    average = channel.get_time_aligned_average(selected_indices)
                    data = average.data
                    time = average.time
                    average_qc_metadata = summarise_trial_qc(average.decisions)
                    average_qc_metadata["average_alignment_method"] = average.alignment_method
                else:
                    data = channel.get_averaged_data(trial_indices=selected_indices)
                    time = channel.get_relative_averaged_time_vector(trial_indices=selected_indices)
                selected_trial_indices = (
                    selected_indices if selected_indices is not None else list(range(channel.num_trials))
                )

            elif scope == "first_trial":
                data = channel.get_data(0)
                time = channel.get_relative_time_vector(0)

            elif scope == "specific_trial":
                idx = int(params.get("trial_index", 0))
                data = channel.get_data(idx)
                time = channel.get_relative_time_vector(idx)

            elif scope == "channel_set":
                # channel_set usually implies list of all trials
                data = []
                time = []
                for i in range(channel.num_trials):
                    d = channel.get_data(i)
                    t = channel.get_relative_time_vector(i)
                    if d is not None:
                        data.append(d)
                        time.append(t)

        # Validation
        if data is None or (isinstance(data, list) and len(data) == 0):
            return [
                {
                    "file_name": file_path.name,
                    "file_path": str(file_path),
                    "channel": channel_name,
                    "analysis": analysis_name,
                    "error": "No data available",
                }
            ], None

        # Averages and list-based analyses cannot be scientifically interpreted
        # when they combine explicit, incompatible protocol assignments.
        # Recordings without a protocol map remain ``needs_review``.
        if protocol_enabled and (
            scope in ("average", "selected_trials_average", "channel_set")
            or (expects_list and scope in ("all_trials", "selected_trials"))
        ):
            if scope in ("selected_trials", "selected_trials_average") and selected_trial_indices is not None:
                selected_for_check = selected_trial_indices
            elif scope in ("selected_trials", "selected_trials_average") and params.get("trial_indices"):
                from synaptipy.shared.utils import parse_trial_selection_string

                selected_for_check = sorted(
                    parse_trial_selection_string(params["trial_indices"], channel.num_trials, strict=True)
                )
            else:
                selected_for_check = list(range(channel.num_trials))
            contexts = []
            for index in selected_for_check:
                trial_time = channel.get_relative_time_vector(index)
                contexts.extend(protocols_for_trial(index, trial_time))
            incompatible = [ctx for ctx in contexts if ctx.status == "incompatible"]
            fingerprints = {ctx.protocol_fingerprint for ctx in contexts if ctx.status != "incompatible"}
            if incompatible:
                return [
                    {
                        "file_name": file_path.name,
                        "file_path": str(file_path),
                        "channel": channel_name,
                        "analysis": analysis_name,
                        "scope": scope,
                        "error": "Selected data contain protocol segments incompatible with this analysis.",
                        "protocol_status": "incompatible",
                    }
                ], None
            if len(fingerprints) > 1:
                return [
                    {
                        "file_name": file_path.name,
                        "file_path": str(file_path),
                        "channel": channel_name,
                        "analysis": analysis_name,
                        "scope": scope,
                        "error": "Cannot combine explicit mixed-protocol segments; select one protocol group.",
                        "protocol_status": "mixed_protocol",
                    }
                ], None

        # --- expects_list enforcement ---
        # Controls how multi-trial data is dispatched to the analysis function
        # when scope="all_trials":
        #   expects_list=False (default): iterate - call once per trial (existing behaviour)
        #   expects_list=True: pass the complete list in a single call (like channel_set)
        # No data transformation is applied here; the flag is used by the
        # execution dispatcher below.

        # --- Execution ---

        if is_preprocessing:
            # Preprocessing: Modify data and return new context
            # Store original context to restore on failure (prevents contamination)
            original_context = context.copy() if context else None

            try:
                run_params = dict(params)
                if analysis_name == "reference_subtraction" and "_reference_trials" not in run_params:
                    run_params["_reference_trials"] = _resolve_batch_reference_trials(
                        self.neo_adapter,
                        file_path,
                        channel,
                        channel_name,
                        run_params,
                        getattr(self, "_batch_candidate_files", None),
                        recording,
                    )

                # Heuristic: Check if data is list (multiple trials)
                if isinstance(data, list):
                    # Apply to each item
                    new_data = []
                    new_time = []
                    for tr_idx, (d, t) in enumerate(zip(data, time)):
                        call_params = dict(run_params)
                        if analysis_name == "reference_subtraction":
                            call_params["_trial_index"] = tr_idx
                        res = analysis_func(d, t, sampling_rate, **call_params)
                        new_data.append(res)
                        new_time.append(t)  # Assume time unchanged

                    modified_data = new_data
                    modified_time = new_time
                else:
                    # Single trace
                    modified_data = analysis_func(data, time, sampling_rate, **run_params)
                    modified_time = time

                # Return empty results, but updated context
                ljp_flag = bool(context.get("ljp_applied")) if isinstance(context, dict) else False
                if (
                    str(analysis_name or "").lower() in ("ljp", "ljp_correction")
                    or float(run_params.get("ljp_mv", run_params.get("ljp_correction_mv", 0.0)) or 0.0) != 0.0
                ):
                    ljp_flag = True
                new_context = {
                    "scope": scope,
                    "data": modified_data,
                    "time": modified_time,
                    "ljp_applied": ljp_flag,
                    "trial_index": int(params.get("trial_index", 0)) if scope == "specific_trial" else None,
                    "selected_trial_indices": (
                        list(selected_trial_indices) if selected_trial_indices is not None else None
                    ),
                }
                return [], new_context

            except Exception as e:
                log.error(f"Preprocessing failed: {e}", exc_info=True)
                # Restore original context to prevent contamination of subsequent tasks
                error_row = {
                    "file_name": file_path.name,
                    "file_path": str(file_path),
                    "channel": channel_name,
                    "analysis": analysis_name,
                    "scope": scope,
                    "sampling_rate": sampling_rate,
                    "error": f"Preprocessing failed: {e}",
                    "debug_trace": traceback.format_exc(),
                }
                return [error_row], original_context

        else:
            # Standard Analysis
            try:
                # Helper to run analysis and format result
                total_trials = getattr(channel, "num_trials", 0)

                def secondary_trace(trial_idx: Optional[int] = None, protocol: Optional[ResolvedProtocol] = None):
                    """Return the secondary trace aligned with the requested primary scope and protocol segment."""
                    if secondary_channel is None:
                        return None
                    if scope in ("average", "selected_trials_average"):
                        indices = selected_trial_indices if scope == "selected_trials_average" else None
                        avg_sec = secondary_channel.get_time_aligned_average(indices)
                        sec_d, sec_t = avg_sec.data, avg_sec.time
                    else:
                        index = 0 if trial_idx is None else trial_idx
                        sec_d = secondary_channel.get_data(index)
                        sec_t = (
                            secondary_channel.get_relative_time_vector(index)
                            if hasattr(secondary_channel, "get_relative_time_vector")
                            else None
                        )
                    if sec_d is not None and protocol is not None and sec_t is not None and len(sec_d) == len(sec_t):
                        sec_d, _ = slice_segment(sec_d, sec_t, protocol)
                    return sec_d

                def secondary_trial_list() -> List[Any]:
                    """Return every selected secondary trial for list-based analyses."""
                    if secondary_channel is None:
                        return []
                    indices = selected_trial_indices
                    if indices is None:
                        indices = list(range(channel.num_trials))
                    traces = [secondary_channel.get_data(index) for index in indices]
                    if any(trace is None for trace in traces):
                        raise ValueError("The selected secondary channel does not contain every requested trial.")
                    return traces

                _cached_ens: Dict[int, Optional[np.ndarray]] = {}

                def _channel_ensemble_for_len(n_len: int) -> Optional[np.ndarray]:
                    if n_len in _cached_ens:
                        return _cached_ens[n_len]
                    if total_trials < 2:
                        _cached_ens[n_len] = None
                        return None
                    ctx_data_list = context.get("data") if isinstance(context, dict) else None
                    rows = []
                    if isinstance(ctx_data_list, list) and len(ctx_data_list) >= 2:
                        for tr_d in ctx_data_list[:32]:
                            if tr_d is not None and len(tr_d) == n_len:
                                rows.append(np.asarray(tr_d, dtype=np.float64))
                    if len(rows) < 2:
                        rows = []
                        idxs = (selected_trial_indices or list(range(total_trials)))[:32]
                        for i_tr in idxs:
                            tr_d = channel.get_data(i_tr)
                            if tr_d is not None and len(tr_d) == n_len:
                                rows.append(np.asarray(tr_d, dtype=np.float64))
                    mat = np.vstack(rows) if len(rows) >= 2 else None
                    _cached_ens[n_len] = mat
                    return mat

                def run_single(d, t, trial_idx=None, protocol: Optional[ResolvedProtocol] = None):
                    _seed_trial_rng(self.random_seed, file_idx, 0 if trial_idx is None else int(trial_idx))
                    # Remove trial_index / trial_indices from params if present
                    p = params.copy()
                    p.pop("trial_index", None)
                    p.pop("trial_indices", None)
                    _inject_channel_units_param(analysis_func, analysis_name, p, channel_units)
                    _inject_batch_overlay_skip(analysis_func, p)
                    if _recording_has_ljp_applied(recording, context) and _func_accepts_var_kw(analysis_func):
                        p.setdefault("_ljp_already_applied", True)
                    if secondary_channel is not None:
                        trace = secondary_trace(trial_idx, protocol=protocol)
                        if trace is None:
                            raise ValueError("The selected secondary channel has no matching trial.")
                        p[secondary_param_name] = trace
                    if p.get("reject_artifacts", False) and "_ensemble_traces" not in p and isinstance(d, np.ndarray):
                        ens_m = _channel_ensemble_for_len(len(d))
                        if ens_m is not None:
                            p["_ensemble_traces"] = ens_m

                    analysis_result = AnalysisRegistry.execute(analysis_name, d, t, sampling_rate, **p)
                    export_ctx = {
                        "file_name": file_path.name,
                        "file_path": str(file_path),
                        "channel_name": channel_name,
                        "analysis_name": analysis_name,
                        "scope": scope,
                        "sampling_rate": sampling_rate,
                        "trial_count_for_row": (
                            len(selected_trial_indices)
                            if scope == "selected_trials_average" and selected_trial_indices is not None
                            else total_trials
                        ),
                        "selected_trial_indices": selected_trial_indices,
                        "average_qc_metadata": average_qc_metadata,
                        "secondary_label": (
                            (getattr(secondary_channel, "name", None) or secondary_param_name)
                            if secondary_channel is not None
                            else None
                        ),
                    }
                    proto_meta = protocol.as_result_metadata() if protocol is not None else None
                    return _format_sweep_export_row(analysis_result, export_ctx, trial_idx, proto_meta)

                def run_segmented(d, t, trial_idx: int) -> List[Dict[str, Any]]:
                    """Run a single-trace analysis once per compatible segment."""
                    contexts = protocols_for_trial(trial_idx, t)
                    if not contexts:
                        return [run_single(d, t, trial_idx)]
                    rows: List[Dict[str, Any]] = []
                    for protocol in contexts:
                        if protocol.status == "incompatible":
                            rows.append(
                                {
                                    "file_name": file_path.name,
                                    "file_path": str(file_path),
                                    "channel": channel_name,
                                    "analysis": analysis_name,
                                    "scope": scope,
                                    "trial_index": trial_idx,
                                    "error": "Protocol segment is incompatible with this analysis.",
                                    **protocol.as_result_metadata(),
                                }
                            )
                            continue
                        segment_data, segment_time = slice_segment(d, t, protocol)
                        if len(segment_data) == 0:
                            rows.append(
                                {
                                    "file_name": file_path.name,
                                    "file_path": str(file_path),
                                    "channel": channel_name,
                                    "analysis": analysis_name,
                                    "scope": scope,
                                    "trial_index": trial_idx,
                                    "error": "Protocol segment contains no samples.",
                                    **protocol.as_result_metadata(),
                                }
                            )
                            continue
                        rows.append(run_single(segment_data, segment_time, trial_idx, protocol))
                    return rows

                if scope in ("all_trials", "selected_trials", "channel_set"):
                    # For channel_set, some functions expect the list (e.g. F-I curve)
                    # others expect iteration.
                    # Check if function handles list?
                    # NOTE: Original code treated 'channel_set' as passing the list to func.
                    # 'all_trials' iterated.

                    if scope == "channel_set" or (scope in ("all_trials", "selected_trials") and expects_list):
                        # Pass full list (channel_set always, all_trials/selected_trials when expects_list=True)
                        _seed_trial_rng(self.random_seed, file_idx, 0)
                        list_params = params.copy()
                        list_params.pop("trial_indices", None)
                        list_params.pop("trial_index", None)
                        _inject_channel_units_param(analysis_func, analysis_name, list_params, channel_units)
                        _inject_batch_overlay_skip(analysis_func, list_params)
                        _inject_multi_trial_context_params(
                            analysis_func, list_params, recording, channel, selected_trial_indices, context=context
                        )
                        if secondary_channel is not None:
                            list_params[secondary_param_name] = secondary_trial_list()
                            if _func_accepts_var_kw(analysis_func):
                                list_params["_secondary_units"] = getattr(secondary_channel, "units", None)
                        analysis_result = AnalysisRegistry.execute(
                            analysis_name, data, time, sampling_rate, **list_params
                        )
                        res = analysis_result.export_row(
                            file_name=file_path.name,
                            file_path=str(file_path),
                            channel=channel_name,
                            analysis=analysis_name,
                            scope=scope,
                            sampling_rate=sampling_rate,
                            trial_count=len(data) if isinstance(data, list) else 1,
                        )
                        if selected_trial_indices is not None:
                            res["selected_trial_indices"] = ",".join(str(index) for index in selected_trial_indices)
                            res["selected_trial_count"] = len(selected_trial_indices)
                        if secondary_channel is not None:
                            res["secondary_channel"] = getattr(secondary_channel, "name", None) or secondary_param_name
                        results.append(res)
                    else:
                        # Iterate 'all_trials' or 'selected_trials'
                        # For 'selected_trials', extract the specific indices used
                        if scope == "selected_trials":
                            trial_indices_str = task.get("params", {}).get("trial_indices", "")
                            if trial_indices_str:
                                from synaptipy.shared.utils import parse_trial_selection_string

                                try:
                                    parsed_indices = parse_trial_selection_string(
                                        trial_indices_str, total_trials, strict=True
                                    )
                                    indices_list = sorted(list(parsed_indices))
                                except ValueError as e:
                                    log.error(f"Invalid trial selection string in {file_path.name}/{channel_name}: {e}")
                                    return [
                                        {
                                            "file_name": file_path.name,
                                            "file_path": str(file_path),
                                            "channel": channel_name,
                                            "analysis": analysis_name,
                                            "scope": scope,
                                            "error": str(e),
                                        }
                                    ], None
                            else:
                                indices_list = list(range(total_trials))
                        else:
                            indices_list = list(range(total_trials))

                        par_rows = self._try_execute_trials_sweep_parallel(
                            data=data,
                            time=time,
                            indices_list=indices_list,
                            analysis_func=analysis_func,
                            analysis_name=analysis_name,
                            params=params,
                            channel_units=channel_units,
                            sampling_rate=sampling_rate,
                            secondary_channel=secondary_channel,
                            secondary_param_name=secondary_param_name,
                            secondary_trace_fn=secondary_trace,
                            ensemble_fn=_channel_ensemble_for_len,
                            protocols_fn=protocols_for_trial,
                            recording=recording,
                            context=context,
                            export_ctx={
                                "file_name": file_path.name,
                                "file_path": str(file_path),
                                "channel_name": channel_name,
                                "analysis_name": analysis_name,
                                "scope": scope,
                                "sampling_rate": sampling_rate,
                                "trial_count_for_row": total_trials,
                                "selected_trial_indices": selected_trial_indices,
                                "average_qc_metadata": average_qc_metadata,
                                "secondary_label": (
                                    (getattr(secondary_channel, "name", None) or secondary_param_name)
                                    if secondary_channel is not None
                                    else None
                                ),
                            },
                            file_idx=file_idx,
                        )
                        if par_rows is not None:
                            results.extend(par_rows)
                        else:
                            for i, (d, t) in enumerate(zip(data, time)):
                                # Ensure we output correct trial index
                                real_idx = indices_list[i] if i < len(indices_list) else i
                                results.extend(run_segmented(d, t, real_idx))

                elif scope == "specific_trial":
                    idx = int(params.get("trial_index", 0))
                    results.extend(run_segmented(data, time, idx))
                elif scope == "first_trial":
                    results.extend(run_segmented(data, time, 0))
                else:
                    # Single trace (average, first_trial)
                    protocol = None
                    if protocol_enabled:
                        contexts = protocols_for_trial(0, time)
                        protocol = contexts[0] if len(contexts) == 1 else None
                    results.append(run_single(data, time, protocol=protocol))

                return results, None  # No context update

            except Exception as e:
                log.error(f"Analysis failed: {e}", exc_info=True)
                return [
                    {
                        "file_name": file_path.name,
                        "file_path": str(file_path),
                        "channel": channel_name,
                        "analysis": analysis_name,
                        "scope": scope,
                        "sampling_rate": sampling_rate,
                        "error": f"Analysis failed: {e}",
                        "debug_trace": traceback.format_exc(),
                    }
                ], None

    def _try_execute_trials_sweep_parallel(
        self,
        *,
        data: List[Any],
        time: List[Any],
        indices_list: List[int],
        analysis_func: Callable,
        analysis_name: str,
        params: Dict[str, Any],
        channel_units: str,
        sampling_rate: float,
        secondary_channel: Any,
        secondary_param_name: str,
        secondary_trace_fn: Callable[[Optional[int]], Any],
        ensemble_fn: Callable[[int], Optional[np.ndarray]],
        protocols_fn: Callable[[int, Any], List[ResolvedProtocol]],
        export_ctx: Dict[str, Any],
        file_idx: int,
        recording: Optional[Any] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Optional[List[Dict[str, Any]]]:
        """Distribute per-sweep segments across :attr:`_sweep_executor` when enabled and RAM-safe."""
        if not self._active_parallelize_sweeps or self._sweep_executor is None or len(data) <= 1:
            return None

        base_params = params.copy()
        base_params.pop("trial_index", None)
        base_params.pop("trial_indices", None)
        _inject_channel_units_param(analysis_func, analysis_name, base_params, channel_units)
        _inject_batch_overlay_skip(analysis_func, base_params)
        if _recording_has_ljp_applied(recording, context) and _func_accepts_var_kw(analysis_func):
            base_params.setdefault("_ljp_already_applied", True)

        work_items, prebuilt_rows, max_item_bytes, ens_by_len = _build_sweep_work_items(
            data=data,
            time=time,
            indices_list=indices_list,
            base_params=base_params,
            secondary_channel=secondary_channel,
            secondary_trace_fn=secondary_trace_fn,
            ensemble_fn=ensemble_fn,
            protocols_fn=protocols_fn,
            export_ctx=export_ctx,
        )

        workers, chunk_size = _compute_sweep_parallel_plan(
            len(work_items),
            max_item_bytes * self._RAM_ESTIMATE_MULTIPLIER,
            self.max_workers,
            self.max_ram_allocation_gb,
        )
        if workers <= 1:
            return None

        futures = []
        for start in range(0, len(work_items), chunk_size):
            chunk = work_items[start : start + chunk_size]
            chunk_lens = {len(item[2]) for item in chunk if isinstance(item[2], np.ndarray)}
            chunk_ens = {ln: ens_by_len[ln] for ln in chunk_lens if ln in ens_by_len}
            payload = {
                "analysis_name": analysis_name,
                "sampling_rate": sampling_rate,
                "base_params": base_params,
                "sec_param_name": secondary_param_name if secondary_channel is not None else "",
                "ens_by_len": chunk_ens,
                "export_ctx": export_ctx,
                "base_seed": self.random_seed,
                "file_idx": file_idx,
                "require_explicit_plugin_trust": self.require_explicit_plugin_trust,
                "items": chunk,
            }
            futures.append(self._sweep_executor.submit(_worker_process_sweep_chunk, payload))

        ordered_pairs: List[Tuple[int, Dict[str, Any]]] = list(prebuilt_rows)
        for fut in futures:
            ordered_pairs.extend(fut.result())
        ordered_pairs.sort(key=lambda pair: pair[0])
        return [row for _, row in ordered_pairs]


def _slice_trial_segments_for_sweep_pool(
    d: Any,
    t: Any,
    real_idx: int,
    protocols_fn: Callable[[int, Any], List[ResolvedProtocol]],
    export_ctx: Dict[str, Any],
) -> Tuple[List[Tuple[Any, Any, Optional[Dict[str, Any]]]], List[Dict[str, Any]]]:
    """Resolve optional protocol segments for one trial into executable slices and error rows."""
    contexts = protocols_fn(real_idx, t)
    if not contexts:
        return [(d, t, None)], []

    valid_slices: List[Tuple[Any, Any, Optional[Dict[str, Any]]]] = []
    err_rows: List[Dict[str, Any]] = []
    for protocol in contexts:
        meta = protocol.as_result_metadata()
        if protocol.status == "incompatible":
            err_rows.append(
                {
                    "file_name": export_ctx["file_name"],
                    "file_path": export_ctx["file_path"],
                    "channel": export_ctx["channel_name"],
                    "analysis": export_ctx["analysis_name"],
                    "scope": export_ctx["scope"],
                    "trial_index": real_idx,
                    "error": "Protocol segment is incompatible with this analysis.",
                    **meta,
                }
            )
            continue
        seg_d, seg_t = slice_segment(d, t, protocol)
        if len(seg_d) == 0:
            err_rows.append(
                {
                    "file_name": export_ctx["file_name"],
                    "file_path": export_ctx["file_path"],
                    "channel": export_ctx["channel_name"],
                    "analysis": export_ctx["analysis_name"],
                    "scope": export_ctx["scope"],
                    "trial_index": real_idx,
                    "error": "Protocol segment contains no samples.",
                    **meta,
                }
            )
            continue
        valid_slices.append((seg_d, seg_t, meta))
    return valid_slices, err_rows


def _pack_ipc_time_vector(seg_t: Any) -> Any:
    """Compress a uniform 1-D float64 time vector into a compact tuple when reconstruction is bit-identical."""
    if not isinstance(seg_t, np.ndarray) or seg_t.ndim != 1 or seg_t.dtype != np.float64 or seg_t.size < 8:
        return seg_t
    n = int(seg_t.size)
    t0 = float(seg_t[0])
    dt = float(seg_t[1] - seg_t[0])
    if not (np.isfinite(t0) and np.isfinite(dt) and dt > 0.0):
        return seg_t
    end_excl = t0 + n * dt
    if np.array_equal(seg_t, np.linspace(t0, end_excl, n, endpoint=False)):
        return ("__linspace_excl__", n, t0, end_excl)
    t_end = float(seg_t[-1])
    if np.array_equal(seg_t, np.linspace(t0, t_end, n)):
        return ("__linspace_incl__", n, t0, t_end)
    if np.array_equal(seg_t, t0 + np.arange(n, dtype=np.float64) * dt):
        return ("__arange_dt__", n, t0, dt)
    fs = round(1.0 / dt, 6)
    if fs > 0.0 and np.array_equal(seg_t, t0 + np.arange(n, dtype=np.float64) / fs):
        return ("__arange_fs__", n, t0, fs)
    return seg_t


def _unpack_ipc_time_vector(spec: Any, cache: Optional[Dict[Tuple[Any, ...], np.ndarray]] = None) -> Any:
    """Reconstruct a bit-identical float64 time vector from a packed IPC spec."""
    if not (isinstance(spec, tuple) and len(spec) == 4 and isinstance(spec[0], str) and spec[0].startswith("__")):
        return spec
    if cache is not None and spec in cache:
        return cache[spec]
    tag, n, t0, p3 = spec
    if tag == "__linspace_excl__":
        arr = np.linspace(float(t0), float(p3), int(n), endpoint=False)
    elif tag == "__linspace_incl__":
        arr = np.linspace(float(t0), float(p3), int(n))
    elif tag == "__arange_dt__":
        arr = float(t0) + np.arange(int(n), dtype=np.float64) * float(p3)
    elif tag == "__arange_fs__":
        arr = float(t0) + np.arange(int(n), dtype=np.float64) / float(p3)
    else:
        return spec
    if cache is not None:
        cache[spec] = arr
    return arr


def _estimate_sweep_item_bytes(
    seg_d: Any,
    seg_t: Any,
    sec_tr: Any,
    ens_mat: Optional[np.ndarray],
) -> int:
    """Estimate raw NumPy byte size of one sweep work unit."""
    total = int(getattr(seg_d, "nbytes", 0)) + int(getattr(seg_t, "nbytes", 0))
    if sec_tr is not None:
        total += int(getattr(sec_tr, "nbytes", 0))
    if ens_mat is not None:
        total += int(getattr(ens_mat, "nbytes", 0))
    return max(total, 1024)


def _build_sweep_work_items(  # noqa: C901
    *,
    data: List[Any],
    time: List[Any],
    indices_list: List[int],
    base_params: Dict[str, Any],
    secondary_channel: Any,
    secondary_trace_fn: Callable[[Optional[int]], Any],
    ensemble_fn: Callable[[int], Optional[np.ndarray]],
    protocols_fn: Callable[[int, Any], List[ResolvedProtocol]],
    export_ctx: Dict[str, Any],
) -> Tuple[
    List[Tuple[int, int, Any, Any, Any, Optional[Dict[str, Any]]]],
    List[Tuple[int, Dict[str, Any]]],
    int,
    Dict[int, np.ndarray],
]:
    """Package per-trial slices into pickle-safe worker tuples with deterministic row order IDs."""
    need_ens = bool(base_params.get("reject_artifacts", False) and "_ensemble_traces" not in base_params)
    work_items: List[Tuple[int, int, Any, Any, Any, Optional[Dict[str, Any]]]] = []
    prebuilt_rows: List[Tuple[int, Dict[str, Any]]] = []
    ens_by_len: Dict[int, np.ndarray] = {}
    packed_t_by_id: Dict[int, Any] = {}
    max_item_bytes = 0
    order_idx = 0

    for i, (d, t) in enumerate(zip(data, time)):
        real_idx = indices_list[i] if i < len(indices_list) else i
        sec_tr_full = None
        sec_t_full = None
        if secondary_channel is not None:
            sec_tr_full = secondary_trace_fn(real_idx)
            if sec_tr_full is None:
                raise ValueError("The selected secondary channel has no matching trial.")
            if hasattr(secondary_channel, "get_relative_time_vector"):
                sec_t_full = secondary_channel.get_relative_time_vector(real_idx)

        valid_slices, err_rows = _slice_trial_segments_for_sweep_pool(d, t, real_idx, protocols_fn, export_ctx)
        for err_row in err_rows:
            prebuilt_rows.append((order_idx, err_row))
            order_idx += 1

        for seg_d, seg_t, proto_meta in valid_slices:
            sec_tr = sec_tr_full
            if (
                sec_tr_full is not None
                and proto_meta is not None
                and isinstance(seg_t, np.ndarray)
                and seg_t.size > 0
                and sec_t_full is not None
                and len(sec_tr_full) == len(sec_t_full)
                and len(seg_d) != len(d)
            ):
                sec_mask = (sec_t_full >= float(seg_t[0])) & (sec_t_full <= float(seg_t[-1]))
                sec_tr = sec_tr_full[sec_mask]
            ens_mat = None
            if need_ens and isinstance(seg_d, np.ndarray):
                ens_mat = ensemble_fn(len(seg_d))
                if ens_mat is not None:
                    ens_by_len[len(seg_d)] = ens_mat
            max_item_bytes = max(max_item_bytes, _estimate_sweep_item_bytes(seg_d, seg_t, sec_tr, ens_mat))
            t_id = id(seg_t)
            if t_id not in packed_t_by_id:
                packed_t_by_id[t_id] = _pack_ipc_time_vector(seg_t)
            work_items.append((order_idx, real_idx, seg_d, packed_t_by_id[t_id], sec_tr, proto_meta))
            order_idx += 1

    return work_items, prebuilt_rows, max_item_bytes, ens_by_len


# ---------------------------------------------------------------------------
# Module-level worker functions for ProcessPoolExecutor
# ---------------------------------------------------------------------------


def _worker_process_sweep_chunk(
    chunk_payload: Dict[str, Any],
) -> List[Tuple[int, Dict[str, Any]]]:
    """Execute a memory-bounded chunk of sweeps inside a spawned worker process."""
    import gc as _gc

    _ensure_worker_registry_loaded(
        require_explicit_trust=bool(chunk_payload.get("require_explicit_plugin_trust", True))
    )
    analysis_name = chunk_payload["analysis_name"]
    sampling_rate = chunk_payload["sampling_rate"]
    base_params = chunk_payload["base_params"]
    sec_param_name = chunk_payload["sec_param_name"]
    ens_by_len = chunk_payload["ens_by_len"]
    export_ctx = chunk_payload["export_ctx"]
    base_seed = chunk_payload["base_seed"]
    file_idx = int(chunk_payload["file_idx"])
    time_cache: Dict[Tuple[Any, ...], np.ndarray] = {}

    out: List[Tuple[int, Dict[str, Any]]] = []
    try:
        for order_idx, trial_idx, seg_d, raw_seg_t, sec_tr, proto_meta in chunk_payload["items"]:
            seg_t = _unpack_ipc_time_vector(raw_seg_t, time_cache)
            _seed_trial_rng(base_seed, file_idx, int(trial_idx))
            p = dict(base_params)
            if sec_param_name and sec_tr is not None:
                p[sec_param_name] = sec_tr
            if isinstance(seg_d, np.ndarray) and len(seg_d) in ens_by_len and "_ensemble_traces" not in p:
                p["_ensemble_traces"] = ens_by_len[len(seg_d)]
            analysis_result = AnalysisRegistry.execute(analysis_name, seg_d, seg_t, sampling_rate, **p)
            row = _format_sweep_export_row(analysis_result, export_ctx, trial_idx, proto_meta)
            out.append((order_idx, row))
        return out
    finally:
        _gc.collect()


def _worker_process_file(
    file_path_str: str,
    pipeline_config: List[Dict[str, Any]],
    channel_filter: Optional[List[str]],
    rs_tolerance: float = 0.20,
    random_seed: Optional[int] = None,
    file_idx: int = 0,
    require_explicit_plugin_trust: bool = True,
) -> List[Dict[str, Any]]:
    """Process a single file in an isolated worker process.

    This function is called by :class:`~concurrent.futures.ProcessPoolExecutor`
    in a freshly spawned process.  It re-imports the full analysis package so
    that all ``@AnalysisRegistry.register`` decorators execute, then delegates
    to :class:`BatchAnalysisEngine` with ``max_workers=1`` (sequential) to avoid
    recursive parallelism.

    OOM safety: ``gc.collect()`` is called explicitly after processing.

    Args:
        file_path_str: Absolute path to the recording file (str, pickle-safe).
        pipeline_config: Serialised pipeline task list.
        channel_filter: Optional channel whitelist.
        rs_tolerance: Maximum fractional increase in series resistance before warning.
        random_seed: Optional base integer seed propagated per ``(file_idx, trial_idx)``.
        file_idx: 0-based index of this file in the parent batch input list.
        require_explicit_plugin_trust: Require explicit SHA-256 acknowledgement for user plugins.

    Returns:
        List of result-row dicts ready for ``pd.DataFrame()``.
    """
    import gc as _gc  # avoid shadowing module-level gc import
    from pathlib import Path as _Path

    import synaptipy.core.analysis  # noqa: F401,F811
    from synaptipy.application.plugin_manager import PluginManager

    for failure in PluginManager.load_plugins(require_explicit_trust=require_explicit_plugin_trust):
        log.warning("Worker did not load plugin %s: %s", failure.path.name, failure.reason)

    engine_kwargs: Dict[str, Any] = {"max_workers": 1}
    if random_seed is not None:
        engine_kwargs["random_seed"] = random_seed
    if not require_explicit_plugin_trust:
        engine_kwargs["require_explicit_plugin_trust"] = False
    engine = BatchAnalysisEngine(**engine_kwargs)
    try:
        df = engine._run_batch_sequential(
            [_Path(file_path_str)],
            pipeline_config,
            None,  # progress_callback not serialisable across processes
            channel_filter,
            rs_tolerance=rs_tolerance,
            base_file_index=file_idx,
        )
        return df.to_dict("records") if not df.empty else []
    finally:
        _gc.collect()
