# src/synaptipy/application/gui/explorer/config_panel.py
# -*- coding: utf-8 -*-
"""
Explorer Config Panel.
Contains the Left Panel widgets: Display Options, Manual Limits, Channel List, File Info.
"""

import logging
from typing import Dict, Optional

from PySide6 import QtCore, QtWidgets

from synaptipy.core.data_model import Recording

log = logging.getLogger(__name__)


class ExplorerConfigPanel(QtWidgets.QWidget):
    """
    Panel for configuration and status display.
    """

    plot_mode_changed = QtCore.Signal(int)
    downsample_toggled = QtCore.Signal(bool)

    # Average selection signals
    select_current_trial_clicked = QtCore.Signal()
    clear_avg_selection_clicked = QtCore.Signal()
    show_selected_avg_toggled = QtCore.Signal(bool)

    # Trial Selection signals
    trial_selection_requested = QtCore.Signal(str)  # free-text range string
    interleaved_selection_requested = QtCore.Signal(int, int)  # gap, start_index
    trial_selection_reset_requested = QtCore.Signal()

    # Channel signals
    channel_visibility_changed = QtCore.Signal(str, bool)

    # Live Analysis Signals
    threshold_changed = QtCore.Signal(float)
    refractory_changed = QtCore.Signal(float)

    class PlotMode:
        OVERLAY_ALL = 0
        OVERLAY_AVG = 1
        CYCLE_SINGLE = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self.channel_checkboxes: Dict[str, QtWidgets.QCheckBox] = {}

        self._setup_ui()
        self._update_visibility(self.PlotMode.OVERLAY_ALL)

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(10)
        # layout.setContentsMargins(0, 0, 0, 0)

        # 1. Display Options
        self._setup_display_options(layout)

        # 2. Trial Selection (Replaces Manual Limits)
        self._setup_trial_selection(layout)

        # 3. Channels
        self._setup_channel_list(layout)

        # 4. Analysis Controls (New)
        self._setup_analysis_controls(layout)

        # 5. Trial Quality Metrics (HIGH-6)
        self._setup_trial_quality_metrics(layout)

        # 6. File Info
        self._setup_file_info(layout)

        layout.addStretch()

    def _setup_display_options(self, parent_layout):
        group = QtWidgets.QGroupBox("Display Options")
        layout = QtWidgets.QVBoxLayout(group)

        # Plot Mode
        pm_layout = QtWidgets.QHBoxLayout()
        pm_layout.addWidget(QtWidgets.QLabel("Plot Mode:"))
        self.plot_mode_combo = QtWidgets.QComboBox()
        self.plot_mode_combo.addItems(["Overlay All Trials", "Overlay All + Waveform Avg", "Cycle Single Trial"])
        self.plot_mode_combo.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.plot_mode_combo.setMinimumContentsLength(14)
        self.plot_mode_combo.currentIndexChanged.connect(self.plot_mode_changed.emit)
        self.plot_mode_combo.currentIndexChanged.connect(self._update_visibility)
        pm_layout.addWidget(self.plot_mode_combo)
        layout.addLayout(pm_layout)

        # Downsample
        ds_layout = QtWidgets.QHBoxLayout()
        self.downsample_cb = QtWidgets.QCheckBox("Downsample Plot")
        self.downsample_cb.setChecked(True)
        self.downsample_cb.toggled.connect(self.downsample_toggled.emit)
        ds_layout.addWidget(self.downsample_cb)

        ds_layout.addWidget(QtWidgets.QLabel("Factor:"))
        self.downsample_factor_spin = QtWidgets.QSpinBox()
        self.downsample_factor_spin.setRange(1, 1000)
        self.downsample_factor_spin.setValue(10)
        self.downsample_factor_spin.setToolTip(
            "Maximum peak-preserving downsampling factor when zoomed out; "
            "automatically restores full sample resolution as you zoom in."
        )
        self.downsample_factor_spin.valueChanged.connect(
            lambda _: self.downsample_toggled.emit(self.downsample_cb.isChecked())
        )
        self.downsample_factor_spin.setEnabled(True)
        ds_layout.addWidget(self.downsample_factor_spin)

        # Connect checkbox to enable/disable spinbox
        self.downsample_cb.toggled.connect(self.downsample_factor_spin.setEnabled)

        layout.addLayout(ds_layout)

        # Separator
        sep = QtWidgets.QFrame()
        sep.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        sep.setFrameShadow(QtWidgets.QFrame.Shadow.Sunken)
        layout.addWidget(sep)

        # Average Controls
        layout.addWidget(QtWidgets.QLabel("Manual Trial Averaging (Cycle Mode):"))
        self.select_trial_btn = QtWidgets.QPushButton("Mark Current Trial")
        self.select_trial_btn.setToolTip(
            "Mark the current trial so it can be:\n"
            "  • Shown as the Explorer overlay average (Plot Selected Avg)\n"
            "  • Added to the Analysis Set via 'Add Marked Trials to Set'\n\n"
            "Click again on the same trial to un-mark it."
        )
        self.select_trial_btn.clicked.connect(self.select_current_trial_clicked.emit)
        layout.addWidget(self.select_trial_btn)

        self.selected_label = QtWidgets.QLabel("Selected: None")
        self.selected_label.setWordWrap(True)
        layout.addWidget(self.selected_label)

        h_layout = QtWidgets.QHBoxLayout()
        self.clear_sel_btn = QtWidgets.QPushButton("Clear Avg Set")
        self.clear_sel_btn.clicked.connect(self.clear_avg_selection_clicked.emit)
        h_layout.addWidget(self.clear_sel_btn)

        self.show_avg_btn = QtWidgets.QPushButton("Plot Selected Avg")
        self.show_avg_btn.setCheckable(True)
        self.show_avg_btn.toggled.connect(self.show_selected_avg_toggled.emit)
        h_layout.addWidget(self.show_avg_btn)
        layout.addLayout(h_layout)

        parent_layout.addWidget(group)

    def _setup_trial_selection(self, parent_layout):
        group = QtWidgets.QGroupBox("Plot Selected Trials")
        layout = QtWidgets.QVBoxLayout(group)
        layout.setSpacing(10)

        # --- Free-text range selection ---
        in_layout = QtWidgets.QHBoxLayout()
        in_layout.addWidget(QtWidgets.QLabel("Selected Trials:"))
        self.trial_selection_input = QtWidgets.QLineEdit()
        self.trial_selection_input.setPlaceholderText("e.g. 0, 2-4, 6")
        in_layout.addWidget(self.trial_selection_input)
        layout.addLayout(in_layout)

        self.plot_selected_btn = QtWidgets.QPushButton("Plot Selected")
        self.plot_selected_btn.clicked.connect(self._on_plot_selected_clicked)
        self.plot_selected_btn.setToolTip("Plot only the trials listed above.")
        layout.addWidget(self.plot_selected_btn)

        # Separator
        sep = QtWidgets.QFrame()
        sep.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        sep.setFrameShadow(QtWidgets.QFrame.Shadow.Sunken)
        layout.addWidget(sep)

        # --- Interleaved / Every-Nth selection ---
        layout.addWidget(QtWidgets.QLabel("Interleaved Trials (Every Nth):"))

        nth_layout = QtWidgets.QHBoxLayout()

        nth_layout.addWidget(QtWidgets.QLabel("Gap:"))
        self.nth_gap_spin = QtWidgets.QSpinBox()
        self.nth_gap_spin.setRange(0, 9999)
        self.nth_gap_spin.setValue(0)
        self.nth_gap_spin.setToolTip(
            "Trials to skip between each selected trial.\n"
            "0 = all trials, 1 = every 2nd, 4 = every 5th (for 5 interleaved stim locations)"
        )
        nth_layout.addWidget(self.nth_gap_spin)

        nth_layout.addWidget(QtWidgets.QLabel("Start:"))
        self.nth_start_spin = QtWidgets.QSpinBox()
        self.nth_start_spin.setRange(0, 9999)
        self.nth_start_spin.setValue(0)
        self.nth_start_spin.setToolTip(
            "Index of the first trial to select (0-based).\n"
            "e.g. with Gap=4 Start=0 gives trials 0,5,10… Start=1 gives 1,6,11…"
        )
        nth_layout.addWidget(self.nth_start_spin)
        layout.addLayout(nth_layout)

        self.apply_interleaved_btn = QtWidgets.QPushButton("Apply Interleaved")
        self.apply_interleaved_btn.clicked.connect(self._on_apply_interleaved_clicked)
        self.apply_interleaved_btn.setToolTip(
            "Select every Nth trial starting at the given index.\n"
            "Use to isolate one stimulation-location group from interleaved recordings."
        )
        layout.addWidget(self.apply_interleaved_btn)

        # --- Shared reset ---
        self.reset_selection_btn = QtWidgets.QPushButton("Reset Trial Selection")
        self.reset_selection_btn.clicked.connect(self.trial_selection_reset_requested.emit)
        self.reset_selection_btn.setToolTip("Reset to show all trials (raw data).")
        layout.addWidget(self.reset_selection_btn)

        parent_layout.addWidget(group)

    def _setup_channel_list(self, parent_layout):
        self.channel_group = QtWidgets.QGroupBox("Channels")
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)

        self.channel_list_widget = QtWidgets.QWidget()
        self.channel_list_layout = QtWidgets.QVBoxLayout(self.channel_list_widget)
        self.channel_list_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        scroll.setWidget(self.channel_list_widget)
        layout = QtWidgets.QVBoxLayout(self.channel_group)
        layout.addWidget(scroll)

        parent_layout.addWidget(self.channel_group)

    def _setup_analysis_controls(self, parent_layout):
        group = QtWidgets.QGroupBox("Live Analysis")
        layout = QtWidgets.QFormLayout(group)

        # Threshold
        self.threshold_spin = QtWidgets.QDoubleSpinBox()
        self.threshold_spin.setRange(-1000.0, 1000.0)
        self.threshold_spin.setValue(-20.0)
        self.threshold_spin.setSuffix(" mV")
        self.threshold_spin.valueChanged.connect(self.threshold_changed.emit)
        layout.addRow("Threshold:", self.threshold_spin)

        # Refractory
        self.refractory_spin = QtWidgets.QDoubleSpinBox()
        self.refractory_spin.setRange(0.0, 100.0)
        self.refractory_spin.setValue(2.0)
        self.refractory_spin.setSuffix(" ms")
        self.refractory_spin.setSingleStep(0.1)
        self.refractory_spin.valueChanged.connect(self.refractory_changed.emit)
        layout.addRow("Refractory:", self.refractory_spin)

        parent_layout.addWidget(group)

    def _setup_trial_quality_metrics(self, parent_layout):
        group = QtWidgets.QGroupBox("Trial Quality Metrics")
        layout = QtWidgets.QFormLayout(group)

        # Rs (series resistance)
        self.lbl_rs = QtWidgets.QLabel("N/A")
        layout.addRow("Rs (Series Resistance):", self.lbl_rs)

        # Cm (capacitance)
        self.lbl_cm = QtWidgets.QLabel("N/A")
        layout.addRow("Cm (Capacitance):", self.lbl_cm)

        # SNR (signal-to-noise ratio)
        self.lbl_snr = QtWidgets.QLabel("N/A")
        layout.addRow("SNR:", self.lbl_snr)

        parent_layout.addWidget(group)

    def _setup_file_info(self, parent_layout):
        group = QtWidgets.QGroupBox("File Information")
        layout = QtWidgets.QFormLayout(group)

        self.lbl_filename = QtWidgets.QLabel("N/A")
        self.lbl_rate = QtWidgets.QLabel("N/A")
        self.lbl_duration = QtWidgets.QLabel("N/A")
        self.lbl_channels = QtWidgets.QLabel("N/A")

        layout.addRow("File:", self.lbl_filename)
        layout.addRow("Sampling Rate:", self.lbl_rate)
        layout.addRow("Duration:", self.lbl_duration)
        layout.addRow("Channels / Trials:", self.lbl_channels)

        parent_layout.addWidget(group)

    def rebuild(self, recording: Optional[Recording]):
        self._rebuild_channel_list(recording)

        if recording:
            self.lbl_filename.setText(recording.source_file.name)
            rate = recording.sampling_rate
            self.lbl_rate.setText(f"{rate:.2f} Hz" if rate else "N/A")
            dur = recording.duration
            self.lbl_duration.setText(f"{dur:.2f} s" if dur else "N/A")
            n_ch = len(recording.channels)
            n_tr = getattr(recording, "max_trials", 0)
            self.lbl_channels.setText(f"{n_ch} / {n_tr}")
        else:
            self.lbl_filename.setText("N/A")
            self.lbl_rate.setText("N/A")
            self.lbl_duration.setText("N/A")
            self.lbl_channels.setText("N/A")

    def update_trial_quality_metrics(self, channel, trial_index: int):
        """Update trial quality metrics display from channel metadata."""
        if not channel or not hasattr(channel, "metadata"):
            self.lbl_rs.setText("N/A")
            self.lbl_cm.setText("N/A")
            self.lbl_snr.setText("N/A")
            return

        metadata = channel.metadata

        # Rs (series resistance) - typically in MOhm
        rs_val = metadata.get("series_resistance")
        if rs_val is not None:
            self.lbl_rs.setText(f"{rs_val:.2f} MΩ")
        else:
            self.lbl_rs.setText("N/A")

        # Cm (capacitance) - typically in pF
        cm_val = metadata.get("capacitance")
        if cm_val is not None:
            self.lbl_cm.setText(f"{cm_val:.2f} pF")
        else:
            self.lbl_cm.setText("N/A")

        # SNR (signal-to-noise ratio)
        snr_val = metadata.get("snr")
        if snr_val is not None:
            self.lbl_snr.setText(f"{snr_val:.2f}")
        else:
            self.lbl_snr.setText("N/A")

    def _rebuild_channel_list(self, recording):
        # Clear
        while self.channel_list_layout.count():
            item = self.channel_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.channel_checkboxes.clear()

        if not recording:
            return

        for cid, chan in recording.channels.items():
            name = f"{chan.name}" if chan.name else f"Ch {cid}"
            cb = QtWidgets.QCheckBox(name)
            cb.setChecked(True)
            cb.toggled.connect(lambda checked, c=cid: self.channel_visibility_changed.emit(c, checked))
            self.channel_list_layout.addWidget(cb)
            self.channel_checkboxes[cid] = cb

    def _on_apply_interleaved_clicked(self):
        gap = self.nth_gap_spin.value()
        start = self.nth_start_spin.value()
        self.interleaved_selection_requested.emit(gap, start)

    def _on_plot_selected_clicked(self):
        text = self.trial_selection_input.text().strip()
        if not text:
            # Emit reset if empty
            self.trial_selection_reset_requested.emit()
            return

        self.trial_selection_requested.emit(text)

    def _update_visibility(self, mode: Optional[int] = None):
        if mode is None:
            mode = self.plot_mode_combo.currentIndex()
        is_cycle = mode == self.PlotMode.CYCLE_SINGLE
        self.select_trial_btn.setEnabled(is_cycle)
        self.show_avg_btn.setEnabled(is_cycle)
        self.clear_sel_btn.setEnabled(is_cycle)
        if not is_cycle and self.show_avg_btn.isChecked():
            was_blocked = self.show_avg_btn.blockSignals(True)
            self.show_avg_btn.setChecked(False)
            self.show_avg_btn.blockSignals(was_blocked)

    def update_selection_label(self, selected_indices):
        if not selected_indices:
            self.selected_label.setText("Selected: None")
        else:
            txt = ", ".join(map(str, sorted(list(selected_indices))))
            self.selected_label.setText(f"Selected: {txt}")
