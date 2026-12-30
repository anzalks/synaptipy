# src/synaptipy/infrastructure/exporters/csv_exporter.py
# -*- coding: utf-8 -*-
"""
CSV Exporter for synaptipy.
Handles exporting recording data and analysis results to CSV format.
Automatically writes a companion provenance JSON alongside every results CSV.
"""

import importlib.metadata
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

try:
    import synaptipy

    _SYNAPTIPY_VERSION = getattr(synaptipy, "__version__", "unknown")
except Exception:
    _SYNAPTIPY_VERSION = "unknown"

from synaptipy.core.data_model import Recording

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CSV value sanitisation
# ---------------------------------------------------------------------------

_SIG_FIGS = 6
_TIME_SIG_FIGS = 10
_MAX_ARRAY_PREVIEW = 10
_HIGH_PRECISION_TIME_SUFFIXES = (
    "_time",
    "_time_s",
    "_time_ms",
    "_times",
    "_times_s",
    "_times_ms",
    "_start_s",
    "_end_s",
    "_t_s",
    "_t_ms",
    "_onset",
    "_onset_s",
    "_onsets",
    "_latency_s",
    "_latency_ms",
    "_delay",
    "_delay_s",
    "_delay_ms",
    "isi_s",
    "isi_ms",
)

_FORMULA_PREFIX_CHARS = ("=", "+", "@", "\t", "\r")


def neutralize_csv_formula_cell(val: Any) -> Any:
    """Neutralize spreadsheet formula triggers on string cells while preserving numeric floats/ints."""
    if not isinstance(val, str) or not val:
        return val
    stripped = val.lstrip(" ")
    if not stripped:
        return val
    first = stripped[0]
    if first in _FORMULA_PREFIX_CHARS:
        return f"'{val}"
    if first == "-":
        try:
            float(stripped)
            return val
        except ValueError:
            return f"'{val}"
    return val


def sanitize_dataframe_for_csv(df: Any) -> Any:
    """Return a copy of *df* with headers and string/object cells neutralized against CWE-1236 formula injection."""
    if df is None:
        return df
    out = df.copy()
    out.columns = [neutralize_csv_formula_cell(str(c)) for c in out.columns]
    if getattr(out, "empty", True):
        return out
    for col in out.columns:
        dtype_kind = getattr(out[col].dtype, "kind", "O")
        if dtype_kind in ("O", "U", "S") or str(out[col].dtype) == "string":
            out[col] = out[col].map(neutralize_csv_formula_cell)
    return out


def _sanitize_dict_rows_for_csv(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Neutralize string values in a list of row dictionaries prior to csv.DictWriter export."""
    return [{k: neutralize_csv_formula_cell(v) for k, v in row.items()} for row in rows]


def _round_sig(x: float, sig: int = _SIG_FIGS) -> float:
    """Round *x* to *sig* significant figures. Returns *x* unchanged if not finite."""
    import math

    try:
        val = float(x)
    except (TypeError, ValueError):
        return x
    if not math.isfinite(val):
        return val
    if val == 0.0:
        return 0.0
    sig_clamped = max(1, int(sig))
    return float(f"{val:.{sig_clamped}g}")


def _sanitize_elem(val: Any, sig: int = _SIG_FIGS) -> Any:
    """Convert a single scalar *val* to a CSV-safe Python native type."""
    if isinstance(val, (np.bool_,)):
        return bool(val)
    if isinstance(val, (np.floating,)):
        f = float(val)
        return _round_sig(f, sig=sig) if np.isfinite(f) else f
    if isinstance(val, (np.integer,)):
        return int(val)
    if isinstance(val, float):
        return _round_sig(val, sig=sig) if np.isfinite(val) else val
    if isinstance(val, str):
        return neutralize_csv_formula_cell(val)

    return val


def _is_high_precision_time_key(key: Optional[str]) -> bool:
    """Return True if *key* represents a timestamp or latency requiring >=10 sig figs."""
    if not key:
        return False
    k_low = key.lower()
    if k_low in (
        "time",
        "time_s",
        "time_ms",
        "t_peak",
        "t_peak_s",
        "t_peak_ms",
        "timestamp",
        "timestamps",
        "spike_times",
        "event_times",
        "peak_times",
        "ap_delay",
    ):
        return True
    return k_low.endswith(_HIGH_PRECISION_TIME_SUFFIXES)


def _sanitize_csv_value(val: Any, key: Optional[str] = None) -> Any:
    """Convert *val* to a CSV-safe Python scalar or compact string."""
    if val is None:
        return np.nan

    sig = _TIME_SIG_FIGS if _is_high_precision_time_key(key) else _SIG_FIGS

    # numpy scalar
    if isinstance(val, (np.floating, np.integer, np.bool_)):
        return _sanitize_elem(val, sig=sig)

    # plain Python float
    if isinstance(val, float):
        return _sanitize_elem(val, sig=sig)

    # numpy array -> convert to list then fall through
    if isinstance(val, np.ndarray):
        val = val.tolist()

    # list / tuple
    if isinstance(val, (list, tuple)):
        if len(val) == 0:
            return np.nan
        clean = [_sanitize_elem(v, sig=sig) for v in val]
        if len(clean) > _MAX_ARRAY_PREVIEW:
            preview = clean[:_MAX_ARRAY_PREVIEW]
            return f"{preview} ... ({len(clean)} total)"
        return str(clean)

    if isinstance(val, str):
        return neutralize_csv_formula_cell(val)

    return val


# ---------------------------------------------------------------------------
# Dependency version helpers
# ---------------------------------------------------------------------------

_DEP_PACKAGES = ("numpy", "scipy", "neo", "pyqtgraph")


def _get_dependency_versions() -> Dict[str, str]:
    """Return installed versions of key scientific dependencies.

    Uses :mod:`importlib.metadata` so the result always reflects the
    *currently running* environment rather than any cached build artefact.
    Unknown packages are reported as ``"unknown"`` rather than raising.

    Returns:
        Mapping of package name to version string.
    """
    versions: Dict[str, str] = {}
    for pkg in _DEP_PACKAGES:
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = "unknown"
    return versions


# ---------------------------------------------------------------------------
# Module-level constants for tidy long-format export
# ---------------------------------------------------------------------------

_TIDY_METADATA_KEYS = frozenset(
    {
        "file",
        "file_name",
        "source_file_name",
        "source_file_path",
        "file_path",
        "group",
        "channel",
        "channel_id",
        "channel_name",
        "trial_index",
        "trial_index_used",
        "sweep",
        "analysis_type",
        "analysis",
        "analysis_name",
        "scope",
        "sampling_rate",
        "channel_units",
        "trial_count",
        "protocol",
        "recording_duration_s",
        "batch_timestamp",
        "timestamp_saved",
        "data_source_used",
        "subject_id",
        "cell_id",
        "protocol_family",
        "protocol_fingerprint",
        "protocol_source",
        "protocol_status",
        "protocol_assignment_id",
        "segment_start_s",
        "segment_end_s",
        "analysis_result_schema_version",
        "analysis_result_warnings",
        "io_time_s",
        "compute_time_s",
        "module_used",
        "schema_version",
        "selected_trial_indices",
        "selected_trial_count",
        "secondary_channel",
        "plot_payload",
        "parameters",
        "metrics",
    }
)

_TIDY_UNIT_MAP: Dict[str, str] = {
    "rmp_mv": "mV",
    "rmp_std": "mV",
    "rmp_ensemble_std": "mV",
    "rmp_drift_rate_mv_per_sweep": "mV/sweep",
    "inter_burst_voltage_mv": "mV",
    "tau_ms": "ms",
    "tau_fast_ms": "ms",
    "tau_slow_ms": "ms",
    "tau_decay_after_stimulus_ms": "ms",
    "mean_tau_weighted_ms": "ms",
    "tau_weighted_sd_ms": "ms",
    "median_iei_ms": "ms",
    "iei_iqr_ms": "ms",
    "mean_isi_ms": "ms",
    "mean_isi_s": "s",
    "first_spike_latency_s": "s",
    "optical_latency_ms": "ms",
    "spike_jitter_ms": "ms",
    "spike_jitter_sample_sd_ms": "ms",
    "rin_mohm": "MOhm",
    "rin_peak_mohm": "MOhm",
    "rin_steady_state_mohm": "MOhm",
    "rin_aggregate_mohm": "MOhm",
    "rs_mohm": "MOhm",
    "rs_cc_mohm": "MOhm",
    "series_resistance_mohm": "MOhm",
    "conductance_us": "uS",
    "g_max": "nS",
    "unitary_conductance_ps": "pS",
    "unitary_current_pa": "pA",
    "v_half_mv": "mV",
    "slope_k_mv": "mV",
    "cm_pf": "pF",
    "capacitance_pf": "pF",
    "capacitance_charge_pf": "pF",
    "cm_fit_pf": "pF",
    "cm_derived_pf": "pF",
    "sag_ratio": "ratio",
    "sag_percentage": "%",
    "rheobase_pa": "pA",
    "fi_slope": "Hz/pA",
    "fi_slope_se": "Hz/pA",
    "fi_intercept": "Hz",
    "amplitude": "mV",
    "half_width": "ms",
    "rise_time_10_90": "ms",
    "decay_time_90_10": "ms",
    "fahp_depth": "mV",
    "mahp_depth": "mV",
    "adp_amplitude": "mV",
    "max_dvdt": "V/s",
    "min_dvdt": "V/s",
    "trace_max_dvdt": "V/s",
    "absolute_peak_mv": "mV",
    "overshoot_mv": "mV",
    "threshold_v": "mV",
    "threshold_mean": "mV",
    "ppr": "ratio",
    "paired_pulse_ratio": "ratio",
    "ensemble_ppr_ratio_of_means": "ratio",
    "mean_ppr_per_trial": "ratio",
    "p2_p1_ratio": "ratio",
    "facilitation_index": "ratio",
    "ppr_naive": "ratio",
    "rectification_index": "ratio",
    "response_probability": "ratio",
    "response_probability_pct": "%",
    "failure_rate": "ratio",
    "max_open_probability": "ratio",
    "tau_p1_ms": "ms",
    "interpulse_interval_ms": "ms",
    "event_amplitude": "pA",
    "event_frequency_hz": "Hz",
    "frequency_hz": "Hz",
    "mean_frequency": "Hz",
    "window_frequency_hz": "Hz",
    "max_freq_hz": "Hz",
    "max_instantaneous_freq_hz": "Hz",
    "burst_freq_hz": "Hz",
    "tau_mono_ms": "ms",
    "adaptation_index": "ratio",
    "spike_count": "",
    "burst_count": "",
    "event_count": "",
    "pulse_count": "",
    "stimulus_count": "",
    "Success Count": "",
    "Failure Count": "",
    "failure_count": "",
    "valid_pulse_count": "",
    "trial_count_analyzed": "",
    "mean_count_per_trial": "",
    "count_sd_per_trial": "",
    "spikes_per_burst_avg": "",
    "channel_count_n": "",
    "hill_coefficient": "",
    "cv": "",
    "cv2": "",
    "lv": "",
    "r_squared": "",
    "iv_r_squared": "",
    "fi_r_squared": "",
    "fi_p_value": "",
    "tau_r_squared": "",
}

_CHANNEL_DEPENDENT_TIDY_METRICS = frozenset(
    {
        "event_amplitude",
        "mean_amplitude",
        "amplitude_sd",
        "median_amplitude",
        "amplitude_iqr",
        "mean_local_amplitude",
        "median_local_amplitude",
        "local_amplitude_iqr",
        "mean_fitted_amplitude",
        "amplitude",
        "mean_response_amplitude",
        "response_amplitude_sd",
        "mean_potency",
        "potency_sd",
        "baseline_mean",
        "baseline_sd",
        "response_mean",
    }
)

_TIDY_SUFFIX_UNITS: Tuple[Tuple[str, str], ...] = (
    ("_mohm", "MOhm"),
    ("_kohm", "kOhm"),
    ("_hz", "Hz"),
    ("_ms", "ms"),
    ("_mv", "mV"),
    ("_uv", "uV"),
    ("_pa", "pA"),
    ("_na", "nA"),
    ("_pf", "pF"),
    ("_ps", "pS"),
    ("_ns", "nS"),
    ("_us", "uS"),
    ("_pct", "%"),
    ("_s", "s"),
)


def _prism_get_group(row: Dict[str, Any], fallbacks: List[str]) -> str:
    """Return the first non-None group label found in *row* using *fallbacks*."""
    for k in fallbacks:
        v = row.get(k)
        if v is not None:
            return str(v)
    return "Unknown"


def _prism_get_value(row: Dict[str, Any], metric: str) -> Optional[float]:
    """Extract a finite scalar *metric* value from *row*, flattening nested 'metrics' dicts."""
    import math

    flat: Dict[str, Any] = dict(row)
    for sub_k in ("metrics", "specific_data"):
        if isinstance(flat.get(sub_k), dict):
            for k, v in flat.pop(sub_k).items():
                flat.setdefault(k, v)
    raw = flat.get(metric)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _resolve_tidy_unit(metric: str, units_chan: str) -> str:
    """Resolve physical unit for *metric*, respecting channel clamp units on generic amplitude keys."""
    if metric in _CHANNEL_DEPENDENT_TIDY_METRICS and units_chan:
        return units_chan
    if metric in _TIDY_UNIT_MAP:
        return _TIDY_UNIT_MAP[metric]
    m_low = metric.lower()
    if m_low.endswith(("_count", "_index", "_ratio", "r_squared", "_p_value")):
        return ""
    for suffix, unit_str in _TIDY_SUFFIX_UNITS:
        if m_low.endswith(suffix):
            return unit_str
    return units_chan


def _build_tidy_row(
    flat: Dict[str, Any],
    file_val: str,
    group_val: str,
    sweep_val: Any,
    channel_val: str,
    analysis_val: str,
    units_chan: str,
) -> List[Dict[str, Any]]:
    """Convert one flat wide-format dict into a list of tidy long-format dicts."""
    rows: List[Dict[str, Any]] = []
    for metric, value in flat.items():
        if metric in _TIDY_METADATA_KEYS or metric.startswith("_"):
            continue
        if isinstance(value, (list, np.ndarray, dict)):
            continue
        if not isinstance(value, (int, float, bool, str, type(None), np.integer, np.floating, np.bool_)):
            continue
        if metric in ("error", "debug_trace"):
            continue
        if isinstance(value, (float, np.integer, np.floating, np.bool_)):
            sig = _TIME_SIG_FIGS if _is_high_precision_time_key(metric) else _SIG_FIGS
            value = _sanitize_elem(value, sig=sig)
        unit = _resolve_tidy_unit(metric, units_chan)
        rows.append(
            {
                "File": file_val,
                "Group": group_val,
                "Channel": channel_val,
                "Sweep": sweep_val,
                "Analysis": analysis_val,
                "Metric": metric,
                "Value": value,
                "Unit": unit,
            }
        )
    return rows


def _tidy_get_meta(row: Dict[str, Any], keys: List[str]) -> str:
    """Return the first non-None string value for any of the given keys."""
    for k in keys:
        v = row.get(k)
        if v is not None:
            return str(v)
    return ""


def _tidy_row_to_long(
    row: Dict[str, Any],
    file_keys: List[str],
    group_keys: List[str],
) -> List[Dict[str, Any]]:
    """Convert one wide-format result dict into a list of tidy long-format dicts."""
    flat: Dict[str, Any] = dict(row)
    flat.pop("plot_payload", None)
    for sub_k in ("metrics", "specific_data"):
        if isinstance(flat.get(sub_k), dict):
            for k, v in flat.pop(sub_k).items():
                if not str(k).startswith("_"):
                    flat.setdefault(k, v)
    file_val = _tidy_get_meta(flat, file_keys)
    group_val = _tidy_get_meta(flat, group_keys)
    sweep_val = flat.get("trial_index", flat.get("trial_index_used", ""))
    channel_val = _tidy_get_meta(flat, ["channel_name", "channel", "channel_id"])
    analysis_val = _tidy_get_meta(flat, ["analysis_type", "analysis", "analysis_name"])
    units_chan = flat.get("channel_units", "")
    return _build_tidy_row(flat, file_val, group_val, sweep_val, channel_val, analysis_val, units_chan)


_OPTIONAL_EVENT_CSV_COLUMNS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("Fitted_Amplitude", ("event_fitted_amplitudes",)),
    ("Peak_Value", ("event_peaks", "spike_voltages")),
    ("Threshold_mV", ("thresholds",)),
    ("Overshoot_mV", ("overshoots",)),
    ("Summated_Peak", ("event_raw_summated_peaks",)),
    ("Peeled_Peak_Rest", ("event_peeled_rest_peaks",)),
    ("Summated_Time_s", ("event_raw_summated_times_s",)),
    ("Local_Baseline", ("event_baselines",)),
    ("Onset_Time_s", ("event_onset_times_s",)),
    ("End_Time_s", ("event_end_times_s",)),
    ("Stim_Onset_s", ("event_stim_onsets_s",)),
    ("Stim_To_Peak_ms", ("event_stim_to_peak_ms",)),
    ("Onset_To_Peak_ms", ("event_onset_to_peak_ms",)),
    ("Rise_Time_10_90_ms", ("event_rise_times_ms", "event_rise_times", "rise_times")),
    ("Tau_Rise_ms", ("event_tau_rise_ms",)),
    ("Decay_Time_90_10_ms", ("event_decay_times_ms", "event_decay_times", "decay_times")),
    ("Tau_Decay_ms", ("event_tau_decay_ms",)),
    ("Tau_Weighted_ms", ("event_tau_weighted_ms", "_event_tau_weighted_ms")),
    ("Tau_Fast_ms", ("event_tau_fast_ms",)),
    ("Tau_Slow_ms", ("event_tau_slow_ms",)),
    ("FWHM_ms", ("event_fwhm_ms", "half_widths")),
    ("Max_dVdt_Vs", ("max_dvdt", "max_dvdts")),
    ("Min_dVdt_Vs", ("min_dvdt", "min_dvdts")),
    ("fAHP_Depth_mV", ("fahp_depths",)),
    ("mAHP_Depth_mV", ("mahp_depths",)),
    ("ADP_Amplitude_mV", ("adp_amplitudes",)),
    ("AUC", ("event_aucs",)),
    ("Charge", ("event_charges",)),
)

_KNOWN_CURVE_FAMILIES: Tuple[Tuple[str, ...], ...] = (
    ("current_steps", "delta_vs", "steady_state_voltages", "baseline_voltages"),
    ("iv_currents", "iv_voltages"),
    (
        "current_steps",
        "frequencies",
        "window_frequencies",
        "instantaneous_isi_frequencies",
        "spike_counts",
        "adaptation_ratios",
        "broadening_indices",
    ),
    ("voltage_steps_mv", "current_responses", "conductance_values"),
    ("command_voltages_mv", "peak_currents_pa", "steady_currents_pa", "conductances_ns", "g_norm"),
    ("prepulse_voltages_mv", "test_currents", "availability_h"),
    ("prepulse_voltages_mv", "test_peak_currents_pa", "inactivation_norm"),
    ("ramp_voltage_mv", "ramp_current", "ramp_conductance"),
    ("pulse_numbers", "amplitudes_raw", "amplitudes_corrected", "amplitudes_norm", "ratios"),
    ("_nsfa_mean_i", "_nsfa_var_i", "_nsfa_fit_var"),
    ("mean_current_pa", "variance_pa2"),
    ("concentrations", "responses", "responses_norm"),
    ("sweep_indices", "rmp_per_sweep"),
    ("diary_times_s", "diary_amplitudes"),
    ("_dwell_log10_ms", "_dwell_sqrt_counts", "_dwell_fit_counts"),
    ("dwell_times_ms",),
    ("open_dwell_times_ms",),
    ("closed_dwell_times_ms",),
)


_SEPARATED_SPIKE_CSV_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("Peak_Value", "separated_spike_peaks"),
    ("Threshold_Value", "separated_spike_thresholds"),
    ("Amplitude", "separated_spike_amplitudes"),
    ("Half_Width_ms", "separated_spike_half_widths_ms"),
    ("Cut_Start_s", "separated_spike_cut_starts_s"),
    ("Shoulder_End_s", "separated_spike_shoulder_ends_s"),
    ("Stim_To_Peak_ms", "separated_spike_stim_to_peak_ms"),
    ("Falloff_Tau_ms", "separated_spike_falloff_taus_ms"),
    ("Spike_AUC", "separated_spike_aucs"),
)


def _coerce_1d_str_list(val: Any, expected_len: int) -> Optional[List[str]]:
    """Coerce *val* to a 1-D list of strings when its length matches *expected_len*."""
    if not isinstance(val, (list, tuple, np.ndarray)) or len(val) != expected_len:
        return None
    out = [str(x) for x in (val.tolist() if isinstance(val, np.ndarray) else val)]
    return out if any(bool(s) for s in out) else None


def _extract_event_array_source(row: Dict[str, Any]) -> Dict[str, Any]:
    """Gather discrete 1-D event/curve arrays from ``_raw_arrays``, ``metrics``, ``specific_data``, or *row*."""
    src: Dict[str, Any] = {}
    if isinstance(row.get("_raw_arrays"), dict):
        src.update(row["_raw_arrays"])
    metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
    if isinstance(metrics.get("_raw_arrays"), dict):
        for rk, rv in metrics["_raw_arrays"].items():
            src.setdefault(rk, rv)
    spec = row.get("specific_data") if isinstance(row.get("specific_data"), dict) else {}
    allowed_priv_prefixes = ("_event_", "_spike_", "_nsfa_", "_dwell_")
    for container in (metrics, spec, row):
        for k, v in container.items():
            if not isinstance(v, (list, tuple, np.ndarray)):
                continue
            ks = str(k)
            if ks.startswith("_") and ks.endswith("_raw") and len(ks) > 5:
                src.setdefault(ks[1:-4], v)
                continue
            if k in src or (ks.startswith("_") and not ks.startswith(allowed_priv_prefixes)):
                continue
            src[k] = v
    return src


def _resolve_per_item_trial_list(
    src: Dict[str, Any],
    row: Dict[str, Any],
    n_items: int,
    cand_keys: Tuple[str, ...],
) -> List[Any]:
    """Resolve 0-based per-event/per-spike trial indices of length *n_items*, falling back to scalar trial."""
    for ck in cand_keys:
        raw_t = src.get(ck)
        if isinstance(raw_t, (list, tuple, np.ndarray)) and len(raw_t) == n_items:
            try:
                return [int(x) for x in raw_t]
            except (TypeError, ValueError):
                return [str(x) for x in raw_t]
    scalar_tr = row.get("trial_index")
    if scalar_tr is None:
        scalar_tr = row.get("trial_index_used")
    fill_val: Any = "" if scalar_tr is None else scalar_tr
    return [fill_val] * n_items


def _coerce_1d_float_array(val: Any) -> Optional[np.ndarray]:
    """Convert *val* to a 1-D float ndarray, or None when empty/non-numeric."""
    if val is None or isinstance(val, (str, bytes, dict)):
        return None
    if not isinstance(val, (list, tuple, np.ndarray)):
        return None
    try:
        arr = np.asarray(val, dtype=float)
    except (TypeError, ValueError):
        return None
    if arr.ndim != 1 or arr.size == 0:
        return None
    return arr


class CSVExporter:
    """
    Handles export of data to CSV files.
    """

    def export_recording(self, recording: Recording, output_dir: Path) -> Tuple[int, int]:
        """
        Export all channels in a recording to individual CSV files.

        Args:
            recording: The Recording object to export.
            output_dir: Directory to save CSV files.

        Returns:
            Tuple of (success_count, error_count)
        """
        if not output_dir.exists():
            output_dir.mkdir(parents=True, exist_ok=True)

        import re as _re

        success_count = 0
        error_count = 0
        raw_src_str = str(recording.source_file)
        if "::" in raw_src_str:
            phys_part, proto_part = raw_src_str.split("::", 1)
            base_stem = f"{Path(phys_part).stem}_{proto_part}"
        else:
            base_stem = recording.source_file.stem
        source_stem = _re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base_stem).strip(" ._") or "recording"

        for chan_id, channel in recording.channels.items():
            n_trials = getattr(channel, "num_trials", len(channel.data_trials or []))
            if n_trials <= 0:
                continue

            chan_name_safe = _re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", str(chan_id)).strip(" ._") or "ch"
            chan_label = (channel.name or f"Ch_{chan_id}").replace(",", " ").strip()
            is_lazy = getattr(channel, "loader", None) is not None

            for trial_idx in range(n_trials):
                was_unloaded = is_lazy and (
                    trial_idx >= len(channel.data_trials or []) or channel.data_trials[trial_idx] is None
                )
                try:
                    trial_data = channel.get_data(trial_idx)
                    time_vec = channel.get_relative_time_vector(trial_idx)
                    if trial_data is None or time_vec is None or time_vec.shape != trial_data.shape:
                        log.error(f"Time/Data mismatch for {chan_id} trial {trial_idx}")
                        error_count += 1
                        continue

                    cols = [time_vec, trial_data]
                    header_cols = ["Time (s)", f"{chan_label} ({channel.units or 'unknown'})"]
                    cmds = getattr(channel, "current_data_trials", None) or []
                    if trial_idx < len(cmds) and cmds[trial_idx] is not None and len(cmds[trial_idx]) == len(time_vec):
                        cols.append(np.asarray(cmds[trial_idx], dtype=float))
                        c_unit = getattr(channel, "current_units", None) or "cmd"
                        header_cols.append(f"{chan_label}_cmd ({c_unit})")

                    data_to_save = np.column_stack(cols)
                    filename = f"{source_stem}_chan_{chan_name_safe}_trial_{trial_idx:03d}.csv"
                    filepath = output_dir / filename

                    np.savetxt(
                        filepath,
                        data_to_save,
                        delimiter=",",
                        header=",".join(header_cols),
                        comments="",
                        fmt="%.10g",
                        encoding="utf-8",
                    )

                    success_count += 1

                except Exception as e:
                    log.error(f"Failed to export CSV for {chan_id} trial {trial_idx}: {e}")
                    error_count += 1
                finally:
                    if was_unloaded and hasattr(channel, "evict_loaded_trial"):
                        channel.evict_loaded_trial(trial_idx)

        return success_count, error_count

    def export_analysis_results(  # noqa: C901
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
        analysis_config: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Export a list of analysis result dictionaries to a single CSV file.
        Handles nested dictionaries (e.g., 'summary_stats', 'parameters') by flattening them.

        A companion ``<stem>_provenance.json`` file is automatically written
        next to the CSV.  It records the Synaptipy version, timestamp, analysis
        parameters, and source file names so that results are fully reproducible.

        Args:
            results: List of result dictionaries.
            output_path: Path to save the CSV file.
            analysis_config: Optional dict of analysis configuration parameters
                to embed in the provenance record.

        Returns:
            True if successful, False otherwise.
        """
        if not results:
            log.warning("No results to export.")
            return False

        try:
            output_path = Path(output_path)
            log.debug(f"Writing {len(results)} analysis results to CSV: {output_path}")

            # Pre-flatten consolidated-module schema: {"module_used": ..., "metrics": {...}}
            # so that metric keys appear as top-level columns rather than a single "metrics" column.
            raw_input_results = list(results)

            def _pre_flatten(r: dict) -> dict:
                out = dict(r)
                out.pop("plot_payload", None)
                for sub_k in ("metrics", "specific_data"):
                    if isinstance(out.get(sub_k), dict):
                        for k, v in out.pop(sub_k).items():
                            if not str(k).startswith("_") and k != "plot_payload":
                                out.setdefault(k, v)
                return out

            results = [_pre_flatten(r) for r in results]

            # Determine all possible fields across all results
            all_fields = set()

            # First pass to identify all fields, including nested ones
            for result in results:
                for key, value in result.items():
                    if str(key).startswith("_") or key == "plot_payload":
                        continue
                    if isinstance(value, dict):
                        # For nested dictionaries, add flattened keys (skipping private _* keys)
                        for nested_key in value.keys():
                            if str(nested_key).startswith("_"):
                                continue
                            flat_key = f"{key}.{nested_key}"
                            all_fields.add(flat_key)
                    else:
                        all_fields.add(key)

            # Sort fields in a logical order
            # First, specify key fields that should appear first
            priority_fields = [
                "analysis_type",
                "source_file_name",
                "source_file_path",
                "data_source_used",
                "trial_index_used",
                "channel_id",
                "channel_name",
                "timestamp_saved",
            ]

            # Then add analysis-specific fields by type (common ones)
            rin_fields = [
                "Input Resistance (kOhm)",
                "Rin (MΩ)",
                "Input Conductance (nS)",
                "delta_mV",
                "ΔV (mV)",
                "delta_pA",
                "ΔI (pA)",
                "baseline_mean",
                "response_mean",
                "mode",
            ]

            baseline_fields = ["baseline_mean", "baseline_sd", "baseline_units", "calculation_method"]

            spike_fields = [
                "spike_count",
                "average_firing_rate_hz",
                "threshold",
                "threshold_units",
                "refractory_period_ms",
                "spike_times",
                "spike_amplitudes",
            ]

            event_fields = [
                "method",
                "parameters.direction",
                "parameters.filter",
                "parameters.prominence",
                "parameters.sampling_rate_hz",
                "summary_stats.count",
                "summary_stats.frequency_hz",
                "summary_stats.baseline_mean",
                "summary_stats.baseline_sd",
                "summary_stats.threshold",
                "summary_stats.mean_amplitude",
                "summary_stats.amplitude_sd",
                "summary_stats.mean_rise_time_ms",
                "summary_stats.rise_time_sd_ms",
                "summary_stats.mean_decay_half_time_ms",
                "summary_stats.decay_half_time_sd_ms",
            ]

            # Create ordered list of fields
            ordered_fields = priority_fields.copy()

            # Add analysis-specific fields from each type
            for field_list in [rin_fields, baseline_fields, spike_fields, event_fields]:
                for field in field_list:
                    if field in all_fields and field not in ordered_fields:
                        ordered_fields.append(field)

            # Add any remaining fields not already included
            for field in sorted(all_fields):
                if field not in ordered_fields:
                    ordered_fields.append(field)

            import pandas as pd

            # Process each result to handle nested dictionaries
            flat_results = []
            for result in results:
                # Create a flattened copy of the result
                flat_result = {}

                # Process each key-value pair in the result dictionary
                for key, value in result.items():
                    # Skip private/internal keys (used by GUI but not useful in CSV)
                    if str(key).startswith("_") or key == "plot_payload":
                        continue
                    if isinstance(value, dict):
                        # For nested dictionaries (like summary_stats or parameters)
                        for nested_key, nested_value in value.items():
                            if str(nested_key).startswith("_"):
                                continue
                            flat_key = f"{key}.{nested_key}"
                            if flat_key in ordered_fields:
                                flat_result[flat_key] = _sanitize_csv_value(nested_value, key=nested_key)
                    else:
                        if key in ordered_fields:
                            flat_result[key] = _sanitize_csv_value(value, key=key)

                flat_results.append(flat_result)

            # Convert to DataFrame
            df = pd.DataFrame(flat_results, columns=ordered_fields)

            # Replace empty strings with NaN for proper dropna
            df.replace("", pd.NA, inplace=True)

            # Key fix: Drop columns that are completely NA across all rows
            df.dropna(axis=1, how="all", inplace=True)

            # Ensure parent directory exists and create the CSV file
            output_path.parent.mkdir(parents=True, exist_ok=True)
            safe_df = sanitize_dataframe_for_csv(df)
            safe_df.to_csv(output_path, index=False, encoding="utf-8", na_rep="")

            log.info(f"Successfully exported {len(results)} analysis results to {output_path}")

            # --- Write provenance JSON & optional per-event / curve / cleaned-trace companions ---
            self._write_provenance(
                csv_path=output_path,
                results=results,
                analysis_config=analysis_config,
            )
            self.export_events(raw_input_results, output_path)
            self.export_curves(raw_input_results, output_path)
            self.export_all_cleaned_event_traces(raw_input_results, output_path)

            return True

        except Exception as e:
            log.error(f"Failed to export analysis results: {e}", exc_info=True)
            return False

    # ------------------------------------------------------------------
    def _write_provenance(
        self,
        csv_path: Path,
        results: List[Dict[str, Any]],
        analysis_config: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Write a companion ``<stem>_provenance.json`` next to *csv_path*.

        The file is intentionally human-readable (indent=2) and contains:

        - ``synaptipy_version`` – package version string
        - ``timestamp_utc``     – ISO-8601 export timestamp (UTC)
        - ``csv_file``          – basename of the exported CSV
        - ``source_files``      – list of unique source file names extracted
          from the result rows (``source_file_name`` key)
        - ``analysis_config``   – the caller-supplied config dict (or ``{}``
          when not provided)
        - ``analysis_types``    – list of unique ``analysis_type`` values found
          in the result rows
        """
        provenance_path = csv_path.with_name(csv_path.stem + "_provenance.json")

        # Collect unique source file names and analysis types across GUI and Batch schemas
        source_files = sorted(
            {
                str(r.get("source_file_name") or r.get("file_name") or r.get("file") or "")
                for r in results
                if isinstance(r, dict) and (r.get("source_file_name") or r.get("file_name") or r.get("file"))
            }
        )
        analysis_types = sorted(
            {
                str(r.get("analysis_type") or r.get("analysis") or r.get("analysis_name") or "")
                for r in results
                if isinstance(r, dict) and (r.get("analysis_type") or r.get("analysis") or r.get("analysis_name"))
            }
        )

        provenance: Dict[str, Any] = {
            "synaptipy_version": _SYNAPTIPY_VERSION,
            "timestamp_utc": datetime.now(tz=timezone.utc).isoformat(),
            "csv_file": csv_path.name,
            "source_files": source_files,
            "analysis_types": analysis_types,
            "analysis_config": analysis_config or {},
            "dependencies": _get_dependency_versions(),
        }

        try:
            with open(provenance_path, "w", encoding="utf-8") as fh:
                json.dump(provenance, fh, indent=2, default=str)
            log.info("Provenance wrote to %s", provenance_path)
        except Exception as exc:
            log.warning("Could not write provenance JSON: %s", exc)

    def export_tidy(
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
        analysis_config: Optional[Dict[str, Any]] = None,
        file_col: str = "file",
        group_col: str = "group",
    ) -> bool:
        """Export analysis results in tidy (long-format) CSV.

        Each row represents one ``(File, Group, Sweep, Metric, Value, Unit)``
        observation.  This layout is directly compatible with R ``tidyverse``,
        Python ``seaborn``/``pandas``, MATLAB, and Origin for statistical
        analysis and plotting.

        Scalar result values are pivoted from the wide-format rows produced
        by ``export_analysis_results``.  Private keys (starting with ``_``)
        and non-scalar values (lists, arrays) are skipped.

        A companion ``<stem>_provenance.json`` is written alongside the CSV.

        Parameters
        ----------
        results : list of dict
            Wide-format result rows, as produced by
            ``BatchAnalysisEngine.run_batch``.
        output_path : Path
            Destination CSV path.
        analysis_config : dict, optional
            Analysis configuration embedded in the provenance record.
        file_col : str
            Key in each result dict that carries the source file name
            (default ``"file"``; also tries ``"file_name"`` and
            ``"source_file_name"`` as fallbacks).
        group_col : str
            Key in each result dict that carries the experimental group label
            (default ``"group"``; falls back to empty string when absent).

        Returns
        -------
        bool
            ``True`` on success, ``False`` on failure.
        """
        if not results:
            log.warning("export_tidy: no results to export.")
            return False

        try:
            import csv as _csv

            _file_keys = [file_col, "file_name", "source_file_name", "file"]
            _group_keys = [group_col, "group"]

            tidy_rows: List[Dict[str, Any]] = []
            for row in results:
                tidy_rows.extend(_tidy_row_to_long(row, _file_keys, _group_keys))

            if not tidy_rows:
                log.warning("export_tidy: no scalar metrics found; writing empty file.")

            output_path.parent.mkdir(parents=True, exist_ok=True)
            safe_tidy = _sanitize_dict_rows_for_csv(tidy_rows)
            with open(output_path, "w", newline="", encoding="utf-8") as fh:
                writer = _csv.DictWriter(
                    fh,
                    fieldnames=["File", "Group", "Channel", "Sweep", "Analysis", "Metric", "Value", "Unit"],
                )
                writer.writeheader()
                writer.writerows(safe_tidy)

            log.info("export_tidy: wrote %d rows to %s", len(tidy_rows), output_path)

            self._write_provenance(
                csv_path=output_path,
                results=results,
                analysis_config=analysis_config,
            )
            return True

        except Exception as exc:
            log.error("export_tidy failed: %s", exc, exc_info=True)
            return False

    @staticmethod
    def _collect_separated_spike_rows_from_result(row: Dict[str, Any], active_opt: List[str]) -> List[Dict[str, Any]]:
        """Extract per-spike rows from one analysis result dictionary."""
        src = _extract_event_array_source(row)
        sp_times = _coerce_1d_float_array(src.get("separated_spike_times"))
        if sp_times is None or len(sp_times) == 0:
            return []

        file_val = row.get("file_name") or row.get("source_file_name") or row.get("file") or ""
        chan_val = row.get("channel_name") or row.get("channel") or row.get("channel_id") or ""
        n_sp = len(sp_times)
        trial_list = _resolve_per_item_trial_list(src, row, n_sp, ("separated_spike_trial_indices",))

        opt_cols: Dict[str, np.ndarray] = {}
        for col_n, src_k in _SEPARATED_SPIKE_CSV_COLUMNS:
            cand = _coerce_1d_float_array(src.get(src_k))
            if cand is not None and len(cand) == n_sp and np.any(np.isfinite(cand)):
                opt_cols[col_n] = cand
                if col_n not in active_opt:
                    active_opt.append(col_n)

        out_rows: List[Dict[str, Any]] = []
        for sp_i in range(n_sp):
            sp_dict: Dict[str, Any] = {
                "File": file_val,
                "Channel": chan_val,
                "Trial": trial_list[sp_i],
                "Spike_Index": sp_i,
                "Entity_Type": "spike",
                "Time_s": float(sp_times[sp_i]),
            }
            for col_n, col_arr in opt_cols.items():
                sp_dict[col_n] = float(col_arr[sp_i])
            out_rows.append(sp_dict)
        return out_rows

    def export_separated_spikes(
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
    ) -> bool:
        """Write ``<stem>_spikes.csv`` with independent Spike identities when separated spikes exist."""
        import csv as _csv

        spikes_path = output_path.with_name(output_path.stem + "_spikes.csv")
        base_fields = ["File", "Channel", "Trial", "Spike_Index", "Entity_Type", "Time_s"]
        active_opt: List[str] = []
        spike_rows: List[Dict[str, Any]] = []

        for row in results:
            if isinstance(row, dict):
                spike_rows.extend(self._collect_separated_spike_rows_from_result(row, active_opt))

        if not spike_rows:
            return False

        ordered_opt = [c for c, _ in _SEPARATED_SPIKE_CSV_COLUMNS if c in active_opt]
        fieldnames = base_fields + ordered_opt
        try:
            spikes_path.parent.mkdir(parents=True, exist_ok=True)
            safe_spikes = _sanitize_dict_rows_for_csv(spike_rows)
            with open(spikes_path, "w", newline="", encoding="utf-8") as fh:
                writer = _csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(safe_spikes)
            log.info("export_separated_spikes: wrote %d spike rows to %s", len(spike_rows), spikes_path)
            return True
        except Exception as exc:
            log.error("export_separated_spikes failed: %s", exc, exc_info=True)
            return False

    @staticmethod
    def _match_known_curve_family(src: Dict[str, Any]) -> List[Tuple[str, np.ndarray]]:
        """Match *src* against known multi-sweep/diary/dwell curve column families."""
        for fam in _KNOWN_CURVE_FAMILIES:
            anchor = _coerce_1d_float_array(src.get(fam[0]))
            if anchor is None:
                continue
            n_pts = len(anchor)
            matched = [(fam[0], anchor)]
            for k in fam[1:]:
                arr = _coerce_1d_float_array(src.get(k))
                if arr is not None and len(arr) == n_pts:
                    matched.append((k, arr))
            if len(matched) >= 2 or (len(fam) == 1 and n_pts >= 1):
                return matched
        return []

    @staticmethod
    def _extract_aligned_curve_arrays(row: Dict[str, Any]) -> List[Tuple[str, np.ndarray]]:
        """Return equal-length 1-D curve or dwell-time arrays from *row* across GUI, Batch, and Headless schemas."""
        raw = row.get("_raw_arrays")
        if not isinstance(raw, dict) and isinstance(row.get("metrics"), dict):
            raw = row["metrics"].get("_raw_arrays")
        event_keys = (
            "event_times",
            "peak_times",
            "spike_times",
            "separated_spike_times",
            "event_trial_indices",
            "spike_trial_indices",
        )
        if isinstance(raw, dict) and raw and not any(k in raw for k in event_keys):
            arrays = [
                (str(key), arr)
                for key, val in raw.items()
                if (not str(key).startswith("_") or str(key).startswith(("_dwell_", "_nsfa_")))
                and (arr := _coerce_1d_float_array(val)) is not None
            ]
            if arrays:
                n_pts = len(arrays[0][1])
                return [(k, a) for k, a in arrays if len(a) == n_pts]

        src = _extract_event_array_source(row)
        if src:
            known = CSVExporter._match_known_curve_family(src)
            if known:
                return known
        return []

    @staticmethod
    def _collect_curve_rows_from_result(row: Dict[str, Any], col_order: List[str]) -> List[Dict[str, Any]]:
        """Extract aligned 1-D curve or dwell-time rows from *row*."""
        aligned = CSVExporter._extract_aligned_curve_arrays(row)
        if not aligned:
            return []
        n_pts = len(aligned[0][1])
        for k, _ in aligned:
            if k not in col_order:
                col_order.append(k)

        file_val = row.get("file_name") or row.get("source_file_name") or row.get("file") or ""
        chan_val = row.get("channel_name") or row.get("channel") or row.get("channel_id") or ""
        raw_tr = row.get("trial_index", row.get("trial_index_used", ""))
        trial_val = "" if raw_tr is None else raw_tr
        ana_val = row.get("analysis") or row.get("analysis_type") or row.get("analysis_name") or ""

        rows_out: List[Dict[str, Any]] = []
        for idx in range(n_pts):
            item: Dict[str, Any] = {
                "File": file_val,
                "Channel": chan_val,
                "Trial": trial_val,
                "Analysis": ana_val,
                "Point_Index": idx,
            }
            for k, a in aligned:
                k_low = k.lower()
                sig = (
                    _TIME_SIG_FIGS
                    if (_is_high_precision_time_key(k) or "time" in k_low or "dwell" in k_low)
                    else _SIG_FIGS
                )
                item[k] = _round_sig(float(a[idx]), sig=sig) if np.isfinite(a[idx]) else ""
            rows_out.append(item)
        return rows_out

    def export_curves(
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
    ) -> bool:
        """Write ``<stem>_curves.csv`` for aligned 1-D curve, diary, variance-mean, or dwell-time ``_raw_arrays``."""
        import csv as _csv

        curves_path = Path(output_path).with_name(Path(output_path).stem + "_curves.csv")
        base_fields = ["File", "Channel", "Trial", "Analysis", "Point_Index"]
        col_order: List[str] = []
        curve_rows: List[Dict[str, Any]] = []

        for row in results:
            if isinstance(row, dict):
                curve_rows.extend(self._collect_curve_rows_from_result(row, col_order))

        if not curve_rows:
            return False

        fieldnames = base_fields + col_order
        try:
            curves_path.parent.mkdir(parents=True, exist_ok=True)
            safe_curves = _sanitize_dict_rows_for_csv(curve_rows)
            with open(curves_path, "w", newline="", encoding="utf-8") as fh:
                writer = _csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(safe_curves)
            log.info("export_curves: wrote %d curve/dwell rows to %s", len(curve_rows), curves_path)
            return True
        except Exception as exc:
            log.error("export_curves failed: %s", exc, exc_info=True)
            return False

    def export_cleaned_event_trace(
        self,
        result_or_metrics: Dict[str, Any],
        output_path: Path,
    ) -> bool:
        """Write ``<stem>_cleaned_trace.csv`` containing spike-tail-subtracted and sharp-vertical-cut traces."""
        if not isinstance(result_or_metrics, dict):
            return False
        bundle = result_or_metrics.get("_cleaned_trace_bundle")
        if bundle is None and isinstance(result_or_metrics.get("metrics"), dict):
            bundle = result_or_metrics["metrics"].get("_cleaned_trace_bundle")
        if bundle is None and isinstance(result_or_metrics.get("plot_payload"), dict):
            bundle = result_or_metrics["plot_payload"].get("_cleaned_trace_bundle")
        if not isinstance(bundle, dict) or len(bundle.get("time_s", ())) == 0:
            return False

        out_p = Path(output_path)
        trace_path = (
            out_p if out_p.stem.endswith("_cleaned_trace") else out_p.with_name(out_p.stem + "_cleaned_trace.csv")
        )
        try:
            t_s = np.asarray(bundle["time_s"], dtype=float)
            raw_v = np.asarray(bundle["raw_trace"], dtype=float)
            bl_v = np.asarray(bundle["baseline_trace"], dtype=float)
            tail_sub_v = np.asarray(bundle["spike_tail_subtracted_trace"], dtype=float)
            sharp_cut_v = np.asarray(bundle["sharp_vertical_cut_trace"], dtype=float)
            aligned_v = np.asarray(bundle["extracted_events_baseline_aligned"], dtype=float)
            sp_mask = np.asarray(bundle["spike_mask"], dtype=float)
            header = (
                "Time_s,Raw_Trace,Baseline_Trace,Spike_Tail_Subtracted_Trace,"
                "Sharp_Vertical_Cut_Trace,Extracted_Events_Baseline_Aligned,Spike_Mask"
            )
            fmt_spec = ["%.10g", "%.8g", "%.8g", "%.8g", "%.8g", "%.8g", "%d"]
            chunk_rows = 65_536
            n_rows = len(t_s)
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            with open(trace_path, "wb") as fh:
                fh.write((header + "\n").encode("utf-8"))
                for start in range(0, n_rows, chunk_rows):
                    end = min(n_rows, start + chunk_rows)
                    chunk_mat = np.column_stack(
                        (
                            t_s[start:end],
                            raw_v[start:end],
                            bl_v[start:end],
                            tail_sub_v[start:end],
                            sharp_cut_v[start:end],
                            aligned_v[start:end],
                            sp_mask[start:end],
                        )
                    )
                    np.savetxt(fh, chunk_mat, delimiter=",", fmt=fmt_spec)
            log.info("export_cleaned_event_trace: wrote %d samples to %s", n_rows, trace_path)
            return True
        except Exception as exc:
            log.error("export_cleaned_event_trace failed: %s", exc, exc_info=True)
            return False

    def export_events(  # noqa: C901
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
    ) -> bool:
        """Write relational per-event (``<stem>_events.csv``) and separated per-spike (``<stem>_spikes.csv``) CSVs."""
        import csv as _csv

        wrote_spikes = self.export_separated_spikes(results, Path(output_path))
        events_path = Path(output_path).with_name(Path(output_path).stem + "_events.csv")
        base_fields = ["File", "Channel", "Trial", "Event_Index", "Time_s", "Amplitude"]
        has_entity_types = False
        active_optional: List[str] = []

        event_rows: List[Dict[str, Any]] = []
        for row in results:
            if not isinstance(row, dict):
                continue
            src = _extract_event_array_source(row)
            if not src:
                continue

            auc_ref = _coerce_1d_float_array(src.get("event_aucs"))
            t_cands = ("peak_times", "event_times", "spike_times")
            times_arr = None
            if auc_ref is not None:
                for tk in t_cands:
                    cand = _coerce_1d_float_array(src.get(tk))
                    if cand is not None and len(cand) == len(auc_ref):
                        times_arr = cand
                        break
            if times_arr is None:
                for tk in ("event_times", "peak_times", "spike_times"):
                    cand = _coerce_1d_float_array(src.get(tk))
                    if cand is not None:
                        times_arr = cand
                        break

            amps_arr = None
            for ak in ("event_local_amplitudes", "event_amplitudes", "spike_amplitudes", "amplitudes"):
                cand = _coerce_1d_float_array(src.get(ak))
                if cand is not None and (times_arr is None or len(cand) == len(times_arr)):
                    amps_arr = cand
                    break

            if times_arr is None and amps_arr is None:
                continue

            file_val = row.get("file_name") or row.get("source_file_name") or row.get("file") or ""
            chan_val = row.get("channel_name") or row.get("channel") or row.get("channel_id") or ""

            t_vec = times_arr if times_arr is not None else np.array([], dtype=float)
            a_vec = amps_arr if amps_arr is not None else np.full(len(t_vec), np.nan)
            n_events = max(len(t_vec), len(a_vec))
            trial_list = _resolve_per_item_trial_list(
                src,
                row,
                n_events,
                (
                    "event_trial_indices",
                    "_event_trial_indices",
                    "_event_trials",
                    "spike_trial_indices",
                    "_spike_trials",
                    "trial_indices",
                ),
            )
            type_list = _coerce_1d_str_list(src.get("event_types"), n_events)
            if type_list is not None:
                has_entity_types = True

            opt_arrays: Dict[str, np.ndarray] = {}
            for col_name, cand_keys in _OPTIONAL_EVENT_CSV_COLUMNS:
                for ck in cand_keys:
                    cand = _coerce_1d_float_array(src.get(ck))
                    if cand is not None and len(cand) == n_events and np.any(np.isfinite(cand)):
                        opt_arrays[col_name] = cand
                        if col_name not in active_optional:
                            active_optional.append(col_name)
                        break

            for evt_idx in range(n_events):
                t_val = float(t_vec[evt_idx]) if evt_idx < len(t_vec) else float("nan")
                a_val = float(a_vec[evt_idx]) if evt_idx < len(a_vec) else float("nan")
                evt_dict: Dict[str, Any] = {
                    "File": file_val,
                    "Channel": chan_val,
                    "Trial": trial_list[evt_idx],
                    "Event_Index": evt_idx,
                    "Time_s": t_val,
                    "Amplitude": a_val,
                }
                if type_list is not None:
                    evt_dict["Entity_Type"] = type_list[evt_idx]
                for col_name, col_arr in opt_arrays.items():
                    evt_dict[col_name] = float(col_arr[evt_idx])
                event_rows.append(evt_dict)

        if not event_rows:
            log.info("export_events: no event arrays found in results; events file not written.")
            return wrote_spikes

        ordered_opt = [c for c, _ in _OPTIONAL_EVENT_CSV_COLUMNS if c in active_optional]
        type_cols = ["Entity_Type"] if has_entity_types else []
        fieldnames = base_fields + type_cols + ordered_opt
        try:
            events_path.parent.mkdir(parents=True, exist_ok=True)
            safe_events = _sanitize_dict_rows_for_csv(event_rows)
            with open(events_path, "w", newline="", encoding="utf-8") as fh:
                writer = _csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(safe_events)
            log.info("export_events: wrote %d event rows to %s", len(event_rows), events_path)
            return True
        except Exception as exc:
            log.error("export_events failed: %s", exc, exc_info=True)
            return False

    @staticmethod
    def _collect_prism_groups(
        results: List[Dict[str, Any]],
        metric: str,
        fallbacks: List[str],
        aggregate_by_file: bool,
    ) -> Tuple[List[str], Dict[str, List[float]]]:
        """Collect finite metric values grouped by condition (optionally averaged per file)."""
        from collections import defaultdict

        groups: Dict[str, List[float]] = defaultdict(list)
        file_buckets: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
        group_order: List[str] = []
        for idx, row in enumerate(results):
            grp = _prism_get_group(row, fallbacks)
            val = _prism_get_value(row, metric)
            if val is None:
                continue
            if grp not in group_order:
                group_order.append(grp)
            if aggregate_by_file:
                f_id = str(row.get("source_file_name") or row.get("file_name") or row.get("file") or f"row_{idx}")
                file_buckets[grp][f_id].append(val)
            else:
                groups[grp].append(val)
        if aggregate_by_file:
            for grp in group_order:
                groups[grp] = [float(np.mean(vals)) for vals in file_buckets[grp].values() if vals]
        return group_order, groups

    def export_to_prism_format(
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
        metric: str,
        group_by_key: str = "Condition",
        aggregate_by_file: bool = False,
    ) -> bool:
        """Export one scalar metric in GraphPad Prism grouped-column format.

        When *aggregate_by_file* is True, sweeps belonging to the same source
        recording within each group are averaged into a single biological-replicate
        mean prior to export to avoid sweep-level pseudoreplication.
        """
        if not results:
            log.warning("export_to_prism_format: no results provided.")
            return False

        import csv as _csv

        _group_fallbacks = [group_by_key, "group", "source_file_name", "file_name", "file"]
        group_order, groups = self._collect_prism_groups(results, metric, _group_fallbacks, aggregate_by_file)

        if not group_order:
            log.warning("export_to_prism_format: metric '%s' not found in any result row.", metric)
            return False

        max_n = max(len(groups[g]) for g in group_order)
        padded: Dict[str, List[Any]] = {}
        for g in group_order:
            vals: List[Any] = [_round_sig(v) for v in groups[g]]
            vals += [""] * (max_n - len(vals))
            padded[g] = vals

        import re as _re

        safe_metric = _re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", metric.replace("/", "-")).strip(" ._") or "metric"
        prism_path = Path(output_path).with_name(f"{Path(output_path).stem}_prism_{safe_metric}.csv")

        try:
            prism_path.parent.mkdir(parents=True, exist_ok=True)
            safe_group_map = {g: str(neutralize_csv_formula_cell(g)) for g in group_order}
            safe_headers = [safe_group_map[g] for g in group_order]
            with open(prism_path, "w", newline="", encoding="utf-8") as fh:
                writer = _csv.DictWriter(fh, fieldnames=safe_headers)
                writer.writeheader()
                for i in range(max_n):
                    writer.writerow({safe_group_map[g]: padded[g][i] for g in group_order})

            log.info(
                "export_to_prism_format: wrote %d groups x %d rows to %s",
                len(group_order),
                max_n,
                prism_path,
            )

            self._write_provenance(
                csv_path=prism_path,
                results=results,
                analysis_config={
                    "metric": metric,
                    "group_by_key": group_by_key,
                    "aggregate_by_file": aggregate_by_file,
                },
            )
            return True

        except Exception as exc:
            log.error("export_to_prism_format failed: %s", exc, exc_info=True)
            return False

    def export_all_cleaned_event_traces(
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
    ) -> bool:
        """Write ``<stem>_cleaned_trace.csv`` sidecar(s) for any result row carrying ``_cleaned_trace_bundle``."""
        out_p = Path(output_path)
        rows_with_trace: List[Dict[str, Any]] = []
        for row in results:
            if not isinstance(row, dict):
                continue
            has_b = row.get("_cleaned_trace_bundle") is not None
            if not has_b and isinstance(row.get("metrics"), dict):
                has_b = row["metrics"].get("_cleaned_trace_bundle") is not None
            if not has_b and isinstance(row.get("plot_payload"), dict):
                has_b = row["plot_payload"].get("_cleaned_trace_bundle") is not None
            if has_b:
                rows_with_trace.append(row)
        if not rows_with_trace:
            return False
        if len(rows_with_trace) == 1:
            return self.export_cleaned_event_trace(rows_with_trace[0], out_p)
        wrote_any = False
        for idx, row in enumerate(rows_with_trace):
            target = out_p.with_name(f"{out_p.stem}_row{idx:03d}_cleaned_trace.csv")
            if self.export_cleaned_event_trace(row, target):
                wrote_any = True
        return wrote_any

    @staticmethod
    def _resolve_primary_event_times_and_amps(
        src: Dict[str, Any],
    ) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
        """Locate aligned primary ``(times_arr, amps_arr)`` vectors inside *src*."""
        auc_ref = _coerce_1d_float_array(src.get("event_aucs"))
        times_arr = None
        if auc_ref is not None:
            for tk in ("peak_times", "event_times", "spike_times"):
                cand = _coerce_1d_float_array(src.get(tk))
                if cand is not None and len(cand) == len(auc_ref):
                    times_arr = cand
                    break
        if times_arr is None:
            for tk in ("event_times", "peak_times", "spike_times"):
                cand = _coerce_1d_float_array(src.get(tk))
                if cand is not None:
                    times_arr = cand
                    break
        amps_arr = None
        for ak in ("event_local_amplitudes", "event_amplitudes", "spike_amplitudes"):
            cand = _coerce_1d_float_array(src.get(ak))
            if cand is not None and (times_arr is None or len(cand) == len(times_arr)):
                amps_arr = cand
                break
        return times_arr, amps_arr

    @staticmethod
    def _extract_single_row_events(
        row: Dict[str, Any],
        active_optional: List[str],
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Extract event/AP breakdown dictionaries from one result row."""
        src = _extract_event_array_source(row)
        if not src:
            return [], False
        times_arr, amps_arr = CSVExporter._resolve_primary_event_times_and_amps(src)
        if times_arr is None and amps_arr is None:
            return [], False

        file_val = row.get("file_name") or row.get("source_file_name") or row.get("file") or ""
        chan_val = row.get("channel_name") or row.get("channel") or row.get("channel_id") or ""
        t_vec = times_arr if times_arr is not None else np.array([], dtype=float)
        a_vec = amps_arr if amps_arr is not None else np.full(len(t_vec), np.nan)
        n_events = max(len(t_vec), len(a_vec))
        trial_list = _resolve_per_item_trial_list(
            src, row, n_events, ("event_trial_indices", "spike_trial_indices", "trial_indices")
        )
        type_list = _coerce_1d_str_list(src.get("event_types"), n_events)
        opt_arrays = CSVExporter._collect_optional_event_arrays(src, n_events, active_optional)

        out_rows: List[Dict[str, Any]] = []
        for evt_idx in range(n_events):
            evt_dict: Dict[str, Any] = {
                "File": file_val,
                "Channel": chan_val,
                "Trial": trial_list[evt_idx],
                "Event_Index": evt_idx,
                "Time_s": float(t_vec[evt_idx]) if evt_idx < len(t_vec) else float("nan"),
                "Amplitude": float(a_vec[evt_idx]) if evt_idx < len(a_vec) else float("nan"),
            }
            if type_list is not None:
                evt_dict["Entity_Type"] = type_list[evt_idx]
            for col_name, col_arr in opt_arrays.items():
                evt_dict[col_name] = float(col_arr[evt_idx])
            out_rows.append(evt_dict)
        return out_rows, bool(type_list is not None)

    @staticmethod
    def _collect_optional_event_arrays(
        src: Dict[str, Any],
        n_events: int,
        active_optional: List[str],
    ) -> Dict[str, np.ndarray]:
        """Collect finite optional per-event arrays of length *n_events*."""
        opt_arrays: Dict[str, np.ndarray] = {}
        for col_name, cand_keys in _OPTIONAL_EVENT_CSV_COLUMNS:
            for ck in cand_keys:
                cand = _coerce_1d_float_array(src.get(ck))
                if cand is not None and len(cand) == n_events and np.any(np.isfinite(cand)):
                    opt_arrays[col_name] = cand
                    if col_name not in active_optional:
                        active_optional.append(col_name)
                    break
        return opt_arrays

    def build_events_dataframe(self, results: List[Dict[str, Any]]) -> Any:
        """Build a clean DataFrame of per-event/per-spike kinetic rows, or an empty DataFrame."""
        import pandas as pd

        active_optional: List[str] = []
        has_types = False
        event_rows: List[Dict[str, Any]] = []
        for row in results:
            if isinstance(row, dict):
                sub_rows, row_has_types = self._extract_single_row_events(row, active_optional)
                event_rows.extend(sub_rows)
                has_types = has_types or row_has_types
        if not event_rows:
            return pd.DataFrame()
        base_fields = ["File", "Channel", "Trial", "Event_Index", "Time_s", "Amplitude"]
        type_cols = ["Entity_Type"] if has_types else []
        ordered_opt = [c for c, _ in _OPTIONAL_EVENT_CSV_COLUMNS if c in active_optional]
        return pd.DataFrame(event_rows, columns=base_fields + type_cols + ordered_opt)

    def build_separated_spikes_dataframe(self, results: List[Dict[str, Any]]) -> Any:
        """Build a clean DataFrame of separated spikes, or an empty DataFrame."""
        import pandas as pd

        active_opt: List[str] = []
        spike_rows: List[Dict[str, Any]] = []
        for row in results:
            if isinstance(row, dict):
                spike_rows.extend(self._collect_separated_spike_rows_from_result(row, active_opt))
        if not spike_rows:
            return pd.DataFrame()
        ordered_opt = [c for c, _ in _SEPARATED_SPIKE_CSV_COLUMNS if c in active_opt]
        cols = ["File", "Channel", "Trial", "Spike_Index", "Entity_Type", "Time_s"] + ordered_opt
        return pd.DataFrame(spike_rows, columns=cols)

    def build_curves_dataframe(self, results: List[Dict[str, Any]]) -> Any:
        """Build a clean DataFrame of aligned curve/dwell rows, or an empty DataFrame."""
        import pandas as pd

        col_order: List[str] = []
        curve_rows: List[Dict[str, Any]] = []
        for row in results:
            if isinstance(row, dict):
                curve_rows.extend(self._collect_curve_rows_from_result(row, col_order))
        if not curve_rows:
            return pd.DataFrame()
        cols = ["File", "Channel", "Trial", "Analysis", "Point_Index"] + col_order
        return pd.DataFrame(curve_rows, columns=cols)

    @staticmethod
    def _pre_flatten_result_row(row: Dict[str, Any]) -> Dict[str, Any]:
        """Flatten nested ``metrics`` and ``specific_data`` while stripping private keys and ``plot_payload``."""
        out = {k: v for k, v in row.items() if not str(k).startswith("_") and k != "plot_payload"}
        for sub_k in ("metrics", "specific_data"):
            if isinstance(out.get(sub_k), dict):
                for k, v in out.pop(sub_k).items():
                    if not str(k).startswith("_") and k != "plot_payload":
                        out.setdefault(k, v)
        return out

    @staticmethod
    def _order_wide_columns(all_fields: set) -> List[str]:
        """Order identity and scientific metric columns first, pushing protocol/plumbing metadata right."""
        lead_priority = [
            "file_name",
            "source_file_name",
            "file",
            "channel",
            "channel_name",
            "channel_id",
            "scope",
            "data_source_used",
            "trial_index",
            "trial_index_used",
            "analysis",
            "analysis_type",
            "analysis_name",
        ]
        trailing_plumbing = {
            "file_path",
            "source_file_path",
            "protocol_family",
            "protocol_fingerprint",
            "protocol_source",
            "protocol_status",
            "protocol_assignment_id",
            "segment_start_s",
            "segment_end_s",
            "recording_duration_s",
            "analyzed_trial_indices",
            "average_alignment_method",
            "included_trial_indices",
            "excluded_trial_indices",
            "qc_summary",
            "contributor_count",
            "aggregation_policy",
            "trial_count_analyzed",
            "analysis_result_schema_version",
            "analysis_result_warnings",
            "schema_version",
            "module_used",
            "io_time_s",
            "compute_time_s",
            "batch_timestamp",
            "timestamp_saved",
        }
        ordered = [f for f in lead_priority if f in all_fields]
        for f in sorted(all_fields):
            if f not in ordered and f not in trailing_plumbing:
                ordered.append(f)
        for f in sorted(all_fields):
            if f not in ordered:
                ordered.append(f)
        return ordered

    @staticmethod
    def _sanitize_wide_row(row: Dict[str, Any], all_fields: set) -> Dict[str, Any]:
        """Flatten one pre-flattened row into sanitized dot-keyed wide columns and record keys into *all_fields*."""
        flat_r: Dict[str, Any] = {}
        for k, v in row.items():
            if isinstance(v, dict):
                for nk, nv in v.items():
                    if not str(nk).startswith("_"):
                        fk = f"{k}.{nk}"
                        all_fields.add(fk)
                        flat_r[fk] = _sanitize_csv_value(nv, key=nk)
            else:
                all_fields.add(k)
                flat_r[k] = _sanitize_csv_value(v, key=k)
        return flat_r

    def build_wide_dataframe(self, results: List[Dict[str, Any]]) -> Any:
        """Build a clean, rounded, science-first wide DataFrame from *results*."""
        import pandas as pd

        if not results:
            return pd.DataFrame()
        pre_flat = [self._pre_flatten_result_row(r) for r in results if isinstance(r, dict)]
        all_fields: set = set()
        flat_rows = [self._sanitize_wide_row(row, all_fields) for row in pre_flat]
        ordered = self._order_wide_columns(all_fields)
        df = pd.DataFrame(flat_rows, columns=ordered)
        df.replace("", pd.NA, inplace=True)
        df.dropna(axis=1, how="all", inplace=True)
        return df

    def build_tidy_dataframe(
        self,
        results: List[Dict[str, Any]],
        file_col: str = "file",
        group_col: str = "group",
    ) -> Any:
        """Build a tidy long-format DataFrame (`File, Group, Channel, Sweep, Analysis, Metric, Value, Unit`)."""
        import pandas as pd

        cols = ["File", "Group", "Channel", "Sweep", "Analysis", "Metric", "Value", "Unit"]
        if not results:
            return pd.DataFrame(columns=cols)
        f_keys = [file_col, "file_name", "source_file_name", "file"]
        g_keys = [group_col, "group", "Condition"]
        tidy_rows: List[Dict[str, Any]] = []
        for row in results:
            if isinstance(row, dict):
                tidy_rows.extend(_tidy_row_to_long(row, f_keys, g_keys))
        return pd.DataFrame(tidy_rows, columns=cols)

    def build_provenance_dataframe(
        self,
        target_path: Path,
        results: List[Dict[str, Any]],
        analysis_config: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Build a two-column (`Field`, `Value`) provenance DataFrame for multi-sheet Excel workbooks."""
        import pandas as pd

        src_files = sorted(
            {
                str(r.get("source_file_name") or r.get("file_name") or r.get("file") or "")
                for r in results
                if isinstance(r, dict) and (r.get("source_file_name") or r.get("file_name") or r.get("file"))
            }
        )
        ana_types = sorted(
            {
                str(r.get("analysis_type") or r.get("analysis") or r.get("analysis_name") or "")
                for r in results
                if isinstance(r, dict) and (r.get("analysis_type") or r.get("analysis") or r.get("analysis_name"))
            }
        )
        records = [
            ("synaptipy_version", _SYNAPTIPY_VERSION),
            ("timestamp_utc", datetime.now(tz=timezone.utc).isoformat()),
            ("export_file", Path(target_path).name),
            ("row_count", len(results)),
            ("source_files", json.dumps(src_files)),
            ("analysis_types", json.dumps(ana_types)),
            ("analysis_config", json.dumps(analysis_config or {}, default=str)),
            ("dependencies", json.dumps(_get_dependency_versions())),
        ]
        return pd.DataFrame(records, columns=["Field", "Value"])

    def export_xlsx(
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
        analysis_config: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Export a multi-sheet ``.xlsx`` (`Summary`, `Tidy`, `Events`, `Spikes`, `Curves`, `Provenance`)."""
        if not results:
            log.warning("export_xlsx: no results provided.")
            return False
        try:
            from synaptipy.shared.xlsx_exporter import write_sheets_to_xlsx

            out_p = Path(output_path)
            if out_p.suffix.lower() != ".xlsx":
                out_p = out_p.with_suffix(".xlsx")

            sheets: List[Tuple[str, Any]] = [("Summary", self.build_wide_dataframe(results))]
            tidy_df = self.build_tidy_dataframe(results)
            if not tidy_df.empty:
                sheets.append(("Tidy", tidy_df))
            ev_df = self.build_events_dataframe(results)
            if not ev_df.empty:
                sheets.append(("Events", ev_df))
            sp_df = self.build_separated_spikes_dataframe(results)
            if not sp_df.empty:
                sheets.append(("Spikes", sp_df))
            cv_df = self.build_curves_dataframe(results)
            if not cv_df.empty:
                sheets.append(("Curves", cv_df))
            sheets.append(("Provenance", self.build_provenance_dataframe(out_p, results, analysis_config)))

            write_sheets_to_xlsx(sheets, out_p)
            self.export_all_cleaned_event_traces(results, out_p)
            log.info("export_xlsx: wrote %d sheets to %s", len(sheets), out_p)
            return True
        except Exception as exc:
            log.error("export_xlsx failed: %s", exc, exc_info=True)
            return False

    @classmethod
    def discover_prism_metrics(cls, results: List[Dict[str, Any]]) -> List[str]:
        """Discover all finite numeric scalar biophysical metrics present in *results*."""
        found: List[str] = []
        for row in results:
            if not isinstance(row, dict):
                continue
            flat = cls._pre_flatten_result_row(row)
            for k, v in flat.items():
                if k in found or k in _TIDY_METADATA_KEYS or str(k).startswith("_"):
                    continue
                if isinstance(v, (bool, np.bool_)) or not isinstance(v, (int, float, np.integer, np.floating)):
                    continue
                if np.isfinite(float(v)):
                    found.append(str(k))
        return found

    def _build_prism_metric_dataframe(
        self,
        results: List[Dict[str, Any]],
        metric: str,
        group_by_key: str,
        aggregate_by_file: bool,
    ) -> Any:
        """Build a grouped-column GraphPad Prism DataFrame for *metric*, or empty DataFrame."""
        import pandas as pd

        fallbacks = [group_by_key, "group", "source_file_name", "file_name", "file"]
        group_order, groups = self._collect_prism_groups(results, metric, fallbacks, aggregate_by_file)
        if not group_order:
            return pd.DataFrame()
        max_n = max(len(groups[g]) for g in group_order)
        data: Dict[str, List[Any]] = {}
        for g in group_order:
            vals: List[Any] = [_round_sig(v) for v in groups[g]]
            vals += [None] * (max_n - len(vals))
            data[str(g)] = vals
        return pd.DataFrame(data)

    def export_prism_bundle(
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
        *,
        group_by_key: str = "Condition",
        aggregate_by_file: bool = True,
        metrics: Optional[List[str]] = None,
        analysis_config: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Export GraphPad Prism grouped-column tables to ``.xlsx``, ``.zip``, or ``<stem>_prism_<metric>.csv``."""
        if not results:
            return False
        target_metrics = list(metrics) if metrics else self.discover_prism_metrics(results)
        if not target_metrics:
            log.warning("export_prism_bundle: no finite scalar metrics found.")
            return False

        out_p = Path(output_path)
        ext = out_p.suffix.lower()
        cfg_prov = {
            **(analysis_config or {}),
            "layout": "prism",
            "group_by_key": group_by_key,
            "aggregate_by_file": bool(aggregate_by_file),
            "metrics": target_metrics,
        }
        try:
            if ext == ".xlsx":
                return self._write_prism_xlsx(results, out_p, target_metrics, group_by_key, aggregate_by_file, cfg_prov)
            if ext == ".zip":
                return self._write_prism_zip(results, out_p, target_metrics, group_by_key, aggregate_by_file, cfg_prov)
            wrote_any = False
            for m_key in target_metrics:
                if self.export_to_prism_format(
                    results, out_p, metric=m_key, group_by_key=group_by_key, aggregate_by_file=aggregate_by_file
                ):
                    wrote_any = True
            return wrote_any
        except Exception as exc:
            log.error("export_prism_bundle failed: %s", exc, exc_info=True)
            return False

    def _write_prism_xlsx(
        self,
        results: List[Dict[str, Any]],
        out_p: Path,
        target_metrics: List[str],
        group_by_key: str,
        aggregate_by_file: bool,
        cfg_prov: Dict[str, Any],
    ) -> bool:
        """Write multi-sheet Prism ``.xlsx`` workbook (one tab per scalar metric + `Provenance`)."""
        from synaptipy.shared.xlsx_exporter import write_sheets_to_xlsx

        sheets: List[Tuple[str, Any]] = []
        for m_key in target_metrics:
            df_m = self._build_prism_metric_dataframe(results, m_key, group_by_key, aggregate_by_file)
            if not df_m.empty:
                sheets.append((m_key, df_m))
        if not sheets:
            return False
        sheets.append(("Provenance", self.build_provenance_dataframe(out_p, results, cfg_prov)))
        write_sheets_to_xlsx(sheets, out_p)
        return True

    def _write_prism_zip(
        self,
        results: List[Dict[str, Any]],
        out_p: Path,
        target_metrics: List[str],
        group_by_key: str,
        aggregate_by_file: bool,
        cfg_prov: Dict[str, Any],
    ) -> bool:
        """Write per-metric Prism CSVs + ``provenance.json`` into a ``.zip`` bundle."""
        import io
        import re as _re
        import zipfile

        out_p.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        with zipfile.ZipFile(out_p, "w", zipfile.ZIP_DEFLATED) as zf:
            for m_key in target_metrics:
                df_m = self._build_prism_metric_dataframe(results, m_key, group_by_key, aggregate_by_file)
                if df_m.empty:
                    continue
                safe_df = sanitize_dataframe_for_csv(df_m)
                safe_m = _re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", m_key.replace("/", "-")).strip(" ._") or "metric"
                buf = io.StringIO()
                safe_df.to_csv(buf, index=False, na_rep="")
                zf.writestr(f"{out_p.stem}_prism_{safe_m}.csv", buf.getvalue())
                written += 1
            if written == 0:
                return False
            prov_df = self.build_provenance_dataframe(out_p, results, cfg_prov)
            prov_dict = dict(zip(prov_df["Field"], prov_df["Value"]))
            zf.writestr(f"{out_p.stem}_provenance.json", json.dumps(prov_dict, indent=2, default=str))
        return True

    @classmethod
    def _clean_json_value(cls, val: Any) -> Any:
        """Recursively strip private keys/``plot_payload`` and convert NumPy values to RFC-8259 JSON scalars."""
        import math

        if val is None or isinstance(val, bool):
            return val
        if isinstance(val, np.bool_):
            return bool(val)
        if isinstance(val, (int, np.integer)):
            return int(val)
        if isinstance(val, (float, np.floating)):
            fv = float(val)
            return fv if math.isfinite(fv) else None
        if isinstance(val, np.ndarray):
            return [cls._clean_json_value(x) for x in val.tolist()]
        if isinstance(val, (list, tuple)):
            return [cls._clean_json_value(x) for x in val]
        if isinstance(val, dict):
            return {
                str(k): cls._clean_json_value(v)
                for k, v in val.items()
                if not str(k).startswith("_") and str(k) != "plot_payload"
            }
        return val if isinstance(val, str) else str(val)

    def export_json(
        self,
        results: List[Dict[str, Any]],
        output_path: Path,
        analysis_config: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Export clean, private-key-free RFC-8259 JSON plus companion ``<stem>_provenance.json``."""
        if not results:
            return False
        try:
            out_p = Path(output_path)
            if out_p.suffix.lower() != ".json":
                out_p = out_p.with_suffix(".json")
            out_p.parent.mkdir(parents=True, exist_ok=True)
            cleaned = [self._clean_json_value(self._pre_flatten_result_row(r)) for r in results if isinstance(r, dict)]
            out_p.write_text(json.dumps(cleaned, indent=2), encoding="utf-8")
            self._write_provenance(csv_path=out_p, results=results, analysis_config=analysis_config)
            return True
        except Exception as exc:
            log.error("export_json failed: %s", exc, exc_info=True)
            return False

    def export_results(
        self,
        results: List[Dict[str, Any]],
        output_path: str | Path,
        *,
        layout: str = "wide",
        analysis_config: Optional[Dict[str, Any]] = None,
        aggregate_by_file: bool = True,
        group_by_key: str = "Condition",
        metric: Optional[str] = None,
    ) -> bool:
        """Unified tabular export entrypoint supporting ``wide``, ``tidy``, ``prism``, ``xlsx``, and ``json``."""
        out_p = Path(output_path)
        mode = str(layout or "wide").strip().lower()
        if mode in ("xlsx", "excel"):
            return self.export_xlsx(results, out_p, analysis_config=analysis_config)
        if mode == "json":
            return self.export_json(results, out_p, analysis_config=analysis_config)
        if mode in ("tidy", "long"):
            ok = self.export_tidy(results, out_p, analysis_config=analysis_config)
            if ok:
                self.export_events(results, out_p)
                self.export_curves(results, out_p)
                self.export_all_cleaned_event_traces(results, out_p)
            return ok
        if mode == "prism":
            metrics_list = [metric] if metric else None
            return self.export_prism_bundle(
                results,
                out_p,
                group_by_key=group_by_key,
                aggregate_by_file=aggregate_by_file,
                metrics=metrics_list,
                analysis_config=analysis_config,
            )
        return self.export_analysis_results(results, out_p, analysis_config=analysis_config)
