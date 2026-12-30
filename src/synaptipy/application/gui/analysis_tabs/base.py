# src/synaptipy/application/gui/analysis_tabs/base.py
# -*- coding: utf-8 -*-
"""
Base class for individual analysis tab widgets. Defines the expected interface
and provides common functionality like selecting the analysis target item.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import copy
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from synaptipy.application.controllers.analysis_plot_manager import AnalysisPlotManager
from synaptipy.application.gui.dialogs.export_manager import ExportManager
from synaptipy.application.gui.dialogs.plot_export_dialog import PlotExportDialog
from synaptipy.application.gui.widgets.plot_canvas import SynaptipyPlotCanvas
from synaptipy.application.gui.widgets.preprocessing import PreprocessingWidget
from synaptipy.application.headless.preprocessing import normalize_preprocessing_slots
from synaptipy.application.services.data_loader_service import DataLoaderService

# Use absolute path to import NeoAdapter and Recording
from synaptipy.core.analysis.cross_file_utils import (
    CrossFileAverageResult,
    compute_cross_file_average,
    extract_per_file_trace,
)
from synaptipy.core.data_model import Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline
from synaptipy.infrastructure.file_readers import NeoAdapter
from synaptipy.shared.cursor_manager import CursorToolManager
from synaptipy.shared.data_cache import ByteBoundedSweepCache, pipeline_signature
from synaptipy.shared.error_handling import AnalysisNotConfigured
from synaptipy.shared.plot_customization import get_average_pen, get_plot_customization_signals, get_single_trial_pen
from synaptipy.shared.plot_exporter import PlotExporter
from synaptipy.shared.plot_zoom_sync import PlotZoomSyncManager
from synaptipy.shared.styling import (
    style_button,
)

log = logging.getLogger(__name__)


def _normalize_preprocessing_slots(settings: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return a deep-copied slot-based preprocessing dict with 'none' entries stripped, or None if empty."""
    return normalize_preprocessing_slots(settings)


_NAN_BATCH_MIN_SWEEPS: int = 8
_NAN_BATCH_MAX_LAYERS: int = 6
_BATCH_DISPLAY_BUDGET_POINTS: int = 180_000
_BASE_SWEEP_CACHE: ByteBoundedSweepCache = ByteBoundedSweepCache()


def _readonly_view(arr: np.ndarray) -> np.ndarray:
    """Return a non-writable NumPy view of *arr* without copying underlying buffer memory."""
    view = np.asarray(arr).view()
    view.setflags(write=False)
    return view


def _resolve_base_batch_layer_count(n_sweeps: int, pen: Any) -> int:
    """Return interleaved NaN-batch layer count (1 when opaque, up to 6 when translucent to preserve density)."""
    if n_sweeps <= 1:
        return 1
    try:
        qpen = pen if hasattr(pen, "color") else pg.mkPen(pen)
        alpha = int(qpen.color().alpha())
    except (AttributeError, TypeError, ValueError):
        alpha = 255
    if alpha >= 255:
        return 1
    return min(_NAN_BATCH_MAX_LAYERS, max(2, (n_sweeps + 2) // 3))


def _configure_fast_curve(curve: Any, is_batched: bool = False) -> None:
    """Configure view clipping and peak downsampling on monotonic curves; disable bisect clipping on NaN batches."""
    if is_batched:
        if hasattr(curve, "setDownsampling"):
            curve.setDownsampling(ds=1, auto=False, method="peak")
        if hasattr(curve, "setClipToView"):
            curve.setClipToView(False)
        return
    if hasattr(curve, "setDownsampling"):
        curve.setDownsampling(auto=True, method="peak")
    if hasattr(curve, "setClipToView"):
        curve.setClipToView(True)


def _peak_decimate_base_xy(t_arr: np.ndarray, y_arr: np.ndarray, ds: int) -> Tuple[np.ndarray, np.ndarray]:
    """Return chronologically ordered (x_out, y_out) min-max envelope decimated by factor *ds*."""
    seg_len = min(len(t_arr), len(y_arr))
    n = seg_len // ds
    if ds <= 1 or n <= 1:
        return t_arr[:seg_len], y_arr[:seg_len]
    main_len = n * ds
    y_blocks = y_arr[:main_len].reshape(n, ds)
    offsets = np.arange(n, dtype=np.intp) * ds
    idx_min = offsets + np.argmin(y_blocks, axis=1)
    idx_max = offsets + np.argmax(y_blocks, axis=1)
    first = np.minimum(idx_min, idx_max)
    second = np.maximum(idx_min, idx_max)
    has_rem = main_len < seg_len
    picks = np.empty(n * 2 + 2 + (2 if has_rem else 0), dtype=np.intp)
    picks[0] = 0
    picks[1 : 1 + n * 2 : 2] = first
    picks[2 : 1 + n * 2 : 2] = second
    pos = 1 + n * 2
    if has_rem:
        rem = y_arr[main_len:seg_len]
        r_min = main_len + int(np.argmin(rem))
        r_max = main_len + int(np.argmax(rem))
        picks[pos] = min(r_min, r_max)
        picks[pos + 1] = max(r_min, r_max)
        pos += 2
    picks[pos] = seg_len - 1
    keep = np.ones(pos + 1, dtype=bool)
    keep[1:] = picks[1 : pos + 1] != picks[:pos]
    chosen = picks[: pos + 1][keep]
    return t_arr[chosen], y_arr[chosen]


def _slice_base_sweep_to_x_range(
    t_arr: np.ndarray,
    y_arr: np.ndarray,
    x_range: Optional[Tuple[float, float]],
) -> Tuple[np.ndarray, np.ndarray]:
    """Slice a monotonic (t_arr, y_arr) sweep to *x_range* with a 1-sample boundary margin."""
    seg_len = min(len(t_arr), len(y_arr))
    if x_range is None or seg_len <= 2:
        return t_arr[:seg_len], y_arr[:seg_len]
    x_left, x_right = float(x_range[0]), float(x_range[1])
    if x_left >= x_right:
        return t_arr[:seg_len], y_arr[:seg_len]
    t_view = t_arr[:seg_len]
    i0 = max(0, int(np.searchsorted(t_view, x_left, side="left")) - 1)
    i1 = min(seg_len, int(np.searchsorted(t_view, x_right, side="right")) + 1)
    if i1 <= i0:
        return t_view[:0], y_arr[:0]
    return t_view[i0:i1], y_arr[i0:i1]


def _concat_ragged_base_xy(sweeps: List[Tuple[np.ndarray, np.ndarray]]) -> Tuple[np.ndarray, np.ndarray]:
    """Concatenate variable-length (t, y) sweeps with NaN separators."""
    lengths = [min(len(t), len(y)) for t, y in sweeps]
    total = sum(lengths) + max(0, len(sweeps) - 1)
    if total <= 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
    x_out = np.full(total, np.nan, dtype=np.float64)
    y_out = np.full(total, np.nan, dtype=np.float64)
    pos = 0
    for (t_arr, y_arr), seg_len in zip(sweeps, lengths):
        if seg_len > 0:
            x_out[pos : pos + seg_len] = t_arr[:seg_len]
            y_out[pos : pos + seg_len] = y_arr[:seg_len]
        pos += seg_len + 1
    return x_out, y_out


def _concat_nan_base_xy(sweeps: List[Tuple[np.ndarray, np.ndarray]]) -> Tuple[np.ndarray, np.ndarray]:
    """Concatenate (t, y) sweeps into single NaN-separated 1D arrays for connect='finite' rendering."""
    if not sweeps:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
    first_len = min(len(sweeps[0][0]), len(sweeps[0][1]))
    if first_len <= 0 or any(len(t) != first_len or len(y) != first_len for t, y in sweeps):
        return _concat_ragged_base_xy(sweeps)
    n_sweeps = len(sweeps)
    x_buf = np.empty((n_sweeps, first_len + 1), dtype=np.float64)
    y_buf = np.empty((n_sweeps, first_len + 1), dtype=np.float64)
    x_buf[:, -1] = np.nan
    y_buf[:, -1] = np.nan
    for idx, (t_arr, y_arr) in enumerate(sweeps):
        x_buf[idx, :first_len] = t_arr
        y_buf[idx, :first_len] = y_arr
    return x_buf.ravel()[:-1], y_buf.ravel()[:-1]


def _prepare_batched_base_xy(
    sweeps: List[Tuple[np.ndarray, np.ndarray]],
    x_range: Optional[Tuple[float, float]] = None,
    max_total_points: int = _BATCH_DISPLAY_BUDGET_POINTS,
) -> Tuple[np.ndarray, np.ndarray, bool]:
    """Slice *sweeps* to *x_range*, peak-decimate per sweep when exceeding budget, and NaN-concatenate."""
    sliced = [_slice_base_sweep_to_x_range(t_arr, y_arr, x_range) for t_arr, y_arr in sweeps]
    non_empty = [(t_s, y_s) for t_s, y_s in sliced if len(y_s) > 0]
    if not non_empty:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64), bool(x_range is not None)
    raw_total = sum(min(len(t_arr), len(y_arr)) for t_arr, y_arr in sweeps)
    visible_total = sum(len(y_s) for _, y_s in non_empty)
    if visible_total > max_total_points:
        ds = max(2, visible_total // max(1, max_total_points // 2))
        prepared = [_peak_decimate_base_xy(t_s, y_s, ds) for t_s, y_s in non_empty]
    else:
        prepared = non_empty
    x_nan, y_nan = _concat_nan_base_xy(prepared)
    return x_nan, y_nan, raw_total > max_total_points


def _has_usable_in_memory_recording(recording_ref: Any, item_type: Any) -> bool:
    """Return True when *recording_ref* can be emitted directly without re-reading disk."""
    if recording_ref is None:
        return False
    if item_type == "MultifileAverage":
        return True
    if not isinstance(recording_ref, Recording) or not recording_ref.channels:
        return False
    if getattr(recording_ref, "_closed", False):
        return False
    return any(
        int(getattr(ch, "num_trials", 0) or len(getattr(ch, "data_trials", []) or [])) > 0
        for ch in recording_ref.channels.values()
    )


# Custom metaclass to resolve Qt/ABC metaclass conflict
class QABCMeta(type(QtWidgets.QWidget), type(ABC)):
    """Metaclass that combines Qt's metaclass with ABC's metaclass."""

    pass


class BaseAnalysisTab(QtWidgets.QWidget, ABC, metaclass=QABCMeta):
    """Base Class for all analysis sub-tabs."""

    # Removed TRIAL_MODES as it's less relevant now

    def __init__(
        self,
        neo_adapter: NeoAdapter,
        settings_ref: Optional[QtCore.QSettings] = None,
        parent: Optional[QtWidgets.QWidget] = None,
    ):
        """
        Initialize the base analysis tab.

        Args:
            neo_adapter: Instance of the NeoAdapter for loading data.
            settings_ref: Reference to QSettings for state persistence.
            parent: Parent widget.
        """
        super().__init__(parent)
        self.neo_adapter = neo_adapter
        self._settings = settings_ref
        self._analysis_items: List[Dict[str, Any]] = []  # Store the full list from AnalyserTab
        self._selected_item_index: int = -1

        # Popup Management
        self._popup_windows: List[QtWidgets.QWidget] = []
        self._analysis_thread: Optional[QtCore.QThread] = None

        # Data placeholders
        # Store the currently loaded recording corresponding to the selected item (if it's a 'Recording' type)
        self._selected_item_recording: Optional[Recording] = None
        # UI element for selecting the analysis item - REMOVED: Now centralized in parent AnalyserTab
        # self.analysis_item_combo: Optional[QtWidgets.QComboBox] = None
        # --- ADDED: Plot Canvas (replaces plot_widget wrapper) ---
        self.plot_canvas: Optional[SynaptipyPlotCanvas] = None
        # self.plot_widget will now reference the main PlotItem for compatibility
        self.plot_widget: Optional[pg.PlotItem] = None
        self.cursor_manager: Optional[CursorToolManager] = None
        # --- END ADDED ---
        # --- ADDED: Save Button ---
        self.save_button: Optional[QtWidgets.QPushButton] = None
        # Saved Results list widget (populated by _setup_save_button)
        self._saved_results_list: Optional[QtWidgets.QListWidget] = None
        # --- END ADDED ---
        # --- ADDED: Zoom Sync Manager ---
        self.zoom_sync: Optional[PlotZoomSyncManager] = None
        # --- END ADDED ---
        # --- ADDED: Reset View Button ---
        self.reset_view_button: Optional[QtWidgets.QPushButton] = None
        # --- END ADDED ---

        # --- ADDED: Preprocessing State ---
        # self.preprocessing_widget initialized below
        self._preprocessed_data: Optional[Dict[str, Any]] = None  # Cached preprocessed data
        self._is_preprocessing: bool = False
        self._active_preprocessing_settings: Optional[Dict[str, Any]] = None  # Persist settings
        self._tab_local_preprocessing_settings: Optional[Dict[str, Any]] = None  # "This Tab Only" settings
        # Pipeline
        self.pipeline = SignalProcessingPipeline()

        # --- ADDED: Global Analysis Window ---
        self.analysis_region: Optional[pg.LinearRegionItem] = None
        self.restrict_analysis_checkbox: Optional[QtWidgets.QCheckBox] = None
        # --- END ADDED ---

        # --- ADDED: Trial Filtering State ---
        self._filtered_indices: Optional[List[int]] = None
        # Interleaved-trial spinboxes (created in _setup_data_group; initialised here
        # so attribute access never raises AttributeError before setup completes)
        self.interleaved_gap_spin: Optional[QtWidgets.QSpinBox] = None
        self.interleaved_start_spin: Optional[QtWidgets.QSpinBox] = None
        self.apply_interleaved_btn: Optional[QtWidgets.QPushButton] = None
        # --- END ADDED ---

        # --- ADDED: Preprocessing Widget Init ---
        # Initialize early so it's available for layout placement by subclasses
        self.preprocessing_widget = PreprocessingWidget()
        self.preprocessing_widget.preprocessing_requested.connect(self._handle_preprocessing_request)
        self.preprocessing_widget.preprocessing_reset_requested.connect(self._handle_preprocessing_reset)
        self._cached_reference_recordings: Dict[str, Any] = {}
        self._logged_ref_provenance_keys: set = set()
        # --- END ADDED ---

        # --- Scrollbar State ---
        # Scrollbar widgets and base ranges now live inside SynaptipyPlotCanvas
        # Canvas owns its own scrollbar state.
        # before the canvas is created, the properties return None / False safely.

        # --- PHASE 1: Data Selection and Plotting ---
        self.signal_channel_combobox: Optional[QtWidgets.QComboBox] = None
        self.data_source_combobox: Optional[QtWidgets.QComboBox] = None
        self._current_plot_data: Optional[Dict[str, Any]] = None

        # --- PHASE 2: Analysis Results ---
        self._last_analysis_result: Optional[Dict[str, Any]] = None

        # --- PHASE 3: Debounce Timer for Parameter Changes ---
        self._analysis_debounce_timer: Optional[QtCore.QTimer] = None
        self._debounce_delay_ms: int = 500  # 500ms delay for debouncing

        # Initialize debounce timer
        self._analysis_debounce_timer = QtCore.QTimer(self)
        self._analysis_debounce_timer.setSingleShot(True)
        self._analysis_debounce_timer.timeout.connect(self._trigger_analysis)

        self._base_lod_sources: List[Tuple[List[Tuple[np.ndarray, np.ndarray]], Any, int]] = []
        self._base_lod_timer: QtCore.QTimer = QtCore.QTimer(self)
        self._base_lod_timer.setSingleShot(True)
        self._base_lod_timer.setInterval(30)
        self._base_lod_timer.timeout.connect(self._refresh_base_multi_sweep_lod)

        # --- PHASE 2: Threading (delegated to DataLoaderService) ---
        self._data_loader = DataLoaderService(neo_adapter, parent=self)
        self._data_loader.recording_loaded.connect(self._on_item_load_success)
        self._data_loader.load_failed.connect(self._on_item_load_error)
        self._data_loader.load_finished.connect(self._on_item_load_finished)
        log.debug(
            "BaseAnalysisTab: DataLoaderService ready (max threads: %d)",
            self._data_loader.thread_pool.maxThreadCount(),
        )

        # --- PHASE 4: Export delegation (Phase 4 of CoI refactor) ---
        self.export_manager = ExportManager(parent=self)

        # --- PHASE 4: Session Accumulation ---
        self._accumulated_results: List[Dict[str, Any]] = []
        self.add_to_session_button: Optional[QtWidgets.QPushButton] = None
        self.view_session_button: Optional[QtWidgets.QPushButton] = None

        # --- PHASE 5: Popup Windows and Thread Management ---
        self._popup_windows: List[QtWidgets.QWidget] = []  # Track popup windows for cleanup
        self._analysis_thread: Optional[QtCore.QThread] = None  # Track analysis thread for cleanup

        # --- PHASE 6: Visibility gating ---
        # When a file is loaded in the Explorer while this tab is hidden, we
        # defer the analysis update and process it lazily on next showEvent.
        self._pending_update: bool = False
        self._item_load_seq: int = 0
        self._wait_cursor_active: bool = False
        self._pending_synced_x_range: Optional[Tuple[float, float]] = None

        log.debug(f"Initializing BaseAnalysisTab: {self.__class__.__name__}")

        # Connect Customization Signals
        get_plot_customization_signals().preferences_updated.connect(self._on_plot_preferences_updated)

    def _set_wait_cursor(self, active: bool) -> None:
        """Set or restore WaitCursor in a strictly balanced 1-to-1 manner."""
        if active:
            if not self._wait_cursor_active:
                QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
                self._wait_cursor_active = True
        else:
            if self._wait_cursor_active:
                QtWidgets.QApplication.restoreOverrideCursor()
                self._wait_cursor_active = False

    def _on_plot_preferences_updated(self):
        """Handle global plot preference changes efficiently."""
        if self._current_plot_data and self.plot_widget:
            self._update_plot_pens_only()
            if self._last_analysis_result is not None:
                try:
                    self._plot_analysis_visualizations(self._last_analysis_result)
                except Exception as exc:
                    log.debug("Could not refresh analysis overlays on preference change: %s", exc)
            if self.plot_canvas and self.plot_canvas.widget:
                self.plot_canvas.widget.update()
        elif self.plot_widget:
            self._update_plot_pens_only()

    def _is_active_analysis_tab(self) -> bool:
        """Return True only when this widget is active at every level of tab nesting.

        At each ``QTabWidget`` ancestor, verifies that this widget is contained
        within the currently selected page.  This handles the internal
        ``QStackedWidget`` layer that QTabWidget inserts between the tab-widget
        and its pages.

        When no QTabWidget ancestor exists (standalone test widgets) the method
        falls back to ``isVisible()``.
        """
        parent = self.parentWidget()
        found_tab_widget = False
        while parent is not None:
            if isinstance(parent, QtWidgets.QTabWidget):
                found_tab_widget = True
                current_page = parent.currentWidget()
                # self must be the current page or a descendant of it
                if current_page is not self and (current_page is None or not current_page.isAncestorOf(self)):
                    return False
            parent = parent.parentWidget()
        if not found_tab_widget:
            return self.isVisible()
        return True

    def showEvent(self, event) -> None:
        """Process any deferred analysis update accumulated while this tab was hidden."""
        super().showEvent(event)
        if getattr(self, "_pending_update", False):
            self._pending_update = False
            log.debug(f"{self.__class__.__name__}: processing deferred update on showEvent")
            # This replays an automatic update that was deferred while hidden, so
            # it must stay automatic.  Calling _trigger_analysis() directly makes
            # sender() something other than the debounce timer, which used to
            # promote the replay to a manual run and let it raise a modal error
            # box the moment the user selected the tab.
            self._replaying_deferred_update = True
            try:
                self._trigger_analysis()
            finally:
                self._replaying_deferred_update = False

    # --- ADDED: Method to set global controls (Removed duplicate) ---
    # The actual implementation is further down in the file.

    def _setup_toolbar(self, parent_layout: QtWidgets.QLayout) -> None:
        """
        Setup the toolbar with common actions (Reset View, Save Plot).

        Args:
            parent_layout: The layout to add the toolbar to.
        """
        toolbar_layout = QtWidgets.QHBoxLayout()

        # Reset View Button
        self.reset_view_button = QtWidgets.QPushButton("Reset View")
        style_button(self.reset_view_button)
        self.reset_view_button.clicked.connect(self._reset_plot_view)
        toolbar_layout.addWidget(self.reset_view_button)

        # Save Plot Button
        self.save_plot_button = QtWidgets.QPushButton("Save Plot")
        style_button(self.save_plot_button)
        self.save_plot_button.clicked.connect(self._save_plot)
        toolbar_layout.addWidget(self.save_plot_button)

        # Restrict Analysis Checkbox
        self.restrict_analysis_checkbox = QtWidgets.QCheckBox("Restrict Analysis Window")
        self.restrict_analysis_checkbox.setToolTip("Only analyze data within the green region")
        self.restrict_analysis_checkbox.stateChanged.connect(self._toggle_analysis_region)
        toolbar_layout.addWidget(self.restrict_analysis_checkbox)

        # Cursor tools are now in a separate group box
        toolbar_layout.addStretch()
        parent_layout.addLayout(toolbar_layout)

    def _setup_cursor_group(self, parent_layout: QtWidgets.QLayout) -> None:
        """Create a dedicated group box for Interactive Cursor tools."""
        group_box = QtWidgets.QGroupBox("Interactive Cursor")
        layout = QtWidgets.QHBoxLayout()

        self.show_cursor_checkbox = QtWidgets.QCheckBox("Show")
        self.show_cursor_checkbox.setToolTip("Click on the plot to place persistent cursor markers")
        self.show_cursor_checkbox.stateChanged.connect(self._toggle_cursor_mode)
        layout.addWidget(self.show_cursor_checkbox)

        self.delta_mode_checkbox = QtWidgets.QCheckBox("Delta")
        self.delta_mode_checkbox.setToolTip("Click twice on the plot to measure differences")
        self.delta_mode_checkbox.setEnabled(False)
        self.delta_mode_checkbox.stateChanged.connect(self._toggle_delta_mode)
        layout.addWidget(self.delta_mode_checkbox)

        self.undo_cursor_button = QtWidgets.QPushButton("Undo Last")
        style_button(self.undo_cursor_button)
        self.undo_cursor_button.clicked.connect(self._undo_last_cursor)
        layout.addWidget(self.undo_cursor_button)

        self.clear_cursors_button = QtWidgets.QPushButton("Clear All")
        style_button(self.clear_cursors_button)
        self.clear_cursors_button.clicked.connect(self._clear_cursors)
        layout.addWidget(self.clear_cursors_button)

        self.save_cursor_button = QtWidgets.QPushButton("Save Cursors")
        self.save_cursor_button.setToolTip("Save placed cursor measurements to Exporter")
        style_button(self.save_cursor_button)
        self.save_cursor_button.clicked.connect(self._save_cursor_value)
        layout.addWidget(self.save_cursor_button)

        group_box.setLayout(layout)
        parent_layout.addWidget(group_box)

    def _reset_plot_view(self) -> None:
        """Reset the plot view to default range."""
        vb = self.plot_widget.getViewBox() if self.plot_widget else None
        if vb is not None:
            # Clear any hard limits that could constrain the reset, then
            # enable auto-range so the ViewBox immediately snaps back to the
            # full bounding rect of all visible plot items.
            vb.setLimits(xMin=None, xMax=None, yMin=None, yMax=None)
            vb.enableAutoRange(axis=pg.ViewBox.XYAxes, enable=True)
        elif self.plot_widget:
            self.plot_widget.autoRange()

    def _save_plot(self):
        """Save the current plot using the shared PlotExportDialog."""
        if not self.plot_widget:
            QtWidgets.QMessageBox.warning(self, "Export Error", "No plot widget available.")
            return
        if not self._selected_item_recording:
            QtWidgets.QMessageBox.warning(self, "Export Error", "No recording loaded. Please load data first.")
            return

        dialog = PlotExportDialog(self)
        if dialog.exec():
            settings = dialog.get_settings()
            fmt = settings["format"]
            dpi = settings["dpi"]

            # Default filename
            default_name = f"plot_{self._selected_item_recording.source_file.stem}_analysis.{fmt}"
            filename, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save Plot", str(Path.home() / default_name), f"Images (*.{fmt})"
            )

            if filename:
                # Provide context for export (Analysis tabs specific)
                export_config = {
                    "plot_mode": "Analysis",  # Custom mode string
                    "selected_trial_indices": self._filtered_indices or "All",
                    "channel": self.signal_channel_combobox.currentText() if self.signal_channel_combobox else "",
                    "data_source": self.data_source_combobox.currentText() if self.data_source_combobox else "",
                }

                exporter = PlotExporter(
                    recording=self._selected_item_recording,
                    plot_canvas_widget=self.plot_widget,
                    plot_canvas_wrapper=None,  # Analysis tabs don't use PlotCanvas wrapper same way
                    config=export_config,
                )

                try:
                    exported = exporter.export(filename, fmt, dpi)
                    if exported:
                        if hasattr(self, "status_label") and self.status_label:
                            self.status_label.setText(f"Status: Plot saved to {filename}")
                    else:
                        QtWidgets.QMessageBox.warning(self, "Export Error", f"Could not export plot to '{filename}'.")
                except Exception as e:
                    log.error(f"Error saving plot: {e}")
                    QtWidgets.QMessageBox.critical(self, "Export Error", f"Failed to save plot:\n{e}")

    def _init_cursor_manager(self):
        if self.plot_canvas and self.plot_canvas.widget:
            if self.cursor_manager is not None and self.cursor_manager.widget is not self.plot_canvas.widget:
                try:
                    self.cursor_manager.clear()
                except Exception:
                    pass
                self.cursor_manager = None
            if not self.cursor_manager:
                self.cursor_manager = CursorToolManager(
                    widget=self.plot_canvas.widget, scene=self.plot_canvas.widget.scene()
                )

    def _toggle_cursor_mode(self, state):
        is_checked = state == QtCore.Qt.CheckState.Checked.value
        self.delta_mode_checkbox.setEnabled(is_checked)
        if not is_checked:
            self.delta_mode_checkbox.setChecked(False)
        self._init_cursor_manager()
        if self.cursor_manager:
            self.cursor_manager.set_cursor_enabled(is_checked)

    def _toggle_delta_mode(self, state):
        self._init_cursor_manager()
        if self.cursor_manager:
            self.cursor_manager.set_delta_mode_enabled(state == QtCore.Qt.CheckState.Checked.value)

    def _undo_last_cursor(self):
        if self.cursor_manager:
            self.cursor_manager.undo()

    def _clear_cursors(self):
        if self.cursor_manager:
            self.cursor_manager.clear()

    def _get_cursor_save_context(self):
        """Return (channel_name, unit, file_name, analysis_chosen) for cursor saving."""
        channel_name = ""
        unit = ""
        if hasattr(self, "signal_channel_combobox") and self.signal_channel_combobox:
            channel_name = self.signal_channel_combobox.currentText()
        if self._current_plot_data:
            unit = self._current_plot_data.get("units", "")
            if not channel_name:
                channel_name = self._current_plot_data.get("channel_name", "")
        file_name = "Unknown"
        if self._selected_item_recording and self._selected_item_recording.source_file:
            file_name = self._selected_item_recording.source_file.name
        return channel_name, unit, file_name, self.get_display_name()

    def _get_cursor_data_source(self):
        """Return current data_source value from the data_source_combobox."""
        if hasattr(self, "data_source_combobox") and self.data_source_combobox:
            data = self.data_source_combobox.currentData()
            if data in ("average", "cross_file_average") or isinstance(data, int):
                return data
            idx = self.data_source_combobox.currentIndex()
            if idx == 0:
                return "average"
            if idx > 0:
                return idx - 1
        return None

    def _build_cursor_entry_dict(self, entry, channel_name, unit, file_name, analysis_chosen, data_source):
        """Build the result object and cursor_dict for a single history entry."""
        from synaptipy.core.results import CursorDeltaResult, CursorResult

        if entry["type"] == "single":
            x_val, y_val = entry["data"]
            result_obj = CursorResult(
                value=(x_val, y_val),
                unit=unit,
                file_name=file_name,
                analysis_chosen=analysis_chosen,
                x_cursor=x_val,
                y_cursor=y_val,
                channel_name=channel_name,
            )
            return {
                "result_object": result_obj,
                "data_source": data_source,
                "x_cursor": x_val,
                "y_cursor": y_val,
                "channel": channel_name,
                "is_manual_cursor": True,
            }

        x1, y1, x2, y2, dx, dy, pair_id = entry["data"]
        result_obj = CursorDeltaResult(
            value=(x1, y1, x2, y2),
            unit=unit,
            file_name=file_name,
            analysis_chosen=analysis_chosen,
            x1=x1,
            y1=y1,
            x2=x2,
            y2=y2,
            delta_x=dx,
            delta_y=dy,
            pair_id=pair_id,
            channel_name=channel_name,
        )
        return {
            "result_object": result_obj,
            "data_source": data_source,
            "x1": x1,
            "y1": y1,
            "x2": x2,
            "y2": y2,
            "delta_x": dx,
            "delta_y": dy,
            "pair_id": pair_id,
            "channel": channel_name,
            "is_manual_cursor": True,
        }

    def _save_cursor_value(self):
        if not self.cursor_manager:
            return

        cursor_history = self.cursor_manager.get_cursor_history()
        if not cursor_history:
            QtWidgets.QMessageBox.warning(self, "Save Cursor", "No cursor values on the plot to save.")
            return

        if not self._selected_item_recording:
            QtWidgets.QMessageBox.warning(self, "Save Cursor", "No recording loaded.")
            return

        channel_name, unit, file_name, analysis_chosen = self._get_cursor_save_context()
        data_source = self._get_cursor_data_source()

        saved_count = 0
        for entry in cursor_history:
            cursor_dict = self._build_cursor_entry_dict(
                entry, channel_name, unit, file_name, analysis_chosen, data_source
            )
            if self._request_save_result(cursor_dict):
                self._append_to_saved_results_list(cursor_dict)
                saved_count += 1

        if saved_count > 0 and hasattr(self, "status_label") and self.status_label:
            self.status_label.setText(f"Status: Saved {saved_count} cursor results.")

    # --- END ADDED ---

    # --- Methods for UI setup to be called by subclasses ---
    # REMOVED: _setup_analysis_item_selector - now centralized in parent AnalyserTab
    # Subclasses no longer need to call this method

    # --- ADDED: Method to set global controls ---
    def set_global_controls(self, source_list_widget: QtWidgets.QListWidget, item_combo: QtWidgets.QComboBox):
        """
        Receives global control widgets from AnalyserTab and places them at the top
        of the tab's left panel. Subclasses must have 'global_controls_layout' attribute.
        """
        if not hasattr(self, "global_controls_layout") or self.global_controls_layout is None:
            log.warning(f"{self.__class__.__name__}: 'global_controls_layout' not found. Global controls not added.")
            return

        layout = self.global_controls_layout

        # Initialize references to containers if they don't exist
        if not hasattr(self, "_global_source_group"):
            self._global_source_group = None
        if not hasattr(self, "_global_combo_group"):
            self._global_combo_group = None

        # 1. Handle Source List Widget
        if self._global_source_group is None:
            # Create container
            self._global_source_group = QtWidgets.QGroupBox("Analysis Input Set")
            layout_inner = QtWidgets.QVBoxLayout(self._global_source_group)
            layout_inner.setContentsMargins(5, 5, 5, 5)
            # Insert at top
            layout.insertWidget(0, self._global_source_group)

        # Reparent source list to our container
        # Note: addWidget automatically reparents
        self._global_source_group.layout().addWidget(source_list_widget)
        source_list_widget.setVisible(True)

        # 2. Handle Combo Widget
        if self._global_combo_group is None:
            # Create container
            # RENAME: "Analyze Item" -> "Selected File"
            self._global_combo_group = QtWidgets.QGroupBox("Selected File")
            layout_inner = QtWidgets.QVBoxLayout(self._global_combo_group)
            layout_inner.setContentsMargins(5, 5, 5, 5)
            # Insert after source group
            layout.insertWidget(1, self._global_combo_group)

        # Reparent combo to our container
        self._global_combo_group.layout().addWidget(item_combo)
        item_combo.setVisible(True)

        # REMOVED: Preprocessing Widget Injection
        # We now rely on subclasses to place self.preprocessing_widget explicitly
        # where they want it (between Data Source and Params usually).

        log.debug(f"{self.__class__.__name__}: Global controls injected/reparented.")

    # --- Preprocessing Logic (Pipeline Integrated) ---
    def _handle_preprocessing_request(self, settings: Dict[str, Any]):  # noqa: C901
        """
        Handle signal from PreprocessingWidget.
        Updates the pipeline and triggers re-plotting.
        Also notifies parent AnalyserTab to enable global preprocessing.
        Supports multiple filters - same filter type replaces, different types accumulate.
        """
        if self._selected_item_recording is None:
            QtWidgets.QMessageBox.warning(self, "No Data", "No recording loaded to preprocess.")
            return

        self._is_preprocessing = True
        step_copy = copy.deepcopy(settings) if isinstance(settings, dict) else {}

        # Store settings in slot format - merge with existing
        step_type = step_copy.get("type")
        if self._active_preprocessing_settings is None:
            self._active_preprocessing_settings = {}
        else:
            self._active_preprocessing_settings = copy.deepcopy(self._active_preprocessing_settings)

        if step_type == "reference":
            if str(step_copy.get("method", "")).strip().lower() in ("none", "") or not step_copy.get("reference_file"):
                self._active_preprocessing_settings.pop("reference", None)
            else:
                self._active_preprocessing_settings["reference"] = step_copy
        elif step_type == "baseline":
            if str(step_copy.get("method", "")).strip().lower() in ("none", ""):
                # "None" selected - remove baseline step and revert
                self._active_preprocessing_settings.pop("baseline", None)
            else:
                self._active_preprocessing_settings["baseline"] = step_copy
        elif step_type == "filter":
            filter_method = step_copy.get("method", "unknown")
            if str(filter_method).strip().lower() in ("none", ""):
                self._active_preprocessing_settings.pop("filters", None)
            else:
                if "filters" not in self._active_preprocessing_settings:
                    self._active_preprocessing_settings["filters"] = {}
                # Same filter method replaces old one
                self._active_preprocessing_settings["filters"][filter_method] = step_copy

        self._active_preprocessing_settings = _normalize_preprocessing_slots(self._active_preprocessing_settings)
        self._tab_local_preprocessing_settings = None

        # Rebuild pipeline from all settings
        self._rebuild_pipeline_from_settings()

        # --- Notify Parent AnalyserTab about preprocessing ---
        # This enables global preprocessing across all sub-tabs
        parent_analyser = self.parent()
        while parent_analyser is not None:
            if hasattr(parent_analyser, "set_global_preprocessing"):
                parent_analyser.set_global_preprocessing(copy.deepcopy(step_copy) if step_copy else None)
                log.debug("Notified parent AnalyserTab about preprocessing change.")
                break
            parent_analyser = parent_analyser.parent()

        if self.preprocessing_widget:
            self.preprocessing_widget.set_processing_state(True)

        try:
            # Use cached data if available for faster processing
            if self._current_plot_data and "raw_data" in self._current_plot_data:
                self._apply_preprocessing_to_cached_data()
            else:
                # Fallback to full re-plot
                self._plot_selected_data()

            # Processing is synchronous, so just finish up
            self._is_preprocessing = False
            if self.preprocessing_widget:
                self.preprocessing_widget.set_processing_state(False)

        except Exception as e:
            log.error(f"Failed to start preprocessing: {e}", exc_info=True)
            self._on_preprocessing_error(e)

    def apply_global_preprocessing(self, settings, tab_only: bool = False):  # noqa: C901
        """
        Called by parent AnalyserTab to apply global (or tab-local) preprocessing.
        Updates local state and re-plots if data is loaded.

        Args:
            settings: Can be None (clear), a single step dict, or slot-based dict
            tab_only: When True, persist settings as tab-local so item/tab switches keep them.
        """
        log.debug(
            f"{self.__class__.__name__}: Applying preprocessing (has_settings={settings is not None}, "
            f"tab_only={tab_only})"
        )

        if settings is None:
            # Reset all preprocessing
            self._active_preprocessing_settings = None
            self._tab_local_preprocessing_settings = None
            self._preprocessed_data = None
            self.pipeline.clear()
            # Reset the PreprocessingWidget UI so combos show "None"
            if self.preprocessing_widget:
                self.preprocessing_widget.reset_ui()
        elif "reference" in settings or "baseline" in settings or "filters" in settings:
            # Slot-based format - apply all valid steps
            self._active_preprocessing_settings = _normalize_preprocessing_slots(settings)
            self._rebuild_pipeline_from_settings()
            if self.preprocessing_widget:
                if self._active_preprocessing_settings is None:
                    self.preprocessing_widget.reset_ui()
                elif hasattr(self.preprocessing_widget, "sync_from_settings"):
                    self.preprocessing_widget.sync_from_settings(self._active_preprocessing_settings)
        else:
            # Single step format - accumulate by type
            step_copy = copy.deepcopy(settings)
            step_type = step_copy.get("type")
            if self._active_preprocessing_settings is None:
                self._active_preprocessing_settings = {}
            else:
                self._active_preprocessing_settings = copy.deepcopy(self._active_preprocessing_settings)

            if step_type == "reference":
                ref_m = str(step_copy.get("method") or step_copy.get("mode") or "").strip().lower()
                if ref_m in ("none", "") or not step_copy.get("reference_file"):
                    self._active_preprocessing_settings.pop("reference", None)
                else:
                    step_copy["method"] = ref_m
                    self._active_preprocessing_settings["reference"] = step_copy
            elif step_type == "baseline":
                if str(step_copy.get("method", "")).strip().lower() in ("none", ""):
                    self._active_preprocessing_settings.pop("baseline", None)
                else:
                    self._active_preprocessing_settings["baseline"] = step_copy
            elif step_type == "filter":
                filter_method = step_copy.get("method", "unknown")
                if str(filter_method).strip().lower() in ("none", ""):
                    self._active_preprocessing_settings.pop("filters", None)
                else:
                    if "filters" not in self._active_preprocessing_settings:
                        self._active_preprocessing_settings["filters"] = {}
                    self._active_preprocessing_settings["filters"][filter_method] = step_copy

            self._active_preprocessing_settings = _normalize_preprocessing_slots(self._active_preprocessing_settings)
            self._rebuild_pipeline_from_settings()
            if self.preprocessing_widget:
                if self._active_preprocessing_settings is None:
                    self.preprocessing_widget.reset_ui()
                elif hasattr(self.preprocessing_widget, "sync_from_settings"):
                    self.preprocessing_widget.sync_from_settings(self._active_preprocessing_settings)

        if tab_only:
            self._tab_local_preprocessing_settings = copy.deepcopy(self._active_preprocessing_settings)
        elif settings is not None:
            # Non-None global preprocessing overrides any previous tab-local preprocessing
            self._tab_local_preprocessing_settings = None

        # Re-plot if we have data loaded
        if self._selected_item_recording is not None and self._current_plot_data:
            try:
                if "raw_data" in self._current_plot_data:
                    self._apply_preprocessing_to_cached_data()
                else:
                    self._plot_selected_data()
            except Exception as e:
                log.error(f"Failed to re-plot after global preprocessing: {e}")

    def _handle_preprocessing_reset(self):
        """Handle the Reset Preprocessing button click.

        Clears all preprocessing state (pipeline, cached data, settings),
        resets the PreprocessingWidget UI controls to their default state,
        notifies the parent AnalyserTab to propagate the reset globally,
        and re-plots with raw data.
        """
        log.debug(f"{self.__class__.__name__}: Preprocessing reset requested.")

        # 1. Clear local state
        self._active_preprocessing_settings = None
        self._tab_local_preprocessing_settings = None
        self._preprocessed_data = None
        self.pipeline.clear()

        # 2. Reset the PreprocessingWidget UI controls (combos back to "None")
        if self.preprocessing_widget:
            self.preprocessing_widget.reset_ui()

        # 3. Notify parent AnalyserTab to propagate reset to all sibling tabs
        #    and update SessionManager
        parent_analyser = self.parent()
        while parent_analyser is not None:
            if hasattr(parent_analyser, "set_global_preprocessing"):
                parent_analyser.set_global_preprocessing(None)
                log.debug("Notified parent AnalyserTab about preprocessing reset.")
                break
            parent_analyser = parent_analyser.parent()

        # 4. Update SessionManager directly as well
        try:
            from synaptipy.application.session_manager import SessionManager

            SessionManager().preprocessing_settings = None
        except Exception as e:
            log.warning(f"Could not clear SessionManager preprocessing: {e}")

        # 5. Re-plot with raw data if data is loaded
        if self._selected_item_recording is not None:
            try:
                self._plot_selected_data()
            except Exception as e:
                log.error(f"Failed to re-plot after preprocessing reset: {e}")

    def _refresh_reference_widget_options(self) -> None:
        """Sync available session recordings into PreprocessingWidget's Blocker dropdown."""
        if not self.preprocessing_widget or not hasattr(self.preprocessing_widget, "set_available_recordings"):
            return
        cur_path = None
        if 0 <= self._selected_item_index < len(self._analysis_items):
            cur_path = self._analysis_items[self._selected_item_index].get("path")
        self.preprocessing_widget.set_available_recordings(self._analysis_items, exclude_path=cur_path)

    def _load_reference_recording(self, ref_file: str) -> Optional[Recording]:
        """Return a cached or freshly loaded Recording for *ref_file*."""
        if not ref_file:
            return None
        for item in self._analysis_items or []:
            if str(item.get("path", "")) == ref_file and item.get("recording_ref") is not None:
                return item["recording_ref"]
        if ref_file in self._cached_reference_recordings:
            return self._cached_reference_recordings[ref_file]
        try:
            raw_path = ref_file.split("::", 1)[0] if "::" in ref_file else ref_file
            proto = ref_file.split("::", 1)[1] if "::" in ref_file else None
            p = Path(raw_path)
            if isinstance(self.neo_adapter, NeoAdapter) and not p.exists():
                return None
            rec = self.neo_adapter.read_recording(p, protocol=proto) if proto else self.neo_adapter.read_recording(p)
            self._cached_reference_recordings[ref_file] = rec
            return rec
        except Exception as exc:
            log.warning("Could not load reference recording '%s': %s", ref_file, exc)
            return None

    def _resolve_reference_trials_for_pipeline(self, ref_cfg: Dict[str, Any]) -> List[np.ndarray]:
        """Extract trial arrays from the paired reference recording matching the active channel."""
        ref_file = str(ref_cfg.get("reference_file", "") or "")
        ref_rec = self._load_reference_recording(ref_file)
        if ref_rec is None or not getattr(ref_rec, "channels", None):
            return []
        target_id = self.signal_channel_combobox.currentData() if self.signal_channel_combobox else None
        target_ch = (
            self._selected_item_recording.channels.get(target_id)
            if (self._selected_item_recording and target_id is not None)
            else None
        )
        ref_ch = ref_rec.channels.get(target_id) if target_id in ref_rec.channels else None
        if ref_ch is None and target_ch is not None:
            t_unit = str(getattr(target_ch, "units", "")).strip().lower()
            for cand in ref_rec.channels.values():
                if str(getattr(cand, "units", "")).strip().lower() == t_unit:
                    ref_ch = cand
                    break
        if ref_ch is None:
            ref_ch = next(iter(ref_rec.channels.values()))
        n_tr = getattr(ref_ch, "num_trials", 0) or len(getattr(ref_ch, "data_trials", []))
        trials = [ref_ch.get_data(i) for i in range(n_tr)]
        valid = [np.asarray(t, dtype=np.float64) for t in trials if t is not None]
        if valid and self._selected_item_recording is not None:
            from synaptipy.shared.data_cache import get_object_cache_uid

            prov_key = (
                get_object_cache_uid(self._selected_item_recording),
                str(target_id),
                ref_file,
                str(ref_cfg.get("method", "sweep_by_sweep")),
            )
            if prov_key not in self._logged_ref_provenance_keys and hasattr(
                self._selected_item_recording, "add_preprocessing_step"
            ):
                self._logged_ref_provenance_keys.add(prov_key)
                self._selected_item_recording.add_preprocessing_step(
                    "reference_subtraction",
                    {
                        "reference_file": Path(ref_file.split("::", 1)[0]).name,
                        "mode": ref_cfg.get("method", "sweep_by_sweep"),
                    },
                )
        return valid

    def _rebuild_pipeline_from_settings(self):
        """Rebuild pipeline from current slot-based settings."""
        self.pipeline.clear()
        if self._active_preprocessing_settings:
            if "reference" in self._active_preprocessing_settings:
                ref_step = copy.deepcopy(self._active_preprocessing_settings["reference"])
                ref_trials = self._resolve_reference_trials_for_pipeline(ref_step)
                if ref_trials:
                    ref_step["_reference_trials"] = ref_trials
                self.pipeline.add_step(ref_step)
            # Baseline next
            if "baseline" in self._active_preprocessing_settings:
                self.pipeline.add_step(self._active_preprocessing_settings["baseline"])
            # Then all filters in sorted order for consistency
            if "filters" in self._active_preprocessing_settings:
                for method in sorted(self._active_preprocessing_settings["filters"].keys()):
                    self.pipeline.add_step(self._active_preprocessing_settings["filters"][method])

    def _on_preprocessing_error(self, error):
        """Preprocessing failed."""
        self._is_preprocessing = False
        if self.preprocessing_widget:
            self.preprocessing_widget.set_processing_state(False)

        log.error(f"Preprocessing error: {error}")
        QtWidgets.QMessageBox.critical(self, "Processing Error", f"An error occurred:\n{error}")

    def _apply_preprocessing_to_cached_data(self):  # noqa: C901
        """Apply current pipeline to cached raw data and re-plot efficiently."""
        if not self._current_plot_data or "raw_data" not in self._current_plot_data:
            # Fallback to full re-plot if no cached data
            log.debug("No cached data, falling back to full re-plot")
            self._plot_selected_data()
            return

        raw_data = self._current_plot_data["raw_data"]
        raw_time = self._current_plot_data["raw_time"]
        fs = self._current_plot_data.get("sampling_rate", 1.0)
        chan_id = self._current_plot_data.get("channel_id")
        data_src_val = self._current_plot_data.get("data_source", "")

        if data_src_val in ("average", "waveform_average") and self._selected_item_recording and chan_id:
            if self._active_preprocessing_settings and self.pipeline:
                self._rebuild_pipeline_from_settings()
            self._plot_selected_data()
            log.debug("Preprocessing applied per-sweep before averaging via AnalysisPlotManager")
            return

        processed_data = raw_data.copy()
        if self._active_preprocessing_settings and self.pipeline:
            self._rebuild_pipeline_from_settings()
            t_idx = int(data_src_val) if str(data_src_val).isdigit() else 0
            result = self.pipeline.process(raw_data, fs, raw_time, trial_index=t_idx)
            if result is not None:
                processed_data = result

        # Update cache with processed data
        self._current_plot_data["data"] = processed_data

        # Clear and re-plot
        self.plot_widget.clear()
        data_source = self._current_plot_data.get("data_source", "")
        trial_pen = get_single_trial_pen(force_opaque=False)
        solo_trial_pen = get_single_trial_pen(force_opaque=True)
        avg_pen = get_average_pen()

        # For average, plot individual trials first (background)
        if data_source in ("average", "waveform_average") and self._selected_item_recording and chan_id:
            channel = self._selected_item_recording.channels.get(chan_id)
            if channel:
                # Get indices to plot
                indices_to_plot = []
                if hasattr(self, "_filtered_indices") and self._filtered_indices:
                    indices_to_plot = sorted(list(self._filtered_indices))
                else:
                    num_trials = getattr(channel, "num_trials", 0)
                    indices_to_plot = list(range(num_trials))

                # Plot each trial with cached preprocessing and NaN batching for large sweep counts
                bg_sweeps = self._collect_channel_trial_sweeps(channel, chan_id, indices_to_plot, fs)
                self._render_trial_sweep_items(bg_sweeps, trial_pen, tag_unindexed=False)

            # Plot average on top
            avg_curve = self.plot_widget.plot(raw_time, processed_data, pen=avg_pen, name="Average")
            _configure_fast_curve(avg_curve, is_batched=False)
        else:
            # Single trial - always plot at 100% opacity so lone trace is clearly visible
            solo_curve = self.plot_widget.plot(raw_time, processed_data, pen=solo_trial_pen)
            solo_curve._synaptipy_solo_trial = True
            _configure_fast_curve(solo_curve, is_batched=False)

        # Restore labels
        self.plot_widget.setLabel("bottom", "Time", units="s")
        self.plot_widget.setLabel(
            "left", self._current_plot_data.get("channel_name", ""), units=self._current_plot_data.get("units", "")
        )

        # Auto-range to fit new data
        self.auto_range_plot()

        self._on_data_plotted()
        log.debug("Preprocessing applied to cached data")

    def _pipeline_process_adapter(
        self,
        data_in: np.ndarray,
        fs: float,
        params: Dict[str, Any],
        time_vector: Optional[np.ndarray] = None,
        trial_index: Optional[int] = None,
    ) -> np.ndarray:
        """
        Adapter to make SignalProcessingPipeline compatible with AnalysisPlotManager's callback signature.
        Forwards ``trial_index`` and physical channel units so per-sweep reference subtraction and unit steps match.
        """
        t_idx = int(trial_index) if trial_index is not None else 0
        units = None
        if self._selected_item_recording and self.signal_channel_combobox:
            cid = self.signal_channel_combobox.currentData()
            ch = self._selected_item_recording.channels.get(cid)
            units = getattr(ch, "units", None) if ch is not None else None
        try:
            return self.pipeline.process(data_in, fs, time_vector, trial_index=t_idx, units=units)
        except TypeError:
            return self.pipeline.process(data_in, fs, time_vector, trial_index=t_idx)

    # --- END ADDED ---
    # --- END ADDED ---

    def create_double_input(
        self,
        default_value: str,
        min_val: float = -float("inf"),
        max_val: float = float("inf"),
        decimals: int = 2,
        tooltip: str = "",
    ) -> QtWidgets.QLineEdit:
        """Helper to create a QLineEdit with QDoubleValidator."""
        line_edit = QtWidgets.QLineEdit(default_value)
        validator = QtGui.QDoubleValidator(min_val, max_val, decimals)
        validator.setNotation(QtGui.QDoubleValidator.Notation.StandardNotation)
        line_edit.setValidator(validator)
        if tooltip:
            line_edit.setToolTip(tooltip)
        return line_edit

    def _update_plot_pens_only(self):  # noqa: C901
        """Efficiently update pen, brush, marker, and grid styles of existing plot items."""
        if not self.plot_widget:
            return

        try:
            from synaptipy.shared.plot_customization import (
                get_auc_brush,
                get_average_pen,
                get_baseline_overlay_pen,
                get_blanked_spike_brush,
                get_blanked_spike_pen,
                get_blanked_spike_region_brush,
                get_event_fit_overlay_pen,
                get_grid_pen,
                get_hv_line_pen,
                get_overlay_fit_pen,
                get_scatter_pen_and_brush,
                get_scatter_size,
                get_scatter_symbol,
                get_selection_window_brush,
                get_selection_window_pen,
                get_single_trial_pen,
                get_trace_overlay_pen,
                is_grid_enabled,
            )

            single_trial_pen = get_single_trial_pen(force_opaque=False)
            solo_trial_pen = get_single_trial_pen(force_opaque=True)
            average_pen = get_average_pen()
            grid_pen = get_grid_pen()
            hv_pen = get_hv_line_pen()
            overlay_pen = get_trace_overlay_pen()
            fit_pen = get_overlay_fit_pen()
            event_fit_pen = get_event_fit_overlay_pen()
            baseline_pen = get_baseline_overlay_pen()
            blanked_brush = get_blanked_spike_brush()
            blanked_reg_brush = get_blanked_spike_region_brush()
            blanked_pen = get_blanked_spike_pen()
            scatter_pen, scatter_brush = get_scatter_pen_and_brush()
            scatter_size = get_scatter_size()
            scatter_sym = get_scatter_symbol()
            win_brush = get_selection_window_brush()
            win_pen = get_selection_window_pen()
            auc_brush = get_auc_brush()
            cur_ds = (self._current_plot_data or {}).get("data_source", "")
            is_solo_ds = cur_ds not in ("average", "waveform_average", "cross_file_average")

            items = self.plot_widget.items if hasattr(self.plot_widget, "items") else []
            for item in items:
                role = getattr(item, "_synaptipy_role", None)
                if role in ("cursor_connector", "annotation_leader", "skip_pen_update"):
                    continue
                if role == "trace_overlay":
                    item.setPen(overlay_pen)
                elif role == "baseline_overlay":
                    item.setPen(baseline_pen)
                elif role == "blanked_spike_fill" and isinstance(item, pg.FillBetweenItem):
                    item.setBrush(blanked_brush)
                elif role == "blanked_spike_outline":
                    item.setPen(blanked_pen)
                elif role == "blanked_spike_region" and isinstance(item, pg.LinearRegionItem):
                    item.setBrush(blanked_reg_brush)
                    for ln in getattr(item, "lines", []):
                        ln.setPen(blanked_pen)
                elif role == "overlay_fit":
                    item.setPen(fit_pen)
                elif role == "event_fit_overlay":
                    item.setPen(event_fit_pen)
                elif role == "hv_line":
                    item.setPen(hv_pen)
                elif role == "selection_window" and isinstance(item, pg.LinearRegionItem):
                    item.setBrush(win_brush)
                    for ln in getattr(item, "lines", []):
                        ln.setPen(win_pen)
                elif role == "auc_fill" and isinstance(item, pg.FillBetweenItem):
                    item.setBrush(auc_brush)
                elif role == "scatter_markers" and isinstance(item, pg.ScatterPlotItem):
                    item.setPen(scatter_pen)
                    item.setBrush(scatter_brush)
                    item.setSize(scatter_size)
                    if not getattr(item, "_synaptipy_fixed_symbol", False):
                        item.setSymbol(scatter_sym)
                elif role == "bracket":
                    continue
                elif isinstance(item, pg.PlotDataItem):
                    raw_name = item.opts.get("name") if hasattr(item, "opts") and isinstance(item.opts, dict) else None
                    item_name = str(raw_name or "").lower()
                    if "average" in item_name or "avg" in item_name:
                        item.setPen(average_pen)
                    elif getattr(item, "_synaptipy_solo_trial", False) or (
                        is_solo_ds and getattr(item, "curve_type", None) != "trial_trace"
                    ):
                        item.setPen(solo_trial_pen)
                    else:
                        item.setPen(single_trial_pen)

            # Update grid visibility and opacity
            try:
                if is_grid_enabled() and grid_pen is not None:
                    alpha = (grid_pen.color().alpha() / 255.0) if hasattr(grid_pen, "color") else 0.3
                    self.plot_widget.showGrid(x=True, y=True, alpha=alpha)
                else:
                    self.plot_widget.showGrid(x=False, y=False)
            except Exception as e:
                log.warning(f"Could not update grid: {e}")

            log.debug(f"[ANALYSIS-BASE] Pen update complete for {self.__class__.__name__}")

        except ImportError:
            log.warning(f"Could not import plot customization - skipping pen update for {self.__class__.__name__}")
        except Exception as e:
            log.error(f"Error updating plot pens for {self.__class__.__name__}: {e}")

    # --- ADDED: Method to setup plot area ---
    def _setup_plot_area(self, layout: QtWidgets.QLayout, stretch_factor: int = 1):
        """Adds a SynaptipyPlotCanvas to the provided layout.

        Scrollbar creation, state management, and ViewBox synchronisation are
        delegated to :meth:`SynaptipyPlotCanvas.setup_scrollbars`.
        """
        log.debug(f"[ANALYSIS-BASE] Setting up plot area for {self.__class__.__name__}")

        # Create canvas
        self.plot_canvas = SynaptipyPlotCanvas(parent=self)

        # Add the main analysis plot item
        self.plot_widget = self.plot_canvas.add_plot("main_analysis_plot", row=0, col=0)
        self.plot_widget.showGrid(x=True, y=True, alpha=0.3)
        self.plot_widget.setLabel("left", "Amplitude")
        self.plot_widget.setLabel("bottom", "Time", units="s")
        vb = self.plot_widget.getViewBox()
        if vb is not None and hasattr(vb, "sigXRangeChanged"):
            vb.sigXRangeChanged.connect(self._on_base_x_range_changed)

        # Analysis region (LinearRegionItem for windowed analysis)
        from synaptipy.shared.plot_customization import get_selection_window_brush, get_selection_window_pen

        self.analysis_region = pg.LinearRegionItem(
            values=[0, 0],
            orientation=pg.LinearRegionItem.Vertical,
            brush=get_selection_window_brush(),
            pen=get_selection_window_pen(),
            movable=True,
        )
        self.analysis_region._synaptipy_role = "selection_window"
        self.analysis_region.setVisible(False)
        self.analysis_region.setZValue(-10)  # Behind data traces
        self.plot_widget.addItem(self.analysis_region)
        self.analysis_region.sigRegionChanged.connect(self._on_region_changed)

        # Delegate scrollbar layout + ViewBox wiring to the canvas (Phase 3)
        self.plot_canvas.setup_scrollbars(layout, plot_id="main_analysis_plot")

        log.debug(f"[ANALYSIS-BASE] Added plot widget to layout for {self.__class__.__name__}")

        # Add Plot Navigation Controls (Prev/Next Trial)
        self._setup_plot_navigation_controls(layout)

        # Add Toolbar below the plot
        self._setup_toolbar(layout)

        # Add Interactive Cursor controls group box
        self._setup_cursor_group(layout)

        # Initialize zoom synchronization manager
        self._setup_zoom_sync()

        log.debug(f"[ANALYSIS-BASE] Plot area setup complete for {self.__class__.__name__}")

    # --- ADDED: Method to setup save button ---
    def _setup_save_button(self, layout: QtWidgets.QLayout, alignment=QtCore.Qt.AlignmentFlag.AlignCenter):
        """Adds a standard 'Save Result' button and a 'Saved Results' list to the layout."""
        self.save_button = QtWidgets.QPushButton(f"Save {self.get_display_name()} Result")
        from synaptipy.shared.theme_manager import get_themed_icon

        self.save_button.setIcon(get_themed_icon("document-save", QtWidgets.QStyle.StandardPixmap.SP_DialogSaveButton))
        self.save_button.setToolTip(
            f"Save the currently calculated {self.get_display_name()} result to the main results list."
        )

        # Use our styling module for consistent appearance
        style_button(self.save_button, "primary")

        self.save_button.setEnabled(False)  # Disabled until a valid result is calculated
        self.save_button.clicked.connect(self._on_save_button_clicked_base)
        # Add button to layout
        if alignment:
            layout.addWidget(self.save_button, 0, alignment)
        else:
            layout.addWidget(self.save_button)

        # Saved results tracking list
        saved_group = QtWidgets.QGroupBox("Saved Results")
        saved_group.setToolTip("Results saved during this session. Each entry shows analysis type, file, and time.")
        saved_inner = QtWidgets.QVBoxLayout(saved_group)
        saved_inner.setContentsMargins(4, 4, 4, 4)

        self._saved_results_list = QtWidgets.QListWidget()
        self._saved_results_list.setMaximumHeight(120)
        self._saved_results_list.setToolTip(
            "Saved results for this analysis tab.\n" "Double-click an entry to copy the save path to the clipboard."
        )
        self._saved_results_list.itemDoubleClicked.connect(self._on_saved_result_double_clicked)
        saved_inner.addWidget(self._saved_results_list)

        layout.addWidget(saved_group)
        log.debug(f"{self.__class__.__name__}: Save button and saved-results list set up.")

    def _on_saved_result_double_clicked(self, item: QtWidgets.QListWidgetItem):
        """Copy the item text to the clipboard when double-clicked."""
        try:
            QtWidgets.QApplication.clipboard().setText(item.text())
        except Exception:
            pass

    # --- END ADDED ---

    # --- ADDED: Helper method to enable/disable save button ---
    def _set_save_button_enabled(self, enabled: bool):
        """Helper method to enable or disable the save button."""
        if hasattr(self, "save_button") and self.save_button:
            was_enabled = self.save_button.isEnabled()
            self.save_button.setEnabled(enabled)
            log.debug(f"{self.__class__.__name__}: Save button set to enabled={enabled} (was={was_enabled})")
        else:
            log.warning(
                f"{self.__class__.__name__}: Cannot set save button enabled={enabled} - save_button not found or None"
            )

    # --- END ADDED ---

    # --- END ADDED ---

    def _setup_reset_view_button(self, layout: QtWidgets.QLayout):
        """Setup reset view button for the plot area."""
        # Create horizontal layout for reset button
        button_layout = QtWidgets.QHBoxLayout()
        button_layout.addStretch()  # Push button to center

        # Create reset view button with consistent styling
        self.reset_view_button = QtWidgets.QPushButton("Reset View")
        self.reset_view_button.setToolTip("Reset plot zoom and pan to fit all data")

        # Apply consistent button styling
        style_button(self.reset_view_button)

        # Connect to auto-range functionality
        self.reset_view_button.clicked.connect(self._on_reset_view_clicked)

        button_layout.addWidget(self.reset_view_button)

        # Create save plot button
        self.save_plot_button = QtWidgets.QPushButton("Save Plot")
        self.save_plot_button.setToolTip("Save plot as PNG or PDF")

        # Apply consistent button styling
        style_button(self.save_plot_button)

        # Connect to save functionality
        self.save_plot_button.clicked.connect(self._on_save_plot_clicked)

        button_layout.addWidget(self.save_plot_button)
        button_layout.addStretch()  # Push button to center

        # Add button layout to main layout
        layout.addLayout(button_layout)

        log.debug(f"Reset view button setup for {self.__class__.__name__}")

    def _on_reset_view_clicked(self):
        """Handle reset view button click."""
        log.debug(f"[ANALYSIS-BASE] Reset view clicked for {self.__class__.__name__}")
        self.auto_range_plot()
        log.debug(f"[ANALYSIS-BASE] Reset view triggered for {self.__class__.__name__}")

    def _on_save_plot_clicked(self):
        """Handle save plot button click (delegates to ExportManager)."""
        log.debug(f"[ANALYSIS-BASE] Save plot clicked for {self.__class__.__name__}")
        if not self.plot_widget:
            log.warning("[ANALYSIS-BASE] No plot widget available for saving")
            return
        self.export_manager.save_plot(
            self.plot_widget,
            self.__class__.__name__,
            self._selected_item_recording,
            self,
        )

    def _setup_zoom_sync(self):
        """Initialize the zoom synchronization manager for reset functionality only."""
        if not self.plot_widget:
            return

        self.zoom_sync = PlotZoomSyncManager(self)
        self.zoom_sync.setup_plot_widget(self.plot_widget)

        # Set callback for range changes
        self.zoom_sync.on_range_changed = self._on_plot_range_changed

        # Apply system theme colors to the selection rectangle
        try:
            from synaptipy.shared.zoom_theme import apply_theme_with_custom_selection

            # Apply custom selection rectangle with theme
            apply_theme_with_custom_selection(self.plot_widget.getViewBox())
        except Exception as e:
            log.debug(f"Failed to apply theme to plot widget: {e}")

        log.debug(f"Zoom sync manager initialized for {self.__class__.__name__} (reset functionality only)")

    def set_data_ranges(self, x_range: Tuple[float, float], y_range: Tuple[float, float]):
        """Set the base data ranges for zoom/scroll calculations.

        Delegates to :meth:`SynaptipyPlotCanvas.set_data_ranges` (Phase 3)
        so the canvas scrollbar sync uses up-to-date extents.  Also notifies
        the zoom sync manager for reset-view accuracy.
        """
        if self.plot_canvas is not None:
            self.plot_canvas.set_data_ranges(x_range, y_range)
        if self.zoom_sync:
            self.zoom_sync.set_base_ranges(x_range, y_range)
        log.debug(f"Data ranges set: X={x_range}, Y={y_range}")

    def auto_range_plot(self):
        """Auto-range the plot to fit all data."""
        log.debug(f"[ANALYSIS-BASE] Auto-ranging plot for {self.__class__.__name__}")
        vb = self.plot_widget.getViewBox() if self.plot_widget else None
        if vb is not None:
            # Clear any hard view-limits, enable auto-range mode, then also
            # call autoRange() immediately so the extent is applied synchronously
            # (required in offscreen/headless test environments where paint events
            # are not dispatched, causing enableAutoRange-only updates to be deferred
            # indefinitely).
            log.debug("[ANALYSIS-BASE] Using enableAutoRange + immediate autoRange for full-data reset")
            vb.setLimits(xMin=None, xMax=None, yMin=None, yMax=None)
            vb.enableAutoRange(axis=pg.ViewBox.XYAxes, enable=True)
            vb.autoRange()
        elif self.zoom_sync:
            log.debug("[ANALYSIS-BASE] Using zoom sync auto-range")
            self.zoom_sync.auto_range()
        elif self.plot_widget:
            log.debug("[ANALYSIS-BASE] Using direct plot widget auto-range")
            self.plot_widget.autoRange()
        else:
            log.warning("[ANALYSIS-BASE] No plot widget available for auto-range")

    def _setup_windows_signal_protection(self, viewbox):
        """Setup signal protection for Windows to prevent rapid range changes."""
        try:
            # Simple debouncing by limiting rapid range changes
            def debounced_range_handler(signal_name):
                def handler(vb, range_data):
                    # Simple debouncing - prevent excessive calls
                    attr_name = f"_last_{signal_name}_change"
                    if not hasattr(self, attr_name):
                        setattr(self, attr_name, 0)
                    import time

                    now = time.time()
                    last_change = getattr(self, attr_name)
                    if now - last_change < 0.1:  # 100ms debounce for Windows
                        return
                    setattr(self, attr_name, now)
                    log.debug(f"[ANALYSIS-BASE] {signal_name} range change allowed for {self.__class__.__name__}")

                return handler

            # Connect simple debouncing handlers to prevent rapid range changes
            viewbox.sigXRangeChanged.connect(debounced_range_handler("x"))
            viewbox.sigYRangeChanged.connect(debounced_range_handler("y"))

            log.debug(f"[ANALYSIS-BASE] Windows signal protection setup complete for {self.__class__.__name__}")
        except Exception as e:
            log.warning(f"[ANALYSIS-BASE] Failed to setup Windows signal protection: {e}")

    def _on_plot_range_changed(self, axis: str, new_range: Tuple[float, float]):
        """Called when plot range changes from any source (zoom, scroll, manual)."""
        # Subclasses can override this to handle range changes
        # For example, to update analysis regions or recalculate results
        pass

    # Add stub method for mouse click handling
    def _handle_mouse_click(self, ev):
        """Default handler for mouse clicks on the plot."""
        # By default, just pass the event to the original handler
        if hasattr(self, "plot_widget") and self.plot_widget and self.plot_widget.getViewBox():
            # Auto-range on double-click
            if ev.double():
                self.plot_widget.getViewBox().autoRange()
                # Prevent further processing
                ev.accept()
            else:
                # Ensure original mouse behavior is preserved
                pg.ViewBox.mouseClickEvent(self.plot_widget.getViewBox(), ev)

    # --- Method called by AnalyserTab when the analysis set changes ---
    def update_state(self, analysis_items: List[Dict[str, Any]]):
        """
        Update the state based on the list of analysis items provided by AnalyserTab.
        Now simplified - only updates internal data without managing combo box.
        """
        log.debug(f"{self.__class__.__name__}: Updating state with {len(analysis_items)} items.")
        self._item_load_seq += 1
        self._set_wait_cursor(False)
        self.setEnabled(True)
        self._analysis_items = analysis_items
        self._cached_reference_recordings.clear()
        self._refresh_reference_widget_options()
        # Clear currently loaded data when the list changes
        self._selected_item_recording = None
        self._selected_item_index = -1
        # Clear preprocessing cache (preserve _tab_local_preprocessing_settings if set)
        self._preprocessed_data = None
        self._active_preprocessing_settings = copy.deepcopy(self._tab_local_preprocessing_settings)
        self._current_plot_data = None  # Clear plot context
        self._last_analysis_result = None
        self._set_save_button_enabled(False)
        self._update_accumulation_ui_state()
        self._rebuild_pipeline_from_settings()

        # Clear plot and persistent cursors when items change
        if self.cursor_manager:
            self.cursor_manager.clear()
        if self.plot_widget:
            self.plot_widget.clear()

        # If the user was viewing the Cross-File Average preview, auto-refresh it
        # so the preview stays in sync with the updated analysis set without requiring
        # any manual interaction.
        if (
            self.data_source_combobox
            and self.data_source_combobox.currentData() == "cross_file_average"
            and self.signal_channel_combobox
            and self.signal_channel_combobox.isEnabled()
        ):
            self._plot_cross_file_average_preview()
            return

        log.debug(f"{self.__class__.__name__}: State updated, ready for item selection from parent.")

    def _dispatch_item_load(self, selected_item: Dict[str, Any], req_seq: int) -> None:
        """Submit the recording load for *selected_item* with sequence token *req_seq*."""
        item_path = selected_item.get("path")
        item_type = selected_item.get("target_type")
        recording_ref = selected_item.get("recording_ref")
        if _has_usable_in_memory_recording(recording_ref, item_type):
            log.debug(
                "%s: Using in-memory recording_ref for %s item.",
                self.__class__.__name__,
                item_type,
            )
            try:
                self._data_loader.load_recording_direct(recording_ref, token=req_seq)
            except TypeError:
                self._data_loader.load_recording_direct(recording_ref)
        else:
            log.debug(f"{self.__class__.__name__}: Starting async load for {item_path} (seq={req_seq})")
            try:
                self._data_loader.load_recording(item_path, token=req_seq)
            except TypeError:
                self._data_loader.load_recording(item_path)

    # --- Internal Slot for Item Selection Change ---
    @QtCore.Slot(int)
    def _on_analysis_item_selected(self, index: int):
        """Handles the selection change in the analysis item combo box."""
        self._item_load_seq += 1
        req_seq = self._item_load_seq
        self._selected_item_index = index
        self._selected_item_recording = None  # Clear previous loaded recording
        self._preprocessed_data = None  # Clear preprocessing cache on new item
        self._active_preprocessing_settings = copy.deepcopy(self._tab_local_preprocessing_settings)
        self._current_plot_data = None  # Reset plot data context immediately
        self._last_analysis_result = None
        self._set_save_button_enabled(False)
        self._update_accumulation_ui_state()
        if self.cursor_manager:
            self.cursor_manager.clear()
        self._rebuild_pipeline_from_settings()

        if index < 0 or index >= len(self._analysis_items):
            self._set_wait_cursor(False)
            self.setEnabled(True)
            log.debug(f"{self.__class__.__name__}: No valid analysis item selected (index {index}).")
            # Still need to update UI to reflect empty state
            try:
                self._update_ui_for_selected_item()
            except Exception as e:
                log.error(f"Error calling _update_ui_for_selected_item on empty selection: {e}", exc_info=True)
            return

        selected_item = self._analysis_items[index]
        item_path = selected_item.get("path")
        item_type = selected_item.get("target_type")

        log.debug(f"{self.__class__.__name__}: Selected analysis item {index}: Type={item_type}, Path={item_path}")

        # Show Loading State with balanced wait cursor
        self._set_wait_cursor(True)
        self.setEnabled(False)  # Disable interaction while loading

        # Clear plot immediately
        if self.plot_widget:
            self.plot_widget.clear()

        self._dispatch_item_load(selected_item, req_seq)

    def _on_item_load_success(self, recording: Optional[Recording], seq: Optional[int] = None):
        """Callback when async loading completes successfully."""
        eff_seq = seq if seq is not None else getattr(self._data_loader, "_current_emit_token", None)
        if eff_seq is not None and eff_seq != self._item_load_seq:
            log.debug(
                "%s: Ignoring stale load completion (seq=%s, current=%s)",
                self.__class__.__name__,
                eff_seq,
                self._item_load_seq,
            )
            return

        self._selected_item_recording = recording
        self._current_plot_data = None  # Force reset of view state for new recording
        self._refresh_reference_widget_options()

        # Re-enable widget immediately so UI updates (which check isEnabled) can succeed
        self.setEnabled(True)
        self._set_wait_cursor(False)

        if recording:
            log.debug(f"{self.__class__.__name__}: Async load success. Channels: {len(recording.channels)}")
        else:
            log.warning(f"{self.__class__.__name__}: Async load returned None/Empty.")

        # --- Check for global preprocessing from parent AnalyserTab ---
        self._apply_global_preprocessing_from_parent()

        # Trigger UI update
        try:
            # PHASE 1: Populate channel and data source comboboxes if they exist
            if self.signal_channel_combobox and self.data_source_combobox:
                self._populate_channel_and_source_comboboxes()
                # HIGH-12: Auto-select trial if specified in analysis item
                self._auto_select_trial_from_item()

            self._update_ui_for_selected_item()
        except Exception as e:
            log.error(f"Error updating UI after load: {e}", exc_info=True)

    def _apply_global_preprocessing_from_parent(self):
        """Check parent AnalyserTab for global preprocessing and apply if active.

        Preserves tab-local ("This Tab Only") preprocessing when global preprocessing
        is None, and falls back to SessionManager only before popup confirmation.
        """
        global_settings = None

        # First try parent AnalyserTab's global preprocessing
        parent = self.parent()
        parent_analyser = None
        while parent is not None:
            if hasattr(parent, "get_global_preprocessing"):
                parent_analyser = parent
                global_settings = parent.get_global_preprocessing()
                break
            parent = parent.parent()

        if global_settings:
            log.debug(f"{self.__class__.__name__}: Applying global preprocessing from parent")
            self._tab_local_preprocessing_settings = None
            self._active_preprocessing_settings = _normalize_preprocessing_slots(global_settings)
            self._rebuild_pipeline_from_settings()
            return

        # Preserve "This Tab Only" preprocessing when parent global preprocessing is None
        if self._tab_local_preprocessing_settings:
            log.debug(f"{self.__class__.__name__}: Applying tab-local preprocessing")
            self._active_preprocessing_settings = copy.deepcopy(self._tab_local_preprocessing_settings)
            self._rebuild_pipeline_from_settings()
            return

        # Fallback: check SessionManager directly ONLY if parent hasn't already resolved
        # a user confirmation (e.g. "This Tab Only" intentionally leaves global_settings=None)
        if not getattr(parent_analyser, "_global_preprocessing_confirmed", False):
            try:
                from synaptipy.application.session_manager import SessionManager

                session_settings = SessionManager().preprocessing_settings
                if session_settings:
                    log.debug(f"{self.__class__.__name__}: Using preprocessing from SessionManager")
                    self._active_preprocessing_settings = _normalize_preprocessing_slots(session_settings)
                    self._rebuild_pipeline_from_settings()
            except Exception as e:
                log.debug(f"Could not check SessionManager for preprocessing: {e}")

    def _on_item_load_error(self, err_tuple, seq: Optional[int] = None):
        """Callback when async loading fails."""
        eff_seq = seq if seq is not None else getattr(self._data_loader, "_current_emit_token", None)
        if eff_seq is not None and eff_seq != self._item_load_seq:
            log.debug(
                f"{self.__class__.__name__}: Ignoring stale load error (seq={eff_seq}, current={self._item_load_seq})"
            )
            return

        exctype, value, tb_str = err_tuple
        log.error(f"{self.__class__.__name__}: Async load failed: {value}")
        log.debug(f"Traceback: {tb_str}")

        # Re-enable widget
        self.setEnabled(True)
        self._set_wait_cursor(False)

        QtWidgets.QMessageBox.critical(self, "Load Error", f"Failed to load data:\n{value}")
        self._selected_item_recording = None

        # Update UI to reflect potential empty state or error state
        try:
            self._update_ui_for_selected_item()
        except Exception as e:
            log.debug(f"Could not update UI after item load error: {e}")

    def _on_item_load_finished(self, seq: Optional[int] = None):
        """Cleanup after loading (success or error)."""
        eff_seq = seq if seq is not None else getattr(self._data_loader, "_current_emit_token", None)
        if eff_seq is not None and eff_seq != self._item_load_seq:
            return
        if not self.isEnabled():
            self.setEnabled(True)
        self._set_wait_cursor(False)
        log.debug(f"{self.__class__.__name__}: Async load finished.")

    # --- ADDED: Base slot for save button click ---
    @QtCore.Slot()
    def _on_save_button_clicked_base(self):
        """Handles the save button click, gets specific data, and requests save."""
        log.debug(f"{self.get_display_name()}: Save button clicked (base slot).")
        try:
            specific_data = self._get_specific_result_data()
            if specific_data is not None:
                if self._request_save_result(specific_data):
                    # Provide visual feedback in the status label
                    if hasattr(self, "status_label") and self.status_label:
                        self.status_label.setText("Status: Results saved successfully")
                    # Append entry to the saved results list widget
                    self._append_to_saved_results_list(specific_data)
            else:
                log.warning("Save requested, but _get_specific_result_data returned None.")
                QtWidgets.QMessageBox.warning(self, "Save Error", "No valid result available to save.")
                self._set_save_button_enabled(False)
        except NotImplementedError:
            log.error(
                f"Subclass {self.__class__.__name__} must implement _get_specific_result_data() to enable saving."
            )
            QtWidgets.QMessageBox.critical(self, "Save Error", "Save functionality not implemented for this tab.")
        except Exception as e:
            log.error(f"Error getting specific result data in {self.__class__.__name__}: {e}", exc_info=True)
            QtWidgets.QMessageBox.critical(self, "Save Error", f"Error preparing result for saving:\n{e}")

    def _append_to_saved_results_list(self, result_data: Dict[str, Any]):
        """Append a summary entry to the visible Saved Results list widget."""
        if not hasattr(self, "_saved_results_list") or self._saved_results_list is None:
            return
        from datetime import datetime

        ts = datetime.now().strftime("%H:%M:%S")
        fname = ""
        if self._selected_item_recording and self._selected_item_recording.source_file:
            fname = self._selected_item_recording.source_file.name
        display_label = getattr(self, "_active_method_label", None) or self.get_display_name()
        label = f"[{ts}] {display_label}"
        if fname:
            label += f"  |  {fname}"
        # Extract primary numeric metric from nested Schema v1 'metrics' or flat dict
        metrics_src = result_data.get("metrics", result_data) if isinstance(result_data, dict) else {}
        if isinstance(metrics_src, dict):
            skip_keys = {"schema_version", "data_source", "trial_index", "pair_id", "is_manual_cursor"}
            for k, v in metrics_src.items():
                if str(k).startswith("_") or k in skip_keys or isinstance(v, bool):
                    continue
                if isinstance(v, (int, float, np.number)) and np.isfinite(float(v)):
                    label += f"  =  {round(float(v), 4)}"
                    break
        item = QtWidgets.QListWidgetItem(label)
        item.setToolTip(str(result_data))
        self._saved_results_list.addItem(item)
        self._saved_results_list.scrollToBottom()

    # --- END ADDED ---

    # --- Abstract Methods / Methods Subclasses MUST Implement ---
    @abstractmethod
    def get_registry_name(self) -> str:
        """
        Return the unique name used to register the analysis function in AnalysisRegistry.
        Must be implemented by subclasses if they correspond to a specific analysis.
        """
        return "unknown_analysis"

    def get_covered_analysis_names(self) -> List[str]:
        """
        Return a list of all registry names covered by this tab.
        Used by AnalyserTab to prevent loading duplicate generic tabs.
        """
        return [self.get_registry_name()]

    @abstractmethod
    def get_display_name(self) -> str:
        """Return the display name for this analysis tab."""
        raise NotImplementedError(f"Subclass {self.__class__.__name__} must implement get_display_name()")

    @abstractmethod
    def _setup_ui(self):
        """
        Set up the UI for this analysis tab.
        Subclass implementation SHOULD call self._setup_plot_area(layout) somewhere appropriate.
        Subclass implementation CAN call self._setup_save_button(layout) to add the save button.
        NOTE: Item selector is now centralized in parent AnalyserTab, no need to add it here.
        """
        raise NotImplementedError(f"Subclass {self.__class__.__name__} must implement _setup_ui()")

    @abstractmethod
    def _update_ui_for_selected_item(self):
        """
        Subclasses MUST implement this method.
        Called AFTER an item is selected in the `analysis_item_combo` and
        `self._selected_item_recording` has been potentially loaded.
        Subclass should update its specific UI elements (e.g., channel/trial
        selectors, input fields) based on the data in `self._selected_item_recording`
        or the details in `self._analysis_items[self._selected_item_index]`.
        Should also handle the case where `self._selected_item_recording` is None (load failed).
        Typically, this method should also trigger plotting the relevant data.
        """
        raise NotImplementedError(f"Subclass {self.__class__.__name__} must implement _update_ui_for_selected_item()")

    def _get_specific_result_data(self) -> Optional[Dict[str, Any]]:
        """
        Subclasses MUST implement this method if they use the save button.
        It should gather the specific results (value, units, parameters, etc.)
        from the tab's UI elements and return them as a dictionary.
        Return None if no valid result is currently available.
        The dictionary should NOT include common metadata like filename, analysis_type,
        timestamp, etc., as those are added by _request_save_result.
        It MUST include the 'data_source' key if applicable (value is 'average' or trial index).
        """
        # Default implementation returns None, indicating save is not supported or no result
        # or raise NotImplementedError explicitly if button setup *requires* implementation
        log.warning(f"{self.__class__.__name__}._get_specific_result_data() is not implemented.")
        return None

    # --- PHASE 2: Analysis Result Handling ---

    @QtCore.Slot(object)
    def _on_analysis_result(self, results):  # noqa: C901
        """Handle successful analysis results from worker."""
        if results is None:
            log.warning("Analysis returned None.")
            if hasattr(self, "status_label") and self.status_label:
                self.status_label.setText("Status: Analysis failed (no result).")
            self._set_save_button_enabled(False)
            return

        log.debug(f"{self.__class__.__name__}: Analysis finished successfully.")

        # Store the results
        self._last_analysis_result = results

        # 4. Update UI (UI Thread)
        self._display_analysis_results(results)
        self._plot_analysis_visualizations(results)

        # Inspect result payload for reported analysis errors (e.g. missing TTL, failed fit)
        has_error = False
        if isinstance(results, dict):
            for top_k, top_v in results.items():
                if (str(top_k) == "error" or str(top_k).endswith("_error")) and top_v:
                    has_error = True
                    break
            metrics_dict = results.get("metrics")
            if not has_error and isinstance(metrics_dict, dict):
                for m_k, m_v in metrics_dict.items():
                    if (str(m_k) == "error" or str(m_k).endswith("_error")) and m_v:
                        has_error = True
                        break

        if has_error:
            if hasattr(self, "status_label") and self.status_label:
                self.status_label.setText("Status: Analysis reported an error.")
            self._set_save_button_enabled(False)
            if self.add_to_session_button:
                self.add_to_session_button.setEnabled(False)
            return

        if hasattr(self, "status_label") and self.status_label:
            self.status_label.setText("Status: Analysis complete.")

        # Enable save button if we have valid results
        self._set_save_button_enabled(True)

        # Update Accumulation UI state
        self._update_accumulation_ui_state()

    @QtCore.Slot(tuple)
    def _on_analysis_error(self, error_info):
        """Handle analysis errors."""
        exctype, value, traceback_str = error_info
        log.error(f"{self.__class__.__name__}: Analysis error: {value}\n{traceback_str}")
        if hasattr(self, "status_label") and self.status_label:
            self.status_label.setText(f"Status: Error: {value}")

        QtWidgets.QMessageBox.critical(self, "Analysis Error", f"An error occurred during analysis:\n{value}")

    def _toggle_analysis_region(self, state):
        """Toggle visibility of the analysis region."""
        visible = state == QtCore.Qt.CheckState.Checked.value
        if self.analysis_region and self.plot_widget:
            if visible:
                # Add if not already added (check items list or just try add)
                if self.analysis_region not in self.plot_widget.items:
                    self.plot_widget.addItem(self.analysis_region)
                self.analysis_region.setVisible(True)
            else:
                self.analysis_region.setVisible(False)
                # Remove to prevent auto-ranging issues
                if self.analysis_region in self.plot_widget.items:
                    self.plot_widget.removeItem(self.analysis_region)

        # Trigger re-analysis (unless manual Run Analysis button is configured)
        if not (getattr(self, "metadata", None) or {}).get("run_button"):
            self._trigger_analysis()

    def _on_region_changed(self):
        """Handle region drag."""
        if self._analysis_debounce_timer and not (getattr(self, "metadata", None) or {}).get("run_button"):
            self._analysis_debounce_timer.start(self._debounce_delay_ms)

    # --- PHASE 2: Abstract Methods for Template Method Pattern ---
    # BUG 2 FIX: These are the ONLY declarations of these methods - no duplicates

    @abstractmethod
    def _gather_analysis_parameters(self) -> Dict[str, Any]:
        """
        Gather analysis parameters from UI widgets.

        Returns:
            Dictionary containing all parameters needed for analysis.
            Return empty dict if parameters are invalid.
        """
        pass

    @abstractmethod
    def _execute_core_analysis(self, params: Dict[str, Any], data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Execute the core analysis logic.

        Args:
            params: Parameters gathered from _gather_analysis_parameters
            data: Current plot data dictionary

        Returns:
            Dictionary containing analysis results, or None if analysis fails.
            NOTE: Return type is Optional to allow returning None on failure.
        """
        pass

    @abstractmethod
    def _display_analysis_results(self, results: Dict[str, Any]):
        """
        Display analysis results in UI widgets.

        Args:
            results: Analysis results dictionary from _execute_core_analysis
        """
        pass

    @abstractmethod
    def _plot_analysis_visualizations(self, results: Dict[str, Any]):
        """
        Update plot with analysis-specific visualizations (markers, lines, etc.).

        Args:
            results: Analysis results dictionary from _execute_core_analysis
        """
        pass

    # --- PHASE 1: Data Selection and Plotting Infrastructure ---
    def _setup_data_selection_ui(self, layout: QtWidgets.QLayout):
        """
        Adds channel and data source selection combo boxes to the provided layout.
        Called by subclasses in their _setup_ui method.
        """
        # --- Group 1: Data Source ---
        data_group = QtWidgets.QGroupBox("Data Source")
        dg_layout = QtWidgets.QVBoxLayout(data_group)

        # Signal Channel Selection
        self.signal_channel_combobox = QtWidgets.QComboBox()
        self.signal_channel_combobox.setToolTip(
            "Select the recording channel to analyse.\n" "Channels are labelled by name, ID, and physical units."
        )
        self.signal_channel_combobox.setEnabled(False)

        hbox1 = QtWidgets.QHBoxLayout()
        hbox1.addWidget(QtWidgets.QLabel("Signal Channel:"))
        hbox1.addWidget(self.signal_channel_combobox, stretch=1)
        dg_layout.addLayout(hbox1)

        # Data Source Selection (Trial vs Average)
        self.data_source_combobox = QtWidgets.QComboBox()
        self.data_source_combobox.setToolTip(
            "Select which data to analyse:\n"
            "  Average Trace – mean of all (or selected) trials\n"
            "  Trial N       – a specific individual sweep"
        )
        self.data_source_combobox.setEnabled(False)

        hbox2 = QtWidgets.QHBoxLayout()
        hbox2.addWidget(QtWidgets.QLabel("Data Source:"))
        hbox2.addWidget(self.data_source_combobox, stretch=1)
        dg_layout.addLayout(hbox2)

        # Add Data Group to parent (handles FormLayout check if needed, but usually VBox)
        if isinstance(layout, QtWidgets.QFormLayout):
            layout.addRow(data_group)
        else:
            layout.addWidget(data_group)

        # --- Group 2: Plot Selected Trials ---
        # User requested consistency with Explorer Tab filtering and specific subsets
        pst_group = QtWidgets.QGroupBox("Plot Selected Trials")
        pst_layout = QtWidgets.QVBoxLayout(pst_group)
        pst_layout.setSpacing(10)

        # Input Row
        in_layout = QtWidgets.QHBoxLayout()
        in_layout.addWidget(QtWidgets.QLabel("Selected Trials:"))
        self.trial_selection_input = QtWidgets.QLineEdit()
        self.trial_selection_input.setPlaceholderText("e.g. 0, 2-4, 6")
        self.trial_selection_input.returnPressed.connect(self._on_plot_filtered_trials)
        in_layout.addWidget(self.trial_selection_input)

        pst_layout.addLayout(in_layout)

        # Buttons
        btn_layout = QtWidgets.QHBoxLayout()
        self.select_trials_button = QtWidgets.QPushButton("Plot Selected")
        self.select_trials_button.clicked.connect(self._on_plot_filtered_trials)
        self.select_trials_button.setToolTip("Filter trials to show only every Nth trial.")
        btn_layout.addWidget(self.select_trials_button)

        self.reset_selection_btn = QtWidgets.QPushButton("Reset")
        self.reset_selection_btn.clicked.connect(self._reset_trial_filtering)
        btn_layout.addWidget(self.reset_selection_btn)

        pst_layout.addLayout(btn_layout)

        if isinstance(layout, QtWidgets.QFormLayout):
            layout.addRow(pst_group)
        else:
            layout.addWidget(pst_group)

        # --- Group 3: Interleaved Trials (Every Nth) ---
        il_group = QtWidgets.QGroupBox("Interleaved Trials (Every Nth)")
        il_layout = QtWidgets.QVBoxLayout(il_group)
        il_layout.setSpacing(6)

        il_row = QtWidgets.QHBoxLayout()
        il_row.addWidget(QtWidgets.QLabel("Gap:"))
        self.interleaved_gap_spin = QtWidgets.QSpinBox()
        self.interleaved_gap_spin.setRange(0, 9999)
        self.interleaved_gap_spin.setValue(0)
        self.interleaved_gap_spin.setToolTip(
            "Number of trials to skip between selected ones.\n"
            "0 = every trial, 1 = every 2nd trial, 4 = every 5th trial."
        )
        il_row.addWidget(self.interleaved_gap_spin)
        il_row.addSpacing(8)
        il_row.addWidget(QtWidgets.QLabel("Start:"))
        self.interleaved_start_spin = QtWidgets.QSpinBox()
        self.interleaved_start_spin.setRange(0, 9999)
        self.interleaved_start_spin.setValue(0)
        self.interleaved_start_spin.setToolTip("0-based index of the first trial to include.")
        il_row.addWidget(self.interleaved_start_spin)
        il_layout.addLayout(il_row)

        il_btn_row = QtWidgets.QHBoxLayout()
        self.apply_interleaved_btn = QtWidgets.QPushButton("Apply Interleaved")
        self.apply_interleaved_btn.clicked.connect(self._on_apply_interleaved_trials)
        il_btn_row.addWidget(self.apply_interleaved_btn)
        il_layout.addLayout(il_btn_row)

        if isinstance(layout, QtWidgets.QFormLayout):
            layout.addRow(il_group)
        else:
            layout.addWidget(il_group)

        # Connect signals to trigger channel context update + plotting when selection changes
        self.signal_channel_combobox.currentIndexChanged.connect(self._on_signal_channel_combobox_changed)
        self.data_source_combobox.currentIndexChanged.connect(self._plot_selected_data)

        # _setup_trial_nav_ui removed in favor of plot area controls

        log.debug(f"{self.__class__.__name__}: Data selection UI setup complete")

    def _on_signal_channel_combobox_changed(self, _index: int = -1):
        """Update clamp-mode parameter visibility and channel-matched reference trials before re-plotting."""
        if self._active_preprocessing_settings and "reference" in self._active_preprocessing_settings:
            self._rebuild_pipeline_from_settings()
        if hasattr(self, "_on_channel_changed"):
            try:
                self._on_channel_changed(_index)
            except Exception as exc:
                log.debug("Error in _on_channel_changed: %s", exc)
        self._plot_selected_data()

    def _reset_trial_filtering(self):
        """Reset trial filter inputs and plot filtered trials default."""
        self.trial_selection_input.clear()

        # Clear filter state
        self._filtered_indices = None

        self._plot_selected_data()  # Reverts to single trial view

    def _on_apply_interleaved_trials(self):
        """Select every Nth trial (step = gap + 1) starting at start_index.

        gap=0  -> step=1  (all trials)
        gap=1  -> step=2  (every 2nd trial)
        gap=4  -> step=5  (every 5th trial, e.g. 5 interleaved stimulus locations)

        Populates ``_filtered_indices`` and refreshes the plot, mirroring
        ExplorerTab._on_interleaved_selection_requested.
        """
        if not self._selected_item_recording:
            return

        first_ch = next(iter(self._selected_item_recording.channels.values()), None)
        num_trials = getattr(first_ch, "num_trials", 0) if first_ch else 0
        if num_trials == 0:
            return

        gap = self.interleaved_gap_spin.value()
        start_index = max(0, self.interleaved_start_spin.value())
        step = max(1, gap + 1)

        selected = sorted(range(num_trials)[start_index::step])
        if not selected:
            return

        # Mirror the selection into the text box so the user can see / copy it
        self.trial_selection_input.blockSignals(True)
        self.trial_selection_input.setText(",".join(str(i) for i in selected))
        self.trial_selection_input.blockSignals(False)

        self._filtered_indices = set(selected)
        self._plot_selected_data()

    def _on_plot_filtered_trials(self):
        """
        Parse inputs and plot filtered trials.
        Replica of ExplorerTab logic.
        """
        selection_text = self.trial_selection_input.text().strip()

        if not self._selected_item_recording:
            return

        # Get number of trials from first channel
        first_channel = next(iter(self._selected_item_recording.channels.values()), None)
        num_trials = getattr(first_channel, "num_trials", 0) if first_channel else 0

        if num_trials == 0:
            return

        selected_indices = []
        if selection_text:
            from synaptipy.shared.utils import parse_trial_selection_string

            parsed = parse_trial_selection_string(selection_text, num_trials)
            selected_indices = sorted(list(parsed))

            if not selected_indices:
                log.warning("Invalid input for trial selection or no matches.")
                QtWidgets.QMessageBox.information(
                    self, "Trial Selection", "No trials matched your criteria or invalid format."
                )
                self._filtered_indices = None
                self._plot_selected_data()
                return
        else:
            # Empty String means un-filter
            self._filtered_indices = None
            self._plot_selected_data()
            return

        log.info(f"Trial Selection: '{selection_text}' -> Found {len(selected_indices)} trials.")

        # Store state and redraw using main loop
        self._filtered_indices = set(selected_indices)
        self._plot_selected_data()

    # --- Plot Navigation Controls (Below Plot) ---
    def _setup_plot_navigation_controls(self, layout: QtWidgets.QVBoxLayout):
        """Add Prev/Next buttons below the plot to navigate trials."""
        nav_layout = QtWidgets.QHBoxLayout()
        # nav_layout.addStretch() # Center align or left align? Let's center.

        self.prev_trial_btn = QtWidgets.QPushButton("Previous Trial")
        self.prev_trial_btn.setToolTip("Select the previous trial in the Data Source list.")
        self.prev_trial_btn.clicked.connect(self._on_prev_trial)
        self.prev_trial_btn.setEnabled(False)
        style_button(self.prev_trial_btn)

        self.next_trial_btn = QtWidgets.QPushButton("Next Trial")
        self.next_trial_btn.setToolTip("Select the next trial in the Data Source list.")
        self.next_trial_btn.clicked.connect(self._on_next_trial)
        self.next_trial_btn.setEnabled(False)
        style_button(self.next_trial_btn)

        nav_layout.addWidget(self.prev_trial_btn)
        nav_layout.addWidget(self.next_trial_btn)
        # nav_layout.addStretch()

        layout.addLayout(nav_layout)

    def _update_nav_buttons_state(self):
        """Enable/disable buttons based on current selection."""
        if not self.data_source_combobox.isEnabled() or self.data_source_combobox.count() <= 1:
            self.prev_trial_btn.setEnabled(False)
            self.next_trial_btn.setEnabled(False)
            return

        count = self.data_source_combobox.count()

        # Enable if we can move (cyclic navigation is often preferred, but let's stick to bounds for clarity first)
        # Actually lets make them always enabled if >1 item so user can cycle.
        self.prev_trial_btn.setEnabled(count > 1)
        self.next_trial_btn.setEnabled(count > 1)

    def _on_prev_trial(self):
        """Select previous item in data source combobox."""
        self._navigate_combobox(-1)

    def _on_next_trial(self):
        """Select next item in data source combobox."""
        self._navigate_combobox(1)

    def _navigate_combobox(self, delta: int):
        """Move combobox selection by delta."""
        if not self.data_source_combobox:
            return
        count = self.data_source_combobox.count()
        if count <= 1:
            return

        current = self.data_source_combobox.currentIndex()
        new_idx = (current + delta) % count  # Cycle
        self.data_source_combobox.setCurrentIndex(new_idx)

    _navigate_trial = _navigate_combobox

    # --- END UI TWEAKS ---

    # Removed _open_trial_selection_dialog as we use filtering now

    def _plot_multi_trials(self, trial_indices):
        """Plot multiple trials overlaid."""
        if not self.plot_widget or not self._selected_item_recording:
            return

        chan_id = self.signal_channel_combobox.currentData()
        if chan_id is None:
            return

        channel = self._selected_item_recording.channels.get(chan_id)
        if not channel:
            return

        self.plot_widget.clear()
        self.plot_widget.setLabel("bottom", "Time", units="s")
        self.plot_widget.setLabel("left", channel.name or f"Ch {chan_id}", units=channel.units)
        self.plot_widget.setTitle(f"{channel.name} - Selected Trials ({len(trial_indices)})")

        # Color cycle
        colors = ["r", "g", "b", "c", "m", "y"]

        for i, trial_idx in enumerate(sorted(list(trial_indices))):
            data = channel.get_data(trial_idx)
            time = channel.get_relative_time_vector(trial_idx)

            if data is not None and time is not None:
                color = colors[i % len(colors)]
                self.plot_widget.plot(time, data, pen=pg.mkPen(color, width=1), name=f"Trial {trial_idx + 1}")

        # Update current plot data to match what analysis might expect?
        # CAUTION: Analysis functions usually expect ONE trial or Average.
        # If we plot multiple, does analysis run on all?
        # Typically analysis runs on what is selected in the combobox.
        # Plotting multiple is usually just for visualization.
        # So we might NOT update _current_plot_data, or update it to None to prevent analysis on mixed data?
        # Or just leave specific selection as "Data Source" active.

        # Multi-trial plot is visualization-only; analysis runs via the
        # Data Source selection in the analysis controls.
        return

    def _populate_channel_and_source_comboboxes(self):  # noqa: C901
        """
        Populate channel and data source comboboxes based on the currently loaded recording.
        Called automatically by the base class when an analysis item is selected.
        """
        log.debug(f"{self.__class__.__name__}: Populating channel and source comboboxes")

        # Clear previous selections
        self.signal_channel_combobox.blockSignals(True)
        self.data_source_combobox.blockSignals(True)
        self.signal_channel_combobox.clear()
        self.data_source_combobox.clear()

        has_channels = False

        # Populate Channel ComboBox
        if self._selected_item_recording and self._selected_item_recording.channels:
            for chan_id, channel in sorted(self._selected_item_recording.channels.items()):
                units = getattr(channel, "units", "")
                display_name = f"{channel.name or f'Ch {chan_id}'} ({chan_id}) [{units}]"
                self.signal_channel_combobox.addItem(display_name, userData=chan_id)
                has_channels = True

        if not has_channels:
            log.warning(f"{self.__class__.__name__}: No channels found in loaded recording!")
            self.signal_channel_combobox.addItem("No Channels Found")
            self.signal_channel_combobox.setEnabled(False)
            self.data_source_combobox.addItem("N/A")
            self.data_source_combobox.setEnabled(False)
            self.signal_channel_combobox.blockSignals(False)
            self.data_source_combobox.blockSignals(False)
            return

        self.signal_channel_combobox.setEnabled(True)
        default_chan_idx = 0
        supported_units = tuple((getattr(self, "metadata", None) or {}).get("supported_channel_units", ()))
        if supported_units and self._selected_item_recording and self._selected_item_recording.channels:
            for combo_idx in range(self.signal_channel_combobox.count()):
                cid = self.signal_channel_combobox.itemData(combo_idx)
                ch_obj = self._selected_item_recording.channels.get(cid)
                if ch_obj is not None and str(getattr(ch_obj, "units", "")) in supported_units:
                    default_chan_idx = combo_idx
                    break
        self.signal_channel_combobox.setCurrentIndex(default_chan_idx)
        if self._active_preprocessing_settings and "reference" in self._active_preprocessing_settings:
            self._rebuild_pipeline_from_settings()

        # Populate Data Source ComboBox
        selected_item_details = (
            self._analysis_items[self._selected_item_index] if self._selected_item_index >= 0 else {}
        )
        item_type = selected_item_details.get("target_type")
        item_trial_index = selected_item_details.get("trial_index")

        # Get trial info from selected channel (falling back to first channel)
        selected_cid = self.signal_channel_combobox.currentData()
        first_channel = self._selected_item_recording.channels.get(selected_cid) or next(
            iter(self._selected_item_recording.channels.values()), None
        )
        num_trials = 0

        if first_channel:
            num_trials = getattr(first_channel, "num_trials", 0)

        # Check if trials have equal lengths to allow averaging
        has_average = False
        if first_channel and num_trials > 0:
            trials = getattr(first_channel, "data_trials", [])
            loaded_trials = [t for t in trials if t is not None]
            if len(loaded_trials) == num_trials:
                has_average = num_trials > 0
            else:
                # Not fully loaded. Default to Trial 1 for safety.
                has_average = False

        # Force population of ALL options (Average + All Trials) to allow navigation
        # regardless of what was clicked in Explorer.

        # 1. Add Multi-Trial Summary / Average item labeled by active aggregation policy
        avg_combo_lbl, _ = self._resolve_average_source_labels()
        self.data_source_combobox.addItem(avg_combo_lbl, userData="average")
        from synaptipy.core.analysis.execution_kernel import PER_TRIAL_FEATURES, get_aggregation_policy

        active_reg = str(getattr(self, "analysis_name", None) or self.get_registry_name())
        if num_trials > 1 and get_aggregation_policy(active_reg) == PER_TRIAL_FEATURES:
            self.data_source_combobox.addItem("Waveform Average (Phase-Locked Only)", userData="waveform_average")

        # 2. Add All Trials
        for i in range(num_trials):
            self.data_source_combobox.addItem(f"Trial {i + 1}", userData=i)

        # 4. Cross-File Average (always available for multi-file workflows)
        self.data_source_combobox.addItem("Cross-File Average", userData="cross_file_average")

        # 4. Set Initial Selection based on item_type
        if item_type == "Current Trial" and item_trial_index is not None and 0 <= item_trial_index < num_trials:
            # Find and select the specific trial
            index = self.data_source_combobox.findData(item_trial_index)
            if index >= 0:
                self.data_source_combobox.setCurrentIndex(index)
        elif item_type == "Average Trace":
            # Select Average
            index = self.data_source_combobox.findData("average")
            if index >= 0:
                self.data_source_combobox.setCurrentIndex(index)
        else:
            # Default to Average if valid, else Trial 1
            if has_average:
                index = self.data_source_combobox.findData("average")
            else:
                index = self.data_source_combobox.findData(0)  # Trial 1

            if index >= 0:
                self.data_source_combobox.setCurrentIndex(index)

        if self.data_source_combobox.count() > 0:
            self.data_source_combobox.setEnabled(True)
        else:
            log.warning(f"{self.__class__.__name__}: No trials or average data found.")
            self.data_source_combobox.addItem("No Data Available")
            self.data_source_combobox.setEnabled(False)

        # Enable/Disable Select Trials Button
        if hasattr(self, "select_trials_button") and self.select_trials_button:
            self.select_trials_button.setEnabled(num_trials > 0)

        self.signal_channel_combobox.blockSignals(False)
        self.data_source_combobox.blockSignals(False)

        # Update button state
        self._update_nav_buttons_state()

        log.debug(f"{self.__class__.__name__}: Comboboxes populated - triggering plot")
        self._plot_selected_data()

    def _auto_select_trial_from_item(self):
        """Auto-select trial index from analysis item if specified (HIGH-12)."""
        if self._selected_item_index < 0 or self._selected_item_index >= len(self._analysis_items):
            return

        selected_item = self._analysis_items[self._selected_item_index]
        trial_index = selected_item.get("trial_index")
        target_type = selected_item.get("target_type")

        # If target type is "Current Trial" and trial_index is specified
        if target_type == "Current Trial" and trial_index is not None:
            if self.data_source_combobox:
                # Find the trial in the data source combobox
                for i in range(self.data_source_combobox.count()):
                    if self.data_source_combobox.itemData(i) == trial_index:
                        self.data_source_combobox.setCurrentIndex(i)
                        log.debug(f"{self.__class__.__name__}: Auto-selected trial {trial_index} from analysis item")
                        break

    def _process_trial_cached(
        self,
        chan_id: Any,
        trial_idx: int,
        trial_data: np.ndarray,
        sampling_rate: float,
        trial_time: np.ndarray,
    ) -> np.ndarray:
        """Process a background trial through the active pipeline using a byte-bounded LRU cache."""
        if not self._active_preprocessing_settings or not self.pipeline:
            return trial_data
        steps = self.pipeline.get_steps()
        if not steps:
            return trial_data
        from synaptipy.shared.data_cache import get_object_cache_uid

        cache_key = (
            get_object_cache_uid(self._selected_item_recording),
            str(chan_id),
            int(trial_idx),
            pipeline_signature(steps),
        )
        cached = _BASE_SWEEP_CACHE.get(cache_key)
        if cached is not None:
            return cached
        processed = self.pipeline.process(trial_data, sampling_rate, trial_time, trial_index=trial_idx)
        if processed is None:
            return trial_data
        return _BASE_SWEEP_CACHE.put(cache_key, processed)

    def _collect_channel_trial_sweeps(
        self,
        channel: Any,
        chan_id: Any,
        indices_to_plot: List[int],
        sampling_rate: float,
    ) -> List[Tuple[Optional[int], np.ndarray, np.ndarray]]:
        """Collect ``(trial_idx, time, data)`` tuples for *indices_to_plot* with cached preprocessing."""
        collected: List[Tuple[Optional[int], np.ndarray, np.ndarray]] = []
        for trial_idx in indices_to_plot:
            try:
                trial_data = channel.get_data(trial_idx)
                trial_time = channel.get_relative_time_vector(trial_idx)
                if trial_data is not None and trial_time is not None:
                    proc = self._process_trial_cached(chan_id, trial_idx, trial_data, sampling_rate, trial_time)
                    collected.append((trial_idx, trial_time, proc))
            except (AttributeError, IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
                log.debug("Could not plot trial %s: %s", trial_idx, exc)
        return collected

    @staticmethod
    def _compute_sweeps_y_bounds(
        sweeps: List[Tuple[Optional[int], np.ndarray, np.ndarray]],
    ) -> Tuple[Optional[float], Optional[float]]:
        """Compute finite ``(y_min, y_max)`` bounds across a list of ``(idx, t, y)`` sweep tuples."""
        y_min: Optional[float] = None
        y_max: Optional[float] = None
        for _, _, d_arr in sweeps:
            if len(d_arr) == 0 or not np.any(np.isfinite(d_arr)):
                continue
            cur_min = float(np.nanmin(d_arr))
            cur_max = float(np.nanmax(d_arr))
            if np.isfinite(cur_min):
                y_min = cur_min if y_min is None else min(y_min, cur_min)
            if np.isfinite(cur_max):
                y_max = cur_max if y_max is None else max(y_max, cur_max)
        return y_min, y_max

    def _on_base_x_range_changed(self, *_args: Any) -> None:
        """Schedule a debounced LOD refresh for NaN-batched background sweeps when X zoom/pan changes."""
        if getattr(self, "_base_lod_sources", None) and getattr(self, "_base_lod_timer", None) is not None:
            self._base_lod_timer.start()

    def _refresh_base_multi_sweep_lod(self) -> None:
        """Re-slice and peak-decimate batched background sweep layers in Analyser tabs for the visible X range."""
        sources = getattr(self, "_base_lod_sources", None)
        if not sources or not self.plot_widget:
            return
        x_rng = tuple(self.plot_widget.viewRange()[0])
        for layer_sweeps, curve, layer_budget in list(sources):
            if hasattr(curve, "isVisible") and not curve.isVisible():
                continue
            x_nan, y_nan, _ = _prepare_batched_base_xy(layer_sweeps, x_range=x_rng, max_total_points=layer_budget)
            curve.setData(x=x_nan, y=y_nan, connect="finite")

    def _render_trial_sweep_items(
        self,
        sweeps: List[Tuple[Optional[int], np.ndarray, np.ndarray]],
        trial_pen: Any,
        tag_unindexed: bool = False,
        x_range: Optional[Tuple[float, float]] = None,
    ) -> Tuple[Optional[float], Optional[float]]:
        """Plot *sweeps* individually when <= 8 or as interleaved NaN-batched layers when > 8 sweeps."""
        if not sweeps:
            return None, None
        y_min, y_max = self._compute_sweeps_y_bounds(sweeps)

        if len(sweeps) > _NAN_BATCH_MIN_SWEEPS:
            n_layers = _resolve_base_batch_layer_count(len(sweeps), trial_pen)
            layer_budget = max(4000, _BATCH_DISPLAY_BUDGET_POINTS // n_layers)
            for layer_idx in range(n_layers):
                layer_entries = sweeps[layer_idx::n_layers]
                if not layer_entries:
                    continue
                layer_xy = [(t_arr, d_arr) for _, t_arr, d_arr in layer_entries]
                x_nan, y_nan, needs_lod = _prepare_batched_base_xy(
                    layer_xy, x_range=x_range, max_total_points=layer_budget
                )
                curve = self.plot_widget.plot(x_nan, y_nan, pen=trial_pen, connect="finite")
                _configure_fast_curve(curve, is_batched=True)
                curve._synaptipy_raw_sweeps = layer_xy
                indexed = [idx for idx, _, _ in layer_entries if idx is not None]
                if indexed or tag_unindexed:
                    curve.curve_type = "trial_trace"
                    curve.trial_indices = indexed
                if needs_lod and hasattr(self, "_base_lod_sources"):
                    self._base_lod_sources.append((layer_xy, curve, layer_budget))
            return y_min, y_max

        for t_idx, t_arr, d_arr in sweeps:
            curve = self.plot_widget.plot(t_arr, d_arr, pen=trial_pen)
            _configure_fast_curve(curve, is_batched=False)
            if t_idx is not None:
                curve.trial_index = t_idx
                curve.curve_type = "trial_trace"
            elif tag_unindexed:
                curve.curve_type = "trial_trace"
        return y_min, y_max

    @QtCore.Slot()
    def _is_replicate_nsfa_submode(self, active_reg: str) -> bool:
        """Return True when Ion Channels Unitary & Pharmacology is set to replicate-voltage NSFA."""
        if active_reg != "ion_unitary_pharmacology":
            return False
        p_gen = getattr(self, "param_generator", None)
        widgets = getattr(p_gen, "widgets", {}) if p_gen is not None else {}
        sub_w = widgets.get("sub_mode")
        if sub_w is not None and hasattr(sub_w, "currentText"):
            return str(sub_w.currentText()).strip().lower() == "nonstationary_noise"
        return True

    def _resolve_average_source_labels(self) -> Tuple[str, str]:
        """Return ``(combo_label, plot_title_suffix)`` for ``data_source == 'average'``."""
        from synaptipy.core.analysis.execution_kernel import (
            MULTI_SWEEP_CURVE,
            PER_TRIAL_FEATURES,
            get_aggregation_policy,
        )

        active_reg = str(getattr(self, "analysis_name", None) or self.get_registry_name())
        policy = get_aggregation_policy(active_reg, getattr(self, "metadata", None))
        if policy == PER_TRIAL_FEATURES:
            return "All Trials (Per-Trial Summary)", "All Trials (Per-Trial Summary)"
        if policy == MULTI_SWEEP_CURVE and not self._is_replicate_nsfa_submode(active_reg):
            return "All Sweeps (Step Family)", "All Sweeps (Step Family)"
        return "Average Trace", "Average (All)"

    def _should_render_waveform_average_curve(self, data_source: Any) -> bool:
        """Return True only when plotting a bold point-by-point waveform-averaged trace is biophysically valid."""
        if data_source in ("waveform_average", "cross_file_average"):
            return True
        if data_source != "average":
            return False
        from synaptipy.core.analysis.execution_kernel import PHASE_LOCKED_WAVEFORM, get_aggregation_policy

        active_reg = str(getattr(self, "analysis_name", None) or self.get_registry_name())
        if self._is_replicate_nsfa_submode(active_reg):
            return True
        policy = get_aggregation_policy(active_reg, getattr(self, "metadata", None))
        return policy == PHASE_LOCKED_WAVEFORM

    def _plot_selected_data(self):  # noqa: C901
        """
        Centralized plotting method that fetches data based on selected channel and source,
        plots it, and calls the _on_data_plotted hook for subclass-specific additions.
        """
        log.debug(f"{self.__class__.__name__}: Plotting selected data")

        if not self.plot_widget:
            log.error(f"{self.__class__.__name__}: Plot widget is None!")
            return

        if not self.signal_channel_combobox.isEnabled() or not self.data_source_combobox.isEnabled():
            log.debug(f"{self.__class__.__name__}: Comboboxes disabled, skipping plot")
            self.plot_widget.clear()
            return

        chan_id = self.signal_channel_combobox.currentData()
        data_source = self.data_source_combobox.currentData()

        if chan_id is None or data_source is None:
            log.debug(f"{self.__class__.__name__}: Invalid selection (chan={chan_id}, source={data_source})")
            self.plot_widget.clear()
            return

        # Cross-File Average: compute and show an immediate preview with per-file
        # overlays (faint) and the grand average on top (bold).  The same data is
        # re-used by _execute_cross_file_average_analysis when Run Analysis fires.
        if data_source == "cross_file_average":
            self._plot_cross_file_average_preview()
            return

        if not self._selected_item_recording or chan_id not in self._selected_item_recording.channels:
            log.error(f"{self.__class__.__name__}: Channel {chan_id} not found in recording")
            self.plot_widget.clear()
            return

        # channel = self._selected_item_recording.channels[chan_id] # Unused now as Manager handles it

        try:
            # 0. Preserve View State (Sticky Zoom Logic)
            view_state = None
            should_preserve_view = False

            if self.plot_widget:
                view_state = self.plot_widget.viewRange()

                # Logic: Preserve view if preprocessing active OR if user is zoomed in
                # Logic: Preserve view if preprocessing active AND we have existing data
                # (Prevents locking to default 0-1 view on first load with global preprocessing)
                # (Prevents locking to default 0-1 view on first load with global preprocessing)
                if self._active_preprocessing_settings and self._current_plot_data:
                    should_preserve_view = True
                elif self._current_plot_data and "time" in self._current_plot_data:
                    # Check if zoomed in (> 5% reduction from full range)
                    try:
                        data_time = self._current_plot_data["time"]
                        if len(data_time) > 1:
                            # Use finite min/max in case of NaNs, or just first/last if sorted
                            # Time is usually sorted
                            data_span = float(data_time[-1] - data_time[0])

                            current_x_view = view_state[0]
                            view_span = float(current_x_view[1] - current_x_view[0])

                            # If view covers less than 95% of data, consider it zoomed
                            # Also check if we are significantly panned away (center shift)
                            # But span check is usually sufficient for "zoomed in"
                            if data_span > 0 and (view_span / data_span) < 0.95:
                                should_preserve_view = True
                    except Exception as e:
                        log.debug(f"Error checking zoom state: {e}")

            # 1. Clear plot and any stale cursors/results for previous trace
            if self.cursor_manager:
                self.cursor_manager.clear()
            if hasattr(self, "_base_lod_sources"):
                self._base_lod_sources.clear()
            self.plot_widget.clear()

            # 2. Get Plot Data via Manager
            plot_package = AnalysisPlotManager.prepare_plot_data(
                recording=self._selected_item_recording,
                channel_id=chan_id,
                data_source=data_source,
                preprocessing_settings=self._active_preprocessing_settings,
                filtered_indices=self._filtered_indices if hasattr(self, "_filtered_indices") else None,
                process_callback=self._pipeline_process_adapter,
            )

            if not plot_package:
                log.warning(f"{self.__class__.__name__}: Plot Manager returned no data.")
                return

            # 3. Plot Context Traces
            trial_pen = get_single_trial_pen(force_opaque=False)
            solo_trial_pen = get_single_trial_pen(force_opaque=True)
            avg_pen = get_average_pen()

            ctx_indices = (
                sorted(self._filtered_indices)
                if plot_package.data_source in ("average", "waveform_average")
                and getattr(self, "_filtered_indices", None)
                else []
            )
            ctx_sweeps: List[Tuple[Optional[int], np.ndarray, np.ndarray]] = [
                (ctx_indices[idx_pos] if idx_pos < len(ctx_indices) else None, ctx_trace.time, ctx_trace.data)
                for idx_pos, ctx_trace in enumerate(plot_package.context_traces)
                if ctx_trace.time is not None and ctx_trace.data is not None
            ]
            vis_x_range = tuple(view_state[0]) if (should_preserve_view and view_state) else None
            ctx_y_min, ctx_y_max = self._render_trial_sweep_items(ctx_sweeps, trial_pen, x_range=vis_x_range)
            bg_y_min: Optional[float] = None
            bg_y_max: Optional[float] = None

            # 4. Plot Main Trace
            # When average is selected, plot all trials underneath with transparency
            # (skip when plot_package.context_traces already rendered the filtered trial traces)
            if plot_package.data_source in ("average", "waveform_average"):
                log.debug("[TRIAL-OVERLAY] data_source is 'average', plotting background trials")
                indices_to_plot = []
                if not plot_package.context_traces:
                    if hasattr(self, "_filtered_indices") and self._filtered_indices:
                        indices_to_plot = sorted(list(self._filtered_indices))
                        log.debug(f"[TRIAL-OVERLAY] Using filtered indices: {len(indices_to_plot)} trials")
                    else:
                        # If no specific filter is set, plot ALL trials
                        # (This is the standard behavior: show population behind average)
                        channel = self._selected_item_recording.channels.get(chan_id)
                        if channel:
                            num_trials = getattr(channel, "num_trials", 0)
                            if num_trials == 0:
                                num_trials = len(getattr(channel, "data_trials", []))
                            if num_trials == 0:
                                num_trials = getattr(channel, "trial_count", 0)
                            indices_to_plot = list(range(num_trials))
                            log.debug(f"[TRIAL-OVERLAY] No filter, using all {num_trials} trials")
                        else:
                            log.warning(f"[TRIAL-OVERLAY] Channel {chan_id} not found in recording")

                show_wf_avg = self._should_render_waveform_average_curve(plot_package.data_source)
                if indices_to_plot:
                    channel = self._selected_item_recording.channels.get(chan_id)
                    if channel:
                        bg_sweeps = self._collect_channel_trial_sweeps(
                            channel, chan_id, indices_to_plot, plot_package.sampling_rate
                        )
                        sweep_pen = solo_trial_pen if (not show_wf_avg and len(indices_to_plot) == 1) else trial_pen
                        bg_y_min, bg_y_max = self._render_trial_sweep_items(bg_sweeps, sweep_pen, x_range=vis_x_range)

                if show_wf_avg:
                    avg_curve = self.plot_widget.plot(
                        plot_package.main_time, plot_package.main_data, pen=avg_pen, name=plot_package.label
                    )
                    _configure_fast_curve(avg_curve, is_batched=False)
            else:
                # Single trial selected - render at 100% opacity when no background context traces are overlaid
                use_solo = not bool(plot_package.context_traces)
                main_curve = self.plot_widget.plot(
                    plot_package.main_time,
                    plot_package.main_data,
                    pen=(solo_trial_pen if use_solo else trial_pen),
                    name=plot_package.label,
                )
                main_curve._synaptipy_solo_trial = use_solo
                _configure_fast_curve(main_curve, is_batched=False)

            self.plot_widget.setLabel("bottom", "Time", units="s")
            self.plot_widget.getAxis("bottom").enableAutoSIPrefix(False)
            self.plot_widget.setLabel("left", plot_package.channel_name, units=plot_package.units)
            self.plot_widget.getAxis("left").enableAutoSIPrefix(False)
            title_lbl = plot_package.label
            if plot_package.data_source == "average" and not self._should_render_waveform_average_curve("average"):
                _, title_lbl = self._resolve_average_source_labels()
            self.plot_widget.setTitle(f"{plot_package.channel_name} - {title_lbl}")

            if len(plot_package.main_time) > 0 and len(plot_package.main_data) > 0:
                x_range = (float(np.min(plot_package.main_time)), float(np.max(plot_package.main_time)))
                main_y_min = float(np.nanmin(plot_package.main_data))
                main_y_max = float(np.nanmax(plot_package.main_data))
                all_y_min = min(v for v in (main_y_min, ctx_y_min, bg_y_min) if v is not None)
                all_y_max = max(v for v in (main_y_max, ctx_y_max, bg_y_max) if v is not None)
                self.set_data_ranges(x_range, (all_y_min, all_y_max))

            # 6. Store State (preserve unfiltered raw_data via zero-copy read-only views)
            unfiltered_arr = (
                plot_package.raw_main_data if plot_package.raw_main_data is not None else plot_package.main_data
            )
            self._current_plot_data = {
                "data": plot_package.main_data,
                "time": plot_package.main_time,
                "raw_data": _readonly_view(unfiltered_arr),
                "raw_time": _readonly_view(plot_package.main_time),
                "channel_id": plot_package.channel_id,
                "data_source": plot_package.data_source,
                "units": plot_package.units,
                "sampling_rate": plot_package.sampling_rate,
                "channel_name": plot_package.channel_name,
            }

            # 7. Auto-range or Restore View
            # Apply Sticky Zoom Logic
            if should_preserve_view and view_state:
                # User was zoomed or processing active -> Keep the view
                self.plot_widget.setRange(xRange=view_state[0], yRange=view_state[1], padding=0)
            else:
                # User was in full view (or first plot) -> Auto-range to new data
                self.auto_range_plot()

            self._apply_pending_synced_x_range(plot_package.main_time)

            # 8. Seed analysis_region defaults (25-75% of time range) only if uninitialized
            # or outside the current trace bounds, preserving user-dragged bounds on redraw.
            if getattr(self, "analysis_region", None) and len(plot_package.main_time) > 1:
                t_min = float(plot_package.main_time[0])
                t_max = float(plot_package.main_time[-1])
                t_span = t_max - t_min
                cur_r0, cur_r1 = self.analysis_region.getRegion()
                if cur_r0 >= cur_r1 or cur_r0 < t_min or cur_r1 > t_max or (cur_r0 == 0.0 and cur_r1 == 0.0):
                    self.analysis_region.setRegion([t_min + 0.25 * t_span, t_min + 0.75 * t_span])

            self._on_data_plotted()

        except Exception as e:
            log.error(f"{self.__class__.__name__}: Error plotting data: {e}", exc_info=True)
            self.plot_widget.clear()
            self._current_plot_data = None

    def _apply_pending_synced_x_range(self, time_arr: Optional[np.ndarray]) -> None:
        """Apply a pending cross-tab synced X-range when within the plotted trace bounds."""
        pending_xr = getattr(self, "_pending_synced_x_range", None)
        if pending_xr is None:
            return
        self._pending_synced_x_range = None
        if not self.plot_widget or time_arr is None or len(time_arr) < 2:
            return
        try:
            x0, x1 = float(pending_xr[0]), float(pending_xr[1])
            if not (np.isfinite(x0) and np.isfinite(x1) and x1 > x0):
                return
            t_min = float(np.nanmin(time_arr))
            t_max = float(np.nanmax(time_arr))
            t_tol = max(1e-9, 0.05 * (t_max - t_min))
            if x0 >= (t_min - t_tol) and x1 <= (t_max + t_tol):
                self.plot_widget.setXRange(x0, x1, padding=0)
                log.debug(f"{self.__class__.__name__}: Applied synced X-range {(x0, x1)}")
        except Exception as exc:
            log.debug(f"Could not apply pending synced X-range: {exc}")

    def _on_data_plotted(self):
        """
        Hook method called after data has been successfully plotted by the base class.
        Subclasses should override this to add their specific plot items (e.g., regions, markers).
        """
        # Base implementation handles analysis_region re-addition
        if self.analysis_region and self.restrict_analysis_checkbox and self.restrict_analysis_checkbox.isChecked():
            if self.plot_widget and self.analysis_region not in self.plot_widget.items:
                self.plot_widget.addItem(self.analysis_region)
            self.analysis_region.setVisible(True)

    # --- Cross-File Average ---

    def _extract_per_file_trace(
        self, item: Dict[str, Any], parsed_trials: List[int], channel_idx: int
    ) -> Optional[Tuple[np.ndarray, np.ndarray]]:
        """Delegate to :func:`~synaptipy.core.analysis.cross_file_utils.extract_per_file_trace`.

        Thin wrapper so existing call-sites and tests on the tab object
        continue to work without modification.

        Args:
            item:          Single entry from ``_analysis_items``.
            parsed_trials: 0-based trial indices to average within the file.
            channel_idx:   0-based channel position (sorted by channel-id).

        Returns:
            ``(time_array, averaged_data)`` or ``None``.
        """
        return extract_per_file_trace(item, parsed_trials, channel_idx, self.neo_adapter)

    def _get_cross_file_average(self, parsed_trials: List[int], channel_idx: int) -> CrossFileAverageResult:
        """Compute one provenance-carrying cross-file average.

        Args:
            parsed_trials: Ordered list of 0-based trial indices to extract.
            channel_idx:   Position of the target channel (0-based, sorted by
                           channel-id) shared across files.

        Returns:
            A structured result with data, contribution count, and exclusions.
        """
        channel_id = self.signal_channel_combobox.currentData() if self.signal_channel_combobox else None
        result = compute_cross_file_average(
            self._analysis_items, parsed_trials, channel_idx, self.neo_adapter, channel_id=channel_id
        )
        exclusions = result.compatibility_report.excluded_entries
        if exclusions:
            log.info(
                "Cross-file average excluded %d source(s): %s",
                len(exclusions),
                "; ".join(f"{entry.source}: {entry.reason}" for entry in exclusions),
            )
        if result.has_unequal_lengths and result.contributing_file_count > 0:
            log.warning(
                "Cross-file average: files have unequal trace lengths. "
                "Traces are time-aligned before averaging; verify the reported effective N."
            )
        return result

    def _determine_cross_file_trials(self) -> Optional[List[int]]:
        """Return explicit 0-based trial indices for cross-file averaging, or ``None`` for all trials per file."""
        if not (hasattr(self, "trial_selection_input") and self.trial_selection_input):
            return None
        sel_text = self.trial_selection_input.text().strip()
        if not sel_text:
            return None
        if not self._selected_item_recording:
            return [0]
        first_ch = next(iter(self._selected_item_recording.channels.values()), None)
        n_ref = getattr(first_ch, "num_trials", 1) if first_ch else 1
        from synaptipy.shared.utils import parse_trial_selection_string

        parsed = sorted(parse_trial_selection_string(sel_text, n_ref))
        return parsed if parsed else None

    def _build_unequal_length_warning(self, parsed_trials: List[int], channel_idx: int, n_files: int) -> str:
        """Return a warning string when cross-file traces have unequal lengths.

        Args:
            parsed_trials: Trial indices being averaged.
            channel_idx:   Channel position (0-based).
            n_files:       Number of files that contributed to the average.

        Returns:
            Non-empty warning string when lengths differ, empty string otherwise.
        """
        try:
            channel_id = self.signal_channel_combobox.currentData() if self.signal_channel_combobox else None
            result = compute_cross_file_average(
                self._analysis_items, parsed_trials, channel_idx, self.neo_adapter, channel_id=channel_id
            )
            if result.has_unequal_lengths and n_files > 0:
                return " [WARNING: traces of unequal length - N decreases toward end]"
        except Exception:
            pass
        return ""

    def _plot_cross_file_average_preview(self) -> None:  # noqa: C901
        """Compute and show a preview of the cross-file average.

        Plots each file's per-trial average as a faint background trace and the
        grand average on top in bold - mirroring the Explorer's overlay+average
        mode but across files instead of trials.  Also caches the result in
        ``_current_plot_data`` so that ``_execute_cross_file_average_analysis``
        inherits the correct sampling-rate / units when Run Analysis is clicked.
        """
        if not self.plot_widget:
            return

        if not self.signal_channel_combobox or not self.signal_channel_combobox.isEnabled():
            self.plot_widget.clear()
            self.plot_widget.setTitle("Select a file item first to determine channel layout")
            return

        # Only use plain Recording / Current Trial items - skip MFA items
        recording_items = [
            item for item in self._analysis_items if item.get("target_type") in ("Recording", "Current Trial")
        ]
        if not recording_items:
            self.plot_widget.clear()
            self.plot_widget.setTitle("No files in analysis set - add files via the Explorer tab")
            return

        channel_idx = self.signal_channel_combobox.currentIndex()
        channel_id = self.signal_channel_combobox.currentData()
        parsed_trials = self._determine_cross_file_trials()

        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            per_file_traces = []
            for item in recording_items:
                result = extract_per_file_trace(
                    item, parsed_trials, channel_idx, self.neo_adapter, channel_id=channel_id
                )
                if result is not None:
                    per_file_traces.append(result)

            average_result = compute_cross_file_average(
                recording_items, parsed_trials, channel_idx, self.neo_adapter, channel_id=channel_id
            )
            time_arr = average_result.time
            grand_avg = average_result.data
            n_files = average_result.contributing_file_count
            has_unequal = average_result.has_unequal_lengths
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

        if time_arr is None or grand_avg is None or n_files == 0:
            self.plot_widget.clear()
            self.plot_widget.setTitle("Cross-File Average: no valid data - check channel / trial selection")
            return

        if hasattr(self, "_base_lod_sources"):
            self._base_lod_sources.clear()
        self.plot_widget.clear()
        trial_pen = get_single_trial_pen()
        avg_pen = get_average_pen()

        for file_time, file_data in per_file_traces:
            self.plot_widget.plot(file_time, file_data, pen=trial_pen)

        self.plot_widget.plot(time_arr, grand_avg, pen=avg_pen, name=f"Grand Avg (N={n_files})")

        title = f"Cross-File Average - N={n_files} file(s)"
        if has_unequal:
            title += " [unequal lengths - time aligned]"
        self.plot_widget.setTitle(title)

        chan_name = self.signal_channel_combobox.currentText()
        units = ""
        if self._selected_item_recording:
            chan_id = self.signal_channel_combobox.currentData()
            if chan_id and chan_id in self._selected_item_recording.channels:
                ch_obj = self._selected_item_recording.channels[chan_id]
                units = getattr(ch_obj, "units", "")
                chan_name = getattr(ch_obj, "name", None) or f"Ch {chan_id}"
        self.plot_widget.setLabel("bottom", "Time", units="s")
        self.plot_widget.getAxis("bottom").enableAutoSIPrefix(False)
        self.plot_widget.setLabel("left", chan_name, units=units)
        self.plot_widget.getAxis("left").enableAutoSIPrefix(False)
        self.auto_range_plot()
        self._apply_pending_synced_x_range(time_arr)

        # Cache so _execute_cross_file_average_analysis gets the right sampling rate / units
        from synaptipy.core.analysis.cross_file_utils import sampling_rate_from_timebase

        fs = sampling_rate_from_timebase(time_arr) or 1.0
        self._current_plot_data = {
            "data": grand_avg,
            "time": time_arr,
            "raw_data": grand_avg.copy(),
            "raw_time": time_arr.copy(),
            "data_source": "cross_file_average",
            "sampling_rate": fs,
            "channel_name": chan_name,
            "units": units,
            "channel_id": self.signal_channel_combobox.currentData(),
        }
        self._on_data_plotted()

    def _execute_cross_file_average_analysis(self, params: Dict[str, Any]) -> None:  # noqa: C901
        """
        Compute the cross-file grand average, apply preprocessing, plot the
        result, and run the registered analysis function on it.

        Called by ``_trigger_analysis`` when "Cross-File Average" is active.

        Args:
            params: Parameters gathered from ``_gather_analysis_parameters``.
        """
        if not self.signal_channel_combobox:
            return

        channel_idx = self.signal_channel_combobox.currentIndex()
        channel_id = self.signal_channel_combobox.currentData()

        # Determine which trials to extract; fall back to trial 0
        parsed_trials = self._determine_cross_file_trials()

        average_result = compute_cross_file_average(
            self._analysis_items, parsed_trials, channel_idx, self.neo_adapter, channel_id=channel_id
        )
        time_arr = average_result.time
        grand_avg = average_result.data
        n_files = average_result.contributing_file_count
        has_unequal = average_result.has_unequal_lengths
        if has_unequal and n_files > 0:
            log.warning(
                "Cross-file average: unequal trace lengths across %d files. "
                "Traces are time-aligned; effective N may decrease outside shorter recordings.",
                n_files,
            )
            QtWidgets.QMessageBox.warning(
                self,
                "Cross-File Average: Unequal Trace Lengths",
                f"The {n_files} contributing files have traces of different lengths.\n\n"
                "Traces are aligned by physical time before averaging. Samples outside "
                "a recording's acquisition interval do not contribute.\n\n"
                "Verify that all loaded files use the same protocol and recording "
                "duration if this is unexpected.",
            )
        _unequal_warn_msg = " [WARNING: traces were time-aligned]" if (has_unequal and n_files > 0) else ""

        if time_arr is None or grand_avg is None or n_files == 0:
            QtWidgets.QMessageBox.warning(
                self,
                "Cross-File Average",
                "No valid data could be extracted for the cross-file average.\n"
                "Ensure all loaded files share the selected channel and trial index.",
            )
            return

        # Apply preprocessing pipeline to the grand average
        from synaptipy.core.analysis.cross_file_utils import sampling_rate_from_timebase

        if self._current_plot_data and self._current_plot_data.get("sampling_rate"):
            fs = float(self._current_plot_data["sampling_rate"])
        else:
            fs = float(sampling_rate_from_timebase(time_arr) or 1.0)
        units = self._current_plot_data.get("units", "") if self._current_plot_data else ""
        if not units and self._selected_item_recording and channel_id in self._selected_item_recording.channels:
            units = getattr(self._selected_item_recording.channels[channel_id], "units", "") or ""
        processed = grand_avg.copy()
        has_pipeline_steps = bool(self.pipeline and self.pipeline.get_steps())
        if (self._active_preprocessing_settings or has_pipeline_steps) and self.pipeline:
            result = self.pipeline.process(grand_avg, fs, time_arr, units=units or None)
            if result is not None:
                processed = result

        # Build data dict compatible with _execute_core_analysis
        chan_name = self._current_plot_data.get("channel_name", "") if self._current_plot_data else ""
        if not chan_name and self.signal_channel_combobox:
            chan_name = self.signal_channel_combobox.currentText()
        self._current_plot_data = {
            "data": processed,
            "time": time_arr,
            "raw_data": grand_avg.copy(),
            "raw_time": time_arr.copy(),
            "data_source": "cross_file_average",
            "sampling_rate": fs,
            "channel_name": chan_name,
            "units": units,
            "channel_id": channel_id,
        }
        exec_processed = processed
        exec_time = time_arr
        window_offset_idx: Optional[int] = None
        if "t_start" in params and "t_end" in params and params["t_end"] > params["t_start"]:
            w_mask = (time_arr >= params["t_start"]) & (time_arr <= params["t_end"])
            if np.any(w_mask):
                exec_processed = processed[w_mask]
                exec_time = time_arr[w_mask]
                window_offset_idx = int(np.argmax(w_mask))
        cross_data: Dict[str, Any] = {
            "data": exec_processed,
            "time": exec_time,
            "raw_data": grand_avg.copy(),
            "raw_time": time_arr.copy(),
            "data_source": "cross_file_average",
            "sampling_rate": fs,
            "channel_name": chan_name,
            "units": units,
            "channel_id": channel_id,
        }
        if window_offset_idx is not None:
            cross_data["_window_offset_idx"] = window_offset_idx

        # Plot the cross-file average: per-file faint traces + bold grand average
        if self.plot_widget:
            self.plot_widget.clear()
            trial_pen = get_single_trial_pen()
            avg_pen = get_average_pen()
            # Per-file traces (faint) so the user can see the spread across files
            recording_items = [
                item for item in self._analysis_items if item.get("target_type") in ("Recording", "Current Trial")
            ]
            for item in recording_items:
                per_result = extract_per_file_trace(
                    item, parsed_trials, channel_idx, self.neo_adapter, channel_id=channel_id
                )
                if per_result is not None:
                    p_time, p_arr = per_result
                    if has_pipeline_steps:
                        proc_arr = self.pipeline.process(p_arr, fs, p_time, units=units or None)
                        if proc_arr is not None:
                            p_arr = proc_arr
                    self.plot_widget.plot(p_time, p_arr, pen=trial_pen)
            self.plot_widget.plot(time_arr, processed, pen=avg_pen, name="Cross-File Average")
            title = f"Cross-File Average (N={n_files} files){_unequal_warn_msg}"
            self.plot_widget.setTitle(title)
            self.plot_widget.setLabel("bottom", "Time", units="s")
            self.plot_widget.getAxis("bottom").enableAutoSIPrefix(False)
            self.plot_widget.setLabel("left", chan_name, units=units)
            self.plot_widget.getAxis("left").enableAutoSIPrefix(False)
            self.auto_range_plot()

        # Run the registered analysis on the grand average
        results = self._execute_core_analysis(params, cross_data)
        if results is None:
            return

        self._on_analysis_result(results)

    # --- PHASE 2: Template Method Pattern ---

    def _get_progress_dialog(self):
        """Walk the parent-widget chain to find the AnalyserTab's progress dialog."""
        p = self.parent()
        while p is not None:
            if hasattr(p, "analysis_progress_dialog"):
                return p.analysis_progress_dialog
            p = p.parent() if hasattr(p, "parent") else None
        return None

    @QtCore.Slot()
    def _trigger_analysis(self):  # noqa: C901
        """
        Template method that orchestrates the analysis workflow.
        This method should NOT be overridden by subclasses.

        Workflow:
        1. Validate data availability
        2. Set wait cursor
        3. Gather parameters from UI (via abstract method)
        4. Execute core analysis (via abstract method)
        5. Display results (via abstract method)
        6. Update plot visualizations (via abstract method)
        7. Enable save button
        8. Handle errors and restore cursor
        """
        # Tab is in the process of being removed — exit silently.
        if getattr(self, "_unmounting", False):
            return

        # Visibility gate: when this tab is hidden and the trigger is automatic
        # (debounce timer fired in response to a SessionManager signal such as
        # "new file loaded"), defer the work rather than running analysis in the
        # background or spawning popups that steal focus from the Explorer.
        # Manual user actions (button click) intentionally bypass this gate so
        # the user still gets immediate feedback even if the tab is not
        # currently the active one.
        sender = self.sender()
        _is_auto = (
            (sender is self._analysis_debounce_timer)
            or isinstance(sender, QtCore.QTimer)
            or getattr(self, "_replaying_deferred_update", False)
        )
        if _is_auto and not self._is_active_analysis_tab():
            self._pending_update = True
            log.debug(f"{self.__class__.__name__}: tab hidden — deferring auto analysis update")
            return

        log.debug(f"{self.__class__.__name__}: Triggering analysis")

        _dlg = self._get_progress_dialog()
        _analysis_label = getattr(self, "_registry_name", self.__class__.__name__)

        # --- Cross-File Average Intercept ---
        # When this mode is active, data comes from all loaded files rather
        # than from _current_plot_data (which reflects only the selected file).
        if self.data_source_combobox is not None and self.data_source_combobox.currentData() == "cross_file_average":
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
            self._last_analysis_result = None
            _dlg_ended_cross = False
            if _dlg is not None:
                _dlg.start_analysis(f"{_analysis_label} - Running")
            try:
                params = self._gather_analysis_parameters()
                if params:
                    # Inject restricted analysis window if active
                    if (
                        getattr(self, "restrict_analysis_checkbox", None)
                        and self.restrict_analysis_checkbox.isChecked()
                        and getattr(self, "analysis_region", None)
                    ):
                        min_t, max_t = self.analysis_region.getRegion()
                        params["t_start"] = min_t
                        params["t_end"] = max_t
                    self._execute_cross_file_average_analysis(params)
                if _dlg is not None and not _dlg_ended_cross:
                    _dlg_ended_cross = True
                    _dlg.end_analysis(success=True)
            except Exception as e:
                log.error(f"{self.__class__.__name__}: Cross-file analysis failed: {e}", exc_info=True)
                if _dlg is not None and not _dlg_ended_cross:
                    _dlg_ended_cross = True
                    _dlg.end_analysis(success=False, message=str(e))
                QtWidgets.QMessageBox.critical(
                    self, "Analysis Error", f"An error occurred during cross-file analysis:\n{str(e)}"
                )
                self._set_save_button_enabled(False)
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
                if _dlg is not None and not _dlg_ended_cross:
                    _dlg.end_analysis(success=True)
            return
        # --- End Cross-File Average Intercept ---

        # Validate data
        if not self._current_plot_data:
            log.warning(f"{self.__class__.__name__}: No data available for analysis")
            # We don't want to annoy the user with popups during initialization or reactive updates
            if not _is_auto:
                QtWidgets.QMessageBox.warning(self, "No Data", "Please load and plot data before running analysis.")
            return

        # Set wait cursor
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        self._last_analysis_result = None
        _dlg_ended = False

        if _dlg is not None:
            _dlg.start_analysis(f"{_analysis_label} - Running")

        try:
            # Step 1: Gather parameters from subclass UI
            params = self._gather_analysis_parameters()
            if not params:
                self._set_save_button_enabled(False)
                return

            # --- INJECT GLOBAL ANALYSIS WINDOW ---
            exec_plot_data = self._current_plot_data
            if (
                getattr(self, "restrict_analysis_checkbox", None)
                and self.restrict_analysis_checkbox.isChecked()
                and getattr(self, "analysis_region", None)
            ):
                min_t, max_t = self.analysis_region.getRegion()
                params["t_start"] = min_t
                params["t_end"] = max_t
                log.debug(f"Applied restricted analysis window: {min_t:.4f} to {max_t:.4f} s")
                if (
                    isinstance(self._current_plot_data, dict)
                    and "time" in self._current_plot_data
                    and "data" in self._current_plot_data
                    and max_t > min_t
                ):
                    t_full = self._current_plot_data["time"]
                    d_full = self._current_plot_data["data"]
                    w_mask = (t_full >= min_t) & (t_full <= max_t)
                    if np.sum(w_mask) >= 2:
                        exec_plot_data = dict(self._current_plot_data)
                        exec_plot_data["time"] = t_full[w_mask]
                        exec_plot_data["data"] = d_full[w_mask]
                        exec_plot_data["_window_offset_idx"] = int(np.argmax(w_mask))
            # -------------------------------------

            # Step 2: Execute core analysis
            results = self._execute_core_analysis(params, exec_plot_data)

            # BUG 1 FIX: Check if results is None before proceeding
            if results is None:
                log.warning(f"{self.__class__.__name__}: Analysis returned None")
                # If the tab is being torn down (hot-reload), stay silent.
                if not getattr(self, "_unmounting", False):
                    if _dlg is not None and not _dlg_ended:
                        _dlg_ended = True
                        _dlg.end_analysis(success=False, message="Analysis returned no results")
                    message = "Analysis could not be completed. Please check your parameters and data."
                    if _is_auto:
                        self._report_analysis_blocked(message)
                    else:
                        QtWidgets.QMessageBox.warning(self, "Analysis Failed", message)
                self._set_save_button_enabled(False)
                return

            if _dlg is not None and not _dlg_ended:
                _dlg_ended = True
                _dlg.end_analysis(success=True)

            # CRITICAL FIX: Call _on_analysis_result to allow subclasses to properly
            # store results in their own variables (e.g., _last_spike_result, _last_event_result)
            # This delegates to subclass implementations that know how to handle results
            self._on_analysis_result(results)

            log.debug(f"{self.__class__.__name__}: Analysis completed successfully")

        except AnalysisNotConfigured as e:
            # The user has not finished setting the analysis up.  Say so in the
            # tab and stop; this is the normal state of a freshly opened tab, so
            # it is never a dialog, not even for a manual run.
            log.debug(f"{self.__class__.__name__}: analysis not configured yet: {e}")
            if _dlg is not None and not _dlg_ended:
                _dlg_ended = True
                _dlg.end_analysis(success=False, message=str(e))
            self._report_analysis_blocked(str(e))
            self._set_save_button_enabled(False)
        except Exception as e:
            log.error(f"{self.__class__.__name__}: Analysis failed: {e}", exc_info=True)
            if _dlg is not None and not _dlg_ended:
                _dlg_ended = True
                _dlg.end_analysis(success=False, message=str(e))
            # An automatic re-run must not steal focus with a modal dialog; the
            # user did not ask for this run and may be working in another tab.
            if _is_auto:
                self._report_analysis_blocked(str(e))
            else:
                QtWidgets.QMessageBox.critical(self, "Analysis Error", f"An error occurred during analysis:\n{str(e)}")
            self._set_save_button_enabled(False)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            if _dlg is not None and not _dlg_ended:
                _dlg.end_analysis(success=True)

    def _report_analysis_blocked(self, message: str) -> None:
        """Show *message* inside the tab instead of in a dialog.

        Subclasses that have a dedicated message area override this; the base
        falls back to the status label so the reason is never simply swallowed.
        """
        label = getattr(self, "status_label", None)
        if label is None:
            return
        try:
            label.setText(message)
        except RuntimeError:
            pass  # label destroyed during a tab rebuild

    # --- PHASE 3: Debounced Parameter Change Handler ---
    @QtCore.Slot()
    def _on_parameter_changed(self):
        """
        Called when a parameter widget changes.
        Starts/restarts the debounce timer to trigger analysis after a delay.
        """
        if self._analysis_debounce_timer and not (getattr(self, "metadata", None) or {}).get("run_button"):
            self._analysis_debounce_timer.start(self._debounce_delay_ms)
            log.debug(f"{self.__class__.__name__}: Parameter changed, debounce timer started")

    # --- Optional Methods Subclasses Might Implement ---
    def _connect_signals(self) -> None:
        pass  # Optional

    def cleanup(self) -> None:  # noqa: C901
        """Cleanup resources, stop threads, close popups."""
        log.debug(f"Cleaning up {self.__class__.__name__}")

        self._item_load_seq += 1
        self._set_wait_cursor(False)

        if self._analysis_debounce_timer and self._analysis_debounce_timer.isActive():
            self._analysis_debounce_timer.stop()
        if hasattr(self, "_base_lod_timer") and self._base_lod_timer and self._base_lod_timer.isActive():
            self._base_lod_timer.stop()
        if hasattr(self, "_base_lod_sources"):
            self._base_lod_sources.clear()

        try:
            get_plot_customization_signals().preferences_updated.disconnect(self._on_plot_preferences_updated)
        except (TypeError, RuntimeError):
            pass

        # Close all popup windows
        for win in self._popup_windows:
            try:
                win.close()
            except Exception as e:
                log.warning(f"Error closing popup window: {e}")
        self._popup_windows.clear()

        # Stop worker thread if running
        if self._analysis_thread and self._analysis_thread.isRunning():
            self._analysis_thread.quit()
            self._analysis_thread.wait()

        if self.plot_canvas is not None:
            self.plot_canvas.prepare_for_teardown(self)

    def create_popup_plot(self, title: str, x_label: str = None, y_label: str = None) -> pg.PlotWidget:
        """Create a popup window with a PlotWidget (delegates to ExportManager).

        The popup is tracked in ``self._popup_windows`` for cleanup.

        Args:
            title: Window title.
            x_label: Label for X axis.
            y_label: Label for Y axis.

        Returns:
            The pyqtgraph PlotWidget embedded in the new window.
        """
        popup, plot_widget = self.export_manager.create_popup_plot(title, x_label, y_label, self)
        self._popup_windows.append(popup)
        return plot_widget

    # --- ADDED: Helper for Saving Results ---

    def _request_save_result(self, specific_result_data: Dict[str, Any]) -> bool:  # noqa: C901
        """
        Collects common metadata and calls MainWindow's method to save the result.

        Args:
            specific_result_data: Dictionary containing results specific to this
                                      analysis tab (e.g., value, units, channel,
                                      data source selection).

        Returns:
            True when saved or overwritten, False when cancelled or failed.
        """
        log.debug(f"{self.get_display_name()}: Requesting to save result.")
        main_window = self.window()  # Get reference to the top-level MainWindow
        if not hasattr(main_window, "add_saved_result"):
            log.error("Cannot save result: MainWindow does not have 'add_saved_result' method.")
            QtWidgets.QMessageBox.critical(self, "Save Error", "Internal error: Cannot access result saving mechanism.")
            return False

        if self._selected_item_index < 0 or self._selected_item_index >= len(self._analysis_items):
            log.warning("Cannot save result: No valid analysis item selected.")
            QtWidgets.QMessageBox.warning(self, "Save Error", "No analysis item selected.")
            return False

        # --- Get Common Metadata ---
        selected_item = self._analysis_items[self._selected_item_index]
        source_file_path = selected_item.get("path")
        source_file_name = source_file_path.name if source_file_path else "Unknown"
        item_target_type = selected_item.get("target_type")  # Type selected in Explorer list
        item_trial_index = selected_item.get("trial_index")  # Trial defined in Explorer list (if any)

        # --- Determine Actual Data Source Used ---
        # This comes from the UI elements *within* this specific analysis tab
        data_source = specific_result_data.get("data_source", None)  # e.g., "average" or trial index
        actual_trial_index = None
        data_source_type = "Unknown"
        if data_source == "average":
            data_source_type = "Average"
        elif data_source == "waveform_average":
            data_source_type = "Waveform Average"
        elif data_source == "cross_file_average":
            data_source_type = "Cross-File Average"
        elif isinstance(data_source, int):
            data_source_type = "Trial"
            actual_trial_index = data_source  # 0-based
        else:  # Handle cases where data source might be fixed by the item_type
            if item_target_type == "Current Trial":
                data_source_type = "Trial"
                actual_trial_index = item_trial_index
            elif item_target_type == "Average Trace":
                data_source_type = "Average"

        # --- Determine Channel Metadata ---
        chan_id = specific_result_data.get("channel_id")
        if chan_id is None:
            if self._current_plot_data and self._current_plot_data.get("channel_id") is not None:
                chan_id = self._current_plot_data.get("channel_id")
            elif self.signal_channel_combobox and self.signal_channel_combobox.isEnabled():
                chan_id = self.signal_channel_combobox.currentData()

        chan_name = specific_result_data.get("channel_name") or specific_result_data.get("channel")
        if not chan_name:
            if self._current_plot_data and self._current_plot_data.get("channel_name"):
                chan_name = self._current_plot_data.get("channel_name")
            elif self.signal_channel_combobox and self.signal_channel_combobox.isEnabled():
                chan_name = self.signal_channel_combobox.currentText()

        # --- Get Analysis Type (use concrete sub-analysis label when available) ---
        specific_copy = dict(specific_result_data)
        analysis_type = (
            specific_copy.pop("_analysis_type_override", None)
            or getattr(self, "_active_method_label", None)
            or self.get_display_name()
        )

        # --- Combine Data ---
        # Prioritize specific results passed in, then add common metadata
        final_result = {
            "analysis_type": analysis_type,
            "source_file_name": source_file_name,
            "source_file_path": str(source_file_path) if source_file_path else None,
            "item_target_type": item_target_type,  # How the source was added
            "data_source_used": data_source_type,  # Average, Cross-File Average, or Trial
            "trial_index_used": actual_trial_index,  # 0-based index if applicable
            "channel_id": chan_id,
            "channel_name": chan_name,
            **specific_copy,  # Add the specific results from the subclass
        }

        # Remove the internal 'data_source' key if it exists in specific_result_data
        final_result.pop("data_source", None)

        log.debug(f"Final result data to save: {final_result}")

        def _dedup_key(entry: Dict[str, Any]) -> tuple:
            ch_ident = entry.get("channel_id")
            if ch_ident is None:
                ch_ident = entry.get("channel_name") or entry.get("channel")
            is_cursor = bool(entry.get("is_manual_cursor", False))
            cursor_ident = None
            if is_cursor:
                cursor_ident = entry.get("cursor_id")
                if cursor_ident is None:
                    if "x_cursor" in entry:
                        cursor_ident = ("single", entry.get("x_cursor"), entry.get("y_cursor"))
                    elif "pair_id" in entry or "x1" in entry:
                        cursor_ident = ("delta", entry.get("pair_id"), entry.get("x1"), entry.get("x2"))
            return (
                entry.get("source_file_path"),
                entry.get("analysis_type"),
                entry.get("data_source_used"),
                entry.get("trial_index_used"),
                ch_ident,
                is_cursor,
                cursor_ident,
            )

        # --- Check for Existing Result ---
        saved_list = getattr(main_window, "saved_analysis_results", None)
        if saved_list is None:
            saved_list = getattr(main_window, "saved_results", None)

        target_key = _dedup_key(final_result)
        existing_index = -1
        if isinstance(saved_list, list):
            for i, res in enumerate(saved_list):
                if isinstance(res, dict) and _dedup_key(res) == target_key:
                    existing_index = i
                    break

        if existing_index >= 0:
            reply = QtWidgets.QMessageBox.question(
                self,
                "Overwrite Result?",
                f"A result for '{analysis_type}' on this data already exists.\nDo you want to overwrite it?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No,
            )
            if reply == QtWidgets.QMessageBox.StandardButton.No:
                log.debug("Save cancelled by user (overwrite denied).")
                return False

        # --- Call MainWindow Method ---
        try:
            if existing_index >= 0 and isinstance(saved_list, list):
                from datetime import datetime

                final_result["timestamp_saved"] = datetime.now().isoformat()
                saved_list[existing_index] = final_result
                if hasattr(main_window, "exporter_tab") and main_window.exporter_tab is not None:
                    if hasattr(main_window.exporter_tab, "_refresh_analysis_results"):
                        main_window.exporter_tab._refresh_analysis_results()
                if hasattr(main_window, "results_tab") and hasattr(main_window.results_tab, "refresh_results"):
                    main_window.results_tab.refresh_results()
                elif hasattr(main_window, "refresh_results_display"):
                    main_window.refresh_results_display()
                log.debug(f"Overwrote existing result at index {existing_index}")
                if hasattr(self, "status_label") and self.status_label:
                    self.status_label.setText("Status: Result overwritten successfully")
            else:
                main_window.add_saved_result(final_result)
                if hasattr(self, "status_label") and self.status_label:
                    self.status_label.setText("Status: Result saved successfully")
            return True

        except Exception as e:
            log.error(f"Error saving result: {e}", exc_info=True)
            QtWidgets.QMessageBox.critical(self, "Save Error", f"Failed to save result:\n{e}")
            return False

    # --- PHASE 4: Session Accumulation Methods ---

    def _setup_accumulation_ui(self, layout: QtWidgets.QLayout):
        """
        Adds 'Add to Session' and 'View Session' buttons to the layout.
        """
        group = QtWidgets.QGroupBox("Session Accumulation")
        group_layout = QtWidgets.QHBoxLayout(group)
        group_layout.setContentsMargins(5, 5, 5, 5)

        self.add_to_session_button = QtWidgets.QPushButton("Add to Session")
        self.add_to_session_button.setToolTip("Add current result to session statistics.")
        self.add_to_session_button.clicked.connect(self._on_add_to_session_clicked)
        self.add_to_session_button.setEnabled(False)  # Enabled only when result exists
        style_button(self.add_to_session_button)
        self._update_session_badge()  # MEDIUM-14: Initialize badge

        self.view_session_button = QtWidgets.QPushButton("View Session")
        self.view_session_button.setToolTip("View accumulated results and statistics.")
        self.view_session_button.clicked.connect(self._on_view_session_clicked)
        self.view_session_button.setEnabled(False)  # Enabled when list not empty
        style_button(self.view_session_button)

        group_layout.addWidget(self.add_to_session_button)
        group_layout.addWidget(self.view_session_button)

        layout.addWidget(group)

    def _on_add_to_session_clicked(self):
        """Add the current result to the accumulated list."""
        if not self._last_analysis_result:
            return

        # Get specific data (value, units, etc.)
        specific_data = self._get_specific_result_data()
        if not specific_data:
            return

        # Add metadata about source
        entry = specific_data.copy()

        # Build a source_label that carries enough provenance for the results table / CSV
        if self.data_source_combobox and self.data_source_combobox.isEnabled():
            source_text = self.data_source_combobox.currentText()
            if source_text == "Cross-File Average" and self._analysis_items:
                # Encode which files (and which trial per file) contributed
                parts: List[str] = []
                for item in self._analysis_items:
                    target = item.get("target_type", "")
                    stem = item.get("path", Path("unknown")).stem
                    if target == "Current Trial" and item.get("trial_index") is not None:
                        parts.append(f"{stem}(T{item['trial_index'] + 1})")
                    elif target == "MultifileAverage":
                        parts.append(item.get("display_label", stem))
                    else:
                        parts.append(stem)
                n = len(parts)
                short = ", ".join(parts[:4]) + ("..." if n > 4 else "")
                entry["source_label"] = f"XFA(N={n}): {short}"
                # Full provenance stored separately so CSV has the complete list
                entry["xfa_sources"] = "; ".join(parts)
            else:
                entry["source_label"] = source_text
        else:
            entry["source_label"] = "Current"

        self._accumulated_results.append(entry)

        # Update UI (MEDIUM-14)
        self._update_session_badge()

        # Feedback
        if hasattr(self, "status_label") and self.status_label:
            self.status_label.setText(f"Status: Added to session ({len(self._accumulated_results)} items)")

    def _on_view_session_clicked(self):
        """Show the session summary dialog."""
        if not self._accumulated_results:
            return

        from synaptipy.application.gui.session_summary_dialog import SessionSummaryDialog

        dialog = SessionSummaryDialog(self._accumulated_results, parent=self)
        dialog.exec()

    def _update_accumulation_ui_state(self):
        """Enable/Disable Add button based on result availability."""
        if self.add_to_session_button:
            self.add_to_session_button.setEnabled(self._last_analysis_result is not None)

    def _update_session_badge(self):
        """Update session count badge on buttons (MEDIUM-14)."""
        count = len(self._accumulated_results)
        if self.add_to_session_button:
            if count > 0:
                self.add_to_session_button.setText(f"Add to Session ({count})")
            else:
                self.add_to_session_button.setText("Add to Session")

        if self.view_session_button:
            self.view_session_button.setEnabled(count > 0)
            if count > 0:
                self.view_session_button.setText(f"View Session ({count})")
            else:
                self.view_session_button.setText("View Session")

    # ------------------------------------------------------------------
    # NDX custom metric emission
    # ------------------------------------------------------------------

    def _emit_ndx_metrics(  # noqa: C901
        self,
        nwbfile: Any,
        metrics: "list[tuple[str, list[float], str, str]]",
    ) -> None:
        """Write per-sweep custom metrics into *nwbfile* using the NDX pattern.

        Call this from any analysis tab's export flow after the primary NWB
        data has been written.  Non-fatal: a warning is logged if the
        :class:`~synaptipy.infrastructure.exporters.nwb_exporter.NWBExporter`
        or ``hdmf`` is unavailable.

        Args:
            nwbfile:
                An open :class:`~pynwb.NWBFile` object (not yet written to disk).
                Pass the object **before** the final ``NWBHDF5IO.write()`` call.
            metrics:
                List of 4-tuples:
                ``(metric_name, values, unit, description)``

                * ``metric_name`` – NWB-safe identifier string, e.g.
                  ``"SagRatio"``, ``"SpikeJitterMs"``, ``"PairedPulseRatio"``
                * ``values``      – per-sweep float list (one element per sweep)
                * ``unit``        – physical unit string, e.g. ``"ratio"``,
                  ``"milliseconds"``, ``"mV"``
                * ``description`` – human-readable sentence for the column

        Example usage inside a concrete analysis tab's export slot::

            def _on_export_nwb_clicked(self, nwbfile):
                metrics = self._get_nwb_custom_metrics()
                self._emit_ndx_metrics(nwbfile, metrics)

        See :meth:`_get_nwb_custom_metrics` for the stub subclasses override.
        """
        if not metrics:
            return
        try:
            from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

            for metric_name, values, unit, description in metrics:
                if not values:
                    log.debug("_emit_ndx_metrics: skipping empty metric '%s'.", metric_name)
                    continue
                sweep_indices = list(range(len(values)))
                NWBExporter.write_ndx_custom_metric(
                    nwbfile,
                    metric_name=metric_name,
                    sweep_indices=sweep_indices,
                    values=values,
                    unit=unit,
                    description=description,
                )
                log.debug("_emit_ndx_metrics: wrote '%s' (%d rows).", metric_name, len(values))
        except ImportError:
            log.warning("_emit_ndx_metrics: NWBExporter not importable; custom metrics not written.")
        except Exception as exc_ndx:
            log.warning("_emit_ndx_metrics: failed to write metrics: %s", exc_ndx)

    def _get_nwb_custom_metrics(self) -> "list[tuple[str, list[float], str, str]]":
        """Return the list of custom NDX metrics for this analysis tab.

        Subclasses **override** this method to expose derived metrics for NWB
        export.  The base implementation returns an empty list (no metrics).

        Returns:
            List of ``(metric_name, values, unit, description)`` tuples —
            see :meth:`_emit_ndx_metrics` for the full spec.

        Concrete examples (copy into your subclass and adapt):

        .. code-block:: python

            # ── Passive-properties tab ──────────────────────────────────────
            def _get_nwb_custom_metrics(self):
                results = self._accumulated_results  # list of dicts from _on_add_to_session_clicked
                sag_values = [r["sag_ratio"] for r in results if "sag_ratio" in r]
                return [
                    (
                        "SagRatio",
                        sag_values,
                        "ratio",
                        "Sag ratio (V_steady / V_peak) from hyperpolarising current injection.",
                    )
                ]

            # ── Evoked-sync tab ─────────────────────────────────────────────
            def _get_nwb_custom_metrics(self):
                results = self._accumulated_results
                jitter = [r["spike_jitter_ms"] for r in results if "spike_jitter_ms" in r]
                latency = [r["optical_latency_ms"] for r in results if "optical_latency_ms" in r]
                return [
                    (
                        "OptogeneticLatencyJitter",
                        jitter,
                        "milliseconds",
                        "Std-dev of first-spike latency across optogenetic stimulus trials.",
                    ),
                    (
                        "OptogeneticMeanLatency",
                        latency,
                        "milliseconds",
                        "Mean first-spike latency after optogenetic stimulus onset.",
                    ),
                ]

            # ── PPR tab ─────────────────────────────────────────────────────
            def _get_nwb_custom_metrics(self):
                results = self._accumulated_results
                ppr = [r["paired_pulse_ratio"] for r in results if "paired_pulse_ratio" in r]
                return [
                    (
                        "PairedPulseRatio",
                        ppr,
                        "ratio",
                        "R2_corrected / R1 with mono-/bi-exponential residual subtraction.",
                    )
                ]
        """
        return []

    def highlight_trial(self, segment_index: int):  # noqa: C901
        """
        Called when the user selects a specific trial in the sidebar.
        Updates plots to highlight the trace corresponding to the selected trial.
        Works for any plot where individual trials are tagged with 'trial_index'.

        Args:
            segment_index: Index of the trial (segment) selected in the sidebar.
                           If -1, clear highlighting.
        """
        # 1. Update Plot Highlighting
        if self.plot_widget:
            # Fetch pen colors from customization
            from synaptipy.shared.plot_customization import get_single_trial_pen

            # Default pen for unselected (faded)
            unselected_pen = pg.mkPen((150, 150, 150, 50), width=1)
            # Selected pen
            selected_pen = pg.mkPen("b", width=2)

            reset = segment_index == -1
            base_trial_pen = get_single_trial_pen()

            # Access underlying PlotItem items if using Canvas
            plot_item = self.plot_widget
            if hasattr(self.plot_widget, "getPlotItem"):
                plot_item = self.plot_widget.getPlotItem()

            items = plot_item.items

            for item in items:
                if isinstance(item, pg.PlotDataItem):
                    # Check for our tag or dynamic attribute
                    t_idx = getattr(item, "trial_index", None)

                    if t_idx is not None:
                        # It is a trial trace
                        if reset:
                            item.setPen(base_trial_pen)
                            item.setZValue(0)
                            item.setShadowPen(None)
                        else:
                            if t_idx == segment_index:
                                item.setPen(selected_pen)
                                item.setZValue(10)  # Bring to front
                                item.setShadowPen(pg.mkPen((0, 0, 0, 100), width=3))  # Shadow for pop
                            else:
                                item.setPen(unselected_pen)
                                item.setZValue(0)
                                item.setShadowPen(None)

        # 2. Sync Combobox (if selection came from outside, e.g. Sidebar)
        # We need to block signals so we don't re-trigger plotting if we just want to show selection
        if self.data_source_combobox:
            # Find index for this trial
            # Trials are usually userData=int
            # We iterate to find it
            count = self.data_source_combobox.count()
            target_idx = -1
            for i in range(count):
                ud = self.data_source_combobox.itemData(i)
                if ud == segment_index:
                    target_idx = i
                    break

            if target_idx >= 0:
                was_blocked = self.data_source_combobox.blockSignals(True)
                self.data_source_combobox.setCurrentIndex(target_idx)
                self.data_source_combobox.blockSignals(was_blocked)

        # 3. Update Buttons State
        self._update_nav_buttons_state()
