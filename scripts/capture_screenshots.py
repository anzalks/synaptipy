#!/usr/bin/env python3
"""
Headless screenshot capture for Synaptipy documentation.

Each run:
  1. Launches MainWindow using the offscreen Qt platform (no display required).
  2. Loads real example electrophysiology files and configures specific
     analysis scenarios so that every screenshot reflects genuine data.
  3. Captures the Explorer tab (multi-trial and multichannel views), the
     Analyser tab (all five core module tabs with relevant methods and
     parameters), popup plots produced by analyses (I-V curve, F-I curve,
     phase plane), and the Exporter tab.
  4. Removes any PNG in the output directory that was NOT produced this run.

Example data used
-----------------
- ``2023_04_11_0021.abf`` -- single-channel current-clamp, 20 trials, 500 ms,
  action potentials; used for spike analysis, excitability, phase plane.
- ``2023_04_11_0022.abf`` -- four channels (IN0, FrameTTL, Photodiode, Field),
  3 trials, 17.1 s; used for evoked-response (optogenetics) and synaptic-event
  screenshots.
- ``240326_003.wcp``      -- single-channel voltage-clamp (Im0, pA), 42 trials,
  981.7 ms; used for intrinsic-property screenshots (Rin, tau, capacitance,
  I-V curve, baseline RMP).

Usage::

    python scripts/capture_screenshots.py
    python scripts/capture_screenshots.py --output-dir /custom/path

Exit codes:
  0 - all screenshots written successfully
  1 - one or more screenshots failed
"""

import argparse
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Must be set before the first PySide6 import.
# ---------------------------------------------------------------------------
if "QT_QPA_PLATFORM" not in os.environ:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

_SCRIPT_DIR = Path(__file__).parent.resolve()
_PROJECT_ROOT = _SCRIPT_DIR.parent

# Put src/ on the path so the editable install is not required.
sys.path.insert(0, str(_PROJECT_ROOT / "src"))

_DEFAULT_OUTPUT_DIR = _PROJECT_ROOT / "docs" / "tutorial" / "screenshots"
_EXAMPLES_DATA = _PROJECT_ROOT / "examples" / "data"
_WINDOW_W = 1280
_WINDOW_H = 800

# Paths to example recordings bundled with the repository.
_ABF19 = _EXAMPLES_DATA / "2023_04_11_0019.abf"  # current-clamp, -20 pA hyperpolarising step
_ABF21 = _EXAMPLES_DATA / "2023_04_11_0021.abf"  # current-clamp, action potentials
_ABF22 = _EXAMPLES_DATA / "2023_04_11_0022.abf"  # multichannel, optogenetics
_WCP03 = _EXAMPLES_DATA / "240326_003.wcp"  # voltage-clamp, intrinsic properties

# Chan IDs as returned by NeoAdapter (numeric string keys, zero-indexed):
#   ABF21: '0' = IN0 (mV)
#   ABF22: '0' = IN0 (mV), '1' = FrameTTL (mV), '2' = Photodiode (mV), '3' = Field (mV)
#   WCP03: '0' = Im0 (pA)


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------


def _pump(n: int = 5) -> None:
    """Drain the Qt event queue *n* times so widgets repaint."""
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    for _ in range(n):
        QApplication.processEvents()


def _wait_explorer_load(explorer: Any, timeout_s: float = 15.0) -> None:
    """Poll until the Explorer tab finishes its background file load."""
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    # Brief initial pump to allow the load to start.
    _pump(3)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if not getattr(explorer, "_is_loading", False):
            break
        time.sleep(0.05)
    # Extra draining to allow deferred paint events to execute.
    _pump(20)


def _wait_data_load(tab: Any, timeout_s: float = 15.0) -> None:
    """Poll until an analysis tab re-enables itself after async data loading."""
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    # Brief initial pump so that any disable() call from _on_analysis_item_selected
    # has already propagated before we start polling.
    _pump(3)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if tab.isEnabled():
            break
        time.sleep(0.05)
    _pump(5)


def _safe_name(text: str) -> str:
    """Convert a display label to a filesystem-safe lowercase stem."""
    return (
        text.lower()
        .replace(" ", "_")
        .replace("/", "-")
        .replace("(", "")
        .replace(")", "")
        .replace(".", "")
        .replace("+", "")
    )


def _grab(widget: Any, dest: Path) -> None:
    """Capture *widget* to *dest* as a PNG file, creating parent dirs as needed."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    pixmap = widget.grab()
    pixmap.save(str(dest), "PNG")
    print(f"  [ok] {dest.name}")


def _grab_annotated(main_window: Any, dest: Path, target_widget: Any, style: str = "box") -> None:
    """Capture main_window to dest, drawing an annotation over target_widget.

    Before grabbing, scrolls the target_widget into view if it is inside a QScrollArea.
    style: "box" (red bounding box) or "circle" (semi-transparent yellow circle).
    """
    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtGui import QColor, QPainter, QPen
    from PySide6.QtWidgets import QApplication, QScrollArea

    if target_widget is None:
        return _grab(main_window, dest)

    # 1. Scroll target widget into view (centered)
    parent = target_widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QScrollArea):
            # force layout updates
            QApplication.sendPostedEvents()
            content_widget = parent.widget()
            if content_widget:
                _pump(10)
                # Ensure mapping is correct from the target widget to the scroll area's content
                widget_y = target_widget.mapTo(content_widget, QPoint(0, 0)).y()
                bar = parent.verticalScrollBar()
                # Center the widget vertically in the scroll area viewport
                target_val = widget_y - (parent.viewport().height() // 2) + (target_widget.height() // 2)
                bar.setValue(int(max(bar.minimum(), min(target_val, bar.maximum()))))
                _pump(25)  # give enough time to render completely
            break
        parent = parent.parentWidget()

    # 2. Grab the pixmap
    dest.parent.mkdir(parents=True, exist_ok=True)
    pixmap = main_window.grab()

    # 3. Map coordinates
    rect = target_widget.rect()
    top_left = target_widget.mapTo(main_window, rect.topLeft())
    bottom_right = target_widget.mapTo(main_window, rect.bottomRight())
    mapped_rect = QRect(top_left, bottom_right)

    # 4. Draw annotation
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    if style == "box":
        pen = QPen(QColor(255, 0, 0, 200))  # Red
        pen.setWidth(4)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(mapped_rect.adjusted(-4, -4, 4, 4))
    elif style == "circle":
        pen = QPen(QColor(255, 200, 0, 255))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.setBrush(QColor(255, 200, 0, 100))  # Transparent yellow
        center = mapped_rect.center()
        radius = max(mapped_rect.width(), mapped_rect.height()) // 2 + 5
        painter.drawEllipse(center, radius, radius)

    painter.end()

    pixmap.save(str(dest), "PNG")
    print(f"  [ok] {dest.name} (annotated)")


# ---------------------------------------------------------------------------
# Data-loading helpers
# ---------------------------------------------------------------------------


def _load_explorer(window: Any, path: Path, file_list: List[Path], index: int) -> None:
    """Load *path* into the Explorer tab and wait for the background thread."""
    window.tab_widget.setCurrentIndex(0)
    _pump(3)
    window.explorer_tab.load_recording_data(path, file_list, index)
    _wait_explorer_load(window.explorer_tab)


def _set_analysis_source(sm: Any, path: Path) -> None:
    """Set a single-file analysis source in SessionManager.

    This populates each sub-tab's internal analysis-items list via the
    ``selected_analysis_items_changed`` signal chain.  The data load itself is
    deferred and must be awaited via ``_wait_data_load`` after switching to the
    target sub-tab.
    """
    sm.selected_analysis_items = [{"path": path, "target_type": "Recording", "trial_index": None}]
    _pump(5)


# ---------------------------------------------------------------------------
# Analyser-tab helpers
# ---------------------------------------------------------------------------


def _find_sub_tab(analyser: Any, label: str) -> Tuple[int, Optional[Any]]:
    """Return the (index, widget) of the sub-tab whose display label matches *label*."""
    tw = analyser.sub_tab_widget
    for i in range(tw.count()):
        if tw.tabText(i) == label:
            return i, tw.widget(i)
    return -1, None


def _activate_sub_tab(window: Any, analyser: Any, label: str) -> Optional[Any]:
    """Switch to the Analyser top tab, then to the named sub-tab.

    Switching the sub-tab index triggers ``_on_tab_changed`` which starts an
    asynchronous data load for the newly visible tab.  This function waits for
    that load to complete before returning.
    """
    window.tab_widget.setCurrentIndex(1)
    _pump(3)
    idx, tab = _find_sub_tab(analyser, label)
    if idx < 0 or tab is None:
        print(f"  [warn] sub-tab '{label}' not found", file=sys.stderr)
        return None
    analyser.sub_tab_widget.setCurrentIndex(idx)
    _wait_data_load(tab)
    return tab


def _set_method(tab: Any, method_label: str) -> None:
    """Switch the method-selector combobox to *method_label* and drain the event queue."""
    cb = getattr(tab, "method_combobox", None)
    if cb is None:
        return
    cb.setCurrentText(method_label)
    from PySide6.QtWidgets import QApplication

    QApplication.sendPostedEvents()
    _pump(30)
    # Force any scroll area adjustments
    from PySide6.QtWidgets import QScrollArea

    for scroll in tab.findChildren(QScrollArea):
        if scroll.widget():
            scroll.widget().layout().activate()
            scroll.widget().adjustSize()
    _pump(30)


def _set_channel(tab: Any, chan_id: str) -> None:
    """Select the channel whose userData equals *chan_id* in the signal-channel combobox."""
    cb = getattr(tab, "signal_channel_combobox", None)
    if cb is None:
        return
    for i in range(cb.count()):
        if cb.itemData(i) == chan_id:
            cb.setCurrentIndex(i)
            _pump(3)
            return


def _get_param_widget(tab: Any, name: str) -> Optional[Any]:
    """Retrieve a parameter widget by name from the tab's param_generator."""
    pg = getattr(tab, "param_generator", None)
    if pg is None:
        return None
    return pg.widgets.get(name)


def _set_param(tab: Any, name: str, value: Any) -> None:
    """Set a scalar parameter widget by name via the tab's param_generator."""
    widget = _get_param_widget(tab, name)
    if widget is None:
        return
    if isinstance(value, bool) and hasattr(widget, "setChecked"):
        widget.setChecked(value)
    elif hasattr(widget, "setValue"):
        widget.setValue(value)
    elif hasattr(widget, "setCurrentText"):
        widget.setCurrentText(str(value))
    elif hasattr(widget, "setText"):
        # FileBrowseWidget and QLineEdit
        widget.setText(str(value))
    _pump(2)


def _set_trial(tab: Any, trial_index: int) -> None:
    """Select a single trial by 0-based index in the data-source combobox.

    Has no effect when the combobox is absent or does not contain a matching
    entry (e.g. when the tab is configured for multi-trial analysis).
    """
    cb = getattr(tab, "data_source_combobox", None)
    if cb is None:
        return
    for i in range(cb.count()):
        if cb.itemData(i) == trial_index:
            cb.setCurrentIndex(i)
            _pump(3)
            return


def _run_analysis(tab: Any) -> None:
    """Trigger analysis without opening modal QMessageBox dialogs in offscreen mode."""
    from unittest.mock import patch  # noqa: PLC0415

    from PySide6.QtWidgets import QMessageBox  # noqa: PLC0415

    if hasattr(tab, "_trigger_analysis"):
        with (
            patch.object(QMessageBox, "warning", side_effect=lambda *_a, **_kw: QMessageBox.StandardButton.Ok),
            patch.object(QMessageBox, "critical", side_effect=lambda *_a, **_kw: QMessageBox.StandardButton.Ok),
            patch.object(QMessageBox, "information", side_effect=lambda *_a, **_kw: QMessageBox.StandardButton.Ok),
        ):
            try:
                tab._trigger_analysis()
            except Exception as exc:
                print(f"  [warn] analysis raised: {exc}", file=sys.stderr)
    _pump(10)


def _grab_popups(tab: Any, dest_stem: str, output_dir: Path) -> List[str]:
    """Capture the most recent popup window created by the last analysis run."""
    captured: List[str] = []
    popups: List[Any] = [p for p in getattr(tab, "_popup_windows", []) if p is not None]
    if popups:
        fname = f"{dest_stem}_popup.png"
        _grab(popups[-1], output_dir / fname)
        captured.append(fname)
    return captured


# ---------------------------------------------------------------------------
# Explorer screenshots
# ---------------------------------------------------------------------------


def _get_or_create_cursor_manager(canvas: Any) -> Optional[Any]:
    """Return the canvas cursor manager, creating a headless instance if absent."""
    cm = getattr(canvas, "cursor_manager", None)
    if cm is None:
        from synaptipy.shared.cursor_manager import CursorToolManager  # noqa: PLC0415

        plots = list(canvas.channel_plots.values())
        if plots:
            cm = CursorToolManager(canvas.widget, plots[0].scene())
            cm.set_cursor_enabled(True)
            cm.set_delta_mode_enabled(True)
    return cm


def _setup_and_capture_base_view(window: Any, output_dir: Path) -> List[str]:
    """Load the primary current-clamp recording and capture the base Explorer view."""
    _load_explorer(window, _ABF21, [_ABF21], 0)
    _pump(5)
    _grab(window, output_dir / "explorer_tab.png")
    return ["explorer_tab.png"]


def _setup_and_capture_cursors(window: Any, output_dir: Path) -> List[str]:
    """Enable delta cursors on the loaded ABF21 recording and capture the Explorer.

    Assumes ABF21 is already loaded in the Explorer (call after
    ``_setup_and_capture_base_view``).  Cleans up cursor state before returning
    so subsequent screenshots are not affected.
    """
    captured: List[str] = []
    explorer = window.explorer_tab
    try:
        explorer.cursor_cb.setChecked(True)
        _pump(3)
        explorer.delta_cb.setChecked(True)
        _pump(3)

        canvas = explorer.plot_canvas
        cm = _get_or_create_cursor_manager(canvas)

        if cm is not None:
            plots = list(canvas.channel_plots.values())
            if plots:
                plot = plots[0]
                cm.set_cursor_enabled(True)
                cm.set_delta_mode_enabled(True)
                # Place first cursor at ~100 ms (mid-spike), second at ~250 ms.
                cm.handle_delta_click(0.100, 40.0, plot)
                _pump(3)
                cm.handle_delta_click(0.250, 35.0, plot)
                _pump(5)

        _grab(window, output_dir / "explorer_tab_cursors.png")
        captured.append("explorer_tab_cursors.png")

        # Teardown: clear cursors and reset UI checkboxes.
        if cm is not None:
            cm.clear()
        explorer.cursor_cb.setChecked(False)
        explorer.delta_cb.setChecked(False)
        _pump(3)
    except Exception as exc:
        print(f"  [warn] cursor screenshot: {exc}", file=sys.stderr)
    return captured


def _setup_and_capture_multichannel(window: Any, output_dir: Path) -> List[str]:
    """Load the four-channel optogenetics recording and capture the Explorer."""
    _load_explorer(window, _ABF22, [_ABF22], 0)
    _pump(5)
    _grab(window, output_dir / "explorer_tab_multichannel.png")
    return ["explorer_tab_multichannel.png"]


def _setup_and_capture_voltage_clamp(window: Any, output_dir: Path) -> List[str]:
    """Load the voltage-clamp recording and capture the Explorer."""
    _load_explorer(window, _WCP03, [_WCP03], 0)
    _pump(5)
    _grab(window, output_dir / "explorer_tab_voltageclamp.png")
    return ["explorer_tab_voltageclamp.png"]


def _capture_explorer_screenshots(window: Any, output_dir: Path) -> List[str]:
    """Load each example recording into the Explorer and capture the result."""
    captured: List[str] = []
    if _ABF21.exists():
        captured.extend(_setup_and_capture_base_view(window, output_dir))
        captured.extend(_setup_and_capture_cursors(window, output_dir))
    if _ABF22.exists():
        captured.extend(_setup_and_capture_multichannel(window, output_dir))
    if _WCP03.exists():
        captured.extend(_setup_and_capture_voltage_clamp(window, output_dir))
    return captured


def _capture_protocol_map(window: Any, output_dir: Path) -> List[str]:
    """Capture recorded evidence and a reviewed Protocol Map assignment.

    The bundled recording is used so genuine Neo evidence is shown whenever
    available. A labelled visual fixture is added only when its file contains
    no command or TTL evidence, ensuring the documented selector is covered.
    """
    from synaptipy.application.gui.dialogs.protocol_map_dialog import ProtocolMapDialog  # noqa: PLC0415
    from synaptipy.core.protocols import ProtocolAssignment, ProtocolSource  # noqa: PLC0415

    if not _ABF21.exists():
        print("  [warn] ABF21 not found - skipping Protocol Map screenshot", file=sys.stderr)
        return []

    window.tab_widget.setCurrentIndex(0)
    _load_explorer(window, _ABF21, [_ABF21], 0)
    recording = window.explorer_tab.current_recording
    if recording is None:
        print("  [warn] Protocol Map screenshot has no loaded recording", file=sys.stderr)
        return []

    has_detected_evidence = any(
        assignment.source == ProtocolSource.RECORDED and assignment.parameters.get("auto_detected") is True
        for assignment in recording.protocol_map.assignments
    )
    if not has_detected_evidence:
        recording.protocol_map.add(
            ProtocolAssignment(
                protocol_family="recorded_evidence",
                trial_indices=(0, 1, 2),
                label="Example detected command waveform",
                source=ProtocolSource.RECORDED,
                parameters={
                    "auto_detected": True,
                    "evidence_type": "command_waveform",
                    "command": "screenshot_fixture",
                },
                is_analysis_segment=False,
            )
        )

    recording.protocol_map.add(
        ProtocolAssignment(
            protocol_family="current_step",
            trial_indices=(0, 1, 2),
            start_time=0.05,
            end_time=0.45,
            label="Current-step series",
            source=ProtocolSource.MANUAL,
            parameters={"current_steps": "manual"},
            verified=True,
        )
    )
    recording.protocol_map.add(
        ProtocolAssignment(
            protocol_family="custom",
            trial_indices=(0,),
            start_time=0.1,
            end_time=0.15,
            label="Acquisition note",
            source=ProtocolSource.MANUAL,
            is_analysis_segment=False,
        )
    )

    dialog = ProtocolMapDialog(recording, current_trial=0, parent=window)
    dialog.show()
    _pump(15)
    _grab(dialog, output_dir / "explorer_protocol_map.png")
    dialog.close()
    _pump(3)
    return ["explorer_protocol_map.png"]


def _capture_batch_compatible_average(window: Any, output_dir: Path) -> List[str]:
    """Capture the batch option that keeps incompatible protocols separate."""
    from synaptipy.application.gui.batch_dialog import BatchAnalysisDialog  # noqa: PLC0415

    if not _ABF21.exists():
        print("  [warn] ABF21 not found - skipping batch-compatible-average screenshot", file=sys.stderr)
        return []

    dialog = BatchAnalysisDialog(
        files=[_ABF21],
        pipeline_config=[{"analysis": "rmp_analysis", "scope": "all_trials", "params": {}}],
        parent=window,
    )
    dialog.cross_file_avg_checkbox.setChecked(True)
    dialog.show()
    _pump(15)
    _grab(dialog, output_dir / "batch_compatible_cross_file_average.png")
    dialog.close()
    _pump(3)
    return ["batch_compatible_cross_file_average.png"]


# ---------------------------------------------------------------------------
# Intrinsic Properties screenshots (WCP voltage-clamp file)
# ---------------------------------------------------------------------------


def _capture_intrinsic_properties(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture the Intrinsic Properties tab with the current-clamp passive-step example file."""
    captured: List[str] = []
    primary_cc = _ABF19 if _ABF19.exists() else _WCP03
    if not primary_cc.exists():
        return captured

    _set_analysis_source(sm, primary_cc)

    tab = _activate_sub_tab(window, analyser, "Intrinsic Properties")
    if tab is None:
        return captured

    # Module-level overview with default method.
    _grab(window, output_dir / "analyser_intrinsic_properties.png")
    captured.append("analyser_intrinsic_properties.png")

    # ---- Baseline (RMP) ----
    _set_method(tab, "Baseline (RMP)")
    _set_param(tab, "baseline_start", 0.0)
    _set_param(tab, "baseline_end", 0.15)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_intrinsic_properties_baseline_rmp.png",
        getattr(tab, "method_combobox", None),
        style="box",
    )
    captured.append("analyser_intrinsic_properties_baseline_rmp.png")
    captured.extend(_grab_popups(tab, "analyser_intrinsic_properties_baseline_rmp", output_dir))

    # ---- Input Resistance (ABF19: -20 pA hyperpolarising step 200-300 ms) ----
    _set_method(tab, "Input Resistance")
    _set_param(tab, "current_amplitude", -20.0)
    _set_param(tab, "baseline_start", 0.0)
    _set_param(tab, "baseline_end", 0.19)
    _set_param(tab, "response_start", 0.2)
    _set_param(tab, "response_end", 0.3)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_intrinsic_properties_input_resistance.png",
        _get_param_widget(tab, "response_end"),
        style="box",
    )
    captured.append("analyser_intrinsic_properties_input_resistance.png")

    # ---- Tau (Time Constant) on ABF19 (-20 pA step onset at 200 ms) ----
    _set_method(tab, "Tau (Time Constant)")
    _set_param(tab, "stim_start_time", 0.2)
    _set_param(tab, "fit_duration", 0.08)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_intrinsic_properties_tau_time_constant.png",
        _get_param_widget(tab, "fit_duration"),
        style="box",
    )
    captured.append("analyser_intrinsic_properties_tau_time_constant.png")

    # ---- Capacitance (ABF19: CC, -20 pA step) ----
    if _ABF19.exists():
        if tab is not None:
            _set_method(tab, "Capacitance")
            _set_param(tab, "mode", "Current-Clamp")
            _set_param(tab, "current_amplitude_pa", -20.0)
            _set_param(tab, "baseline_start_s", 0.0)
            _set_param(tab, "baseline_end_s", 0.19)
            _set_param(tab, "response_start_s", 0.2)
            _set_param(tab, "response_end_s", 0.3)
            _run_analysis(tab)
            _grab_annotated(
                window,
                output_dir / "analyser_intrinsic_properties_capacitance.png",
                _get_param_widget(tab, "response_end_s"),
                style="box",
            )
            captured.append("analyser_intrinsic_properties_capacitance.png")

            # ---- Sag Ratio (Ih) on ABF19 ----
            _set_method(tab, "Sag Ratio (Ih)")
            _set_param(tab, "baseline_start", 0.0)
            _set_param(tab, "baseline_end", 0.19)
            _set_param(tab, "peak_window_start", 0.2)
            _set_param(tab, "peak_window_end", 0.23)
            _set_param(tab, "ss_window_start", 0.27)
            _set_param(tab, "ss_window_end", 0.3)
            _run_analysis(tab)
            _grab_annotated(
                window,
                output_dir / "analyser_intrinsic_properties_sag_ratio_ih.png",
                _get_param_widget(tab, "ss_window_end"),
                style="box",
            )
            captured.append("analyser_intrinsic_properties_sag_ratio_ih.png")

    # ---- I-V Curve (ABF21: CC, current steps, current injection 75-325 ms) ----
    _set_analysis_source(sm, _ABF21)
    tab = _activate_sub_tab(window, analyser, "Intrinsic Properties")
    if tab is not None:
        _set_method(tab, "I-V Curve")
        _set_param(tab, "baseline_start", 0.0)
        _set_param(tab, "baseline_end", 0.075)
        _set_param(tab, "response_start", 0.075)
        _set_param(tab, "response_end", 0.325)
        _run_analysis(tab)
        _grab_annotated(
            window,
            output_dir / "analyser_intrinsic_properties_i-v_curve.png",
            _get_param_widget(tab, "response_end"),
            style="box",
        )
        captured.append("analyser_intrinsic_properties_i-v_curve.png")
        captured.extend(_grab_popups(tab, "analyser_intrinsic_properties_i-v_curve", output_dir))

    return captured


# ---------------------------------------------------------------------------
# Spike Analysis screenshots (ABF21 current-clamp with action potentials)
# ---------------------------------------------------------------------------


def _capture_spike_analysis(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture the Spike Analysis tab with the single-channel action-potential file."""
    captured: List[str] = []
    if not _ABF21.exists():
        return captured

    _set_analysis_source(sm, _ABF21)

    tab = _activate_sub_tab(window, analyser, "Spike Analysis")
    if tab is None:
        return captured

    _grab(window, output_dir / "analyser_spike_analysis.png")
    captured.append("analyser_spike_analysis.png")

    # ---- Spike Detection (Trial 18 = index 17 shows clear APs) ----
    _set_method(tab, "Spike Detection")
    _set_param(tab, "threshold", -20.0)
    _set_trial(tab, 17)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_spike_analysis_spike_detection.png",
        _get_param_widget(tab, "threshold"),
        style="box",
    )
    captured.append("analyser_spike_analysis_spike_detection.png")

    # ---- Phase Plane (produces a popup dV/dt vs V plot) ----
    _set_method(tab, "Phase Plane")
    _set_trial(tab, 17)
    _run_analysis(tab)
    _grab(window, output_dir / "analyser_spike_analysis_phase_plane.png")
    captured.append("analyser_spike_analysis_phase_plane.png")
    captured.extend(_grab_popups(tab, "analyser_spike_analysis_phase_plane", output_dir))

    return captured


# ---------------------------------------------------------------------------
# Excitability screenshots (ABF21 - firing-rate-current relationship)
# ---------------------------------------------------------------------------


def _capture_excitability(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture the Excitability tab with the multi-trial action-potential file."""
    captured: List[str] = []
    if not _ABF21.exists():
        return captured

    _set_analysis_source(sm, _ABF21)

    tab = _activate_sub_tab(window, analyser, "Excitability")
    if tab is None:
        return captured

    _grab(window, output_dir / "analyser_excitability.png")
    captured.append("analyser_excitability.png")

    # ---- Excitability (F-I curve popup) ----
    _set_method(tab, "Excitability")
    _set_param(tab, "threshold", -20.0)
    # Current step is injected from 75 ms to 325 ms in the ABF21 recording.
    _set_param(tab, "analysis_start_s", 0.075)
    _set_param(tab, "analysis_end_s", 0.325)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_excitability_excitability.png",
        _get_param_widget(tab, "analysis_end_s"),
        style="box",
    )
    captured.append("analyser_excitability_excitability.png")
    captured.extend(_grab_popups(tab, "analyser_excitability_excitability", output_dir))

    # ---- Burst Analysis (Trial 18 shows a clear burst) ----
    _set_method(tab, "Burst Analysis")
    _set_param(tab, "threshold", -20.0)
    _set_param(tab, "analysis_start_s", 0.075)
    _set_param(tab, "analysis_end_s", 0.325)
    _set_trial(tab, 17)
    _run_analysis(tab)
    _grab(window, output_dir / "analyser_excitability_burst_analysis.png")
    captured.append("analyser_excitability_burst_analysis.png")

    # ---- Spike Train Dynamics (ISI popup; Trial 18) ----
    _set_method(tab, "Spike Train Dynamics")
    _set_param(tab, "spike_threshold", -20.0)
    _set_param(tab, "analysis_start_s", 0.075)
    _set_param(tab, "analysis_end_s", 0.325)
    _set_trial(tab, 17)
    _run_analysis(tab)
    _grab(window, output_dir / "analyser_excitability_spike_train_dynamics.png")
    captured.append("analyser_excitability_spike_train_dynamics.png")
    captured.extend(_grab_popups(tab, "analyser_excitability_spike_train_dynamics", output_dir))

    return captured


# ---------------------------------------------------------------------------
# Synaptic Events screenshots (ABF22 - four-channel recording)
# ---------------------------------------------------------------------------


def _capture_synaptic_events(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture the Synaptic Events tab using the multichannel recording."""
    captured: List[str] = []
    if not _ABF22.exists():
        return captured

    _set_analysis_source(sm, _ABF22)

    tab = _activate_sub_tab(window, analyser, "Synaptic Events")
    if tab is None:
        return captured

    # Use IN0 (chan_id '0') as the primary signal channel.
    _set_channel(tab, "0")

    _grab(window, output_dir / "analyser_synaptic_events.png")
    captured.append("analyser_synaptic_events.png")

    # ---- Amplitude (Threshold Based) ----
    _set_method(tab, "Amplitude")
    _set_param(tab, "direction", "positive")
    _set_param(tab, "compute_kinetics", False)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_synaptic_events_threshold_based.png",
        _get_param_widget(tab, "direction"),
        style="box",
    )
    captured.append("analyser_synaptic_events_threshold_based.png")

    # ---- Template (Deconvolution) ----
    _set_method(tab, "Template")
    _set_param(tab, "direction", "positive")
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_synaptic_events_deconvolution_custom.png",
        _get_param_widget(tab, "direction"),
        style="box",
    )
    captured.append("analyser_synaptic_events_deconvolution_custom.png")

    # ---- Amplitude + Bi-Exponential Kinetics ----
    _set_method(tab, "Amplitude")
    _set_param(tab, "direction", "positive")
    _set_param(tab, "compute_kinetics", True)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_synaptic_events_baseline_peak_kinetics.png",
        _get_param_widget(tab, "compute_kinetics") or getattr(tab, "method_combobox", None),
        style="box",
    )
    captured.append("analyser_synaptic_events_baseline_peak_kinetics.png")

    return captured


# ---------------------------------------------------------------------------
# Evoked Responses screenshots (ABF22 - FrameTTL optogenetics channel)
# ---------------------------------------------------------------------------


def _capture_evoked_responses(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture the Evoked Responses tab using the optogenetics recording."""
    captured: List[str] = []
    if not _ABF22.exists():
        return captured

    _set_analysis_source(sm, _ABF22)

    tab = _activate_sub_tab(window, analyser, "Evoked Responses")
    if tab is None:
        return captured

    _grab(window, output_dir / "analyser_evoked_responses.png")
    captured.append("analyser_evoked_responses.png")

    # ---- Evoked Sync (optogenetics; TTL trigger = FrameTTL, chan_id '1') ----
    _set_method(tab, "Evoked Sync")
    # Select IN0 (chan_id '0') as primary signal, FrameTTL ('1') as the TTL source
    # via the secondary channel combobox when available.
    _set_channel(tab, "0")
    sec_cb = getattr(tab, "_secondary_channel_combobox", None)
    if sec_cb is not None:
        for i in range(sec_cb.count()):
            if sec_cb.itemData(i) == "1":
                sec_cb.setCurrentIndex(i)
                _pump(2)
                break
    _run_analysis(tab)
    _grab(window, output_dir / "analyser_evoked_responses_evoked_sync.png")
    captured.append("analyser_evoked_responses_evoked_sync.png")

    # ---- Paired-Pulse Ratio ----
    _set_method(tab, "Paired-Pulse Ratio")
    _set_param(tab, "polarity", "positive")
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_evoked_responses_paired-pulse_ratio.png",
        _get_param_widget(tab, "polarity"),
        style="box",
    )
    captured.append("analyser_evoked_responses_paired-pulse_ratio.png")

    # ---- Stimulus Train (STP) ----
    _set_method(tab, "Stimulus Train (STP)")
    _set_param(tab, "polarity", "positive")
    _set_param(tab, "use_ttl", True)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_evoked_responses_stimulus_train_stp.png",
        _get_param_widget(tab, "use_ttl"),
        style="box",
    )
    captured.append("analyser_evoked_responses_stimulus_train_stp.png")
    captured.extend(_grab_popups(tab, "analyser_evoked_responses_stimulus_train_stp", output_dir))

    return captured


# ---------------------------------------------------------------------------
# Ion Channels screenshots (voltage-clamp NWB fixtures)
# ---------------------------------------------------------------------------


def _write_vc_nwb_fixture(
    dest: Path,
    trials: List[Any],
    cmd_trials: Optional[List[Any]],
    fs: float,
    description: str,
) -> Path:
    """Export a deterministic voltage-clamp NWB fixture for documentation screenshots."""
    import uuid  # noqa: PLC0415
    from datetime import datetime, timezone  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415

    from synaptipy.core.data_model import Channel, Recording  # noqa: PLC0415
    from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter  # noqa: PLC0415

    ch = Channel(
        id="0",
        name="Im_VC",
        units="pA",
        sampling_rate=fs,
        data_trials=[np.asarray(tr, dtype=np.float64) for tr in trials],
    )
    if cmd_trials is not None:
        ch.current_data_trials = [np.asarray(c, dtype=np.float64) for c in cmd_trials]
        ch.current_units = "mV"

    rec = Recording(source_file=dest)
    rec.sampling_rate = fs
    rec.channels = {"0": ch}
    NWBExporter().export(
        recording=rec,
        output_path=dest,
        session_metadata={
            "session_description": description,
            "identifier": str(uuid.uuid5(uuid.NAMESPACE_DNS, dest.name)),
            "session_start_time": datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc),
            "subject_id": "mouse_vc_demo",
            "species": "Mus musculus",
            "device_name": "MultiClamp 700B",
            "device_description": "Patch-clamp voltage-clamp amplifier",
            "recording_temperature": 34.0,
        },
    )
    return dest


def _create_ion_channel_fixtures(tmp_dir: Path) -> dict:
    """Synthesize five realistic voltage-clamp NWB recordings for the Ion Channels tutorial."""
    import numpy as np  # noqa: PLC0415

    rng = np.random.default_rng(202606)
    fs = 20000.0

    # 1. Step Activation family (-90 to +50 mV, Nav-like transient inward current)
    t_act = np.arange(int(0.12 * fs)) / fs
    v_steps = np.arange(-90.0, 55.0, 10.0)
    act_trials, act_cmds = [], []
    mask_step = (t_act >= 0.025) & (t_act < 0.10)
    t_rel = np.clip(t_act - 0.025, 0.0, None)
    for v in v_steps:
        g_inf = 28.0 / (1.0 + np.exp((-24.0 - v) / 5.8))
        env = (1.0 - np.exp(-t_rel / 0.0007)) ** 3 * np.exp(-t_rel / 0.0045)
        env_pk = float(np.max(env)) or 1.0
        i_tr = rng.normal(0.0, 6.0, size=t_act.size)
        i_tr[mask_step] += (g_inf * (v - 65.0)) * (env[mask_step] / env_pk)
        cmd = np.full_like(t_act, -90.0)
        cmd[mask_step] = v
        act_trials.append(i_tr)
        act_cmds.append(cmd)
    act_path = _write_vc_nwb_fixture(tmp_dir / "Nav_Activation_VC.nwb", act_trials, act_cmds, fs, "VC step activation")

    # 2. Two-Pulse Steady-State Inactivation (-120 to +10 mV prepulse, -10 mV test pulse)
    t_inact = np.arange(int(0.28 * fs)) / fs
    v_pre_list = np.arange(-120.0, 15.0, 10.0)
    inact_trials, inact_cmds = [], []
    m_pre = (t_inact >= 0.025) & (t_inact < 0.22)
    m_test = (t_inact >= 0.222) & (t_inact < 0.26)
    t_test_rel = np.clip(t_inact - 0.222, 0.0, None)
    env_test = (1.0 - np.exp(-t_test_rel / 0.0006)) ** 3 * np.exp(-t_test_rel / 0.0038)
    env_test /= float(np.max(env_test)) or 1.0
    for vp in v_pre_list:
        h_avail = 0.04 + 0.96 / (1.0 + np.exp((vp - (-58.0)) / 6.2))
        i_tr = rng.normal(0.0, 5.0, size=t_inact.size)
        g_pre = 22.0 / (1.0 + np.exp((-24.0 - vp) / 5.8))
        t_pre_rel = np.clip(t_inact - 0.025, 0.0, None)
        env_pre = (1.0 - np.exp(-t_pre_rel / 0.0007)) ** 3 * np.exp(-t_pre_rel / 0.0045)
        env_pre /= float(np.max(env_pre)) or 1.0
        i_tr[m_pre] += (g_pre * (vp - 65.0)) * env_pre[m_pre]
        i_tr[m_test] += (-1650.0 * h_avail) * env_test[m_test]
        cmd = np.full_like(t_inact, -100.0)
        cmd[m_pre] = vp
        cmd[m_test] = -10.0
        inact_trials.append(i_tr)
        inact_cmds.append(cmd)
    inact_path = _write_vc_nwb_fixture(
        tmp_dir / "Nav_Inactivation_VC.nwb", inact_trials, inact_cmds, fs, "VC steady-state inactivation"
    )

    # 3. Two-Pulse Recovery from Inactivation (variable Delta-t)
    t_rec = np.arange(int(0.24 * fs)) / fs
    dt_ms_list = np.array([2.0, 5.0, 9.0, 14.0, 20.0, 28.0, 38.0, 50.0, 65.0, 82.0])
    rec_trials, rec_cmds = [], []
    m_p1 = (t_rec >= 0.025) & (t_rec < 0.085)
    t_p1_rel = np.clip(t_rec - 0.025, 0.0, None)
    env_p1 = (1.0 - np.exp(-t_p1_rel / 0.0006)) ** 3 * np.exp(-t_p1_rel / 0.0035)
    env_p1 /= float(np.max(env_p1)) or 1.0
    for dt_ms in dt_ms_list:
        p2_on = 0.085 + dt_ms * 1e-3
        m_p2 = (t_rec >= p2_on) & (t_rec < p2_on + 0.025)
        t_p2_rel = np.clip(t_rec - p2_on, 0.0, None)
        env_p2 = (1.0 - np.exp(-t_p2_rel / 0.0006)) ** 3 * np.exp(-t_p2_rel / 0.0035)
        env_p2 /= float(np.max(env_p2)) or 1.0
        frac = 1.0 - 0.94 * np.exp(-dt_ms / 16.0)
        i_tr = rng.normal(0.0, 5.0, size=t_rec.size)
        i_tr[m_p1] += -1500.0 * env_p1[m_p1]
        i_tr[m_p2] += (-1500.0 * frac) * env_p2[m_p2]
        cmd = np.full_like(t_rec, -100.0)
        cmd[m_p1] = -10.0
        cmd[m_p2] = -10.0
        rec_trials.append(i_tr)
        rec_cmds.append(cmd)
    rec_path = _write_vc_nwb_fixture(tmp_dir / "Nav_Recovery_VC.nwb", rec_trials, rec_cmds, fs, "VC two-pulse recovery")

    # 4. Continuous Voltage Ramp (-100 to +60 mV)
    fs_ramp = 5000.0
    t_ramp = np.arange(int(1.25 * fs_ramp)) / fs_ramp
    m_rmp = (t_ramp >= 0.10) & (t_ramp <= 1.10)
    v_rmp = np.full_like(t_ramp, -100.0)
    v_rmp[m_rmp] = -100.0 + 160.0 * ((t_ramp[m_rmp] - 0.10) / 1.0)
    ramp_trials, ramp_cmds = [], []
    for _ in range(3):
        g_v = 18.0 / (1.0 + np.exp((-18.0 - v_rmp) / 8.0))
        i_tr = np.where(m_rmp, g_v * (v_rmp - (-82.0)), 0.0) + rng.normal(0.0, 3.0, size=t_ramp.size)
        ramp_trials.append(i_tr)
        ramp_cmds.append(v_rmp.copy())
    ramp_path = _write_vc_nwb_fixture(tmp_dir / "Kv_Ramp_VC.nwb", ramp_trials, ramp_cmds, fs_ramp, "VC linear ramp")

    # 5. Single-Channel Excised Patch (2-state telegraph openings at -80 mV)
    t_sc = np.arange(int(0.60 * fs)) / fs
    p_c2o = 1.0 / (0.014 * fs)
    p_o2c = 1.0 / (0.007 * fs)
    state = 0
    trace = np.zeros_like(t_sc)
    for idx in range(int(0.025 * fs), t_sc.size):
        if state == 0 and rng.random() < p_c2o:
            state = 1
        elif state == 1 and rng.random() < p_o2c:
            state = 0
        trace[idx] = -2.6 * state
    sc_trials = [trace + rng.normal(0.0, 0.22, size=t_sc.size)]
    sc_path = _write_vc_nwb_fixture(tmp_dir / "Patch_SingleChannel_VC.nwb", sc_trials, None, fs, "Single-channel patch")

    return {
        "activation": act_path,
        "inactivation": inact_path,
        "recovery": rec_path,
        "ramp": ramp_path,
        "single_channel": sc_path,
    }


def _grab_popup_index(tab: Any, dest_stem: str, output_dir: Path, popup_idx: int = -1) -> List[str]:
    """Capture a specific popup window index from *tab._popup_windows*."""
    popups: List[Any] = [p for p in getattr(tab, "_popup_windows", []) if p is not None]
    if not popups:
        return []
    chosen = popups[popup_idx] if (-len(popups) <= popup_idx < len(popups)) else popups[-1]
    fname = f"{dest_stem}_popup.png"
    _grab(chosen, output_dir / fname)
    return [fname]


def _reset_tab_popups(tab: Any) -> None:
    """Close and clear any popups left over from a previous sub-method capture."""
    if hasattr(tab, "close_popups"):
        tab.close_popups()
    elif hasattr(tab, "_popup_windows"):
        for win in list(tab._popup_windows):
            if win is not None:
                win.close()
        tab._popup_windows.clear()
    _pump(3)


def _capture_ion_channels(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture the 6th core tab (Ion Channels) across all five voltage-clamp methods."""
    captured: List[str] = []
    with tempfile.TemporaryDirectory(prefix="synaptipy-ion-docs-") as tmp_str:
        fixtures = _create_ion_channel_fixtures(Path(tmp_str))

        # 1. Overview & Activation (I-V & G-V)
        _set_analysis_source(sm, fixtures["activation"])
        tab = _activate_sub_tab(window, analyser, "Ion Channels")
        if tab is None:
            return captured
        _reset_tab_popups(tab)
        _set_method(tab, "Activation (I-V & G-V)")
        _set_param(tab, "measure_mode", "inward_peak")
        _set_param(tab, "fit_v_max_mv", 35.0)
        _reset_tab_popups(tab)
        _run_analysis(tab)
        _grab(window, output_dir / "analyser_ion_channels.png")
        captured.append("analyser_ion_channels.png")
        _grab_annotated(
            window,
            output_dir / "analyser_ion_channels_activation.png",
            _get_param_widget(tab, "fit_model") or getattr(tab, "method_combobox", None),
            style="box",
        )
        captured.append("analyser_ion_channels_activation.png")
        captured.extend(_grab_popup_index(tab, "analyser_ion_channels_activation", output_dir, -1))

        # 2. Inactivation (h_inf & Window) - auto-syncs cached Activation fit
        _set_analysis_source(sm, fixtures["inactivation"])
        tab = _activate_sub_tab(window, analyser, "Ion Channels")
        if tab is not None:
            _set_method(tab, "Inactivation (h_inf & Window)")
            _set_param(tab, "show_window_current", True)
            _set_param(tab, "use_cached_activation", True)
            _reset_tab_popups(tab)
            _run_analysis(tab)
            _grab_annotated(
                window,
                output_dir / "analyser_ion_channels_inactivation.png",
                _get_param_widget(tab, "show_window_current") or getattr(tab, "method_combobox", None),
                style="box",
            )
            captured.append("analyser_ion_channels_inactivation.png")
            captured.extend(_grab_popup_index(tab, "analyser_ion_channels_inactivation", output_dir, -1))

        # 3. Dynamic Kinetics (Two-pulse recovery from inactivation)
        _set_analysis_source(sm, fixtures["recovery"])
        tab = _activate_sub_tab(window, analyser, "Ion Channels")
        if tab is not None:
            _set_method(tab, "Dynamic Kinetics")
            _set_param(tab, "protocol_mode", "recovery_inactivation")
            _set_param(tab, "pulse1_start_s", 0.025)
            _set_param(tab, "pulse1_duration_s", 0.060)
            _set_param(tab, "pulse2_duration_s", 0.025)
            _set_param(tab, "auto_track_pulses", True)
            _reset_tab_popups(tab)
            _run_analysis(tab)
            _grab_annotated(
                window,
                output_dir / "analyser_ion_channels_dynamic_kinetics.png",
                _get_param_widget(tab, "protocol_mode") or getattr(tab, "method_combobox", None),
                style="box",
            )
            captured.append("analyser_ion_channels_dynamic_kinetics.png")
            captured.extend(_grab_popup_index(tab, "analyser_ion_channels_dynamic_kinetics", output_dir, 0))

        # 4. Voltage Ramp (Continuous I-V & G-V)
        _set_analysis_source(sm, fixtures["ramp"])
        tab = _activate_sub_tab(window, analyser, "Ion Channels")
        if tab is not None:
            _set_method(tab, "Voltage Ramp (Continuous I-V & G-V)")
            _set_param(tab, "e_rev_mode", "fixed_nernst")
            _set_param(tab, "fixed_e_rev_mv", -82.0)
            _set_param(tab, "fit_boltzmann_on_ramp", True)
            _reset_tab_popups(tab)
            _run_analysis(tab)
            _grab_annotated(
                window,
                output_dir / "analyser_ion_channels_voltage_ramp.png",
                _get_param_widget(tab, "fit_boltzmann_on_ramp") or getattr(tab, "method_combobox", None),
                style="box",
            )
            captured.append("analyser_ion_channels_voltage_ramp.png")
            captured.extend(_grab_popup_index(tab, "analyser_ion_channels_voltage_ramp", output_dir, -1))

        # 5. Unitary & Pharmacology (Single-Channel Patch idealization + histogram)
        _set_analysis_source(sm, fixtures["single_channel"])
        tab = _activate_sub_tab(window, analyser, "Ion Channels")
        if tab is not None:
            _set_method(tab, "Unitary & Pharmacology")
            _set_param(tab, "sub_mode", "single_channel_patch")
            _set_param(tab, "response_start_s", 0.025)
            _set_param(tab, "response_end_s", 0.58)
            _set_param(tab, "patch_voltage_mv", -80.0)
            _set_param(tab, "fixed_e_rev_mv", 0.0)
            _reset_tab_popups(tab)
            _run_analysis(tab)
            _grab_annotated(
                window,
                output_dir / "analyser_ion_channels_unitary_pharmacology.png",
                _get_param_widget(tab, "sub_mode") or getattr(tab, "method_combobox", None),
                style="box",
            )
            captured.append("analyser_ion_channels_unitary_pharmacology.png")
            captured.extend(_grab_popup_index(tab, "analyser_ion_channels_unitary_pharmacology", output_dir, 0))

    return captured


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# SpikeInterface plugin screenshots
# ---------------------------------------------------------------------------


def _capture_spike_interface_plugin(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture the Spike Detection (SpikeInterface) plugin tab.

    Two screenshots are produced:

    1. ``plugin_spike_interface_empty.png``  -- tab in default state, no run yet.
    2. ``plugin_spike_interface_detected.png`` -- after running; red vlines and
       scatter markers shown on the Field channel trace.  Only produced when
       spikeinterface is installed and the ABF22 example file exists.
    """
    captured: List[str] = []

    if not _ABF22.exists():
        print("  [warn] ABF22 example file not found -- skipping SpikeInterface screenshots", file=sys.stderr)
        return captured

    # Load the ABF22 4-channel recording (Field channel is id='3').
    _set_analysis_source(sm, _ABF22)

    tab = _activate_sub_tab(window, analyser, "Spike Detection (SpikeInterface)")
    if tab is None:
        print(
            "  [warn] 'Spike Detection (SpikeInterface)' sub-tab not found -- is the plugin installed?",
            file=sys.stderr,
        )
        return captured

    # Select the Field channel (id='3') so the screenshot shows the right trace.
    # Data source is left at the default (Average Trace) so all 3 evoked spikes
    # are visible at high SNR.
    _set_channel(tab, "3")
    _pump(3)

    # Screenshot 1: default empty state (Run Analysis button visible, no results).
    _grab(window, output_dir / "plugin_spike_interface_empty.png")
    captured.append("plugin_spike_interface_empty.png")

    # Configure parameters.
    _set_param(tab, "freq_min", 300.0)
    _set_param(tab, "freq_max", 6000.0)
    _set_param(tab, "threshold_mad", 5.0)
    _set_param(tab, "exclude_sweep_ms", 5.0)
    _set_param(tab, "peak_sign", "neg")
    _pump(3)

    # Screenshot 2: run analysis and show detected spikes.
    try:
        import spikeinterface  # noqa: F401

        _run_analysis(tab)
        _wait_data_load(tab, timeout_s=30.0)
        _pump(10)

        # Zoom to 0–12 s to show all 3 evoked spikes at distinct x-positions.
        try:
            pw = getattr(tab, "plot_widget", None)
            if pw is not None:
                pw.setXRange(0.0, 12.0, padding=0)
                _pump(3)
        except Exception as zoom_exc:
            print(f"  [warn] zoom failed: {zoom_exc}", file=sys.stderr)

        _grab(window, output_dir / "plugin_spike_interface_detected.png")
        captured.append("plugin_spike_interface_detected.png")
    except ImportError:
        print(
            "  [warn] spikeinterface not installed -- skipping inference screenshot",
            file=sys.stderr,
        )

    return captured


# ---------------------------------------------------------------------------
# miniML Events plugin screenshots
# ---------------------------------------------------------------------------


# Paths to the local miniML installation used for the inference screenshot.
# These are only used when the paths actually exist on the machine running
# capture_screenshots.py.  CI machines skip the inference screenshot.
_MINIML_CORE = Path.home() / "PycharmProjects" / "miniML" / "core"
_MINIML_MODEL = Path.home() / "PycharmProjects" / "miniML" / "models" / "GC_lstm_model.h5"


def _capture_miniml_plugin(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture the miniML Events plugin tab.

    Three screenshots are produced:
    1. ``plugin_miniml_empty.png`` -- tab in default empty state (Browse buttons visible).
    2. ``plugin_miniml_paths_filled.png`` -- paths typed in, threshold 0.3, no run yet.
    3. ``plugin_miniml_detected.png`` -- after running inference; event markers shown on
       the trace.  Only produced when the local miniML installation is found at
       ``~/PycharmProjects/miniML/``; skipped silently on CI.
    """
    captured: List[str] = []

    # Use WCP voltage-clamp file for miniML (designed for mEPSC-style VC data).
    # Fall back to ABF22 or ABF21 if WCP is absent.
    if _WCP03.exists():
        _set_analysis_source(sm, _WCP03)
    elif _ABF22.exists():
        _set_analysis_source(sm, _ABF22)
    elif _ABF21.exists():
        _set_analysis_source(sm, _ABF21)
    else:
        return captured

    tab = _activate_sub_tab(window, analyser, "miniML Events")
    if tab is None:
        print("  [warn] 'miniML Events' sub-tab not found -- is the plugin installed?", file=sys.stderr)
        return captured

    # Screenshot 1: default empty state showing Browse buttons.
    _grab(window, output_dir / "plugin_miniml_empty.png")
    captured.append("plugin_miniml_empty.png")

    # Screenshot 2: paths filled in, threshold 0.3.
    _set_param(tab, "miniml_core_path", str(_MINIML_CORE))
    _set_param(tab, "model_path", str(_MINIML_MODEL))
    _set_param(tab, "threshold", 0.3)
    _set_param(tab, "direction", "negative")
    _pump(3)
    _grab(window, output_dir / "plugin_miniml_paths_filled.png")
    captured.append("plugin_miniml_paths_filled.png")

    # Screenshot 3: run actual inference when the local miniML install exists.
    if _MINIML_CORE.exists() and _MINIML_MODEL.exists():
        # Switch to a single trial so event markers are clearly visible against
        # a clean trace rather than an averaged overlay.
        _set_trial(tab, 5)
        _pump(5)
        _run_analysis(tab)
        # TensorFlow inference is async -- wait until the tab re-enables itself.
        _wait_data_load(tab, timeout_s=120.0)
        _pump(10)
        _grab(window, output_dir / "plugin_miniml_detected.png")
        captured.append("plugin_miniml_detected.png")
    else:
        print(
            "  [warn] miniML not found locally -- skipping inference screenshot",
            file=sys.stderr,
        )

    return captured


# ---------------------------------------------------------------------------
# Cross-File Averaging screenshots
# ---------------------------------------------------------------------------


def _mark_trial(explorer: Any, path: Path, trial_index: int) -> None:
    """Directly inject a marked trial into the explorer's global_manual_trials list.

    This avoids the need to click through the UI; the data is loaded on the fly
    from the recording that is already in memory (via neo_adapter cache).
    """
    from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter  # noqa: PLC0415

    adapter = NeoAdapter()
    rec = adapter.read_recording(path)
    if rec is None:
        return
    raw_traces: dict = {}
    time_vectors: dict = {}
    for cid, ch in rec.channels.items():
        d = ch.get_data(trial_index)
        t = ch.get_relative_time_vector(trial_index)
        if d is not None and t is not None:
            raw_traces[cid] = d
            time_vectors[cid] = t
    if raw_traces:
        # De-duplicate before appending (mirrors ExplorerTab logic).
        already = any(m["path"] == path and m["trial_index"] == trial_index for m in explorer.global_manual_trials)
        if not already:
            explorer.global_manual_trials.append(
                {"path": path, "trial_index": trial_index, "raw_traces": raw_traces, "time_vectors": time_vectors}
            )


def _capture_cross_file_average(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:  # noqa: C901
    """Capture the cross-file averaging workflow across two files.

    Screenshots produced:
      1. ``explorer_tab_mark_trials.png`` - Explorer in Cycle Single Trial mode
         with two trials marked from ABF21 and the Analysis Set sidebar visible.
      2. ``analyser_cross_file_average.png`` - Analyser with Cross-File Average
         data source selected and the grand average plotted with per-file faint
         traces visible, and the "N items (M files)" header label.
    """
    captured: List[str] = []
    if not (_ABF21.exists() and _ABF19.exists()):
        print("  [warn] ABF21 or ABF19 not found - skipping cross-file average screenshots", file=sys.stderr)
        return captured

    explorer = window.explorer_tab

    # --- Step 1: Load ABF21 and switch to Cycle Single Trial mode ---
    window.tab_widget.setCurrentIndex(0)
    _pump(3)
    _load_explorer(window, _ABF21, [_ABF21, _ABF19], 0)
    explorer.config_panel.plot_mode_combo.setCurrentIndex(1)  # Cycle Single Trial
    _pump(5)

    # --- Step 2: Mark trial 5 and trial 12 from ABF21 ---
    _mark_trial(explorer, _ABF21, 5)
    _mark_trial(explorer, _ABF21, 12)
    explorer._update_global_avg_label()
    explorer._update_all_ui_state()
    _pump(3)

    # Screenshot: Explorer showing marked trials pending addition.
    _grab(window, output_dir / "explorer_tab_mark_trials.png")
    captured.append("explorer_tab_mark_trials.png")

    # Cleanup: clear marked trials and return to Overlay All + Average mode.
    explorer.global_manual_trials.clear()
    explorer._update_global_avg_label()
    explorer.config_panel.plot_mode_combo.setCurrentIndex(0)
    explorer._update_all_ui_state()
    _pump(3)

    return captured


# ---------------------------------------------------------------------------
# Stale-file cleanup
# ---------------------------------------------------------------------------


def _remove_stale(output_dir: Path, captured: List[str]) -> None:
    """Delete stale capture-managed PNGs without touching authored figures."""
    managed = {
        "analyser_evoked_responses.png",
        "analyser_evoked_responses_evoked_sync.png",
        "analyser_evoked_responses_paired-pulse_ratio.png",
        "analyser_evoked_responses_stimulus_train_stp.png",
        "analyser_evoked_responses_stimulus_train_stp_popup.png",
        "analyser_excitability.png",
        "analyser_excitability_burst_analysis.png",
        "analyser_excitability_excitability.png",
        "analyser_excitability_excitability_popup.png",
        "analyser_excitability_spike_train_dynamics.png",
        "analyser_excitability_spike_train_dynamics_popup.png",
        "analyser_intrinsic_properties.png",
        "analyser_intrinsic_properties_baseline_rmp.png",
        "analyser_intrinsic_properties_baseline_rmp_popup.png",
        "analyser_intrinsic_properties_capacitance.png",
        "analyser_intrinsic_properties_i-v_curve.png",
        "analyser_intrinsic_properties_i-v_curve_popup.png",
        "analyser_intrinsic_properties_input_resistance.png",
        "analyser_intrinsic_properties_sag_ratio_ih.png",
        "analyser_intrinsic_properties_tau_time_constant.png",
        "analyser_ion_channels.png",
        "analyser_ion_channels_activation.png",
        "analyser_ion_channels_activation_popup.png",
        "analyser_ion_channels_dynamic_kinetics.png",
        "analyser_ion_channels_dynamic_kinetics_popup.png",
        "analyser_ion_channels_inactivation.png",
        "analyser_ion_channels_inactivation_popup.png",
        "analyser_ion_channels_unitary_pharmacology.png",
        "analyser_ion_channels_unitary_pharmacology_popup.png",
        "analyser_ion_channels_voltage_ramp.png",
        "analyser_ion_channels_voltage_ramp_popup.png",
        "analyser_spike_analysis.png",
        "analyser_spike_analysis_phase_plane.png",
        "analyser_spike_analysis_phase_plane_popup.png",
        "analyser_spike_analysis_spike_detection.png",
        "analyser_synaptic_events.png",
        "analyser_synaptic_events_baseline_peak_kinetics.png",
        "analyser_synaptic_events_deconvolution_custom.png",
        "analyser_synaptic_events_threshold_based.png",
        "analyser_tab.png",
        "batch_compatible_cross_file_average.png",
        "explorer_protocol_map.png",
        "explorer_tab.png",
        "explorer_tab_cursors.png",
        "explorer_tab_mark_trials.png",
        "explorer_tab_multichannel.png",
        "explorer_tab_voltageclamp.png",
        "exporter_tab.png",
        "plugin_miniml_detected.png",
        "plugin_miniml_empty.png",
        "plugin_miniml_paths_filled.png",
        "plugin_spike_interface_detected.png",
        "plugin_spike_interface_empty.png",
    }
    captured_set = set(captured)
    removed: List[str] = []
    for png in output_dir.glob("*.png"):
        if png.name in managed and png.name not in captured_set:
            png.unlink()
            removed.append(png.name)

    if removed:
        print(f"\n[cleanup] Removed {len(removed)} stale screenshot(s):")
        for name in removed:
            print(f"  - {name}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def capture_protocol_map_only(output_dir: Path) -> bool:
    """Write just the Protocol Map tutorial image without pruning other images.

    This is useful when a documentation change needs one new screenshot. The
    default full capture remains the release-refresh command and still removes
    stale generated screenshots.
    """
    from PySide6.QtCore import QTimer  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from synaptipy.application.gui.main_window import MainWindow  # noqa: PLC0415
    from synaptipy.shared.theme_manager import ThemeMode, apply_theme  # noqa: PLC0415

    app = QApplication.instance() or QApplication(sys.argv)
    apply_theme(ThemeMode.DARK)

    try:
        import synaptipy.core.analysis  # noqa: F401 - register built-in analyses

        MainWindow._offer_session_restore = lambda self: None
        window = MainWindow()
        window.resize(_WINDOW_W, _WINDOW_H)
        window.show()
        _pump(10)
        captured = _capture_protocol_map(window, output_dir)
        window.close()
        _pump(3)
    except Exception:
        print("[ERROR] Protocol Map screenshot capture raised an exception:", file=sys.stderr)
        traceback.print_exc()
        captured = []

    QTimer.singleShot(0, app.quit)
    app.exec()
    return bool(captured)


def capture_batch_compatible_average_only(output_dir: Path) -> bool:
    """Write just the batch-compatible-average image without pruning images."""
    from PySide6.QtCore import QTimer  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from synaptipy.application.gui.main_window import MainWindow  # noqa: PLC0415
    from synaptipy.shared.theme_manager import ThemeMode, apply_theme  # noqa: PLC0415

    app = QApplication.instance() or QApplication(sys.argv)
    apply_theme(ThemeMode.DARK)

    try:
        import synaptipy.core.analysis  # noqa: F401 - register built-in analyses

        MainWindow._offer_session_restore = lambda self: None
        window = MainWindow()
        window.resize(_WINDOW_W, _WINDOW_H)
        window.show()
        _pump(10)
        captured = _capture_batch_compatible_average(window, output_dir)
        window.close()
        _pump(3)
    except Exception:
        print("[ERROR] Batch screenshot capture raised an exception:", file=sys.stderr)
        traceback.print_exc()
        captured = []

    QTimer.singleShot(0, app.quit)
    app.exec()
    return bool(captured)


def _load_bundled_plugins_only() -> None:
    """Load example plugins while excluding the user's plugin directory."""
    from synaptipy.application import plugin_manager  # noqa: PLC0415

    original_plugin_dir = plugin_manager.PLUGIN_DIR
    try:
        with tempfile.TemporaryDirectory(prefix="synaptipy-docs-plugins-") as sandbox:
            plugin_manager.PLUGIN_DIR = Path(sandbox)
            plugin_manager.PluginManager.load_plugins()
    finally:
        plugin_manager.PLUGIN_DIR = original_plugin_dir


def capture_group_only(output_dir: Path, group: str) -> bool:
    """Capture one isolated documentation group without pruning other assets."""
    from PySide6.QtCore import QTimer  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from synaptipy.application.gui.main_window import MainWindow  # noqa: PLC0415
    from synaptipy.application.session_manager import SessionManager  # noqa: PLC0415
    from synaptipy.shared.theme_manager import ThemeMode, apply_theme  # noqa: PLC0415

    app = QApplication.instance() or QApplication(sys.argv)
    apply_theme(ThemeMode.DARK)

    try:
        import synaptipy.core.analysis  # noqa: F401 - register built-in analyses

        if group in {"miniml", "spikeinterface"}:
            _load_bundled_plugins_only()

        MainWindow._offer_session_restore = lambda self: None
        window = MainWindow()
        window.resize(_WINDOW_W, _WINDOW_H)
        if hasattr(window.explorer_tab, "config_panel"):
            window.explorer_tab.config_panel.downsample_cb.setChecked(False)
        window.show()
        _pump(10)

        analyser = window.analyser_tab
        session_manager = SessionManager()
        if group == "core":
            captured = _capture_explorer_screenshots(window, output_dir)
            captured.extend(_capture_cross_file_average(window, analyser, session_manager, output_dir))
            captured.extend(_capture_protocol_map(window, output_dir))
            captured.extend(_capture_batch_compatible_average(window, output_dir))
            window.tab_widget.setCurrentIndex(1)
            _pump(5)
            _grab(window, output_dir / "analyser_tab.png")
            captured.append("analyser_tab.png")
            captured.extend(_capture_intrinsic_properties(window, analyser, session_manager, output_dir))
            captured.extend(_capture_spike_analysis(window, analyser, session_manager, output_dir))
            captured.extend(_capture_excitability(window, analyser, session_manager, output_dir))
            captured.extend(_capture_synaptic_events(window, analyser, session_manager, output_dir))
            captured.extend(_capture_evoked_responses(window, analyser, session_manager, output_dir))
            captured.extend(_capture_ion_channels(window, analyser, session_manager, output_dir))
        elif group == "exporter":
            window.tab_widget.setCurrentIndex(2)
            _pump(5)
            _grab(window, output_dir / "exporter_tab.png")
            captured = ["exporter_tab.png"]
        elif group == "miniml":
            captured = _capture_miniml_plugin(window, analyser, session_manager, output_dir)
        elif group == "spikeinterface":
            captured = _capture_spike_interface_plugin(window, analyser, session_manager, output_dir)
        else:
            raise ValueError(f"Unknown screenshot group: {group}")

        window.close()
        _pump(3)
    except Exception:
        print(f"[ERROR] {group} screenshot capture raised an exception:", file=sys.stderr)
        traceback.print_exc()
        captured = []

    QTimer.singleShot(0, app.quit)
    app.exec()
    return bool(captured)


def run(output_dir: Path) -> bool:
    """Refresh every screenshot in isolated subprocesses.

    Some Qt/pyqtgraph workflows leave state behind after a complex capture.
    Isolating groups prevents one workflow from silently truncating the rest of
    the generated documentation set.
    """
    groups = ("core", "exporter", "miniml", "spikeinterface")
    output_dir.mkdir(parents=True, exist_ok=True)
    for group in groups:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--output-dir", str(output_dir), "--only", group],
            env=os.environ.copy(),
            text=True,
        )
        if result.returncode != 0:
            print(f"[ERROR] Screenshot group failed: {group}", file=sys.stderr)
            return False

    captured = [path.name for path in output_dir.glob("*.png")]
    _remove_stale(output_dir, captured)
    print(f"\n[done] {len(captured)} screenshot(s) written to: {output_dir}")
    return bool(captured)


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Capture Synaptipy docs screenshots headlessly.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=_DEFAULT_OUTPUT_DIR,
        metavar="PATH",
        help="Destination directory for PNG files " "(default: docs/tutorial/screenshots/).",
    )
    parser.add_argument(
        "--only",
        choices=(
            "protocol-map",
            "batch-compatible-average",
            "core",
            "exporter",
            "miniml",
            "spikeinterface",
        ),
        help="Capture one documentation image without pruning the existing screenshot set.",
    )
    args = parser.parse_args()
    if args.only == "protocol-map":
        success = capture_protocol_map_only(args.output_dir)
    elif args.only == "batch-compatible-average":
        success = capture_batch_compatible_average_only(args.output_dir)
    elif args.only:
        success = capture_group_only(args.output_dir, args.only)
    else:
        success = run(args.output_dir)
    return 0 if success else 1


if __name__ == "__main__":
    # Offscreen PySide6 can crash during normal interpreter shutdown after Qt
    # widgets have been rendered successfully. Flush first, then bypass Qt's
    # teardown just as the project's offscreen pytest harness does.
    exit_code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        os._exit(exit_code)
    sys.exit(exit_code)
