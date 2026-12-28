"""
Preprocessing widget for signal analysis.
Includes controls for Baseline Subtraction and Filtering (Notch, Bandpass, Lowpass, Highpass).
"""

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from synaptipy.shared.styling import style_button

log = logging.getLogger(__name__)


class PreprocessingWidget(QtWidgets.QWidget):
    """
    Widget containing preprocessing controls.
    Emits 'preprocessing_requested' signal when actions are triggered.
    """

    # Signal: emitted with a dictionary of settings
    # e.g. {'type': 'baseline', 'decimals': 1}
    # e.g. {'type': 'filter', 'method': 'lowpass', 'cutoff': 100, 'order': 5}
    preprocessing_requested = QtCore.Signal(dict)
    preprocessing_reset_requested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._setup_ui()

    def _setup_ui(self):
        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self.group_box = QtWidgets.QGroupBox("Preprocessing")
        group_layout = QtWidgets.QVBoxLayout(self.group_box)
        group_layout.setSpacing(10)

        group_layout.addWidget(self._build_reference_group())
        group_layout.addWidget(self._build_baseline_group())
        group_layout.addWidget(self._build_filter_group())
        main_layout.addWidget(self.group_box)

    def _build_reference_group(self) -> QtWidgets.QGroupBox:
        """Construct the Reference / Blocker Subtraction sub-group."""
        ref_group = QtWidgets.QGroupBox("Reference / Blocker Subtraction")
        ref_layout = QtWidgets.QVBoxLayout(ref_group)
        ref_layout.setContentsMargins(5, 5, 5, 5)

        file_row = QtWidgets.QHBoxLayout()
        file_row.addWidget(QtWidgets.QLabel("Blocker:"))
        self.reference_file_combo = QtWidgets.QComboBox()
        self.reference_file_combo.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.reference_file_combo.setMinimumContentsLength(8)
        self.reference_file_combo.addItem("(None)", userData=None)
        self.reference_file_combo.setToolTip(
            "Select a loaded blocker/reference recording (e.g. TTX, Cd2+, 4-AP, NBQX)\n"
            "to subtract from the active control recording across all Analyser tabs."
        )
        file_row.addWidget(self.reference_file_combo, 1)
        ref_layout.addLayout(file_row)

        mode_row = QtWidgets.QHBoxLayout()
        mode_row.addWidget(QtWidgets.QLabel("Mode:"))
        self.reference_mode_combo = QtWidgets.QComboBox()
        self.reference_mode_combo.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.reference_mode_combo.setMinimumContentsLength(8)
        self.reference_mode_combo.addItem("Sweep-by-sweep (k vs k)", userData="sweep_by_sweep")
        self.reference_mode_combo.addItem("Subtract Reference Mean", userData="reference_mean")
        self.reference_mode_combo.setToolTip(
            "Sweep-by-sweep (k vs k): subtract sweep k of the blocker file from sweep k of control (step protocols).\n"
            "Subtract Reference Mean: subtract the mean trace of the blocker file from every sweep (evoked protocols)."
        )
        mode_row.addWidget(self.reference_mode_combo, 1)
        ref_layout.addLayout(mode_row)

        self.apply_reference_btn = QtWidgets.QPushButton("Apply Subtraction")
        style_button(self.apply_reference_btn, style="secondary")
        self.apply_reference_btn.setToolTip(
            "Apply Control - Reference trace subtraction before baseline and filter stages.\n"
            "Select '(None)' and click Apply to remove reference subtraction."
        )
        self.apply_reference_btn.clicked.connect(self._on_reference_apply_clicked)
        ref_layout.addWidget(self.apply_reference_btn)
        return ref_group

    def set_available_recordings(
        self,
        items: List[Dict[str, Any]],
        exclude_path: Optional[Any] = None,
    ) -> None:
        """Populate the Blocker/Reference selector from loaded session items."""
        prev_data = self.reference_file_combo.currentData()
        excl_str = (
            str(Path(exclude_path).resolve())
            if exclude_path and Path(str(exclude_path)).exists()
            else str(exclude_path or "")
        )
        self.reference_file_combo.blockSignals(True)
        self.reference_file_combo.clear()
        self.reference_file_combo.addItem("(None)", userData=None)
        seen = set()
        for item in items or []:
            p = item.get("path")
            if p is None:
                continue
            p_str = str(p)
            norm = str(Path(p_str).resolve()) if Path(p_str).exists() else p_str
            if norm in seen or (excl_str and norm == excl_str):
                continue
            seen.add(norm)
            label = Path(p_str.split("::", 1)[0]).name if "::" in p_str else Path(p_str).name
            if "::" in p_str:
                label = f"{label} [{p_str.split('::', 1)[1]}]"
            self.reference_file_combo.addItem(label, userData=p_str)
        if prev_data is not None:
            idx = self.reference_file_combo.findData(prev_data)
            if idx >= 0:
                self.reference_file_combo.setCurrentIndex(idx)
        self.reference_file_combo.blockSignals(False)

    def _on_reference_apply_clicked(self) -> None:
        ref_path = self.reference_file_combo.currentData()
        if not ref_path:
            self.preprocessing_requested.emit({"type": "reference", "method": "none"})
            return
        mode = str(self.reference_mode_combo.currentData() or "sweep_by_sweep")
        ref_label = self.reference_file_combo.currentText()
        self.preprocessing_requested.emit(
            {
                "type": "reference",
                "method": mode,
                "reference_file": str(ref_path),
                "reference_name": ref_label,
            }
        )

    @staticmethod
    def _set_input_tooltip(page: QtWidgets.QWidget, key: str, tooltip: str) -> None:
        inputs = getattr(page, "inputs", {})
        field = inputs.get(key)
        if field is not None:
            field.setToolTip(tooltip)

    def _build_baseline_group(self) -> QtWidgets.QGroupBox:
        """Construct the Baseline Correction sub-group."""
        baseline_group = QtWidgets.QGroupBox("Baseline Correction")
        baseline_layout = QtWidgets.QVBoxLayout(baseline_group)
        baseline_layout.setContentsMargins(5, 5, 5, 5)

        bl_type_layout = QtWidgets.QHBoxLayout()
        bl_type_layout.addWidget(QtWidgets.QLabel("Method:"))
        self.baseline_type_combo = QtWidgets.QComboBox()
        self.baseline_type_combo.addItems(["None", "Mode", "Mean", "Median", "Linear Detrend"])
        self.baseline_type_combo.setToolTip(
            "Baseline correction method:\n"
            "  None  - remove existing baseline correction\n"
            "  Mode  - subtract the most-frequent amplitude value\n"
            "  Mean  - subtract the mean of the selected time window\n"
            "  Median - subtract the median of the selected time window\n"
            "  Linear Detrend - fit and subtract a linear trend"
        )
        self.baseline_type_combo.currentIndexChanged.connect(self._on_baseline_type_changed)
        bl_type_layout.addWidget(self.baseline_type_combo, 1)
        baseline_layout.addLayout(bl_type_layout)

        tw_layout = QtWidgets.QHBoxLayout()
        tw_layout.addWidget(QtWidgets.QLabel("Time Window:"))
        self.bl_tw_start = QtWidgets.QLineEdit("0.0")
        self.bl_tw_start.setValidator(QtGui.QDoubleValidator())
        self.bl_tw_start.setMaximumWidth(84)
        self.bl_tw_start.setToolTip("Baseline window start time (seconds). Used by Mode / Mean / Median methods.")
        tw_layout.addWidget(self.bl_tw_start)
        tw_layout.addWidget(QtWidgets.QLabel("-"))
        self.bl_tw_end = QtWidgets.QLineEdit("0.05")
        self.bl_tw_end.setValidator(QtGui.QDoubleValidator())
        self.bl_tw_end.setMaximumWidth(84)
        self.bl_tw_end.setToolTip("Baseline window end time (seconds). Used by Mode / Mean / Median methods.")
        tw_layout.addWidget(self.bl_tw_end)
        tw_layout.addWidget(QtWidgets.QLabel("s"))
        tw_layout.addStretch()
        baseline_layout.addLayout(tw_layout)

        self.bl_param_stack = QtWidgets.QStackedWidget()
        self.bl_param_stack.addWidget(QtWidgets.QWidget())  # Page 0: None

        self.page_bl_mode = self._create_param_page([("Decimals:", "1", "decimals")])
        if "decimals" in self.page_bl_mode.inputs:
            self.page_bl_mode.inputs["decimals"].setValidator(QtGui.QIntValidator())
            self.page_bl_mode.inputs["decimals"].setToolTip("Rounding precision for mode histogram (integer).")
        self.bl_param_stack.addWidget(self.page_bl_mode)  # Page 1: Mode

        self.bl_param_stack.addWidget(QtWidgets.QWidget())  # Page 2: Mean
        self.bl_param_stack.addWidget(QtWidgets.QWidget())  # Page 3: Median
        self.bl_param_stack.addWidget(QtWidgets.QWidget())  # Page 4: Linear Detrend
        baseline_layout.addWidget(self.bl_param_stack)

        self.apply_baseline_btn = QtWidgets.QPushButton("Apply Baseline")
        style_button(self.apply_baseline_btn, style="secondary")
        self.apply_baseline_btn.setToolTip(
            "Apply the selected baseline correction.\n"
            "Select 'None' and click Apply to remove an existing baseline correction."
        )
        self.apply_baseline_btn.clicked.connect(self._on_baseline_apply_clicked)
        self.apply_baseline_btn.setEnabled(True)
        baseline_layout.addWidget(self.apply_baseline_btn)
        return baseline_group

    def _build_filter_group(self) -> QtWidgets.QWidget:
        """Construct the digital Filter Controls sub-group."""
        filter_group = QtWidgets.QWidget()
        filter_layout = QtWidgets.QVBoxLayout(filter_group)
        filter_layout.setContentsMargins(0, 0, 0, 0)

        type_layout = QtWidgets.QHBoxLayout()
        type_layout.addWidget(QtWidgets.QLabel("Filter:"))
        self.filter_type_combo = QtWidgets.QComboBox()
        self.filter_type_combo.addItems(["None", "Lowpass", "Highpass", "Bandpass", "Notch", "Harmonic Comb"])
        self.filter_type_combo.setToolTip(
            "Signal filter type:\n"
            "  Lowpass       - remove frequencies above the cutoff (smooth slow signals)\n"
            "  Highpass      - remove frequencies below the cutoff (remove DC drift)\n"
            "  Bandpass      - keep frequencies between low and high cutoffs\n"
            "  Notch         - remove a narrow frequency band (e.g. 50/60 Hz mains noise)\n"
            "  Harmonic Comb - remove fundamental frequency and all harmonics up to Nyquist"
        )
        self.filter_type_combo.currentIndexChanged.connect(self._on_filter_type_changed)
        type_layout.addWidget(self.filter_type_combo, 1)
        filter_layout.addLayout(type_layout)

        self.param_stack = QtWidgets.QStackedWidget()
        self.param_stack.addWidget(QtWidgets.QWidget())  # Page 0: None

        self.page_lowpass = self._create_param_page(
            [("Cutoff (Hz):", "1000", "cutoff"), ("Order:", "5", "order")],
            include_topology=True,
        )
        self._set_input_tooltip(
            self.page_lowpass, "cutoff", "Lowpass -3 dB cutoff frequency in Hz. Signals above this are attenuated."
        )
        self._set_input_tooltip(
            self.page_lowpass, "order", "IIR filter order (1-10) for Butterworth/Bessel. Not used for Gaussian."
        )
        self.param_stack.addWidget(self.page_lowpass)

        self.page_highpass = self._create_param_page(
            [("Cutoff (Hz):", "1", "cutoff"), ("Order:", "5", "order")],
            include_topology=True,
        )
        self._set_input_tooltip(
            self.page_highpass, "cutoff", "Highpass -3 dB cutoff frequency in Hz. Signals below this are attenuated."
        )
        self._set_input_tooltip(
            self.page_highpass, "order", "IIR filter order (1-10) for Butterworth/Bessel. Not used for Gaussian."
        )
        self.param_stack.addWidget(self.page_highpass)

        self.page_bandpass = self._create_param_page(
            [("Low Cut (Hz):", "1", "low_cut"), ("High Cut (Hz):", "300", "high_cut"), ("Order:", "5", "order")],
            include_topology=True,
        )
        self.param_stack.addWidget(self.page_bandpass)

        self.page_notch = self._create_param_page([("Freq (Hz):", "50", "freq"), ("Q-Factor:", "30", "q_factor")])
        self.param_stack.addWidget(self.page_notch)

        self.page_comb = self._create_param_page([("Fund. (Hz):", "50", "freq"), ("Q-Factor:", "30", "q_factor")])
        self._set_input_tooltip(
            self.page_comb,
            "freq",
            "Fundamental mains frequency in Hz (e.g. 50 or 60 Hz); strips all harmonics < Nyquist.",
        )
        self._set_input_tooltip(
            self.page_comb, "q_factor", "Notch quality factor Q (higher = narrower harmonic notches)."
        )
        self.param_stack.addWidget(self.page_comb)

        filter_layout.addWidget(self.param_stack)

        btns_layout = QtWidgets.QHBoxLayout()
        self.apply_filter_btn = QtWidgets.QPushButton("Apply Filter")
        style_button(self.apply_filter_btn, style="secondary")
        self.apply_filter_btn.setToolTip(
            "Apply the selected filter to the trace. This step runs AFTER baseline correction."
        )
        self.apply_filter_btn.clicked.connect(self._on_apply_filter_clicked)
        self.apply_filter_btn.setEnabled(False)
        btns_layout.addWidget(self.apply_filter_btn)

        self.reset_btn = QtWidgets.QPushButton("Reset Preprocessing")
        style_button(self.reset_btn, style="danger")
        self.reset_btn.setToolTip("Clear all filters/baseline corrections and revert to raw data.")
        self.reset_btn.clicked.connect(self._on_reset_clicked)
        btns_layout.addWidget(self.reset_btn)

        filter_layout.addLayout(btns_layout)
        return filter_group

    _FILTER_METHOD_MAP = {
        0: "none",
        1: "lowpass",
        2: "highpass",
        3: "bandpass",
        4: "notch",
        5: "comb",
    }

    def _create_param_page(self, inputs: list, include_topology: bool = False) -> QtWidgets.QWidget:
        """
        Helper to create a parameter page.
        inputs: list of tuples (label_text, default_value, internal_name)
        include_topology: when True, adds a Topology selector (Butterworth / Bessel / Gaussian).
        """
        widget = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(widget)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        row_layout = QtWidgets.QHBoxLayout()
        row_layout.setContentsMargins(0, 0, 0, 0)

        widget.inputs = {}  # Store references to input fields
        widget.topology_combo = None

        for label_text, default_val, name in inputs:
            row_layout.addWidget(QtWidgets.QLabel(label_text))

            line_edit = QtWidgets.QLineEdit(default_val)
            # Add validator for numbers
            line_edit.setValidator(QtGui.QDoubleValidator())
            line_edit.setMaximumWidth(84)

            row_layout.addWidget(line_edit)
            widget.inputs[name] = line_edit

        row_layout.addStretch()
        outer.addLayout(row_layout)

        if include_topology:
            topo_layout = QtWidgets.QHBoxLayout()
            topo_layout.setContentsMargins(0, 0, 0, 0)
            topo_layout.addWidget(QtWidgets.QLabel("Topology:"))
            topo_combo = QtWidgets.QComboBox()
            topo_combo.addItems(["Butterworth", "Bessel", "Gaussian"])
            topo_combo.setToolTip(
                "Filter transfer-function topology:\n"
                "  Butterworth - maximally flat passband (general-purpose)\n"
                "  Bessel      - linear phase / zero overshoot (-3 dB normalized; Colquhoun & Sigworth, 1995)\n"
                "  Gaussian    - zero ringing step response (-3 dB cutoff)"
            )
            order_edit = widget.inputs.get("order")
            if order_edit is not None:
                topo_combo.currentTextChanged.connect(
                    lambda txt, oe=order_edit: oe.setEnabled(txt.strip().lower() != "gaussian")
                )
            topo_layout.addWidget(topo_combo, 1)
            topo_layout.addStretch()
            outer.addLayout(topo_layout)
            widget.topology_combo = topo_combo

        return widget

    def _on_filter_type_changed(self, index):
        self.param_stack.setCurrentIndex(index)
        # Enable apply button only if not "None" (index 0)
        self.apply_filter_btn.setEnabled(index != 0)

    def _on_apply_filter_clicked(self):
        idx = self.filter_type_combo.currentIndex()
        filter_method = self._FILTER_METHOD_MAP.get(idx, self.filter_type_combo.currentText().lower())
        if filter_method == "none":
            return

        settings = {"type": "filter", "method": filter_method}

        # Get current page widget
        current_page = self.param_stack.currentWidget()
        if hasattr(current_page, "inputs"):
            for name, line_edit in current_page.inputs.items():
                try:
                    val = float(line_edit.text())
                    if name == "order":
                        val = int(round(val))
                    settings[name] = val
                except ValueError:
                    log.warning(f"Invalid input for {name}: {line_edit.text()}")
                    from PySide6.QtWidgets import QMessageBox

                    QMessageBox.warning(
                        self, "Invalid Input", f"'{line_edit.text()}' is not a valid number for {name}."
                    )
                    return

        topo_combo = getattr(current_page, "topology_combo", None)
        if topo_combo is not None:
            settings["filter_type"] = topo_combo.currentText().strip().lower()

        log.debug(f"Filter requested: {settings}")
        self.preprocessing_requested.emit(settings)

    def _on_reset_clicked(self):
        log.debug("Reset preprocessing requested")
        self.preprocessing_reset_requested.emit()

    def reset_ui(self):
        """Reset all UI controls to their default ("None") state.

        Called after a preprocessing reset so the widget visually reflects
        that no preprocessing is active.
        """
        self.reference_file_combo.setCurrentIndex(0)  # "(None)"
        self.reference_mode_combo.setCurrentIndex(0)
        self.baseline_type_combo.setCurrentIndex(0)  # "None"
        self.filter_type_combo.setCurrentIndex(0)  # "None"
        for page in (self.page_lowpass, self.page_highpass, self.page_bandpass):
            topo = getattr(page, "topology_combo", None)
            if topo is not None:
                topo.setCurrentIndex(0)  # "Butterworth"

    def sync_from_settings(self, settings: Optional[Dict[str, Any]]) -> None:  # noqa: C901
        """Synchronize UI dropdowns and parameter inputs from a slot-based settings dictionary."""
        if not isinstance(settings, dict) or not settings:
            self.reset_ui()
            return

        # 1. Reference slot
        ref_cfg = settings.get("reference")
        if isinstance(ref_cfg, dict) and ref_cfg.get("reference_file"):
            ref_path = str(ref_cfg["reference_file"])
            idx = self.reference_file_combo.findData(ref_path)
            if idx >= 0:
                self.reference_file_combo.setCurrentIndex(idx)
            mode_val = str(ref_cfg.get("method") or ref_cfg.get("mode") or "sweep_by_sweep")
            m_idx = self.reference_mode_combo.findData(mode_val)
            if m_idx >= 0:
                self.reference_mode_combo.setCurrentIndex(m_idx)
        else:
            self.reference_file_combo.setCurrentIndex(0)

        # 2. Baseline slot
        bl_cfg = settings.get("baseline")
        bl_rev = {"none": 0, "mode": 1, "mean": 2, "median": 3, "linear": 4}
        if isinstance(bl_cfg, dict):
            bl_method = str(bl_cfg.get("method", "none")).strip().lower()
            self.baseline_type_combo.setCurrentIndex(bl_rev.get(bl_method, 0))
            if "start_t" in bl_cfg and bl_cfg["start_t"] is not None:
                self.bl_tw_start.setText(str(bl_cfg["start_t"]))
            if "end_t" in bl_cfg and bl_cfg["end_t"] is not None:
                self.bl_tw_end.setText(str(bl_cfg["end_t"]))
            if bl_method == "mode" and "decimals" in bl_cfg and "decimals" in self.page_bl_mode.inputs:
                self.page_bl_mode.inputs["decimals"].setText(str(bl_cfg["decimals"]))
        else:
            self.baseline_type_combo.setCurrentIndex(0)

        # 3. Filter slot (reflect first/latest active filter)
        filt_map = settings.get("filters")
        rev_filter = {v: k for k, v in self._FILTER_METHOD_MAP.items()}
        active_f: Optional[Dict[str, Any]] = None
        if isinstance(filt_map, dict) and filt_map:
            for f_val in filt_map.values():
                if isinstance(f_val, dict) and str(f_val.get("method", "")).strip().lower() not in ("", "none"):
                    active_f = f_val
        if active_f is not None:
            f_method = str(active_f.get("method", "none")).strip().lower()
            f_idx = rev_filter.get(f_method, 0)
            self.filter_type_combo.setCurrentIndex(f_idx)
            page = self.param_stack.widget(f_idx)
            for key, line_edit in getattr(page, "inputs", {}).items():
                if key in active_f and active_f[key] is not None:
                    line_edit.setText(str(active_f[key]))
            topo = getattr(page, "topology_combo", None)
            if topo is not None and active_f.get("filter_type"):
                t_name = str(active_f["filter_type"]).strip().capitalize()
                t_idx = topo.findText(t_name)
                if t_idx >= 0:
                    topo.setCurrentIndex(t_idx)
        else:
            self.filter_type_combo.setCurrentIndex(0)

    def _on_baseline_type_changed(self, index):
        self.bl_param_stack.setCurrentIndex(index)
        # Apply button remains enabled at all times; selecting "None" + Apply removes the baseline.

    def _on_baseline_apply_clicked(self):  # noqa: C901
        # method_map indices match the combo: 0=None, 1=Mode, 2=Mean, 3=Median, 4=Linear
        method_map = {0: "none", 1: "mode", 2: "mean", 3: "median", 4: "linear"}
        idx = self.baseline_type_combo.currentIndex()

        if idx == 0:
            # "None" selected — signal a baseline removal/revert
            log.debug("Baseline removal requested (method=none)")
            self.preprocessing_requested.emit({"type": "baseline", "method": "none"})
            return

        settings = {"type": "baseline", "method": method_map.get(idx, "mean")}

        # Add time window parameters from the dedicated fields
        try:
            settings["start_t"] = float(self.bl_tw_start.text())
        except ValueError:
            settings["start_t"] = 0.0
        try:
            settings["end_t"] = float(self.bl_tw_end.text())
        except ValueError:
            settings["end_t"] = 0.05

        # Get method-specific params from current stack page
        current_page = self.bl_param_stack.currentWidget()
        if hasattr(current_page, "inputs"):
            for name, line_edit in current_page.inputs.items():
                try:
                    val = float(line_edit.text())
                    if name == "decimals":
                        val = int(val)
                    settings[name] = val
                except ValueError:
                    log.warning(f"Invalid input: {line_edit.text()}")
                    from PySide6.QtWidgets import QMessageBox

                    QMessageBox.warning(self, "Invalid Input", f"'{line_edit.text()}' is not a valid number.")
                    return

        log.debug(f"Baseline requested: {settings}")
        self.preprocessing_requested.emit(settings)

    def set_processing_state(self, is_processing: bool):
        """Enable/Disable controls during processing."""
        self.reference_file_combo.setEnabled(not is_processing)
        self.reference_mode_combo.setEnabled(not is_processing)
        self.apply_reference_btn.setEnabled(not is_processing)
        self.baseline_type_combo.setEnabled(not is_processing)
        # Apply Baseline is always enabled (index 0 = "None" removes baseline)
        self.apply_baseline_btn.setEnabled(not is_processing)

        self.apply_filter_btn.setEnabled(not is_processing and self.filter_type_combo.currentIndex() != 0)
        self.reset_btn.setEnabled(not is_processing)
        self.filter_type_combo.setEnabled(not is_processing)
        self.group_box.setTitle("Preprocessing (Running...)" if is_processing else "Preprocessing")
