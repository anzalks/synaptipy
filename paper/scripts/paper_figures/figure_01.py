"""Programmatic generator for composite Figure 1.

Assembles the publication-ready eNeuro two-column Figure 1:
  (A) Top (full width): Vector scientific illustration of multi-modality
      inputs, SynaptiPy analytical core, and dual-mode GUI/batch execution
      (`figure_01_panel_a.draw_panel_a`).
  (B) Middle-left: Focused live capture of the `Explorer` tab displaying
      protocol-safe overlaid current-clamp sweeps (`step_current_spiking.abf`)
      and the queued multi-file `Analysis Set`, with editorial callouts.
  (C) Middle-right (aspect-matched to B): Focused live capture of the
      `Exporter` tab displaying saved measurements collected across files and
      analysis modules for 5-layout tabular, waveform-trace, and NWB 2.x export.
  (D) Bottom (full width): High-legibility live capture of the `Analyser` tab
      (`Spike Analysis` on canonical Trial 18) scrolled to generated
      parameter controls, overlaid with a vector single-AP zoom inset (`Thr`,
      `HW`, `Peak`, `fAHP`) and editorial callouts.
"""

import io
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import matplotlib
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "2")
matplotlib.use("Agg")
import matplotlib.image as mpimg  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
if str(SCRIPT_DIR.parent) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR.parent))
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from figure_01_panel_a import (  # noqa: E402
    CORAL,
    CORAL_SOFT,
    HAIRLINE,
    INK,
    OCHRE,
    OCHRE_SOFT,
    PANEL_A_XLIM,
    PANEL_A_YLIM,
    SAGE,
    SAGE_SOFT,
    SLATE,
    SLATE_SOFT,
    draw_panel_a,
    save_panel_a_svg,
)
from plot_utils import (  # noqa: E402
    ENEURO_TWO_COL_IN,
    PANEL_LABEL_SIZE,
    darken_hex_for_label,
    resolve_live_software_plot_styles,
    set_paper_styles,
)
from PySide6.QtCore import QBuffer, QIODevice, QLocale, Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QGroupBox,
    QHeaderView,
    QMessageBox,
    QSplitter,
)
from scipy.interpolate import CubicSpline  # noqa: E402

QMessageBox.information = lambda *a, **k: QMessageBox.StandardButton.Ok
QMessageBox.warning = lambda *a, **k: QMessageBox.StandardButton.Ok
QMessageBox.critical = lambda *a, **k: QMessageBox.StandardButton.Ok
QMessageBox.question = lambda *a, **k: QMessageBox.StandardButton.Yes

import synaptipy.core.analysis  # noqa: E402, F401
from synaptipy.application.gui.main_window import MainWindow  # noqa: E402
from synaptipy.application.session_manager import SessionManager  # noqa: E402
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine  # noqa: E402
from synaptipy.infrastructure.file_readers import NeoAdapter  # noqa: E402
from synaptipy.shared.plot_customization import get_plot_customization_manager  # noqa: E402
from synaptipy.shared.theme_manager import ThemeMode, apply_theme  # noqa: E402

SPIKING_SWEEP_0BASED = 17  # Canonical 1-based Trial 18
_OFFSCREEN_WIDGET_KEEPALIVE: List[Any] = []


def _pump(app: QApplication, n: int = 12) -> None:
    for _ in range(n):
        app.processEvents()


def _wait_explorer(app: QApplication, explorer, timeout_s: float = 15.0) -> None:
    _pump(app, 4)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and getattr(explorer, "_is_loading", False):
        app.processEvents()
        time.sleep(0.03)
    _pump(app, 20)


def _wait_tab_ready(app: QApplication, tab, timeout_s: float = 15.0) -> None:
    _pump(app, 4)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and tab is not None and not tab.isEnabled():
        _pump(app, 3)
        time.sleep(0.03)
    _pump(app, 15)


def _grab_to_numpy(widget) -> np.ndarray:
    pix = widget.grab()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.ReadWrite)
    pix.save(buf, "PNG")
    raw = bytes(buf.data())
    buf.close()
    return mpimg.imread(io.BytesIO(raw), format="png")


def _callout_badge(
    ax,
    xy_target: Tuple[float, float],
    xy_box: Tuple[float, float],
    text: str,
    color: str,
    soft: str,
    fs: float = 5.8,
) -> None:
    """Overlay a clean white-backed editorial callout label with crisp charcoal pointer arrow (no pastel pills)."""
    del color, soft
    ax.annotate(
        text,
        xy=xy_target,
        xycoords="axes fraction",
        xytext=xy_box,
        textcoords="axes fraction",
        fontsize=fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        bbox={
            "boxstyle": "square,pad=0.20",
            "facecolor": "#FFFFFF",
            "edgecolor": "#94A3B8",
            "linewidth": 0.55,
            "alpha": 0.95,
        },
        arrowprops={"arrowstyle": "-|>", "color": INK, "lw": 0.80, "shrinkA": 2, "shrinkB": 3},
        zorder=8,
    )


def _build_exporter_rows(data_dir: Path) -> List[Dict[str, Any]]:
    """Compute real multi-file, multi-module summary rows via BatchAnalysisEngine."""
    abf_19 = data_dir / "passive_step_current.abf"
    abf_21 = data_dir / "step_current_spiking.abf"
    abf_22 = data_dir / "optical_evoked_multichannel.abf"

    engine = BatchAnalysisEngine(max_workers=1)
    stamp = "14:30:00"
    rows: List[Dict[str, Any]] = []

    df_spk = engine.run_batch(
        [abf_21],
        [
            {
                "analysis": "spike_detection",
                "scope": "all_trials",
                "params": {"threshold": -20.0, "refractory_period": 0.002},
            }
        ],
    ).sort_values("trial_index")
    t18_metrics = df_spk.loc[df_spk["trial_index"] == SPIKING_SWEEP_0BASED].iloc[0].to_dict()
    rows.append(
        {
            "analysis_type": "Spike Detection",
            "source_file_name": abf_21.name,
            "data_source_used": "Trial",
            "trial_index_used": SPIKING_SWEEP_0BASED,
            "timestamp_saved": stamp,
            "metrics": t18_metrics,
        }
    )

    df_fi = engine.run_batch(
        [abf_21],
        [
            {
                "analysis": "excitability_analysis",
                "scope": "channel_set",
                "params": {"threshold": -20.0, "start_current": -40.0, "step_current": 20.0},
            }
        ],
    )
    rows.append(
        {
            "analysis_type": "F-I Excitability",
            "source_file_name": abf_21.name,
            "data_source_used": "All Trials (20)",
            "timestamp_saved": stamp,
            "metrics": df_fi.iloc[0].to_dict(),
        }
    )

    rec_19 = NeoAdapter().read_recording(abf_19)
    ch_19 = next(iter(rec_19.channels.values()))
    t_19 = ch_19.get_relative_time_vector(0)
    avg_19 = np.mean([ch_19.get_data(i) for i in range(ch_19.num_trials)], axis=0)
    sm_19 = np.convolve(avg_19, np.ones(40) / 40.0, mode="same")
    dv_19 = np.diff(sm_19)
    idx_on = 50 + int(np.argmin(dv_19[50:-50]))
    idx_off = idx_on + 200 + int(np.argmax(dv_19[idx_on + 200 : -50]))
    onset_s, offset_s = float(t_19[idx_on]), float(t_19[idx_off])

    passive_specs = [
        ("rmp_analysis", "Baseline (RMP)", {"baseline_start": 0.0, "baseline_end": max(0.02, onset_s - 0.01)}),
        ("rin_analysis", "Input Resistance", {"current_amplitude": -20.0, "auto_detect_pulse": True}),
        (
            "tau_analysis",
            "Membrane Tau",
            {"stim_start_time": onset_s, "stim_end_time": offset_s, "fit_duration": 0.06, "min_r_squared": 0.5},
        ),
    ]
    for aname, label, params in passive_specs:
        df_p = engine.run_batch([abf_19], [{"analysis": aname, "scope": "average", "params": params}])
        rows.append(
            {
                "analysis_type": label,
                "source_file_name": abf_19.name,
                "data_source_used": "Average (5)",
                "timestamp_saved": stamp,
                "metrics": df_p.iloc[0].to_dict(),
            }
        )

    df_ev = engine.run_batch(
        [abf_22],
        [
            {
                "analysis": "event_detection_threshold",
                "scope": "first_trial",
                "params": {"threshold": 2.0, "direction": "positive", "refractory_period": 0.005},
            }
        ],
        channel_filter=["0"],
    )
    rows.append(
        {
            "analysis_type": "Synaptic Events",
            "source_file_name": abf_22.name,
            "data_source_used": "Trial",
            "trial_index_used": 0,
            "timestamp_saved": stamp,
            "metrics": df_ev.iloc[0].to_dict(),
        }
    )
    return rows


def _set_explorer_splitters(explorer_tab, h_sizes: List[int], v_sizes: List[int]) -> int:
    """Apply horizontal and vertical splitter sizes on ExplorerTab and return center pane x-origin."""
    crop_x = int(explorer_tab.width() * 0.21)
    for sp in explorer_tab.findChildren(QSplitter):
        if sp.orientation() == Qt.Orientation.Horizontal and sp.count() == 3:
            sp.setSizes(h_sizes)
            crop_x = max(0, sp.widget(1).geometry().left() - 4)
        elif sp.orientation() == Qt.Orientation.Vertical and sp.count() == 2:
            sp.setSizes(v_sizes)
    return crop_x


def _trim_explorer_chrome(explorer_tab) -> None:
    """Hide secondary Explorer sub-controls so primary navigation and Analysis Set stay unclipped."""
    if getattr(explorer_tab, "preprocessing_widget", None) is not None:
        explorer_tab.preprocessing_widget.setVisible(False)
    for attr in ("avg_add_analysis_btn", "add_marked_trials_btn", "protocol_map_btn"):
        btn = getattr(explorer_tab, attr, None)
        if btn is not None:
            btn.setVisible(False)
    for gb in explorer_tab.findChildren(QGroupBox):
        if gb.title() in {"Zoom Controls", "Interactive Cursor"}:
            gb.setVisible(False)


def _capture_explorer_panel(app: QApplication, win: MainWindow, data_dir: Path) -> np.ndarray:
    """Capture Panel B: cropped Explorer view showing protocol-safe overlaid sweeps and right sidebar."""
    abf_19 = data_dir / "passive_step_current.abf"
    abf_21 = data_dir / "step_current_spiking.abf"
    file_list = [p for p in sorted(data_dir.glob("*")) if p.suffix.lower() in {".abf", ".wcp"}]
    idx_21 = file_list.index(abf_21)

    pcm = get_plot_customization_manager()
    orig_trial_op = pcm.defaults["single_trial"]["opacity"]
    pcm.defaults["single_trial"]["opacity"] = 58
    pcm._pen_cache.clear()

    try:
        win.resize(1240, 560)
        win.tab_widget.setCurrentIndex(0)
        _pump(app, 8)
        _set_explorer_splitters(win.explorer_tab, [250, 620, 350], [415, 95])
        _pump(app, 8)

        win.explorer_tab.load_recording_data(abf_21, file_list, idx_21)
        _wait_explorer(app, win.explorer_tab)

        SessionManager().selected_analysis_items = [
            {"path": abf_21, "target_type": "Recording", "trial_index": None},
            {"path": abf_19, "target_type": "Recording", "trial_index": None},
        ]
        _trim_explorer_chrome(win.explorer_tab)
        _set_explorer_splitters(win.explorer_tab, [240, 625, 355], [435, 75])
        _pump(app, 20)
        crop_x_logical = _set_explorer_splitters(win.explorer_tab, [240, 625, 355], [435, 75])

        full = _grab_to_numpy(win.explorer_tab)
        scale = full.shape[1] / max(float(win.explorer_tab.width()), 1.0)
        x0 = int(round(crop_x_logical * scale))
        return full[:, x0:]
    finally:
        pcm.defaults["single_trial"]["opacity"] = orig_trial_op
        pcm._pen_cache.clear()


def _capture_exporter_panel(
    app: QApplication, win: MainWindow, rows: List[Dict[str, Any]], target_aspect: float
) -> np.ndarray:
    """Capture Panel C: full-width unclipped Exporter summary table showing all 6 rows cleanly."""
    win.saved_analysis_results = rows
    win.tab_widget.setCurrentIndex(2)
    _pump(app, 12)

    sub_tab = win.exporter_tab.sub_tab_widget
    if sub_tab is not None and sub_tab.count() > 1:
        sub_tab.setCurrentIndex(1)
    win.exporter_tab._refresh_analysis_results()
    if win.exporter_tab.analysis_results_path_edit is not None:
        win.exporter_tab.analysis_results_path_edit.setText("results/visp_patch_clamp_summary.csv")

    tbl = win.exporter_tab.analysis_results_table
    if tbl is not None:
        tbl.setAlternatingRowColors(True)
        tbl.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tbl.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        vh = tbl.verticalHeader()
        if vh is not None:
            vh.setDefaultSectionSize(23)
        if tbl.columnCount() >= 6:
            tbl.setColumnHidden(4, True)  # Timestamp
            tbl.setColumnHidden(5, True)  # Verbose Details string
        tbl.setMinimumHeight(176)
        tbl.resizeColumnsToContents()
        hdr = tbl.horizontalHeader()
        if hdr is not None:
            hdr.setStretchLastSection(True)
            hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        tbl.selectRow(0)

    # Size sub_tab directly to target_aspect so zero right-edge or bottom buttons are clipped
    target_h = 492
    target_w = int(round(target_h * target_aspect))
    win.resize(target_w + 48, target_h + 150)
    if sub_tab is not None:
        sub_tab.setFixedSize(target_w, target_h)
    win.exporter_tab.update_state()
    _pump(app, 25)
    if tbl is not None:
        tbl.resizeColumnsToContents()
        _pump(app, 10)

    target_widget = sub_tab if sub_tab is not None else win.exporter_tab
    return _grab_to_numpy(target_widget)


def _select_trial_in_combobox(spike_tab, trial_idx_0based: int) -> None:
    ds_cb = getattr(spike_tab, "data_source_combobox", None)
    if ds_cb is None:
        return
    for i in range(ds_cb.count()):
        if ds_cb.itemData(i) == trial_idx_0based:
            ds_cb.setCurrentIndex(i)
            return


def _focus_spike_tab_controls(app: QApplication, spike_tab) -> None:
    """Run Spike Analysis on Trial 18 and focus left panel cleanly on generated Parameters."""
    if getattr(spike_tab, "preprocessing_widget", None) is not None:
        spike_tab.preprocessing_widget.setVisible(False)
    for sp in spike_tab.findChildren(QSplitter):
        if sp.orientation() == Qt.Orientation.Horizontal and sp.count() == 2:
            sp.setSizes([320, 910])
    _select_trial_in_combobox(spike_tab, SPIKING_SWEEP_0BASED)
    _pump(app, 15)
    if hasattr(spike_tab, "_trigger_analysis"):
        spike_tab._trigger_analysis()
        _pump(app, 25)
    for gb in spike_tab.findChildren(QGroupBox):
        if gb.title() in {"Interactive Cursor", "Results"}:
            gb.setVisible(False)
    _pump(app, 10)
    sa = getattr(spike_tab, "_left_scroll_area", None)
    pg_box = getattr(spike_tab, "_params_group", None)
    if sa is not None and pg_box is not None:
        sa.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sa.verticalScrollBar().setValue(max(0, pg_box.y() - 2))
        _pump(app, 15)


def _capture_analyser_panel(app: QApplication, win: MainWindow, data_dir: Path) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Capture Panel D and extract the exact live analysis result & PlotCustomizationManager styles."""
    win.resize(1260, 642)
    win.tab_widget.setCurrentIndex(1)
    _pump(app, 12)
    spike_tab = None
    for i in range(win.analyser_tab.sub_tab_widget.count()):
        if "Spike" in win.analyser_tab.sub_tab_widget.tabText(i):
            win.analyser_tab.sub_tab_widget.setCurrentIndex(i)
            spike_tab = win.analyser_tab.sub_tab_widget.widget(i)
            break
    _wait_tab_ready(app, spike_tab)
    live_ctx: Dict[str, Any] = {}
    if spike_tab is not None:
        _focus_spike_tab_controls(app, spike_tab)
        cur_plot = getattr(spike_tab, "_current_plot_data", None) or {}
        last_res = getattr(spike_tab, "_last_analysis_result", None) or {}
        metrics = last_res.get("metrics") if isinstance(last_res, dict) and "metrics" in last_res else last_res
        if cur_plot.get("time") is not None and cur_plot.get("data") is not None and isinstance(metrics, dict):
            live_ctx["time"] = np.asarray(cur_plot["time"], dtype=float).copy()
            live_ctx["data"] = np.asarray(cur_plot["data"], dtype=float).copy()
            live_ctx["metrics"] = dict(metrics)

    if not live_ctx:
        from synaptipy.core.analysis.registry import AnalysisRegistry

        rec = NeoAdapter().read_recording(data_dir / "step_current_spiking.abf")
        ch = next(iter(rec.channels.values()))
        t_arr = np.asarray(ch.get_relative_time_vector(SPIKING_SWEEP_0BASED), dtype=float)
        v_arr = np.asarray(ch.get_data(SPIKING_SWEEP_0BASED), dtype=float)
        res_obj = AnalysisRegistry.execute("spike_detection", v_arr, t_arr, ch.sampling_rate)
        live_ctx["time"] = t_arr
        live_ctx["data"] = v_arr
        live_ctx["metrics"] = dict(res_obj.metrics)

    live_ctx["styles"] = resolve_live_software_plot_styles(get_plot_customization_manager())
    return _grab_to_numpy(win.analyser_tab.sub_tab_widget), live_ctx


def _style_image_panel(ax, img: np.ndarray, aspect_mode: str = "equal") -> None:
    ax.imshow(img, interpolation="lanczos", aspect=aspect_mode)
    ax.set_xticks([])
    ax.set_yticks([])
    for sp in ax.spines.values():
        sp.set_visible(True)
        sp.set_edgecolor(HAIRLINE)
        sp.set_linewidth(0.75)


def _overlay_ap_loupe(ax_d, live_ctx: Dict[str, Any]) -> None:
    """Draw vector Single-AP Zoom Loupe from exact live GUI waveform, landmarks, and PlotCustomizationManager."""
    import matplotlib.colors as mcolors

    t_full = live_ctx["time"]
    v_full = live_ctx["data"]
    metrics = live_ctx["metrics"]
    st = live_ctx["styles"]

    t_thr_s = float(metrics["_threshold_times"][0])
    v_thr = float(metrics["_plot_threshold_voltages"][0])
    t_pk_s = float(metrics["spike_times"][0])
    v_pk = float(metrics["_plot_spike_voltages"][0])
    t_ahp_s = float(metrics["_ahp_times"][0])
    v_ahp = float(metrics["_plot_ahp_voltages"][0])
    v_detect = float(metrics.get("_plot_threshold", metrics.get("threshold", -20.0)))

    t_origin_s = t_thr_s - 0.0018
    t_end_s = t_origin_s + 0.0079
    win_mask = (t_full >= t_origin_s - 0.0006) & (t_full <= t_end_s + 0.0006)
    cs = CubicSpline(t_full[win_mask], v_full[win_mask])
    t_fine_s = np.linspace(t_origin_s - 0.0002, t_end_s - 0.0002, 1200)
    v_fine = cs(t_fine_s)
    t_ms = (t_fine_s - t_origin_s) * 1000.0

    def _to_ms(ts):
        return (np.asarray(ts, dtype=float) - t_origin_s) * 1000.0

    # Exact FWHM half-width crossings matching single_spike.calculate_spike_features
    v_half = 0.5 * (v_thr + v_pk)
    up_mask = (t_fine_s >= t_thr_s) & (t_fine_s <= t_pk_s)
    dn_mask = (t_fine_s >= t_pk_s) & (t_fine_s <= t_ahp_s)
    t_hw1_ms = float(np.interp(v_half, v_fine[up_mask], t_ms[up_mask]))
    t_hw2_ms = float(np.interp(v_half, v_fine[dn_mask][::-1], t_ms[dn_mask][::-1]))

    loupe = ax_d.inset_axes([0.755, 0.36, 0.200, 0.44])
    loupe.set_facecolor("#FFFFFF")

    # 1. Live AUC shaded area (_event_int_x[0], _event_int_y[0], _event_int_base[0]) from PlotCustomizationManager
    int_x_list = metrics.get("_event_int_x") or []
    int_y_list = metrics.get("_event_int_y") or []
    int_b_list = metrics.get("_event_int_base") or []
    if len(int_x_list) > 0 and len(int_y_list) > 0:
        ix_s = np.asarray(int_x_list[0], dtype=float)
        ib_v = np.asarray(int_b_list[0], dtype=float) if len(int_b_list) > 0 else np.full_like(ix_s, v_thr)
        ix_fine_s = np.linspace(float(ix_s[0]), float(ix_s[-1]), 300)
        ib_fine = np.interp(ix_fine_s, ix_s, ib_v)
        loupe.fill_between(
            _to_ms(ix_fine_s),
            ib_fine,
            cs(ix_fine_s),
            facecolor=st["auc_fill_color"],
            alpha=st["auc_fill_alpha"],
            edgecolor="none",
            zorder=2.2,
        )

    # 2. Live detection voltage threshold line (-20 mV red dashed hline in main plot)
    loupe.axhline(
        v_detect,
        color=st["spike_hline_color"],
        linestyle=st["spike_hline_ls"],
        alpha=st["hv_line_alpha"],
        linewidth=0.85,
        zorder=2.4,
    )

    # 3. Live single_trial raw trace color (#377eb8) + trace_overlay analyzed window highlight (#ff7f0e)
    loupe.plot(t_ms, v_fine, color=st["single_trial_color"], linewidth=1.05, zorder=3.0)
    w_starts = metrics.get("_event_window_starts_s") or []
    w_ends = metrics.get("_event_window_ends_s") or []
    if len(w_starts) > 0 and len(w_ends) > 0:
        ov_s = np.linspace(max(t_origin_s, float(w_starts[0])), min(t_end_s, float(w_ends[0])), 400)
        loupe.plot(
            _to_ms(ov_s),
            cs(ov_s),
            color=st["trace_overlay_color"],
            alpha=st["trace_overlay_alpha"],
            linewidth=2.0,
            zorder=3.4,
        )

    # 4. Half-width chord (live baseline_overlay color #2ca02c) and threshold onset reference
    loupe.plot(
        [0.15, float(_to_ms(t_thr_s))], [v_thr, v_thr], color=st["thr_color"], linestyle=":", linewidth=0.75, zorder=2.8
    )
    loupe.plot([t_hw1_ms, t_hw2_ms], [v_half, v_half], color=st["baseline_overlay_color"], linewidth=1.25, zorder=4.0)

    # 5. Live @AnalysisRegistry("spike_detection") markers (exact symbols, colors, alpha, and #222222 outlines)
    loupe.scatter(
        [float(_to_ms(t_thr_s))],
        [v_thr],
        facecolors=[st["thr_color"]],
        edgecolors=[st["marker_edge"]],
        marker=st["thr_symbol"],
        s=18,
        linewidths=0.6,
        zorder=5.2,
    )
    loupe.scatter(
        [float(_to_ms(t_pk_s))],
        [v_pk],
        facecolors=[mcolors.to_rgba(st["peak_color"], st["peak_alpha"])],
        edgecolors=[st["marker_edge"]],
        marker=st["peak_symbol"],
        s=22,
        linewidths=0.6,
        zorder=5.3,
    )
    loupe.scatter(
        [float(_to_ms(t_ahp_s))],
        [v_ahp],
        facecolors=[st["ahp_color"]],
        edgecolors=[st["marker_edge"]],
        marker=st["ahp_symbol"],
        s=18,
        linewidths=0.6,
        zorder=5.2,
    )
    loupe.set_xlim(-0.2, 7.7)
    loupe.set_ylim(-74.0, 52.0)

    # Labels dynamically derived from live software marker/overlay hues
    loupe.text(
        float(_to_ms(t_thr_s)) - 0.22,
        v_thr + 5.0,
        "Thr",
        fontsize=4.6,
        fontweight="bold",
        color=darken_hex_for_label(st["thr_color"]),
        ha="right",
    )
    loupe.text(
        float(_to_ms(t_pk_s)) - 0.26,
        v_pk - 1.5,
        "Peak",
        fontsize=4.6,
        fontweight="bold",
        color=darken_hex_for_label(st["peak_color"]),
        ha="right",
    )
    loupe.text(
        t_hw2_ms + 0.20,
        v_half + 1.0,
        "HW",
        fontsize=4.6,
        fontweight="bold",
        color=darken_hex_for_label(st["baseline_overlay_color"]),
        ha="left",
        va="center",
    )
    loupe.text(
        float(_to_ms(t_ahp_s)),
        v_ahp - 6.5,
        "AHP",
        fontsize=4.6,
        fontweight="bold",
        color=darken_hex_for_label(st["ahp_color"]),
        ha="center",
        va="top",
    )

    # Miniature 1 ms / 20 mV calibration scale bar placed in open upper-right whitespace above -20 mV line
    loupe.plot([6.05, 7.05], [0.0, 0.0], color=INK, linewidth=0.95)
    loupe.plot([6.05, 6.05], [0.0, 20.0], color=INK, linewidth=0.95)
    loupe.text(6.55, -3.2, "1 ms", fontsize=4.6, ha="center", va="top", color=INK)
    loupe.text(5.85, 10.0, "20 mV", fontsize=4.6, ha="right", va="center", color=INK)
    loupe.text(
        0.96,
        0.94,
        "Single-AP zoom",
        transform=loupe.transAxes,
        fontsize=5.0,
        fontweight="bold",
        color=INK,
        ha="right",
        va="top",
    )

    loupe.set_xticks([])
    loupe.set_yticks([])
    for sp in loupe.spines.values():
        sp.set_visible(True)
        sp.set_edgecolor("#475569")
        sp.set_linewidth(0.75)


def build_figure_01() -> None:
    """Capture live cropped GUI regions and compose Figure 1 (PNG 600 DPI + SVG)."""
    os.environ["HOME"] = "/tmp/alternative_options_audit/fig1_build_home"
    os.makedirs("/tmp/alternative_options_audit/fig1_build_home", exist_ok=True)

    # Enforce dot decimal separators across all Qt spinboxes regardless of host OS locale
    QLocale.setDefault(QLocale.c())
    app = QApplication.instance() or QApplication(sys.argv)
    apply_theme(ThemeMode.LIGHT)
    fnt = app.font()
    fnt.setPointSize(11)
    app.setFont(fnt)

    data_dir = REPO_ROOT / "examples" / "data"
    out_dir = REPO_ROOT / "paper" / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    save_panel_a_svg(out_dir / "figure_01_panel_a.svg")

    MainWindow._offer_session_restore = lambda self: None
    MainWindow._show_demo_download_banner = lambda self: None
    MainWindow._check_for_updates_manual = lambda self: None

    rows = _build_exporter_rows(data_dir)
    win = MainWindow()
    win.show()
    _pump(app, 15)

    img_b = _capture_explorer_panel(app, win, data_dir)
    aspect_b = img_b.shape[1] / float(img_b.shape[0])
    img_c = _capture_exporter_panel(app, win, rows, target_aspect=aspect_b)
    img_d, live_spike_ctx = _capture_analyser_panel(app, win, data_dir)

    win.hide()
    _OFFSCREEN_WIDGET_KEEPALIVE.append(win)
    _pump(app, 5)

    set_paper_styles()
    plt.rcParams["svg.fonttype"] = "none"

    # Analytical full two-column geometry (exact 6.93 in = 4158 px width, zero aspect distortion)
    w_fig_in = ENEURO_TWO_COL_IN
    pad_x_in = 0.05
    w_content_in = w_fig_in - 2.0 * pad_x_in

    ar_a = (PANEL_A_XLIM[1] - PANEL_A_XLIM[0]) / (PANEL_A_YLIM[1] - PANEL_A_YLIM[0])
    h_a_in = w_content_in / ar_a

    gap_bc_in = 0.14
    w_half_in = (w_content_in - gap_bc_in) / 2.0
    h_bc_in = w_half_in / aspect_b

    aspect_d = img_d.shape[1] / float(img_d.shape[0])
    h_d_in = w_content_in / aspect_d

    bot_pad_in = 0.05
    row_gap_in = 0.24
    top_pad_in = 0.21
    h_fig_in = bot_pad_in + h_d_in + row_gap_in + h_bc_in + row_gap_in + h_a_in + top_pad_in

    y_d_in = bot_pad_in
    y_bc_in = y_d_in + h_d_in + row_gap_in
    y_a_in = y_bc_in + h_bc_in + row_gap_in
    x_c_in = pad_x_in + w_half_in + gap_bc_in

    fig = plt.figure(figsize=(w_fig_in, h_fig_in), facecolor="white")

    def _place_label(letter: str, x_in: float, y_top_in: float) -> None:
        fig.text(
            x_in / w_fig_in,
            (y_top_in + 0.032) / h_fig_in,
            letter,
            fontsize=PANEL_LABEL_SIZE,
            fontweight="bold",
            color="#000000",
            ha="left",
            va="bottom",
        )

    # Panel A (Top, full two-column width)
    ax_a = fig.add_axes([pad_x_in / w_fig_in, y_a_in / h_fig_in, w_content_in / w_fig_in, h_a_in / h_fig_in])
    draw_panel_a(ax_a, font_scale=1.12)
    _place_label("A", pad_x_in, y_a_in + h_a_in)

    # Panel B (Middle-Left: Explorer)
    ax_b = fig.add_axes([pad_x_in / w_fig_in, y_bc_in / h_fig_in, w_half_in / w_fig_in, h_bc_in / h_fig_in])
    _style_image_panel(ax_b, img_b, aspect_mode="auto")
    _callout_badge(ax_b, (0.33, 0.77), (0.455, 0.83), "Overlaid\nspiking sweeps", SLATE, SLATE_SOFT, fs=5.4)
    _callout_badge(ax_b, (0.27, 0.43), (0.455, 0.57), "Subthreshold\ncurrent steps", INK, SLATE_SOFT, fs=5.4)
    _callout_badge(ax_b, (0.82, 0.24), (0.82, 0.44), "Multi-file Analysis Set", SAGE, SAGE_SOFT, fs=5.5)
    _place_label("B", pad_x_in, y_bc_in + h_bc_in)

    # Panel C (Middle-Right: Exporter, aspect-matched to Panel B so top, bottom & outer right edges align flush)
    ax_c = fig.add_axes([x_c_in / w_fig_in, y_bc_in / h_fig_in, w_half_in / w_fig_in, h_bc_in / h_fig_in])
    _style_image_panel(ax_c, img_c, aspect_mode="auto")
    _callout_badge(ax_c, (0.585, 0.955), (0.805, 0.945), "NWB 2.x, Tables & Traces", OCHRE, OCHRE_SOFT, fs=5.3)
    _callout_badge(ax_c, (0.49, 0.50), (0.49, 0.62), "Batch summary table", SAGE, SAGE_SOFT, fs=5.5)
    _place_label("C", x_c_in, y_bc_in + h_bc_in)

    # Panel D (Bottom, full two-column width: Analyser on Trial 18 + Single-AP Zoom Loupe)
    ax_d = fig.add_axes([pad_x_in / w_fig_in, y_d_in / h_fig_in, w_content_in / w_fig_in, h_d_in / h_fig_in])
    _style_image_panel(ax_d, img_d, aspect_mode="auto")
    _callout_badge(ax_d, (0.275, 0.76), (0.43, 0.90), "Generated parameter controls", SLATE, SLATE_SOFT, fs=6.0)
    _callout_badge(ax_d, (0.62, 0.77), (0.78, 0.90), "Detected AP peaks & thresholds", CORAL, CORAL_SOFT, fs=6.0)
    _overlay_ap_loupe(ax_d, live_spike_ctx)
    _place_label("D", pad_x_in, y_d_in + h_d_in)

    final_png = out_dir / "figure_01.png"
    final_svg = out_dir / "figure_01.svg"
    fig.savefig(final_png, dpi=600, facecolor="white")
    fig.savefig(final_svg, dpi=600, facecolor="white")
    plt.close(fig)
    print(f"Saved {final_png} and {final_svg}")


if __name__ == "__main__":
    build_figure_01()
    sys.stdout.flush()
    sys.stderr.flush()
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        os._exit(0)
