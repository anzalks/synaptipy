# src/synaptipy/application/gui/explorer/explorer_tab.py
# -*- coding: utf-8 -*-
"""
Explorer Tab widget for the Synaptipy GUI.
Refactored modular version.
"""

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from synaptipy.application.controllers.file_io_controller import FileIOController

# --- Live Analysis ---
from synaptipy.application.controllers.live_analysis_controller import LiveAnalysisController
from synaptipy.application.controllers.shortcut_manager import ShortcutManager
from synaptipy.application.gui.analysis_worker import AnalysisWorker
from synaptipy.application.gui.widgets.preprocessing import PreprocessingWidget
from synaptipy.application.headless.loader import load_recording_cached, physical_path, should_lazy_load
from synaptipy.application.headless.settings import recommended_low_end_limits
from synaptipy.application.session_manager import SessionManager

# --- Synaptipy Imports ---
from synaptipy.core.data_model import Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline
from synaptipy.core.results import SpikeTrainResult
from synaptipy.core.signal_processor import check_trace_quality
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers import NeoAdapter
from synaptipy.shared.constants import APP_NAME, SETTINGS_SECTION
from synaptipy.shared.data_cache import ByteBoundedSweepCache, DataCache, get_object_cache_uid, pipeline_signature

from .config_panel import ExplorerConfigPanel
from .plot_canvas import ExplorerPlotCanvas

# --- Components ---
from .sidebar import ExplorerSidebar
from .toolbar import ExplorerToolbar
from .y_controls import ExplorerYControls

# Configure Logger
log = logging.getLogger(__name__)

_NAN_BATCH_MIN_SWEEPS: int = 8
_NAN_BATCH_MAX_LAYERS: int = 6
_BATCH_DISPLAY_BUDGET_POINTS: int = 180_000


def _is_real_neo_adapter(adapter: Any) -> bool:
    """Return True only for an unpatched NeoAdapter instance."""
    return type(adapter) is NeoAdapter and not hasattr(getattr(adapter, "read_recording", None), "_mock_name")


def _resolve_batch_layer_count(n_sweeps: int, pen: Any) -> int:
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


def _peak_decimate_xy(t_arr: np.ndarray, y_arr: np.ndarray, ds: int) -> Tuple[np.ndarray, np.ndarray]:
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


def _concat_ragged_nan_xy(sweeps: List[Tuple[np.ndarray, np.ndarray]]) -> Tuple[np.ndarray, np.ndarray]:
    """Concatenate variable-length (t, y) pairs separated by single NaN sentinels."""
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


def _concat_nan_separated_xy(sweeps: List[Tuple[np.ndarray, np.ndarray]]) -> Tuple[np.ndarray, np.ndarray]:
    """Concatenate (t, y) sweeps into single NaN-separated 1D arrays for connect='finite' rendering."""
    if not sweeps:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
    first_len = min(len(sweeps[0][0]), len(sweeps[0][1]))
    if first_len <= 0 or any(len(t) != first_len or len(y) != first_len for t, y in sweeps):
        return _concat_ragged_nan_xy(sweeps)

    n_sweeps = len(sweeps)
    x_buf = np.empty((n_sweeps, first_len + 1), dtype=np.float64)
    y_buf = np.empty((n_sweeps, first_len + 1), dtype=np.float64)
    x_buf[:, -1] = np.nan
    y_buf[:, -1] = np.nan
    for idx, (t_arr, y_arr) in enumerate(sweeps):
        x_buf[idx, :first_len] = t_arr
        y_buf[idx, :first_len] = y_arr
    return x_buf.ravel()[:-1], y_buf.ravel()[:-1]


def _slice_sweep_to_x_range(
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


def _build_batched_sweep_xy(
    sweeps: List[Tuple[np.ndarray, np.ndarray]],
    x_range: Optional[Tuple[float, float]] = None,
    explicit_ds: int = 1,
    max_total_points: int = _BATCH_DISPLAY_BUDGET_POINTS,
) -> Tuple[np.ndarray, np.ndarray, bool]:
    """Slice *sweeps* to *x_range*, peak-decimate per sweep when needed, and return ``(x_nan, y_nan, needs_lod)``."""
    sliced = [_slice_sweep_to_x_range(t_arr, y_arr, x_range) for t_arr, y_arr in sweeps]
    non_empty = [(t_s, y_s) for t_s, y_s in sliced if len(y_s) > 0]
    if not non_empty:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64), bool(x_range is not None)

    raw_total = sum(min(len(t_arr), len(y_arr)) for t_arr, y_arr in sweeps)
    visible_total = sum(len(y_s) for _, y_s in non_empty)
    if explicit_ds > 1:
        eff_ds = int(explicit_ds)
    elif visible_total > max_total_points:
        eff_ds = max(2, visible_total // max(1, max_total_points // 2))
    else:
        eff_ds = 1

    prepared = [_peak_decimate_xy(t_s, y_s, eff_ds) for t_s, y_s in non_empty] if eff_ds > 1 else non_empty
    x_nan, y_nan = _concat_nan_separated_xy(prepared)
    needs_lod = explicit_ds <= 1 and raw_total > max_total_points
    return x_nan, y_nan, needs_lod


def _compute_recording_x_range(recording: Recording) -> Tuple[float, float]:
    """Compute X range starting at 0 across all channels without loading lazy trials when avoidable."""
    x_max: Optional[float] = None
    for channel in recording.channels.values():
        try:
            data_trials = getattr(channel, "data_trials", None)
            if data_trials:
                max_len = max((len(d) for d in data_trials if d is not None), default=0)
                if max_len > 0 and channel.sampling_rate:
                    t_end = (max_len - 1) / float(channel.sampling_rate)
                    x_max = t_end if x_max is None else max(x_max, t_end)
                    continue
            t_vec = channel.get_relative_time_vector(0)
            if t_vec is not None and len(t_vec) > 0:
                t_end = float(t_vec[-1])
                x_max = t_end if x_max is None else max(x_max, t_end)
        except (AttributeError, IndexError, OSError, RuntimeError, TypeError, ValueError, ZeroDivisionError):
            pass
    if x_max is None:
        x_max = float(recording.duration) if getattr(recording, "duration", None) else 1.0
    return (0.0, x_max)


def _compute_sampled_channel_y_range(channel: Any, max_samples: int = 50) -> Tuple[float, float]:
    """Compute Y range with 10 percent margin sampling at most *max_samples* evenly spaced trials."""
    try:
        n_trials = int(getattr(channel, "num_trials", 0) or 1)
        step = 1 if n_trials <= max_samples else max(1, n_trials // max_samples)
        global_mn: Optional[float] = None
        global_mx: Optional[float] = None
        for idx in range(0, n_trials, step):
            d_arr = channel.get_data(idx)
            if d_arr is not None and len(d_arr) > 0:
                trial_mn = float(np.min(d_arr))
                trial_mx = float(np.max(d_arr))
                global_mn = trial_mn if global_mn is None else min(global_mn, trial_mn)
                global_mx = trial_mx if global_mx is None else max(global_mx, trial_mx)
        if global_mn is not None and global_mx is not None:
            diff = global_mx - global_mn if (global_mx - global_mn) != 0 else 1.0
            return (global_mn - diff * 0.1, global_mx + diff * 0.1)
    except (AttributeError, IndexError, OSError, RuntimeError, TypeError, ValueError):
        pass
    return (-1.0, 1.0)


def _precompute_recording_base_ranges(
    recording: Recording,
) -> Tuple[Tuple[float, float], Dict[str, Tuple[float, float]]]:
    """Precompute (base_x_range, base_y_ranges) on a background worker thread."""
    max_samples = 8 if getattr(recording, "is_lazy", False) else 50
    x_range = _compute_recording_x_range(recording)
    y_ranges = {
        cid: _compute_sampled_channel_y_range(ch, max_samples=max_samples) for cid, ch in recording.channels.items()
    }
    return x_range, y_ranges


class ExplorerTab(QtWidgets.QWidget):
    """
    Main controller for the Data Explorer tab.
    Coordinatse sub-components: Sidebar, PlotCanvas, Controls, Toolbar, ConfigPanel.
    """

    open_file_requested = QtCore.Signal()  # Check if still needed

    # Constants
    class PlotMode:
        OVERLAY_ALL = 0
        OVERLAY_AVG = 1
        CYCLE_SINGLE = 2

    def __init__(
        self, neo_adapter: NeoAdapter, nwb_exporter: NWBExporter, status_bar: QtWidgets.QStatusBar, parent=None
    ):
        super().__init__(parent)

        # Dependencies
        self.neo_adapter = neo_adapter
        self.nwb_exporter = nwb_exporter
        self.status_bar = status_bar

        # Thread Pool
        self.thread_pool = QtCore.QThreadPool()

        # Session Manager
        self._syncing_session_preprocessing: bool = False
        self._is_closing: bool = False
        self._queued_load_args: Optional[tuple] = None
        self.session_manager = SessionManager()
        self.session_manager.current_recording_changed.connect(self._on_recording_changed_from_session)
        self.session_manager.selected_analysis_items_changed.connect(self._on_analysis_items_changed_from_session)
        self.session_manager.file_context_changed.connect(self._on_file_context_changed)
        if hasattr(self.session_manager, "preprocessing_settings_changed"):
            self.session_manager.preprocessing_settings_changed.connect(self._on_session_preprocessing_changed)

        # Data State
        self.current_recording: Optional[Recording] = None
        self.file_list: List[Path] = []
        self.current_file_index: int = -1
        self.current_trial_index: int = 0
        self.max_trials_current_recording: int = 0
        self.current_plot_mode: int = self.PlotMode.OVERLAY_ALL
        self.selected_trial_indices: Set[int] = set()

        self._analysis_items: List[Dict[str, Any]] = []

        # Caching
        self._data_cache: Dict[str, Dict[int, Tuple[np.ndarray, np.ndarray]]] = {}
        self._average_cache: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
        self._processed_cache: Dict[str, Dict[int, Tuple[np.ndarray, np.ndarray]]] = (
            {}
        )  # Cache: cid -> trial_idx -> (t, data)
        self._sweep_lru_cache: ByteBoundedSweepCache = ByteBoundedSweepCache()
        self._multi_sweep_lod_sources: Dict[str, List[Tuple[List[Tuple[np.ndarray, np.ndarray]], Any, int]]] = {}
        # Reusable PlotDataItems for CYCLE_SINGLE mode (avoids alloc/scene-insert per trial)
        self._reusable_single_items: Dict[str, Any] = {}  # cid -> PlotDataItem
        self._reusable_avg_items: Dict[str, Any] = {}  # cid -> PlotDataItem (average line)
        # Pipeline for processing
        self.pipeline = SignalProcessingPipeline()
        # Active settings for on-the-fly processing
        self._active_preprocessing_settings: Optional[Dict[str, Any]] = None
        self._cache_dirty: bool = False
        self._is_loading: bool = False
        self._is_rebuilding: bool = False  # Guard: prevents _update_plot during rebuild
        self._display_generation: int = 0  # Monotonically increasing counter for _deferred_initial_reset

        # Limits State
        self.base_x_range: Optional[Tuple[float, float]] = None
        self.base_y_ranges: Dict[str, Optional[Tuple[float, float]]] = {}
        # Snapshot of base_y_ranges from initial load/preprocessing so Reset View
        # always restores the full-data Y extents (not the dynamically expanded ones).
        self._initial_base_y_ranges: Dict[str, Optional[Tuple[float, float]]] = {}
        # self.manual_limits_enabled: bool = False  # Removed

        self._updating_viewranges: bool = False  # Lock to prevent feedback loops

        # Components
        self._init_components()
        self._setup_layout()
        self._connect_signals()

        # Global Manual Trial Cache (Cross-File)
        self.global_manual_trials: List[dict] = []
        self.active_scatter_items: Dict[str, Any] = {}
        self._live_analysis_enabled: bool = False

        # Initial State
        self._update_all_ui_state()

        # State Preservation for Cycling
        self._current_trial_selection_params: Optional[Tuple[int, int]] = None  # (n, start_index)
        self._pending_view_state: Optional[Dict[str, Tuple[Tuple[float, float], Tuple[float, float]]]] = None
        self._pending_trial_params: Optional[Tuple[int, int]] = None

        # Debounce timer for rapid file navigation (Prev/Next buttons).
        # When the user clicks rapidly, each click just updates the target and
        # restarts this 50 ms single-shot timer.  Only the last click triggers
        # an actual load, preventing a queue of teardown/rebuild cycles that
        # would pile up in the Qt event loop and can cause SIGBUS on macOS or
        # access-violations on Windows.
        self._file_nav_timer: QtCore.QTimer = QtCore.QTimer(self)
        self._file_nav_timer.setSingleShot(True)
        self._file_nav_timer.setInterval(50)  # 50 ms - imperceptible to user
        self._file_nav_timer.timeout.connect(self._execute_pending_file_nav)
        # Pending navigation target: (filepath, file_list, index)
        self._pending_nav_target: Optional[tuple] = None

        self._lod_refresh_timer: QtCore.QTimer = QtCore.QTimer(self)
        self._lod_refresh_timer.setSingleShot(True)
        self._lod_refresh_timer.setInterval(30)
        self._lod_refresh_timer.timeout.connect(self._refresh_multi_sweep_lod)

    def cleanup(self) -> None:  # noqa: C901
        """Disconnect singleton signals, stop timers, and wait for background workers."""
        if getattr(self, "_cleaned_up", False):
            return
        self._cleaned_up = True
        self._is_closing = True
        self._queued_load_args = None
        if hasattr(self, "_file_nav_timer"):
            self._file_nav_timer.stop()
        if hasattr(self, "_lod_refresh_timer"):
            self._lod_refresh_timer.stop()
        if hasattr(self, "live_controller"):
            self.live_controller.cleanup()
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for sig_name, slot in (
                ("current_recording_changed", self._on_recording_changed_from_session),
                ("selected_analysis_items_changed", self._on_analysis_items_changed_from_session),
                ("file_context_changed", self._on_file_context_changed),
                ("preprocessing_settings_changed", self._on_session_preprocessing_changed),
            ):
                sig = getattr(self.session_manager, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect(slot)
                    except (TypeError, RuntimeError):
                        pass
        if hasattr(self, "thread_pool") and self.thread_pool is not None:
            self.thread_pool.waitForDone(2000)
        if getattr(self, "plot_canvas", None) is not None:
            self.plot_canvas.prepare_for_teardown(self)

    def closeEvent(self, event):
        """Cleanup resources."""
        self.cleanup()
        super().closeEvent(event)

    def _init_components(self):
        self.config_panel = ExplorerConfigPanel()
        self.plot_canvas = ExplorerPlotCanvas()
        self.toolbar = ExplorerToolbar()

        # Instantiate FileIOController
        self.file_io = FileIOController(self, QtCore.QSettings(APP_NAME, SETTINGS_SECTION), self.neo_adapter)

        self.sidebar = ExplorerSidebar(self.neo_adapter, self.file_io)
        self.y_controls = ExplorerYControls()

        # X Scrollbar (managed here as it bridges canvas and toolbar)
        self.x_scrollbar = QtWidgets.QScrollBar(QtCore.Qt.Orientation.Horizontal)
        self.x_scrollbar.setRange(0, 10000)
        self.x_scrollbar.setFixedHeight(20)

        # Analysis Selection Widget (Simple implementation here)
        self.analysis_group = QtWidgets.QGroupBox("Analysis Selection")
        agl = QtWidgets.QVBoxLayout(self.analysis_group)
        self.analysis_set_label = QtWidgets.QLabel("Analysis Set: 0 items")
        self.analysis_set_label.setWordWrap(True)
        agl.addWidget(self.analysis_set_label)

        abtn_layout = QtWidgets.QHBoxLayout()
        self.add_analysis_btn = QtWidgets.QPushButton("Add Selection to Set")
        self.add_analysis_btn.setEnabled(True)
        self.add_analysis_btn.clicked.connect(self._add_selection_to_analysis_set)
        abtn_layout.addWidget(self.add_analysis_btn)

        self.clear_analysis_btn = QtWidgets.QPushButton("Clear Set")
        self.clear_analysis_btn.setToolTip("Clear all items from the Analysis Set.")
        self.clear_analysis_btn.clicked.connect(self._clear_analysis_set)
        abtn_layout.addWidget(self.clear_analysis_btn)
        agl.addLayout(abtn_layout)

        self.avg_add_analysis_btn = QtWidgets.QPushButton("Avg Selected && Add to Analysis")
        self.avg_add_analysis_btn.setToolTip(
            "Average the selected trial(s) across all files selected in the Project Tree "
            "and add the result to the Analysis Set as a single averaged recording."
        )
        self.avg_add_analysis_btn.setEnabled(False)
        self.avg_add_analysis_btn.clicked.connect(self._add_cross_file_average_to_analysis_set)
        agl.addWidget(self.avg_add_analysis_btn)

        self.add_marked_trials_btn = QtWidgets.QPushButton("Add Marked Trials to Set")
        self.add_marked_trials_btn.setToolTip(
            "Add each trial marked with 'Mark Current Trial' to the Analysis Set as a "
            "separate Current Trial item. When you then pick Cross-File Average in the "
            "Analyser tab, each file contributes its own specific marked trial."
        )
        self.add_marked_trials_btn.setEnabled(False)
        self.add_marked_trials_btn.clicked.connect(self._add_marked_trials_to_analysis_set)
        agl.addWidget(self.add_marked_trials_btn)

        self.protocol_map_btn = QtWidgets.QPushButton("Protocol Map…")
        self.protocol_map_btn.setToolTip("Review trial and time-segment protocol assignments before analysis.")
        self.protocol_map_btn.clicked.connect(self._open_protocol_map)
        self.protocol_map_btn.setEnabled(False)
        agl.addWidget(self.protocol_map_btn)

        # Open File Button
        self.open_file_btn = QtWidgets.QPushButton("Open File...")

        # Preprocessing Widget
        self.preprocessing_widget = PreprocessingWidget()
        self.preprocessing_widget.preprocessing_requested.connect(self._handle_preprocessing_request)
        self.preprocessing_widget.preprocessing_reset_requested.connect(self._handle_preprocessing_reset)

        self.live_controller = LiveAnalysisController()
        self.live_controller.sig_analysis_finished.connect(self._on_live_analysis_finished)
        self.live_controller.sig_analysis_error.connect(lambda e: log.error(f"Live Analysis Error: {e}"))

        # Shortcut Manager
        self.shortcut_manager = ShortcutManager(self)

    def keyPressEvent(self, event: QtGui.QKeyEvent):
        """Forward key events to ShortcutManager."""
        if self.shortcut_manager.handle_key_press(event):
            event.accept()
        else:
            super().keyPressEvent(event)

    # --- Navigation Interface for ShortcutManager ---
    def next_file(self):
        """Public interface for ShortcutManager."""
        self._next_file_folder()

    def prev_file(self):
        """Public interface for ShortcutManager."""
        self._prev_file_folder()

    def _setup_layout(self):
        outer_layout = QtWidgets.QHBoxLayout(self)
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        outer_layout.addWidget(splitter)

        # LEFT PANEL (wrapped in scroll area for small screens)
        left_scroll = QtWidgets.QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        left_scroll.setWidget(self.config_panel)
        splitter.addWidget(left_scroll)

        # CENTER PANEL (vertical splitter: plot on top, controls below)
        center_splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        center_splitter.setMinimumWidth(260)

        # 1. Top widget: plot canvas + Y/X scrollbars
        top_widget = QtWidgets.QWidget()
        top_layout = QtWidgets.QGridLayout(top_widget)
        # (Row, Col, RowSpan, ColSpan)

        # Plot Area (0, 0)
        top_layout.addWidget(self.plot_canvas.widget, 0, 0)

        # Y Scrollbar (Right of Plot) (0, 1)
        top_layout.addWidget(self.y_controls.y_scroll_widget, 0, 1)

        # X Scrollbar (Below Plot) (1, 0)
        top_layout.addWidget(self.x_scrollbar, 1, 0)

        top_layout.setColumnStretch(0, 1)  # Plot takes max width
        top_layout.setColumnStretch(1, 0)  # Scrollbar fixes width
        top_layout.setRowStretch(0, 1)  # Plot takes max height
        top_layout.setRowStretch(1, 0)
        center_splitter.addWidget(top_widget)

        # 2. Navigation Row (Prev File | Trial Cycle | Next File)
        # We need to construct this row by "stealing" widgets from the toolbar
        nav_row_widget = QtWidgets.QWidget()
        nav_row_layout = QtWidgets.QHBoxLayout(nav_row_widget)
        nav_row_layout.setContentsMargins(0, 0, 0, 0)

        # Reparent widgets
        nav_row_layout.addWidget(self.toolbar.prev_file_btn)
        nav_row_layout.addWidget(self.toolbar.file_index_lbl)
        nav_row_layout.addStretch()
        nav_row_layout.addWidget(self.toolbar.trial_group)
        nav_row_layout.addStretch()
        nav_row_layout.addWidget(self.toolbar.next_file_btn)
        nav_row_layout.addWidget(self.toolbar.save_btn)

        # 5. Zoom Row (Row 3: Zoom Controls)
        zoom_row_widget = QtWidgets.QWidget()
        zoom_row_layout = QtWidgets.QHBoxLayout(zoom_row_widget)
        zoom_row_layout.setContentsMargins(0, 0, 0, 0)

        # Unified Zoom Controls Group Box
        zoom_controls_group = QtWidgets.QGroupBox("Zoom Controls")
        zoom_controls_layout = QtWidgets.QGridLayout(zoom_controls_group)

        # Row 0: Labels
        zoom_controls_layout.addWidget(self.toolbar.x_zoom_lbl, 0, 0, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        zoom_controls_layout.addWidget(
            self.y_controls.global_y_lbl, 0, 1, alignment=QtCore.Qt.AlignmentFlag.AlignCenter
        )

        # Row 1: Sliders
        zoom_controls_layout.addWidget(self.toolbar.x_zoom_slider, 1, 0)
        zoom_controls_layout.addWidget(self.y_controls.global_y_slider, 1, 1)

        # Row 2: Checkboxes
        zoom_controls_layout.addWidget(self.toolbar.lock_zoom_cb, 2, 0, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        zoom_controls_layout.addWidget(
            self.y_controls.y_lock_checkbox, 2, 1, alignment=QtCore.Qt.AlignmentFlag.AlignCenter
        )

        # Row 3: Individual Y Sliders (if any)
        zoom_controls_layout.addWidget(self.y_controls.individual_y_sliders_container, 3, 1)

        # Row 0-3 (Spanning) Col 2: Reset View Button
        zoom_controls_layout.addWidget(
            self.toolbar.reset_btn, 0, 2, 4, 1, alignment=QtCore.Qt.AlignmentFlag.AlignCenter
        )

        zoom_controls_layout.setColumnStretch(0, 1)
        zoom_controls_layout.setColumnStretch(1, 1)
        zoom_controls_layout.setColumnStretch(2, 0)

        zoom_row_layout.addWidget(zoom_controls_group)

        # 6. Cursor Controls Row (Row 4)
        cursor_row_widget = QtWidgets.QWidget()
        cursor_row_layout = QtWidgets.QHBoxLayout(cursor_row_widget)
        cursor_row_layout.setContentsMargins(0, 0, 0, 0)

        cursor_group = QtWidgets.QGroupBox("Interactive Cursor")
        cursor_group.setToolTip(
            "View-only: place markers on the plot; use the Analyser tab to save measurements to results."
        )
        cursor_layout = QtWidgets.QHBoxLayout(cursor_group)

        self.cursor_cb = QtWidgets.QCheckBox("Show")
        self.cursor_cb.setToolTip("Enable interactive cursors on the plot area")
        self.delta_cb = QtWidgets.QCheckBox("Delta")
        self.delta_cb.setToolTip("Click twice on the same channel to measure differences")
        self.delta_cb.setEnabled(False)
        self.undo_btn = QtWidgets.QPushButton("Undo Last")
        self.clear_btn = QtWidgets.QPushButton("Clear All")

        from synaptipy.shared.styling import style_button

        style_button(self.undo_btn)
        style_button(self.clear_btn)

        cursor_layout.addWidget(self.cursor_cb)
        cursor_layout.addWidget(self.delta_cb)
        cursor_layout.addWidget(self.undo_btn)
        cursor_layout.addWidget(self.clear_btn)
        cursor_layout.addStretch()

        cursor_row_layout.addWidget(cursor_group)

        # 3. Bottom widget: nav + zoom + cursor controls (scrollable)
        bottom_widget = QtWidgets.QWidget()
        bottom_layout = QtWidgets.QVBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.addWidget(nav_row_widget)
        bottom_layout.addWidget(zoom_row_widget)
        bottom_layout.addWidget(cursor_row_widget)
        bottom_layout.addStretch()

        bottom_scroll = QtWidgets.QScrollArea()
        bottom_scroll.setWidgetResizable(True)
        bottom_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        bottom_scroll.setWidget(bottom_widget)
        center_splitter.addWidget(bottom_scroll)

        center_splitter.setSizes([800, 200])
        splitter.addWidget(center_splitter)

        # RIGHT PANEL (wrapped in scroll area for small screens)
        right_widget = QtWidgets.QWidget()
        right_layout = QtWidgets.QVBoxLayout(right_widget)

        right_layout.addWidget(self.open_file_btn)
        right_layout.addWidget(self.sidebar)
        right_layout.addWidget(self.analysis_group)
        right_layout.addWidget(self.preprocessing_widget)  # Added below analysis selection

        right_scroll = QtWidgets.QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        right_scroll.setWidget(right_widget)
        splitter.addWidget(right_scroll)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([320, 800, 360])

    def _connect_signals(self):
        # Open File
        self.open_file_btn.clicked.connect(self.open_file_requested.emit)

        # Sidebar
        # Preserve state when selecting from sidebar to allow smooth browsing of siblings
        self.sidebar.file_selected.connect(
            lambda f, files, i: self.load_recording_data(f, files, i, preserve_state=True)
        )

        # Config Panel
        self.config_panel.plot_mode_changed.connect(self._on_plot_mode_changed)
        self.config_panel.downsample_toggled.connect(self._trigger_plot_update)  # Just trigger redraw
        self.config_panel.select_current_trial_clicked.connect(self._toggle_select_current_trial)
        self.config_panel.clear_avg_selection_clicked.connect(self._clear_avg_selection)
        self.config_panel.show_selected_avg_toggled.connect(self._toggle_plot_selected_average)

        self.config_panel.trial_selection_requested.connect(self._on_trial_selection_requested)
        self.config_panel.interleaved_selection_requested.connect(self._on_interleaved_selection_requested)
        self.config_panel.trial_selection_reset_requested.connect(self._on_trial_selection_reset_requested)
        self.config_panel.channel_visibility_changed.connect(self._on_channel_visibility_changed)

        # Toolbar
        self.toolbar.prev_file_clicked.connect(self._prev_file_folder)
        self.toolbar.next_file_clicked.connect(self._next_file_folder)
        self.toolbar.prev_trial_clicked.connect(self._prev_trial)
        self.toolbar.next_trial_clicked.connect(self._next_trial)
        self.toolbar.reset_view_clicked.connect(self._reset_view)
        self.toolbar.save_plot_clicked.connect(self._save_plot)
        self.toolbar.x_zoom_changed.connect(self._apply_x_zoom)

        # X Scrollbar
        self.x_scrollbar.valueChanged.connect(self._on_x_scrollbar_changed)

        # Y Controls
        self.y_controls.global_zoom_changed.connect(self._apply_global_y_zoom)
        self.y_controls.global_scroll_changed.connect(self._apply_global_y_scroll)
        self.y_controls.channel_zoom_changed.connect(self._apply_channel_y_zoom)
        self.y_controls.channel_scroll_changed.connect(self._apply_channel_y_scroll)
        self.y_controls.lock_toggled.connect(self._on_y_lock_changed)

        # Plot Canvas
        self.plot_canvas.x_range_changed.connect(self._on_vb_x_range_changed)
        self.plot_canvas.y_range_changed.connect(self._on_vb_y_range_changed)

        # Cursor Controls
        self.cursor_cb.stateChanged.connect(self._on_cursor_toggled)
        self.delta_cb.stateChanged.connect(self._on_delta_toggled)
        self.undo_btn.clicked.connect(self.plot_canvas.undo_last_cursor)
        self.clear_btn.clicked.connect(self.plot_canvas.clear_all_cursors)

        # Global plot-customization signal - propagate pen/brush changes to Explorer canvas
        from synaptipy.shared.plot_customization import get_plot_customization_signals

        get_plot_customization_signals().preferences_updated.connect(self.update_plot_pens)

        # Enable/disable the avg button whenever the project-tree selection changes
        if hasattr(self.sidebar, "project_tree") and self.sidebar.project_tree is not None:
            self.sidebar.project_tree.itemSelectionChanged.connect(self._update_all_ui_state)

        # Live Analysis Controls
        self.config_panel.threshold_changed.connect(self._request_live_analysis)
        self.config_panel.refractory_changed.connect(self._request_live_analysis)

    def _on_cursor_toggled(self, state):
        is_enabled = state == QtCore.Qt.CheckState.Checked.value
        self.delta_cb.setEnabled(is_enabled)
        if not is_enabled:
            self.delta_cb.setChecked(False)
        self.plot_canvas.set_cursor_enabled(is_enabled)

    def _on_delta_toggled(self, state):
        is_enabled = state == QtCore.Qt.CheckState.Checked.value
        self.plot_canvas.set_delta_mode_enabled(is_enabled)

    def _request_live_analysis(self):
        """Gather params and request analysis for the CURRENT visible channel/trial."""
        try:
            if not self.current_recording:
                return

            # For simplicity in Explorer, we analyze the First Visible Channel's current trial
            target_cid = None
            for cid, plot in self.plot_canvas.channel_plots.items():
                if plot.isVisible():
                    target_cid = cid
                    break

            if target_cid is None:
                return

            channel = self.current_recording.channels.get(target_cid)
            if not channel:
                return

            # Params
            params = {
                "threshold": self.config_panel.threshold_spin.value(),
                # Convert ms -> s carefully to avoid ZeroDivision if 0 (though spinbox usually has min)
                "refractory_period": self.config_panel.refractory_spin.value() / 1000.0,
                "channel_id": target_cid,
                "trial_index": self.current_trial_index,
                "recording_uid": get_object_cache_uid(self.current_recording),
            }

            self._live_analysis_enabled = True
            self.live_controller.request_analysis(params)

        except Exception as e:
            log.error(f"Failed to prepare live analysis request: {e}")

    def _clear_active_scatter_items(self) -> None:
        """Remove all active live-analysis scatter items from plots and clear tracking."""
        if not hasattr(self, "active_scatter_items") or not self.active_scatter_items:
            return
        for key, scatter in list(self.active_scatter_items.items()):
            cid = key[len("spikes_") :] if str(key).startswith("spikes_") else str(key)
            plot_item = self.plot_canvas.channel_plots.get(cid)
            if plot_item is not None:
                try:
                    plot_item.removeItem(scatter)
                except Exception:
                    pass
            else:
                for pl in self.plot_canvas.channel_plots.values():
                    try:
                        pl.removeItem(scatter)
                    except Exception:
                        pass
        self.active_scatter_items.clear()

    def _resolve_peak_y_values(  # noqa: C901
        self,
        cid: str,
        trial_idx: Any,
        spike_times: Any = None,
        spike_indices: Optional[np.ndarray] = None,
        threshold: float = 0.0,
    ) -> tuple:
        """Return (x_vals, y_vals) for scatter dots at true biological peaks.

        Looks up the actual trace amplitude at each detected spike index or time.
        Falls back to the threshold level when trace data is unavailable.
        """
        if not isinstance(trial_idx, (int, np.integer)):
            threshold = float(spike_times) if spike_times is not None else 0.0
            x_vals = np.asarray(trial_idx, dtype=float)
            idx_to_use = self.current_trial_index
            spike_indices = None
        else:
            x_vals = np.asarray(spike_times, dtype=float) if spike_times is not None else np.array([], dtype=float)
            idx_to_use = int(trial_idx)

        if len(x_vals) == 0:
            return x_vals, np.array([], dtype=float)

        t_vec: Optional[np.ndarray] = None
        trace_data: Optional[np.ndarray] = None
        if cid in self._processed_cache and idx_to_use in self._processed_cache.get(cid, {}):
            t_vec, trace_data = self._processed_cache[cid][idx_to_use]
        elif cid in self._data_cache and idx_to_use in self._data_cache.get(cid, {}):
            t_vec, trace_data = self._data_cache[cid][idx_to_use]
        elif self.current_recording and cid in self.current_recording.channels:
            ch = self.current_recording.channels.get(cid)
            if ch is not None:
                try:
                    raw_data = ch.get_data(idx_to_use)
                    t_vec = ch.get_relative_time_vector(idx_to_use)
                    if raw_data is not None:
                        trace_data = self._process_trace_cached(cid, idx_to_use, raw_data, ch.sampling_rate, t_vec)
                except Exception as exc:
                    log.debug(f"Could not resolve trace data for live spike peaks on {cid}: {exc}")

        if trace_data is not None and len(trace_data) > 0:
            if spike_indices is not None and len(spike_indices) > 0:
                idx_arr = np.asarray(spike_indices, dtype=int)
                valid_mask = (idx_arr >= 0) & (idx_arr < len(trace_data))
                valid_idx = idx_arr[valid_mask]
                y_vals = np.asarray(trace_data, dtype=float)[valid_idx]
                if t_vec is not None and len(t_vec) == len(trace_data):
                    return np.asarray(t_vec, dtype=float)[valid_idx], y_vals
                return x_vals[valid_mask], y_vals
            if t_vec is not None and len(t_vec) == len(trace_data):
                y_vals = np.interp(x_vals, np.asarray(t_vec, dtype=float), np.asarray(trace_data, dtype=float))
                return x_vals, y_vals

        return x_vals, np.full(len(x_vals), float(threshold))

    def _on_live_analysis_finished(self, result: SpikeTrainResult):
        """Handle new analysis result: draw scatter dots on true biological peaks."""
        if self.current_recording is None:
            return
        res_uid = result.parameters.get("recording_uid")
        if res_uid is not None and res_uid != get_object_cache_uid(self.current_recording):
            return
        cid = result.parameters.get("channel_id")
        trial_idx = result.parameters.get("trial_index")

        if trial_idx != self.current_trial_index:
            return

        item_key = f"spikes_{cid}"

        if cid not in self.plot_canvas.channel_plots:
            return

        plot_item = self.plot_canvas.channel_plots[cid]

        if not hasattr(self, "active_scatter_items"):
            self.active_scatter_items = {}

        old_scatter = self.active_scatter_items.pop(item_key, None)
        if old_scatter is not None:
            plot_item.removeItem(old_scatter)

        if result.spike_times is not None and len(result.spike_times) > 0:
            from synaptipy.shared.plot_customization import (
                get_scatter_pen_and_brush,
                get_scatter_size,
                get_scatter_symbol,
            )

            threshold = result.parameters.get("threshold", 0)
            x_vals, y_vals = self._resolve_peak_y_values(
                cid, trial_idx, result.spike_times, result.spike_indices, threshold
            )
            s_pen, s_brush = get_scatter_pen_and_brush()
            scatter = pg.ScatterPlotItem(
                x=x_vals,
                y=y_vals,
                pen=s_pen,
                brush=s_brush,
                size=get_scatter_size(),
                symbol=get_scatter_symbol(),
                pxMode=True,
            )
            scatter._synaptipy_role = "scatter_markers"
            plot_item.addItem(scatter)
            self.active_scatter_items[item_key] = scatter

    # --- File Loading ---
    @staticmethod
    def _read_file_task(neo_adapter, filepath, lazy, whitelist, force_units=False):
        """Worker function to read file."""
        return neo_adapter.read_recording(filepath, lazy=lazy, channel_whitelist=whitelist, force_kHz_to_Hz=force_units)

    def load_recording_data(  # noqa: C901
        self,
        filepath: Path,
        file_list: List[Path] = None,
        selected_index: int = -1,
        preserve_state: bool = False,
        lazy: bool = False,
        force_units: bool = False,
    ):
        """
        Loads the recording data in a background thread.

        Args:
            filepath: Path to the file.
            file_list: Optional list of sibling files for navigation.
            selected_index: Index of the current file in the file_list.
            preserve_state: If True, attempts to preserve view state (zoom/pan) across files.
            lazy: If True, uses lazy loading.
            force_units: If True, forces kHz -> Hz conversion for low sampling rates.
        """
        if self._is_loading:
            log.info("File load in progress; queuing follow-up load for '%s'.", Path(filepath).name)
            self._queued_load_args = (filepath, file_list, selected_index, preserve_state, lazy, force_units)
            return
        self._queued_load_args = None
        self._is_loading = True

        # Add visual loading indicator
        self._loading_dialog = QtWidgets.QProgressDialog(f"Loading {filepath.name}...", None, 0, 0, self)
        self._loading_dialog.setWindowTitle("Please Wait")
        self._loading_dialog.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
        self._loading_dialog.setCancelButton(None)
        self._loading_dialog.show()

        if file_list is None:
            file_list = [filepath]
        if selected_index == -1:
            selected_index = 0

        self.file_list = file_list
        self.current_file_index = selected_index
        self.current_loaded_path = Path(filepath)

        # --- Capture State if Requested ---
        if preserve_state:
            # Check manual Lock Zoom checkbox
            is_zoom_locked = False
            if hasattr(self, "toolbar") and hasattr(self.toolbar, "lock_zoom_cb"):
                is_zoom_locked = self.toolbar.lock_zoom_cb.isChecked()

            if is_zoom_locked:
                # 1. Capture View State (Zoom/Pan)
                self._pending_view_state = {}
                for cid, plot in self.plot_canvas.channel_plots.items():
                    if plot.isVisible():
                        self._pending_view_state[cid] = (plot.viewRange()[0], plot.viewRange()[1])
            else:
                self._pending_view_state = None

            # 2. Capture Trial Selection Params
            self._pending_trial_params = self._current_trial_selection_params
            num_plots = len(self._pending_view_state) if self._pending_view_state else 0
            log.debug(
                f"State captured for restoration: View for {num_plots} plots, "
                f"Trial Params: {self._pending_trial_params}"
            )
        else:
            # Clear pending state if not preserving
            self._pending_view_state = None
            self._pending_trial_params = None

        # Update SessionManager
        self.session_manager.set_file_context(file_list, selected_index)

        # Start Worker
        # We wrap the loading function to also include quality check
        worker = AnalysisWorker(self._load_and_check_quality, self.neo_adapter, filepath, lazy, force_units)
        worker.signals.result.connect(self._on_file_load_success)
        worker.signals.error.connect(lambda err: self._on_file_load_error(err, filepath))
        worker.signals.finished.connect(self._finalize_loading_state)

        self.status_bar.showMessage(f"Loading '{filepath.name}'...")
        self.thread_pool.start(worker)

    @staticmethod
    def _load_recording_for_explorer(adapter: Any, filepath: Any, lazy: bool, force_units: bool) -> Any:
        """Load *filepath* via DataCache and hardware lazy thresholds for real NeoAdapter instances."""
        if not _is_real_neo_adapter(adapter):
            return adapter.read_recording(filepath, lazy=lazy, force_kHz_to_Hz=force_units)

        target = filepath if isinstance(filepath, Path) else Path(str(filepath))
        threshold = int(recommended_low_end_limits()["lazy_threshold_bytes"])
        cache = DataCache.get_instance()
        phys = physical_path(target)
        if not force_units and phys.is_file():
            rec, _ = load_recording_cached(
                target,
                neo_adapter=adapter,
                cache=cache,
                lazy_load=lazy,
                threshold_bytes=threshold,
            )
            return rec

        eff_lazy = should_lazy_load(target, lazy_load=lazy, threshold_bytes=threshold)
        rec = adapter.read_recording(filepath, lazy=eff_lazy, force_kHz_to_Hz=force_units)
        if not force_units and isinstance(rec, Recording) and phys.is_file():
            cache.put(target, rec)
        return rec

    @staticmethod
    def _load_and_check_quality(adapter, filepath, lazy: bool = False, force_units: bool = False):
        """Background task: Load file, precompute base ranges, and run quality check."""
        rec = ExplorerTab._load_recording_for_explorer(adapter, filepath, lazy=lazy, force_units=force_units)
        if isinstance(rec, Recording) and rec.channels and getattr(rec, "_precomputed_base_ranges", None) is None:
            rec._precomputed_base_ranges = _precompute_recording_base_ranges(rec)

        metrics = {"is_good": True, "warnings": []}

        if rec and rec.channels:
            first_ch = list(rec.channels.values())[0]
            try:
                data = first_ch.get_data(0)
                if data is not None:
                    data_arr = np.ascontiguousarray(data, dtype=np.float64)
                    metrics = check_trace_quality(data_arr, first_ch.sampling_rate)
            except Exception as e:
                metrics = {"is_good": False, "error": str(e), "warnings": ["Quality check failed"]}

        return rec, metrics

    def _on_file_load_success(self, result_tuple):
        # Unpack result
        if isinstance(result_tuple, tuple):
            recording, metrics = result_tuple
        else:
            recording = result_tuple
            metrics = {}

        self._display_recording(recording)
        self.session_manager.current_recording = recording

        if recording and recording.metadata.get("pyabf_synthetic_rescue"):
            QtWidgets.QMessageBox.information(
                self,
                "Synthetic File Rescued",
                "This file lacks standard Axon metadata headers. Synaptipy has filled in the "
                "missing details using a pyABF fallback so the data can be opened, but some "
                "proprietary hardware metadata is missing.",
            )
        # Update Sidebar Indicator
        if recording and recording.source_file:
            self.sidebar.update_file_quality(recording.source_file, metrics)

        self.apply_batch_load_context()

    def apply_batch_load_context(self) -> None:  # noqa: C901
        """Consume SessionManager.batch_load_context to isolate target channel and trial."""
        if not self.current_recording:
            return
        ctx = self.session_manager.batch_load_context
        if not ctx:
            return

        ctx_path = ctx.get("file_path")
        rec_source = getattr(self.current_recording, "source_file", None)
        if ctx_path is not None and rec_source is not None and ctx_path != rec_source:
            ctx_phys = Path(str(ctx_path).split("::", 1)[0])
            rec_phys = Path(str(rec_source).split("::", 1)[0])
            if ctx_phys != rec_phys and ctx_phys.resolve(strict=False) != rec_phys.resolve(strict=False):
                return

        self.session_manager.batch_load_context = None

        target_channel = ctx.get("channel_id")
        if target_channel is None:
            target_channel = ctx.get("channel")

        matched_cid = None
        if target_channel is not None and self.current_recording.channels:
            target_str = str(target_channel)
            if target_channel in self.current_recording.channels:
                matched_cid = target_channel
            elif target_str in self.current_recording.channels:
                matched_cid = target_str
            else:
                for cid, ch in self.current_recording.channels.items():
                    ch_id = getattr(ch, "id", None)
                    ch_name = getattr(ch, "name", None)
                    if (ch_id is not None and str(ch_id) == target_str) or (
                        ch_name is not None and str(ch_name) == target_str
                    ):
                        matched_cid = cid
                        break

        if matched_cid is not None:
            for cid in self.current_recording.channels:
                visible = cid == matched_cid
                cb = self.config_panel.channel_checkboxes.get(cid)
                if cb is not None:
                    was_blocked = cb.blockSignals(True)
                    cb.setChecked(visible)
                    cb.blockSignals(was_blocked)
                self._on_channel_visibility_changed(cid, visible)

        trial_idx = ctx.get("trial_index")
        if trial_idx is not None:
            try:
                trial_idx = int(trial_idx)
            except (TypeError, ValueError):
                trial_idx = None

        if trial_idx is not None:
            if self.max_trials_current_recording > 0:
                trial_idx = max(0, min(trial_idx, self.max_trials_current_recording - 1))
            else:
                trial_idx = max(0, trial_idx)

            self._clear_active_scatter_items()
            self.current_trial_index = trial_idx
            self.current_plot_mode = self.PlotMode.CYCLE_SINGLE
            was_blocked = self.config_panel.plot_mode_combo.blockSignals(True)
            self.config_panel.plot_mode_combo.setCurrentIndex(self.PlotMode.CYCLE_SINGLE)
            self.config_panel.plot_mode_combo.blockSignals(was_blocked)
            self.config_panel._update_visibility(self.PlotMode.CYCLE_SINGLE)
            self._update_plot()
            self._update_all_ui_state()
            self._update_trial_quality_metrics()

        log.debug(f"Applied batch context: Ch={matched_cid}, Trial={trial_idx}")

    def _display_recording(self, recording: Recording):  # noqa: C901
        if not recording:
            return
        # Bump generation counter so any pending _deferred_initial_reset from a
        # previous display pass is recognised as stale and skipped.
        self._display_generation += 1

        # Release the file handle held by the outgoing recording only if it is NOT
        # still cached in DataCache or referenced by the active analysis set.
        if self.current_recording is not None and self.current_recording is not recording:
            prev_rec = self.current_recording
            cache = DataCache.get_instance()
            in_cache = any(
                cached_rec is prev_rec for cached_rec in getattr(cache, "_cache", {}).values()
            ) or cache.is_pinned(prev_rec)
            in_analysis_set = any(
                isinstance(it, dict) and it.get("recording_ref") is prev_rec for it in (self._analysis_items or [])
            ) or any(
                isinstance(it, dict) and it.get("recording_ref") is prev_rec
                for it in (getattr(self.session_manager, "selected_analysis_items", None) or [])
            )
            if not in_cache and not in_analysis_set:
                prev_rec.close()

        self.current_recording = recording
        self.max_trials_current_recording = getattr(recording, "max_trials", 0)

        rec_source = getattr(recording, "source_file", None)
        existing_loaded = getattr(self, "current_loaded_path", None)
        if existing_loaded is None or (
            isinstance(rec_source, Path)
            and isinstance(existing_loaded, Path)
            and Path(str(existing_loaded).split("::", 1)[0]) != Path(str(rec_source).split("::", 1)[0])
        ):
            protocol = getattr(recording, "imported_protocol_label", None)
            if isinstance(protocol, str) and protocol and rec_source is not None and "::" not in str(rec_source):
                self.current_loaded_path = Path(f"{rec_source}::{protocol}")
            else:
                self.current_loaded_path = rec_source

        # Reset Logic
        self._data_cache.clear()
        self._average_cache.clear()
        self._processed_cache.clear()
        if hasattr(self, "_sweep_lru_cache"):
            self._sweep_lru_cache.clear()
        if hasattr(self, "_multi_sweep_lod_sources"):
            self._multi_sweep_lod_sources.clear()
        self._reusable_single_items.clear()
        self._reusable_avg_items.clear()
        if hasattr(self, "active_scatter_items"):
            self.active_scatter_items.clear()
        self._live_analysis_enabled = False
        self._cache_dirty: bool = False
        self.current_trial_index = 0
        self.selected_trial_indices.clear()
        self._current_trial_selection_params = None  # Reset params

        # Default: Select ALL trials implicitly (empty set means all in some logic, but here we want explicit control?)
        # Let's say empty set in selected_trial_indices means "User hasn't filtered".
        # But for "Plot Selected" feature, we want explicit subset.
        # Actually my plan said "self.selected_trial_indices: Set[int] = set()".
        # If I use this set for BOTH manual selection (cycle mode) and Nth selection (overlay mode),
        # I need to be careful. User wants "Plot Selected Trials" to replace "Manual Limits".
        # So this selection affects Overlay mode primarily?
        # Yes: "this will plot only those trials which i select... plot, preprocess, and average only every nth trial"

        # So, if selected_trial_indices is Empty, we assume ALL trials are valid for Overlay mode.
        # If it is populated, we use only those.
        self.selected_trial_indices = set()

        # Rebuild Components - block intermediate _update_plot() calls.
        # config_panel.rebuild() creates channel checkboxes with setChecked(True)
        # which emits toggled → _on_channel_visibility_changed → _update_plot().
        # These premature calls capture degenerate view state from empty plots
        # and restore it, overriding the freshly plotted data's auto-range.
        self._is_rebuilding = True
        try:
            self.plot_canvas.rebuild_plots(recording)
            self.config_panel.rebuild(recording)
            self.y_controls.rebuild(recording)
        finally:
            self._is_rebuilding = False

        # Update trial quality metrics after loading
        self._update_trial_quality_metrics()

        # Calculate Base Ranges
        self._calculate_base_ranges()

        # Initial plot: skip view-state restoration for one update so auto-range
        # can run on the newly plotted data.
        self._plot_update_fresh = True
        try:
            self._update_plot()
        finally:
            self._plot_update_fresh = False
        self._reset_view()

        # --- Restore State if Pending ---
        restored_view = False
        if self._pending_view_state:
            log.debug("Restoring view state...")
            viewboxes = []
            try:
                self._updating_viewranges = True
                # Block X-link propagation on all ViewBoxes before setting any
                # range.  pyqtgraph's linkedViewChanged recalculates linked-view
                # X ranges from screen-geometry pixel offsets which can expand
                # the range slightly on every cycle (the creeping-zoom bug).
                for cid, ranges in self._pending_view_state.items():
                    if cid in self.plot_canvas.channel_plots:
                        plot = self.plot_canvas.channel_plots[cid]
                        if plot and plot.isVisible():
                            vb = plot.getViewBox()
                            if vb:
                                vb.blockLink(True)
                                viewboxes.append(vb)
                for cid, ranges in self._pending_view_state.items():
                    # Only restore if channel exists in new recording
                    if cid in self.plot_canvas.channel_plots:
                        plot = self.plot_canvas.channel_plots[cid]
                        if plot and plot.isVisible():
                            self._explorer_set_xy_ranges_with_y_autoscale(
                                plot, ranges[0], ranges[1], preserve_manual_y=True
                            )
                restored_view = True
                # Clear after use
                self._pending_view_state = None
            except Exception as e:
                log.warning(f"Failed to restore view state: {e}")
            finally:
                for vb in viewboxes:
                    vb.blockLink(False)
                self._updating_viewranges = False

        if not restored_view:
            pass  # _reset_view already called above

        # Restore Trial Selection
        if self._pending_trial_params:
            log.debug(f"Restoring trial selection params: {self._pending_trial_params}")
            try:
                # Re-apply selection logic (this will update selected_trial_indices and trigger plot update)
                self._on_trial_selection_requested(self._pending_trial_params)
                # Note: _on_trial_selection_requested calls _update_plot, so we might redraw twice, but safe.
            except Exception as e:
                log.warning(f"Failed to restore trial selection: {e}")
                self._auto_select_trials()  # Fallback
        else:
            self._auto_select_trials()

        # Update State
        self._update_all_ui_state()
        self.sidebar.sync_to_file(getattr(self, "current_loaded_path", recording.source_file))
        self.status_bar.showMessage(f"Displayed '{recording.source_file.name}'", 5000)

        self.apply_batch_load_context()

        # Final scene update: FullViewportUpdate mode (set in rebuild_plots)
        # ensures the viewport repaints on scene changes.  A single deferred
        # update() catches any late geometry recalculations from Qt's layout.
        #
        # Multi-channel X-axis fix: after the first layout pass, pyqtgraph's
        # sigResized → linkedViewChanged can shift X ranges because it
        # recalculates them from screen-geometry pixel positions (the "line
        # them up" branch).  A deferred _reset_view() re-applies the base
        # ranges once the layout has fully stabilised.
        #
        # Only needed for multi-channel (X-linked) recordings.  For single-
        # channel recordings there is no X-link, so no linkedViewChanged
        # interference.  Also skip when a deliberate view state is being
        # restored (lock-zoom cycling) to avoid overwriting the user's zoom.
        n_channels = len(recording.channels) if recording and recording.channels else 0
        if self.plot_canvas.widget and n_channels > 1 and not restored_view:
            gen = self._display_generation
            QtCore.QTimer.singleShot(0, lambda g=gen: self._deferred_initial_reset(g))
        elif self.plot_canvas.widget:
            QtCore.QTimer.singleShot(0, self.plot_canvas.widget.update)

    def _deferred_initial_reset(self, generation: int):
        """Re-apply base ranges after the first Qt layout pass.

        *generation* is the display-generation counter captured at schedule
        time.  If a new _display_recording call has incremented the counter
        since then (or the user has zoomed/panned), this callback is stale
        and must be skipped to avoid overwriting deliberate changes.

        When a new GraphicsLayoutWidget is created for multi-channel data,
        pyqtgraph's ``sigResized`` fires on each ViewBox once the layout
        geometry is established.  For X-linked ViewBoxes this triggers
        ``linkedViewChanged`` which recalculates the X range from
        screen-geometry pixel offsets (the *line them up* branch).  Even a
        1-pixel difference in ViewBox width between stacked rows shifts the
        X origin away from 0.  Re-applying the base ranges here - after all
        deferred layout events have been processed - guarantees the X axis
        starts at 0 for every channel.
        """
        if generation != self._display_generation:
            return  # stale callback from a previous display pass
        if not self.current_recording or not self.plot_canvas.channel_plots:
            return
        self._reset_view()
        if self.plot_canvas.widget:
            self.plot_canvas.widget.update()

    def _calculate_base_ranges(self):
        has_steps = bool(getattr(self, "pipeline", None) and self.pipeline.get_steps())
        precomputed = getattr(self.current_recording, "_precomputed_base_ranges", None)
        if isinstance(precomputed, tuple) and len(precomputed) == 2 and not has_steps:
            x_rng, y_map = precomputed
            if isinstance(y_map, dict) and set(y_map.keys()) == set(self.current_recording.channels.keys()):
                self.base_x_range = x_rng
                self.base_y_ranges = dict(y_map)
                self._initial_base_y_ranges = dict(self.base_y_ranges)
                return

        self.base_y_ranges = {}
        self.base_x_range = self._compute_base_x_range()

        for cid, channel in self.current_recording.channels.items():
            self.base_y_ranges[cid] = self._compute_channel_y_range(channel)

        if not has_steps and isinstance(self.current_recording, Recording):
            self.current_recording._precomputed_base_ranges = (self.base_x_range, dict(self.base_y_ranges))

        # Snapshot for Reset View so it always restores full-data extents.
        self._initial_base_y_ranges = dict(self.base_y_ranges)

    def _compute_base_x_range(self):
        """Compute X range from actual time vectors (always start at 0)."""
        return _compute_recording_x_range(self.current_recording)

    def _compute_channel_y_range(self, channel):
        """Compute Y range from sampled trials with 10% margin."""
        max_samples = 8 if getattr(self.current_recording, "is_lazy", False) else 50
        return _compute_sampled_channel_y_range(channel, max_samples=max_samples)

    def get_current_recording(self) -> Optional[Recording]:
        return self.current_recording

    def _recalculate_base_y_ranges_from_view(self):
        """
        Recalculate base Y ranges from the current view ranges.

        This fixes scroll range issues after preprocessing (e.g., baseline subtraction)
        by updating the base ranges to match the currently displayed data range.
        """
        if not self.current_recording:
            return

        for cid, plot in self.plot_canvas.channel_plots.items():
            if not plot or not plot.isVisible():
                continue

            try:
                # Get the current view range from the plot's ViewBox
                vb = plot.getViewBox()
                if vb:
                    y_range = vb.viewRange()[1]  # [1] is Y range
                    if y_range and len(y_range) == 2:
                        ymin, ymax = y_range
                        diff = ymax - ymin
                        if diff > 0:
                            # Expand slightly to allow full scroll range
                            self.base_y_ranges[cid] = (ymin - diff * 0.1, ymax + diff * 0.1)
                            log.debug(f"Updated base Y range for {cid}: {self.base_y_ranges[cid]}")
            except Exception as e:
                log.debug(f"Could not recalculate Y range for {cid}: {e}")

    def _trigger_plot_update(self):
        """Updates all plot items based on current selection/data state."""
        if not self.current_recording:
            return
        self._update_plot()
        if self.plot_canvas.widget:
            try:
                self.plot_canvas.widget.viewport().update()
            except Exception:
                self.plot_canvas.widget.update()

    def _process_trace_cached(
        self,
        cid: str,
        trial_key: Any,
        raw_data: Optional[np.ndarray],
        fs: float,
        t_vec: Optional[np.ndarray],
    ) -> Optional[np.ndarray]:
        """Return preprocessed trace from byte-bounded LRU cache, or raw_data zero-copy when unfiltered."""
        if raw_data is None:
            return None
        pipeline = getattr(self, "pipeline", None)
        steps = pipeline.get_steps() if pipeline is not None else []
        if not steps:
            return raw_data
        cache = getattr(self, "_sweep_lru_cache", None)
        if cache is None:
            cache = ByteBoundedSweepCache()
            self._sweep_lru_cache = cache
        cache_key = (get_object_cache_uid(self.current_recording), str(cid), trial_key, pipeline_signature(steps))
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
        processed = pipeline.process(raw_data, fs, time_vector=t_vec)
        return cache.put(cache_key, processed)

    def _schedule_lod_refresh(self) -> None:
        """Schedule a debounced LOD refresh for NaN-batched multi-sweep overlays after X zoom/pan."""
        sources = getattr(self, "_multi_sweep_lod_sources", None)
        timer = getattr(self, "_lod_refresh_timer", None)
        if sources and timer is not None:
            timer.start()

    def _refresh_multi_sweep_lod(self) -> None:
        """Re-slice and peak-decimate active NaN-batched background sweep layers for the visible X window."""
        sources = getattr(self, "_multi_sweep_lod_sources", None)
        if not sources or not self.current_recording:
            return
        for cid, layer_entries in list(sources.items()):
            plot_item = self.plot_canvas.channel_plots.get(cid)
            if not plot_item or not plot_item.isVisible():
                continue
            x_rng = tuple(plot_item.viewRange()[0])
            for layer_sweeps, line, layer_budget in layer_entries:
                if not line.isVisible():
                    continue
                x_nan, y_nan, _ = _build_batched_sweep_xy(
                    layer_sweeps, x_range=x_rng, explicit_ds=1, max_total_points=layer_budget
                )
                line.setData(x=x_nan, y=y_nan, connect="finite")

    def _update_plot(self):  # noqa: C901
        """Standard plot update.

        For the first plot after loading a recording, callers set
        ``_plot_update_fresh`` True around a single call so view-state
        save/restore is skipped and auto-range can fill the viewport.
        """
        fresh = getattr(self, "_plot_update_fresh", False)
        # Guard: skip intermediate calls triggered by checkbox toggled
        # signals during config_panel.rebuild() inside _display_recording.
        if getattr(self, "_is_rebuilding", False):
            return

        if not self.current_recording or not self.plot_canvas.channel_plots:
            return

        # 0. Preserve View State before updating plot items (skip on fresh display)
        view_state = {}
        if not fresh:
            for cid, plot in self.plot_canvas.channel_plots.items():
                if plot.isVisible():
                    view_state[cid] = plot.viewRange()

        try:
            # Hidden channels: clear plot items (same end state as full clear + redraw).
            # Visible channels keep pooled PlotDataItems for setData reuse.
            for _cid, _plot in self.plot_canvas.channel_plots.items():
                if not _plot or not _plot.isVisible():
                    self.plot_canvas.clear_plot_items(_cid)

            self.plot_canvas.selected_average_plot_items.clear()
            if hasattr(self, "_multi_sweep_lod_sources"):
                self._multi_sweep_lod_sources.clear()

            # Per-channel count of PlotDataItems used after each pass (for pooling + hide).
            channel_items_used: Dict[str, int] = {}

            # --- Update Single Source of Truth for Live Analysis ---
            # We push the PROCESSED data of the 'primary' (first visible) channel to DataCache.
            primary_cid = None
            for cid, plot in self.plot_canvas.channel_plots.items():
                if plot.isVisible():
                    primary_cid = cid
                    break

            if primary_cid and self.current_recording:
                # Get data for current trial
                ch = self.current_recording.channels.get(primary_cid)
                if ch:
                    try:
                        raw_data = ch.get_data(self.current_trial_index)
                        t_vec = ch.get_relative_time_vector(self.current_trial_index)
                        fs = ch.sampling_rate

                        # Apply Pipeline (cached / zero-copy when unfiltered)
                        proc_data = self._process_trace_cached(
                            primary_cid, self.current_trial_index, raw_data, fs, t_vec
                        )

                        # Push to Cache
                        DataCache.get_instance().set_active_trace(
                            proc_data,
                            fs,
                            metadata={
                                "channel_id": primary_cid,
                                "trial_index": self.current_trial_index,
                                "recording_uid": get_object_cache_uid(self.current_recording),
                            },
                        )
                    except Exception as e:
                        log.warning(f"Failed to push active trace to DataCache: {e}")
            else:
                DataCache.get_instance().clear_active_trace()

            # --- PLOT SETTINGS ---
            ds_enabled = self.config_panel.downsample_cb.isChecked()
            ds_factor = (
                self.config_panel.downsample_factor_spin.value()
                if hasattr(self.config_panel, "downsample_factor_spin")
                else 10
            )
            ds_method = "peak"

            # Function to apply common item settings
            def _apply_item_opts(item, is_ds, is_batched: bool = False):
                if is_batched:
                    if hasattr(item, "setDownsampling"):
                        item.setDownsampling(ds=1, auto=False, method=ds_method)
                    if hasattr(item, "setClipToView"):
                        item.setClipToView(False)
                    return
                if is_ds:
                    eff_ds = int(ds_factor)
                    if hasattr(item, "setDownsampling"):
                        item.setDownsampling(ds=eff_ds, auto=False, method=ds_method)
                else:
                    if hasattr(item, "setDownsampling"):
                        item.setDownsampling(auto=True, method=ds_method)
                if hasattr(item, "setClipToView"):
                    item.setClipToView(True)

            # Get Pens (100% opaque when viewing a single trial alone; configured transparency when overlaying trials)
            from synaptipy.shared.plot_customization import get_average_pen, get_single_trial_pen

            avg_pen = get_average_pen()
            solo_trial_pen = get_single_trial_pen(force_opaque=True)
            overlay_trial_pen = get_single_trial_pen(force_opaque=False)

            # Iterate and plot
            for cid, channel in self.current_recording.channels.items():
                plot_item = self.plot_canvas.channel_plots.get(cid)
                if not plot_item or not plot_item.isVisible():
                    continue

                if cid not in self.plot_canvas.channel_plot_data_items:
                    self.plot_canvas.channel_plot_data_items[cid] = []
                existing_items = self.plot_canvas.channel_plot_data_items[cid]
                item_index = 0

                def _emit_line(
                    t,
                    data,
                    pen,
                    name=None,
                    z_value=None,
                    solo_trial: bool = False,
                    connect: str = "all",
                    is_batched: bool = False,
                ):
                    nonlocal item_index
                    target_z = z_value if z_value is not None else 0
                    style_sig = (
                        pen,
                        name,
                        target_z,
                        solo_trial,
                        bool(ds_enabled),
                        int(ds_factor) if ds_enabled else 1,
                        connect,
                        is_batched,
                    )
                    if item_index < len(existing_items):
                        line = existing_items[item_index]
                        prev_sig = getattr(line, "_synaptipy_style_sig", None)
                        if prev_sig != style_sig:
                            line.setPen(pen)
                            if hasattr(line, "opts"):
                                line.opts["name"] = name
                            line.setZValue(target_z)
                            _apply_item_opts(line, ds_enabled, is_batched=is_batched)
                            line._synaptipy_style_sig = style_sig
                        line.setData(x=t, y=data, connect=connect)
                        if not line.isVisible():
                            line.show()
                    else:
                        if name is not None:
                            line = plot_item.plot(t, data, pen=pen, name=name, connect=connect)
                        else:
                            line = plot_item.plot(t, data, pen=pen, connect=connect)
                        line.setZValue(target_z)
                        _apply_item_opts(line, ds_enabled, is_batched=is_batched)
                        line._synaptipy_style_sig = style_sig
                        existing_items.append(line)
                    line._synaptipy_solo_trial = solo_trial
                    if hasattr(line, "_synaptipy_raw_xy"):
                        line._synaptipy_raw_xy = None
                    if not is_batched and hasattr(line, "_synaptipy_raw_sweeps"):
                        line._synaptipy_raw_sweeps = None
                    item_index += 1
                    return line

                if self.current_plot_mode == self.PlotMode.CYCLE_SINGLE:
                    # Plot Single Trial (always 100% opacity so a lone trace is never washed out)
                    if 0 <= self.current_trial_index < self.max_trials_current_recording:
                        try:
                            data = channel.get_data(self.current_trial_index)
                            t = channel.get_relative_time_vector(self.current_trial_index)

                            if data is not None:
                                try:
                                    data = self._process_trace_cached(
                                        cid, self.current_trial_index, data, channel.sampling_rate, t
                                    )
                                except Exception as e:
                                    log.error(f"Error processing trial {self.current_trial_index}: {e}")

                            if data is not None and t is not None:
                                _emit_line(
                                    t,
                                    data,
                                    solo_trial_pen,
                                    name=f"Trial {self.current_trial_index + 1}",
                                    solo_trial=True,
                                )
                        except Exception as e:
                            log.error(f"Error plotting trial {self.current_trial_index} for {cid}: {e}")

                else:  # OVERLAY_ALL or OVERLAY_AVG
                    # 1. Overlay ALL trials (Background) or SELECTED trials
                    if self.selected_trial_indices:
                        trials_to_plot = sorted(list(self.selected_trial_indices))
                    else:
                        trials_to_plot = list(range(channel.num_trials))

                    valid_sweeps: List[Tuple[np.ndarray, np.ndarray]] = []
                    for trial_idx in trials_to_plot:
                        try:
                            data = channel.get_data(trial_idx)
                            t = channel.get_relative_time_vector(trial_idx)

                            if data is not None:
                                try:
                                    data = self._process_trace_cached(cid, trial_idx, data, channel.sampling_rate, t)
                                except Exception as e:
                                    log.error(f"Error processing trial {trial_idx}: {e}")

                            if data is not None and t is not None:
                                valid_sweeps.append((t, data))
                        except Exception as e:
                            log.debug(f"Skipped trial plot for channel {cid}: {e}")

                    if len(valid_sweeps) > _NAN_BATCH_MIN_SWEEPS:
                        explicit_ds = int(ds_factor) if ds_enabled else 1
                        vis_x = tuple(view_state[cid][0]) if (not fresh and cid in view_state) else None
                        n_layers = _resolve_batch_layer_count(len(valid_sweeps), overlay_trial_pen)
                        layer_budget = max(4000, _BATCH_DISPLAY_BUDGET_POINTS // n_layers)
                        lod_entries: List[Tuple[List[Tuple[np.ndarray, np.ndarray]], Any, int]] = []
                        for layer_idx in range(n_layers):
                            layer_sweeps = valid_sweeps[layer_idx::n_layers]
                            if not layer_sweeps:
                                continue
                            x_nan, y_nan, needs_lod = _build_batched_sweep_xy(
                                layer_sweeps,
                                x_range=vis_x,
                                explicit_ds=explicit_ds,
                                max_total_points=layer_budget,
                            )
                            batched_line = _emit_line(
                                x_nan,
                                y_nan,
                                overlay_trial_pen,
                                solo_trial=False,
                                connect="finite",
                                is_batched=True,
                            )
                            batched_line._synaptipy_raw_sweeps = layer_sweeps
                            if needs_lod:
                                lod_entries.append((layer_sweeps, batched_line, layer_budget))
                        if lod_entries and hasattr(self, "_multi_sweep_lod_sources"):
                            self._multi_sweep_lod_sources[cid] = lod_entries
                    else:
                        for t_sw, d_sw in valid_sweeps:
                            _emit_line(t_sw, d_sw, overlay_trial_pen, solo_trial=False)

                    # 2. Plot Waveform Average on Top only when explicitly in OVERLAY_AVG mode
                    if self.current_plot_mode == self.PlotMode.OVERLAY_AVG:
                        try:
                            sel_indices = list(self.selected_trial_indices) if self.selected_trial_indices else None
                            avg_key = ("avg", tuple(sorted(sel_indices)) if sel_indices is not None else None)
                            avg_data = channel.get_averaged_data(trial_indices=sel_indices)
                            avg_t = channel.get_relative_averaged_time_vector(trial_indices=sel_indices)
                            if not isinstance(avg_t, np.ndarray) and avg_data is not None:
                                avg_t = channel.get_relative_time_vector(0)

                            if avg_data is not None:
                                try:
                                    avg_data = self._process_trace_cached(
                                        cid, avg_key, avg_data, channel.sampling_rate, avg_t
                                    )
                                except Exception as e:
                                    log.error(f"Error processing average for {cid}: {e}")

                            if avg_data is not None and avg_t is not None:
                                _emit_line(avg_t, avg_data, avg_pen, name="Average", z_value=10)
                        except Exception as e:
                            log.error(f"Error plotting avg for {cid}: {e}")

                channel_items_used[cid] = item_index

            # -------------------------------------------------------------
            # Plot Global Manual Average (If Checked in Cycle Mode)
            # -------------------------------------------------------------
            if (
                self.current_plot_mode == self.PlotMode.CYCLE_SINGLE
                and self.config_panel.show_avg_btn.isChecked()
                and self.global_manual_trials
            ):
                for cid, channel in self.current_recording.channels.items():
                    plot_item = self.plot_canvas.channel_plots.get(cid)
                    if not plot_item or not plot_item.isVisible():
                        continue

                    if cid not in self.plot_canvas.channel_plot_data_items:
                        self.plot_canvas.channel_plot_data_items[cid] = []
                    existing_items = self.plot_canvas.channel_plot_data_items[cid]
                    item_index = channel_items_used.get(cid, 0)

                    sum_data = None
                    count = 0
                    ref_t = None
                    fs = channel.sampling_rate

                    for manual_idx, item in enumerate(self.global_manual_trials):
                        raw_data = item["raw_traces"].get(cid)
                        time_vec = item["time_vectors"].get(cid)

                        if raw_data is not None and time_vec is not None:
                            try:
                                manual_key = ("manual", str(item.get("path")), item.get("trial_index", manual_idx))
                                proc_data = self._process_trace_cached(cid, manual_key, raw_data, fs, time_vec)
                                if sum_data is None:
                                    sum_data = np.zeros_like(proc_data)
                                    ref_t = time_vec
                                min_len = min(len(sum_data), len(proc_data))
                                sum_data[:min_len] += proc_data[:min_len]
                                count += 1
                            except Exception as e:
                                log.error(f"Error processing cached trace for average: {e}")

                    if count > 0 and sum_data is not None and ref_t is not None:
                        avg_data = sum_data / count
                        try:

                            def _emit_global_line(t, data, pen, name=None, z_value=None):
                                nonlocal item_index
                                if item_index < len(existing_items):
                                    line = existing_items[item_index]
                                    line.setData(x=t, y=data, connect="all")
                                    line.setPen(pen)
                                    if hasattr(line, "opts"):
                                        line.opts["name"] = name
                                    line.show()
                                else:
                                    if name is not None:
                                        line = plot_item.plot(t, data, pen=pen, name=name, connect="all")
                                    else:
                                        line = plot_item.plot(t, data, pen=pen, connect="all")
                                    existing_items.append(line)
                                line.setZValue(z_value if z_value is not None else 0)
                                if hasattr(line, "_synaptipy_raw_xy"):
                                    line._synaptipy_raw_xy = None
                                _apply_item_opts(line, ds_enabled, is_batched=False)
                                item_index += 1

                            # Use standard avg_pen for manual global average overlay
                            _emit_global_line(
                                ref_t[: len(avg_data)],
                                avg_data,
                                avg_pen,
                                name="Global Average",
                                z_value=20,
                            )
                        except Exception as e:
                            log.error(f"Error plotting manual avg for {cid}: {e}")

                    channel_items_used[cid] = item_index

            # Hide pooled PlotDataItems not used this frame (per visible channel) and release backing arrays.
            for _cid, _n in channel_items_used.items():
                _items = self.plot_canvas.channel_plot_data_items.get(_cid, [])
                _j = _n
                while _j < len(_items):
                    if hasattr(_items[_j], "_synaptipy_raw_sweeps"):
                        _items[_j]._synaptipy_raw_sweeps = None
                    _items[_j].setData([], [])
                    _items[_j].hide()
                    _j += 1

            # Restore View State - guard against XLink cascade on multi-channel.
            # Skip when 'fresh' to let auto-range show all data.
            if view_state and not fresh:
                _vboxes = []
                self._updating_viewranges = True
                try:
                    # Block X-link propagation before touching any range to
                    # prevent linkedViewChanged from recalculating ranges from
                    # pixel offsets (creeping-zoom fix).
                    for cid, state in view_state.items():
                        plot = self.plot_canvas.get_plot(cid)
                        if plot and plot.isVisible():
                            vb = plot.getViewBox()
                            if vb:
                                vb.blockLink(True)
                                _vboxes.append(vb)
                    for cid, state in view_state.items():
                        plot = self.plot_canvas.get_plot(cid)
                        if plot and plot.isVisible():
                            vb = plot.getViewBox()
                            manual_y = bool(getattr(vb, "_synaptipy_manual_y", False))
                            self._explorer_set_xy_ranges_with_y_autoscale(
                                plot, state[0], state[1], preserve_manual_y=manual_y
                            )
                finally:
                    for vb in _vboxes:
                        vb.blockLink(False)
                    self._updating_viewranges = False

            # Log diagnostic summary (visible at WARNING level in terminal)
            total_items = sum(len(v) for v in self.plot_canvas.channel_plot_data_items.values())
            log.info(
                "[PLOT-DIAG] _update_plot done: channels=%d, total_items=%d, " "mode=%s, fresh=%s",
                len(self.plot_canvas.channel_plots),
                total_items,
                "cycle" if self.current_plot_mode == self.PlotMode.CYCLE_SINGLE else "overlay",
                fresh,
            )
        finally:
            # Nudge the viewport to repaint after items have been added.
            if self.plot_canvas.widget:
                self.plot_canvas.widget.update()

    def _clear_data_cache(self):
        self._data_cache.clear()
        self._average_cache.clear()
        self._processed_cache.clear()
        self._cache_dirty = False

    def _mark_cache_dirty(self):
        self._cache_dirty = True

    def _remove_selected_average_plots(self):
        for cid, item in self.plot_canvas.selected_average_plot_items.items():
            try:
                self.plot_canvas.channel_plots[cid].removeItem(item)
            except Exception as e:
                log.debug(f"Could not remove average plot for channel {cid}: {e}")
        self.plot_canvas.selected_average_plot_items.clear()

    def update_plot_pens(self):  # noqa: C901
        """Update plot pens, grid visibility, and scatter markers when customization preferences change."""
        # Prevent re-entrant calls
        if getattr(self, "_is_updating_pens", False):
            return

        if not self.current_recording or not self.plot_canvas.channel_plots:
            return

        self._is_updating_pens = True
        try:
            from synaptipy.shared.plot_customization import (
                get_average_pen,
                get_grid_pen,
                get_scatter_pen_and_brush,
                get_scatter_size,
                get_scatter_symbol,
                get_single_trial_pen,
                is_grid_enabled,
            )

            # Get pens once (100% opaque when Explorer is in single-trial view)
            avg_pen = get_average_pen()
            is_single_view = self.current_plot_mode == self.PlotMode.CYCLE_SINGLE
            trial_pen = get_single_trial_pen(force_opaque=is_single_view)
            grid_on = is_grid_enabled()
            grid_pen = get_grid_pen()
            grid_alpha = (
                (grid_pen.color().alpha() / 255.0) if (grid_pen is not None and hasattr(grid_pen, "color")) else 0.3
            )

            # Update grid visibility on all plots
            for plot_widget in self.plot_canvas.channel_plots.values():
                if plot_widget is None:
                    continue
                try:
                    if grid_on and grid_pen is not None:
                        plot_widget.showGrid(x=True, y=True, alpha=grid_alpha)
                    else:
                        plot_widget.showGrid(x=False, y=False)
                except Exception as e:
                    log.debug(f"Could not update grid on plot: {e}")

            # Update existing plot item pens
            for cid, items in self.plot_canvas.channel_plot_data_items.items():
                if not items:
                    continue

                plot_widget = self.plot_canvas.channel_plots.get(cid)
                if not plot_widget or not plot_widget.isVisible():
                    continue

                for item in items:
                    try:
                        item_name = None
                        if hasattr(item, "opts") and isinstance(item.opts, dict):
                            item_name = item.opts.get("name")
                        if item_name is None and hasattr(item, "name"):
                            item_name = item.name()
                        if item_name in ("Average", "Global Average"):
                            item.setPen(avg_pen)
                        else:
                            item.setPen(trial_pen)
                    except Exception as e:
                        log.debug(f"Could not update pen for plot item: {e}")

            # Update live-analysis scatter markers
            if hasattr(self, "active_scatter_items") and self.active_scatter_items:
                s_pen, s_brush = get_scatter_pen_and_brush()
                s_size = get_scatter_size()
                s_sym = get_scatter_symbol()
                for scatter in self.active_scatter_items.values():
                    try:
                        scatter.setPen(s_pen)
                        scatter.setBrush(s_brush)
                        scatter.setSize(s_size)
                        scatter.setSymbol(s_sym)
                    except Exception as e:
                        log.debug(f"Could not update scatter marker style: {e}")

            # Single repaint after all pens updated
            if self.plot_canvas.widget:
                self.plot_canvas.widget.update()

        except Exception as e:
            log.warning(f"Failed to update plot pens: {e}")
        finally:
            self._is_updating_pens = False

    # --- Interaction Logic (Zoom/Scroll) ---
    # Need to reimplement _calculate_new_range, _apply_x_zoom, etc.
    # Basically copying the logic from the snippets I read.

    # ...

    # --- Event Handlers ---
    def _on_recording_changed_from_session(self, recording):
        if recording is None:
            self.current_recording = None
            self._update_all_ui_state()
            return
        if recording != self.current_recording:
            # Reconstruct the virtual path for the loaded recording to fix analysis set additions on startup
            protocol = getattr(recording, "imported_protocol_label", None)
            if isinstance(protocol, str) and protocol and "::" not in str(recording.source_file):
                self.current_loaded_path = Path(f"{recording.source_file}::{protocol}")
            else:
                self.current_loaded_path = recording.source_file

            self._display_recording(recording)

    def _on_analysis_items_changed_from_session(self, items):
        self._analysis_items = items
        self.analysis_set_label.setText(f"Analysis Set: {len(items)} items")
        self._update_all_ui_state()

    def _on_file_context_changed(self, file_list: List[Path], current_index: int):
        """Handle file context updates from SessionManager (e.g. from Open File dialog)."""
        log.debug(f"ExplorerTab received file context update: {len(file_list)} files, index {current_index}")
        self.file_list = file_list
        self.current_file_index = current_index
        self._update_all_ui_state()

    def _on_file_load_error(self, error: Exception, filepath: Path):
        """Handle errors during file loading."""
        self._is_loading = False
        overlay = getattr(self, "loading_overlay", None)
        if overlay is not None:
            try:
                overlay.hide()
            except Exception:
                pass
        self.status_bar.showMessage(f"Error loading {filepath.name}", 5000)

        if isinstance(error, tuple) and len(error) == 3:
            error_msg = str(error[1])
        else:
            error_msg = str(error)

        log.error(f"File load error: {error_msg}")

        # Special Handling for Unit Error (Safety Check)
        if "Critical Safety: Sampling Rate" in error_msg and "dangerously low" in error_msg:
            reply = QtWidgets.QMessageBox.question(
                self,
                "Ambiguous Units Detected",
                "The sampling rate is < 100Hz.\n\n"
                "This often means the file was recorded in kHz but read as Hz.\n"
                "Do you want to auto-convert it to Hz (multiply by 1000)?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
                QtWidgets.QMessageBox.StandardButton.Yes,
            )

            if reply == QtWidgets.QMessageBox.StandardButton.Yes:
                log.info(f"User requested Unit Correction for {filepath.name}")
                if hasattr(self, "_loading_dialog") and self._loading_dialog:
                    self._loading_dialog.close()
                    self._loading_dialog = None
                # Re-trigger load with force_units=True while preserving sibling navigation
                QtCore.QTimer.singleShot(
                    100,
                    lambda: self.load_recording_data(
                        filepath,
                        file_list=self.file_list,
                        selected_index=self.current_file_index,
                        force_units=True,
                    ),
                )
                return

        QtWidgets.QMessageBox.critical(
            self, "Load Error", f"Failed to load file:\n{filepath.name}\n\nError: {error_msg}"
        )

    def _finalize_loading_state(self):
        self._is_loading = False
        if hasattr(self, "_loading_dialog") and self._loading_dialog:
            self._loading_dialog.close()
            self._loading_dialog = None
        pending = getattr(self, "_queued_load_args", None)
        if pending is not None and not getattr(self, "_is_closing", False):
            self._queued_load_args = None
            QtCore.QTimer.singleShot(0, lambda args=pending: self.load_recording_data(*args))

    def _update_all_ui_state(self):
        # Update Config Panel - show global analysis marks, not display-only selection
        self._update_global_avg_label()
        self._update_manual_selection_button_state()

        # Update Toolbar
        self.toolbar.update_file_nav(self.current_file_index, len(self.file_list))
        self.toolbar.update_trial_nav(self.current_trial_index, self.max_trials_current_recording)
        self.toolbar.set_trial_nav_enabled(
            self.current_recording is not None and self.current_plot_mode == self.PlotMode.CYCLE_SINGLE
        )

        # Analysis Buttons
        self.add_analysis_btn.setEnabled(self.current_recording is not None)
        self.clear_analysis_btn.setEnabled(bool(self._analysis_items))
        # Avg button: requires >= 2 files selected in the project tree
        n_project_files = 0
        if hasattr(self.sidebar, "get_selected_project_files"):
            n_project_files = len(self.sidebar.get_selected_project_files())
        self.avg_add_analysis_btn.setEnabled(n_project_files >= 2)
        self.add_marked_trials_btn.setEnabled(bool(self.global_manual_trials))
        self.protocol_map_btn.setEnabled(self.current_recording is not None)

        # Preprocessing state
        # Can enable/disable based on recording presence
        self.preprocessing_widget.setEnabled(self.current_recording is not None)

    # --- Placeholders for remaining logic ---
    def _add_selection_to_analysis_set(self):  # noqa: C901
        """Add current file or batch selection from project tree to analysis set."""
        files_to_add = []

        # 1. Check if there are selections in the project tree
        if hasattr(self.sidebar, "get_selected_project_files"):
            files = self.sidebar.get_selected_project_files()
            if files:
                for f in files:
                    item = {
                        "path": f,
                        "target_type": "Recording",
                        "trial_index": None,
                        "recording_ref": None,  # Will be loaded during analysis if None
                    }
                    # If this is the currently loaded recording, use its reference
                    if self.current_recording and self.current_recording.source_file == f:
                        item["recording_ref"] = self.current_recording
                    files_to_add.append(item)

        # 2. Add current recording if no batch selection
        if not files_to_add and hasattr(self, "current_loaded_path") and self.current_recording:
            item = {
                "path": self.current_loaded_path,
                "target_type": "Recording",
                "trial_index": None,
                "recording_ref": self.current_recording,
            }
            files_to_add.append(item)

        if not files_to_add:
            self.status_bar.showMessage("No files selected to add.", 3000)
            return

        added_count = 0
        for item in files_to_add:
            # Check if already present to avoid duplicates
            is_duplicate = any(
                a.get("path") == item["path"] and a.get("target_type") == item["target_type"]
                for a in self._analysis_items
            )
            if not is_duplicate:
                self._analysis_items.append(item)
                added_count += 1

        self._update_analysis_set_display()

        if self.session_manager:
            self.session_manager.selected_analysis_items = self._analysis_items[:]

        if added_count > 0:
            self.status_bar.showMessage(f"Added {added_count} items to Analysis Set", 3000)
        else:
            self.status_bar.showMessage("Selected items were already in the Analysis Set.", 3000)

        self._update_all_ui_state()

    def _add_marked_trials_to_analysis_set(self) -> None:
        """Add each manually-marked trial to the Analysis Set as a Current Trial item.

        Reads ``global_manual_trials`` (populated by the 'Mark Current Trial' button)
        and creates one ``target_type='Current Trial'`` analysis item per entry, with
        the file path and specific ``trial_index`` preserved.

        When Cross-File Average is later computed in the Analyser tab,
        ``extract_per_file_trace`` will use each item's own ``trial_index`` rather
        than the global trial-selection string, so mixed selections like
        trial 3 from file A and trial 7 from file B are handled correctly.
        """
        if not self.global_manual_trials:
            self.status_bar.showMessage("No trials marked - use 'Mark Current Trial' first.", 3000)
            return

        added_count = 0
        for mt in self.global_manual_trials:
            item: dict = {
                "path": mt["path"],
                "target_type": "Current Trial",
                "trial_index": mt["trial_index"],
                "recording_ref": None,
            }
            is_duplicate = any(
                a.get("path") == item["path"]
                and a.get("target_type") == "Current Trial"
                and a.get("trial_index") == item["trial_index"]
                for a in self._analysis_items
            )
            if not is_duplicate:
                self._analysis_items.append(item)
                added_count += 1

        total_marks = len(self.global_manual_trials)
        if added_count > 0:
            # Remove the newly-added items from global_manual_trials so that
            # clicking "Add Marked Trials to Set" again doesn't produce spurious
            # "already in set" messages.  Marks that were skipped (duplicates) are
            # also cleared so the user starts fresh for the next batch.
            self.global_manual_trials.clear()
            self._update_global_avg_label()

        self._update_analysis_set_display()
        if self.session_manager:
            self.session_manager.selected_analysis_items = self._analysis_items[:]
        if added_count > 0:
            self.status_bar.showMessage(f"Added {added_count} trial(s) to Analysis Set.", 3000)
        else:
            self.status_bar.showMessage(
                f"All {total_marks} marked trial(s) already in Analysis Set - "
                "mark different trials with 'Mark Current Trial' first.",
                5000,
            )
        self._update_all_ui_state()

    def _open_protocol_map(self):
        """Open the recording-level protocol map without interrupting plotting."""
        if not self.current_recording:
            return
        from synaptipy.application.gui.dialogs.protocol_map_dialog import ProtocolMapDialog

        dialog = ProtocolMapDialog(self.current_recording, self.current_trial_index, self)
        dialog.exec()
        count = len(self.current_recording.protocol_map.assignments)
        self.status_bar.showMessage(f"Protocol map: {count} assignment(s) saved for this recording.", 3000)

    def _add_cross_file_average_to_analysis_set(self):  # noqa: C901
        """Average selected trial(s) across project-tree files and add to the Analysis Set.

        Reads the trial selection from the config panel (free-text range input).
        Calls :func:`~synaptipy.core.analysis.cross_file_utils.build_averaged_recording`
        to compute the grand average across all files selected in the Project Tree,
        then stores the resulting synthetic :class:`~synaptipy.core.data_model.Recording`
        as a ``MultifileAverage`` item in the Analysis Set.
        """
        from synaptipy.core.analysis.cross_file_utils import (
            _make_mfa_label,
            build_averaged_recording,
        )
        from synaptipy.shared.utils import parse_trial_selection_string

        # 1. Collect selected files from the project tree
        files: list = []
        if hasattr(self.sidebar, "get_selected_project_files"):
            files = self.sidebar.get_selected_project_files()
        if len(files) < 2:
            QtWidgets.QMessageBox.information(
                self,
                "Select Files",
                "Please select at least 2 files in the Project Tree to compute a cross-file average.",
            )
            return

        # 2. Determine trial indices
        selection_text = self.config_panel.trial_selection_input.text().strip()
        if selection_text and self.current_recording:
            ch0 = next(iter(self.current_recording.channels.values()), None)
            n_trials = ch0.num_trials if ch0 else 0
            if n_trials > 0:
                parsed = parse_trial_selection_string(selection_text, n_trials)
                trial_indices = sorted(parsed) if parsed else [0]
            else:
                trial_indices = [0]
        elif self.selected_trial_indices:
            trial_indices = sorted(self.selected_trial_indices)
        else:
            trial_indices = [0]

        # 3. Group files by protocol to ensure we don't mix different protocols in the average
        from collections import defaultdict

        protocol_groups = defaultdict(list)

        for f in sorted(files):
            path_str = str(f)
            if "::" in path_str:
                _, protocol = path_str.split("::", 1)
                protocol_groups[protocol].append(f)
            else:
                protos = self.neo_adapter.get_file_protocols(f)
                if protos and len(protos) >= 1:
                    for p in protos:
                        protocol_groups[p].append(Path(f"{f}::{p}"))
                else:
                    protocol_groups["__no_protocol__"].append(f)

        added_any = False
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        self.status_bar.showMessage("Computing cross-file averages...", 0)

        try:
            for protocol, group_files in protocol_groups.items():
                if len(group_files) < 2:
                    continue

                items = [{"path": f, "target_type": "Recording"} for f in group_files]

                # 4. Derive display label
                base_label = _make_mfa_label(group_files)
                display_label = f"{base_label} [{protocol}]" if protocol != "__no_protocol__" else base_label

                # 5. Check for duplicate label
                is_duplicate = any(
                    a.get("display_label") == display_label and a.get("target_type") == "MultifileAverage"
                    for a in self._analysis_items
                )
                if is_duplicate:
                    self.status_bar.showMessage(f"'{display_label}' is already in the Analysis Set.", 3000)
                    continue

                # 6. Compute the average
                try:
                    averaged_rec = build_averaged_recording(
                        items=items,
                        trial_indices=trial_indices,
                        neo_adapter=self.neo_adapter,
                        label=display_label,
                    )
                except Exception as exc:
                    log.error("Cross-file average failed for %s: %s", display_label, exc, exc_info=True)
                    averaged_rec = None

                if averaged_rec is None:
                    QtWidgets.QMessageBox.warning(
                        self,
                        "Average Failed",
                        f"Could not compute cross-file average for {display_label}. Check that the selected files share "  # noqa: E501
                        "compatible channels and that the trial index is valid for all files.",
                    )
                    continue

                # 7. Add to analysis set
                mfa_item = {
                    "path": averaged_rec.source_file,
                    "target_type": "MultifileAverage",
                    "trial_index": None,
                    "recording_ref": averaged_rec,
                    "display_label": display_label,
                    "source_files": [str(f) for f in group_files],
                    "trial_indices": trial_indices,
                }
                self._analysis_items.append(mfa_item)
                added_any = True

        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

        if not added_any:
            if len(files) < 2:
                self.status_bar.showMessage("Not enough files to average.", 4000)
            else:
                self.status_bar.showMessage("No new cross-file averages added.", 4000)
            return

        self._update_analysis_set_display()

        if self.session_manager:
            self.session_manager.selected_analysis_items = self._analysis_items[:]

        n_files = len(files)
        self.status_bar.showMessage(
            f"Added cross-file averages ({n_files} files, trials {trial_indices}) to Analysis Set.",
            5000,
        )
        self._update_all_ui_state()

    def _clear_analysis_set(self):
        if not self._analysis_items:
            return
        confirm = QtWidgets.QMessageBox.question(
            self,
            "Confirm Clear",
            f"Clear all {len(self._analysis_items)} items from the analysis set?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if confirm == QtWidgets.QMessageBox.StandardButton.Yes:
            self._analysis_items = []
            log.debug("Analysis set cleared.")
            self._update_analysis_set_display()

            if self.session_manager:
                self.session_manager.selected_analysis_items = []

            self._update_all_ui_state()

    def _update_analysis_set_display(self):
        count = len(self._analysis_items)
        self.analysis_set_label.setText(f"Analysis Set: {count} item{'s' if count != 1 else ''}")
        if count > 0:
            tooltip_text = "Analysis Set Items:\n"
            items_to_show = 15
            for i, item in enumerate(self._analysis_items):
                if i >= items_to_show:
                    tooltip_text += f"... ({count - items_to_show} more)"
                    break
                target = item["target_type"]
                if target == "MultifileAverage":
                    display = item.get("display_label", item["path"].name)
                elif target == "Current Trial" and item.get("trial_index") is not None:
                    display = f"{item['path'].name} (Trial {item['trial_index'] + 1})"
                else:
                    display = item["path"].name
                tooltip_text += f"- {display} [{target}]\n"
            self.analysis_set_label.setToolTip(tooltip_text.strip())
        else:
            self.analysis_set_label.setToolTip("Analysis set is empty.")

    def _prev_file_folder(self):
        """Navigate to the previous file, debounced to avoid rapid teardown loops."""
        if self.current_file_index > 0:
            new_index = self.current_file_index - 1
            self._pending_nav_target = (
                self.file_list[new_index],
                self.file_list,
                new_index,
            )
            self._file_nav_timer.start()  # restart coalesces rapid clicks

    def _next_file_folder(self):
        """Navigate to the next file, debounced to avoid rapid teardown loops."""
        if self.current_file_index < len(self.file_list) - 1:
            new_index = self.current_file_index + 1
            self._pending_nav_target = (
                self.file_list[new_index],
                self.file_list,
                new_index,
            )
            self._file_nav_timer.start()  # restart coalesces rapid clicks

    @staticmethod
    def _view_ranges_match(vb, xrange_tuple: tuple, yrange_tuple: tuple) -> bool:
        cur_x, cur_y = vb.viewRange()
        return (
            abs(cur_x[0] - xrange_tuple[0]) <= 1e-9
            and abs(cur_x[1] - xrange_tuple[1]) <= 1e-9
            and abs(cur_y[0] - yrange_tuple[0]) <= 1e-9
            and abs(cur_y[1] - yrange_tuple[1]) <= 1e-9
        )

    def _explorer_set_xy_ranges_with_y_autoscale(
        self,
        plot: pg.PlotItem,
        xrange_tuple: tuple,
        yrange_tuple: tuple,
        preserve_manual_y: bool = False,
    ) -> None:
        """Apply explicit X/Y ranges, keeping manual Y if locked or letting Y track visible X."""
        vb = plot.getViewBox()
        if vb and preserve_manual_y and self._view_ranges_match(vb, xrange_tuple, yrange_tuple):
            vb._synaptipy_manual_y = True
            vb.enableAutoRange(x=False, y=False)
            return
        if vb:
            vb.enableAutoRange(x=False, y=False)
        plot.setXRange(xrange_tuple[0], xrange_tuple[1], padding=0)
        plot.setYRange(yrange_tuple[0], yrange_tuple[1], padding=0)
        if vb:
            if preserve_manual_y:
                vb._synaptipy_manual_y = True
                vb.enableAutoRange(x=False, y=False)
            else:
                self.plot_canvas.apply_explorer_y_follow_visible_x(vb)
                try:
                    vb.updateAutoRange()
                except Exception:
                    pass

    def _execute_pending_file_nav(self):
        """Slot called by the debounce timer: load the last-requested file."""
        if self._pending_nav_target is None:
            return
        filepath, file_list, index = self._pending_nav_target
        self._pending_nav_target = None
        self.load_recording_data(
            filepath,
            file_list,
            index,
            preserve_state=True,
        )

    def _prev_trial(self):
        if self.current_trial_index > 0:
            was_live = self._live_analysis_enabled or bool(self.active_scatter_items)
            self._clear_active_scatter_items()
            self.current_trial_index -= 1
            self._update_plot()
            self._update_all_ui_state()
            self._update_trial_quality_metrics()
            if was_live:
                self._request_live_analysis()

    def _next_trial(self):
        if self.current_trial_index < self.max_trials_current_recording - 1:
            was_live = self._live_analysis_enabled or bool(self.active_scatter_items)
            self._clear_active_scatter_items()
            self.current_trial_index += 1
            self._update_plot()
            self._update_all_ui_state()
            self._update_trial_quality_metrics()
            if was_live:
                self._request_live_analysis()

    def _reset_view(self):
        """Reset plot ranges to base ranges and reset UI controls."""
        # Restore base_y_ranges to the snapshot taken at load/preprocessing time
        # so that dynamic expansion (caused by panning outside the initial range)
        # does not permanently change what "Reset View" shows.
        if self._initial_base_y_ranges:
            self.base_y_ranges = dict(self._initial_base_y_ranges)

        # Block x/y range signal cascade while setting ranges on XLinked plots.
        prev = self._updating_viewranges
        self._updating_viewranges = True
        try:
            base_x = self.base_x_range

            # Collect ViewBoxes and block X-link propagation *before* setting
            # any ranges.  pyqtgraph's linkedViewChanged recalculates the
            # linked view's X range from screen-geometry pixel offsets (see
            # ViewBox.linkedViewChanged → "line them up" branch).  For
            # vertically stacked multi-channel plots this can shift the X
            # origin away from 0 when the ViewBoxes have even a 1-pixel
            # difference in position or width during the initial layout pass.
            viewboxes = []
            for cid, plot in self.plot_canvas.channel_plots.items():
                vb = plot.getViewBox()
                if vb:
                    vb.blockLink(True)
                    viewboxes.append(vb)

            for cid, plot in self.plot_canvas.channel_plots.items():
                base_y = self.base_y_ranges.get(cid)
                if not (base_x and base_y and plot.isVisible()):
                    continue
                self._explorer_set_xy_ranges_with_y_autoscale(plot, base_x, base_y)

            # Unblock links now that all ranges are consistent.
            for vb in viewboxes:
                vb.blockLink(False)
        finally:
            self._updating_viewranges = prev

        self._reset_zoom_scroll_controls()
        # After sliders are reset to defaults, sync per-channel Y sliders to the
        # actual ViewBox Y ranges (vb.updateAutoRange() may have set them to a
        # different value during the reset with _updating_viewranges=True).
        self._sync_y_sliders_from_view()

    def _reset_zoom_scroll_controls(self):
        """Reset all zoom sliders and scrollbars to their default positions."""
        # Reset X Controls
        if hasattr(self, "toolbar") and hasattr(self.toolbar, "x_zoom_slider"):
            self.toolbar.x_zoom_slider.blockSignals(True)
            self.toolbar.x_zoom_slider.setValue(self.toolbar.SLIDER_DEFAULT_VALUE)
            self.toolbar.x_zoom_slider.blockSignals(False)

        if hasattr(self, "x_scrollbar"):
            self.x_scrollbar.blockSignals(True)
            self.x_scrollbar.setValue(5000)
            self.x_scrollbar.blockSignals(False)

        # Reset Y Controls
        if hasattr(self, "y_controls"):
            if hasattr(self.y_controls, "global_y_slider"):
                self.y_controls.global_y_slider.blockSignals(True)
                self.y_controls.global_y_slider.setValue(self.y_controls.SLIDER_DEFAULT_VALUE)
                self.y_controls.global_y_slider.blockSignals(False)

            self.y_controls.set_global_scrollbar(self.y_controls.SCROLLBAR_MAX_RANGE // 2)

            for cid, slider in self.y_controls.individual_y_sliders.items():
                slider.blockSignals(True)
                slider.setValue(self.y_controls.SLIDER_DEFAULT_VALUE)
                slider.blockSignals(False)

            for cid, sb in self.y_controls.individual_y_scrollbars.items():
                sb.blockSignals(True)
                sb.setValue(self.y_controls.SCROLLBAR_MAX_RANGE // 2)
                sb.blockSignals(False)

    def _sync_y_sliders_from_view(self) -> None:
        """Sync per-channel Y zoom sliders and scrollbars to the actual ViewBox Y ranges.

        Called after ``_reset_view`` to reconcile slider positions with the Y ranges
        that ``vb.updateAutoRange()`` may have set while ``_updating_viewranges`` was
        ``True`` (and therefore bypassed the normal ``_on_vb_y_range_changed`` path).
        """
        for cid, plot in self.plot_canvas.channel_plots.items():
            if not plot.isVisible():
                continue
            vb = plot.getViewBox()
            if vb is None:
                continue
            base_range = self.base_y_ranges.get(cid)
            if not base_range:
                continue
            try:
                y_range = vb.viewRange()[1]
                if y_range and len(y_range) == 2:
                    z, s = self._calculate_controls_from_range(y_range[0], y_range[1], base_range[0], base_range[1])
                    y_slider = self.y_controls.individual_y_sliders.get(cid)
                    if y_slider is not None:
                        y_slider.blockSignals(True)
                        y_slider.setValue(z)
                        y_slider.blockSignals(False)
                    y_sb = self.y_controls.individual_y_scrollbars.get(cid)
                    if y_sb is not None:
                        y_sb.blockSignals(True)
                        y_sb.setValue(s)
                        y_sb.blockSignals(False)
            except Exception:
                pass

    # ... Implement Zoom/Scroll applying ...
    # --- Interaction Logic (Zoom/Scroll) ---

    def _calculate_visible_range(
        self, total_min, total_max, zoom_val, scroll_val, zoom_min=0, zoom_max=1000, scroll_max=10000
    ):
        """
        Calculates the new min/max range based on zoom slider and scrollbar values.
        Zoom: 0 (Wide) -> 1000 (Narrow). Exponential scale (Apple-like feel).
        Scroll: 0 -> 10000 (Relative position of center)
        """
        total_span = total_max - total_min
        if total_span <= 0:
            return total_min, total_max

        # 1. Calculate Visible Span using Exponential Scaling
        # We want to map slider [0, 1000] to ratio [1.0, 1e-6]
        # ratio = (min_ratio) ** normalized_slider

        # Normalize slider to 0..1
        if zoom_max == zoom_min:
            norm_slider = 0
        else:
            norm_slider = (zoom_val - zoom_min) / (zoom_max - zoom_min)

        # Target minimum ratio (1e-6 = 1ppm, allows zooming to ~10 samples in 10s @ 100kHz)
        min_ratio = 1e-6

        # Exponential mapping: ratio = min_ratio ^ norm_slider
        # However, to be "Apple-like", high numbers of slider should be SMALL ratio.
        # At slider=0, norm=0, ratio=1 (Full view)
        # At slider=1000, norm=1, ratio=1e-6 (Micro view)
        ratio = min_ratio**norm_slider

        visible_span = total_span * ratio

        # 2. Calculate Center based on Scroll
        # Scroll 0 => center at start + half_view
        # Scroll max => center at end - half_view

        # Allowable center range:
        min_center = total_min + visible_span / 2
        max_center = total_max - visible_span / 2

        if min_center > max_center:  # Zoomed out fully or more (should happen at ratio=1)
            center = (total_min + total_max) / 2
        else:
            scroll_ratio = scroll_val / scroll_max
            center = min_center + (max_center - min_center) * scroll_ratio

        new_min = center - visible_span / 2
        new_max = center + visible_span / 2

        # Clamp to bounds to prevent floating point drift outside valid range
        if new_min < total_min:
            diff = total_min - new_min
            new_min += diff
            new_max += diff
        if new_max > total_max:
            diff = new_max - total_max
            new_min -= diff
            new_max -= diff

        return new_min, new_max

    def _calculate_controls_from_range(
        self, current_min, current_max, total_min, total_max, zoom_min=0, zoom_max=1000, scroll_max=10000
    ):
        """
        Reverse calculation: Range -> Zoom/Scroll values.
        Syncs sliders when user uses Mouse Zoom/Pan (Rectangle).
        """
        total_span = total_max - total_min
        current_span = current_max - current_min

        if total_span <= 0:
            return zoom_min, scroll_max // 2

        # 1. Zoom
        ratio = current_span / total_span
        # Clamp ratio
        min_ratio = 1e-6
        ratio = max(min_ratio, min(1.0, ratio))

        # Inverse of ratio = min_ratio ** norm_slider
        # log(ratio) = norm_slider * log(min_ratio)
        # norm_slider = log(ratio) / log(min_ratio)
        import math

        try:
            norm_slider = math.log(ratio) / math.log(min_ratio)
        except ValueError:
            norm_slider = 0

        zoom_val = zoom_min + norm_slider * (zoom_max - zoom_min)
        zoom_val = int(round(zoom_val))
        zoom_val = max(zoom_min, min(zoom_max, zoom_val))

        # 2. Scroll
        center = (current_min + current_max) / 2
        visible_span = current_span

        min_center = total_min + visible_span / 2
        max_center = total_max - visible_span / 2

        if max_center <= min_center:
            scroll_val = scroll_max // 2
        else:
            scroll_ratio = (center - min_center) / (max_center - min_center)
            scroll_val = int(scroll_ratio * scroll_max)
            scroll_val = max(0, min(scroll_max, scroll_val))

        return zoom_val, scroll_val

    # --- Preprocessing Logic ---
    def _handle_preprocessing_request(self, settings: Dict[str, Any]):  # noqa: C901
        """
        Handle signal from PreprocessingWidget.
        Updates the SignalProcessingPipeline and triggers re-draw.
        Supports multiple filters - same filter type replaces, different types accumulate.
        """
        if not self.current_recording:
            QtWidgets.QMessageBox.warning(self, "No Data", "No recording loaded.")
            return

        # Store settings for UI state tracking - merge with existing
        step_type = settings.get("type")
        if self._active_preprocessing_settings is None:
            self._active_preprocessing_settings = {}

        # Store in slot format (reference, baseline, filters dict keyed by method)
        if step_type == "reference":
            ref_method = str(settings.get("method") or settings.get("mode") or "").strip().lower()
            if ref_method in ("", "none") or not settings.get("reference_file"):
                self._active_preprocessing_settings.pop("reference", None)
            else:
                self._active_preprocessing_settings["reference"] = dict(settings)
            self._rebuild_pipeline_from_settings()
        elif step_type == "baseline":
            if settings.get("method") == "none":
                self._active_preprocessing_settings.pop("baseline", None)
                self.pipeline.remove_step_by_type("baseline")
            else:
                self._active_preprocessing_settings["baseline"] = settings
                # Pipeline: remove old baseline, add new
                self.pipeline.remove_step_by_type("baseline")
                self.pipeline.add_step(settings)
        elif step_type == "filter":
            filter_method = settings.get("method", "unknown")
            if "filters" not in self._active_preprocessing_settings:
                self._active_preprocessing_settings["filters"] = {}
            # Same filter method replaces old one
            self._active_preprocessing_settings["filters"][filter_method] = settings
            # Pipeline: rebuild from all filters to ensure correct order
            self._rebuild_pipeline_from_settings()

        if (
            not self._active_preprocessing_settings.get("reference")
            and not self._active_preprocessing_settings.get("baseline")
            and not self._active_preprocessing_settings.get("filters")
        ):
            self._active_preprocessing_settings = None

        # Notify SessionManager with full accumulated preprocessing state (not just single step)
        import copy

        self._syncing_session_preprocessing = True
        try:
            self.session_manager.preprocessing_settings = (
                copy.deepcopy(self._active_preprocessing_settings) if self._active_preprocessing_settings else None
            )
        finally:
            self._syncing_session_preprocessing = False

        # Trigger update
        self.preprocessing_widget.set_processing_state(True)
        try:
            self._update_plot()
            # Recalculate base Y ranges from current view to fix scroll range
            self._recalculate_base_y_ranges_from_view()
            # Update the reset snapshot so Reset View uses post-preprocessing extents.
            self._initial_base_y_ranges = dict(self.base_y_ranges)
        finally:
            self.preprocessing_widget.set_processing_state(False)
            self.status_bar.showMessage("Applied preprocessing settings via Pipeline.", 3000)

    def _rebuild_pipeline_from_settings(self):
        """Rebuild pipeline from current slot-based settings."""
        self.pipeline.clear()
        if self._active_preprocessing_settings:
            # Baseline first
            if "baseline" in self._active_preprocessing_settings:
                self.pipeline.add_step(self._active_preprocessing_settings["baseline"])
            # Then all filters in sorted order
            if "filters" in self._active_preprocessing_settings:
                for method in sorted(self._active_preprocessing_settings["filters"].keys()):
                    self.pipeline.add_step(self._active_preprocessing_settings["filters"][method])

    def _handle_preprocessing_reset(self):
        """Reset all preprocessing and revert to raw data."""
        self._processed_cache.clear()
        if hasattr(self, "_sweep_lru_cache"):
            self._sweep_lru_cache.clear()
        self._cache_dirty = True
        self._active_preprocessing_settings = None  # Clear slot-based settings
        self.pipeline.clear()  # Clear pipeline
        self.preprocessing_widget.reset_ui()

        # Notify SessionManager
        self._syncing_session_preprocessing = True
        try:
            self.session_manager.preprocessing_settings = None
        finally:
            self._syncing_session_preprocessing = False

        self._update_plot()

        # Auto-range to fit raw data using calculated base ranges
        # (avoids per-plot autoRange() which fires sigXRangeChanged without
        # the _updating_viewranges guard -> re-entrant cascade -> SIGBUS)
        self._calculate_base_ranges()
        self._reset_view()

    @QtCore.Slot(object)
    def _on_session_preprocessing_changed(self, settings: Optional[Dict[str, Any]]) -> None:
        """Synchronize ExplorerTab preprocessing state when updated from AnalyserTab or session restore."""
        if getattr(self, "_syncing_session_preprocessing", False) or getattr(self, "_is_closing", False):
            return
        import copy

        self._processed_cache.clear()
        if hasattr(self, "_sweep_lru_cache"):
            self._sweep_lru_cache.clear()
        self._cache_dirty = True
        self._active_preprocessing_settings = (
            copy.deepcopy(settings) if isinstance(settings, dict) and settings else None
        )
        self._rebuild_pipeline_from_settings()
        if hasattr(self, "preprocessing_widget") and self.preprocessing_widget is not None:
            if hasattr(self.preprocessing_widget, "sync_from_settings"):
                self.preprocessing_widget.sync_from_settings(self._active_preprocessing_settings)
            elif self._active_preprocessing_settings is None:
                self.preprocessing_widget.reset_ui()
        if self.current_recording is not None:
            self._update_plot()
            self._recalculate_base_y_ranges_from_view()
            self._initial_base_y_ranges = dict(self.base_y_ranges)

        self.status_bar.showMessage("Preprocessing reset to raw data.", 3000)

    # --- X-Axis Logic ---

    def _apply_x_zoom(self, value):
        if self._updating_viewranges or not self.base_x_range:
            return
        self._updating_viewranges = True
        try:
            scroll_val = self.x_scrollbar.value()
            new_min, new_max = self._calculate_visible_range(
                self.base_x_range[0], self.base_x_range[1], value, scroll_val
            )

            # Apply to all plots (X-Linked anyway, but be explicit)
            for plot in self.plot_canvas.channel_plots.values():
                plot.setXRange(new_min, new_max, padding=0)
            self._schedule_lod_refresh()
        finally:
            self._updating_viewranges = False

    def _on_x_scrollbar_changed(self, value):
        if self._updating_viewranges or not self.base_x_range:
            return
        self._updating_viewranges = True
        try:
            zoom_val = self.toolbar.x_zoom_slider.value()
            new_min, new_max = self._calculate_visible_range(
                self.base_x_range[0], self.base_x_range[1], zoom_val, value
            )

            for plot in self.plot_canvas.channel_plots.values():
                plot.setXRange(new_min, new_max, padding=0)
            self._schedule_lod_refresh()
        finally:
            self._updating_viewranges = False

    def _on_vb_x_range_changed(self, chan_id, new_range):
        if self._updating_viewranges or not self.base_x_range:
            return
        self._schedule_lod_refresh()

        # Avoid rapid updates
        self._updating_viewranges = True
        try:
            # Derived from ViewBox
            cmin, cmax = new_range
            tmin, tmax = self.base_x_range

            # Avoid division by zero
            total_span = tmax - tmin
            if total_span <= 0:
                total_span = 1

            # 1. Update Sliders/Scrollbars values
            z, s = self._calculate_controls_from_range(cmin, cmax, tmin, tmax)

            # Block signals to prevent loop
            self.toolbar.x_zoom_slider.blockSignals(True)
            self.toolbar.x_zoom_slider.setValue(z)
            self.toolbar.x_zoom_slider.blockSignals(False)

            self.x_scrollbar.blockSignals(True)
            self.x_scrollbar.setValue(s)

            # 2. Update Page Step (Handle Size)
            current_span = cmax - cmin
            ratio = max(0.0, min(1.0, current_span / total_span))
            page_step = int(ratio * 10000)
            if page_step < 1:
                page_step = 1
            self.x_scrollbar.setPageStep(page_step)

            self.x_scrollbar.blockSignals(False)

        except Exception as e:
            log.error(f"Error updating X controls: {e}")
        finally:
            self._updating_viewranges = False

    # --- Y-Axis Logic ---

    def _apply_global_y_zoom(self, value):
        if self._updating_viewranges:
            return
        self._updating_viewranges = True
        try:
            global_scroll_val = self.y_controls.global_y_scrollbar.value()

            # Apply to ALL visible channels, preserving each channel's own scroll position
            for cid, base_range in self.base_y_ranges.items():
                if not base_range:
                    continue

                plot = self.plot_canvas.get_plot(cid)
                if not plot or not plot.isVisible():
                    continue

                # Use the channel's individual scrollbar if available; fall back to global
                sb = self.y_controls.individual_y_scrollbars.get(cid)
                scroll_val = sb.value() if sb is not None else global_scroll_val

                new_min, new_max = self._calculate_visible_range(base_range[0], base_range[1], value, scroll_val)
                vb = plot.getViewBox()
                if vb:
                    vb._synaptipy_manual_y = True
                    vb.enableAutoRange(y=False)
                plot.setYRange(new_min, new_max, padding=0)
                # Do NOT overwrite individual scrollbar - preserve each channel's scroll offset

        finally:
            self._updating_viewranges = False

    def _apply_global_y_scroll(self, value):
        if self._updating_viewranges:
            return
        self._updating_viewranges = True
        try:
            zoom_val = self.y_controls.global_y_slider.value()
            # Silence excessive logging or only log if changed significantly
            # log.debug(f"Applying Global Y Scroll: val={value}, zoom={zoom_val}")

            for cid, base_range in self.base_y_ranges.items():
                if not base_range:
                    continue
                plot = self.plot_canvas.get_plot(cid)
                if not plot or not plot.isVisible():
                    continue

                new_min, new_max = self._calculate_visible_range(base_range[0], base_range[1], zoom_val, value)
                vb = plot.getViewBox()
                if vb:
                    vb._synaptipy_manual_y = True
                    vb.enableAutoRange(y=False)
                plot.setYRange(new_min, new_max, padding=0)
                self.y_controls.set_individual_scrollbar(cid, value)

        finally:
            self._updating_viewranges = False

    def _apply_channel_y_zoom(self, cid, val):
        if self._updating_viewranges:
            return

        # If locked, this shouldn't happen usually, but if it does, maybe redirect to global?
        if self.y_controls.y_lock_checkbox.isChecked():
            # If logic allows changing individual while locked, we should probably update global
            self.y_controls.global_y_slider.setValue(val)
            return

        self._updating_viewranges = True
        try:
            base_range = self.base_y_ranges.get(cid)
            if not base_range:
                return

            # We need the current scroll for this channel
            # Accessing via y_controls private dict is slightly dirty, but we can assume we track it?
            # Or read from current view?
            # Better: read from the individual scrollbar
            sb = self.y_controls.individual_y_scrollbars.get(cid)
            scroll_val = sb.value() if sb else 5000

            new_min, new_max = self._calculate_visible_range(base_range[0], base_range[1], val, scroll_val)
            plot = self.plot_canvas.get_plot(cid)
            if plot:
                vb = plot.getViewBox()
                if vb:
                    vb._synaptipy_manual_y = True
                    vb.enableAutoRange(y=False)
                plot.setYRange(new_min, new_max, padding=0)

        finally:
            self._updating_viewranges = False

    def _apply_channel_y_scroll(self, cid, val):
        if self._updating_viewranges:
            return

        if self.y_controls.y_lock_checkbox.isChecked():
            self.y_controls.set_global_scrollbar(val)  # Trigger global
            return

        self._updating_viewranges = True
        try:
            base_range = self.base_y_ranges.get(cid)
            if not base_range:
                return

            # Get Zoom
            sl = self.y_controls.individual_y_sliders.get(cid)
            zoom_val = sl.value() if sl else 1

            new_min, new_max = self._calculate_visible_range(base_range[0], base_range[1], zoom_val, val)
            plot = self.plot_canvas.get_plot(cid)
            if plot:
                vb = plot.getViewBox()
                if vb:
                    vb._synaptipy_manual_y = True
                    vb.enableAutoRange(y=False)
                plot.setYRange(new_min, new_max, padding=0)

        finally:
            self._updating_viewranges = False

    def _on_vb_y_range_changed(self, chan_id, new_range):  # noqa: C901
        if self._updating_viewranges:
            return
        self._updating_viewranges = True
        try:
            base_range = self.base_y_ranges.get(chan_id)
            if not base_range:
                return

            tmin, tmax = base_range
            cmin, cmax = new_range

            # --- Dynamic Range Expansion ---
            # If the user pans outside the initial "Base Range" (calculated from Trial 0),
            # we must expand the base range to encompass the new view.
            # Otherwise, scroll ratio calculations clamp to 0 or 1, locking the view.
            expanded = False
            if cmin < tmin:
                tmin = cmin
                expanded = True
            if cmax > tmax:
                tmax = cmax
                expanded = True

            if expanded:
                self.base_y_ranges[chan_id] = (tmin, tmax)
                # Note: We don't trigger a full re-calc of everything, just update the reference.
            # -------------------------------

            # Avoid division by zero
            total_span = tmax - tmin
            if total_span <= 0:
                total_span = 1

            z, s = self._calculate_controls_from_range(cmin, cmax, tmin, tmax)

            # Update Individual Controls
            # We need to access YControls methods to set these without triggering signals if possible
            # But here we want to update the UI
            self.y_controls.set_individual_scrollbar(chan_id, s)

            # Also sync the individual Y zoom slider so manual Y adjustments start
            # from the correct zoom level (Y auto-range can tighten/widen the view
            # when X is scrolled; without this the slider would read "full zoom out"
            # while the view is actually zoomed in, causing a jump on first interaction).
            y_slider = self.y_controls.individual_y_sliders.get(chan_id)
            if y_slider is not None:
                y_slider.blockSignals(True)
                y_slider.setValue(z)
                y_slider.blockSignals(False)

            # Update Page Step (Handle Size) for individual scrollbar?
            current_span = cmax - cmin
            ratio = max(0.0, min(1.0, current_span / total_span))
            page_step = int(ratio * 10000)
            if page_step < 1:
                page_step = 1

            sb = self.y_controls.individual_y_scrollbars.get(chan_id)
            if sb:
                sb.setPageStep(page_step)

            # If Locked, update Global too?
            if self.y_controls.y_lock_checkbox.isChecked():
                self.y_controls.set_global_scrollbar(s)
                self.y_controls.global_y_scrollbar.setPageStep(page_step)

                self.y_controls.global_y_slider.blockSignals(True)
                self.y_controls.global_y_slider.setValue(z)
                self.y_controls.global_y_slider.blockSignals(False)

                # And update other plots?
                # Yes, if locked, changing one view should update others.
                # However, calling set_global_scrollbar/slider might not trigger the update
                # because we blocked signals or because we are in _updating_viewranges
                # We need to explicitly sync others if we want "Pan on Plot A moves Plot B"

                for other_cid, other_base in self.base_y_ranges.items():
                    if other_cid == chan_id:
                        continue
                    other_plot = self.plot_canvas.get_plot(other_cid)
                    if other_plot and other_plot.isVisible():
                        # Preserve each channel's own independent Y-center: fetch
                        # the other channel's current scrollbar value instead of
                        # broadcasting the source channel's scroll position (s).
                        other_sb = self.y_controls.individual_y_scrollbars.get(other_cid)
                        other_s = other_sb.value() if other_sb is not None else s
                        nm, nM = self._calculate_visible_range(other_base[0], other_base[1], z, other_s)
                        other_plot.setYRange(nm, nM, padding=0)
                        # Update their individual scrollbars (unchanged: they already hold other_s)
                        if other_sb is not None:
                            other_sb.setPageStep(page_step)

        except Exception as e:
            log.warning(f"Error syncing Y range: {e}")

        finally:
            self._updating_viewranges = False

    def _on_y_lock_changed(self, locked):
        # When locking, force alignment to global settings?
        if locked:
            self._apply_global_y_zoom(self.y_controls.global_y_slider.value())

    def _save_plot(self):
        """Save the current plot to an image file with custom dialog."""
        if not self.current_recording:
            return

        from synaptipy.application.gui.dialogs.plot_export_dialog import PlotExportDialog

        dialog = PlotExportDialog(self)
        if dialog.exec():
            settings = dialog.get_settings()
            fmt = settings["format"]
            dpi = settings["dpi"]

            # Default filename
            default_name = f"plot_{self.current_recording.source_file.stem}.{fmt}"
            filename, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save Plot", str(Path.home() / default_name), f"Images (*.{fmt})"
            )

            if filename:
                from synaptipy.shared.plot_exporter import PlotExporter

                # Provide context for export
                export_config = {
                    "plot_mode": self.current_plot_mode,
                    "current_trial_index": self.current_trial_index,
                    "selected_trial_indices": self.selected_trial_indices,
                    "show_average": self.config_panel.show_avg_btn.isChecked(),
                }

                exporter = PlotExporter(
                    recording=self.current_recording,
                    plot_canvas_widget=self.plot_canvas.widget,
                    plot_canvas_wrapper=self.plot_canvas,
                    config=export_config,
                )

                try:
                    exporter.export(filename, fmt, dpi)
                    self.status_bar.showMessage(f"Plot saved to {filename}", 3000)
                except Exception as e:
                    self.status_bar.showMessage(f"Error saving plot: {e}", 3000)

    def _on_trial_selection_requested(self, selection_text: str):
        if not self.current_recording:
            return

        # Use first channel as reference for trial count
        ch0 = next(iter(self.current_recording.channels.values()), None)
        num_trials = getattr(ch0, "num_trials", 0) if ch0 else 0

        self.selected_trial_indices.clear()

        if num_trials > 0 and selection_text:
            from synaptipy.shared.utils import parse_trial_selection_string

            parsed = parse_trial_selection_string(selection_text, num_trials)
            self.selected_trial_indices = parsed

            if not self.selected_trial_indices:
                log.warning("Invalid trial selection string or no matching trials.")
                self.status_bar.showMessage("Invalid trial selection string.", 3000)

        # Always store string for restoration
        self._current_trial_selection_params = selection_text

        # Propagate text back to UI if we restored this programmatically
        if self.config_panel.trial_selection_input.text() != selection_text:
            self.config_panel.trial_selection_input.blockSignals(True)
            self.config_panel.trial_selection_input.setText(selection_text if selection_text else "")
            self.config_panel.trial_selection_input.blockSignals(False)

        # Remove forced mode swap - user prefers to cycle while building an average.
        self._update_plot()
        self._update_all_ui_state()

    def _on_trial_selection_reset_requested(self):
        """Reset trial selection to show all (raw data)."""
        self.selected_trial_indices.clear()  # Empty means all
        self._current_trial_selection_params = None  # Clear params
        if hasattr(self, "config_panel") and hasattr(self.config_panel, "trial_selection_input"):
            was_blocked = self.config_panel.trial_selection_input.blockSignals(True)
            self.config_panel.trial_selection_input.clear()
            self.config_panel.trial_selection_input.blockSignals(was_blocked)
        log.info("Reset trial filtering: All trials selected.")
        self._update_plot()
        self._update_all_ui_state()

    def _on_interleaved_selection_requested(self, gap: int, start_index: int):
        """Select every Nth trial (step = gap + 1) starting at start_index.

        gap=0  -> step=1 (all trials)
        gap=1  -> step=2 (every 2nd trial)
        gap=4  -> step=5 (every 5th trial, e.g. 5 interleaved stim locations)
        """
        if not self.current_recording:
            return

        ch0 = next(iter(self.current_recording.channels.values()), None)
        num_trials = getattr(ch0, "num_trials", 0) if ch0 else 0

        step = max(1, gap + 1)
        if start_index < 0:
            start_index = 0

        self.selected_trial_indices = set(range(num_trials)[start_index::step])
        log.info(
            "Interleaved trial selection: start=%d, gap=%d, step=%d -> %d trials selected.",
            start_index,
            gap,
            step,
            len(self.selected_trial_indices),
        )

        # Store as free-text string so state-preservation round-trips correctly
        sorted_indices = sorted(self.selected_trial_indices)
        self._current_trial_selection_params = ",".join(str(i) for i in sorted_indices)

        self._update_plot()
        self._update_all_ui_state()

    def _toggle_select_current_trial(self):
        if not self.current_recording:
            return

        rec_path = getattr(self, "current_loaded_path", None) or self.current_recording.source_file
        idx = self.current_trial_index

        # Check if already in global set
        existing_idx = None
        for i, item in enumerate(self.global_manual_trials):
            if item["path"] == rec_path and item["trial_index"] == idx:
                existing_idx = i
                break

        if existing_idx is not None:
            # Remove it
            self.global_manual_trials.pop(existing_idx)
        else:
            # Add it: extract raw data for all plotted channels
            raw_traces = {}
            time_vectors = {}
            for cid, channel in self.current_recording.channels.items():
                d = channel.get_data(idx)
                t = channel.get_relative_time_vector(idx)
                if d is not None and t is not None:
                    raw_traces[cid] = d
                    time_vectors[cid] = t

            if raw_traces:
                self.global_manual_trials.append(
                    {"path": rec_path, "trial_index": idx, "raw_traces": raw_traces, "time_vectors": time_vectors}
                )

        self._update_global_avg_label()
        self._update_all_ui_state()

        # Update plot if the global average is currently being shown
        if self.config_panel.show_avg_btn.isChecked():
            self._update_plot()

    def _update_manual_selection_button_state(self):
        """Sync manual trial button visual state using virtual-protocol-aware path."""
        if not hasattr(self, "config_panel") or not hasattr(self.config_panel, "select_trial_btn"):
            return
        if not self.current_recording:
            self.config_panel.select_trial_btn.setProperty("trialMarked", False)
            return
        rec_path = getattr(self, "current_loaded_path", None) or self.current_recording.source_file
        idx = self.current_trial_index
        is_marked = any(
            item.get("path") == rec_path and item.get("trial_index") == idx for item in self.global_manual_trials
        )
        self.config_panel.select_trial_btn.setProperty("trialMarked", is_marked)

    def _clear_avg_selection(self):
        self.global_manual_trials.clear()
        self._update_global_avg_label()
        self._update_all_ui_state()

        if self.config_panel.show_avg_btn.isChecked():
            self.config_panel.show_avg_btn.setChecked(False)  # Triggers update_plot
        else:
            self._update_plot()

    def _update_global_avg_label(self):
        if not self.global_manual_trials:
            self.config_panel.selected_label.setText("Selected: None")
            return

        from collections import defaultdict

        file_map = defaultdict(list)
        for item in self.global_manual_trials:
            item_path = item["path"]
            path_str = str(item_path)
            if "::" in path_str:
                base_str, proto_str = path_str.split("::", 1)
                label_key = f"{Path(base_str).stem}::{proto_str}"
            else:
                label_key = item_path.stem
            file_map[label_key].append(item["trial_index"])

        parts = []
        for fname, indices in file_map.items():
            idx_str = ", ".join(map(str, sorted(indices)))
            parts.append(f"{fname} ({idx_str})")

        self.config_panel.selected_label.setText("Selected: " + "; ".join(parts))

    def _toggle_plot_selected_average(self, show):
        # Logic to show/hide overlay
        self._update_plot()

    def _on_plot_mode_changed(self, mode):
        was_live = self._live_analysis_enabled or bool(self.active_scatter_items)
        self._clear_active_scatter_items()
        self.current_plot_mode = mode
        if hasattr(self, "config_panel") and hasattr(self.config_panel, "_update_visibility"):
            self.config_panel._update_visibility(mode)
        self._update_plot()
        self._update_all_ui_state()
        if was_live and mode == self.PlotMode.CYCLE_SINGLE:
            self._request_live_analysis()

    def _on_channel_visibility_changed(self, chan_id, visible):
        # Use the canvas helper which also collapses/expands the grid row so
        # that hidden channels do not leave a blank white space in the layout.
        if self._is_rebuilding:
            return
        self.plot_canvas.set_channel_visible(chan_id, visible)
        self._update_plot()

    def _auto_select_trials(self):
        # Auto-selection disabled to preserve default view (Show All).
        return

    def _update_trial_quality_metrics(self):
        """Update trial quality metrics display from current channel and trial."""
        if not self.current_recording or not self.current_recording.channels:
            self.config_panel.update_trial_quality_metrics(None, 0)
            return

        # Use the first visible channel for metrics
        first_channel = None
        for cid, channel in self.current_recording.channels.items():
            if cid in self.config_panel.channel_checkboxes:
                cb = self.config_panel.channel_checkboxes[cid]
                if cb.isChecked():
                    first_channel = channel
                    break

        if not first_channel:
            first_channel = list(self.current_recording.channels.values())[0]

        self.config_panel.update_trial_quality_metrics(first_channel, self.current_trial_index)
