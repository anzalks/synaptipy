"""Generate composite Figure 1 (Vector Architecture Panel A + Populated GUI Panels B-D)."""

import os
import sys
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "2")

import matplotlib

matplotlib.use("Agg")
import matplotlib.image as mpimg
import matplotlib.pyplot as plt

# Add parent scripts directory to path to import plot_utils
sys.path.append(str(Path(__file__).resolve().parent.parent))
from figure_01_panel_a import draw_panel_a, save_panel_a_svg  # noqa: E402
from plot_utils import (  # noqa: E402
    ENEURO_TWO_COL_IN,
    add_panel_label,
    set_paper_styles,
)

repo_root = Path(__file__).resolve().parent.parent.parent.parent
sys.path.insert(0, str(repo_root / "src"))

from PySide6.QtWidgets import QApplication, QHeaderView, QMessageBox  # noqa: E402

# Suppress modal dialogs during automated offscreen GUI capture
QMessageBox.information = lambda *args, **kwargs: QMessageBox.StandardButton.Ok
QMessageBox.warning = lambda *args, **kwargs: QMessageBox.StandardButton.Ok
QMessageBox.critical = lambda *args, **kwargs: QMessageBox.StandardButton.Ok
QMessageBox.question = lambda *args, **kwargs: QMessageBox.StandardButton.Yes

import synaptipy.core.analysis  # noqa: E402, F401
from synaptipy.application.gui.main_window import MainWindow  # noqa: E402
from synaptipy.application.session_manager import SessionManager  # noqa: E402
from synaptipy.shared.theme_manager import ThemeMode, apply_theme  # noqa: E402


def _pump(app: QApplication, n: int = 10) -> None:
    for _ in range(n):
        app.processEvents()


def _wait_explorer(app: QApplication, explorer, timeout_s: float = 15.0) -> None:
    _pump(app, 4)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if not getattr(explorer, "_is_loading", False):
            break
        time.sleep(0.03)
    _pump(app, 20)


def _wait_tab_ready(app: QApplication, tab, timeout_s: float = 15.0) -> None:
    _pump(app, 4)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if tab is not None and tab.isEnabled():
            break
        time.sleep(0.03)
    _pump(app, 15)


def _populate_exporter_summary_rows(win: MainWindow, spike_tab=None) -> None:
    """Populate MainWindow.saved_analysis_results with real multi-module analysis outputs."""
    import numpy as np

    from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
    from synaptipy.infrastructure.file_readers import NeoAdapter

    data_dir = repo_root / "examples" / "data"
    abf_19 = data_dir / "2023_04_11_0019.abf"
    abf_21 = data_dir / "2023_04_11_0021.abf"
    abf_22 = data_dir / "2023_04_11_0022.abf"

    engine = BatchAnalysisEngine(max_workers=1)
    stamp = datetime(2026, 11, 25, 14, 30, 0).isoformat()
    rows = []

    # 1. Use the exact Trial 15 spike result computed in Panel C (or run directly on trial 14)
    last_spk = getattr(spike_tab, "_last_analysis_result", None) if spike_tab is not None else None
    if isinstance(last_spk, dict) and last_spk:
        rows.append(
            {
                "analysis_type": "Spike Detection",
                "source_file_name": abf_21.name,
                "data_source_used": "Trial",
                "trial_index_used": 14,
                "timestamp_saved": stamp,
                "metrics": last_spk.get("metrics", last_spk),
            }
        )
    elif abf_21.exists():
        df_spk = engine.run_batch(
            [abf_21],
            [
                {
                    "analysis": "spike_detection",
                    "scope": "all_trials",
                    "params": {"threshold": -20.0, "refractory_period": 0.002},
                }
            ],
        )
        if len(df_spk) > 14:
            rows.append(
                {
                    "analysis_type": "Spike Detection",
                    "source_file_name": abf_21.name,
                    "data_source_used": "Trial",
                    "trial_index_used": 14,
                    "timestamp_saved": stamp,
                    "metrics": df_spk.iloc[14].to_dict(),
                }
            )

    if abf_21.exists():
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
        if not df_fi.empty:
            rows.append(
                {
                    "analysis_type": "F-I Curve (Excitability)",
                    "source_file_name": abf_21.name,
                    "data_source_used": "All Trials (20)",
                    "timestamp_saved": stamp,
                    "metrics": df_fi.iloc[0].to_dict(),
                }
            )

    if abf_19.exists():
        # Detect exact hyperpolarizing step onset on 0019 average trace so Tau & Sag windows align cleanly
        rec_19 = NeoAdapter().read_recording(abf_19)
        ch_19 = next(iter(rec_19.channels.values()))
        t_19 = ch_19.get_relative_time_vector(0)
        avg_19 = np.mean([ch_19.get_data(i) for i in range(ch_19.num_trials)], axis=0)
        dv_19 = np.diff(avg_19)
        onset_s = float(t_19[int(np.argmin(dv_19))])
        offset_s = float(t_19[int(np.argmin(dv_19)) + int(np.argmax(dv_19[int(np.argmin(dv_19)) :]))])

        for aname, label, params in [
            ("rmp_analysis", "Baseline (RMP)", {"baseline_start": 0.0, "baseline_end": max(0.02, onset_s - 0.01)}),
            ("rin_analysis", "Input Resistance", {"current_amplitude": -20.0, "auto_detect_pulse": True}),
            (
                "tau_analysis",
                "Tau (Time Constant)",
                {"stim_start_time": onset_s, "stim_end_time": offset_s, "fit_duration": 0.06, "min_r_squared": 0.5},
            ),
        ]:
            df_p = engine.run_batch([abf_19], [{"analysis": aname, "scope": "average", "params": params}])
            if not df_p.empty:
                rows.append(
                    {
                        "analysis_type": label,
                        "source_file_name": abf_19.name,
                        "data_source_used": "Average Trace",
                        "timestamp_saved": stamp,
                        "metrics": df_p.iloc[0].to_dict(),
                    }
                )

    if abf_22.exists():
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
        if not df_ev.empty:
            rows.append(
                {
                    "analysis_type": "Synaptic Event Detection",
                    "source_file_name": abf_22.name,
                    "data_source_used": "Trial",
                    "trial_index_used": 0,
                    "timestamp_saved": stamp,
                    "metrics": df_ev.iloc[0].to_dict(),
                }
            )

    win.saved_analysis_results = rows


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    apply_theme(ThemeMode.LIGHT)

    data_dir = repo_root / "examples" / "data"
    abf_19 = data_dir / "2023_04_11_0019.abf"
    abf_21 = data_dir / "2023_04_11_0021.abf"
    file_list = [p for p in sorted(data_dir.glob("*")) if p.suffix.lower() in {".abf", ".wcp"}]
    idx_21 = file_list.index(abf_21) if abf_21 in file_list else 0

    out_dir = repo_root / "paper" / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    save_panel_a_svg(out_dir / "figure_01_panel_a.svg")

    MainWindow._offer_session_restore = lambda self: None
    MainWindow._show_demo_download_banner = lambda self: None
    MainWindow._check_for_updates_manual = lambda self: None

    win = MainWindow()
    win.resize(1080, 700)
    win.show()
    _pump(app, 15)

    sm = SessionManager()

    # ------------------------------------------------------------------
    # PANEL B: Data Explorer with multi-sweep traces + populated Analysis Set
    # ------------------------------------------------------------------
    print(f"Loading Explorer recording: {abf_21}")
    win.tab_widget.setCurrentIndex(0)
    _pump(app, 5)
    win.explorer_tab.load_recording_data(abf_21, file_list, idx_21)
    _wait_explorer(app, win.explorer_tab)

    # Populate Analysis Set so Explorer sidebar & Analyser tab both show active items
    analysis_items = [{"path": abf_21, "target_type": "Recording", "trial_index": None}]
    if abf_19.exists():
        analysis_items.append({"path": abf_19, "target_type": "Recording", "trial_index": None})
    sm.selected_analysis_items = analysis_items
    if hasattr(win.explorer_tab, "sidebar") and hasattr(win.explorer_tab.sidebar, "analysis_set_list"):
        lw = win.explorer_tab.sidebar.analysis_set_list
        lw.clear()
        for it in analysis_items:
            lw.addItem(f"{it['path'].name} [Recording]")
        if hasattr(win.explorer_tab.sidebar, "set_count_label"):
            win.explorer_tab.sidebar.set_count_label.setText(f"Analysis Set: {len(analysis_items)} items")
    model = win.explorer_tab.sidebar.project_tree.model()
    if model is not None and model.rowCount() > 0:
        win.explorer_tab.sidebar.project_tree.expand(model.index(0, 0))
    _pump(app, 20)

    img_b_path = out_dir / "temp_b.png"
    win.explorer_tab.grab().save(str(img_b_path), "PNG")

    # ------------------------------------------------------------------
    # PANEL C: Interactive Analyser with Spike Analysis trace, peaks & results
    # ------------------------------------------------------------------
    win.tab_widget.setCurrentIndex(1)
    _pump(app, 10)
    spike_tab = None
    for i in range(win.analyser_tab.sub_tab_widget.count()):
        if "Spike" in win.analyser_tab.sub_tab_widget.tabText(i):
            win.analyser_tab.sub_tab_widget.setCurrentIndex(i)
            spike_tab = win.analyser_tab.sub_tab_widget.widget(i)
            break
    _wait_tab_ready(app, spike_tab)

    if spike_tab is not None:
        # Select a clean spiking sweep (Trial 15 -> 0-based index 14) so AP markers & threshold are crisp
        ds_cb = getattr(spike_tab, "data_source_combobox", None)
        if ds_cb is not None:
            for i in range(ds_cb.count()):
                if ds_cb.itemData(i) == 14:
                    ds_cb.setCurrentIndex(i)
                    break
        _pump(app, 15)
        if hasattr(spike_tab, "_trigger_analysis"):
            spike_tab._trigger_analysis()
        _wait_tab_ready(app, spike_tab)
        _pump(app, 25)

    img_c_path = out_dir / "temp_c.png"
    win.analyser_tab.grab().save(str(img_c_path), "PNG")

    # ------------------------------------------------------------------
    # PANEL D: Data Exporter showing populated Summary Results table
    # ------------------------------------------------------------------
    _populate_exporter_summary_rows(win, spike_tab=spike_tab)
    win.tab_widget.setCurrentIndex(2)
    _pump(app, 15)
    if win.exporter_tab.sub_tab_widget is not None and win.exporter_tab.sub_tab_widget.count() > 1:
        win.exporter_tab.sub_tab_widget.setCurrentIndex(1)  # "Export Analysis Results"
    win.exporter_tab._refresh_analysis_results()
    if win.exporter_tab.analysis_results_path_edit is not None:
        win.exporter_tab.analysis_results_path_edit.setText("results/visp_patch_clamp_summary.csv")
    tbl = win.exporter_tab.analysis_results_table
    if tbl is not None:
        tbl.setAlternatingRowColors(True)
        tbl.resizeColumnsToContents()
        hdr = tbl.horizontalHeader()
        if hdr is not None:
            hdr.setStretchLastSection(True)
            hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        tbl.selectRow(0)
    win.exporter_tab.update_state()
    _pump(app, 20)

    img_d_path = out_dir / "temp_d.png"
    win.exporter_tab.grab().save(str(img_d_path), "PNG")

    print("UI grabs complete. Composing Figure 1 (vector Panel A + HiDPI Panels B-D)...")

    set_paper_styles()
    plt.rcParams["svg.fonttype"] = "none"

    img_b = mpimg.imread(str(img_b_path))
    img_c = mpimg.imread(str(img_c_path))
    img_d = mpimg.imread(str(img_d_path))

    # Classic 4-pane (2x2) two-column layout:
    # A (top-left)  | B (top-right)
    # C (bot-left)  | D (bot-right)
    fig = plt.figure(figsize=(ENEURO_TWO_COL_IN, 4.75))
    gs = fig.add_gridspec(
        2,
        2,
        height_ratios=[1.0, 1.0],
        width_ratios=[1.0, 1.0],
        wspace=0.055,
        hspace=0.095,
    )

    def _frame_screenshot(ax, img, label):
        ax.imshow(img, interpolation="lanczos")
        ax.set_anchor("N")
        ax.set_xticks([])
        ax.set_yticks([])
        for sp in ax.spines.values():
            sp.set_visible(True)
            sp.set_edgecolor("#CBD5E1")
            sp.set_linewidth(0.5)
        add_panel_label(ax, label, x=-0.045, y=1.02)

    # Panel A: Vector architecture schematic in top-left quadrant (matched 0.648 aspect ratio)
    ax1 = fig.add_subplot(gs[0, 0])
    draw_panel_a(ax1, font_scale=0.80)
    add_panel_label(ax1, "A", x=-0.045, y=1.02)

    # Panels B-D: Populated GUI views (descriptions belong in Figure 1 legend per eNeuro style)
    ax2 = fig.add_subplot(gs[0, 1])
    _frame_screenshot(ax2, img_b, "B")

    ax3 = fig.add_subplot(gs[1, 0])
    _frame_screenshot(ax3, img_c, "C")

    ax4 = fig.add_subplot(gs[1, 1])
    _frame_screenshot(ax4, img_d, "D")

    final_path = out_dir / "figure_01.png"
    vector_path = out_dir / "figure_01.svg"
    fig.savefig(final_path, dpi=600, bbox_inches="tight", facecolor="white")
    fig.savefig(vector_path, dpi=600, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"Figure 1 saved to {final_path} and {vector_path}")

    for temp_img in (img_b_path, img_c_path, img_d_path):
        temp_img.unlink(missing_ok=True)

    win.close()
    _pump(app, 5)


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    sys.stderr.flush()
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        os._exit(0)
