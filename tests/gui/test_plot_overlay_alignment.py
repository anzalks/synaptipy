# -*- coding: utf-8 -*-
"""
Regression suite for 2-D interactive cursor snapping and plot overlay alignment
across all GUI visualisations, restricted analysis windows, non-zero time
origins, and multi-unit LJP corrections.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from PySide6 import QtCore, QtWidgets

from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.shared.cursor_manager import CursorToolManager, find_nearest_2d_point


def _build_multi_epsp_trace(fs: float = 20000.0, duration_s: float = 2.0, t_offset_s: float = 0.0):
    """Build a 2-s current-clamp sweep with 5 narrow EPSPs matching the user bug report."""
    n = int(round(duration_s * fs))
    t = t_offset_s + np.arange(n, dtype=float) / fs
    baseline_mv = -56.879
    v = np.full(n, baseline_mv, dtype=float)

    # (onset_s, target_peak_mv, tau_rise_s, tau_decay_s)
    epsp_specs = [
        (0.5040, -43.390, 0.0018, 0.042),
        (1.2170, -43.469, 0.0018, 0.048),
        (1.3730, -42.500, 0.0018, 0.045),
        (1.4770, -42.800, 0.0018, 0.038),
        (1.5960, -40.500, 0.0018, 0.050),
    ]
    true_peaks = []
    for onset_rel, peak_mv, tau_r, tau_d in epsp_specs:
        onset = t_offset_s + onset_rel
        dt = np.maximum(0.0, t - onset)
        shape = np.exp(-dt / tau_d) - np.exp(-dt / tau_r)
        shape[t < onset] = 0.0
        max_shape = float(np.max(shape))
        if max_shape <= 0.0:
            continue
        shape /= max_shape
        amp = peak_mv - baseline_mv
        v += amp * shape
        pk_idx = int(np.argmax(shape))
        true_peaks.append((pk_idx, float(t[pk_idx]), float(v[pk_idx])))

    return t, v, true_peaks


class TestInteractiveCursor2DPeakSnapping:
    """Verify 2-D screen-pixel cursor snapping eliminates 1-D decay-slope offsets."""

    def test_multi_epsp_clicks_slightly_right_of_narrow_peaks_snap_to_tips(self):
        """Clicking 5-7 px right of narrow EPSPs on a 2-s sweep snaps to peak tips, not decay slopes."""
        t, v, true_peaks = _build_multi_epsp_trace(fs=20000.0, duration_s=2.0)
        mgr = CursorToolManager(widget=MagicMock(), scene=MagicMock())
        item = SimpleNamespace(xData=t, yData=v, isVisible=lambda: True)

        # Wide 2-s viewport matching the user's screenshot: X=[0, 2.0] s, Y=[-60, 16] mV, 1100x550 px
        x_range = 2.0
        y_range = 76.0
        px_w, px_h = 1100.0, 550.0

        for idx_i, (_, pk_t, pk_v) in enumerate(true_peaks):
            # First click right on X; clicks 2..5 offset +11 ms (~6 px) right of the peak tip
            horiz_miss_s = 0.0002 if idx_i == 0 else 0.011
            click_x = pk_t + horiz_miss_s
            click_y = pk_v + 0.15

            snapped_x, snapped_y = mgr._find_nearest_point(
                click_x,
                click_y,
                x_range,
                y_range,
                [item],
                px_width=px_w,
                px_height=px_h,
            )
            # Verify old 1-D X-only vertical projection would have landed far down the decay slope
            if idx_i > 0:
                legacy_1d_idx = int(np.argmin(np.abs(t - click_x)))
                assert abs(float(v[legacy_1d_idx]) - pk_v) > 2.0

            assert snapped_x == pytest.approx(pk_t, abs=0.0025)
            assert snapped_y == pytest.approx(pk_v, abs=0.22)

    def test_clicking_intentionally_on_decay_slope_snaps_to_slope(self):
        """Clicking directly on the decay tail still selects the decay sample rather than jumping to the peak."""
        t, v, true_peaks = _build_multi_epsp_trace(fs=20000.0, duration_s=2.0)
        _, pk_t, _ = true_peaks[1]
        slope_t = pk_t + 0.025
        slope_idx = int(np.argmin(np.abs(t - slope_t)))
        slope_v = float(v[slope_idx])

        res = find_nearest_2d_point(t, v, slope_t, slope_v, 2.0, 76.0, px_width=1100.0, px_height=550.0)
        assert res is not None
        _, best_x, best_y, _ = res
        assert best_x == pytest.approx(float(t[slope_idx]), abs=1e-4)
        assert best_y == pytest.approx(slope_v, abs=0.05)

    def test_non_monotonic_phase_loop_and_nans_find_global_2d_nearest(self):
        """Non-monotonic phase-plane trajectories and NaN-gapped arrays never poison argmin."""
        theta = np.linspace(0.0, 2.0 * np.pi, 400)
        v_loop = -35.0 + 45.0 * np.cos(theta)
        dvdt_loop = 250.0 * np.sin(theta)
        v_loop[10] = np.nan
        dvdt_loop[10] = np.nan

        target_i = 95
        res = find_nearest_2d_point(
            v_loop,
            dvdt_loop,
            float(v_loop[target_i]) + 0.2,
            float(dvdt_loop[target_i]) - 1.0,
            x_range=100.0,
            y_range=600.0,
            px_width=600.0,
            px_height=600.0,
        )
        assert res is not None
        assert res[0] == target_i


class TestCtrlClickAndWindowedOverlayAlignment:
    """Verify Ctrl+Click event curation, artifact masks, and LJP multi-unit plot overlays."""

    def test_ctrl_click_snaps_to_narrow_event_peak_in_2d_pixel_space(self, qtbot):
        """Ctrl+Click slightly right of a steep EPSP tip snaps to the peak index."""
        from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
        from synaptipy.infrastructure.file_readers import NeoAdapter

        reg_name = "_tmp_ctrl_click_2d_alignment_test"

        @AnalysisRegistry.register(
            reg_name,
            label="Tmp Event Markers",
            plots=[{"type": "event_markers"}],
            ui_params=[],
        )
        def _tmp_fn(data, time, fs, **kwargs):
            return {"metrics": {"event_count": 0, "event_indices": np.array([], dtype=int)}}

        try:
            tab = MetadataDrivenAnalysisTab(reg_name, NeoAdapter())
            qtbot.addWidget(tab)
            tab.resize(1200, 600)
            tab.show()

            t, v, true_peaks = _build_multi_epsp_trace(fs=20000.0, duration_s=2.0)
            tab._current_plot_data = {
                "time": t,
                "data": v,
                "sampling_rate": 20000.0,
                "units": "mV",
                "channel_name": "IN 1",
            }
            pk_idx, pk_t, pk_v = true_peaks[1]

            vb = tab.plot_widget.getViewBox()
            vb.setRange(xRange=(0.0, 2.0), yRange=(-60.0, 16.0), padding=0)
            QtWidgets.QApplication.processEvents()
            fake_ev = MagicMock()
            fake_ev.modifiers.return_value = QtCore.Qt.KeyboardModifier.ControlModifier
            fake_ev.scenePos.return_value = vb.mapViewToScene(QtCore.QPointF(pk_t + 0.010, pk_v + 0.1))

            tab._on_plot_ctrl_clicked(fake_ev)
            assert len(tab._current_event_indices) == 1
            snapped_idx = tab._current_event_indices[0]
            legacy_1d_idx = int(np.argmin(np.abs(t - (pk_t + 0.010))))
            assert abs(float(v[legacy_1d_idx]) - pk_v) > 2.0
            assert abs(snapped_idx - pk_idx) <= 50
            assert v[snapped_idx] == pytest.approx(pk_v, abs=0.30)
        finally:
            AnalysisRegistry._registry.pop(reg_name, None)
            AnalysisRegistry._metadata.pop(reg_name, None)

    @pytest.mark.parametrize("analysis_name", ["event_detection_threshold", "event_detection_deconvolution"])
    def test_artifact_overlay_renders_full_and_restricted_window(self, qtbot, analysis_name):
        """Reject Slope Artifacts populates and aligns _artifact_curve_item with and without window slicing."""
        from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
        from synaptipy.infrastructure.file_readers import NeoAdapter

        tab = MetadataDrivenAnalysisTab(analysis_name, NeoAdapter())
        qtbot.addWidget(tab)

        fs = 10000.0
        t = np.arange(10000, dtype=float) / fs
        rng = np.random.default_rng(42)
        d = rng.normal(0.0, 0.5, size=len(t))
        # Sharp artifact spike inside [0.4, 0.8] s restricted window at t = 0.55 s
        d[5500] = 250.0
        d[5501] = -250.0
        # Real inward synaptic event at t = 0.65 s
        ev_t = np.maximum(0.0, t - 0.65)
        ev = -25.0 * (np.exp(-ev_t / 0.008) - np.exp(-ev_t / 0.0008))
        ev[t < 0.65] = 0.0
        d += ev

        tab._current_plot_data = {
            "time": t,
            "data": d,
            "sampling_rate": fs,
            "units": "pA",
            "channel_name": "Im",
        }

        # 1. Full sweep
        params = tab._gather_analysis_parameters()
        params["reject_artifacts"] = True
        params["artifact_slope_threshold"] = 20.0
        res_full = tab._execute_core_analysis(params, tab._current_plot_data)
        tab._plot_analysis_visualizations(res_full)
        assert tab._artifact_curve_item.isVisible()
        assert tab._artifact_curve_item.yData is not None
        assert len(tab._artifact_curve_item.yData) == len(d)
        assert np.isfinite(tab._artifact_curve_item.yData[5500])

        # 2. Restricted window [0.40, 0.85] s -> win_offset = 4000
        w_mask = (t >= 0.40) & (t <= 0.85)
        sliced = dict(tab._current_plot_data)
        sliced["time"] = t[w_mask]
        sliced["data"] = d[w_mask]
        sliced["_window_offset_idx"] = int(np.argmax(w_mask))
        params_win = dict(params, t_start=0.40, t_end=0.85)
        res_win = tab._execute_core_analysis(params_win, sliced)
        tab._plot_analysis_visualizations(res_win)

        assert tab._artifact_curve_item.isVisible()
        assert len(tab._artifact_curve_item.yData) == len(d)
        assert np.isfinite(tab._artifact_curve_item.yData[5500])
        assert np.all(np.isnan(tab._artifact_curve_item.yData[:3990]))

    @pytest.mark.parametrize(
        "units,scale_from_mv",
        [
            ("mV", 1.0),
            ("V", 1e-3),
            ("uV", 1000.0),
        ],
    )
    def test_ljp_plot_overlays_stay_on_raw_trace_across_voltage_units(self, units, scale_from_mv):
        """With non-zero LJP, reported metrics shift by -LJP while _plot_* overlays match raw plotted trace."""
        fs = 20000.0
        t = np.arange(4000, dtype=float) / fs
        v_mv = np.full_like(t, -65.0)
        # Clean synthetic AP peaking at +35 mV around t = 0.050 s
        ap_center = 0.050
        v_mv += 100.0 * np.exp(-0.5 * ((t - ap_center) / 0.00045) ** 2)
        v_mv -= 12.0 * np.exp(-0.5 * ((t - 0.053) / 0.002) ** 2)

        trace = v_mv * scale_from_mv
        ljp_mv = 12.0
        ljp_in_units = ljp_mv * scale_from_mv

        # 1. RMP analysis
        rmp_res = AnalysisRegistry.get_function("rmp_analysis")(
            trace,
            t,
            fs,
            baseline_start=0.0,
            baseline_end=0.03,
            ljp_correction_mv=ljp_mv,
            channel_units=units,
        )["metrics"]
        expected_raw_rmp = -65.0 * scale_from_mv
        assert rmp_res["rmp_mv"] == pytest.approx(expected_raw_rmp - ljp_in_units, rel=1e-4)
        assert rmp_res["_plot_rmp_mv"] == pytest.approx(expected_raw_rmp, rel=1e-4)

        # 2. Spike detection
        thresh_units = -20.0 * scale_from_mv
        dvdt_units = 20.0 * scale_from_mv
        spk_res = AnalysisRegistry.get_function("spike_detection")(
            trace,
            t,
            fs,
            threshold=thresh_units,
            dvdt_threshold=dvdt_units,
            ljp_correction_mv=ljp_mv,
            channel_units=units,
        )["metrics"]
        assert spk_res["spike_count"] == 1
        pk_idx = int(spk_res["spike_indices"][0])
        assert spk_res["_plot_spike_voltages"][0] == pytest.approx(float(trace[pk_idx]), rel=1e-9, abs=1e-9)
        assert spk_res["spike_voltages"][0] == pytest.approx(float(trace[pk_idx]) - ljp_in_units, rel=1e-6)
        assert spk_res["_plot_threshold"] == pytest.approx(thresh_units + ljp_in_units, rel=1e-6)

        # 3. Phase-plane analysis
        pp_res = AnalysisRegistry.get_function("phase_plane_analysis")(
            trace,
            t,
            fs,
            dvdt_threshold=dvdt_units,
            spike_threshold=thresh_units,
            ljp_correction_mv=ljp_mv,
            channel_units=units,
        )["metrics"]
        assert pp_res["_plot_threshold_v"] == pytest.approx(pp_res["threshold_v"] + ljp_in_units, rel=1e-6)

    def test_explorer_live_spike_markers_align_with_nonzero_time_origin(self, qtbot):
        """Explorer live spike markers use t_vec[spike_indices] so t0 != 0 sweeps have zero X-offset."""
        from PySide6 import QtWidgets

        from synaptipy.application.gui.explorer.explorer_tab import ExplorerTab
        from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
        from synaptipy.infrastructure.file_readers import NeoAdapter

        exp = ExplorerTab(NeoAdapter(), NWBExporter(), QtWidgets.QStatusBar())
        qtbot.addWidget(exp)

        t_vec = 5.0 + np.arange(1000, dtype=float) / 10000.0
        trace = np.full(1000, -65.0)
        trace[250] = 32.0
        trace[600] = 28.5
        exp._data_cache["ch0"] = {0: (t_vec, trace)}

        # LiveAnalysisController computes relative spike_times starting from 0.0 s
        rel_spike_times = np.array([0.025, 0.060])
        spike_indices = np.array([250, 600])
        x_out, y_out = exp._resolve_peak_y_values("ch0", 0, rel_spike_times, spike_indices, threshold=-20.0)

        np.testing.assert_allclose(x_out, np.array([t_vec[250], t_vec[600]]), rtol=0, atol=1e-12)
        np.testing.assert_allclose(y_out, np.array([32.0, 28.5]), rtol=0, atol=1e-12)

    def test_overlay_coordinates_match_shifted_time_origin_sweeps(self):
        """Synaptic Charge, PPR, STP, and Tau overlay coordinates sit directly on t0=5.0 s traces."""
        import examples.plugins.synaptic_charge  # noqa: F401

        t, v, true_peaks = _build_multi_epsp_trace(fs=20000.0, duration_s=2.0, t_offset_s=5.0)
        # First EPSP is around 5.504 s
        _, pk_t, pk_v = true_peaks[0]
        auc_res = AnalysisRegistry.get_function("synaptic_charge")(
            v,
            t,
            20000.0,
            window_start=5.48,
            window_end=5.65,
            detection_method="Positive Peak",
            channel_units="mV",
        )
        assert float(auc_res["_peak_t"][0]) == pytest.approx(pk_t, abs=1e-5)
        assert float(auc_res["_peak_v"][0]) == pytest.approx(pk_v, abs=1e-5)
        # Shaded FillBetweenItem curve _int_y must match raw trace v at _int_x timestamps
        int_idx = np.searchsorted(t, auc_res["_int_x"])
        np.testing.assert_allclose(auc_res["_int_y"], v[int_idx], rtol=0, atol=1e-12)

        # Evoked PPR & STP on a 2-pulse negative EPSC trace starting at t0 = 5.0 s
        t_vc = 5.0 + np.arange(10000, dtype=float) / 20000.0
        i_vc = np.full_like(t_vc, -50.0)
        for onset, amp in ((5.10, -120.0), (5.15, -160.0)):
            dt = np.maximum(0.0, t_vc - (onset + 0.002))
            ev = amp * (np.exp(-dt / 0.012) - np.exp(-dt / 0.001))
            ev[t_vc < onset + 0.002] = 0.0
            i_vc += ev

        ppr_m = AnalysisRegistry.get_function("paired_pulse_ratio")(
            i_vc,
            t_vc,
            20000.0,
            use_ttl=False,
            n_pulses=2,
            stim1_onset_s=5.10,
            stim2_onset_s=5.15,
            polarity="negative",
        )["metrics"]
        for pt, pa in zip(ppr_m["_peak_times"], ppr_m["_peak_amps"]):
            idx = int(np.argmin(np.abs(t_vc - pt)))
            assert float(t_vc[idx]) == pytest.approx(pt, abs=1e-6)
            assert float(i_vc[idx]) == pytest.approx(pa, abs=1e-9)

        stp_m = AnalysisRegistry.get_function("stimulus_train_stp")(
            i_vc,
            t_vc,
            20000.0,
            use_ttl=False,
            n_pulses=2,
            stim_start_s=5.10,
            stim_frequency_hz=20.0,
            polarity="negative",
        )["metrics"]
        for pt, pa in zip(stp_m["_peak_times"], stp_m["_peak_amps"]):
            idx = int(np.argmin(np.abs(t_vc - pt)))
            assert float(t_vc[idx]) == pytest.approx(pt, abs=1e-6)
            assert float(i_vc[idx]) == pytest.approx(pa, abs=1e-9)
