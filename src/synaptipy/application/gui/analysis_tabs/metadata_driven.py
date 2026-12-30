# src/synaptipy/application/gui/analysis_tabs/metadata_driven.py
# -*- coding: utf-8 -*-
"""
Generic Analysis Tab that generates its UI from metadata.

This module provides a generic implementation of BaseAnalysisTab that can
adapt to any registered analysis function by reading its metadata (ui_params)
from the AnalysisRegistry.  It also provides built-in support for:

* **method_selector**: switching between multiple registered analysis functions
  within a single tab (e.g. Event Detection methods).
* **Interactive event markers**: click-to-remove, Ctrl+click-to-add scatter
  points for manual curation of detected events.
* **Draggable threshold lines**: horizontal lines synced with a parameter widget.
* **Popup plots**: secondary plot windows for I-V curves, phase-plane loops, etc.
* **Result-aware h-lines**: horizontal lines positioned by result dict keys.
"""

import inspect
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from synaptipy.application.gui.analysis_tabs.base import AnalysisNotConfigured, BaseAnalysisTab
from synaptipy.application.headless.execution import remap_window_sliced_metrics
from synaptipy.core.analysis.contracts import PER_EVENT_COLUMN_SPECS
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.data_model import Channel
from synaptipy.shared.plot_customization import get_hv_line_pen, get_scatter_pen_and_brush
from synaptipy.shared.styling import style_button

log = logging.getLogger(__name__)

_NAN_BATCH_MIN_SEGMENTS: int = 16


def _concat_nan_segments(segments: List[Tuple[np.ndarray, np.ndarray]]) -> Tuple[np.ndarray, np.ndarray]:
    """Concatenate ``(x, y)`` overlay segments with single NaN separators for ``connect='finite'`` rendering."""
    if not segments:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
    lengths = [min(len(tx), len(ty)) for tx, ty in segments]
    total = sum(lengths) + max(0, len(segments) - 1)
    if total <= 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
    x_out = np.full(total, np.nan, dtype=np.float64)
    y_out = np.full(total, np.nan, dtype=np.float64)
    pos = 0
    for (tx, ty), seg_len in zip(segments, lengths):
        if seg_len > 0:
            x_out[pos : pos + seg_len] = tx[:seg_len]
            y_out[pos : pos + seg_len] = ty[:seg_len]
        pos += seg_len + 1
    return x_out, y_out


class MetadataDrivenAnalysisTab(BaseAnalysisTab):
    """
    A generic analysis tab that builds its UI entirely from AnalysisRegistry
    metadata.  Supports single-analysis and multi-method-selector modes.
    """

    def __init__(self, analysis_name: str, neo_adapter, settings_ref=None, parent=None):
        """
        Initialize the metadata-driven tab.

        Args:
            analysis_name: The name of the registered analysis function.
            neo_adapter: NeoAdapter instance.
            settings_ref: QSettings reference.
            parent: Parent widget.
        """
        self.analysis_name = analysis_name
        self.metadata = AnalysisRegistry.get_metadata(analysis_name)
        # Stable module-level identity - never overwritten by method-selector switching.
        self._module_name: str = analysis_name
        self._module_metadata: Dict[str, Any] = AnalysisRegistry.get_metadata(analysis_name)
        self.param_widgets: Dict[str, QtWidgets.QWidget] = {}
        self._popup_windows = []
        self._interactive_regions = {}
        self._syncing_regions = False
        self._region_mode_combo: Optional[QtWidgets.QComboBox] = None

        # --- Method selector state (populated from metadata "method_selector") ---
        self._method_map: Dict[str, str] = {}  # display_label -> registry_name
        self.method_combobox: Optional[QtWidgets.QComboBox] = None

        # --- Secondary channel selector (for TTL/trigger channels) ---
        self._secondary_channel_combobox: Optional[QtWidgets.QComboBox] = None
        self._secondary_channel_param_name: Optional[str] = None

        # --- Interactive region spinbox tracking: start_key -> end_key ---
        self._region_spinbox_keys: Dict[str, str] = {}
        self._custom_interactive_region: Optional[pg.LinearRegionItem] = None
        self._custom_interactive_regions: List[pg.LinearRegionItem] = []
        self._interactive_region_created: bool = False

        # --- Interactive event-marker state ---
        self._current_event_indices: List[int] = []
        self._event_markers_item: Optional[pg.ScatterPlotItem] = None
        self._event_count_text_item: Optional[pg.TextItem] = None
        self._detected_event_amplitudes: Dict[int, float] = {}
        self._detector_uses_signed_amplitudes: bool = False
        self._artifact_curve_item: Optional[pg.PlotCurveItem] = None

        # --- Draggable threshold line ---
        self._threshold_line: Optional[pg.InfiniteLine] = None

        # --- Result h-lines & dynamic overlays ---
        self._result_hlines: Dict[str, pg.InfiniteLine] = {}
        self._dynamic_plot_items: List[Any] = []
        self._overlay_label_offsets: Dict[str, Tuple[float, float]] = {}

        # --- Popup plot handles (keyed per sub-method + plot title) ---
        self._popup_plot: Optional[pg.PlotItem] = None
        self._popup_curves: Dict[str, Any] = {}
        self._popup_plots_by_method: Dict[str, Any] = {}
        self._method_param_cache: Dict[str, Dict[str, Any]] = {}
        self._active_method_label: Optional[str] = None
        self._cached_ion_activation_fit: Optional[Tuple[float, float]] = None
        self._ctrl_click_connected: bool = False
        self._last_message_state: tuple = ([], [])

        super().__init__(neo_adapter, settings_ref, parent)
        from synaptipy.shared.theme_manager import get_theme_signals

        get_theme_signals().theme_changed.connect(self._on_theme_changed)
        self._setup_ui()
        self._setup_interactive_regions()
        # Module-level aggregator entries have no ui_params of their own;
        # immediately prime the first sub-analysis so the tab is non-blank.
        if self._method_map and not self.metadata.get("ui_params"):
            self._on_method_selector_changed()

    @property
    def response_region(self):
        """
        Plot region used for response/baseline window analyses (interactive
        LinearRegionItems or the green restrict-analysis region from the base tab).
        """
        interactive = getattr(self, "_interactive_regions", None) or {}
        for key in ("response_start", "response_start_s", "baseline_start", "baseline_start_s"):
            region = interactive.get(key)
            if region is not None:
                return region
        if interactive:
            return next(iter(interactive.values()))
        if getattr(self, "_custom_interactive_region", None) is not None:
            return self._custom_interactive_region
        return getattr(self, "analysis_region", None)

    def _trace_package_ready(self, data: Any) -> bool:
        """True if *data* is the plot trace dict (``data`` / ``time`` arrays) used by core analysis."""
        if not isinstance(data, dict):
            return False
        arr = data.get("data")
        tim = data.get("time")
        if arr is None or tim is None:
            return False
        try:
            if len(arr) == 0 or len(tim) == 0:
                return False
        except TypeError:
            return False
        return True

    def get_registry_name(self) -> str:
        # Always return the original module/aggregator name, not the active sub-method.
        return self._module_name

    def get_display_name(self) -> str:
        # Use the module-level label, which is stable across method-selector changes.
        return self._module_metadata.get("label", self._module_name.replace("_", " ").title())

    def get_covered_analysis_names(self) -> List[str]:
        """Return all registry names this tab covers (including method selector alternatives)."""
        names = [self._module_name]
        names.extend(self._method_map.values())
        return list(set(names))

    def _setup_ui(self):
        """Setup the UI components dynamically based on metadata."""
        main_layout = QtWidgets.QHBoxLayout(self)

        # --- Create Splitter ---
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        main_layout.addWidget(splitter)

        # --- Left Control Panel (wrapped in scroll area for small screens) ---
        self._left_scroll_area = QtWidgets.QScrollArea()
        scroll_area = self._left_scroll_area
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setMinimumWidth(340)

        control_panel = QtWidgets.QWidget()
        control_layout = QtWidgets.QVBoxLayout(control_panel)
        control_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        # Global controls container (will be populated by AnalyserTab)
        self.global_controls_layout = QtWidgets.QVBoxLayout()
        control_layout.addLayout(self.global_controls_layout)

        # Channel Selection & Data Source (Standard for all tabs)
        self._setup_data_selection_ui(control_layout)

        self.protocol_readiness_label = QtWidgets.QLabel("Protocol: signal-only / not reviewed")
        self.protocol_readiness_label.setWordWrap(True)
        self.protocol_readiness_label.setToolTip(
            "Protocol readiness is resolved from the Protocol Map in Explorer. "
            "Signal-only analyses can run without recorded protocol data."
        )
        control_layout.addWidget(self.protocol_readiness_label)

        # --- Preprocessing Widget ---
        # Explicitly place it here (after Data Source, before Params)
        if self.preprocessing_widget:
            control_layout.addWidget(self.preprocessing_widget)
            self.preprocessing_widget.setVisible(True)

        # Parameters Group
        params_group = QtWidgets.QGroupBox("Parameters")
        self._params_group = params_group
        # Use a VBoxLayout for the group to stack permanent and generated layouts
        params_group_layout = QtWidgets.QVBoxLayout(params_group)

        # 1. Permanent/Custom Controls Layout (Hook for subclasses)
        self.permanent_params_layout = QtWidgets.QFormLayout()
        params_group_layout.addLayout(self.permanent_params_layout)

        # Separator (Optional)
        line = QtWidgets.QFrame()
        line.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        line.setFrameShadow(QtWidgets.QFrame.Shadow.Sunken)
        params_group_layout.addWidget(line)

        # 2. Generated Parameters Layout
        self.generated_params_layout = QtWidgets.QFormLayout()
        params_group_layout.addLayout(self.generated_params_layout)

        # Use ParameterWidgetGenerator on the GENERATED layout
        from synaptipy.application.gui.ui_generator import ParameterWidgetGenerator

        self.param_generator = ParameterWidgetGenerator(self.generated_params_layout)

        ui_params = self.metadata.get("ui_params", [])
        self.param_generator.generate_widgets(ui_params, self._on_param_changed)

        # Hook for subclasses to add extra controls (e.g. Method Selector)
        # We pass the PERMANENT params layout so they are NOT deleted by generator updates
        self._setup_additional_controls(self.permanent_params_layout)

        # 3. Reset Button
        reset_btn = QtWidgets.QPushButton("Reset Parameters")
        reset_btn.setToolTip("Reset all parameters to default values")
        reset_btn.clicked.connect(self.reset_parameters)
        params_group_layout.addWidget(reset_btn)

        control_layout.addWidget(params_group)

        # Results Group
        results_group = QtWidgets.QGroupBox("Results")
        self._results_group = results_group
        self._scroll_to_results_on_display: bool = False
        self.results_layout = QtWidgets.QFormLayout(results_group)
        self.results_labels: Dict[str, QtWidgets.QLabel] = {}

        # Errors and warnings the analysis reported about its own inputs.  These
        # must be visible next to the numbers: an evoked analysis that fell back
        # to a different stimulus source still produces a full results table, and
        # nothing in the numbers themselves says so.
        self.analysis_message_label = QtWidgets.QLabel("")
        self.analysis_message_label.setWordWrap(True)
        self.analysis_message_label.setVisible(False)
        self.results_layout.addRow(self.analysis_message_label)

        # We don't know the result keys ahead of time, so we'll add them dynamically
        # or we could add a text area for generic output
        # self.results_text = QtWidgets.QTextEdit()
        # self.results_text.setReadOnly(True)
        # self.results_text.setMaximumHeight(150)
        # self.results_layout.addRow(self.results_text)

        self.results_table = QtWidgets.QTableWidget()
        self.results_table.setColumnCount(2)
        self.results_table.setHorizontalHeaderLabels(["Metric", "Value"])
        self.results_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.results_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.results_table.verticalHeader().setVisible(False)
        self.results_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.results_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.results_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.results_table.setAlternatingRowColors(True)
        self.results_table.setMinimumHeight(220)
        self.results_layout.addRow(self.results_table)

        self.event_details_label = QtWidgets.QLabel("Per-Event Breakdown:")
        self.event_details_label.setVisible(False)
        self.results_layout.addRow(self.event_details_label)

        self.event_details_table = QtWidgets.QTableWidget()
        self.event_details_table.verticalHeader().setVisible(False)
        self.event_details_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.event_details_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.event_details_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.event_details_table.setAlternatingRowColors(True)
        self.event_details_table.setMinimumHeight(170)
        self.event_details_table.setMaximumHeight(240)
        self.event_details_table.setVisible(False)
        self.results_layout.addRow(self.event_details_table)

        self.save_separated_events_btn = QtWidgets.QPushButton("Save Separated Events && Trace...")
        self.save_separated_events_btn.setToolTip(
            "Export separate Synaptic Events (_events.csv), Spikes (_spikes.csv), Curves (_curves.csv), and cleaned "
            "spike-tail-subtracted + sharp-vertical-cut traces (_cleaned_trace.csv)."
        )
        self.save_separated_events_btn.clicked.connect(self._on_save_separated_events_clicked)
        self.save_separated_events_btn.setVisible(False)
        self.results_layout.addRow(self.save_separated_events_btn)

        control_layout.addWidget(results_group)

        # Status Label
        self.status_label = QtWidgets.QLabel("Ready")
        control_layout.addWidget(self.status_label)

        # Save Button
        self._setup_save_button(control_layout)

        # Accumulation UI
        self._setup_accumulation_ui(control_layout)

        control_layout.addStretch()

        # Set the control panel as the scroll area widget
        scroll_area.setWidget(control_panel)

        # Add scroll area to splitter (instead of control_panel directly)
        splitter.addWidget(scroll_area)

        # --- Right Plot Area ---
        plot_container = QtWidgets.QWidget()
        plot_layout = QtWidgets.QVBoxLayout(plot_container)
        self._setup_plot_area(plot_layout, stretch_factor=0)  # Stretch handled by splitter
        splitter.addWidget(plot_container)

        # Set Splitter Sizes (1/3 Left, 2/3 Right) and prevent collapsing panels to 0 px
        self._main_splitter = splitter
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([395, 845])

        # Basic plot setup
        if self.plot_widget:
            self._setup_custom_plot_items()

    def reset_parameters(self):
        """Reset generated parameters to defaults defined in metadata."""
        self._method_param_cache.pop(self.analysis_name, None)
        if self.plot_widget:
            for reg in list(self._custom_interactive_regions):
                try:
                    if reg in self.plot_widget.items:
                        self.plot_widget.removeItem(reg)
                except RuntimeError:
                    pass
        self._custom_interactive_regions.clear()
        self._custom_interactive_region = None
        self._interactive_region_created = False
        if hasattr(self, "param_generator") and self.metadata:
            ui_params = self.metadata.get("ui_params", [])
            # Re-generating widgets will reset them to defaults
            self.param_generator.generate_widgets(ui_params, self._on_param_changed)
            self._setup_interactive_regions()
            # Also notify any changes
            self._on_param_changed()

        # If subclass has custom logic for reset (e.g. RinTab logic), trigger it
        if hasattr(self, "_on_channel_changed"):
            # Re-apply mode logic
            self._on_channel_changed()

    def _setup_additional_controls(self, layout: QtWidgets.QFormLayout):
        """
        Auto-generate extra controls from metadata.

        Supports:
        * ``method_selector``: dict mapping display labels to registry names.
          Renders a QComboBox that switches the active analysis function and
          rebuilds the generated parameter widgets on each change.
        * ``requires_secondary_channel``: dict with ``param_name``, ``label``,
          and optional ``tooltip``.  Renders a channel selector combo that
          provides a secondary data channel (e.g. TTL/trigger) to the
          analysis function.
        """
        method_selector = self.metadata.get("method_selector")
        if method_selector and isinstance(method_selector, dict):
            self._method_map = dict(method_selector)  # copy

            self.method_combobox = QtWidgets.QComboBox()
            self.method_combobox.setSizeAdjustPolicy(
                QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            self.method_combobox.setMinimumContentsLength(8)
            self.method_combobox.addItems(list(self._method_map.keys()))
            self.method_combobox.setToolTip("Choose the analysis algorithm.")
            self.method_combobox.currentIndexChanged.connect(self._on_method_selector_changed)
            layout.addRow("Method:", self.method_combobox)

            # "Run" button (useful for event detection where auto-run may be slow)
            analyze_btn = QtWidgets.QPushButton("Run Analysis")
            analyze_btn.setToolTip("Run the analysis with current parameters")
            analyze_btn.clicked.connect(self._on_manual_run_clicked)
            style_button(analyze_btn, "primary")
            layout.addRow("", analyze_btn)

        elif self.metadata.get("run_button"):
            # Explicit opt-in: add a standalone Run Analysis button without a
            # method selector (used by slow/heavy analyses like deep-learning
            # event detectors where auto-run on every parameter change would be
            # unacceptably slow).
            analyze_btn = QtWidgets.QPushButton("Run Analysis")
            analyze_btn.setToolTip("Run the analysis with current parameters")
            analyze_btn.clicked.connect(self._on_manual_run_clicked)
            style_button(analyze_btn, "primary")
            layout.addRow("", analyze_btn)

        # --- Secondary channel selector (e.g. TTL channel for optogenetics) ---
        sec_chan = self.metadata.get("requires_secondary_channel")
        if sec_chan and isinstance(sec_chan, dict):
            self._secondary_channel_param_name = sec_chan.get("param_name", "secondary_data")
            label = sec_chan.get("label", "Secondary Channel:")
            tooltip = sec_chan.get("tooltip", "Select a secondary data channel.")

            self._secondary_channel_combobox = QtWidgets.QComboBox()
            self._secondary_channel_combobox.setToolTip(tooltip)
            self._secondary_channel_combobox.setEnabled(False)
            self._secondary_channel_combobox.currentIndexChanged.connect(self._on_param_changed)
            layout.addRow(label, self._secondary_channel_combobox)

        # --- Region selection mode (Interactive / Manual) ---
        # Always construct the combo so method_selector tabs can reveal/hide it dynamically
        # when switching between sub-analyses with and without paired start/end windows.
        region_param_names = [
            ("baseline_start", "baseline_end"),
            ("baseline_start_s", "baseline_end_s"),
            ("response_start", "response_end"),
            ("response_start_s", "response_end_s"),
            ("response_peak_start_s", "response_peak_end_s"),
            ("response_steady_start_s", "response_steady_start_s"),
            ("peak_window_start", "peak_window_end"),
            ("ss_window_start", "ss_window_end"),
            ("prepulse_start_s", "prepulse_end_s"),
            ("test_start_s", "test_end_s"),
            ("tail_start_s", "tail_end_s"),
            ("ramp_start_s", "ramp_end_s"),
            ("stim_start_time", "fit_duration"),
        ]
        ui_param_names = {p.get("name") for p in self.metadata.get("ui_params", [])}
        has_regions = any(s in ui_param_names and e in ui_param_names for s, e in region_param_names)
        self._region_mode_combo = QtWidgets.QComboBox()
        self._region_mode_combo.addItems(["Interactive", "Manual"])
        self._region_mode_combo.setToolTip(
            "Interactive: drag regions on the plot to set windows.\n"
            "Manual: type start/end values in the spinboxes directly."
        )
        self._region_mode_combo.currentIndexChanged.connect(self._on_region_mode_changed)
        layout.addRow("Region Mode:", self._region_mode_combo)
        try:
            layout.setRowVisible(self._region_mode_combo, has_regions)
        except RuntimeError:
            pass

    def _on_manual_run_clicked(self) -> None:
        """Mark manual Run Analysis click so the left side panel scrolls down to reveal Results."""
        self._scroll_to_results_on_display = True
        self._trigger_analysis()

    def _scroll_results_into_view_if_requested(self) -> None:
        """Smoothly reveal the Results group inside the single scrollable left side panel after manual runs."""
        if not getattr(self, "_scroll_to_results_on_display", False):
            return
        self._scroll_to_results_on_display = False
        scroll = getattr(self, "_left_scroll_area", None)
        target = getattr(self, "_results_group", None)
        if scroll is not None and target is not None:
            QtCore.QTimer.singleShot(0, lambda: scroll.ensureWidgetVisible(target, 0, 24))

    def _on_method_selector_changed(self):  # noqa: C901
        """Handle switching between analysis methods via the method combo box."""
        if not self.method_combobox:
            return
        display_label = self.method_combobox.currentText()
        registry_key = self._method_map.get(display_label)
        if not registry_key:
            return

        # Cache outgoing sub-method's parameter edits before rebuilding widgets
        if hasattr(self, "param_generator") and self.param_generator.widgets and self.analysis_name:
            try:
                self._method_param_cache[self.analysis_name] = dict(self.param_generator.gather_params())
            except Exception:
                pass

        log.debug(f"Switching analysis method to: {registry_key}")
        self.analysis_name = registry_key
        self._active_method_label = display_label
        self.metadata = AnalysisRegistry.get_metadata(registry_key)

        # Hide popup windows belonging to other sub-methods so stale I-V / RMP / F-I
        # popups never stay behind or receive incompatible curve updates.
        for p_key, p_entry in list(self._popup_plots_by_method.items()):
            if not p_key.startswith(f"{registry_key}:"):
                try:
                    p_entry[0].hide()
                except Exception:
                    pass
        self._popup_plot = None
        self._popup_curves = {}

        # Rebuild generated parameter widgets and restore cached values if available
        if hasattr(self, "param_generator"):
            ui_params = self.metadata.get("ui_params", [])
            self.param_generator.generate_widgets(ui_params, self._on_param_changed)
            cached = self._method_param_cache.get(registry_key, {})
            for k, val in cached.items():
                w = self.param_generator.widgets.get(k)
                if w is None or val is None:
                    continue
                blocked = w.blockSignals(True)
                try:
                    if isinstance(w, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
                        w.setValue(val)
                    elif isinstance(w, QtWidgets.QCheckBox):
                        w.setChecked(bool(val))
                    elif isinstance(w, QtWidgets.QComboBox):
                        idx = w.findText(str(val))
                        if idx >= 0:
                            w.setCurrentIndex(idx)
                    elif isinstance(w, QtWidgets.QLineEdit):
                        w.setText(str(val))
                except Exception:
                    pass
                finally:
                    w.blockSignals(blocked)

        # Remove previous method's persistent plot items & result h-lines, then set up new ones
        self._teardown_custom_plot_items()
        self._interactive_region_created = False
        self._setup_custom_plot_items()
        self._setup_interactive_regions()

        # Show/hide the secondary channel row based on the new sub-analysis metadata.
        if hasattr(self, "_secondary_channel_combobox") and self._secondary_channel_combobox is not None:
            sec_cfg = self.metadata.get("requires_secondary_channel")
            show_sec = bool(sec_cfg and isinstance(sec_cfg, dict))
            if show_sec:
                self._secondary_channel_param_name = sec_cfg.get("param_name", "secondary_data")
            try:
                if hasattr(self, "permanent_params_layout"):
                    self.permanent_params_layout.setRowVisible(self._secondary_channel_combobox, show_sec)
            except RuntimeError:
                pass

        # Clear previous results and disable Save until new analysis finishes
        self._last_analysis_result = None
        self._set_save_button_enabled(False)
        self._update_accumulation_ui_state()
        if self.results_table:
            self.results_table.setRowCount(0)
        self._clear_per_event_details_table()
        self._show_analysis_messages({})
        self._current_event_indices = []

        # Drop the previous method's dynamic overlays.
        self._clear_dynamic_plot_items()

        # Apply channel-aware defaults for the newly generated widgets, then
        # re-run so the tab shows results for the method that is now selected.
        self._sync_waveform_average_source_option()
        supported_units = tuple(self.metadata.get("supported_channel_units", ()))
        if supported_units and self._selected_item_recording and self.signal_channel_combobox:
            cur_ch = self._selected_item_recording.channels.get(self.signal_channel_combobox.currentData())
            if cur_ch is None or str(getattr(cur_ch, "units", "")) not in supported_units:
                for combo_idx in range(self.signal_channel_combobox.count()):
                    cid = self.signal_channel_combobox.itemData(combo_idx)
                    ch_obj = self._selected_item_recording.channels.get(cid)
                    if ch_obj is not None and str(getattr(ch_obj, "units", "")) in supported_units:
                        self.signal_channel_combobox.setCurrentIndex(combo_idx)
                        break

        self._update_parameter_visibility()
        self._sync_cached_activation_to_inactivation_widgets()
        if self._current_plot_data and self._analysis_debounce_timer and not self.metadata.get("run_button"):
            self._analysis_debounce_timer.start(self._debounce_delay_ms)

        # Scroll the left panel so the Parameters group is visible.
        QtCore.QTimer.singleShot(50, self._scroll_to_params)

    def _clear_dynamic_plot_items(self):
        """Remove the per-run overlay items from the main plot."""
        if not self.plot_widget:
            return
        for item in getattr(self, "_dynamic_plot_items", []):
            try:
                if item in self.plot_widget.items:
                    self.plot_widget.removeItem(item)
            except RuntimeError:
                continue
        if hasattr(self, "_dynamic_plot_items"):
            self._dynamic_plot_items.clear()

    def _scroll_to_params(self) -> None:
        """Scroll the left control panel to bring the Parameters group into view."""
        if hasattr(self, "_left_scroll_area") and hasattr(self, "_params_group"):
            self._left_scroll_area.ensureWidgetVisible(self._params_group)

    def _teardown_custom_plot_items(self):
        """Remove persistent plot items and result h-lines when switching methods."""
        if self.plot_widget:
            for item in (
                self._event_markers_item,
                self._event_count_text_item,
                self._threshold_line,
                self._artifact_curve_item,
                self._custom_interactive_region,
            ):
                if item is not None:
                    try:
                        if item in self.plot_widget.items:
                            self.plot_widget.removeItem(item)
                    except RuntimeError:
                        pass
            for reg in list(self._custom_interactive_regions):
                try:
                    if reg in self.plot_widget.items:
                        self.plot_widget.removeItem(reg)
                except RuntimeError:
                    pass
            for line in list(self._result_hlines.values()):
                try:
                    if line in self.plot_widget.items:
                        self.plot_widget.removeItem(line)
                except RuntimeError:
                    pass
        self._event_markers_item = None
        self._event_count_text_item = None
        self._detected_event_amplitudes.clear()
        self._detector_uses_signed_amplitudes = False
        self._threshold_line = None
        self._artifact_curve_item = None
        self._custom_interactive_region = None
        self._custom_interactive_regions.clear()
        self._interactive_region_created = False
        self._result_hlines.clear()
        self._overlay_label_offsets.clear()

    def _setup_custom_plot_items(self):
        """
        Create persistent plot items based on metadata ``plots`` list.

        Recognised persistent types (created once, updated per-analysis):
        * ``event_markers`` - interactive scatter (click remove / ctrl-click add)
        * ``threshold_line`` - draggable horizontal line synced w/ a param widget
        * ``artifact_overlay`` - curve item for artifact mask visualisation
        """
        if not self.plot_widget:
            return

        plots_meta = self.metadata.get("plots", [])

        for pcfg in plots_meta:
            ptype = pcfg.get("type")

            if ptype == "event_markers":
                s_pen, s_brush = get_scatter_pen_and_brush()
                self._event_markers_item = pg.ScatterPlotItem(size=10, pen=s_pen, brush=s_brush)
                self._event_markers_item._synaptipy_role = "scatter_markers"
                self.plot_widget.addItem(self._event_markers_item)
                self._event_markers_item.setVisible(False)
                self._event_markers_item.setZValue(100)
                self._event_markers_item.sigClicked.connect(self._on_event_marker_clicked)
                if not self._ctrl_click_connected and self.plot_widget.scene() is not None:
                    self.plot_widget.scene().sigMouseClicked.connect(self._on_plot_ctrl_clicked)
                    self._ctrl_click_connected = True

            elif ptype == "threshold_line":
                param_key = pcfg.get("param", "threshold")
                self._threshold_line = pg.InfiniteLine(angle=0, movable=True, pen=get_hv_line_pen())
                self._threshold_line._synaptipy_role = "hv_line"
                self._threshold_line.setVisible(False)
                self.plot_widget.addItem(self._threshold_line)
                self._threshold_line.setZValue(90)

                def _on_threshold_dragged(pk=param_key):
                    if self._threshold_line is None:
                        return
                    val = float(self._threshold_line.value())
                    base_med = getattr(self._threshold_line, "_synaptipy_baseline_median", None)
                    if base_med is not None and np.isfinite(float(base_med)):
                        val = abs(val - float(base_med))
                    if hasattr(self, "param_generator") and pk in self.param_generator.widgets:
                        w = self.param_generator.widgets[pk]
                        blocked = w.blockSignals(True)
                        if isinstance(w, QtWidgets.QDoubleSpinBox):
                            w.setValue(val)
                        w.blockSignals(blocked)
                        self._on_param_changed()

                self._threshold_line.sigPositionChangeFinished.connect(_on_threshold_dragged)

            elif ptype == "artifact_overlay":
                self._artifact_curve_item = pg.PlotCurveItem(pen=pg.mkPen(color=(60, 179, 113, 200), width=3))
                self.plot_widget.addItem(self._artifact_curve_item)
                self._artifact_curve_item.setVisible(False)
                self._artifact_curve_item.setZValue(80)

            elif ptype == "interactive_region":
                self._viz_interactive_region(pcfg)

    def _setup_interactive_regions(self):  # noqa: C901
        """Setup pg.LinearRegionItem for window parameters if they exist."""
        if not self.plot_widget:
            return

        # Clear old regions
        for region in self._interactive_regions.values():
            if region in self.plot_widget.items:
                self.plot_widget.removeItem(region)

        self._interactive_regions.clear()

        if not hasattr(self, "param_generator"):
            return

        widgets = self.param_generator.widgets

        # Helper to bind a region to start/end spinboxes
        def bind_region(start_key, end_key, color_tuple):
            if start_key in widgets and end_key in widgets:
                start_w = widgets[start_key]
                end_w = widgets[end_key]

                region = pg.LinearRegionItem(
                    values=[start_w.value(), end_w.value()],
                    brush=pg.mkBrush(*color_tuple, 50),
                    pen=pg.mkPen(*color_tuple, 200),
                )
                self.plot_widget.addItem(region)
                self._interactive_regions[start_key] = region

                def update_spinboxes():
                    if self._syncing_regions:
                        return
                    self._syncing_regions = True
                    try:
                        # If auto_detect_pulse is active, uncheck it when user manually drags a region
                        auto_w = widgets.get("auto_detect_pulse")
                        if isinstance(auto_w, QtWidgets.QCheckBox) and auto_w.isChecked():
                            b_auto = auto_w.blockSignals(True)
                            auto_w.setChecked(False)
                            auto_w.blockSignals(b_auto)
                        minX, maxX = region.getRegion()
                        start_w.setValue(minX)
                        end_w.setValue(maxX)
                    finally:
                        self._syncing_regions = False
                    self._on_param_changed()

                region.sigRegionChangeFinished.connect(update_spinboxes)

                def update_region():
                    if self._syncing_regions:
                        return
                    self._syncing_regions = True
                    region.setRegion([start_w.value(), end_w.value()])
                    self._syncing_regions = False

                start_w.valueChanged.connect(update_region)
                end_w.valueChanged.connect(update_region)

        # Track pairs so _apply_region_mode can enable/disable them
        self._region_spinbox_keys.clear()

        def bind_region_tracked(start_key, end_key, color_tuple):
            bind_region(start_key, end_key, color_tuple)
            if start_key in widgets and end_key in widgets:
                self._region_spinbox_keys[start_key] = end_key

        bind_region_tracked("baseline_start_s", "baseline_end_s", (0, 0, 255))
        bind_region_tracked("response_start_s", "response_end_s", (255, 0, 0))
        bind_region_tracked("response_peak_start_s", "response_peak_end_s", (255, 165, 0))  # Orange
        bind_region_tracked("response_steady_start_s", "response_steady_end_s", (0, 255, 0))  # Green

        # Also bind Rin-style param names (without _s suffix) and Sag Ratio windows
        bind_region_tracked("baseline_start", "baseline_end", (0, 0, 255))
        bind_region_tracked("response_start", "response_end", (255, 0, 0))
        bind_region_tracked("peak_window_start", "peak_window_end", (255, 165, 0))
        bind_region_tracked("ss_window_start", "ss_window_end", (0, 200, 80))
        bind_region_tracked("prepulse_start_s", "prepulse_end_s", (128, 0, 192))
        bind_region_tracked("test_start_s", "test_end_s", (255, 0, 0))
        bind_region_tracked("tail_start_s", "tail_end_s", (255, 140, 0))
        bind_region_tracked("ramp_start_s", "ramp_end_s", (220, 40, 40))
        self._bind_duration_interactive_region("stim_start_time", "fit_duration", (255, 140, 0))

        if self._region_mode_combo is not None and hasattr(self, "permanent_params_layout"):
            try:
                self.permanent_params_layout.setRowVisible(self._region_mode_combo, bool(self._region_spinbox_keys))
            except RuntimeError:
                pass

        # Apply region mode visibility
        self._apply_region_mode()

    def _bind_duration_interactive_region(
        self, start_key: str, dur_key: str, color_tuple: Tuple[int, int, int]
    ) -> None:
        """Bind a ``(start, duration)`` spinbox pair (e.g. Tau fit window) to a draggable LinearRegionItem."""
        if not self.plot_widget or not hasattr(self, "param_generator"):
            return
        widgets = self.param_generator.widgets
        if start_key not in widgets or dur_key not in widgets:
            return
        start_w = widgets[start_key]
        dur_w = widgets[dur_key]
        s_val = float(start_w.value())
        region = pg.LinearRegionItem(
            values=[s_val, s_val + max(1e-4, float(dur_w.value()))],
            brush=pg.mkBrush(*color_tuple, 50),
            pen=pg.mkPen(*color_tuple, 200),
        )
        self.plot_widget.addItem(region)
        self._interactive_regions[start_key] = region
        self._region_spinbox_keys[start_key] = dur_key

        def _update_spinboxes():
            if self._syncing_regions:
                return
            self._syncing_regions = True
            try:
                auto_w = widgets.get("auto_detect_pulse")
                if isinstance(auto_w, QtWidgets.QCheckBox) and auto_w.isChecked():
                    b_auto = auto_w.blockSignals(True)
                    auto_w.setChecked(False)
                    auto_w.blockSignals(b_auto)
                min_x, max_x = region.getRegion()
                start_w.setValue(min_x)
                dur_w.setValue(max(1e-4, max_x - min_x))
            finally:
                self._syncing_regions = False
            self._on_param_changed()

        def _update_region():
            if self._syncing_regions:
                return
            self._syncing_regions = True
            try:
                sv = float(start_w.value())
                region.setRegion([sv, sv + max(1e-4, float(dur_w.value()))])
            finally:
                self._syncing_regions = False

        region.sigRegionChangeFinished.connect(_update_spinboxes)
        start_w.valueChanged.connect(_update_region)
        dur_w.valueChanged.connect(_update_region)

    def _on_region_mode_changed(self, _index=None):
        """Toggle interactive region items visible/hidden."""
        self._apply_region_mode()
        self._on_param_changed()

    def _apply_region_mode(self):
        """Show/hide interactive region items and enable/disable paired spinboxes."""
        if not self._region_mode_combo:
            return
        interactive = self._region_mode_combo.currentText() == "Interactive"
        widgets = self.param_generator.widgets if hasattr(self, "param_generator") else {}
        for start_key, region in self._interactive_regions.items():
            w_start = widgets.get(start_key)
            param_visible = w_start is None or not w_start.isHidden()
            region.setVisible(interactive and param_visible)
        # In Interactive mode the draggable regions control the spinboxes,
        # so disable direct editing of them to avoid confusion.
        for start_key, end_key in self._region_spinbox_keys.items():
            for key in (start_key, end_key):
                w = widgets.get(key)
                if w is not None:
                    # QDoubleSpinBox: setReadOnly exists
                    if hasattr(w, "setReadOnly"):
                        w.setReadOnly(interactive)
                    else:
                        w.setEnabled(not interactive)

    # ------------------------------------------------------------------
    # Interactive event-marker helpers
    # ------------------------------------------------------------------

    def _ensure_custom_items_on_plot(self):
        """Re-add persistent plot items after ``plot_widget.clear()``."""
        if not self.plot_widget:
            return
        if self.analysis_region and self.restrict_analysis_checkbox and self.restrict_analysis_checkbox.isChecked():
            if self.analysis_region not in self.plot_widget.items:
                self.plot_widget.addItem(self.analysis_region)
            self.analysis_region.setVisible(True)
        if self._event_markers_item and self._event_markers_item not in self.plot_widget.items:
            self.plot_widget.addItem(self._event_markers_item)
            self._event_markers_item.setZValue(100)
        if self._event_count_text_item and self._event_count_text_item not in self.plot_widget.items:
            self.plot_widget.addItem(self._event_count_text_item)
            self._event_count_text_item.setZValue(105)
        if self._threshold_line and self._threshold_line not in self.plot_widget.items:
            self.plot_widget.addItem(self._threshold_line)
            self._threshold_line.setZValue(90)
        if self._artifact_curve_item and self._artifact_curve_item not in self.plot_widget.items:
            self.plot_widget.addItem(self._artifact_curve_item)
            self._artifact_curve_item.setZValue(80)
        if self._custom_interactive_region and self._custom_interactive_region not in self.plot_widget.items:
            self.plot_widget.addItem(self._custom_interactive_region)
        for reg in self._custom_interactive_regions:
            if reg not in self.plot_widget.items:
                self.plot_widget.addItem(reg)
        # Re-add any result h-lines
        for line in self._result_hlines.values():
            if line not in self.plot_widget.items:
                self.plot_widget.addItem(line)
        # Re-add interactive regions
        for region in self._interactive_regions.values():
            if region not in self.plot_widget.items:
                self.plot_widget.addItem(region)
        # Re-apply region mode visibility
        self._apply_region_mode()

    def _sync_waveform_average_source_option(self) -> None:
        """Show or hide 'Waveform Average (Phase-Locked Only)' when switching sub-analyses."""
        combo = self.data_source_combobox
        if combo is None or not self._selected_item_recording or not self.signal_channel_combobox:
            return
        from synaptipy.core.analysis.execution_kernel import PER_TRIAL_FEATURES, get_aggregation_policy

        chan_id = self.signal_channel_combobox.currentData()
        ch = self._selected_item_recording.channels.get(chan_id) if chan_id is not None else None
        n_tr = int(getattr(ch, "num_trials", 0) or len(getattr(ch, "data_trials", []) or [])) if ch else 0
        avg_idx = combo.findData("average")
        if avg_idx >= 0:
            avg_lbl, _ = self._resolve_average_source_labels()
            combo.setItemText(avg_idx, avg_lbl)
        want_wf = n_tr > 1 and get_aggregation_policy(self.analysis_name, self.metadata) == PER_TRIAL_FEATURES
        wf_idx = combo.findData("waveform_average")
        replot_needed = combo.currentData() == "average"
        if want_wf and wf_idx < 0:
            avg_idx = combo.findData("average")
            blk = combo.blockSignals(True)
            combo.insertItem(
                avg_idx + 1 if avg_idx >= 0 else 1,
                "Waveform Average (Phase-Locked Only)",
                userData="waveform_average",
            )
            combo.blockSignals(blk)
        elif not want_wf and wf_idx >= 0:
            was_wf = combo.currentIndex() == wf_idx
            blk = combo.blockSignals(True)
            combo.removeItem(wf_idx)
            if was_wf:
                avg_idx = combo.findData("average")
                if avg_idx >= 0:
                    combo.setCurrentIndex(avg_idx)
            combo.blockSignals(blk)
            replot_needed = replot_needed or was_wf
        if replot_needed:
            self._plot_selected_data()

    def _is_pooled_multi_trial_curation_blocked(self) -> bool:
        """Block click-to-curate on pooled multi-trial displays and prompt switching to a single trial."""
        if not self.data_source_combobox or self.data_source_combobox.currentData() != "average":
            return False
        from synaptipy.core.analysis.execution_kernel import PER_TRIAL_FEATURES, get_aggregation_policy

        if get_aggregation_policy(self.analysis_name, self.metadata) != PER_TRIAL_FEATURES:
            return False
        if not self._selected_item_recording or not self.signal_channel_combobox:
            return False
        ch = self._selected_item_recording.channels.get(self.signal_channel_combobox.currentData())
        n_tr = int(getattr(ch, "num_trials", 0) or len(getattr(ch, "data_trials", []) or [])) if ch else 0
        if n_tr <= 1:
            return False
        msg = "Select an individual Trial in Data Source to manually add or remove single-sweep events."
        self._render_message_banner([], [msg])
        if hasattr(self, "status_label") and self.status_label:
            self.status_label.setText(f"Status: {msg}")
        return True

    def _on_event_marker_clicked(self, scatter, points, ev):
        """Remove event marker on click (curation)."""
        if len(points) == 0:
            return
        ev.accept()
        if self._is_pooled_multi_trial_curation_blocked():
            return

        pos = points[0].pos()
        clicked_time = pos.x()
        if not self._current_plot_data:
            return
        times = self._current_plot_data["time"]
        dt = times[1] - times[0] if len(times) > 1 else 0.001
        tolerance = dt * 1.5

        for i, e_idx in enumerate(self._current_event_indices):
            if e_idx < len(times) and abs(times[e_idx] - clicked_time) <= tolerance:
                self._current_event_indices.pop(i)
                break

        self._detected_event_coords = None
        self._refresh_event_markers()

    def _on_plot_ctrl_clicked(self, ev):
        """Add event marker on Ctrl+click."""
        if not ev.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            return
        if not self._current_plot_data or self._event_markers_item is None or not self.plot_widget:
            return
        if self._is_pooled_multi_trial_curation_blocked():
            return

        vb = (
            self.plot_widget.getViewBox()
            if hasattr(self.plot_widget, "getViewBox")
            else getattr(self.plot_widget, "vb", None)
        )
        if vb is None:
            return
        pos = vb.mapSceneToView(ev.scenePos())
        clicked_time = pos.x()
        clicked_y = pos.y()
        times = self._current_plot_data["time"]
        trace_vals = self._current_plot_data["data"]
        if len(times) == 0 or clicked_time < times[0] or clicked_time > times[-1]:
            return

        from synaptipy.shared.cursor_manager import _extract_viewbox_pixel_size, find_nearest_2d_point

        view_rect = vb.viewRange() if hasattr(vb, "viewRange") else None
        x_range = (
            float(view_rect[0][1] - view_rect[0][0])
            if view_rect and len(view_rect) >= 2
            else float(times[-1] - times[0])
        )
        y_range = (
            float(view_rect[1][1] - view_rect[1][0])
            if view_rect and len(view_rect) >= 2
            else float(np.nanmax(trace_vals) - np.nanmin(trace_vals))
        )
        px_w, px_h = _extract_viewbox_pixel_size(vb)
        snapped = (
            find_nearest_2d_point(
                times,
                trace_vals,
                clicked_time,
                clicked_y,
                x_range if x_range != 0 else 1.0,
                y_range if y_range != 0 else 1.0,
                px_width=px_w,
                px_height=px_h,
            )
            if len(trace_vals) == len(times)
            else None
        )
        idx = snapped[0] if snapped is not None else int(np.argmin(np.abs(times - clicked_time)))
        if idx not in self._current_event_indices:
            self._current_event_indices.append(idx)
            self._current_event_indices.sort()
            self._detected_event_coords = None
            self._refresh_event_markers()

    def _resolve_event_marker_xy(
        self,
        time_arr: np.ndarray,
        data_arr: np.ndarray,
        from_auto_viz: bool,
    ) -> Tuple[np.ndarray, np.ndarray, int]:
        """Resolve ``(x, y, count)`` for event markers, preferring per-trial peak coordinates on auto-viz."""
        det_coords = getattr(self, "_detected_event_coords", None)
        if from_auto_viz and det_coords is not None:
            tx, ty = det_coords
            fin = np.isfinite(tx) & np.isfinite(ty)
            return tx[fin], ty[fin], int(np.count_nonzero(fin))
        valid_indices = [int(i) for i in self._current_event_indices if 0 <= int(i) < len(data_arr)]
        self._current_event_indices = valid_indices
        indices = np.array(valid_indices, dtype=int)
        if len(indices) == 0:
            return np.empty(0, dtype=float), np.empty(0, dtype=float), 0
        return time_arr[indices], data_arr[indices], len(indices)

    def _refresh_event_markers(self, from_auto_viz: bool = False):
        """Redraw markers and count label; update curated summary table on manual/direct curation."""
        if not self._current_plot_data:
            return
        if not from_auto_viz:
            self._detected_event_coords = None
        data_arr = np.asarray(self._current_plot_data["data"], dtype=float)
        time_arr = np.asarray(self._current_plot_data["time"], dtype=float)
        times, volts, count = self._resolve_event_marker_xy(time_arr, data_arr, from_auto_viz)

        if self._event_markers_item is not None:
            if count > 0:
                self._event_markers_item.setData(x=times, y=volts)
                self._event_markers_item.setVisible(True)
            else:
                self._event_markers_item.setData(x=[], y=[])
                self._event_markers_item.setVisible(False)

        if self._event_count_text_item is not None:
            self._event_count_text_item.setText(f"Events: {count}")
            if len(time_arr) > 0 and len(data_arr) > 0:
                y_top = float(np.nanmax(volts)) if count > 0 else float(np.nanmax(data_arr))
                y_top = max(y_top, float(np.nanmax(data_arr)))
                if hasattr(self._event_count_text_item, "set_default_pos"):
                    self._event_count_text_item.set_default_pos(float(np.nanmax(time_arr)), y_top)
                else:
                    self._event_count_text_item.setPos(float(np.nanmax(time_arr)), y_top)
            self._event_count_text_item.setVisible(count > 0)

        if not from_auto_viz:
            self._update_curated_event_table()

    def _get_specific_result_data(self) -> Optional[Dict[str, Any]]:
        """Return the last analysis result for saving."""
        # For metadata-driven tabs, the result is usually a dictionary or object
        # If it's an object, we might need to convert it to a dict
        log.debug(
            f"{self.__class__.__name__}._get_specific_result_data: _last_analysis_result is None? "
            f"{self._last_analysis_result is None}"
        )
        if not self._last_analysis_result:
            log.warning(
                f"{self.__class__.__name__}._get_specific_result_data: returning None because "
                f"_last_analysis_result is falsy"
            )
            return None

        # Start with the result data
        if hasattr(self._last_analysis_result, "__dict__"):
            result = dict(self._last_analysis_result.__dict__)
        elif isinstance(self._last_analysis_result, dict):
            result = dict(self._last_analysis_result)  # Copy to avoid modifying original
        else:
            # Fallback for simple types
            result = {"result": self._last_analysis_result}

        # CRITICAL: Add data_source key and concrete sub-analysis label for saving
        if self.data_source_combobox and self.data_source_combobox.isEnabled():
            data_source = self.data_source_combobox.currentData()
            result["data_source"] = data_source
        specific_label = (
            self._active_method_label
            or (self.metadata.get("label") if isinstance(self.metadata, dict) else None)
            or self.get_display_name()
        )
        result["_analysis_type_override"] = specific_label

        return result

    def _update_ui_for_selected_item(self):
        """Update UI when a new item is selected."""
        # Base class handles population of channel/source combos now
        # We just need to ensure plot is cleared if nothing selected
        self._current_event_indices = []
        self._detected_event_coords = None
        self._detected_event_amplitudes.clear()
        self._detector_uses_signed_amplitudes = False
        if self._event_markers_item:
            self._event_markers_item.setVisible(False)
        if self._event_count_text_item:
            self._event_count_text_item.setVisible(False)
        if not self._selected_item_recording:
            if self.plot_widget:
                self.plot_widget.clear()

        # Populate secondary channel combobox if configured
        self._populate_secondary_channel_combobox()

        # Update visibility based on new item context
        self._update_parameter_visibility()

    def _populate_secondary_channel_combobox(self):
        """Populate the secondary channel combobox from the current recording."""
        if not self._secondary_channel_combobox:
            return
        self._secondary_channel_combobox.blockSignals(True)
        self._secondary_channel_combobox.clear()

        # Add a "None" option for when no secondary channel is needed
        self._secondary_channel_combobox.addItem("(None)", userData=None)

        if self._selected_item_recording and self._selected_item_recording.channels:
            for chan_id, channel in sorted(self._selected_item_recording.channels.items()):
                units = getattr(channel, "units", "")
                display_name = f"{channel.name or f'Ch {chan_id}'} ({chan_id}) [{units}]"
                self._secondary_channel_combobox.addItem(display_name, userData=chan_id)
            self._secondary_channel_combobox.setEnabled(True)
            self._preselect_named_stimulus_channel()
        else:
            self._secondary_channel_combobox.setEnabled(False)

        self._secondary_channel_combobox.blockSignals(False)

    # Channel names a recording system gives its stimulus/trigger output.  Matching
    # is on the recorded name only — never on the shape of the signal — so the
    # choice stays visible in the dropdown and the user can override it.
    _STIMULUS_CHANNEL_HINTS = ("ttl", "trig", "stim", "digital", "sync", "opto", "laser", "led")

    def _preselect_named_stimulus_channel(self):
        """Preselect a channel whose recorded name identifies it as the stimulus.

        Without this the evoked analyses open blocked on a dropdown the user has
        to find first.  Only an unambiguous name match is used: no match, or more
        than one, leaves the selection on "(None)".
        """
        combo = self._secondary_channel_combobox
        if combo is None or combo.currentData() is not None:
            return  # already chosen — never override the user

        primary_id = self.signal_channel_combobox.currentData() if self.signal_channel_combobox else None
        matches = []
        for index in range(combo.count()):
            chan_id = combo.itemData(index)
            if chan_id is None or chan_id == primary_id:
                continue
            channel = self._selected_item_recording.channels.get(chan_id)
            name = str(getattr(channel, "name", "") or chan_id).lower()
            if any(hint in name for hint in self._STIMULUS_CHANNEL_HINTS):
                matches.append(index)

        if len(matches) == 1:
            combo.setCurrentIndex(matches[0])
            log.debug("Preselected stimulus channel %r from its name.", combo.currentData())

    def _resolve_cross_file_secondary_trace(
        self,
        sec_chan_id: Any,
        sec_channel: Any,
        data: Dict[str, Any],
        params: Dict[str, Any],
    ) -> Optional[np.ndarray]:
        """Aggregate a secondary channel across ``_analysis_items`` for Cross-File Average mode."""
        from synaptipy.core.analysis.cross_file_utils import (
            _aggregate_cross_file_ttl_channel,
            compute_cross_file_average,
        )
        from synaptipy.core.analysis.protocol_averaging import is_likely_digital_ttl_channel

        rec_items = [
            it for it in self._analysis_items if it.get("target_type") in ("Recording", "Current Trial")
        ] or list(self._analysis_items)
        parsed_trials = self._determine_cross_file_trials()
        sec_idx = 0
        if self._selected_item_recording and sec_chan_id in self._selected_item_recording.channels:
            sorted_ids = sorted(self._selected_item_recording.channels.keys())
            sec_idx = sorted_ids.index(sec_chan_id)
        target_t = data.get("raw_time") if isinstance(data, dict) and data.get("raw_time") is not None else None
        if target_t is None and isinstance(data, dict):
            target_t = data.get("time")

        sample_d = sec_channel.get_data(0) if hasattr(sec_channel, "get_data") else None
        sec_name = getattr(sec_channel, "name", None)
        if is_likely_digital_ttl_channel(sec_name, self._secondary_channel_param_name, sample_d):
            ttl_res = _aggregate_cross_file_ttl_channel(
                rec_items, parsed_trials, sec_idx, str(sec_chan_id), self.neo_adapter, target_t
            )
            if ttl_res is not None:
                return ttl_res[1]
        cf_sec = compute_cross_file_average(
            rec_items, parsed_trials, sec_idx, self.neo_adapter, channel_id=str(sec_chan_id)
        )
        if cf_sec.data is not None and cf_sec.time is not None:
            if target_t is not None and cf_sec.data.shape != target_t.shape and cf_sec.time.size >= 2:
                return np.interp(target_t, cf_sec.time, cf_sec.data)
            return cf_sec.data
        return None

    def _inject_secondary_channel_data(self, params: Dict[str, Any], data: Dict[str, Any]):
        """Load data from the secondary channel and inject it into params."""
        if (
            not self._secondary_channel_combobox
            or not self._secondary_channel_param_name
            or not self._selected_item_recording
        ):
            return

        sec_chan_id = self._secondary_channel_combobox.currentData()
        if sec_chan_id is None:
            return  # user chose "(None)"

        channel = self._selected_item_recording.channels.get(sec_chan_id)
        if channel is None:
            log.warning("Secondary channel '%s' not found in recording.", sec_chan_id)
            return

        ds = data.get("data_source") if isinstance(data, dict) else None
        if ds is None and self.data_source_combobox:
            ds = self.data_source_combobox.currentData()

        if ds == "cross_file_average":
            cf_sec_d = self._resolve_cross_file_secondary_trace(sec_chan_id, channel, data, params)
            if cf_sec_d is not None:
                params[self._secondary_channel_param_name] = cf_sec_d
                return

        trial_index = 0
        if isinstance(ds, int):
            trial_index = ds
        elif ds in ("average", "waveform_average"):
            from synaptipy.core.analysis.execution_kernel import build_secondary_average_or_ttl

            n_tr = getattr(channel, "num_trials", 0) or len(getattr(channel, "data_trials", []) or [])
            sel_trials = (
                sorted(i for i in self._filtered_indices if 0 <= i < n_tr)
                if getattr(self, "_filtered_indices", None)
                else list(range(n_tr))
            )
            full_t = (
                self._current_plot_data.get("time")
                if self._current_plot_data and self._current_plot_data.get("time") is not None
                else (data.get("time") if isinstance(data, dict) else None)
            )
            if isinstance(channel, Channel) and full_t is not None and sel_trials:
                ttl_th = float(params.get("ttl_threshold", 2.5) or 2.5)
                sec_avg, ttl_warns = build_secondary_average_or_ttl(
                    channel,
                    sel_trials,
                    np.asarray(full_t, dtype=float),
                    param_name=self._secondary_channel_param_name,
                    ttl_threshold=ttl_th,
                )
                if ttl_warns:
                    params["_secondary_ttl_warnings"] = ttl_warns
                if sec_avg is not None:
                    params[self._secondary_channel_param_name] = sec_avg
                    return
            avg = channel.get_averaged_data(trial_indices=sel_trials or None)
            if avg is not None:
                params[self._secondary_channel_param_name] = avg
                return

        sec_data = channel.get_data(trial_index)
        if sec_data is not None:
            params[self._secondary_channel_param_name] = sec_data
        else:
            log.warning(
                "Could not load data from secondary channel '%s' trial %d.",
                sec_chan_id,
                trial_index,
            )

    def _on_channel_changed(self, index=None):
        """Handle channel selection change."""
        self._overlay_label_offsets.clear()
        if self._event_count_text_item is not None and hasattr(self._event_count_text_item, "user_moved"):
            self._event_count_text_item.user_moved = False
        # Trigger visibility update (channel units might have changed)
        self._update_parameter_visibility()

        # BaseAnalysisTab._plot_selected_data calls _on_data_plotted hook.
        # We can trigger analysis there.
        pass

    def _update_parameter_visibility(self):
        """Calculate context and update parameter visibility."""
        if not hasattr(self, "param_generator"):
            return

        context = {}

        # 1. Determine Clamp Mode
        # Logic: If channel units contain 'A' (Amps), it's Voltage Clamp (measuring Current)
        # If channel units contain 'V' (Volts), it's Current Clamp (measuring Voltage)
        # Default to Current Clamp if unknown

        is_voltage_clamp = False

        if self.signal_channel_combobox:
            # Get channel name string
            channel_name = self.signal_channel_combobox.currentData()

            # Fetch channel object
            channel = None
            if (
                channel_name
                and self._selected_item_recording
                and channel_name in self._selected_item_recording.channels
            ):
                channel = self._selected_item_recording.channels[channel_name]

            if channel:
                units = channel.units or "V"
                units_lower = units.lower()
                if units_lower in ("pa", "na", "ua", "ma", "a") or "amp" in units_lower:
                    is_voltage_clamp = True

        context["clamp_mode"] = "voltage_clamp" if is_voltage_clamp else "current_clamp"

        # Update generator
        try:
            self.param_generator.apply_context_defaults(context)
            self.param_generator.update_visibility(context)
        except RuntimeError:
            pass  # UI is being torn down or rebuilt — safe to ignore

    def _on_data_plotted(self):
        """Hook called after data is plotted - re-add persistent items then trigger analysis.

        Uses the debounce timer so the visibility gate in ``_trigger_analysis``
        recognises this as an automatic trigger and defers when the tab is hidden.
        """
        super()._on_data_plotted()
        self._ensure_custom_items_on_plot()
        self._clamp_custom_interactive_region_to_data()
        if self.metadata.get("run_button"):
            if self._last_analysis_result is None:
                tab_label = self.metadata.get("label", self.analysis_name)
                self._render_message_banner(
                    [],
                    [f"{tab_label}: configure parameters and click 'Run Analysis'."],
                )
        elif self._analysis_debounce_timer:
            self._analysis_debounce_timer.start(self._debounce_delay_ms)

    def _clamp_custom_interactive_region_to_data(self) -> None:
        """Keep ``interactive_region`` bounds inside the plotted trace span on initial load."""
        reg = self._custom_interactive_region
        if reg is None or not self._current_plot_data:
            return
        t_arr = self._current_plot_data.get("time")
        if t_arr is None or len(t_arr) < 2:
            return
        t_min, t_max = float(t_arr[0]), float(t_arr[-1])
        span = t_max - t_min
        if span <= 0:
            return
        r0, r1 = reg.getRegion()
        if r0 < t_min or r1 > t_max or r0 >= r1:
            if r0 >= t_max or r1 <= t_min or r0 >= r1:
                new_r0, new_r1 = t_min + 0.02 * span, t_min + 0.25 * span
            else:
                new_r0 = max(t_min, float(r0))
                new_r1 = min(t_max, float(r1))
                if new_r1 <= new_r0:
                    new_r0, new_r1 = t_min + 0.02 * span, t_min + 0.25 * span
            self._syncing_regions = True
            try:
                reg.setRegion([new_r0, new_r1])
                if hasattr(self, "param_generator"):
                    w_map = self.param_generator.widgets
                    for p_cfg in self.metadata.get("plots", []):
                        if p_cfg.get("type") == "interactive_region":
                            p_keys = p_cfg.get("data", [])
                            if len(p_keys) >= 2:
                                for pk, nv in ((p_keys[0], new_r0), (p_keys[1], new_r1)):
                                    if pk in w_map:
                                        blk = w_map[pk].blockSignals(True)
                                        w_map[pk].setValue(nv)
                                        w_map[pk].blockSignals(blk)
                            break
            finally:
                self._syncing_regions = False

    def _on_param_changed(self):
        """Handle parameter changes."""
        # Re-evaluate visibility in case a choice/bool param controls others
        if hasattr(self, "param_generator"):
            self._update_parameter_visibility()
            self._apply_region_mode()
            sender = self.sender()
            widgets = getattr(self.param_generator, "widgets", {})
            if sender in (widgets.get("show_window_current"), widgets.get("use_cached_activation")):
                self._sync_cached_activation_to_inactivation_widgets()
        if self._analysis_debounce_timer and not self.metadata.get("run_button"):
            self._analysis_debounce_timer.start(self._debounce_delay_ms)

    def _gather_analysis_parameters(self) -> Dict[str, Any]:
        """Gather parameters from UI widgets, with clamp-mode-aware overrides."""
        params = self.param_generator.gather_params()

        # Rin-style clamp-mode exclusivity: zero out the irrelevant stimulus
        if self.analysis_name == "rin_analysis":
            is_voltage_clamp = False
            if self.signal_channel_combobox:
                channel_name = self.signal_channel_combobox.currentData()
                if (
                    channel_name
                    and self._selected_item_recording
                    and channel_name in self._selected_item_recording.channels
                ):
                    ch = self._selected_item_recording.channels[channel_name]
                    units = ch.units or "V"
                    if "A" in units or "amp" in units.lower():
                        is_voltage_clamp = True
            if is_voltage_clamp:
                params["current_amplitude"] = 0.0
            else:
                params["voltage_step"] = 0.0

        if (
            self.analysis_name == "ion_inactivation"
            and params.get("use_cached_activation", False)
            and self._cached_ion_activation_fit is not None
        ):
            vh_c, sk_c = self._cached_ion_activation_fit
            if abs(float(params.get("act_v_half_mv", 0.0)) - round(vh_c, 2)) <= 0.015:
                params["act_v_half_mv"] = vh_c
            if abs(float(params.get("act_k_mv", 0.0)) - round(sk_c, 2)) <= 0.015:
                params["act_k_mv"] = sk_c

        return params

    def _compute_curated_event_amplitudes(self, indices: np.ndarray) -> np.ndarray:
        """Compute baseline-relative event amplitudes for curated indices."""
        if len(indices) == 0 or not self._current_plot_data:
            return np.array([], dtype=float)

        data_arr = np.asarray(self._current_plot_data["data"], dtype=float)
        fs = float(self._current_plot_data.get("sampling_rate", 10000.0) or 10000.0)
        pre_win_samples = max(2, int(0.01 * fs))
        guard_samples = int(0.001 * fs)

        amps: List[float] = []
        for idx in indices:
            idx_i = int(idx)
            if idx_i in self._detected_event_amplitudes:
                amps.append(float(self._detected_event_amplitudes[idx_i]))
                continue

            if idx_i > 0:
                pre_start = max(0, idx_i - pre_win_samples)
                pre_end = min(idx_i, max(pre_start + 1, idx_i - guard_samples))
                seg = data_arr[pre_start:pre_end]
            else:
                seg = data_arr[: min(len(data_arr), pre_win_samples)]

            local_bl = float(np.median(seg)) if seg.size > 0 else 0.0
            diff = float(data_arr[idx_i]) - local_bl
            amps.append(diff if self._detector_uses_signed_amplitudes else abs(diff))

        return np.asarray(amps, dtype=float)

    def _sync_curated_events_to_result(
        self,
        indices: np.ndarray,
        event_times: np.ndarray,
        amplitudes: np.ndarray,
        freq: float,
        mean_amp: float,
        amp_sd: float,
    ) -> None:
        """Write curated event metrics and arrays back into ``_last_analysis_result``."""
        if self._last_analysis_result is None:
            return

        count = int(len(indices))

        def _update_dict(target: Dict[str, Any], is_top: bool = False) -> None:
            target["event_count"] = count
            target["frequency_hz"] = float(freq)
            target["mean_amplitude"] = float(mean_amp)
            target["amplitude_sd"] = float(amp_sd)
            target["event_indices"] = (
                indices.tolist() if isinstance(target.get("event_indices"), list) else indices.copy()
            )
            target["event_times"] = (
                event_times.tolist() if isinstance(target.get("event_times"), list) else event_times.copy()
            )
            target["event_amplitudes"] = (
                amplitudes.tolist() if isinstance(target.get("event_amplitudes"), list) else amplitudes.copy()
            )
            if "mean_amplitude_pa" in target:
                target["mean_amplitude_pa"] = float(mean_amp)
            if "mean_amplitude_mv" in target:
                target["mean_amplitude_mv"] = float(mean_amp)
            if "mean_local_amplitude" in target:
                target["mean_local_amplitude"] = float(np.mean(np.abs(amplitudes))) if count > 0 else float("nan")
            if "_event_times" in target:
                target["_event_times"] = event_times.tolist()
            if "_event_peaks" in target and self._current_plot_data is not None:
                data_arr = np.asarray(self._current_plot_data["data"], dtype=float)
                target["_event_peaks"] = data_arr[indices].tolist() if count > 0 else []
            if is_top and "value" in target:
                if target.get("unit") == "Hz":
                    target["value"] = float(freq)
                elif target.get("unit") == "counts":
                    target["value"] = count

        def _update_obj(obj: Any) -> None:
            for attr, val in (
                ("event_count", count),
                ("frequency_hz", float(freq)),
                ("mean_amplitude", float(mean_amp)),
                ("amplitude_sd", float(amp_sd)),
                ("event_indices", indices.copy()),
                ("event_times", event_times.copy()),
                ("event_amplitudes", amplitudes.copy()),
            ):
                if hasattr(obj, attr):
                    setattr(obj, attr, val)
            if hasattr(obj, "value") and hasattr(obj, "unit"):
                if getattr(obj, "unit", None) == "Hz":
                    obj.value = float(freq)
                elif getattr(obj, "unit", None) == "counts":
                    obj.value = count

        if isinstance(self._last_analysis_result, dict):
            _update_dict(self._last_analysis_result, is_top=True)
            metrics = self._last_analysis_result.get("metrics")
            if isinstance(metrics, dict):
                _update_dict(metrics, is_top=False)
                if metrics.get("_result_obj") is not None:
                    _update_obj(metrics["_result_obj"])
        elif hasattr(self._last_analysis_result, "event_count"):
            _update_obj(self._last_analysis_result)

    def _update_curated_event_table(self):
        """Update the results table and result payload with curated event stats."""
        if not self._current_plot_data:
            if self.results_table and len(self._current_event_indices) == 0:
                self.results_table.setRowCount(1)
                self.results_table.setItem(0, 0, QtWidgets.QTableWidgetItem("Status"))
                self.results_table.setItem(0, 1, QtWidgets.QTableWidgetItem("No Events"))
            return

        data_arr = np.asarray(self._current_plot_data["data"], dtype=float)
        time_arr = np.asarray(self._current_plot_data["time"], dtype=float)
        valid_indices = [int(i) for i in self._current_event_indices if 0 <= int(i) < len(data_arr)]
        indices = np.array(valid_indices, dtype=int)
        count = len(indices)

        duration = float(time_arr[-1] - time_arr[0]) if len(time_arr) > 1 else 0.0
        if (
            getattr(self, "restrict_analysis_checkbox", None)
            and self.restrict_analysis_checkbox.isChecked()
            and getattr(self, "analysis_region", None)
            and len(time_arr) > 1
        ):
            r0, r1 = self.analysis_region.getRegion()
            c0 = max(float(time_arr[0]), float(r0))
            c1 = min(float(time_arr[-1]), float(r1))
            if c1 > c0:
                duration = c1 - c0

        if count == 0:
            empty_f = np.array([], dtype=float)
            self._sync_curated_events_to_result(
                indices=indices,
                event_times=empty_f,
                amplitudes=empty_f,
                freq=0.0,
                mean_amp=float("nan"),
                amp_sd=float("nan"),
            )
            if self.results_table:
                self.results_table.setRowCount(1)
                self.results_table.setItem(0, 0, QtWidgets.QTableWidgetItem("Status"))
                self.results_table.setItem(0, 1, QtWidgets.QTableWidgetItem("No Events"))
            return

        event_times = time_arr[indices]
        amplitudes = self._compute_curated_event_amplitudes(indices)
        freq = count / duration if duration > 0 else 0.0
        mean_amp = float(np.mean(amplitudes))
        amp_sd = float(np.std(amplitudes))

        self._sync_curated_events_to_result(
            indices=indices,
            event_times=event_times,
            amplitudes=amplitudes,
            freq=freq,
            mean_amp=mean_amp,
            amp_sd=amp_sd,
        )

        if not self.results_table:
            return

        method_label = ""
        if self.method_combobox:
            method_label = self.method_combobox.currentText() + " (Curated)"

        display_items = []
        if method_label:
            display_items.append(("Method", method_label))
        display_items += [
            ("Count", str(count)),
            ("Frequency", f"{freq:.2f} Hz"),
            ("Mean Amplitude", f"{mean_amp:.2f} +/- {amp_sd:.2f}"),
        ]
        if self._threshold_line and self._threshold_line.isVisible():
            display_items.append(("Threshold", f"{self._threshold_line.value():.2f}"))

        self.results_table.setRowCount(len(display_items))
        for row, (k, v) in enumerate(display_items):
            self.results_table.setItem(row, 0, QtWidgets.QTableWidgetItem(k))
            self.results_table.setItem(row, 1, QtWidgets.QTableWidgetItem(v))

    def _get_session_ljp_mv(self) -> Optional[float]:
        """Read the active session LJP (mV) without raising when SessionManager is unavailable."""
        try:
            from synaptipy.application.session_manager import SessionManager

            return float(SessionManager().liquid_junction_potential_mv)
        except (ImportError, RuntimeError, ValueError, TypeError):
            return None

    def _execute_gui_pooled_per_trial(
        self,
        func: Any,
        base_params: Dict[str, Any],
        channel: Any,
        cand_indices: List[int],
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Execute a PER_TRIAL_FEATURES analysis across QC-passing trials and pool via execution_kernel."""
        from synaptipy.core.analysis.execution_kernel import aggregate_per_trial_results
        from synaptipy.core.trial_qc import assess_trial_eligibility
        from synaptipy.shared.error_handling import AnalysisError

        fs = float(data.get("sampling_rate", getattr(channel, "sampling_rate", 10000.0)) or 10000.0)
        chan_id = self.signal_channel_combobox.currentData() if self.signal_channel_combobox else "0"
        win_start = base_params.get("t_start")
        win_end = base_params.get("t_end")
        has_win = win_start is not None and win_end is not None and float(win_end) > float(win_start)
        sec_channel = None
        if self._secondary_channel_combobox and self._secondary_channel_param_name:
            sec_id = self._secondary_channel_combobox.currentData()
            if sec_id is not None and self._selected_item_recording:
                sec_channel = self._selected_item_recording.channels.get(sec_id)

        per_trial_entries: List[Tuple[int, Dict[str, Any], float]] = []
        ap_traces: List[np.ndarray] = []
        warnings_acc: List[str] = []

        for idx in cand_indices:
            raw_d = channel.get_data(idx)
            raw_t = channel.get_relative_time_vector(idx)
            if not assess_trial_eligibility(raw_d, raw_t, idx).included or raw_d is None or raw_t is None:
                continue
            full_d = self._process_trial_cached(chan_id, idx, np.asarray(raw_d, dtype=float), fs, raw_t)
            full_t = np.asarray(raw_t, dtype=float)
            exec_d, exec_t = full_d, full_t
            win_off = 0
            sliced = False
            if has_win:
                w_mask = (full_t >= float(win_start)) & (full_t <= float(win_end))
                if int(np.count_nonzero(w_mask)) >= 2:
                    win_off = int(np.flatnonzero(w_mask)[0])
                    exec_d = full_d[w_mask]
                    exec_t = full_t[w_mask]
                    sliced = len(exec_d) < len(full_d)

            p_sw = dict(base_params)
            p_sw.pop("_secondary_ttl_warnings", None)
            if sec_channel is not None and self._secondary_channel_param_name:
                sec_tr = sec_channel.get_data(idx)
                if sec_tr is not None:
                    sec_arr = np.asarray(sec_tr, dtype=float)
                    if sliced and (win_off + len(exec_t)) <= len(sec_arr):
                        sec_arr = sec_arr[win_off : win_off + len(exec_t)]
                    p_sw[self._secondary_channel_param_name] = sec_arr
            if p_sw.get("reject_artifacts", False) and "_ensemble_traces" not in p_sw:
                ens_m = self._collect_channel_ensemble_traces(len(exec_d), win_off, fs)
                if ens_m is not None:
                    p_sw["_ensemble_traces"] = ens_m
            sw_data_ctx = {"data_source": idx, "sampling_rate": fs, "time": exec_t, "data": exec_d}
            self._inject_single_trial_gui_context(
                func, p_sw, channel, sw_data_ctx, win_off, len(exec_t), len(full_d), sliced
            )
            res_sw = AnalysisRegistry.execute(self.analysis_name, exec_d, exec_t, fs, **p_sw)
            sw_dict = res_sw.as_dict()
            sw_m = dict(sw_dict.get("metrics", {}))
            if sliced:
                sw_m = remap_window_sliced_metrics(sw_m, win_off, full_trace=full_d)
            warnings_acc.extend(sw_dict.get("warnings") or [])
            dur_s = float(exec_t[-1] - exec_t[0]) if len(exec_t) > 1 else 0.0
            per_trial_entries.append((int(idx), sw_m, dur_s))
            if self.analysis_name == "spike_detection":
                ap_traces.append(full_d)

        if not per_trial_entries:
            raise AnalysisError("No eligible trials available after Trial QC.")
        pooled_m = aggregate_per_trial_results(
            self.analysis_name,
            per_trial_entries,
            traces_for_ap_ensemble=ap_traces if self.analysis_name == "spike_detection" else None,
            sampling_rate=fs,
        )
        return {
            "module_used": self.metadata.get("module", self.analysis_name),
            "metrics": pooled_m,
            "warnings": warnings_acc,
        }

    def _collect_cross_file_sweep_entries(
        self,
        params: Dict[str, Any],
        fs_fallback: float,
    ) -> List[Dict[str, Any]]:
        """Load QC-passing, unit-scaled, per-sweep preprocessed sweep families across ``_analysis_items``."""
        from synaptipy.core.analysis.cross_file_utils import (
            _channel_for_item,
            _resolve_effective_trials,
            canonical_unit_and_scale,
        )
        from synaptipy.core.data_model import Recording as _RecCls
        from synaptipy.core.trial_qc import assess_trial_eligibility

        chan_idx = self.signal_channel_combobox.currentIndex() if self.signal_channel_combobox else 0
        chan_id = self.signal_channel_combobox.currentData() if self.signal_channel_combobox else None
        sec_id = self._secondary_channel_combobox.currentData() if self._secondary_channel_combobox else None
        parsed_trials = self._determine_cross_file_trials()
        has_pipe = bool(
            (self._active_preprocessing_settings or (self.pipeline and self.pipeline.get_steps())) and self.pipeline
        )
        win_s, win_e = params.get("t_start"), params.get("t_end")
        has_win = win_s is not None and win_e is not None and float(win_e) > float(win_s)

        rec_items = [
            it for it in self._analysis_items if it.get("target_type") in ("Recording", "Current Trial")
        ] or list(self._analysis_items)
        entries: List[Dict[str, Any]] = []
        for item in rec_items:
            ref_rec = item.get("recording_ref")
            path = item.get("path")
            try:
                if isinstance(ref_rec, _RecCls):
                    rec = ref_rec
                else:
                    rec = self.neo_adapter.read_recording(path) if path else None
            except Exception:
                continue
            if rec is None:
                continue
            ch = _channel_for_item(rec, chan_idx, str(chan_id) if chan_id is not None else None)
            if ch is None:
                continue
            c_unit, scale = canonical_unit_and_scale(getattr(ch, "units", ""))
            if c_unit is None or scale is None:
                continue
            sec_ch = rec.channels.get(sec_id) if (sec_id is not None and hasattr(rec, "channels")) else None
            n_tr = int(getattr(ch, "num_trials", 0) or len(getattr(ch, "data_trials", []) or []))
            eff_trials = _resolve_effective_trials(item, parsed_trials, num_trials=n_tr)
            fs_ch = float(getattr(ch, "sampling_rate", 0.0) or fs_fallback or 10000.0)
            raw_cmd = getattr(ch, "current_data_trials", None) or []

            trs, tms, cmds, secs, sec_tms = [], [], [], [], []
            for tr_i in eff_trials:
                if tr_i < 0 or tr_i >= n_tr:
                    continue
                d_raw = ch.get_data(tr_i)
                t_raw = ch.get_relative_time_vector(tr_i)
                if not assess_trial_eligibility(d_raw, t_raw, tr_i).included or d_raw is None or t_raw is None:
                    continue
                d_arr = np.asarray(d_raw, dtype=float) * float(scale)
                t_arr = np.asarray(t_raw, dtype=float)
                if has_pipe and self.pipeline is not None:
                    proc = self.pipeline.process(d_arr, fs_ch, t_arr, trial_index=tr_i, units=c_unit)
                    if proc is not None:
                        d_arr = np.asarray(proc, dtype=float)
                c_arr = (
                    np.asarray(raw_cmd[tr_i], dtype=float)
                    if (0 <= tr_i < len(raw_cmd) and raw_cmd[tr_i] is not None)
                    else None
                )
                s_raw = sec_ch.get_data(tr_i) if sec_ch is not None else None
                s_arr = np.asarray(s_raw, dtype=float) if s_raw is not None else None
                if has_win:
                    w_m = (t_arr >= float(win_s)) & (t_arr <= float(win_e))
                    if int(np.count_nonzero(w_m)) < 2:
                        continue
                    if c_arr is not None and len(c_arr) == len(t_arr):
                        c_arr = c_arr[w_m]
                    if s_arr is not None and len(s_arr) == len(t_arr):
                        s_arr = s_arr[w_m]
                    d_arr, t_arr = d_arr[w_m], t_arr[w_m]
                trs.append(d_arr)
                tms.append(t_arr)
                if c_arr is not None:
                    cmds.append(c_arr)
                if s_arr is not None:
                    secs.append(s_arr)
                    sec_tms.append(t_arr)
            if trs:
                entries.append(
                    {
                        "traces": trs,
                        "times": tms,
                        "fs": fs_ch,
                        "units": c_unit,
                        "command_trials": cmds if len(cmds) == len(trs) else None,
                        "command_units": getattr(ch, "current_units", None),
                        "sec_traces": secs if len(secs) == len(trs) else None,
                        "sec_times": sec_tms if len(sec_tms) == len(trs) else None,
                    }
                )
        return entries

    def _execute_gui_cross_file_special(
        self,
        func: Any,
        metadata: Dict[str, Any],
        params: Dict[str, Any],
        data: Dict[str, Any],
        channel_units: str,
        requires_multi_trial: bool,
    ) -> Optional[Dict[str, Any]]:
        """Handle Cross-File Average for multi-sweep curves and pooled per-trial feature analyses."""
        from synaptipy.core.analysis.execution_kernel import (
            PER_TRIAL_FEATURES,
            aggregate_per_trial_results,
            average_cross_file_excitability_curves,
            build_step_aligned_cross_file_family,
            func_accepts_var_kwargs,
            get_aggregation_policy,
        )
        from synaptipy.core.analysis.protocol_averaging import infer_clamp_mode_from_units

        policy = get_aggregation_policy(self.analysis_name, metadata)
        fs = float(data.get("sampling_rate", 10000.0) or 10000.0)
        if not requires_multi_trial and (policy != PER_TRIAL_FEATURES or params.get("force_waveform_average", False)):
            return None

        file_entries = self._collect_cross_file_sweep_entries(params, fs)
        if not file_entries:
            return None

        clean_p = dict(params)
        clean_p.pop("_secondary_ttl_warnings", None)
        if requires_multi_trial:
            if self._secondary_channel_param_name:
                clean_p.pop(self._secondary_channel_param_name, None)
            if self.analysis_name == "excitability_analysis":
                fi_m = average_cross_file_excitability_curves(file_entries, fs, clean_p)
                if fi_m is not None:
                    return {"module_used": "firing_dynamics", "metrics": fi_m, "warnings": []}
            fam = build_step_aligned_cross_file_family(
                file_entries, clamp_mode=infer_clamp_mode_from_units(channel_units)
            )
            if fam is None:
                return None
            if fam.get("command_trials") and func_accepts_var_kwargs(func):
                clean_p["_command_trials"] = fam["command_trials"]
                for fe in file_entries:
                    if fe.get("command_units"):
                        clean_p.setdefault("_command_units", fe["command_units"])
                        break
            if fam.get("secondary_trials") and self._secondary_channel_param_name:
                clean_p[self._secondary_channel_param_name] = fam["secondary_trials"]
            res = AnalysisRegistry.execute(self.analysis_name, fam["data_list"], fam["time_list"], fs, **clean_p)
            self._cache_activation_fit_if_applicable(res)
            return res.as_dict()

        # PER_TRIAL_FEATURES across files: extract per sweep and pool scientifically
        per_tr_all: List[Tuple[int, Dict[str, Any], float]] = []
        ap_all: List[np.ndarray] = []
        warns_all: List[str] = []
        seq_idx = 0
        for fe in file_entries:
            secs_fe = fe.get("sec_traces")
            for k_sw, (tr_arr, tm_arr) in enumerate(zip(fe["traces"], fe["times"])):
                p_sw = dict(clean_p)
                if secs_fe and self._secondary_channel_param_name:
                    p_sw[self._secondary_channel_param_name] = secs_fe[k_sw]
                res_k = AnalysisRegistry.execute(self.analysis_name, tr_arr, tm_arr, float(fe["fs"]), **p_sw)
                kd = res_k.as_dict()
                warns_all.extend(kd.get("warnings") or [])
                dur_k = float(tm_arr[-1] - tm_arr[0]) if len(tm_arr) > 1 else 0.0
                per_tr_all.append((seq_idx, dict(kd.get("metrics", {})), dur_k))
                if self.analysis_name == "spike_detection":
                    ap_all.append(tr_arr)
                seq_idx += 1
        if not per_tr_all:
            return None
        pooled = aggregate_per_trial_results(
            self.analysis_name,
            per_tr_all,
            traces_for_ap_ensemble=ap_all if self.analysis_name == "spike_detection" else None,
            sampling_rate=fs,
        )
        return {"module_used": metadata.get("module", self.analysis_name), "metrics": pooled, "warnings": warns_all}

    def _attach_gui_waveform_average_ensemble(
        self,
        func: Any,
        base_params: Dict[str, Any],
        channel: Any,
        eligible_indices: List[int],
        fs: float,
        win_offset: int,
        sliced_len: int,
        is_window_sliced: bool,
        res_dict: Dict[str, Any],
    ) -> None:
        """Attach cross-sweep RMP drift/SD or Kim & Alger (2001) ensemble PPR on GUI Average Trace."""
        if self.analysis_name not in ("rmp_analysis", "paired_pulse_ratio") or len(eligible_indices) < 2:
            return
        if not isinstance(res_dict.get("metrics"), dict):
            return
        from synaptipy.core.analysis.execution_kernel import (
            attach_cross_trial_ensemble_metrics,
            func_accepts_var_kwargs,
        )

        chan_id = self.signal_channel_combobox.currentData() if self.signal_channel_combobox else "0"
        sec_channel = None
        if self._secondary_channel_combobox and self._secondary_channel_param_name and self._selected_item_recording:
            sec_id = self._secondary_channel_combobox.currentData()
            if sec_id is not None:
                sec_channel = self._selected_item_recording.channels.get(sec_id)

        per_tr: List[Tuple[int, Dict[str, Any], float]] = []
        has_kw = func_accepts_var_kwargs(func)
        for idx_i in eligible_indices:
            raw_d = channel.get_data(idx_i)
            raw_t = channel.get_relative_time_vector(idx_i)
            if raw_d is None or raw_t is None:
                continue
            full_d = self._process_trial_cached(chan_id, idx_i, np.asarray(raw_d, dtype=float), fs, raw_t)
            full_t = np.asarray(raw_t, dtype=float)
            win_end_idx = win_offset + sliced_len
            exec_d = full_d[win_offset:win_end_idx] if (is_window_sliced and win_end_idx <= len(full_d)) else full_d
            exec_t = full_t[win_offset:win_end_idx] if (is_window_sliced and win_end_idx <= len(full_t)) else full_t
            p_i = dict(base_params)
            p_i.pop("_secondary_ttl_warnings", None)
            if has_kw:
                p_i["_skip_plot_overlays"] = True
            if sec_channel is not None and self._secondary_channel_param_name:
                s_tr = sec_channel.get_data(idx_i)
                if s_tr is not None:
                    s_arr = np.asarray(s_tr, dtype=float)
                    if is_window_sliced and (win_offset + sliced_len) <= len(s_arr):
                        s_arr = s_arr[win_offset : win_offset + sliced_len]
                    p_i[self._secondary_channel_param_name] = s_arr
            try:
                r_i = AnalysisRegistry.execute(self.analysis_name, exec_d, exec_t, fs, **p_i)
                dur_i = float(exec_t[-1] - exec_t[0]) if len(exec_t) > 1 else 0.0
                per_tr.append((int(idx_i), dict(r_i.metrics), dur_i))
            except Exception:
                continue
        if len(per_tr) >= 2:
            attach_cross_trial_ensemble_metrics(self.analysis_name, res_dict["metrics"], per_tr)

    def _execute_core_analysis(self, params: Dict[str, Any], data: Dict[str, Any]) -> Dict[str, Any]:  # noqa: C901
        """Run the registered analysis function."""
        from synaptipy.core.analysis.execution_kernel import (
            PER_TRIAL_FEATURES,
            enforce_uniform_command_for_waveform_average,
            get_aggregation_policy,
            resolve_execution_params,
        )
        from synaptipy.core.trial_qc import assess_trial_eligibility

        func = AnalysisRegistry.get_function(self.analysis_name)
        if not func:
            log.debug(f"_execute_core_analysis: '{self.analysis_name}' not in registry - skipping silently.")
            return None

        metadata = AnalysisRegistry.get_metadata(self.analysis_name)
        batch_cfg = metadata.get("batch_config") if isinstance(metadata.get("batch_config"), dict) else {}
        requires_multi_trial = bool(
            metadata.get("requires_multi_trial", False)
            or metadata.get("expects_list", False)
            or batch_cfg.get("expects_list", False)
        )
        supported_units = tuple(metadata.get("supported_channel_units", ()))
        channel_obj = (
            self._selected_item_recording.channels.get(self.signal_channel_combobox.currentData())
            if (self._selected_item_recording and self.signal_channel_combobox)
            else None
        )
        fallback_units = data.get("units", "") if isinstance(data, dict) else ""
        channel_units = str(getattr(channel_obj, "units", "") or fallback_units or "")
        if supported_units and self._selected_item_recording and self.signal_channel_combobox:
            if channel_units not in supported_units:
                supported = ", ".join(supported_units)
                analysis_label = metadata.get("label", self.analysis_name)
                actual_units = channel_units or "unknown units"
                raise AnalysisNotConfigured(f"{analysis_label} requires a channel in {supported}, not {actual_units}.")

        active_pipe = self.pipeline if getattr(self, "_active_preprocessing_settings", None) else None
        params = resolve_execution_params(
            self.analysis_name,
            func,
            metadata,
            channel_units,
            params,
            recording=self._selected_item_recording,
            pipeline=active_pipe,
            session_ljp_mv=self._get_session_ljp_mv(),
        )

        protocol_contexts = self._update_protocol_readiness(data)
        incompatible = [context for context in protocol_contexts if context.status == "incompatible"]
        if incompatible:
            missing = incompatible[0].missing
            detail = "; ".join(missing)
            sec_cfg = metadata.get("requires_secondary_channel")
            if (
                isinstance(sec_cfg, dict)
                and any("stimulus timing" in item for item in missing)
                and not self._has_supplied_stimulus_timing()
            ):
                sec_label = str(sec_cfg.get("label", "secondary channel")).rstrip(":")
                routes = [f"Select the {sec_label} above"]
                manual_cfg = metadata.get("manual_stimulus_timing")
                if isinstance(manual_cfg, dict):
                    toggle = self.param_generator.widgets.get(manual_cfg.get("param"))
                    toggle_label = manual_cfg.get("label", "Detect Stim from TTL")
                    if toggle is not None:
                        routes.append(f"untick '{toggle_label}' to enter the stimulus onsets yourself")
                routes.append("or mark the stimulus timings as verified in the Protocol Map")
                raise AnalysisNotConfigured(
                    f"{metadata.get('label', self.analysis_name)} needs stimulus timing. " + ", ".join(routes) + "."
                )
            raise ValueError(f"Protocol Map is incompatible with this analysis: {detail}")
        fingerprints = {context.protocol_fingerprint for context in protocol_contexts}
        if requires_multi_trial and len(fingerprints) > 1:
            raise ValueError("Selected trials contain multiple protocol groups. Analyse one group at a time.")

        # --- Inject secondary channel data if configured ---
        self._inject_secondary_channel_data(params, data)
        ttl_warns = list(params.pop("_secondary_ttl_warnings", []) or [])
        is_cross_file_avg = isinstance(data, dict) and data.get("data_source") == "cross_file_average"

        try:
            if is_cross_file_avg:
                cf_special = self._execute_gui_cross_file_special(
                    func, metadata, params, data, channel_units, requires_multi_trial
                )
                if cf_special is not None:
                    if ttl_warns:
                        cf_special["warnings"] = ttl_warns + list(cf_special.get("warnings") or [])
                    return cf_special

            if (
                requires_multi_trial
                and not is_cross_file_avg
                and self._selected_item_recording
                and self.signal_channel_combobox
            ):
                chan_id = self.signal_channel_combobox.currentData()
                channel = self._selected_item_recording.channels.get(chan_id)
                if not channel:
                    raise ValueError(f"Channel {chan_id} not found for multi-trial analysis.")

                num_trials = (
                    getattr(channel, "num_trials", 0)
                    or len(getattr(channel, "data_trials", []))
                    or getattr(channel, "trial_count", 0)
                )
                if num_trials == 0:
                    raise ValueError("No trials found in the selected channel.")

                data_list = []
                time_list = []
                sec_data_list = []
                eligible_trial_iter: List[int] = []
                sec_channel = None
                if self._secondary_channel_combobox and self._secondary_channel_param_name:
                    sec_chan_id = self._secondary_channel_combobox.currentData()
                    if sec_chan_id is not None:
                        sec_channel = self._selected_item_recording.channels.get(sec_chan_id)

                fs = data.get("sampling_rate", 10000.0)
                trial_iter = (
                    sorted(i for i in self._filtered_indices if 0 <= i < num_trials)
                    if getattr(self, "_filtered_indices", None)
                    else list(range(num_trials))
                )
                win_start = params.get("t_start")
                win_end = params.get("t_end")
                has_win = win_start is not None and win_end is not None and float(win_end) > float(win_start)

                for i in trial_iter:
                    trial_data = channel.get_data(i)
                    trial_time = channel.get_relative_time_vector(i)
                    if (
                        isinstance(channel, Channel)
                        and not assess_trial_eligibility(trial_data, trial_time, i).included
                    ):
                        continue

                    if trial_data is not None and trial_time is not None:
                        if hasattr(self, "_active_preprocessing_settings") and self._active_preprocessing_settings:
                            if hasattr(self, "pipeline"):
                                processed = self.pipeline.process(
                                    trial_data, fs, trial_time, trial_index=i, units=channel.units
                                )
                                if processed is not None:
                                    trial_data = processed
                        applied_mask = None
                        if has_win:
                            w_mask = (trial_time >= float(win_start)) & (trial_time <= float(win_end))
                            if np.sum(w_mask) >= 2:
                                applied_mask = w_mask
                                trial_data = trial_data[w_mask]
                                trial_time = trial_time[w_mask]

                        data_list.append(trial_data)
                        time_list.append(trial_time)
                        eligible_trial_iter.append(i)

                        if sec_channel is not None:
                            sec_trial = sec_channel.get_data(i)
                            if sec_trial is not None:
                                if applied_mask is not None and len(sec_trial) == len(applied_mask):
                                    sec_trial = sec_trial[applied_mask]
                                sec_data_list.append(sec_trial)

                if not data_list:
                    raise ValueError("Failed to load eligible trial data.")

                if (
                    sec_channel is not None
                    and self._secondary_channel_param_name
                    and len(sec_data_list) == len(data_list)
                ):
                    params[self._secondary_channel_param_name] = sec_data_list
                    try:
                        if any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in inspect.signature(func).parameters.values()
                        ):
                            params["_secondary_units"] = getattr(sec_channel, "units", None)
                    except (TypeError, ValueError):
                        pass

                self._inject_multi_trial_ion_context(
                    func, params, channel, eligible_trial_iter, win_start, win_end, has_win
                )

                results = AnalysisRegistry.execute(self.analysis_name, data_list, time_list, fs, **params)
                self._cache_activation_fit_if_applicable(results)
                return results.as_dict()

            # Single-trace, pooled per-trial ("average"), or explicit "waveform_average" execution
            cur_ds = data.get("data_source") if isinstance(data, dict) else None
            if cur_ds is None and self.data_source_combobox:
                cur_ds = self.data_source_combobox.currentData()
            policy = get_aggregation_policy(self.analysis_name, metadata)
            force_wf = bool(params.get("force_waveform_average", False)) or cur_ds == "waveform_average"

            eligible_avg_indices: List[int] = []
            if not is_cross_file_avg and cur_ds in ("average", "waveform_average") and channel_obj is not None:
                n_tr_ch = int(
                    getattr(channel_obj, "num_trials", 0) or len(getattr(channel_obj, "data_trials", []) or [])
                )
                cand_avg = (
                    sorted(i for i in self._filtered_indices if 0 <= i < n_tr_ch)
                    if getattr(self, "_filtered_indices", None)
                    else list(range(n_tr_ch))
                )
                if policy == PER_TRIAL_FEATURES and not force_wf and len(cand_avg) > 1:
                    return self._execute_gui_pooled_per_trial(func, params, channel_obj, cand_avg, data)
                eligible_avg_indices = [
                    idx_c
                    for idx_c in cand_avg
                    if not isinstance(channel_obj, Channel)
                    or assess_trial_eligibility(
                        channel_obj.get_data(idx_c), channel_obj.get_relative_time_vector(idx_c), idx_c
                    ).included
                ]
                enforce_uniform_command_for_waveform_average(
                    channel_obj,
                    eligible_avg_indices,
                    recording=self._selected_item_recording,
                    analysis_name=self.analysis_name,
                )

            voltage = data["data"]
            time = data["time"]
            fs = data["sampling_rate"]
            win_offset = int(data.get("_window_offset_idx", 0) or 0)

            sec_key = self._secondary_channel_param_name
            if (
                win_offset >= 0
                and sec_key
                and sec_key in params
                and isinstance(params[sec_key], np.ndarray)
                and self._current_plot_data
                and len(params[sec_key]) == len(self._current_plot_data.get("time", []))
                and len(time) < len(params[sec_key])
            ):
                params[sec_key] = params[sec_key][win_offset : win_offset + len(time)]

            if params.get("reject_artifacts", False) and "_ensemble_traces" not in params:
                ens_mat = self._collect_channel_ensemble_traces(len(voltage), win_offset, fs)
                if ens_mat is not None:
                    params["_ensemble_traces"] = ens_mat

            full_trace = self._current_plot_data.get("data") if self._current_plot_data else None
            full_len = len(full_trace) if full_trace is not None else 0
            is_window_sliced = (win_offset > 0) or (0 < len(voltage) < full_len)
            self._inject_single_trial_gui_context(
                func, params, channel_obj, data, win_offset, len(time), full_len, is_window_sliced
            )

            exec_v = [voltage] if (is_cross_file_avg and metadata.get("expects_list", False)) else voltage
            exec_t = [time] if (is_cross_file_avg and metadata.get("expects_list", False)) else time

            results = AnalysisRegistry.execute(self.analysis_name, exec_v, exec_t, fs, **params)
            res_dict = results.as_dict()
            if is_window_sliced and isinstance(res_dict.get("metrics"), dict):
                res_dict["metrics"] = remap_window_sliced_metrics(
                    res_dict["metrics"],
                    win_offset,
                    full_trace=full_trace,
                )
            extra_warns = list(ttl_warns)
            if force_wf and policy == PER_TRIAL_FEATURES and len(eligible_avg_indices) > 1:
                extra_warns.insert(
                    0,
                    "Waveform average requested on a non-phase-locked analysis; "
                    "time-jittered spikes or spontaneous events may be attenuated.",
                )
            if extra_warns:
                res_dict["warnings"] = extra_warns + list(res_dict.get("warnings") or [])
            if not is_cross_file_avg and cur_ds in ("average", "waveform_average") and channel_obj is not None:
                self._attach_gui_waveform_average_ensemble(
                    func,
                    params,
                    channel_obj,
                    eligible_avg_indices,
                    float(fs),
                    win_offset,
                    len(time),
                    is_window_sliced,
                    res_dict,
                )
            return res_dict

        except AnalysisNotConfigured:
            raise
        except Exception as e:
            log.error(f"Analysis execution failed: {e}")
            raise

    def _collect_channel_ensemble_traces(
        self, target_len: int, win_offset: int, fs: float, max_sweeps: int = 32
    ) -> Optional[np.ndarray]:
        """Collect QC-passing sibling trial sweeps of the active channel for AnalysePPR template estimation."""
        if not self._selected_item_recording or not self.signal_channel_combobox or target_len <= 0:
            return None
        try:
            from synaptipy.core.analysis.execution_kernel import build_analyseppr_ensemble_matrix

            chan_id = self.signal_channel_combobox.currentData()
            channel = self._selected_item_recording.channels.get(chan_id)
            if not channel:
                return None
            n_tr = getattr(channel, "num_trials", 0) or len(getattr(channel, "data_trials", []))
            if n_tr < 2:
                return None
            indices = (
                sorted(i for i in self._filtered_indices if 0 <= i < n_tr)
                if getattr(self, "_filtered_indices", None)
                else list(range(n_tr))
            )
            active_pipe = self.pipeline if getattr(self, "_active_preprocessing_settings", None) else None
            return build_analyseppr_ensemble_matrix(
                channel,
                indices,
                target_len,
                win_offset=win_offset,
                pipeline=active_pipe,
                sampling_rate=fs,
                max_sweeps=max_sweeps,
            )
        except Exception:
            return None

    def _has_selected_secondary_channel(self) -> bool:
        """True when the user has picked a real channel in the secondary dropdown.

        For the evoked analyses that channel is the recorded TTL / stimulus
        trace, so selecting it is the user supplying recorded stimulus timing for
        this run.  ``(None)`` carries userData None and does not count.
        """
        combo = self._secondary_channel_combobox
        if combo is None or not self._secondary_channel_param_name:
            return False
        try:
            return combo.currentData() is not None
        except RuntimeError:
            return False

    def _uses_manual_stimulus_timing(self) -> bool:
        """True when the user has switched this analysis to manual stimulus onsets.

        An analysis declares the toggle via ``manual_stimulus_timing`` metadata.
        Turning TTL detection off and typing the onsets is the user stating the
        stimulus timing explicitly — it is visible in the panel, drawn on the
        plot, and saved with the result — so it counts as supplied timing.
        """
        config = self.metadata.get("manual_stimulus_timing")
        if not isinstance(config, dict) or not hasattr(self, "param_generator"):
            return False
        widget = self.param_generator.widgets.get(config.get("param"))
        if widget is None:
            return False
        try:
            return self.param_generator._widget_value(widget) == config.get("manual_value", False)
        except RuntimeError:
            return False

    def _has_supplied_stimulus_timing(self) -> bool:
        """True when the user has given this run a stimulus-timing source."""
        return self._has_selected_secondary_channel() or self._uses_manual_stimulus_timing()

    def _update_protocol_readiness(self, data: Dict[str, Any]):
        """Show an auditable readiness state before a core analysis is called."""
        if not self._selected_item_recording:
            return []
        from synaptipy.core.protocols import resolve_protocols

        source = self.data_source_combobox.currentData() if self.data_source_combobox else 0
        trial_index = source if isinstance(source, int) else 0
        time = data.get("time") if isinstance(data, dict) else None
        duration = float(time[-1]) if time is not None and len(time) else None
        contexts = resolve_protocols(
            self._selected_item_recording,
            trial_index,
            duration,
            self.analysis_name,
            stimulus_timing_supplied=self._has_supplied_stimulus_timing(),
        )
        if not contexts:
            self.protocol_readiness_label.setText("Protocol: unavailable")
            return []
        statuses = {context.status for context in contexts}
        families = ", ".join(sorted({context.assignment.protocol_family for context in contexts}))
        if "incompatible" in statuses:
            state = "incompatible — edit Protocol Map"
        elif "ready" in statuses:
            state = "ready"
        else:
            state = "needs review"
        self.protocol_readiness_label.setText(f"Protocol: {families} ({state})")
        return contexts

    @QtCore.Slot(str)
    def _on_theme_changed(self, _mode: str = "") -> None:
        """Re-render status/warning messages with WCAG-compliant palette colors on theme switch."""
        try:
            errors, warnings = getattr(self, "_last_message_state", ([], []))
            if errors or warnings:
                self._render_message_banner(errors, warnings)
        except RuntimeError:
            pass

    def _render_message_banner(self, errors: List[str], warnings: List[str]) -> None:
        import html as _html

        from synaptipy.shared.theme_manager import status_html_colors

        label = getattr(self, "analysis_message_label", None)
        if label is None:
            return
        self._last_message_state = (list(errors), list(warnings))
        colors = status_html_colors()
        try:
            if errors:
                body = "<br>".join(f"[!] {_html.escape(text, quote=False)}" for text in errors + warnings)
                label.setText(f"<span style='color:{colors['error']};'>{body}</span>")
                label.setVisible(True)
            elif warnings:
                body = "<br>".join(f"[!] {_html.escape(text, quote=False)}" for text in warnings)
                label.setText(f"<span style='color:{colors['warning']};'>{body}</span>")
                label.setVisible(True)
            else:
                label.clear()
                label.setVisible(False)
        except RuntimeError:
            pass

    def _report_analysis_blocked(self, message: str) -> None:
        """Render a blocked/unconfigured run in the tab's message area."""
        if self.results_table:
            try:
                self.results_table.setRowCount(0)
            except RuntimeError:
                pass
        self._clear_per_event_details_table()
        self._clear_dynamic_plot_items()
        label = getattr(self, "analysis_message_label", None)
        if label is None:
            super()._report_analysis_blocked(message)
            return
        self._render_message_banner([], [message])

    def _show_analysis_messages(self, results: Dict[str, Any]):
        """Surface the analysis's own errors and warnings above the results table."""
        label = getattr(self, "analysis_message_label", None)
        if label is None:
            return

        errors: List[str] = []
        warnings: List[str] = []

        if isinstance(results, dict):
            warnings.extend(str(w) for w in results.get("warnings", []) or [])
            metrics = results.get("metrics", {})
            if isinstance(metrics, dict):
                for key, value in metrics.items():
                    key_str = str(key)
                    if (key_str == "error" or key_str.endswith("_error")) and value:
                        errors.append(str(value))

        self._render_message_banner(errors, warnings)

    _METRIC_UNIT_TOKENS = {
        "rmp": "RMP",
        "rin": "Rin",
        "mohm": "(MOhm)",
        "kohm": "(kOhm)",
        "mv": "(mV)",
        "uv": "(uV)",
        "pa": "(pA)",
        "na": "(nA)",
        "pc": "(pC)",
        "nc": "(nC)",
        "pf": "(pF)",
        "us": "(uS)",
        "ms": "(ms)",
        "hz": "(Hz)",
        "pct": "(%)",
        "dvdt": "dV/dt",
        "ppr": "PPR",
        "stp": "STP",
        "cv": "CV",
        "cv2": "CV2",
        "lv": "LV",
        "iei": "IEI",
        "isi": "ISI",
        "fwhm": "FWHM",
        "fahp": "fAHP",
        "mahp": "mAHP",
        "ahp": "AHP",
        "adp": "ADP",
        "ap": "AP",
        "auc": "AUC",
        "snr": "SNR",
        "sd": "SD",
        "std": "SD",
        "se": "SE",
        "ci": "CI",
        "iv": "I-V",
        "fi": "F-I",
        "cc": "(CC)",
        "vc": "(VC)",
        "ss": "Steady-State",
    }

    _PER_EVENT_COLUMN_SPECS = PER_EVENT_COLUMN_SPECS

    def _clear_per_event_details_table(self) -> None:
        """Hide and reset the per-event breakdown table and separated-export button."""
        lbl = getattr(self, "event_details_label", None)
        tbl = getattr(self, "event_details_table", None)
        btn = getattr(self, "save_separated_events_btn", None)
        try:
            if tbl is not None:
                tbl.setRowCount(0)
                tbl.setColumnCount(0)
                tbl.setVisible(False)
            if lbl is not None:
                lbl.setVisible(False)
            if btn is not None:
                btn.setVisible(False)
        except RuntimeError:
            pass

    @classmethod
    def _extract_per_event_columns(cls, metrics: Dict[str, Any]) -> Tuple[int, List[Tuple[str, np.ndarray]]]:
        """Collect aligned finite 1-D per-event numeric columns from *metrics*."""
        n_events = 0
        raw_auc = metrics.get("event_aucs")
        if isinstance(raw_auc, (list, tuple, np.ndarray)) and len(raw_auc) > 0:
            n_events = len(raw_auc)
        if n_events == 0:
            for tk in ("peak_times", "event_times", "spike_times", "_event_times", "_peak_times"):
                raw_t = metrics.get(tk)
                if isinstance(raw_t, (list, tuple, np.ndarray)) and len(raw_t) > 0:
                    try:
                        t_arr = np.asarray(raw_t, dtype=float)
                        if t_arr.ndim == 1 and np.any(np.isfinite(t_arr)):
                            n_events = len(t_arr)
                            break
                    except (TypeError, ValueError):
                        continue
        if n_events == 0:
            return 0, []

        cols: List[Tuple[str, np.ndarray]] = []
        for header, cand_keys in cls._PER_EVENT_COLUMN_SPECS:
            for ck in cand_keys:
                raw_v = metrics.get(ck)
                if not isinstance(raw_v, (list, tuple, np.ndarray)) or len(raw_v) != n_events:
                    continue
                try:
                    v_arr = np.asarray(raw_v, dtype=float)
                except (TypeError, ValueError):
                    continue
                if v_arr.ndim == 1 and np.any(np.isfinite(v_arr)):
                    cols.append((header, v_arr))
                    break
        return n_events, cols

    @staticmethod
    def _format_event_cell(val: float, is_time: bool = False, is_trial: bool = False) -> str:
        """Format a per-event numeric cell value cleanly for the GUI breakdown table."""
        if not np.isfinite(val):
            return "N/A"
        if is_trial:
            return f"Trial {int(round(val)) + 1}"
        if is_time:
            return f"{val:.4f}"
        if 0.0 < abs(val) < 0.01 or abs(val) >= 1e5:
            return f"{val:.4g}"
        return f"{val:.3f}"

    _EVENT_SUBTYPE_LABELS: Dict[str, str] = {
        "subthreshold": "Synaptic Event",
        "spike_tail_subtracted": "Synaptic (Tail-Sub)",
        "sharp_vertical_cut": "Synaptic (Sharp-Cut)",
    }

    _SEPARATED_SPIKE_COLUMN_MAP: Dict[str, str] = {
        "Peak Time (s)": "separated_spike_times",
        "Peak": "separated_spike_peaks",
        "Baseline": "separated_spike_thresholds",
        "Amplitude": "separated_spike_amplitudes",
        "Stim->Peak (ms)": "separated_spike_stim_to_peak_ms",
        "Tau Decay (ms)": "separated_spike_falloff_taus_ms",
        "FWHM (ms)": "separated_spike_half_widths_ms",
        "AUC": "separated_spike_aucs",
    }

    @classmethod
    def _extract_separated_spike_rows(cls, metrics: Dict[str, Any], active_headers: List[str]) -> List[List[str]]:
        """Format separated Spike rows aligned to *active_headers* so Spikes keep an independent table identity."""
        raw_t = metrics.get("separated_spike_times")
        if not isinstance(raw_t, (list, tuple, np.ndarray)) or len(raw_t) == 0:
            return []
        try:
            t_arr = np.asarray(raw_t, dtype=float)
        except (TypeError, ValueError):
            return []
        if t_arr.ndim != 1 or t_arr.size == 0:
            return []

        n_sp = int(t_arr.size)
        sp_cols: Dict[str, np.ndarray] = {}
        for col_h, key_n in cls._SEPARATED_SPIKE_COLUMN_MAP.items():
            raw_v = metrics.get(key_n)
            if isinstance(raw_v, (list, tuple, np.ndarray)) and len(raw_v) == n_sp:
                try:
                    sp_cols[col_h] = np.asarray(raw_v, dtype=float)
                except (TypeError, ValueError):
                    continue

        rows_out: List[List[str]] = []
        for j in range(n_sp):
            cells = [f"S{j + 1}", "Spike"]
            for h in active_headers:
                arr = sp_cols.get(h)
                if arr is not None:
                    cells.append(cls._format_event_cell(float(arr[j]), is_time=(h == "Peak Time (s)")))
                else:
                    cells.append("N/A")
            rows_out.append(cells)
        return rows_out

    def _populate_curve_breakdown_fallback(self, display_source: Dict[str, Any]) -> bool:
        """Populate ``event_details_table`` with per-step curve rows (`I-V`, `F-I`, `Boltzmann`, `NSFA`, `Dwell`)."""
        from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter

        tbl = getattr(self, "event_details_table", None)
        lbl = getattr(self, "event_details_label", None)
        btn = getattr(self, "save_separated_events_btn", None)
        if tbl is None or lbl is None:
            return False
        aligned = CSVExporter._extract_aligned_curve_arrays({"metrics": display_source})
        if not aligned:
            return False
        n_pts = len(aligned[0][1])
        headers = ["#"] + [self._format_metric_label(k) for k, _ in aligned]

        was_sorting = tbl.isSortingEnabled()
        was_blocked = tbl.blockSignals(True)
        tbl.setUpdatesEnabled(False)
        tbl.setSortingEnabled(False)
        try:
            tbl.setColumnCount(len(headers))
            tbl.setHorizontalHeaderLabels(headers)
            tbl.setRowCount(n_pts)
            for r_i in range(n_pts):
                tbl.setItem(r_i, 0, QtWidgets.QTableWidgetItem(str(r_i + 1)))
                for c_off, (raw_k, arr) in enumerate(aligned, start=1):
                    is_t = "time" in raw_k.lower() or "dwell" in raw_k.lower()
                    txt = self._format_event_cell(float(arr[r_i]), is_time=is_t)
                    tbl.setItem(r_i, c_off, QtWidgets.QTableWidgetItem(txt))
            if n_pts <= 50:
                tbl.resizeColumnsToContents()
        finally:
            tbl.setSortingEnabled(was_sorting)
            tbl.blockSignals(was_blocked)
            tbl.setUpdatesEnabled(True)

        lbl.setText(f"Per-Step / Curve Breakdown ({n_pts} points):")
        lbl.setVisible(True)
        tbl.setVisible(True)
        if btn is not None:
            btn.setVisible(True)
        return True

    def _populate_per_event_details_table(self, display_source: Any) -> None:
        """Populate the per-event, separated-spike, or multi-step curve breakdown table."""
        tbl = getattr(self, "event_details_table", None)
        lbl = getattr(self, "event_details_label", None)
        btn = getattr(self, "save_separated_events_btn", None)
        if tbl is None or lbl is None or not isinstance(display_source, dict):
            self._clear_per_event_details_table()
            return

        n_events, cols = self._extract_per_event_columns(display_source)
        non_trial_cols = [c for c in cols if c[0] != "Trial"]
        col_headers = [h for h, _ in cols]
        if not col_headers and isinstance(display_source.get("separated_spike_times"), (list, tuple, np.ndarray)):
            col_headers = ["Peak Time (s)", "Peak", "Baseline", "Amplitude", "FWHM (ms)"]
        spike_rows = self._extract_separated_spike_rows(display_source, col_headers)
        if (n_events == 0 or len(non_trial_cols) < 2) and not spike_rows:
            if not self._populate_curve_breakdown_fallback(display_source):
                self._clear_per_event_details_table()
            return

        raw_types = display_source.get("event_types")
        is_pure_spike_tab = "spike_times" in display_source and "event_aucs" not in display_source
        headers = ["#", "Type"] + col_headers
        total_rows = n_events + len(spike_rows)

        was_sorting = tbl.isSortingEnabled()
        was_blocked = tbl.blockSignals(True)
        tbl.setUpdatesEnabled(False)
        tbl.setSortingEnabled(False)
        try:
            tbl.setColumnCount(len(headers))
            tbl.setHorizontalHeaderLabels(headers)
            tbl.setRowCount(total_rows)

            for row_idx in range(n_events):
                raw_t_lbl = (
                    str(raw_types[row_idx])
                    if (isinstance(raw_types, (list, tuple, np.ndarray)) and row_idx < len(raw_types))
                    else ("Spike" if is_pure_spike_tab else "subthreshold")
                )
                type_txt = self._EVENT_SUBTYPE_LABELS.get(
                    raw_t_lbl, raw_t_lbl if is_pure_spike_tab else "Synaptic Event"
                )
                tbl.setItem(row_idx, 0, QtWidgets.QTableWidgetItem(str(row_idx + 1)))
                tbl.setItem(row_idx, 1, QtWidgets.QTableWidgetItem(type_txt))
                for col_offset, (header, arr) in enumerate(cols, start=2):
                    txt = self._format_event_cell(
                        float(arr[row_idx]),
                        is_time=(header == "Peak Time (s)"),
                        is_trial=(header == "Trial"),
                    )
                    tbl.setItem(row_idx, col_offset, QtWidgets.QTableWidgetItem(txt))

            for sp_offset, sp_cells in enumerate(spike_rows):
                r_i = n_events + sp_offset
                for c_i, cell_txt in enumerate(sp_cells):
                    tbl.setItem(r_i, c_i, QtWidgets.QTableWidgetItem(cell_txt))

            if total_rows <= 50:
                tbl.resizeColumnsToContents()
            else:
                hdr = tbl.horizontalHeader()
                if hdr is not None:
                    hdr.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
        finally:
            tbl.setSortingEnabled(was_sorting)
            tbl.blockSignals(was_blocked)
            tbl.setUpdatesEnabled(True)

        if spike_rows:
            lbl.setText(f"Per-Event & Spike Breakdown ({n_events} synaptic, {len(spike_rows)} spike):")
        else:
            lbl.setText(f"Per-Event Breakdown ({n_events} detected):")
        lbl.setVisible(True)
        tbl.setVisible(True)
        if btn is not None:
            has_trace_bundle = display_source.get("_cleaned_trace_bundle") is not None
            btn.setVisible(bool(n_events > 0 or spike_rows or has_trace_bundle))

    def save_separated_events_to_path(self, dest_path: Path) -> Dict[str, bool]:
        """Export separate synaptic events, separated spikes, and cleaned event traces for the current run."""
        from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter

        raw_res = self._last_analysis_result
        if not isinstance(raw_res, dict):
            return {"events_or_spikes": False, "cleaned_trace": False}
        metrics = raw_res.get("metrics") if isinstance(raw_res.get("metrics"), dict) else raw_res
        rec = getattr(self, "_selected_item_recording", None)
        src_file = getattr(rec, "source_file", None)
        file_name = src_file.name if src_file is not None else "recording"
        chan_name = self.signal_channel_combobox.currentText() if self.signal_channel_combobox else ""
        src_data = self.data_source_combobox.currentData() if self.data_source_combobox else 0
        row_payload: Dict[str, Any] = {
            "file_name": file_name,
            "channel_name": chan_name,
            "trial_index": src_data if isinstance(src_data, int) else str(src_data or 0),
            "metrics": metrics,
        }
        exporter = CSVExporter()
        wrote_ev = exporter.export_events([row_payload], Path(dest_path))
        wrote_cv = exporter.export_curves([row_payload], Path(dest_path))
        wrote_tr = exporter.export_cleaned_event_trace(row_payload, Path(dest_path))
        return {"events_or_spikes": bool(wrote_ev or wrote_cv), "cleaned_trace": wrote_tr}

    def _on_save_separated_events_clicked(self) -> None:
        """Prompt user for a CSV base filename and export separated events, spikes, and cleaned traces."""
        rec = getattr(self, "_selected_item_recording", None)
        src_file = getattr(rec, "source_file", None)
        stem = src_file.stem if src_file is not None else "synaptipy_separated"
        default_name = f"{stem}_separated.csv"
        file_str, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Save Separated Synaptic Events, Spikes & Cleaned Traces",
            default_name,
            "CSV Files (*.csv)",
        )
        if not file_str:
            return
        status = self.save_separated_events_to_path(Path(file_str))
        if self.status_label:
            if status["events_or_spikes"] or status["cleaned_trace"]:
                self.status_label.setText(f"Saved separated events/spikes/traces ({Path(file_str).stem}_*.csv)")
            else:
                self.status_label.setText("No separated event or trace data available to export.")

    @classmethod
    def _format_metric_label(cls, raw_key: str) -> str:
        if " " in raw_key:
            return raw_key
        tokens = str(raw_key).split("_")
        out = []
        for idx, tok in enumerate(tokens):
            low = tok.lower()
            if idx == len(tokens) - 1 and low == "s" and len(tokens) > 1:
                out.append("(s)")
            elif low in cls._METRIC_UNIT_TOKENS:
                out.append(cls._METRIC_UNIT_TOKENS[low])
            else:
                out.append(tok.capitalize())
        return " ".join(out)

    def _display_analysis_results(self, results: Dict[str, Any]):  # noqa: C901
        """
        Display analysis results in table widget.
        Implements abstract method from BaseAnalysisTab.
        """
        if not self.results_table:
            return

        self._show_analysis_messages(results)

        try:
            display_source = results.get("metrics", {})

            # robust extraction of items
            items = []
            if isinstance(display_source, dict):
                items = list(display_source.items())
            elif hasattr(display_source, "__dict__"):
                items = [(k, v) for k, v in display_source.__dict__.items() if not k.startswith("_")]
            else:
                items = [("Result", str(display_source))]

            display_items = []
            for k, v in items:
                try:
                    k_raw = str(k)
                    if k_raw.startswith("_") or k_raw == "error" or k_raw.endswith("_error"):
                        continue

                    if isinstance(v, (list, np.ndarray, dict)) or v is None:
                        continue

                    key_str = self._format_metric_label(k_raw)

                    if isinstance(v, bool):
                        val_str = "Yes" if v else "No"
                    elif isinstance(v, (int, np.integer)):
                        val_str = str(int(v))
                    elif isinstance(v, (float, np.floating)):
                        vf = float(v)
                        if np.isnan(vf) or np.isinf(vf):
                            val_str = "N/A"
                        elif 0.0 < abs(vf) < 0.01 or abs(vf) >= 1e5:
                            val_str = f"{vf:.4g}"
                        else:
                            val_str = f"{vf:.3f}"
                    elif isinstance(v, str):
                        val_str = v
                    else:
                        val_str = str(v)

                    display_items.append((key_str, val_str))
                except Exception as e:
                    log.warning(f"Skipping result item {k}: {e}")
                    continue

            self.results_table.setRowCount(len(display_items))
            self.results_table.setColumnCount(2)

            for row, (k, v) in enumerate(display_items):
                key_item = QtWidgets.QTableWidgetItem(k)
                key_item.setToolTip(k)
                val_item = QtWidgets.QTableWidgetItem(v)

                self.results_table.setItem(row, 0, key_item)
                self.results_table.setItem(row, 1, val_item)

        except Exception as e:
            log.error(f"Error displaying results: {e}")
            self.results_table.setRowCount(1)

        self._populate_per_event_details_table(results.get("metrics", {}) if isinstance(results, dict) else {})
        _results_flat = results.get("metrics", results) if isinstance(results, dict) else results
        self._sync_auto_detected_params(_results_flat)
        self._scroll_results_into_view_if_requested()

    def _sync_auto_detected_params(self, results_flat: Any) -> None:
        """Sync window spinboxes and interactive plot regions when ``auto_detected`` is active."""
        if not (
            isinstance(results_flat, dict) and results_flat.get("auto_detected") and hasattr(self, "param_generator")
        ):
            return
        spinbox_map = {
            "_used_baseline_start": "baseline_start",
            "_used_baseline_end": "baseline_end",
            "_used_response_start": "response_start",
            "_used_response_end": "response_end",
            "_used_baseline_start_s": "baseline_start_s",
            "_used_baseline_end_s": "baseline_end_s",
            "_used_response_start_s": "response_start_s",
            "_used_response_end_s": "response_end_s",
            "_used_peak_window_start": "peak_window_start",
            "_used_peak_window_end": "peak_window_end",
            "_used_ss_window_start": "ss_window_start",
            "_used_ss_window_end": "ss_window_end",
            "_used_stim_start_time": "stim_start_time",
            "_used_stim_end_time": "stim_end_time",
            "_used_fit_duration": "fit_duration",
        }
        widgets = self.param_generator.widgets
        for result_key, param_key in spinbox_map.items():
            val = results_flat.get(result_key)
            if val is None or param_key not in widgets:
                continue
            w = widgets[param_key]
            was_read_only = getattr(w, "isReadOnly", lambda: False)()
            if was_read_only and hasattr(w, "setReadOnly"):
                w.setReadOnly(False)
            blocked = w.blockSignals(True)
            w.setValue(val)
            w.blockSignals(blocked)
            if was_read_only and hasattr(w, "setReadOnly"):
                w.setReadOnly(True)

        self._syncing_regions = True
        try:
            for s_key, e_key in self._region_spinbox_keys.items():
                reg = self._interactive_regions.get(s_key)
                if reg is None or s_key not in widgets or e_key not in widgets:
                    continue
                s_val = float(widgets[s_key].value())
                e_val = (
                    s_val + max(1e-4, float(widgets[e_key].value()))
                    if e_key == "fit_duration"
                    else float(widgets[e_key].value())
                )
                reg.setRegion([s_val, e_val])
        finally:
            self._syncing_regions = False

    def _plot_analysis_visualizations(self, results: Dict[str, Any]):  # noqa: C901
        """
        Dynamically plot visualizations based on registry metadata ``plots`` list.

        Supported plot types
        --------------------
        trace            — (default) nothing extra on the main plot
        markers          — scatter points at (x_key, y_key) from result
        brackets         — horizontal bracket lines for burst groups
        vlines / hlines  — infinite lines at result-derived positions
        interactive_region — draggable region bound to param widgets
        event_markers    — interactive scatter (curation, threshold line, artifact)
        threshold_line   — draggable h-line (handled in _setup_custom_plot_items)
        artifact_overlay — curve overlay (handled in _setup_custom_plot_items)
        result_hlines    — h-lines positioned by named result keys
        popup_xy         — scatter + optional fit line in a popup window
        popup_phase      — phase-plane (dV/dt vs V) popup with markers
        """
        if not self.plot_widget:
            return

        self._ensure_custom_items_on_plot()

        # Clear generic dynamic items
        if not hasattr(self, "_dynamic_plot_items"):
            self._dynamic_plot_items = []
        self._clear_dynamic_plot_items()

        result_item = results.get("metrics", {}) if isinstance(results, dict) else {}

        plots_meta = self.metadata.get("plots", [])

        for plot_cfg in plots_meta:
            plot_type = plot_cfg.get("type")

            # --- simple markers ---
            # Pass full results so top-level private array keys (_spike_times etc.) are found
            if plot_type == "markers":
                self._viz_markers(plot_cfg, results)

            # --- brackets (bursts) ---
            elif plot_type == "brackets":
                self._viz_brackets(plot_cfg, results)

            # --- vertical lines ---
            # Pass full results so top-level private array keys (_spike_times etc.) are found
            elif plot_type == "vlines":
                self._viz_vlines(plot_cfg, results)

            # --- horizontal lines ---
            elif plot_type == "hlines":
                self._viz_hlines(plot_cfg, results)

            # --- interactive region ---
            elif plot_type == "interactive_region":
                self._viz_interactive_region(plot_cfg)

            # --- event markers (interactive curation) ---
            elif plot_type == "event_markers":
                self._viz_event_markers(plot_cfg, result_item)

            # --- threshold line update ---
            elif plot_type == "threshold_line":
                self._viz_threshold_line(plot_cfg, result_item)

            # --- artifact overlay ---
            elif plot_type == "artifact_overlay":
                self._viz_artifact_overlay(plot_cfg, result_item)
                self._viz_artifact_cleaned_trace(results)

            # --- result-driven h-lines (e.g. baseline/response voltage) ---
            elif plot_type == "result_hlines":
                self._viz_result_hlines(plot_cfg, results)

            # --- popup scatter / line (I-V curve) ---
            elif plot_type == "popup_xy":
                self._viz_popup_xy(plot_cfg, result_item)

            # --- popup phase-plane ---
            elif plot_type == "popup_phase":
                self._viz_popup_phase(plot_cfg, result_item)

            # --- overlay fit curve (e.g. tau exponential or idealized trace) ---
            elif plot_type in ("overlay_fit", "fit_curve"):
                self._viz_overlay_fit(plot_cfg, results)

            # --- trace region highlight overlay ---
            elif plot_type == "trace_overlay":
                self._viz_trace_overlay(plot_cfg, results)

            # --- event bi-exponential fit curve ---
            elif plot_type == "event_fit_overlay":
                self._viz_event_fit_overlay(plot_cfg, results)

            # --- baseline / extrapolated baseline curve ---
            elif plot_type == "baseline_curve_overlay":
                self._viz_baseline_curve_overlay(plot_cfg, results)

            # --- blanked suprathreshold spikes & excluded spike area ---
            elif plot_type == "blanked_spike_overlay":
                self._viz_blanked_spike_overlay(plot_cfg, results)

            # --- shaded fill-between two curves ---
            # Pass full results so top-level private array keys (_int_x etc.) are found
            elif plot_type == "fill_between":
                self._viz_fill_between(plot_cfg, results)

            # trace - optional spike/event markers overlay
            elif plot_type == "trace":
                from synaptipy.shared.plot_customization import get_scatter_size, get_scatter_symbol

                if plot_cfg.get("show_spikes") and self._current_plot_data:
                    sx_arr, sy_arr = self._resolve_trace_spike_coords(result_item)
                    if sx_arr is not None and sy_arr is not None and len(sx_arr) > 0:
                        s_pen, s_brush = get_scatter_pen_and_brush()
                        scatter = pg.ScatterPlotItem(
                            x=sx_arr,
                            y=sy_arr,
                            size=get_scatter_size(),
                            symbol=get_scatter_symbol(),
                            pen=s_pen,
                            brush=s_brush,
                        )
                        scatter._synaptipy_role = "scatter_markers"
                        scatter.setZValue(50)
                        self.plot_widget.addItem(scatter)
                        self._dynamic_plot_items.append(scatter)

                if plot_cfg.get("show_events") and self._current_plot_data:
                    ex_arr, ey_arr = self._resolve_trace_event_coords(plot_cfg, result_item)
                    if ex_arr is not None and ey_arr is not None and len(ex_arr) > 0:
                        s_pen, s_brush = get_scatter_pen_and_brush()
                        scatter = pg.ScatterPlotItem(
                            x=ex_arr,
                            y=ey_arr,
                            size=get_scatter_size(),
                            pen=s_pen,
                            brush=s_brush,
                            symbol="t",
                        )
                        scatter._synaptipy_role = "scatter_markers"
                        scatter.setZValue(50)
                        self.plot_widget.addItem(scatter)
                        self._dynamic_plot_items.append(scatter)

    # ------------------------------------------------------------------
    # Visualisation helpers (called by _plot_analysis_visualizations)
    # ------------------------------------------------------------------

    def _resolve_trace_spike_coords(self, result_item: Any) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
        """Resolve ``(x, y)`` spike coordinates, preferring explicit per-trial peak voltages when pooled."""
        sp_t = self._val(result_item, "spike_times")
        sp_v = self._val(result_item, "_plot_spike_voltages")
        if sp_t is not None and sp_v is not None and len(sp_t) > 0 and len(sp_t) == len(sp_v):
            tx = np.asarray(sp_t, dtype=float)
            ty = np.asarray(sp_v, dtype=float)
            fin = np.isfinite(tx) & np.isfinite(ty)
            if np.any(fin):
                return tx[fin], ty[fin]
        spike_idx = self._val(result_item, "spike_indices")
        if spike_idx is None or len(spike_idx) == 0 or not self._current_plot_data:
            return None, None
        time_arr = self._current_plot_data["time"]
        data_arr = self._current_plot_data["data"]
        valid = np.asarray(spike_idx, dtype=int)
        valid = valid[(valid >= 0) & (valid < len(data_arr))]
        return (time_arr[valid], data_arr[valid]) if len(valid) > 0 else (None, None)

    def _resolve_trace_event_coords(
        self, plot_cfg: Dict[str, Any], result_item: Any
    ) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
        """Resolve ``(x, y)`` event marker coordinates, preferring explicit per-trial peaks when pooled."""
        ev_key = str(plot_cfg.get("events_key", "event_times"))
        ev_times = self._val(result_item, ev_key)
        if ev_times is None or len(ev_times) == 0 or not self._current_plot_data:
            return None, None
        ev_arr = np.asarray(ev_times, dtype=float)
        pk_key = "_ap_event_peaks" if ev_key == "_ap_event_times" else f"{ev_key}_peaks"
        ev_pks = self._val(result_item, pk_key)
        if ev_pks is not None and len(ev_pks) == len(ev_arr):
            py = np.asarray(ev_pks, dtype=float)
            fin = np.isfinite(ev_arr) & np.isfinite(py)
            if np.any(fin):
                return ev_arr[fin], py[fin]
        time_arr = self._current_plot_data["time"]
        data_arr = self._current_plot_data["data"]
        idx = np.clip(np.searchsorted(time_arr, ev_arr, side="left"), 0, len(time_arr) - 1)
        prev = np.clip(idx - 1, 0, len(time_arr) - 1)
        idx = np.where(np.abs(time_arr[prev] - ev_arr) < np.abs(time_arr[idx] - ev_arr), prev, idx)
        return time_arr[idx], data_arr[idx]

    def _val(self, obj, key, default=None):
        """Extract a value from either a dict or an object attribute."""
        if key is None:
            return default
        if isinstance(obj, dict):
            return obj.get(key, default)
        if isinstance(key, str) and hasattr(obj, key):
            return getattr(obj, key)
        return default

    def _viz_markers(self, cfg, result):
        x_key = cfg.get("x")
        y_key = cfg.get("y")
        x_data = self._val(result, x_key)
        if x_data is None and isinstance(result, dict) and "metrics" in result:
            x_data = result["metrics"].get(x_key)
        y_data = self._val(result, y_key)
        if y_data is None and isinstance(result, dict) and "metrics" in result:
            y_data = result["metrics"].get(y_key)
        if isinstance(x_data, (int, float, np.number)) and not isinstance(x_data, bool):
            x_data = [float(x_data)]
        elif isinstance(x_data, np.ndarray) and x_data.ndim == 0:
            x_data = [float(x_data)]
        if isinstance(y_data, (int, float, np.number)) and not isinstance(y_data, bool):
            y_data = [float(y_data)]
        elif isinstance(y_data, np.ndarray) and y_data.ndim == 0:
            y_data = [float(y_data)]
        if x_data is None:
            x_data = []
        if y_data is None:
            y_data = []
        if hasattr(x_data, "__len__") and hasattr(y_data, "__len__") and len(x_data) > 0 and len(y_data) > 0:
            try:
                x_arr = np.asarray(x_data, dtype=float)
                y_arr = np.asarray(y_data, dtype=float)
                valid = ~(np.isnan(x_arr) | np.isnan(y_arr))
                x_arr, y_arr = x_arr[valid], y_arr[valid]
                if len(x_arr) == 0:
                    return
            except (ValueError, TypeError):
                return
            from synaptipy.shared.plot_customization import get_scatter_size, get_scatter_symbol

            color = cfg.get("color")
            use_custom_primary = color is None or cfg.get("role") == "primary"
            scatter_size = int(cfg.get("size", get_scatter_size()))
            if use_custom_primary:
                scatter_pen, scatter_brush = get_scatter_pen_and_brush()
                symbol = cfg.get("symbol") or get_scatter_symbol()
            else:
                scatter_pen = pg.mkPen("#222222", width=0.8)
                scatter_brush = pg.mkBrush(color)
                symbol = cfg.get("symbol", "o")
            scatter = pg.ScatterPlotItem(
                x=x_arr, y=y_arr, size=scatter_size, symbol=symbol, pen=scatter_pen, brush=scatter_brush
            )
            if use_custom_primary:
                scatter._synaptipy_role = "scatter_markers"
                scatter._synaptipy_fixed_symbol = "symbol" in cfg
            scatter.setZValue(75)
            self.plot_widget.addItem(scatter)
            self._dynamic_plot_items.append(scatter)

    def _viz_brackets(self, cfg, result):
        data_key = cfg.get("data")
        bursts = self._val_with_metrics(result, data_key) or []
        if not bursts:
            return
        burst_vs = self._val_with_metrics(result, "_burst_spike_voltages") or []
        has_bv = isinstance(burst_vs, list) and len(burst_vs) == len(bursts)
        y_offset = 0.0
        y_span = 1.0
        if self._current_plot_data:
            try:
                d_arr = np.asarray(self._current_plot_data["data"], dtype=float)
                y_min = float(np.nanmin(d_arr))
                y_max = float(np.nanmax(d_arr))
                if has_bv:
                    flat_bv = [float(v) for sub in burst_vs for v in sub if np.isfinite(float(v))]
                    if flat_bv:
                        y_max = max(y_max, max(flat_bv))
                        y_min = min(y_min, min(flat_bv))
                y_span = float(y_max - y_min)
                if not np.isfinite(y_span) or y_span <= 0:
                    y_span = max(abs(y_max) * 0.1, 1.0)
                y_offset = y_max + 0.06 * y_span
            except Exception:
                y_offset = 0.0
        color = cfg.get("color", "r")
        drawn_bracket = False
        for b_idx, burst_spikes in enumerate(bursts):
            if len(burst_spikes) >= 2:
                b0, b1 = float(burst_spikes[0]), float(burst_spikes[-1])
                tick_h = 0.03 * y_span
                bx = [b0, b0, b1, b1]
                by = [y_offset - tick_h, y_offset, y_offset, y_offset - tick_h]
                item = pg.PlotCurveItem(bx, by, pen=pg.mkPen(color, width=3))
                item._synaptipy_role = "bracket"
                item.setZValue(82)
                self.plot_widget.addItem(item)
                self._dynamic_plot_items.append(item)
                drawn_bracket = True
                bs_arr = np.asarray(burst_spikes, dtype=float)
                if has_bv and len(burst_vs[b_idx]) == len(bs_arr):
                    bv_arr = np.asarray(burst_vs[b_idx], dtype=float)
                    s_pen, s_brush = get_scatter_pen_and_brush()
                    scatter = pg.ScatterPlotItem(x=bs_arr, y=bv_arr, size=8, pen=s_pen, brush=s_brush)
                    scatter._synaptipy_role = "scatter_markers"
                    self.plot_widget.addItem(scatter)
                    self._dynamic_plot_items.append(scatter)
                elif self._current_plot_data:
                    tv = np.asarray(self._current_plot_data["time"], dtype=float)
                    vv = np.asarray(self._current_plot_data["data"], dtype=float)
                    if len(tv) > 0 and len(vv) == len(tv):
                        si = np.clip(np.searchsorted(tv, bs_arr, side="left"), 0, len(tv) - 1)
                        prev = np.clip(si - 1, 0, len(tv) - 1)
                        si = np.where(np.abs(tv[prev] - bs_arr) < np.abs(tv[si] - bs_arr), prev, si)
                        s_pen, s_brush = get_scatter_pen_and_brush()
                        scatter = pg.ScatterPlotItem(x=tv[si], y=vv[si], size=8, pen=s_pen, brush=s_brush)
                        scatter._synaptipy_role = "scatter_markers"
                        self.plot_widget.addItem(scatter)
                        self._dynamic_plot_items.append(scatter)
        if drawn_bracket and self.plot_widget is not None:
            try:
                vb = self.plot_widget.getViewBox()
                (_, _), (cur_ymin, cur_ymax) = vb.viewRange()
                needed_top = y_offset + 0.05 * y_span
                if needed_top > cur_ymax:
                    self.plot_widget.setYRange(cur_ymin, needed_top, padding=0)
            except Exception:
                pass

    def _viz_vlines(self, cfg, result):
        data_key = cfg.get("data")
        vals = self._val(result, data_key)
        if vals is None and isinstance(result, dict):
            metrics = result.get("metrics")
            if isinstance(metrics, dict):
                vals = metrics.get(data_key)
            if vals is None:
                payload = result.get("plot_payload")
                if isinstance(payload, dict):
                    vals = payload.get(data_key)
        color = cfg.get("color")
        if isinstance(vals, (int, float, np.number)) and not isinstance(vals, bool):
            vals = [float(vals)]
        elif isinstance(vals, np.ndarray) and vals.ndim == 0:
            vals = [float(vals)]
        for x in vals if vals is not None else []:
            try:
                if x is None or not np.isfinite(float(x)):
                    continue
            except (TypeError, ValueError):
                continue
            if color is None:
                pen = get_hv_line_pen()
            else:
                c_obj = pg.mkColor(color)
                c_obj.setAlpha(int(cfg.get("alpha", 115)))
                pen = pg.mkPen(c_obj, width=float(cfg.get("width", 1.2)), style=QtCore.Qt.DashLine)
            line = pg.InfiniteLine(pos=float(x), angle=90, pen=pen)
            if color is None:
                line._synaptipy_role = "hv_line"
            self.plot_widget.addItem(line)
            self._dynamic_plot_items.append(line)

    def _viz_hlines(self, cfg, result):
        data_keys = cfg.get("data", [])
        if isinstance(data_keys, str):
            data_keys = [data_keys]
        color = cfg.get("color", "r")
        styles = cfg.get("styles", ["solid"] * len(data_keys))
        for idx, key in enumerate(data_keys):
            y = self._val_with_metrics(result, key)
            try:
                if y is None or not np.isfinite(float(y)):
                    continue
            except (TypeError, ValueError):
                continue
            s = styles[idx] if idx < len(styles) else "solid"
            ps = QtCore.Qt.DashLine if s == "dash" else QtCore.Qt.SolidLine
            line = pg.InfiniteLine(pos=float(y), angle=0, pen=pg.mkPen(color, width=2, style=ps))
            self.plot_widget.addItem(line)
            self._dynamic_plot_items.append(line)

    def _viz_interactive_region(self, cfg):
        param_keys = cfg.get("data", ["baseline_start", "baseline_end"])
        start_val = 0.0
        end_val = 0.1
        widgets = self.param_generator.widgets if hasattr(self, "param_generator") else {}
        if len(param_keys) >= 2:
            if param_keys[0] in widgets:
                start_val = float(widgets[param_keys[0]].value())
            if param_keys[1] in widgets:
                end_val = float(widgets[param_keys[1]].value())

        if getattr(self, "_interactive_region_created", False) and self._custom_interactive_region is not None:
            if self.plot_widget and self._custom_interactive_region not in self.plot_widget.items:
                self.plot_widget.addItem(self._custom_interactive_region)
            if not self._syncing_regions:
                self._syncing_regions = True
                try:
                    self._custom_interactive_region.setRegion([start_val, end_val])
                finally:
                    self._syncing_regions = False
            return

        color_spec = cfg.get("color")
        if color_spec is not None:
            c_obj = pg.mkColor(color_spec)
            brush = pg.mkBrush(c_obj.red(), c_obj.green(), c_obj.blue(), 50)
            pen = pg.mkPen(c_obj.red(), c_obj.green(), c_obj.blue(), 150)
        else:
            brush = pg.mkBrush(50, 50, 200, 50)
            pen = pg.mkPen(50, 50, 200, 150)

        region = pg.LinearRegionItem(
            values=[start_val, end_val],
            orientation="vertical",
            brush=brush,
            pen=pen,
            movable=True,
        )
        if self.plot_widget:
            self.plot_widget.addItem(region)
        self._custom_interactive_region = region
        self._custom_interactive_regions.append(region)
        self._interactive_region_created = True

        def on_region_changed():
            if self._syncing_regions:
                return
            self._syncing_regions = True
            try:
                mn, mx = region.getRegion()
                if hasattr(self, "param_generator") and len(param_keys) >= 2:
                    w_map = self.param_generator.widgets
                    if param_keys[0] in w_map:
                        b0 = w_map[param_keys[0]].blockSignals(True)
                        w_map[param_keys[0]].setValue(mn)
                        w_map[param_keys[0]].blockSignals(b0)
                    if param_keys[1] in w_map:
                        b1 = w_map[param_keys[1]].blockSignals(True)
                        w_map[param_keys[1]].setValue(mx)
                        w_map[param_keys[1]].blockSignals(b1)
            finally:
                self._syncing_regions = False
            self._on_param_changed()

        region.sigRegionChangeFinished.connect(on_region_changed)

        if len(param_keys) >= 2:
            s_w = widgets.get(param_keys[0])
            e_w = widgets.get(param_keys[1])
            if s_w is not None and e_w is not None:

                def on_spinboxes_changed():
                    if self._syncing_regions:
                        return
                    self._syncing_regions = True
                    try:
                        region.setRegion([float(s_w.value()), float(e_w.value())])
                    finally:
                        self._syncing_regions = False

                if hasattr(s_w, "valueChanged"):
                    s_w.valueChanged.connect(on_spinboxes_changed)
                if hasattr(e_w, "valueChanged"):
                    e_w.valueChanged.connect(on_spinboxes_changed)

    def _viz_event_markers(self, cfg, result):
        """Update interactive event markers from result."""
        if (
            isinstance(result, dict)
            and "metrics" in result
            and "event_indices" not in result
            and "_result_obj" not in result
        ):
            result = result["metrics"]
        raw_metrics = result if isinstance(result, dict) else {}
        # Unwrap _result_obj stored inside a metrics dict
        if isinstance(result, dict) and "_result_obj" in result:
            result = result["_result_obj"]
        is_obj = hasattr(result, "event_indices")
        event_indices = (
            result.event_indices if is_obj else (result.get("event_indices") if isinstance(result, dict) else None)
        )
        orig_amps = (
            getattr(result, "event_amplitudes", None)
            if is_obj
            else (
                result.get("event_amplitudes")
                if isinstance(result, dict) and result.get("event_amplitudes") is not None
                else raw_metrics.get("event_amplitudes")
            )
        )

        self._detected_event_amplitudes.clear()
        self._detected_event_coords = None
        self._detector_uses_signed_amplitudes = False

        ev_t = raw_metrics.get("_event_times", raw_metrics.get("event_times"))
        ev_p = raw_metrics.get("_event_peaks", raw_metrics.get("event_peaks"))
        if ev_t is None and is_obj:
            ev_t = getattr(result, "event_times", None)
        if ev_p is None and is_obj:
            ev_p = getattr(result, "event_peaks", None)
        if isinstance(ev_t, (list, tuple, np.ndarray)) and isinstance(ev_p, (list, tuple, np.ndarray)):
            if len(ev_t) > 0 and len(ev_t) == len(ev_p):
                self._detected_event_coords = (np.asarray(ev_t, dtype=float), np.asarray(ev_p, dtype=float))

        has_events = (event_indices is not None and len(event_indices) > 0) or self._detected_event_coords is not None
        if event_indices is not None or self._detected_event_coords is not None:
            idx_arr = np.asarray(event_indices if event_indices is not None else [], dtype=int)
            n_det = len(self._detected_event_coords[0]) if self._detected_event_coords is not None else len(idx_arr)
            if orig_amps is not None and len(orig_amps) == len(idx_arr):
                amp_arr = np.asarray(orig_amps, dtype=float)
                for e_idx, e_amp in zip(idx_arr, amp_arr):
                    if np.isfinite(e_amp):
                        self._detected_event_amplitudes[int(e_idx)] = float(e_amp)
                if any(v < 0 for v in self._detected_event_amplitudes.values()):
                    self._detector_uses_signed_amplitudes = True

            if self._event_count_text_item is None and self.plot_widget is not None and has_events:
                from synaptipy.shared.draggable_text_item import DraggableTextItem

                self._event_count_text_item = DraggableTextItem(
                    text=f"Events: {n_det}",
                    anchor=(1, 1),
                    color=(255, 255, 255),
                    fill=(0, 0, 0, 170),
                )
                self._event_count_text_item.setZValue(105)
                self.plot_widget.addItem(self._event_count_text_item)

            self._current_event_indices = list(idx_arr)
            self._refresh_event_markers(from_auto_viz=True)
        else:
            self._current_event_indices = []
            if self._event_markers_item:
                self._event_markers_item.setVisible(False)
            if self._event_count_text_item:
                self._event_count_text_item.setVisible(False)

    def _viz_threshold_line(self, cfg, result):
        """Update threshold line position from result."""
        plot_level = self._val(result, "_plot_threshold_level")
        base_med = self._val(result, "_baseline_median")
        if plot_level is not None and np.isfinite(float(plot_level)) and self._threshold_line:
            self._threshold_line._synaptipy_baseline_median = float(base_med) if base_med is not None else None
            self._threshold_line.setValue(float(plot_level))
            self._threshold_line.setVisible(True)
            return

        threshold_val = self._val(result, "threshold")
        if threshold_val is None:
            threshold_val = self._val(result, "threshold_value")
        if threshold_val is not None and np.isfinite(float(threshold_val)) and self._threshold_line:
            self._threshold_line._synaptipy_baseline_median = None
            self._threshold_line.setValue(float(threshold_val))
            self._threshold_line.setVisible(True)
        elif self._threshold_line:
            self._threshold_line.setVisible(False)

    def _viz_artifact_overlay(self, cfg, result):
        """Draw artifact mask as a green overlay on the trace."""
        if not self._artifact_curve_item:
            return
        artifact_mask = self._val(result, "artifact_mask")
        if artifact_mask is None and isinstance(result, dict) and "_result_obj" in result:
            artifact_mask = getattr(result["_result_obj"], "artifact_mask", None)
        if artifact_mask is not None and self._current_plot_data:
            full_data = self._current_plot_data["data"]
            full_time = self._current_plot_data["time"]
            mask_arr = np.asarray(artifact_mask, dtype=bool)
            if len(full_data) == len(mask_arr):
                overlay = full_data.copy().astype(float)
                overlay[~mask_arr] = np.nan
                self._artifact_curve_item.setData(full_time, overlay, connect="finite")
                self._artifact_curve_item.setVisible(True)
            else:
                self._artifact_curve_item.setVisible(False)
        else:
            self._artifact_curve_item.setVisible(False)

    def _viz_artifact_cleaned_trace(self, results):
        """Overlay the AnalysePPR artefact-subtracted trace waveform so markers and fits sit on the cleaned signal."""
        if not self.plot_widget or not self._current_plot_data:
            return
        clean_tr = self._val_with_metrics(results, "_artifact_cleaned_trace")
        if clean_tr is None:
            return
        full_time = self._current_plot_data["time"]
        clean_arr = np.asarray(clean_tr, dtype=float)
        if len(clean_arr) != len(full_time):
            return
        curve = pg.PlotCurveItem(
            x=full_time,
            y=clean_arr,
            pen=pg.mkPen(color=(31, 119, 180, 235), width=1.6),
            connect="finite",
        )
        curve._synaptipy_role = "artifact_cleaned_trace"
        curve.setZValue(45)
        self.plot_widget.addItem(curve)
        self._dynamic_plot_items.append(curve)

    def _viz_result_hlines(self, cfg, result):
        """Draw h-lines from named result keys (preferring raw-trace ``_plot_<key>`` coordinates when present)."""
        keys = cfg.get("keys", [])
        colors = cfg.get("colors", {})  # mapping key -> color string
        for key in keys:
            y = self._val_with_metrics(result, f"_plot_{key}") if not str(key).startswith("_plot_") else None
            if y is None:
                y = self._val_with_metrics(result, key)
            if y is not None and not np.isnan(y):
                color = colors.get(key, "b")
                if key not in self._result_hlines:
                    line = pg.InfiniteLine(angle=0, pen=pg.mkPen(color, style=QtCore.Qt.PenStyle.DashLine))
                    self.plot_widget.addItem(line)
                    self._result_hlines[key] = line
                self._result_hlines[key].setValue(y)
                self._result_hlines[key].setVisible(True)
            elif key in self._result_hlines:
                self._result_hlines[key].setVisible(False)

    def _on_overlay_label_offset_changed(self, label_key: str, dx: Optional[float], dy: Optional[float]) -> None:
        """Persist or clear user-dragged ``(dx, dy)`` offset for a dynamic overlay label."""
        if dx is None or dy is None:
            self._overlay_label_offsets.pop(label_key, None)
        else:
            self._overlay_label_offsets[label_key] = (float(dx), float(dy))

    def _add_fit_tau_badge(
        self,
        cfg: Dict[str, Any],
        tau_val: float,
        x_arr: np.ndarray,
        y_arr: np.ndarray,
        *,
        badge_text: Optional[str] = None,
    ) -> None:
        """Render a draggable ``tau = ... ms`` annotation badge with a leader line to the fit curve."""
        from synaptipy.shared.draggable_text_item import DraggableTextItem

        valid_idx = np.flatnonzero(np.isfinite(x_arr) & np.isfinite(y_arr))
        mid_i = int(valid_idx[len(valid_idx) // 2]) if len(valid_idx) > 0 else len(x_arr) // 2
        anchor_xy = (float(x_arr[mid_i]), float(y_arr[mid_i]))

        x_min, x_max = float(np.nanmin(x_arr)), float(np.nanmax(x_arr))
        y_min, y_max = float(np.nanmin(y_arr)), float(np.nanmax(y_arr))
        is_rising_recovery = len(valid_idx) >= 2 and float(y_arr[valid_idx[-1]]) > float(y_arr[valid_idx[0]])
        if cfg.get("role") == "secondary_fit" or is_rising_recovery:
            default_x = x_min + 0.65 * (x_max - x_min)
            default_y = y_min + 0.35 * (y_max - y_min)
        else:
            default_x = x_min + 0.55 * (x_max - x_min)
            default_y = y_min + 0.85 * (y_max - y_min)

        label_key = f"{self.analysis_name}:{cfg.get('x')}:{cfg.get('y')}:{cfg.get('tau_key') or 'primary'}"
        text_item = DraggableTextItem(
            text=badge_text or f"tau = {float(tau_val):.2f} ms",
            anchor=(0, 1),
            color=(255, 255, 255),
            fill=(0, 0, 0, 175),
            on_offset_changed=lambda dx, dy, k=label_key: self._on_overlay_label_offset_changed(k, dx, dy),
        )
        text_item.setZValue(95)
        text_item.bind_leader(self.plot_widget, anchor_xy)
        text_item.set_default_pos(default_x, default_y, leader_target=anchor_xy)
        if label_key in self._overlay_label_offsets:
            saved_dx, saved_dy = self._overlay_label_offsets[label_key]
            text_item.apply_offset(saved_dx, saved_dy)

        try:
            self.plot_widget.addItem(text_item, ignoreBounds=True)
        except TypeError:
            self.plot_widget.addItem(text_item)
        self._dynamic_plot_items.append(text_item)

    def _viz_overlay_fit(self, cfg, result):
        """Draw a fit curve overlay on the main plot (e.g. exponential fit for Tau or idealized trace)."""
        from synaptipy.shared.plot_customization import get_overlay_fit_pen

        x_key = cfg.get("x")
        y_key = cfg.get("y")
        x_data = self._val_with_metrics(result, x_key)
        y_data = self._val_with_metrics(result, y_key)
        if x_data is None or y_data is None:
            return
        try:
            x_arr = np.asarray(x_data, dtype=float)
            y_arr = np.asarray(y_data, dtype=float)
        except (ValueError, TypeError):
            return
        if len(x_arr) < 2 or len(y_arr) < 2:
            return
        if np.all(np.isnan(x_arr)) or np.all(np.isnan(y_arr)):
            return
        if cfg.get("role") == "secondary_fit":
            color = cfg.get("color", "#ff8c00")
            width = float(cfg.get("width", 2.0))
            pen = pg.mkPen(color, width=width, style=QtCore.Qt.PenStyle.DashLine)
            curve = pg.PlotCurveItem(x=x_arr, y=y_arr, pen=pen, connect="finite")
        else:
            pen = get_overlay_fit_pen()
            curve = pg.PlotCurveItem(x=x_arr, y=y_arr, pen=pen, connect="finite")
            curve._synaptipy_role = "overlay_fit"
        curve.setZValue(70)
        self.plot_widget.addItem(curve)
        self._dynamic_plot_items.append(curve)

        # Statistical annotation positioned cleanly within the fitted span (draggable by user)
        tau_key = cfg.get("tau_key")
        tau = self._val_with_metrics(result, tau_key) if tau_key else None
        badge_txt: Optional[str] = None
        if cfg.get("role") == "secondary_fit" or tau_key == "tau_decay_after_stimulus_ms":
            if tau is not None and np.isfinite(float(tau)):
                badge_txt = f"tau_off = {float(tau):.2f} ms"
        elif not cfg.get("suppress_tau_badge", False):
            tf = self._val_with_metrics(result, "tau_fast_ms")
            ts = self._val_with_metrics(result, "tau_slow_ms")
            if tf is not None and ts is not None and np.isfinite(float(tf)) and np.isfinite(float(ts)):
                tau = float(tf)
                badge_txt = f"tau_fast = {float(tf):.2f} ms, tau_slow = {float(ts):.2f} ms"
            else:
                if tau is None:
                    for fallback_key in ("tau_ms", "tau_fast_ms", "tau"):
                        tau = self._val_with_metrics(result, fallback_key)
                        if tau is not None:
                            break
                t_off = self._val_with_metrics(result, "tau_decay_after_stimulus_ms")
                if tau is not None and t_off is not None and np.isfinite(float(t_off)):
                    badge_txt = f"tau_on = {float(tau):.2f} ms"
        if tau is not None and np.isfinite(float(tau)) and not cfg.get("suppress_tau_badge", False):
            self._add_fit_tau_badge(cfg, float(tau), x_arr, y_arr, badge_text=badge_txt)

    # ------------------------------------------------------------------
    # fill_between helpers
    # ------------------------------------------------------------------

    def _resolve_fill_y2(self, y2_data, y1_len: int) -> np.ndarray:
        """Convert the y2 config value (array, scalar, or None) to a NumPy array."""
        if y2_data is None:
            return np.zeros(y1_len)
        try:
            y2_scalar = float(y2_data)
            return np.full(y1_len, y2_scalar)
        except (TypeError, ValueError):
            pass
        try:
            return np.asarray(y2_data, dtype=float)
        except (ValueError, TypeError):
            return np.zeros(y1_len)

    def _resolve_fill_brush(self, cfg):
        """Return a QBrush from ``brush``/``color`` in cfg or user AUC customization."""
        brush_spec = cfg.get("brush")
        color_spec = cfg.get("color")
        if brush_spec is not None:
            return pg.mkBrush(*brush_spec)
        if color_spec is not None:
            if isinstance(color_spec, (list, tuple)):
                return pg.mkBrush(*color_spec)
            return pg.mkBrush(color_spec)
        from synaptipy.shared.plot_customization import get_auc_brush

        return get_auc_brush()

    def _prepare_fill_arrays(self, x_data, y1_data, y2_data):
        """Validate, convert, and NaN-filter arrays for fill_between.

        Returns a ``(x_arr, y1_arr, y2_arr)`` triple or ``None`` when the
        arrays are invalid or entirely NaN.
        """
        try:
            x_arr = np.asarray(x_data, dtype=float)
            y1_arr = np.asarray(y1_data, dtype=float)
        except (ValueError, TypeError):
            return None
        if len(x_arr) < 2 or len(y1_arr) < 2 or len(x_arr) != len(y1_arr):
            return None
        y2_arr = self._resolve_fill_y2(y2_data, len(y1_arr))
        valid = ~(np.isnan(x_arr) | np.isnan(y1_arr) | np.isnan(y2_arr))
        if not np.any(valid):
            return None
        x_arr, y1_arr, y2_arr = x_arr[valid], y1_arr[valid], y2_arr[valid]
        if len(x_arr) < 2:
            return None
        return x_arr, y1_arr, y2_arr

    def _val_with_metrics(self, result, key):
        """Extract *key* from canonical analysis metrics, plot_payload, or top-level dict."""
        if key is None:
            return None
        if isinstance(result, dict):
            metrics = result.get("metrics")
            if isinstance(metrics, dict):
                val = self._val(metrics, key)
                if val is not None:
                    return val
            payload = result.get("plot_payload")
            if isinstance(payload, dict):
                val = self._val(payload, key)
                if val is not None:
                    return val
        return self._val(result, key)

    @staticmethod
    def _is_multi_segment_fill(seq: Any) -> bool:
        """True when *seq* is a sequence of per-event 1-D coordinate arrays rather than one 1-D curve."""
        if isinstance(seq, np.ndarray):
            return seq.dtype == object and seq.ndim == 1 and seq.size > 0
        if not isinstance(seq, (list, tuple)) or len(seq) == 0:
            return False
        first = seq[0]
        return isinstance(first, (list, tuple, np.ndarray))

    def _iter_fill_segments(self, x_data: Any, y1_data: Any, y2_data: Any):
        """Yield validated ``(x_arr, y1_arr, y2_arr)`` triples for single- or multi-event fills."""
        if not self._is_multi_segment_fill(x_data):
            arrays = self._prepare_fill_arrays(x_data, y1_data, y2_data)
            if arrays is not None:
                yield arrays
            return

        if not isinstance(y1_data, (list, tuple, np.ndarray)):
            return
        n_segs = min(len(x_data), len(y1_data))
        y2_is_seq = isinstance(y2_data, (list, tuple, np.ndarray)) and len(y2_data) == n_segs
        for idx in range(n_segs):
            y2_item = y2_data[idx] if y2_is_seq else y2_data
            arrays = self._prepare_fill_arrays(x_data[idx], y1_data[idx], y2_item)
            if arrays is not None:
                yield arrays

    def _viz_fill_between(self, cfg, result):
        """Draw shaded region(s) between curves (y1 and y2) for single or multiple detected events.

        Values are read from ``result['metrics']`` (with fallback to ``plot_payload`` / top-level).
        Both single 1-D curves and lists of per-event 1-D segments are supported.
        """
        if not self.plot_widget:
            return

        x_data = self._val_with_metrics(result, cfg.get("x"))
        y1_data = self._val_with_metrics(result, cfg.get("y1"))
        y2_data = self._val_with_metrics(result, cfg.get("y2"))

        if x_data is None or y1_data is None:
            log.debug("_viz_fill_between: missing x or y1 data, skipping.")
            return

        segments = list(self._iter_fill_segments(x_data, y1_data, y2_data))
        if not segments:
            log.debug("_viz_fill_between: arrays invalid or all-NaN, skipping.")
            return

        brush = self._resolve_fill_brush(cfg)
        pen_none = pg.mkPen(None)
        is_default_auc_role = cfg.get("brush") is None and cfg.get("color") is None

        for x_arr, y1_arr, y2_arr in segments:
            curve1 = pg.PlotCurveItem(x=x_arr, y=y1_arr, pen=pen_none)
            curve2 = pg.PlotCurveItem(x=x_arr, y=y2_arr, pen=pen_none)
            curve1._synaptipy_role = "skip_pen_update"
            curve2._synaptipy_role = "skip_pen_update"
            fill = pg.FillBetweenItem(curve1, curve2, brush=brush)
            fill.setZValue(25)
            if is_default_auc_role:
                fill._synaptipy_role = "auc_fill"
            self.plot_widget.addItem(fill)
            self._dynamic_plot_items.extend([curve1, curve2, fill])

    @staticmethod
    def _coerce_time_bounds_pairs(start: Any, end: Any) -> List[Tuple[float, float]]:
        """Normalise scalar or sequence ``(start, end)`` values into ``[(s0, e0), ...]`` pairs."""
        if start is None or end is None:
            return []
        if isinstance(start, (list, tuple, np.ndarray)) and isinstance(end, (list, tuple, np.ndarray)):
            s_seq = np.asarray(start, dtype=object).ravel()
            e_seq = np.asarray(end, dtype=object).ravel()
            pairs: List[Tuple[float, float]] = []
            for s_item, e_item in zip(s_seq, e_seq):
                try:
                    sf, ef = float(s_item), float(e_item)
                    if np.isfinite(sf) and np.isfinite(ef) and ef >= sf:
                        pairs.append((sf, ef))
                except (TypeError, ValueError):
                    continue
            return pairs
        try:
            sf, ef = float(start), float(end)
            return [(sf, ef)] if (np.isfinite(sf) and np.isfinite(ef) and ef >= sf) else []
        except (TypeError, ValueError):
            return []

    @staticmethod
    def _mask_blanked_spans_in_segment(t_seg: np.ndarray, y_seg: np.ndarray, blanked_spans: Any) -> np.ndarray:
        """Replace samples inside blanked spike windows with NaN so orange trace_overlay skips blanked spikes."""
        if not blanked_spans:
            return y_seg
        out = np.asarray(y_seg, dtype=float).copy()
        for pair in blanked_spans:
            if isinstance(pair, (list, tuple, np.ndarray)) and len(pair) >= 2:
                b0, b1 = float(pair[0]), float(pair[1])
                if np.isfinite(b0) and np.isfinite(b1) and b1 >= b0:
                    out[(t_seg >= b0) & (t_seg <= b1)] = np.nan
        return out

    def _slice_trace_overlay_pairs(
        self,
        time_arr: np.ndarray,
        data_arr: np.ndarray,
        pairs: List[Tuple[float, float]],
        blanked_spans: Any,
    ) -> List[Tuple[np.ndarray, np.ndarray]]:
        """Slice ``(time_arr, data_arr)`` across *pairs* while masking *blanked_spans*."""
        is_monotonic = len(time_arr) <= 1 or bool(np.all(time_arr[1:] >= time_arr[:-1]))
        segs: List[Tuple[np.ndarray, np.ndarray]] = []
        for s_val, e_val in pairs:
            if is_monotonic:
                i0 = int(np.searchsorted(time_arr, s_val, side="left"))
                i1 = int(np.searchsorted(time_arr, e_val, side="right"))
                if i1 <= i0:
                    continue
                t_seg, raw_y = time_arr[i0:i1], data_arr[i0:i1]
            else:
                mask = (time_arr >= s_val) & (time_arr <= e_val)
                if not np.any(mask):
                    continue
                t_seg, raw_y = time_arr[mask], data_arr[mask]
            y_seg = self._mask_blanked_spans_in_segment(t_seg, raw_y, blanked_spans)
            if not np.all(np.isnan(y_seg)):
                segs.append((t_seg, y_seg))
        return segs

    def _collect_pulse_grouped_trial_overlays(
        self,
        channel: Any,
        per_tr: List[Any],
        merged_pairs: List[Tuple[float, float]],
        is_baseline_role: bool,
    ) -> Optional[List[Tuple[np.ndarray, np.ndarray]]]:
        """Build one NaN-separated ``(t, y)`` segment per merged pulse window across all individual trials."""
        from synaptipy.application.controllers.analysis_plot_manager import AnalysisPlotManager

        trial_traces: List[Tuple[np.ndarray, np.ndarray, Any]] = []
        for tr_idx, sw_m in per_tr:
            if not isinstance(sw_m, dict):
                continue
            raw_d = channel.get_data(int(tr_idx))
            raw_t = channel.get_relative_time_vector(int(tr_idx))
            if raw_d is None or raw_t is None:
                continue
            proc_d = AnalysisPlotManager._preprocess_sweep_cached(
                channel,
                int(tr_idx),
                raw_d,
                raw_t,
                self._active_preprocessing_settings,
                self._pipeline_process_adapter,
            )
            t_arr = np.asarray(raw_t, dtype=float)
            clean_sw = sw_m.get("_artifact_cleaned_trace")
            d_arr = (
                np.asarray(clean_sw, dtype=float)
                if (clean_sw is not None and len(clean_sw) == len(t_arr))
                else np.asarray(proc_d, dtype=float)
            )
            bl_sp = None if is_baseline_role else sw_m.get("_blanked_spike_spans")
            trial_traces.append((t_arr, d_arr, bl_sp))
        if not trial_traces:
            return None

        grouped: List[Tuple[np.ndarray, np.ndarray]] = []
        for pair in merged_pairs:
            sub_segs: List[Tuple[np.ndarray, np.ndarray]] = []
            for t_arr, d_arr, bl_sp in trial_traces:
                sub_segs.extend(self._slice_trace_overlay_pairs(t_arr, d_arr, [pair], bl_sp))
            if len(sub_segs) == 1:
                grouped.append(sub_segs[0])
            elif len(sub_segs) > 1:
                grouped.append(_concat_nan_segments(sub_segs))
        return grouped if grouped else None

    def _collect_pooled_trial_overlay_segments(
        self,
        start_key: Any,
        end_key: Any,
        is_baseline_role: bool,
        result: Any,
    ) -> Optional[List[Tuple[np.ndarray, np.ndarray]]]:
        """Slice each trial's own preprocessed trace when pooled ``_per_trial_raw`` is active."""
        n_tr_an = self._val_with_metrics(result, "trial_count_analyzed")
        per_tr = self._val_with_metrics(result, "_per_trial_raw")
        if not (isinstance(n_tr_an, int) and n_tr_an > 1 and isinstance(per_tr, list) and per_tr):
            return None
        if not (self._selected_item_recording and self.signal_channel_combobox and isinstance(start_key, str)):
            return None
        channel = self._selected_item_recording.channels.get(self.signal_channel_combobox.currentData())
        if channel is None:
            return None
        if start_key == "_window_starts_s":
            merged_pairs = self._coerce_time_bounds_pairs(
                self._val_with_metrics(result, start_key),
                self._val_with_metrics(result, end_key),
            )
            return self._collect_pulse_grouped_trial_overlays(channel, per_tr, merged_pairs, is_baseline_role)
        from synaptipy.application.controllers.analysis_plot_manager import AnalysisPlotManager

        all_segs: List[Tuple[np.ndarray, np.ndarray]] = []
        for tr_idx, sw_m in per_tr:
            if not isinstance(sw_m, dict):
                continue
            pairs = self._coerce_time_bounds_pairs(sw_m.get(start_key), sw_m.get(end_key))
            if not pairs:
                continue
            raw_d = channel.get_data(int(tr_idx))
            raw_t = channel.get_relative_time_vector(int(tr_idx))
            if raw_d is None or raw_t is None:
                continue
            proc_d = AnalysisPlotManager._preprocess_sweep_cached(
                channel,
                int(tr_idx),
                raw_d,
                raw_t,
                self._active_preprocessing_settings,
                self._pipeline_process_adapter,
            )
            t_arr = np.asarray(raw_t, dtype=float)
            clean_sw = sw_m.get("_artifact_cleaned_trace")
            d_arr = (
                np.asarray(clean_sw, dtype=float)
                if (clean_sw is not None and len(clean_sw) == len(t_arr))
                else np.asarray(proc_d, dtype=float)
            )
            bl_sp = None if is_baseline_role else sw_m.get("_blanked_spike_spans")
            all_segs.extend(self._slice_trace_overlay_pairs(t_arr, d_arr, pairs, bl_sp))
        return all_segs if all_segs else None

    def _viz_trace_overlay(self, cfg, result):
        """Draw semi-transparent line segment(s) over the raw trace to highlight analyzed window(s).

        ``start_time`` and ``end_time`` may reference either scalar float values
        (single window) or equal-length sequences of floats (multi-pulse windows,
        e.g. every stimulus response window in Evoked, PPR, and STP).
        """
        if not self.plot_widget or not self._current_plot_data:
            return

        start_key = cfg.get("start_time")
        end_key = cfg.get("end_time")
        start = self._val(result, start_key)
        end = self._val(result, end_key)
        if isinstance(result, dict) and isinstance(result.get("metrics"), dict):
            if start is None and isinstance(start_key, str):
                start = result["metrics"].get(start_key)
            if end is None and isinstance(end_key, str):
                end = result["metrics"].get(end_key)

        if start is None:
            start = start_key
        if end is None:
            end = end_key

        pairs = self._coerce_time_bounds_pairs(start, end)
        if not pairs:
            return

        from synaptipy.shared.plot_customization import get_baseline_overlay_pen, get_trace_overlay_pen

        is_baseline_role = cfg.get("role") == "baseline_overlay"
        pen = get_baseline_overlay_pen() if is_baseline_role else get_trace_overlay_pen()
        if not is_baseline_role:
            has_fit = bool(
                self._val_with_metrics(result, "_event_fit_times") or self._val_with_metrics(result, "_ppr_fit_times")
            )
            if has_fit:
                soft_c = pen.color()
                soft_c.setAlpha(min(soft_c.alpha(), 55))
                pen = pg.mkPen(soft_c, width=max(1.2, pen.widthF() * 0.7))

        pooled_segs = self._collect_pooled_trial_overlay_segments(start_key, end_key, is_baseline_role, result)
        if pooled_segs is not None:
            segments = pooled_segs
        else:
            cur_ds = self._current_plot_data.get("data_source")
            if cur_ds == "average" and not self._should_render_waveform_average_curve("average"):
                ch_obj = (
                    self._selected_item_recording.channels.get(self.signal_channel_combobox.currentData())
                    if (self._selected_item_recording and self.signal_channel_combobox)
                    else None
                )
                n_tr_ch = int(getattr(ch_obj, "num_trials", 0) or 0) if ch_obj is not None else 0
                if ch_obj is None or n_tr_ch <= 0:
                    return
                synth_tr = [(ti, {}) for ti in range(n_tr_ch)]
                segments = self._collect_pulse_grouped_trial_overlays(ch_obj, synth_tr, pairs, is_baseline_role) or []
                if not segments:
                    return
            else:
                blanked_spans = None if is_baseline_role else self._val_with_metrics(result, "_blanked_spike_spans")
                time_arr = np.asarray(self._current_plot_data["time"], dtype=float)
                clean_tr = self._val_with_metrics(result, "_artifact_cleaned_trace")
                data_arr = (
                    np.asarray(clean_tr, dtype=float)
                    if (clean_tr is not None and len(clean_tr) == len(time_arr))
                    else np.asarray(self._current_plot_data["data"], dtype=float)
                )
                segments = self._slice_trace_overlay_pairs(time_arr, data_arr, pairs, blanked_spans)

        role = "baseline_overlay" if is_baseline_role else "trace_overlay"
        z_val = 58 if is_baseline_role else 60
        self._add_overlay_segments(segments, pen=pen, role=role, z_value=z_val)

    def _add_overlay_segments(
        self,
        segments: List[Tuple[np.ndarray, np.ndarray]],
        *,
        pen: Any,
        role: str,
        z_value: float,
    ) -> None:
        """Add *segments* as individual PlotCurveItems when <= 16, or one NaN-batched PlotCurveItem when > 16."""
        if not segments or not self.plot_widget:
            return
        if len(segments) > _NAN_BATCH_MIN_SEGMENTS:
            x_nan, y_nan = _concat_nan_segments(segments)
            curve = pg.PlotCurveItem(x=x_nan, y=y_nan, pen=pen, connect="finite")
            curve._synaptipy_role = role
            curve.setZValue(z_value)
            self.plot_widget.addItem(curve)
            self._dynamic_plot_items.append(curve)
            return

        for t_seg, y_seg in segments:
            curve = pg.PlotCurveItem(x=t_seg, y=y_seg, pen=pen, connect="finite")
            curve._synaptipy_role = role
            curve.setZValue(z_value)
            self.plot_widget.addItem(curve)
            self._dynamic_plot_items.append(curve)

    def _draw_baseline_calculation_windows(self, result) -> None:
        """Shade the exact baseline calculation window(s) and highlight sampled baseline trace points."""
        if not self.plot_widget:
            return
        calc_wins = self._val_with_metrics(result, "_baseline_calc_windows")
        if not calc_wins:
            bs0 = self._val_with_metrics(result, "_baseline_start_s")
            bs1 = self._val_with_metrics(result, "_baseline_end_s")
            if bs0 is not None and bs1 is not None:
                calc_wins = [[bs0, bs1]]
        if not calc_wins:
            return

        from synaptipy.shared.plot_customization import get_baseline_window_brush_and_pens

        win_brush, edge_pen, trace_pen = get_baseline_window_brush_and_pens()
        time_arr = self._current_plot_data.get("time") if self._current_plot_data else None
        data_arr = self._current_plot_data.get("data") if self._current_plot_data else None

        for pair in calc_wins:
            if not isinstance(pair, (list, tuple, np.ndarray)) or len(pair) < 2:
                continue
            w0, w1 = float(pair[0]), float(pair[1])
            if not (np.isfinite(w0) and np.isfinite(w1)) or w1 <= w0:
                continue
            reg = pg.LinearRegionItem(values=[w0, w1], movable=False, brush=win_brush, pen=edge_pen)
            reg._synaptipy_role = "baseline_window_region"
            reg.setZValue(-6)
            self.plot_widget.addItem(reg)
            self._dynamic_plot_items.append(reg)

            cur_ds = self._current_plot_data.get("data_source") if self._current_plot_data else None
            can_draw_bl_trace = cur_ds != "average" or self._should_render_waveform_average_curve("average")
            if time_arr is not None and data_arr is not None and len(time_arr) == len(data_arr) and can_draw_bl_trace:
                m_w = (time_arr >= w0) & (time_arr <= w1)
                if int(np.count_nonzero(m_w)) >= 2:
                    c_bl = pg.PlotCurveItem(x=time_arr[m_w], y=data_arr[m_w], pen=trace_pen, connect="finite")
                    c_bl._synaptipy_role = "baseline_calc_trace"
                    c_bl.setZValue(59)
                    self.plot_widget.addItem(c_bl)
                    self._dynamic_plot_items.append(c_bl)

    def _viz_baseline_curve_overlay(self, cfg, result):
        """Overlay continuous or per-event baseline / extrapolated baseline curve(s) and calculation window(s)."""
        if not self.plot_widget:
            return

        self._draw_baseline_calculation_windows(result)
        times_key = cfg.get("times_key", "_baseline_curve_x")
        values_key = cfg.get("values_key", "_baseline_curve_y")
        bx = self._val_with_metrics(result, times_key)
        by = self._val_with_metrics(result, values_key)
        if bx is None or by is None:
            return

        from synaptipy.shared.plot_customization import get_baseline_overlay_pen

        pen = get_baseline_overlay_pen()
        if self._is_multi_segment_fill(bx):
            x_list = list(bx)
            y_list = list(by) if isinstance(by, (list, tuple, np.ndarray)) else []
        else:
            x_list = [bx]
            y_list = [by]

        segments: List[Tuple[np.ndarray, np.ndarray]] = []
        for t_seg, v_seg in zip(x_list, y_list):
            try:
                t_arr = np.asarray(t_seg, dtype=float)
                v_arr = np.asarray(v_seg, dtype=float)
            except (TypeError, ValueError):
                continue
            if t_arr.size < 2 or v_arr.size != t_arr.size:
                continue
            segments.append((t_arr, v_arr))
        self._add_overlay_segments(segments, pen=pen, role="baseline_overlay", z_value=58)

    def _viz_blanked_spike_overlay(self, cfg, result):
        """Shade blanked suprathreshold spike windows and excluded spike area in a distinct color."""
        if not self.plot_widget:
            return

        x_list = self._val_with_metrics(result, cfg.get("x_key", "_blanked_spike_x"))
        y_list = self._val_with_metrics(result, cfg.get("y_key", "_blanked_spike_y"))
        base_list = self._val_with_metrics(result, cfg.get("base_key", "_blanked_spike_base"))
        spans = self._val_with_metrics(result, cfg.get("spans_key", "_blanked_spike_spans"))
        if not x_list and not spans:
            return

        from synaptipy.shared.plot_customization import (
            get_blanked_spike_brush,
            get_blanked_spike_pen,
            get_blanked_spike_region_brush,
        )

        area_brush = get_blanked_spike_brush()
        region_brush = get_blanked_spike_region_brush()
        outline_pen = get_blanked_spike_pen()
        no_pen = pg.mkPen(None)

        for pair in spans or []:
            if not isinstance(pair, (list, tuple, np.ndarray)) or len(pair) < 2:
                continue
            t0, t1 = float(pair[0]), float(pair[1])
            if not (np.isfinite(t0) and np.isfinite(t1)) or t1 <= t0:
                continue
            if (t1 - t0) < 0.005:
                mid = 0.5 * (t0 + t1)
                t0, t1 = mid - 0.0025, mid + 0.0025
            reg = pg.LinearRegionItem(values=[t0, t1], movable=False, brush=region_brush, pen=no_pen)
            reg._synaptipy_role = "blanked_spike_region"
            reg.setZValue(-8)
            self.plot_widget.addItem(reg)
            self._dynamic_plot_items.append(reg)

        for tx_seg, ty_seg, tb_seg in zip(x_list or [], y_list or [], base_list or []):
            try:
                tx = np.asarray(tx_seg, dtype=float)
                ty = np.asarray(ty_seg, dtype=float)
                tb = np.asarray(tb_seg, dtype=float)
            except (TypeError, ValueError):
                continue
            if tx.size < 2 or ty.size != tx.size or tb.size != tx.size:
                continue
            c_raw = pg.PlotCurveItem(x=tx, y=ty, pen=no_pen)
            c_floor = pg.PlotCurveItem(x=tx, y=tb, pen=no_pen)
            c_raw._synaptipy_role = "skip_pen_update"
            c_floor._synaptipy_role = "skip_pen_update"
            self.plot_widget.addItem(c_raw)
            self.plot_widget.addItem(c_floor)
            fill = pg.FillBetweenItem(c_raw, c_floor, brush=area_brush)
            fill._synaptipy_role = "blanked_spike_fill"
            fill.setZValue(14)
            self.plot_widget.addItem(fill)
            outline = pg.PlotCurveItem(x=tx, y=ty, pen=outline_pen, connect="finite")
            outline._synaptipy_role = "blanked_spike_outline"
            outline.setZValue(56)
            self.plot_widget.addItem(outline)
            self._dynamic_plot_items.extend([c_raw, c_floor, fill, outline])

        sp_tx = self._val_with_metrics(result, "_separated_spike_times")
        sp_ty = self._val_with_metrics(result, "_separated_spike_peaks")
        if sp_tx is not None and sp_ty is not None and len(sp_tx) > 0 and len(sp_tx) == len(sp_ty):
            try:
                sx_arr = np.asarray(sp_tx, dtype=float)
                sy_arr = np.asarray(sp_ty, dtype=float)
                fin = np.isfinite(sx_arr) & np.isfinite(sy_arr)
                if np.any(fin):
                    sp_c = outline_pen.color()
                    sp_brush = pg.mkBrush(sp_c.red(), sp_c.green(), sp_c.blue(), 220)
                    sp_pen = pg.mkPen("#2d114d", width=1.1)
                    sp_scatter = pg.ScatterPlotItem(
                        x=sx_arr[fin],
                        y=sy_arr[fin],
                        size=10,
                        symbol="t",
                        pen=sp_pen,
                        brush=sp_brush,
                    )
                    sp_scatter._synaptipy_role = "separated_spike_markers"
                    sp_scatter.setZValue(78)
                    self.plot_widget.addItem(sp_scatter)
                    self._dynamic_plot_items.append(sp_scatter)
            except (TypeError, ValueError):
                pass

    def _viz_event_fit_overlay(self, cfg, result):
        """Overlay fitted event curves (e.g. bi-exponential EPSP fits) on the raw trace."""
        if not self.plot_widget:
            return

        times_key = cfg.get("times_key", "_event_fit_times")
        values_key = cfg.get("values_key", "_event_fit_values")

        fit_times = self._val_with_metrics(result, times_key)
        fit_values = self._val_with_metrics(result, values_key)

        if fit_times is None or fit_values is None:
            return

        from synaptipy.shared.plot_customization import get_event_fit_overlay_pen

        pen = get_event_fit_overlay_pen()

        # Normalise to list of arrays (handle both single and multi-event cases)
        if isinstance(fit_times, np.ndarray) and fit_times.ndim == 1:
            fit_times_list = [fit_times]
            fit_values_list = [fit_values]
        else:
            fit_times_list = list(fit_times)
            fit_values_list = list(fit_values)

        segments: List[Tuple[np.ndarray, np.ndarray]] = []
        for t_arr, v_arr in zip(fit_times_list, fit_values_list):
            try:
                t_arr = np.asarray(t_arr, dtype=float)
                v_arr = np.asarray(v_arr, dtype=float)
            except (TypeError, ValueError):
                continue
            if t_arr.size < 2 or v_arr.size != t_arr.size:
                continue
            segments.append((t_arr, v_arr))
        self._add_overlay_segments(segments, pen=pen, role="event_fit_overlay", z_value=65)

    def _get_or_create_method_popup(self, popup_key: str, title: str, x_label: str, y_label: str):
        """Return (popup_win, plot_widget, curves_dict) keyed per sub-analysis so popups never collide."""
        entry = self._popup_plots_by_method.get(popup_key)
        if entry is not None:
            popup_win, plot_widget, curves = entry
            plot_widget.setLabel("bottom", x_label)
            plot_widget.setLabel("left", y_label)
            popup_win.setWindowTitle(title)
            if not popup_win.isVisible():
                popup_win.show()
            return popup_win, plot_widget, curves

        popup_win, plot_widget = self.export_manager.create_popup_plot(title, x_label, y_label, self)
        self._popup_windows.append(popup_win)
        curves: Dict[str, Any] = {}
        self._popup_plots_by_method[popup_key] = (popup_win, plot_widget, curves)
        return popup_win, plot_widget, curves

    def _sync_cached_activation_to_inactivation_widgets(self) -> None:
        """Populate Inactivation's Activation Boltzmann spinboxes from cached GUI Activation fit when enabled."""
        if self.analysis_name != "ion_inactivation" or not self._cached_ion_activation_fit:
            return
        widgets = getattr(self.param_generator, "widgets", {}) if hasattr(self, "param_generator") else {}
        use_cb = widgets.get("use_cached_activation")
        if isinstance(use_cb, QtWidgets.QCheckBox) and not use_cb.isChecked():
            return
        vh, sk = self._cached_ion_activation_fit
        for key, val in (("act_v_half_mv", vh), ("act_k_mv", sk)):
            w = widgets.get(key)
            if isinstance(w, QtWidgets.QDoubleSpinBox):
                b = w.blockSignals(True)
                w.setValue(float(val))
                w.blockSignals(b)

    def _cache_activation_fit_if_applicable(self, results: Any) -> None:
        """Cache valid Boltzmann (V_0.5, k) from ``ion_activation`` for cross-file Window Current overlay."""
        if self.analysis_name != "ion_activation" or results is None:
            return
        res_d = results.as_dict() if hasattr(results, "as_dict") else (results if isinstance(results, dict) else {})
        metrics = res_d.get("metrics", res_d) if isinstance(res_d, dict) else {}
        vh = metrics.get("v_half_mv")
        sk = metrics.get("slope_k_mv")
        if vh is not None and sk is not None and np.isfinite(float(vh)) and np.isfinite(float(sk)) and float(sk) > 0:
            self._cached_ion_activation_fit = (float(vh), float(sk))

    def _has_active_ljp_applied(self) -> bool:
        """Return True when the active GUI pipeline or Recording metadata already applied LJP subtraction."""
        pipe = getattr(self, "pipeline", None)
        if pipe is not None and hasattr(pipe, "get_steps"):
            for step in pipe.get_steps():
                if not isinstance(step, dict):
                    continue
                if (
                    str(step.get("type", "")).strip().lower() == "ljp"
                    and abs(float(step.get("ljp_mv", step.get("ljp_correction_mv", step.get("offset_mv", 0.0))) or 0.0))
                    > 1e-12
                ):
                    return True
        rec = getattr(self, "_selected_item_recording", None)
        if rec is None:
            return False
        rec_meta = getattr(rec, "metadata", None)
        if isinstance(rec_meta, dict) and abs(float(rec_meta.get("ljp_applied_mv", 0.0) or 0.0)) > 1e-12:
            return True
        history = list(getattr(rec, "preprocessing_history", None) or [])
        if isinstance(rec_meta, dict) and isinstance(rec_meta.get("processing_history"), list):
            history.extend(rec_meta["processing_history"])
        for entry in history:
            if not isinstance(entry, dict):
                continue
            op = str(entry.get("operation") or entry.get("step_name") or entry.get("type") or "").strip().lower()
            p_sub = entry.get("parameters") if isinstance(entry.get("parameters"), dict) else entry
            if (
                op in ("ljp", "ljp_correction")
                or abs(float(p_sub.get("ljp_mv", p_sub.get("ljp_correction_mv", 0.0)) or 0.0)) > 1e-12
            ):
                return True
        return False

    def _resolve_gui_single_command_trace(
        self,
        channel_obj: Any,
        data: Dict[str, Any],
        win_offset: int,
        sliced_len: int,
        full_len: int,
    ) -> Optional[np.ndarray]:
        """Extract or average the embedded DAC command waveform matching the active GUI data source."""
        raw_cmd = getattr(channel_obj, "current_data_trials", None) or []
        if not raw_cmd:
            return None
        ds = data.get("data_source") if isinstance(data, dict) else None
        if ds is None and self.data_source_combobox is not None:
            ds = self.data_source_combobox.currentData()
        cmd_arr: Optional[np.ndarray] = None
        if ds in ("average", "waveform_average"):
            n_tot = getattr(channel_obj, "num_trials", 0) or len(raw_cmd)
            idxs = (
                sorted(i for i in self._filtered_indices if 0 <= i < n_tot)
                if getattr(self, "_filtered_indices", None)
                else list(range(n_tot))
            )
            valid = [
                np.asarray(raw_cmd[i], dtype=np.float64)
                for i in idxs
                if 0 <= i < len(raw_cmd) and raw_cmd[i] is not None
            ]
            if valid:
                same_len = [arr for arr in valid if len(arr) == len(valid[0])]
                if same_len:
                    cmd_arr = np.mean(np.vstack(same_len), axis=0)
        else:
            t_idx = int(ds) if isinstance(ds, int) else 0
            if 0 <= t_idx < len(raw_cmd) and raw_cmd[t_idx] is not None:
                cmd_arr = np.asarray(raw_cmd[t_idx], dtype=np.float64)
        if cmd_arr is not None and full_len > 0 and len(cmd_arr) == full_len and 0 < sliced_len < full_len:
            cmd_arr = cmd_arr[win_offset : win_offset + sliced_len]
        return cmd_arr

    def _forward_gui_recording_context(self, params: Dict[str, Any]) -> None:
        """Copy ABF epochs, ProtocolMap, LJP state, and Session LJP onto *params*."""
        if self._has_active_ljp_applied():
            params.setdefault("_ljp_already_applied", True)
        rec = self._selected_item_recording
        if rec is not None:
            rec_meta = getattr(rec, "metadata", None)
            if isinstance(rec_meta, dict) and "abf_epochs" in rec_meta:
                params.setdefault("_abf_epochs", rec_meta["abf_epochs"])
                params.setdefault("_abf_holding_level", rec_meta.get("abf_holding_level", 0.0))
                params.setdefault("_abf_pre_epoch_samples", rec_meta.get("abf_pre_epoch_samples", 0))
            proto_map = getattr(rec, "protocol_map", None)
            if proto_map is not None:
                params.setdefault("_protocol_map", proto_map)
        try:
            from synaptipy.application.session_manager import SessionManager

            params.setdefault("_session_ljp_mv", float(SessionManager().liquid_junction_potential_mv))
        except (ImportError, RuntimeError, ValueError, TypeError):
            pass

    def _inject_single_trial_gui_context(
        self,
        func: Any,
        params: Dict[str, Any],
        channel_obj: Any,
        data: Dict[str, Any],
        win_offset: int,
        sliced_len: int,
        full_len: int,
        is_window_sliced: bool,
    ) -> None:
        """Forward DAC command waveforms, epoch metadata, and LJP guards to single-trial GUI runs."""
        try:
            sig = inspect.signature(func)
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                return
        except (TypeError, ValueError):
            return
        if is_window_sliced:
            params.setdefault("_window_restricted", True)
        if channel_obj is not None and "_command_trials" not in params:
            cmd_arr = self._resolve_gui_single_command_trace(channel_obj, data, win_offset, sliced_len, full_len)
            if cmd_arr is not None:
                params["_command_trials"] = [cmd_arr]
                params["_command_units"] = getattr(channel_obj, "current_units", None)
        self._forward_gui_recording_context(params)

    def _inject_multi_trial_ion_context(
        self,
        func: Any,
        params: Dict[str, Any],
        channel: Any,
        trial_iter: List[int],
        win_start: Any,
        win_end: Any,
        has_win: bool,
    ) -> None:
        """Inject DAC command waveforms, per-trial timestamps, epoch metadata, and Session LJP into ``**kwargs``."""
        try:
            sig = inspect.signature(func)
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                return
        except (TypeError, ValueError):
            return

        if has_win:
            params.setdefault("_window_restricted", True)
        if self.data_source_combobox is not None:
            cur_ds = self.data_source_combobox.currentData()
            if isinstance(cur_ds, int) and cur_ds in trial_iter:
                params.setdefault("_active_trial_pos", trial_iter.index(cur_ds))

        raw_cmd = getattr(channel, "current_data_trials", None) or []
        if raw_cmd and "_command_trials" not in params:
            cmd_list = []
            for idx_t in trial_iter:
                if 0 <= idx_t < len(raw_cmd) and raw_cmd[idx_t] is not None:
                    c_arr = np.asarray(raw_cmd[idx_t], dtype=np.float64)
                    t_vec = channel.get_relative_time_vector(idx_t)
                    if has_win and t_vec is not None and len(c_arr) == len(t_vec):
                        w_mask = (t_vec >= float(win_start)) & (t_vec <= float(win_end))
                        if np.sum(w_mask) >= 2:
                            c_arr = c_arr[w_mask]
                    cmd_list.append(c_arr)
            if len(cmd_list) == len(trial_iter):
                params["_command_trials"] = cmd_list
                params["_command_units"] = getattr(channel, "current_units", None)

        raw_ts = getattr(channel, "t_starts", None) or []
        if raw_ts and "_trial_t_starts_s" not in params:
            ts_sel = [float(raw_ts[i]) for i in trial_iter if 0 <= i < len(raw_ts) and raw_ts[i] is not None]
            if len(ts_sel) == len(trial_iter):
                params["_trial_t_starts_s"] = ts_sel

        self._forward_gui_recording_context(params)

    @staticmethod
    def _clear_popup_curves(curves: Dict[str, Any], popup_plot: Optional[pg.PlotItem] = None) -> None:
        """Reset all data curves, fills, vlines, and text items inside an existing popup entry."""
        for k, item in list(curves.items()):
            if k == "stat_text" and hasattr(item, "setText"):
                item.setText("")
            elif k.startswith(("extra_", "vline_", "fill_")) and popup_plot is not None:
                try:
                    popup_plot.removeItem(item)
                except Exception:
                    pass
                curves.pop(k, None)
            elif hasattr(item, "setData"):
                item.setData([], [])

    def _resolve_popup_axis_labels(self, cfg: Dict[str, Any], result: Dict[str, Any]) -> Tuple[str, str]:
        """Determine X and Y axis labels for ``popup_xy``, respecting dynamic keys and ``preserve_axis_units``."""
        dyn_x = self._val(result, cfg.get("x_label_key")) if cfg.get("x_label_key") else None
        dyn_y = self._val(result, cfg.get("y_label_key")) if cfg.get("y_label_key") else None
        unit = "mV"
        quantity = "Voltage"
        if self._current_plot_data:
            unit = self._current_plot_data.get("units", "mV")
            if unit.lower() in ["pa", "na", "ua", "a"]:
                quantity = "Current"
            elif unit.lower() in ["mv", "v"]:
                quantity = "Voltage"
            else:
                quantity = self._current_plot_data.get("channel_name", "Signal")

        x_label = str(dyn_x) if dyn_x else cfg.get("x_label", f"{quantity} ({unit})")
        y_label = str(dyn_y) if dyn_y else cfg.get("y_label", "Y")
        if not cfg.get("preserve_axis_units", False) and not dyn_x and not dyn_y:
            if "(mV)" in x_label and unit != "mV":
                x_label = x_label.replace("(mV)", f"({unit})").replace("Voltage", quantity).replace("RMP", "Baseline")
            if "(mV)" in y_label and unit != "mV":
                y_label = y_label.replace("(mV)", f"({unit})").replace("Voltage", quantity).replace("RMP", "Baseline")
        return x_label, y_label

    def _render_popup_extra_overlays(
        self, cfg: Dict[str, Any], result: Dict[str, Any], popup_plot: pg.PlotItem, curves: Dict[str, Any]
    ) -> None:
        """Render optional ``fill_between``, ``extra_series``, and ``vlines`` inside ``popup_xy``."""
        for k in [key for key in list(curves.keys()) if key.startswith(("extra_", "vline_", "fill_"))]:
            try:
                popup_plot.removeItem(curves.pop(k))
            except Exception:
                curves.pop(k, None)

        fill_cfg = cfg.get("fill_between")
        if isinstance(fill_cfg, dict):
            fx = self._val(result, fill_cfg.get("x"))
            fy1 = self._val(result, fill_cfg.get("y1"))
            fy2_raw = fill_cfg.get("y2", 0.0)
            if fx is not None and fy1 is not None and len(fx) >= 2 and len(fx) == len(fy1):
                fx_a = np.asarray(fx, dtype=float)
                fy1_a = np.asarray(fy1, dtype=float)
                if isinstance(fy2_raw, (int, float)):
                    fy2_a = np.full_like(fy1_a, float(fy2_raw))
                else:
                    fy2_val = self._val(result, fy2_raw)
                    fy2_a = np.asarray(fy2_val, dtype=float) if fy2_val is not None else np.zeros_like(fy1_a)
                c1 = pg.PlotDataItem(fx_a, fy1_a)
                c2 = pg.PlotDataItem(fx_a, fy2_a)
                rgba = tuple(fill_cfg.get("color", (255, 165, 0, 75)))
                fill_item = pg.FillBetweenItem(c1, c2, brush=pg.mkBrush(*rgba))
                fill_item.setZValue(5)
                popup_plot.addItem(fill_item)
                curves["fill_0"] = fill_item

        for idx_s, s_cfg in enumerate(cfg.get("extra_series") or []):
            if not isinstance(s_cfg, dict):
                continue
            sx = self._val(result, s_cfg.get("x"))
            sy = self._val(result, s_cfg.get("y"))
            if sx is None or sy is None or len(sx) == 0 or len(sx) != len(sy):
                continue
            pen_style = QtCore.Qt.PenStyle.DashLine if s_cfg.get("style") == "dash" else QtCore.Qt.PenStyle.SolidLine
            col = s_cfg.get("color", "#2ca02c")
            sym = s_cfg.get("symbol")
            item = popup_plot.plot(
                np.asarray(sx, dtype=float),
                np.asarray(sy, dtype=float),
                pen=pg.mkPen(col, width=float(s_cfg.get("width", 1.8)), style=pen_style),
                symbol=sym,
                symbolSize=7 if sym else 0,
                symbolBrush=pg.mkBrush(col) if sym else None,
                name=s_cfg.get("label"),
            )
            curves[f"extra_{idx_s}"] = item

        for idx_v, v_key in enumerate(cfg.get("vlines") or []):
            v_val = self._val(result, v_key) if isinstance(v_key, str) else v_key
            if v_val is not None and np.isfinite(float(v_val)):
                vline = pg.InfiniteLine(
                    pos=float(v_val),
                    angle=90,
                    pen=pg.mkPen("#d62728", width=1.2, style=QtCore.Qt.PenStyle.DashLine),
                )
                popup_plot.addItem(vline)
                curves[f"vline_{idx_v}"] = vline

    def _viz_popup_xy(self, cfg, result):  # noqa: C901
        """Show scatter/line/histogram + optional linear or nonlinear fit curve in a dedicated per-method popup."""
        x_key = cfg.get("x")
        y_key = cfg.get("y")
        title = cfg.get("title", "Popup Plot")
        popup_key = f"{self.analysis_name}:{title}"

        x_data = self._val(result, x_key)
        y_data = self._val(result, y_key)
        valid = []
        if x_data is not None and y_data is not None:
            min_n = min(len(x_data), len(y_data))
            valid = [
                i
                for i in range(min_n)
                if x_data[i] is not None
                and y_data[i] is not None
                and np.isfinite(float(x_data[i]))
                and np.isfinite(float(y_data[i]))
            ]

        if not valid:
            existing = self._popup_plots_by_method.get(popup_key)
            if existing is not None:
                p_plot = existing[1]
                self._clear_popup_curves(existing[2], p_plot)
            return

        px = [float(x_data[i]) for i in valid]
        py = [float(y_data[i]) for i in valid]
        x_label, y_label = self._resolve_popup_axis_labels(cfg, result)

        _, popup_plot, curves = self._get_or_create_method_popup(popup_key, title, x_label, y_label)
        popup_plot.setLabel("bottom", x_label)
        popup_plot.setLabel("left", y_label)
        self._popup_plot = popup_plot
        self._popup_curves = curves

        dyn_style = self._val(result, cfg.get("plot_style_key")) if cfg.get("plot_style_key") else None
        plot_style = str(dyn_style or cfg.get("plot_style", "scatter")).strip().lower()
        if "scatter" in curves and curves.get("_plot_style") != plot_style:
            try:
                popup_plot.removeItem(curves.pop("scatter"))
            except Exception:
                curves.pop("scatter", None)
        if "scatter" not in curves:
            curves["_plot_style"] = plot_style
            if plot_style == "line":
                curves["scatter"] = popup_plot.plot(
                    pen=pg.mkPen("#1a1a1a", width=1.6),
                    name=cfg.get("series_label", "Measured"),
                )
            elif plot_style == "histogram":
                curves["scatter"] = popup_plot.plot(
                    pen=pg.mkPen("#1f77b4", width=1.6),
                    fillLevel=0.0,
                    brush=pg.mkBrush(31, 119, 180, 70),
                    name=cfg.get("series_label", "Histogram"),
                )
            else:
                curves["scatter"] = popup_plot.plot(
                    pen=pg.mkPen((31, 119, 180, 140), width=1.2),
                    symbol=cfg.get("symbol", "o"),
                    symbolSize=8,
                    symbolPen=pg.mkPen("#1a1a1a", width=0.8),
                    symbolBrush=pg.mkBrush("#1f77b4"),
                    name=cfg.get("series_label", "Measured"),
                )
            fit_pen_style = QtCore.Qt.PenStyle.SolidLine if cfg.get("fit_x") else QtCore.Qt.PenStyle.DashLine
            curves["fit"] = popup_plot.plot(
                pen=pg.mkPen("#d62728", width=2.2, style=fit_pen_style),
                name=cfg.get("fit_label", "Fit"),
            )

        curves["scatter"].setData(px, py)
        self._render_popup_extra_overlays(cfg, result, popup_plot, curves)

        fit_x = self._val(result, cfg.get("fit_x")) if cfg.get("fit_x") else None
        fit_y = self._val(result, cfg.get("fit_y")) if cfg.get("fit_y") else None
        has_nonlinear_fit = fit_x is not None and fit_y is not None and len(fit_x) >= 2 and len(fit_x) == len(fit_y)

        slope = self._val(result, cfg.get("slope_key"))
        intercept = self._val(result, cfg.get("intercept_key"))
        has_linear_fit = (
            not has_nonlinear_fit
            and slope is not None
            and intercept is not None
            and np.isfinite(float(slope))
            and np.isfinite(float(intercept))
            and bool(px)
        )

        if has_nonlinear_fit:
            curves["fit"].setData(np.asarray(fit_x, dtype=float), np.asarray(fit_y, dtype=float))
        elif has_linear_fit:
            scale = float(cfg.get("x_scale", 1.0))
            y_min = float(slope) * (min(px) * scale) + float(intercept)
            y_max = float(slope) * (max(px) * scale) + float(intercept)
            curves["fit"].setData([min(px), max(px)], [y_min, y_max])
        else:
            curves["fit"].setData([], [])

        stat_txt_raw = self._val(result, cfg.get("stat_text_key")) if cfg.get("stat_text_key") else None
        stats_lines: List[str] = []
        if stat_txt_raw and str(stat_txt_raw).strip():
            stats_lines = [line for line in str(stat_txt_raw).splitlines() if line.strip()]
        elif slope is not None and np.isfinite(float(slope)):
            stats_lines = [f"Slope = {float(slope):.3g}"]
            for rk in (cfg.get("r2_key"), "r_squared", "iv_r_squared", "fi_r_squared"):
                if rk:
                    cand = self._val(result, rk)
                    if cand is not None and np.isfinite(float(cand)):
                        stats_lines.insert(0, f"R^2 = {float(cand):.3f}")
                        break

        if stats_lines:
            if "stat_text" not in curves:
                from synaptipy.shared.draggable_text_item import DraggableTextItem

                text_item = DraggableTextItem(anchor=(0, 0), color=(255, 255, 255), fill=(0, 0, 0, 175))
                text_item.setZValue(95)
                popup_plot.addItem(text_item)
                curves["stat_text"] = text_item
            curves["stat_text"].setText("\n".join(stats_lines))
            x_span = max(px) - min(px) or 1.0
            y_span = max(py) - min(py) or 1.0
            def_x, def_y = min(px) + 0.04 * x_span, max(py) + 0.02 * y_span
            if hasattr(curves["stat_text"], "set_default_pos"):
                curves["stat_text"].set_default_pos(def_x, def_y)
            else:
                curves["stat_text"].setPos(def_x, def_y)
        elif "stat_text" in curves:
            curves["stat_text"].setText("")
        popup_plot.autoRange()

    @staticmethod
    def _derivative_unit_str(unit: str) -> str:
        """Map trace amplitude unit to calculate_dvdt's 1000x-scaled derivative unit (e.g. mV -> V/s)."""
        mapping = {
            "mv": "V/s",
            "v": "kV/s",
            "uv": "mV/s",
            "pa": "nA/s",
            "na": "uA/s",
            "ua": "mA/s",
            "ma": "A/s",
        }
        return mapping.get((unit or "").strip().lower(), f"{unit}/ms" if unit else "V/s")

    def _viz_popup_phase(self, cfg, result):  # noqa: C901
        """Show dV/dt vs V phase-plane in a dedicated popup with threshold + max markers."""
        title = cfg.get("title", "Phase Plane")
        popup_key = f"{self.analysis_name}:{title}"
        voltage = self._val(result, "voltage")
        dvdt = self._val(result, "dvdt")
        valid_arrays = True
        if voltage is None or dvdt is None:
            valid_arrays = False
        else:
            try:
                voltage = np.asarray(voltage, dtype=float)
                dvdt = np.asarray(dvdt, dtype=float)
                if len(voltage) == 0 or len(dvdt) == 0 or np.all(np.isnan(voltage)) or np.all(np.isnan(dvdt)):
                    valid_arrays = False
            except (ValueError, TypeError):
                valid_arrays = False

        if not valid_arrays:
            existing = self._popup_plots_by_method.get(popup_key)
            if existing is not None:
                _, _, curves = existing
                for k in ("phase", "thresh_marker", "max_marker"):
                    if k in curves:
                        curves[k].setData([], [])
                if "phase_stats" in curves:
                    curves["phase_stats"].setText("")
            return

        unit = "mV"
        quantity = "Voltage"
        if self._current_plot_data:
            unit = self._current_plot_data.get("units", "mV")
            if unit.lower() in ["pa", "na", "ua", "a"]:
                quantity = "Current"
            elif unit.lower() in ["mv", "v"]:
                quantity = "Voltage"
            else:
                quantity = self._current_plot_data.get("channel_name", "Signal")

        x_label = f"{quantity} ({unit})"
        unit_s = self._derivative_unit_str(unit)
        if quantity == "Voltage":
            y_label = f"dV/dt ({unit_s})"
        elif quantity == "Current":
            y_label = f"dI/dt ({unit_s})"
        else:
            y_label = f"d({quantity})/dt ({unit_s})"

        _, popup_plot, curves = self._get_or_create_method_popup(popup_key, title, x_label, y_label)
        self._popup_plot = popup_plot
        self._popup_curves = curves

        if "phase" not in curves:
            popup_plot.addLegend(offset=(-10, 10))
            curves["phase"] = popup_plot.plot(pen=pg.mkPen("#1f77b4", width=1.6), name="Phase Loop")
            curves["thresh_marker"] = popup_plot.plot(
                pen=None,
                symbol="o",
                symbolPen=pg.mkPen("#1a1a1a", width=0.8),
                symbolBrush=pg.mkBrush("#d62728"),
                symbolSize=10,
                name="Threshold",
            )
            curves["max_marker"] = popup_plot.plot(
                pen=None,
                symbol="d",
                symbolPen=pg.mkPen("#1a1a1a", width=0.8),
                symbolBrush=pg.mkBrush("#2ca02c"),
                symbolSize=11,
                name="Max dV/dt",
            )

        min_len = min(len(voltage), len(dvdt))
        curves["phase"].setData(np.array(voltage)[:min_len], np.array(dvdt)[:min_len], connect="finite")

        threshold_v = self._val(result, "threshold_v")
        threshold_dvdt = self._val(result, "threshold_dvdt")
        tm_v = self._val(result, "_thresh_marker_v")
        tm_dvdt = self._val(result, "_thresh_marker_dvdt")
        if tm_v is not None and tm_dvdt is not None and len(tm_v) > 0 and len(tm_v) == len(tm_dvdt):
            curves["thresh_marker"].setData(np.asarray(tm_v, dtype=float), np.asarray(tm_dvdt, dtype=float))
        elif (
            threshold_v is not None
            and threshold_dvdt is not None
            and np.isfinite(float(threshold_v))
            and np.isfinite(float(threshold_dvdt))
        ):
            curves["thresh_marker"].setData([float(threshold_v)], [float(threshold_dvdt)])
        else:
            curves["thresh_marker"].setData([], [])

        max_dvdt = self._val(result, "max_dvdt")
        mm_v = self._val(result, "_max_dvdt_marker_v")
        mm_dvdt = self._val(result, "_max_dvdt_marker_dvdt")
        if mm_v is not None and mm_dvdt is not None and len(mm_v) > 0 and len(mm_v) == len(mm_dvdt):
            curves["max_marker"].setData(np.asarray(mm_v, dtype=float), np.asarray(mm_dvdt, dtype=float))
        elif max_dvdt is not None and np.isfinite(float(max_dvdt)) and len(dvdt) > 0:
            idx = int(np.nanargmax(dvdt))
            if idx < len(voltage):
                curves["max_marker"].setData([float(voltage[idx])], [float(dvdt[idx])])
        else:
            curves["max_marker"].setData([], [])

        if threshold_v is not None and max_dvdt is not None and np.isfinite(float(threshold_v)):
            if "phase_stats" not in curves:
                from synaptipy.shared.draggable_text_item import DraggableTextItem

                text_item = DraggableTextItem(anchor=(0, 1), color=(255, 255, 255), fill=(0, 0, 0, 175))
                text_item.setZValue(95)
                popup_plot.addItem(text_item)
                curves["phase_stats"] = text_item
            stats_text = f"Threshold: {float(threshold_v):.1f} {unit}\nMax dV/dt: {float(max_dvdt):.1f} {unit_s}"
            curves["phase_stats"].setText(stats_text)
            v_range = float(np.nanmax(voltage) - np.nanmin(voltage)) or 1.0
            dvdt_range = float(np.nanmax(dvdt) - np.nanmin(dvdt)) or 1.0
            def_x = float(np.nanmin(voltage)) + 0.04 * v_range
            def_y = float(np.nanmax(dvdt)) - 0.04 * dvdt_range
            if hasattr(curves["phase_stats"], "set_default_pos"):
                curves["phase_stats"].set_default_pos(def_x, def_y)
            else:
                curves["phase_stats"].setPos(def_x, def_y)
        elif "phase_stats" in curves:
            curves["phase_stats"].setText("")
        popup_plot.autoRange()

        # Draw threshold line on main plot using raw-trace coordinate (_plot_threshold_v when LJP != 0)
        plot_thresh_v = self._val(result, "_plot_threshold_v")
        if plot_thresh_v is None:
            plot_thresh_v = threshold_v
        if plot_thresh_v is not None and np.isfinite(float(plot_thresh_v)):
            if "main_thresh" not in self._result_hlines:
                line = pg.InfiniteLine(angle=0, pen=pg.mkPen("#d62728", width=1.5, style=QtCore.Qt.PenStyle.DashLine))
                self.plot_widget.addItem(line)
                self._result_hlines["main_thresh"] = line
            self._result_hlines["main_thresh"].setValue(float(plot_thresh_v))
            self._result_hlines["main_thresh"].setVisible(True)
        elif "main_thresh" in self._result_hlines:
            self._result_hlines["main_thresh"].setVisible(False)

    def cleanup(self) -> None:
        """Disconnect theme listeners and clean up popup windows/workers."""
        try:
            from synaptipy.shared.theme_manager import get_theme_signals

            get_theme_signals().theme_changed.disconnect(self._on_theme_changed)
        except (TypeError, RuntimeError):
            pass
        super().cleanup()
