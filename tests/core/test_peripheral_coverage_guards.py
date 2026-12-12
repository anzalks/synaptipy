# -*- coding: utf-8 -*-
"""
High-coverage guard tests for sandbox/worker validation, HEKA DAT1/.pgf stimulus
synthesis, NWB ProtocolMap stimulus reconstruction, Allen NWBv1 rescue, and
parallel/cross-file batch execution.
"""

from __future__ import annotations

import io
import struct
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np
import pytest

from synaptipy.application.plugin_drafts import sandbox, worker
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.protocols import ProtocolAssignment, ProtocolSource
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers.heka_reader import (
    HekaTraceMeta,
    _read_trace_samples,
    heka_to_neo_block,
    list_heka_protocols,
    write_heka_dat2_bundle,
)
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter


def test_plugin_draft_sandbox_and_worker_validation_guards(tmp_path, monkeypatch):
    # 1. sandbox._resolve_package_root frozen branch, _image_tag, _docker_executable, _check_local_docker
    fake_mei = tmp_path / "meipass"
    (fake_mei / "synaptipy" / "templates" / "mcp").mkdir(parents=True)
    (fake_mei / "synaptipy" / "templates" / "mcp" / "Dockerfile").write_text("FROM python:3.13\n", encoding="utf-8")
    monkeypatch.setattr(sandbox.sys, "frozen", True, raising=False)
    monkeypatch.setattr(sandbox.sys, "_MEIPASS", str(fake_mei), raising=False)
    assert sandbox._resolve_package_root() == fake_mei / "synaptipy"
    monkeypatch.delattr(sandbox.sys, "frozen", raising=False)
    monkeypatch.delattr(sandbox.sys, "_MEIPASS", raising=False)

    tag = sandbox._image_tag()
    assert tag.startswith("synaptipy-validator:")

    with patch("synaptipy.application.plugin_drafts.sandbox.shutil.which", return_value="/usr/bin/docker"):
        assert sandbox._docker_executable() == "/usr/bin/docker"

    fake_bin = tmp_path / "docker_bin"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    with (
        patch("synaptipy.application.plugin_drafts.sandbox.shutil.which", return_value=None),
        patch.object(sandbox.Path, "home", return_value=tmp_path),
    ):
        (tmp_path / ".docker" / "bin").mkdir(parents=True)
        cand = tmp_path / ".docker" / "bin" / "docker"
        cand.write_text("#!/bin/sh\n", encoding="utf-8")
        cand.chmod(0o755)
        assert sandbox._docker_executable() == str(cand)
        cand.unlink()

    with (
        patch("synaptipy.application.plugin_drafts.sandbox.shutil.which", return_value=None),
        patch("synaptipy.application.plugin_drafts.sandbox.os.access", return_value=False),
    ):
        with pytest.raises(FileNotFoundError):
            sandbox._docker_executable()

    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    sandbox._check_local_docker("/usr/bin/docker")
    monkeypatch.setenv("DOCKER_HOST", "tcp://192.168.1.10:2375")
    with pytest.raises(ValueError, match="local Docker context"):
        sandbox._check_local_docker("/usr/bin/docker")

    monkeypatch.delenv("DOCKER_HOST", raising=False)
    with patch("subprocess.check_output", return_value="unix:///var/run/docker.sock\n"):
        sandbox._check_local_docker("/usr/bin/docker")

    # 2. prepare_validator and run_worker mocked subprocess execution & error paths
    with (
        patch("synaptipy.application.plugin_drafts.sandbox._docker_executable", return_value="/usr/bin/docker"),
        patch("synaptipy.application.plugin_drafts.sandbox._check_local_docker"),
        patch("synaptipy.application.plugin_drafts.sandbox._build_sources", return_value=[Path(sandbox.__file__)]),
        patch("subprocess.run") as mock_run,
    ):
        sandbox.prepare_validator()
        assert mock_run.called

    class _FakeProc:
        def __init__(self, out_bytes: bytes, rc: int = 0):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(out_bytes)
            self._rc = rc

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def wait(self):
            return self._rc

        def poll(self):
            return self._rc

        def kill(self):
            self._rc = -9

    with (
        patch("synaptipy.application.plugin_drafts.sandbox._docker_executable", return_value="/usr/bin/docker"),
        patch("synaptipy.application.plugin_drafts.sandbox._check_local_docker"),
        patch("subprocess.Popen", return_value=_FakeProc(b'{"passed": true, "checks": []}\n', 0)),
    ):
        rep = sandbox.run_worker({"name": "demo_plug"})
        assert rep["passed"] is True

    for bad_proc, match_str in (
        (_FakeProc(b"x" * (1024 * 1024 + 5), 0), "exceeded 1 MiB"),
        (_FakeProc(b"timeout", -9), "exceeded its time limit"),
        (_FakeProc(b"boom", 1), "Validator failed"),
        (_FakeProc(b"   ", 0), "no report"),
        (_FakeProc(b'{"passed": "yes"}\n', 0), "invalid report"),
    ):
        with (
            patch("synaptipy.application.plugin_drafts.sandbox._docker_executable", return_value="/usr/bin/docker"),
            patch("synaptipy.application.plugin_drafts.sandbox._check_local_docker"),
            patch("subprocess.Popen", return_value=bad_proc),
            patch("subprocess.run"),
        ):
            with pytest.raises(ValueError, match=match_str):
                sandbox.run_worker({"name": "demo_plug"})

    with patch("synaptipy.application.plugin_drafts.sandbox._docker_executable", side_effect=FileNotFoundError):
        with pytest.raises(ValueError, match="Install and start Docker"):
            sandbox.run_worker({"name": "demo_plug"})

    with (
        patch("synaptipy.application.plugin_drafts.sandbox._docker_executable", return_value="/usr/bin/docker"),
        patch(
            "synaptipy.application.plugin_drafts.sandbox._check_local_docker",
            side_effect=subprocess.SubprocessError("down"),
        ),
    ):
        with pytest.raises(ValueError, match="Could not run"):
            sandbox.run_worker({"name": "demo_plug"})

    # 3. worker._check_controls, _check_plots, _check_metadata, _plain, _matches
    with pytest.raises(ValueError):
        worker._check_controls({"ui_params": "not_a_list"})
    with pytest.raises(ValueError):
        worker._check_controls({"ui_params": ["not_a_dict"]})
    with pytest.raises(ValueError):
        worker._check_controls({"ui_params": [{"name": "bad-name", "type": "float"}]})
    with pytest.raises(ValueError):
        worker._check_controls({"ui_params": [{"name": "x", "type": "float", "min": 10, "max": 20, "default": 99}]})
    with pytest.raises(ValueError):
        worker._check_controls({"ui_params": [{"name": "c", "type": "choice", "choices": [""]}]})
    with pytest.raises(ValueError):
        worker._check_plots([{"type": "unknown_plot"}], set())
    with pytest.raises(ValueError):
        worker._check_plots([{"type": "interactive_region", "data": ["missing_a", "missing_b"]}], set())

    plain_out = worker._plain([np.array([1.0, 2.0]), np.float64(3.0), float("nan"), object()])
    assert plain_out[0] == [1.0, 2.0] and plain_out[1] == 3.0 and plain_out[2] is None
    assert worker._matches([1.0, 2.0], [1.0, 2.00001], atol=1e-3)
    assert worker._matches("ok", "ok", atol=1e-3)


def _build_minimal_pgf_tree(entry_name: str, sample_interval: float, holding_v: float) -> bytes:
    """Construct a valid 4-level little-endian HEKA `.pgf` stimulus tree (holding + step + ramp)."""
    lvl_sizes = (32, 248, 260, 80)
    buf = bytearray()
    buf.extend(b"eerT")
    buf.extend(struct.pack("<i", 4))
    for sz in lvl_sizes:
        buf.extend(struct.pack("<i", sz))
    buf.extend(bytearray(32))
    buf.extend(struct.pack("<i", 1))  # 1 StimSeries

    st_rec = bytearray(248)
    eb = entry_name.encode("ascii")[:31]
    st_rec[4 : 4 + len(eb)] = eb
    struct.pack_into("<d", st_rec, 112, sample_interval)
    buf.extend(st_rec)
    buf.extend(struct.pack("<i", 1))  # 1 Channel

    ch_rec = bytearray(260)
    ch_rec[40:41] = b"V"
    struct.pack_into("<d", ch_rec, 48, holding_v)
    struct.pack_into("<h", ch_rec, 76, 1)  # absolute voltage
    buf.extend(ch_rec)
    buf.extend(struct.pack("<i", 3))  # 3 segments: baseline, step (+10 mV/sweep), ramp

    segs = [
        (0, 0.0, 1.0, 0.0, 0.010),  # 10 ms holding
        (0, -0.060, 1.0, 0.010, 0.030),  # 30 ms step (-60 mV + 10 mV * sweep)
        (1, -0.080, 1.0, 0.0, 0.010),  # 10 ms linear ramp back to -80 mV
    ]
    for seg_cls, volt, dv_fac, dv_inc, dur_s in segs:
        sg_rec = bytearray(80)
        struct.pack_into("4B", sg_rec, 4, seg_cls, 0, 0, 0)
        struct.pack_into("<d", sg_rec, 8, volt)
        struct.pack_into("<3d", sg_rec, 20, dv_fac, dv_inc, dur_s)
        buf.extend(sg_rec)
        buf.extend(struct.pack("<i", 0))
    return bytes(buf)


def test_heka_pgf_dat1_multiseries_and_interleaved_reader(tmp_path):
    fs = 10_000.0
    n_pts = int(0.050 * fs)  # 500 samples == 10 ms + 30 ms + 10 ms
    sw0 = np.full(n_pts, -100e-12)
    sw1 = np.full(n_pts, -250e-12)

    # 1. Multi-series DAT2 with duplicate base labels -> disambiguated (S1)/(S2) + embedded .pgf
    dat2_p = tmp_path / "multi_vc.dat"
    write_heka_dat2_bundle(
        dat2_p,
        [
            {"label": "VC_Step", "y_unit": "A", "sampling_rate": fs, "sweeps": [sw0, sw1]},
            {"label": "VC_Step", "y_unit": "A", "sampling_rate": fs, "sweeps": [sw0]},
        ],
    )
    raw_dat2 = bytearray(dat2_p.read_bytes())
    pgf_bytes = _build_minimal_pgf_tree("VC_Step", 1.0 / fs, -0.080)
    pgf_start = len(raw_dat2)
    raw_dat2.extend(pgf_bytes)
    struct.pack_into("<i", raw_dat2, 48, 3)  # 3 bundle items (.dat, .pul, .pgf)
    struct.pack_into("<ii8s", raw_dat2, 96, pgf_start, len(pgf_bytes), b".pgf\x00\x00\x00\x00")
    dat2_p.write_bytes(bytes(raw_dat2))

    protos = list_heka_protocols(dat2_p)
    assert len(protos) == 2 and "(S1)" in protos[0] and "(S2)" in protos[1]
    rec_vc = NeoAdapter().read_recording(f"{dat2_p}::{protos[0]}")
    ch0 = rec_vc.channels["0"]
    assert ch0.units == "pA" and ch0.num_trials == 2
    assert len(ch0.current_data_trials) == 2 and ch0.current_units == "mV"

    # 2. Unbundled DAT1 (.dat + .pul + .pgf)
    pul_start, pul_len = struct.unpack_from("<2i", raw_dat2, 80)
    pul_bytes = bytes(raw_dat2[pul_start : pul_start + pul_len])
    unb_dat = tmp_path / "unbundled.dat"
    unb_pul = tmp_path / "unbundled.pul"
    unb_pgf = tmp_path / "unbundled.pgf"
    dat1_copy = bytearray(raw_dat2[:pul_start])
    dat1_copy[0:4] = b"DAT1"
    unb_dat.write_bytes(bytes(dat1_copy))
    unb_pul.write_bytes(pul_bytes)
    unb_pgf.write_bytes(pgf_bytes)
    blk_unb, _ = heka_to_neo_block(unb_dat, protocol=protos[0])
    assert len(blk_unb.segments) == 2
    blk_from_pul, _ = heka_to_neo_block(unb_pul, protocol=protos[1])
    assert len(blk_from_pul.segments) == 1

    # 3. Interleaved binary trace sample reader
    inter_buf = io.BytesIO(struct.pack("<8h", 10, 20, 999, 999, 30, 40, 999, 999))
    t_meta = HekaTraceMeta(
        label="Imon",
        trace_count=1,
        data_offset=0,
        data_points=4,
        recording_mode=3,
        data_format=0,
        data_scaler=2.0,
        time_offset=0.0,
        zero_data=1.0,
        y_unit="A",
        x_interval=1e-4,
        x_start=0.0,
        x_unit="s",
        interleave_size=4,
        interleave_skip=8,
    )
    samples = _read_trace_samples(inter_buf, t_meta, "<")
    assert np.allclose(samples, np.array([21.0, 41.0, 61.0, 81.0]))


def test_nwb_protocol_map_stimulus_synthesis_and_allen_nwbv1_rescue(tmp_path):
    # 1. NWBExporter ProtocolMap stimulus synthesis across step, ramp, paired_pulse, stimulus_train, single_stim
    fs = 2000.0
    n_pts = 400
    rec = Recording(source_file=tmp_path / "pm_synth.abf")
    rec.sampling_rate = fs
    ch = Channel("0", "Im", "pA", fs, [np.zeros(n_pts) for _ in range(5)])
    rec.channels = {"0": ch}

    rec.protocol_map.add(
        ProtocolAssignment(
            "voltage_step",
            (0,),
            start_time=0.02,
            end_time=0.12,
            source=ProtocolSource.MANUAL,
            parameters={"holding_mv": -80.0, "trial_amplitudes": {0: 40.0}},
            verified=True,
        )
    )
    rec.protocol_map.add(
        ProtocolAssignment(
            "ramp",
            (1,),
            start_time=0.02,
            end_time=0.15,
            source=ProtocolSource.MANUAL,
            parameters={"holding_mv": -90.0, "ramp_start_level": -90.0, "ramp_end_level": 50.0},
            verified=True,
        )
    )
    rec.protocol_map.add(
        ProtocolAssignment(
            "paired_pulse",
            (2,),
            start_time=0.03,
            end_time=0.16,
            source=ProtocolSource.MANUAL,
            parameters={"isi_ms": 40.0, "pulse_amplitude": 20.0, "pulse_duration_ms": 2.0},
            verified=True,
        )
    )
    rec.protocol_map.add(
        ProtocolAssignment(
            "stimulus_train",
            (3,),
            start_time=0.02,
            end_time=0.18,
            source=ProtocolSource.MANUAL,
            parameters={"stim_frequency_hz": 25.0, "n_pulses": 3, "pulse_amplitude": 15.0},
            verified=True,
        )
    )
    rec.protocol_map.add(
        ProtocolAssignment(
            "optogenetic",
            (4,),
            start_time=0.04,
            end_time=0.06,
            source=ProtocolSource.MANUAL,
            parameters={"pulse_amplitude": 5.0},
            verified=True,
        )
    )

    out_nwb = tmp_path / "pm_exported.nwb"
    NWBExporter().export(
        rec,
        out_nwb,
        {
            "session_description": "ProtocolMap stimulus synthesis test",
            "identifier": str(uuid.uuid4()),
            "session_start_time": datetime.now(timezone.utc),
            "subject_id": "subj_pm",
            "species": "Mus musculus",
            "device_name": "Amp",
            "device_description": "Patch clamp",
        },
    )
    with h5py.File(str(out_nwb), "r") as h5f:
        stim_keys = list(h5f["stimulus/presentation"].keys())
        assert len(stim_keys) == 5

    # 2. Allen SDK NWBv1 HDF5 rescue + get_file_protocols + tabular .tsv / dt_ms
    nwb1 = tmp_path / "allen_v1.nwb"
    with h5py.File(str(nwb1), "w") as f:
        for sw_i, proto_lbl in ((1, "Long Square"), (2, "Short Square")):
            ds_v = f.create_dataset(f"acquisition/timeseries/Sweep_{sw_i}/data", data=np.full(400, -0.065))
            ds_v.attrs["unit"] = "V"
            st_v = f.create_dataset(f"acquisition/timeseries/Sweep_{sw_i}/starting_time", data=0.0)
            st_v.attrs["rate"] = 10_000.0
            ds_i = f.create_dataset(f"stimulus/presentation/Sweep_{sw_i}/data", data=np.zeros(400))
            ds_i.attrs["unit"] = "A"
            st_i = f.create_dataset(f"stimulus/presentation/Sweep_{sw_i}/starting_time", data=0.0)
            st_i.attrs["rate"] = 10_000.0
            f.create_dataset(
                f"epochs/Experiment_{sw_i}/description", data=f"Stimulus was {proto_lbl}, 100 pa".encode("utf-8")
            )

    adapter = NeoAdapter()
    assert adapter.get_file_protocols(nwb1) == ["Long Square", "Short Square"]
    blk_v1, _ = adapter._allen_nwb_rescue(nwb1, protocol="Long Square")
    assert len(blk_v1.segments) == 1 and len(blk_v1.segments[0].analogsignals) == 2

    tsv_p = tmp_path / "trace_dt.tsv"
    tsv_p.write_text("# dt_ms=0.5\n# units=mV\n-65.0\n-64.5\n-64.0\n-65.0\n", encoding="utf-8")
    rec_tsv = adapter.read_recording(tsv_p)
    assert rec_tsv.sampling_rate == 2000.0 and rec_tsv.channels["0"].units == "mV"


def test_batch_engine_sweep_parallel_and_cross_file_compatible_averaging(tmp_path):
    fs = 10_000.0
    t = np.arange(2000) / fs
    sweeps = []
    for k in range(6):
        v = np.full_like(t, -65.0 - 0.5 * k)
        sweeps.append(v)

    rec1 = Recording(source_file=tmp_path / "cell1.abf")
    rec1.sampling_rate = fs
    ch1 = Channel("0", "Vm", "mV", fs, sweeps)
    ch1.metadata["trial_rs_mohm"] = [10.0, 10.5, 11.0, 15.0, 16.0, 18.0]
    rec1.channels = {"0": ch1}
    rec1.protocol_map.add(
        ProtocolAssignment("current_step", tuple(range(6)), source=ProtocolSource.RECORDED, verified=True)
    )

    rec2 = Recording(source_file=tmp_path / "cell2.abf")
    rec2.sampling_rate = fs
    rec2.channels = {"0": Channel("0", "Vm", "mV", fs, [s + 1.0 for s in sweeps])}
    rec2.protocol_map.add(
        ProtocolAssignment("current_step", tuple(range(6)), source=ProtocolSource.RECORDED, verified=True)
    )

    engine = BatchAnalysisEngine(max_workers=2, parallelize_sweeps=True, max_ram_allocation_gb=2.0, random_seed=42)
    df_par = engine.run_batch(
        [rec1],
        [{"analysis": "rmp_analysis", "scope": "all_trials", "params": {"baseline_start": 0.0, "baseline_end": 0.1}}],
        rs_tolerance=0.20,
    )
    assert len(df_par) == 6
    assert list(df_par["trial_index"]) == [0, 1, 2, 3, 4, 5]

    df_xavg = engine.run_batch(
        [rec1, rec2],
        [{"analysis": "rmp_analysis", "scope": "average", "params": {"baseline_start": 0.0, "baseline_end": 0.1}}],
        cross_file_average=True,
    )
    assert len(df_xavg) >= 1 and np.isfinite(df_xavg.iloc[0]["rmp_mv"])


def test_cursor_manager_processing_pipeline_and_draft_dialog_behaviors(tmp_path, qtbot):
    import pyqtgraph as pg
    from PySide6 import QtWidgets

    from synaptipy.application.gui.dialogs.plugin_draft_dialog import PluginDraftDialog
    from synaptipy.core.artifact_subtraction import (
        interpolate_to_spline,
        sym4_dwt,
        sym4_idwt,
    )
    from synaptipy.core.processing_pipeline import SignalProcessingPipeline
    from synaptipy.shared.cursor_manager import CursorToolManager, find_nearest_2d_point

    # 1. CursorToolManager & find_nearest_2d_point edge and delta-cursor workflows
    assert find_nearest_2d_point(np.array([]), np.array([]), 0.0, 0.0, 1.0, 1.0) is None
    x_nan = np.linspace(0.0, 1.0, 50)
    y_nan = np.full(50, np.nan)
    assert find_nearest_2d_point(x_nan, y_nan, 0.5, 0.0, 1.0, 1.0) is None
    y_part = y_nan.copy()
    y_part[0] = 3.0
    near_res = find_nearest_2d_point(x_nan, y_part, 0.95, 0.0, 1.0, 10.0, px_width=400.0, px_height=300.0)
    assert near_res is not None and near_res[0] == 0

    pw = pg.PlotWidget()
    qtbot.addWidget(pw)
    pw.plot(np.linspace(0.0, 1.0, 100), np.sin(np.linspace(0.0, 6.0, 100)))
    cm = CursorToolManager(pw, pw.scene())
    cm.set_cursor_enabled(True)
    cm.set_delta_mode_enabled(True)
    assert len(cm._get_all_plots()) == 1
    best_x, best_y = cm._find_nearest_point(0.2, 0.5, 1.0, 2.0, pw.getPlotItem().listDataItems(), 400.0, 300.0)
    assert best_x is not None and best_y is not None
    cm.handle_delta_click(0.1, 0.2, pw.getPlotItem())
    cm.set_delta_mode_enabled(False)  # clears active delta anchor cleanly
    cm.set_delta_mode_enabled(True)
    cm.handle_delta_click(0.1, 0.2, pw.getPlotItem())
    cm.handle_delta_click(0.4, 0.8, pw.getPlotItem())
    cm.add_cursor_box(0.5, 0.3, pw.getPlotItem())
    cm.undo()
    cm.clear_all_cursors()

    # 2. SignalProcessingPipeline filter validation & AnalysePPR artifact step
    t = np.arange(400) / 10_000.0
    sig = np.sin(2.0 * np.pi * 30.0 * t)
    for bad_step in (
        {"type": "filter", "method": "lowpass"},
        {"type": "filter", "method": "highpass"},
        {"type": "filter", "method": "bandpass", "low_cut": 5.0},
        {"type": "filter", "method": "notch", "freq": 50.0},
        {"type": "filter", "method": "comb"},
    ):
        pipe_bad = SignalProcessingPipeline()
        pipe_bad.add_step(bad_step)
        assert np.allclose(pipe_bad.process(sig, fs=10_000.0, time_vector=t), sig)

    pipe_ok = SignalProcessingPipeline()
    pipe_ok.add_step({"type": "baseline", "method": "linear"})
    pipe_ok.add_step({"type": "baseline", "method": "region", "start_t": 0.0, "end_t": 0.01})
    pipe_ok.add_step({"type": "filter", "method": "comb", "freq": 50.0, "q_factor": 25.0, "max_harmonics": 2})
    pipe_ok.add_step({"type": "artifact", "method": "analyseppr_pass2", "onset_time": 0.01})
    out_sig = pipe_ok.process(sig, fs=10_000.0, time_vector=t)
    assert out_sig.shape == sig.shape

    # 3. Spline & Symlet-4 DWT/IDWT boundary cases
    assert interpolate_to_spline(np.array([]), 10).size == 0
    assert interpolate_to_spline(np.array([1.0, 2.0, 3.0]), 3).size == 3
    assert np.isnan(interpolate_to_spline(np.array([np.nan, np.nan]), 5)).all()
    assert np.allclose(interpolate_to_spline(np.array([4.0]), 4), 4.0)
    assert np.allclose(interpolate_to_spline(np.array([2.0, np.nan, np.nan]), 4), 2.0)
    assert np.isfinite(interpolate_to_spline(np.array([1.0, np.nan, 3.0, 4.0]), 8)).all()
    assert interpolate_to_spline(np.array([1.0, 2.0, 3.0]), 6).size == 6
    with pytest.raises(ValueError):
        interpolate_to_spline(np.zeros((2, 2, 2)), 4)
    ca_e, cd_e = sym4_dwt(np.array([]))
    assert ca_e.size == 0 and cd_e.size == 0
    ca_n, cd_n = sym4_dwt(np.array([1.0, np.nan, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]))
    assert np.isfinite(ca_n).all() and np.isfinite(cd_n).all()
    assert np.allclose(sym4_dwt(np.array([np.nan, np.nan, np.nan, np.nan]))[0], 0.0)
    assert sym4_idwt(np.array([]), np.array([]), 5).size == 5
    assert sym4_idwt(np.ones(2), np.zeros(2), 40).size == 40

    # 4. PluginDraftDialog empty and populated review states
    fake_review = {
        "draft_id": "d1",
        "name": "demo_plugin",
        "revision": "abcdef1234567890",
        "definition": {"name": "demo_plugin"},
        "source": "def f(): pass\n",
        "validation": {"passed": True, "checks": []},
    }
    with patch("synaptipy.application.gui.dialogs.plugin_draft_dialog.list_reviews", return_value=[fake_review]):
        dlg = PluginDraftDialog(None, plugins_enabled=True)
        qtbot.addWidget(dlg)
        assert dlg.install_button.isEnabled()
        with (
            patch(
                "synaptipy.application.gui.dialogs.plugin_draft_dialog.install_review",
                side_effect=ValueError("already exists"),
            ),
            patch.object(QtWidgets.QMessageBox, "exec", return_value=0),
        ):
            dlg._install()
        with patch(
            "synaptipy.application.gui.dialogs.plugin_draft_dialog.install_review",
            return_value=tmp_path / "demo_plugin.py",
        ):
            dlg._install()
            assert dlg.installed_path == tmp_path / "demo_plugin.py"


def test_synaptic_ttl_biexp_and_batch_reference_channel_fallbacks(tmp_path):
    from synaptipy.core.analysis.batch_engine import _match_reference_channel
    from synaptipy.core.analysis.synaptic_events import (
        _clamp_bounds_against_mask,
        _solve_matched_biexp_rise_tau,
    )
    from synaptipy.infrastructure.file_readers.heka_reader import (
        _resolve_companion_case_insensitive,
        is_heka_patchmaster_file,
    )

    # 1. _solve_matched_biexp_rise_tau & _clamp_bounds_against_mask & TTL warnings
    assert _solve_matched_biexp_rise_tau(float("nan"), 10.0) is None
    assert _solve_matched_biexp_rise_tau(2.0, 10.0) is not None
    assert _solve_matched_biexp_rise_tau(9.5, 10.0) is None
    excl = np.zeros(20, dtype=bool)
    excl[3], excl[15] = True, True
    lo_c, hi_c = _clamp_bounds_against_mask(8, 1, 18, excl)
    assert lo_c == 4 and hi_c == 14

    from synaptipy.core.analysis.registry import AnalysisRegistry

    fs = 10_000.0
    t = np.arange(2000) / fs
    d = np.zeros_like(t)
    d[500:550] = -25.0
    ev_no_ttl = AnalysisRegistry.execute(
        "event_detection_threshold", d, t, fs, threshold=10.0, direction="negative", stim_timing_mode="From TTL Channel"
    )
    assert ev_no_ttl is not None
    ev_flat_ttl = AnalysisRegistry.execute(
        "event_detection_threshold",
        d,
        t,
        fs,
        threshold=10.0,
        direction="negative",
        stim_timing_mode="From TTL Channel",
        ttl_data=np.zeros_like(t),
    )
    assert ev_flat_ttl is not None

    # 2. _match_reference_channel fallbacks (by name, by unit, by first channel)
    ref_rec = Recording(source_file=tmp_path / "ref.abf")
    ch_a = Channel("9", "Im_Primary", "pA", fs, [d])
    ch_b = Channel("8", "Other", "mV", fs, [d])
    ref_rec.channels = {"9": ch_a, "8": ch_b}
    assert _match_reference_channel(ref_rec, Channel("0", "Im_Primary", "nA", fs, [d]), "Im_Primary") is ch_a
    assert _match_reference_channel(ref_rec, Channel("0", "Unmatched", "mV", fs, [d]), "Unmatched") is ch_b
    assert _match_reference_channel(ref_rec, Channel("0", "Unmatched", "dF/F", fs, [d]), "Unmatched") is ch_a

    # 3. BatchAnalysisEngine per-trial reject_artifacts ensemble cache + HEKA uppercase companion lookup
    rec_ens = Recording(source_file=tmp_path / "ens.abf")
    rec_ens.sampling_rate = fs
    rec_ens.channels = {"0": Channel("0", "Im", "pA", fs, [d.copy(), d.copy()])}
    rec_ens.protocol_map.add(ProtocolAssignment("signal_only", (0, 1), source=ProtocolSource.MANUAL, verified=True))
    df_ens = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec_ens],
        [
            {
                "analysis": "event_detection_threshold",
                "scope": "all_trials",
                "params": {"threshold": 10.0, "direction": "negative", "reject_artifacts": True},
            }
        ],
    )
    assert len(df_ens) == 2

    up_dat = tmp_path / "case_test.dat"
    up_pul = tmp_path / "CASE_TEST.PUL"
    up_dat.write_bytes(b"DAT1xxxx")
    up_pul.write_bytes(b"eerTxxxx")
    resolved_pul = _resolve_companion_case_insensitive(up_dat, ".pul")
    assert resolved_pul is not None and resolved_pul.samefile(up_pul)
    assert _resolve_companion_case_insensitive(up_dat, ".pgf") is None
    assert is_heka_patchmaster_file(up_dat) is True
    assert is_heka_patchmaster_file(tmp_path / "nonexistent.dat") is False


def test_worker_end_to_end_neo_tabular_ophys_and_batch_helpers(tmp_path):
    from synaptipy.core.analysis.batch_engine import (
        _compute_sweep_parallel_plan,
        _ensure_worker_registry_loaded,
        _inject_channel_units_param,
        _inject_multi_trial_context_params,
        _resolve_secondary_channel,
    )

    # 1. worker.validate end-to-end error and guard branches
    from synaptipy.core.analysis.registry import AnalysisRegistry
    from synaptipy.shared.error_handling import FileReadError

    try:
        rep_existing = worker.validate("rmp_analysis", "x = 1\n", [])
        assert not rep_existing["passed"]
        rep_syntax = worker.validate("custom_bad_syn", "def broken(:\n", [{}])
        assert not rep_syntax["passed"]
        valid_draft_src = (
            "from synaptipy.core.analysis.registry import AnalysisRegistry\n"
            "@AnalysisRegistry.register('draft_cov_probe', label='Draft Probe', supported_channel_units=('mV',),\n"
            "    ui_params=[{'name': 'gain', 'type': 'float', 'default': 2.0, 'min': 0.0, 'max': 10.0}], plots=[])\n"
            "def run_probe(data, time, sampling_rate, **kwargs):\n"
            "    return {'scaled_mean': float(data.mean()) * float(kwargs.get('gain', 2.0))}\n"
        )
        rep_empty_cases = worker.validate(
            "draft_cov_probe_empty", valid_draft_src.replace("draft_cov_probe", "draft_cov_probe_empty"), []
        )
        assert not rep_empty_cases["passed"]
        rep_case_errs = worker.validate(
            "draft_cov_probe",
            valid_draft_src,
            [
                {
                    "units": "mV",
                    "sampling_rate": 1000.0,
                    "sample_count": 20,
                    "sweeps": [[1.0] * 20],
                    "expected": {"_bad": 1.0},
                },
                {
                    "units": "mV",
                    "sampling_rate": 1000.0,
                    "sample_count": 20,
                    "sweeps": [[1.0] * 20],
                    "expected": {"scaled_mean": 2.0},
                    "atol": -1.0,
                },
                {
                    "units": "",
                    "sampling_rate": 1000.0,
                    "sample_count": 20,
                    "sweeps": [[1.0] * 20],
                    "expected": {"scaled_mean": 2.0},
                },
                {
                    "units": "mV",
                    "sampling_rate": 1000.0,
                    "sample_count": 20,
                    "sweeps": [],
                    "expected": {"scaled_mean": 2.0},
                },
                {
                    "units": "mV",
                    "sampling_rate": 1000.0,
                    "sample_count": 20,
                    "sweeps": [{"initial": 1.0, "steps": [{"start_s": 5.0, "end_s": 6.0, "value": 2.0}]}],
                    "expected": {"scaled_mean": 2.0},
                },
                {
                    "units": "mV",
                    "sampling_rate": 1000.0,
                    "sample_count": 20,
                    "sweeps": [[1.0] * 10],
                    "expected": {"scaled_mean": 2.0},
                },
            ],
        )
        assert not rep_case_errs["passed"] and len(rep_case_errs["cases"]) == 6
    finally:
        for tmp_name in ("draft_cov_probe", "draft_cov_probe_empty", "custom_bad_syn"):
            AnalysisRegistry._registry.pop(tmp_name, None)
            AnalysisRegistry._metadata.pop(tmp_name, None)
            AnalysisRegistry._original_metadata.pop(tmp_name, None)
            AnalysisRegistry._core_analyses.discard(tmp_name)

    # 2. NeoAdapter unit/tabular/ophys/current-stimulus helpers
    ad = NeoAdapter()
    assert ad._is_electrical_unit(None) is False
    assert ad._is_electrical_unit("1.0 mV") is True
    assert ad._normalize_signal_unit_label(None, "a.u.") == "a.u."
    assert ad._normalize_signal_unit_label("   ", "a.u.") == "a.u."
    assert ad._normalize_signal_unit_label("custom_u", "a.u.") == "custom_u"
    assert ad._normalize_nwb_unit(None, "V") == "V"
    assert ad._normalize_nwb_unit("  ", "V") == "V"
    assert ad._to_seconds(None, 1.5) == 1.5
    assert ad._to_seconds("not_a_float", 2.5) == 2.5

    class _BadCloser:
        def close(self):
            raise RuntimeError("close err")

    ad._safe_close_reader(_BadCloser())

    for fname, body in (
        ("empty.csv", "# sampling_rate=1000\n\n"),
        ("header_only.csv", "time_s,Vm (mV)\n"),
        ("bad_cols.csv", "time_s,Vm (mV)\n0.0,1.0\n0.001,2.0,3.0\n"),
        ("bad_num.csv", "time_s,Vm (mV)\n0.0,abc\n0.001,2.0\n"),
        ("one_row.csv", "time_s,Vm (mV)\n0.0,1.0\n"),
        ("no_sig.csv", "time_s\n0.0\n0.001\n"),
        ("no_time.csv", "Vm (mV)\n-65.0\n-64.0\n"),
    ):
        fp = tmp_path / fname
        fp.write_text(body, encoding="utf-8")
        with pytest.raises(FileReadError):
            ad._tabular_text_to_neo_block(fp)

    semi_csv = tmp_path / "semi.csv"
    semi_csv.write_text("# fs_khz=2.0\nVm (mV);Im (pA)\n-65.0;-10.0\n-64.0;-12.0\n-63.0;-11.0\n", encoding="utf-8")
    blk_semi, _ = ad._tabular_text_to_neo_block(semi_csv)
    assert len(blk_semi.segments[0].analogsignals) == 2

    hdrless = tmp_path / "two_col.csv"
    hdrless.write_text("0.000,-65.0\n0.001,-64.5\n0.002,-64.0\n", encoding="utf-8")
    blk_hl, _ = ad._tabular_text_to_neo_block(hdrless)
    assert len(blk_hl.segments[0].analogsignals) == 1

    # Pure ophys HDF5 with explicit timestamps array
    ophys_ts = tmp_path / "ophys_timestamps.nwb"
    with h5py.File(str(ophys_ts), "w") as h5f:
        g = h5f.create_group("processing/ophys/Fluorescence/RoiResponseSeries")
        g.attrs["neurodata_type"] = "RoiResponseSeries"
        ds = g.create_dataset("data", data=np.column_stack([np.linspace(0.0, 1.0, 40), np.linspace(1.0, 0.0, 40)]))
        ds.attrs["unit"] = "dF/F"
        g.create_dataset("timestamps", data=np.arange(40, dtype=np.float64) * 0.05)
    import neo

    ophys_blk = neo.Block(name="op")
    ad._augment_nwb_optical_and_generic_series(ophys_ts, ophys_blk, None)
    assert len(ophys_blk.segments) == 1 and ophys_blk.segments[0].analogsignals[0].shape[1] == 2

    # Multi-sweep CC NWB round-trip with amperes stimulus -> pA rescaling
    cc_nwb = tmp_path / "cc_roundtrip.nwb"
    rec_cc = Recording(source_file=cc_nwb)
    rec_cc.sampling_rate = 5000.0
    ch_cc = Channel("0", "Vm_CC", "mV", 5000.0, [np.full(200, -65.0), np.full(200, -60.0)])
    ch_cc.current_data_trials = [np.full(200, -50.0), np.full(200, 100.0)]
    ch_cc.current_units = "pA"
    rec_cc.channels = {"0": ch_cc}
    rec_cc.metadata["protocol_map"] = rec_cc.protocol_map.as_dict()
    NWBExporter().export(
        rec_cc,
        cc_nwb,
        {
            "session_description": "CC roundtrip",
            "identifier": str(uuid.uuid4()),
            "session_start_time": datetime.now(timezone.utc),
            "subject_id": "m_cc",
            "species": "Mus musculus",
            "device_name": "Amp",
            "device_description": "CC Amp",
        },
    )
    rec_cc_in = ad.read_recording(cc_nwb)
    assert rec_cc_in.channels["0"].current_units == "pA"

    # 3. BatchAnalysisEngine helper branches
    assert _resolve_secondary_channel(None, "0") is None
    assert _resolve_secondary_channel(rec_cc, "Vm_CC") is ch_cc
    assert _resolve_secondary_channel(rec_cc, "nonexistent") is None
    assert _compute_sweep_parallel_plan(1, 1024, 4, 2.0) == (1, 1)
    assert _compute_sweep_parallel_plan(8, 1024, 4, None) == (4, 2)
    _ensure_worker_registry_loaded()
    p_u: dict = {}
    _inject_channel_units_param(lambda d, t, fs, channel_units="mV": {}, "custom", p_u, "mV")
    assert p_u["channel_units"] == "mV"
    rec_cc.metadata["abf_epochs"] = [{"nEpochType": 1}]
    p_ctx: dict = {}
    _inject_multi_trial_context_params(lambda d, t, fs, **kw: {}, p_ctx, rec_cc, ch_cc, None)
    assert "_abf_epochs" in p_ctx and "_command_trials" in p_ctx

    # 4. Full passing worker.validate check (registry + batch + unit/protocol/secondary rejection guards)
    sec_src = (
        "from synaptipy.core.analysis.registry import AnalysisRegistry\n"
        "@AnalysisRegistry.register('draft_sec_ok', label='Draft Sec', supported_channel_units=('mV',),\n"
        "    requires_secondary_channel={'param_name': 'stim_trace', 'label': 'Stim:'},\n"
        "    protocol_requirements={'families': ['current_step'], 'requires_command': True},\n"
        "    ui_params=[{'name': 'offset', 'type': 'float', 'default': 1.0, 'min': 0.0, 'max': 5.0}], plots=[])\n"
        "def run_sec(data, time, sampling_rate, **kwargs):\n"
        "    st = kwargs.get('stim_trace')\n"
        "    st_mean = float(st.mean()) if st is not None else 0.0\n"
        "    return {'val': float(data.mean()) + st_mean + float(kwargs.get('offset', 1.0))}\n"
    )
    try:
        rep_pass = worker.validate(
            "draft_sec_ok",
            sec_src,
            [
                {
                    "units": "mV",
                    "sampling_rate": 1000.0,
                    "sample_count": 20,
                    "sweeps": [[2.0] * 20],
                    "secondary": {"units": "pA", "sweeps": [[3.0] * 20]},
                    "protocol": {"protocol_family": "current_step", "source": "recorded", "verified": True},
                    "expected": {"val": 6.0},
                    "atol": 1e-5,
                }
            ],
        )
        assert rep_pass["passed"] is True
    finally:
        for tmp_name in ("draft_sec_ok",):
            AnalysisRegistry._registry.pop(tmp_name, None)
            AnalysisRegistry._metadata.pop(tmp_name, None)
            AnalysisRegistry._original_metadata.pop(tmp_name, None)
            AnalysisRegistry._core_analyses.discard(tmp_name)

    # 5. HEKA _synthesize_pgf_sweep_command unit branches (nA, pA, mV, unsupported seg_class)
    from synaptipy.infrastructure.file_readers.heka_reader import (
        HekaStimSegment,
        HekaStimSeries,
        _synthesize_pgf_sweep_command,
    )

    segs_step = [
        HekaStimSegment(0, 0, 0, 0, 0.0, 1.0, 0.0, 0.01),
        HekaStimSegment(0, 0, 0, 0, 0.1, 1.0, 0.05, 0.01),
    ]
    for d_unit, exp_u in (("nA", "pA"), ("pA", "pA"), ("mV", "mV")):
        st_obj = HekaStimSeries("CC", 1e-3, d_unit, -0.05, 3, segs_step)
        w_out = _synthesize_pgf_sweep_command(st_obj, 1, 20, 1e-3)
        assert w_out is not None and w_out[1] == exp_u
    bad_seg = [HekaStimSegment(9, 0, 0, 0, 0.1, 1.0, 0.05, 0.02)]
    assert _synthesize_pgf_sweep_command(HekaStimSeries("Bad", 1e-3, "V", 0.0, 1, bad_seg), 0, 20, 1e-3) is None


def test_pn_holding_window_cursor_large_trace_and_batch_scopes(tmp_path, qtbot):
    import pyqtgraph as pg

    from synaptipy.core.processing_pipeline import apply_trace_corrections
    from synaptipy.shared.cursor_manager import CursorToolManager, _extract_viewbox_pixel_size, find_nearest_2d_point

    # 1. apply_trace_corrections holding-zeroed P/N leak subtraction + Step D onset_time
    fs = 10_000.0
    t = np.arange(1000) / fs
    raw = np.full_like(t, -70.0)
    pn = np.full((2, 1000), -17.5)
    corr = apply_trace_corrections(
        raw,
        t,
        fs,
        pn_traces=pn,
        pn_scale=4.0,
        pn_baseline_window_s=(0.0, 0.02),
        artifact_interp_steps=[{"method": "analyseppr", "onset_time": 0.03}],
    )
    assert corr.shape == raw.shape

    # 2. CursorToolManager GraphicsLayoutWidget multi-plot discovery & >512-sample monotonic window fallback
    assert _extract_viewbox_pixel_size(None) == (None, None)
    x_big = np.linspace(0.0, 1.0, 1024)
    y_big = np.full(1024, np.nan)
    y_big[10] = 5.0
    y_big[512] = 2.0  # finite at idx0 so monotonic window triggers, then test all-NaN local window fallback
    y_local_nan = np.full(1024, np.nan)
    y_local_nan[0] = 1.0
    assert find_nearest_2d_point(x_big, y_big, 0.5, 2.0, 1.0, 10.0) is not None
    assert find_nearest_2d_point(x_big, y_local_nan, 0.9, 0.0, 1.0, 10.0) is not None

    glw = pg.GraphicsLayoutWidget()
    qtbot.addWidget(glw)
    p1 = glw.addPlot(row=0, col=0)
    p1.plot(np.linspace(0.0, 1.0, 20), np.zeros(20))
    cm_glw = CursorToolManager(glw, glw.scene())
    assert len(cm_glw._get_all_plots()) >= 1

    # 3. BatchAnalysisEngine preprocessed context scope transitions & invalid trial selection guards
    rec = Recording(source_file=tmp_path / "scopes.abf")
    rec.sampling_rate = fs
    rec.channels = {
        "0": Channel("0", "Vm", "mV", fs, [np.full(500, -65.0), np.full(500, -63.0)]),
        "1": Channel("1", "EmptyCh", "mV", fs, []),
    }
    engine = BatchAnalysisEngine(max_workers=1)
    df_sc = engine.run_batch(
        [rec],
        [
            {"analysis": "rmp_analysis", "scope": "selected_trials", "params": {"trial_indices": "abc"}},
            {"analysis": "rmp_analysis", "scope": "selected_trials_average", "params": {"trial_indices": "abc"}},
            {"analysis": "lowpass_filter", "params": {"cutoff": 500.0}},
            {"analysis": "rmp_analysis", "scope": "specific_trial", "params": {"trial_index": 1}},
            {"analysis": "rmp_analysis", "scope": "selected_trials", "params": {"trial_indices": ""}},
            {"analysis": "rmp_analysis", "scope": "selected_trials", "params": {"trial_indices": "bad"}},
        ],
    )
    assert len(df_sc) >= 5


def test_nwb_exporter_protocol_map_and_unit_branches(tmp_path):
    from datetime import datetime, timezone

    from synaptipy.core.protocols import ProtocolAssignment, ProtocolMap
    from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

    ch_uv = Channel("0", "Vm_uV", "uV", 10_000.0, [np.linspace(-50000.0, -40000.0, 200)])
    ch_uv.t_starts = ["not_a_float"]  # type: ignore[list-item]
    assert NWBExporter._resolve_trial_t_start(ch_uv, 0) == 0.0

    # ABF epoch edge cases: zero duration + cursor past end
    epochs = [
        {"nEpochType": 1, "fEpochInitLevel": 10.0, "lEpochInitDuration": 0},
        {"nEpochType": 1, "fEpochInitLevel": 20.0, "lEpochInitDuration": 25},
        {"nEpochType": 1, "fEpochInitLevel": 30.0, "lEpochInitDuration": 10},
    ]
    wf_ep = NWBExporter._build_stim_from_abf_epochs(epochs, 0, 20, pre_epoch_samples=20)
    assert wf_ep is None

    # ProtocolMap stimulus reconstruction branches (metadata dict deserialization, skips, string/list tables, pulses)
    rec = Recording(source_file=tmp_path / "pm_cov.abf")
    rec.sampling_rate = 1000.0
    assert NWBExporter._build_stim_from_protocol_map(rec, ch_uv, 0, 0, 1000.0, 0.0) is None

    rec.metadata["protocol_map"] = {"invalid_schema": object()}
    assert NWBExporter._build_stim_from_protocol_map(rec, ch_uv, 0, 100, 1000.0, 0.0) is None

    pm = ProtocolMap()
    a_imp = ProtocolAssignment(
        protocol_family="step",
        trial_indices=(0,),
        parameters={"step_amplitude": 10.0},
        assignment_id="implicit-signal-only-0",
        is_analysis_segment=False,
    )
    a_auto = ProtocolAssignment(
        protocol_family="recorded_evidence",
        trial_indices=(0,),
        parameters={"auto_detected": True},
        is_analysis_segment=False,
    )
    a_str_tbl = ProtocolAssignment(
        protocol_family="voltage_step",
        trial_indices=(0,),
        parameters={
            "stimulus_units": "mV",
            "stim_start_s": 0.01,
            "stim_end_s": 0.04,
            "step_levels": {"0": -20.0},
        },
        is_analysis_segment=False,
    )
    a_list_tbl = ProtocolAssignment(
        protocol_family="voltage_step",
        trial_indices=(0,),
        parameters={"stim_start_s": 0.04, "stim_end_s": 0.06, "step_levels": [15.0]},
        is_analysis_segment=False,
    )
    a_pulses = ProtocolAssignment(
        protocol_family="stimulus_train",
        trial_indices=(0,),
        parameters={"stimulus_times": [0.07, 0.08], "pulse_amplitude": 5.0},
        is_analysis_segment=False,
    )
    for item in (a_imp, a_auto, a_str_tbl, a_list_tbl, a_pulses):
        pm.add(item)
    rec.protocol_map = None
    rec.metadata["protocol_map"] = pm.as_dict()
    pm_res = NWBExporter._build_stim_from_protocol_map(rec, ch_uv, 0, 100, 1000.0, 0.0)
    assert pm_res is not None and pm_res[1] == "mV"

    pm_zero = ProtocolMap()
    pm_zero.add(ProtocolAssignment(protocol_family="step", trial_indices=(0,), parameters={"step_amplitude": 0.0}))
    rec_z = Recording(source_file=tmp_path / "z.abf")
    rec_z.protocol_map = pm_zero
    assert NWBExporter._build_stim_from_protocol_map(rec_z, ch_uv, 0, 50, 1000.0, 0.0) is None

    # Helper edge guards & uV / uA / notes / filter_params export path
    assert NWBExporter._coerce_nwb_1d_array(42) is None
    assert NWBExporter._coerce_nwb_1d_array(["not_numeric"]) is None
    entries = NWBExporter._extract_unit_entries_from_rows(
        [{"channel": "Vm", "trial_index": "bad_idx", "_raw_arrays": {"spike_times": [0.01, 0.02]}}]
    )
    assert len(entries) == 1 and entries[0][2] == 0

    ch_ua = Channel("1", "Im_uA", "uA", 10_000.0, [np.linspace(-0.05, 0.05, 200)])
    rec_exp = Recording(source_file=tmp_path / "exp_units.abf")
    rec_exp.sampling_rate = 10_000.0
    rec_exp.channels = {"0": ch_uv, "1": ch_ua}
    out_nwb = tmp_path / "exp_units.nwb"
    NWBExporter().export(
        rec_exp,
        out_nwb,
        session_metadata={
            "session_description": "Unit branch test",
            "identifier": "cov-units-001",
            "session_start_time": datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc),
            "subject_id": "sub-01",
            "species": "Mus musculus",
            "device_description": "Patch clamp",
            "notes": "Custom session note",
            "liquid_junction_potential_mv": "not_a_float",
            "filter_params": "Bessel 4-pole 2 kHz",
        },
        analysis_results=[
            {
                "channel": "Vm_uV",
                "analysis": "synaptic_events",
                "_raw_arrays": {"separated_spike_times": []},
            },
            {
                "channel": "Vm_uV",
                "analysis": "synaptic_events",
                "_raw_arrays": {
                    "separated_spike_times": [0.005],
                    "separated_spike_peaks": [25.0],
                },
            },
        ],
    )
    assert out_nwb.is_file()


def test_neo_adapter_signal_column_and_stimulus_branches(tmp_path):
    import h5py
    import neo
    import quantities as pq

    from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

    adapter = NeoAdapter()

    class _BadRescale:
        def rescale(self, _u):
            raise ValueError("incompatible")

    assert NeoAdapter._to_seconds(_BadRescale(), default=1.25) == 1.25
    assert adapter.get_format_support("abf") is not None

    # Fake AxonIO metadata & DAC command unit branches
    class _FakeAxonEmpty(neo.io.AxonIO):
        def __init__(self):
            self._axon_info = {
                "sProtocolPath": b"   ",
                "listDACInfo": [{"sDACChannelUnits": b"mV"}],
            }

        def read_raw_protocol(self):
            return [[]]

    class _FakeAxonErr(neo.io.AxonIO):
        def __init__(self):
            self._axon_info = {"listDACInfo": [{"sDACChannelUnits": "pA"}]}

        def read_raw_protocol(self):
            raise ValueError("corrupt protocol section")

    f_empty = _FakeAxonEmpty()
    f_err = _FakeAxonErr()
    assert adapter._extract_axon_metadata(f_empty) == (None, None)
    assert adapter._extract_axon_metadata(f_err) == (None, None)

    ch_i = Channel("0", "Im", "pA", 10_000.0, [np.zeros(50)])
    ch_v = Channel("1", "Vm", "mV", 10_000.0, [np.zeros(50)])
    assert adapter._detect_dac_command_units(f_empty, [ch_i, ch_v])[1] == "mV"
    assert adapter._detect_dac_command_units(f_err, [ch_i, ch_v])[1] == "pA"
    assert adapter._detect_dac_command_units(object(), [ch_v, ch_i])[1] == "pA"
    assert adapter._ttl_onsets(np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.1])) == ([], None)
    assert adapter._ttl_onsets(np.array([np.nan, np.nan]), np.array([0.0, 0.1])) == ([], None)

    # Signal column resolution, whitelist header match, lazy custom units, and _build_channels unit resolution
    sig_single = neo.AnalogSignal(np.zeros((20, 1)) * pq.mV, sampling_rate=1000.0 * pq.Hz)
    sig_single.array_annotations["channel_id"] = np.array(["arr_c0"])
    cols_single = adapter._resolve_signal_columns(sig_single, 0, 1, {})
    assert cols_single[0][1] == "arr_c0"

    sig_multi = neo.AnalogSignal(np.zeros((20, 2)) * pq.dimensionless, sampling_rate=1000.0 * pq.Hz, name="ROIGrp")
    sig_multi.annotate(raw_unit="dF/F")
    hdr_map = {"id_h0": {"id": "h0", "name": "HeaderCh0", "data_trials": [], "t_starts": []}}
    assert adapter._resolve_signal_columns(sig_multi, 0, 1, hdr_map)[0][1] == "h0"
    assert adapter._resolve_signal_columns(sig_multi, 0, 1, {})[1][1] == "1"
    assert adapter._resolve_signal_columns(sig_multi, 2, 2, {})[1][1] == "2_1"

    seg = neo.Segment()
    seg.analogsignals.append(sig_multi)
    meta_lazy: dict = {"id_0": {"id": "0", "name": "HeaderMatch", "data_trials": [], "t_starts": []}}
    adapter._process_segment_signals(seg, 0, meta_lazy, True, ["HeaderMatch", "1"])
    assert meta_lazy["id_1"]["_rescaled_unit"] == "dF/F"

    meta_eager: dict = {}
    adapter._process_segment_signals(seg, 0, meta_eager, False, None)
    adapter._process_segment_signals(seg, 1, meta_eager, False, None)
    assert len(meta_eager["id_0"]["data_trials"]) == 2

    rec_b = Recording(source_file=tmp_path / "b.nwb")
    built = adapter._build_channels(
        {
            "a": {
                "id": "0",
                "name": "A",
                "units": "Hz",
                "_signal_units": "mV",
                "sampling_rate": 1000.0,
                "data_trials": [np.zeros(10)],
                "t_starts": [0.0],
            },
            "b": {
                "id": "1",
                "name": "B",
                "units": "V",
                "_rescaled_unit": "mV",
                "sampling_rate": 1000.0,
                "data_trials": [np.zeros(10)],
                "t_starts": [0.0],
            },
        },
        False,
        rec_b,
    )
    assert [c.units for c in built] == ["mV", "mV"]

    # _load_nwb_icephys_stimuli & _coalesce_nwb_icephys_sweeps passthrough + amperes/custom stimulus branches
    no_stim_h5 = tmp_path / "no_stim.nwb"
    with h5py.File(no_stim_h5, "w") as h5f:
        h5f.create_group("acquisition")
    assert adapter._load_nwb_icephys_stimuli(no_stim_h5, "Vm", [0]) == ([], None)
    bad_h5 = tmp_path / "not_an_hdf5.nwb"
    bad_h5.write_text("corrupt", encoding="utf-8")
    assert adapter._load_nwb_icephys_stimuli(bad_h5, "Vm", [0]) == ([], None)

    amp_h5 = tmp_path / "amp_stim.nwb"
    with h5py.File(amp_h5, "w") as h5f:
        sg = h5f.create_group("stimulus/presentation")
        for idx, u_str in ((0, "amperes"), (1, "custom_u")):
            g = sg.create_group(f"Vm_stim_trial_{idx:03d}")
            ds = g.create_dataset("data", data=np.full(10, 1e-10))
            ds.attrs["unit"] = u_str
            ds.attrs["conversion"] = 1.0
    st_list, st_u = adapter._load_nwb_icephys_stimuli(amp_h5, "Vm", [0, 1])
    assert len(st_list) == 2 and st_u == "custom_u" and np.isclose(st_list[0][0], 100.0)

    coalesced = adapter._coalesce_nwb_icephys_sweeps(
        amp_h5,
        [
            Channel("0", "Vm_trial_000", "mV", 1000.0, [np.zeros(10)]),
            Channel("1", "Vm_trial_001", "mV", 1000.0, [np.ones(10)]),
            Channel("2", "AuxTTL", "V", 1000.0, [np.zeros(10)]),
        ],
    )
    assert [c.name for c in coalesced] == ["Vm", "AuxTTL"]
