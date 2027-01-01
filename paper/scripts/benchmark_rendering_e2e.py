#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Consolidated rendering benchmark for SynaptiPy — Figure 3, Panels C & D.

Runs TWO benchmark suites SERIALLY, each in its own subprocess:

  Suite 1 — Raw pyqtgraph layer (ExplorerPlotCanvas)
    Measures how long pyqtgraph takes to update a plot containing N overlaid
    voltage traces under software (QPainter) and OpenGL rendering.
    N in [10, 20, 30, 40, 50].  Results → rendering_results_{os}.csv

  Suite 2 — End-to-end full application (MainWindow)
    Drives the complete SynaptiPy application stack and measures
    _update_plot() latency for OVERLAY_ALL (both explicit 10x peak-decimated
    and NaN-batched adaptive LOD) and CYCLE_SINGLE modes.
    N in [10, 20, 30, 40, 50] (replicated across sliding sweep windows).
    Results → e2e_rendering_results_{os}.csv

After both suites finish, figure_03.py is regenerated automatically.

Usage::

    python paper/scripts/benchmark_rendering_e2e.py [--output-dir PATH]

IMPORTANT: Requires a visible display.  On headless Linux use xvfb-run.
"""

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parent.parent
_SRC_DIR = _REPO_ROOT / "src"

_OS_TAG = {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform)


def _get_abf_path() -> Path:
    target = _REPO_ROOT / "examples" / "data" / "step_current_spiking.abf"
    if target.exists():
        return target
    data_dir = _REPO_ROOT / "examples" / "data"
    if data_dir.exists():
        abfs = list(data_dir.glob("*.abf"))
        if abfs:
            return abfs[0]
    return target


_ABF_SPIKING = _get_abf_path()

# ---------------------------------------------------------------------------
# Trial level configuration
# ---------------------------------------------------------------------------
# Raw rendering: synthetic trials so N=50 is fine (wraps via i % 20)
_N_REND_LEVELS = [10, 20, 30, 40, 50]
_N_REND_WARMUP = 25
_N_REND_CYCLES = 100  # synchronous viewport repaint cycles after warmup

# E2E: file has 20 real trials; trials are replicated when N > n_all
_N_E2E_LEVELS = [10, 20, 30, 40, 50]
_N_E2E_WARMUP = 20
_N_E2E_CYCLES = 100


def _disable_macos_app_nap():
    """Disable macOS per-process App Nap & timer coalescing during GUI latency benchmarks."""
    if sys.platform != "darwin":
        return None
    try:
        import ctypes
        import ctypes.util

        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.objc_msgSend.restype = ctypes.c_void_p

        cls = objc.objc_getClass(b"NSProcessInfo")
        sel_pi = objc.sel_registerName(b"processInfo")
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        pi = objc.objc_msgSend(cls, sel_pi)

        nsstr = objc.objc_getClass(b"NSString")
        sel_utf8 = objc.sel_registerName(b"stringWithUTF8String:")
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p]
        reason = objc.objc_msgSend(nsstr, sel_utf8, b"SynaptiPy latency benchmark")

        sel_begin = objc.sel_registerName(b"beginActivityWithOptions:reason:")
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_void_p]
        # NSActivityUserInitiated (0x00FFFFFF) | NSActivityLatencyCritical (0xFF00000000)
        return objc.objc_msgSend(pi, sel_begin, 0xFF00FFFFFF, reason)
    except Exception:
        return None


# ===========================================================================
# SUITE 1 — Raw rendering child worker
# ===========================================================================


def _make_sync_painter(graphics_view):
    """Return a WindowServer-independent synchronous frame renderer for QGraphicsView (SW or OpenGL)."""

    def _paint():
        graphics_view.grab()

    return _paint


def _child_raw_rendering(mode: str) -> None:  # noqa: C901
    """Run the raw pyqtgraph rendering benchmark in-process. Print JSON."""
    _nap_token = _disable_macos_app_nap()  # noqa: F841
    use_opengl = mode.startswith("opengl")
    force_opaque = "opaque" in mode

    if str(_SRC_DIR) not in sys.path:
        sys.path.insert(0, str(_SRC_DIR))

    import numpy as np
    import pyqtgraph as pg

    pg.setConfigOption("useOpenGL", use_opengl)
    pg.setConfigOption("antialias", False)
    pg.setConfigOption("background", "k")
    pg.setConfigOption("foreground", "w")

    from synaptipy.shared.plot_customization import set_force_opaque_trials

    set_force_opaque_trials(force_opaque)

    from PySide6.QtGui import QSurfaceFormat
    from PySide6.QtWidgets import QApplication, QGridLayout, QWidget

    # Disable VSync blocking (swapInterval=0) so measurements capture actual CPU/GPU draw latency
    # rather than 60 Hz display-link quantization or 1 Hz macOS off-Space occlusion stalls.
    fmt = QSurfaceFormat.defaultFormat()
    fmt.setSwapInterval(0)
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication.instance() or QApplication(sys.argv)

    from synaptipy.application.gui.explorer.plot_canvas import ExplorerPlotCanvas
    from synaptipy.infrastructure.file_readers import NeoAdapter

    adapter = NeoAdapter()
    rec = adapter.read_recording(str(_ABF_SPIKING))
    src_channel = list(rec.channels.values())[0]
    t_vec = np.asarray(src_channel.get_relative_time_vector(0), dtype=np.float64)
    all_trials = [np.asarray(t, dtype=np.float64) for t in src_channel.data_trials]

    # Pool of distinct array copies prevents VBO-skip optimisation on GL path
    _POOL_DEPTH = 4
    trial_pool = [[t.copy() for t in all_trials] for _ in range(_POOL_DEPTH)]

    parent_widget = QWidget()
    if sys.platform == "darwin":
        from PySide6.QtCore import Qt

        parent_widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        parent_widget.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        parent_widget.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
    # Match approximate ExplorerPlotCanvas viewport geometry inside 1280x800 MainWindow
    parent_widget.resize(780, 580)
    parent_layout = QGridLayout(parent_widget)
    parent_layout.setContentsMargins(0, 0, 0, 0)
    canvas = ExplorerPlotCanvas()
    parent_layout.addWidget(canvas.widget, 0, 0, 1, 1)
    canvas.rebuild_plots(rec)
    parent_widget.show()
    app.processEvents()
    time.sleep(0.15)

    chan_id = src_channel.id
    plot_item = canvas.channel_plots.get(chan_id)
    if plot_item is not None:
        vb = plot_item.getViewBox()
        if vb is not None:
            vb.enableAutoRange(x=False, y=False)
        plot_item.setXRange(float(t_vec[0]), float(t_vec[-1]), padding=0)
        plot_item.setYRange(-80.0, 50.0, padding=0)

    sync_paint = _make_sync_painter(canvas.widget)
    for _ in range(25):
        sync_paint()
        app.processEvents()

    results = {}
    data_items = []
    alpha = 255 if force_opaque else 100

    for n_trials in _N_REND_LEVELS:
        if plot_item is not None:
            for old_curve in data_items:
                plot_item.removeItem(old_curve)
            data_items = []
            for i in range(n_trials):
                pen = pg.mkPen(55, 126, 184, alpha)
                curve = plot_item.plot(t_vec, trial_pool[0][i % len(all_trials)], pen=pen)
                if hasattr(curve, "setClipToView"):
                    curve.setClipToView(True)
                data_items.append(curve)
        for _ in range(5):
            app.processEvents()

        import gc

        gc.collect()
        print(f"  [{mode}] N={n_trials:>3} — running {_N_REND_WARMUP + _N_REND_CYCLES} cycles ...", flush=True)
        cycle_times = []
        for cycle in range(_N_REND_WARMUP + _N_REND_CYCLES):
            pool = trial_pool[cycle % _POOL_DEPTH]
            t0 = time.perf_counter()
            for idx, item in enumerate(data_items):
                item.setData(x=t_vec, y=pool[idx % len(all_trials)])
            sync_paint()
            cycle_times.append(time.perf_counter() - t0)

        valid_arr = np.array(cycle_times[_N_REND_WARMUP:]) * 1000.0
        mean_ms = round(float(np.mean(valid_arr)), 3)
        sem_ms = round(float(np.std(valid_arr, ddof=1) / np.sqrt(len(valid_arr))), 3) if len(valid_arr) > 1 else 0.0
        results[n_trials] = {"mean_ms": mean_ms, "sem_ms": sem_ms}

    parent_widget.hide()
    print(json.dumps(results))


# ===========================================================================
# SUITE 2 — E2E full application child worker
# ===========================================================================


def _child_e2e(mode: str) -> None:  # noqa: C901
    """Boot the full MainWindow, load ABF, time _update_plot(). Print JSON."""
    _nap_token = _disable_macos_app_nap()  # noqa: F841
    use_opengl = mode.startswith("opengl")
    undecimated = mode.endswith("undecimated")

    if str(_SRC_DIR) not in sys.path:
        sys.path.insert(0, str(_SRC_DIR))

    import logging
    import warnings

    warnings.filterwarnings("ignore")
    logging.disable(logging.ERROR)

    import numpy as np
    import pyqtgraph as pg

    # Keep global useOpenGL=False while MainWindow constructs hidden AnalyserTab sub-tabs so Qt6
    # does not instantiate 5 unshown QOpenGLWidget FBOs inside hidden QTabWidget pages on macOS.
    pg.setConfigOption("useOpenGL", False)
    pg.setConfigOption("antialias", False)

    from PySide6.QtGui import QSurfaceFormat
    from PySide6.QtWidgets import QApplication, QMessageBox

    fmt = QSurfaceFormat.defaultFormat()
    fmt.setSwapInterval(0)
    QSurfaceFormat.setDefaultFormat(fmt)

    # Suppress all popups upfront
    QMessageBox.information = lambda *a, **kw: None
    QMessageBox.warning = lambda *a, **kw: None
    QMessageBox.critical = lambda *a, **kw: None
    QMessageBox.question = lambda *a, **kw: QMessageBox.StandardButton.No

    app = QApplication.instance() or QApplication(sys.argv)

    from synaptipy.shared.plot_customization import set_force_opaque_trials
    from synaptipy.shared.theme_manager import ThemeMode, apply_theme

    apply_theme(ThemeMode.LIGHT)
    set_force_opaque_trials(False)

    import synaptipy.core.analysis  # noqa: F401 — triggers registry decorators
    from synaptipy.application.plugin_manager import PluginManager

    PluginManager.load_plugins()

    from synaptipy.application.gui.main_window import MainWindow

    MainWindow._offer_session_restore = lambda self: None
    MainWindow._show_demo_download_banner = lambda self: None
    MainWindow._check_for_updates_manual = lambda self: None

    window = MainWindow()
    pg.setConfigOption("useOpenGL", use_opengl)

    explorer = window.explorer_tab
    if use_opengl and hasattr(explorer, "plot_canvas") and hasattr(explorer.plot_canvas, "widget"):
        try:
            explorer.plot_canvas.widget.useOpenGL(True)
        except Exception:
            pass

    window.setWindowTitle(f"SynaptiPy — E2E Rendering Benchmark [{mode.upper()}]")
    if sys.platform == "darwin":
        from PySide6.QtCore import Qt

        # Prevent macOS WindowServer from occlusion-throttling QOpenGLWidget to 1 Hz (1000 ms/swap)
        # when backgrounded, without stealing keyboard focus from the user.
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        window.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
    window.resize(1280, 800)
    window.show()
    window.raise_()

    for _ in range(5):
        app.processEvents()
    if hasattr(explorer, "config_panel") and hasattr(explorer.config_panel, "downsample_cb"):
        explorer.config_panel.downsample_cb.setChecked(not undecimated)
        if not undecimated and hasattr(explorer.config_panel, "downsample_factor_spin"):
            explorer.config_panel.downsample_factor_spin.setValue(10)

    explorer.load_recording_data(_ABF_SPIKING, [_ABF_SPIKING], 0)

    deadline = time.time() + 30.0
    while getattr(explorer, "_is_loading", False) and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    for _ in range(10):
        app.processEvents()

    if not explorer.current_recording:
        print(json.dumps({"error": "file load failed or timed out"}))
        return

    ch0 = next(iter(explorer.current_recording.channels.values()))
    n_all = getattr(ch0, "num_trials", 1)
    raw0 = ch0.get_data(0)
    n_samples = len(raw0) if raw0 is not None else 0

    # Replicate trials with +10 headroom so sliding trial windows shift every cycle even at max N=50.
    max_n_needed = max(_N_E2E_LEVELS) + 10
    if n_all < max_n_needed:
        for ch in explorer.current_recording.channels.values():
            base = list(ch.data_trials)
            while len(ch.data_trials) < max_n_needed:
                ch.data_trials = ch.data_trials + base
            ch.data_trials = ch.data_trials[:max_n_needed]
        n_all = max_n_needed

    results = {
        "mode": mode,
        "n_all_trials": n_all,
        "n_samples_per_trial": n_samples,
        "overlay": [],
        "cycle_single": None,
    }

    # OVERLAY_ALL (v0.1.15 protocol-safe default multi-sweep overlay mode)
    explorer.current_plot_mode = explorer.PlotMode.OVERLAY_ALL

    # Lock full-recording X/Y range across all N levels (matching Suite 1) so N=10 (< 20-trial
    # step protocol) does not oscillate Y-axis ticks between passive (-45 mV) and spiking (+42 mV)
    # windows while N >= 20 keeps a constant Y range.
    for plot_item in explorer.plot_canvas.channel_plots.values():
        if plot_item is not None:
            vb = plot_item.getViewBox()
            plot_item.setYRange(-80.0, 50.0, padding=0)
            if vb is not None:
                vb._synaptipy_manual_y = True
                vb.enableAutoRange(x=False, y=False)

    sync_paint = _make_sync_painter(explorer.plot_canvas.widget)
    time.sleep(0.15)
    explorer.selected_trial_indices = set(range(_N_E2E_LEVELS[0]))
    for i in range(25):
        explorer.selected_trial_indices = set(range(i % 5, (i % 5) + _N_E2E_LEVELS[0]))
        explorer._update_plot()
        sync_paint()

    for n_req in _N_E2E_LEVELS:
        import gc

        gc.collect()
        n = n_req  # n_all was expanded above, so n_req is always <= n_all
        explorer.selected_trial_indices = set(range(n))
        explorer._update_plot()
        sync_paint()

        n_offsets = max(1, n_all - n + 1)
        times_ms = []
        for cycle in range(_N_E2E_WARMUP + _N_E2E_CYCLES):
            start = cycle % n_offsets
            explorer.selected_trial_indices = set(range(start, start + n))
            t0 = time.perf_counter()
            explorer._update_plot()
            sync_paint()
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if cycle >= _N_E2E_WARMUP:
                times_ms.append(elapsed_ms)

        times_arr = np.array(times_ms)
        mean_val = float(np.mean(times_arr))
        sem_val = float(np.std(times_arr, ddof=1) / np.sqrt(len(times_arr))) if len(times_arr) > 1 else 0.0
        entry = {
            "n_trials": n,
            "total_samples": n * n_samples,
            "mean_ms": round(mean_val, 3),
            "sem_ms": round(sem_val, 3),
        }
        results["overlay"].append(entry)
        print(
            f"  [{mode}] overlay N={n:>2}: mean={entry['mean_ms']:.2f} ± {entry['sem_ms']:.2f} ms",
            file=sys.stderr,
            flush=True,
        )

    # CYCLE_SINGLE
    explorer.current_plot_mode = explorer.PlotMode.CYCLE_SINGLE
    explorer.selected_trial_indices.clear()
    explorer.current_trial_index = 0
    explorer._update_plot()
    for _ in range(3):
        app.processEvents()

    times_ms = []
    for cycle in range(_N_E2E_WARMUP + _N_E2E_CYCLES):
        explorer.current_trial_index = (explorer.current_trial_index + 1) % n_all
        t0 = time.perf_counter()
        explorer._update_plot()
        sync_paint()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if cycle >= _N_E2E_WARMUP:
            times_ms.append(elapsed_ms)

    times_arr = np.array(times_ms)
    results["cycle_single"] = {
        "n_trials": 1,
        "total_samples": n_samples,
        "mean_ms": round(float(np.mean(times_arr)), 3),
        "sem_ms": round(float(np.std(times_arr, ddof=1) / np.sqrt(len(times_arr))), 3) if len(times_arr) > 1 else 0.0,
    }
    print(f"  [{mode}] cycle_single: mean={results['cycle_single']['mean_ms']:.2f} ms", file=sys.stderr, flush=True)

    print(json.dumps(results))
    window.hide()
    for _ in range(3):
        app.processEvents()


# ===========================================================================
# Subprocess helpers
# ===========================================================================


def _spawn_child(suite: str, mode: str, timeout: int = 900) -> dict:
    """Spawn this script as a subprocess with --_suite and --_mode flags."""
    env = os.environ.copy()
    # Ensure a real Qt display is used
    env.pop("QT_QPA_PLATFORM", None)

    cmd = [sys.executable, str(Path(__file__).resolve()), "--_suite", suite, "--_mode", mode]
    print(f"\n[RUNNING] Suite={suite} mode={mode} ...", flush=True)

    result = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)

    if result.stderr:
        for line in result.stderr.splitlines():
            stripped = line.strip()
            if stripped:
                print(f"  {stripped}", file=sys.stderr)

    # Find last JSON line in stdout
    json_line = ""
    for line in reversed(result.stdout.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{"):
            json_line = stripped
            break

    if not json_line:
        print(f"WARNING: No JSON output from {suite}/{mode}. stdout: {result.stdout[:400]}", file=sys.stderr)
        return {}
    try:
        return json.loads(json_line)
    except json.JSONDecodeError as exc:
        print(f"WARNING: JSON parse error for {suite}/{mode}: {exc}", file=sys.stderr)
        return {}


# ===========================================================================
# CSV savers
# ===========================================================================


def _save_rendering_csv(results_dict: dict, output_path: Path) -> None:
    fieldnames = ["renderer_mode", "n_trials", "mean_ms", "sem_ms"]
    rows = []
    for mode_name, data in results_dict.items():
        if not data:
            continue
        for n_trials, vals in sorted(data.items(), key=lambda x: int(x[0]) if str(x[0]).isdigit() else 0):
            if n_trials == "_mode":
                continue
            rows.append({"renderer_mode": mode_name, "n_trials": n_trials, **vals})
    with open(output_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved: {output_path}")


def _save_e2e_csv(
    sw: dict,
    gl: dict,
    output_path: Path,
    sw_undec: dict = None,
    gl_undec: dict = None,
) -> None:
    fieldnames = ["renderer", "benchmark_mode", "n_trials", "total_samples", "mean_ms", "sem_ms"]
    rows = []
    for label, bmode, data in [
        ("software", "overlay_all", sw),
        ("software", "overlay_all_undecimated", sw_undec or {}),
        ("opengl", "overlay_all", gl),
        ("opengl", "overlay_all_undecimated", gl_undec or {}),
    ]:
        for entry in data.get("overlay", []):
            rows.append(
                {
                    "renderer": label,
                    "benchmark_mode": bmode,
                    "n_trials": entry["n_trials"],
                    "total_samples": entry["total_samples"],
                    "mean_ms": entry["mean_ms"],
                    "sem_ms": entry["sem_ms"],
                }
            )
        if bmode == "overlay_all":
            cs = data.get("cycle_single")
            if cs:
                rows.append(
                    {
                        "renderer": label,
                        "benchmark_mode": "cycle_single",
                        "n_trials": cs["n_trials"],
                        "total_samples": cs["total_samples"],
                        "mean_ms": cs["mean_ms"],
                        "sem_ms": cs["sem_ms"],
                    }
                )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved: {output_path}")


# ===========================================================================
# Orchestrator
# ===========================================================================


def _load_existing_e2e_csv(csv_path: Path) -> dict:
    """Load existing e2e CSV into mode dicts so partial refreshes preserve untouched modes."""
    loaded = {
        "software": {"overlay": [], "cycle_single": None},
        "software_undecimated": {"overlay": [], "cycle_single": None},
        "opengl": {"overlay": [], "cycle_single": None},
        "opengl_undecimated": {"overlay": [], "cycle_single": None},
    }
    if not csv_path.exists():
        return loaded
    with open(csv_path, "r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rend = row["renderer"]
            bmode = row["benchmark_mode"]
            entry = {
                "n_trials": int(row["n_trials"]),
                "total_samples": int(row["total_samples"]),
                "mean_ms": float(row["mean_ms"]),
                "sem_ms": float(row["sem_ms"]),
            }
            if bmode == "cycle_single" and rend in loaded:
                loaded[rend]["cycle_single"] = entry
            elif bmode in ("overlay_all", "overlay_avg") and rend in loaded:
                loaded[rend]["overlay"].append(entry)
            elif bmode in ("overlay_all_undecimated", "overlay_avg_undecimated") and f"{rend}_undecimated" in loaded:
                loaded[f"{rend}_undecimated"]["overlay"].append(entry)
    return loaded


def run(output_dir: Path, e2e_only: bool = False, suite1_only: bool = False, only_e2e_modes: list = None) -> bool:
    output_dir.mkdir(parents=True, exist_ok=True)

    if not e2e_only:
        # -----------------------------------------------------------------------
        # Suite 1: Raw rendering (4 modes, serially)
        # -----------------------------------------------------------------------
        print("\n" + "=" * 60)
        print("SUITE 1: Raw pyqtgraph rendering benchmark")
        print(f"  N levels : {_N_REND_LEVELS}")
        print("  Modes    : software_transparent, software_opaque, opengl_transparent, opengl_opaque")
        print("=" * 60)

        rend_modes = ["software_transparent", "software_opaque", "opengl_transparent", "opengl_opaque"]
        rend_results = {}
        for m in rend_modes:
            rend_results[m] = _spawn_child("rendering", m)

        _save_rendering_csv(rend_results, output_dir / f"rendering_results_{_OS_TAG}.csv")

        print("\nRendering Summary (mean ms per update cycle):")
        print(f"  {'N':>5}  {'SW_Trans':>10}  {'SW_Opaque':>10}  {'GL_Trans':>10}  {'GL_Opaque':>10}")
        for n in _N_REND_LEVELS:
            key = str(n)
            st = rend_results["software_transparent"].get(key, {}).get("mean_ms", float("nan"))
            so = rend_results["software_opaque"].get(key, {}).get("mean_ms", float("nan"))
            gt = rend_results["opengl_transparent"].get(key, {}).get("mean_ms", float("nan"))
            go = rend_results["opengl_opaque"].get(key, {}).get("mean_ms", float("nan"))
            print(f"  {n:>5}  {st:>10.2f}  {so:>10.2f}  {gt:>10.2f}  {go:>10.2f}")

    if not suite1_only:
        # -----------------------------------------------------------------------
        # Suite 2: End-to-end full application (decimated + undecimated, serially)
        # -----------------------------------------------------------------------
        print("\n" + "=" * 60)
        print("SUITE 2: End-to-end full application benchmark")
        print(f"  N levels : {_N_E2E_LEVELS}")
        print("  Modes    : software, software_undecimated, opengl, opengl_undecimated")
        print("=" * 60)

        e2e_csv_path = output_dir / f"e2e_rendering_results_{_OS_TAG}.csv"
        existing = _load_existing_e2e_csv(e2e_csv_path) if only_e2e_modes else {}
        target_modes = (
            set(only_e2e_modes)
            if only_e2e_modes
            else {
                "software",
                "software_undecimated",
                "opengl",
                "opengl_undecimated",
            }
        )

        sw = _spawn_child("e2e", "software") if "software" in target_modes else existing.get("software", {})
        sw_undec = (
            _spawn_child("e2e", "software_undecimated")
            if "software_undecimated" in target_modes
            else existing.get("software_undecimated", {})
        )
        gl = _spawn_child("e2e", "opengl") if "opengl" in target_modes else existing.get("opengl", {})
        gl_undec = (
            _spawn_child("e2e", "opengl_undecimated")
            if "opengl_undecimated" in target_modes
            else existing.get("opengl_undecimated", {})
        )

        _save_e2e_csv(
            sw,
            gl,
            e2e_csv_path,
            sw_undec=sw_undec,
            gl_undec=gl_undec,
        )

        print("\nE2E Summary:")
        print(f"  {'Mode':<20} {'N':>4}  {'Software':>12}  {'OpenGL':>12}  {'SW/GL':>8}")
        for sw_e, gl_e in zip(sw.get("overlay", []), gl.get("overlay", [])):
            n = sw_e["n_trials"]
            s, g = sw_e["mean_ms"], gl_e["mean_ms"]
            ratio = s / g if g else float("nan")
            print(f"  {'OVERLAY_ALL':<20} {n:>4}  {s:>10.2f}ms  {g:>10.2f}ms  {ratio:>7.2f}x")
        sw_cs, gl_cs = sw.get("cycle_single"), gl.get("cycle_single")
        if sw_cs and gl_cs:
            s, g = sw_cs["mean_ms"], gl_cs["mean_ms"]
            ratio = s / g if g else float("nan")
            print(f"  {'CYCLE_SINGLE':<20} {'1':>4}  {s:>10.2f}ms  {g:>10.2f}ms  {ratio:>7.2f}x")

    # -----------------------------------------------------------------------
    # Regenerate Figure 3
    # -----------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("Regenerating Figure 3 ...")
    print("=" * 60)
    fig3_script = _SCRIPT_DIR / "paper_figures" / "figure_03.py"
    if fig3_script.exists():
        import subprocess as sp

        sp.run([sys.executable, str(fig3_script)], check=False)
    else:
        print(f"WARNING: {fig3_script} not found — skipping figure regeneration.")

    return True


# ===========================================================================
# Entry point
# ===========================================================================


def main() -> int:
    parser = argparse.ArgumentParser(description="SynaptiPy consolidated rendering benchmark (raw + E2E, serial).")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=_REPO_ROOT / "paper" / "analysis_results",
        metavar="PATH",
        help="Destination directory for CSV outputs.",
    )
    parser.add_argument(
        "--e2e-only",
        action="store_true",
        help="Run only Suite 2 (end-to-end GUI rendering) and keep existing Suite 1 CSV.",
    )
    parser.add_argument(
        "--suite1-only",
        action="store_true",
        help="Run only Suite 1 (raw PyQtGraph rendering) and keep existing Suite 2 CSV.",
    )
    parser.add_argument(
        "--only-e2e-modes",
        nargs="+",
        choices=["software", "software_undecimated", "opengl", "opengl_undecimated"],
        help="Optionally refresh specific Suite 2 modes while preserving existing rows for others.",
    )
    # Internal flags used by subprocess invocations
    parser.add_argument("--_suite", choices=["rendering", "e2e"], help=argparse.SUPPRESS)
    parser.add_argument(
        "--_mode",
        choices=[
            "software_transparent",
            "software_opaque",
            "opengl_transparent",
            "opengl_opaque",
            "software",
            "software_undecimated",
            "opengl",
            "opengl_undecimated",
        ],
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    if args._suite and args._mode:
        if args._suite == "rendering":
            _child_raw_rendering(args._mode)
        else:
            _child_e2e(args._mode)
        return 0

    lock_fh = None
    if sys.platform != "win32":
        import fcntl
        import tempfile

        lock_path = Path(tempfile.gettempdir()) / "synaptipy_rendering_benchmark.lock"
        lock_fh = open(lock_path, "w", encoding="utf-8")
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_fh.write(f"{os.getpid()}\n")
            lock_fh.flush()
        except BlockingIOError:
            print(f"ERROR: Another rendering benchmark is already running ({lock_path}). Aborting.", file=sys.stderr)
            lock_fh.close()
            return 1

    try:
        return (
            0
            if run(
                args.output_dir,
                e2e_only=args.e2e_only,
                suite1_only=args.suite1_only,
                only_e2e_modes=args.only_e2e_modes,
            )
            else 1
        )
    finally:
        if lock_fh is not None:
            lock_fh.close()


if __name__ == "__main__":
    sys.exit(main())
