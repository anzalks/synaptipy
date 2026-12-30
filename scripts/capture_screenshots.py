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
- ``step_current_spiking.abf`` -- single-channel current-clamp, 20 trials, 500 ms,
  action potentials; used for spike analysis, excitability, phase plane.
- ``optical_evoked_multichannel.abf`` -- four channels (IN0, FrameTTL, Photodiode, Field),
  3 trials, 17.1 s; used for evoked-response (optogenetics) and synaptic-event
  screenshots.
- ``voltage_clamp_trials.wcp`` -- single-channel voltage-clamp (Im0, pA), 42 trials,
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
_ABF_PASSIVE = _EXAMPLES_DATA / "passive_step_current.abf"  # current-clamp, -20 pA hyperpolarising step
_ABF_SPIKING = _EXAMPLES_DATA / "step_current_spiking.abf"  # current-clamp, action potentials
_ABF_OPTICAL = _EXAMPLES_DATA / "optical_evoked_multichannel.abf"  # multichannel, optogenetics
_WCP_VCLAMP = _EXAMPLES_DATA / "voltage_clamp_trials.wcp"  # voltage-clamp, intrinsic properties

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
    viewport_clip: Optional[QRect] = None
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
                parent.horizontalScrollBar().setValue(0)
                _pump(25)  # give enough time to render completely
                vp = parent.viewport()
                viewport_clip = QRect(
                    vp.mapTo(main_window, vp.rect().topLeft()),
                    vp.mapTo(main_window, vp.rect().bottomRight()),
                )
            break
        parent = parent.parentWidget()

    # 2. Grab the pixmap
    dest.parent.mkdir(parents=True, exist_ok=True)
    pixmap = main_window.grab()

    # 3. Map coordinates
    rect = target_widget.rect()
    top_left = target_widget.mapTo(main_window, rect.topLeft())
    bottom_right = target_widget.mapTo(main_window, rect.bottomRight())
    mapped_rect = QRect(top_left, bottom_right).adjusted(-3, -3, 3, 3)
    if viewport_clip is not None:
        mapped_rect = mapped_rect.intersected(viewport_clip.adjusted(2, 2, -3, -3))

    # 4. Draw annotation
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    if style == "box":
        pen = QPen(QColor(255, 0, 0, 215))  # Red
        pen.setWidth(3)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(mapped_rect)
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
    from PySide6.QtWidgets import QApplication, QScrollArea

    QApplication.sendPostedEvents()
    _pump(30)
    for scroll in tab.findChildren(QScrollArea):
        if scroll.widget() and scroll.widget().layout():
            scroll.widget().layout().activate()
        scroll.horizontalScrollBar().setValue(0)
    _pump(20)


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
    _load_explorer(window, _ABF_SPIKING, [_ABF_SPIKING], 0)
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
    _load_explorer(window, _ABF_OPTICAL, [_ABF_OPTICAL], 0)
    _pump(5)
    _grab(window, output_dir / "explorer_tab_multichannel.png")
    return ["explorer_tab_multichannel.png"]


def _setup_and_capture_voltage_clamp(window: Any, output_dir: Path) -> List[str]:
    """Load the voltage-clamp recording and capture the Explorer."""
    _load_explorer(window, _WCP_VCLAMP, [_WCP_VCLAMP], 0)
    _pump(5)
    _grab(window, output_dir / "explorer_tab_voltageclamp.png")
    return ["explorer_tab_voltageclamp.png"]


def _capture_explorer_screenshots(window: Any, output_dir: Path) -> List[str]:
    """Load each example recording into the Explorer and capture the result."""
    captured: List[str] = []
    if _ABF_SPIKING.exists():
        captured.extend(_setup_and_capture_base_view(window, output_dir))
        captured.extend(_setup_and_capture_cursors(window, output_dir))
    if _ABF_OPTICAL.exists():
        captured.extend(_setup_and_capture_multichannel(window, output_dir))
    if _WCP_VCLAMP.exists():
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

    if not _ABF_SPIKING.exists():
        print("  [warn] ABF21 not found - skipping Protocol Map screenshot", file=sys.stderr)
        return []

    window.tab_widget.setCurrentIndex(0)
    _load_explorer(window, _ABF_SPIKING, [_ABF_SPIKING], 0)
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
            protocol_family="voltage_step",
            trial_indices=(3, 4, 5),
            start_time=0.025,
            end_time=0.10,
            label="Voltage-step family (-80 to -60 mV)",
            source=ProtocolSource.MANUAL,
            parameters={"step_levels": [-80.0, -70.0, -60.0], "stimulus_units": "mV"},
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
    dialog.resize(780, 520)
    idx_vs = dialog.family.findText("voltage_step")
    if idx_vs >= 0:
        dialog.family.setCurrentIndex(idx_vs)
    dialog.verified.setChecked(True)
    dialog.manual_steps.setChecked(True)
    dialog.show()
    _pump(15)
    _grab(dialog, output_dir / "explorer_protocol_map.png")
    dialog.close()
    _pump(3)
    return ["explorer_protocol_map.png"]


def _capture_batch_compatible_average(window: Any, output_dir: Path) -> List[str]:
    """Capture the batch option that keeps incompatible protocols separate."""
    from synaptipy.application.gui.batch_dialog import BatchAnalysisDialog  # noqa: PLC0415

    if not _ABF_SPIKING.exists():
        print("  [warn] ABF21 not found - skipping batch-compatible-average screenshot", file=sys.stderr)
        return []

    dialog = BatchAnalysisDialog(
        files=[_ABF_SPIKING],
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
    primary_cc = _ABF_PASSIVE if _ABF_PASSIVE.exists() else _WCP_VCLAMP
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
        _get_param_widget(tab, "baseline_end") or getattr(tab, "method_combobox", None),
        style="box",
    )
    captured.append("analyser_intrinsic_properties_baseline_rmp.png")
    captured.extend(_grab_popups(tab, "analyser_intrinsic_properties_baseline_rmp", output_dir))

    # ---- Input Resistance (ABF19: -20 pA hyperpolarising step, plateau 450-550 ms) ----
    _set_method(tab, "Input Resistance")
    _set_param(tab, "current_amplitude", -20.0)
    _set_param(tab, "auto_detect_pulse", False)
    _set_param(tab, "baseline_start", 0.0)
    _set_param(tab, "baseline_end", 0.10)
    _set_param(tab, "response_start", 0.45)
    _set_param(tab, "response_end", 0.55)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_intrinsic_properties_input_resistance.png",
        _get_param_widget(tab, "response_end"),
        style="box",
    )
    captured.append("analyser_intrinsic_properties_input_resistance.png")

    # ---- Tau (Time Constant) on ABF19 (-20 pA step onset at ~200 ms, offset ~565 ms) ----
    _set_method(tab, "Tau (Time Constant)")
    _set_param(tab, "stim_start_time", 0.2)
    _set_param(tab, "stim_end_time", 0.565)
    _set_param(tab, "fit_duration", 0.08)
    _run_analysis(tab)
    _grab_annotated(
        window,
        output_dir / "analyser_intrinsic_properties_tau_time_constant.png",
        _get_param_widget(tab, "fit_duration"),
        style="box",
    )
    captured.append("analyser_intrinsic_properties_tau_time_constant.png")

    # ---- Capacitance (ABF19: CC, -20 pA step 200-550 ms) ----
    if _ABF_PASSIVE.exists():
        if tab is not None:
            _set_method(tab, "Capacitance")
            _set_param(tab, "mode", "Current-Clamp")
            _set_param(tab, "current_amplitude_pa", -20.0)
            _set_param(tab, "baseline_start_s", 0.0)
            _set_param(tab, "baseline_end_s", 0.19)
            _set_param(tab, "response_start_s", 0.20)
            _set_param(tab, "response_end_s", 0.55)
            _run_analysis(tab)
            _grab_annotated(
                window,
                output_dir / "analyser_intrinsic_properties_capacitance.png",
                _get_param_widget(tab, "response_end_s"),
                style="box",
            )
            captured.append("analyser_intrinsic_properties_capacitance.png")

            # ---- Sag Ratio (Ih) on ABF19 (dip 0.10-0.30 s, flat plateau 0.45-0.55 s) ----
            _set_method(tab, "Sag Ratio (Ih)")
            _set_param(tab, "baseline_start", 0.0)
            _set_param(tab, "baseline_end", 0.10)
            _set_param(tab, "peak_window_start", 0.10)
            _set_param(tab, "peak_window_end", 0.30)
            _set_param(tab, "ss_window_start", 0.45)
            _set_param(tab, "ss_window_end", 0.55)
            _run_analysis(tab)
            _grab_annotated(
                window,
                output_dir / "analyser_intrinsic_properties_sag_ratio_ih.png",
                _get_param_widget(tab, "ss_window_end"),
                style="box",
            )
            captured.append("analyser_intrinsic_properties_sag_ratio_ih.png")

    # ---- I-V Curve (ABF21: CC, current steps, current injection 75-325 ms) ----
    _set_analysis_source(sm, _ABF_SPIKING)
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
    if not _ABF_SPIKING.exists():
        return captured

    _set_analysis_source(sm, _ABF_SPIKING)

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
    if not _ABF_SPIKING.exists():
        return captured

    _set_analysis_source(sm, _ABF_SPIKING)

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
    if not _ABF_OPTICAL.exists():
        return captured

    _set_analysis_source(sm, _ABF_OPTICAL)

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
    _set_param(tab, "baseline_mode", "Rolling Baseline")
    _set_param(tab, "rolling_baseline_ms", 500.0)
    _set_param(tab, "compute_kinetics", True)
    _run_analysis(tab)
    try:
        pw = getattr(tab, "plot_widget", None)
        if pw is not None:
            pw.setXRange(5.76, 5.90, padding=0)
            _pump(5)
    except Exception:
        pass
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
    if not _ABF_OPTICAL.exists():
        return captured

    _set_analysis_source(sm, _ABF_OPTICAL)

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


def _create_ion_channel_fixtures(tmp_dir: Path) -> dict:  # noqa: C901
    """Synthesize realistic voltage-clamp NWB recordings for all Ion Channels & Reference Subtraction docs."""
    import numpy as np  # noqa: PLC0415

    rng = np.random.default_rng(202606)
    fs = 20000.0

    # 0. Control (INa + IK + leak) & TTX Blocker (IK + leak) pair for Reference / Blocker Subtraction
    t_act = np.arange(int(0.12 * fs)) / fs
    v_steps = np.arange(-90.0, 55.0, 10.0)
    act_trials, ctrl_trials, ttx_trials, act_cmds = [], [], [], []
    mask_step = (t_act >= 0.025) & (t_act < 0.10)
    t_rel = np.clip(t_act - 0.025, 0.0, None)
    for v in v_steps:
        g_na = 28.0 / (1.0 + np.exp((-24.0 - v) / 5.8))
        tau_d = 0.0012 + 0.0055 / (1.0 + np.exp((v - (-28.0)) / 9.0))
        env_na = (1.0 - np.exp(-t_rel / 0.0006)) ** 3 * np.exp(-t_rel / tau_d)
        env_pk = float(np.max(env_na)) or 1.0
        i_na = np.where(mask_step, (g_na * (v - 65.0)) * (env_na / env_pk), 0.0)
        g_k = 9.0 / (1.0 + np.exp((-10.0 - v) / 8.5))
        env_k = (1.0 - np.exp(-t_rel / 0.004)) ** 2
        i_bg = np.where(mask_step, g_k * (v - (-80.0)) * env_k + 0.8 * (v - (-70.0)), 0.0)
        act_trials.append(i_na + rng.normal(0.0, 5.5, size=t_act.size))
        ctrl_trials.append(i_na + i_bg + rng.normal(0.0, 5.0, size=t_act.size))
        ttx_trials.append(i_bg + rng.normal(0.0, 4.5, size=t_act.size))
        cmd = np.full_like(t_act, -90.0)
        cmd[mask_step] = v
        act_cmds.append(cmd)
    act_path = _write_vc_nwb_fixture(tmp_dir / "Nav_Activation_VC.nwb", act_trials, act_cmds, fs, "VC step activation")
    ctrl_path = _write_vc_nwb_fixture(
        tmp_dir / "Cell01_Control_VC.nwb", ctrl_trials, act_cmds, fs, "VC control (INa + IK)"
    )
    ttx_path = _write_vc_nwb_fixture(tmp_dir / "Cell01_TTX_Blocker_VC.nwb", ttx_trials, act_cmds, fs, "VC +1 uM TTX")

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

    # 3a. Tail-Current Deactivation (+40 mV prepulse, -120 to -50 mV variable tail steps)
    t_tail = np.arange(int(0.22 * fs)) / fs
    v_tails = np.arange(-120.0, -45.0, 10.0)
    tail_trials, tail_cmds = [], []
    m_act_p = (t_tail >= 0.025) & (t_tail < 0.125)
    m_tl = (t_tail >= 0.125) & (t_tail < 0.20)
    t_act_p = np.clip(t_tail - 0.025, 0.0, None)
    t_tl_rel = np.clip(t_tail - 0.125, 0.0, None)
    for vt in v_tails:
        tau_tl = 0.003 + 0.024 * np.exp((vt + 120.0) / 28.0)
        i_tr = rng.normal(0.0, 4.0, size=t_tail.size)
        i_tr[m_act_p] += 950.0 * (1.0 - np.exp(-t_act_p[m_act_p] / 0.006))
        i_tr[m_tl] += 14.0 * (vt - (-85.0)) * np.exp(-t_tl_rel[m_tl] / tau_tl)
        cmd = np.full_like(t_tail, -90.0)
        cmd[m_act_p] = 40.0
        cmd[m_tl] = vt
        tail_trials.append(i_tr)
        tail_cmds.append(cmd)
    tail_path = _write_vc_nwb_fixture(tmp_dir / "Kv_TailDeact_VC.nwb", tail_trials, tail_cmds, fs, "VC tail currents")

    # 3b. Two-Pulse Recovery from Inactivation (variable Delta-t)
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

    # 3c. Repetitive-Train Use-Dependence (15 pulses at 20 Hz within sweep)
    t_ud = np.arange(int(0.85 * fs)) / fs
    ud_tr = rng.normal(0.0, 5.0, size=t_ud.size)
    ud_cmd = np.full_like(t_ud, -90.0)
    for p_idx in range(15):
        p_on = 0.05 + p_idx * 0.05
        m_p = (t_ud >= p_on) & (t_ud < p_on + 0.015)
        t_p = np.clip(t_ud - p_on, 0.0, None)
        env_p = (1.0 - np.exp(-t_p / 0.0005)) ** 3 * np.exp(-t_p / 0.0028)
        env_p /= float(np.max(env_p)) or 1.0
        ratio = 0.38 + 0.62 * np.exp(-p_idx / 4.2)
        ud_tr[m_p] += (-1550.0 * ratio) * env_p[m_p]
        ud_cmd[m_p] = -10.0
    ud_path = _write_vc_nwb_fixture(
        tmp_dir / "Nav_UseDependence_VC.nwb", [ud_tr], [ud_cmd], fs, "VC 20 Hz use-dependence"
    )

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

    # 5a. Wash-In Sweep Diary + 4-Parameter Hill Dose-Response (0, 0.1, 0.3, 1, 3, 10 uM; IC50 ~ 0.85 uM)
    t_ph = np.arange(int(0.08 * fs)) / fs
    m_ph = (t_ph >= 0.025) & (t_ph < 0.060)
    t_ph_rel = np.clip(t_ph - 0.025, 0.0, None)
    env_ph = (1.0 - np.exp(-t_ph_rel / 0.0006)) ** 3 * np.exp(-t_ph_rel / 0.0038)
    env_ph /= float(np.max(env_ph)) or 1.0
    doses_um = [0.0] * 4 + [0.1] * 4 + [0.3] * 4 + [1.0] * 4 + [3.0] * 4 + [10.0] * 4
    ph_trials = []
    for c_um in doses_um:
        rem = 0.05 + 0.95 / (1.0 + (c_um / 0.85) ** 1.15) if c_um > 0 else 1.0
        i_tr = rng.normal(0.0, 5.0, size=t_ph.size)
        i_tr[m_ph] += (-1400.0 * rem) * env_ph[m_ph]
        ph_trials.append(i_tr)
    ph_path = _write_vc_nwb_fixture(tmp_dir / "Nav_WashIn_Hill_VC.nwb", ph_trials, None, fs, "VC wash-in dose response")

    # 5b. Non-Stationary Fluctuation Analysis (45 stochastic binomial channel sweeps, N=180, i=-0.95 pA)
    t_ns = np.arange(int(0.09 * fs)) / fs
    m_ns = (t_ns >= 0.025) & (t_ns < 0.075)
    t_ns_rel = np.clip(t_ns - 0.025, 0.0, None)
    p_open_t = np.where(m_ns, 0.78 * (1.0 - np.exp(-t_ns_rel / 0.0012)) * np.exp(-t_ns_rel / 0.012), 0.0)
    p_open_t = np.clip(p_open_t, 0.0, 0.95)
    ns_trials = [
        -0.95 * rng.binomial(180, p_open_t).astype(np.float64) + rng.normal(0.0, 1.4, size=t_ns.size) for _ in range(45)
    ]
    ns_path = _write_vc_nwb_fixture(tmp_dir / "Nav_NSFA_Ensemble_VC.nwb", ns_trials, None, fs, "VC NSFA ensemble")

    # 5c. Single-Channel Excised Patch (2-state telegraph openings at -80 mV, 1.5 s for rich dwell histogram)
    t_sc = np.arange(int(1.50 * fs)) / fs
    p_c2o = 1.0 / (0.011 * fs)
    p_o2c = 1.0 / (0.0055 * fs)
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
        "control": ctrl_path,
        "ttx_blocker": ttx_path,
        "activation": act_path,
        "inactivation": inact_path,
        "tail_deact": tail_path,
        "recovery": rec_path,
        "use_dependence": ud_path,
        "ramp": ramp_path,
        "pharmacology": ph_path,
        "nsfa": ns_path,
        "single_channel": sc_path,
    }


def _grab_popup_by_title(tab: Any, title_substr: str, fname: str, output_dir: Path) -> List[str]:
    """Capture a floating popup window matching *title_substr* from *tab*."""
    by_method = getattr(tab, "_popup_plots_by_method", {}) or {}
    for key, entry in by_method.items():
        if title_substr.lower() in str(key).lower() and entry and entry[0] is not None:
            _grab(entry[0], output_dir / fname)
            return [fname]
    for win in reversed([p for p in getattr(tab, "_popup_windows", []) if p is not None]):
        if title_substr.lower() in str(win.windowTitle()).lower():
            _grab(win, output_dir / fname)
            return [fname]
    return []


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


def _capture_reference_subtraction_ui(
    window: Any, analyser: Any, sm: Any, fixtures: dict, output_dir: Path
) -> List[str]:
    """Capture global Reference / Blocker Subtraction isolating TTX-sensitive INa in the Preprocessing panel."""
    sm.selected_analysis_items = [
        {"path": fixtures["control"], "target_type": "Recording", "trial_index": None},
        {"path": fixtures["ttx_blocker"], "target_type": "Recording", "trial_index": None},
    ]
    _pump(8)
    tab = _activate_sub_tab(window, analyser, "Ion Channels")
    if tab is None:
        return []
    _reset_tab_popups(tab)
    ppw = getattr(tab, "preprocessing_widget", None)
    if ppw is None:
        return []
    combo = ppw.reference_file_combo
    for i in range(combo.count()):
        if "TTX" in combo.itemText(i):
            combo.setCurrentIndex(i)
            break
    ppw.reference_mode_combo.setCurrentIndex(0)
    _pump(5)
    ppw.apply_reference_btn.click()
    _wait_data_load(tab)
    _pump(15)
    _grab_annotated(
        window,
        output_dir / "preprocessing_reference_subtraction.png",
        ppw.apply_reference_btn.parentWidget() or ppw,
        style="box",
    )
    ppw.reset_btn.click()
    _wait_data_load(tab)
    _pump(10)
    return ["preprocessing_reference_subtraction.png"]


def _capture_ion_gating_and_ramp(window: Any, analyser: Any, sm: Any, fixtures: dict, output_dir: Path) -> List[str]:
    """Capture Activation (I-V, G-V, Step Tau-V), Inactivation (Test I & Window), and Voltage Ramp (I-V & G-V)."""
    captured: List[str] = []

    # 1. Overview & Activation (I-V, G-V, and Step Kinetics Tau-V)
    _set_analysis_source(sm, fixtures["activation"])
    tab = _activate_sub_tab(window, analyser, "Ion Channels")
    if tab is None:
        return captured
    _reset_tab_popups(tab)
    _set_method(tab, "Activation (I-V & G-V)")
    _set_param(tab, "measure_mode", "inward_peak")
    _set_param(tab, "fit_v_max_mv", 35.0)
    _set_param(tab, "fit_step_kinetics", True)
    _set_param(tab, "kinetic_model", "hh_mph")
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
    captured.extend(
        _grab_popup_by_title(tab, "Activation I-V Curve", "analyser_ion_channels_activation_iv_popup.png", output_dir)
    )
    captured.extend(
        _grab_popup_by_title(tab, "Activation G-V Curve", "analyser_ion_channels_activation_popup.png", output_dir)
    )
    captured.extend(
        _grab_popup_by_title(tab, "Step Kinetics Tau-V", "analyser_ion_channels_activation_tau_popup.png", output_dir)
    )
    _set_param(tab, "fit_step_kinetics", False)

    # 2. Inactivation (Test Current + Steady-State h_inf & Window Current)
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
        captured.extend(
            _grab_popup_by_title(
                tab, "Inactivation Test Current", "analyser_ion_channels_inactivation_test_popup.png", output_dir
            )
        )
        captured.extend(
            _grab_popup_by_title(
                tab, "Steady-State Inactivation", "analyser_ion_channels_inactivation_popup.png", output_dir
            )
        )

    # 3. Voltage Ramp (Continuous Ramp I-V & Ramp G-V)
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
        captured.extend(
            _grab_popup_by_title(tab, "Ramp I-V Curve", "analyser_ion_channels_voltage_ramp_iv_popup.png", output_dir)
        )
        captured.extend(
            _grab_popup_by_title(tab, "Ramp G-V Curve", "analyser_ion_channels_voltage_ramp_popup.png", output_dir)
        )
    return captured


def _capture_ion_kinetics_and_unitary(
    window: Any, analyser: Any, sm: Any, fixtures: dict, output_dir: Path
) -> List[str]:
    """Capture all 3 Dynamic Kinetics protocol modes and all 3 Unitary & Pharmacology sub-modes."""
    captured: List[str] = []

    # 4a. Dynamic Kinetics - Tail-Current Deactivation Tau(V)
    _set_analysis_source(sm, fixtures["tail_deact"])
    tab = _activate_sub_tab(window, analyser, "Ion Channels")
    if tab is not None:
        _set_method(tab, "Dynamic Kinetics")
        _set_param(tab, "protocol_mode", "tail_currents")
        _set_param(tab, "tail_mode", "variable_tail_deact")
        _set_param(tab, "measure_mode", "abs_peak")
        _set_param(tab, "tail_start_s", 0.125)
        _set_param(tab, "tail_end_s", 0.20)
        _reset_tab_popups(tab)
        _run_analysis(tab)
        _grab_annotated(
            window,
            output_dir / "analyser_ion_channels_tail_currents.png",
            _get_param_widget(tab, "tail_mode") or getattr(tab, "method_combobox", None),
            style="box",
        )
        captured.append("analyser_ion_channels_tail_currents.png")
        captured.extend(
            _grab_popup_by_title(
                tab, "Dynamic Gating Curve", "analyser_ion_channels_tail_currents_popup.png", output_dir
            )
        )

    # 4b. Dynamic Kinetics - Two-Pulse Recovery from Inactivation
    _set_analysis_source(sm, fixtures["recovery"])
    tab = _activate_sub_tab(window, analyser, "Ion Channels")
    if tab is not None:
        _set_method(tab, "Dynamic Kinetics")
        _set_param(tab, "protocol_mode", "recovery_inactivation")
        _set_param(tab, "measure_mode", "inward_peak")
        _set_param(tab, "pulse1_start_s", 0.025)
        _set_param(tab, "pulse1_duration_s", 0.060)
        _set_param(tab, "pulse2_duration_s", 0.025)
        _set_param(tab, "auto_track_pulses", True)
        _reset_tab_popups(tab)
        _run_analysis(tab)
        _grab_annotated(
            window,
            output_dir / "analyser_ion_channels_dynamic_kinetics.png",
            _get_param_widget(tab, "pulse2_duration_s") or _get_param_widget(tab, "protocol_mode"),
            style="box",
        )
        captured.append("analyser_ion_channels_dynamic_kinetics.png")
        captured.extend(
            _grab_popup_by_title(
                tab, "Dynamic Gating Curve", "analyser_ion_channels_dynamic_kinetics_popup.png", output_dir
            )
        )

    # 4c. Dynamic Kinetics - Repetitive-Train Use-Dependence
    _set_analysis_source(sm, fixtures["use_dependence"])
    tab = _activate_sub_tab(window, analyser, "Ion Channels")
    if tab is not None:
        _set_method(tab, "Dynamic Kinetics")
        _set_param(tab, "protocol_mode", "use_dependence")
        _set_param(tab, "train_layout", "intra_sweep_train")
        _set_param(tab, "train_start_s", 0.05)
        _set_param(tab, "train_freq_hz", 20.0)
        _set_param(tab, "train_pulse_dur_s", 0.015)
        _set_param(tab, "train_pulse_count", 15)
        _reset_tab_popups(tab)
        _run_analysis(tab)
        _grab_annotated(
            window,
            output_dir / "analyser_ion_channels_use_dependence.png",
            _get_param_widget(tab, "train_layout") or getattr(tab, "method_combobox", None),
            style="box",
        )
        captured.append("analyser_ion_channels_use_dependence.png")
        captured.extend(
            _grab_popup_by_title(
                tab, "Dynamic Gating Curve", "analyser_ion_channels_use_dependence_popup.png", output_dir
            )
        )

    # 5a. Unitary & Pharmacology - Wash-In Diary & 4-Parameter Hill IC50
    _set_analysis_source(sm, fixtures["pharmacology"])
    tab = _activate_sub_tab(window, analyser, "Ion Channels")
    if tab is not None:
        _set_method(tab, "Unitary & Pharmacology")
        _set_param(tab, "sub_mode", "wash_in_diary_hill")
        _set_param(tab, "response_start_s", 0.025)
        _set_param(tab, "response_end_s", 0.060)
        _set_param(tab, "dose_epochs", "0:1-4, 0.1:5-8, 0.3:9-12, 1:13-16, 3:17-20, 10:21-24")
        _reset_tab_popups(tab)
        _run_analysis(tab)
        _grab_annotated(
            window,
            output_dir / "analyser_ion_channels_pharmacology_hill.png",
            _get_param_widget(tab, "dose_epochs") or getattr(tab, "method_combobox", None),
            style="box",
        )
        captured.append("analyser_ion_channels_pharmacology_hill.png")
        captured.extend(
            _grab_popup_by_title(
                tab, "Primary Unitary / Diary Plot", "analyser_ion_channels_pharmacology_diary_popup.png", output_dir
            )
        )
        captured.extend(
            _grab_popup_by_title(
                tab,
                "Companion Hill / Dwell / Variance",
                "analyser_ion_channels_pharmacology_hill_popup.png",
                output_dir,
            )
        )

    # 5b. Unitary & Pharmacology - Non-Stationary Fluctuation Analysis (NSFA)
    _set_analysis_source(sm, fixtures["nsfa"])
    tab = _activate_sub_tab(window, analyser, "Ion Channels")
    if tab is not None:
        _set_method(tab, "Unitary & Pharmacology")
        _set_param(tab, "sub_mode", "nonstationary_noise")
        _set_param(tab, "response_start_s", 0.025)
        _set_param(tab, "response_end_s", 0.075)
        _set_param(tab, "nsfa_bins", 35)
        _set_param(tab, "patch_voltage_mv", -20.0)
        _set_param(tab, "fixed_e_rev_mv", 65.0)
        _reset_tab_popups(tab)
        _run_analysis(tab)
        _grab_annotated(
            window,
            output_dir / "analyser_ion_channels_nsfa.png",
            _get_param_widget(tab, "nsfa_bins") or getattr(tab, "method_combobox", None),
            style="box",
        )
        captured.append("analyser_ion_channels_nsfa.png")
        captured.extend(
            _grab_popup_by_title(
                tab, "Primary Unitary / Diary Plot", "analyser_ion_channels_nsfa_popup.png", output_dir
            )
        )

    # 5c. Unitary & Pharmacology - Single-Channel Patch (Idealization + Amplitude Histogram + Dwell Histogram)
    _set_analysis_source(sm, fixtures["single_channel"])
    tab = _activate_sub_tab(window, analyser, "Ion Channels")
    if tab is not None:
        _set_method(tab, "Unitary & Pharmacology")
        _set_param(tab, "sub_mode", "single_channel_patch")
        _set_param(tab, "response_start_s", 0.025)
        _set_param(tab, "response_end_s", 1.48)
        _set_param(tab, "patch_voltage_mv", -80.0)
        _set_param(tab, "fixed_e_rev_mv", 0.0)
        _reset_tab_popups(tab)
        _run_analysis(tab)
        try:
            pw = getattr(tab, "plot_widget", None)
            if pw is not None:
                pw.setXRange(0.0, 0.42, padding=0)
                _pump(5)
        except Exception:
            pass
        _grab_annotated(
            window,
            output_dir / "analyser_ion_channels_unitary_pharmacology.png",
            _get_param_widget(tab, "patch_voltage_mv") or _get_param_widget(tab, "sub_mode"),
            style="box",
        )
        captured.append("analyser_ion_channels_unitary_pharmacology.png")
        captured.extend(
            _grab_popup_by_title(
                tab, "Primary Unitary / Diary Plot", "analyser_ion_channels_unitary_pharmacology_popup.png", output_dir
            )
        )
        captured.extend(
            _grab_popup_by_title(
                tab,
                "Companion Hill / Dwell / Variance",
                "analyser_ion_channels_single_channel_dwell_popup.png",
                output_dir,
            )
        )
    return captured


def _capture_ion_channels(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture Reference / Blocker Subtraction and all 6th-tab Ion Channels methods, sub-modes, and popups."""
    captured: List[str] = []
    with tempfile.TemporaryDirectory(prefix="synaptipy-ion-docs-") as tmp_str:
        fixtures = _create_ion_channel_fixtures(Path(tmp_str))
        captured.extend(_capture_reference_subtraction_ui(window, analyser, sm, fixtures, output_dir))
        captured.extend(_capture_ion_gating_and_ramp(window, analyser, sm, fixtures, output_dir))
        captured.extend(_capture_ion_kinetics_and_unitary(window, analyser, sm, fixtures, output_dir))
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

    if not _ABF_OPTICAL.exists():
        print("  [warn] ABF22 example file not found -- skipping SpikeInterface screenshots", file=sys.stderr)
        return captured

    # Load the ABF22 4-channel recording (Field channel is id='3').
    _set_analysis_source(sm, _ABF_OPTICAL)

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
    if _WCP_VCLAMP.exists():
        _set_analysis_source(sm, _WCP_VCLAMP)
    elif _ABF_OPTICAL.exists():
        _set_analysis_source(sm, _ABF_OPTICAL)
    elif _ABF_SPIKING.exists():
        _set_analysis_source(sm, _ABF_SPIKING)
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
        _pump(8)
        _run_analysis(tab)
        _wait_data_load(tab, timeout_s=120.0)
        _pump(15)
        try:
            pw = getattr(tab, "plot_widget", None)
            if pw is not None:
                pw.setXRange(0.32, 0.78, padding=0)
                _pump(5)
        except Exception:
            pass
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
    if not (_ABF_SPIKING.exists() and _ABF_PASSIVE.exists()):
        print("  [warn] ABF21 or ABF19 not found - skipping cross-file average screenshots", file=sys.stderr)
        return captured

    explorer = window.explorer_tab

    # --- Step 1: Load ABF21 and switch to Cycle Single Trial mode ---
    window.tab_widget.setCurrentIndex(0)
    _pump(3)
    _load_explorer(window, _ABF_SPIKING, [_ABF_SPIKING, _ABF_PASSIVE], 0)
    explorer.config_panel.plot_mode_combo.setCurrentText("Cycle Single Trial")
    _pump(5)

    # --- Step 2: Mark trial 5 and trial 12 from ABF21 ---
    _mark_trial(explorer, _ABF_SPIKING, 5)
    _mark_trial(explorer, _ABF_SPIKING, 12)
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
# Pure-Python bundled plugins, Exporter, and Dialog screenshots
# ---------------------------------------------------------------------------


def _capture_bundled_pure_plugins(window: Any, analyser: Any, sm: Any, output_dir: Path) -> List[str]:
    """Capture Synaptic Charge (AUC) and Opto Latency Jitter example plugins."""
    captured: List[str] = []
    if _WCP_VCLAMP.exists():
        _set_analysis_source(sm, _WCP_VCLAMP)
        tab = _activate_sub_tab(window, analyser, "Synaptic Charge (AUC)")
        if tab is not None:
            _reset_tab_popups(tab)
            _set_trial(tab, 5)
            _set_param(tab, "detection_method", "Negative Peak")
            _set_param(tab, "window_start", 0.35)
            _set_param(tab, "window_end", 0.75)
            _set_param(tab, "detect_all_events", True)
            _run_analysis(tab)
            pw = getattr(tab, "plot_widget", None)
            if pw is not None:
                pw.setXRange(0.28, 0.82, padding=0)
                _pump(5)
            _grab_annotated(
                window,
                output_dir / "plugin_synaptic_charge_detected.png",
                _get_param_widget(tab, "window_end") or _get_param_widget(tab, "detection_method"),
                style="box",
            )
            captured.append("plugin_synaptic_charge_detected.png")

    if _ABF_OPTICAL.exists():
        _set_analysis_source(sm, _ABF_OPTICAL)
        tab = _activate_sub_tab(window, analyser, "Opto Latency Jitter")
        if tab is not None:
            _reset_tab_popups(tab)
            _set_channel(tab, "0")
            sec_cb = getattr(tab, "_secondary_channel_combobox", None)
            if sec_cb is not None:
                for idx in range(sec_cb.count()):
                    if sec_cb.itemData(idx) == "1":
                        sec_cb.setCurrentIndex(idx)
                        _pump(3)
                        break
            _set_param(tab, "use_ttl", True)
            _set_param(tab, "detection_mode", "Auto (Spikes or Peak)")
            _run_analysis(tab)
            _grab_annotated(
                window,
                output_dir / "plugin_opto_jitter_detected.png",
                _get_param_widget(tab, "detection_mode") or _get_param_widget(tab, "use_ttl"),
                style="box",
            )
            captured.append("plugin_opto_jitter_detected.png")
            captured.extend(_grab_popups(tab, "plugin_opto_jitter", output_dir))
            _reset_tab_popups(tab)
    return captured


def _capture_exporter_workflows(window: Any, output_dir: Path) -> List[str]:
    """Capture populated Exporter NWB sub-tab, NWB Metadata dialog, Analysis Results table, and Plot Export dialog."""
    from synaptipy.application.gui.dialogs.plot_export_dialog import PlotExportDialog  # noqa: PLC0415
    from synaptipy.application.gui.nwb_dialog import NwbMetadataDialog  # noqa: PLC0415

    captured: List[str] = []
    if _ABF_SPIKING.exists():
        _load_explorer(window, _ABF_SPIKING, [_ABF_SPIKING], 0)
    rec = window.explorer_tab.get_current_recording()

    window.saved_analysis_results.clear()
    sample_rows = [
        {
            "analysis_type": "Baseline (RMP)",
            "source_file_name": "passive_step_current.abf",
            "data_source_used": "Average (All Trials)",
            "metrics": {"rmp_mv": -65.28, "rmp_std": 0.14},
            "value": "-65.28 mV",
        },
        {
            "analysis_type": "Input Resistance",
            "source_file_name": "passive_step_current.abf",
            "data_source_used": "Average (All Trials)",
            "metrics": {"rin_mohm": 103.98, "conductance_us": 0.00962},
            "value": "103.98 MOhm",
        },
        {
            "analysis_type": "Spike Detection",
            "source_file_name": "step_current_spiking.abf",
            "data_source_used": "Trial 18",
            "metrics": {"spike_count": 11, "mean_freq_hz": 44.85, "ap_threshold_mean": -46.82},
            "value": "11 spikes (44.85 Hz)",
        },
        {
            "analysis_type": "Excitability (F-I)",
            "source_file_name": "step_current_spiking.abf",
            "data_source_used": "Channel Set (20 sweeps)",
            "metrics": {"rheobase_pa": 70.0, "fi_slope": 0.281, "fi_r_squared": 0.880},
            "value": "0.281 Hz/pA (Rheobase 70 pA)",
        },
    ]
    for row in sample_rows:
        window.add_saved_result(row)

    exporter = window.exporter_tab
    window.tab_widget.setCurrentIndex(2)
    exporter.update_state()
    if exporter.nwb_output_path_edit is not None:
        exporter.nwb_output_path_edit.setText("~/Exports/step_current_spiking_session.nwb")
    exporter.sub_tab_widget.setCurrentIndex(0)
    _pump(10)
    _grab(window, output_dir / "exporter_tab.png")
    captured.append("exporter_tab.png")

    nwb_dlg = NwbMetadataDialog(recording=rec, parent=window)
    nwb_dlg.session_description.setText("Whole-cell current-clamp step protocol in Layer 5 pyramidal neuron")
    nwb_dlg.experimenter.setText("Shahul, Anzal K.")
    nwb_dlg.protocol.setText("StepCurrent_IV")
    nwb_dlg.pharmacology.setText("Control ACSF")
    nwb_dlg.slices.setText("300 um coronal L5 somatosensory cortex")
    nwb_dlg.recording_temperature.setText("34.0")
    nwb_dlg.liquid_junction_potential.setText("14.2")
    nwb_dlg.resize(680, 620)
    nwb_dlg.show()
    _pump(15)
    _grab(nwb_dlg, output_dir / "exporter_nwb_metadata_dialog.png")
    captured.append("exporter_nwb_metadata_dialog.png")
    nwb_dlg.close()

    exporter.sub_tab_widget.setCurrentIndex(1)
    exporter.populate_saved_results()
    if hasattr(exporter, "analysis_results_select_all_button") and exporter.analysis_results_select_all_button:
        exporter.analysis_results_select_all_button.click()
    _pump(12)
    _grab(window, output_dir / "exporter_analysis_results.png")
    captured.append("exporter_analysis_results.png")

    plot_dlg = PlotExportDialog(parent=window)
    plot_dlg.preset_combo.setCurrentText("Journal Quality (300 DPI, PDF)")
    plot_dlg.resize(400, 210)
    plot_dlg.show()
    _pump(12)
    _grab(plot_dlg, output_dir / "plot_export_dialog.png")
    captured.append("plot_export_dialog.png")
    plot_dlg.close()
    _pump(3)
    return captured


def _capture_batch_and_mcp_dialogs(window: Any, output_dir: Path) -> List[str]:
    """Capture AddStepDialog, populated BatchAnalysisDialog, and MCP PluginDraftDialog tabs."""
    import json  # noqa: PLC0415

    from synaptipy import __version__  # noqa: PLC0415
    from synaptipy.application.gui.batch_dialog import AddStepDialog, BatchAnalysisDialog  # noqa: PLC0415
    from synaptipy.application.gui.dialogs.plugin_draft_dialog import PluginDraftDialog  # noqa: PLC0415
    from synaptipy.application.plugin_drafts import store  # noqa: PLC0415

    captured: List[str] = []
    add_dlg = AddStepDialog(parent=window)
    idx_sd = add_dlg.analysis_combo.findData("spike_detection")
    if idx_sd >= 0:
        add_dlg.analysis_combo.setCurrentIndex(idx_sd)
    add_dlg.resize(520, 620)
    add_dlg.show()
    _pump(15)
    _grab(add_dlg, output_dir / "batch_add_step_dialog.png")
    captured.append("batch_add_step_dialog.png")
    add_dlg.close()

    batch_files = [p for p in (_ABF_SPIKING, _ABF_PASSIVE) if p.exists()]
    if batch_files:
        pipeline = [
            {"analysis": "lowpass_filter", "params": {"cutoff": 2000.0, "order": 4, "filter_type": "bessel"}},
            {"analysis": "rmp_analysis", "scope": "average", "params": {"baseline_start": 0.0, "baseline_end": 0.075}},
            {"analysis": "spike_detection", "scope": "average", "params": {"threshold": -20.0}},
        ]
        batch_dlg = BatchAnalysisDialog(files=batch_files, pipeline_config=pipeline, parent=window)
        df = batch_dlg.engine.run_batch(batch_files, pipeline)
        batch_dlg._on_finished(df)
        batch_dlg.adjustSize()
        batch_dlg.resize(1060, max(860, batch_dlg.sizeHint().height()))
        batch_dlg.show()
        _pump(15)
        for col_i in range(batch_dlg.results_table.columnCount()):
            hdr_item = batch_dlg.results_table.horizontalHeaderItem(col_i)
            raw_k = (hdr_item.toolTip() if hdr_item is not None else "") or ""
            hdr_txt = raw_k or ((hdr_item.text() if hdr_item is not None else "").strip().lower().replace(" ", "_"))
            if hdr_txt in ("subject_id", "cell_id", "file_path", "protocol", "protocol_fingerprint"):
                batch_dlg.results_table.setColumnHidden(col_i, True)
        _pump(10)
        _grab(batch_dlg, output_dir / "batch_results_populated.png")
        captured.append("batch_results_populated.png")
        batch_dlg.close()

    orig_draft_dir = store.DRAFT_DIR
    try:
        with tempfile.TemporaryDirectory(prefix="synaptipy-mcp-draft-doc-") as tmp_draft_root:
            store.DRAFT_DIR = Path(tmp_draft_root)
            sample_source = (
                "import numpy as np\n"
                "from synaptipy.core.analysis.registry import AnalysisRegistry\n\n\n"
                "@AnalysisRegistry.register(\n"
                '    name="mean_step_response",\n'
                '    label="Mean Step Response (mV)",\n'
                '    supported_channel_units=("mV",),\n'
                "    ui_params=[\n"
                '        {"name": "baseline_start", "label": "Baseline Start (s):", "type": "float", "default": 0.0},\n'
                '        {"name": "baseline_end", "label": "Baseline End (s):", "type": "float", "default": 0.05},\n'
                '        {"name": "response_start", "label": "Response Start (s):", '
                '"type": "float", "default": 0.10},\n'
                '        {"name": "response_end", "label": "Response End (s):", "type": "float", "default": 0.25},\n'
                "    ],\n"
                "    plots=[\n"
                '        {"type": "interactive_region", "data": ["baseline_start", "baseline_end"], "color": "blue"},\n'
                '        {"type": "interactive_region", "data": ["response_start", "response_end"], "color": "red"},\n'
                "    ],\n"
                ")\n"
                "def compute_mean_step_response(data, time, sampling_rate, **params):\n"
                '    b_mask = (time >= params["baseline_start"]) & (time <= params["baseline_end"])\n'
                '    r_mask = (time >= params["response_start"]) & (time <= params["response_end"])\n'
                "    v_base = float(np.mean(data[b_mask]))\n"
                "    v_resp = float(np.mean(data[r_mask]))\n"
                '    return {"delta_v_mv": round(v_resp - v_base, 4), "baseline_mv": round(v_base, 4)}\n'
            )
            saved = store.save_draft(
                name="mean_step_response",
                definition={
                    "measurement": (
                        "Subtract mean baseline voltage [baseline_start, baseline_end] "
                        "from mean step plateau [response_start, response_end]."
                    ),
                    "accepted_units": ["mV"],
                    "interactive_windows": ["baseline_start..baseline_end", "response_start..response_end"],
                    "synthetic_ground_truth": (
                        "-65.0 mV baseline stepping to -59.0 mV expects delta_v_mv = +6.0 mV; "
                        "null baseline expects 0.0 mV."
                    ),
                },
                source=sample_source,
                test_cases=[
                    {"name": "step_plus_6mv", "expected": {"delta_v_mv": 6.0}},
                    {"name": "null_overlap_0mv", "expected": {"delta_v_mv": 0.0}},
                ],
            )
            val_report = {
                "passed": True,
                "synaptipy_version": __version__,
                "draft_id": saved["draft_id"],
                "revision": saved["revision"],
                "sandbox": "isolated-container (--network=none, --read-only, 1 GiB cap)",
                "registry_checks": {"single_entry": True, "core_immutable": True, "unit_guard_verified": True},
                "cases": [
                    {
                        "case": "step_plus_6mv (-65 mV -> -59 mV)",
                        "expected": {"delta_v_mv": 6.0, "baseline_mv": -65.0},
                        "gui_observed": {"delta_v_mv": 6.0, "baseline_mv": -65.0},
                        "batch_observed": {"delta_v_mv": 6.0, "baseline_mv": -65.0},
                        "parity": "exact",
                    },
                    {
                        "case": "null_overlap_0mv (-65 mV flat)",
                        "expected": {"delta_v_mv": 0.0},
                        "gui_observed": {"delta_v_mv": 0.0},
                        "batch_observed": {"delta_v_mv": 0.0},
                        "parity": "exact",
                    },
                    {"case": "guard_reject_pA_units", "status": "rejected_as_expected (incompatible_units)"},
                ],
                "failures": [],
            }
            val_path = store.DRAFT_DIR / saved["draft_id"] / "validation.json"
            val_path.write_text(json.dumps(val_report, indent=2), encoding="utf-8")

            draft_dlg = PluginDraftDialog(window, plugins_enabled=True)
            draft_dlg.resize(840, 560)
            draft_dlg.show()
            _pump(15)
            _grab(draft_dlg, output_dir / "plugin_draft_review_definition.png")
            captured.append("plugin_draft_review_definition.png")

            tab_widgets = draft_dlg.findChildren(type(window.tab_widget))
            if tab_widgets:
                tab_widgets[0].setCurrentIndex(2)
                _pump(10)
                _grab(draft_dlg, output_dir / "plugin_draft_review_validation.png")
                captured.append("plugin_draft_review_validation.png")
            draft_dlg.close()
    finally:
        store.DRAFT_DIR = orig_draft_dir
    _pump(3)
    return captured


def _capture_preferences_and_customization_dialogs(window: Any, output_dir: Path) -> List[str]:
    """Capture Preferences (General & Performance), Plot Customization, and Analysis Configuration dialogs."""
    from synaptipy.application.gui.analysis_config_dialog import AnalysisConfigDialog  # noqa: PLC0415
    from synaptipy.application.gui.plot_customization_dialog import PlotCustomizationDialog  # noqa: PLC0415
    from synaptipy.application.gui.preferences_dialog import PreferencesDialog  # noqa: PLC0415

    captured: List[str] = []
    pref_dlg = PreferencesDialog(parent=window)
    pref_dlg.adjustSize()
    pref_dlg.resize(max(560, pref_dlg.sizeHint().width()), max(620, pref_dlg.sizeHint().height()))
    pref_dlg.tab_widget.setCurrentIndex(0)
    pref_dlg.show()
    _pump(12)
    _grab(pref_dlg, output_dir / "preferences_general_dialog.png")
    captured.append("preferences_general_dialog.png")

    pref_dlg.tab_widget.setCurrentIndex(1)
    pref_dlg.adjustSize()
    pref_dlg.resize(max(560, pref_dlg.sizeHint().width()), max(620, pref_dlg.sizeHint().height()))
    _pump(12)
    _grab(pref_dlg, output_dir / "preferences_performance_dialog.png")
    captured.append("preferences_performance_dialog.png")
    pref_dlg.close()

    plot_cust = PlotCustomizationDialog(parent=window)
    plot_cust.resize(860, 540)
    plot_cust.show()
    _pump(12)
    _grab(plot_cust, output_dir / "plot_customization_dialog.png")
    captured.append("plot_customization_dialog.png")
    plot_cust.close()

    cfg_dlg = AnalysisConfigDialog(parent=window)
    cfg_dlg.resize(940, 600)
    cfg_dlg.show()
    _pump(12)
    _grab(cfg_dlg, output_dir / "analysis_config_dialog.png")
    captured.append("analysis_config_dialog.png")
    cfg_dlg.close()
    _pump(3)
    return captured


def _capture_support_and_session_dialogs(window: Any, output_dir: Path) -> List[str]:
    """Capture PreprocessingComparison, SessionSummary, Update/Demo banners, CrashReportDialog, and HelpWindow."""
    import numpy as np  # noqa: PLC0415

    from synaptipy.application.__main__ import CrashReportDialog  # noqa: PLC0415
    from synaptipy.application.gui.help_window import HelpWindow  # noqa: PLC0415
    from synaptipy.application.gui.session_summary_dialog import SessionSummaryDialog  # noqa: PLC0415
    from synaptipy.application.gui.widgets.preprocessing_comparison import (  # noqa: PLC0415
        PreprocessingComparisonDialog,
    )
    from synaptipy.core.signal_processor import lowpass_filter  # noqa: PLC0415

    captured: List[str] = []
    if _ABF_SPIKING.exists():
        _load_explorer(window, _ABF_SPIKING, [_ABF_SPIKING], 0)
    rec = window.explorer_tab.get_current_recording()

    if rec is not None and rec.channels:
        ch0 = next(iter(rec.channels.values()))
        raw_y = np.asarray(ch0.get_data(17), dtype=float)
        raw_t = np.asarray(ch0.get_relative_time_vector(17), dtype=float)
        rng = np.random.default_rng(42)
        noisy_y = raw_y + rng.normal(0.0, 1.35, size=raw_y.size)
        filt_y = lowpass_filter(noisy_y, 1000.0, ch0.sampling_rate, order=4, filter_type="bessel")
        cmp_dlg = PreprocessingComparisonDialog(
            raw_data=noisy_y,
            raw_time=raw_t,
            processed_data=filt_y,
            processed_time=raw_t,
            title="Preprocessing Comparison - 4th-Order Bessel Lowpass (1000 Hz)",
            parent=window,
        )
        cmp_dlg.resize(980, 560)
        cmp_dlg.show()
        _pump(15)
        _grab(cmp_dlg, output_dir / "preprocessing_comparison_dialog.png")
        captured.append("preprocessing_comparison_dialog.png")
        cmp_dlg.close()

    sess_rows = [
        {
            "source_label": "Cell_01 (passive_step_current.abf)",
            "metrics": {"rin_mohm": 103.98, "tau_ms": 47.71, "rmp_mv": -65.28},
        },
        {
            "source_label": "Cell_02 (step_current_spiking.abf)",
            "metrics": {"rin_mohm": 131.24, "tau_ms": 38.40, "rmp_mv": -66.15},
        },
        {
            "source_label": "Cell_03 (optical_evoked_multichannel.abf)",
            "metrics": {"rin_mohm": 118.60, "tau_ms": 42.15, "rmp_mv": -65.72},
        },
    ]
    sess_dlg = SessionSummaryDialog(results=sess_rows, parent=window)
    sess_dlg.resize(740, 540)
    sess_dlg.show()
    _pump(12)
    _grab(sess_dlg, output_dir / "session_summary_dialog.png")
    captured.append("session_summary_dialog.png")
    sess_dlg.close()

    window.tab_widget.setCurrentIndex(0)
    window._demo_banner.setVisible(False)
    window.show_update_banner("0.2.0")
    _pump(10)
    _grab(window, output_dir / "main_window_update_banner.png")
    captured.append("main_window_update_banner.png")
    window._update_banner.setVisible(False)

    window._show_demo_download_banner()
    _pump(10)
    _grab(window, output_dir / "main_window_demo_banner.png")
    captured.append("main_window_demo_banner.png")
    window._demo_banner.setVisible(False)
    _pump(5)

    sample_tb = (
        "Traceback (most recent call last):\n"
        '  File "synaptipy/infrastructure/file_readers/neo_adapter.py", line 680, in read_recording\n'
        "    block = reader.read_block(lazy=False)\n"
        "synaptipy.shared.error_handling.FileReadError: Corrupt acquisition header in 'truncated_trial.abf' "
        "(expected 512-byte ABF2 header, got 48 bytes)\n"
    )
    crash_dlg = CrashReportDialog(sample_tb, parent=window)
    crash_dlg.resize(760, 500)
    crash_dlg.show()
    _pump(12)
    _grab(crash_dlg, output_dir / "crash_report_dialog.png")
    captured.append("crash_report_dialog.png")
    crash_dlg.close()

    help_win = HelpWindow(parent=window)
    help_win.resize(980, 640)
    help_win.show()
    _pump(20)
    _grab(help_win, output_dir / "offline_help_window.png")
    captured.append("offline_help_window.png")
    help_win.close()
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
        "analyser_ion_channels_activation_iv_popup.png",
        "analyser_ion_channels_activation_popup.png",
        "analyser_ion_channels_activation_tau_popup.png",
        "analyser_ion_channels_dynamic_kinetics.png",
        "analyser_ion_channels_dynamic_kinetics_popup.png",
        "analyser_ion_channels_inactivation.png",
        "analyser_ion_channels_inactivation_popup.png",
        "analyser_ion_channels_inactivation_test_popup.png",
        "analyser_ion_channels_nsfa.png",
        "analyser_ion_channels_nsfa_popup.png",
        "analyser_ion_channels_pharmacology_diary_popup.png",
        "analyser_ion_channels_pharmacology_hill.png",
        "analyser_ion_channels_pharmacology_hill_popup.png",
        "analyser_ion_channels_single_channel_dwell_popup.png",
        "analyser_ion_channels_tail_currents.png",
        "analyser_ion_channels_tail_currents_popup.png",
        "analyser_ion_channels_unitary_pharmacology.png",
        "analyser_ion_channels_unitary_pharmacology_popup.png",
        "analyser_ion_channels_use_dependence.png",
        "analyser_ion_channels_use_dependence_popup.png",
        "analyser_ion_channels_voltage_ramp.png",
        "analyser_ion_channels_voltage_ramp_iv_popup.png",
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
        "analysis_config_dialog.png",
        "batch_add_step_dialog.png",
        "batch_compatible_cross_file_average.png",
        "batch_results_populated.png",
        "crash_report_dialog.png",
        "explorer_protocol_map.png",
        "explorer_tab.png",
        "explorer_tab_cursors.png",
        "explorer_tab_mark_trials.png",
        "explorer_tab_multichannel.png",
        "explorer_tab_voltageclamp.png",
        "exporter_analysis_results.png",
        "exporter_nwb_metadata_dialog.png",
        "exporter_tab.png",
        "main_window_demo_banner.png",
        "main_window_update_banner.png",
        "offline_help_window.png",
        "plot_customization_dialog.png",
        "plot_export_dialog.png",
        "plugin_draft_review_definition.png",
        "plugin_draft_review_validation.png",
        "plugin_miniml_detected.png",
        "plugin_miniml_empty.png",
        "plugin_miniml_paths_filled.png",
        "plugin_opto_jitter_detected.png",
        "plugin_opto_jitter_popup.png",
        "plugin_spike_interface_detected.png",
        "plugin_spike_interface_empty.png",
        "plugin_synaptic_charge_detected.png",
        "preferences_general_dialog.png",
        "preferences_performance_dialog.png",
        "preprocessing_comparison_dialog.png",
        "preprocessing_reference_subtraction.png",
        "session_summary_dialog.png",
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


def capture_group_only(output_dir: Path, group: str, manifest_file: Optional[Path] = None) -> bool:
    """Capture one isolated documentation group without pruning other assets."""
    from PySide6.QtCore import QLocale, QTimer  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from synaptipy.application.gui.main_window import MainWindow  # noqa: PLC0415
    from synaptipy.application.session_manager import SessionManager  # noqa: PLC0415
    from synaptipy.shared.theme_manager import ThemeMode, apply_theme  # noqa: PLC0415

    app = QApplication.instance() or QApplication(sys.argv)
    QLocale.setDefault(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
    apply_theme(ThemeMode.DARK)

    try:
        import synaptipy.core.analysis  # noqa: F401 - register built-in analyses

        if group in {"miniml", "spikeinterface", "plugins-core"}:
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
        elif group == "ion-channels":
            captured = _capture_ion_channels(window, analyser, session_manager, output_dir)
        elif group == "exporter":
            captured = _capture_exporter_workflows(window, output_dir)
        elif group == "dialogs":
            captured = _capture_batch_and_mcp_dialogs(window, output_dir)
            captured.extend(_capture_preferences_and_customization_dialogs(window, output_dir))
            captured.extend(_capture_support_and_session_dialogs(window, output_dir))
        elif group == "plugins-core":
            captured = _capture_bundled_pure_plugins(window, analyser, session_manager, output_dir)
        elif group == "miniml":
            captured = _capture_miniml_plugin(window, analyser, session_manager, output_dir)
        elif group == "spikeinterface":
            captured = _capture_spike_interface_plugin(window, analyser, session_manager, output_dir)
        else:
            raise ValueError(f"Unknown screenshot group: {group}")

        window.close()
        _pump(3)
        if manifest_file is not None and captured:
            with open(manifest_file, "a", encoding="utf-8") as fh:
                for name in captured:
                    fh.write(f"{name}\n")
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
    groups = ("core", "exporter", "dialogs", "plugins-core", "miniml", "spikeinterface")
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="synaptipy-shots-manifest-") as tmp_dir:
        manifest_path = Path(tmp_dir) / "captured.txt"
        manifest_path.write_text("", encoding="utf-8")
        for group in groups:
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--output-dir",
                    str(output_dir),
                    "--only",
                    group,
                    "--manifest-file",
                    str(manifest_path),
                ],
                env=os.environ.copy(),
                text=True,
            )
            if result.returncode != 0:
                print(f"[ERROR] Screenshot group failed: {group}", file=sys.stderr)
                return False

        captured = list(
            dict.fromkeys(
                line.strip() for line in manifest_path.read_text(encoding="utf-8").splitlines() if line.strip()
            )
        )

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
            "ion-channels",
            "exporter",
            "dialogs",
            "plugins-core",
            "miniml",
            "spikeinterface",
        ),
        help="Capture one documentation image without pruning the existing screenshot set.",
    )
    parser.add_argument(
        "--manifest-file",
        type=Path,
        default=None,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()
    if args.only == "protocol-map":
        success = capture_protocol_map_only(args.output_dir)
    elif args.only == "batch-compatible-average":
        success = capture_batch_compatible_average_only(args.output_dir)
    elif args.only:
        success = capture_group_only(args.output_dir, args.only, manifest_file=args.manifest_file)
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
