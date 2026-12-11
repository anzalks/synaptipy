# -*- coding: utf-8 -*-
"""End-to-end verification fixtures for additional Neo and tabular acquisition formats."""

import struct
import uuid
from datetime import datetime, timezone
from pathlib import Path

import neo
import neo.io
import numpy as np
import pytest
import quantities as pq

from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers.format_support import format_support
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter


def _synthetic_patch_trace(fs: float = 10000.0, duration_s: float = 0.2, offset_mv: float = -65.0) -> np.ndarray:
    """Create a deterministic current-clamp sweep with a clean action potential and baseline."""
    n = int(round(fs * duration_s))
    t = np.arange(n, dtype=np.float64) / fs
    v = np.full(n, offset_mv, dtype=np.float64)
    # Inject two deterministic action potentials at 0.05 s and 0.12 s
    for t_pk in (0.05, 0.12):
        dt_ms = (t - t_pk) * 1000.0
        up = np.exp(-0.5 * (dt_ms / 0.35) ** 2) * 85.0
        ahp = -6.0 * np.exp(-np.maximum(0.0, dt_ms) / 8.0) * (dt_ms > 0.4)
        v += up + ahp
    return v


def _write_winwcp_fixture(path: Path, sweeps: list[np.ndarray], fs: float = 10000.0) -> Path:
    """Write a valid multi-sweep Strathclyde WinWCP (.wcp) binary file."""
    sectorsize = 512
    nc = 1
    n_samples = len(sweeps[0])
    # Choose nbd sectors so n_samples * 2 bytes fits cleanly
    nbd = max(1, int(np.ceil((n_samples * nc * 2) / sectorsize)))
    np_header = (sectorsize * nbd) // 2 // nc
    nr = len(sweeps)
    dt_s = 1.0 / fs
    ad_range = 100.0
    adcmax = 32767

    header_lines = [
        "VER=9",
        f"NC={nc}",
        f"NR={nr}",
        "NBH=2",
        "NBA=2",
        f"NBD={nbd}",
        f"ADCMAX={adcmax}",
        f"NP={np_header}",
        "NZ=0",
        f"DT={dt_s}",
        f"AD={ad_range}",
        "YN0=Vm",
        "YO0=0",
        "YU0=mV",
        "YG0=1.0",
    ]
    header_bytes = ("\r\n".join(header_lines) + "\r\n").encode("ascii")[:1024].ljust(1024, b"\x00")
    analysis_block = struct.pack(
        "<8s4sfff8f",
        b"ACCEPTED",
        b"TEST",
        1.0,
        0.0,
        float(dt_s),
        *([float(ad_range)] * 8),
    ).ljust(1024, b"\x00")

    scale = adcmax / ad_range
    with open(path, "wb") as fh:
        fh.write(header_bytes)
        for sw in sweeps:
            padded = np.pad(sw, (0, max(0, np_header - len(sw))), mode="edge")[:np_header]
            i16 = np.clip(np.round(padded * scale), -adcmax, adcmax).astype("<i2")
            fh.write(analysis_block)
            fh.write(i16.tobytes().ljust(sectorsize * nbd, b"\x00"))
    return path


def _write_winedr_fixture(path: Path, trace: np.ndarray, fs: float = 10000.0) -> Path:
    """Write a valid Strathclyde WinEDR (.edr) continuous binary file."""
    ad_range = 100.0
    adcmax = 32767
    dt_s = 1.0 / fs
    hdr_lines = [
        "VER=9",
        "NC=1",
        f"NP={len(trace)}",
        "NBH=2048",
        f"AD={ad_range}",
        f"ADCMAX={adcmax}",
        f"DT={dt_s}",
        "YN0=Vm",
        "YU0=mV",
        "YG0=1.0",
        "YAG0=1.0",
        "YZ0=0",
        "YO0=0",
        "YCF0=1.0",
    ]
    hdr_bytes = ("\r\n".join(hdr_lines) + "\r\n").encode("ascii")[:2048].ljust(2048, b"\x00")
    i16 = np.clip(np.round(trace * (adcmax / ad_range)), -adcmax, adcmax).astype("<i2")
    path.write_bytes(hdr_bytes + i16.tobytes())
    return path


def _write_brainvision_fixture(vhdr_path: Path, trace_mv: np.ndarray, fs: float = 10000.0) -> Path:
    """Write a valid BrainVision (.vhdr + .vmrk + .eeg) recording in uV (rescaled to mV by NeoAdapter)."""
    stem = vhdr_path.stem
    eeg_path = vhdr_path.with_suffix(".eeg")
    vmrk_path = vhdr_path.with_suffix(".vmrk")
    # Store in uV (1 mV = 1000 uV) to verify NeoAdapter unit rescaling uV -> mV
    samples_uv = (trace_mv * 1000.0).astype("<f4")
    eeg_path.write_bytes(samples_uv.tobytes())
    sampling_interval_us = 1e6 / fs
    vmrk_path.write_text(
        "Brain Vision Data Exchange Marker File, Version 1.0\n"
        f"[Common Infos]\nDataFile={eeg_path.name}\n"
        "[Marker Infos]\nMk1=New Segment,,1,1,0,20260101120000000000\n",
        encoding="utf-8",
    )
    vhdr_path.write_text(
        "Brain Vision Data Exchange Header File Version 1.0\n"
        f"[Common Infos]\nDataFile={eeg_path.name}\nMarkerFile={vmrk_path.name}\nDataFormat=BINARY\n"
        f"DataOrientation=MULTIPLEXED\nNumberOfChannels=1\nSamplingInterval={sampling_interval_us:.2f}\n"
        "[Binary Infos]\nBinaryFormat=IEEE_FLOAT_32\n"
        f"[Channel Infos]\nCh1={stem}_Vm,,1,uV\n",
        encoding="utf-8",
    )
    return vhdr_path


def _write_neo_block_fixture(path: Path, io_cls: type, sweeps: list[np.ndarray], fs: float = 10000.0) -> Path:
    """Write a multi-sweep Neo Block using a writable Neo IO class (NeoMatlabIO, PickleIO)."""
    blk = neo.Block(name=path.stem)
    for idx, sw in enumerate(sweeps):
        seg = neo.Segment(name=f"sweep_{idx}", index=idx)
        sig = neo.AnalogSignal(
            sw[:, None] * pq.mV,
            sampling_rate=fs * pq.Hz,
            t_start=0.0 * pq.s,
            name="Vm",
        )
        seg.analogsignals.append(sig)
        blk.segments.append(seg)
    writer = io_cls(filename=str(path))
    writer.write_block(blk)
    if hasattr(writer, "close"):
        writer.close()
    return path


def _write_tabular_fixture(path: Path, sweeps: list[np.ndarray], fs: float, sep: str) -> Path:
    """Write a multi-sweep or single-sweep tabular (.csv, .tsv, .asc, .txt) electrophysiology fixture."""
    col_lbl = "Vm_mV" if sep == " " else "Vm (mV)"
    lines = ["# units=mV", sep.join(["sweep", "time_s", col_lbl])]
    for sw_i, sw in enumerate(sweeps):
        for k, val in enumerate(sw):
            lines.append(sep.join([str(sw_i), f"{k / fs:.6f}", f"{val:.5f}"]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_format_support_tiers_reflect_e2e_validated_formats():
    """All 12 end-to-end tested extensions report 'validated' while untested Neo formats stay 'experimental'."""
    for ext in ("abf", "nwb", "wcp", "edr", "mat", "pkl", "pickle", "vhdr", "csv", "tsv", "asc", "txt"):
        info = format_support(ext)
        assert info.tier == "validated", f"Expected '{ext}' to be validated, got {info}"
    for unvalidated in ("smr", "plx", "ns5", "ibw", "edf"):
        info = format_support(unvalidated)
        assert info.tier == "experimental", f"Expected '{unvalidated}' to remain experimental, got {info}"


@pytest.mark.parametrize(
    "ext",
    ["wcp", "edr", "mat", "pkl", "pickle", "vhdr", "csv", "tsv", "asc", "txt"],
)
def test_additional_formats_e2e_read_batch_csv_and_nwb_export(tmp_path, ext):
    """Verify full E2E pipeline (read -> BatchAnalysisEngine -> CSV + NWB 2.x validate) for each format."""
    pytest.importorskip("pynwb")
    from pynwb import NWBHDF5IO, validate

    fs = 10000.0
    sw0 = _synthetic_patch_trace(fs=fs, offset_mv=-65.0)
    sw1 = _synthetic_patch_trace(fs=fs, offset_mv=-63.0)
    fpath = tmp_path / f"fixture_rec.{ext}"

    if ext == "wcp":
        _write_winwcp_fixture(fpath, [sw0, sw1], fs=fs)
    elif ext == "edr":
        _write_winedr_fixture(fpath, sw0, fs=fs)
    elif ext == "mat":
        _write_neo_block_fixture(fpath, neo.io.NeoMatlabIO, [sw0, sw1], fs=fs)
    elif ext in ("pkl", "pickle"):
        _write_neo_block_fixture(fpath, neo.io.PickleIO, [sw0, sw1], fs=fs)
    elif ext == "vhdr":
        _write_brainvision_fixture(fpath, sw0, fs=fs)
    elif ext == "csv":
        _write_tabular_fixture(fpath, [sw0, sw1], fs=fs, sep=",")
    elif ext == "tsv":
        _write_tabular_fixture(fpath, [sw0, sw1], fs=fs, sep="\t")
    elif ext in ("asc", "txt"):
        _write_tabular_fixture(fpath, [sw0], fs=fs, sep=" ")

    adapter = NeoAdapter()
    rec = adapter.read_recording(fpath)
    assert len(rec.channels) >= 1
    first_ch = next(iter(rec.channels.values()))
    assert first_ch.units == "mV"
    assert first_ch.sampling_rate == pytest.approx(fs, rel=1e-3)
    loaded_tr0 = first_ch.get_data(0)
    assert loaded_tr0 is not None and len(loaded_tr0) >= len(sw0)

    # Run BatchAnalysisEngine with preprocessing + RMP + Spike Detection
    engine = BatchAnalysisEngine()
    pipeline = [
        {"analysis": "lowpass_filter", "scope": "all_trials", "params": {"cutoff": 3000.0}},
        {"analysis": "rmp_analysis", "scope": "first_trial", "params": {"baseline_start": 0.0, "baseline_end": 0.03}},
        {"analysis": "spike_detection", "scope": "first_trial", "params": {"threshold": -20.0}},
    ]
    df = engine.run_batch([rec], pipeline)
    assert not df.empty
    rmp_rows = df[df["analysis"] == "rmp_analysis"]
    spk_rows = df[df["analysis"] == "spike_detection"]
    assert len(rmp_rows) == 1
    assert float(rmp_rows.iloc[0]["rmp_mv"]) == pytest.approx(-65.0, abs=1.5)
    assert len(spk_rows) == 1
    assert int(spk_rows.iloc[0]["spike_count"]) == 2

    # Export to CSV
    csv_out = tmp_path / f"results_{ext}.csv"
    records = df.to_dict(orient="records")
    assert CSVExporter().export_analysis_results(records, csv_out) is True
    assert csv_out.is_file() and csv_out.stat().st_size > 0

    # Export to NWB 2.x (including top-level Units table!) and run pynwb.validate
    nwb_out = tmp_path / f"exported_{ext}.nwb"
    session_meta = {
        "session_description": f"E2E validation for .{ext}",
        "identifier": str(uuid.uuid4()),
        "session_start_time": datetime.now(timezone.utc),
        "subject_id": f"subj_{ext}",
        "species": "Mus musculus",
        "device_name": "MultiClamp 700B",
        "device_description": "Patch-clamp amplifier",
    }
    NWBExporter().export(rec, nwb_out, session_meta, analysis_results=df.to_dict(orient="records"))
    assert nwb_out.is_file()

    with NWBHDF5IO(str(nwb_out), "r") as io:
        val_errors = validate(io=io)
        assert not val_errors, f"NWB validation errors for .{ext}: {val_errors}"
        nwbfile = io.read()
        assert len(nwbfile.acquisition) >= 1
        assert nwbfile.units is not None and len(nwbfile.units) >= 1
        assert len(nwbfile.units["spike_times"][0]) == 2
        assert nwbfile.icephys_repetitions is not None and len(nwbfile.icephys_repetitions) >= 1
