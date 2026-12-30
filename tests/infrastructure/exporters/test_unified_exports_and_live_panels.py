# -*- coding: utf-8 -*-
"""
Regression suite for unified 5-layout tabular exports, waveform trace exports,
lossless TIFF / 10k-vertex vector SVG / headless summary plots, per-trial plot
overlay fidelity, live Batch streaming, and Analyser/Explorer panel polish.
"""

from __future__ import annotations

import json
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pyqtgraph as pg
import pytest
import scipy.io
from PySide6 import QtCore, QtWidgets

import synaptipy.core.analysis  # noqa: F401
from synaptipy.application.cli.main import main as cli_main
from synaptipy.application.controllers.analysis_formatter import AnalysisResultFormatter
from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
from synaptipy.application.gui.batch_dialog import BatchAnalysisDialog
from synaptipy.application.gui.dialogs.export_manager import ExportManager
from synaptipy.application.gui.dialogs.plot_export_dialog import PlotExportDialog
from synaptipy.application.gui.explorer.config_panel import ExplorerConfigPanel
from synaptipy.application.gui.exporter_tab import ExporterTab
from synaptipy.application.gui.session_summary_dialog import SessionSummaryDialog
from synaptipy.application.gui.ui_generator import ParameterWidgetGenerator
from synaptipy.application.headless.plotting import render_summary_figure
from synaptipy.application.headless.workspace import HeadlessWorkspace
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter
from synaptipy.infrastructure.exporters.trace_exporter import TraceExporter
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter
from synaptipy.shared.plot_exporter import PlotExporter
from synaptipy.shared.plot_factory import SynaptipyPlotFactory


def _make_multisweep_recording(source_path: Path, n_sweeps: int = 4, fs: float = 10000.0) -> Recording:
    """Create a deterministic multi-sweep current-clamp Recording with spikes and command steps."""
    n_pts = int(0.20 * fs)
    t = np.arange(n_pts, dtype=np.float64) / fs
    trials = []
    cmds = []
    step_mask = (t >= 0.04) & (t < 0.16)
    for sw in range(n_sweeps):
        i_pa = -40.0 + sw * 60.0
        v = np.full(n_pts, -65.0, dtype=np.float64)
        v[step_mask] = -65.0 + 0.12 * i_pa
        if i_pa > 0:
            # Place spikes at trial-shifted latencies so point-by-point waveform average attenuates peaks
            for spk_idx in range(2):
                center_s = 0.065 + 0.013 * sw + 0.035 * spk_idx
                k = int(round(center_s * fs))
                if 3 < k < n_pts - 10:
                    v[k - 2] = -38.0
                    v[k - 1] = -5.0
                    v[k] = 36.0 + sw
                    v[k + 1] = 8.0
                    v[k + 2] = -25.0
                    v[k + 3 : k + 7] = -73.0
        trials.append(v)
        cmd = np.zeros(n_pts, dtype=np.float64)
        cmd[step_mask] = i_pa
        cmds.append(cmd)

    ch = Channel(
        id="0",
        name="Vm",
        units="mV",
        sampling_rate=fs,
        data_trials=trials,
    )
    ch.current_data_trials = cmds
    ch.current_units = "pA"
    rec = Recording(source_file=source_path)
    rec.sampling_rate = fs
    rec.channels = {"0": ch}
    return rec


def _make_rich_export_results() -> list[dict]:
    """Build representative multi-cell result rows with 10-sig-fig timestamps, APs, curves, and private payloads."""
    return [
        {
            "file_name": "cell_wt_1.abf",
            "Condition": "WT",
            "channel": "Vm",
            "analysis": "event_detection_threshold",
            "scope": "average",
            "rin_mohm": 120.1234567,
            "first_spike_latency_s": 123.4567891,
            "=unsafe_col": "=CMD|' /C calc'!A0",
            "_private_internal": np.array([9.0, 8.0]),
            "plot_payload": {"traces": [1, 2, 3]},
            "_cleaned_trace_bundle": {
                "time_s": np.array([0.0, 0.0001, 0.0002]),
                "raw_trace": np.array([-65.0, -64.5, -65.1]),
                "baseline_trace": np.array([-65.0, -65.0, -65.0]),
                "spike_tail_subtracted_trace": np.array([-65.0, -64.5, -65.1]),
                "sharp_vertical_cut_trace": np.array([-65.0, -64.5, -65.1]),
                "extracted_events_baseline_aligned": np.array([0.0, 0.5, -0.1]),
                "spike_mask": np.array([0, 0, 0]),
            },
            "_raw_arrays": {
                "event_times": [10.12345678, 20.98765432],
                "event_amplitudes": [-24.5, -31.2],
                "event_trial_indices": [0, 2],
                "event_tau_weighted_ms": [4.15, 5.25],
                "separated_spike_times": [12.34567891],
                "separated_spike_peaks": [34.5],
                "separated_spike_trial_indices": [0],
                "_dwell_log10_ms": [-0.3010299957, 0.4771212547],
                "_dwell_sqrt_counts": [3.5, 6.0],
                "_dwell_fit_counts": [3.4, 5.9],
            },
        },
        {
            "file_name": "cell_wt_1.abf",
            "Condition": "WT",
            "channel": "Vm",
            "analysis": "event_detection_threshold",
            "scope": "all_trials",
            "rin_mohm": 140.1234567,
            "first_spike_latency_s": 123.4567899,
        },
        {
            "file_name": "cell_ko_1.abf",
            "Condition": "KO",
            "channel": "Vm",
            "analysis": "spike_detection",
            "scope": "average",
            "rin_mohm": 95.5,
            "_raw_arrays": {
                "spike_times": [0.0512345678],
                "spike_voltages": [38.2],
                "_event_trials": [1],
                "thresholds": [-44.5],
                "amplitudes": [82.7],
                "overshoots": [38.2],
                "half_widths": [0.84],
                "rise_times": [0.26],
                "decay_times": [0.91],
                "max_dvdts": [245.0],
                "min_dvdts": [-92.0],
                "fahp_depths": [9.4],
                "mahp_depths": [4.1],
                "adp_amplitudes": [1.2],
            },
        },
    ]


def test_unified_five_tabular_layouts_precision_security_and_companions(tmp_path: Path):
    """Verify wide, tidy, prism, multi-sheet xlsx, and clean json contracts in CSVExporter."""
    results = _make_rich_export_results()
    exporter = CSVExporter()

    # 1. Wide RFC 4180 CSV + companions + 10-sig-fig timestamps + CWE-1236 sanitization
    wide_csv = tmp_path / "cohort_wide.csv"
    assert exporter.export_results(results, wide_csv, layout="wide") is True
    raw_wide = wide_csv.read_text(encoding="utf-8")
    assert not raw_wide.startswith("#")
    assert "123.4567891" in raw_wide
    assert "_private_internal" not in raw_wide
    assert "plot_payload" not in raw_wide
    wide_df = pd.read_csv(wide_csv, dtype=str)
    assert "'=unsafe_col" in wide_df.columns
    assert wide_df["'=unsafe_col"].iloc[0].startswith("'=")
    assert (tmp_path / "cohort_wide_provenance.json").is_file()

    # Companion _events.csv includes Trial, Tau_Weighted_ms, and all 10 spike_detection AP columns
    events_df = pd.read_csv(tmp_path / "cohort_wide_events.csv")
    assert "Trial" in events_df.columns
    assert "Tau_Weighted_ms" in events_df.columns
    for ap_col in (
        "Threshold_mV",
        "Overshoot_mV",
        "FWHM_ms",
        "Rise_Time_10_90_ms",
        "Decay_Time_90_10_ms",
        "Max_dVdt_Vs",
        "Min_dVdt_Vs",
        "fAHP_Depth_mV",
        "mAHP_Depth_mV",
        "ADP_Amplitude_mV",
    ):
        assert ap_col in events_df.columns
    assert set(events_df["Trial"].dropna().astype(int).tolist()) == {0, 1, 2}

    # Companion _curves.csv preserves 10-sig-fig dwell_log10_ms X coordinates
    curves_text = (tmp_path / "cohort_wide_curves.csv").read_text(encoding="utf-8")
    assert "-0.3010299957" in curves_text
    assert (tmp_path / "cohort_wide_spikes.csv").is_file()
    assert (tmp_path / "cohort_wide_cleaned_trace.csv").is_file()

    # 2. Tidy Long CSV preserves 10-sig-fig timestamps and omits private keys
    tidy_csv = tmp_path / "cohort_tidy.csv"
    assert exporter.export_results(results, tidy_csv, layout="tidy") is True
    tidy_text = tidy_csv.read_text(encoding="utf-8")
    assert not tidy_text.startswith("#")
    assert "123.4567891" in tidy_text
    assert "_private_internal" not in tidy_text

    # 3. GraphPad Prism defaults to aggregate_by_file=True (WT averaged across cell_wt_1 sweeps = 130.123)
    prism_xlsx = tmp_path / "cohort_prism.xlsx"
    assert exporter.export_results(results, prism_xlsx, layout="prism", group_by_key="Condition") is True
    assert prism_xlsx.is_file()
    prism_csv = tmp_path / "cohort_prism.csv"
    assert (
        exporter.export_results(
            results,
            prism_csv,
            layout="prism",
            group_by_key="Condition",
            metric="rin_mohm",
            aggregate_by_file=True,
        )
        is True
    )
    prism_df = pd.read_csv(tmp_path / "cohort_prism_prism_rin_mohm.csv")
    assert prism_df["WT"].dropna().shape[0] == 1
    assert float(prism_df["WT"].iloc[0]) == pytest.approx(130.123, rel=1e-4)

    # 4. Multi-Sheet Excel (.xlsx) bundles Summary, Tidy, Events, Spikes, Curves, Provenance in one workbook
    xlsx_dir = tmp_path / "excel_only"
    xlsx_dir.mkdir()
    xlsx_path = xlsx_dir / "bundle.xlsx"
    assert exporter.export_results(results, xlsx_path, layout="xlsx") is True
    assert xlsx_path.is_file()
    with zipfile.ZipFile(xlsx_path) as zf:
        wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
    for sheet_title in ("Summary", "Tidy", "Events", "Spikes", "Curves", "Provenance"):
        assert f'name="{sheet_title}"' in wb_xml
    # No loose CSV tables next to .xlsx except optional waveform _cleaned_trace.csv
    assert not (xlsx_dir / "bundle_events.csv").exists()
    assert not (xlsx_dir / "bundle_curves.csv").exists()
    assert not (xlsx_dir / "bundle_spikes.csv").exists()
    assert (xlsx_dir / "bundle_cleaned_trace.csv").is_file()

    # 5. Clean JSON strips _* and plot_payload
    json_path = tmp_path / "clean.json"
    assert exporter.export_results(results, json_path, layout="json") is True
    parsed_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(parsed_json) == 3
    assert "_private_internal" not in parsed_json[0]
    assert "plot_payload" not in parsed_json[0]


def test_trace_exporter_round_trip_formats_modes_and_lazy_eviction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verify CSV/TSV round-trip via NeoAdapter, MAT/NPZ structures, preprocessed/averaged modes, and lazy eviction."""
    src_rec = _make_multisweep_recording(tmp_path / "source_cell.abf", n_sweeps=3, fs=5000.0)
    eager_sweeps = [np.array(arr, copy=True) for arr in src_rec.channels["0"].data_trials]

    # Build a lazy-loaded Recording proxy whose sweeps start unloaded (None) and verify per-sweep eviction
    lazy_ch = Channel(
        id="0",
        name="Vm",
        units="mV",
        sampling_rate=5000.0,
        data_trials=[None, None, None],  # type: ignore[list-item]
    )
    lazy_ch.loader = lambda idx: np.array(eager_sweeps[idx], copy=True)
    lazy_ch.current_data_trials = src_rec.channels["0"].current_data_trials
    lazy_ch.current_units = "pA"
    lazy_rec = Recording(source_file=tmp_path / "lazy_cell.abf")
    lazy_rec.sampling_rate = 5000.0
    lazy_rec.channels = {"0": lazy_ch}

    evicted_indices: list[int] = []
    orig_evict = lazy_ch.evict_loaded_trial

    def _spy_evict(idx: int) -> None:
        evicted_indices.append(idx)
        orig_evict(idx)

    monkeypatch.setattr(lazy_ch, "evict_loaded_trial", _spy_evict)

    # Consolidated CSV round-trip through NeoAdapter
    csv_out = tmp_path / "traces_consolidated.csv"
    meta_csv = TraceExporter.export_traces(lazy_rec, csv_out, fmt="csv", mode="raw", include_commands=True)
    assert meta_csv["format"] == "csv"
    assert meta_csv["sweeps_exported"] == 3
    assert evicted_indices == [0, 1, 2]
    assert all(item is None for item in lazy_ch.data_trials)
    header_text = "\n".join(csv_out.read_text(encoding="utf-8").splitlines()[:8])
    assert "# sampling_rate=5000" in header_text
    assert "Vm_cmd (pA)" in header_text

    reloaded_csv = NeoAdapter().read_recording(csv_out)
    assert reloaded_csv.sampling_rate == pytest.approx(5000.0)
    assert reloaded_csv.max_trials == 3
    ch_reloaded = next(iter(reloaded_csv.channels.values()))
    np.testing.assert_allclose(ch_reloaded.get_data(1), src_rec.channels["0"].get_data(1), atol=1e-4)

    # TSV round-trip + per-sweep split option
    tsv_split = TraceExporter.export_traces(
        src_rec, tmp_path / "split_trace.tsv", fmt="tsv", mode="raw", split_by_sweep=True
    )
    assert len(tsv_split["files_written"]) == 3
    reloaded_sw0 = NeoAdapter().read_recording(Path(tsv_split["files_written"][0]))
    assert reloaded_sw0.max_trials == 1

    # Preprocessed MAT and Trial-Averaged NPZ exports
    pipe = SignalProcessingPipeline()
    pipe.add_step({"type": "baseline", "method": "mean"})
    mat_out = tmp_path / "preproc.mat"
    TraceExporter.export_traces(src_rec, mat_out, fmt="mat", mode="preprocessed", pipeline=pipe)
    mat_data = scipy.io.loadmat(str(mat_out))
    assert float(np.ravel(mat_data["sampling_rate_hz"])[0]) == pytest.approx(5000.0)
    assert mat_data["Vm"].shape[0] == 3

    npz_out = tmp_path / "avg.npz"
    TraceExporter.export_traces(src_rec, npz_out, fmt="npz", mode="averaged", pipeline=pipe)
    with np.load(npz_out) as archive:
        assert archive["Vm"].shape[0] == 1
        assert float(archive["sampling_rate_hz"]) == pytest.approx(5000.0)


def _parse_tiff_dimensions_and_dpi(tiff_bytes: bytes) -> tuple[int, int, float]:
    """Read width, height, and XResolution DPI from a little-endian Baseline TIFF 6.0 file."""
    assert tiff_bytes[:4] == b"II*\x00"
    (ifd_off,) = struct.unpack_from("<I", tiff_bytes, 4)
    (n_tags,) = struct.unpack_from("<H", tiff_bytes, ifd_off)
    width = height = 0
    x_dpi = 0.0
    for idx in range(n_tags):
        tag, t_type, count, val_or_off = struct.unpack_from("<HHII", tiff_bytes, ifd_off + 2 + idx * 12)
        if tag == 256:
            width = val_or_off if t_type == 4 else struct.unpack("<H", struct.pack("<I", val_or_off)[:2])[0]
        elif tag == 257:
            height = val_or_off if t_type == 4 else struct.unpack("<H", struct.pack("<I", val_or_off)[:2])[0]
        elif tag == 282 and count == 1:
            num, den = struct.unpack_from("<II", tiff_bytes, val_or_off)
            x_dpi = float(num) / float(den or 1)
    return width, height, x_dpi


def test_gui_figure_exports_tiff_10k_svg_and_popup_provenance(qtbot, tmp_path: Path):
    """Verify GUI lossless TIFF, 10k-vertex pure-vector SVG, and popup provenance/data export."""
    # 1. 50,000-sample sweep with narrow spike peak -> pure-vector SVG <= 10,000 vertices + lossless TIFF
    pw = SynaptipyPlotFactory.create_plot_widget(enable_grid=False)
    qtbot.addWidget(pw)
    pw.resize(640, 420)
    n_samples = 50000
    t_dense = np.linspace(0.0, 5.0, n_samples)
    y_dense = np.full(n_samples, -65.0)
    y_dense[25000] = 44.5  # single-sample narrow spike peak
    pw.plot(t_dense, y_dense, pen=pg.mkPen("#1f77b4", width=1.5))
    pw.setLabel("bottom", "Time", units="s")
    pw.setLabel("left", "Membrane Potential", units="mV")

    rec = _make_multisweep_recording(tmp_path / "fig_cell.abf", n_sweeps=4)
    svg_path = tmp_path / "trace_vector.svg"
    assert PlotExporter(recording=rec, plot_canvas_widget=pw).export(str(svg_path), "svg", 300) is True
    svg_text = svg_path.read_text(encoding="utf-8")
    assert "<image" not in svg_text.lower()
    assert "<text" in svg_text.lower()
    root = ET.fromstring(svg_text)
    max_poly_pts = 0
    for elem in root.iter():
        tag_local = elem.tag.split("}")[-1]
        if tag_local == "polyline":
            pts = elem.attrib.get("points", "").strip().split()
            max_poly_pts = max(max_poly_pts, len(pts))
    assert max_poly_pts <= 10002

    tiff_path = tmp_path / "trace_lossless.tiff"
    assert PlotExporter(recording=rec, plot_canvas_widget=pw).export(str(tiff_path), "tiff", 300) is True
    w_px, h_px, _ = _parse_tiff_dimensions_and_dpi(tiff_path.read_bytes())
    assert w_px > 100 and h_px > 100
    prov = json.loads(Path(f"{tiff_path}.provenance.json").read_text(encoding="utf-8"))
    assert prov["source_file"].endswith("fig_cell.abf")

    # 2. ExportManager propagates parent tab Recording provenance and exports full-res NaN-free CSV
    owner_tab = QtWidgets.QWidget()
    qtbot.addWidget(owner_tab)
    setattr(owner_tab, "_selected_item_recording", rec)
    mgr = ExportManager(parent=owner_tab)
    assert mgr._resolve_parent_recording() is rec
    popup_win, popup_pw = mgr.create_popup_plot("Popup Test", "Time (s)", "Vm (mV)", owner_tab)
    qtbot.addWidget(popup_win)
    popup_pw.plot(np.array([0.0, np.nan, 1.0, 2.0]), np.array([-65.0, np.nan, -60.0, -55.0]), name="Sweep")
    pop_csv = tmp_path / "popup_data.csv"
    # Materialize and restore Shiboken lazy tp_dict methods explicitly (pytest >= 9.2 safety)
    orig_save = getattr(QtWidgets.QFileDialog, "getSaveFileName")
    orig_info = getattr(QtWidgets.QMessageBox, "information")
    try:
        setattr(
            QtWidgets.QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *_a, **_kw: (str(pop_csv), "CSV Files (*.csv)")),
        )
        setattr(QtWidgets.QMessageBox, "information", staticmethod(lambda *_a, **_kw: None))
        mgr._export_popup_data(popup_pw, "popup", popup_win)
    finally:
        setattr(QtWidgets.QFileDialog, "getSaveFileName", orig_save)
        setattr(QtWidgets.QMessageBox, "information", orig_info)
    pop_df = pd.read_csv(pop_csv)
    assert not pop_df.isna().all(axis=1).any()
    assert len(pop_df) == 3

    # PlotExportDialog exposes Lossless TIFF preset and TIFF format
    dlg = PlotExportDialog()
    qtbot.addWidget(dlg)
    assert (
        dlg.format_combo.findText("TIFF (Lossless)") >= 0
        or dlg.format_combo.findData("tiff") >= 0
        or any("tiff" in dlg.format_combo.itemText(i).lower() for i in range(dlg.format_combo.count()))
    )


def test_headless_figure_exports_tiff_svg_and_summary_plots(tmp_path: Path):
    """Verify Qt-free HeadlessWorkspace TIFF, editable SVG, and derived summary figures."""
    rec = _make_multisweep_recording(tmp_path / "fig_headless.abf", n_sweeps=4)
    csv_src = tmp_path / "ws_cell.csv"
    TraceExporter.export_traces(rec, csv_src, fmt="csv", mode="raw")
    ws = HeadlessWorkspace(allowed_roots=[tmp_path])
    try:
        opened = ws.open_recording(csv_src)
        rec_id = opened["recording_id"]
        iv_run = ws.run_analysis(
            rec_id,
            "iv_curve_analysis",
            "0",
            scope="channel_set",
            params={"start_current": -40.0, "step_current": 60.0, "response_start": 0.05, "response_end": 0.15},
        )
        fi_run = ws.run_analysis(
            rec_id,
            "excitability_analysis",
            "0",
            scope="channel_set",
            params={"start_current": -40.0, "step_current": 60.0, "analysis_start_s": 0.04, "analysis_end_s": 0.16},
        )
        pp_run = ws.run_analysis(rec_id, "phase_plane_analysis", "0", trial_index=3)

        # figure_type="auto" renders derived I-V summary curve as SVG with editable <text>
        iv_svg = tmp_path / "iv_summary.svg"
        preview_png = ws.render_plot(rec_id, "0", run_id=iv_run["run_id"], output_path=iv_svg, figure_type="auto")
        assert preview_png[:8] == b"\x89PNG\r\n\x1a\n"
        svg_text_headless = iv_svg.read_text(encoding="utf-8")
        assert "<text" in svg_text_headless
        assert "Current" in svg_text_headless

        # figure_type="summary" renders lossless TIFF with exact 300 DPI tag
        fi_tif = tmp_path / "fi_summary.tiff"
        _ = ws.render_plot(rec_id, "0", run_id=fi_run["run_id"], output_path=fi_tif, dpi=300, figure_type="summary")
        tw, th, tdpi = _parse_tiff_dimensions_and_dpi(fi_tif.read_bytes())
        assert tw > 400 and th > 300 and tdpi == pytest.approx(300.0)

        pp_png = ws.render_plot(rec_id, "0", run_id=pp_run["run_id"], figure_type="summary")
        assert pp_png[:8] == b"\x89PNG\r\n\x1a\n"

        # Direct summary renderers for Boltzmann G-V, NSFA parabola, and single-channel dwell histogram
        for aname, metrics in (
            (
                "ion_activation",
                {
                    "voltage_steps_mv": [-60.0, -40.0, -20.0, 0.0, 20.0],
                    "conductance_values": [0.1, 2.5, 9.0, 14.2, 15.0],
                    "v_half_mv": -24.0,
                    "k_mv": 6.0,
                    "g_max_ns": 15.2,
                },
            ),
            (
                "ion_unitary_pharmacology",
                {
                    "_nsfa_mean_i": [-10.0, -50.0, -100.0, -140.0],
                    "_nsfa_var_i": [8.5, 34.0, 46.0, 29.0],
                    "_nsfa_fit_var": [8.4, 33.8, 46.2, 28.8],
                },
            ),
            (
                "ion_unitary_pharmacology",
                {
                    "_dwell_log10_ms": [-0.5, 0.0, 0.5, 1.0],
                    "_dwell_sqrt_counts": [2.0, 5.2, 6.1, 2.4],
                    "_dwell_fit_counts": [2.1, 5.0, 6.0, 2.5],
                },
            ),
        ):
            raw_png = render_summary_figure(rec, "0", aname, metrics)
            assert raw_png[:8] == b"\x89PNG\r\n\x1a\n"
    finally:
        ws.close_all()


def test_gui_plot_overlay_fidelity_live_panels_and_cross_surface_exports(qtbot, tmp_path: Path):
    """Verify Explorer default mode, per-trial plot overlays (no fake average), live Batch table, and CLI exports."""
    # 1. Explorer defaults to Overlay All Trials & ParameterWidgetGenerator escapes '&' -> '&&'
    cfg = ExplorerConfigPanel()
    qtbot.addWidget(cfg)
    assert cfg.plot_mode_combo.currentText() == "Overlay All Trials"

    host = QtWidgets.QWidget()
    qtbot.addWidget(host)
    lay = QtWidgets.QFormLayout(host)
    gen = ParameterWidgetGenerator(lay)
    gen.generate_widgets([{"name": "p1", "label": "Activation (I-V & G-V):", "type": "float", "default": 1.0}])
    labels = [lbl.text() for lbl in host.findChildren(QtWidgets.QLabel)]
    assert any("&&" in txt for txt in labels)

    # 2. MetadataDrivenAnalysisTab suppresses waveform average on PER_TRIAL_FEATURES & MULTI_SWEEP_CURVE
    rec = _make_multisweep_recording(tmp_path / "gui_plot_cell.abf", n_sweeps=4)
    tab_spk = MetadataDrivenAnalysisTab("spike_detection", MagicMock())
    tab_exc = MetadataDrivenAnalysisTab("excitability_analysis", MagicMock())
    qtbot.addWidget(tab_spk)
    qtbot.addWidget(tab_exc)
    try:
        for tab in (tab_spk, tab_exc):
            tab._selected_item_recording = rec
            tab._populate_channel_and_source_comboboxes()
            tab._plot_selected_data()

        # Run spike_detection in default 'average' mode -> individual trials overlaid, NO 'Average' curve plotted
        tab_spk._trigger_analysis()
        spk_curve_names = [getattr(item, "name", lambda: None)() for item in tab_spk.plot_widget.listDataItems()]
        assert "Average" not in spk_curve_names
        assert not any(name and "average" in str(name).lower() for name in spk_curve_names)
        # Per-event table shows 1-based Trial column
        hdrs = [
            tab_spk.event_details_table.horizontalHeaderItem(i).text()
            for i in range(tab_spk.event_details_table.columnCount())
        ]
        assert "Trial" in hdrs

        # Run excitability_analysis -> no waveform average plotted, F-I spike markers + curve breakdown populated
        tab_exc._on_manual_run_clicked()
        exc_curve_names = [getattr(item, "name", lambda: None)() for item in tab_exc.plot_widget.listDataItems()]
        assert not any(name and "average" in str(name).lower() for name in exc_curve_names)
        assert any(isinstance(it, pg.ScatterPlotItem) for it in tab_exc.plot_widget.items)
        assert tab_exc.event_details_table.rowCount() >= 2
        for pop in list(getattr(tab_exc, "_popup_windows", [])):
            if pop is not None:
                qtbot.addWidget(pop)
                pop.hide()
        tab_exc._popup_windows.clear()
    finally:
        tab_spk.cleanup()
        tab_exc.cleanup()

    # AnalysisResultFormatter formats consolidated module results cleanly without plot_payload noise
    val_s, det_s = AnalysisResultFormatter.format_result(
        {
            "analysis_type": "Baseline (RMP)",
            "module_used": "passive_properties",
            "metrics": {"rmp_mv": -65.25, "rmp_std": 0.15},
            "plot_payload": {"hidden": True},
        }
    )
    assert "-65.25" in val_s and "mV" in val_s
    assert all("plot_payload" not in d for d in det_s)

    # 3. BatchAnalysisEngine row_callback live streaming & BatchAnalysisDialog science-first column ordering
    csv_rec_path = tmp_path / "batch_stream.csv"
    TraceExporter.export_traces(rec, csv_rec_path, fmt="csv", mode="raw")
    streamed_batches: list[list[dict]] = []
    engine = BatchAnalysisEngine(max_workers=1)
    df = engine.run_batch(
        [csv_rec_path],
        [{"analysis": "rmp_analysis", "scope": "all_trials", "params": {"baseline_start": 0.0, "baseline_end": 0.03}}],
        channel_filter=["Vm"],
        row_callback=lambda rows: streamed_batches.append(list(rows)),
    )
    assert len(df) == 4
    assert sum(len(b) for b in streamed_batches) == 4

    bdlg = BatchAnalysisDialog(files=[csv_rec_path], pipeline_config=[])
    qtbot.addWidget(bdlg)
    bdlg._on_rows_ready(df.to_dict("records"))
    assert bdlg.results_table.rowCount() == 4
    col_headers = [bdlg.results_table.horizontalHeaderItem(i).text() for i in range(bdlg.results_table.columnCount())]
    col_keys = [bdlg.results_table.horizontalHeaderItem(i).toolTip() for i in range(bdlg.results_table.columnCount())]
    assert col_keys[:5] == ["file_name", "channel", "scope", "trial_index", "analysis"]
    assert col_keys.index("rmp_mv") < col_keys.index("sampling_rate")
    assert "RMP (mV)" in col_headers

    # 4. SessionSummaryDialog ddof=1 sample SD & 5-layout export + ExporterTab 3rd Waveform Traces sub-tab
    sdlg = SessionSummaryDialog(
        results=[
            {"source_label": "c1", "metrics": {"rin_mohm": 100.0}},
            {"source_label": "c2", "metrics": {"rin_mohm": 200.0}},
        ]
    )
    qtbot.addWidget(sdlg)
    # Sample SD of [100, 200] with ddof=1 is 70.71 (population ddof=0 would be 50.00)
    stat_labels = [lbl.text() for lbl in sdlg.findChildren(QtWidgets.QLabel)]
    assert any("70.71" in txt for txt in stat_labels)

    exp_tab = ExporterTab(
        nwb_exporter_ref=MagicMock(name="nwb_exporter"),
        settings_ref=MagicMock(spec=QtCore.QSettings),
        status_bar_ref=MagicMock(spec=QtWidgets.QStatusBar),
    )
    qtbot.addWidget(exp_tab)
    assert exp_tab.sub_tab_widget.count() == 3
    assert "Waveform Traces" in exp_tab.sub_tab_widget.tabText(2)

    # 5. CLI --format xlsx and export-traces subcommand
    pl_file = tmp_path / "cli_pipeline.json"
    pl_file.write_text(
        json.dumps([{"analysis": "rmp_analysis", "scope": "average", "params": {"baseline_end": 0.03}}]),
        encoding="utf-8",
    )
    cli_xlsx = tmp_path / "cli_out.xlsx"
    assert (
        cli_main(["run", str(csv_rec_path), "--pipeline", str(pl_file), "--output", str(cli_xlsx), "--format", "xlsx"])
        == 0
    )
    assert cli_xlsx.is_file()

    cli_npz = tmp_path / "cli_waveforms.npz"
    assert cli_main(["export-traces", str(csv_rec_path), "--output", str(cli_npz), "--format", "npz"]) == 0
    assert cli_npz.is_file()
