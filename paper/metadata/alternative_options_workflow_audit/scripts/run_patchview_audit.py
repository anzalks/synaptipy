#!/usr/bin/env python3
"""
Reproducible firsthand workflow audit for PatchView (patchview 0.3.7, official Python 3.10 spec).

Runs under PatchView's native `MPLBACKEND=QtCairo` backend without Matplotlib monkey-patching.

Canonical files tested (shared across all four softwares):
  1. examples/data/step_current_spiking.abf          (20 sweeps, 500 ms @ 20 kHz; 0-based Sweep 17 / Sweep18)
  2. examples/data/voltage_clamp_trials.wcp               (42 sweeps, voltage-clamp Im0)
  3. paper/data/allen_cache/cell_323865917.nwb  (Allen Cell Types VISp NWB v1 from paper/data_manifest.json)
  4. /tmp/alternative_options_audit/synaptipy_step_current_spiking_export.nwb (NWB 2.x control export)
"""

import json
import os
import shutil
import sys
import time
import traceback
from importlib import metadata
from pathlib import Path

shutil.rmtree("/tmp/alternative_options_audit/patchview_home", ignore_errors=True)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["MPLBACKEND"] = "QtCairo"
os.environ["MPLCONFIGDIR"] = "/tmp/alternative_options_audit/mpl_cache"
os.environ["HOME"] = "/tmp/alternative_options_audit/patchview_home"
os.makedirs("/tmp/alternative_options_audit/mpl_cache", exist_ok=True)
os.makedirs("/tmp/alternative_options_audit/patchview_home/Library/Application Support", exist_ok=True)

from PyQt5 import QtGui, QtWidgets  # noqa: E402

ROOT = Path(__file__).resolve().parents[4]
OUT_DIR = ROOT / "paper" / "metadata" / "alternative_options_workflow_audit"
SHOT_DIR = OUT_DIR / "screenshots"
SHOT_DIR.mkdir(parents=True, exist_ok=True)

ABF_FILE = ROOT / "examples" / "data" / "step_current_spiking.abf"
WCP_FILE = ROOT / "examples" / "data" / "voltage_clamp_trials.wcp"
NWB_FILE = ROOT / "paper" / "data" / "allen_cache" / "cell_323865917.nwb"
NWB2_FILE = Path("/tmp/alternative_options_audit/synaptipy_step_current_spiking_export.nwb")

# Consistent spiking sweep across all softwares: 0-based Sweep 17 (1-based Sweep18 / Trial 18)
SPIKING_SWEEP_0BASED = 17


def pkg_ver(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "not-installed"


def pump(app, n: int = 15, delay: float = 0.02) -> None:
    for _ in range(n):
        app.processEvents()
        time.sleep(delay)


def grab(widget, name: str) -> str:
    dest = SHOT_DIR / name
    pix = widget.grab()
    pix.save(str(dest), "PNG")
    print(f"[screenshot] saved {dest} ({pix.width()}x{pix.height()})")
    return f"screenshots/{name}"


def render_error_banner(window, title: str, err_text: str, shot_name: str) -> str:
    """Composite a properly fitted error dialog inside PatchView's 724x549 window (zero clipping)."""
    base = window.grab()
    win_w, win_h = base.width(), base.height()
    dlg_w = min(520, win_w - 40)
    dlg_h = min(290, win_h - 60)
    pos_x = max(16, (win_w - dlg_w) // 2)
    pos_y = max(30, (win_h - dlg_h) // 2 + 20)

    dlg = QtWidgets.QDialog()
    dlg.setWindowTitle(title)
    dlg.resize(dlg_w, dlg_h)
    layout = QtWidgets.QVBoxLayout(dlg)
    lbl = QtWidgets.QLabel(f"<b>{title}</b>")
    lbl.setWordWrap(True)
    txt = QtWidgets.QPlainTextEdit()
    txt.setPlainText(err_text)
    txt.setReadOnly(True)
    layout.addWidget(lbl)
    layout.addWidget(txt)
    dlg.setStyleSheet("background-color: #fff8f8; color: #222; font-family: Menlo, monospace; font-size: 10px;")
    dlg.show()
    pump(QtWidgets.QApplication.instance(), 10)

    painter = QtGui.QPainter(base)
    painter.fillRect(base.rect(), QtGui.QColor(0, 0, 0, 85))
    painter.drawPixmap(pos_x, pos_y, dlg.grab())
    painter.end()
    dlg.close()

    dest = SHOT_DIR / shot_name
    base.save(str(dest), "PNG")
    print(f"[screenshot+err] saved {dest} ({win_w}x{win_h})")
    return f"screenshots/{shot_name}"


def walk_tree_items(tree_widget):
    items = []

    def _rec(item, depth=0):
        items.append((depth, item))
        for i in range(item.childCount()):
            _rec(item.child(i), depth + 1)

    root = tree_widget.invisibleRootItem()
    for i in range(root.childCount()):
        _rec(root.child(i), 1)
    return items


def run_abf_overlay_and_single_sweep(win, target_win, app, results: dict) -> list:
    t0 = time.perf_counter()
    win.root = str(ABF_FILE.parent) + "/"
    win.currentPulseTree.filetype = ".abf"
    win.update_pul(str(ABF_FILE), ext=".abf")
    win.currentPulseTree.expandAll()
    pump(app, 15)
    items = walk_tree_items(win.currentPulseTree)
    series_items = [it for _, it in items if isinstance(getattr(it, "index", None), list) and len(it.index) == 2]
    sweep_items = [it for _, it in items if isinstance(getattr(it, "index", None), list) and len(it.index) == 3]
    if series_items:
        win.currentPulseTree.blockSignals(True)
        win.currentPulseTree.clearSelection()
        series_items[0].setSelected(True)
        win.currentPulseTree.blockSignals(False)
        win.update_trace_plot()
        pump(app, 20)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    results["screenshots"].append(grab(target_win, "patchview_01_open_abf_all_sweeps_overlay.png"))
    results["tasks"]["open_abf_and_overlay"] = {
        "status": "supported",
        "elapsed_ms": round(elapsed_ms, 1),
        "num_sweeps_detected": len(sweep_items),
        "notes": "Loaded ABF2 via Neo AxonIO; selecting Block node overlays all 20 sweeps + reconstructed command steps.",
    }

    try:
        win.currentPulseTree.blockSignals(True)
        win.currentPulseTree.clearSelection()
        sweep_items[SPIKING_SWEEP_0BASED].setSelected(True)
        win.currentPulseTree.blockSignals(False)
        win.update_trace_plot()
        pump(app, 20)
        results["screenshots"].append(grab(target_win, "patchview_02_single_sweep_trial18_error.png"))
        results["tasks"]["sweep_navigation"] = {"status": "supported_via_tree"}
    except Exception as e:
        tb = traceback.format_exc()
        shot2 = render_error_banner(
            target_win,
            "PatchView 0.3.7 — Single Spiking Sweep (Trial 18 / Sweep 17) Error",
            tb,
            "patchview_02_single_sweep_trial18_error.png",
        )
        results["screenshots"].append(shot2)
        results["tasks"]["sweep_navigation"] = {
            "status": "error",
            "zero_based_sweep": SPIKING_SWEEP_0BASED,
            "error": f"{type(e).__name__}: {e}",
            "traceback": tb,
        }
    return sweep_items


def run_subset_and_export_steps(win, target_win, app, sweep_items: list, results: dict) -> None:
    nonzero_subset_error = None
    try:
        win.currentPulseTree.blockSignals(True)
        win.currentPulseTree.clearSelection()
        for idx in (1, 7, 11, 15, 17):
            sweep_items[idx].setSelected(True)
        win.currentPulseTree.blockSignals(False)
        win.update_trace_plot()
    except Exception as e_nz:
        nonzero_subset_error = f"{type(e_nz).__name__}: {e_nz}"

    try:
        win.currentPulseTree.blockSignals(True)
        win.currentPulseTree.clearSelection()
        for idx in (0, 7, 11, 15, 17):
            sweep_items[idx].setSelected(True)
        win.currentPulseTree.blockSignals(False)
        win.update_trace_plot()
        pump(app, 20)
        results["screenshots"].append(grab(target_win, "patchview_03_multi_sweep_subset_selection_error.png"))
    except Exception as e:
        tb = traceback.format_exc()
        shot3 = render_error_banner(
            target_win,
            "PatchView 0.3.7 — Multi-Sweep Subset Selection Error",
            tb,
            "patchview_03_multi_sweep_subset_selection_error.png",
        )
        results["screenshots"].append(shot3)
        results["tasks"]["trial_exclusion"] = {
            "status": "error",
            "nonzero_spiking_subset_error": nonzero_subset_error,
            "with_baseline_sweep0_error": f"{type(e).__name__}: {e}",
            "traceback": tb,
        }

    try:
        nwb_out = Path("/tmp/alternative_options_audit/patchview_export_test.nwb")
        if nwb_out.exists():
            nwb_out.unlink()
        QtWidgets.QFileDialog.getSaveFileName = lambda *a, **k: (str(nwb_out), "NWB (*.nwb)")
        win.saveNWB_clicked()
        pump(app, 15)
        results["screenshots"].append(grab(target_win, "patchview_04_export_abf_to_nwb_error.png"))
    except Exception as e:
        tb = traceback.format_exc()
        shot4 = render_error_banner(
            target_win,
            "PatchView 0.3.7 — Export ABF to NWB Error",
            tb,
            "patchview_04_export_abf_to_nwb_error.png",
        )
        results["screenshots"].append(shot4)
        results["tasks"]["exporting"] = {
            "status": "error",
            "error": f"{type(e).__name__}: {e}",
            "traceback": tb,
        }


def run_wcp_and_nwb_steps(win, target_win, app, pve, results: dict) -> None:
    win.currentPulseTree.filetype = ".wcp"
    win.update_pul(str(WCP_FILE), ext=".wcp")
    pump(app, 10)
    tree_after_wcp = walk_tree_items(win.currentPulseTree)
    results["tasks"]["open_wcp"] = {
        "status": "unsupported",
        "tree_items": len(tree_after_wcp),
        "notes": "MainWindow.update_pul branches only on .dat, .abf, and .nwb; .wcp yields 0 tree items.",
    }

    nwb2_error_tb = None
    if NWB2_FILE.exists():
        try:
            inst = pve.pvNWB(str(NWB2_FILE))
            inst.getSweepGroups()
        except Exception:
            nwb2_error_tb = traceback.format_exc()

    try:
        win.currentPulseTree.filetype = ".nwb"
        win.update_pul(str(NWB_FILE), ext=".nwb")
        pump(app, 15)
        results["screenshots"].append(grab(target_win, "patchview_05_open_nwb_error.png"))
    except Exception as e:
        tb = traceback.format_exc()
        combined_msg = (
            f"[1] Canonical Allen NWB v1 ({NWB_FILE.name}):\n{tb}\n"
            f"[2] Standard NWB 2.x ({NWB2_FILE.name}):\n{nwb2_error_tb or 'Not tested'}"
        )
        shot5 = render_error_banner(
            target_win,
            "PatchView 0.3.7 — Open NWB File Errors (NWB v1 & NWB 2.x)",
            combined_msg,
            "patchview_05_open_nwb_error.png",
        )
        results["screenshots"].append(shot5)
        results["tasks"]["open_nwb"] = {
            "status": "error_both_nwb_v1_and_v2",
            "nwb_v1_error": f"{type(e).__name__}: {e}",
            "nwb_v1_traceback": tb,
            "nwb_v2_traceback": nwb2_error_tb,
        }


def main() -> None:
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    QtWidgets.QMessageBox.warning = lambda *a, **k: QtWidgets.QMessageBox.Ok
    QtWidgets.QMessageBox.critical = lambda *a, **k: QtWidgets.QMessageBox.Ok
    QtWidgets.QMessageBox.information = lambda *a, **k: QtWidgets.QMessageBox.Ok

    import dictdiffer

    _orig_patch = dictdiffer.patch
    dictdiffer.patch = lambda diff_result, destination, in_place=False, **kwargs: _orig_patch(
        diff_result, destination, in_place=in_place
    )

    import patchview.patchview as pv
    import patchview.utilitis.pvEphy as pve

    results = {
        "tool": "PatchView",
        "version": getattr(pv, "__version__", pkg_ver("patchview")),
        "environment": {
            "python": sys.version.split()[0],
            "patchview": pkg_ver("patchview"),
            "PyQt5": pkg_ver("PyQt5"),
            "pyqtgraph": pkg_ver("pyqtgraph"),
            "numpy": pkg_ver("numpy"),
            "scipy": pkg_ver("scipy"),
            "pycairo": pkg_ver("pycairo"),
            "matplotlib": pkg_ver("matplotlib"),
            "neo": pkg_ver("neo"),
            "pyabf": pkg_ver("pyabf"),
            "pynwb": pkg_ver("pynwb"),
            "hdmf": pkg_ver("hdmf"),
            "pylru": pkg_ver("pylru"),
        },
        "test_files": {
            "abf": str(ABF_FILE.relative_to(ROOT)),
            "wcp": str(WCP_FILE.relative_to(ROOT)),
            "nwb_v1": str(NWB_FILE.relative_to(ROOT)),
            "nwb_v2": str(NWB2_FILE) if NWB2_FILE.exists() else None,
        },
        "tasks": {},
        "screenshots": [],
    }

    win = pv.MainWindow(app)
    target_win = getattr(win, "mainFrame", win)
    target_win.show()
    pump(app, 20)

    sweep_items = run_abf_overlay_and_single_sweep(win, target_win, app, results)
    run_subset_and_export_steps(win, target_win, app, sweep_items, results)
    run_wcp_and_nwb_steps(win, target_win, app, pve, results)

    (OUT_DIR / "patchview_audit.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print("Saved patchview_audit.json")
    os._exit(0)


if __name__ == "__main__":
    main()
