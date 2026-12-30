# src/synaptipy/core/analysis/preprocessing.py
# -*- coding: utf-8 -*-
"""
Registered signal-preprocessing processors for BatchAnalysisEngine and CLI parity.

Each processor wraps the pure DSP primitives in ``synaptipy.core.signal_processor``
and registers with ``@AnalysisRegistry.register_processor`` (``type="preprocessing"``)
so GUI preprocessing pipelines execute identically in headless batch runs.
"""

import csv
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set

import numpy as np

from synaptipy.core import signal_processor
from synaptipy.core.analysis.registry import AnalysisRegistry


def _subtract_region_stat(
    data: np.ndarray, time: np.ndarray, start_t: float, end_t: float, method: str, decimals: int
) -> np.ndarray:
    """Subtract region mode or median when a valid time window is supplied."""
    mask = (time >= start_t) & (time <= end_t)
    if not np.any(mask):
        return (
            signal_processor.subtract_baseline_mode(data, decimals=decimals)
            if method == "mode"
            else signal_processor.subtract_baseline_median(data)
        )
    if method == "mode":
        rounded = np.round(data[mask], decimals)
        vals, counts = np.unique(rounded, return_counts=True)
        return data - float(vals[np.argmax(counts)])
    return data - float(np.median(data[mask]))


@AnalysisRegistry.register_processor(
    "baseline_subtraction",
    label="Baseline Subtraction",
    ui_params=[
        {
            "name": "method",
            "label": "Method:",
            "type": "choice",
            "options": ["mean", "median", "mode", "linear", "region", "constant"],
            "default": "mean",
        },
        {"name": "start_t", "label": "Start Time (s):", "type": "float", "default": 0.0, "min": 0.0, "max": 1e6},
        {"name": "end_t", "label": "End Time (s):", "type": "float", "default": 0.05, "min": 0.0, "max": 1e6},
        {"name": "decimals", "label": "Mode Decimals:", "type": "int", "default": 1, "min": 0, "max": 8},
    ],
)
def run_baseline_subtraction_processor(
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs: Any
) -> np.ndarray:
    """Subtract baseline offset using mode, mean, median, linear, constant, or region mode."""
    raw_method = kwargs.get("method", kwargs.get("mode", "mean"))
    method = str(raw_method if raw_method is not None else "none").strip().lower()
    start_t = kwargs.get("start_t", kwargs.get("start_time", kwargs.get("window_start")))
    end_t = kwargs.get("end_t", kwargs.get("end_time", kwargs.get("window_end")))
    use_region = start_t is not None and end_t is not None and time is not None and float(end_t) > float(start_t)

    if method in ("none", "off", "") and "offset_value" not in kwargs and not use_region:
        return data
    if method == "constant" or "offset_value" in kwargs:
        return data - float(kwargs.get("offset_value", 0.0))
    if method in ("detrend", "linear"):
        return signal_processor.subtract_baseline_linear(data)
    if method == "region":
        st = float(start_t) if start_t is not None else 0.0
        et = float(end_t) if end_t is not None else 0.1
        return signal_processor.subtract_baseline_region(data, time, st, et)
    if method in ("mode", "median"):
        decimals = int(kwargs.get("decimals", 1))
        if use_region:
            return _subtract_region_stat(data, time, float(start_t), float(end_t), method, decimals)
        return (
            signal_processor.subtract_baseline_mode(data, decimals=decimals)
            if method == "mode"
            else signal_processor.subtract_baseline_median(data)
        )
    if use_region:
        return signal_processor.subtract_baseline_region(data, time, float(start_t), float(end_t))
    return signal_processor.subtract_baseline_mean(data)


_TOPOLOGY_PARAM = {
    "name": "filter_type",
    "label": "Topology:",
    "type": "choice",
    "options": ["butterworth", "bessel", "gaussian"],
    "default": "butterworth",
}


@AnalysisRegistry.register_processor(
    "lowpass_filter",
    label="Lowpass Filter",
    ui_params=[
        {"name": "cutoff", "label": "Cutoff (Hz):", "type": "float", "default": 1000.0, "min": 0.01, "max": 1e6},
        {"name": "order", "label": "Order:", "type": "int", "default": 5, "min": 1, "max": 10},
        _TOPOLOGY_PARAM,
    ],
)
def run_lowpass_processor(data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs: Any) -> np.ndarray:
    """Apply zero-phase lowpass filter."""
    cutoff = float(kwargs.get("cutoff", kwargs.get("cutoff_hz", 1000.0)))
    order = int(kwargs.get("order", 5))
    ftype = str(kwargs.get("filter_type", "butterworth"))
    return signal_processor.lowpass_filter(data, cutoff=cutoff, fs=sampling_rate, order=order, filter_type=ftype)


@AnalysisRegistry.register_processor(
    "highpass_filter",
    label="Highpass Filter",
    ui_params=[
        {"name": "cutoff", "label": "Cutoff (Hz):", "type": "float", "default": 1.0, "min": 0.001, "max": 1e6},
        {"name": "order", "label": "Order:", "type": "int", "default": 5, "min": 1, "max": 10},
        _TOPOLOGY_PARAM,
    ],
)
def run_highpass_processor(data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs: Any) -> np.ndarray:
    """Apply zero-phase highpass filter."""
    cutoff = float(kwargs.get("cutoff", kwargs.get("cutoff_hz", 1.0)))
    order = int(kwargs.get("order", 5))
    ftype = str(kwargs.get("filter_type", "butterworth"))
    return signal_processor.highpass_filter(data, cutoff=cutoff, fs=sampling_rate, order=order, filter_type=ftype)


@AnalysisRegistry.register_processor(
    "bandpass_filter",
    label="Bandpass Filter",
    ui_params=[
        {"name": "low_cut", "label": "Low Cut (Hz):", "type": "float", "default": 1.0, "min": 0.001, "max": 1e6},
        {"name": "high_cut", "label": "High Cut (Hz):", "type": "float", "default": 1000.0, "min": 0.01, "max": 1e6},
        {"name": "order", "label": "Order:", "type": "int", "default": 5, "min": 1, "max": 10},
        _TOPOLOGY_PARAM,
    ],
)
def run_bandpass_processor(data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs: Any) -> np.ndarray:
    """Apply zero-phase bandpass filter."""
    lowcut = float(kwargs.get("lowcut", kwargs.get("low_cut", kwargs.get("low_freq", 1.0))))
    highcut = float(kwargs.get("highcut", kwargs.get("high_cut", kwargs.get("high_freq", 1000.0))))
    order = int(kwargs.get("order", 5))
    ftype = str(kwargs.get("filter_type", "butterworth"))
    return signal_processor.bandpass_filter(
        data, lowcut=lowcut, highcut=highcut, fs=sampling_rate, order=order, filter_type=ftype
    )


@AnalysisRegistry.register_processor(
    "notch_filter",
    label="Notch Filter",
    ui_params=[
        {"name": "freq", "label": "Frequency (Hz):", "type": "float", "default": 50.0, "min": 1.0, "max": 1e5},
        {"name": "q_factor", "label": "Q-Factor:", "type": "float", "default": 30.0, "min": 0.1, "max": 500.0},
    ],
)
def run_notch_processor(data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs: Any) -> np.ndarray:
    """Apply single-frequency line-noise notch filter."""
    freq = float(kwargs.get("freq", kwargs.get("frequency_hz", 50.0)))
    q_factor = float(kwargs.get("Q", kwargs.get("q_factor", 30.0)))
    return signal_processor.notch_filter(data, freq=freq, Q=q_factor, fs=sampling_rate)


@AnalysisRegistry.register_processor(
    "comb_filter",
    label="Harmonic Comb Filter",
    ui_params=[
        {"name": "freq", "label": "Fundamental (Hz):", "type": "float", "default": 50.0, "min": 1.0, "max": 1e5},
        {"name": "q_factor", "label": "Q-Factor:", "type": "float", "default": 30.0, "min": 0.1, "max": 500.0},
    ],
)
def run_comb_processor(data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs: Any) -> np.ndarray:
    """Apply multi-harmonic line-noise notch comb filter."""
    freq = float(kwargs.get("freq", kwargs.get("fundamental_hz", 50.0)))
    q_factor = float(kwargs.get("Q", kwargs.get("q_factor", 30.0)))
    max_harmonics = kwargs.get("max_harmonics")
    max_h = int(max_harmonics) if max_harmonics is not None and int(max_harmonics) > 0 else None
    return signal_processor.multi_harmonic_notch(
        data, fundamental_hz=freq, fs=sampling_rate, max_harmonics=max_h, Q=q_factor
    )


@AnalysisRegistry.register_processor(
    "detrend_filter",
    label="Linear Detrend",
    ui_params=[
        {
            "name": "method",
            "label": "Method:",
            "type": "choice",
            "options": ["linear", "constant"],
            "default": "linear",
        }
    ],
)
def run_detrend_processor(data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs: Any) -> np.ndarray:
    """Remove linear or constant drift from trace."""
    method = str(kwargs.get("method", "linear")).strip().lower()
    if method == "constant":
        return signal_processor.subtract_baseline_mean(data)
    return signal_processor.subtract_baseline_linear(data)


def _validate_uniform_reference_trials(
    valid_refs: List[np.ndarray],
    reference_command_trials: Optional[Sequence[np.ndarray]] = None,
    command_units: Optional[str] = None,
) -> None:
    """Refuse ``reference_mean`` across multi-step blocker protocols."""
    if len(valid_refs) < 2:
        return
    from synaptipy.core.analysis.protocol_averaging import (
        are_command_steps_uniform,
        extract_sweep_command_levels,
    )

    if reference_command_trials:
        levels = extract_sweep_command_levels(reference_command_trials, units=command_units)
        uniform, span, tol = are_command_steps_uniform(levels)
        if not uniform:
            raise ValueError(
                f"Cannot apply 'reference_mean' subtraction across a stepped protocol "
                f"(command step span {span:.2f} > tolerance {tol:.2f}); use 'sweep_by_sweep' subtraction."
            )

    # Signal-domain guard for un-annotated stepped VC/CC leak families:
    # if initial holding baselines match closely while mid-sweep step plateaus diverge
    # by > 15x baseline noise across sweeps, the reference recording is stepped.
    min_len = min(len(tr) for tr in valid_refs)
    if min_len >= 40:
        n_hold = max(4, min_len // 10)
        mat = np.vstack([tr[:min_len] for tr in valid_refs])
        hold_medians = np.median(mat[:, :n_hold], axis=1)
        hold_noise = max(float(np.median(np.std(mat[:, :n_hold], axis=1))), 1e-6)
        step_deltas = np.median(mat[:, min_len // 3 : (2 * min_len) // 3], axis=1) - hold_medians
        if float(np.ptp(step_deltas)) > max(15.0 * hold_noise, 20.0) and float(np.ptp(hold_medians)) < 0.25 * float(
            np.ptp(step_deltas)
        ):
            raise ValueError(
                "Cannot apply 'reference_mean' subtraction across a stepped reference family "
                "(mid-sweep response plateaus vary systematically across sweeps); use 'sweep_by_sweep' subtraction."
            )


def subtract_reference_trace(
    data: np.ndarray,
    reference_trials: Sequence[np.ndarray],
    trial_index: int = 0,
    mode: str = "sweep_by_sweep",
    *,
    reference_command_trials: Optional[Sequence[np.ndarray]] = None,
    command_units: Optional[str] = None,
) -> np.ndarray:
    """Subtract a paired reference/blocker recording from *data* (`Control - Reference`)."""
    arr = np.asarray(data, dtype=np.float64)
    if arr.size == 0 or not reference_trials:
        return arr

    valid_refs = [np.asarray(tr, dtype=np.float64).ravel() for tr in reference_trials if tr is not None and len(tr) > 0]
    if not valid_refs:
        return arr

    norm_mode = str(mode or "sweep_by_sweep").strip().lower()
    if norm_mode in ("reference_mean", "mean", "subtract_reference_mean"):
        _validate_uniform_reference_trials(
            valid_refs,
            reference_command_trials=reference_command_trials,
            command_units=command_units,
        )
        min_len = min(len(tr) for tr in valid_refs)
        ref_wave = np.mean(np.vstack([tr[:min_len] for tr in valid_refs]), axis=0)
    else:
        idx = int(trial_index) if 0 <= int(trial_index) < len(valid_refs) else (len(valid_refs) - 1)
        ref_wave = valid_refs[max(0, idx)]

    if ref_wave.size == arr.size:
        return arr - ref_wave
    common = min(arr.size, ref_wave.size)
    out = arr.copy()
    out[:common] = out[:common] - ref_wave[:common]
    return out


def _load_pair_manifest_map(manifest_csv: str, base_dir: Optional[Path] = None) -> Dict[str, Path]:
    """Parse a 2-column CSV (`control_file,reference_file`) into a lookup dictionary."""
    mapping: Dict[str, Path] = {}
    csv_path = Path(manifest_csv).expanduser()
    if not csv_path.is_file():
        return mapping
    anchor = base_dir or csv_path.parent
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        for row in reader:
            if len(row) < 2:
                continue
            ctrl_raw, ref_raw = row[0].strip(), row[1].strip()
            if not ctrl_raw or not ref_raw:
                continue
            if ctrl_raw.lower() in ("control", "control_file") and ref_raw.lower() in ("reference", "reference_file"):
                continue
            ref_p = Path(ref_raw).expanduser()
            if not ref_p.is_absolute():
                cand = (csv_path.parent / ref_p).resolve()
                ref_p = cand if cand.exists() else (anchor / ref_p).resolve()
            ctrl_p = Path(ctrl_raw).expanduser()
            mapping[ctrl_p.name.lower()] = ref_p
            mapping[str(ctrl_p).lower()] = ref_p
            if not ctrl_p.is_absolute():
                mapping[str((csv_path.parent / ctrl_p).resolve()).lower()] = ref_p
    return mapping


def _resolve_from_candidates(
    target_name: str, folder: Path, candidate_files: Optional[Sequence[Path]]
) -> Optional[Path]:
    """Locate *target_name* directly in *folder* or within *candidate_files* (case-insensitive)."""
    direct = folder / target_name
    if direct.is_file():
        return direct.resolve()
    target_low = target_name.lower()
    if candidate_files:
        for cand in candidate_files:
            cand_p = Path(cand)
            if cand_p.name.lower() == target_low and cand_p.is_file():
                return cand_p.resolve()
    if folder.is_dir():
        for child in folder.iterdir():
            if child.name.lower() == target_low and child.is_file():
                return child.resolve()
    return None


def resolve_reference_file_path(
    control_path: Path,
    candidate_files: Optional[Sequence[Path]] = None,
    *,
    control_token: str = "_ctrl",
    reference_token: str = "_blocker",
    pair_manifest_csv: str = "",
    explicit_reference_file: str = "",
) -> Optional[Path]:
    """Resolve the paired blocker/reference file for *control_path* via manifest, explicit path, or token rule."""
    ctrl_p = Path(control_path)
    if pair_manifest_csv and str(pair_manifest_csv).strip():
        manifest_map = _load_pair_manifest_map(str(pair_manifest_csv).strip(), base_dir=ctrl_p.parent)
        for key in (str(ctrl_p.resolve()).lower() if ctrl_p.exists() else "", str(ctrl_p).lower(), ctrl_p.name.lower()):
            if key and key in manifest_map and manifest_map[key].is_file():
                return manifest_map[key].resolve()

    if explicit_reference_file and str(explicit_reference_file).strip():
        exp_p = Path(str(explicit_reference_file).strip()).expanduser()
        if exp_p.is_file():
            resolved = exp_p.resolve()
            if not ctrl_p.exists() or resolved != ctrl_p.resolve():
                return resolved

    c_tok = str(control_token or "").strip()
    r_tok = str(reference_token or "").strip()
    if c_tok and r_tok and c_tok.lower() != r_tok.lower():
        idx = ctrl_p.name.lower().rfind(c_tok.lower())
        if idx >= 0:
            partner_name = ctrl_p.name[:idx] + r_tok + ctrl_p.name[idx + len(c_tok) :]
            return _resolve_from_candidates(partner_name, ctrl_p.parent, candidate_files)
    return None


def find_standalone_reference_partners(
    files: Sequence[Any],
    pipeline_config: Sequence[Dict[str, Any]],
) -> Set[Path]:
    """Return resolved file paths that act purely as reference/blocker partners in a batch run."""
    ref_tasks = [t for t in pipeline_config if t.get("analysis") == "reference_subtraction"]
    if not ref_tasks:
        return set()
    path_items = [Path(f) for f in files if isinstance(f, (str, Path))]
    if len(path_items) < 2:
        return set()

    partners: Set[Path] = set()
    for task in ref_tasks:
        params = task.get("params") or {}
        c_tok = str(params.get("control_token", "_ctrl") or "")
        r_tok = str(params.get("reference_token", "_blocker") or "")
        manifest = str(params.get("pair_manifest_csv", "") or "")
        for p in path_items:
            partner = resolve_reference_file_path(
                p,
                path_items,
                control_token=c_tok,
                reference_token=r_tok,
                pair_manifest_csv=manifest,
                explicit_reference_file="",
            )
            if partner is not None and (not p.exists() or partner != p.resolve()):
                partners.add(partner)
    return partners


@AnalysisRegistry.register_processor(
    "reference_subtraction",
    label="Reference / Blocker Subtraction",
    ui_params=[
        {
            "name": "method",
            "label": "Subtraction Mode:",
            "type": "choice",
            "options": ["sweep_by_sweep", "reference_mean"],
            "default": "sweep_by_sweep",
        },
        {
            "name": "control_token",
            "label": "Control Filename Token:",
            "type": "str",
            "default": "_ctrl",
        },
        {
            "name": "reference_token",
            "label": "Blocker Filename Token:",
            "type": "str",
            "default": "_blocker",
        },
        {
            "name": "pair_manifest_csv",
            "label": "Pair Manifest CSV (optional):",
            "type": "filepath",
            "default": "",
        },
    ],
)
def run_reference_subtraction_processor(
    data: np.ndarray, time: np.ndarray, sampling_rate: float, **kwargs: Any
) -> np.ndarray:
    """Subtract a paired blocker/reference recording (`Control - Blocker`) per sweep or by mean."""
    ref_trials = kwargs.get("_reference_trials")
    if not ref_trials:
        return data
    mode = str(kwargs.get("method", kwargs.get("mode", "sweep_by_sweep")))
    trial_idx = int(kwargs.get("_trial_index", 0) or 0)
    ref_cmds = kwargs.get("_reference_command_trials", kwargs.get("_command_trials"))
    cmd_units = kwargs.get("_reference_command_units", kwargs.get("_command_units"))
    return subtract_reference_trace(
        data,
        ref_trials,
        trial_index=trial_idx,
        mode=mode,
        reference_command_trials=ref_cmds,
        command_units=cmd_units,
    )
