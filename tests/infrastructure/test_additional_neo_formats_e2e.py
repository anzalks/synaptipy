# -*- coding: utf-8 -*-
"""End-to-end Neo schema compliance and format verification tests (HEKA, Neo vendor datasets, tabular)."""

import hashlib
import json
import os
import struct
import uuid
from datetime import datetime, timezone
from pathlib import Path

import neo
import neo.io
import numpy as np
import pytest
import quantities as pq
from neo.test.tools import assert_neo_object_is_compliant

from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers.format_support import format_support
from synaptipy.infrastructure.file_readers.heka_reader import (
    is_heka_patchmaster_file,
    write_heka_dat2_bundle,
)
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXTERNAL_MANIFEST_PATH = REPO_ROOT / "paper" / "external_format_manifest.json"


def _load_external_manifest_entries():
    if os.environ.get("SYNAPTIPY_CHECK_PAPER") != "1" or not EXTERNAL_MANIFEST_PATH.is_file():
        return []
    try:
        data = json.loads(EXTERNAL_MANIFEST_PATH.read_text(encoding="utf-8"))
        cache_dir = REPO_ROOT / data["cache_directory"]
        out = []
        for entry in data.get("files", []):
            for proto in entry.get("protocols", [None]):
                out.append((cache_dir, entry, proto))
        return out
    except (OSError, ValueError, KeyError):
        return []


_EXTERNAL_ENTRIES = _load_external_manifest_entries()


def _synthetic_patch_trace(fs: float = 10000.0, duration_s: float = 0.2, offset_mv: float = -65.0) -> np.ndarray:
    """Create a deterministic current-clamp sweep with two clean action potentials and baseline."""
    n = int(round(fs * duration_s))
    t = np.arange(n, dtype=np.float64) / fs
    v = np.full(n, offset_mv, dtype=np.float64)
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
    """All 19 end-to-end tested extensions report 'validated' while untested Neo formats stay 'experimental'."""
    validated_exts = (
        "abf",
        "nwb",
        "dat",
        "pul",
        "wcp",
        "edr",
        "axgx",
        "axgd",
        "smr",
        "rhd",
        "rhs",
        "vhdr",
        "mat",
        "pkl",
        "pickle",
        "csv",
        "tsv",
        "asc",
        "txt",
    )
    for ext in validated_exts:
        info = format_support(ext)
        assert info.tier == "validated", f"Expected '{ext}' to be validated, got {info}"
    for unvalidated in ("plx", "ns5", "ibw", "edf"):
        info = format_support(unvalidated)
        assert info.tier == "experimental", f"Expected '{unvalidated}' to remain experimental, got {info}"


def test_heka_dat2_multiseries_offline_neo_compliance_and_nwb_roundtrip(tmp_path):
    """Verify native HEKA PatchMaster DAT2 multi-series protocol discovery, Neo compliance, and NWB 2.x export."""
    pytest.importorskip("pynwb")
    from pynwb import NWBHDF5IO, validate

    # Non-HEKA flat binary .dat file must NOT be misclassified as HEKA
    flat_dat = tmp_path / "flat_binary.dat"
    flat_dat.write_bytes(np.zeros(256, dtype="<i2").tobytes())
    assert is_heka_patchmaster_file(flat_dat) is False

    fs = 10000.0
    sw0_v = _synthetic_patch_trace(fs=fs, offset_mv=-65.0) * 1e-3  # mV -> V
    sw1_v = _synthetic_patch_trace(fs=fs, offset_mv=-63.0) * 1e-3
    vc_a = np.full(2000, -50e-12, dtype=np.float64)  # -50 pA in A

    heka_path = tmp_path / "cell_multiseries.dat"
    write_heka_dat2_bundle(
        heka_path,
        series_specs=[
            {"label": "CC_Firing", "y_unit": "V", "sampling_rate": fs, "sweeps": [sw0_v, sw1_v]},
            {"label": "VC_Spont", "y_unit": "A", "sampling_rate": fs, "sweeps": [vc_a]},
        ],
        temperature_c=34.0,
    )
    assert is_heka_patchmaster_file(heka_path) is True

    adapter = NeoAdapter()
    protocols = adapter.get_file_protocols(heka_path)
    assert protocols == ["CC_Firing", "VC_Spont"]

    rec_cc = adapter.read_recording(f"{heka_path}::CC_Firing")
    assert_neo_object_is_compliant(rec_cc.source_handle._block)
    assert rec_cc.recording_temperature == pytest.approx(34.0)
    ch_cc = next(iter(rec_cc.channels.values()))
    assert ch_cc.units == "mV"
    assert ch_cc.num_trials == 2

    rec_vc = adapter.read_recording(heka_path, protocol="VC_Spont")
    assert_neo_object_is_compliant(rec_vc.source_handle._block)
    ch_vc = next(iter(rec_vc.channels.values()))
    assert ch_vc.units == "pA"
    assert float(np.median(ch_vc.get_data(0))) == pytest.approx(-50.0, abs=0.1)

    df = BatchAnalysisEngine().run_batch(
        [rec_cc],
        [
            {
                "analysis": "rmp_analysis",
                "scope": "first_trial",
                "params": {"baseline_start": 0.0, "baseline_end": 0.03},
            },
            {"analysis": "spike_detection", "scope": "first_trial", "params": {"threshold": -20.0}},
        ],
    )
    assert int(df[df["analysis"] == "spike_detection"].iloc[0]["spike_count"]) == 2

    nwb_out = tmp_path / "heka_exported.nwb"
    NWBExporter().export(
        rec_cc,
        nwb_out,
        {
            "session_description": "HEKA DAT2 E2E test",
            "identifier": str(uuid.uuid4()),
            "session_start_time": datetime.now(timezone.utc),
            "subject_id": "heka_subj",
            "species": "Mus musculus",
            "device_name": "HEKA EPC-10",
            "device_description": "PatchMaster amplifier",
        },
        analysis_results=df.to_dict("records"),
    )
    with NWBHDF5IO(str(nwb_out), "r") as io:
        assert not validate(io=io)
        nwbfile = io.read()
        assert "34.0 degC" in (nwbfile.notes or "")
        assert nwbfile.units is not None and len(nwbfile.units["spike_times"][0]) == 2


_NWB_ROUNDTRIP_EXTS = {"dat", "wcp", "vhdr", "csv"}


def _assert_nwb_roundtrip(rec, records: list[dict], tmp_path: Path, ext: str) -> None:
    """Export *rec* and *records* to NWB 2.x and validate against the PyNWB schema."""
    pytest.importorskip("pynwb")
    from pynwb import NWBHDF5IO, validate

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
    NWBExporter().export(rec, nwb_out, session_meta, analysis_results=records)
    assert nwb_out.is_file()

    with NWBHDF5IO(str(nwb_out), "r") as io:
        val_errors = validate(io=io)
        assert not val_errors, f"NWB validation errors for .{ext}: {val_errors}"
        nwbfile = io.read()
        assert len(nwbfile.acquisition) >= 1
        assert nwbfile.units is not None and len(nwbfile.units) >= 1
        assert len(nwbfile.units["spike_times"][0]) == 2


def _write_format_fixture(ext: str, fpath: Path, sw0: np.ndarray, sw1: np.ndarray, fs: float) -> None:
    """Write a synthetic multi-sweep or single-sweep fixture in the target format *ext*."""
    if ext == "dat":
        write_heka_dat2_bundle(
            fpath,
            [{"label": "Step", "y_unit": "V", "sampling_rate": fs, "sweeps": [sw0 * 1e-3, sw1 * 1e-3]}],
            temperature_c=34.0,
        )
    elif ext == "wcp":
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


@pytest.mark.parametrize(
    "ext",
    ["dat", "wcp", "edr", "mat", "pkl", "pickle", "vhdr", "csv", "tsv", "asc", "txt"],
)
def test_additional_formats_e2e_neo_compliance_batch_csv_and_nwb_export(tmp_path, ext):
    """Verify full E2E pipeline (read -> Neo compliance -> BatchAnalysisEngine -> CSV + NWB 2.x) for each format."""
    fs = 10000.0
    sw0 = _synthetic_patch_trace(fs=fs, offset_mv=-65.0)
    sw1 = _synthetic_patch_trace(fs=fs, offset_mv=-63.0)
    fpath = tmp_path / f"fixture_rec.{ext}"
    _write_format_fixture(ext, fpath, sw0, sw1, fs)

    if ext in ("pkl", "pickle"):
        from synaptipy.shared.error_handling import UnsupportedFormatError

        with pytest.raises(UnsupportedFormatError, match="PickleIO"):
            NeoAdapter().read_recording(fpath)
        adapter = NeoAdapter(allow_unsafe_pickle=True)
    else:
        adapter = NeoAdapter()
    rec = adapter.read_recording(fpath)
    assert rec.source_handle is not None and rec.source_handle._block is not None
    assert_neo_object_is_compliant(rec.source_handle._block)

    assert len(rec.channels) >= 1
    first_ch = next(iter(rec.channels.values()))
    assert first_ch.units == "mV"
    assert first_ch.sampling_rate == pytest.approx(fs, rel=1e-3)
    loaded_tr0 = first_ch.get_data(0)
    assert loaded_tr0 is not None and len(loaded_tr0) >= len(sw0)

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

    csv_out = tmp_path / f"results_{ext}.csv"
    records = df.to_dict(orient="records")
    assert CSVExporter().export_analysis_results(records, csv_out) is True
    assert csv_out.is_file() and csv_out.stat().st_size > 0

    if ext in _NWB_ROUNDTRIP_EXTS:
        _assert_nwb_roundtrip(rec, records, tmp_path, ext)


@pytest.mark.parametrize(
    "cache_dir,entry,proto",
    _EXTERNAL_ENTRIES,
    ids=[f"{e['id']}__{p or 'default'}" for _, e, p in _EXTERNAL_ENTRIES],
)
def test_cached_public_vendor_datasets_neo_compliance_and_nwb_export(tmp_path, cache_dir, entry, proto):
    """Verify SHA-256-pinned public hardware recordings (ephy_testing_data, miniML, PatchView) when cached locally."""
    pytest.importorskip("pynwb")
    from pynwb import NWBHDF5IO, validate

    fpath = cache_dir / entry["filename"]
    if not fpath.is_file():
        pytest.skip(f"External format cache not populated ({fpath.name}); run paper/scripts/verify_external_formats.py")

    assert hashlib.sha256(fpath.read_bytes()).hexdigest() == entry["sha256"]
    adapter = NeoAdapter()
    whitelist = None
    if entry.get("max_channels") is not None:
        probe = adapter.read_recording(fpath, protocol=proto)
        whitelist = list(probe.channels.keys())[: int(entry["max_channels"])]

    rec = adapter.read_recording(fpath, protocol=proto, channel_whitelist=whitelist)
    assert_neo_object_is_compliant(rec.source_handle._block)

    ch0 = next(iter(rec.channels.values()))
    assert ch0.num_trials >= 1
    pipeline = [
        {"analysis": "rmp_analysis", "scope": "first_trial", "params": {"baseline_start": 0.0, "baseline_end": 0.02}}
    ]
    df = BatchAnalysisEngine(max_workers=1).run_batch([rec], pipeline)
    assert not df.empty

    nwb_out = tmp_path / f"{entry['id']}.nwb"
    NWBExporter().export(
        rec,
        nwb_out,
        {
            "session_description": entry["format"],
            "identifier": str(uuid.uuid4()),
            "session_start_time": datetime.now(timezone.utc),
            "subject_id": entry["id"],
            "species": "Mus musculus",
            "device_name": "Amplifier",
            "device_description": entry["format"],
        },
        analysis_results=df.to_dict("records"),
    )
    with NWBHDF5IO(str(nwb_out), "r") as io:
        assert not validate(io=io)
