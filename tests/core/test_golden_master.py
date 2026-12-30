"""
Golden master integration tests for the core analysis pipeline.

These tests exist strictly to detect if a future scipy, numpy, or neo update
silently alters mathematical behaviours.  They load real ABF files from the
examples/data/ directory, run the core passive-properties pipeline, and assert
that computed values match those produced by the reference implementation.

If a *deliberate* algorithm change is made, update the hardcoded constants here
after verifying the new outputs are scientifically correct.

Run only these tests:
    pytest tests/core/test_golden_master.py -v

ABF-dependent tests skip automatically when example data files are absent.
Deterministic synthetic tests still run to guard core math paths in CI.
"""

import pathlib

import numpy as np
import pytest

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent
_DATA_DIR = _REPO_ROOT / "examples" / "data"

_ABF_PASSIVE = _DATA_DIR / "passive_step_current.abf"  # passive properties, -20 pA at 200-300 ms
_ABF_SPIKING = _DATA_DIR / "step_current_spiking.abf"  # firing / I-V curve
_ABF_OPTICAL = _DATA_DIR / "optical_evoked_multichannel.abf"  # RMP + Rin, -20 pA at 15.95-16.35 s

_MISSING_DATA = not (_ABF_PASSIVE.exists() and _ABF_SPIKING.exists() and _ABF_OPTICAL.exists())
_SKIP_REASON = "Example ABF data files not found - skipping golden master tests"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def neo_adapter():
    """Return a NeoAdapter instance (module-scoped to avoid repeated init)."""
    from synaptipy.infrastructure.file_readers import NeoAdapter

    return NeoAdapter()


@pytest.fixture(scope="module")
def rec_passive(neo_adapter):
    """Recording from passive_step_current.abf - passive properties file."""
    return neo_adapter.read_recording(str(_ABF_PASSIVE))


@pytest.fixture(scope="module")
def rec_spiking(neo_adapter):
    """Recording from step_current_spiking.abf - firing / I-V curve file."""
    return neo_adapter.read_recording(str(_ABF_SPIKING))


@pytest.fixture(scope="module")
def rec_optical(neo_adapter):
    """Recording from optical_evoked_multichannel.abf - synaptic / long-protocol file."""
    return neo_adapter.read_recording(str(_ABF_OPTICAL))


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _ch0(rec):
    """Return the first channel of a Recording."""
    return list(rec.channels.values())[0]


def _make_synaptic_trace(sampling_rate: float = 10_000.0, duration_s: float = 2.0):
    """Deterministic synthetic trace with 10 negative biexponential events."""
    t = np.arange(0.0, duration_s, 1.0 / sampling_rate)
    rng = np.random.default_rng(12345)
    data = rng.normal(0.0, 0.12, t.size)

    kt = np.arange(0.0, 0.05, 1.0 / sampling_rate)
    kernel = -(np.exp(-kt / 0.008) - np.exp(-kt / 0.001))
    kernel /= np.max(np.abs(kernel))
    kernel *= 8.0

    for onset in [0.2, 0.38, 0.56, 0.74, 0.92, 1.10, 1.28, 1.46, 1.64, 1.82]:
        idx = int(onset * sampling_rate)
        end = min(data.size, idx + kernel.size)
        data[idx:end] += kernel[: end - idx]

    return data, t, sampling_rate


def _make_opto_trace(sampling_rate: float = 10_000.0, duration_s: float = 1.0):
    """Deterministic synthetic trace for opto latency/jitter golden values."""
    t = np.arange(0.0, duration_s, 1.0 / sampling_rate)
    ttl = np.zeros_like(t)
    stimulus_onsets = [0.15, 0.35, 0.55, 0.75]
    for onset in stimulus_onsets:
        s = int(onset * sampling_rate)
        e = int((onset + 0.01) * sampling_rate)
        ttl[s:e] = 5.0

    data = np.full_like(t, -65.0)
    # Fixed post-stimulus event times -> fixed latency/jitter golden values.
    for spike_time in [0.154, 0.356, 0.555, 0.757]:
        idx = int(spike_time * sampling_rate)
        data[idx] = -5.0

    return data, t, ttl, stimulus_onsets, sampling_rate


# ---------------------------------------------------------------------------
# File passive_step_current.abf - passive properties (-20 pA step at 200-300 ms)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(_MISSING_DATA, reason=_SKIP_REASON)
class TestGoldenMasterPassiveStep:
    """Golden master values for passive_step_current.abf (passive properties)."""

    def test_recording_structure(self, rec_passive):
        """File should have 1 channel and 5 trials, 1 s each."""
        assert rec_passive.num_channels == 1
        ch = _ch0(rec_passive)
        assert ch.num_trials == 5
        t = ch.get_relative_time_vector(0)
        assert pytest.approx(t[-1], abs=1e-4) == 1.0

    def test_rmp_trial0(self, rec_passive):
        """RMP from trial 0 baseline (0-0.15 s) should match reference."""
        from synaptipy.core.analysis.passive_properties import calculate_rmp

        ch = _ch0(rec_passive)
        d = ch.get_data(0)
        t = ch.get_relative_time_vector(0)
        result = calculate_rmp(d, t, baseline_window=(0.0, 0.15))
        assert result.is_valid
        assert result.unit == "mV"
        # Reference: -65.21112060546875
        assert pytest.approx(result.value, rel=1e-5) == -65.21112060546875

    def test_rin_trial0(self, rec_passive):
        """Rin (steady-state) from trial 0 (-20 pA step) should match reference."""
        from synaptipy.core.analysis.passive_properties import calculate_rin

        ch = _ch0(rec_passive)
        d = ch.get_data(0)
        t = ch.get_relative_time_vector(0)
        result = calculate_rin(
            d,
            t,
            current_amplitude=-20.0,
            baseline_window=(0.0, 0.19),
            response_window=(0.2, 0.3),
        )
        assert result.is_valid
        # Reference steady-state Rin: 118.26362609863281 MOhm
        assert pytest.approx(result.rin_steady_state_mohm, rel=1e-5) == 118.26362609863281
        # Reference peak Rin: 122.87483215332031 MOhm
        assert pytest.approx(result.rin_peak_mohm, rel=1e-5) == 122.87483215332031

    def test_tau_trial0(self, rec_passive):
        """Membrane time constant from trial 0 should match reference."""
        from synaptipy.core.analysis.passive_properties import calculate_tau

        ch = _ch0(rec_passive)
        d = ch.get_data(0)
        t = ch.get_relative_time_vector(0)
        result = calculate_tau(d, t, stim_start_time=0.2, fit_duration=0.08)
        assert result is not None
        tau_ms = float(result["tau_ms"])
        assert not np.isnan(tau_ms), "Tau fit returned NaN"
        # Reference tau: 84.29428907793942 ms - allow 1% relative tolerance
        # because curve_fit is iterative and small FP differences across platforms
        # may push the result slightly outside a tighter bound.
        assert pytest.approx(tau_ms, rel=1e-2) == 84.29428907793942


# ---------------------------------------------------------------------------
# File optical_evoked_multichannel.abf - long protocol (RMP + Rin at 15.95-16.35 s, -20 pA)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(_MISSING_DATA, reason=_SKIP_REASON)
class TestGoldenMasterOpticalEvoked:
    """Golden master values for optical_evoked_multichannel.abf (long synaptic protocol)."""

    def test_recording_structure(self, rec_optical):
        """File should have 4 channels and 3 trials."""
        assert rec_optical.num_channels == 4
        ch = _ch0(rec_optical)
        assert ch.num_trials == 3

    def test_rmp_trial0(self, rec_optical):
        """RMP from trial 0, baseline window 0-15.9 s, should match reference."""
        from synaptipy.core.analysis.passive_properties import calculate_rmp

        ch = _ch0(rec_optical)
        d = ch.get_data(0)
        t = ch.get_relative_time_vector(0)
        result = calculate_rmp(d, t, baseline_window=(0.0, 15.9))
        assert result.is_valid
        # Reference: -65.37178802490234
        assert pytest.approx(result.value, rel=1e-5) == -65.37178802490234

    def test_rin_trial0(self, rec_optical):
        """Rin from trial 0, step window 15.95-16.35 s, should match reference."""
        from synaptipy.core.analysis.passive_properties import calculate_rin

        ch = _ch0(rec_optical)
        d = ch.get_data(0)
        t = ch.get_relative_time_vector(0)
        result = calculate_rin(
            d,
            t,
            current_amplitude=-20.0,
            baseline_window=(0.0, 15.9),
            response_window=(15.95, 16.35),
        )
        assert result.is_valid
        # Reference steady-state Rin: 75.36430358886719 MOhm
        assert pytest.approx(result.rin_steady_state_mohm, rel=1e-5) == 75.36430358886719
        # Reference peak Rin: 135.9516143798828 MOhm
        assert pytest.approx(result.rin_peak_mohm, rel=1e-5) == 135.9516143798828


# ---------------------------------------------------------------------------
# File step_current_spiking.abf - firing / I-V curve
# ---------------------------------------------------------------------------


@pytest.mark.skipif(_MISSING_DATA, reason=_SKIP_REASON)
class TestGoldenMasterStepSpiking:
    """Golden master values for step_current_spiking.abf (firing properties)."""

    def test_recording_structure(self, rec_spiking):
        """File should have 1 channel and 20 trials, 0.5 s each."""
        assert rec_spiking.num_channels == 1
        ch = _ch0(rec_spiking)
        assert ch.num_trials == 20
        t = ch.get_relative_time_vector(0)
        assert pytest.approx(t[-1], abs=1e-4) == 0.5

    def test_rmp_baseline_trial0(self, rec_spiking):
        """RMP from trial 0 baseline (0-0.1 s) should match reference."""
        from synaptipy.core.analysis.passive_properties import calculate_rmp

        ch = _ch0(rec_spiking)
        d = ch.get_data(0)
        t = ch.get_relative_time_vector(0)
        result = calculate_rmp(d, t, baseline_window=(0.0, 0.1))
        assert result.is_valid
        # Reference: -65.36598205566406
        assert pytest.approx(result.value, rel=1e-5) == -65.36598205566406

    def test_action_potential_peak_last_trial(self, rec_spiking):
        """Last trial (highest current injection) should contain action potentials."""
        ch = _ch0(rec_spiking)
        last_idx = ch.num_trials - 1
        d = ch.get_data(last_idx)
        # Reference max voltage: 42.6971 mV (action potential peak)
        ap_peak = float(np.max(d))
        assert pytest.approx(ap_peak, rel=1e-4) == 42.6971435546875
        # Sanity: last trial mean is depolarised relative to rest
        assert float(np.mean(d)) > -65.0, "Last trial mean should be depolarised"


# ---------------------------------------------------------------------------
# Expanded Golden-Master Lie Detector: 5 primary analysis pipelines
# ---------------------------------------------------------------------------


@pytest.mark.skipif(_MISSING_DATA, reason=_SKIP_REASON)
class TestGoldenMasterPrimaryPipelinesABF:
    """ABF-backed golden values for passive, single-spike, and firing dynamics."""

    def test_passive_wrappers_rmp_rin_cm_sag(self, rec_passive):
        """Passive wrapper outputs should remain stable across dependency updates."""
        from synaptipy.core.analysis.passive_properties import (
            run_capacitance_analysis_wrapper,
            run_rin_analysis_wrapper,
            run_rmp_analysis_wrapper,
            run_sag_ratio_wrapper,
        )

        ch = _ch0(rec_passive)
        data = ch.get_data(0)
        time = ch.get_relative_time_vector(0)
        sampling_rate = float(ch.sampling_rate)

        rmp = run_rmp_analysis_wrapper(data, time, sampling_rate, baseline_start=0.0, baseline_end=0.15)
        rin = run_rin_analysis_wrapper(
            data,
            time,
            sampling_rate,
            current_amplitude=-20.0,
            auto_detect_pulse=False,
            baseline_start=0.0,
            baseline_end=0.19,
            response_start=0.2,
            response_end=0.3,
        )
        cm = run_capacitance_analysis_wrapper(
            data,
            time,
            sampling_rate,
            mode="Current-Clamp",
            current_amplitude_pa=-20.0,
            baseline_start_s=0.0,
            baseline_end_s=0.19,
            response_start_s=0.2,
            response_end_s=0.3,
        )
        sag = run_sag_ratio_wrapper(
            data,
            time,
            sampling_rate,
            baseline_start=0.0,
            baseline_end=0.19,
            peak_window_start=0.2,
            peak_window_end=0.23,
            ss_window_start=0.27,
            ss_window_end=0.3,
        )

        assert pytest.approx(rmp["metrics"]["rmp_mv"], rel=1e-3) == -65.21163940429688
        assert pytest.approx(rin["metrics"]["rin_mohm"], rel=1e-3) == 73.80752563476562
        # CC capacitance uses steady-state Rin (118.2636 MOhm) and polarity-validated Rs (0 MOhm at pre-step t=0.2 s)
        assert pytest.approx(cm["metrics"]["capacitance_pf"], rel=1e-3) == 493.66449165044764
        assert pytest.approx(sag["metrics"]["sag_ratio"], rel=1e-3) == 1.579858105166099

    def test_single_spike_wrapper_threshold_max_dvdt_half_width(self, rec_spiking):
        """Single-spike kinetic features should remain stable on the last sweep."""
        from synaptipy.core.analysis.single_spike import run_spike_detection_wrapper

        ch = _ch0(rec_spiking)
        last_idx = ch.num_trials - 1
        data = ch.get_data(last_idx)
        time = ch.get_relative_time_vector(last_idx)
        sampling_rate = float(ch.sampling_rate)

        result = run_spike_detection_wrapper(
            data,
            time,
            sampling_rate,
            threshold=-20.0,
            refractory_period=0.002,
            dvdt_threshold=20.0,
        )
        metrics = result["metrics"]

        assert metrics["spike_count"] == 12
        assert pytest.approx(float(metrics["spike_times"][0]), rel=1e-3) == 0.07475
        assert pytest.approx(metrics["ap_threshold_mean"], rel=1e-3) == -45.7260567885648
        assert pytest.approx(metrics["max_dvdt_mean"], rel=1e-3) == 225.84618462456595
        assert pytest.approx(metrics["half_width_mean"], rel=1e-3) == 0.9996126123612283

    def test_firing_dynamics_fi_curve_spike_count_and_adaptation(self, rec_spiking):
        """F-I extractor should preserve spike counts and first finite adaptation ratio."""
        from synaptipy.core.analysis.firing_dynamics import calculate_fi_curve

        ch = _ch0(rec_spiking)
        sweeps = [ch.get_data(i) for i in range(ch.num_trials)]
        times = [ch.get_relative_time_vector(i) for i in range(ch.num_trials)]

        fi = calculate_fi_curve(
            sweeps=sweeps,
            time_vectors=times,
            current_steps=list(range(ch.num_trials)),
            threshold=-20.0,
            refractory_ms=2.0,
        )

        assert fi["spike_counts"][-1] == 12
        first_finite_adaptation = next(v for v in fi["adaptation_ratios"] if np.isfinite(v))
        assert pytest.approx(first_finite_adaptation, rel=1e-3) == 1.6642066420664208


class TestGoldenMasterPrimaryPipelinesSynthetic:
    """Deterministic synthetic golden values for synaptic and evoked pipelines."""

    def test_synaptic_threshold_event_detection_count_amplitude_tau(self):
        """Threshold event detector should preserve event count, amplitude, and kinetics."""
        from synaptipy.core.analysis.synaptic_events import run_event_detection_threshold_wrapper

        data, time, sampling_rate = _make_synaptic_trace()
        result = run_event_detection_threshold_wrapper(
            data,
            time,
            sampling_rate,
            threshold=4.0,
            direction="negative",
            refractory_period=0.03,
            rolling_baseline_window_ms=50.0,
            use_quiescent_noise_floor=True,
            quiescent_window_ms=20.0,
        )
        metrics = result["metrics"]

        assert metrics["event_count"] == 10
        assert pytest.approx(metrics["mean_local_amplitude"], rel=1e-3) == 4.742394087490832
        assert pytest.approx(metrics["tau_mono_ms"], rel=1e-3) == 3.9788918575712935
        assert pytest.approx(metrics["mean_event_charge"], rel=1e-3) == -0.02025645611362655

    def test_evoked_opto_latency_jitter_and_integrated_charge(self):
        """Opto wrapper latency/jitter and AUC proxy should remain numerically stable."""
        from synaptipy.core.analysis.evoked_responses import run_opto_sync_wrapper

        data, time, ttl, onsets, sampling_rate = _make_opto_trace()
        result = run_opto_sync_wrapper(
            data,
            time,
            sampling_rate,
            ttl_data=ttl,
            event_detection_type="Spikes",
            spike_threshold=-10.0,
            response_window_ms=20.0,
        )
        metrics = result["metrics"]

        assert pytest.approx(metrics["optical_latency_ms"], rel=1e-3) == 5.500000000000005
        assert pytest.approx(metrics["spike_jitter_ms"], rel=1e-3) == 1.1180339887498958
        assert pytest.approx(metrics["response_probability"], rel=1e-3) == 1.0

        # Integrated charge proxy: baseline-subtracted AUC in each 20 ms post-stimulus window.
        auc_values = []
        for onset in onsets:
            response_mask = (time >= onset) & (time < onset + 0.02)
            baseline_mask = (time >= onset - 0.01) & (time < onset)
            baseline = float(np.mean(data[baseline_mask]))
            auc_values.append(float(np.trapezoid(data[response_mask] - baseline, time[response_mask])))

        assert pytest.approx(float(np.mean(auc_values)), rel=1e-3) == 0.005999999999999964


# ---------------------------------------------------------------------------
# Expanded Golden-Master Lie Detector: passive-properties VC/CC paths and
# spike-feature kinetics — all SciPy-dependent and historically untested.
# ---------------------------------------------------------------------------

# ── Shared synthetic-data helpers ──────────────────────────────────────────


def _make_vc_transient(
    rs_mohm: float = 10.0,
    cm_pf: float = 100.0,
    v_step_mv: float = -10.0,
    onset_s: float = 0.010,
    i_hold_pa: float = -50.0,
    sampling_rate: float = 50_000.0,
    duration_s: float = 0.05,
) -> tuple:
    """Return (current_trace, time_vector) for a synthetic VC capacitive transient.

    Physics: I(t) = I_hold + I_peak * exp(-t / tau_c)
    where I_peak = V_step / Rs  and  tau_c = Rs * Cm.
    """
    t = np.arange(0.0, duration_s, 1.0 / sampling_rate)
    tau_c = rs_mohm * 1e6 * cm_pf * 1e-12  # seconds
    i_peak_pa = (v_step_mv * 1e-3) / (rs_mohm * 1e6) * 1e12  # pA
    i = np.full_like(t, i_hold_pa)
    oi = int(onset_s * sampling_rate)
    i[oi:] += i_peak_pa * np.exp(-(t[oi:] - onset_s) / tau_c)
    return i, t


def _make_cc_rs_trace(
    rs_mohm: float = 15.0,
    rin_mohm: float = 200.0,
    tau_ms: float = 20.0,
    i_step_pa: float = -20.0,
    onset_s: float = 0.1,
    v_rest_mv: float = -65.0,
    sampling_rate: float = 20_000.0,
    duration_s: float = 0.2,
) -> tuple:
    """Return (voltage_trace, time_vector) for a synthetic CC voltage response.

    The trace contains a fast Rs artifact (tau_fast = Rs*Cm) followed by a
    slow membrane response (tau_mem).  Cm is fixed at 100 pF internally.
    """
    t = np.arange(0.0, duration_s, 1.0 / sampling_rate)
    tau_fast_s = rs_mohm * 1e6 * 100e-12  # 100 pF assumed
    dv_fast = (rs_mohm * 1e6 * i_step_pa * 1e-12) * 1e3  # mV
    dv_ss = (rin_mohm * 1e6 * i_step_pa * 1e-12) * 1e3  # mV
    v = np.full_like(t, v_rest_mv)
    oi = int(onset_s * sampling_rate)
    tp = t[oi:] - onset_s
    v[oi:] = v_rest_mv + dv_fast * np.exp(-tp / tau_fast_s) + dv_ss * (1.0 - np.exp(-tp / (tau_ms / 1000.0)))
    return v, t


def _make_iv_sweeps(
    rin_mohm: float = 200.0,
    v_rest_mv: float = -65.0,
    current_steps_pa: tuple = (-60.0, -40.0, -20.0, 0.0, 20.0),
    sampling_rate: float = 10_000.0,
    duration_s: float = 0.5,
    step_start_s: float = 0.1,
    step_end_s: float = 0.4,
) -> tuple:
    """Return (sweeps, time_vectors, current_steps) for a linear Ohmic I-V protocol."""
    t = np.arange(0.0, duration_s, 1.0 / sampling_rate)
    sweeps, tvecs = [], []
    for i_pa in current_steps_pa:
        dv = (rin_mohm * 1e6 * i_pa * 1e-12) * 1e3  # mV
        v = np.full_like(t, v_rest_mv)
        v[int(step_start_s * sampling_rate) : int(step_end_s * sampling_rate)] += dv
        sweeps.append(v)
        tvecs.append(t.copy())
    return sweeps, tvecs, list(current_steps_pa)


def _make_spike_trace(
    spike_times_s: tuple = (0.1, 0.3),
    sampling_rate: float = 40_000.0,
    duration_s: float = 0.5,
    v_rest: float = -70.0,
    v_peak: float = 40.0,
    v_ahp: float = -80.0,
    rise_ms: float = 0.3,
    fall_ms: float = 0.8,
    ahp_ms: float = 15.0,
) -> tuple:
    """Return (voltage_trace, time_vector) with deterministic triangular AP waveforms."""
    t = np.arange(0.0, duration_s, 1.0 / sampling_rate)
    v = np.full(len(t), v_rest)
    for st in spike_times_s:
        for i, tt in enumerate(t):
            dt = (tt - st) * 1000.0  # ms
            if dt < 0.0:
                continue
            elif dt < rise_ms:
                v[i] += (v_peak - v_rest) * (dt / rise_ms)
            elif dt < rise_ms + fall_ms:
                v[i] += (v_peak - v_rest) * (1.0 - (dt - rise_ms) / fall_ms)
            elif dt < rise_ms + fall_ms + ahp_ms:
                v[i] += (v_ahp - v_rest) * np.exp(-(dt - rise_ms - fall_ms) / (ahp_ms * 0.3))
    return v, t


# ── Test class ─────────────────────────────────────────────────────────────


class TestGoldenMasterExtendedSynthetic:
    """Golden master assertions for SciPy-dependent passive-properties and
    spike-kinetics functions that previously lacked numerical snapshots.

    All data is deterministic (no random seeds needed) and all reference
    values were computed on the reference implementation; update them only
    after verifying the new outputs are scientifically correct.
    """

    # ── calculate_vc_transient_parameters ────────────────────────────────

    def test_vc_transient_rs_cm_tau_charge(self):
        """VC transient: Rs, Cm (charge method), tau_c, and peak current must be stable.

        Synthetic ground truth: Rs=10 MΩ, Cm=100 pF, V_step=-10 mV.
          I_peak = V_step / Rs = -1000 pA
          tau_c  = Rs * Cm = 1.0 ms
        """
        from synaptipy.core.analysis.passive_properties import calculate_vc_transient_parameters

        i_trace, t = _make_vc_transient(rs_mohm=10.0, cm_pf=100.0, v_step_mv=-10.0)
        result = calculate_vc_transient_parameters(
            current_trace=i_trace,
            time_vector=t,
            step_onset_time=0.010,
            voltage_step_mv=-10.0,
            baseline_window_s=0.005,
            transient_window_ms=5.0,
        )

        # Series resistance: exact by construction (no fitting involved)
        assert not np.isnan(result["rs_mohm"]), "rs_mohm should not be NaN"
        assert pytest.approx(result["rs_mohm"], rel=1e-6) == 10.0

        # Transient peak current
        assert pytest.approx(result["transient_peak_pa"], rel=1e-6) == -1000.0

        # Capacitive time constant (mono-exp fit — allow 1 % relative tolerance)
        assert not np.isnan(result["tau_c_ms"]), "tau_c_ms should not be NaN"
        assert pytest.approx(result["tau_c_ms"], rel=1e-2) == 1.0

        # Cm from charge integral — reference value from calibration run
        # Reference: 93.49236448691299 pF  (slight underestimate due to finite
        # transient window capturing only ~98% of the exponential tail)
        assert not np.isnan(result["cm_pf"]), "cm_pf should not be NaN"
        assert pytest.approx(result["cm_pf"], rel=1e-3) == 93.49236448691299

        # Cm from exponential fit — should be much closer to the exact 100 pF
        assert not np.isnan(result["cm_fit_pf"]), "cm_fit_pf should not be NaN"
        assert pytest.approx(result["cm_fit_pf"], rel=1e-2) == 100.0

    # ── calculate_cc_series_resistance_fast ──────────────────────────────

    def test_cc_series_resistance_and_derived_cm(self):
        """CC Rs fast-artifact: Rs and Cm-derived must be numerically stable.

        Synthetic ground truth: Rs=15 MΩ, Rin=200 MΩ, tau=20 ms, I=-20 pA.
          delta_V_fast = Rs * I = -0.3 mV
          Rs (MΩ)      = 0.3 mV / 20 pA * 1e3 = 15 MΩ
          Cm_derived   = tau / Rin = 20 ms / 200 MΩ = 100 pF
        """
        from synaptipy.core.analysis.passive_properties import calculate_cc_series_resistance_fast

        v_trace, t = _make_cc_rs_trace(rs_mohm=15.0, rin_mohm=200.0, tau_ms=20.0, i_step_pa=-20.0)
        result = calculate_cc_series_resistance_fast(
            voltage_trace=v_trace,
            time_vector=t,
            step_onset_time=0.1,
            current_step_pa=-20.0,
            artifact_window_ms=0.1,
            tau_ms=20.0,
            rin_mohm=200.0,
        )

        # Rs — extrapolation introduces small deviation; allow 0.1 % tolerance
        assert not np.isnan(result["rs_cc_mohm"]), "rs_cc_mohm should not be NaN"
        # Reference: 15.003808513868933 MΩ
        assert pytest.approx(result["rs_cc_mohm"], rel=1e-3) == 15.003808513868933

        # Cm derived analytically — exact by construction
        assert not np.isnan(result["cm_derived_pf"]), "cm_derived_pf should not be NaN"
        assert pytest.approx(result["cm_derived_pf"], rel=1e-6) == 100.0

    # ── calculate_iv_curve ───────────────────────────────────────────────

    def test_iv_curve_linear_membrane_rin_r2_intercept(self):
        """I-V curve linear regression must recover exact Rin for a perfect Ohmic membrane.

        Synthetic ground truth: Rin=200 MΩ, 5 symmetric current steps.
          Slope of delta_V vs I (nA) = Rin (MΩ) = 200 MΩ exactly.
          R² = 1.0 for a perfect linear I-V.
          Intercept ≈ 0 V (floating-point machine epsilon).
        """
        from synaptipy.core.analysis.passive_properties import calculate_iv_curve

        sweeps, tvecs, isteps = _make_iv_sweeps(
            rin_mohm=200.0,
            current_steps_pa=(-60.0, -40.0, -20.0, 0.0, 20.0),
        )
        result = calculate_iv_curve(
            sweeps=sweeps,
            time_vectors=tvecs,
            current_steps=isteps,
            baseline_window=(0.0, 0.09),
            response_window=(0.15, 0.39),
        )

        # Slope = Rin (MΩ) from linregress on (I_nA, delta_V_mV)
        assert result["rin_aggregate_mohm"] is not None
        assert pytest.approx(result["rin_aggregate_mohm"], rel=1e-6) == 200.0

        # Perfect linear fit → R² = 1.0 exactly
        assert pytest.approx(result["iv_r_squared"], rel=1e-9) == 1.0

        # Intercept ≈ 0 (allow 1 μV absolute tolerance — floating-point residual)
        assert pytest.approx(result["iv_intercept"], abs=1e-6) == 0.0

        # Linear Ohmic membrane → no rectification (RI = 1.0)
        assert result["rectification_index"] is not None
        assert pytest.approx(result["rectification_index"], rel=1e-6) == 1.0

        # Verify the five delta_V values match Rin * I_nA exactly
        expected_dvs = [-12.0, -8.0, -4.0, 0.0, 4.0]  # mV
        for measured, expected in zip(result["delta_vs"], expected_dvs):
            assert pytest.approx(float(measured), rel=1e-6) == expected

    # ── calculate_spike_features ─────────────────────────────────────────

    def test_spike_features_half_width_fahp_mahp_stable(self):
        """AP waveform kinetics (half-width, fAHP, mAHP) must be numerically stable.

        Synthetic ground truth: triangular AP with known geometry.
          rise_ms=0.3, fall_ms=0.8 → half-width at 50% amplitude level.
          At 40 kHz, expected half-width ≈ 0.55 ms (verified on reference run).
          fAHP window (1-5 ms post-peak): AHP depth ≈ 9.565 mV.
          mAHP window (10-50 ms post-peak): AHP depth ≈ 1.295 mV.
        """
        from synaptipy.core.analysis.single_spike import calculate_spike_features, detect_spikes_threshold

        v_trace, t = _make_spike_trace(spike_times_s=(0.1, 0.3))
        spike_result = detect_spikes_threshold(
            data=v_trace,
            time=t,
            threshold=-20.0,
            refractory_samples=int(0.002 * 40_000.0),
            dvdt_threshold=5.0,
        )
        assert spike_result.value == 2, "Should detect exactly 2 synthetic spikes"

        features = calculate_spike_features(
            data=v_trace,
            time=t,
            spike_indices=spike_result.spike_indices,
            dvdt_threshold=5.0,
            ahp_window_sec=0.05,
        )
        assert len(features) == 2

        for feat in features:
            # Half-width at 50 % amplitude level (ms) — Reference: 0.55 ms
            assert not np.isnan(feat.half_width), "half_width should not be NaN"
            assert pytest.approx(feat.half_width, rel=1e-3) == 0.5500000000000015

            # Peak amplitude: v_peak - v_threshold = 40 - (-70) = 110 mV
            assert pytest.approx(feat.amplitude, rel=1e-6) == 110.0

            # fast-AHP depth (1-5 ms post-peak) — Reference: 9.56528739 mV
            assert not np.isnan(feat.fahp_depth), "fahp_depth should not be NaN"
            assert pytest.approx(feat.fahp_depth, rel=1e-4) == 9.565287387880084

            # medium-AHP depth (10-50 ms post-peak) — Reference: 1.29452088 mV
            assert not np.isnan(feat.mahp_depth), "mahp_depth should not be NaN"
            assert pytest.approx(feat.mahp_depth, rel=1e-4) == 1.2945208811655853

            # max dV/dt (upstroke rate) — Reference: 366.667 V/s
            assert pytest.approx(feat.max_dvdt, rel=1e-3) == 366.6666666666667


# ---------------------------------------------------------------------------
# Comprehensive Golden-Master Coverage: remaining core analyses, DSP filters,
# AnalyzePPR artifact subtraction, spiked/peeled evoked modes, dense barrages,
# optical/tabular + HEKA PatchMaster I/O, and registry completeness invariant.
# ---------------------------------------------------------------------------

GOLDEN_COVERED_CORE_LEAF_ANALYSES = {
    "rmp_analysis",
    "rin_analysis",
    "tau_analysis",
    "sag_ratio_analysis",
    "capacitance_analysis",
    "iv_curve_analysis",
    "spike_detection",
    "phase_plane_analysis",
    "excitability_analysis",
    "burst_analysis",
    "train_dynamics",
    "event_detection_threshold",
    "event_detection_deconvolution",
    "optogenetic_sync",
    "paired_pulse_ratio",
    "stimulus_train_stp",
    "ion_activation",
    "ion_inactivation",
    "ion_dynamic_kinetics",
    "ion_voltage_ramp",
    "ion_unitary_pharmacology",
}

CORE_MODULE_AGGREGATOR_TABS = {
    "passive_properties",
    "single_spike",
    "firing_dynamics",
    "synaptic_events",
    "evoked_responses",
    "ion_channels",
}


def _make_five_pulse_20hz_stp_trace(sampling_rate: float = 10_000.0):
    """Deterministic 5-pulse 20 Hz facilitating EPSP train (4, 5, 6, 7, 8 mV on -65 mV rest)."""
    t = np.arange(0.0, 0.50, 1.0 / sampling_rate)
    v = np.full_like(t, -65.0)
    for idx_p, amp in enumerate((4.0, 5.0, 6.0, 7.0, 8.0)):
        onset = 0.050 + idx_p * 0.050 + 0.002
        msk = t >= onset
        dt = t[msk] - onset
        psp = np.exp(-dt / 0.030) - np.exp(-dt / 0.002)
        v[msk] += amp * (psp / np.max(psp))
    return v, t, sampling_rate


class TestGoldenMasterFullSuiteCoverage:
    """Deterministic golden snapshots across all remaining core pipelines and I/O paths."""

    def test_every_registered_core_analysis_has_golden_master_coverage(self):
        """Meta-invariant: adding a new built-in core analysis requires a Golden Master test."""
        import synaptipy.core.analysis  # noqa: F401
        from synaptipy.core.analysis.registry import AnalysisRegistry

        core_registered = {
            name
            for name in AnalysisRegistry.list_analysis()
            if getattr(AnalysisRegistry.get_function(name), "__module__", "").startswith("synaptipy.core.analysis.")
        }
        leaf_analyses = core_registered - CORE_MODULE_AGGREGATOR_TABS
        uncovered = leaf_analyses - GOLDEN_COVERED_CORE_LEAF_ANALYSES
        assert not uncovered, f"Core analyses missing Golden Master coverage: {sorted(uncovered)}"

    def test_phase_plane_burst_and_train_dynamics_golden_values(self):
        """Phase-plane kinetics, burst grouping, and ISI regularity metrics (CV/CV2/LV/adaptation)."""
        from synaptipy.core.analysis.registry import AnalysisRegistry

        # 1. Smooth half-cosine action potential at 40 kHz
        fs_ap = 40_000.0
        t_ap = np.arange(0.0, 0.05, 1.0 / fs_ap)
        v_ap = np.full_like(t_ap, -70.0)
        for i, tt in enumerate(t_ap):
            dt = (tt - 0.010) * 1000.0
            if 0.0 <= dt < 0.35:
                v_ap[i] = -70.0 + 110.0 * (0.5 * (1.0 - np.cos(np.pi * dt / 0.35)))
            elif 0.35 <= dt < 1.15:
                v_ap[i] = -70.0 + 110.0 * (0.5 * (1.0 + np.cos(np.pi * (dt - 0.35) / 0.80)))
            elif 1.15 <= dt < 15.0:
                v_ap[i] = -70.0 - 8.0 * np.exp(-(dt - 1.15) / 4.0) * np.sin(np.pi * min(1.0, (dt - 1.15) / 1.5))

        pp = AnalysisRegistry.execute("phase_plane_analysis", v_ap, t_ap, fs_ap, threshold=-20.0, dvdt_threshold=20.0)
        assert pytest.approx(pp.metrics["threshold_v"], rel=1e-5) == -70.0
        assert pytest.approx(pp.metrics["max_dvdt"], rel=1e-4) == 489.44054612896076

        # 2. Deterministic 2-burst adapting spike train (7 spikes total: 4 + 3)
        fs_tr = 10_000.0
        t_tr = np.arange(0.0, 1.0, 1.0 / fs_tr)
        v_tr = np.full_like(t_tr, -65.0)
        for st in (0.100, 0.108, 0.118, 0.130, 0.500, 0.509, 0.521):
            idx = int(round(st * fs_tr))
            v_tr[idx - 3 : idx + 4] = np.array([-45.0, -25.0, 10.0, 35.0, 5.0, -35.0, -68.0])

        burst = AnalysisRegistry.execute(
            "burst_analysis",
            v_tr,
            t_tr,
            fs_tr,
            threshold=-20.0,
            max_isi_start_ms=15.0,
            max_isi_end_ms=20.0,
            min_spikes=3,
        )
        assert burst.metrics["burst_count"] == 2
        assert pytest.approx(burst.metrics["spikes_per_burst_avg"], rel=1e-6) == 3.5
        assert pytest.approx(burst.metrics["burst_duration_avg"], rel=1e-4) == 0.0255

        td = AnalysisRegistry.execute("train_dynamics", v_tr, t_tr, fs_tr, threshold=-20.0, refractory_ms=2.0)
        assert td.metrics["spike_count"] == 7
        assert pytest.approx(td.metrics["mean_isi_s"], rel=1e-6) == 0.07016666666666667
        assert pytest.approx(td.metrics["cv"], rel=1e-5) == 1.9111282332269166
        assert pytest.approx(td.metrics["cv2"], rel=1e-5) == 0.8938226864210094
        assert pytest.approx(td.metrics["lv"], rel=1e-5) == 1.0959479586300052
        assert pytest.approx(td.metrics["adaptation_index"], rel=1e-5) == 0.06590870468807727

    def test_deconvolution_and_dense_synaptic_barrage_quantile_baseline(self):
        """Wiener deconvolution kinetics and polarity-quantile + sigma-clip dense barrage baseline."""
        from synaptipy.core.analysis.registry import AnalysisRegistry

        fs = 10_000.0
        t = np.arange(0.0, 1.0, 1.0 / fs)
        d = np.zeros_like(t)
        kt = np.arange(0.0, 0.06, 1.0 / fs)
        kern = -(np.exp(-kt / 0.008) - np.exp(-kt / 0.001))
        kern = kern / np.max(np.abs(kern)) * 15.0
        for onset in (0.15, 0.35, 0.55, 0.75):
            idx = int(onset * fs)
            d[idx : idx + kern.size] += kern

        deconv = AnalysisRegistry.execute(
            "event_detection_deconvolution",
            d,
            t,
            fs,
            direction="negative",
            tau_rise_ms=1.0,
            tau_decay_ms=8.0,
            threshold_sd=4.0,
        )
        assert deconv.metrics["event_count"] == 4
        assert pytest.approx(deconv.metrics["mean_local_amplitude"], rel=1e-3) == 8.518475705481624
        assert pytest.approx(deconv.metrics["tau_mono_ms"], rel=1e-3) == 3.815936107951558
        assert pytest.approx(deconv.metrics["mean_auc"], rel=1e-3) == 46.30924825840325

        # Continuous 28.6 Hz overlapping inward EPSC barrage on -70 mV resting potential
        t_bar = np.arange(0.0, 2.0, 1.0 / fs)
        rng = np.random.default_rng(2026)
        d_bar = -70.0 + 0.35 * rng.standard_normal(t_bar.size)
        kt_b = np.arange(0.0, 0.08, 1.0 / fs)
        k_bar = -(np.exp(-kt_b / 0.018) - np.exp(-kt_b / 0.0015))
        k_bar = k_bar / np.max(np.abs(k_bar)) * 18.0
        for on in np.arange(0.03, 1.95, 0.035):
            idx = int(on * fs)
            end = min(d_bar.size, idx + k_bar.size)
            d_bar[idx:end] += k_bar[: end - idx]

        bar = AnalysisRegistry.execute(
            "event_detection_threshold",
            d_bar,
            t_bar,
            fs,
            threshold=6.0,
            direction="negative",
            refractory_period=0.02,
            use_rolling_baseline=True,
            rolling_baseline_window_ms=120.0,
            rolling_baseline_method="Polarity Quantile (Dense Barrage)",
            rolling_baseline_quantile=0.88,
            use_quiescent_noise_floor=True,
            barrage_sigma_clip=True,
        )
        assert bar.metrics["event_count"] == 55
        assert pytest.approx(bar.metrics["resting_baseline"], abs=0.05) == -70.00902641975301
        assert pytest.approx(bar.metrics["mean_auc"], rel=1e-3) == 7.88104119634487

    def test_ppr_residual_tail_stp_extrapolated_decay_and_evoked_spiked_modes(self):
        """PPR tail subtraction, 20 Hz STP peeling, and all 4 Evoked spiked-response modes."""
        from synaptipy.core.analysis.registry import AnalysisRegistry

        fs = 10_000.0
        # 1. Paired-pulse ratio with overlapping exponential tail (ground truth P1=10, P2=15 -> PPR=1.5)
        t_ppr = np.arange(0.0, 0.30, 1.0 / fs)
        v_ppr = np.full_like(t_ppr, -65.0)
        ttl_ppr = np.zeros_like(t_ppr)
        for onset, amp in ((0.050, 10.0), (0.080, 15.0)):
            s_i = int(onset * fs)
            ttl_ppr[s_i : s_i + 10] = 5.0
            ev_on = onset + 0.002
            msk = t_ppr >= ev_on
            dt = t_ppr[msk] - ev_on
            psp = np.exp(-dt / 0.025) - np.exp(-dt / 0.002)
            v_ppr[msk] += amp * (psp / np.max(psp))

        ppr = AnalysisRegistry.execute(
            "paired_pulse_ratio",
            v_ppr,
            t_ppr,
            fs,
            ttl_data=ttl_ppr,
            use_ttl=True,
            polarity="positive",
            response_window_ms=25.0,
        )
        assert pytest.approx(ppr.metrics["amplitude_corrected_p1"], rel=1e-5) == 10.0
        assert pytest.approx(ppr.metrics["amplitude_raw_p2"], rel=1e-4) == 13.372559290166613
        assert pytest.approx(ppr.metrics["amplitude_corrected_p2"], rel=1e-3) == 14.86719487453734
        assert pytest.approx(ppr.metrics["ratio_p2"], rel=1e-3) == 1.486719487453734

        # 2. 5-pulse 20 Hz facilitating STP train (4, 5, 6, 7, 8 mV -> ratios 1.25, 1.50, 1.75, 2.00)
        v_stp, t_stp, _ = _make_five_pulse_20hz_stp_trace(fs)
        stp = AnalysisRegistry.execute(
            "stimulus_train_stp",
            v_stp,
            t_stp,
            fs,
            use_ttl=False,
            stim_start_s=0.050,
            stim_frequency_hz=20.0,
            n_pulses=5,
            polarity="positive",
            response_window_ms=45.0,
            baseline_mode="Extrapolated Decay",
        )
        assert stp.metrics["valid_pulse_count"] == 5
        assert stp.metrics["stp_type"] == "facilitation"
        assert pytest.approx(stp.metrics["R2/R1"], rel=1e-4) == 1.2500019154837716
        assert pytest.approx(stp.metrics["R3/R1"], rel=1e-4) == 1.5000023950234223
        assert pytest.approx(stp.metrics["R4/R1"], rel=1e-4) == 1.7500028740619697
        assert pytest.approx(stp.metrics["R5/R1"], rel=1e-4) == 2.0000033531004
        assert pytest.approx(stp.metrics["steady_state_ratio"], rel=1e-4) == 1.7500028740619307
        assert pytest.approx(stp.metrics["mean_auc"], rel=1e-3) == 216.519317127089

        # 3. Evoked response with suprathreshold action potential riding on pulse 2
        v_evk = v_stp.copy()
        sp_i = int(0.106 * fs)
        v_evk[sp_i : sp_i + 8] = np.array([-35.0, 5.0, 32.0, 12.0, -22.0, -48.0, -56.0, -58.0])
        common_evk = dict(
            use_ttl=False,
            stim_start_s=0.050,
            stim_frequency_hz=20.0,
            n_pulses=5,
            event_detection_type="Events (Threshold)",
            event_threshold=1.5,
            event_direction="positive",
            response_window_ms=45.0,
            baseline_mode="Extrapolated Decay",
            ignore_spikes=True,
            spike_cutoff=-20.0,
        )
        excl = AnalysisRegistry.execute(
            "optogenetic_sync",
            v_evk,
            t_stp,
            fs,
            spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
            **common_evk,
        )
        assert excl.metrics["event_count"] == 4
        assert excl.metrics["separated_spike_count"] == 1
        assert pytest.approx(excl.metrics["response_probability"], rel=1e-6) == 0.8
        assert pytest.approx(excl.metrics["mean_local_amplitude"], rel=1e-3) == 6.256483548807855

        tail_sub = AnalysisRegistry.execute(
            "optogenetic_sync",
            v_evk,
            t_stp,
            fs,
            spiked_event_mode="Spike Tail Subtracted (Fit to Baseline)",
            **common_evk,
        )
        assert tail_sub.metrics["event_count"] == 5
        assert pytest.approx(tail_sub.metrics["mean_local_amplitude"], rel=1e-3) == 6.001442979055364
        assert pytest.approx(tail_sub.metrics["blanked_spike_auc"], rel=1e-3) == 30.322041111913958

        vcut = AnalysisRegistry.execute(
            "optogenetic_sync",
            v_evk,
            t_stp,
            fs,
            spiked_event_mode="Sharp Vertical Cut",
            **common_evk,
        )
        assert vcut.metrics["event_count"] == 5
        assert pytest.approx(vcut.metrics["mean_local_amplitude"], rel=1e-3) == 6.2000458966810506
        assert pytest.approx(vcut.metrics["blanked_spike_auc"], rel=1e-3) == 50.41117708116278

    def test_dsp_filter_topologies_comb_hum_and_analyseppr_artifact_subtraction(self):
        """Butterworth/-3 dB Bessel/Gaussian cutoff gains, DC-safe comb filter, and AnalyzePPR solver."""
        from synaptipy.core.artifact_subtraction import subtract_stimulus_artifacts_analyseppr
        from synaptipy.core.signal_processor import comb_filter, lowpass_filter

        fs = 10_000.0
        t = np.arange(0.0, 1.0, 1.0 / fs)
        sine_fc = np.sin(2.0 * np.pi * 100.0 * t)
        ref_rms = float(np.sqrt(np.mean(sine_fc[2000:8000] ** 2)))

        # Two-pass sosfiltfilt at fc = 100 Hz: (-3 dB)^2 = 0.5 amplitude ratio for Butterworth & normalized Bessel
        bw = lowpass_filter(sine_fc, cutoff=100.0, fs=fs, order=4, filter_type="butterworth")
        bs = lowpass_filter(sine_fc, cutoff=100.0, fs=fs, order=4, filter_type="bessel")
        gs = lowpass_filter(sine_fc, cutoff=100.0, fs=fs, order=4, filter_type="gaussian")
        assert pytest.approx(float(np.sqrt(np.mean(bw[2000:8000] ** 2))) / ref_rms, rel=1e-5) == 0.5
        assert pytest.approx(float(np.sqrt(np.mean(bs[2000:8000] ** 2))) / ref_rms, rel=1e-5) == 0.5
        assert pytest.approx(float(np.sqrt(np.mean(gs[2000:8000] ** 2))) / ref_rms, rel=1e-4) == 0.7071934620533419

        # 50 Hz harmonic comb filter preserves DC resting potential (-65 mV) and 10 Hz physiological wave
        clean_10hz = -65.0 + np.sin(2.0 * np.pi * 10.0 * t)
        hum = clean_10hz + 0.5 * np.sin(2.0 * np.pi * 50.0 * t) + 0.3 * np.sin(2.0 * np.pi * 150.0 * t)
        dehummed = comb_filter(hum, freq=50.0, Q=30.0, fs=fs)
        assert pytest.approx(float(np.mean(dehummed[2000:8000])), abs=1e-3) == -65.0
        residual_rms = float(np.sqrt(np.mean((dehummed[2000:8000] - clean_10hz[2000:8000]) ** 2)))
        assert pytest.approx(residual_rms, rel=1e-3) == 0.020751060544518963

        # AnalyzePPR multi-sweep ensemble variance-knee artifact subtraction recovers -80 pA EPSC peak
        t_art = np.arange(0.0, 0.10, 1.0 / 20_000.0)
        sweeps_art = []
        for amp in (80.0, 120.0, 160.0, 200.0):
            dt_art = np.maximum(0.0, t_art - 0.020)
            art = np.where(t_art >= 0.020, -45.0 * np.exp(-dt_art / 0.002) - 12.0 * np.exp(-dt_art / 0.012), 0.0)
            art[(t_art >= 0.020) & (t_art < 0.0203)] += 250.0
            dt_ev = np.maximum(0.0, t_art - 0.0225)
            epsc_raw = np.where(t_art >= 0.0225, np.exp(-dt_ev / 0.005) - np.exp(-dt_ev / 0.0007), 0.0)
            sweeps_art.append(art - amp * (epsc_raw / np.max(epsc_raw)))
        mat_art = np.vstack(sweeps_art)
        art_res = subtract_stimulus_artifacts_analyseppr(
            mat_art[0],
            t_art,
            sampling_rate=20_000.0,
            stim_onsets_s=[0.020],
            ensemble_traces=mat_art,
        )
        assert art_res["applied"] is True
        assert pytest.approx(float(np.min(art_res["corrected_data"])), rel=1e-3) == -79.993953

    def test_low_rate_optical_csv_and_heka_dat2_golden_batch_parity(self, tmp_path):
        """10 Hz ΔF/F CSV and native HEKA DAT2 multi-series reader match golden values through BatchAnalysisEngine."""
        from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
        from synaptipy.core.analysis.registry import AnalysisRegistry
        from synaptipy.core.protocols import ProtocolAssignment
        from synaptipy.infrastructure.file_readers.heka_reader import write_heka_dat2_bundle
        from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

        adapter = NeoAdapter()

        # 1. Low-rate 10 Hz ΔF/F tabular optical trace
        p_csv = tmp_path / "golden_gcamp.csv"
        t_opt = np.arange(200) / 10.0
        dt_opt = np.maximum(0.0, t_opt - 4.0)
        raw_ca = np.where(t_opt >= 4.0, np.exp(-dt_opt / 1.5) - np.exp(-dt_opt / 0.25), 0.0)
        y_opt = 1.5 * (raw_ca / np.max(raw_ca))
        p_csv.write_text(
            "time_s,GCaMP (ΔF/F)\n" + "\n".join(f"{tt:.3f},{yy:.6f}" for tt, yy in zip(t_opt, y_opt)) + "\n",
            encoding="utf-8",
        )
        rec_opt = adapter.read_recording(p_csv)
        rec_opt.protocol_map.add(ProtocolAssignment("signal_only", (0,)))
        opt_params = {"threshold": 0.3, "direction": "positive", "refractory_period": 0.5, "amplitude_window_ms": 3000}
        rows_opt = BatchAnalysisEngine(max_workers=1).run_batch(
            [rec_opt],
            [{"analysis": "event_detection_threshold", "scope": "first_trial", "params": opt_params}],
        )
        row0 = rows_opt.to_dict("records")[0]
        assert row0["event_count"] == 1
        assert pytest.approx(row0["tau_mono_ms"], rel=1e-3) == 510.999842379217
        assert pytest.approx(row0["mean_auc"], rel=1e-3) == 24.71669587810439

        # 2. Pure-Python HEKA PatchMaster DAT2 bundle (-65 mV rest, 20 ms membrane tau step at 35 °C)
        p_heka = tmp_path / "golden_heka.dat"
        t_hk = np.arange(5000) / 10_000.0
        v_hk = np.full(5000, -65.0)
        msk_hk = (t_hk >= 0.10) & (t_hk < 0.40)
        v_hk[msk_hk] = -65.0 - 4.0 * (1.0 - np.exp(-(t_hk[msk_hk] - 0.10) / 0.020))
        write_heka_dat2_bundle(
            p_heka,
            series_specs=[{"label": "CC_Step", "y_unit": "V", "sampling_rate": 10_000.0, "sweeps": [v_hk * 1e-3]}],
            temperature_c=35.0,
        )
        rec_hk = adapter.read_recording(f"{p_heka}::CC_Step")
        assert pytest.approx(rec_hk.recording_temperature, rel=1e-6) == 35.0
        ch_hk = next(iter(rec_hk.channels.values()))
        rmp_hk = AnalysisRegistry.execute(
            "rmp_analysis", ch_hk.get_data(0), ch_hk.get_relative_time_vector(0), 10_000.0, baseline_end=0.09
        )
        tau_hk = AnalysisRegistry.execute(
            "tau_analysis",
            ch_hk.get_data(0),
            ch_hk.get_relative_time_vector(0),
            10_000.0,
            stim_start_time=0.10,
            stim_end_time=0.40,
            fit_duration=0.08,
        )
        assert pytest.approx(rmp_hk.metrics["rmp_mv"], abs=1e-3) == -65.0
        assert pytest.approx(tau_hk.metrics["tau_ms"], rel=1e-2) == 20.0

    def test_ion_channels_five_core_methods_golden_values(self):
        """Golden master reference values across all 5 voltage-clamp Ion Channels leaf analyses."""
        from synaptipy.core.analysis.registry import AnalysisRegistry

        fs = 20_000.0
        t = np.arange(0.0, 0.40, 1.0 / fs)
        v_steps = np.arange(-100.0, 40.0, 10.0)
        sweeps, cmds = [], []
        step_m = (t >= 0.025) & (t < 0.125)
        tail_m = (t >= 0.125) & (t < 0.215)
        test_m = (t >= 0.220) & (t < 0.265)
        ramp_m = (t >= 0.280) & (t < 0.380)

        for k_idx, v_s in enumerate(v_steps):
            vc = np.full_like(t, -80.0)
            vc[step_m], vc[tail_m], vc[test_m] = v_s, -80.0, -10.0
            vc[ramp_m] = np.linspace(-100.0, 40.0, int(np.sum(ramp_m)))
            g_s = 40.0 / (1.0 + np.exp((-28.0 - v_s) / 6.5))
            h_s = 0.10 + 0.90 / (1.0 + np.exp((v_s - (-55.0)) / 5.5))
            im = np.zeros_like(t)
            im[step_m] = g_s * (v_s - 60.0)
            im[tail_m] = -500.0 * (g_s / 40.0) * np.exp(-(t[tail_m] - 0.125) / 0.015)
            im[test_m] = -1200.0 * h_s * (1.0 - 0.02 * k_idx)
            v_r = vc[ramp_m]
            im[ramp_m] = (30.0 / (1.0 + np.exp((-24.0 - v_r) / 7.0))) * (v_r - 55.0)
            sweeps.append(im)
            cmds.append(vc)
        t_list = [t] * len(sweeps)

        act = AnalysisRegistry.execute(
            "ion_activation",
            sweeps,
            t_list,
            fs,
            _command_trials=cmds,
            _command_units="mV",
            measure_mode="steady_state_mean",
            response_start_s=0.025,
            response_end_s=0.120,
            e_rev_mode="fixed_nernst",
            fixed_e_rev_mv=60.0,
        )
        assert pytest.approx(act.metrics["g_max"], rel=1e-4) == 40.0
        assert pytest.approx(act.metrics["v_half_mv"], abs=1e-3) == -28.0
        assert pytest.approx(act.metrics["slope_k_mv"], rel=1e-4) == 6.5

        inact = AnalysisRegistry.execute(
            "ion_inactivation",
            [np.where(test_m, -1200.0 * (0.10 + 0.90 / (1.0 + np.exp((v_s - (-55.0)) / 5.5))), 0.0) for v_s in v_steps],
            t_list,
            fs,
            _command_trials=cmds,
            _command_units="mV",
            prepulse_start_s=0.025,
            prepulse_end_s=0.120,
            test_start_s=0.220,
            test_end_s=0.260,
            show_window_current=True,
            act_v_half_mv=-28.0,
            act_k_mv=6.5,
        )
        assert pytest.approx(inact.metrics["v_half_mv"], abs=0.05) == -55.0
        assert pytest.approx(inact.metrics["non_inactivating_pct"], abs=0.2) == 10.0
        assert inact.metrics["window_area_mv"] > 0.2

        kin = AnalysisRegistry.execute(
            "ion_dynamic_kinetics",
            sweeps,
            t_list,
            fs,
            _command_trials=cmds,
            _command_units="mV",
            protocol_mode="tail_currents",
            tail_mode="constant_tail_gv",
            response_start_s=0.025,
            response_end_s=0.120,
            tail_start_s=0.125,
            tail_end_s=0.210,
        )
        assert pytest.approx(kin.metrics["v_half_mv"], abs=0.05) == -28.0
        assert pytest.approx(kin.metrics["mean_tau_deact_ms"], rel=1e-2) == 15.0

        ramp = AnalysisRegistry.execute(
            "ion_voltage_ramp",
            sweeps[:1],
            t_list[:1],
            fs,
            _command_trials=cmds[:1],
            _command_units="mV",
            ramp_start_s=0.280,
            ramp_end_s=0.380,
            artifact_blanking_ms=0.0,
            e_rev_mode="fixed_nernst",
            fixed_e_rev_mv=55.0,
        )
        assert pytest.approx(ramp.metrics["g_max"], rel=1e-2) == 30.0
        assert pytest.approx(ramp.metrics["v_half_mv"], abs=0.2) == -24.0

        pharm = AnalysisRegistry.execute(
            "ion_unitary_pharmacology",
            sweeps,
            t_list,
            fs,
            sub_mode="wash_in_diary_hill",
            response_start_s=0.220,
            response_end_s=0.260,
            sweep_interval_s=5.0,
        )
        assert pharm.metrics["sub_mode_used"] == "wash_in_diary_hill"
        assert np.isfinite(pharm.metrics["control_amplitude_pa"])

    def test_ion_channels_gating_and_reference_subtraction_golden_values(self):
        """Golden master reference values for Reference/Blocker Subtraction, HH m^3*h, Double-Boltzmann, and GHK."""
        from synaptipy.core.analysis.ion_channels.models import ghk_driving_term
        from synaptipy.core.analysis.preprocessing import run_reference_subtraction_processor
        from synaptipy.core.analysis.registry import AnalysisRegistry

        fs = 20_000.0
        t = np.arange(0.0, 0.14, 1.0 / fs)
        step_m = (t >= 0.025) & (t < 0.115)
        t_rel = np.clip(t - 0.025, 0.0, None)

        # 1. Reference / Blocker Subtraction (Control - TTX) + Hodgkin-Huxley m^3*h step kinetics
        v_steps = np.arange(-90.0, 45.0, 10.0)
        ctrl_sweeps, ttx_sweeps, cmds = [], [], []
        env_hh = (1.0 - np.exp(-t_rel / 0.0008)) ** 3 * np.exp(-t_rel / 0.0050)
        env_pk = float(np.max(env_hh[step_m]))
        for v_s in v_steps:
            vc = np.full_like(t, -90.0)
            vc[step_m] = v_s
            leak_kv = np.where(step_m, 0.45 * (v_s + 80.0), 0.0)
            g_na = 35.0 / (1.0 + np.exp((-26.0 - v_s) / 5.5))
            i_na = np.where(step_m, (g_na * (v_s - 65.0)) * (env_hh / env_pk), 0.0)
            ctrl_sweeps.append(i_na + leak_kv)
            ttx_sweeps.append(leak_kv)
            cmds.append(vc)

        isolated = [
            run_reference_subtraction_processor(
                tr, t, fs, _reference_trials=ttx_sweeps, _trial_index=idx, method="sweep_by_sweep"
            )
            for idx, tr in enumerate(ctrl_sweeps)
        ]
        act_hh = AnalysisRegistry.execute(
            "ion_activation",
            isolated,
            [t] * len(isolated),
            fs,
            _command_trials=cmds,
            _command_units="mV",
            measure_mode="inward_peak",
            response_start_s=0.025,
            response_end_s=0.110,
            artifact_blanking_ms=0.0,
            e_rev_mode="fixed_nernst",
            fixed_e_rev_mv=65.0,
            fit_step_kinetics=True,
            kinetic_model="hh_mph",
            hh_power=3,
        )
        assert pytest.approx(act_hh.metrics["g_max"], rel=1e-3) == 35.0
        assert pytest.approx(act_hh.metrics["v_half_mv"], abs=0.05) == -26.0
        assert pytest.approx(act_hh.metrics["slope_k_mv"], rel=1e-3) == 5.5
        assert pytest.approx(act_hh.metrics["peak_step_tau_act_ms"], rel=2e-2) == 0.8
        assert pytest.approx(act_hh.metrics["peak_step_tau_inact_ms"], rel=2e-2) == 5.0

        # 2. Double-Boltzmann Activation + Boltzmann-GHK Ca2+ Activation
        v_dbl = np.arange(-100.0, 55.0, 5.0)
        dbl_sweeps, dbl_cmds = [], []
        ghk_sweeps = []
        for v_s in v_dbl:
            vc = np.full_like(t, -100.0)
            vc[step_m] = v_s
            g_2 = 50.0 * (0.60 / (1.0 + np.exp((-42.0 - v_s) / 4.5)) + 0.40 / (1.0 + np.exp((-8.0 - v_s) / 8.0)))
            dbl_sweeps.append(np.where(step_m, g_2 * (v_s - 60.0), 0.0))
            p_open = 1.0 / (1.0 + np.exp((-12.0 - v_s) / 6.0))
            drv = float(ghk_driving_term(np.array([v_s]), z_ion=2, c_in_mm=0.0001, c_out_mm=2.0)[0])
            ghk_sweeps.append(np.where(step_m, 250.0 * p_open * drv, 0.0))
            dbl_cmds.append(vc)

        res_dbl = AnalysisRegistry.execute(
            "ion_activation",
            dbl_sweeps,
            [t] * len(dbl_sweeps),
            fs,
            _command_trials=dbl_cmds,
            _command_units="mV",
            measure_mode="steady_state_mean",
            response_start_s=0.025,
            response_end_s=0.110,
            e_rev_mode="fixed_nernst",
            fixed_e_rev_mv=60.0,
            fit_model="double_boltzmann",
        )
        assert pytest.approx(res_dbl.metrics["g_max"], rel=1e-2) == 50.0
        assert res_dbl.metrics["boltzmann_r2"] > 0.999

        res_ghk = AnalysisRegistry.execute(
            "ion_activation",
            ghk_sweeps,
            [t] * len(ghk_sweeps),
            fs,
            _command_trials=dbl_cmds,
            _command_units="mV",
            measure_mode="inward_peak",
            response_start_s=0.025,
            response_end_s=0.110,
            artifact_blanking_ms=0.0,
            fit_model="boltzmann_ghk",
            ghk_valence=2,
            ghk_c_in_mm=0.0001,
            ghk_c_out_mm=2.0,
        )
        assert pytest.approx(res_ghk.metrics["v_half_mv"], abs=0.2) == -12.0
        assert pytest.approx(res_ghk.metrics["slope_k_mv"], rel=2e-2) == 6.0

    def test_ion_channels_kinetics_and_unitary_submodes_golden_values(self):
        """Golden master reference values for Tail, Recovery, Use-Dependence, Hill, NSFA, and Single-Channel."""
        from synaptipy.core.analysis.registry import AnalysisRegistry

        fs = 20_000.0
        t = np.arange(0.0, 0.14, 1.0 / fs)
        step_m = (t >= 0.025) & (t < 0.115)

        # 3. Variable-Tail Deactivation, Command-Tracked Two-Pulse Recovery, and Use-Dependence
        t_kin = np.arange(0.0, 0.28, 1.0 / fs)
        v_tails = np.array([-120.0, -110.0, -100.0, -90.0, -80.0, -70.0])
        tau_tails_ms = np.array([4.0, 6.0, 9.0, 14.0, 20.0, 28.0])
        vt_sweeps, vt_cmds = [], []
        m_act = (t_kin >= 0.025) & (t_kin < 0.085)
        m_tl = (t_kin >= 0.085) & (t_kin < 0.220)
        for vt, tau_m in zip(v_tails, tau_tails_ms):
            vc = np.full_like(t_kin, -90.0)
            vc[m_act], vc[m_tl] = 20.0, vt
            im = np.zeros_like(t_kin)
            im[m_act] = 600.0
            im[m_tl] = -400.0 * np.exp(-(t_kin[m_tl] - 0.085) / (tau_m * 1e-3))
            vt_sweeps.append(im)
            vt_cmds.append(vc)
        res_vt = AnalysisRegistry.execute(
            "ion_dynamic_kinetics",
            vt_sweeps,
            [t_kin] * len(vt_sweeps),
            fs,
            _command_trials=vt_cmds,
            _command_units="mV",
            protocol_mode="tail_currents",
            tail_mode="variable_tail_deact",
            response_start_s=0.025,
            response_end_s=0.085,
            tail_start_s=0.085,
            tail_end_s=0.215,
            artifact_blanking_ms=0.0,
        )
        assert pytest.approx(res_vt.metrics["mean_tau_deact_ms"], rel=2e-2) == float(np.mean(tau_tails_ms))

        dt_list = np.array([3.0, 7.0, 12.0, 20.0, 35.0, 55.0, 85.0])
        rec_sweeps, rec_cmds = [], []
        for dt_ms in dt_list:
            vc = np.full_like(t_kin, -100.0)
            p1_m = (t_kin >= 0.025) & (t_kin < 0.075)
            p2_on = 0.075 + dt_ms * 1e-3
            p2_m = (t_kin >= p2_on) & (t_kin < p2_on + 0.025)
            vc[p1_m], vc[p2_m] = -10.0, -10.0
            im = np.zeros_like(t_kin)
            im[p1_m] = -1000.0
            im[p2_m] = -1000.0 * (1.0 - np.exp(-dt_ms / 18.0))
            rec_sweeps.append(im)
            rec_cmds.append(vc)
        res_rec = AnalysisRegistry.execute(
            "ion_dynamic_kinetics",
            rec_sweeps,
            [t_kin] * len(rec_sweeps),
            fs,
            _command_trials=rec_cmds,
            _command_units="mV",
            protocol_mode="recovery_inactivation",
            auto_track_pulses=True,
            artifact_blanking_ms=0.1,
        )
        assert res_rec.metrics["pulse_tracking_source"] == "command_epochs"
        assert pytest.approx(res_rec.metrics["tau_recovery_fast_ms"], rel=2e-2) == 18.0

        use_sweeps = []
        for n_i in range(1, 11):
            ratio_n = 0.40 + 0.60 * np.exp(-(n_i - 1.0) / 3.0)
            im = np.zeros_like(t)
            im[step_m] = -1000.0 * ratio_n
            use_sweeps.append(im)
        res_use = AnalysisRegistry.execute(
            "ion_dynamic_kinetics",
            use_sweeps,
            [t] * len(use_sweeps),
            fs,
            protocol_mode="use_dependence",
            train_layout="one_pulse_per_sweep",
            response_start_s=0.025,
            response_end_s=0.075,
        )
        assert pytest.approx(res_use.metrics["tau_train_pulses"], rel=2e-2) == 3.0
        assert pytest.approx(res_use.metrics["use_dependent_block_pct"], abs=0.5) == 100.0 * (
            1.0 - (0.40 + 0.60 * np.exp(-9.0 / 3.0))
        )

        # 4. Hill IC50, Non-Stationary Fluctuation Analysis, and Single-Channel Idealization
        concs = [0.0, 0.3, 1.0, 3.0, 10.0]
        hill_sweeps = []
        for c_um in concs:
            frac = 1.0 / (1.0 + (c_um / 1.5) ** 1.2)
            for _ in range(3):
                im = np.zeros_like(t)
                im[step_m] = -800.0 * frac
                hill_sweeps.append(im)
        res_hill = AnalysisRegistry.execute(
            "ion_unitary_pharmacology",
            hill_sweeps,
            [t] * len(hill_sweeps),
            fs,
            sub_mode="wash_in_diary_hill",
            response_start_s=0.025,
            response_end_s=0.100,
            dose_epochs="0:1-3, 0.3:4-6, 1:7-9, 3:10-12, 10:13-15",
        )
        assert pytest.approx(res_hill.metrics["ic50_um"], rel=3e-2) == 1.5
        assert pytest.approx(res_hill.metrics["hill_slope"], rel=3e-2) == 1.2

        rng = np.random.default_rng(2026)
        po_t = np.where(step_m, 0.85 * np.exp(-(t - 0.025) / 0.025), 0.0)
        nsfa_sweeps = [
            -1.5 * rng.binomial(60, po_t).astype(float) + rng.normal(0.0, 0.4, size=t.size) for _ in range(40)
        ]
        res_nsfa = AnalysisRegistry.execute(
            "ion_unitary_pharmacology",
            nsfa_sweeps,
            [t] * len(nsfa_sweeps),
            fs,
            sub_mode="nonstationary_noise",
            response_start_s=0.025,
            response_end_s=0.115,
            artifact_blanking_ms=0.0,
            patch_voltage_mv=-20.0,
            fixed_e_rev_mv=60.0,
        )
        assert pytest.approx(res_nsfa.metrics["unitary_current_pa"], rel=0.15) == -1.5
        assert pytest.approx(res_nsfa.metrics["channel_count_n"], rel=0.20) == 60.0

        t_sc = np.arange(0.0, 1.0, 1.0 / fs)
        sc_state = np.zeros(t_sc.size, dtype=int)
        st = 0
        for i_s in range(int(0.025 * fs), t_sc.size):
            if st == 0 and rng.random() < (1.0 / (0.010 * fs)):
                st = 1
            elif st == 1 and rng.random() < (1.0 / (0.005 * fs)):
                st = 0
            sc_state[i_s] = st
        sc_trace = -2.5 * sc_state + rng.normal(0.0, 0.18, size=t_sc.size)
        res_sc = AnalysisRegistry.execute(
            "ion_unitary_pharmacology",
            [sc_trace],
            [t_sc],
            fs,
            sub_mode="single_channel_patch",
            response_start_s=0.025,
            response_end_s=0.98,
            patch_voltage_mv=-80.0,
            fixed_e_rev_mv=0.0,
        )
        assert pytest.approx(res_sc.metrics["unitary_current_pa"], rel=0.05) == -2.5
        assert pytest.approx(res_sc.metrics["unitary_conductance_ps"], rel=0.05) == 31.25
        assert 0.2 < res_sc.metrics["npo"] < 0.5
        assert res_sc.metrics["opening_frequency_hz"] > 10.0
        assert np.isfinite(res_sc.metrics["tau_open_ms"])
