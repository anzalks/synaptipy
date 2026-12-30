# -*- coding: utf-8 -*-
"""
Native pure-Python reader for HEKA PatchMaster (`.dat` / `.pul` / `.pgf`) recordings.

Parses bundled (`DAT2`) and unbundled (`DAT1` + `.pul`) HEKA PatchMaster trees
(`Root -> Group -> Series -> Sweep -> Trace` plus optional `.pgf` DAC stimulus
trees) directly into Neo-compliant ``neo.Block`` objects without requiring C++
extensions (`stfio`) or external reader packages.

Binary record layouts follow the documented HEKA PatchMaster file format
specification (`Stimfit` ``hekalib``, Campagnola ``heka_reader``, Hu & Jiang
2022 ``PatchView``, and O'Neill et al. 2025 ``miniML``).
"""

from __future__ import annotations

import logging
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Sequence, Tuple

import neo
import numpy as np
import quantities as pq

log = logging.getLogger(__name__)

_DATA_FORMAT_DTYPES: Dict[Tuple[str, int], str] = {
    ("<", 0): "<i2",
    ("<", 1): "<i4",
    ("<", 2): "<f4",
    ("<", 3): "<f8",
    (">", 0): ">i2",
    (">", 1): ">i4",
    (">", 2): ">f4",
    (">", 3): ">f8",
}
_DATA_FORMAT_ITEMSIZE: Dict[int, int] = {0: 2, 1: 4, 2: 4, 3: 8}


def _cstr(raw: bytes) -> str:
    """Decode a null-terminated HEKA byte field (UTF-8 with Windows-1252 fallback for 0xB5 micro sign)."""
    nul = raw.find(b"\x00")
    if nul >= 0:
        raw = raw[:nul]
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        decoded = raw.decode("cp1252", errors="replace")
    return decoded.strip()


def _pad_buf(raw: bytes, min_len: int) -> bytes:
    """Pad *raw* with trailing null bytes to at least *min_len* bytes."""
    if len(raw) >= min_len:
        return raw
    return raw + b"\x00" * (min_len - len(raw))


@dataclass(frozen=True)
class HekaBundleItem:
    """Catalog entry inside a 256-byte ``DAT2`` bundle header."""

    start: int
    length: int
    extension: str


@dataclass
class HekaTraceMeta:
    """Metadata for a single digitized trace (`Level 4` of `.pul`)."""

    label: str
    trace_count: int
    data_offset: int
    data_points: int
    recording_mode: int
    data_format: int
    data_scaler: float
    time_offset: float
    zero_data: float
    y_unit: str
    x_interval: float
    x_start: float
    x_unit: str
    pipette_resistance: float = 0.0
    seal_resistance: float = 0.0
    c_slow: float = 0.0
    g_series: float = 0.0
    rs_value: float = 0.0
    adc_channel: int = 0
    interleave_size: int = 0
    interleave_skip: int = 0


@dataclass
class HekaSweepMeta:
    """Metadata for one sweep (`Level 3` of `.pul`)."""

    label: str
    stim_count: int
    sweep_count: int
    time_s: float
    timer_s: float
    temperature_c: float
    traces: List[HekaTraceMeta] = field(default_factory=list)


@dataclass
class HekaSeriesMeta:
    """Metadata for one PatchMaster series / protocol (`Level 2` of `.pul`)."""

    group_index: int
    group_label: str
    series_index: int
    flat_series_index: int
    label: str
    comment: str
    protocol_name: str = ""
    v_hold: float = 0.0
    cc_i_hold: float = 0.0
    sweeps: List[HekaSweepMeta] = field(default_factory=list)


@dataclass
class HekaStimSegment:
    """Parametric DAC stimulus segment (`Level 3` of `.pgf`)."""

    seg_class: int
    store_kind: int
    voltage_inc_mode: int
    duration_inc_mode: int
    voltage: float
    delta_v_factor: float
    delta_v_increment: float
    duration_s: float


@dataclass
class HekaStimSeries:
    """Parametric DAC stimulus specification for one series (`Level 1/2` of `.pgf`)."""

    entry_name: str
    sample_interval: float
    dac_unit: str
    holding: float
    stim_to_dac_id: int
    segments: List[HekaStimSegment] = field(default_factory=list)


@dataclass
class HekaParsedBundle:
    """Parsed `.pul` and optional `.pgf` hierarchy for a HEKA recording."""

    dat_path: Path
    version: str
    endian: str
    series_list: List[HekaSeriesMeta]
    stim_list: List[HekaStimSeries]


def _resolve_companion_case_insensitive(base_path: Path, target_ext: str) -> Optional[Path]:
    """Locate a sibling file matching *target_ext* case-insensitively (e.g. `.pul` / `.PUL`)."""
    cand = base_path.with_suffix(target_ext)
    if cand.is_file():
        return cand
    cand_upper = base_path.with_suffix(target_ext.upper())
    if cand_upper.is_file():
        return cand_upper
    parent = base_path.parent
    stem_low = base_path.stem.lower()
    ext_low = target_ext.lower()
    if parent.is_dir():
        for entry in parent.iterdir():
            if entry.is_file() and entry.stem.lower() == stem_low and entry.suffix.lower() == ext_low:
                return entry
    return None


def is_heka_patchmaster_file(filepath: Path) -> bool:
    """Return ``True`` when *filepath* is a HEKA PatchMaster `.dat` or `.pul` recording."""
    path = Path(filepath)
    if not path.is_file():
        return False
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except OSError:
        return False

    if len(head) < 4:
        return False
    sig4 = head[:4]
    if sig4 == b"DAT2":
        return True
    if sig4 == b"DAT1":
        return _resolve_companion_case_insensitive(path, ".pul") is not None
    if sig4 in (b"eerT", b"Tree") and path.suffix.lower() == ".pul":
        return _resolve_companion_case_insensitive(path, ".dat") is not None
    return False


def _read_bundle_header(fh: BinaryIO) -> Tuple[str, str, str, Dict[str, HekaBundleItem]]:
    """Parse a 256-byte `DAT2` / `DAT1` bundle header."""
    fh.seek(0)
    raw = fh.read(256)
    if len(raw) < 256:
        raise ValueError("HEKA bundle header truncated (< 256 bytes).")
    sig = _cstr(raw[0:8])
    version = _cstr(raw[8:40])
    is_le_flag = raw[52:64]
    endian = ">" if is_le_flag[0:1] == b"\x00" else "<"
    items_count = struct.unpack_from(endian + "i", raw, 48)[0]
    n_items = min(max(int(items_count), 0), 12) if items_count > 0 else 12

    catalog: Dict[str, HekaBundleItem] = {}
    for idx in range(n_items):
        off = 64 + idx * 16
        start, length, ext_raw = struct.unpack_from(endian + "ii8s", raw, off)
        ext = _cstr(ext_raw).lower()
        if ext and length > 0:
            catalog[ext] = HekaBundleItem(start=int(start), length=int(length), extension=ext)
    return sig, version, endian, catalog


def _unpack_trace_record(buf: bytes, endian: str) -> HekaTraceMeta:
    """Unpack a `Level 4` `.pul` `TraceRecord` byte buffer."""
    b = _pad_buf(buf, 304)
    label = _cstr(b[4:36]) or "Trace"
    trace_count, data_offset, data_points = struct.unpack_from(endian + "3i", b, 36)
    rec_mode, _ampl_idx, data_fmt, _abscissa = struct.unpack_from("4B", b, 68)
    data_scaler, time_offset, zero_data = struct.unpack_from(endian + "3d", b, 72)
    y_unit = _cstr(b[96:104]) or "V"
    x_interval, x_start = struct.unpack_from(endian + "2d", b, 104)
    x_unit = _cstr(b[120:128]) or "s"
    pipette_r, _cell_pot, seal_r, cslow_f, g_series, rs_val = struct.unpack_from(endian + "6d", b, 152)
    adc_channel = struct.unpack_from(endian + "h", b, 222)[0]
    interleave_size, interleave_skip = struct.unpack_from(endian + "2i", b, 292)
    return HekaTraceMeta(
        label=label,
        trace_count=int(trace_count),
        data_offset=int(data_offset),
        data_points=int(data_points),
        recording_mode=int(rec_mode),
        data_format=int(data_fmt),
        data_scaler=float(data_scaler),
        time_offset=float(time_offset),
        zero_data=float(zero_data),
        y_unit=y_unit,
        x_interval=float(x_interval) if x_interval > 0 else 1e-4,
        x_start=float(x_start),
        x_unit=x_unit,
        pipette_resistance=float(pipette_r),
        seal_resistance=float(seal_r),
        c_slow=float(cslow_f),
        g_series=float(g_series),
        rs_value=float(rs_val),
        adc_channel=int(adc_channel),
        interleave_size=max(0, int(interleave_size)),
        interleave_skip=max(0, int(interleave_skip)),
    )


def _skip_subtree(fh: BinaryIO, endian: str, level_sizes: Sequence[int], level: int) -> None:
    """Consume an unused deeper subtree from a HEKA tree stream."""
    rec_sz = level_sizes[level] if level < len(level_sizes) else 0
    if rec_sz > 0:
        fh.read(rec_sz)
    n_child = struct.unpack(endian + "i", fh.read(4))[0]
    for _ in range(max(0, int(n_child))):
        _skip_subtree(fh, endian, level_sizes, level + 1)


def _parse_pul_tree(fh: BinaryIO, offset: int) -> Tuple[str, str, List[HekaSeriesMeta]]:  # noqa: C901
    """Parse the `.pul` tree at *offset* into a flat list of `HekaSeriesMeta` records."""
    fh.seek(offset)
    magic = fh.read(4)
    if magic == b"eerT":
        endian = "<"
    elif magic == b"Tree":
        endian = ">"
    else:
        raise ValueError(f"Invalid HEKA .pul tree magic: {magic!r}")

    levels = struct.unpack(endian + "i", fh.read(4))[0]
    if levels < 5 or levels > 16:
        raise ValueError(f"Unexpected HEKA .pul tree depth: {levels}")
    level_sizes = [struct.unpack(endian + "i", fh.read(4))[0] for _ in range(levels)]

    root_buf = _pad_buf(fh.read(level_sizes[0]), 544)
    version_name = _cstr(root_buf[8:40])
    n_groups = struct.unpack(endian + "i", fh.read(4))[0]

    series_out: List[HekaSeriesMeta] = []
    flat_idx = 0

    for g_idx in range(max(0, int(n_groups))):
        grp_buf = _pad_buf(fh.read(level_sizes[1]), 128)
        grp_label = _cstr(grp_buf[4:36]) or f"Group_{g_idx + 1}"
        n_series = struct.unpack(endian + "i", fh.read(4))[0]

        for s_idx in range(max(0, int(n_series))):
            ser_buf = _pad_buf(fh.read(level_sizes[2]), 880)
            ser_label = _cstr(ser_buf[4:36]) or f"Series_{s_idx + 1}"
            ser_comment = _cstr(ser_buf[36:116])
            v_hold = struct.unpack_from(endian + "d", ser_buf, 584)[0]
            cc_i_hold = struct.unpack_from(endian + "d", ser_buf, 616)[0]
            n_sweeps = struct.unpack(endian + "i", fh.read(4))[0]

            sweeps: List[HekaSweepMeta] = []
            for _sw_idx in range(max(0, int(n_sweeps))):
                sw_buf = _pad_buf(fh.read(level_sizes[3]), 160)
                sw_label = _cstr(sw_buf[4:36])
                stim_cnt, sweep_cnt = struct.unpack_from(endian + "2i", sw_buf, 40)
                sw_time, sw_timer = struct.unpack_from(endian + "2d", sw_buf, 48)
                sw_temp = struct.unpack_from(endian + "d", sw_buf, 96)[0]
                n_traces = struct.unpack(endian + "i", fh.read(4))[0]

                traces: List[HekaTraceMeta] = []
                for _tr_idx in range(max(0, int(n_traces))):
                    tr_buf = fh.read(level_sizes[4])
                    n_tr_children = struct.unpack(endian + "i", fh.read(4))[0]
                    for _ in range(max(0, int(n_tr_children))):
                        _skip_subtree(fh, endian, level_sizes, 5)
                    tr_meta = _unpack_trace_record(tr_buf, endian)
                    if tr_meta.data_points > 0:
                        traces.append(tr_meta)

                if traces:
                    sweeps.append(
                        HekaSweepMeta(
                            label=sw_label,
                            stim_count=int(stim_cnt),
                            sweep_count=int(sweep_cnt),
                            time_s=float(sw_time),
                            timer_s=float(sw_timer),
                            temperature_c=float(sw_temp),
                            traces=traces,
                        )
                    )

            series_meta = HekaSeriesMeta(
                group_index=g_idx,
                group_label=grp_label,
                series_index=s_idx,
                flat_series_index=flat_idx,
                label=ser_label,
                comment=ser_comment,
                v_hold=float(v_hold) if math.isfinite(v_hold) else 0.0,
                cc_i_hold=float(cc_i_hold) if math.isfinite(cc_i_hold) else 0.0,
                sweeps=sweeps,
            )
            flat_idx += 1
            if sweeps:
                series_out.append(series_meta)

    # Assign unique, human-readable protocol_name strings across all non-empty series
    multi_group = len({s.group_index for s in series_out}) > 1
    base_names: List[str] = []
    for s in series_out:
        base = f"{s.group_label} / {s.label}" if multi_group else s.label
        base_names.append(base)
    counts: Dict[str, int] = {}
    for bname in base_names:
        counts[bname] = counts.get(bname, 0) + 1
    for s, bname in zip(series_out, base_names):
        if counts[bname] > 1:
            s.protocol_name = f"{bname} (S{s.series_index + 1})"
        else:
            s.protocol_name = bname

    return endian, version_name, series_out


def _parse_pgf_tree(fh: BinaryIO, offset: int) -> List[HekaStimSeries]:
    """Parse an embedded or companion `.pgf` stimulus tree into `HekaStimSeries` entries."""
    fh.seek(offset)
    magic = fh.read(4)
    if magic == b"eerT":
        endian = "<"
    elif magic == b"Tree":
        endian = ">"
    else:
        return []

    levels = struct.unpack(endian + "i", fh.read(4))[0]
    if levels < 4 or levels > 16:
        return []
    level_sizes = [struct.unpack(endian + "i", fh.read(4))[0] for _ in range(levels)]

    fh.read(level_sizes[0])
    n_stims = struct.unpack(endian + "i", fh.read(4))[0]

    stims_out: List[HekaStimSeries] = []
    for _st_i in range(max(0, int(n_stims))):
        st_buf = _pad_buf(fh.read(level_sizes[1]), 248)
        entry_name = _cstr(st_buf[4:36])
        sample_interval = struct.unpack_from(endian + "d", st_buf, 112)[0]
        n_chans = struct.unpack(endian + "i", fh.read(4))[0]

        chosen_dac_unit = "V"
        chosen_holding = 0.0
        chosen_stim2dac = 1
        chosen_segments: List[HekaStimSegment] = []

        for ch_i in range(max(0, int(n_chans))):
            ch_buf = _pad_buf(fh.read(level_sizes[2]), 260)
            dac_unit = _cstr(ch_buf[40:48]) or _cstr(ch_buf[12:20]) or "V"
            holding = struct.unpack_from(endian + "d", ch_buf, 48)[0]
            stim_to_dac = struct.unpack_from(endian + "h", ch_buf, 76)[0]
            n_segs = struct.unpack(endian + "i", fh.read(4))[0]

            segs: List[HekaStimSegment] = []
            for _sg_i in range(max(0, int(n_segs))):
                sg_buf = _pad_buf(fh.read(level_sizes[3]), 80)
                n_sg_child = struct.unpack(endian + "i", fh.read(4))[0]
                for _ in range(max(0, int(n_sg_child))):
                    _skip_subtree(fh, endian, level_sizes, 4)
                seg_cls, store_kind, v_inc_mode, d_inc_mode = struct.unpack_from("4B", sg_buf, 4)
                voltage = struct.unpack_from(endian + "d", sg_buf, 8)[0]
                dv_factor, dv_inc, duration_s = struct.unpack_from(endian + "3d", sg_buf, 20)
                segs.append(
                    HekaStimSegment(
                        seg_class=int(seg_cls),
                        store_kind=int(store_kind),
                        voltage_inc_mode=int(v_inc_mode),
                        duration_inc_mode=int(d_inc_mode),
                        voltage=float(voltage),
                        delta_v_factor=float(dv_factor) if dv_factor != 0 else 1.0,
                        delta_v_increment=float(dv_inc),
                        duration_s=max(0.0, float(duration_s)),
                    )
                )

            if ch_i == 0:
                chosen_dac_unit = dac_unit
                chosen_holding = float(holding) if math.isfinite(holding) else 0.0
                chosen_stim2dac = int(stim_to_dac)
                chosen_segments = segs

        stims_out.append(
            HekaStimSeries(
                entry_name=entry_name,
                sample_interval=float(sample_interval) if sample_interval > 0 else 0.0,
                dac_unit=chosen_dac_unit,
                holding=chosen_holding,
                stim_to_dac_id=chosen_stim2dac,
                segments=chosen_segments,
            )
        )
    return stims_out


def parse_heka_bundle(filepath: Path) -> HekaParsedBundle:  # noqa: C901
    """Parse a bundled (`DAT2`) or unbundled (`DAT1` + `.pul`) HEKA PatchMaster file."""
    path = Path(filepath)
    with open(path, "rb") as fh:
        head4 = fh.read(4)

    if head4 == b"DAT2":
        with open(path, "rb") as fh:
            _sig, version, endian, catalog = _read_bundle_header(fh)
            if ".pul" not in catalog:
                raise ValueError(f"HEKA DAT2 bundle '{path.name}' does not contain a '.pul' item.")
            pul_endian, pul_ver, series_list = _parse_pul_tree(fh, catalog[".pul"].start)
            stim_list: List[HekaStimSeries] = []
            if ".pgf" in catalog:
                try:
                    stim_list = _parse_pgf_tree(fh, catalog[".pgf"].start)
                except Exception as exc:
                    log.debug("Optional HEKA .pgf parse skipped for '%s': %s", path.name, exc)
        return HekaParsedBundle(
            dat_path=path,
            version=version or pul_ver,
            endian=pul_endian or endian,
            series_list=series_list,
            stim_list=stim_list,
        )

    if head4 == b"DAT1":
        pul_path = _resolve_companion_case_insensitive(path, ".pul")
        if pul_path is None:
            raise ValueError(f"Unbundled HEKA DAT1 file '{path.name}' requires a companion '.pul' file.")
        dat_path = path
    elif head4 in (b"eerT", b"Tree"):
        pul_path = path
        dat_cand = _resolve_companion_case_insensitive(path, ".dat")
        if dat_cand is None:
            raise ValueError(f"HEKA '.pul' file '{path.name}' requires a companion '.dat' file.")
        dat_path = dat_cand
    else:
        raise ValueError(f"File '{path.name}' is not a recognized HEKA PatchMaster recording.")

    with open(pul_path, "rb") as pul_fh:
        pul_endian, pul_ver, series_list = _parse_pul_tree(pul_fh, 0)

    stim_list = []
    pgf_path = _resolve_companion_case_insensitive(pul_path, ".pgf")
    if pgf_path is not None:
        try:
            with open(pgf_path, "rb") as pgf_fh:
                stim_list = _parse_pgf_tree(pgf_fh, 0)
        except Exception as exc:
            log.debug("Optional companion .pgf parse skipped for '%s': %s", pgf_path.name, exc)

    return HekaParsedBundle(
        dat_path=dat_path,
        version=pul_ver,
        endian=pul_endian,
        series_list=series_list,
        stim_list=stim_list,
    )


def list_heka_protocols(filepath: Path) -> List[str]:
    """Return unique series protocol names inside a HEKA recording (empty list if `<= 1`)."""
    parsed = parse_heka_bundle(filepath)
    if len(parsed.series_list) <= 1:
        return []
    return [s.protocol_name for s in parsed.series_list]


def _read_trace_samples(fh: BinaryIO, trace: HekaTraceMeta, endian: str) -> np.ndarray:
    """Read and scale one trace's sample vector from the `.dat` binary stream."""
    fmt_code = trace.data_format if trace.data_format in _DATA_FORMAT_ITEMSIZE else 0
    np_dtype = np.dtype(_DATA_FORMAT_DTYPES[(endian, fmt_code)])
    item_bytes = _DATA_FORMAT_ITEMSIZE[fmt_code]
    total_points = int(trace.data_points)
    fh.seek(trace.data_offset)

    if trace.interleave_size > 0 and trace.interleave_skip > trace.interleave_size:
        total_bytes = total_points * item_bytes
        if total_bytes > trace.interleave_size:
            pts_per_block = max(1, trace.interleave_size // item_bytes)
            skip_gap = trace.interleave_skip - trace.interleave_size
            chunks: List[np.ndarray] = []
            remaining = total_points
            while remaining > 0:
                to_read = min(pts_per_block, remaining)
                raw_chunk = fh.read(to_read * item_bytes)
                arr_chunk = np.frombuffer(raw_chunk, dtype=np_dtype)
                if arr_chunk.size == 0:
                    break
                chunks.append(arr_chunk)
                remaining -= arr_chunk.size
                if remaining > 0:
                    fh.seek(skip_gap, 1)
            raw_arr = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np_dtype)
            return raw_arr.astype(np.float64) * trace.data_scaler + trace.zero_data

    raw_bytes = fh.read(total_points * item_bytes)
    raw_arr = np.frombuffer(raw_bytes, dtype=np_dtype)
    return raw_arr.astype(np.float64) * trace.data_scaler + trace.zero_data


def _resolve_heka_pq_unit(u_raw: str) -> Any:
    """Map a HEKA unit string (handling Latin-1/Greek micro signs and case variants) to a quantities unit."""
    u_norm = str(u_raw or "").strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
    pq_nv = getattr(pq, "nV", getattr(pq, "nanovolt", 1e-9 * pq.V))
    unit_map = {
        "v": pq.V,
        "volt": pq.V,
        "volts": pq.V,
        "mv": pq.mV,
        "millivolt": pq.mV,
        "millivolts": pq.mV,
        "uv": pq.uV,
        "microvolt": pq.uV,
        "microvolts": pq.uV,
        "nv": pq_nv,
        "nanovolt": pq_nv,
        "nanovolts": pq_nv,
        "a": pq.A,
        "amp": pq.A,
        "amps": pq.A,
        "ampere": pq.A,
        "amperes": pq.A,
        "ma": pq.mA,
        "milliampere": pq.mA,
        "milliamperes": pq.mA,
        "ua": pq.uA,
        "microampere": pq.uA,
        "microamperes": pq.uA,
        "na": pq.nA,
        "nanoampere": pq.nA,
        "nanoamperes": pq.nA,
        "pa": pq.pA,
        "picoampere": pq.pA,
        "picoamperes": pq.pA,
    }
    return unit_map.get(u_norm, pq.dimensionless)


def _trace_dt_seconds(trace: HekaTraceMeta) -> float:
    """Convert ``trace.x_interval`` into seconds according to ``trace.x_unit``."""
    xu = str(trace.x_unit or "s").strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
    scale = 1e-3 if xu == "ms" else (1e-6 if xu == "us" else (60.0 if xu == "min" else 1.0))
    dt = float(trace.x_interval) * scale
    return dt if dt > 0 else 1e-4


def _synthesize_pgf_sweep_command(  # noqa: C901
    stim: HekaStimSeries,
    sweep_idx: int,
    n_samples: int,
    dt_s: float,
) -> Optional[Tuple[np.ndarray, str]]:
    """Synthesize a `.pgf` DAC stimulus waveform (in `pA` or `mV`) when segments match *n_samples*."""
    if not stim.segments or n_samples <= 0 or dt_s <= 0:
        return None
    has_step_structure = len(stim.segments) >= 2 or any(abs(seg.delta_v_increment) > 0 for seg in stim.segments)
    if not has_step_structure:
        return None

    sample_dt = stim.sample_interval if stim.sample_interval > 0 else dt_s
    dac_u = stim.dac_unit.strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
    # PatchMaster StimScale convention: current-clamp DAC values in nA -> pA (* 1000),
    # voltage-clamp DAC values in V -> mV (* 1000).
    if dac_u in ("a", "na"):
        out_unit = "pA"
        scale = 1000.0
    elif dac_u == "ua":
        out_unit = "pA"
        scale = 1e6
    elif dac_u == "pa":
        out_unit = "pA"
        scale = 1.0
    elif dac_u == "mv":
        out_unit = "mV"
        scale = 1.0
    elif dac_u == "uv":
        out_unit = "mV"
        scale = 1e-3
    else:
        out_unit = "mV"
        scale = 1000.0

    hold_scaled = stim.holding * scale
    relative = (int(stim.stim_to_dac_id) & 2) != 0
    pieces: List[np.ndarray] = []
    n_segs = len(stim.segments)
    for seg_i, seg in enumerate(stim.segments):
        seg_pts = int(round(seg.duration_s / sample_dt))
        if seg_pts <= 0:
            continue
        if seg.seg_class not in (0, 1):
            # Unsupported sine/chirp class -> skip synthetic command safely
            return None
        delta_val = (seg.voltage + sweep_idx * seg.delta_v_increment * seg.delta_v_factor) * scale
        base_val = (delta_val + hold_scaled) if relative else delta_val
        if (seg_i == 0 or seg_i == n_segs - 1) and abs(seg.voltage) == 0.0 and abs(seg.delta_v_increment) == 0.0:
            base_val = hold_scaled
        if seg.seg_class == 1:
            # Linear ramp segment from previous level to target level
            prev_val = float(pieces[-1][-1]) if pieces else hold_scaled
            pieces.append(np.linspace(prev_val, base_val, seg_pts, dtype=np.float64))
        else:
            pieces.append(np.full(seg_pts, base_val, dtype=np.float64))

    if not pieces:
        return None
    wave = np.concatenate(pieces)
    if abs(len(wave) - n_samples) > max(4, int(0.01 * n_samples)):
        return None
    if len(wave) < n_samples:
        wave = np.pad(wave, (0, n_samples - len(wave)), mode="edge")
    elif len(wave) > n_samples:
        wave = wave[:n_samples]
    return wave, out_unit


def heka_to_neo_block(  # noqa: C901
    filepath: Path,
    protocol: Optional[str] = None,
) -> Tuple[neo.Block, object]:
    """Read one series (protocol) of a HEKA PatchMaster recording into a compliant ``neo.Block``."""
    parsed = parse_heka_bundle(filepath)
    if not parsed.series_list:
        raise ValueError(f"HEKA recording '{Path(filepath).name}' contains no non-empty trace series.")

    selected: Optional[HekaSeriesMeta] = None
    if protocol is None:
        selected = parsed.series_list[0]
    else:
        for s in parsed.series_list:
            if s.protocol_name == protocol:
                selected = s
                break
        if selected is None:
            for s in parsed.series_list:
                if s.label == protocol:
                    selected = s
                    break
        if selected is None:
            avail = [s.protocol_name for s in parsed.series_list]
            raise ValueError(f"Protocol '{protocol}' not found in '{Path(filepath).name}'. Available: {avail}")

    first_sw = selected.sweeps[0]
    stim_spec: Optional[HekaStimSeries] = None
    if 1 <= first_sw.stim_count <= len(parsed.stim_list):
        stim_spec = parsed.stim_list[first_sw.stim_count - 1]
    elif 0 <= selected.flat_series_index < len(parsed.stim_list):
        stim_spec = parsed.stim_list[selected.flat_series_index]

    block = neo.Block(name=selected.protocol_name or Path(filepath).stem)
    temps_c = [
        sw.temperature_c
        for sw in selected.sweeps
        if math.isfinite(sw.temperature_c) and 10.0 <= sw.temperature_c <= 50.0
    ]
    block_ann: Dict[str, Any] = {
        "heka_version": parsed.version,
        "heka_group": selected.group_label,
        "heka_series": selected.label,
        "protocol": selected.protocol_name,
    }
    if temps_c:
        block_ann["recording_temperature"] = round(float(np.median(temps_c)), 2)
    block.annotate(**block_ann)

    # Discover stable (adc_channel, label) channel identities across all sweeps in the series
    channel_keys: List[Tuple[int, str]] = []
    header_channels: List[Dict[str, str]] = []
    for sw in selected.sweeps:
        seen_in_sw: set = set()
        for pos_idx, tr_meta in enumerate(sw.traces):
            base_key = (int(tr_meta.adc_channel), tr_meta.label or "")
            eff_key = (
                base_key if base_key not in seen_in_sw else (int(tr_meta.adc_channel), f"{tr_meta.label}#{pos_idx}")
            )
            seen_in_sw.add(eff_key)
            if eff_key not in channel_keys:
                ch_idx = len(channel_keys)
                channel_keys.append(eff_key)
                ch_name = tr_meta.label or f"Ch{ch_idx}"
                header_channels.append({"id": str(ch_idx), "name": ch_name})
    key_to_ch_idx = {k: idx for idx, k in enumerate(channel_keys)}
    n_adc = len(channel_keys)

    # Resolve relative per-sweep hardware onset timestamps when timer_s or time_s varies
    timer_vals = [sw.timer_s for sw in selected.sweeps if math.isfinite(sw.timer_s)]
    time_vals = [sw.time_s for sw in selected.sweeps if math.isfinite(sw.time_s)]
    use_timer = len(timer_vals) == len(selected.sweeps) and len(set(timer_vals)) > 1
    use_time = not use_timer and len(time_vals) == len(selected.sweeps) and len(set(time_vals)) > 1
    t0_ref = timer_vals[0] if use_timer else (time_vals[0] if use_time else 0.0)

    added_pgf_command = False
    pgf_cmd_id = str(n_adc)
    pgf_cmd_name = "Stimulus"

    with open(parsed.dat_path, "rb") as dat_fh:
        for sw_i, sw in enumerate(selected.sweeps):
            raw_sw_t = sw.timer_s if use_timer else (sw.time_s if use_time else 0.0)
            sw_t_start_s = max(0.0, float(raw_sw_t - t0_ref)) if math.isfinite(raw_sw_t) else 0.0
            seg = neo.Segment(name=sw.label or f"Sweep_{sw_i}", index=sw_i)
            seen_in_sw = set()
            for pos_idx, tr in enumerate(sw.traces):
                base_key = (int(tr.adc_channel), tr.label or "")
                eff_key = base_key if base_key not in seen_in_sw else (int(tr.adc_channel), f"{tr.label}#{pos_idx}")
                seen_in_sw.add(eff_key)
                ch_idx = key_to_ch_idx.get(eff_key)
                if ch_idx is None or ch_idx >= n_adc:
                    continue
                samples = _read_trace_samples(dat_fh, tr, parsed.endian)
                if samples.size == 0:
                    continue
                dt_s = _trace_dt_seconds(tr)
                fs_hz = 1.0 / dt_s
                u_str = tr.y_unit.strip()
                pq_unit = _resolve_heka_pq_unit(u_str)
                ch_id = str(ch_idx)
                ch_name = header_channels[ch_idx]["name"]

                sig = neo.AnalogSignal(
                    samples[:, None] * pq_unit,
                    sampling_rate=fs_hz * pq.Hz,
                    t_start=sw_t_start_s * pq.s,
                    name=ch_name,
                )
                sig_ann: Dict[str, Any] = {
                    "channel_id": ch_id,
                    "channel_names": [ch_name],
                    "channel_ids": [ch_id],
                }
                if pq_unit == pq.dimensionless and u_str:
                    sig_ann["raw_unit"] = u_str
                if tr.pipette_resistance > 0 and math.isfinite(tr.pipette_resistance):
                    sig_ann["pipette_resistance_str"] = f"{tr.pipette_resistance * 1e-6:.2f} MOhm"
                if tr.seal_resistance > 0 and math.isfinite(tr.seal_resistance):
                    sig_ann["seal_resistance_str"] = f"{tr.seal_resistance * 1e-9:.2f} GOhm"
                if tr.c_slow > 0 and math.isfinite(tr.c_slow):
                    sig_ann["capacitance_slow"] = float(tr.c_slow)
                    sig_ann["whole_cell_capacitance_comp"] = float(tr.c_slow)
                if tr.g_series > 0 and math.isfinite(tr.g_series):
                    rs_ohm = 1.0 / tr.g_series
                    sig_ann["r_series_mohm"] = round(rs_ohm * 1e-6, 3)
                    sig_ann["whole_cell_series_resistance_comp"] = float(rs_ohm)
                    sig_ann["initial_access_resistance"] = f"{rs_ohm * 1e-6:.3f} MOhm"
                elif tr.rs_value > 0 and math.isfinite(tr.rs_value):
                    sig_ann["r_series_mohm"] = round(tr.rs_value * 1e-6, 3)
                    sig_ann["whole_cell_series_resistance_comp"] = float(tr.rs_value)
                    sig_ann["initial_access_resistance"] = f"{tr.rs_value * 1e-6:.3f} MOhm"
                if math.isfinite(selected.cc_i_hold) and abs(selected.cc_i_hold) > 0:
                    sig_ann["bias_current"] = float(selected.cc_i_hold)
                sig.annotate(**sig_ann)
                seg.analogsignals.append(sig)

            # Attach parametric .pgf DAC command trace when single-channel series has step/ramp stimuli
            if n_adc == 1 and stim_spec is not None and seg.analogsignals:
                primary_sig = seg.analogsignals[0]
                synth = _synthesize_pgf_sweep_command(
                    stim_spec,
                    sweep_idx=sw_i,
                    n_samples=int(primary_sig.shape[0]),
                    dt_s=_trace_dt_seconds(first_sw.traces[0]),
                )
                if synth is not None:
                    cmd_wave, cmd_unit_str = synth
                    cmd_pq = _resolve_heka_pq_unit(cmd_unit_str)
                    if cmd_pq == pq.dimensionless:
                        cmd_pq = pq.pA
                    cmd_sig = neo.AnalogSignal(
                        cmd_wave[:, None] * cmd_pq,
                        sampling_rate=primary_sig.sampling_rate,
                        t_start=sw_t_start_s * pq.s,
                        name=pgf_cmd_name,
                    )
                    cmd_sig.annotate(
                        channel_id=pgf_cmd_id,
                        channel_names=[pgf_cmd_name],
                        channel_ids=[pgf_cmd_id],
                        is_pgf_stimulus=True,
                    )
                    seg.analogsignals.append(cmd_sig)
                    added_pgf_command = True

            if seg.analogsignals:
                block.segments.append(seg)

    if added_pgf_command:
        header_channels.append({"id": pgf_cmd_id, "name": pgf_cmd_name})

    block.create_relationship()

    class _HekaFakeReader:
        header: Dict[str, Any] = {"signal_channels": header_channels}

    return block, _HekaFakeReader()


def write_heka_dat2_bundle(
    filepath: Path,
    series_specs: Sequence[Dict[str, Any]],
    temperature_c: float = 34.0,
) -> Path:
    """Write a minimal valid `DAT2` HEKA PatchMaster bundle for deterministic offline testing.

    Each dictionary in *series_specs* accepts:
      - ``label`` (`str`): series protocol label (e.g. ``"IV_Steps"``)
      - ``y_unit`` (`str`): ``"V"`` or ``"A"``
      - ``sampling_rate`` (`float`): sampling rate in Hz
      - ``sweeps`` (`Sequence[np.ndarray]`): 1-D arrays in SI units (`V` or `A`)
      - ``trace_label`` (`str`, optional): channel label (default ``"Vmon-1"`` or ``"Imon-1"``)
    """
    path = Path(filepath)
    dat_payload = bytearray()
    # Reserve 256-byte DAT2 BundleHeader at start of file; .dat starts at offset 256
    dat_start = 256

    trace_Layout: List[List[Tuple[int, int, float]]] = []
    for ser in series_specs:
        ser_layout: List[Tuple[int, int, float]] = []
        for sw in ser["sweeps"]:
            arr = np.asarray(sw, dtype=np.float64).ravel()
            peak = max(float(np.max(np.abs(arr))) if arr.size else 1e-3, 1e-12)
            scaler = peak / 30000.0
            q_i16 = np.clip(np.round(arr / scaler), -32767, 32767).astype("<i2")
            abs_offset = dat_start + len(dat_payload)
            dat_payload.extend(q_i16.tobytes())
            ser_layout.append((abs_offset, int(q_i16.size), scaler))
        trace_Layout.append(ser_layout)

    # Align .pul tree to 8-byte boundary
    while len(dat_payload) % 8 != 0:
        dat_payload.append(0)
    dat_len = len(dat_payload)
    pul_start = dat_start + dat_len

    # Build 5-level little-endian .pul tree ('eerT')
    lvl_sizes = (544, 128, 1120, 160, 296)
    pul = bytearray()
    pul.extend(b"eerT")
    pul.extend(struct.pack("<i", 5))
    for sz in lvl_sizes:
        pul.extend(struct.pack("<i", sz))

    # Root (544 bytes) + 1 Group
    root = bytearray(544)
    root[8:20] = b"v2x90.5-test"
    pul.extend(root)
    pul.extend(struct.pack("<i", 1))

    # Group 0 (128 bytes) + len(series_specs) Series
    grp = bytearray(128)
    grp[4:7] = b"E-1"
    pul.extend(grp)
    pul.extend(struct.pack("<i", len(series_specs)))

    for ser_i, ser in enumerate(series_specs):
        ser_rec = bytearray(1120)
        lbl_b = str(ser.get("label", f"Series_{ser_i + 1}")).encode("utf-8")[:31]
        ser_rec[4 : 4 + len(lbl_b)] = lbl_b
        sweeps = ser["sweeps"]
        struct.pack_into("<2i", ser_rec, 116, ser_i + 1, len(sweeps))
        pul.extend(ser_rec)
        pul.extend(struct.pack("<i", len(sweeps)))

        y_unit = str(ser.get("y_unit", "V")).encode("ascii")[:7]
        tr_lbl = str(ser.get("trace_label", "Vmon-1" if y_unit.startswith(b"V") else "Imon-1")).encode("utf-8")[:31]
        dt_s = 1.0 / float(ser.get("sampling_rate", 20000.0))

        for sw_i, (abs_off, n_pts, scaler) in enumerate(trace_Layout[ser_i]):
            sw_rec = bytearray(160)
            sw_lbl = f"Sweep_{sw_i + 1}".encode("ascii")
            sw_rec[4 : 4 + len(sw_lbl)] = sw_lbl
            struct.pack_into("<2i", sw_rec, 40, 1, sw_i + 1)
            struct.pack_into("<d", sw_rec, 96, float(temperature_c))
            pul.extend(sw_rec)
            pul.extend(struct.pack("<i", 1))

            tr_rec = bytearray(296)
            tr_rec[4 : 4 + len(tr_lbl)] = tr_lbl
            struct.pack_into("<3i", tr_rec, 36, 1, abs_off, n_pts)
            rec_mode = 4 if y_unit.startswith(b"V") else 3
            struct.pack_into("4B", tr_rec, 68, rec_mode, 0, 0, 0)  # fmt=0 -> int16
            struct.pack_into("<3d", tr_rec, 72, scaler, 0.0, 0.0)
            tr_rec[96 : 96 + len(y_unit)] = y_unit
            struct.pack_into("<2d", tr_rec, 104, dt_s, 0.0)
            tr_rec[120:121] = b"s"
            pul.extend(tr_rec)
            pul.extend(struct.pack("<i", 0))

    pul_len = len(pul)

    # Build 256-byte DAT2 BundleHeader
    hdr = bytearray(256)
    hdr[0:4] = b"DAT2"
    hdr[8:16] = b"v2x90.5,"
    struct.pack_into("<i", hdr, 48, 2)
    hdr[52] = 1  # IsLittleEndian = True
    struct.pack_into("<ii8s", hdr, 64, dat_start, dat_len, b".dat\x00\x00\x00\x00")
    struct.pack_into("<ii8s", hdr, 80, pul_start, pul_len, b".pul\x00\x00\x00\x00")

    path.write_bytes(bytes(hdr) + bytes(dat_payload) + bytes(pul))
    return path
