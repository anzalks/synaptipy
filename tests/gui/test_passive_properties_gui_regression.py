# -*- coding: utf-8 -*-
"""
GUI regression tests for passive membrane property tabs (MetadataDrivenAnalysisTab).

Verifies single-trial DAC forwarding, auto-detected spinbox/region synchronization,
Tau interactive fit-duration region, LJP raw-coordinate plot overlays, and
Restrict Analysis Window / Cross-File Average parity.
"""

from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
from synaptipy.application.headless.execution import execute_recording_analysis
from synaptipy.core.data_model import Channel, Recording
from synaptipy.infrastructure.file_readers import NeoAdapter

_DATA_DIR = Path(__file__).resolve().parents[2] / "examples" / "data"
_HAS_PASSIVE_ABF = (_DATA_DIR / "passive_step_current.abf").exists()


def _load_recording_into_tab(tab: MetadataDrivenAnalysisTab, rec: Recording, trial_index: int = 0) -> None:
    """Populate *tab* with *rec* and render *trial_index* synchronously without QThread I/O."""
    tab._analysis_items = [{"path": rec.source_file, "target_type": "Current Trial", "trial_index": trial_index}]
    tab._selected_item_index = 0
    tab._on_item_load_success(rec)
    if not tab._current_plot_data:
        tab._plot_selected_data()


def _build_volts_recording(ljp_applied: bool = False) -> Recording:
    """Create a synthetic current-clamp Recording stored in Volts ('V') with embedded DAC command."""
    fs = 10_000.0
    t = np.arange(0.0, 0.6, 1.0 / fs)
    v_mv = np.full_like(t, -65.0)
    on_m = (t >= 0.15) & (t < 0.45)
    v_mv[on_m] = -65.0 - 4.0 * (1.0 - np.exp(-(t[on_m] - 0.15) / 0.020))
    cmd_pa = np.zeros_like(t)
    cmd_pa[on_m] = -40.0

    ch = Channel(
        id="0",
        name="Vm_Volts",
        units="V",
        sampling_rate=fs,
        data_trials=[v_mv * 1e-3, (v_mv - 0.5) * 1e-3],
    )
    ch.current_data_trials = [cmd_pa, cmd_pa]
    ch.current_units = "pA"
    rec = Recording(source_file=Path("synthetic_volts.abf"))
    rec.sampling_rate = fs
    rec.duration = 0.6
    rec.channels = {"0": ch}
    if ljp_applied:
        rec.metadata["ljp_applied_mv"] = 10.0
    return rec


@pytest.mark.skipif(not _HAS_PASSIVE_ABF, reason="passive_step_current.abf not available")
def test_gui_passive_tabs_match_headless_and_sync_regions(qtbot):
    """GUI Rin, Tau, and Capacitance tabs forward single-trial DAC and sync interactive regions."""
    rec = NeoAdapter().read_recording(_DATA_DIR / "passive_step_current.abf")
    ch_id = next(iter(rec.channels.keys()))

    for analysis_key, metric_key in (
        ("rin_analysis", "rin_mohm"),
        ("tau_analysis", "tau_ms"),
        ("capacitance_analysis", "capacitance_pf"),
    ):
        tab = MetadataDrivenAnalysisTab(analysis_key, neo_adapter=MagicMock())
        qtbot.addWidget(tab)
        try:
            _load_recording_into_tab(tab, rec, trial_index=0)
            params = dict(tab._gather_analysis_parameters())
            gui_res = tab._execute_core_analysis(params, tab._current_plot_data)
            tab._display_analysis_results(gui_res)
            tab._plot_analysis_visualizations(gui_res)
            assert isinstance(gui_res, dict)
            gui_m = gui_res["metrics"]
            headless_m = execute_recording_analysis(rec, analysis_key, ch_id, scope="first_trial")["raw_metrics"]
            assert pytest.approx(gui_m[metric_key], rel=1e-5) == headless_m[metric_key]

            if analysis_key == "tau_analysis":
                assert "stim_start_time" in tab._interactive_regions
                r0, r1 = tab._interactive_regions["stim_start_time"].getRegion()
                assert pytest.approx(r0, abs=1e-3) == gui_m["_used_stim_start_time"]
                assert pytest.approx(r1 - r0, abs=1e-3) == gui_m["_used_fit_duration"]
            elif analysis_key == "capacitance_analysis":
                r0, r1 = tab._interactive_regions["response_start_s"].getRegion()
                assert pytest.approx(r0, abs=1e-3) == gui_m["_used_response_start_s"]
                assert pytest.approx(r1, abs=1e-3) == gui_m["_used_response_end_s"]
        finally:
            tab.cleanup()


def test_gui_volts_channel_hlines_ljp_guard_and_biexp_badge(qtbot):
    """GUI plots h-lines in raw Volts coordinates, guards upstream LJP, and formats bi-exp tau badges."""
    rec = _build_volts_recording(ljp_applied=True)

    rin_tab = MetadataDrivenAnalysisTab("rin_analysis", neo_adapter=MagicMock())
    qtbot.addWidget(rin_tab)
    try:
        _load_recording_into_tab(rin_tab, rec, trial_index=0)
        w_ljp = rin_tab.param_generator.widgets.get("ljp_correction_mv")
        if w_ljp is not None:
            w_ljp.setValue(10.0)
        params = dict(rin_tab._gather_analysis_parameters())
        gui_res = rin_tab._execute_core_analysis(params, rin_tab._current_plot_data)
        rin_tab._display_analysis_results(gui_res)
        rin_tab._plot_analysis_visualizations(gui_res)
        m_rin = gui_res["metrics"]
        # Upstream LJP guard skips duplicate subtraction: baseline stays -65 mV (not -75 mV)
        assert pytest.approx(m_rin["baseline_voltage_mv"], abs=0.05) == -65.0
        assert pytest.approx(m_rin["rin_steady_state_mohm"], rel=0.02) == 100.0
        # Horizontal dashed line on Volts trace sits at -0.065 V, not -65.0 V
        hline = rin_tab._result_hlines.get("baseline_voltage_mv")
        assert hline is not None
        assert pytest.approx(float(hline.value()), abs=1e-3) == -0.065
    finally:
        rin_tab.cleanup()

    # RMP cross-file average & restricted window clamping
    rmp_tab = MetadataDrivenAnalysisTab("rmp_analysis", neo_adapter=MagicMock())
    qtbot.addWidget(rmp_tab)
    try:
        _load_recording_into_tab(rmp_tab, rec, trial_index=0)
        avg_payload = {
            "data": np.full(1000, -0.072, dtype=np.float64),
            "time": np.linspace(0.2, 0.3, 1000),
            "sampling_rate": 10_000.0,
            "units": "V",
            "data_source": "cross_file_average",
            "_window_offset_idx": 2000,
        }
        res_avg = rmp_tab._execute_core_analysis({"baseline_start": 0.0, "baseline_end": 0.1}, avg_payload)
        assert pytest.approx(res_avg["metrics"]["rmp_mv"], abs=1e-4) == -0.072
    finally:
        rmp_tab.cleanup()

    # Bi-exponential Tau badge renders both tau_fast and tau_slow
    tau_tab = MetadataDrivenAnalysisTab("tau_analysis", neo_adapter=MagicMock())
    qtbot.addWidget(tau_tab)
    try:
        tau_tab._plot_analysis_visualizations(
            {
                "metrics": {
                    "tau_fast_ms": 3.45,
                    "tau_slow_ms": 28.9,
                    "_fit_time": [0.15, 0.20, 0.25],
                    "_fit_values": [-0.065, -0.068, -0.069],
                }
            }
        )
        texts = [it.toPlainText() for it in getattr(tau_tab, "_dynamic_plot_items", []) if hasattr(it, "toPlainText")]
        assert any("tau_fast = 3.45 ms, tau_slow = 28.90 ms" in txt for txt in texts)
    finally:
        tau_tab.cleanup()
