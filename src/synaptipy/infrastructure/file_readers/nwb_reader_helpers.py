# src/synaptipy/infrastructure/file_readers/nwb_reader_helpers.py
# -*- coding: utf-8 -*-
"""
Qt-free NWB 2.x HDF5 table-driven sweep coalescing, stimulus command pairing,
multi-protocol discovery, metadata round-trip restoration, and irregular
timestamp resampling helpers for ``NeoAdapter``.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from synaptipy.core.data_model import Channel, Recording
from synaptipy.infrastructure.exporters.nwb_exporter import SYNAPTIPY_SYNTHETIC_TIMELINE_TAG

log = logging.getLogger(__name__)

_ICEPHYS_TABLE_GROUPS = frozenset(
    {
        "intracellular_recordings",
        "simultaneous_recordings",
        "sequential_recordings",
        "repetitions",
        "experimental_conditions",
        "filtering",
    }
)

_GENERIC_STIM_DESCRIPTIONS = frozenset({"", "n/a", "na", "none", "unknown", "no description"})

_TRIAL_SUFFIX_RE = re.compile(r"^(?P<base>.+)_trial_(?P<idx>\d+)$")
_TRAILING_SWEEP_NUM_RE = re.compile(r"^(?P<base>.+?)[_-](?:sweep[_-]?)?(?P<idx>\d+)$", re.IGNORECASE)
_TEMP_NOTE_RE = re.compile(r"Recording temperature:\s*([+-]?\d+(?:\.\d+)?)\s*degC", re.IGNORECASE)
_LJP_NOTE_RE = re.compile(r"Liquid junction potential \(mV\):\s*([+-]?\d+(?:\.\d+)?)", re.IGNORECASE)

_CLAMP_TELEMETRY_KEYS: Tuple[str, ...] = (
    "bias_current",
    "bridge_balance",
    "capacitance_compensation",
    "capacitance_fast",
    "capacitance_slow",
    "whole_cell_capacitance_comp",
    "whole_cell_series_resistance_comp",
    "resistance_comp_bandwidth",
    "resistance_comp_correction",
    "resistance_comp_prediction",
    "gain",
)

_COMMAND_UNIT_TO_CANONICAL: Dict[str, Tuple[float, str]] = {
    "v": (1e3, "mV"),
    "volt": (1e3, "mV"),
    "volts": (1e3, "mV"),
    "mv": (1.0, "mV"),
    "millivolt": (1.0, "mV"),
    "millivolts": (1.0, "mV"),
    "uv": (1e-3, "mV"),
    "microvolt": (1e-3, "mV"),
    "microvolts": (1e-3, "mV"),
    "nv": (1e-6, "mV"),
    "nanovolt": (1e-6, "mV"),
    "nanovolts": (1e-6, "mV"),
    "a": (1e12, "pA"),
    "amp": (1e12, "pA"),
    "amps": (1e12, "pA"),
    "ampere": (1e12, "pA"),
    "amperes": (1e12, "pA"),
    "ma": (1e9, "pA"),
    "milliampere": (1e9, "pA"),
    "milliamperes": (1e9, "pA"),
    "ua": (1e6, "pA"),
    "microampere": (1e6, "pA"),
    "microamperes": (1e6, "pA"),
    "na": (1e3, "pA"),
    "nanoampere": (1e3, "pA"),
    "nanoamperes": (1e3, "pA"),
    "pa": (1.0, "pA"),
    "picoampere": (1.0, "pA"),
    "picoamperes": (1.0, "pA"),
}


def decode_h5_text(raw: Any) -> str:
    """Decode an HDF5 scalar, bytes, or dataset value into a stripped UTF-8 string."""
    if raw is None:
        return ""
    if hasattr(raw, "shape") and hasattr(raw, "__getitem__"):
        try:
            raw = raw[()]
        except Exception:
            return ""
    if isinstance(raw, np.ndarray):
        if raw.size == 0:
            return ""
        raw = raw.flat[0]
    if isinstance(raw, (bytes, np.bytes_)):
        return raw.decode("utf-8", errors="replace").strip()
    return str(raw).strip()


def _decode_h5_string_list(ds: Any) -> List[str]:
    """Decode a 1-D or 2-D HDF5 string dataset into stripped Python strings."""
    if ds is None:
        return []
    try:
        arr = np.asarray(ds[:])
    except Exception:
        txt = decode_h5_text(ds)
        return [txt] if txt else []
    out: List[str] = []
    for item in arr.ravel():
        s = decode_h5_text(item)
        if s:
            out.append(s)
    return out


def _read_h5_optional_float(grp: Any, key: str) -> Optional[float]:
    """Read an optional numeric dataset or attribute *key* from *grp* as a finite float."""
    raw = grp.get(key) if hasattr(grp, "get") and key in grp else grp.attrs.get(key)
    if raw is None:
        return None
    try:
        val = raw[()] if hasattr(raw, "shape") else raw
        f_val = float(val)
        return f_val if np.isfinite(f_val) else None
    except Exception:
        return None


def _deref_h5_path(h5f: Any, ref_or_obj: Any) -> Tuple[str, str]:
    """Dereference an ``h5py.Reference`` or HDF5 link target into ``(full_path, basename)``."""
    if ref_or_obj is None:
        return "", ""
    try:
        import h5py

        if isinstance(ref_or_obj, h5py.Reference):
            if not bool(ref_or_obj):
                return "", ""
            target = h5f[ref_or_obj]
            full = str(target.name or "")
            return full, full.rsplit("/", 1)[-1]
        if hasattr(ref_or_obj, "name"):
            full = str(ref_or_obj.name or "")
            return full, full.rsplit("/", 1)[-1]
    except Exception:
        return "", ""
    return "", ""


def _unpack_ragged_indices(grp: Any, values_key: str, index_key: str) -> List[List[int]]:
    """Unpack an HDMF ragged ``VectorData`` + ``VectorIndex`` pair into Python integer lists."""
    if grp is None or values_key not in grp:
        return []
    vals = np.asarray(grp[values_key][:], dtype=np.int64).ravel()
    if index_key not in grp:
        return [[int(v)] for v in vals]
    ends = np.asarray(grp[index_key][:], dtype=np.int64).ravel()
    rows: List[List[int]] = []
    start = 0
    for end in ends:
        end_i = int(end)
        rows.append([int(x) for x in vals[start:end_i]])
        start = end_i
    return rows


def _parse_icephys_electrodes(h5f: Any) -> Dict[str, Dict[str, Any]]:
    """Parse ``/general/intracellular_ephys/<electrode>`` metadata dictionaries."""
    import h5py

    ic_grp = h5f.get("general/intracellular_ephys")
    if not isinstance(ic_grp, h5py.Group):
        return {}
    electrodes: Dict[str, Dict[str, Any]] = {}
    for name, sub in ic_grp.items():
        if name in _ICEPHYS_TABLE_GROUPS or not isinstance(sub, h5py.Group):
            continue
        nd_type = decode_h5_text(sub.attrs.get("neurodata_type", ""))
        if nd_type and nd_type != "IntracellularElectrode":
            continue
        info: Dict[str, Any] = {"name": name}
        for field in (
            "description",
            "location",
            "filtering",
            "resistance",
            "seal",
            "initial_access_resistance",
            "cell_id",
            "slice",
        ):
            if field in sub:
                txt = decode_h5_text(sub[field])
                if txt:
                    info[field] = txt
        electrodes[name] = info
    return electrodes


def _parse_series_catalog(h5f: Any, root_path: str, is_stimulus: bool) -> Dict[str, Dict[str, Any]]:
    """Build a lookup of series metadata under ``/acquisition`` or ``/stimulus/presentation``."""
    import h5py

    grp = h5f.get(root_path)
    if not isinstance(grp, h5py.Group):
        return {}
    catalog: Dict[str, Dict[str, Any]] = {}
    for idx, (s_name, s_obj) in enumerate(grp.items()):
        if not isinstance(s_obj, h5py.Group) or "data" not in s_obj:
            continue
        elec_path, elec_name = _deref_h5_path(h5f, s_obj.get("electrode"))
        sw_raw = s_obj.attrs.get("sweep_number")
        sweep_num: Optional[int] = None
        if sw_raw is not None:
            try:
                sweep_num = int(sw_raw)
            except (TypeError, ValueError):
                sweep_num = None
        stim_desc = decode_h5_text(s_obj.attrs.get("stimulus_description", s_obj.get("stimulus_description")))
        comments = decode_h5_text(s_obj.attrs.get("comments", s_obj.get("comments")))
        telemetry: Dict[str, float] = {}
        for t_key in _CLAMP_TELEMETRY_KEYS:
            f_val = _read_h5_optional_float(s_obj, t_key)
            if f_val is not None:
                telemetry[t_key] = f_val
        catalog[s_name] = {
            "name": s_name,
            "h5_path": f"/{root_path.strip('/')}/{s_name}",
            "order": idx,
            "is_stimulus": is_stimulus,
            "neurodata_type": decode_h5_text(s_obj.attrs.get("neurodata_type", "")),
            "electrode_path": elec_path,
            "electrode_name": elec_name,
            "sweep_number": sweep_num,
            "stimulus_description": stim_desc,
            "comments": comments,
            "telemetry": telemetry,
        }
    return catalog


def _parse_intracellular_recordings_rows(h5f: Any) -> List[Dict[str, Any]]:
    """Parse ``IntracellularRecordingsTable`` rows linking electrode, response, and stimulus slices."""
    icr_grp = h5f.get("general/intracellular_ephys/intracellular_recordings") or h5f.get(
        "general/intracellular_recordings"
    )
    if icr_grp is None or "responses" not in icr_grp or "response" not in icr_grp["responses"]:
        return []
    resp_ds = icr_grp["responses/response"][:]
    elec_ds = icr_grp["electrodes/electrode"][:] if "electrodes/electrode" in icr_grp else None
    stim_ds = icr_grp["stimuli/stimulus"][:] if "stimuli/stimulus" in icr_grp else None
    rows: List[Dict[str, Any]] = []
    for r_idx in range(len(resp_ds)):
        r_entry = resp_ds[r_idx]
        resp_path, resp_name = _deref_h5_path(h5f, r_entry["timeseries"])
        elec_path, elec_name = _deref_h5_path(h5f, elec_ds[r_idx]) if elec_ds is not None else ("", "")
        stim_path, stim_name = "", ""
        stim_start, stim_count = 0, -1
        if stim_ds is not None and r_idx < len(stim_ds):
            s_entry = stim_ds[r_idx]
            stim_path, stim_name = _deref_h5_path(h5f, s_entry["timeseries"])
            stim_start = int(s_entry["idx_start"])
            stim_count = int(s_entry["count"])
        rows.append(
            {
                "row_index": r_idx,
                "electrode_path": elec_path,
                "electrode_name": elec_name,
                "response_path": resp_path,
                "response_name": resp_name,
                "response_idx_start": int(r_entry["idx_start"]),
                "response_count": int(r_entry["count"]),
                "stimulus_path": stim_path if stim_count != 0 else "",
                "stimulus_name": stim_name if stim_count != 0 else "",
                "stimulus_idx_start": stim_start,
                "stimulus_count": stim_count,
            }
        )
    return rows


def _dedupe_protocol_labels(raw_labels: Sequence[str]) -> List[str]:
    """Disambiguate duplicate protocol names while preserving sequence order."""
    counts: Dict[str, int] = {}
    for lbl in raw_labels:
        counts[lbl] = counts.get(lbl, 0) + 1
    seen: Dict[str, int] = {}
    out: List[str] = []
    for lbl in raw_labels:
        if counts[lbl] <= 1:
            out.append(lbl)
        else:
            idx = seen.get(lbl, 0) + 1
            seen[lbl] = idx
            out.append(f"{lbl} ({idx})")
    return out


def _collect_icr_names_for_sim_indices(
    sim_indices: Sequence[int],
    sim_to_icr: List[List[int]],
    icr_rows: List[Dict[str, Any]],
) -> Tuple[set, set]:
    """Collect ``(response_names, stimulus_names)`` referenced by *sim_indices*."""
    resp_set, stim_set = set(), set()
    for sim_i in sim_indices:
        icr_indices = sim_to_icr[sim_i] if 0 <= sim_i < len(sim_to_icr) else []
        for icr_i in icr_indices:
            if not (0 <= icr_i < len(icr_rows)):
                continue
            if icr_rows[icr_i]["response_name"]:
                resp_set.add(icr_rows[icr_i]["response_name"])
            if icr_rows[icr_i]["stimulus_name"]:
                stim_set.add(icr_rows[icr_i]["stimulus_name"])
    return resp_set, stim_set


def _protocol_groups_from_stimulus_descriptions(
    icr_rows: List[Dict[str, Any]],
    acq_catalog: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Fallback protocol grouping using distinct ``PatchClampSeries.stimulus_description`` values."""
    by_desc: Dict[str, Dict[str, set]] = {}
    for s_name, info in acq_catalog.items():
        desc = info.get("stimulus_description", "")
        if desc and desc.lower() not in _GENERIC_STIM_DESCRIPTIONS:
            by_desc.setdefault(desc, {"responses": set(), "stimuli": set()})["responses"].add(s_name)
    if len(by_desc) < 2:
        return []
    resp_to_stim = {r["response_name"]: r["stimulus_name"] for r in icr_rows if r.get("stimulus_name")}
    groups: List[Dict[str, Any]] = []
    for desc, sets in by_desc.items():
        for r_name in sets["responses"]:
            if r_name in resp_to_stim:
                sets["stimuli"].add(resp_to_stim[r_name])
        groups.append({"protocol": desc, "responses": sets["responses"], "stimuli": sets["stimuli"]})
    return groups


def _parse_protocol_groups(
    h5f: Any,
    icr_rows: List[Dict[str, Any]],
    acq_catalog: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Extract protocol groups from ``SequentialRecordingsTable`` or ``stimulus_description``."""
    sim_grp = h5f.get("general/intracellular_ephys/simultaneous_recordings") or h5f.get(
        "general/icephys_simultaneous_recordings"
    )
    seq_grp = h5f.get("general/intracellular_ephys/sequential_recordings") or h5f.get(
        "general/icephys_sequential_recordings"
    )
    sim_to_icr = _unpack_ragged_indices(sim_grp, "recordings", "recordings_index")
    seq_to_sim = _unpack_ragged_indices(seq_grp, "simultaneous_recordings", "simultaneous_recordings_index")
    stim_types = _decode_h5_string_list(seq_grp.get("stimulus_type")) if seq_grp is not None else []

    if seq_to_sim and len(stim_types) == len(seq_to_sim) and len(seq_to_sim) >= 2:
        labels = _dedupe_protocol_labels([st or f"Protocol_{i + 1}" for i, st in enumerate(stim_types)])
        groups: List[Dict[str, Any]] = []
        for lbl, sim_indices in zip(labels, seq_to_sim):
            resp_set, stim_set = _collect_icr_names_for_sim_indices(sim_indices, sim_to_icr, icr_rows)
            if resp_set:
                groups.append({"protocol": lbl, "responses": resp_set, "stimuli": stim_set})
        if len(groups) >= 2:
            return groups

    return _protocol_groups_from_stimulus_descriptions(icr_rows, acq_catalog)


def inspect_nwb2_topology(filepath: Path) -> Dict[str, Any]:
    """Inspect NWB 2.x HDF5 structure for electrodes, series, intracellular tables, and protocols."""
    empty: Dict[str, Any] = {
        "is_nwb2": False,
        "synthetic_timeline": False,
        "file_protocol": "",
        "electrodes": {},
        "acquisition": {},
        "stimulus": {},
        "icr_rows": [],
        "resp_to_icr": {},
        "protocol_groups": [],
    }
    try:
        import h5py
    except ImportError:
        return empty
    try:
        with h5py.File(str(filepath), "r") as h5f:
            if "acquisition/timeseries" in h5f and "nwb_version" not in h5f.attrs:
                return empty
            notes_txt = decode_h5_text(h5f.get("general/notes"))
            acq_cat = _parse_series_catalog(h5f, "acquisition", is_stimulus=False)
            stim_cat = _parse_series_catalog(h5f, "stimulus/presentation", is_stimulus=True)
            icr_rows = _parse_intracellular_recordings_rows(h5f)
            synth_flag = SYNAPTIPY_SYNTHETIC_TIMELINE_TAG in notes_txt or any(
                SYNAPTIPY_SYNTHETIC_TIMELINE_TAG in info.get("comments", "") for info in acq_cat.values()
            )
            return {
                "is_nwb2": True,
                "synthetic_timeline": synth_flag,
                "file_protocol": decode_h5_text(h5f.get("general/protocol")),
                "electrodes": _parse_icephys_electrodes(h5f),
                "acquisition": acq_cat,
                "stimulus": stim_cat,
                "icr_rows": icr_rows,
                "resp_to_icr": {r["response_name"]: r for r in icr_rows if r.get("response_name")},
                "protocol_groups": _parse_protocol_groups(h5f, icr_rows, acq_cat),
            }
    except Exception as exc:
        log.debug("NWB 2.x topology inspection skipped for '%s': %s", filepath.name, exc)
        return empty


def list_nwb2_protocols(filepath: Path) -> List[str]:
    """Return multi-protocol names discovered in an NWB 2.x file (empty list if <= 1 protocol)."""
    topo = inspect_nwb2_topology(Path(filepath))
    groups = topo.get("protocol_groups") or []
    return [str(g["protocol"]) for g in groups] if len(groups) >= 2 else []


def nwb2_supports_protocol(filepath: Path, protocol: str) -> bool:
    """Return True when *protocol* matches a discovered NWB 2.x protocol group or ``/general/protocol``."""
    topo = inspect_nwb2_topology(Path(filepath))
    if not topo.get("is_nwb2"):
        return False
    if any(g["protocol"] == protocol for g in topo.get("protocol_groups", [])):
        return True
    return bool(topo.get("file_protocol") and topo["file_protocol"] == protocol)


def rescale_nwb_command_waveform(arr: np.ndarray, raw_unit: str) -> Tuple[np.ndarray, Optional[str]]:
    """Rescale an NWB stimulus array from SI/sub-SI units into canonical ``mV`` or ``pA``."""
    u_low = str(raw_unit or "").strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
    if u_low in _COMMAND_UNIT_TO_CANONICAL:
        factor, canon = _COMMAND_UNIT_TO_CANONICAL[u_low]
        return (arr * factor if factor != 1.0 else arr), canon
    return arr, (u_low or None)


def _read_stimulus_dataset_slice(
    h5f: Any,
    h5_path: str,
    idx_start: int = 0,
    count: int = -1,
) -> Tuple[Optional[np.ndarray], Optional[str]]:
    """Read and rescale one stimulus slice from *h5_path* inside an open ``h5py.File``."""
    s_grp = h5f.get(h5_path.lstrip("/")) if h5_path else None
    if s_grp is None or "data" not in s_grp:
        return None, None
    ds = s_grp["data"]
    start = max(0, int(idx_start))
    raw_slice = ds[start : start + int(count)] if int(count) > 0 else ds[:]
    conv = float(ds.attrs.get("conversion", 1.0) or 1.0)
    offset = float(ds.attrs.get("offset", 0.0) or 0.0)
    arr = np.asarray(raw_slice, dtype=np.float64).ravel() * conv + offset
    raw_u = decode_h5_text(ds.attrs.get("unit", ""))
    return rescale_nwb_command_waveform(arr, raw_u)


def _resolve_single_paired_stimulus(
    h5f: Any,
    r_name: str,
    base_name: str,
    trial_idx: Optional[int],
    resp_to_icr: Dict[str, Dict[str, Any]],
    acq_cat: Dict[str, Dict[str, Any]],
    stim_cat: Dict[str, Dict[str, Any]],
    stim_by_elec_sweep: Dict[Tuple[Any, Any], str],
) -> Tuple[Optional[np.ndarray], Optional[str]]:
    """Resolve one sweep's command stimulus array from ICR table, ``(electrode, sweep_number)``, or stem."""
    icr = resp_to_icr.get(r_name)
    if icr and icr.get("stimulus_path"):
        arr, u_str = _read_stimulus_dataset_slice(
            h5f, icr["stimulus_path"], icr["stimulus_idx_start"], icr["stimulus_count"]
        )
        if arr is not None:
            return arr, u_str
    a_info = acq_cat.get(r_name)
    if a_info is not None:
        key = (a_info.get("electrode_name"), a_info.get("sweep_number"))
        if key in stim_by_elec_sweep:
            arr, u_str = _read_stimulus_dataset_slice(h5f, stim_by_elec_sweep[key])
            if arr is not None:
                return arr, u_str
    if trial_idx is not None:
        stem = f"{base_name}_stim_trial_{trial_idx:03d}"
        for cand in (stem, f"{stem}_synth", f"{stem}_protocol"):
            if cand in stim_cat:
                return _read_stimulus_dataset_slice(h5f, stim_cat[cand]["h5_path"])
    return None, None


def _load_paired_stimuli(
    filepath: Path,
    resp_series_names: List[str],
    base_name: str,
    trial_indices: List[int],
    topo: Dict[str, Any],
) -> Tuple[List[np.ndarray], Optional[str]]:
    """Load paired stimulus command waveforms via ``IntracellularRecordingsTable``, sweep_number, or name."""
    try:
        import h5py
    except ImportError:
        return [], None

    resp_to_icr = topo.get("resp_to_icr") or {}
    acq_cat = topo.get("acquisition") or {}
    stim_cat = topo.get("stimulus") or {}
    stim_by_elec_sweep = {
        (info["electrode_name"], info["sweep_number"]): info["h5_path"]
        for info in stim_cat.values()
        if info.get("electrode_name") and info.get("sweep_number") is not None
    }

    stim_trials: List[np.ndarray] = []
    cmd_unit: Optional[str] = None
    try:
        with h5py.File(str(filepath), "r") as h5f:
            for pos, r_name in enumerate(resp_series_names):
                t_idx = trial_indices[pos] if pos < len(trial_indices) else None
                arr, u_str = _resolve_single_paired_stimulus(
                    h5f, r_name, base_name, t_idx, resp_to_icr, acq_cat, stim_cat, stim_by_elec_sweep
                )
                if arr is None:
                    return [], None
                if u_str:
                    cmd_unit = u_str
                stim_trials.append(arr)
    except Exception as exc:
        log.debug("Could not read NWB 2.x paired stimuli from '%s': %s", filepath.name, exc)
        return [], None
    return stim_trials, cmd_unit


def _derive_group_key_and_order(
    ch: Channel,
    topo: Dict[str, Any],
    icr_order_map: Dict[str, int],
) -> Optional[Tuple[Tuple[bool, str, str, float], int, str]]:
    """Classify a 1-sweep NWB ``Channel`` into ``((is_stim, group_key, units, fs), sort_idx, display_base)``."""
    ch_name = ch.name or ""
    acq_cat = topo.get("acquisition") or {}
    stim_cat = topo.get("stimulus") or {}
    resp_to_icr = topo.get("resp_to_icr") or {}
    fs_round = round(float(ch.sampling_rate or 0.0), 3)

    m_trial = _TRIAL_SUFFIX_RE.match(ch_name)
    is_stim = ch_name in stim_cat
    if m_trial:
        base = m_trial.group("base")
        return ((is_stim, f"name:{base}", ch.units, fs_round), int(m_trial.group("idx")), base)

    s_info = stim_cat.get(ch_name) if is_stim else acq_cat.get(ch_name)
    if s_info is None:
        return None
    icr_row = resp_to_icr.get(ch_name)
    elec_name = (icr_row.get("electrode_name") if icr_row else "") or s_info.get("electrode_name") or ""
    if not elec_name:
        return None

    m_num = _TRAILING_SWEEP_NUM_RE.match(ch_name)
    base_clean = m_num.group("base") if m_num else (f"{elec_name}_stim" if is_stim else elec_name)
    if ch_name in icr_order_map:
        order_idx = icr_order_map[ch_name]
    elif s_info.get("sweep_number") is not None:
        order_idx = int(s_info["sweep_number"])
    elif m_num:
        order_idx = int(m_num.group("idx"))
    else:
        order_idx = int(s_info.get("order", 0))
    return ((is_stim, f"elec:{elec_name}:{'stim' if is_stim else 'resp'}", ch.units, fs_round), order_idx, base_clean)


def _filter_channels_for_protocol(
    channels: List[Channel],
    topo: Dict[str, Any],
    protocol: Optional[str],
    filepath: Path,
) -> List[Channel]:
    """Filter per-series ``channels`` when a specific NWB 2.x *protocol* was requested."""
    if not protocol or not topo.get("is_nwb2"):
        return channels
    groups = topo.get("protocol_groups") or []
    matched = next((g for g in groups if g["protocol"] == protocol), None)
    if matched is None:
        if topo.get("file_protocol") == protocol:
            return channels
        raise ValueError(f"Protocol '{protocol}' not found in file {filepath.name}")
    allowed = set(matched["responses"]) | set(matched["stimuli"])
    return [ch for ch in channels if (ch.name in allowed)]


def _make_coalesced_lazy_loader(per_sweep_channels: List[Channel]):
    """Build a streaming lazy loader across coalesced 1-sweep NWB ``Channel`` proxies."""

    def _load_coalesced(trial_idx: int) -> Optional[np.ndarray]:
        if 0 <= trial_idx < len(per_sweep_channels):
            sub_ch = per_sweep_channels[trial_idx]
            arr = sub_ch.get_data(0)
            sub_ch.evict_loaded_trial(0)
            return arr
        return None

    return _load_coalesced


def _build_merged_nwb_channel(
    new_id: str,
    base_name: str,
    units: str,
    items_sorted: List[Tuple[int, str, Channel]],
    is_stim: bool,
    lazy: bool,
    filepath: Path,
    topo: Dict[str, Any],
) -> Channel:
    """Construct a coalesced multi-sweep ``Channel`` with restored timelines and paired stimuli."""
    first_ch = items_sorted[0][2]
    trial_indices = [item[0] for item in items_sorted]
    series_names = [item[1] for item in items_sorted]
    sub_channels = [item[2] for item in items_sorted]

    if lazy:
        new_ch = Channel(
            id=new_id,
            name=base_name,
            units=units,
            sampling_rate=first_ch.sampling_rate,
            data_trials=[],
            loader=_make_coalesced_lazy_loader(sub_channels),
        )
        new_ch.metadata["num_trials"] = len(items_sorted)
    else:
        new_ch = Channel(
            id=new_id,
            name=base_name,
            units=units,
            sampling_rate=first_ch.sampling_rate,
            data_trials=[sub.data_trials[0] for sub in sub_channels],
        )

    raw_starts = [float(sub.t_starts[0]) if sub.t_starts else float(sub.t_start) for sub in sub_channels]
    if topo.get("synthetic_timeline"):
        new_ch.t_start = 0.0
        new_ch.t_starts = [0.0] * len(items_sorted)
        new_ch.metadata["nwb_synthetic_session_t_starts"] = raw_starts
    else:
        new_ch.t_start = raw_starts[0] if raw_starts else 0.0
        new_ch.t_starts = raw_starts

    new_ch.metadata["nwb_source_series_names"] = series_names
    for k, v in first_ch.metadata.items():
        if k not in new_ch.metadata:
            new_ch.metadata[k] = v

    if not is_stim:
        stim_trials, stim_unit = _load_paired_stimuli(filepath, series_names, base_name, trial_indices, topo)
        if len(stim_trials) == len(items_sorted):
            new_ch.current_data_trials = stim_trials
            new_ch.current_units = stim_unit
    return new_ch


def coalesce_nwb2_channels(
    filepath: Path,
    channels: List[Channel],
    lazy: bool = False,
    protocol: Optional[str] = None,
) -> List[Channel]:
    """Coalesce NWB 2.x sweeps via ``IntracellularRecordingsTable``, ``(electrode, sweep_number)``, or naming."""
    topo = inspect_nwb2_topology(filepath)
    filtered = _filter_channels_for_protocol(channels, topo, protocol, filepath)
    icr_order_map: Dict[str, int] = {}
    for ord_i, row in enumerate(topo.get("icr_rows") or []):
        if row.get("response_name") and row["response_name"] not in icr_order_map:
            icr_order_map[row["response_name"]] = ord_i
        if row.get("stimulus_name") and row["stimulus_name"] not in icr_order_map:
            icr_order_map[row["stimulus_name"]] = ord_i

    grouped: Dict[Tuple[bool, str, str, float], List[Tuple[int, str, Channel]]] = {}
    group_labels: Dict[Tuple[bool, str, str, float], str] = {}
    passthrough: List[Channel] = []

    for ch in filtered:
        is_single = (int(ch.num_trials) == 1) if lazy else (len(ch.data_trials) == 1)
        classified = _derive_group_key_and_order(ch, topo, icr_order_map) if is_single else None
        if classified is not None:
            g_key, order_idx, base_lbl = classified
            grouped.setdefault(g_key, []).append((order_idx, ch.name or "", ch))
            group_labels.setdefault(g_key, base_lbl)
        else:
            passthrough.append(ch)

    has_multi = any(len(v) >= 2 for v in grouped.values())
    has_trial_zero = any(_TRIAL_SUFFIX_RE.match(item[1]) for items in grouped.values() for item in items)
    has_icr_link = bool(topo.get("resp_to_icr"))
    if not grouped or (not has_multi and not has_trial_zero and not has_icr_link):
        return filtered

    ordered_keys = sorted(grouped.keys(), key=lambda k: (1 if k[0] else 0))
    merged: List[Channel] = []
    used_names: Dict[str, int] = {}
    for g_key in ordered_keys:
        is_stim, _, units, _ = g_key
        items_sorted = sorted(grouped[g_key], key=lambda item: item[0])
        base_lbl = group_labels[g_key]
        cnt = used_names.get(base_lbl, 0)
        used_names[base_lbl] = cnt + 1
        final_name = f"{base_lbl}_{cnt + 1}" if cnt else base_lbl
        merged.append(
            _build_merged_nwb_channel(str(len(merged)), final_name, units, items_sorted, is_stim, lazy, filepath, topo)
        )

    for ch in passthrough:
        ch.id = str(len(merged))
        merged.append(ch)
    return merged


def _populate_subject_metadata(subj_grp: Any, recording: Recording) -> None:
    """Restore ``/general/subject`` fields onto *recording*."""
    if subj_grp is None:
        return
    subj_id = decode_h5_text(subj_grp.get("subject_id"))
    if subj_id:
        recording.subject_id = subj_id
        recording.metadata["subject_id"] = subj_id
    field_map = {
        "species": "species",
        "age": "age",
        "sex": "sex",
        "genotype": "genotype",
        "strain": "strain",
        "weight": "weight",
        "description": "subject_description",
        "date_of_birth": "date_of_birth",
    }
    for h5_key, meta_key in field_map.items():
        txt = decode_h5_text(subj_grp.get(h5_key))
        if txt:
            recording.metadata[meta_key] = txt
    if "age" in subj_grp and "reference" in subj_grp["age"].attrs:
        ref_txt = decode_h5_text(subj_grp["age"].attrs.get("reference"))
        if ref_txt:
            recording.metadata["age_reference"] = ref_txt


def _populate_device_and_notes_metadata(gen_grp: Any, recording: Recording) -> None:
    """Restore ``/general/notes`` temperature/LJP and primary ``Device`` attributes onto *recording*."""
    notes_txt = decode_h5_text(gen_grp.get("notes"))
    if notes_txt:
        recording.metadata["notes"] = notes_txt
        m_temp = _TEMP_NOTE_RE.search(notes_txt)
        if m_temp:
            t_c = float(m_temp.group(1))
            recording.recording_temperature = t_c
            recording.metadata["recording_temperature"] = t_c
        m_ljp = _LJP_NOTE_RE.search(notes_txt)
        if m_ljp:
            recording.metadata["liquid_junction_potential_mv"] = float(m_ljp.group(1))
    dev_grp = gen_grp.get("devices")
    if dev_grp is None or len(dev_grp) == 0:
        return
    first_dev_name = next(iter(dev_grp.keys()))
    d_obj = dev_grp[first_dev_name]
    recording.metadata.setdefault("device_name", first_dev_name)
    d_desc = decode_h5_text(d_obj.attrs.get("description", d_obj.get("description")))
    d_manu = decode_h5_text(d_obj.attrs.get("manufacturer", d_obj.get("manufacturer")))
    if d_desc:
        recording.metadata.setdefault("device_description", d_desc)
    if d_manu:
        recording.metadata.setdefault("device_manufacturer", d_manu)


def _populate_subject_and_general_metadata(h5f: Any, recording: Recording) -> None:
    """Restore ``Subject``, ``Device``, and ``NWBFile`` provenance attributes onto *recording*."""
    _populate_subject_metadata(h5f.get("general/subject"), recording)
    gen_grp = h5f.get("general")
    if gen_grp is not None:
        for g_key in (
            "session_id",
            "lab",
            "institution",
            "protocol",
            "pharmacology",
            "slices",
            "experiment_description",
        ):
            val = decode_h5_text(gen_grp.get(g_key))
            if val:
                recording.metadata[g_key] = val
        if not recording.imported_protocol_label and recording.metadata.get("protocol"):
            recording.imported_protocol_label = str(recording.metadata["protocol"])
        exps = _decode_h5_string_list(gen_grp.get("experimenter"))
        if exps:
            recording.metadata["experimenter"] = exps
        _populate_device_and_notes_metadata(gen_grp, recording)
    sess_desc = decode_h5_text(h5f.get("session_description"))
    if sess_desc:
        recording.metadata.setdefault("session_description", sess_desc)


def _summarize_analysis_table_group(tbl_name: str, tbl_obj: Any, h5py_mod: Any) -> Dict[str, Any]:
    """Summarize one ``/processing/analysis/<table_name>`` HDF5 DynamicTable group."""
    cols = [k for k, v in tbl_obj.items() if isinstance(v, h5py_mod.Dataset) and k != "id"]
    n_rows = int(len(tbl_obj["id"])) if "id" in tbl_obj else (int(len(tbl_obj[cols[0]])) if cols else 0)
    entry: Dict[str, Any] = {
        "description": decode_h5_text(tbl_obj.attrs.get("description", "")),
        "columns": cols,
        "row_count": n_rows,
    }
    if tbl_name == "scalar_metrics" and all(c in tbl_obj for c in ("channel", "analysis", "metric", "value")):
        chs = _decode_h5_string_list(tbl_obj["channel"])
        ans = _decode_h5_string_list(tbl_obj["analysis"])
        mks = _decode_h5_string_list(tbl_obj["metric"])
        vals = np.asarray(tbl_obj["value"][:], dtype=np.float64).ravel()
        entry["rows"] = [
            {"channel": c, "analysis": a, "metric": m, "value": float(v)} for c, a, m, v in zip(chs, ans, mks, vals)
        ]
    return entry


def _populate_processing_provenance(h5f: Any, recording: Recording) -> None:
    """Restore ``/processing/preprocessing`` steps and summarize ``/processing/analysis`` tables."""
    import h5py

    pre_tbl = h5f.get("processing/preprocessing/preprocessing_steps")
    if isinstance(pre_tbl, h5py.Group) and "operation" in pre_tbl:
        ops = _decode_h5_string_list(pre_tbl.get("operation"))
        ts_list = _decode_h5_string_list(pre_tbl.get("timestamp"))
        params_list = _decode_h5_string_list(pre_tbl.get("parameters"))
        steps: List[Dict[str, Any]] = []
        for idx, op_name in enumerate(ops):
            raw_p = params_list[idx] if idx < len(params_list) else "{}"
            try:
                parsed_p = json.loads(raw_p)
            except Exception:
                parsed_p = {"raw": raw_p}
            steps.append(
                {
                    "timestamp": ts_list[idx] if idx < len(ts_list) else "",
                    "operation": op_name,
                    "parameters": parsed_p,
                }
            )
        if steps:
            recording.metadata["processing_history"] = steps

    ana_grp = h5f.get("processing/analysis")
    if isinstance(ana_grp, h5py.Group):
        tables_summary = {
            t_name: _summarize_analysis_table_group(t_name, t_obj, h5py)
            for t_name, t_obj in ana_grp.items()
            if isinstance(t_obj, h5py.Group)
        }
        if tables_summary:
            recording.metadata["imported_nwb_analysis"] = tables_summary


def _apply_electrode_dict_to_channel(ch: Channel, e_info: Dict[str, Any], recording: Recording) -> None:
    """Copy parsed ``IntracellularElectrode`` fields onto *ch* and *recording*."""
    attr_map = (
        ("description", "electrode_description"),
        ("location", "electrode_location"),
        ("filtering", "electrode_filtering"),
        ("resistance", "electrode_resistance"),
        ("seal", "electrode_seal"),
    )
    for src_k, attr_name in attr_map:
        if e_info.get(src_k):
            setattr(ch, attr_name, str(e_info[src_k]))
    for extra_k in ("initial_access_resistance", "cell_id", "slice"):
        if e_info.get(extra_k):
            ch.metadata[extra_k] = str(e_info[extra_k])
    if e_info.get("cell_id") and not recording.cell_id:
        recording.cell_id = str(e_info["cell_id"])


def _apply_channel_electrode_and_telemetry(recording: Recording, topo: Dict[str, Any]) -> None:
    """Attach ``IntracellularElectrode`` properties and clamp telemetry onto coalesced ``Channel``s."""
    electrodes = topo.get("electrodes") or {}
    acq_cat = topo.get("acquisition") or {}
    resp_to_icr = topo.get("resp_to_icr") or {}
    for ch in recording.channels.values():
        src_names = ch.metadata.get("nwb_source_series_names") or [ch.name]
        first_series = src_names[0] if src_names else ""
        s_info = acq_cat.get(first_series)
        if s_info is None:
            continue
        icr = resp_to_icr.get(first_series)
        elec_name = (icr.get("electrode_name") if icr else "") or s_info.get("electrode_name") or ""
        _apply_electrode_dict_to_channel(ch, electrodes.get(elec_name) or {}, recording)
        for t_key, t_val in (s_info.get("telemetry") or {}).items():
            if t_key == "gain":
                ch.electrode_gain = float(t_val)
            else:
                ch.metadata[t_key] = float(t_val)


def populate_nwb2_metadata(filepath: Path, recording: Recording) -> None:
    """Populate *recording* and its ``Channel`` objects with NWB 2.x provenance, Subject, and electrode data."""
    topo = inspect_nwb2_topology(filepath)
    if not topo.get("is_nwb2"):
        return
    try:
        import h5py

        with h5py.File(str(filepath), "r") as h5f:
            _populate_subject_and_general_metadata(h5f, recording)
            _populate_processing_provenance(h5f, recording)
        _apply_channel_electrode_and_telemetry(recording, topo)
    except Exception as exc:
        log.debug("NWB 2.x metadata restoration skipped for '%s': %s", filepath.name, exc)


def resolve_or_resample_timestamps(
    ts_arr: np.ndarray,
    raw_arr: np.ndarray,
    series_name: str,
) -> Tuple[Optional[float], float, np.ndarray, Optional[float]]:
    """Resolve sample rate from *ts_arr* directly (<=2% jitter) or linearly resample onto a median-dt grid."""
    ts_vec = np.asarray(ts_arr, dtype=np.float64).ravel()
    data_2d = raw_arr[:, None] if raw_arr.ndim == 1 else raw_arr
    if ts_vec.size < 2 or data_2d.shape[0] != ts_vec.size:
        return None, 0.0, data_2d, None
    finite_mask = np.isfinite(ts_vec)
    if not np.all(finite_mask):
        ts_vec = ts_vec[finite_mask]
        data_2d = data_2d[finite_mask]
    if ts_vec.size < 2:
        return None, 0.0, data_2d, None
    dts = np.diff(ts_vec)
    med_dt = float(np.median(dts))
    if med_dt <= 0.0 or np.any(dts <= 0.0):
        return None, 0.0, data_2d, None

    t0_val = float(ts_vec[0])
    fs_val = 1.0 / med_dt
    max_dev = float(np.max(np.abs(dts - med_dt)))
    rel_jitter = max_dev / med_dt
    if max_dev <= max(0.02 * med_dt, 1e-9):
        return fs_val, t0_val, data_2d, None

    n_uniform = max(2, int(round((float(ts_vec[-1]) - t0_val) / med_dt)) + 1)
    t_uniform = np.minimum(t0_val + np.arange(n_uniform, dtype=np.float64) * med_dt, float(ts_vec[-1]))
    resampled = np.column_stack([np.interp(t_uniform, ts_vec, data_2d[:, col]) for col in range(data_2d.shape[1])])
    jitter_pct = round(rel_jitter * 100.0, 3)
    log.warning(
        "NWB series '%s' has irregular timestamps (max jitter %.2f%% > 2%%); "
        "linearly resampled onto uniform %.3f Hz median-dt grid.",
        series_name,
        jitter_pct,
        fs_val,
    )
    return fs_val, t0_val, resampled, jitter_pct
