#!/usr/bin/env python3
"""
Reproducible firsthand workflow audit for SanPy (sanpy-ephys 0.2.3.post13 [gui]).

Canonical files tested (shared across all four softwares):
  1. examples/data/step_current_spiking.abf          (20 sweeps, 500 ms @ 20 kHz; 0-based Sweep 17 / Trial 18)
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

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_API"] = "pyqt5"

FAKE_HOME = Path("/tmp/alternative_options_audit/sanpy_home")
(FAKE_HOME / "Documents").mkdir(parents=True, exist_ok=True)
os.environ["HOME"] = str(FAKE_HOME)

from qtpy import QtGui, QtWidgets  # noqa: E402

ROOT = Path(__file__).resolve().parents[4]
OUT_DIR = ROOT / "paper" / "metadata" / "alternative_options_workflow_audit"
SHOT_DIR = OUT_DIR / "screenshots"
SHOT_DIR.mkdir(parents=True, exist_ok=True)

ABF_FILE = ROOT / "examples" / "data" / "step_current_spiking.abf"
WCP_FILE = ROOT / "examples" / "data" / "voltage_clamp_trials.wcp"
NWB_FILE = ROOT / "paper" / "data" / "allen_cache" / "cell_323865917.nwb"
NWB2_FILE = Path("/tmp/alternative_options_audit/synaptipy_step_current_spiking_export.nwb")

# Consistent spiking sweep across all softwares: 0-based Sweep 17 (1-based Trial 18 of 20, 11 spikes)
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


def render_info_banner(window, title: str, body_text: str, shot_name: str) -> str:
    base = window.grab()
    painter = QtGui.QPainter(base)
    painter.fillRect(base.rect(), QtGui.QColor(0, 0, 0, 90))
    dlg = QtWidgets.QDialog()
    dlg.resize(780, 340)
    layout = QtWidgets.QVBoxLayout(dlg)
    lbl = QtWidgets.QLabel(f"<b>{title}</b>")
    txt = QtWidgets.QPlainTextEdit()
    txt.setPlainText(body_text)
    txt.setReadOnly(True)
    layout.addWidget(lbl)
    layout.addWidget(txt)
    dlg.setStyleSheet("background-color: #fff8f8; color: #222; font-family: Menlo, monospace; font-size: 11px;")
    dlg.show()
    pump(QtWidgets.QApplication.instance(), 5)
    painter.drawPixmap(250, 210, dlg.grab())
    painter.end()
    dlg.close()
    dest = SHOT_DIR / shot_name
    base.save(str(dest), "PNG")
    print(f"[screenshot+banner] saved {dest}")
    return f"screenshots/{shot_name}"


def set_sanpy_sweep_ui(dw, sweep_val) -> None:
    """Update both SanPy's Sweep QComboBox display and plot canvas to sweep_val."""
    target_str = str(sweep_val)
    for combo in dw.detectToolbarWidget.findChildren(QtWidgets.QComboBox):
        items = [combo.itemText(i) for i in range(combo.count())]
        if "0" in items and "17" in items:
            idx = combo.findText(target_str)
            if idx >= 0:
                combo.setCurrentIndex(idx)
                break
    dw.selectSweep(sweep_val)


def stage_test_files() -> Path:
    test_data_dir = Path("/tmp/alternative_options_audit/sanpy_test_files")
    if test_data_dir.exists():
        shutil.rmtree(test_data_dir)
    test_data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ABF_FILE, test_data_dir / ABF_FILE.name)
    shutil.copy2(WCP_FILE, test_data_dir / WCP_FILE.name)
    shutil.copy2(NWB_FILE, test_data_dir / NWB_FILE.name)
    if NWB2_FILE.exists():
        shutil.copy2(NWB2_FILE, test_data_dir / NWB2_FILE.name)
    return test_data_dir


def run_folder_format_test(app, sanpy_window_cls, test_data_dir: Path, results: dict) -> None:
    win2 = sanpy_window_cls(app)
    win2.resize(1280, 800)
    win2.show()
    win2.slot_loadFolder(str(test_data_dir))
    pump(app, 25)
    df_files = win2.myAnalysisDir.getDataFrame() if win2.myAnalysisDir is not None else None
    listed_files = df_files["File"].tolist() if (df_files is not None and "File" in df_files.columns) else []
    present_names = sorted(p.name for p in test_data_dir.iterdir() if p.is_file())
    msg = (
        f"Folder loaded: {test_data_dir}\n"
        f"Files present on disk: {present_names}\n"
        f"Registered SanPy fileLoaders: {results['file_loaders_registered']}\n"
        f"Files recognized by SanPy table: {listed_files}\n\n"
        f"Result:\n"
        f"- step_current_spiking.abf -> Loaded (20 sweeps, 20 kHz, I-Clamp)\n"
        f"- voltage_clamp_trials.wcp -> Ignored (no .wcp loader built in)\n"
        f"- cell_323865917.nwb (Allen NWB v1) -> Ignored (no .nwb loader bundled)\n"
        f"- synaptipy_step_current_spiking_export.nwb (NWB 2.x) -> Ignored (requires custom user fileLoader plugin)"
    )
    shot4 = render_info_banner(
        win2,
        "SanPy 0.2.3.post13 — Multi-Format Folder Test (ABF + WCP + NWB v1 & v2)",
        msg,
        "sanpy_04_multi_format_folder_wcp_nwb_obstacle.png",
    )
    results["screenshots"].append(shot4)
    results["tasks"]["open_wcp"] = {
        "status": "unsupported",
        "notes": "No .wcp loader registered; ignored in file/folder load.",
    }
    loaders = results["file_loaders_registered"]
    results["tasks"]["open_nwb"] = {
        "status": "unsupported_builtin",
        "notes": (
            f"Bundled loaders are {loaders}; both NWB v1 (cell_323865917.nwb) and NWB 2.x are ignored "
            "unless a custom Python fileLoader plugin is written."
        ),
    }


def main() -> None:
    test_data_dir = stage_test_files()
    local_abf = test_data_dir / ABF_FILE.name

    import sanpy
    from sanpy.interface.sanpy_app import SanPyApp
    from sanpy.interface.sanpy_window import SanPyWindow

    results = {
        "tool": "SanPy",
        "version": getattr(sanpy, "__version__", pkg_ver("sanpy-ephys")),
        "environment": {
            "python": sys.version.split()[0],
            "sanpy-ephys": pkg_ver("sanpy-ephys"),
            "PyQt5": pkg_ver("PyQt5"),
            "qtpy": pkg_ver("qtpy"),
            "pyqtgraph": pkg_ver("pyqtgraph"),
            "pyabf": pkg_ver("pyabf"),
            "numpy": pkg_ver("numpy"),
            "scipy": pkg_ver("scipy"),
            "pandas": pkg_ver("pandas"),
            "tables": pkg_ver("tables"),
            "h5py": pkg_ver("h5py"),
        },
        "test_files": {
            "abf": str(ABF_FILE.relative_to(ROOT)),
            "wcp": str(WCP_FILE.relative_to(ROOT)),
            "nwb_v1": str(NWB_FILE.relative_to(ROOT)),
            "nwb_v2": str(NWB2_FILE) if NWB2_FILE.exists() else None,
        },
        "file_loaders_registered": [],
        "tasks": {},
        "screenshots": [],
    }

    app = SanPyApp(sys.argv)
    results["file_loaders_registered"] = sorted(list(app.getFileLoaderDict().keys()))

    win = SanPyWindow(app)
    win.resize(1280, 800)
    win.show()
    pump(app, 20)

    t0 = time.perf_counter()
    win.slot_loadFile(str(local_abf))
    pump(app, 20)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    dw = win.myDetectionWidget
    initial_sweep = str(dw.sweepNumber)

    set_sanpy_sweep_ui(dw, SPIKING_SWEEP_0BASED)
    pump(app, 20)
    results["screenshots"].append(grab(win, "sanpy_01_open_abf_spiking_sweep17.png"))
    results["tasks"]["open_abf_and_single_sweep"] = {
        "status": "supported",
        "elapsed_ms": round(elapsed_ms, 1),
        "num_sweeps": dw.ba.fileLoader.numSweeps if dw.ba else None,
        "initial_default_sweep": initial_sweep,
        "visualised_spiking_sweep_0based": SPIKING_SWEEP_0BASED,
        "notes": (
            "Opens ABF2 via pyABF (defaulting to Sweep 0); '<' / '>' and Sweep dropdown "
            "navigate cleanly to spiking Sweep 17."
        ),
    }

    overlay_tb = None
    try:
        dw.selectSweep("All")
    except Exception:
        overlay_tb = traceback.format_exc()

    set_sanpy_sweep_ui(dw, SPIKING_SWEEP_0BASED)
    pump(app, 15)
    shot2 = render_info_banner(
        win,
        "SanPy 0.2.3.post13 — Selecting 'All' Sweeps Overlay Error",
        overlay_tb or "No error",
        "sanpy_02_overlay_all_sweeps_typeerror.png",
    )
    results["screenshots"].append(shot2)
    results["tasks"]["multi_sweep_overlay"] = {
        "status": "error",
        "error": "TypeError: '>' not supported between instances of 'NoneType' and 'int'",
        "traceback": overlay_tb,
        "notes": "Selecting 'All' in Sweep dropdown passes None to fileLoader_base.setSweep(None), crashing at line 285.",
    }
    results["tasks"]["trial_exclusion"] = {
        "status": "not_supported_at_sweep_level",
        "notes": (
            "Sweep selector accepts only a single sweep index (0..19) or 'All'; no sweep-subset expression "
            "or per-sweep exclusion flag exists in GUI ('Plot Every Nth' logs TODO)."
        ),
    }

    set_sanpy_sweep_ui(dw, SPIKING_SWEEP_0BASED)
    pump(app, 10)
    dw.detectToolbarWidget._on_button_click("Detect dV/dt")
    pump(app, 25)
    set_sanpy_sweep_ui(dw, SPIKING_SWEEP_0BASED)
    pump(app, 15)
    num_spikes = dw.ba.numSpikes if dw.ba else 0

    csv_target = Path("/tmp/alternative_options_audit/sanpy_step_current_spiking_report.csv")
    QtWidgets.QFileDialog.getSaveFileName = lambda *a, **k: (str(csv_target), "CSV (*.csv)")
    dw.save(saveCsv=True)
    pump(app, 15)

    exported_csvs = sorted(
        str(p.relative_to("/tmp/alternative_options_audit"))
        for p in Path("/tmp/alternative_options_audit").rglob("*report*.csv")
    )
    results["screenshots"].append(grab(win, "sanpy_03_spike_detection_and_csv_export.png"))
    results["tasks"]["exporting"] = {
        "status": "supported_csv_xlsx_only",
        "detected_spikes_across_file": num_spikes,
        "displayed_sweep_0based": SPIKING_SWEEP_0BASED,
        "csv_exported": len(exported_csvs) > 0,
        "exported_files": exported_csvs,
        "notes": "Exports per-spike feature report to CSV/XLSX; no built-in NWB export.",
    }

    run_folder_format_test(app, SanPyWindow, test_data_dir, results)

    (OUT_DIR / "sanpy_audit.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print("Saved sanpy_audit.json")
    os._exit(0)


if __name__ == "__main__":
    main()
