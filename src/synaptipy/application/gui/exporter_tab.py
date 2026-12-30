# src/synaptipy/application/gui/exporter_tab.py
# -*- coding: utf-8 -*-
"""
Exporter Tab widget for the Synaptipy GUI. Provides UI for exporting data,
using sub-tabs for different formats (e.g., NWB, CSV).
"""

import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd  # Added missing import
from PySide6 import QtCore, QtWidgets

from synaptipy.application.controllers.analysis_formatter import AnalysisResultFormatter
from synaptipy.application.session_manager import SessionManager

# Assuming these are correctly structured now
from synaptipy.core.data_model import Recording
from synaptipy.infrastructure.exporters import NWBExporter

from .analysis_worker import NwbExportWorker
from .nwb_dialog import NwbMetadataDialog

try:
    import tzlocal
except ImportError:
    tzlocal = None

log = logging.getLogger(__name__)


class ExporterTab(QtWidgets.QWidget):
    """
    Main Exporter QWidget containing a QTabWidget for different export formats.
    """

    def __init__(
        self,
        nwb_exporter_ref: NWBExporter,
        settings_ref: QtCore.QSettings,
        status_bar_ref: QtWidgets.QStatusBar,
        parent=None,
    ):
        super().__init__(parent)
        log.debug("Initializing ExporterTab")

        # Store references from MainWindow
        self._nwb_exporter = nwb_exporter_ref
        self._settings = settings_ref
        self._status_bar = status_bar_ref

        # Background worker for NWB export (keeps UI thread free during HDF5 write)
        self._nwb_worker: Optional[NwbExportWorker] = None

        # --- UI Widget References ---
        self.source_file_label: Optional[QtWidgets.QLabel] = None
        # NWB Sub-tab elements
        self.nwb_output_path_edit: Optional[QtWidgets.QLineEdit] = None
        self.nwb_browse_button: Optional[QtWidgets.QPushButton] = None
        self.nwb_export_button: Optional[QtWidgets.QPushButton] = None

        # Main sub-tab widget
        self.sub_tab_widget: Optional[QtWidgets.QTabWidget] = None

        self._setup_ui()
        self._connect_signals()

        # Connect to SessionManager
        self._session_manager = SessionManager()
        self._session_manager.current_recording_changed.connect(self._on_recording_changed)

        self.update_state()  # Set initial state

    def _setup_ui(self):
        """Create the main layout and the sub-tab structure."""
        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        # --- Source Data Group ---
        source_group = QtWidgets.QGroupBox("Data Source (from Explorer Tab)")
        source_layout = QtWidgets.QFormLayout(source_group)
        self.source_file_label = QtWidgets.QLabel("<i>None loaded</i>")
        self.source_file_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.source_file_label.setWordWrap(True)
        source_layout.addRow("Current File:", self.source_file_label)
        main_layout.addWidget(source_group)

        # --- Sub-Tab Widget ---
        self.sub_tab_widget = QtWidgets.QTabWidget()
        main_layout.addWidget(self.sub_tab_widget)

        # --- Create and Add Sub-Tabs ---
        nwb_sub_tab_widget = self._create_nwb_sub_tab()
        self.sub_tab_widget.addTab(nwb_sub_tab_widget, "Export to NWB")

        analysis_results_tab_widget = self._create_analysis_results_sub_tab()
        self.sub_tab_widget.addTab(analysis_results_tab_widget, "Export Analysis Results")

        waveform_traces_tab_widget = self._create_waveform_traces_sub_tab()
        self.sub_tab_widget.addTab(waveform_traces_tab_widget, "Export Waveform Traces")

        main_layout.addStretch()
        self.setLayout(main_layout)
        log.debug("ExporterTab UI setup complete with NWB, Analysis Results, and Waveform Traces sub-tabs.")

    def _create_nwb_sub_tab(self) -> QtWidgets.QWidget:
        """Creates the QWidget containing the UI for the NWB export sub-tab."""
        nwb_widget = QtWidgets.QWidget()
        nwb_layout = QtWidgets.QVBoxLayout(nwb_widget)
        nwb_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        nwb_group = QtWidgets.QGroupBox("NWB Export Options")
        nwb_group_layout = QtWidgets.QVBoxLayout(nwb_group)
        output_layout = QtWidgets.QHBoxLayout()
        output_layout.addWidget(QtWidgets.QLabel("Output File:"))
        self.nwb_output_path_edit = QtWidgets.QLineEdit()
        self.nwb_output_path_edit.setPlaceholderText("Select NWB output file path...")
        self.nwb_output_path_edit.setClearButtonEnabled(True)
        output_layout.addWidget(self.nwb_output_path_edit, stretch=1)
        self.nwb_browse_button = QtWidgets.QPushButton("Browse...")
        self.nwb_browse_button.setToolTip("Choose where to save the NWB file")
        output_layout.addWidget(self.nwb_browse_button)
        nwb_group_layout.addLayout(output_layout)
        self.nwb_export_button = QtWidgets.QPushButton("Export to NWB...")
        from synaptipy.shared.theme_manager import get_themed_icon

        self.nwb_export_button.setIcon(
            get_themed_icon("document-save", QtWidgets.QStyle.StandardPixmap.SP_DialogSaveButton)
        )
        self.nwb_export_button.setToolTip("Start the NWB export process")
        self.nwb_export_button.setEnabled(False)
        nwb_group_layout.addWidget(self.nwb_export_button, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        nwb_layout.addWidget(nwb_group)
        nwb_layout.addStretch()
        nwb_widget.setLayout(nwb_layout)
        return nwb_widget

    def _create_analysis_results_sub_tab(self) -> QtWidgets.QWidget:
        """Creates the QWidget containing the UI for exporting analysis results to CSV."""
        tab_widget = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab_widget)
        layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        # Group for output format and file selection
        file_group = QtWidgets.QGroupBox("Output Format && File")
        file_group_layout = QtWidgets.QVBoxLayout(file_group)

        fmt_row = QtWidgets.QHBoxLayout()
        fmt_row.addWidget(QtWidgets.QLabel("Format / Layout:"))
        self.results_layout_combo = QtWidgets.QComboBox()
        self.results_layout_combo.addItem("Wide CSV (RFC 4180)", userData="wide")
        self.results_layout_combo.addItem("Tidy Long CSV (R / seaborn)", userData="tidy")
        self.results_layout_combo.addItem("GraphPad Prism (Grouped Columns)", userData="prism")
        self.results_layout_combo.addItem("Multi-Sheet Excel (.xlsx)", userData="xlsx")
        self.results_layout_combo.addItem("Clean JSON (.json)", userData="json")
        self.results_layout_combo.currentIndexChanged.connect(self._on_results_layout_changed)
        fmt_row.addWidget(self.results_layout_combo, stretch=1)

        self.prism_aggregate_cb = QtWidgets.QCheckBox("Aggregate by recording/cell (prevent pseudoreplication)")
        self.prism_aggregate_cb.setChecked(True)
        self.prism_aggregate_cb.setVisible(False)
        fmt_row.addWidget(self.prism_aggregate_cb)
        file_group_layout.addLayout(fmt_row)

        file_layout = QtWidgets.QHBoxLayout()
        self.analysis_results_path_edit = QtWidgets.QLineEdit()
        self.analysis_results_path_edit.setPlaceholderText(
            "Select destination file path (.csv, .xlsx, .zip, or .json)..."
        )
        self.analysis_results_path_edit.setClearButtonEnabled(True)
        file_layout.addWidget(self.analysis_results_path_edit, stretch=1)

        self.analysis_results_browse_button = QtWidgets.QPushButton("Browse...")
        self.analysis_results_browse_button.setToolTip("Choose where to save the analysis results file")
        file_layout.addWidget(self.analysis_results_browse_button)
        file_group_layout.addLayout(file_layout)

        layout.addWidget(file_group)

        # Group for results table and selection
        results_group = QtWidgets.QGroupBox("Available Analysis Results")
        results_layout = QtWidgets.QVBoxLayout(results_group)

        # Button row for refresh and select/deselect all
        button_layout = QtWidgets.QHBoxLayout()

        self.analysis_results_refresh_button = QtWidgets.QPushButton("Refresh Results")
        self.analysis_results_refresh_button.setToolTip("Refresh the list of available analysis results")
        button_layout.addWidget(self.analysis_results_refresh_button)

        button_layout.addStretch(1)

        self.analysis_results_select_all_button = QtWidgets.QPushButton("Select All")
        self.analysis_results_select_all_button.setToolTip("Select all analysis results")
        button_layout.addWidget(self.analysis_results_select_all_button)

        self.analysis_results_deselect_all_button = QtWidgets.QPushButton("Deselect All")
        self.analysis_results_deselect_all_button.setToolTip("Deselect all analysis results")
        button_layout.addWidget(self.analysis_results_deselect_all_button)

        results_layout.addLayout(button_layout)

        # Table for showing results
        self.analysis_results_table = QtWidgets.QTableWidget()
        self.analysis_results_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.analysis_results_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.analysis_results_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.analysis_results_table.setColumnCount(6)
        self.analysis_results_table.setHorizontalHeaderLabels(
            ["Analysis Type", "Source File", "Data Source", "Value", "Timestamp", "Details"]
        )
        self.analysis_results_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.ResizeToContents
        )
        self.analysis_results_table.horizontalHeader().setStretchLastSection(True)
        self.analysis_results_table.setAlternatingRowColors(True)
        results_layout.addWidget(self.analysis_results_table)

        layout.addWidget(results_group, stretch=1)

        # Export button
        export_layout = QtWidgets.QHBoxLayout()
        export_layout.addStretch(1)

        self.analysis_results_export_button = QtWidgets.QPushButton("Export Selected Results")
        from synaptipy.shared.theme_manager import get_themed_icon

        self.analysis_results_export_button.setIcon(
            get_themed_icon("document-save", QtWidgets.QStyle.StandardPixmap.SP_DialogSaveButton)
        )
        self.analysis_results_export_button.setToolTip("Export the selected analysis results to a file")
        self.analysis_results_export_button.setEnabled(False)  # Disabled initially
        export_layout.addWidget(self.analysis_results_export_button)

        export_layout.addStretch(1)
        layout.addLayout(export_layout)

        # Call refresh to populate the table initially
        QtCore.QTimer.singleShot(100, self._refresh_analysis_results)

        return tab_widget

    def _create_waveform_traces_sub_tab(self) -> QtWidgets.QWidget:
        """Create the Waveform Trace Export sub-tab (`CSV`, `TSV`, `MAT`, `NPZ`; Raw/Preprocessed/Averaged)."""
        from synaptipy.shared.theme_manager import get_themed_icon

        tab_w = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab_w)
        layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        opts_group = QtWidgets.QGroupBox("Waveform Trace Export Options")
        form = QtWidgets.QFormLayout(opts_group)

        self.trace_format_combo = QtWidgets.QComboBox()
        self.trace_format_combo.addItem("CSV - Round-Trippable Tabular (.csv)", userData="csv")
        self.trace_format_combo.addItem("TSV - Tab-Separated (.tsv)", userData="tsv")
        self.trace_format_combo.addItem("MATLAB Compressed (.mat)", userData="mat")
        self.trace_format_combo.addItem("NumPy Compressed Archive (.npz)", userData="npz")
        form.addRow("File Format:", self.trace_format_combo)

        self.trace_mode_combo = QtWidgets.QComboBox()
        self.trace_mode_combo.addItem("Raw Waveforms", userData="raw")
        self.trace_mode_combo.addItem("Preprocessed Waveforms (Active Pipeline)", userData="preprocessed")
        self.trace_mode_combo.addItem("Trial-Averaged Waveform", userData="averaged")
        form.addRow("Trace Signal:", self.trace_mode_combo)

        self.trace_include_cmd_cb = QtWidgets.QCheckBox("Include paired stimulus command waveforms")
        self.trace_include_cmd_cb.setChecked(True)
        form.addRow("", self.trace_include_cmd_cb)

        self.trace_split_sweeps_cb = QtWidgets.QCheckBox("Split CSV/TSV into one file per sweep")
        self.trace_split_sweeps_cb.setChecked(False)
        form.addRow("", self.trace_split_sweeps_cb)

        path_row = QtWidgets.QHBoxLayout()
        self.trace_output_path_edit = QtWidgets.QLineEdit()
        self.trace_output_path_edit.setPlaceholderText("Select waveform trace output path...")
        self.trace_output_path_edit.setClearButtonEnabled(True)
        path_row.addWidget(self.trace_output_path_edit, stretch=1)
        self.trace_browse_button = QtWidgets.QPushButton("Browse...")
        path_row.addWidget(self.trace_browse_button)
        form.addRow("Output File:", path_row)

        layout.addWidget(opts_group)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.addStretch(1)
        self.trace_export_button = QtWidgets.QPushButton("Export Waveform Traces")
        self.trace_export_button.setIcon(
            get_themed_icon("document-save", QtWidgets.QStyle.StandardPixmap.SP_DialogSaveButton)
        )
        self.trace_export_button.setEnabled(False)
        btn_row.addWidget(self.trace_export_button)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        layout.addStretch()
        return tab_w

    def _on_results_layout_changed(self) -> None:
        """Toggle Prism-specific controls and sync file extension when layout changes."""
        mode = self.results_layout_combo.currentData() if hasattr(self, "results_layout_combo") else "wide"
        if hasattr(self, "prism_aggregate_cb") and self.prism_aggregate_cb is not None:
            self.prism_aggregate_cb.setVisible(mode == "prism")

    def _connect_signals(self):  # noqa: C901
        """Connect signals for widgets within the Exporter Tab and its sub-tabs."""
        # NWB signals
        if self.nwb_browse_button:
            self.nwb_browse_button.clicked.connect(self._browse_nwb_output_path)
        if self.nwb_export_button:
            self.nwb_export_button.clicked.connect(self._do_export_nwb)
        if self.nwb_output_path_edit:
            self.nwb_output_path_edit.textChanged.connect(self.update_state)

        # Analysis Results export signals
        if self.analysis_results_browse_button:
            self.analysis_results_browse_button.clicked.connect(self._browse_analysis_results_output_path)
        if self.analysis_results_export_button:
            self.analysis_results_export_button.clicked.connect(self._do_export_analysis_results)
        if self.analysis_results_path_edit:
            self.analysis_results_path_edit.textChanged.connect(self.update_state)
        if self.analysis_results_refresh_button:
            self.analysis_results_refresh_button.clicked.connect(self._refresh_analysis_results)
        if self.analysis_results_select_all_button:
            self.analysis_results_select_all_button.clicked.connect(self._select_all_results)
        if self.analysis_results_deselect_all_button:
            self.analysis_results_deselect_all_button.clicked.connect(self._deselect_all_results)
        if self.analysis_results_table:
            self.analysis_results_table.itemSelectionChanged.connect(self.update_state)
        if getattr(self, "trace_browse_button", None):
            self.trace_browse_button.clicked.connect(self._browse_trace_output_path)
        if getattr(self, "trace_export_button", None):
            self.trace_export_button.clicked.connect(self._do_export_traces)
        if getattr(self, "trace_output_path_edit", None):
            self.trace_output_path_edit.textChanged.connect(self.update_state)
        if getattr(self, "trace_format_combo", None):
            self.trace_format_combo.currentIndexChanged.connect(self._sync_trace_path_extension)

    def _on_recording_changed(self, recording: Optional[Recording]):
        """Slot for when the session recording changes."""
        self.update_state()

    # --- Public Method for MainWindow to Call ---
    def update_state(self):
        """
        Updates the enabled state of UI elements based on data availability
        and path/directory selection. Also updates source label.
        """
        current_recording = self._session_manager.current_recording
        has_data = current_recording is not None

        # Update Source Label
        if self.source_file_label:
            if has_data:
                source_file = getattr(current_recording, "source_file", None)
                source_name = getattr(source_file, "name", "In-memory recording")
                self.source_file_label.setText(f"<i>{source_name}</i>")
                self.source_file_label.setToolTip(str(source_file) if source_file else "In-memory recording")
            else:
                self.source_file_label.setText("<i>None loaded</i>")
                self.source_file_label.setToolTip("")

        # Update NWB Export Button
        nwb_output_path_ok = bool(self.nwb_output_path_edit.text().strip()) if self.nwb_output_path_edit else False
        nwb_running = bool(getattr(self, "_nwb_worker", None) and self._nwb_worker.isRunning())
        if self.nwb_export_button:
            self.nwb_export_button.setEnabled(has_data and nwb_output_path_ok and not nwb_running)

        # Update Analysis Results Export Button
        # Enable if we have selected results, even if path is not set yet (we'll prompt)
        has_selected_results = (
            hasattr(self, "analysis_results_table")
            and self.analysis_results_table
            and len(self._get_selected_results_indices()) > 0
        )
        if self.analysis_results_export_button:
            self.analysis_results_export_button.setEnabled(has_selected_results)
        if getattr(self, "trace_export_button", None) is not None:
            self.trace_export_button.setEnabled(has_data)

    # --- Handlers ---

    # NWB Handlers
    def _browse_nwb_output_path(self):
        current_recording = self._session_manager.current_recording
        default_dir = self._settings.value("lastExportDirectory", "", type=str)
        default_filename = "exported_data.nwb"
        if current_recording and getattr(current_recording, "source_file", None):
            default_filename = current_recording.source_file.with_suffix(".nwb").name.replace("::", "_")
            if not default_dir:
                default_dir = str(current_recording.source_file.parent)
        default_save_path = str(Path(default_dir) / default_filename) if default_dir else default_filename
        output_filepath_str, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save NWB File", dir=default_save_path, filter="NWB Files (*.nwb)"
        )
        if output_filepath_str:
            output_filepath = Path(output_filepath_str)
            self.nwb_output_path_edit.setText(str(output_filepath))
            self._settings.setValue("lastExportDirectory", str(output_filepath.parent))
            log.debug(f"Output NWB path selected: {output_filepath}")
            self.update_state()

    def _do_export_nwb(self):
        # --- NWB Export logic ---
        log.debug("NWB Export button clicked.")
        if getattr(self, "_nwb_worker", None) is not None and self._nwb_worker.isRunning():
            log.warning("NWB export already in progress.")
            return
        current_recording = self._session_manager.current_recording
        output_path_str = self.nwb_output_path_edit.text().strip()
        if not current_recording:
            log.warning("Export NWB ignored: No data.")
            QtWidgets.QMessageBox.warning(self, "Export Error", "No data loaded.")
            self.update_state()
            return
        if not output_path_str:
            log.warning("Export NWB ignored: No output path.")
            QtWidgets.QMessageBox.warning(self, "Export Error", "Select output file path.")
            self.update_state()
            return
        output_filepath = Path(output_path_str)
        try:
            output_filepath.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            log.error(f"Failed create output dir {output_filepath.parent}: {e}")
            QtWidgets.QMessageBox.critical(
                self, "Directory Error", f"Could not create dir:\n{output_filepath.parent}\n\nError: {e}"
            )
            return

        source_file = getattr(current_recording, "source_file", None)
        log.debug("Preparing NWB metadata for: %s", getattr(source_file, "name", "in-memory recording"))

        # New Dialog accepts recording for pre-fill
        dialog = NwbMetadataDialog(recording=current_recording, parent=self)

        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            nwb_metadata = dialog.get_metadata()
            if nwb_metadata is None:  # Should be handled by dialog validation but safety check
                log.error("Metadata validation failed (returned None).")
                self._status_bar.showMessage("Metadata validation failed.", 4000)
                return
        else:
            log.debug("NWB export cancelled by user.")
            self._status_bar.showMessage("NWB export cancelled.", 3000)
            return

        self.nwb_export_button.setEnabled(False)
        self._status_bar.showMessage(f"Exporting NWB to '{output_filepath.name}'...", 0)

        main_window = self.window()
        raw_saved = getattr(main_window, "saved_analysis_results", None)
        saved_results = None
        if isinstance(raw_saved, list) and raw_saved:
            from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

            filtered = NWBExporter._filter_analysis_rows_for_recording(current_recording, list(raw_saved))
            saved_results = [dict(r) for r in filtered if isinstance(r, dict)] or None

        self._nwb_worker = NwbExportWorker(
            self._nwb_exporter,
            current_recording,
            output_filepath,
            nwb_metadata,
            parent=self,
            analysis_results=saved_results,
        )
        self._nwb_worker.export_finished.connect(self._on_nwb_export_finished)
        self._nwb_worker.export_error.connect(self._on_nwb_export_error)
        self._nwb_worker.start()

    def _on_nwb_export_finished(self, output_path_str: str) -> None:
        """Handle successful NWB export completion (called on the GUI thread)."""
        output_filepath = Path(output_path_str)
        log.debug(f"Success export NWB: {output_filepath}")
        self._status_bar.showMessage(f"Export successful: {output_filepath.name}", 5000)
        QtWidgets.QMessageBox.information(self, "Export Successful", f"Data saved to:\n{output_filepath}")
        self.update_state()

    def _on_nwb_export_error(self, error_msg: str) -> None:
        """Handle NWB export failure (called on the GUI thread)."""
        log.error(f"NWB Export failed: {error_msg}")
        # Show only the last line of the traceback in the status bar to keep it brief
        brief = error_msg.strip().splitlines()[-1]
        self._status_bar.showMessage(f"NWB Export failed: {brief}", 5000)
        QtWidgets.QMessageBox.critical(self, "NWB Export Error", f"Failed to export NWB:\n{brief}")
        self.update_state()

    # --- NEW CSV Handlers ---

    def _sync_trace_path_extension(self) -> None:
        """Update ``trace_output_path_edit`` suffix when the trace format combo changes."""
        if not getattr(self, "trace_output_path_edit", None) or not getattr(self, "trace_format_combo", None):
            return
        cur = self.trace_output_path_edit.text().strip()
        if not cur:
            return
        ext = str(self.trace_format_combo.currentData() or "csv")
        p = Path(cur)
        if p.suffix:
            self.trace_output_path_edit.setText(str(p.with_suffix(f".{ext}")))

    def _browse_trace_output_path(self) -> None:
        """Prompt user for waveform trace export file path."""
        rec = self._session_manager.current_recording
        ext = (
            str(self.trace_format_combo.currentData() or "csv") if getattr(self, "trace_format_combo", None) else "csv"
        )
        default_dir = self._settings.value("lastExportDirectory", "", type=str)
        stem = "exported_traces"
        if rec is not None and getattr(rec, "source_file", None) is not None:
            stem = str(rec.source_file.stem).replace("::", "_") + "_traces"
            if not default_dir:
                default_dir = str(rec.source_file.parent)
        default_path = str(Path(default_dir) / f"{stem}.{ext}") if default_dir else f"{stem}.{ext}"
        filters = "CSV (*.csv);;TSV (*.tsv);;MATLAB (*.mat);;NumPy Archive (*.npz)"
        chosen, sel_filter = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Waveform Traces", dir=default_path, filter=filters
        )
        if not chosen:
            return
        p = Path(chosen)
        f_low = str(sel_filter or "").lower()
        for cand_ext in ("csv", "tsv", "mat", "npz"):
            if f"*.{cand_ext}" in f_low and p.suffix.lower() != f".{cand_ext}":
                p = p.with_suffix(f".{cand_ext}")
                break
        if getattr(self, "trace_format_combo", None) is not None:
            idx = self.trace_format_combo.findData(p.suffix.lower().lstrip("."))
            if idx >= 0:
                self.trace_format_combo.setCurrentIndex(idx)
        self.trace_output_path_edit.setText(str(p))
        self._settings.setValue("lastExportDirectory", str(p.parent))
        self.update_state()

    def _resolve_active_explorer_pipeline(self):
        """Fetch active Explorer preprocessing pipeline when ``mode == 'preprocessed'``."""
        mw = self.window()
        exp = getattr(mw, "explorer_tab", None) if mw is not None else None
        return getattr(exp, "pipeline", None) if exp is not None else None

    def _do_export_traces(self) -> None:
        """Export raw, preprocessed, or averaged waveforms via ``TraceExporter``."""
        from synaptipy.infrastructure.exporters.trace_exporter import TraceExporter

        rec = self._session_manager.current_recording
        if rec is None:
            QtWidgets.QMessageBox.warning(self, "Export Error", "No recording loaded in Explorer.")
            return
        out_str = self.trace_output_path_edit.text().strip() if getattr(self, "trace_output_path_edit", None) else ""
        if not out_str:
            self._browse_trace_output_path()
            out_str = (
                self.trace_output_path_edit.text().strip() if getattr(self, "trace_output_path_edit", None) else ""
            )
        if not out_str:
            return
        fmt = str(self.trace_format_combo.currentData() or "csv")
        mode = str(self.trace_mode_combo.currentData() or "raw")
        inc_cmd = bool(self.trace_include_cmd_cb.isChecked())
        split_sw = bool(self.trace_split_sweeps_cb.isChecked()) and fmt in ("csv", "tsv")
        pipe = self._resolve_active_explorer_pipeline() if mode in ("preprocessed", "averaged") else None
        try:
            res = TraceExporter.export_traces(
                rec,
                Path(out_str),
                fmt=fmt,
                mode=mode,
                pipeline=pipe,
                split_by_sweep=split_sw,
                include_commands=inc_cmd,
            )
            files_list = res.get("files_written", [])
            msg = f"Exported {res['sweeps_exported']} sweep(s) across {res['channels_exported']} channel(s) to:\n"
            msg += files_list[0] if len(files_list) == 1 else f"{len(files_list)} files in {Path(out_str).parent}"
            self._status_bar.showMessage(f"Trace export complete ({fmt.upper()})", 5000)
            QtWidgets.QMessageBox.information(self, "Export Successful", msg)
        except Exception as exc:
            log.error("Waveform trace export failed: %s", exc, exc_info=True)
            QtWidgets.QMessageBox.critical(self, "Export Error", f"Failed to export waveform traces:\n{exc}")

    # Add methods for the analysis results export functionality
    def _browse_analysis_results_output_path(self):
        """Show file dialog matching the active Analysis Results format/layout."""
        mode = self.results_layout_combo.currentData() if hasattr(self, "results_layout_combo") else "wide"
        default_dir = self._settings.value("lastExportDirectory", "", type=str)
        ext_map = {"wide": "csv", "tidy": "csv", "prism": "xlsx", "xlsx": "xlsx", "json": "json"}
        ext = ext_map.get(str(mode), "csv")
        default_filename = f"analysis_results.{ext}"
        default_path = str(Path(default_dir) / default_filename) if default_dir else default_filename

        filters = "CSV Files (*.csv);;" "Excel Workbook (*.xlsx);;" "ZIP Archive (*.zip);;" "JSON Files (*.json)"
        filepath_str, selected_filter = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Save Analysis Results",
            dir=default_path,
            filter=filters,
        )

        if filepath_str:
            sel_low = str(selected_filter or "").lower()
            if "json" in sel_low and not filepath_str.lower().endswith(".json"):
                filepath_str += ".json"
            elif "excel" in sel_low and not filepath_str.lower().endswith(".xlsx"):
                filepath_str += ".xlsx"
            elif "zip" in sel_low and not filepath_str.lower().endswith(".zip"):
                filepath_str += ".zip"
            elif "csv" in sel_low and not filepath_str.lower().endswith(".csv"):
                filepath_str += ".csv"

            self.analysis_results_path_edit.setText(filepath_str)
            self._settings.setValue("lastExportDirectory", str(Path(filepath_str).parent))
            log.debug(f"Selected analysis results output path: {filepath_str}")
            self.update_state()

    def showEvent(self, event):
        """Auto-refresh saved analysis results whenever user switches to the Exporter tab."""
        super().showEvent(event)
        self._refresh_analysis_results()

    def populate_saved_results(self):
        """Public alias invoked by MainWindow.add_saved_result() for live table refresh."""
        self._refresh_analysis_results()

    def _refresh_analysis_results(self):
        """Refreshes the table of available analysis results."""
        # Access the main window to get the saved analysis results
        main_window = self.window()

        if not hasattr(main_window, "saved_analysis_results"):
            log.warning("MainWindow does not have saved_analysis_results attribute")
            return

        results = main_window.saved_analysis_results
        log.debug(f"Refreshing analysis results table with {len(results)} results")

        # Clear and setup the table
        self.analysis_results_table.setRowCount(0)
        self.analysis_results_table.setRowCount(len(results))

        for i, result in enumerate(results):
            # Extract key information for columns
            analysis_type = result.get("analysis_type", "Unknown")
            source_file = result.get("source_file_name", "Unknown")

            # Determine data source string
            data_source_type = result.get("data_source_used", "Unknown")
            trial_index = result.get("trial_index_used")
            if data_source_type == "Trial" and trial_index is not None:
                data_source = f"Trial {trial_index + 1}"
            else:
                data_source = data_source_type

            # Use Formatter
            value_str, details = AnalysisResultFormatter.format_result(result)

            # Format timestamp
            timestamp = "Unknown"
            if "timestamp_saved" in result:
                try:
                    dt = datetime.fromisoformat(result["timestamp_saved"])
                    timestamp = dt.strftime("%Y-%m-%d %H:%M:%S")
                except (ValueError, TypeError):
                    timestamp = str(result["timestamp_saved"])

            details_str = "; ".join(details)

            # Add items to the table
            self.analysis_results_table.setItem(i, 0, QtWidgets.QTableWidgetItem(analysis_type))
            self.analysis_results_table.setItem(i, 1, QtWidgets.QTableWidgetItem(source_file))
            self.analysis_results_table.setItem(i, 2, QtWidgets.QTableWidgetItem(data_source))
            self.analysis_results_table.setItem(i, 3, QtWidgets.QTableWidgetItem(value_str))
            self.analysis_results_table.setItem(i, 4, QtWidgets.QTableWidgetItem(timestamp))
            self.analysis_results_table.setItem(i, 5, QtWidgets.QTableWidgetItem(details_str))

        # Update export button state
        self.update_state()

    def _select_all_results(self):
        """Selects all rows in the analysis results table."""
        if not self.analysis_results_table:
            return

        self.analysis_results_table.selectAll()
        self.update_state()

    def _deselect_all_results(self):
        """Deselects all rows in the analysis results table."""
        if not self.analysis_results_table:
            return

        self.analysis_results_table.clearSelection()
        self.update_state()

    def _get_selected_results_indices(self):
        """Returns a list of indices for the selected results."""
        if not self.analysis_results_table:
            return []

        return [
            index.row() for index in self.analysis_results_table.selectedIndexes() if index.column() == 0
        ]  # Only count one selection per row

    @staticmethod
    def _flatten_result(res: dict) -> dict:  # noqa: C901
        """Flatten a single result dict, expanding nested objects/dicts."""
        flat_res = dict(res)
        flat_res.pop("schema_version", None)
        # Flatten consolidated-module schema: {"module_used": ..., "metrics": {...}}
        if isinstance(flat_res.get("metrics"), dict):
            for k, v in flat_res.pop("metrics").items():
                if k not in flat_res:
                    flat_res[k] = v
        if isinstance(flat_res.get("specific_data"), dict):
            for k, v in flat_res.pop("specific_data").items():
                if k not in flat_res:
                    flat_res[k] = v
        nested_obj = flat_res.get("result")
        if hasattr(nested_obj, "__dict__"):
            for k, v in nested_obj.__dict__.items():
                if k not in flat_res:
                    flat_res[k] = v
        if isinstance(flat_res.get("summary_stats"), dict):
            for k, v in flat_res["summary_stats"].items():
                if k not in flat_res:
                    flat_res[k] = v
        if isinstance(flat_res.get("parameters"), dict):
            for k, v in flat_res["parameters"].items():
                if k not in flat_res:
                    flat_res[k] = v
        return flat_res

    @staticmethod
    def _convert_result_val(val, key: Optional[str] = None):
        """Convert a single DataFrame cell value to a CSV-safe scalar preserving 10-sig-fig timestamps."""
        from synaptipy.infrastructure.exporters.csv_exporter import _sanitize_csv_value

        return _sanitize_csv_value(val, key=key)

    def _write_tidy_csvs(self, processed_results: list, output_path: str) -> Path:  # noqa: C901
        """Write wide CSV results to a file, per-analysis directory, or .zip archive with full provenance."""
        import re
        import shutil
        import tempfile
        import zipfile

        import numpy as np

        from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter, sanitize_dataframe_for_csv

        csv_exporter = CSVExporter()
        out_p = Path(output_path)
        raw_dicts = [r for r in processed_results if isinstance(r, dict)]

        if not out_p.is_dir() and out_p.suffix.lower() == ".csv":
            csv_exporter.export_analysis_results(
                raw_dicts,
                out_p,
                analysis_config={"export_source": "ExporterTab", "layout": "wide"},
            )
            return out_p

        df = pd.json_normalize(processed_results, sep=".")
        private_cols = [
            c
            for c in df.columns
            if str(c).startswith("_") or str(c).split(".")[0].startswith("_") or str(c) == "plot_payload"
        ]
        df = df.drop(columns=private_cols, errors="ignore")
        for col_name in list(df.columns):
            leaf_key = str(col_name).split(".")[-1]
            df[col_name] = df[col_name].map(lambda v, k=leaf_key: self._convert_result_val(v, key=k))
        df = df.replace(r"^\s*$", np.nan, regex=True)
        df = df.replace(["NaN", "N/A", "<NA>"], np.nan)

        grouped = df.groupby("analysis_type") if "analysis_type" in df.columns else [("Results", df)]
        if out_p.is_dir():
            output_dir = out_p
            zip_path = None
        else:
            out_p.parent.mkdir(parents=True, exist_ok=True)
            output_dir = Path(tempfile.mkdtemp())
            zip_path = out_p if out_p.suffix.lower() == ".zip" else out_p.with_suffix(".zip")

        raw_by_type: dict = {}
        for r_item in raw_dicts:
            a_key = r_item.get("analysis_type", "Results") if "analysis_type" in df.columns else "Results"
            raw_by_type.setdefault(a_key, []).append(r_item)

        bundled_files = []
        used_names: set = set()
        for analysis_type, group_df in grouped:
            cleaned_df = sanitize_dataframe_for_csv(group_df.dropna(axis=1, how="all"))
            safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", str(analysis_type)).strip(" ._") or "Results"
            base_name = safe_name
            suffix_idx = 2
            while safe_name.lower() in used_names:
                safe_name = f"{base_name}_{suffix_idx}"
                suffix_idx += 1
            used_names.add(safe_name.lower())
            csv_filepath = output_dir / f"{safe_name}.csv"
            cleaned_df.to_csv(csv_filepath, index=False, na_rep="")
            bundled_files.append(csv_filepath)
            type_rows = raw_by_type.get(analysis_type, [])
            csv_exporter._write_provenance(
                csv_path=csv_filepath,
                results=type_rows,
                analysis_config={"export_source": "ExporterTab", "analysis_type": str(analysis_type)},
            )
            prov_f = csv_filepath.with_name(csv_filepath.stem + "_provenance.json")
            if prov_f.is_file():
                bundled_files.append(prov_f)
            if type_rows:
                csv_exporter.export_events(type_rows, csv_filepath)
                csv_exporter.export_curves(type_rows, csv_filepath)
                csv_exporter.export_all_cleaned_event_traces(type_rows, csv_filepath)
                for suffix_tag in ("_events.csv", "_spikes.csv", "_curves.csv", "_cleaned_trace.csv"):
                    comp = csv_filepath.with_name(csv_filepath.stem + suffix_tag)
                    if comp.is_file():
                        bundled_files.append(comp)

        if zip_path is not None:
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for f in bundled_files:
                    if f.is_file():
                        zf.write(f, f.name)
            shutil.rmtree(output_dir, ignore_errors=True)
            return zip_path
        return output_dir

    def cleanup(self) -> None:
        """Disconnect and join any active NWB export worker thread before window destruction."""
        worker = getattr(self, "_nwb_worker", None)
        if worker is not None and worker.isRunning():
            try:
                worker.export_finished.disconnect()
            except (TypeError, RuntimeError):
                pass
            try:
                worker.export_error.disconnect()
            except (TypeError, RuntimeError):
                pass
            worker.wait(5000)

    def _dispatch_analysis_results_export(self, results_to_export: list, output_path: str) -> Path:
        """Flatten selected results and export them using the active tabular/JSON layout."""
        from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter

        processed_results = [self._flatten_result(r) for r in results_to_export]
        layout = (
            str(self.results_layout_combo.currentData() or "wide") if hasattr(self, "results_layout_combo") else "wide"
        )
        out_p = Path(output_path)
        if out_p.suffix.lower() == ".json":
            layout = "json"
        elif out_p.suffix.lower() == ".xlsx" and layout == "wide":
            layout = "xlsx"

        if layout == "wide" and (out_p.is_dir() or out_p.suffix.lower() != ".csv"):
            return self._write_tidy_csvs(processed_results, output_path)

        agg = bool(self.prism_aggregate_cb.isChecked()) if getattr(self, "prism_aggregate_cb", None) else True
        ok = CSVExporter().export_results(
            processed_results,
            out_p,
            layout=layout,
            analysis_config={"export_source": "ExporterTab", "layout": layout},
            aggregate_by_file=agg,
        )
        if not ok:
            raise RuntimeError(f"Exporter returned False for layout '{layout}'.")
        return out_p

    def _do_export_analysis_results(self):
        """Exports the selected analysis results to a CSV, XLSX, Prism, ZIP, or JSON file."""
        output_path = self.analysis_results_path_edit.text().strip()
        if not output_path:
            self._browse_analysis_results_output_path()
            output_path = self.analysis_results_path_edit.text().strip()
        if not output_path:
            return

        selected_indices = set(self._get_selected_results_indices())
        if not selected_indices:
            QtWidgets.QMessageBox.warning(self, "Export Error", "Please select at least one result to export.")
            return

        main_window = self.window()
        if not hasattr(main_window, "saved_analysis_results"):
            QtWidgets.QMessageBox.critical(self, "Export Error", "Cannot access analysis results.")
            return

        all_results = main_window.saved_analysis_results
        results_to_export = [all_results[i] for i in sorted(selected_indices) if i < len(all_results)]
        if not results_to_export:
            QtWidgets.QMessageBox.warning(self, "Export Error", "No valid results selected for export.")
            return

        try:
            final_path = self._dispatch_analysis_results_export(results_to_export, output_path)
            log.debug(f"Exported analysis results to: {final_path}")
            QtWidgets.QMessageBox.information(self, "Export Successful", f"Results exported to:\n{final_path}")
        except Exception as exc:
            log.error("Analysis results export failed: %s", exc, exc_info=True)
            QtWidgets.QMessageBox.critical(self, "Export Error", f"Failed to export results:\n{exc}")
