# -*- coding: utf-8 -*-
"""
Thread-safe, memory-bounded LRU headless workspace for CLI, batch, and MCP workflows.

Designed for low-end wet-lab hardware (4-8 GB RAM, 2-core CPUs): enforces strict
path sandboxing, lazy scientific I/O imports, byte-bounded run and preprocessed
sweep caches, deterministic handle release + gc.collect() on eviction, and
explicit plugin trust.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from __future__ import annotations

import copy
import gc
import inspect
import json
import logging
import math
import platform
import sys
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np

from synaptipy import __version__
from synaptipy.application.headless.settings import (
    get_configured_mcp_allowed_dirs,
    is_pickle_format_allowed,
    read_headless_settings,
    recommended_low_end_limits,
)
from synaptipy.application.services.methods_generator import MethodsGenerator
from synaptipy.application.services.parameter_templates import ParameterTemplateManager
from synaptipy.core.protocols import ProtocolAssignment, ProtocolMap
from synaptipy.core.trial_qc import TrialQCDecision, assess_trial_eligibility, summarise_trial_qc
from synaptipy.shared.error_handling import AnalysisError, ExportError, SynaptipyFileNotFoundError

if TYPE_CHECKING:
    from synaptipy.core.data_model import Channel, Recording
    from synaptipy.core.processing_pipeline import SignalProcessingPipeline
    from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

log = logging.getLogger(__name__)

_CORE_EXECUTABLE_ANALYSIS_COUNT = 22
_METADATA_INLINE_SEQ_LIMIT = 16
_METADATA_PREVIEW_COUNT = 8
_METADATA_MAX_STRING_LEN = 1024
_BATCH_ADMIN_NUMERIC_COLS = frozenset({"trial_index", "trial", "channel_index"})

_STATIC_IO_DICT: Dict[str, List[str]] = {
    "AlphaOmegaIO": ["lsx", "mpx"],
    "AsciiImageIO": [],
    "AsciiSignalIO": ["txt", "asc", "csv", "tsv"],
    "AsciiSpikeTrainIO": ["txt"],
    "AxographIO": ["axgd", "axgx"],
    "AxonIO": ["abf"],
    "AxonaIO": ["bin", "set"] + [str(i) for i in range(1, 33)],
    "BCI2000IO": ["dat"],
    "BiocamIO": ["h5", "brw"],
    "BlackrockIO": ["ns1", "ns2", "ns3", "ns4", "ns5", "ns6", "nev", "sif", "ccf"],
    "BrainVisionIO": ["vhdr"],
    "BrainwareDamIO": ["dam"],
    "BrainwareF32IO": ["f32"],
    "BrainwareSrcIO": ["src"],
    "CedIO": ["smr", "smrx"],
    "EDFIO": ["edf"],
    "ElanIO": ["eeg"],
    "IgorIO": ["ibw", "pxp"],
    "IntanIO": ["rhd", "rhs", "dat"],
    "KlustaKwikIO": ["fet", "clu", "res", "spk"],
    "KwikIO": ["kwik"],
    "MEArecIO": ["h5"],
    "MaxwellIO": ["h5"],
    "MedIO": ["medd", "rdat", "ridx"],
    "MicromedIO": ["trc", "TRC"],
    "NWBIO": ["nwb"],
    "NeoMatlabIO": ["mat"],
    "NestIO": ["gdf", "dat"],
    "NeuralynxIO": ["nse", "ncs", "nev", "ntt", "nvt", "nrd"],
    "NeuroExplorerIO": ["nex"],
    "NeuroScopeIO": ["xml", "dat", "lfp", "eeg"],
    "NeuroshareIO": ["nsn"],
    "NixIO": ["h5", "nix"],
    "OpenEphysBinaryIO": ["oebin"],
    "OpenEphysIO": ["continuous", "openephys", "spikes", "events", "xml"],
    "PhyIO": ["npy", "mat", "tsv", "dat"],
    "PickleIO": ["pkl", "pickle"],
    "Plexon2IO": ["pl2"],
    "PlexonIO": ["plx"],
    "RawBinarySignalIO": ["raw", "bin", "dat"],
    "RawMCSIO": ["raw"],
    "Spike2IO": ["smr", "smrx"],
    "SpikeGLXIO": ["bin", "meta"],
    "SpikeGadgetsIO": ["rec"],
    "StimfitIO": ["abf", "dat", "axgx", "axgd", "cfs"],
    "TdtIO": ["tbk", "tdx", "tev", "tin", "tnt", "tsq", "sev", "txt"],
    "TiffIO": ["tiff"],
    "WinEdrIO": ["edr"],
    "WinWcpIO": ["wcp"],
}


_SAFE_EXPORT_EXTENSIONS: Set[str] = {
    ".csv",
    ".tsv",
    ".json",
    ".nwb",
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
    ".pdf",
    ".svg",
    ".xlsx",
    ".mat",
    ".npz",
    ".zip",
    ".txt",
    ".md",
}

_SENSITIVE_HOME_SUBPATHS: Tuple[str, ...] = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".netrc",
    ".pypirc",
    ".npmrc",
    ".git-credentials",
)


def _strip_protocol_suffix(path: Path | str) -> Path:
    """Strip virtual '::protocol' suffix without importing NeoAdapter."""
    return Path(str(path).split("::", 1)[0])


def _is_within_root(target: Path, root: Path) -> bool:
    """Return True if *target* equals *root* or resides inside *root*."""
    try:
        return target == root or target.is_relative_to(root)
    except ValueError:
        return False


def _assert_not_sensitive_workspace_path(resolved: Path, *, for_write: bool = False) -> None:
    """Block sensitive OS/credential trees and executable plugin directories across headless/MCP calls."""
    import tempfile as _tempfile

    sys_tmp = Path(_tempfile.gettempdir()).resolve(strict=False)
    if _is_within_root(resolved, sys_tmp):
        return

    home = Path.home().resolve(strict=False)
    for rel_sub in _SENSITIVE_HOME_SUBPATHS:
        if _is_within_root(resolved, home / rel_sub):
            raise PermissionError(f"Access denied: sensitive credential/configuration path '{resolved}'.")

    from synaptipy.application import plugin_manager as _pm

    active_plugin_dir = Path(_pm.PLUGIN_DIR).expanduser().resolve(strict=False)
    if for_write and _is_within_root(resolved, active_plugin_dir):
        raise PermissionError("Access denied: workspace export tools cannot write into the active plugins directory.")

    if ".git" in resolved.parts:
        raise PermissionError(f"Access denied: Git internal directory '{resolved}'.")

    if sys.platform == "win32":
        win_sys = (
            Path(r"C:\Windows").resolve(strict=False),
            Path(r"C:\Program Files").resolve(strict=False),
            Path(r"C:\Program Files (x86)").resolve(strict=False),
        )
        if any(_is_within_root(resolved, sroot) for sroot in win_sys):
            raise PermissionError(f"Access denied: protected system path '{resolved}'.")
    else:
        posix_sys = (Path("/etc"), Path("/bin"), Path("/sbin"), Path("/usr"), Path("/System"))
        if any(_is_within_root(resolved, sroot.resolve(strict=False)) for sroot in posix_sys):
            raise PermissionError(f"Access denied: protected system path '{resolved}'.")


def _validate_workspace_path(
    path: Path | str,
    allowed_roots: Optional[Sequence[Path]],
    must_exist: bool = False,
    *,
    for_write: bool = False,
    authorized_write_dirs: Optional[Sequence[Path]] = None,
) -> Path:
    """Resolve symlinks and enforce explicit allowed_roots or automatic recording-directory write scoping."""
    phys = _strip_protocol_suffix(path).expanduser()
    resolved = phys.resolve(strict=False)
    _assert_not_sensitive_workspace_path(resolved, for_write=for_write)
    if for_write:
        ext = resolved.suffix.lower()
        if resolved.name.startswith(".") or ext not in _SAFE_EXPORT_EXTENSIONS:
            raise PermissionError(
                f"Export denied: unsupported output filename or extension '{resolved.name}'. "
                f"Allowed export extensions: {', '.join(sorted(_SAFE_EXPORT_EXTENSIONS))}."
            )
    if allowed_roots is not None:
        if not allowed_roots or not any(_is_within_root(resolved, root) for root in allowed_roots):
            raise PermissionError(f"Access denied: path '{phys}' resolves outside allowed roots.")
    elif for_write:
        if authorized_write_dirs is not None and not any(
            _is_within_root(resolved, wdir) for wdir in authorized_write_dirs
        ):
            raise PermissionError(
                f"Export path '{phys}' is outside the active recording folder(s). "
                f"Save inside the recording's directory tree, pass --allowed-dir <folder> to synaptipy-mcp, "
                f"or add the folder once in Preferences -> Extensions -> Extra MCP Allowed Folders."
            )
    if must_exist and not resolved.exists():
        raise SynaptipyFileNotFoundError(f"File not found: {phys}")
    return resolved


def _json_safe_local(value: Any) -> Any:
    """Coerce arbitrary values into strict JSON-safe primitives without importing execution.py."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        fval = float(value)
        return fval if math.isfinite(fval) else None
    if isinstance(value, Enum):
        return _json_safe_local(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.ndarray):
        return _json_safe_local(value.tolist())
    if isinstance(value, (list, tuple, set)):
        return [_json_safe_local(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _json_safe_local(v) for k, v in value.items()}
    return str(value)


def _sanitize_metadata_tree(value: Any) -> Any:
    """Bound large nested lists, arrays, and raw header strings inside Recording.metadata."""
    if isinstance(value, str):
        if len(value) > _METADATA_MAX_STRING_LEN:
            return value[:_METADATA_MAX_STRING_LEN] + "...[truncated]"
        return value
    if isinstance(value, np.ndarray):
        if value.ndim == 0:
            return _json_safe_local(value.item())
        if value.ndim == 1 and value.size <= _METADATA_INLINE_SEQ_LIMIT:
            return _json_safe_local(value.tolist())
        if value.ndim == 1:
            return {
                "count": int(value.size),
                "preview": _json_safe_local(value[:_METADATA_PREVIEW_COUNT].tolist()),
            }
        return {"shape": [int(d) for d in value.shape], "dtype": str(value.dtype)}
    if isinstance(value, (list, tuple)):
        if len(value) > _METADATA_INLINE_SEQ_LIMIT:
            return {
                "count": len(value),
                "preview": [_sanitize_metadata_tree(item) for item in list(value[:_METADATA_PREVIEW_COUNT])],
            }
        return [_sanitize_metadata_tree(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _sanitize_metadata_tree(v) for k, v in value.items() if not str(k).startswith("_")}
    return _json_safe_local(value)


def _estimate_payload_nbytes(value: Any, _seen: Optional[Set[int]] = None) -> int:
    """Estimate memory footprint in bytes of nested metrics dictionaries and NumPy arrays."""
    if value is None or isinstance(value, (bool, int, float)):
        return 32
    seen = _seen if _seen is not None else set()
    obj_id = id(value)
    if obj_id in seen:
        return 0
    seen.add(obj_id)

    if isinstance(value, np.ndarray):
        return int(value.nbytes) + 96
    if isinstance(value, (bytes, bytearray)):
        return len(value) + 48
    if isinstance(value, str):
        return len(value) + 48
    if isinstance(value, dict):
        return 128 + sum(
            _estimate_payload_nbytes(k, seen) + _estimate_payload_nbytes(v, seen) for k, v in value.items()
        )
    if isinstance(value, (list, tuple, set)):
        return 64 + sum(_estimate_payload_nbytes(item, seen) for item in value)
    obj_dict = getattr(value, "__dict__", None)
    if isinstance(obj_dict, dict):
        return 128 + _estimate_payload_nbytes(obj_dict, seen)
    return 64


def _summarize_batch_numeric_columns(export_df: Any) -> Dict[str, Dict[str, Any]]:
    """Compute compact full-precision float64 summary stats (count, mean, std, min, max) per numeric column."""
    summaries: Dict[str, Dict[str, Any]] = {}
    num_df = export_df.select_dtypes(include=[np.number])
    for col in num_df.columns:
        col_name = str(col)
        if col_name in _BATCH_ADMIN_NUMERIC_COLS:
            continue
        vals = np.asarray(num_df[col].to_numpy(dtype=float, na_value=np.nan), dtype=float)
        finite = vals[np.isfinite(vals)]
        if finite.size == 0:
            summaries[col_name] = {"count": 0, "mean": None, "std": None, "min": None, "max": None}
        else:
            summaries[col_name] = {
                "count": int(finite.size),
                "mean": float(np.mean(finite)),
                "std": float(np.std(finite)),
                "min": float(np.min(finite)),
                "max": float(np.max(finite)),
            }
    return summaries


@dataclass
class _WorkspaceRecordingEntry:
    """Internal mutable state associated with an open Recording in HeadlessWorkspace."""

    recording_id: str
    path: Path
    recording: "Recording"
    lazy_loaded: bool
    opened_utc: str
    excluded_trials: Set[int] = field(default_factory=set)
    preprocessing_settings: Optional[Dict[str, Any] | List[Dict[str, Any]]] = None
    pipeline: Optional["SignalProcessingPipeline"] = None
    pipeline_signature: str = ""


class _CachingPipelineView:
    """Channel-scoped SignalProcessingPipeline proxy backed by HeadlessWorkspace's byte-bounded LRU cache."""

    def __init__(
        self,
        workspace: "HeadlessWorkspace",
        recording_id: str,
        channel_id: str,
        pipeline: "SignalProcessingPipeline",
        pipeline_sig: str,
    ) -> None:
        """Bind workspace cache state to a specific recording channel and pipeline signature."""
        self._workspace = workspace
        self._recording_id = recording_id
        self._channel_id = channel_id
        self._pipeline = pipeline
        self._pipeline_sig = pipeline_sig

    def get_steps(self) -> List[Dict[str, Any]]:
        """Return active pipeline step dictionaries."""
        return self._pipeline.get_steps()

    def process(
        self,
        data: np.ndarray,
        fs: float,
        time_vector: Optional[np.ndarray] = None,
        trial_index: int = 0,
        units: Optional[str] = None,
    ) -> np.ndarray:
        """Return cached float64 preprocessed sweep on hit, or compute and store in the workspace LRU cache."""
        return self._workspace._process_sweep_cached(
            self._recording_id,
            self._channel_id,
            int(trial_index),
            self._pipeline,
            self._pipeline_sig,
            data,
            fs,
            time_vector,
            units=units,
        )


def _dispose_recording(recording: "Recording") -> None:
    """Close file handles, drop cached sweep arrays, and trigger cyclic GC."""
    try:
        recording.close()
        for channel in getattr(recording, "channels", {}).values():
            if isinstance(getattr(channel, "data_trials", None), list):
                channel.data_trials.clear()
            if isinstance(getattr(channel, "current_data_trials", None), list):
                channel.current_data_trials.clear()
        if hasattr(recording, "neo_block"):
            recording.neo_block = None
        if hasattr(recording, "neo_reader"):
            recording.neo_reader = None
    except (OSError, RuntimeError, AttributeError, TypeError, ValueError) as exc:
        log.debug("Error disposing recording %s: %s", getattr(recording, "source_file", ""), exc)
    gc.collect()


def _summarize_channel(ch_key: str, channel: "Channel") -> Dict[str, Any]:
    """Serialize channel metadata without materializing lazy sweeps."""
    has_loaded = any(item is not None for item in getattr(channel, "data_trials", []) or [])
    sample_count = int(channel.num_samples) if has_loaded else 0
    return {
        "id": str(ch_key),
        "channel_id": str(getattr(channel, "id", ch_key)),
        "name": str(getattr(channel, "name", "") or ch_key),
        "units": str(getattr(channel, "units", "unknown") or "unknown"),
        "sampling_rate": float(getattr(channel, "sampling_rate", 0.0) or 0.0),
        "num_trials": int(channel.num_trials),
        "loaded_sample_count": sample_count,
        "is_lazy": bool(channel.loader is not None),
        "has_command_trials": bool(getattr(channel, "current_data_trials", None)),
    }


def _compute_trace_stats(data: np.ndarray, time: np.ndarray) -> Dict[str, Any]:
    """Compute finite full-precision float64 summary statistics on a trace window."""
    finite = data[np.isfinite(data)]
    start_val = float(time[0]) if time.size else 0.0
    end_val = float(time[-1]) if time.size else 0.0
    if finite.size == 0:
        return {
            "sample_count": int(data.size),
            "finite_count": 0,
            "start_s": start_val,
            "end_s": end_val,
            "min": None,
            "max": None,
            "mean": None,
            "std": None,
            "median": None,
        }
    return {
        "sample_count": int(data.size),
        "finite_count": int(finite.size),
        "start_s": start_val,
        "end_s": end_val,
        "min": float(np.min(finite)),
        "max": float(np.max(finite)),
        "mean": float(np.mean(finite)),
        "std": float(np.std(finite)),
        "median": float(np.median(finite)),
    }


def _invoke_plugin_loader(reload_mode: bool, require_explicit_trust: bool) -> List[Any]:
    """Call PluginManager.load_plugins or reload_plugins while keeping stdout clean for MCP stdio."""
    import contextlib as _contextlib

    from synaptipy.application.plugin_manager import PluginManager

    target_fn = PluginManager.reload_plugins if reload_mode else PluginManager.load_plugins
    with _contextlib.redirect_stdout(sys.stderr):
        try:
            sig = inspect.signature(target_fn)
            if "require_explicit_trust" in sig.parameters:
                return list(target_fn(require_explicit_trust=require_explicit_trust) or [])
        except (TypeError, ValueError):
            pass
        return list(target_fn() or [])


def _resolve_workspace_budgets(
    limits: Dict[str, Any],
    perf_cfg: Dict[str, Any],
    max_cached_recordings: Optional[int],
    max_ram_gb: Optional[float],
) -> Tuple[int, float, int]:
    """Resolve effective (max_recordings, max_ram_gb, max_workers) from explicit args, settings, or hardware."""
    rec_limit = max_cached_recordings if max_cached_recordings is not None else limits["max_cached_recordings"]
    eff_max_rec = max(1, int(rec_limit))

    persisted_ram = perf_cfg.get("max_ram_allocation_gb")
    if max_ram_gb is not None and float(max_ram_gb) > 0:
        eff_ram = float(max_ram_gb)
    elif isinstance(persisted_ram, (int, float)) and float(persisted_ram) > 0:
        eff_ram = float(persisted_ram)
    else:
        eff_ram = float(limits["default_max_ram_gb"])

    persisted_cores = perf_cfg.get("max_cpu_cores")
    if isinstance(persisted_cores, int) and persisted_cores > 0:
        eff_workers = max(1, min(persisted_cores, int(limits["cpu_count"])))
    else:
        eff_workers = int(limits["default_max_workers"])
    return eff_max_rec, eff_ram, eff_workers


def _attach_protocol_suffix(resolved_phys: Path, raw_path: Path) -> Path:
    """Re-attach optional '::protocol' virtual suffix onto a resolved physical path."""
    raw_str = str(raw_path)
    if "::" in raw_str:
        return Path(f"{resolved_phys}::{raw_str.split('::', 1)[1]}")
    return resolved_phys


def _load_preview_trace_data(
    entry: _WorkspaceRecordingEntry,
    channel: "Channel",
    resolved_cid: str,
    fs: float,
    trial_index: int,
    show_average: bool,
    active_pipe: Optional[Any],
) -> Tuple[np.ndarray, np.ndarray, str]:
    """Load single-sweep or streaming-average waveform for get_trace_preview."""
    from synaptipy.application.headless.execution import (
        _read_sweep_streaming,
        _release_if_streamed,
        _stream_average_trace,
    )

    if show_average:
        data, time, _, included = _stream_average_trace(
            channel, list(range(channel.num_trials)), entry.excluded_trials, active_pipe, fs
        )
        return data, time, f"average(n={len(included)})"

    if trial_index < 0 or trial_index >= channel.num_trials:
        raise IndexError(f"Trial index {trial_index} out of range (num_trials={channel.num_trials}).")
    raw_d, raw_t, was_unloaded = _read_sweep_streaming(channel, trial_index)
    try:
        if raw_d is None or raw_t is None:
            raise AnalysisError(f"Channel '{resolved_cid}' trial {trial_index} returned no data.")
        data = np.array(raw_d, dtype=float, copy=was_unloaded)
        time = np.array(raw_t, dtype=float, copy=was_unloaded)
        if active_pipe is not None:
            try:
                proc = active_pipe.process(data, fs, time_vector=time, trial_index=trial_index, units=channel.units)
            except TypeError:
                proc = active_pipe.process(data, fs, time_vector=time, trial_index=trial_index)
            if proc is not None:
                data = np.asarray(proc, dtype=float)
        return data, time, f"trial_{trial_index}"
    finally:
        _release_if_streamed(channel, trial_index, was_unloaded)


def _crop_preview_window(
    data: np.ndarray,
    time: np.ndarray,
    start_s: Optional[float],
    end_s: Optional[float],
) -> Tuple[np.ndarray, np.ndarray]:
    """Restrict preview waveform to optional [start_s, end_s] time bounds."""
    if start_s is None and end_s is None:
        return data, time
    t0 = float(start_s) if start_s is not None else float(time[0])
    t1 = float(end_s) if end_s is not None else float(time[-1])
    if t1 <= t0:
        raise ValueError("end_s must be greater than start_s.")
    mask = (time >= t0) & (time <= t1)
    if not np.any(mask):
        raise ValueError(f"No samples in requested time window [{t0}, {t1}] s.")
    return data[mask], time[mask]


def _build_nwb_session_metadata(
    rec: "Recording",
    entry_path: Path,
    session_metadata: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Populate required NWB 2.x / DANDI session metadata defaults on a copy of *session_metadata*."""
    meta = copy.deepcopy(session_metadata or {})
    rec_meta = rec.metadata if isinstance(getattr(rec, "metadata", None), dict) else {}
    meta.setdefault("session_description", f"Synaptipy export of {_strip_protocol_suffix(entry_path).name}")
    meta.setdefault("identifier", uuid.uuid4().hex)
    if not meta.get("session_start_time"):
        meta["session_start_time"] = rec.session_start_time_dt or datetime.now(timezone.utc)
    elif isinstance(meta["session_start_time"], str):
        meta["session_start_time"] = datetime.fromisoformat(meta["session_start_time"])
    meta.setdefault("subject_id", rec.subject_id or rec_meta.get("subject_id") or "subject_01")
    if "species" not in meta and rec_meta.get("species"):
        meta["species"] = rec_meta["species"]
    meta.setdefault("device_name", rec_meta.get("device_name") or "Generic Amplifier")
    meta.setdefault("device_description", rec_meta.get("device_description") or "Electrophysiology Recording Amplifier")
    return meta


def _write_batch_csv_and_provenance(
    export_df: Any,
    out_csv: Path,
    validated_files: List[Path],
    pipeline: List[Dict[str, Any]],
    channel_filter: Optional[List[str]],
    workers: int,
    ram_budget: float,
    parallelize_sweeps: bool,
    cross_file_average: bool,
    random_seed: Optional[int],
) -> Path:
    """Write formula-safe batch DataFrame CSV and companion *_provenance.json sidecar."""
    from synaptipy.infrastructure.exporters.csv_exporter import sanitize_dataframe_for_csv

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    safe_df = sanitize_dataframe_for_csv(export_df)
    safe_df.to_csv(out_csv, index=False)
    prov_path = out_csv.with_name(out_csv.stem + "_provenance.json")
    provenance = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "synaptipy_version": __version__,
        "runner": "HeadlessWorkspace.run_batch_pipeline",
        "input_files": [str(p) for p in validated_files],
        "pipeline": _json_safe_local(pipeline),
        "channel_filter": channel_filter,
        "max_workers": workers,
        "max_ram_gb": ram_budget,
        "parallelize_sweeps": bool(parallelize_sweeps),
        "cross_file_average": bool(cross_file_average),
        "random_seed": random_seed,
    }
    prov_path.write_text(json.dumps(provenance, indent=2), encoding="utf-8")
    return prov_path


class HeadlessWorkspace:
    """Thread-safe, RAM-aware headless session managing recordings, analyses, exports, and plots."""

    def __init__(
        self,
        *,
        allowed_roots: Optional[Sequence[Path | str]] = None,
        max_cached_recordings: Optional[int] = None,
        max_cached_runs: int = 24,
        max_ram_gb: Optional[float] = None,
        max_run_cache_bytes: Optional[int] = None,
        max_preprocessed_cache_bytes: Optional[int] = None,
        require_explicit_plugin_trust: bool = True,
        template_dir: Optional[Path] = None,
        settings_path: Optional[Path] = None,
    ) -> None:
        """Initialize thread-safe LRU caches, byte-bounded RAM budgets, and sandbox roots."""
        self._lock = threading.RLock()
        self._settings_path = Path(settings_path) if settings_path is not None else None
        persisted = read_headless_settings(self._settings_path)
        perf_cfg = persisted.get("performance") if isinstance(persisted.get("performance"), dict) else {}

        self._limits = recommended_low_end_limits()
        self.allowed_roots: Optional[List[Path]] = (
            [Path(root).expanduser().resolve(strict=False) for root in allowed_roots]
            if allowed_roots is not None
            else None
        )
        self._authorized_write_dirs: List[Path] = self._init_default_write_dirs()
        max_rec, ram_gb, workers = _resolve_workspace_budgets(
            self._limits,
            perf_cfg,
            max_cached_recordings,
            max_ram_gb,
        )
        self.max_cached_recordings: int = max_rec
        self.max_cached_runs: int = max(1, int(max_cached_runs))
        self.max_ram_gb: float = ram_gb
        self.max_workers: int = workers
        self.lazy_threshold_bytes: int = int(self._limits["lazy_threshold_bytes"])
        self.require_explicit_plugin_trust: bool = bool(require_explicit_plugin_trust)

        ram_bytes = int(self.max_ram_gb * (1024**3))
        default_run_budget = max(2 * 1024 * 1024, min(128 * 1024 * 1024, int(0.15 * ram_bytes)))
        default_prep_budget = max(1 * 1024 * 1024, min(64 * 1024 * 1024, int(0.08 * ram_bytes)))
        self.max_run_cache_bytes: int = (
            max(64 * 1024, int(max_run_cache_bytes)) if max_run_cache_bytes is not None else default_run_budget
        )
        self.max_preprocessed_cache_bytes: int = (
            max(64 * 1024, int(max_preprocessed_cache_bytes))
            if max_preprocessed_cache_bytes is not None
            else default_prep_budget
        )

        self._neo_adapter: Optional["NeoAdapter"] = None
        self._template_dir = Path(template_dir) if template_dir is not None else None
        self._template_mgr: Optional[ParameterTemplateManager] = None
        self._entries: OrderedDict[str, _WorkspaceRecordingEntry] = OrderedDict()
        self._runs: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._run_cache_bytes: int = 0
        self._preprocessed_cache: OrderedDict[Tuple[str, str, int, str, int], np.ndarray] = OrderedDict()
        self._preprocessed_cache_bytes: int = 0
        self._preprocessed_cache_hits: int = 0
        self._preprocessed_cache_misses: int = 0
        self._rec_seq: int = 0
        self._run_seq: int = 0
        self._plugins_bootstrapped: bool = False
        self._last_plugin_failures: List[Dict[str, str]] = []

    def _get_neo_adapter(self) -> "NeoAdapter":
        """Lazily construct NeoAdapter only when an actual recording file is opened."""
        with self._lock:
            if self._neo_adapter is None:
                from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

                self._neo_adapter = NeoAdapter()
            return self._neo_adapter

    def _ensure_plugins_loaded(self) -> None:
        """Lazily load built-in analyses and approved plugins once per workspace."""
        from synaptipy.application.headless.execution import _ensure_core_analyses_imported

        with self._lock:
            _ensure_core_analyses_imported()
            if self._plugins_bootstrapped:
                return
            failures = _invoke_plugin_loader(False, self.require_explicit_plugin_trust)
            self._last_plugin_failures = [
                {"file": getattr(f.path, "name", str(f.path)), "reason": str(f.reason)} for f in failures
            ]
            self._plugins_bootstrapped = True

    def _get_template_manager(self) -> ParameterTemplateManager:
        """Lazily instantiate ParameterTemplateManager so startup touches no directories."""
        with self._lock:
            if self._template_mgr is None:
                self._template_mgr = ParameterTemplateManager(template_dir=self._template_dir)
            return self._template_mgr

    def _init_default_write_dirs(self) -> List[Path]:
        """Seed initial session write directories (tempdir, writable non-root cwd, demo folder, configured MCP dirs)."""
        import os as _os
        import tempfile as _tempfile

        dirs: List[Path] = [
            Path(_tempfile.gettempdir()).resolve(strict=False),
            (Path.home() / "Documents" / "SynaptiPy_Demo").resolve(strict=False),
        ]
        try:
            cwd = Path.cwd().resolve(strict=False)
            is_fs_root = bool(cwd.anchor) and cwd == Path(cwd.anchor)
            if not is_fs_root and _os.access(cwd, _os.W_OK):
                dirs.append(cwd)
        except OSError:
            pass
        configured = get_configured_mcp_allowed_dirs(self._settings_path)
        if configured:
            for cdir in configured:
                if cdir not in dirs:
                    dirs.append(cdir)
        return dirs

    def _authorize_recording_parent(self, resolved_file: Path) -> None:
        """Automatically authorize a validated recording's parent directory tree for session exports."""
        parent = resolved_file.parent.resolve(strict=False)
        with self._lock:
            if parent not in self._authorized_write_dirs:
                self._authorized_write_dirs.append(parent)

    def _current_authorized_write_dirs(self) -> List[Path]:
        """Return active session write directories merged with any newly saved MCP Allowed Folders in Preferences."""
        with self._lock:
            merged = list(self._authorized_write_dirs)
        configured = get_configured_mcp_allowed_dirs(self._settings_path)
        if configured:
            for cdir in configured:
                if cdir not in merged:
                    merged.append(cdir)
        return merged

    def _validate_path(self, target: Path | str, must_exist: bool = False, *, for_write: bool = False) -> Path:
        """Enforce workspace allowed_roots or automatic recording-folder write scoping on *target*."""
        resolved = _validate_workspace_path(
            target,
            allowed_roots=self.allowed_roots,
            must_exist=must_exist,
            for_write=for_write,
            authorized_write_dirs=self._current_authorized_write_dirs() if for_write else None,
        )
        # Only authorize parent directory once the target is confirmed to exist as a real file on disk.
        if not for_write and resolved.is_file():
            self._authorize_recording_parent(resolved)
        return resolved

    def _resolve_entry(self, recording_id: str) -> _WorkspaceRecordingEntry:
        """Look up an open recording by ID or path and mark it most-recently-used."""
        key = str(recording_id)
        if key in self._entries:
            entry = self._entries.pop(key)
            self._entries[key] = entry
            return entry
        cand_phys = _strip_protocol_suffix(key).expanduser().resolve(strict=False)
        for eid, entry in list(self._entries.items()):
            entry_phys = _strip_protocol_suffix(entry.path).resolve(strict=False)
            if entry_phys == cand_phys and (str(entry.path) == key or "::" not in key):
                self._entries.pop(eid)
                self._entries[eid] = entry
                return entry
        raise KeyError(f"Recording '{recording_id}' is not open in this workspace.")

    def _invalidate_preprocessed_cache(self, recording_id: Optional[str] = None) -> None:
        """Purge cached preprocessed sweeps for *recording_id* (or all recordings when None)."""
        if recording_id is None:
            self._preprocessed_cache.clear()
            self._preprocessed_cache_bytes = 0
            return
        for cache_key in list(self._preprocessed_cache.keys()):
            if cache_key[0] == recording_id:
                arr = self._preprocessed_cache.pop(cache_key)
                self._preprocessed_cache_bytes = max(0, self._preprocessed_cache_bytes - int(arr.nbytes))

    def _process_sweep_cached(
        self,
        recording_id: str,
        channel_id: str,
        trial_index: int,
        pipeline: "SignalProcessingPipeline",
        pipeline_sig: str,
        data: np.ndarray,
        fs: float,
        time_vector: Optional[np.ndarray],
        *,
        units: Optional[str] = None,
    ) -> np.ndarray:
        """Execute or reuse a byte-bounded LRU cached float64 preprocessed sweep."""
        key = (recording_id, channel_id, int(trial_index), pipeline_sig, int(len(data)))
        with self._lock:
            if key in self._preprocessed_cache:
                cached = self._preprocessed_cache.pop(key)
                self._preprocessed_cache[key] = cached
                self._preprocessed_cache_hits += 1
                return cached.copy()

            self._preprocessed_cache_misses += 1
            processed = pipeline.process(data, fs, time_vector=time_vector, trial_index=trial_index, units=units)
            out = np.asarray(processed if processed is not None else data, dtype=float)
            arr_bytes = int(out.nbytes)
            if 0 < arr_bytes <= self.max_preprocessed_cache_bytes:
                snapshot = out.copy()
                snapshot.setflags(write=False)
                self._preprocessed_cache[key] = snapshot
                self._preprocessed_cache_bytes += arr_bytes
                while self._preprocessed_cache and self._preprocessed_cache_bytes > self.max_preprocessed_cache_bytes:
                    _, evicted = self._preprocessed_cache.popitem(last=False)
                    self._preprocessed_cache_bytes = max(0, self._preprocessed_cache_bytes - int(evicted.nbytes))
            return out

    def _materialize_reference_steps_for_channel(  # noqa: C901
        self,
        entry: _WorkspaceRecordingEntry,
        resolved_cid: str,
        steps: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Populate ``_reference_trials`` on any 'reference' step matching *resolved_cid*."""
        from synaptipy.core.analysis.preprocessing import resolve_reference_file_path

        materialized: List[Dict[str, Any]] = []
        target_ch = entry.recording.channels.get(resolved_cid)
        for raw_step in steps:
            step = copy.deepcopy(raw_step)
            if (
                str(step.get("type", "")).strip().lower() == "reference"
                and not step.get("_reference_trials")
                and not step.get("reference_trials")
            ):
                ref_path = resolve_reference_file_path(
                    _strip_protocol_suffix(entry.path),
                    reference_file=step.get("reference_file"),
                    pair_manifest_csv=step.get("pair_manifest_csv"),
                    control_token=str(step.get("control_token", "control")),
                )
                if ref_path is not None:
                    self._validate_path(ref_path, must_exist=True)
                    ref_rec = self._get_neo_adapter().read_recording(ref_path)
                    try:
                        ref_ch = ref_rec.channels.get(resolved_cid)
                        if ref_ch is None and target_ch is not None:
                            for cand in ref_rec.channels.values():
                                if cand.name == target_ch.name:
                                    ref_ch = cand
                                    break
                        if ref_ch is None and ref_rec.channels:
                            ref_ch = next(iter(ref_rec.channels.values()))
                        if ref_ch is not None:
                            ref_trials = [
                                np.array(ref_ch.get_data(i), dtype=float, copy=True)
                                for i in range(ref_ch.num_trials)
                                if ref_ch.get_data(i) is not None
                            ]
                            if ref_trials:
                                step["_reference_trials"] = ref_trials
                    finally:
                        _dispose_recording(ref_rec)
            materialized.append(step)
        return materialized

    def _active_pipeline_view(
        self,
        entry: _WorkspaceRecordingEntry,
        resolved_cid: str,
        apply_preprocessing: bool,
        *,
        override_steps: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Any]:
        """Return a caching pipeline proxy when preprocessing is active on *entry*, else None."""
        from synaptipy.core.processing_pipeline import SignalProcessingPipeline
        from synaptipy.shared.data_cache import pipeline_signature as _hash_pipeline_sig

        if not apply_preprocessing:
            return None
        base_steps = (
            override_steps
            if override_steps is not None
            else (entry.pipeline.get_steps() if entry.pipeline is not None else [])
        )
        if not base_steps:
            return None
        needs_ref = any(
            str(s.get("type", "")).strip().lower() == "reference"
            and not s.get("_reference_trials")
            and not s.get("reference_trials")
            for s in base_steps
        )
        eff_steps = (
            self._materialize_reference_steps_for_channel(entry, resolved_cid, base_steps) if needs_ref else base_steps
        )
        pipe_obj = SignalProcessingPipeline()
        pipe_obj.set_steps(eff_steps)
        sig = _hash_pipeline_sig(eff_steps)
        return _CachingPipelineView(self, entry.recording_id, resolved_cid, pipe_obj, sig)

    def _evict_excess_recordings(self) -> List[str]:
        """Evict least-recently-used recordings above max_cached_recordings and free memory."""
        evicted: List[str] = []
        while len(self._entries) > self.max_cached_recordings:
            old_id, old_entry = self._entries.popitem(last=False)
            self._invalidate_preprocessed_cache(old_id)
            _dispose_recording(old_entry.recording)
            evicted.append(old_id)
            log.debug("Evicted LRU recording '%s' (%s)", old_id, old_entry.path.name)
        return evicted

    def _evict_excess_runs(self) -> None:
        """Evict oldest cached analysis runs when exceeding count or byte budgets."""
        while len(self._runs) > self.max_cached_runs or (
            len(self._runs) > 1 and self._run_cache_bytes > self.max_run_cache_bytes
        ):
            _, removed = self._runs.popitem(last=False)
            self._run_cache_bytes = max(0, self._run_cache_bytes - int(removed.get("estimated_bytes", 0)))

    # ------------------------------------------------------------------
    # Group A: System Status & Supported Formats
    # ------------------------------------------------------------------

    def get_system_status(self) -> Dict[str, Any]:
        """Return hardware profile, memory/cache budgets, and Qt-free runtime state without heavy imports."""
        with self._lock:
            if self._plugins_bootstrapped:
                from synaptipy.application.headless.execution import list_executable_analyses

                reg_count = len(list_executable_analyses(include_plugins=True))
            else:
                reg_count = _CORE_EXECUTABLE_ANALYSIS_COUNT
            return {
                "synaptipy_version": __version__,
                "python_version": platform.python_version(),
                "platform": f"{platform.system()} {platform.release()}",
                "hardware_limits": dict(self._limits),
                "max_cached_recordings": self.max_cached_recordings,
                "max_cached_runs": self.max_cached_runs,
                "max_run_cache_bytes": self.max_run_cache_bytes,
                "run_cache_bytes": self._run_cache_bytes,
                "max_preprocessed_cache_bytes": self.max_preprocessed_cache_bytes,
                "preprocessed_cache_bytes": self._preprocessed_cache_bytes,
                "max_ram_gb": self.max_ram_gb,
                "max_workers": self.max_workers,
                "lazy_threshold_bytes": self.lazy_threshold_bytes,
                "open_recording_count": len(self._entries),
                "cached_run_count": len(self._runs),
                "allowed_roots": [str(r) for r in self.allowed_roots] if self.allowed_roots is not None else None,
                "require_explicit_plugin_trust": self.require_explicit_plugin_trust,
                "plugins_bootstrapped": self._plugins_bootstrapped,
                "qt_loaded": "PySide6" in sys.modules,
                "pyplot_loaded": "matplotlib.pyplot" in sys.modules,
                "core_analysis_count": _CORE_EXECUTABLE_ANALYSIS_COUNT,
                "registered_analysis_count": reg_count,
            }

    def list_supported_formats(self) -> Dict[str, Any]:
        """Return supported electrophysiology file extensions and Neo reader mappings without importing neo."""
        neo_mod = sys.modules.get("synaptipy.infrastructure.file_readers.neo_adapter")
        io_map: Dict[str, List[str]] = getattr(neo_mod, "IODict", _STATIC_IO_DICT)
        readers: Dict[str, List[str]] = {}
        ext_set: Set[str] = set()
        allow_pickle = is_pickle_format_allowed(settings_path=self._settings_path)
        for reader_name, exts in sorted(io_map.items()):
            if reader_name == "PickleIO" and not allow_pickle:
                continue
            if not exts:
                continue
            clean_exts = sorted({str(e).lower() for e in exts if str(e).strip()})
            readers[reader_name] = clean_exts
            ext_set.update(clean_exts)
        sorted_exts = sorted(ext_set)
        return {
            "total_extensions": len(sorted_exts),
            "extensions": sorted_exts,
            "readers": readers,
        }

    # ------------------------------------------------------------------
    # Group B: Recording Lifecycle & Peak-Preserving Preview
    # ------------------------------------------------------------------

    def open_recording(
        self,
        file_path: Path | str,
        *,
        lazy_load: Optional[bool] = None,
        recording_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Open (or reuse cached) recording within allowed_roots, enforcing LRU eviction."""
        from synaptipy.application.headless.loader import load_recording_cached, should_lazy_load

        raw_path = Path(file_path)
        resolved_phys = self._validate_path(raw_path, must_exist=True)
        target_key_path = _attach_protocol_suffix(resolved_phys, raw_path)

        with self._lock:
            for eid, existing in list(self._entries.items()):
                if existing.path == target_key_path and (recording_id is None or recording_id == eid):
                    self._entries.pop(eid)
                    self._entries[eid] = existing
                    info = self.inspect_recording(eid)
                    info["from_cache"] = True
                    return info

            eff_lazy = should_lazy_load(
                target_key_path,
                lazy_load=bool(lazy_load),
                threshold_bytes=self.lazy_threshold_bytes,
            )
            recording, _ = load_recording_cached(
                target_key_path,
                neo_adapter=self._get_neo_adapter(),
                cache=None,
                lazy_load=eff_lazy,
                threshold_bytes=self.lazy_threshold_bytes,
                allowed_roots=self.allowed_roots,
            )

            self._rec_seq += 1
            rec_id = str(recording_id).strip() if recording_id else f"rec_{self._rec_seq:04d}_{resolved_phys.stem}"
            if rec_id in self._entries:
                self._invalidate_preprocessed_cache(rec_id)
                _dispose_recording(self._entries.pop(rec_id).recording)

            self._entries[rec_id] = _WorkspaceRecordingEntry(
                recording_id=rec_id,
                path=target_key_path,
                recording=recording,
                lazy_loaded=eff_lazy,
                opened_utc=datetime.now(timezone.utc).isoformat(),
            )
            evicted = self._evict_excess_recordings()
            info = self.inspect_recording(rec_id)
            info["from_cache"] = False
            info["evicted_recording_ids"] = evicted
            return info

    def list_open_recordings(self) -> List[Dict[str, Any]]:
        """List summary metadata for all recordings currently open in the LRU cache."""
        with self._lock:
            out: List[Dict[str, Any]] = []
            for eid, entry in self._entries.items():
                rec = entry.recording
                out.append(
                    {
                        "recording_id": eid,
                        "file_name": _strip_protocol_suffix(entry.path).name,
                        "file_path": str(entry.path),
                        "lazy_loaded": entry.lazy_loaded,
                        "num_channels": rec.num_channels,
                        "max_trials": rec.max_trials,
                        "sampling_rate": float(rec.sampling_rate) if rec.sampling_rate else None,
                        "opened_utc": entry.opened_utc,
                    }
                )
            return out

    def get_recording(self, recording_id: str) -> "Recording":
        """Return the live Recording instance for *recording_id* (updates LRU recency)."""
        with self._lock:
            return self._resolve_entry(recording_id).recording

    def inspect_recording(self, recording_id: str) -> Dict[str, Any]:
        """Return detailed channel, trial, bounded metadata, and protocol inspection for *recording_id*."""
        with self._lock:
            entry = self._resolve_entry(recording_id)
            rec = entry.recording
            channels_info = [_summarize_channel(cid, ch) for cid, ch in rec.channels.items()]
            has_prep = bool(entry.pipeline is not None and entry.pipeline.get_steps())
            return {
                "recording_id": entry.recording_id,
                "file_name": _strip_protocol_suffix(entry.path).name,
                "file_path": str(entry.path),
                "lazy_loaded": entry.lazy_loaded,
                "opened_utc": entry.opened_utc,
                "sampling_rate": float(rec.sampling_rate) if rec.sampling_rate else None,
                "duration_s": float(rec.duration) if rec.duration is not None else None,
                "num_channels": rec.num_channels,
                "max_trials": rec.max_trials,
                "subject_id": rec.subject_id,
                "cell_id": rec.cell_id,
                "recording_temperature": rec.recording_temperature,
                "imported_protocol_label": rec.imported_protocol_label,
                "excluded_trials": sorted(entry.excluded_trials),
                "has_preprocessing": has_prep,
                "protocol_map": rec.protocol_map.as_dict(),
                "metadata": _sanitize_metadata_tree(rec.metadata),
                "channels": channels_info,
            }

    def update_recording_metadata(
        self,
        recording_id: str,
        *,
        subject_id: Optional[str] = None,
        cell_id: Optional[str] = None,
        recording_temperature: Optional[float] = None,
        metadata_updates: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Update biological hierarchy fields and custom metadata on an open recording."""
        with self._lock:
            entry = self._resolve_entry(recording_id)
            rec = entry.recording
            if subject_id is not None:
                rec.subject_id = str(subject_id)
            if cell_id is not None:
                rec.cell_id = str(cell_id)
            if recording_temperature is not None:
                rec.recording_temperature = float(recording_temperature)
            if isinstance(metadata_updates, dict):
                rec.metadata.update(copy.deepcopy(metadata_updates))
            return self.inspect_recording(entry.recording_id)

    def get_trace_preview(
        self,
        recording_id: str,
        channel_id: str,
        *,
        trial_index: int = 0,
        show_average: bool = False,
        apply_preprocessing: bool = True,
        start_s: Optional[float] = None,
        end_s: Optional[float] = None,
        max_points: int = 600,
    ) -> Dict[str, Any]:
        """Return a compact peak-preserving min-max decimated trace preview and full-precision float64 stats."""
        from synaptipy.application.headless.execution import _resolve_channel_entry, downsample_trace_minmax

        with self._lock:
            entry = self._resolve_entry(recording_id)
            resolved_cid, channel = _resolve_channel_entry(entry.recording, channel_id)
            fs = float(channel.sampling_rate or entry.recording.sampling_rate or 1.0)
            active_pipe = self._active_pipeline_view(entry, resolved_cid, apply_preprocessing)

            data, time, source_lbl = _load_preview_trace_data(
                entry, channel, resolved_cid, fs, trial_index, show_average, active_pipe
            )
            data, time = _crop_preview_window(data, time, start_s, end_s)

            stats = _compute_trace_stats(data, time)
            budget = max(4, min(int(max_points), 10000))
            dec_y, dec_t = downsample_trace_minmax(data, time, max_points=budget)
            finite_y = dec_y[np.isfinite(dec_y)]
            max_abs = float(np.max(np.abs(finite_y))) if finite_y.size > 0 else 0.0
            y_decimals = max(4, min(16, int(math.ceil(-math.log10(max_abs))) + 5)) if (0.0 < max_abs < 1.0) else 4
            return {
                "recording_id": entry.recording_id,
                "channel_id": resolved_cid,
                "channel_name": channel.name or resolved_cid,
                "units": channel.units,
                "sampling_rate": fs,
                "source": source_lbl,
                "preprocessed": active_pipe is not None,
                "raw_sample_count": int(data.size),
                "returned_points": int(dec_y.size),
                "time_s": _json_safe_local(np.round(dec_t, 6)),
                "data": _json_safe_local(np.round(dec_y, y_decimals)),
                "stats": stats,
            }

    def close_recording(self, recording_id: str) -> Dict[str, Any]:
        """Close *recording_id*, release Neo file descriptors, clear sweep cache, and invoke gc.collect()."""
        with self._lock:
            entry = self._resolve_entry(recording_id)
            rec_id = entry.recording_id
            self._entries.pop(rec_id, None)
            self._invalidate_preprocessed_cache(rec_id)
            _dispose_recording(entry.recording)
            return {
                "closed": True,
                "recording_id": rec_id,
                "open_recording_count": len(self._entries),
            }

    def close_all(self) -> int:
        """Close every open recording and clear all cached run and sweep payloads."""
        with self._lock:
            count = len(self._entries)
            for entry in list(self._entries.values()):
                _dispose_recording(entry.recording)
            self._entries.clear()
            self._runs.clear()
            self._run_cache_bytes = 0
            self._invalidate_preprocessed_cache(None)
            gc.collect()
            return count

    # ------------------------------------------------------------------
    # Group C: Trial QC & Protocol Map
    # ------------------------------------------------------------------

    def assess_recording_qc(self, recording_id: str, channel_id: Optional[str] = None) -> Dict[str, Any]:
        """Stream-evaluate trial eligibility across all sweeps of a channel."""
        from synaptipy.application.headless.execution import (
            _read_sweep_streaming,
            _release_if_streamed,
            _resolve_channel_entry,
        )

        with self._lock:
            entry = self._resolve_entry(recording_id)
            rec = entry.recording
            if not rec.channels:
                raise AnalysisError("Recording contains no channels.")
            sel_cid = channel_id if channel_id is not None else next(iter(rec.channels.keys()))
            resolved_cid, channel = _resolve_channel_entry(rec, sel_cid)
            decisions: List[TrialQCDecision] = []
            for idx in range(channel.num_trials):
                raw_d, raw_t, was_unloaded = _read_sweep_streaming(channel, idx)
                try:
                    decisions.append(
                        assess_trial_eligibility(raw_d, raw_t, idx, manually_excluded=entry.excluded_trials)
                    )
                finally:
                    _release_if_streamed(channel, idx, was_unloaded)
            summary = summarise_trial_qc(decisions)
            summary["recording_id"] = entry.recording_id
            summary["channel_id"] = resolved_cid
            summary["manually_excluded_trials"] = sorted(entry.excluded_trials)
            summary["decisions"] = [d.as_dict() for d in decisions]
            return summary

    def set_excluded_trials(self, recording_id: str, excluded_trials: Iterable[int]) -> Dict[str, Any]:
        """Set manual trial exclusion indices for an open recording."""
        with self._lock:
            entry = self._resolve_entry(recording_id)
            max_tr = entry.recording.max_trials
            cleaned: Set[int] = set()
            for idx in excluded_trials:
                val = int(idx)
                if val < 0 or (max_tr > 0 and val >= max_tr):
                    raise IndexError(f"Trial index {val} out of range (max_trials={max_tr}).")
                cleaned.add(val)
            entry.excluded_trials = cleaned
            return {
                "recording_id": entry.recording_id,
                "excluded_trials": sorted(entry.excluded_trials),
            }

    def get_protocol_map(self, recording_id: str) -> Dict[str, Any]:
        """Return the serialized ProtocolMap for *recording_id*."""
        with self._lock:
            entry = self._resolve_entry(recording_id)
            return {
                "recording_id": entry.recording_id,
                "protocol_map": entry.recording.protocol_map.as_dict(),
            }

    def assign_protocol(
        self,
        recording_id: str,
        protocol_family: str,
        trial_indices: Sequence[int],
        *,
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
        source: str = "manual",
        verified: bool = True,
        parameters: Optional[Dict[str, Any]] = None,
        label: str = "",
        is_analysis_segment: bool = True,
    ) -> Dict[str, Any]:
        """Add a ProtocolAssignment to an open recording's ProtocolMap."""
        with self._lock:
            entry = self._resolve_entry(recording_id)
            assignment = ProtocolAssignment(
                protocol_family=protocol_family,
                trial_indices=tuple(int(i) for i in trial_indices),
                start_time=start_time,
                end_time=end_time,
                source=source,  # type: ignore[arg-type]
                verified=bool(verified),
                parameters=dict(parameters or {}),
                label=label,
                is_analysis_segment=bool(is_analysis_segment),
            )
            entry.recording.protocol_map.add(assignment)
            return {
                "recording_id": entry.recording_id,
                "assignment": _json_safe_local(assignment.as_dict()),
                "protocol_map": _json_safe_local(entry.recording.protocol_map.as_dict()),
            }

    def clear_protocol_map(self, recording_id: str, assignment_id: Optional[str] = None) -> Dict[str, Any]:
        """Remove a specific protocol assignment or reset the entire ProtocolMap."""
        with self._lock:
            entry = self._resolve_entry(recording_id)
            removed = True
            if assignment_id:
                removed = entry.recording.protocol_map.remove(str(assignment_id))
            else:
                entry.recording.protocol_map = ProtocolMap()
            return {
                "recording_id": entry.recording_id,
                "removed": removed,
                "protocol_map": _json_safe_local(entry.recording.protocol_map.as_dict()),
            }

    # ------------------------------------------------------------------
    # Group D: Signal Conditioning (Preprocessing)
    # ------------------------------------------------------------------

    def list_preprocessors(self) -> Dict[str, Any]:
        """List built-in SignalProcessingPipeline step schemas and registered batch preprocessors."""
        from synaptipy.core.analysis.registry import AnalysisRegistry

        self._ensure_plugins_loaded()
        batch_procs: List[Dict[str, Any]] = []
        for name in sorted(AnalysisRegistry.list_preprocessing()):
            meta = AnalysisRegistry.get_metadata(name)
            batch_procs.append(
                {
                    "name": name,
                    "label": str(meta.get("label") or name),
                    "description": str(meta.get("description") or ""),
                    "ui_params": _json_safe_local(meta.get("ui_params", []) or []),
                }
            )
        return {
            "pipeline_step_types": {
                "baseline": ["mean", "median", "mode", "linear", "region"],
                "filter": ["lowpass", "highpass", "bandpass", "notch", "comb"],
                "artifact": ["linear", "hold", "zero", "analyseppr", "analyseppr_pass2"],
                "reference": ["sweep_by_sweep", "reference_mean"],
            },
            "registered_preprocessors": batch_procs,
        }

    def configure_preprocessing(
        self,
        recording_id: str,
        settings: Optional[Dict[str, Any] | List[Dict[str, Any]]],
    ) -> Dict[str, Any]:
        """Configure non-destructive SignalProcessingPipeline conditioning and reset cached sweeps."""
        from synaptipy.application.headless.preprocessing import (
            build_pipeline,
            normalize_preprocessing_slots,
            steps_from_settings,
        )

        with self._lock:
            entry = self._resolve_entry(recording_id)
            self._invalidate_preprocessed_cache(entry.recording_id)
            steps = steps_from_settings(settings)
            for st in steps:
                for path_k in ("reference_file", "pair_manifest_csv"):
                    raw_ref = st.get(path_k)
                    if raw_ref:
                        self._validate_path(raw_ref, must_exist=True)
            is_slot_dict = isinstance(settings, dict) and "type" not in settings
            entry.preprocessing_settings = (
                normalize_preprocessing_slots(settings) if is_slot_dict else copy.deepcopy(settings)
            )
            entry.pipeline = build_pipeline(settings) if steps else None
            entry.pipeline_signature = (
                json.dumps(_json_safe_local(steps), sort_keys=True, separators=(",", ":")) if steps else ""
            )
            return self.get_preprocessing(entry.recording_id)

    def get_preprocessing(self, recording_id: str) -> Dict[str, Any]:
        """Inspect active preprocessing pipeline steps on *recording_id*."""
        with self._lock:
            entry = self._resolve_entry(recording_id)
            steps = entry.pipeline.get_steps() if entry.pipeline is not None else []
            return {
                "recording_id": entry.recording_id,
                "active": bool(steps),
                "steps": _json_safe_local(steps),
                "settings": _json_safe_local(entry.preprocessing_settings),
            }

    def clear_preprocessing(self, recording_id: str) -> Dict[str, Any]:
        """Clear all active preprocessing steps and invalidate cached preprocessed sweeps."""
        with self._lock:
            entry = self._resolve_entry(recording_id)
            self._invalidate_preprocessed_cache(entry.recording_id)
            entry.preprocessing_settings = None
            entry.pipeline = None
            entry.pipeline_signature = ""
            return self.get_preprocessing(entry.recording_id)

    # ------------------------------------------------------------------
    # Group E: Single/Multi-Sweep Analysis & Paginated Events
    # ------------------------------------------------------------------

    def list_analyses(self, include_plugins: bool = True, *, compact: bool = True) -> List[Dict[str, Any]]:
        """List executable analyses (compact summary by default; pass compact=False for full prose)."""
        from synaptipy.application.headless.execution import (
            _ensure_core_analyses_imported,
            list_executable_analyses,
        )

        if include_plugins:
            self._ensure_plugins_loaded()
        else:
            _ensure_core_analyses_imported()
        return list_executable_analyses(include_plugins=include_plugins, compact=compact)

    def get_analysis_schema(self, analysis_name: str) -> Dict[str, Any]:
        """Return parameter and plot schema for *analysis_name*."""
        from synaptipy.application.headless.execution import get_analysis_schema_dict

        self._ensure_plugins_loaded()
        return get_analysis_schema_dict(analysis_name)

    def run_analysis(
        self,
        recording_id: str,
        analysis_name: str,
        channel_id: str,
        *,
        scope: str = "first_trial",
        trial_index: int = 0,
        trial_indices: Optional[Sequence[int]] = None,
        params: Optional[Dict[str, Any]] = None,
        secondary_channel_id: Optional[str] = None,
        time_window: Optional[Tuple[float, float]] = None,
        apply_preprocessing: bool = True,
    ) -> Dict[str, Any]:
        """Execute an analysis on *recording_id*, cache the run within byte limits, and return sanitized metrics."""
        from synaptipy.application.headless.execution import (
            _resolve_channel_entry,
            execute_recording_analysis,
        )

        self._ensure_plugins_loaded()
        with self._lock:
            entry = self._resolve_entry(recording_id)
            resolved_cid, _ = _resolve_channel_entry(entry.recording, channel_id)
            active_pipe = self._active_pipeline_view(entry, resolved_cid, apply_preprocessing)
            exec_out = execute_recording_analysis(
                entry.recording,
                analysis_name,
                resolved_cid,
                scope=scope,
                trial_index=trial_index,
                trial_indices=trial_indices,
                excluded_trials=entry.excluded_trials,
                pipeline=active_pipe,
                params=params,
                secondary_channel_id=secondary_channel_id,
                time_window=time_window,
            )

            self._run_seq += 1
            run_id = f"run_{self._run_seq:04d}"
            file_name = _strip_protocol_suffix(entry.path).name
            raw_m_cached = exec_out["raw_metrics"]
            est_bytes = _estimate_payload_nbytes(raw_m_cached)
            if est_bytes > self.max_run_cache_bytes and isinstance(raw_m_cached, dict):
                for heavy_k in ("_artifact_cleaned_trace", "_cleaned_trace_bundle"):
                    raw_m_cached.pop(heavy_k, None)
                est_bytes = _estimate_payload_nbytes(raw_m_cached)
            eff_tr_idx = int(exec_out.get("effective_trial_index", trial_index))
            eff_params_stored = copy.deepcopy(exec_out.get("effective_params") or params or {})
            pipe_steps_snap = copy.deepcopy(active_pipe.get_steps()) if active_pipe is not None else []
            self._runs[run_id] = {
                "run_id": run_id,
                "created_utc": datetime.now(timezone.utc).isoformat(),
                "recording_id": entry.recording_id,
                "file_name": file_name,
                "file_path": str(entry.path),
                "analysis_name": exec_out["analysis_name"],
                "channel_id": exec_out["channel_id"],
                "channel_name": exec_out.get("channel_name", exec_out["channel_id"]),
                "channel_units": exec_out["channel_units"],
                "scope": exec_out["scope"],
                "trial_index": eff_tr_idx,
                "sampling_rate": exec_out["sampling_rate"],
                "params": eff_params_stored,
                "apply_preprocessing": active_pipe is not None,
                "pipeline_steps": pipe_steps_snap,
                "public_metrics": exec_out["public_metrics"],
                "raw_metrics": raw_m_cached,
                "total_events": exec_out["total_events"],
                "qc_summary": exec_out["qc_summary"],
                "estimated_bytes": est_bytes,
            }
            self._run_cache_bytes += est_bytes
            self._evict_excess_runs()

            return {
                "run_id": run_id,
                "recording_id": entry.recording_id,
                "file_name": file_name,
                "analysis_name": exec_out["analysis_name"],
                "channel_id": exec_out["channel_id"],
                "channel_name": exec_out.get("channel_name", exec_out["channel_id"]),
                "channel_units": exec_out["channel_units"],
                "scope": exec_out["scope"],
                "trial_index": eff_tr_idx,
                "sampling_rate": exec_out["sampling_rate"],
                "metrics": exec_out["public_metrics"],
                "total_events": exec_out["total_events"],
                "qc_summary": _json_safe_local(exec_out["qc_summary"]),
                "warnings": _json_safe_local(raw_m_cached.get("_warnings", [])),
            }

    def get_detected_events(self, run_id: str, *, offset: int = 0, limit: int = 100) -> Dict[str, Any]:
        """Return a paginated slice of per-event kinetics for a cached analysis *run_id*."""
        from synaptipy.application.headless.execution import extract_per_event_rows

        with self._lock:
            if run_id not in self._runs:
                raise KeyError(f"Analysis run '{run_id}' not found in workspace cache.")
            run = self._runs.pop(run_id)
            self._runs[run_id] = run
            page = extract_per_event_rows(run["raw_metrics"], offset=offset, limit=limit)
            page["run_id"] = run_id
            page["recording_id"] = run["recording_id"]
            page["analysis_name"] = run["analysis_name"]
            return page

    # ------------------------------------------------------------------
    # Group F: Batch Cohort & Parameter Templates
    # ------------------------------------------------------------------

    def _validate_batch_files(self, files: Sequence[Path | str]) -> List[Path]:
        """Validate batch input paths against allowed_roots while preserving ::protocol suffixes."""
        validated: List[Path] = []
        for raw_f in files:
            p_raw = Path(raw_f)
            resolved_phys = self._validate_path(p_raw, must_exist=True)
            validated.append(_attach_protocol_suffix(resolved_phys, p_raw))
        return validated

    def run_batch_pipeline(
        self,
        files: Sequence[Path | str],
        pipeline: List[Dict[str, Any]],
        *,
        channel_filter: Optional[List[str]] = None,
        output_csv_path: Optional[Path | str] = None,
        max_workers: Optional[int] = None,
        max_ram_gb: Optional[float] = None,
        parallelize_sweeps: bool = False,
        cross_file_average: bool = False,
        random_seed: Optional[int] = None,
        max_preview_rows: int = 10,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """Execute BatchAnalysisEngine with hardware RAM defaults, column summaries, and optional progress callback."""
        from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine

        if not files or not isinstance(pipeline, list) or not pipeline:
            raise ValueError("Both 'files' and 'pipeline' must be non-empty.")

        self._ensure_plugins_loaded()
        validated_files = self._validate_batch_files(files)
        for task in pipeline:
            if not isinstance(task, dict):
                continue
            p_sub = task.get("params") if isinstance(task.get("params"), dict) else {}
            for path_k in ("reference_file", "pair_manifest_csv"):
                for container in (task, p_sub):
                    raw_ext = container.get(path_k)
                    if raw_ext:
                        self._validate_path(raw_ext, must_exist=True)
        out_csv = (
            self._validate_path(output_csv_path, must_exist=False, for_write=True)
            if output_csv_path is not None
            else None
        )

        workers = int(max_workers) if max_workers is not None else self.max_workers
        ram_budget = float(max_ram_gb) if max_ram_gb is not None else self.max_ram_gb

        engine = BatchAnalysisEngine(
            max_workers=workers,
            max_ram_allocation_gb=ram_budget,
            random_seed=random_seed,
            parallelize_sweeps=bool(parallelize_sweeps),
            require_explicit_plugin_trust=self.require_explicit_plugin_trust,
        )
        df = engine.run_batch(
            validated_files,
            pipeline,
            progress_callback=progress_callback,
            channel_filter=channel_filter,
            cross_file_average=bool(cross_file_average),
        )
        raw_batch_records = df.to_dict(orient="records") if not df.empty else []
        private_cols = [col for col in df.columns if str(col).startswith("_")]
        export_df = df.drop(columns=private_cols) if private_cols else df

        prov_path: Optional[Path] = None
        if out_csv is not None:
            from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter

            out_ext = out_csv.suffix.lower()
            eff_fmt = "xlsx" if out_ext == ".xlsx" else ("json" if out_ext == ".json" else "wide")
            if raw_batch_records:
                CSVExporter().export_results(raw_batch_records, out_csv, layout=eff_fmt)
            else:
                _write_batch_csv_and_provenance(
                    export_df,
                    out_csv,
                    validated_files,
                    pipeline,
                    channel_filter,
                    workers,
                    ram_budget,
                    parallelize_sweeps,
                    cross_file_average,
                    random_seed,
                )
            prov_path = out_csv.with_name(out_csv.stem + "_provenance.json")
            provenance = {
                "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                "synaptipy_version": __version__,
                "runner": "HeadlessWorkspace.run_batch_pipeline",
                "layout": eff_fmt,
                "input_files": [str(p) for p in validated_files],
                "pipeline": _json_safe_local(pipeline),
                "channel_filter": channel_filter,
                "max_workers": workers,
                "max_ram_gb": ram_budget,
                "parallelize_sweeps": bool(parallelize_sweeps),
                "cross_file_average": bool(cross_file_average),
                "random_seed": random_seed,
            }
            prov_path.write_text(json.dumps(provenance, indent=2), encoding="utf-8")

        preview_rows = _json_safe_local(export_df.head(max(0, int(max_preview_rows))).to_dict(orient="records"))
        return {
            "row_count": int(len(export_df)),
            "columns": [str(c) for c in export_df.columns],
            "column_summaries": _summarize_batch_numeric_columns(export_df),
            "preview_rows": preview_rows,
            "output_csv_path": str(out_csv) if out_csv is not None else None,
            "provenance_path": str(prov_path) if prov_path is not None else None,
            "max_workers_used": workers,
            "max_ram_gb_used": ram_budget,
        }

    def list_parameter_templates(
        self,
        analysis_type: str = "",
        include_builtin: bool = True,
    ) -> List[Dict[str, Any]]:
        """List saved user parameter templates and optional built-in protocol templates."""
        mgr = self._get_template_manager()
        items: List[Dict[str, Any]] = [dict(t, builtin=False) for t in mgr.list_templates(analysis_type=analysis_type)]
        if not include_builtin:
            return items
        existing_names = {t.get("name") for t in items}
        for builtin in mgr.get_builtin_templates():
            b_type = builtin.get("analysis_type", "")
            if (not analysis_type or b_type == analysis_type) and builtin.get("name") not in existing_names:
                items.append(
                    {
                        "name": builtin["name"],
                        "description": builtin.get("description", ""),
                        "analysis_type": b_type,
                        "builtin": True,
                    }
                )
        return items

    def save_parameter_template(
        self,
        name: str,
        parameters: Dict[str, Any],
        description: str = "",
        analysis_type: str = "",
    ) -> Dict[str, Any]:
        """Persist a reusable JSON parameter template."""
        mgr = self._get_template_manager()
        path = mgr.save_template(
            name=name,
            parameters=_json_safe_local(parameters),
            description=description,
            analysis_type=analysis_type,
        )
        return {
            "name": name,
            "description": description,
            "analysis_type": analysis_type,
            "path": str(path),
        }

    def load_parameter_template(self, name: str) -> Dict[str, Any]:
        """Load parameters from a saved user template or built-in workflow template."""
        mgr = self._get_template_manager()
        loaded = mgr.load_template(name)
        if loaded is not None:
            return {"name": name, "builtin": False, "parameters": _json_safe_local(loaded)}
        for builtin in mgr.get_builtin_templates():
            if builtin.get("name") == name:
                return {
                    "name": name,
                    "builtin": True,
                    "analysis_type": builtin.get("analysis_type", ""),
                    "parameters": _json_safe_local(builtin.get("parameters", {})),
                }
        raise KeyError(f"Parameter template '{name}' not found.")

    # ------------------------------------------------------------------
    # Group G: Headless Plotting, CSV/NWB Export & Methods Text
    # ------------------------------------------------------------------

    def render_plot(
        self,
        recording_id: str,
        channel_id: str,
        *,
        trial_index: int = 0,
        show_average: bool = False,
        apply_preprocessing: bool = True,
        run_id: Optional[str] = None,
        analysis_name: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
        start_s: Optional[float] = None,
        end_s: Optional[float] = None,
        output_path: Optional[Path | str] = None,
        dpi: Optional[int] = None,
        max_plot_points: int = 4000,
        figure_type: str = "trace",
    ) -> bytes:
        """Render a trace or derived summary figure (`figure_type='trace'|'summary'|'auto'`) as PNG bytes."""
        from synaptipy.application.headless.execution import _resolve_channel_entry
        from synaptipy.application.headless.plotting import (
            has_summary_figure_data,
            render_summary_figure,
            render_trace_figure,
        )

        fig_mode = str(figure_type or "trace").strip().lower()
        if fig_mode not in ("trace", "summary", "auto"):
            raise ValueError(f"Unsupported figure_type '{figure_type}'; expected 'trace', 'summary', or 'auto'.")
        if run_id is not None or analysis_name is not None:
            self._ensure_plugins_loaded()
        out_file = (
            self._validate_path(output_path, must_exist=False, for_write=True) if output_path is not None else None
        )
        with self._lock:
            entry = self._resolve_entry(recording_id)
            resolved_cid, _ = _resolve_channel_entry(entry.recording, channel_id)
            raw_metrics: Optional[Dict[str, Any]] = None
            eff_analysis = analysis_name
            eff_params = params
            eff_trial = int(trial_index)
            eff_apply_prep = bool(apply_preprocessing)
            override_pipe_steps: Optional[List[Dict[str, Any]]] = None
            if run_id is not None:
                if run_id not in self._runs:
                    raise KeyError(f"Analysis run '{run_id}' not found in workspace cache.")
                run = self._runs[run_id]
                raw_metrics = run["raw_metrics"]
                eff_analysis = eff_analysis or run["analysis_name"]
                eff_params = run.get("params") if eff_params is None else eff_params
                eff_apply_prep = bool(run.get("apply_preprocessing", False)) and bool(apply_preprocessing)
                override_pipe_steps = run.get("pipeline_steps") if eff_apply_prep else []
                per_tr = raw_metrics.get("_per_trial_raw") if isinstance(raw_metrics, dict) else None
                if not show_average and fig_mode == "trace" and isinstance(per_tr, list) and per_tr:
                    matched_m = next((sw_m for sw_i, sw_m in per_tr if int(sw_i) == eff_trial), None)
                    if matched_m is not None:
                        raw_metrics = matched_m
                    else:
                        eff_trial, raw_metrics = int(per_tr[0][0]), per_tr[0][1]
                elif isinstance(run.get("trial_index"), int) and run["trial_index"] >= 0 and trial_index == 0:
                    eff_trial = int(run["trial_index"])

            use_summary = fig_mode == "summary" or (
                fig_mode == "auto" and has_summary_figure_data(eff_analysis, raw_metrics)
            )
            if use_summary:
                return render_summary_figure(
                    entry.recording,
                    resolved_cid,
                    eff_analysis,
                    raw_metrics,
                    params=eff_params,
                    output_path=out_file,
                    dpi=dpi,
                )

            active_pipe = self._active_pipeline_view(
                entry,
                resolved_cid,
                eff_apply_prep,
                override_steps=override_pipe_steps,
            )
            return render_trace_figure(
                entry.recording,
                resolved_cid,
                trial_index=eff_trial,
                show_average=show_average,
                excluded_trials=entry.excluded_trials,
                pipeline=active_pipe,
                analysis_name=eff_analysis,
                raw_metrics=raw_metrics,
                params=eff_params,
                start_s=start_s,
                end_s=end_s,
                output_path=out_file,
                dpi=dpi,
                max_plot_points=max_plot_points,
            )

    def _collect_export_rows(
        self,
        run_ids: Optional[Sequence[str]],
        *,
        expected_recording_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Build CSVExporter/NWBExporter-compatible result dicts from selected or all cached runs."""
        target_ids = list(run_ids) if run_ids is not None else list(self._runs.keys())
        rows: List[Dict[str, Any]] = []
        for rid in target_ids:
            if rid not in self._runs:
                raise KeyError(f"Analysis run '{rid}' not found in workspace cache.")
            run = self._runs[rid]
            if expected_recording_id is not None and run.get("recording_id") != expected_recording_id:
                raise ValueError(
                    f"Run '{rid}' belongs to recording '{run.get('recording_id')}', " f"not '{expected_recording_id}'."
                )
            ch_name = str(run.get("channel_name") or run["channel_id"])
            raw_m = run["raw_metrics"]
            per_tr = raw_m.get("_per_trial_raw") if isinstance(raw_m, dict) else None
            if isinstance(per_tr, list) and per_tr:
                for sw_idx, sw_raw in per_tr:
                    row_item: Dict[str, Any] = {
                        "run_id": run["run_id"],
                        "file_name": run["file_name"],
                        "source_file_name": run["file_name"],
                        "file_path": run["file_path"],
                        "source_file_path": run["file_path"],
                        "channel_id": run["channel_id"],
                        "channel_name": ch_name,
                        "channel": ch_name,
                        "channel_units": run["channel_units"],
                        "analysis_name": run["analysis_name"],
                        "analysis": run["analysis_name"],
                        "scope": run["scope"],
                        "trial_index": int(sw_idx),
                        "sampling_rate": run["sampling_rate"],
                        "metrics": sw_raw,
                    }
                    if isinstance(sw_raw, dict) and isinstance(sw_raw.get("_raw_arrays"), dict):
                        row_item["_raw_arrays"] = sw_raw["_raw_arrays"]
                    rows.append(row_item)
            else:
                row_item = {
                    "run_id": run["run_id"],
                    "file_name": run["file_name"],
                    "source_file_name": run["file_name"],
                    "file_path": run["file_path"],
                    "source_file_path": run["file_path"],
                    "channel_id": run["channel_id"],
                    "channel_name": ch_name,
                    "channel": ch_name,
                    "channel_units": run["channel_units"],
                    "analysis_name": run["analysis_name"],
                    "analysis": run["analysis_name"],
                    "scope": run["scope"],
                    "trial_index": run["trial_index"],
                    "sampling_rate": run["sampling_rate"],
                    "metrics": raw_m,
                }
                if isinstance(raw_m, dict) and isinstance(raw_m.get("_raw_arrays"), dict):
                    row_item["_raw_arrays"] = raw_m["_raw_arrays"]
                rows.append(row_item)
        return rows

    def export_results_csv(
        self,
        output_path: Path | str,
        *,
        run_ids: Optional[Sequence[str]] = None,
        results: Optional[List[Dict[str, Any]]] = None,
        analysis_config: Optional[Dict[str, Any]] = None,
        layout: str = "wide",
        aggregate_by_file: bool = True,
        group_by_key: str = "Condition",
        metric: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Export cached runs or explicit rows via unified CSVExporter (`wide`, `tidy`, `prism`, `xlsx`, `json`)."""
        from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter

        out_path = self._validate_path(output_path, must_exist=False, for_write=True)
        with self._lock:
            rows = list(results) if results is not None else self._collect_export_rows(run_ids)
        if not rows:
            raise ExportError("No analysis results available to export.")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        eff_layout = str(layout or "wide").strip().lower()
        if eff_layout == "wide":
            if out_path.suffix.lower() == ".xlsx":
                eff_layout = "xlsx"
            elif out_path.suffix.lower() == ".json":
                eff_layout = "json"
        if not CSVExporter().export_results(
            rows,
            out_path,
            layout=eff_layout,
            analysis_config=analysis_config,
            aggregate_by_file=aggregate_by_file,
            group_by_key=group_by_key,
            metric=metric,
        ):
            raise ExportError(f"CSVExporter failed to write '{eff_layout}' results to '{out_path}'.")
        prov_path = out_path.with_name(out_path.stem + "_provenance.json")
        return {
            "exported": True,
            "layout": eff_layout,
            "output_path": str(out_path),
            "provenance_path": str(prov_path) if prov_path.is_file() else None,
            "row_count": len(rows),
        }

    def export_traces(
        self,
        recording_id: str,
        output_path: Path | str,
        *,
        fmt: str = "auto",
        mode: str = "raw",
        trial_indices: Optional[Sequence[int]] = None,
        channel_ids: Optional[Sequence[str]] = None,
        split_by_sweep: bool = False,
        include_commands: bool = True,
    ) -> Dict[str, Any]:
        """Export raw, preprocessed, or averaged waveform traces to CSV, TSV, MAT, or NPZ."""
        from synaptipy.application.headless.execution import _resolve_channel_entry
        from synaptipy.infrastructure.exporters.trace_exporter import TraceExporter

        out_path = self._validate_path(output_path, must_exist=False, for_write=True)
        with self._lock:
            entry = self._resolve_entry(recording_id)
            pipe = None
            if str(mode).strip().lower() in ("preprocessed", "averaged"):
                first_cid = next(iter(entry.recording.channels.keys()), None)
                if channel_ids:
                    first_cid, _ = _resolve_channel_entry(entry.recording, str(channel_ids[0]))
                if first_cid is not None:
                    pipe = self._active_pipeline_view(entry, str(first_cid), True)
            return TraceExporter.export_traces(
                entry.recording,
                out_path,
                fmt=fmt,
                mode=mode,
                pipeline=pipe,
                trial_indices=trial_indices,
                channel_ids=channel_ids,
                split_by_sweep=split_by_sweep,
                include_commands=include_commands,
            )

    def export_nwb(
        self,
        recording_id: str,
        output_path: Path | str,
        session_metadata: Optional[Dict[str, Any]] = None,
        *,
        run_ids: Optional[Sequence[str]] = None,
        strict_dandi: bool = False,
        channel_roles: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Export an open recording (and optional cached run results) to a schema-valid NWB 2.x file."""
        from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

        out_path = self._validate_path(output_path, must_exist=False, for_write=True)
        with self._lock:
            entry = self._resolve_entry(recording_id)
            meta = _build_nwb_session_metadata(entry.recording, entry.path, session_metadata)
            nwb_results = (
                self._collect_export_rows(run_ids, expected_recording_id=entry.recording_id) if run_ids else None
            )
            out_path.parent.mkdir(parents=True, exist_ok=True)
            NWBExporter().export(
                entry.recording,
                out_path,
                meta,
                analysis_results=nwb_results,
                strict_dandi=strict_dandi,
                channel_roles=channel_roles,
            )
            return {
                "exported": True,
                "recording_id": entry.recording_id,
                "output_path": str(out_path),
            }

    def generate_methods_text(
        self,
        analyses_performed: Optional[List[Dict[str, Any]]] = None,
        *,
        run_ids: Optional[Sequence[str]] = None,
        file_format: str = "",
        n_cells: int = 0,
        n_recordings: int = 0,
    ) -> Dict[str, Any]:
        """Generate publication-ready Methods prose, software citation, and markdown parameter summary."""
        with self._lock:
            if analyses_performed is not None:
                specs = list(analyses_performed)
                eff_n_rec = int(n_recordings) if n_recordings > 0 else len(self._entries)
                eff_n_cells = int(n_cells)
            else:
                ids = list(run_ids) if run_ids is not None else list(self._runs.keys())
                valid_runs = [self._runs[rid] for rid in ids if rid in self._runs]
                specs = [{"name": r["analysis_name"], "parameters": r["params"]} for r in valid_runs]
                rec_ids_used = {r["recording_id"] for r in valid_runs if r.get("recording_id")}
                eff_n_rec = (
                    int(n_recordings)
                    if n_recordings > 0
                    else (len(rec_ids_used) if rec_ids_used else len(self._entries))
                )
                if int(n_cells) > 0:
                    eff_n_cells = int(n_cells)
                else:
                    cell_ids = {
                        str(self._entries[rid].recording.cell_id).strip()
                        for rid in (rec_ids_used or set(self._entries.keys()))
                        if rid in self._entries and getattr(self._entries[rid].recording, "cell_id", None)
                    }
                    eff_n_cells = len(cell_ids)
        gen = MethodsGenerator()
        return {
            "paragraph": gen.generate_methods_paragraph(
                specs, file_format=file_format, n_cells=eff_n_cells, n_recordings=eff_n_rec
            ),
            "citation": gen.generate_software_citation(),
            "summary_markdown": gen.generate_analysis_summary(specs),
        }

    # ------------------------------------------------------------------
    # Group H: Plugin Discovery & Approved Reload
    # ------------------------------------------------------------------

    def list_loaded_plugins(self) -> Dict[str, Any]:
        """Report discovered plugin files, loaded plugin analyses, and skipped/failed plugins."""
        from synaptipy.application.headless.execution import list_executable_analyses
        from synaptipy.application.plugin_manager import PluginManager

        self._ensure_plugins_loaded()
        all_analyses = list_executable_analyses(include_plugins=True)
        plugin_analyses = [item for item in all_analyses if item.get("is_plugin")]
        return {
            "require_explicit_plugin_trust": self.require_explicit_plugin_trust,
            "discovered_plugin_files": [str(p) for p in PluginManager.get_plugin_files()],
            "loaded_plugin_analyses": plugin_analyses,
            "load_failures": list(self._last_plugin_failures),
        }

    def reload_approved_plugins(self) -> Dict[str, Any]:
        """Reload approved plugins respecting require_explicit_plugin_trust."""
        from synaptipy.application.headless.execution import _ensure_core_analyses_imported

        with self._lock:
            _ensure_core_analyses_imported()
            failures = _invoke_plugin_loader(True, self.require_explicit_plugin_trust)
            self._last_plugin_failures = [
                {"file": getattr(f.path, "name", str(f.path)), "reason": str(f.reason)} for f in failures
            ]
            self._plugins_bootstrapped = True
            return self.list_loaded_plugins()
