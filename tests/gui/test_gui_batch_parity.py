# tests/gui/test_gui_batch_parity.py
# -*- coding: utf-8 -*-
"""End-to-end numerical parity tests between MetadataDrivenAnalysisTab (GUI) and BatchAnalysisEngine.

Verifies that every built-in registered analysis function, preprocessing chain,
unit-aware LJP / Rin calculation, and custom ``expects_list=True`` plugin
produces identical scalar metrics when driven from GUI widget dictionaries
versus headless ``BatchAnalysisEngine.run_batch``.
"""

from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Tuple
from unittest.mock import MagicMock

import numpy as np
import pytest

import synaptipy.core.analysis  # noqa: F401
from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline

FS = 20_000.0
REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "examples" / "data"


@lru_cache(maxsize=1)
def _base_spiking_step_trials() -> Tuple[np.ndarray, ...]:
    """Synthesize base mV trial arrays once and clone per test."""
    dur = 1.0
    n = int(FS * dur)
    t = np.arange(n, dtype=float) / FS
    trials = []

    # Trial 0: hyperpolarizing step with exponential decay + sag (-65 -> -78 -> -74 mV)
    v0 = np.full(n, -65.0)
    mask_step = (t >= 0.1) & (t < 0.6)
    ts = t[mask_step] - 0.1
    v0[mask_step] = -65.0 - 13.0 * (1.0 - np.exp(-ts / 0.018)) + 4.0 * (1.0 - np.exp(-ts / 0.095))
    mask_post = t >= 0.6
    tp = t[mask_post] - 0.6
    v0[mask_post] = -65.0 - 9.0 * np.exp(-tp / 0.020)
    trials.append(v0)

    # Trials 1..4: increasing suprathreshold burst trains + downward synaptic events
    spike_counts = (2, 4, 6, 8)
    for k, n_spk in enumerate(spike_counts):
        v = np.full(n, -65.0 + 0.2 * k)
        v[mask_step] = -52.0
        # Inject crisp action potentials with high dV/dt upstrokes and fast AHP
        onsets = np.linspace(0.14, 0.14 + 0.012 * max(n_spk - 1, 1), n_spk)
        for t0 in onsets:
            s0 = int(t0 * FS)
            e = t[s0:] - t0
            ap = 90.0 * np.exp(-((e - 0.0007) ** 2) / (2.0 * 0.00028**2)) - 14.0 * np.exp(-e / 0.006) * (
                1.0 - np.exp(-e / 0.001)
            )
            v[s0:] += ap
        # Inject positive & negative synaptic transients later in the sweep (0.65..0.95 s)
        for ev_t in (0.68, 0.76, 0.84, 0.91):
            idx = int(ev_t * FS)
            el = t[idx:] - ev_t
            v[idx:] -= 6.5 * (np.exp(-el / 0.012) - np.exp(-el / 0.0015))
        trials.append(v)
    return tuple(trials)


def _make_spiking_step_recording(units: str = "mV", scale: float = 1.0) -> Recording:
    """Create a 5-trial current-clamp step recording with passive hyperpolarization and active spikes."""
    trials = [arr * scale for arr in _base_spiking_step_trials()]
    rec = Recording(Path("synth_step.abf"))
    rec.sampling_rate = FS
    rec.duration = 1.0
    rec.channels = {"0": Channel("0", "Vm", units, FS, trials)}
    return rec


@lru_cache(maxsize=1)
def _base_vc_capacitance_trace() -> np.ndarray:
    dur = 0.5
    n = int(FS * dur)
    t = np.arange(n, dtype=float) / FS
    i_pa = np.full(n, -20.0)
    mask = (t >= 0.1) & (t < 0.35)
    ts = t[mask] - 0.1
    i_pa[mask] = -20.0 - 380.0 * np.exp(-ts / 0.0018) - 85.0
    return i_pa


def _make_vc_capacitance_recording() -> Recording:
    """Create a voltage-clamp current trace (pA) with fast capacitive transient and steady-state leak."""
    rec = Recording(Path("synth_vc.abf"))
    rec.sampling_rate = FS
    rec.duration = 0.5
    rec.channels = {"0": Channel("0", "Im", "pA", FS, [_base_vc_capacitance_trace().copy()])}
    return rec


@lru_cache(maxsize=1)
def _base_ion_channel_vc_trials() -> Tuple[Tuple[np.ndarray, ...], Tuple[np.ndarray, ...]]:
    """Synthesize an 8-sweep voltage-clamp protocol supporting activation, inactivation, tails, ramp, and diary."""
    dur = 0.40
    n = int(FS * dur)
    t = np.arange(n, dtype=float) / FS
    im_trials = []
    vcmd_trials = []
    v_steps = np.linspace(-90.0, 20.0, 8)
    for k, v_s in enumerate(v_steps):
        vc = np.full(n, -80.0)
        step_m = (t >= 0.025) & (t < 0.125)
        tail_m = (t >= 0.125) & (t < 0.22)
        test_m = (t >= 0.222) & (t < 0.27)
        ramp_m = (t >= 0.28) & (t < 0.38)
        vc[step_m] = v_s
        vc[tail_m] = -80.0
        vc[test_m] = -10.0
        vc[ramp_m] = np.linspace(-100.0, 40.0, int(np.sum(ramp_m)))

        g_act = 35.0 / (1.0 + np.exp((-28.0 - v_s) / 6.5))
        h_av = 0.08 + 0.92 / (1.0 + np.exp((v_s - (-55.0)) / 5.5))
        im = np.full(n, -8.0, dtype=float)
        im[step_m] += g_act * (v_s - 60.0) * np.exp(-(t[step_m] - 0.025) / 0.025)
        im[tail_m] += -450.0 * (g_act / 35.0) * np.exp(-(t[tail_m] - 0.125) / 0.014)
        im[test_m] += -950.0 * h_av
        v_r = vc[ramp_m]
        g_r = 25.0 / (1.0 + np.exp((-25.0 - v_r) / 7.0))
        im[ramp_m] += g_r * (v_r - 55.0)
        # Small deterministic sweep variation so diary & noise modes produce finite scalars
        im += 0.35 * np.sin(2.0 * np.pi * (40.0 + 3.0 * k) * t)
        im_trials.append(im)
        vcmd_trials.append(vc)
    return tuple(im_trials), tuple(vcmd_trials)


def _make_ion_channel_vc_recording() -> Recording:
    """Create an 8-sweep voltage-clamp recording with embedded mV DAC command waveforms and t_starts."""
    im_t, vc_t = _base_ion_channel_vc_trials()
    rec = Recording(Path("cell01_ctrl.abf"))
    rec.sampling_rate = FS
    rec.duration = 0.40
    ch = Channel("0", "Im", "pA", FS, [arr.copy() for arr in im_t])
    ch.current_data_trials = [arr.copy() for arr in vc_t]
    ch.current_units = "mV"
    ch.t_starts = [float(i * 5.0) for i in range(len(im_t))]
    rec.channels = {"0": ch}
    return rec


@lru_cache(maxsize=1)
def _base_evoked_ttl_traces() -> Tuple[np.ndarray, np.ndarray]:
    dur = 1.2
    n = int(FS * dur)
    t = np.arange(n, dtype=float) / FS
    vm = np.full(n, -65.0)
    ttl = np.zeros(n, dtype=float)
    pulses = (0.20, 0.25, 0.30, 0.35, 0.40)
    amps = (9.0, 12.5, 10.5, 9.2, 8.4)
    for onset, amp in zip(pulses, amps):
        s_ttl = int(onset * FS)
        ttl[s_ttl : int((onset + 0.002) * FS)] = 5.0
        s_resp = int((onset + 0.0035) * FS)
        el = t[s_resp:] - (onset + 0.0035)
        vm[s_resp:] += amp * (np.exp(-el / 0.018) - np.exp(-el / 0.0018))
    return vm, ttl


def _make_evoked_ttl_recording() -> Recording:
    """Create a sweep with TTL pulse train on channel 1 and evoked post-synaptic responses on channel 0."""
    vm, ttl = _base_evoked_ttl_traces()
    rec = Recording(Path("synth_evoked.abf"))
    rec.sampling_rate = FS
    rec.duration = 1.2
    rec.channels = {
        "0": Channel("0", "Vm", "mV", FS, [vm.copy()]),
        "1": Channel("1", "TTL", "V", FS, [ttl.copy()]),
    }
    return rec


def _extract_comparable_scalars(gui_res: Dict[str, Any], batch_row: Dict[str, Any]) -> Dict[str, Tuple[float, float]]:
    """Collect shared numeric scalar metrics emitted by both GUI AnalysisResult and Batch export_row."""
    metrics = gui_res.get("metrics", gui_res)
    pairs: Dict[str, Tuple[float, float]] = {}
    for key, g_val in metrics.items():
        if str(key).startswith("_") or key not in batch_row:
            continue
        b_val = batch_row[key]
        if isinstance(g_val, (bool, np.bool_)) or isinstance(b_val, (bool, np.bool_)):
            assert bool(g_val) == bool(b_val), f"Boolean mismatch for '{key}': GUI={g_val} vs Batch={b_val}"
            continue
        if isinstance(g_val, (int, float, np.integer, np.floating)) and isinstance(
            b_val, (int, float, np.integer, np.floating)
        ):
            gf, bf = float(g_val), float(b_val)
            if np.isnan(gf) and np.isnan(bf):
                continue
            pairs[key] = (gf, bf)
    return pairs


def _select_combobox_data(combobox, target_data: Any) -> bool:
    """Select the item matching *target_data* if not already active; return True when changed."""
    if combobox is None:
        return False
    for idx in range(combobox.count()):
        if combobox.itemData(idx) == target_data:
            if combobox.currentIndex() != idx:
                combobox.setCurrentIndex(idx)
                return True
            return False
    return False


def _run_gui_and_batch(
    qtbot,
    analysis_name: str,
    recording: Recording,
    trial_index: int = 0,
    param_overrides: Dict[str, Any] = None,
    secondary_channel_id: str = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Execute *analysis_name* through MetadataDrivenAnalysisTab and BatchAnalysisEngine with identical params."""
    tab = MetadataDrivenAnalysisTab(analysis_name, neo_adapter=MagicMock())
    qtbot.addWidget(tab)

    tab._analysis_items = [{"path": recording.source_file, "target_type": "Current Trial", "trial_index": trial_index}]
    tab._selected_item_index = 0
    tab._on_item_load_success(recording)
    switched = _select_combobox_data(tab.data_source_combobox, trial_index)
    if not switched and not tab._current_plot_data:
        tab._plot_selected_data()

    if secondary_channel_id is not None:
        _select_combobox_data(tab._secondary_channel_combobox, secondary_channel_id)

    params = dict(tab._gather_analysis_parameters())
    if param_overrides:
        params.update(param_overrides)

    gui_res = tab._execute_core_analysis(dict(params), tab._current_plot_data)
    assert gui_res is not None, f"GUI execution returned None for {analysis_name}"

    meta = AnalysisRegistry.get_metadata(analysis_name)
    batch_cfg = meta.get("batch_config") if isinstance(meta.get("batch_config"), dict) else {}
    is_multi = bool(
        meta.get("requires_multi_trial", False)
        or meta.get("expects_list", False)
        or batch_cfg.get("expects_list", False)
    )
    batch_params = dict(params)
    if is_multi:
        scope = "channel_set"
    else:
        scope = "selected_trials"
        batch_params["trial_indices"] = str(trial_index)

    task: Dict[str, Any] = {"analysis": analysis_name, "scope": scope, "params": batch_params}
    if secondary_channel_id is not None:
        task["secondary_channel"] = secondary_channel_id

    engine = BatchAnalysisEngine(max_workers=1)
    df = engine.run_batch([recording], [task], channel_filter=["0"])
    assert not df.empty, f"Batch execution returned empty DataFrame for {analysis_name}"
    batch_row = df.iloc[0].to_dict()
    return gui_res, batch_row


ALL_BUILTIN_ANALYSIS_CASES = [
    ("rmp_analysis", "step", 0, {"baseline_start": 0.0, "baseline_end": 0.09}, None),
    (
        "rin_analysis",
        "step",
        0,
        {
            "current_amplitude": -50.0,
            "auto_detect_pulse": False,
            "baseline_start": 0.0,
            "baseline_end": 0.09,
            "response_start": 0.45,
            "response_end": 0.58,
        },
        None,
    ),
    (
        "tau_analysis",
        "step",
        0,
        {"stim_start_time": 0.1, "stim_end_time": 0.6, "fit_duration": 0.06, "min_r_squared": 0.5},
        None,
    ),
    (
        "sag_ratio_analysis",
        "step",
        0,
        {
            "baseline_start": 0.0,
            "baseline_end": 0.09,
            "peak_window_start": 0.10,
            "peak_window_end": 0.25,
            "ss_window_start": 0.45,
            "ss_window_end": 0.59,
        },
        None,
    ),
    (
        "capacitance_analysis",
        "vc",
        0,
        {
            "mode": "Voltage-Clamp",
            "voltage_step_mv": -10.0,
            "baseline_start_s": 0.01,
            "baseline_end_s": 0.09,
            "response_start_s": 0.10,
            "response_end_s": 0.22,
        },
        None,
    ),
    ("spike_detection", "step", 3, {"threshold": -20.0, "dvdt_threshold": 20.0}, None),
    ("phase_plane_analysis", "step", 3, {"spike_threshold": -20.0, "dvdt_threshold": 20.0}, None),
    ("train_dynamics", "step", 3, {"spike_threshold": -20.0}, None),
    (
        "burst_analysis",
        "step",
        3,
        {"threshold": -20.0, "max_isi_start": 0.03, "max_isi_end": 0.04, "min_spikes": 3},
        None,
    ),
    ("excitability_analysis", "step", 0, {"threshold": -20.0, "start_current": -50.0, "step_current": 50.0}, None),
    (
        "iv_curve_analysis",
        "step",
        0,
        {
            "start_current": -50.0,
            "step_current": 50.0,
            "baseline_start": 0.0,
            "baseline_end": 0.09,
            "response_start": 0.45,
            "response_end": 0.58,
        },
        None,
    ),
    ("event_detection_threshold", "step", 1, {"threshold": 3.0, "direction": "negative"}, None),
    ("event_detection_deconvolution", "step", 1, {"threshold_sd": 3.5, "direction": "negative"}, None),
    (
        "optogenetic_sync",
        "evoked",
        0,
        {
            "ttl_threshold": 2.5,
            "event_detection_type": "Threshold (dV/dt / Amp)",
            "event_threshold": 3.0,
            "event_direction": "positive",
        },
        "1",
    ),
    (
        "paired_pulse_ratio",
        "evoked",
        0,
        {"use_ttl": True, "ttl_threshold": 2.5, "n_pulses": 2, "polarity": "Positive"},
        "1",
    ),
    (
        "stimulus_train_stp",
        "evoked",
        0,
        {"use_ttl": True, "ttl_threshold": 2.5, "n_pulses": 5, "polarity": "Positive"},
        "1",
    ),
    (
        "ion_activation",
        "ion_vc",
        0,
        {"response_start_s": 0.025, "response_end_s": 0.12, "e_rev_mode": "fixed_nernst", "fixed_e_rev_mv": 60.0},
        None,
    ),
    (
        "ion_inactivation",
        "ion_vc",
        0,
        {"prepulse_start_s": 0.025, "prepulse_end_s": 0.12, "test_start_s": 0.222, "test_end_s": 0.268},
        None,
    ),
    (
        "ion_dynamic_kinetics",
        "ion_vc",
        0,
        {
            "protocol_mode": "tail_currents",
            "response_start_s": 0.025,
            "response_end_s": 0.125,
            "tail_start_s": 0.125,
            "tail_end_s": 0.21,
        },
        None,
    ),
    (
        "ion_voltage_ramp",
        "ion_vc",
        0,
        {"ramp_start_s": 0.282, "ramp_end_s": 0.378, "e_rev_mode": "fixed_nernst", "fixed_e_rev_mv": 55.0},
        None,
    ),
    (
        "ion_unitary_pharmacology",
        "ion_vc",
        0,
        {"sub_mode": "wash_in_diary_hill", "response_start_s": 0.025, "response_end_s": 0.12},
        None,
    ),
]


def test_all_registered_builtin_analyses_are_covered_in_parity_list():
    """Guard ensuring every non-aggregator core built-in analysis is included in ALL_BUILTIN_ANALYSIS_CASES."""
    registered = {
        name
        for name in AnalysisRegistry.list_registered()
        if AnalysisRegistry.get_metadata(name).get("type") == "analysis"
        and getattr(AnalysisRegistry.get_function(name), "__module__", "").startswith("synaptipy.core.analysis")
        and not (
            AnalysisRegistry.get_metadata(name).get("method_selector")
            and not AnalysisRegistry.get_metadata(name).get("ui_params")
        )
    }
    covered = {case[0] for case in ALL_BUILTIN_ANALYSIS_CASES}
    assert covered == registered


@pytest.mark.parametrize("analysis_name,rec_kind,trial_idx,overrides,sec_ch", ALL_BUILTIN_ANALYSIS_CASES)
def test_builtin_analysis_gui_vs_batch_scalar_parity(qtbot, analysis_name, rec_kind, trial_idx, overrides, sec_ch):
    """Every built-in analysis module emits identical scalar metrics across GUI and BatchAnalysisEngine."""
    if rec_kind == "step":
        rec = _make_spiking_step_recording()
    elif rec_kind == "vc":
        rec = _make_vc_capacitance_recording()
    elif rec_kind == "ion_vc":
        rec = _make_ion_channel_vc_recording()
    else:
        rec = _make_evoked_ttl_recording()

    gui_res, batch_row = _run_gui_and_batch(
        qtbot,
        analysis_name,
        rec,
        trial_index=trial_idx,
        param_overrides=overrides,
        secondary_channel_id=sec_ch,
    )
    pairs = _extract_comparable_scalars(gui_res, batch_row)
    assert pairs, f"No shared finite scalar metrics found for '{analysis_name}' (GUI={gui_res}, Batch={batch_row})"
    for metric_key, (g_val, b_val) in pairs.items():
        np.testing.assert_allclose(
            g_val,
            b_val,
            rtol=1e-12,
            atol=1e-12,
            err_msg=f"GUI vs Batch mismatch in '{analysis_name}' metric '{metric_key}'",
        )


def test_custom_expects_list_plugin_parity_without_requires_multi_trial(qtbot):
    """A custom plugin declaring only expects_list=True receives trial lists in both GUI and Batch."""
    plugin_name = "_test_custom_expects_list_parity"

    @AnalysisRegistry.register(
        plugin_name,
        label="Custom Multi-Sweep RMS",
        expects_list=True,
        ui_params=[
            {"name": "scale_factor", "label": "Scale:", "type": "float", "default": 2.0, "min": 0.1, "max": 10.0}
        ],
    )
    def _custom_multi_sweep_rms(data, time, sampling_rate, scale_factor=2.0, **kwargs):
        assert isinstance(data, list), f"Expected list of sweep arrays, got {type(data)}"
        per_sweep_rms = [float(np.sqrt(np.mean(np.square(arr)))) for arr in data]
        return {
            "sweep_count": len(data),
            "scaled_mean_rms": float(np.mean(per_sweep_rms)) * float(scale_factor),
            "seen_units": str(kwargs.get("channel_units", "")),
        }

    try:
        rec = _make_spiking_step_recording(units="mV")
        gui_res, batch_row = _run_gui_and_batch(qtbot, plugin_name, rec, param_overrides={"scale_factor": 3.5})
        assert gui_res["metrics"]["sweep_count"] == 5
        assert batch_row["sweep_count"] == 5
        assert gui_res["metrics"]["seen_units"] == "mV"
        assert batch_row["seen_units"] == "mV"
        np.testing.assert_allclose(gui_res["metrics"]["scaled_mean_rms"], batch_row["scaled_mean_rms"], rtol=1e-12)
    finally:
        AnalysisRegistry._registry.pop(plugin_name, None)
        AnalysisRegistry._metadata.pop(plugin_name, None)
        AnalysisRegistry._original_metadata.pop(plugin_name, None)


def test_channel_units_and_ljp_parity_across_microvolt_and_current_channels(qtbot):
    """Unit-aware LJP scaling (uV) and current-channel LJP/Rin guards behave identically in GUI and Batch."""
    # 1. Microvolt voltage trace with 10 mV LJP (= 10,000 uV shift)
    rec_uv = _make_spiking_step_recording(units="uV", scale=1000.0)
    gui_rmp, batch_rmp = _run_gui_and_batch(
        qtbot,
        "rmp_analysis",
        rec_uv,
        param_overrides={"baseline_start": 0.0, "baseline_end": 0.09, "ljp_correction_mv": 10.0},
    )
    pairs_rmp = _extract_comparable_scalars(gui_rmp, batch_rmp)
    assert pairs_rmp
    for k, (gv, bv) in pairs_rmp.items():
        np.testing.assert_allclose(gv, bv, rtol=1e-12, atol=1e-12, err_msg=f"uV LJP mismatch on {k}")
    # Uncorrected baseline is -65,000 uV; subtracting +10 mV (= 10,000 uV) yields ~ -75,000 uV
    rmp_key = next(k for k in pairs_rmp if "rmp" in k.lower())
    assert pairs_rmp[rmp_key][0] < -74000.0

    # 2. Voltage-clamp current channel (pA) in Rin analysis when both current_amplitude and voltage_step are non-zero
    rec_vc = _make_vc_capacitance_recording()
    gui_rin, batch_rin = _run_gui_and_batch(
        qtbot,
        "rin_analysis",
        rec_vc,
        param_overrides={
            "current_amplitude": -50.0,
            "voltage_step": -10.0,
            "auto_detect_pulse": False,
            "baseline_start": 0.01,
            "baseline_end": 0.08,
            "response_start": 0.20,
            "response_end": 0.33,
        },
    )
    pairs_rin = _extract_comparable_scalars(gui_rin, batch_rin)
    assert "rin_mohm" in pairs_rin
    np.testing.assert_allclose(pairs_rin["rin_mohm"][0], pairs_rin["rin_mohm"][1], rtol=1e-12, atol=1e-12)


@pytest.mark.skipif(not (DATA_DIR / "step_current_spiking.abf").exists(), reason="Example ABF file not available")
def test_real_abf_preprocessing_plus_spike_detection_gui_vs_batch_parity(qtbot):
    """Real cortical ABF recording (Trial 18) with lowpass preprocessing matches between GUI and Batch."""
    from synaptipy.infrastructure.file_readers import NeoAdapter

    abf_path = DATA_DIR / "step_current_spiking.abf"
    rec = NeoAdapter().read_recording(abf_path)
    trial_idx = 17  # 1-based Trial 18

    tab = MetadataDrivenAnalysisTab("spike_detection", neo_adapter=MagicMock())
    qtbot.addWidget(tab)
    tab._analysis_items = [{"path": abf_path, "target_type": "Current Trial", "trial_index": trial_idx}]
    tab._selected_item_index = 0
    tab._on_item_load_success(rec)
    for idx in range(tab.data_source_combobox.count()):
        if tab.data_source_combobox.itemData(idx) == trial_idx:
            tab.data_source_combobox.setCurrentIndex(idx)
            break

    # Apply identical 5 kHz Bessel lowpass preprocessing step to plot trace and BatchAnalysisEngine
    lp_settings = {"filter_type": "bessel", "cutoff": 5000.0, "order": 4}
    pipe = SignalProcessingPipeline()
    pipe.add_step({"type": "filter", "method": "lowpass", **lp_settings})

    ch0 = next(iter(rec.channels.values()))
    t_raw = ch0.get_relative_time_vector(trial_idx)
    v_raw = ch0.get_data(trial_idx)
    v_filt = pipe.process(v_raw, ch0.sampling_rate, time_vector=t_raw)

    plot_pkg = {"data": v_filt, "time": t_raw, "sampling_rate": ch0.sampling_rate, "units": ch0.units}
    params = dict(tab._gather_analysis_parameters())
    gui_res = tab._execute_core_analysis(dict(params), plot_pkg)

    batch_pipeline = [
        {"analysis": "lowpass_filter", "scope": "selected_trials", "params": {**lp_settings, "trial_indices": "17"}},
        {"analysis": "spike_detection", "scope": "selected_trials", "params": {**params, "trial_indices": "17"}},
    ]
    df = BatchAnalysisEngine(max_workers=1).run_batch([abf_path], batch_pipeline)
    assert len(df) == 1
    pairs = _extract_comparable_scalars(gui_res, df.iloc[0].to_dict())
    assert pairs
    for k, (gv, bv) in pairs.items():
        np.testing.assert_allclose(gv, bv, rtol=1e-12, atol=1e-12, err_msg=f"Filtered ABF mismatch on {k}")


def test_gui_preferences_and_batch_dialog_share_sweep_parallel_settings(qtbot):
    """GUI PreferencesDialog, SessionManager, and BatchAnalysisDialog must forward sweep/seed settings."""
    from synaptipy.application.gui.batch_dialog import BatchAnalysisDialog
    from synaptipy.application.gui.preferences_dialog import PreferencesDialog
    from synaptipy.application.session_manager import SessionManager

    sm = SessionManager()
    orig_perf = sm.performance_settings
    try:
        pref_dlg = PreferencesDialog()
        qtbot.addWidget(pref_dlg)
        pref_dlg.cpu_cores_spinbox.setValue(min(2, pref_dlg._cpu_count))
        pref_dlg.parallelize_sweeps_checkbox.setChecked(True)
        pref_dlg.random_seed_spinbox.setValue(2026)

        emitted = []
        pref_dlg.sigPerformanceChanged.connect(emitted.append)
        pref_dlg._apply_settings()
        assert emitted, "PreferencesDialog must emit sigPerformanceChanged when sweep/seed controls change"
        sm.performance_settings = emitted[-1]

        batch_dlg = BatchAnalysisDialog(files=[])
        qtbot.addWidget(batch_dlg)
        assert batch_dlg.engine.parallelize_sweeps is True
        assert batch_dlg.engine.random_seed == 2026
        pref_dlg._reset_to_defaults()
        pref_dlg._apply_settings()
    finally:
        sm.performance_settings = orig_perf


def test_global_blocker_subtraction_and_cached_window_current_gui_batch_parity(qtbot, tmp_path):
    """Global Reference / Blocker subtraction and Activation->Inactivation Window Current match GUI vs Batch."""
    ctrl_rec = _make_ion_channel_vc_recording()
    ctrl_rec.source_file = tmp_path / "cellA_ctrl.abf"
    ctrl_rec.source_file.write_bytes(b"ABF2")

    blk_rec = _make_ion_channel_vc_recording()
    blk_rec.source_file = tmp_path / "cellA_ttx.abf"
    blk_rec.source_file.write_bytes(b"ABF2")
    for idx in range(len(blk_rec.channels["0"].data_trials)):
        # Blocker leaves only passive holding offset + 15% residual TTX-resistant component
        blk_rec.channels["0"].data_trials[idx] = -8.0 + 0.15 * (ctrl_rec.channels["0"].data_trials[idx] + 8.0)

    mock_adapter = MagicMock()
    mock_adapter.read_recording.side_effect = lambda p, **_kw: (
        ctrl_rec if Path(p).name == "cellA_ctrl.abf" else blk_rec
    )

    tab_act = MetadataDrivenAnalysisTab("ion_activation", neo_adapter=mock_adapter)
    qtbot.addWidget(tab_act)
    tab_act.apply_global_preprocessing(
        {"reference": {"type": "reference", "reference_file": str(blk_rec.source_file), "mode": "sweep_by_sweep"}}
    )
    tab_act._analysis_items = [{"path": ctrl_rec.source_file, "target_type": "Current Trial", "trial_index": 0}]
    tab_act._selected_item_index = 0
    tab_act._on_item_load_success(ctrl_rec)
    _select_combobox_data(tab_act.data_source_combobox, 0)
    if not tab_act._current_plot_data:
        tab_act._plot_selected_data()

    act_params = dict(tab_act._gather_analysis_parameters())
    act_params.update(
        {"response_start_s": 0.025, "response_end_s": 0.12, "e_rev_mode": "fixed_nernst", "fixed_e_rev_mv": 60.0}
    )
    gui_act = tab_act._execute_core_analysis(dict(act_params), tab_act._current_plot_data)
    assert tab_act._cached_ion_activation_fit is not None

    # Switch same tab's cached fit into ion_inactivation with Window Current enabled
    tab_inact = MetadataDrivenAnalysisTab("ion_inactivation", neo_adapter=mock_adapter)
    qtbot.addWidget(tab_inact)
    tab_inact._cached_ion_activation_fit = tab_act._cached_ion_activation_fit
    tab_inact.apply_global_preprocessing(
        {"reference": {"type": "reference", "reference_file": str(blk_rec.source_file), "mode": "sweep_by_sweep"}}
    )
    tab_inact._analysis_items = [{"path": ctrl_rec.source_file, "target_type": "Current Trial", "trial_index": 0}]
    tab_inact._selected_item_index = 0
    tab_inact._on_item_load_success(ctrl_rec)
    tab_inact._sync_cached_activation_to_inactivation_widgets()
    if not tab_inact._current_plot_data:
        tab_inact._plot_selected_data()

    inact_params = dict(tab_inact._gather_analysis_parameters())
    inact_params.update(
        {
            "prepulse_start_s": 0.025,
            "prepulse_end_s": 0.12,
            "test_start_s": 0.222,
            "test_end_s": 0.268,
            "show_window_current": True,
        }
    )
    gui_inact = tab_inact._execute_core_analysis(dict(inact_params), tab_inact._current_plot_data)

    # Run BatchAnalysisEngine over BOTH [ctrl, ttx] files -> ttx partner must be auto-excluded as standalone row!
    engine = BatchAnalysisEngine(neo_adapter=mock_adapter, max_workers=1)
    pipeline = [
        {
            "analysis": "reference_subtraction",
            "scope": "channel_set",
            "params": {"mode": "sweep_by_sweep", "control_token": "_ctrl", "reference_token": "_ttx"},
        },
        {"analysis": "ion_activation", "scope": "channel_set", "params": dict(act_params)},
        {
            "analysis": "ion_inactivation",
            "scope": "channel_set",
            "params": {k: v for k, v in inact_params.items() if k not in ("act_v_half_mv", "act_k_mv")},
        },
    ]
    df = engine.run_batch([ctrl_rec.source_file, blk_rec.source_file], pipeline, channel_filter=["0"])
    assert len(df) == 2, f"Expected 2 rows (ctrl activation + ctrl inactivation; ttx partner excluded), got {len(df)}"

    batch_act = df[df["analysis"] == "ion_activation"].iloc[0].to_dict()
    batch_inact = df[df["analysis"] == "ion_inactivation"].iloc[0].to_dict()

    for key, (gv, bv) in _extract_comparable_scalars(gui_act, batch_act).items():
        np.testing.assert_allclose(gv, bv, rtol=1e-12, atol=1e-12, err_msg=f"Blocker Activation mismatch on {key}")
    for key, (gv, bv) in _extract_comparable_scalars(gui_inact, batch_inact).items():
        np.testing.assert_allclose(gv, bv, rtol=1e-12, atol=1e-12, err_msg=f"Window Inactivation mismatch on {key}")
    assert np.isfinite(batch_inact["window_area_mv"]) and batch_inact["window_area_mv"] > 0.0


def test_protocol_map_draft_dialog_and_cursor_manager_widgets(tmp_path, qtbot):
    """GUI widget coverage for ProtocolMapDialog, PluginDraftDialog, and CursorToolManager."""
    from unittest.mock import patch

    import pyqtgraph as pg
    from PySide6 import QtWidgets

    from synaptipy.application.gui.dialogs.plugin_draft_dialog import PluginDraftDialog
    from synaptipy.application.gui.dialogs.protocol_map_dialog import ProtocolMapDialog
    from synaptipy.core.protocols import ProtocolAssignment, ProtocolSource
    from synaptipy.shared.cursor_manager import CursorToolManager

    # 1. CursorToolManager on PlotWidget and GraphicsLayoutWidget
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
    cm.set_delta_mode_enabled(False)
    cm.set_delta_mode_enabled(True)
    cm.handle_delta_click(0.1, 0.2, pw.getPlotItem())
    cm.handle_delta_click(0.4, 0.8, pw.getPlotItem())
    cm.add_cursor_box(0.5, 0.3, pw.getPlotItem())
    cm.undo()
    cm.clear_all_cursors()

    glw = pg.GraphicsLayoutWidget()
    qtbot.addWidget(glw)
    p1 = glw.addPlot(row=0, col=0)
    p1.plot(np.linspace(0.0, 1.0, 20), np.zeros(20))
    cm_glw = CursorToolManager(glw, glw.scene())
    assert len(cm_glw._get_all_plots()) >= 1

    # 2. PluginDraftDialog review and install workflows
    fake_review = {
        "draft_id": "d1",
        "name": "demo_plugin",
        "revision": "abcdef1234567890",
        "definition": {"name": "demo_plugin"},
        "source": "def f(): pass\n",
        "validation": {"passed": True, "checks": []},
    }
    with patch("synaptipy.application.gui.dialogs.plugin_draft_dialog.list_reviews", return_value=[fake_review]):
        dlg_draft = PluginDraftDialog(None, plugins_enabled=True)
        qtbot.addWidget(dlg_draft)
        assert dlg_draft.install_button.isEnabled()
        with (
            patch(
                "synaptipy.application.gui.dialogs.plugin_draft_dialog.install_review",
                side_effect=ValueError("already exists"),
            ),
            patch.object(QtWidgets.QMessageBox, "exec", return_value=0),
        ):
            dlg_draft._install()
        with patch(
            "synaptipy.application.gui.dialogs.plugin_draft_dialog.install_review",
            return_value=tmp_path / "demo_plugin.py",
        ):
            dlg_draft._install()
            assert dlg_draft.installed_path == tmp_path / "demo_plugin.py"

    # 3. ProtocolMapDialog voltage_step manual steps, detected evidence selection, validation, and row removal
    rec = _make_ion_channel_vc_recording()
    rec.protocol_map.add(
        ProtocolAssignment(
            protocol_family="recorded_evidence",
            trial_indices=(0, 1, 2),
            label="Detected VC command",
            source=ProtocolSource.RECORDED,
            parameters={"auto_detected": True},
            is_analysis_segment=False,
        )
    )
    dlg = ProtocolMapDialog(rec, current_trial=0)
    qtbot.addWidget(dlg)
    assert dlg.detected_evidence.count() >= 2
    dlg.detected_evidence.setCurrentIndex(dlg.detected_evidence.count() - 1)
    assert dlg.label.text() == "Detected VC command"
    dlg.detected_evidence.setCurrentIndex(0)
    with patch.object(QtWidgets.QMessageBox, "warning", return_value=QtWidgets.QMessageBox.StandardButton.Ok):
        dlg.trials.setText("4-2")
        dlg._add()
        dlg.trials.setText("99")
        dlg._add()
        dlg.trials.setText("1, , 2")
        dlg.start.setValue(0.1)
        dlg.end.setValue(0.0)
        dlg._add()
    dlg.start.setValue(0.0)
    dlg.end.setValue(0.0)
    dlg.family.setCurrentText("voltage_step")
    dlg.trials.setText("1-5")
    dlg.manual_steps.setChecked(True)
    dlg.verified.setChecked(True)
    dlg._add()
    added = [a for a in rec.protocol_map.assignments if a.protocol_family == "voltage_step"]
    assert len(added) == 1 and added[0].parameters.get("voltage_steps") == "manual"
    before_cnt = len(rec.protocol_map.assignments)
    dlg.table.clearSelection()
    dlg.table.setCurrentCell(-1, -1)
    dlg._remove()
    dlg.table.selectRow(0)
    dlg._remove()
    assert len(rec.protocol_map.assignments) == before_cnt - 1
