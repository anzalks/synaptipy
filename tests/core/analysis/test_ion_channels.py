# tests/core/analysis/test_ion_channels.py
# -*- coding: utf-8 -*-
"""
Unit, analytical accuracy, exporter, and provenance tests for Synaptipy's
voltage-clamp Ion Channels module and Global Reference / Blocker subtraction.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock

import numpy as np
import pytest

import synaptipy.core.analysis  # noqa: F401
from synaptipy.application.services.methods_generator import MethodsGenerator
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.ion_channels import (
    analyze_dynamic_kinetics,
    analyze_nonstationary_noise,
    analyze_recovery_from_inactivation,
    analyze_steady_state_inactivation,
    analyze_step_activation,
    analyze_tail_currents,
    analyze_unitary_and_pharmacology,
    analyze_use_dependence,
    analyze_voltage_ramp,
    analyze_wash_in_diary_and_hill,
    apply_clamp_corrections,
    apply_pn_subpulse_sweeps,
    boltzmann_activation,
    double_boltzmann_activation,
    double_boltzmann_inactivation,
    ghk_driving_term,
)
from synaptipy.core.analysis.preprocessing import (
    find_standalone_reference_partners,
    resolve_reference_file_path,
    subtract_reference_trace,
)
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

FS = 20_000.0


def _make_step_sweeps(v_steps: np.ndarray, g_vals: np.ndarray, e_rev_mv: float, leak_ns: float = 0.0):
    """Build synthetic step sweeps (0..0.16 s, step at 0.025..0.125 s) and matching DAC waves."""
    t = np.arange(0.0, 0.16, 1.0 / FS)
    mask = (t >= 0.025) & (t <= 0.125)
    sweeps = []
    cmds = []
    for v_s, g_s in zip(v_steps, g_vals):
        cmd = np.full_like(t, -80.0)
        cmd[mask] = v_s
        tr = leak_ns * (-80.0) * np.ones_like(t)
        tr[mask] = g_s * (v_s - e_rev_mv) + leak_ns * v_s
        sweeps.append(tr)
        cmds.append(cmd)
    return sweeps, [t] * len(sweeps), cmds


# ---------------------------------------------------------------------------
# 1. Step Activation: Single/Double Boltzmann, Boltzmann-GHK, Leak, Kinetics
# ---------------------------------------------------------------------------


def test_step_activation_single_boltzmann_and_linear_leak_recovery():
    v_steps = np.arange(-120.0, 85.0, 10.0)
    g_true = boltzmann_activation(v_steps, 42.0, -26.0, 6.2)
    # 0.5 nS linear leak -> R_leak = 2.0 GOhm (fit over -120..-95 mV where active Boltzmann foot < 1e-4)
    sweeps, times, cmds = _make_step_sweeps(v_steps, g_true, e_rev_mv=60.0, leak_ns=0.5)

    res = analyze_step_activation(
        sweeps,
        times,
        FS,
        _command_trials=cmds,
        _command_units="mV",
        measure_mode="steady_state_mean",
        leak_mode="linear_subthreshold",
        leak_v_min_mv=-120.0,
        leak_v_max_mv=-95.0,
        e_rev_mode="auto_zero_crossing",
        fit_v_min_mv=-90.0,
        fit_v_max_mv=40.0,
    )
    assert "error" not in res
    assert res["v_cmd_source_used"] == "dac_protocol"
    assert res["r_leak_gohm"] == pytest.approx(2.0, rel=0.02)
    assert res["e_rev_mv"] == pytest.approx(60.0, abs=1.5)
    assert res["g_max"] == pytest.approx(42.0, rel=0.02)
    assert res["v_half_mv"] == pytest.approx(-26.0, abs=0.5)
    assert res["slope_k_mv"] == pytest.approx(6.2, rel=0.03)
    assert res["boltzmann_r2"] > 0.999


def test_step_activation_double_boltzmann_and_cm_density_and_na_units():
    v_steps = np.arange(-100.0, 55.0, 5.0)
    g_true = double_boltzmann_activation(v_steps, 15.0, -45.0, 4.5, 25.0, -5.0, 6.5)
    sweeps_pa, times, _ = _make_step_sweeps(v_steps, g_true, e_rev_mv=-85.0)
    # Supply sweeps in nanoamperes (nA) with Cm=20 pF normalization
    sweeps_na = [tr * 1e-3 for tr in sweeps_pa]

    res = analyze_step_activation(
        sweeps_na,
        times,
        FS,
        channel_units="nA",
        measure_mode="outward_peak",
        v_cmd_source="manual",
        start_v_mv=-100.0,
        step_v_mv=5.0,
        e_rev_mode="fixed_nernst",
        fixed_e_rev_mv=-85.0,
        fit_model="double_boltzmann",
        normalize_cm=True,
        cm_pf=20.0,
        fit_v_min_mv=-100.0,
        fit_v_max_mv=50.0,
    )
    assert "error" not in res
    assert res["i_unit"] == "pA/pF"
    assert res["g_unit"] == "nS/pF"
    # Total G_max = (15 + 25) nS / 20 pF = 2.0 nS/pF
    assert res["g_max"] == pytest.approx(2.0, rel=0.03)
    assert res["v_half_1_mv"] == pytest.approx(-45.0, abs=2.0)
    assert res["v_half_2_mv"] == pytest.approx(-5.0, abs=2.0)


def test_step_activation_boltzmann_ghk_and_step_kinetics_models():
    t = np.arange(0.0, 0.14, 1.0 / FS)
    mask = (t >= 0.025) & (t <= 0.115)
    ts = (t[mask] - 0.025) * 1000.0  # ms
    v_steps = np.arange(-80.0, 45.0, 10.0)
    sweeps = []
    for v_s in v_steps:
        p_o = boltzmann_activation(np.array([v_s]), 1.0, -14.0, 5.5)[0]
        i_pk = float(30.0 * p_o * ghk_driving_term(np.array([v_s]), z_ion=2, c_in_mm=0.0001, c_out_mm=2.0)[0])
        env = ((1.0 - np.exp(-ts / 1.2)) ** 3) * (0.15 + 0.85 * np.exp(-ts / 18.0))
        env_norm = env / max(float(np.max(env)), 1e-9)
        tr = np.zeros_like(t)
        tr[mask] = i_pk * env_norm
        sweeps.append(tr)

    res = analyze_step_activation(
        sweeps,
        [t] * len(sweeps),
        FS,
        measure_mode="inward_peak",
        v_cmd_source="manual",
        start_v_mv=-80.0,
        step_v_mv=10.0,
        fit_model="boltzmann_ghk",
        fit_step_kinetics=True,
        kinetic_model="hh_mph",
        hh_power=3,
        artifact_blanking_ms=0.0,
    )
    assert "error" not in res
    assert res["v_half_mv"] == pytest.approx(-14.0, abs=0.8)
    assert res["slope_k_mv"] == pytest.approx(5.5, rel=0.05)
    assert np.isfinite(res["peak_step_tau_inact_ms"])
    # True steady-state / peak ratio of env_norm = 0.15 / max((1-exp(-t/1.2))^3 * (0.15 + 0.85*exp(-t/18))) ~= 20.6%
    assert res["peak_persistent_pct"] == pytest.approx(21.0, abs=3.0)


def test_clamp_corrections_rs_warning_ljp_and_pn_subpulse():
    v_cmd = np.array([-60.0, -30.0, -10.0, 10.0])
    i_pa = np.array([-50.0, -1200.0, -3500.0, -1500.0])
    # Uncomp Rs = 10 MOhm * (1 - 0.70) = 3.0 MOhm -> max |I * Rs_uncomp| = 3500 * 3e-3 = 10.5 mV > 5.0 mV!
    corr = apply_clamp_corrections(
        v_cmd,
        i_pa,
        ljp_mv=12.0,
        apply_rs_correction=True,
        rs_mohm=10.0,
        rs_comp_pct=70.0,
    )
    assert corr["max_rs_error_mv"] == pytest.approx(10.5)
    assert any("5.0 mV" in w for w in corr["warnings"])
    # At sweep 2: V_m = -10 - 12 = -22 mV; V_corr = -22 - (-3500 * 3e-3) = -11.5 mV
    assert corr["v_true_mv"][2] == pytest.approx(-11.5)

    # Verify P/N sub-pulse leak helper (20-sample holding baseline at 0.0 pA followed by passive step)
    sub = np.concatenate([np.zeros(20), np.array([10.0, 20.0, 30.0] * 10)])
    main = np.concatenate([np.zeros(20), np.array([40.0, 80.0, 190.0] * 10)])  # 4 * sub + [0, 0, 70]
    cleaned, warn = apply_pn_subpulse_sweeps([sub, sub, main], pn_sweep_count=2, pn_scale_factor=4.0)
    assert warn == ""
    assert len(cleaned) == 1
    np.testing.assert_allclose(cleaned[0][20:23], np.array([0.0, 0.0, 70.0]))

    # Edge guard: fewer than 4 sweeps in activation
    err = analyze_step_activation([sub, sub], [np.arange(3) / FS] * 2, FS)
    assert "error" in err


# ---------------------------------------------------------------------------
# 2. Steady-State Inactivation (Single/Double + Pedestal + Window Current)
# ---------------------------------------------------------------------------


def test_inactivation_double_boltzmann_and_window_current():
    t = np.arange(0.0, 0.28, 1.0 / FS)
    pre_m = (t >= 0.025) & (t < 0.22)
    test_m = (t >= 0.222) & (t <= 0.26)
    v_pre = np.arange(-120.0, 15.0, 5.0)
    h_true = double_boltzmann_inactivation(v_pre, 0.55, -72.0, 5.0, -38.0, 6.0, 0.08)
    sweeps, sec_v = [], []
    for vp, hv in zip(v_pre, h_true):
        vc = np.full_like(t, -90.0)
        vc[pre_m] = vp
        vc[test_m] = -10.0
        tr = np.zeros_like(t)
        tr[test_m] = -1500.0 * hv
        sweeps.append(tr)
        sec_v.append(vc)

    res = analyze_steady_state_inactivation(
        sweeps,
        [t] * len(sweeps),
        FS,
        command_voltage_data=sec_v,
        fit_model="double_boltzmann",
        allow_pedestal=True,
        show_window_current=True,
        act_v_half_mv=-60.0,
        act_k_mv=6.0,
    )
    assert "error" not in res
    assert res["v_cmd_source_used"] == "recorded_channel"
    assert res["non_inactivating_pct"] == pytest.approx(8.0, abs=2.5)
    assert res["boltzmann_r2"] > 0.998
    assert np.isfinite(res["window_peak_v_mv"])
    assert res["window_peak_prob"] > 0.05
    assert res["window_area_mv"] > 0.5
    assert len(res["_win_prob"]) == 400


# ---------------------------------------------------------------------------
# 3. Dynamic Kinetics: Tail Currents, Recovery (Auto & Bi-Exp), Use-Dependence
# ---------------------------------------------------------------------------


def test_dynamic_kinetics_constant_and_variable_tail_currents():
    t = np.arange(0.0, 0.22, 1.0 / FS)
    tail_m = (t >= 0.125) & (t <= 0.20)
    dt_tail = (t[tail_m] - 0.125) * 1000.0

    # 3a. Constant-V_tail activation G-V (V_0.5 = -30 mV, k = 7 mV)
    v_steps = np.arange(-100.0, 40.0, 10.0)
    p_act = boltzmann_activation(v_steps, 1.0, -30.0, 7.0)
    const_sweeps = []
    for p_v in p_act:
        tr = np.zeros_like(t)
        tr[tail_m] = -600.0 * p_v * np.exp(-dt_tail / 16.0)
        const_sweeps.append(tr)

    res_const = analyze_dynamic_kinetics(
        const_sweeps,
        [t] * len(const_sweeps),
        FS,
        protocol_mode="tail_currents",
        tail_mode="constant_tail_gv",
        v_cmd_source="manual",
        start_v_mv=-100.0,
        step_v_mv=10.0,
    )
    assert res_const["v_half_mv"] == pytest.approx(-30.0, abs=0.5)
    assert res_const["slope_k_mv"] == pytest.approx(7.0, rel=0.03)
    assert res_const["mean_tau_deact_ms"] == pytest.approx(16.0, rel=0.03)

    # 3b. Variable-V_tail deactivation Tau(V) & tail E_rev (-80 mV)
    v_tails = np.arange(-110.0, -30.0, 10.0)
    var_sweeps = []
    for vt in v_tails:
        tau_v = 8.0 + 0.15 * (vt + 110.0)
        tr = np.zeros_like(t)
        tr[tail_m] = 18.0 * (vt - (-80.0)) * np.exp(-dt_tail / tau_v)
        var_sweeps.append(tr)

    res_var = analyze_tail_currents(
        var_sweeps,
        [t] * len(var_sweeps),
        tail_mode="variable_tail_deact",
        v_cmd_source="manual",
        start_v_mv=-110.0,
        step_v_mv=10.0,
    )
    assert res_var["e_rev_tail_mv"] == pytest.approx(-80.0, abs=0.5)
    assert res_var["min_tau_deact_ms"] < res_var["max_tau_deact_ms"]


def test_dynamic_kinetics_auto_tracked_biexponential_recovery_and_use_dependence():
    t = np.arange(0.0, 0.35, 1.0 / FS)
    dts_ms = [2.0, 4.0, 8.0, 15.0, 25.0, 45.0, 80.0, 130.0, 190.0]
    sweeps, cmds = [], []
    for dt_ms in dts_ms:
        cmd = np.full_like(t, -90.0)
        p1 = (t >= 0.025) & (t <= 0.085)
        p2_s = 0.085 + dt_ms * 1e-3
        p2 = (t >= p2_s) & (t <= p2_s + 0.025)
        cmd[p1] = -10.0
        cmd[p2] = -10.0
        rec_frac = 1.0 - 0.65 * np.exp(-dt_ms / 6.0) - 0.35 * np.exp(-dt_ms / 55.0)
        tr = np.zeros_like(t)
        tr[p1] = -900.0
        tr[p2] = -900.0 * rec_frac
        sweeps.append(tr)
        cmds.append(cmd)

    res_rec = analyze_recovery_from_inactivation(
        sweeps,
        [t] * len(sweeps),
        _command_trials=cmds,
        _command_units="mV",
        auto_track_pulses=True,
        recovery_fit_model="bi_exp",
        artifact_blanking_ms=0.1,
    )
    assert res_rec["pulse_tracking_source"] == "command_epochs"
    assert res_rec["tau_recovery_fast_ms"] == pytest.approx(6.0, rel=0.15)
    assert res_rec["tau_recovery_slow_ms"] == pytest.approx(55.0, rel=0.15)
    assert res_rec["recovery_r2"] > 0.999

    # Intra-sweep pulse train use-dependence (10 pulses at 20 Hz decaying to 40%)
    t_tr = np.arange(0.0, 0.65, 1.0 / FS)
    tr_wave = np.zeros_like(t_tr)
    for n_idx in range(10):
        t0 = 0.05 + n_idx / 20.0
        pm = (t_tr >= t0) & (t_tr <= t0 + 0.015)
        amp_ratio = 0.40 + 0.60 * np.exp(-n_idx / 3.0)
        tr_wave[pm] = -800.0 * amp_ratio

    res_ud = analyze_use_dependence(
        [tr_wave],
        [t_tr],
        train_layout="intra_sweep_train",
        train_start_s=0.05,
        train_freq_hz=20.0,
        train_pulse_dur_s=0.015,
        train_pulse_count=10,
    )
    assert res_ud["pulse_count_analyzed"] == 10
    assert res_ud["steady_state_ratio_in_i1"] == pytest.approx(0.40 + 0.60 * np.exp(-9.0 / 3.0), rel=0.05)
    assert res_ud["use_dependent_block_pct"] > 50.0


# ---------------------------------------------------------------------------
# 4. Continuous Voltage Ramp
# ---------------------------------------------------------------------------


def test_voltage_ramp_continuous_iv_gv_with_leak_subtraction():
    t = np.arange(0.0, 0.60, 1.0 / FS)
    ramp_m = (t >= 0.05) & (t <= 0.55)
    cmd = np.full_like(t, -110.0)
    cmd[ramp_m] = np.linspace(-110.0, 50.0, int(np.sum(ramp_m)))
    g_r = boltzmann_activation(cmd, 30.0, -22.0, 6.8)
    # Active current + 0.4 nS passive ohmic leak (R_leak = 2.5 GOhm)
    tr = 0.4 * cmd
    tr[ramp_m] += g_r[ramp_m] * (cmd[ramp_m] - (-80.0))

    res = analyze_voltage_ramp(
        [tr],
        [t],
        FS,
        _command_trials=[cmd],
        _command_units="mV",
        subtract_holding_baseline=False,
        ramp_start_s=0.05,
        ramp_end_s=0.55,
        artifact_blanking_ms=0.5,
        leak_mode="linear_subthreshold",
        leak_v_min_mv=-108.0,
        leak_v_max_mv=-70.0,
        e_rev_mode="fixed_nernst",
        fixed_e_rev_mv=-80.0,
        fit_boltzmann_on_ramp=True,
    )
    assert "error" not in res
    assert res["r_leak_gohm"] == pytest.approx(2.5, rel=0.03)
    assert res["g_max"] == pytest.approx(30.0, rel=0.03)
    assert res["v_half_mv"] == pytest.approx(-22.0, abs=0.6)
    assert res["slope_k_mv"] == pytest.approx(6.8, rel=0.04)


# ---------------------------------------------------------------------------
# 5. Unitary & Pharmacology: Wash-In + Hill, Drift-Immune NSFA, Multi-Level Patch
# ---------------------------------------------------------------------------


def test_wash_in_diary_and_hill_ic50_recovery():
    t = np.arange(0.0, 0.12, 1.0 / FS)
    step_m = (t >= 0.025) & (t <= 0.10)
    concs = [0.0, 0.1, 0.3, 1.0, 3.0, 10.0, 30.0]
    ic50_true, nh_true = 1.2, 1.4
    sweeps = []
    t_starts = []
    epoch_tokens = []
    sw_counter = 1
    for c_val in concs:
        resp_amp = -100.0 - 900.0 / (1.0 + (c_val / ic50_true) ** nh_true) if c_val > 0 else -1000.0
        start_sw = sw_counter
        for _ in range(3):
            tr = np.full_like(t, -15.0)
            tr[step_m] += resp_amp
            sweeps.append(tr)
            t_starts.append(float((sw_counter - 1) * 10.0))
            sw_counter += 1
        epoch_tokens.append(f"{c_val}:{start_sw}-{sw_counter - 1}")

    res = analyze_wash_in_diary_and_hill(
        sweeps,
        [t] * len(sweeps),
        _trial_t_starts_s=t_starts,
        dose_epochs=", ".join(epoch_tokens),
        measure_mode="inward_peak",
    )
    assert res["diary_time_source"] == "recorded_t_starts"
    assert res["ic50_um"] == pytest.approx(ic50_true, rel=0.03)
    assert res["hill_slope"] == pytest.approx(nh_true, rel=0.05)
    assert res["hill_r2"] > 0.999


def test_nonstationary_noise_cancels_rundown_drift_and_single_channel_deadtime():
    rng = np.random.default_rng(123)
    t = np.arange(0.0, 0.12, 1.0 / FS)
    mask = (t >= 0.025) & (t <= 0.11)
    po = 0.85 * np.exp(-(t[mask] - 0.025) / 0.020)
    sweeps = []
    for k in range(180):
        # Inject slow linear baseline drift across sweeps that standard variance would distort,
        # while pairwise-difference variance (Heinemann & Conti, 1992) cancels it cleanly
        open_n = rng.binomial(60, po)
        tr = np.full_like(t, -0.4 * k) + rng.normal(0.0, 0.1, size=t.size)
        tr[mask] += -1.8 * open_n
        sweeps.append(tr)

    res_ns = analyze_nonstationary_noise(
        sweeps, [t] * len(sweeps), artifact_blanking_ms=0.0, patch_voltage_mv=-20.0, fixed_e_rev_mv=70.0
    )
    assert res_ns["unitary_current_pa"] == pytest.approx(-1.8, rel=0.05)
    assert res_ns["unitary_conductance_ps"] == pytest.approx(20.0, rel=0.05)
    assert res_ns["channel_count_n"] == pytest.approx(60.0, rel=0.08)

    # Single-channel patch with brief 1-sample sub-deadtime glitch that must be merged
    t_sc = np.arange(0.0, 1.5, 1.0 / FS)
    states = np.zeros(t_sc.size, dtype=int)
    for k_ev in range(40):
        i0 = 400 + k_ev * 700
        states[i0 : i0 + 180] = 1
    # Inject a 1-sample (50 us) false flicker inside closed region, shorter than
    # t_d = 0.179 / 1000 Hz = 179 us (4 samples)
    states[200] = 1
    sc_wave = 2.5 * states.astype(float) + rng.normal(0.0, 0.12, size=t_sc.size)

    res_sc = analyze_unitary_and_pharmacology(
        [sc_wave],
        [t_sc],
        FS,
        sub_mode="single_channel_patch",
        channel_polarity="outward",
        baseline_start_s=0.0,
        baseline_end_s=0.0,
        response_start_s=0.0,
        response_end_s=1.5,
        filter_cutoff_hz=1000.0,
        patch_voltage_mv=40.0,
        fixed_e_rev_mv=-60.0,
    )
    assert res_sc["unitary_current_pa"] == pytest.approx(2.5, rel=0.03)
    assert res_sc["unitary_conductance_ps"] == pytest.approx(25.0, rel=0.03)
    # Exactly 40 true openings (1-sample glitch at sample 200 absorbed by dead-time filter)
    open_levels = res_sc["_raw_arrays"]["state_level"]
    assert int(np.sum(open_levels == 1)) == 40


# ---------------------------------------------------------------------------
# 6. Global Reference / Blocker Subtraction, NeoAdapter VC Units, Exporters
# ---------------------------------------------------------------------------


def test_reference_subtraction_modes_manifest_and_neo_vc_dac_units(tmp_path):
    ctrl = np.array([10.0, -50.0, -120.0, 5.0])
    ref_trials = [np.array([10.0, -10.0, -20.0, 5.0]), np.array([10.0, -14.0, -24.0, 5.0])]

    diff_k = subtract_reference_trace(ctrl, ref_trials, trial_index=0, mode="sweep_by_sweep")
    np.testing.assert_allclose(diff_k, np.array([0.0, -40.0, -100.0, 0.0]))

    diff_mean = subtract_reference_trace(ctrl, ref_trials, trial_index=0, mode="reference_mean")
    np.testing.assert_allclose(diff_mean, np.array([0.0, -38.0, -98.0, 0.0]))

    pipe = SignalProcessingPipeline()
    pipe.add_step({"type": "reference", "reference_trials": ref_trials, "mode": "sweep_by_sweep"})
    np.testing.assert_allclose(pipe.process(ctrl, FS, trial_index=1), np.array([0.0, -36.0, -96.0, 0.0]))

    # CSV pair manifest resolution + standalone partner filtering
    f_ctrl = tmp_path / "rec01_before.abf"
    f_blk = tmp_path / "rec01_after_ttx.abf"
    f_ctrl.write_text("x", encoding="utf-8")
    f_blk.write_text("x", encoding="utf-8")
    manifest = tmp_path / "pairs.csv"
    manifest.write_text("control_file,reference_file\nrec01_before.abf,rec01_after_ttx.abf\n", encoding="utf-8")

    resolved = resolve_reference_file_path(
        f_ctrl, [f_ctrl, f_blk], control_token="", reference_token="", pair_manifest_csv=str(manifest)
    )
    assert resolved == f_blk.resolve()
    excluded = find_standalone_reference_partners(
        [f_ctrl, f_blk],
        [
            {
                "analysis": "reference_subtraction",
                "params": {"control_token": "", "reference_token": "", "pair_manifest_csv": str(manifest)},
            }
        ],
    )
    assert f_blk.resolve() in excluded and f_ctrl.resolve() not in excluded

    # NeoAdapter._detect_dac_command_units distinguishes VC (mV on pA channel) from CC (pA on mV channel)
    ch_vc = Channel("0", "Im", "pA", FS, [ctrl])
    ch_cc = Channel("1", "Vm", "mV", FS, [ctrl])
    mock_reader_vc = MagicMock()
    mock_reader_vc._axon_info = {"ProtocolSection": {"nExperimentType": 0}}
    targets_vc, units_vc = NeoAdapter._detect_dac_command_units(mock_reader_vc, [ch_vc, ch_cc])
    assert targets_vc == [ch_vc] and units_vc == "mV"

    mock_reader_cc = MagicMock()
    mock_reader_cc._axon_info = {"ProtocolSection": {"nExperimentType": 1}}
    targets_cc, units_cc = NeoAdapter._detect_dac_command_units(mock_reader_cc, [ch_vc, ch_cc])
    assert targets_cc == [ch_cc] and units_cc == "pA"


def test_csv_nwb_exporters_and_methods_generator_for_ion_channels(tmp_path):
    v_steps = np.arange(-80.0, 40.0, 15.0)
    g_true = boltzmann_activation(v_steps, 30.0, -25.0, 6.0)
    sweeps, times, cmds = _make_step_sweeps(v_steps, g_true, e_rev_mv=60.0)

    rec = Recording(source_file=tmp_path / "ion_export_cell.abf")
    rec.sampling_rate = FS
    rec.duration = float(times[0][-1])
    rec.session_start_time_dt = datetime.now(timezone.utc)
    ch = Channel("0", "Im", "pA", FS, sweeps)
    ch.current_data_trials = cmds
    ch.current_units = "mV"
    rec.channels = {"0": ch}
    rec.add_preprocessing_step(
        "reference_subtraction", {"reference_file": "ion_export_ttx.abf", "mode": "sweep_by_sweep"}
    )

    df = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec],
        [{"analysis": "ion_activation", "scope": "channel_set", "params": {"fixed_e_rev_mv": 60.0}}],
    )
    assert len(df) == 1
    rows = df.to_dict("records")

    # 1. CSV summary + <stem>_curves.csv + Prism export
    csv_out = tmp_path / "ion_summary.csv"
    csv_exp = CSVExporter()
    assert csv_exp.export_analysis_results(rows, csv_out)
    curves_csv = tmp_path / "ion_summary_curves.csv"
    assert curves_csv.exists()
    curves_txt = curves_csv.read_text(encoding="utf-8")
    assert "voltage_mv" in curves_txt and "conductance" in curves_txt
    assert csv_exp.export_to_prism_format(rows, csv_out, metric="v_half_mv")

    # 2. NWB 2.x export + pynwb validation + DynamicTables in /processing/analysis and /processing/preprocessing
    nwb_out = tmp_path / "ion_export.nwb"
    meta = {
        "session_description": "Voltage-clamp ion channel validation",
        "identifier": str(uuid.uuid4()),
        "session_start_time": rec.session_start_time_dt,
        "subject_id": "MOUSE_VC_01",
        "species": "Mus musculus",
        "device_name": "Axopatch 200B",
        "device_description": "Patch-clamp amplifier",
    }
    NWBExporter().export(rec, nwb_out, meta, analysis_results=rows)
    assert nwb_out.exists()

    from pynwb import NWBHDF5IO
    from pynwb import validate as pynwb_validate

    with NWBHDF5IO(str(nwb_out), "r") as io:
        errors = pynwb_validate(io=io)
        assert not errors, f"NWB schema validation errors: {errors}"
        nwb_read = io.read()
        assert "analysis" in nwb_read.processing
        ana_mod = nwb_read.processing["analysis"]
        assert "Im_ion_activation" in ana_mod.data_interfaces
        assert "scalar_metrics" in ana_mod.data_interfaces
        assert "preprocessing" in nwb_read.processing
        pre_tbl = nwb_read.processing["preprocessing"].data_interfaces["preprocessing_steps"]
        assert "reference_subtraction" in list(pre_tbl["operation"].data[:])

    # 3. MethodsGenerator primary literature citations
    mg = MethodsGenerator()
    para = mg.generate_methods_paragraph(
        [
            {"name": "ion_activation", "parameters": {"fit_model": "boltzmann_ghk"}},
            {"name": "ion_unitary_pharmacology", "parameters": {"sub_mode": "nonstationary_noise"}},
            {"name": "reference_subtraction", "parameters": {"mode": "sweep_by_sweep"}},
        ]
    )
    assert "Hodgkin & Huxley, 1952" in para
    assert "Goldman, 1943" in para
    assert "Heinemann & Conti, 1992" in para
    assert "Sigworth & Sine, 1987" in para

    # Verify AnalysisRegistry exposes all 5 leaf methods under ion_channels aggregator
    parent_meta = AnalysisRegistry.get_metadata("ion_channels")
    assert set(parent_meta["method_selector"].values()) == {
        "ion_activation",
        "ion_inactivation",
        "ion_dynamic_kinetics",
        "ion_voltage_ramp",
        "ion_unitary_pharmacology",
    }
