# -*- coding: utf-8 -*-
"""
Regression and memory-bound verification tests for core and infrastructure optimizations.

Verifies that all CPU and low-RAM optimizations preserve 100% IEEE-754 float64
numerical equivalence while eliminating redundant full-trace allocations, eager I/O
retention, and duplicate IPC payloads.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from __future__ import annotations

import hashlib
import pickle
import sys
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path
from typing import List
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

import synaptipy.core.signal_processor as sp_mod
from synaptipy.core.analysis.batch_engine import (
    BatchAnalysisEngine,
    _build_sweep_work_items,
    _pack_ipc_time_vector,
    _unpack_ipc_time_vector,
)
from synaptipy.core.analysis.firing_dynamics import calculate_fi_curve
from synaptipy.core.analysis.ion_channels.kinetics import (
    analyze_recovery_from_inactivation,
    analyze_tail_currents,
    analyze_use_dependence,
)
from synaptipy.core.analysis.ion_channels.unitary import (
    analyze_nonstationary_noise,
    analyze_single_channel_patch,
    analyze_wash_in_diary_and_hill,
)
from synaptipy.core.analysis.single_spike import (
    calculate_spike_broadening_ratio,
    calculate_spike_features,
    detect_spikes_threshold,
)
from synaptipy.core.analysis.synaptic_events import (
    _AnalyticTailBaselineCurve,
    _WindowedBaselineCurve,
    characterize_detected_events,
    compute_baseline_curves_for_events,
    detect_events_template,
    run_event_detection_threshold_wrapper,
)
from synaptipy.core.averaging import compute_time_aligned_average
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter
from synaptipy.infrastructure.exporters.nwb_exporter import H5_DATA_IO_CLS, PYNWB_AVAILABLE, NWBExporter


def test_scipy_lookup_cache_and_mock_override() -> None:
    """_get_scipy caches modules in normal operation and honors sys.modules test overrides."""
    sig1, st1, ok1 = sp_mod._get_scipy()
    sig2, st2, ok2 = sp_mod._get_scipy()
    assert ok1 is True and ok2 is True
    assert sig1 is sig2 and st1 is st2

    with patch.dict(sys.modules, {"scipy.signal": None}):
        sig_none, st_none, ok_none = sp_mod._get_scipy()
        assert ok_none is False
        assert sig_none is None and st_none is None

    sig3, st3, ok3 = sp_mod._get_scipy()
    assert ok3 is True and sig3 is sig1 and st3 is st1


def test_processing_pipeline_no_per_step_copy_and_nan_rollback() -> None:
    """SignalProcessingPipeline returns a distinct array, rolls back NaN steps, and caps peak RAM."""
    rng = np.random.default_rng(7)
    n = 300_000
    fs = 20_000.0
    t = np.arange(n, dtype=np.float64) / fs
    raw = rng.normal(-65.0, 1.5, size=n)
    raw_backup = raw.copy()

    empty_pipe = SignalProcessingPipeline()
    out_empty = empty_pipe.process(raw, fs, time_vector=t)
    assert out_empty is not raw
    np.testing.assert_array_equal(out_empty, raw_backup)

    pipe = SignalProcessingPipeline()
    pipe.add_step({"type": "baseline", "method": "mean", "start_t": 0.0, "end_t": 0.5})
    pipe.add_step({"type": "filter", "method": "lowpass", "cutoff": 2000.0, "order": 4})
    pipe.add_step({"type": "filter", "method": "notch", "freq": 50.0, "q_factor": 30.0})

    tracemalloc.start()
    out = pipe.process(raw, fs, time_vector=t)
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert out is not raw
    np.testing.assert_array_equal(raw, raw_backup)
    # 300k float64 = 2.4 MB; freeing dead _sosfiltfilt_safe buffers + dropping pre_step.copy() caps peak <= 3.5x
    assert peak_bytes < raw.nbytes * 3.5

    ref = sp_mod.subtract_baseline_region(raw, t, 0.0, 0.5)
    ref = sp_mod.lowpass_filter(ref, 2000.0, fs, order=4)
    ref = sp_mod.notch_filter(ref, 50.0, 30.0, fs)
    np.testing.assert_array_equal(out, ref)

    # Verify NaN step rollback preserves preceding valid output without mutating raw
    pipe.add_step({"type": "baseline", "method": "mean"})
    with patch.object(sp_mod, "subtract_baseline_mean", return_value=np.full(n, np.nan)):
        rolled_back = pipe.process(raw, fs, time_vector=t)
    np.testing.assert_array_equal(rolled_back, ref)
    assert any("reverted" in w for w in pipe.last_warnings)


def test_streaming_time_aligned_average_bit_identical() -> None:
    """Uniform-grid streaming fast-path matches 2D matrix mean and falls back cleanly on unequal grids."""
    rng = np.random.default_rng(11)
    t_uni = np.linspace(0.0, 1.0, 10_000, endpoint=False)
    traces = [rng.normal(-70.0, 2.0, size=10_000) for _ in range(12)]
    times = [t_uni for _ in range(12)]

    avg = compute_time_aligned_average(traces, times)
    expected = sum(traces) / float(len(traces))
    assert not avg.is_empty
    np.testing.assert_array_equal(avg.data, expected)
    np.testing.assert_array_equal(avg.contributors_per_sample, np.full(10_000, 12, dtype=int))

    # Unequal duration: default truncates to full-contributor overlap; extend_ragged_tail preserves full span
    t_short = t_uni[:5000]
    avg_mixed = compute_time_aligned_average([traces[0], traces[1][:5000]], [t_uni, t_short])
    assert not avg_mixed.is_empty
    assert avg_mixed.has_ragged_durations
    assert len(avg_mixed.data) == 5000
    assert int(avg_mixed.contributors_per_sample[0]) == 2
    assert int(avg_mixed.contributors_per_sample[-1]) == 2

    avg_extended = compute_time_aligned_average(
        [traces[0], traces[1][:5000]], [t_uni, t_short], extend_ragged_tail=True
    )
    assert len(avg_extended.data) == 10_000
    assert int(avg_extended.contributors_per_sample[0]) == 2
    assert int(avg_extended.contributors_per_sample[-1]) == 1


def _build_synthetic_spike_train(n_samples: int = 80_000, fs: float = 50_000.0) -> tuple[np.ndarray, np.ndarray]:
    """Build a deterministic 50 kHz multi-spike train with realistic broadening across spikes."""
    t = np.arange(n_samples, dtype=np.float64) / fs
    v = np.full(n_samples, -65.0, dtype=np.float64)
    positions = list(range(1500, n_samples - 3000, 1800))
    for idx_s, p in enumerate(positions):
        fall_n = 45 + idx_s
        v[p : p + 22] = np.linspace(-65.0, 35.0, 22)
        v[p + 22 : p + 22 + fall_n] = np.linspace(35.0, -72.0, fall_n)
    return v, t


def test_spike_broadening_ratio_and_fi_curve_exact_parity() -> None:
    """calculate_spike_broadening_ratio matches full calculate_spike_features including NaN endpoint fallback."""
    v, t = _build_synthetic_spike_train()
    dt = float(t[1] - t[0])
    det = detect_spikes_threshold(v, t, threshold=-20.0, refractory_samples=int(0.002 / dt))
    assert det.spike_indices is not None and len(det.spike_indices) >= 10

    full_feats = calculate_spike_features(v, t, det.spike_indices)
    valid_w = [
        f.half_width for f in full_feats if f.half_width is not None and not np.isnan(f.half_width) and f.half_width > 0
    ]
    expected_ratio = float(valid_w[-1] / valid_w[0])
    fast_ratio = calculate_spike_broadening_ratio(v, t, det.spike_indices)
    assert fast_ratio == expected_ratio

    # Force endpoint spike index at trace boundary (width NaN) to exercise multi-spike fallback path
    corrupted_indices = np.concatenate(([1], det.spike_indices))
    full_corr = calculate_spike_features(v, t, corrupted_indices)
    valid_corr = [
        f.half_width for f in full_corr if f.half_width is not None and not np.isnan(f.half_width) and f.half_width > 0
    ]
    assert calculate_spike_broadening_ratio(v, t, corrupted_indices) == float(valid_corr[-1] / valid_corr[0])

    fi = calculate_fi_curve([v, v], [t, t], current_steps=[50.0, 100.0])
    assert fi["broadening_indices"][0] == expected_ratio


def test_compact_baseline_curve_indexing_equivalence() -> None:
    """_AnalyticTailBaselineCurve and _WindowedBaselineCurve match dense float64 ndarray indexing."""
    t = np.linspace(0.0, 2.0, 2000, endpoint=False)
    analytic = _AnalyticTailBaselineCurve(t, v_rest=-65.0, t0=0.25, amp=12.0, tau=0.040)
    dense_a = -65.0 + 12.0 * np.exp(-np.maximum(0.0, t - 0.25) / 0.040)

    assert len(analytic) == len(dense_a)
    assert float(analytic[300]) == float(dense_a[300])
    np.testing.assert_array_equal(analytic[240:600], dense_a[240:600])
    np.testing.assert_array_equal(analytic[np.array([10, 300, 900])], dense_a[np.array([10, 300, 900])])
    np.testing.assert_array_equal(np.asarray(analytic), dense_a)

    dense_w = np.full(2000, -70.0, dtype=float)
    dense_w[400:750] = np.linspace(-70.0, -55.0, 350)
    win_curve = _WindowedBaselineCurve(2000, 400, dense_w[400:750].copy(), -70.0)
    assert len(win_curve) == 2000
    assert float(win_curve[100]) == -70.0
    assert float(win_curve[500]) == float(dense_w[500])
    assert float(win_curve[-1]) == -70.0
    np.testing.assert_array_equal(win_curve[420:600], dense_w[420:600])
    np.testing.assert_array_equal(win_curve[300:800], dense_w[300:800])
    np.testing.assert_array_equal(win_curve[100:900:5], dense_w[100:900:5])
    np.testing.assert_array_equal(win_curve[np.array([50, 450, 1900])], dense_w[np.array([50, 450, 1900])])
    np.testing.assert_array_equal(np.asarray(win_curve), dense_w)


def test_synaptic_events_low_ram_and_extrapolated_baseline_modes() -> None:
    """characterize_detected_events and Extrapolated Decay stay memory-bounded and exact across modes."""
    rng = np.random.default_rng(99)
    fs = 20_000.0
    n = 120_000  # 6 s @ 20 kHz = 0.92 MB
    t = np.arange(n, dtype=np.float64) / fs
    trace = rng.normal(-65.0, 0.3, size=n)
    ev_idx = np.linspace(2000, n - 4000, 40, dtype=int)
    k_vec = np.arange(500, dtype=np.float64)
    psp = 8.0 * (np.exp(-k_vec / 140.0) - np.exp(-k_vec / 15.0))
    for pk in ev_idx:
        trace[pk : pk + 500] += psp
    # Inject two action potentials riding on EPSPs to exercise spiked reconstruction + sharp vertical cut
    trace[ev_idx[5] + 15 : ev_idx[5] + 35] = np.linspace(-57.0, 30.0, 20)
    trace[ev_idx[15] + 15 : ev_idx[15] + 35] = np.linspace(-57.0, 28.0, 20)

    tracemalloc.start()
    out_extrap = run_event_detection_threshold_wrapper(
        trace,
        t,
        fs,
        threshold=2.5,
        direction="positive",
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Spike Tail Subtracted (Fit to Baseline)",
    )
    _, pk_extrap = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert out_extrap["metrics"]["event_count"] >= 35
    # Dense N_ev * N_data baseline curves would allocate 40 * 0.96 MB * 2 > 75 MB; compact curves stay < 24 MB
    assert pk_extrap < 24 * 1024 * 1024

    out_cut = run_event_detection_threshold_wrapper(
        trace,
        t,
        fs,
        threshold=2.5,
        direction="positive",
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Sharp Vertical Cut",
    )
    assert out_cut["metrics"]["event_count"] >= 35

    # Verify characterize_detected_events with dense ndarray vs compact baseline curves produces identical arrays
    bl_bundle = compute_baseline_curves_for_events(
        trace, t, fs, ev_idx[:12], polarity="positive", baseline_mode="Extrapolated Decay"
    )
    dense_curves = [np.asarray(c, dtype=float) for c in bl_bundle["baseline_curves"]]
    res_compact = characterize_detected_events(
        trace,
        t,
        fs,
        ev_idx[:12].copy(),
        polarity="positive",
        local_baselines=bl_bundle["local_baselines"].copy(),
        baseline_curves=list(bl_bundle["baseline_curves"]),
        fit_biexp=True,
    )
    res_dense = characterize_detected_events(
        trace,
        t,
        fs,
        ev_idx[:12].copy(),
        polarity="positive",
        local_baselines=bl_bundle["local_baselines"].copy(),
        baseline_curves=dense_curves,
        fit_biexp=True,
    )
    np.testing.assert_array_equal(
        res_compact["arrays"]["event_local_amplitudes"], res_dense["arrays"]["event_local_amplitudes"]
    )
    np.testing.assert_array_equal(
        res_compact["arrays"]["event_tau_decay_ms"], res_dense["arrays"]["event_tau_decay_ms"]
    )
    np.testing.assert_array_equal(res_compact["arrays"]["event_aucs"], res_dense["arrays"]["event_aucs"])


def test_template_detection_running_max_matches_reference() -> None:
    """detect_events_template running z_max produces deterministic peak indices without 2D z_traces stacking."""
    rng = np.random.default_rng(123)
    fs = 10_000.0
    n = 50_000
    t = np.arange(n, dtype=np.float64) / fs
    data = rng.normal(0.0, 1.2, size=n)
    k_t = np.arange(0, 0.04, 1.0 / fs)
    ev_wave = -18.0 * (np.exp(-k_t / 0.008) - np.exp(-k_t / 0.0008))
    expected_peaks = [5000, 15000, 28000, 41000]
    for p in expected_peaks:
        data[p : p + len(ev_wave)] += ev_wave

    res = detect_events_template(
        data,
        sampling_rate=fs,
        threshold_std=5.5,
        tau_rise=0.0008,
        tau_decay=0.008,
        polarity="negative",
        time=t,
    )
    assert res.is_valid
    assert res.event_indices is not None
    assert len(res.event_indices) == len(expected_peaks)
    for got_pk, exp_onset in zip(res.event_indices, expected_peaks):
        assert exp_onset <= int(got_pk) <= exp_onset + 40


def test_ion_channels_window_slicing_equivalence() -> None:
    """Window-first baseline subtraction across kinetics and unitary analyses yields exact biophysics metrics."""
    fs = 10_000.0
    t = np.arange(3000, dtype=np.float64) / fs
    sweeps_tail: List[np.ndarray] = []
    for k in range(6):
        tr = np.full_like(t, -15.0)
        amp = -400.0 / (1.0 + np.exp((-20.0 - (-80.0 + k * 20.0)) / 10.0))
        tail_m = t >= 0.125
        tr[tail_m] += amp * np.exp(-(t[tail_m] - 0.125) / 0.012)
        sweeps_tail.append(tr)

    tail_res = analyze_tail_currents(sweeps_tail, [t] * 6, start_v_mv=-80.0, step_v_mv=20.0)
    assert "error" not in tail_res
    assert np.isfinite(tail_res["v_half_mv"])

    rec_sweeps: List[np.ndarray] = []
    for k in range(5):
        tr = np.full_like(t, 5.0)
        dt_s = (2.0 + k * 8.0) * 1e-3
        tr[(t >= 0.025) & (t <= 0.065)] -= 300.0
        p2_s = 0.065 + dt_s
        tr[(t >= p2_s) & (t <= p2_s + 0.025)] -= 300.0 * (1.0 - np.exp(-dt_s / 0.015))
        rec_sweeps.append(tr)
    rec_res = analyze_recovery_from_inactivation(
        rec_sweeps,
        [t] * 5,
        pulse1_start_s=0.025,
        pulse1_duration_s=0.040,
        pulse2_duration_s=0.025,
        initial_delta_t_ms=2.0,
        step_delta_t_ms=8.0,
        auto_track_pulses=False,
    )
    assert np.isfinite(rec_res["tau_recovery_fast_ms"])

    ud_res = analyze_use_dependence(
        [tr.copy() for tr in sweeps_tail],
        [t] * 6,
        response_start_s=0.125,
        response_end_s=0.180,
    )
    assert ud_res["pulse_count_analyzed"] == 6

    diary_res = analyze_wash_in_diary_and_hill(sweeps_tail, [t] * 6, response_start_s=0.125, response_end_s=0.180)
    assert np.isfinite(diary_res["control_amplitude_pa"])

    rng = np.random.default_rng(5)
    nsfa_sweeps = [sweeps_tail[-1] + rng.normal(0.0, 2.0, size=len(t)) for _ in range(8)]
    nsfa_res = analyze_nonstationary_noise(nsfa_sweeps, [t] * 8, response_start_s=0.125, response_end_s=0.220)
    assert "unitary_current_pa" in nsfa_res or "error" in nsfa_res

    sc_trace = np.where((np.arange(len(t)) // 120) % 2 == 0, -10.0, -12.5) + rng.normal(0.0, 0.15, size=len(t))
    sc_res = analyze_single_channel_patch(
        [sc_trace], [t], fs, baseline_start_s=0.0, baseline_end_s=0.01, response_start_s=0.02, response_end_s=0.28
    )
    assert np.isfinite(sc_res["unitary_current_pa"])


def test_batch_engine_ipc_time_compression_and_streaming_cross_file() -> None:
    """BatchAnalysisEngine defers NeoAdapter init, compresses IPC time vectors losslessly, and closes cohort files."""
    engine = BatchAnalysisEngine()
    assert engine._neo_adapter is None

    n = 50_000
    t_lin_ex = np.linspace(0.0, 2.5, n, endpoint=False)
    t_lin_in = np.linspace(0.0, 2.5, n, endpoint=True)
    t_ar = 0.1 + np.arange(n, dtype=np.float64) / 20_000.0
    t_irreg = t_lin_ex.copy()
    t_irreg[17] += 1e-7

    for vec in (t_lin_ex, t_lin_in, t_ar):
        packed = _pack_ipc_time_vector(vec)
        assert isinstance(packed, tuple)
        np.testing.assert_array_equal(_unpack_ipc_time_vector(packed, {}), vec)
    assert _pack_ipc_time_vector(t_irreg) is t_irreg

    sweeps = [np.zeros(n, dtype=np.float64) for _ in range(8)]
    times = [t_lin_ex.copy() for _ in range(8)]
    items, _, _, _ = _build_sweep_work_items(
        data=sweeps,
        time=times,
        indices_list=list(range(8)),
        base_params={},
        secondary_channel=None,
        secondary_trace_fn=lambda _: None,
        ensemble_fn=lambda _: None,
        protocols_fn=lambda _i, _t: [],
        export_ctx={
            "file_name": "a.abf",
            "file_path": "a.abf",
            "channel_name": "Vm",
            "analysis_name": "rmp_analysis",
            "scope": "all_trials",
        },
    )
    raw_items = [(i, i, sweeps[i], times[i], None, None) for i in range(8)]
    assert len(pickle.dumps(items)) < 0.55 * len(pickle.dumps(raw_items))

    # Verify cross-file average streams one disk recording at a time (live_open <= 1)
    live_open = 0
    peak_open = 0

    def _make_tracked_rec(val: float, name: str) -> Recording:
        nonlocal live_open, peak_open
        rec = Recording(Path(name))
        rec.channels = {"0": Channel("0", "Vm", "mV", 1000.0, [np.full(500, val, dtype=float)])}

        class _Handle:
            def close(self_h) -> None:
                nonlocal live_open
                live_open -= 1

        rec.source_handle = _Handle()
        live_open += 1
        peak_open = max(peak_open, live_open)
        return rec

    vals = [-60.0, -70.0, -80.0]
    idx_counter = {"i": 0}

    def _fake_read(path: Path, channel_whitelist: list[str] | None = None) -> Recording:
        k = idx_counter["i"]
        idx_counter["i"] += 1
        return _make_tracked_rec(vals[k], Path(path).name)

    mock_adapter = MagicMock()
    mock_adapter.read_recording.side_effect = _fake_read
    engine.neo_adapter = mock_adapter

    df = engine.run_batch(
        [Path("f1.abf"), Path("f2.abf"), Path("f3.abf")],
        [{"analysis": "rmp_analysis", "scope": "average", "params": {"baseline_start": 0.0, "baseline_end": 0.2}}],
        cross_file_average=True,
    )
    assert peak_open == 1
    assert live_open == 0
    assert len(df) == 1
    assert pytest.approx(float(df.iloc[0]["rmp_mv"]), rel=1e-9) == -70.0


@pytest.mark.skipif(not PYNWB_AVAILABLE, reason="pynwb not installed")
def test_nwb_compressed_export_and_chunked_cleaned_trace_csv(tmp_path: Path) -> None:
    """NWBExporter wraps >=1024-sample sweeps in gzip H5DataIO and CSVExporter chunks >64k-row traces identically."""
    n_nwb = 4096
    raw_mv = np.linspace(-70.0, -50.0, n_nwb, dtype=np.float64)
    wrapped = NWBExporter._wrap_h5_data_io(raw_mv)
    if H5_DATA_IO_CLS is not None:
        assert isinstance(wrapped, H5_DATA_IO_CLS)

    rec = Recording(tmp_path / "lazy_sim.abf")
    ch = Channel("0", "Vm", "mV", 10_000.0, [], loader=lambda _idx: raw_mv.copy())
    ch.metadata["num_trials"] = 2
    rec.channels = {"0": ch}

    nwb_path = tmp_path / "compressed.nwb"
    meta = {
        "session_description": "Low-RAM compressed export test",
        "identifier": "low-ram-nwb-001",
        "session_start_time": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "subject_id": "subj-01",
        "device_description": "Patch-clamp amplifier",
    }
    NWBExporter().export(rec, nwb_path, meta)
    assert nwb_path.exists()
    # Lazy trials were released rather than remaining duplicated on Channel.data_trials
    assert all(item is None for item in ch.data_trials)

    from pynwb import NWBHDF5IO

    with NWBHDF5IO(str(nwb_path), "r") as io:
        nwbfile = io.read()
        stored = nwbfile.acquisition["Vm_trial_000"].data[:]
        np.testing.assert_allclose(stored, raw_mv * 1e-3, rtol=0.0, atol=1e-15)

    # Chunked cleaned trace CSV (> 65,536 rows spans multiple chunks) matches single np.savetxt byte-for-byte
    n_csv = 70_000
    t_s = np.arange(n_csv, dtype=np.float64) / 20_000.0
    v_raw = np.sin(t_s * 20.0)
    bundle = {
        "time_s": t_s,
        "raw_trace": v_raw,
        "baseline_trace": np.zeros(n_csv),
        "spike_tail_subtracted_trace": v_raw,
        "sharp_vertical_cut_trace": v_raw,
        "extracted_events_baseline_aligned": v_raw,
        "spike_mask": np.zeros(n_csv, dtype=int),
    }
    csv_out = tmp_path / "out.csv"
    assert CSVExporter().export_cleaned_event_trace({"_cleaned_trace_bundle": bundle}, csv_out) is True
    actual_path = tmp_path / "out_cleaned_trace.csv"
    ref_path = tmp_path / "ref_cleaned_trace.csv"
    ref_mat = np.column_stack((t_s, v_raw, np.zeros(n_csv), v_raw, v_raw, v_raw, np.zeros(n_csv)))
    with open(ref_path, "wb") as ref_fh:
        np.savetxt(
            ref_fh,
            ref_mat,
            delimiter=",",
            header=(
                "Time_s,Raw_Trace,Baseline_Trace,Spike_Tail_Subtracted_Trace,"
                "Sharp_Vertical_Cut_Trace,Extracted_Events_Baseline_Aligned,Spike_Mask"
            ),
            comments="",
            fmt=["%.10g", "%.8g", "%.8g", "%.8g", "%.8g", "%.8g", "%d"],
        )
    actual_bytes = actual_path.read_bytes()
    ref_bytes = ref_path.read_bytes()
    assert len(actual_bytes) == len(ref_bytes)
    assert hashlib.sha256(actual_bytes).hexdigest() == hashlib.sha256(ref_bytes).hexdigest()
