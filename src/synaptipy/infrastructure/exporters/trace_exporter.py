# -*- coding: utf-8 -*-
"""
Waveform Trace Exporter for Synaptipy.

Exports raw, preprocessed, or trial-averaged electrophysiological and optical
waveforms (plus paired stimulus command waveforms) to round-trippable CSV/TSV,
MATLAB (.mat via scipy.io.savemat), or compressed NumPy (.npz) files with
strict lazy-sweep RAM eviction and companion provenance sidecars.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from synaptipy import __version__
from synaptipy.core.averaging import compute_time_aligned_average
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.trial_qc import assess_trial_eligibility

log = logging.getLogger(__name__)

_SUPPORTED_TRACE_FORMATS = ("csv", "tsv", "mat", "npz")
_SUPPORTED_TRACE_MODES = ("raw", "preprocessed", "averaged")


def _safe_file_token(raw: Any, fallback: str = "recording") -> str:
    """Sanitize *raw* into a cross-platform filename stem."""
    text = str(raw or "").replace("::", "_")
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", text).strip(" ._")
    return cleaned or fallback


def _safe_matlab_ident(raw: Any, fallback: str = "ch") -> str:
    """Sanitize *raw* into a valid MATLAB variable identifier (<= 63 chars, starts with letter)."""
    cleaned = re.sub(r"[^0-9A-Za-z_]+", "_", str(raw or "")).strip("_")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"{fallback}_{cleaned}" if cleaned else fallback
    return cleaned[:55]


def _is_trial_unloaded(channel: Channel, idx: int) -> bool:
    """Return True when lazy-backed *channel* has not yet materialized sweep *idx* in RAM."""
    if getattr(channel, "loader", None) is None:
        return False
    trials = getattr(channel, "data_trials", None) or []
    return idx >= len(trials) or trials[idx] is None


def _evict_if_needed(channel: Channel, idx: int, was_unloaded: bool) -> None:
    """Evict sweep *idx* when it was streamed solely for export."""
    if was_unloaded and hasattr(channel, "evict_loaded_trial"):
        channel.evict_loaded_trial(idx)


def _apply_optional_pipeline(
    data: np.ndarray,
    time: np.ndarray,
    fs: float,
    trial_idx: int,
    units: Optional[str],
    pipeline: Optional[Any],
    mode: str,
) -> np.ndarray:
    """Apply *pipeline* when ``mode in ('preprocessed', 'averaged')`` and steps are configured."""
    arr = np.array(data, dtype=np.float64, copy=True)
    if mode not in ("preprocessed", "averaged") or pipeline is None:
        return arr
    if hasattr(pipeline, "get_steps") and not pipeline.get_steps():
        return arr
    try:
        proc = pipeline.process(arr, fs, time_vector=time, trial_index=trial_idx, units=units)
    except TypeError:
        proc = pipeline.process(arr, fs, time_vector=time, trial_index=trial_idx)
    return np.asarray(proc, dtype=np.float64) if proc is not None else arr


def _read_single_channel_sweep(
    channel: Channel,
    idx: int,
    mode: str,
    pipeline: Optional[Any],
    include_commands: bool,
) -> Tuple[Optional[np.ndarray], Optional[np.ndarray], Optional[np.ndarray]]:
    """Stream one sweep ``(time, data, cmd_or_none)`` with immediate lazy RAM eviction."""
    was_unloaded = _is_trial_unloaded(channel, idx)
    try:
        raw_d = channel.get_data(idx)
        raw_t = channel.get_relative_time_vector(idx)
        if raw_d is None or raw_t is None or len(raw_d) == 0 or len(raw_d) != len(raw_t):
            return None, None, None
        fs = float(channel.sampling_rate or 1.0)
        t_arr = np.array(raw_t, dtype=np.float64, copy=True)
        d_arr = _apply_optional_pipeline(raw_d, t_arr, fs, idx, channel.units, pipeline, mode)
        cmd_arr: Optional[np.ndarray] = None
        if include_commands:
            cmds = getattr(channel, "current_data_trials", None) or []
            if 0 <= idx < len(cmds) and cmds[idx] is not None and len(cmds[idx]) == len(t_arr):
                cmd_arr = np.array(cmds[idx], dtype=np.float64, copy=True)
        return t_arr, d_arr, cmd_arr
    finally:
        _evict_if_needed(channel, idx, was_unloaded)


def _compute_channel_average(
    channel: Channel,
    trial_indices: Sequence[int],
    pipeline: Optional[Any],
    include_commands: bool,
) -> Tuple[Optional[np.ndarray], Optional[np.ndarray], Optional[np.ndarray]]:
    """Compute QC-filtered trial-averaged ``(time, data, cmd_or_none)`` for *channel*."""
    traces: List[np.ndarray] = []
    times: List[np.ndarray] = []
    cmds: List[np.ndarray] = []
    valid_ids: List[int] = []
    for idx in trial_indices:
        t_i, d_i, c_i = _read_single_channel_sweep(channel, idx, "averaged", pipeline, include_commands)
        if t_i is None or d_i is None:
            continue
        if not assess_trial_eligibility(d_i, t_i, idx).included:
            continue
        traces.append(d_i)
        times.append(t_i)
        valid_ids.append(int(idx))
        if c_i is not None:
            cmds.append(c_i)
    if not traces:
        return None, None, None
    avg = compute_time_aligned_average(traces, times, trial_indices=valid_ids)
    if avg.is_empty or avg.data is None or avg.time is None:
        return None, None, None
    cmd_avg: Optional[np.ndarray] = None
    if include_commands and len(cmds) == len(traces):
        c_res = compute_time_aligned_average(cmds, times, trial_indices=valid_ids)
        if not c_res.is_empty and c_res.data is not None and len(c_res.data) == len(avg.time):
            cmd_avg = c_res.data
    return avg.time, avg.data, cmd_avg


class TraceExporter:
    """Exports raw, preprocessed, or trial-averaged waveforms to CSV, TSV, MAT, or NPZ."""

    @staticmethod
    def _resolve_channels_and_trials(
        recording: Recording,
        channel_ids: Optional[Sequence[str]],
        trial_indices: Optional[Sequence[int]],
    ) -> Tuple[List[Tuple[str, Channel]], List[int]]:
        """Select active channels and bounded 0-based trial indices."""
        if not recording or not recording.channels:
            raise ValueError("Recording contains no channels to export.")
        if channel_ids:
            wanted = {str(cid) for cid in channel_ids}
            chans = [(cid, ch) for cid, ch in recording.channels.items() if str(cid) in wanted or ch.name in wanted]
        else:
            chans = list(recording.channels.items())
        if not chans:
            raise ValueError("None of the requested channels exist in the recording.")
        max_tr = max(int(getattr(ch, "num_trials", 0) or len(ch.data_trials or [])) for _, ch in chans)
        if max_tr <= 0:
            raise ValueError("Selected channels contain no waveform sweeps.")
        if trial_indices is not None:
            trials = [int(i) for i in trial_indices if 0 <= int(i) < max_tr]
        else:
            trials = list(range(max_tr))
        if not trials:
            raise ValueError("No valid trial indices selected for trace export.")
        return chans, trials

    @staticmethod
    def _channel_column_headers(
        cid: str,
        channel: Channel,
        has_cmd: bool,
    ) -> Tuple[str, Optional[str]]:
        """Build round-trippable ``<Name> (<Unit>)`` and ``<Name>_cmd (<CmdUnit>)`` column headers."""
        base_name = (channel.name or f"Ch_{cid}").replace(",", " ").replace("\t", " ").strip()
        unit = (channel.units or "unknown").strip()
        sig_hdr = f"{base_name} ({unit})"
        if not has_cmd:
            return sig_hdr, None
        cmd_unit = (getattr(channel, "current_units", None) or "cmd").strip()
        return sig_hdr, f"{base_name}_cmd ({cmd_unit})"

    @classmethod
    def _collect_sweep_blocks(
        cls,
        chans: Sequence[Tuple[str, Channel]],
        trials: Sequence[int],
        mode: str,
        pipeline: Optional[Any],
        include_commands: bool,
    ) -> Tuple[List[str], List[Tuple[int, np.ndarray, List[np.ndarray]]], Dict[str, Any]]:
        """Collect aligned per-sweep ``(sweep_idx, time_s, [col_arrays...])`` and structured channel arrays."""
        has_cmd_map: Dict[str, bool] = {}
        for cid, ch in chans:
            cmds = getattr(ch, "current_data_trials", None) or []
            has_cmd_map[cid] = bool(include_commands and any(c is not None and len(c) > 0 for c in cmds))

        col_headers: List[str] = ["sweep", "time_s"]
        for cid, ch in chans:
            sh, ch_cmd = cls._channel_column_headers(cid, ch, has_cmd_map[cid])
            col_headers.append(sh)
            if ch_cmd is not None:
                col_headers.append(ch_cmd)

        structured: Dict[str, Any] = {"channels": {}}
        blocks: List[Tuple[int, np.ndarray, List[np.ndarray]]] = []

        if mode == "averaged":
            blocks = cls._build_averaged_block(chans, trials, pipeline, has_cmd_map, structured)
        else:
            blocks = cls._build_per_sweep_blocks(chans, trials, mode, pipeline, has_cmd_map, structured)
        return col_headers, blocks, structured

    @classmethod
    def _build_averaged_block(
        cls,
        chans: Sequence[Tuple[str, Channel]],
        trials: Sequence[int],
        pipeline: Optional[Any],
        has_cmd_map: Dict[str, bool],
        structured: Dict[str, Any],
    ) -> List[Tuple[int, np.ndarray, List[np.ndarray]]]:
        """Build a single sweep=0 block containing trial-averaged traces across *chans*."""
        ref_t: Optional[np.ndarray] = None
        cols: List[np.ndarray] = []
        for cid, ch in chans:
            t_a, d_a, c_a = _compute_channel_average(ch, trials, pipeline, has_cmd_map[cid])
            if t_a is None or d_a is None:
                continue
            if ref_t is None:
                ref_t = t_a
            aligned_d = d_a if len(d_a) == len(ref_t) else np.interp(ref_t, t_a, d_a)
            cols.append(aligned_d)
            ch_entry: Dict[str, Any] = {
                "name": ch.name or f"Ch_{cid}",
                "units": ch.units or "unknown",
                "sampling_rate_hz": float(ch.sampling_rate or 1.0),
                "sweeps": [aligned_d],
            }
            if has_cmd_map[cid]:
                c_vec = c_a if (c_a is not None and len(c_a) == len(ref_t)) else np.full(len(ref_t), np.nan)
                cols.append(c_vec)
                ch_entry["cmd_sweeps"] = [c_vec]
                ch_entry["cmd_units"] = getattr(ch, "current_units", None) or "cmd"
            structured["channels"][str(cid)] = ch_entry
        if ref_t is None or not cols:
            return []
        structured["time_s"] = ref_t
        return [(0, ref_t, cols)]

    @classmethod
    def _build_per_sweep_blocks(
        cls,
        chans: Sequence[Tuple[str, Channel]],
        trials: Sequence[int],
        mode: str,
        pipeline: Optional[Any],
        has_cmd_map: Dict[str, bool],
        structured: Dict[str, Any],
    ) -> List[Tuple[int, np.ndarray, List[np.ndarray]]]:
        """Build per-sweep blocks across *trials* and populate *structured* channel sweep lists."""
        for cid, ch in chans:
            structured["channels"][str(cid)] = {
                "name": ch.name or f"Ch_{cid}",
                "units": ch.units or "unknown",
                "sampling_rate_hz": float(ch.sampling_rate or 1.0),
                "sweeps": [],
                "cmd_sweeps": [] if has_cmd_map[cid] else None,
                "cmd_units": (getattr(ch, "current_units", None) or "cmd") if has_cmd_map[cid] else None,
            }
        blocks: List[Tuple[int, np.ndarray, List[np.ndarray]]] = []
        for idx in trials:
            ref_t: Optional[np.ndarray] = None
            cols: List[np.ndarray] = []
            for cid, ch in chans:
                t_i, d_i, c_i = _read_single_channel_sweep(ch, idx, mode, pipeline, has_cmd_map[cid])
                if t_i is None or d_i is None:
                    continue
                if ref_t is None:
                    ref_t = t_i
                aligned_d = d_i if len(d_i) == len(ref_t) else np.interp(ref_t, t_i, d_i)
                cols.append(aligned_d)
                structured["channels"][str(cid)]["sweeps"].append(aligned_d)
                if has_cmd_map[cid]:
                    c_vec = c_i if (c_i is not None and len(c_i) == len(ref_t)) else np.full(len(ref_t), np.nan)
                    cols.append(c_vec)
                    structured["channels"][str(cid)]["cmd_sweeps"].append(c_vec)
            if ref_t is not None and cols:
                if "time_s" not in structured:
                    structured["time_s"] = ref_t
                blocks.append((int(idx), ref_t, cols))
        return blocks

    @staticmethod
    def _write_delimited_file(
        dest: Path,
        delimiter: str,
        meta_comments: Sequence[str],
        col_headers: Sequence[str],
        blocks: Sequence[Tuple[int, np.ndarray, List[np.ndarray]]],
    ) -> None:
        """Write consolidated or single-sweep delimited CSV/TSV in 64k-row chunks."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        fmt_spec = ["%d", "%.10g"] + ["%.8g"] * (len(col_headers) - 2)
        chunk_rows = 65_536
        with open(dest, "wb") as fh:
            for c_line in meta_comments:
                fh.write((c_line + "\n").encode("utf-8"))
            fh.write((delimiter.join(col_headers) + "\n").encode("utf-8"))
            for sw_idx, t_vec, cols in blocks:
                n_pts = len(t_vec)
                sw_col = np.full(n_pts, int(sw_idx), dtype=np.float64)
                mat = np.column_stack([sw_col, t_vec, *cols])
                for start in range(0, n_pts, chunk_rows):
                    np.savetxt(
                        fh,
                        mat[start : min(n_pts, start + chunk_rows)],
                        delimiter=delimiter,
                        fmt=fmt_spec,
                    )

    @staticmethod
    def _pack_sweeps_array(sweeps: List[np.ndarray]) -> np.ndarray:
        """Pack equal-length sweeps as a 2-D float64 matrix or ragged sweeps as a 1-D object array."""
        if not sweeps:
            return np.empty((0, 0), dtype=np.float64)
        first_n = len(sweeps[0])
        if all(len(s) == first_n for s in sweeps):
            return np.vstack(sweeps).astype(np.float64)
        obj = np.empty(len(sweeps), dtype=object)
        for i, s in enumerate(sweeps):
            obj[i] = np.asarray(s, dtype=np.float64)
        return obj

    @classmethod
    def _write_mat_or_npz(
        cls,
        dest: Path,
        fmt: str,
        structured: Dict[str, Any],
        trial_indices: Sequence[int],
        mode: str,
        source_name: str,
    ) -> None:
        """Write compressed MATLAB ``.mat`` or NumPy ``.npz`` archive."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload: Dict[str, Any] = {
            "time_s": np.asarray(structured.get("time_s", np.empty(0)), dtype=np.float64),
            "trial_indices": np.asarray(list(trial_indices), dtype=np.int64),
        }
        used_keys: set[str] = set(payload.keys())
        chan_meta: Dict[str, Any] = {}
        for cid, info in structured.get("channels", {}).items():
            key_base = _safe_matlab_ident(info["name"], fallback=f"ch_{cid}")
            while key_base in used_keys:
                key_base = f"{key_base}_{cid}"[:55]
            used_keys.add(key_base)
            payload[key_base] = cls._pack_sweeps_array(info["sweeps"])
            if info.get("cmd_sweeps"):
                payload[f"{key_base}_cmd"] = cls._pack_sweeps_array(info["cmd_sweeps"])
            chan_meta[key_base] = {
                "channel_id": cid,
                "name": info["name"],
                "units": info["units"],
                "sampling_rate_hz": info["sampling_rate_hz"],
                "cmd_units": info.get("cmd_units"),
            }
            payload["sampling_rate_hz"] = np.array(float(info["sampling_rate_hz"]), dtype=np.float64)
            if fmt == "mat":
                payload[f"{key_base}_units"] = str(info["units"])

        if fmt == "mat":
            from scipy.io import savemat

            payload["synaptipy_version"] = str(__version__)
            payload["trace_mode"] = str(mode)
            payload["source_file"] = str(source_name)
            savemat(str(dest), payload, do_compression=True)
        else:
            meta_blob = {
                "synaptipy_version": __version__,
                "trace_mode": mode,
                "source_file": source_name,
                "channels": chan_meta,
            }
            payload["metadata_json"] = np.array(json.dumps(meta_blob))
            np.savez_compressed(str(dest), **payload)

    @classmethod
    def export_traces(
        cls,
        recording: Recording,
        output_path: str | Path,
        *,
        fmt: str = "auto",
        mode: str = "raw",
        pipeline: Optional[Any] = None,
        trial_indices: Optional[Sequence[int]] = None,
        channel_ids: Optional[Sequence[str]] = None,
        split_by_sweep: bool = False,
        include_commands: bool = True,
    ) -> Dict[str, Any]:
        """Export raw, preprocessed, or averaged waveforms to CSV, TSV, MAT, or NPZ."""
        out_p = Path(output_path)
        eff_fmt = out_p.suffix.lower().lstrip(".") if fmt == "auto" else str(fmt).strip().lower().lstrip(".")
        if eff_fmt not in _SUPPORTED_TRACE_FORMATS:
            raise ValueError(f"Unsupported trace format '{eff_fmt}'; expected one of {_SUPPORTED_TRACE_FORMATS}.")
        eff_mode = str(mode).strip().lower()
        if eff_mode not in _SUPPORTED_TRACE_MODES:
            raise ValueError(f"Unsupported trace mode '{eff_mode}'; expected one of {_SUPPORTED_TRACE_MODES}.")

        chans, trials = cls._resolve_channels_and_trials(recording, channel_ids, trial_indices)
        col_headers, blocks, structured = cls._collect_sweep_blocks(chans, trials, eff_mode, pipeline, include_commands)
        if not blocks:
            raise ValueError("No eligible trace samples found for export.")

        src_file = getattr(recording, "source_file", None)
        src_name = getattr(src_file, "name", "in_memory_recording") if src_file else "in_memory_recording"
        fs_val = float(chans[0][1].sampling_rate or recording.sampling_rate or 1.0)
        written_files: List[str] = []

        if eff_fmt in ("csv", "tsv"):
            delim = "\t" if eff_fmt == "tsv" else ","
            comments = [
                f"# synaptipy_version={__version__}",
                f"# source_file={src_name}",
                f"# trace_mode={eff_mode}",
                f"# sampling_rate={fs_val:.10g}",
            ]
            if split_by_sweep and len(blocks) > 1:
                out_dir = out_p if (out_p.is_dir() or not out_p.suffix) else out_p.parent
                stem = _safe_file_token(out_p.stem if out_p.suffix else src_name)
                for sw_idx, t_vec, cols in blocks:
                    sw_dest = out_dir / f"{stem}_sweep_{sw_idx:03d}.{eff_fmt}"
                    cls._write_delimited_file(sw_dest, delim, comments, col_headers, [(sw_idx, t_vec, cols)])
                    written_files.append(str(sw_dest))
                prov_anchor = out_dir / f"{stem}.{eff_fmt}"
            else:
                target = out_p if out_p.suffix.lower() == f".{eff_fmt}" else out_p.with_suffix(f".{eff_fmt}")
                cls._write_delimited_file(target, delim, comments, col_headers, blocks)
                written_files.append(str(target))
                prov_anchor = target
        else:
            target = out_p if out_p.suffix.lower() == f".{eff_fmt}" else out_p.with_suffix(f".{eff_fmt}")
            exported_ids = [b[0] for b in blocks]
            cls._write_mat_or_npz(target, eff_fmt, structured, exported_ids, eff_mode, src_name)
            written_files.append(str(target))
            prov_anchor = target

        prov_path = prov_anchor.with_name(f"{prov_anchor.stem}_provenance.json")
        provenance = {
            "synaptipy_version": __version__,
            "timestamp_utc": datetime.now(tz=timezone.utc).isoformat(),
            "export_kind": "waveform_traces",
            "format": eff_fmt,
            "trace_mode": eff_mode,
            "split_by_sweep": bool(split_by_sweep),
            "source_file": src_name,
            "sampling_rate_hz": fs_val,
            "channels_exported": [ch.name or cid for cid, ch in chans],
            "sweeps_exported": [int(b[0]) for b in blocks],
            "files_written": [Path(p).name for p in written_files],
        }
        prov_path.parent.mkdir(parents=True, exist_ok=True)
        prov_path.write_text(json.dumps(provenance, indent=2), encoding="utf-8")

        return {
            "format": eff_fmt,
            "mode": eff_mode,
            "files_written": written_files,
            "provenance_path": str(prov_path),
            "sweeps_exported": len(blocks),
            "channels_exported": len(chans),
        }
