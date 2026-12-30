# -*- coding: utf-8 -*-
"""
Biophysical averaging and mathematical regression tests across all 6 core modules,
time-aligned overlap/tail handling, digital TTL event-domain aggregation, and
cross-step waveform guards.
"""

from __future__ import annotations

from pathlib import Path
from typing import List

import numpy as np
import pytest

import synaptipy.core.analysis  # noqa: F401
from synaptipy.application.headless.execution import execute_recording_analysis
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.evoked_responses import (
    calculate_n_pulse_ratio,
    calculate_stimulus_train_stp,
    run_ppr_wrapper,
)
from synaptipy.core.analysis.execution_kernel import (
    aggregate_per_trial_results,
    build_secondary_average_or_ttl,
    enforce_uniform_command_for_waveform_average,
)
from synaptipy.core.analysis.firing_dynamics import (
    analyze_spikes_and_bursts,
    calculate_fi_curve,
)
from synaptipy.core.analysis.ion_channels.conditioning import apply_pn_subpulse_sweeps
from synaptipy.core.analysis.ion_channels.gating import analyze_steady_state_inactivation
from synaptipy.core.analysis.ion_channels.kinetics import analyze_tail_currents
from synaptipy.core.analysis.ion_channels.unitary import (
    analyze_nonstationary_noise,
    analyze_single_channel_patch,
)
from synaptipy.core.analysis.passive_properties import calculate_iv_curve
from synaptipy.core.analysis.preprocessing import subtract_reference_trace
from synaptipy.core.analysis.protocol_averaging import aggregate_ttl_traces
from synaptipy.core.analysis.synaptic_events import (
    characterize_detected_events,
    detect_events_template,
)
from synaptipy.core.averaging import compute_time_aligned_average
from synaptipy.core.data_model import Channel, Recording
from synaptipy.shared.error_handling import AnalysisNotConfigured


def _gaussian_ap(t: np.ndarray, center_s: float, base_mv: float = -65.0, peak_mv: float = 30.0) -> np.ndarray:
    """Synthesize a single crisp action potential waveform on *t*."""
    rel = t - center_s
    up = (peak_mv - base_mv) * np.exp(-0.5 * (np.minimum(rel, 0.0) / 0.0003) ** 2)
    dn = (peak_mv - base_mv) * np.exp(-0.5 * (np.maximum(rel, 0.0) / 0.0005) ** 2)
    ahp = -8.0 * np.exp(-0.5 * ((rel - 0.0022) / 0.0012) ** 2) * (rel > 0.0)
    return np.where(rel <= 0.0, up, dn) + ahp


def test_jittered_spikes_multi_trial_pooled_vs_waveform_average():
    """Jittered multi-trial APs survive pooled 'average' in Headless & Batch, while waveform_average warns."""
    fs = 20000.0
    t = np.arange(0.0, 0.25, 1.0 / fs)
    n_trials = 5
    jitters_s = (0.000, 0.004, 0.008, 0.012, 0.016)
    sweeps: List[np.ndarray] = []
    for jit in jitters_s:
        v = np.full_like(t, -65.0)
        for base_t in (0.05, 0.11, 0.17):
            v = v + _gaussian_ap(t, base_t + jit)
        sweeps.append(v)

    rec = Recording(source_file=Path("/tmp/jittered_spikes.abf"))
    rec.sampling_rate = fs
    rec.channels["0"] = Channel("0", "Vm", "mV", fs, sweeps)

    # Naive waveform average attenuates peaks by 1/5 (~ -46 mV < -20 mV threshold -> 0 spikes)
    wf_mean = np.mean(np.vstack(sweeps), axis=0)
    assert float(np.max(wf_mean)) < -35.0

    # Unified 'average' pools per-trial features and recovers all 15 spikes at full amplitude
    hl = execute_recording_analysis(rec, "spike_detection", "0", scope="average", params={"threshold": -20.0})
    assert hl["public_metrics"]["spike_count"] == 3 * n_trials
    assert hl["public_metrics"]["mean_count_per_trial"] == pytest.approx(3.0)
    assert hl["public_metrics"]["count_sd_per_trial"] == pytest.approx(0.0)
    assert hl["public_metrics"]["overshoot_mv_mean"] == pytest.approx(30.0, abs=1.5)
    assert len(hl["raw_metrics"].get("_aligned_ap_mean_mv", [])) > 10

    engine = BatchAnalysisEngine(max_workers=1)
    df = engine.run_batch([rec], [{"analysis": "spike_detection", "scope": "average", "params": {"threshold": -20.0}}])
    assert len(df) == 1
    assert int(df.iloc[0]["spike_count"]) == 15
    assert float(df.iloc[0]["mean_count_per_trial"]) == pytest.approx(3.0)

    # Explicit opt-in waveform_average runs on the waveform mean and emits the biophysical warning
    wf_res = execute_recording_analysis(
        rec, "spike_detection", "0", scope="waveform_average", params={"threshold": -20.0}
    )
    assert wf_res["public_metrics"]["spike_count"] == 0
    assert any("non-phase-locked" in w for w in wf_res["raw_metrics"].get("_warnings", []))


def test_spontaneous_mepsc_multi_trial_pooled_snr_preservation():
    """Spontaneous non-phase-locked mEPSCs across 8 sweeps are detected per-trial under scope='average'."""
    rng = np.random.default_rng(42)
    fs = 10000.0
    t = np.arange(0.0, 0.50, 1.0 / fs)
    sweeps: List[np.ndarray] = []
    onset_schedule = [0.06, 0.11, 0.17, 0.23, 0.29, 0.35, 0.41, 0.45]
    for k, ev_t in enumerate(onset_schedule):
        tr = rng.normal(0.0, 1.2, size=t.size)
        for shift in (0.0, 0.025):
            t0 = min(0.46, ev_t + shift * ((k % 2) * 2 - 1))
            m = t >= t0
            rel = t[m] - t0
            tr[m] -= 28.0 * 1.45 * (np.exp(-rel / 0.008) - np.exp(-rel / 0.0008))
        sweeps.append(tr)

    rec = Recording(source_file=Path("/tmp/spont_mepsc.abf"))
    rec.sampling_rate = fs
    rec.channels["0"] = Channel("0", "Im", "pA", fs, sweeps)

    params = {"threshold": 12.0, "direction": "negative", "compute_kinetics": True}
    hl = execute_recording_analysis(rec, "event_detection_threshold", "0", scope="average", params=params)
    pub = hl["public_metrics"]
    assert pub["event_count"] == 16
    assert abs(float(pub["mean_amplitude"])) == pytest.approx(28.0, rel=0.20)
    assert np.isfinite(pub["median_amplitude"])
    assert np.isfinite(pub["amplitude_iqr"])
    assert np.isfinite(pub["median_iei_ms"])
    assert np.isfinite(pub["mean_tau_weighted_ms"])


def test_simpsons_paradox_event_weighted_mean_and_huygens_steiner_sd():
    """Pooled per-trial aggregation weights means by event count and computes true pooled population SD."""
    # Trial 0: 1 spike at +45 mV (SD=0); Trial 1: 9 spikes with mean +25 mV and population SD=4 mV
    per_trial = [
        (0, {"spike_count": 1, "overshoot_mean": 45.0, "overshoot_std": 0.0}, 1.0),
        (1, {"spike_count": 9, "overshoot_mean": 25.0, "overshoot_std": 4.0}, 1.0),
    ]
    pooled = aggregate_per_trial_results("spike_detection", per_trial)
    # Exact weighted mean: (1*45 + 9*25) / 10 = 27.0 (NOT unweighted mean 35.0!)
    assert pooled["overshoot_mean"] == pytest.approx(27.0, rel=1e-12)
    # Exact Huygens-Steiner variance: [1*(0 + (45-27)^2) + 9*(16 + (25-27)^2)] / 10 = (324 + 9*20)/10 = 50.4
    assert pooled["overshoot_std"] == pytest.approx(np.sqrt(50.4), rel=1e-12)

    # Train dynamics pools ISIs across trials without subtracting timestamps across t=0 resets
    td_entries = [
        (0, {"spike_count": 3, "isi_ms": [20.0, 20.0], "mean_isi_s": 0.02, "cv": 0.0, "cv2": 0.0, "lv": 0.0}, 0.5),
        (1, {"spike_count": 3, "isi_ms": [40.0, 40.0], "mean_isi_s": 0.04, "cv": 0.0, "cv2": 0.0, "lv": 0.0}, 0.5),
    ]
    td_pooled = aggregate_per_trial_results("train_dynamics", td_entries)
    expected_isis = np.array([0.02, 0.02, 0.04, 0.04])
    assert td_pooled["mean_isi_s"] == pytest.approx(0.03, rel=1e-12)
    assert td_pooled["cv"] == pytest.approx(float(np.std(expected_isis) / np.mean(expected_isis)), rel=1e-12)
    assert td_pooled["cv2"] == pytest.approx(0.0, abs=1e-12)


def test_cross_step_command_guard_and_reference_mean_guard():
    """Refuse single-trace waveform averaging and reference_mean subtraction across stepped protocols."""
    fs = 10000.0
    n = 1000
    t = np.arange(n) / fs
    step_mask = (t >= 0.02) & (t < 0.08)
    sweeps, cmds = [], []
    for amp in (-60.0, 0.0, 60.0):
        v = np.full(n, -65.0)
        v[step_mask] += 0.2 * amp
        c = np.zeros(n)
        c[step_mask] = amp
        sweeps.append(v)
        cmds.append(c)

    rec = Recording(source_file=Path("/tmp/stepped_guard.abf"))
    rec.sampling_rate = fs
    ch = Channel("0", "Vm", "mV", fs, sweeps)
    ch.current_data_trials = cmds
    ch.current_units = "pA"
    rec.channels["0"] = ch

    with pytest.raises(AnalysisNotConfigured, match="stepped protocol"):
        enforce_uniform_command_for_waveform_average(ch, [0, 1, 2], recording=rec, analysis_name="rin_analysis")

    with pytest.raises(AnalysisNotConfigured, match="stepped protocol"):
        execute_recording_analysis(rec, "rin_analysis", "0", scope="average")

    # Pre-step holding command (0 pA in first 10%) is uniform -> rmp_analysis allowed
    rmp_ok = execute_recording_analysis(
        rec, "rmp_analysis", "0", scope="average", params={"baseline_start": 0.0, "baseline_end": 0.015}
    )
    assert rmp_ok["public_metrics"]["rmp_mv"] == pytest.approx(-65.0, abs=1e-9)

    # Distinct holding currents -> even rmp_analysis refuses
    ch.current_data_trials = [np.full(n, -80.0), np.full(n, 0.0), np.full(n, 80.0)]
    with pytest.raises(AnalysisNotConfigured, match="stepped protocol"):
        execute_recording_analysis(rec, "rmp_analysis", "0", scope="average")

    # reference_subtraction mode='reference_mean' refuses stepped reference families
    with pytest.raises(ValueError, match="stepped reference"):
        subtract_reference_trace(sweeps[0], cmds, mode="reference_mean")
    sub_ok = subtract_reference_trace(sweeps[0], sweeps, trial_index=0, mode="sweep_by_sweep")
    np.testing.assert_allclose(sub_ok, 0.0, atol=1e-12)


def test_ragged_sweep_overlap_truncation_vs_baseline_matched_tail():
    """Ragged sweeps truncate to full-contributor overlap by default and C0-match tails when opted in."""
    t_short = np.arange(100) / 1000.0
    t_long = np.arange(200) / 1000.0
    d_short = np.full(100, -60.0)
    d_long = np.full(200, -70.0)

    avg_def = compute_time_aligned_average([d_short, d_long], [t_short, t_long])
    assert len(avg_def.data) == 100
    np.testing.assert_allclose(avg_def.data, -65.0, atol=1e-12)

    avg_ext = compute_time_aligned_average([d_short, d_long], [t_short, t_long], extend_ragged_tail=True)
    assert len(avg_ext.data) == 200
    # Zero DC step jump across the dropout boundary at index 99 -> 100!
    assert abs(float(avg_ext.data[100] - avg_ext.data[99])) < 1e-9
    np.testing.assert_allclose(avg_ext.data, -65.0, atol=1e-9)


def test_digital_ttl_event_domain_aggregation_with_jitter_warning():
    """Jittered 0/5 V TTL pulses preserve crisp binary amplitude at median timestamps instead of smearing."""
    fs = 10000.0
    t = np.arange(0.0, 0.10, 1.0 / fs)
    ttl_sweeps: List[np.ndarray] = []
    for onset_s in (0.0200, 0.0230, 0.0260, 0.0290):
        tr = np.zeros_like(t)
        i0 = int(round(onset_s * fs))
        tr[i0 : i0 + 20] = 5.0
        ttl_sweeps.append(tr)

    # Analog mean smears non-overlapping 2 ms pulses shifted across 9 ms down to 1.25 V (< 2.5 V threshold!)
    assert float(np.max(np.mean(np.vstack(ttl_sweeps), axis=0))) < 2.0

    synth, epochs, warns = aggregate_ttl_traces(ttl_sweeps, [t] * 4, t, threshold=2.5)
    assert len(epochs) == 1
    assert float(np.max(synth)) == pytest.approx(5.0)
    assert set(np.unique(synth)).issubset({0.0, 5.0})
    assert epochs[0] == pytest.approx(0.0245, abs=2e-4)
    assert any("jitter" in w.lower() for w in warns)

    sec_ch = Channel("1", "FrameTTL", "V", fs, ttl_sweeps)
    sec_avg, sec_warns = build_secondary_average_or_ttl(sec_ch, [0, 1, 2, 3], t, param_name="ttl_data")
    assert sec_avg is not None and float(np.max(sec_avg)) == pytest.approx(5.0)
    assert len(sec_warns) >= 1


def test_iv_curve_suprathreshold_spike_excision_and_replicate_step_grouping():
    """calculate_iv_curve excises suprathreshold APs + fAHPs and averages replicate current steps before OLS."""
    fs = 10000.0
    t = np.arange(0.0, 0.40, 1.0 / fs)
    # Replicate steps at -100 pA (x2), -50 pA (x2), 0 pA, and spiking +100 pA
    steps_pa = [-100.0, -100.0, -50.0, -50.0, 0.0, 100.0]
    rin_true_gohm = 0.20  # 200 MOhm -> 20 mV per 100 pA
    data_list: List[np.ndarray] = []
    for k, i_pa in enumerate(steps_pa):
        v = np.full_like(t, -65.0)
        step_m = (t >= 0.05) & (t < 0.35)
        noise_offset = (1.5 if k % 2 == 0 else -1.5) if i_pa in (-100.0, -50.0) else 0.0
        v[step_m] = -65.0 + i_pa * rin_true_gohm + noise_offset
        if i_pa > 50.0:
            # Add repetitive suprathreshold spikes peaking at +35 mV on top of -45 mV plateau
            for sp_t in (0.22, 0.26, 0.30, 0.33):
                v = v + _gaussian_ap(t, sp_t, base_mv=-45.0, peak_mv=35.0)
        data_list.append(v)

    res = calculate_iv_curve(
        data_list,
        [t] * len(data_list),
        current_steps=steps_pa,
        baseline_window=(0.0, 0.04),
        response_window=(0.20, 0.34),
    )
    assert len(res["current_steps"]) == 4
    assert res["current_steps"] == pytest.approx([-100.0, -50.0, 0.0, 100.0])
    assert len(res["spiking_sweep_indices"]) == 1
    # Plateau at +100 pA after spike+fAHP excision stays near -45 mV (within 1.5 mV), giving Rin ~ 200 MOhm
    assert res["steady_state_voltages"][-1] == pytest.approx(-45.0, abs=1.5)
    assert res["rin_aggregate_mohm"] == pytest.approx(200.0, rel=0.04)


def test_fi_curve_uniform_step_rate_and_burst_quiescent_interburst_voltage():
    """F-I uses uniform count/step_duration across 0, 1, >=2 spikes; burst V_interburst guards post-burst AHPs."""
    fs_fi = 10000.0
    t_fi = np.arange(0.0, 0.60, 1.0 / fs_fi)
    # Step duration = 0.5 s; sweeps: 0 spikes (0 pA, x2 replicates), 1 spike (50 pA -> 2 Hz), 3 spikes (100 pA -> 6 Hz)
    sw_0a = np.full_like(t_fi, -65.0)
    sw_0b = np.full_like(t_fi, -65.0)
    sw_1 = np.full_like(t_fi, -65.0) + _gaussian_ap(t_fi, 0.20)
    sw_3 = np.full_like(t_fi, -65.0)
    for st in (0.15, 0.25, 0.35):
        sw_3 = sw_3 + _gaussian_ap(t_fi, st)
    fi = calculate_fi_curve(
        [sw_0a, sw_0b, sw_1, sw_3],
        [t_fi] * 4,
        current_steps=[0.0, 0.0, 50.0, 100.0],
        threshold=-20.0,
        step_duration_s=0.5,
    )
    assert list(fi["current_steps"]) == pytest.approx([0.0, 50.0, 100.0])
    assert list(fi["frequencies"]) == pytest.approx([0.0, 2.0, 6.0])
    assert fi["fi_slope"] == pytest.approx(0.08, rel=1e-6)  # (6 - 2) Hz / (100 - 50) pA = 0.08 Hz/pA
    assert list(fi["instantaneous_isi_frequencies"]) == pytest.approx([0.0, 0.0, 10.0], abs=0.05)

    # Burst trace: 2 bursts with deep -80 mV post-burst AHP lasting 12 ms before -60 mV quiescent plateau
    fs = 10000.0
    t = np.arange(0.0, 0.50, 1.0 / fs)
    v = np.full_like(t, -60.0)
    burst1 = (0.050, 0.058, 0.066)
    burst2 = (0.300, 0.308, 0.316)
    for sp_t in burst1 + burst2:
        v = v + _gaussian_ap(t, sp_t, base_mv=-60.0, peak_mv=30.0)
    # Deep post-burst AHP immediately after burst1 (0.066..0.078 s)
    ahp_mask = (t > 0.067) & (t < 0.079)
    v[ahp_mask] = -82.0
    b_res = analyze_spikes_and_bursts(v, t, fs, threshold=-20.0, max_isi_start=0.015, max_isi_end=0.020, min_spikes=3)
    assert b_res.burst_count == 2
    assert b_res.inter_burst_voltage_mv == pytest.approx(-60.0, abs=0.35)


def test_evoked_synaptic_failures_potency_and_kim_alger_ensemble_ppr():
    """Evoked responses classify sub-noise pulses as 0.0 failures, separate potency, and report ensemble PPR."""
    fs = 10000.0
    t = np.arange(0.0, 0.40, 1.0 / fs)
    rng = np.random.default_rng(123)
    trace = rng.normal(0.0, 0.35, size=t.size)
    onsets = [0.05, 0.12, 0.19, 0.26]
    # Pulses 0 and 2 succeed (-50 pA); pulses 1 and 3 are synaptic failures (pure baseline noise)
    for p_idx in (0, 2):
        m = t >= onsets[p_idx] + 0.002
        rel = t[m] - (onsets[p_idx] + 0.002)
        trace[m] -= 50.0 * 1.44 * (np.exp(-rel / 0.008) - np.exp(-rel / 0.0008))

    npr = calculate_n_pulse_ratio(trace, t, onsets, response_window_ms=25.0, polarity="negative")
    assert npr["amplitudes_corrected"][1] == 0.0
    assert npr["amplitudes_corrected"][3] == 0.0

    stp = calculate_stimulus_train_stp(trace, t, np.asarray(onsets), polarity="negative", response_window_ms=25.0)
    assert stp["failure_count"] == 2
    assert stp["failure_rate"] == pytest.approx(0.5)
    assert stp["mean_potency"] == pytest.approx(50.0, rel=0.10)
    assert stp["mean_response_amplitude"] == pytest.approx(0.5 * stp["mean_potency"], rel=0.05)

    # Kim & Alger (2001) ensemble PPR: variable R1 (20 pA, 100 pA -> mean 60) with constant R2 = 60 pA
    ppr_trials: List[np.ndarray] = []
    ttl_trials: List[np.ndarray] = []
    for r1_amp in (20.0, 100.0):
        im = np.zeros_like(t)
        for st, amp in ((0.05, r1_amp), (0.15, 60.0)):
            m = t >= st + 0.002
            rel = t[m] - (st + 0.002)
            im[m] -= amp * 1.44 * (np.exp(-rel / 0.008) - np.exp(-rel / 0.0008))
        ttl = np.zeros_like(t)
        ttl[int(0.05 * fs) : int(0.052 * fs)] = 5.0
        ttl[int(0.15 * fs) : int(0.152 * fs)] = 5.0
        ppr_trials.append(im)
        ttl_trials.append(ttl)

    ppr_rec = Recording(source_file=Path("/tmp/kim_alger_ppr.abf"))
    ppr_rec.sampling_rate = fs
    ppr_rec.channels["0"] = Channel("0", "Im", "pA", fs, ppr_trials)
    ppr_rec.channels["1"] = Channel("1", "TTL", "V", fs, ttl_trials)

    hl_ppr = execute_recording_analysis(ppr_rec, "paired_pulse_ratio", "0", scope="average", secondary_channel_id="1")
    assert hl_ppr["public_metrics"]["ensemble_ppr_ratio_of_means"] == pytest.approx(1.0, rel=0.03)
    assert hl_ppr["public_metrics"]["mean_ppr_per_trial"] == pytest.approx(1.8, rel=0.05)
    assert "ppr_spurious_facilitation_warning" in hl_ppr["public_metrics"]
    assert callable(run_ppr_wrapper)


def test_synaptic_weighted_tau_medians_and_template_local_baseline():
    """Bi-exponential decay reports amplitude-weighted tau_w; template detector uses local pre-onset baseline."""
    fs = 20000.0
    t = np.arange(0.0, 0.25, 1.0 / fs)
    # Bi-exponential EPSC: A_fast=60, tau_fast=2 ms; A_slow=40, tau_slow=12 ms -> tau_w = 6.0 ms
    tr = np.zeros_like(t)
    t0 = 0.03
    m = t >= t0
    rel = t[m] - t0
    rise = 1.0 - np.exp(-rel / 0.0004)
    decay = 60.0 * np.exp(-rel / 0.002) + 40.0 * np.exp(-rel / 0.012)
    tr[m] = -rise * decay
    pk_idx = np.array([int(np.argmin(tr))], dtype=int)

    char = characterize_detected_events(tr, t, fs, pk_idx, polarity="negative", fit_biexp=True)
    assert char["summary"]["mean_tau_weighted_ms"] == pytest.approx(6.0, rel=0.18)
    assert np.isfinite(char["summary"]["median_local_amplitude"])

    # Drifting DC baseline (-40 pA -> +40 pA slow cosine drift) with a -30 pA EPSC at t=0.14 s
    rng_t = np.random.default_rng(99)
    drifting = -40.0 * np.cos(np.pi * t / float(t[-1])) + rng_t.normal(0.0, 0.25, size=t.size)
    m2 = t >= 0.14
    rel2 = t[m2] - 0.14
    drifting[m2] -= 30.0 * 1.44 * (np.exp(-rel2 / 0.006) - np.exp(-rel2 / 0.0006))
    tmpl_res = detect_events_template(
        drifting, fs, threshold_std=4.5, tau_rise=0.0006, tau_decay=0.006, polarity="negative", time=t
    )
    assert tmpl_res.event_count == 1
    assert abs(float(tmpl_res.mean_amplitude)) == pytest.approx(30.0, rel=0.15)


def test_ion_channels_nsfa_rundown_single_channel_mle_hinf_tail_snr_and_pn():
    """Verify NSFA pair-variance + rundown warning, single-channel MLE, Boltzmann h_inf, tail SNR gate, and P/N."""
    rng = np.random.default_rng(7)
    fs = 20000.0
    t = np.arange(0.0, 0.08, 1.0 / fs)

    # 1. NSFA with 30% rundown: local pair-difference variance avoids parabolic drift inflation & warns
    n_ch_true, i_unit_pa = 60, -1.0
    p_open = np.zeros_like(t)
    m_resp = t >= 0.015
    t_rel = t[m_resp] - 0.015
    p_open[m_resp] = 0.80 * np.exp(-t_rel / 0.015) * (1.0 - np.exp(-t_rel / 0.0008))
    nsfa_sweeps: List[np.ndarray] = []
    for k in range(30):
        scale_k = 1.0 - 0.30 * (k / 29.0)
        n_eff = max(10, int(round(n_ch_true * scale_k)))
        open_k = rng.binomial(n_eff, np.clip(p_open, 0.0, 1.0))
        nsfa_sweeps.append(open_k * i_unit_pa + rng.normal(0.0, 0.35, size=t.size))
    nsfa_res = analyze_nonstationary_noise(
        nsfa_sweeps,
        [t] * 30,
        baseline_start_s=0.0,
        baseline_end_s=0.012,
        response_start_s=0.016,
        response_end_s=0.075,
    )
    assert any("rundown" in w.lower() or "drift" in w.lower() for w in nsfa_res.get("warnings", []))
    assert abs(float(nsfa_res["unitary_current_pa"])) == pytest.approx(1.0, rel=0.35)

    # 2. Single-channel boundary censoring & dead-time MLE
    sc_fs = 10000.0
    sc_t = np.arange(0.0, 2.0, 1.0 / sc_fs)
    # Construct alternating open/closed dwells starting OPEN at t=0 and ending OPEN at t=end (censored!)
    sc_trace = rng.normal(0.0, 0.15, size=sc_t.size)
    sc_trace[:2500] -= 4.0  # Censored start open run (250 ms - huge outlier if not dropped!)
    cursor = 2500
    for d_samp in (35, 42, 38, 45, 34, 40, 36, 44, 37, 41) * 3:
        cursor += 120
        sc_trace[cursor : cursor + d_samp] -= 4.0
        cursor += d_samp
    cursor += 120
    sc_trace[cursor:] -= 4.0  # Censored trailing open run!
    sc_res = analyze_single_channel_patch(
        [sc_trace], [sc_t], sc_fs, baseline_start_s=0.0, baseline_end_s=0.0, dead_time_us=500.0
    )
    # Interior open runs average ~3.9 ms -> dead-time corrected tau_open ~ 3.4 ms (NOT >30 ms from censored ends!)
    assert float(sc_res["tau_open_ms"]) < 7.0

    # 3. Steady-state inactivation normalized to Boltzmann upper asymptote when protocol starts at -60 mV
    v_conds = np.array([-60.0, -50.0, -40.0, -30.0, -20.0, -10.0, 0.0])
    # True V_half = -45 mV, k = 6 mV -> at -60 mV, true h_inf = 1 / (1 + exp((-60 - (-45))/6)) = 0.924 (< 1.0!)
    h_true = 1.0 / (1.0 + np.exp((v_conds - (-45.0)) / 6.0))
    inact_sweeps: List[np.ndarray] = []
    t_in = np.arange(0.0, 0.10, 1.0 / fs)
    for h_v in h_true:
        sw = np.zeros_like(t_in)
        m_test = (t_in >= 0.05) & (t_in < 0.08)
        sw[m_test] = -1000.0 * h_v * np.exp(-(t_in[m_test] - 0.05) / 0.005)
        inact_sweeps.append(sw)
    inact_res = analyze_steady_state_inactivation(
        inact_sweeps,
        [t_in] * len(v_conds),
        fs,
        v_cmd_source="parametric",
        prepulse_start_v_mv=-60.0,
        prepulse_step_v_mv=10.0,
        baseline_start_s=0.0,
        baseline_end_s=0.02,
        prepulse_start_s=0.022,
        prepulse_end_s=0.048,
        test_start_s=0.05,
        test_end_s=0.08,
        artifact_blanking_ms=0.0,
    )
    assert float(inact_res["v_half_mv"]) == pytest.approx(-45.0, abs=1.5)
    assert float(inact_res["availability_h"][0]) < 0.97

    # 4. Tail-current deactivation SNR gate ignores passive 0 pA steps and recovers active 8 ms tau_deact
    t_tail = np.arange(0.0, 0.12, 1.0 / fs)
    tail_sweeps: List[np.ndarray] = []
    v_tail_steps = [-80.0, -70.0, -60.0, -50.0, -40.0, -30.0]
    for k_t, v_s in enumerate(v_tail_steps):
        sw = rng.normal(0.0, 0.8, size=t_tail.size)
        # First 3 steps have pure passive noise (0 pA tail); last 3 steps have crisp active 8 ms tails
        if k_t >= 3:
            m_tl = t_tail >= 0.04
            sw[m_tl] += (-250.0 - 2.0 * v_s) * np.exp(-(t_tail[m_tl] - 0.04) / 0.008)
        tail_sweeps.append(sw)
    tail_res = analyze_tail_currents(
        tail_sweeps,
        [t_tail] * len(v_tail_steps),
        tail_mode="variable_tail_kinetics",
        v_cmd_source="parametric",
        start_v_mv=-80.0,
        step_v_mv=10.0,
        baseline_start_s=0.0,
        baseline_end_s=0.02,
        tail_start_s=0.0402,
        tail_end_s=0.095,
        artifact_blanking_ms=0.0,
    )
    assert float(tail_res["mean_tau_deact_ms"]) == pytest.approx(8.0, rel=0.15)

    # 5. Windowed P/N sub-pulse baseline ignores transient capacitive glitch before baseline_start_s
    t_pn = np.arange(0.0, 0.05, 1.0 / 10000.0)
    test_tr = np.full_like(t_pn, 0.0)
    sub_tr = np.full_like(t_pn, -10.0)
    sub_tr[:15] = -5000.0  # Huge glitch at 0..1.5 ms outside [0.005, 0.015] baseline window!
    pn_corr, pn_warn = apply_pn_subpulse_sweeps(
        [sub_tr, sub_tr.copy(), test_tr],
        pn_sweep_count=2,
        pn_scale_factor=4.0,
        times=[t_pn, t_pn, t_pn],
        baseline_window_s=(0.005, 0.015),
    )
    assert pn_warn == ""
    # Within [0.005..0.050], sub_tr - (-10.0) == 0 -> clean 0.0 pA after P/N subtraction!
    np.testing.assert_allclose(pn_corr[0][50:], 0.0, atol=1e-9)
