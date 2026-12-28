# -*- coding: utf-8 -*-
"""Regression test suite verifying fixes for audited defects BUG-01 through BUG-47 (non-Qt)."""

from __future__ import annotations

import ast
import importlib.util
import sys
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

import synaptipy.core.analysis  # noqa: F401
from synaptipy.application.cli.main import main as batch_cli_main
from synaptipy.application.headless.workspace import HeadlessWorkspace
from synaptipy.application.plugin_manager import PluginManager
from synaptipy.application.services.methods_generator import MethodsGenerator
from synaptipy.application.services.parameter_templates import ParameterTemplateManager
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.cross_file_utils import canonical_unit_and_scale
from synaptipy.core.analysis.evoked_responses import (
    calculate_paired_pulse_ratio,
    calculate_stimulus_train_stp,
    extract_ttl_epochs,
    run_ppr_wrapper,
)
from synaptipy.core.analysis.firing_dynamics import calculate_fi_curve, run_train_dynamics_wrapper
from synaptipy.core.analysis.ion_channels.conditioning import (
    apply_pn_subpulse_sweeps,
    resolve_step_command_voltages,
)
from synaptipy.core.analysis.ion_channels.models import fit_boltzmann_ghk_current
from synaptipy.core.analysis.ion_channels.registrations import run_ion_activation_wrapper
from synaptipy.core.analysis.ion_channels.unitary import analyze_single_channel_patch
from synaptipy.core.analysis.passive_properties import (
    calculate_capacitance_vc,
    calculate_sag_ratio,
    run_rin_analysis_wrapper,
)
from synaptipy.core.analysis.single_spike import phase_plane_analysis_wrapper, run_spike_detection_wrapper
from synaptipy.core.analysis.synaptic_events import run_event_detection_threshold_wrapper
from synaptipy.core.artifact_subtraction import _subtract_templates_from_upsampled
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline
from synaptipy.core.protocols import ProtocolAssignment, ProtocolSource
from synaptipy.core.signal_processor import blank_artifact, check_trace_quality, comb_filter, multi_harmonic_notch
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers.heka_reader import _cstr, _resolve_heka_pq_unit
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter
from synaptipy.shared.data_cache import DataCache, get_object_cache_uid, pipeline_signature
from synaptipy.shared.error_handling import SynaptipyFileNotFoundError
from synaptipy.shared.plot_exporter import _strip_svg_closepath_tokens
from synaptipy.shared.xlsx_exporter import write_dataframe_to_xlsx

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_bug01_rin_and_fi_preserve_embedded_dac_commands_with_default_spinboxes():
    """BUG-01: Default GUI/Batch spinbox parameters must not override embedded DAC command waveforms."""
    fs = 10_000.0
    t = np.arange(5000, dtype=float) / fs
    cmd = np.zeros_like(t)
    cmd[(t >= 0.1) & (t < 0.4)] = -120.0  # True DAC step is -120 pA (not default -50 pA)
    vm = np.full_like(t, -65.0)
    vm[(t >= 0.1) & (t < 0.4)] = -77.0  # dV = -12 mV -> true Rin = 100 MOhm

    res = run_rin_analysis_wrapper(
        vm,
        t,
        fs,
        current_amplitude=-50.0,
        auto_detect_pulse=True,
        baseline_start=0.0,
        baseline_end=0.08,
        response_start=0.25,
        response_end=0.38,
        _command_trials=[cmd],
        _command_units="pA",
    )
    assert np.isclose(res["metrics"]["rin_mohm"], 100.0, rtol=1e-2)

    res_fi = calculate_fi_curve([vm], [t], [-100.0])
    assert res_fi["rheobase_pa"] is None or np.isnan(res_fi["rheobase_pa"])


def test_bug02_ttl_cross_rate_and_batch_secondary_channel_isolation():
    """BUG-02: extract_ttl_epochs supports multi-rate/sliced traces and batch skips digital TTL as primary target."""
    t_resp = np.linspace(0.10, 0.40, 3001)  # 10 kHz sliced window starting at 0.10 s
    ttl_20k = np.zeros(10_000, dtype=float)  # 20 kHz full 0.50 s trace
    ttl_20k[int(0.20 * 20_000) : int(0.205 * 20_000)] = 5.0

    onsets, _offsets = extract_ttl_epochs(
        ttl_20k,
        t_resp,
        threshold=2.5,
        auto_threshold=False,
    )
    assert len(onsets) == 1
    # Full 0.5 s TTL mapped onto [0.10, 0.40] s window via length-independent linspace
    assert 0.10 <= float(onsets[0]) <= 0.40

    rec = Recording(Path("evoked_seg.abf"))
    rec.sampling_rate = 10_000.0
    t_full = np.arange(10_000, dtype=float) / 10_000.0
    vm = np.full_like(t_full, -65.0)
    ttl = np.zeros_like(t_full)
    for onset, amp in ((0.60, 10.0), (0.65, 15.0)):
        ttl[int(onset * 10_000) : int((onset + 0.002) * 10_000)] = 5.0
        s0 = int((onset + 0.003) * 10_000)
        el = t_full[s0:] - (onset + 0.003)
        vm[s0:] += amp * (np.exp(-el / 0.015) - np.exp(-el / 0.002))
    rec.channels = {
        "0": Channel("0", "Vm", "mV", 10_000.0, [vm]),
        "1": Channel("1", "TTL_Gate", "TTL", 10_000.0, [ttl]),
    }
    rec.protocol_map.add(
        ProtocolAssignment(
            protocol_family="paired_pulse",
            trial_indices=(0,),
            start_time=0.50,
            end_time=0.90,
            source=ProtocolSource.RECORDED,
            verified=True,
        )
    )
    df = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec],
        [
            {
                "analysis": "paired_pulse_ratio",
                "scope": "all_trials",
                "secondary_channel": "1",
                "params": {"use_ttl": True, "ttl_threshold": 2.5, "polarity": "Positive"},
            }
        ],
    )
    assert list(df["channel"].astype(str)) == ["Vm"]
    ratio_cols = [c for c in ("ratio_p2", "r2_r1_ratio", "paired_pulse_ratio", "ppr") if c in df.columns]
    assert ratio_cols and np.isfinite(float(df.iloc[0][ratio_cols[0]])) and float(df.iloc[0][ratio_cols[0]]) > 1.2


def test_bug03_bug11_ppr_and_stp_pulse1_failure_return_nan_and_prewindow_onset_filtering():
    """BUG-03 & BUG-11: Pulse-1 synaptic failure must yield NaN PPR/STP ratios and ignore pre-window onsets."""
    fs = 10_000.0
    t = np.arange(5000, dtype=float) / fs
    trace = np.zeros_like(t)
    # Pulse 1 at 0.10 s fails (0 pA); Pulse 2 at 0.15 s succeeds (-40 pA)
    s2 = int(0.153 * fs)
    el = t[s2:] - 0.153
    trace[s2:] = -40.0 * (np.exp(-el / 0.015) - np.exp(-el / 0.0015))

    ppr_res = calculate_paired_pulse_ratio(trace, t, stim1_onset_s=0.10, stim2_onset_s=0.15, polarity="negative")
    assert ppr_res["paired_pulse_ratio"] is None or np.isnan(ppr_res["paired_pulse_ratio"])

    stp_res = calculate_stimulus_train_stp(trace, t, stim_onsets=np.array([0.10, 0.15]), polarity="negative")
    assert np.isnan(stp_res["R2/R1"]) and np.all(np.isnan(stp_res["amplitudes_norm"]))

    t_sliced = t[1200:]  # starts at 0.12 s
    wrapped = run_ppr_wrapper(
        trace[1200:],
        t_sliced,
        fs,
        use_ttl=False,
        stim1_onset_s=-0.05,  # strictly before t_sliced[0]
        stim2_onset_s=-0.02,
        polarity="Negative",
    )
    assert (
        "error" in wrapped or "error" in wrapped.get("metrics", {}) or bool(wrapped.get("metrics", {}).get("ppr_error"))
    )


def test_bug04_pn_leak_sets_abf_sweep_offset_for_command_alignment():
    """BUG-04: P/N sub-pulse subtraction aligns main-sweep ABF epoch command levels via abf_sweep_offset."""
    fs = 10_000.0
    t = np.arange(2000, dtype=float) / fs
    sub1 = np.zeros_like(t)
    sub2 = np.zeros_like(t)
    # Main sweeps 2 and 3 correspond to command steps -40 mV and -15 mV (sweeps 0,1 were -90, -65 mV sub-pulses)
    main0 = np.full_like(t, -100.0)
    main1 = np.full_like(t, -250.0)
    rec_meta = {
        "abf_epochs": [
            {
                "nEpochType": 1,
                "fEpochInitLevel": -90.0,
                "fEpochLevelInc": 25.0,
                "lEpochInitDuration": 1200,
                "lEpochDurationInc": 0,
            },
        ],
        "holding_level": -80.0,
    }

    corrected, warn = apply_pn_subpulse_sweeps([sub1, sub2, main0, main1], pn_sweep_count=2, pn_scale_factor=4.0)
    assert len(corrected) == 2 and warn == ""
    levels, _, _ = resolve_step_command_voltages(
        len(corrected),
        [t, t],
        (0.03, 0.08),
        v_source="dac_protocol",
        abf_epochs=rec_meta["abf_epochs"],
        abf_holding_level=-80.0,
        abf_sweep_offset=2,
    )
    np.testing.assert_allclose(levels, [-40.0, -15.0])


def test_bug05_ljp_unit_guard_and_single_application_across_pipeline_and_wrappers():
    """BUG-05: LJP never shifts current channels and never double-subtracts when upstream history records it."""
    fs = 10_000.0
    t = np.arange(2000, dtype=float) / fs
    im_pa = np.full_like(t, -50.0)
    pipe = SignalProcessingPipeline()
    pipe.add_step({"type": "ljp", "ljp_mv": 12.0})
    np.testing.assert_allclose(pipe.process(im_pa, fs, t, units="pA"), im_pa)
    np.testing.assert_allclose(pipe.process(np.full_like(t, -60.0), fs, t, units="mV"), -72.0)

    v = np.full_like(t, -75.0)  # Already shifted by -10 mV LJP
    s0 = 500
    e = t[s0:] - t[s0]
    v[s0:] += 95.0 * np.exp(-((e - 0.0007) ** 2) / (2.0 * 0.00028**2))
    spk_once = run_spike_detection_wrapper(v, t, fs, threshold=-30.0, ljp_correction_mv=10.0, _ljp_already_applied=True)
    spk_raw = run_spike_detection_wrapper(v, t, fs, threshold=-30.0, ljp_correction_mv=0.0, _ljp_already_applied=False)
    assert spk_once["metrics"]["spike_count"] == spk_raw["metrics"]["spike_count"] == 1
    raw_once = spk_once.get("_raw_arrays") or spk_once["metrics"].get("_raw_arrays", {})
    raw_zero = spk_raw.get("_raw_arrays") or spk_raw["metrics"].get("_raw_arrays", {})
    if "spike_peaks" in raw_once and "spike_peaks" in raw_zero:
        np.testing.assert_allclose(raw_once["spike_peaks"], raw_zero["spike_peaks"], rtol=1e-12)

    pp_once = phase_plane_analysis_wrapper(
        v, t, fs, spike_threshold=-30.0, ljp_correction_mv=10.0, _ljp_already_applied=True
    )
    pp_raw = phase_plane_analysis_wrapper(
        v, t, fs, spike_threshold=-30.0, ljp_correction_mv=0.0, _ljp_already_applied=False
    )
    np.testing.assert_allclose(pp_once["metrics"]["threshold_v"], pp_raw["metrics"]["threshold_v"], rtol=1e-12)


def test_bug07_single_channel_idealization_does_not_fabricate_cross_sweep_transitions():
    """BUG-07: Concatenating sweeps with different states at sweep boundaries must not invent transitions."""
    fs = 10_000.0
    t = np.arange(1000, dtype=float) / fs
    sweep_closed = np.zeros_like(t)
    sweep_open = np.full_like(t, -5.0)  # Entirely open sweep, zero internal transitions
    res = analyze_single_channel_patch(
        [sweep_closed, sweep_open, sweep_closed],
        t,
        fs,
        baseline_start_s=0.0,
        baseline_end_s=0.0,
        filter_cutoff_hz=2000.0,
    )
    # 3 sweeps of 1000 samples (100 ms each): [closed, open, closed] -> exactly 3 independent runs, 1 open run
    assert list(res["_raw_arrays"]["state_level"]) == [0, 1, 0]
    np.testing.assert_allclose(res["_raw_arrays"]["dwell_time_ms"], [100.0, 100.0, 100.0])
    assert np.isclose(res["po_estimate"], 1.0 / 3.0, atol=1e-2)


def test_bug08_bug15_comb_filter_60hz_at_20khz_and_signal_hygiene():
    """BUG-08 & BUG-15: 60 Hz comb filter works at 20 kHz, rejects bad Q, checks NaN traces, and blanks cleanly."""
    fs = 20_000.0
    t = np.arange(int(fs * 1.0), dtype=float) / fs
    clean_17hz = np.sin(2.0 * np.pi * 17.0 * t)
    hum = 0.8 * np.sin(2.0 * np.pi * 60.0 * t) + 0.5 * np.sin(2.0 * np.pi * 180.0 * t)
    filtered = comb_filter(clean_17hz + hum, freq=60.0, Q=30.0, fs=fs)
    mid = slice(2000, 18000)
    rms_err = float(np.sqrt(np.mean((filtered[mid] - clean_17hz[mid]) ** 2)))
    assert rms_err < 0.08

    safe_notch = multi_harmonic_notch(clean_17hz, fundamental_hz=60.0, fs=fs, Q=0.0)
    assert np.all(np.isfinite(safe_notch))
    nan_freq_notch = multi_harmonic_notch(clean_17hz, fundamental_hz=float("nan"), fs=fs, Q=30.0)
    np.testing.assert_allclose(nan_freq_notch, clean_17hz)

    nan_trace = clean_17hz.copy()
    nan_trace[50] = np.nan
    qc = check_trace_quality(nan_trace, fs)
    assert qc["is_good"] is False

    ramp = np.array([0.0, 10.0, 999.0, 999.0, 40.0, 50.0], dtype=float)
    t_small = np.arange(6, dtype=float)
    blanked = blank_artifact(ramp, t_small, onset_time=2.0, duration_ms=1500.0, method="linear")
    np.testing.assert_allclose(blanked, [0.0, 10.0, 20.0, 30.0, 40.0, 50.0])


def test_bug10_ion_channel_warnings_promotion_and_zero_valence_guard():
    """BUG-10: Ion-channel wrappers expose top-level warnings and z_ion=0 returns error without crashing."""
    v = np.linspace(-80.0, 40.0, 7)
    i_pa = np.zeros_like(v)
    ghk = fit_boltzmann_ghk_current(v, i_pa, z_ion=0)
    assert "error" in ghk

    fs = 10_000.0
    t = np.arange(2000, dtype=float) / fs
    flat_trials = [np.zeros_like(t) for _ in range(5)]
    cmd_trials = [np.full_like(t, -80.0 + 20.0 * k) for k in range(5)]
    res = run_ion_activation_wrapper(
        flat_trials,
        t,
        fs,
        response_start_s=0.02,
        response_end_s=0.15,
        _command_trials=cmd_trials,
        _command_units="mV",
    )
    assert isinstance(res.get("warnings"), list)


def test_bug12_vc_capacitance_total_peak_sag_guard_and_train_window_clipping():
    """BUG-12: VC capacitance uses total peak |dI(0+) + Iss|, sag guards depol steps, train clips spikes."""
    fs = 50_000.0
    t = np.arange(15_000, dtype=float) / fs
    # True circuit: dV = -10 mV, Rs = 10 MOhm, Rm = 10 MOhm -> I(0+) = -1000 pA, Iss = -500 pA, dI = -500 pA
    tau_s = 0.002
    im = np.zeros_like(t)
    mask = t >= 0.05
    ts = t[mask] - 0.05
    im[mask] = -500.0 - 500.0 * np.exp(-ts / tau_s)
    cap = calculate_capacitance_vc(
        im,
        t,
        (0.005, 0.045),
        (0.05, 0.25),
        -10.0,
    )
    assert cap is not None
    assert np.isclose(cap["series_resistance_mohm"], 10.0, rtol=0.05)

    depol = np.full(5000, -65.0)
    depol[1000:4000] = -45.0
    t5 = np.arange(5000, dtype=float) / 10_000.0
    sag = calculate_sag_ratio(depol, t5, (0.0, 0.08), (0.10, 0.25), (0.30, 0.39))
    assert sag is None or np.isnan(sag["sag_ratio"])

    v_spiking = np.full(10_000, -65.0)
    t10 = np.arange(10_000, dtype=float) / 10_000.0
    for spk_t in (0.10, 0.30, 0.50, 0.85):
        s0 = int(spk_t * 10_000)
        el = t10[s0:] - spk_t
        v_spiking[s0:] += 90.0 * np.exp(-((el - 0.0007) ** 2) / (2.0 * 0.00028**2))
    td = run_train_dynamics_wrapper(
        v_spiking,
        t10,
        10_000.0,
        spike_threshold=-20.0,
        action_potential_times=[0.10, 0.30, 0.50, 0.85],
        analysis_start_s=0.20,
        analysis_end_s=0.60,
    )
    assert td["metrics"]["spike_count"] == 2


def test_bug11_bug13_overlapping_template_subtraction_and_positive_event_amplitudes():
    """BUG-11 & BUG-13: Overlapping template windows subtract cumulatively and threshold amplitudes align."""
    trace_up = np.full((1, 200), 10.0, dtype=float)
    tmpl_short = np.full((30, 2), 3.0, dtype=float)
    tmpl_final = np.full((61, 2), 3.0, dtype=float)
    out = _subtract_templates_from_upsampled(
        trace_up,
        ranges=[(10, 40)],
        tp_per_ev=12,
        pre_peak_up=0,
        peak_locs=np.array([10, 25]),
        templates_short=tmpl_short,
        templates_final=tmpl_final,
        n_stim=2,
    )
    # Overlap region [25..40) must have BOTH templates subtracted: 10 - 3 - 3 = 4.0
    np.testing.assert_allclose(out[0, 25:40], 4.0)
    np.testing.assert_allclose(out[0, 10:25], 7.0)

    fs = 10_000.0
    t = np.arange(10_000, dtype=float) / fs
    y = np.zeros_like(t)
    for ev_t in (0.20, 0.50, 0.80):
        idx = int(ev_t * fs)
        el = t[idx:] - ev_t
        y[idx:] -= 25.0 * (np.exp(-el / 0.012) - np.exp(-el / 0.0015))
    ev = run_event_detection_threshold_wrapper(
        y, t, fs, threshold=5.0, direction="negative", baseline_mode="Individual (Pre-Event)"
    )
    amps = np.asarray(ev["metrics"]["event_amplitudes"], dtype=float)
    local_amps = np.asarray(ev["metrics"]["event_local_amplitudes"], dtype=float)
    ev_times = np.asarray(ev["metrics"]["event_times"], dtype=float)
    assert len(amps) == len(local_amps) == len(ev_times) == 3
    assert np.all(local_amps > 0.0) and np.all(amps < 0.0)


def test_bug16_bug17_data_model_core_purity_and_greek_mu_units():
    """BUG-16 & BUG-17: Empty trial average returns None, close sets _closed, Greek mu resolves, core has zero Qt."""
    ch = Channel("0", "Vm", "mV", 10_000.0, [np.ones(100)])
    assert ch.get_averaged_data([]) is None
    rec = Recording(Path("test.abf"))
    rec.close()
    assert rec._closed is True
    assert canonical_unit_and_scale("\u03bcV") == ("mV", 1e-3)
    assert canonical_unit_and_scale("\u03bcA") == ("pA", 1e6)
    assert canonical_unit_and_scale("nV") == ("mV", 1e-6)

    err_src = (REPO_ROOT / "src" / "synaptipy" / "core" / "error_handler.py").read_text(encoding="utf-8")
    tree = ast.parse(err_src)
    imported_roots = {
        (node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module
    } | {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert "PySide6" not in imported_roots


def test_bug18_bug19_axon_3tuple_dac_scaling_and_heka_cp1252_micro_units():
    """BUG-18 & BUG-19: Axon read_raw_protocol 3-tuple rescales V->mV and HEKA cp1252 0xB5 preserves micro units."""
    seg0_dac0 = np.array([0.0, -0.070, -0.070], dtype=float)  # Volts
    fake_reader = MagicMock()
    fake_reader.read_raw_protocol.return_value = ([[seg0_dac0]], ["Cmd 0"], ["V"])
    rec_dac = Recording(Path("axon_dac.abf"))
    ch_dac = Channel("0", "Im", "pA", 10_000.0, [np.zeros(3)])
    rec_dac.channels = {"0": ch_dac}
    adapter = NeoAdapter()
    adapter._populate_command_signals(fake_reader, [ch_dac], rec_dac, lazy=False)
    assert ch_dac.current_units == "mV"
    np.testing.assert_allclose(ch_dac.current_data_trials[0], [0.0, -70.0, -70.0])

    assert _cstr(b"\xb5A\x00") == "\xb5A"
    assert _cstr(b"\xb5V\x00") == "\xb5V"
    q_ua = _resolve_heka_pq_unit("\xb5A")
    q_nv = _resolve_heka_pq_unit("nV")
    assert float((1.0 * q_ua).rescale("A").magnitude) == pytest.approx(1e-6)
    assert float((1.0 * q_nv).rescale("V").magnitude) == pytest.approx(1e-9)


def test_bug24_datacache_pinned_protection_large_ndarray_hash_and_monotonic_uid(tmp_path):
    """BUG-24 & BUG-43: Pinned recordings survive stale DataCache hits, large ndarrays hash, UIDs are unique."""
    cache = DataCache.get_instance()
    cache.clear()
    f = tmp_path / "pinned.abf"
    f.write_bytes(b"ABF2_V1")

    rec = Recording(f)
    rec.channels = {"0": Channel("0", "Vm", "mV", 10_000.0, [np.ones(64)])}
    cache.put(f, rec)
    with cache.pinned(rec):
        f.write_bytes(b"ABF2_V2_MODIFIED_ON_DISK")
        assert cache.get(f) is None
        # Pinned recording's live data_trials must NOT have been wiped while worker holds pin!
        assert len(rec.channels["0"].data_trials) == 1
        assert rec.channels["0"].get_data(0) is not None

    a = np.zeros(5000, dtype=float)
    b = np.zeros(5000, dtype=float)
    b[2500] = 1.0  # Middle index invisible to NumPy's >1000-element str() ellipsis
    assert pipeline_signature({"ref": a}) != pipeline_signature({"ref": b})

    r1 = Recording(Path("a.abf"))
    r2 = Recording(Path("b.abf"))
    assert get_object_cache_uid(r1) != get_object_cache_uid(r2)


def test_bug25_bug27_bug28_bug29_bug30_exporter_integrity(tmp_path):
    """BUG-25, 27, 28, 29, 30: NWB cross-file filter, multi-protocol CSV UTF-8, XLSX XML/int64, PlotExporter SVG Z."""
    rec_cell3 = Recording(tmp_path / "cell_3.abf")
    rows = [
        {"source_file_path": str(tmp_path / "cell_1.abf"), "analysis_type": "RMP", "rmp": -62.0},
        {"source_file_path": str(tmp_path / "cell_3.abf"), "analysis_type": "RMP", "rmp": -68.0},
    ]
    filtered = NWBExporter._filter_analysis_rows_for_recording(rec_cell3, rows)
    assert len(filtered) == 1 and filtered[0]["rmp"] == -68.0

    rec_proto = Recording(Path(str(tmp_path / "exp.dat") + "::Group1_IV"))
    rec_proto.channels = {"0": Channel("0", "ROI", "\u0394F/F", 100.0, [np.array([0.1, 0.2, 0.3])])}
    out_dir = tmp_path / "csv_out"
    CSVExporter().export_recording(rec_proto, out_dir)
    written = list(out_dir.glob("*.csv"))
    assert len(written) == 1 and "Group1_IV" in written[0].name
    assert "\u0394F/F" in written[0].read_text(encoding="utf-8")

    import pandas as pd

    xlsx_path = tmp_path / "audit.xlsx"
    big_int = (1 << 53) + 7
    df_xlsx = pd.DataFrame([{"bad_str": "ok\ud800\ufffetext", "arr1": np.array([0.125]), "big_id": big_int}])
    write_dataframe_to_xlsx(df_xlsx, xlsx_path, sheet_name="Summary\tTab")
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert str(big_int) in sheet_xml
    assert "[0.125]" in sheet_xml

    import xml.dom.minidom as minidom

    dom = minidom.parseString('<svg><path d="M 10,20 L 30,40 L600,400Z"/></svg>')
    _strip_svg_closepath_tokens(dom)
    cleaned_d = dom.getElementsByTagName("path")[0].getAttribute("d")
    assert "M" in cleaned_d and "L" in cleaned_d and "Z" not in cleaned_d


def test_bug31_plugin_manager_never_injects_untrusted_plugin_dir_on_sys_path(tmp_path, monkeypatch):
    """BUG-31: Declined or untrusted user plugin directory must never remain on sys.path."""
    fake_user_dir = tmp_path / "untrusted_plugins"
    fake_user_dir.mkdir()
    (fake_user_dir / "evil_shadow.py").write_text("raise RuntimeError('MUST NOT RUN')\n", encoding="utf-8")
    monkeypatch.setattr("synaptipy.application.plugin_manager.PLUGIN_DIR", fake_user_dir)
    sys.path.insert(0, str(fake_user_dir))

    PluginManager.load_plugins(require_explicit_trust=True, _force_enabled=True)
    assert str(fake_user_dir) not in sys.path


def test_bug32_bug33_bug36_headless_sandbox_multisweep_and_si_preview(tmp_path):
    """BUG-32, 33, 36: Headless sandbox guards writes/parents, preserves >16 sweeps, and keeps SI trace preview."""
    ws = HeadlessWorkspace(allowed_roots=None)
    ws._authorized_write_dirs.clear()
    missing_dir = tmp_path / "unopened_secret_dir"
    missing_dir.mkdir()
    with pytest.raises((FileNotFoundError, SynaptipyFileNotFoundError)):
        ws.open_recording(missing_dir / "ghost.abf")
    assert missing_dir.resolve(strict=False) not in ws._authorized_write_dirs
    with pytest.raises(PermissionError):
        ws._validate_path(missing_dir / "pwn.csv", must_exist=False, for_write=True)

    ws_scoped = HeadlessWorkspace(allowed_roots=[tmp_path])
    with pytest.raises(PermissionError):
        ws_scoped._validate_path(tmp_path / "overwrite.py", must_exist=False, for_write=True)

    # 20-sweep SI picoampere recording in Amperes (-25 pA = -2.5e-11 A)
    rec_path = tmp_path / "twenty_sweeps.abf"
    rec_path.write_bytes(b"ABF2")
    rec = Recording(rec_path)
    rec.sampling_rate = 10_000.0
    t = np.arange(1000, dtype=float) / 10_000.0
    sweeps_v = [np.full_like(t, -60.0 - float(k)) for k in range(20)]
    sweeps_si_a = [np.full_like(t, -2.5e-11 * (k + 1)) for k in range(20)]
    rec.channels = {
        "0": Channel("0", "Vm", "mV", 10_000.0, sweeps_v),
        "1": Channel("1", "Im_SI", "A", 10_000.0, sweeps_si_a),
    }
    ws_scoped._neo_adapter = MagicMock(read_recording=lambda *a, **kw: rec)
    opened = ws_scoped.open_recording(rec_path)
    rec_id = opened["recording_id"]

    preview = ws_scoped.get_trace_preview(rec_id, channel_id="1", trial_index=0, max_points=20)
    assert any(val != 0.0 for val in preview["data"])
    assert np.isclose(preview["data"][0], -2.5e-11, rtol=1e-3)

    run_out = ws_scoped.run_analysis(
        rec_id, "rmp_analysis", scope="all_trials", channel_id="0", params={"baseline_start": 0.0, "baseline_end": 0.05}
    )
    per_trial = run_out["metrics"]["per_trial_metrics"]
    assert isinstance(per_trial, list) and len(per_trial) == 20


def test_bug37_bug38_bug39_cli_methods_generator_and_templates(tmp_path):
    """BUG-37, 38, 39: CLI exit code/flag preservation, MethodsGenerator citations/defaults, Template safety."""
    bad_cfg = tmp_path / "pipe.json"
    bad_cfg.write_text('[{"analysis": "nonexistent_xyz_analysis", "scope": "first_trial"}]', encoding="utf-8")
    dummy_abf = tmp_path / "dummy.abf"
    dummy_abf.write_bytes(b"NOT_AN_ABF")
    out_csv = tmp_path / "out.csv"
    rc = batch_cli_main(
        ["--trust-user-plugins", "run", str(dummy_abf), "--pipeline", str(bad_cfg), "--output", str(out_csv)]
    )
    assert rc == 1

    prose = MethodsGenerator().generate_methods_paragraph(
        [
            {"name": "Firing Dynamics", "parameters": {}},
            {"name": "Spike Detection", "parameters": None},
        ],
        n_recordings=2,
        n_cells=0,
    )
    assert "from 0 cells" not in prose
    assert "Hamill et al., 1981" not in prose
    assert "Firing Dynamics" in prose

    mgr = ParameterTemplateManager(template_dir=tmp_path / "tpls")
    mgr.save_template("I/V", {"flag": np.bool_(False)}, analysis_type="iv_curve_analysis")
    mgr.save_template("I:V", {"flag": np.bool_(True)}, analysis_type="rin_analysis")
    t1 = mgr.load_template("I/V")
    t2 = mgr.load_template("I:V")
    assert t1 is not None and t2 is not None
    assert t1["flag"] is False
    assert t2["flag"] is True
    fs_tpl = next(tp for tp in mgr.get_builtin_templates() if tp["name"] == "Fast-Spiking Interneurons")
    assert "fahp_start_ms" in fs_tpl["parameters"] and "fahp_end_ms" in fs_tpl["parameters"]


def test_bug46_bug47_screenshot_cleanup_and_anchored_version_bump(tmp_path):
    """BUG-46 & BUG-47: _remove_stale deletes uncaptured managed PNGs; bump_version anchors Synaptipy refs only."""
    spec_cap = importlib.util.spec_from_file_location(
        "capture_screenshots", REPO_ROOT / "scripts" / "capture_screenshots.py"
    )
    cap_mod = importlib.util.module_from_spec(spec_cap)
    spec_cap.loader.exec_module(cap_mod)

    shots_dir = tmp_path / "shots"
    shots_dir.mkdir()
    stale = shots_dir / "offline_help_window.png"
    fresh = shots_dir / "plot_export_dialog.png"
    stale.write_bytes(b"PNG")
    fresh.write_bytes(b"PNG")
    cap_mod._remove_stale(shots_dir, ["plot_export_dialog.png"])
    assert not stale.exists()
    assert fresh.exists()

    spec_bump = importlib.util.spec_from_file_location("bump_version", REPO_ROOT / "scripts" / "bump_version.py")
    bump_mod = importlib.util.module_from_spec(spec_bump)
    spec_bump.loader.exec_module(bump_mod)

    readme = tmp_path / "README.md"
    readme.write_text(
        "Install Synaptipy_Setup_1.0.0.exe or Synaptipy_1.0.0_macOS_arm64.dmg.\n"
        "Requires some_dep>=1.0.0 and DOI 10.5281/zenodo.1.0.0.\n",
        encoding="utf-8",
    )
    bump_mod.ROOT = tmp_path
    bump_mod._replace_synaptipy_version_refs(readme, "1.0.0", "1.0.1")
    updated = readme.read_text(encoding="utf-8")
    assert "Synaptipy_Setup_1.0.1.exe" in updated
    assert "Synaptipy_1.0.1_macOS_arm64.dmg" in updated
    assert "some_dep>=1.0.0" in updated
    assert "10.5281/zenodo.1.0.0" in updated
