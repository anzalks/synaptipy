# src/synaptipy/application/gui/nwb_dialog.py
# -*- coding: utf-8 -*-
"""
Dialog for collecting NWB session metadata before export.
Supports comprehensive metadata including Subject, Device, and Electrode details.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from PySide6 import QtCore, QtWidgets

from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

try:
    import tzlocal
except ImportError:
    tzlocal = None

try:
    from synaptipy.application.session_manager import SessionManager as _SessionManager
except ImportError:
    _SessionManager = None  # type: ignore[assignment,misc]

# Use a specific logger if desired, or fallback to root
log = logging.getLogger(__name__)

_CHANNEL_ROLE_CHOICES: Tuple[Tuple[str, str], ...] = (
    ("Intracellular Current-Clamp (icephys)", "intracellular_cc"),
    ("Intracellular Voltage-Clamp (icephys)", "intracellular_vc"),
    ("Digital TTL / Trigger (/stimulus/presentation)", "ttl_stimulus"),
    ("Optical ROI Trace (pynwb.ophys)", "optical_ophys"),
    ("Auxiliary / Field (/acquisition TimeSeries)", "auxiliary"),
)


class NwbMetadataDialog(QtWidgets.QDialog):
    """
    A tabbed dialog for configuring NWB file metadata.
    Tabs: Session, Subject, Device, Channels / Electrodes.
    """

    def __init__(self, recording=None, parent: Optional[QtWidgets.QWidget] = None):
        """
        Args:
            recording: Optional Recording object to pre-fill metadata from.
            parent: Parent widget.
        """
        super().__init__(parent)
        self.setWindowTitle("NWB Export Metadata")
        self.resize(650, 560)
        self.setModal(True)

        self.recording = recording
        self._validated_metadata: Optional[Dict[str, Any]] = None
        self._channel_role_combos: Dict[str, QtWidgets.QComboBox] = {}
        self._setup_ui()
        self._prefill_data()

    def _setup_ui(self):
        """Builds the tabbed UI structure."""
        main_layout = QtWidgets.QVBoxLayout(self)

        self.tab_widget = QtWidgets.QTabWidget()
        main_layout.addWidget(self.tab_widget)

        self.session_tab = self._create_session_tab()
        self.subject_tab = self._create_subject_tab()
        self.device_tab = self._create_device_tab()
        self.electrode_tab = self._create_electrode_tab()

        self.tab_widget.addTab(self.session_tab, "Session")
        self.tab_widget.addTab(self.subject_tab, "Subject")
        self.tab_widget.addTab(self.device_tab, "Device")
        self.tab_widget.addTab(self.electrode_tab, "Channels / Electrodes")

        self.strict_dandi_checkbox = QtWidgets.QCheckBox(
            "Enforce Strict DANDI Archive Validation (binomial/NCBI species, ISO-8601 age/DOB, BIDS IDs)"
        )
        self.strict_dandi_checkbox.setToolTip(
            "When checked, blocks export unless all DANDI Archive metadata rules pass."
        )
        main_layout.addWidget(self.strict_dandi_checkbox)

        self.button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        self.button_box.accepted.connect(self._on_accept)
        self.button_box.rejected.connect(self.reject)
        main_layout.addWidget(self.button_box)

    def _create_session_tab(self) -> QtWidgets.QWidget:
        widget = QtWidgets.QWidget()
        layout = QtWidgets.QFormLayout(widget)

        self.session_description = QtWidgets.QLineEdit()
        self.session_description.setPlaceholderText("Description of the experimental session...")

        self.identifier = QtWidgets.QLineEdit()
        self.identifier.setPlaceholderText("Unique session ID (UUID)")
        uuid_layout = QtWidgets.QHBoxLayout()
        uuid_layout.addWidget(self.identifier)
        self.refresh_uuid_btn = QtWidgets.QPushButton("Gen UUID")
        self.refresh_uuid_btn.setMinimumWidth(88)
        self.refresh_uuid_btn.clicked.connect(lambda: self.identifier.setText(str(uuid.uuid4())))
        uuid_layout.addWidget(self.refresh_uuid_btn)

        self.session_start_time = QtWidgets.QDateTimeEdit(datetime.now())
        self.session_start_time.setCalendarPopup(True)
        self.session_start_time.setDisplayFormat("yyyy-MM-dd HH:mm:ss t")
        self.session_start_time.setTimeSpec(QtCore.Qt.TimeSpec.TimeZone)

        self.session_id = QtWidgets.QLineEdit()
        self.session_id.setPlaceholderText("BIDS-safe ID (letters, digits, '_', '-')")
        self.experimenter = QtWidgets.QLineEdit()
        self.experimenter.setPlaceholderText("Last, First (separate multiple with ';')")
        self.lab = QtWidgets.QLineEdit()
        self.institution = QtWidgets.QLineEdit()
        self.protocol = QtWidgets.QLineEdit()
        self.protocol.setPlaceholderText("Experimental protocol label")
        self.pharmacology = QtWidgets.QLineEdit()
        self.pharmacology.setPlaceholderText("Bath drugs / blockers (optional)")
        self.slices = QtWidgets.QLineEdit()
        self.slices.setPlaceholderText("Slice thickness, orientation, ACSF (optional)")

        env_row = QtWidgets.QHBoxLayout()
        self.recording_temperature = QtWidgets.QLineEdit()
        self.recording_temperature.setPlaceholderText("degC (e.g. 34.0)")
        self.liquid_junction_potential = QtWidgets.QLineEdit()
        self.liquid_junction_potential.setPlaceholderText("LJP mV (optional)")
        env_row.addWidget(QtWidgets.QLabel("Temp (degC):"))
        env_row.addWidget(self.recording_temperature)
        env_row.addWidget(QtWidgets.QLabel("LJP (mV):"))
        env_row.addWidget(self.liquid_junction_potential)

        self.notes = QtWidgets.QTextEdit()
        self.notes.setPlaceholderText("Additional experimental notes...")
        self.notes.setMaximumHeight(64)

        layout.addRow("Description*:", self.session_description)
        layout.addRow("Identifier*:", uuid_layout)
        layout.addRow("Start Time*:", self.session_start_time)
        layout.addRow("Session ID:", self.session_id)
        layout.addRow("Experimenter:", self.experimenter)
        layout.addRow("Lab:", self.lab)
        layout.addRow("Institution:", self.institution)
        layout.addRow("Protocol:", self.protocol)
        layout.addRow("Pharmacology:", self.pharmacology)
        layout.addRow("Preparation / Slices:", self.slices)
        layout.addRow("Environment:", env_row)
        layout.addRow("Notes:", self.notes)
        layout.addRow(QtWidgets.QLabel("<i>* Required fields</i>"))

        return widget

    def _create_subject_tab(self) -> QtWidgets.QWidget:
        widget = QtWidgets.QWidget()
        layout = QtWidgets.QFormLayout(widget)

        self.subject_id = QtWidgets.QLineEdit()
        self.subject_id.setPlaceholderText("Unique BIDS-safe subject ID (e.g. mouse-01)")

        self.species = QtWidgets.QComboBox()
        self.species.setEditable(True)
        self.species.addItems(
            [
                "",
                "Mus musculus",
                "Rattus norvegicus",
                "Homo sapiens",
                "Drosophila melanogaster",
                "Danio rerio",
                "Caenorhabditis elegans",
                "Macaca mulatta",
            ]
        )
        self.species.setPlaceholderText("Binomial Latin name or NCBITaxon URI")

        age_row = QtWidgets.QHBoxLayout()
        self.subject_age = QtWidgets.QLineEdit()
        self.subject_age.setPlaceholderText("ISO 8601 duration (e.g., P90D, P14D/P21D)")
        self.age_reference = QtWidgets.QComboBox()
        self.age_reference.addItems(["birth", "gestational"])
        age_row.addWidget(self.subject_age, stretch=1)
        age_row.addWidget(QtWidgets.QLabel("Ref:"))
        age_row.addWidget(self.age_reference)

        self.date_of_birth = QtWidgets.QLineEdit()
        self.date_of_birth.setPlaceholderText("YYYY-MM-DD (optional alternative to Age)")

        self.subject_sex = QtWidgets.QComboBox()
        self.subject_sex.addItems(["U", "M", "F", "O"])
        self.subject_sex.setCurrentText("U")
        self.subject_sex.setToolTip("M=Male, F=Female, O=Other, U=Unknown")

        self.strain = QtWidgets.QLineEdit()
        self.strain.setPlaceholderText("e.g., C57BL/6J (optional)")
        self.genotype = QtWidgets.QLineEdit()
        self.weight = QtWidgets.QLineEdit()
        self.subject_description = QtWidgets.QLineEdit()

        layout.addRow("Subject ID (DANDI)*:", self.subject_id)
        layout.addRow("Species:", self.species)
        layout.addRow("Age (ISO 8601):", age_row)
        layout.addRow("Date of Birth:", self.date_of_birth)
        layout.addRow("Sex:", self.subject_sex)
        layout.addRow("Strain:", self.strain)
        layout.addRow("Genotype:", self.genotype)
        layout.addRow("Weight:", self.weight)
        layout.addRow("Description:", self.subject_description)

        return widget

    def _create_device_tab(self) -> QtWidgets.QWidget:
        widget = QtWidgets.QWidget()
        layout = QtWidgets.QFormLayout(widget)

        self.device_name = QtWidgets.QLineEdit()
        self.device_description = QtWidgets.QLineEdit()
        self.device_manufacturer = QtWidgets.QLineEdit()

        layout.addRow("Device Name:", self.device_name)
        layout.addRow("Description*:", self.device_description)
        layout.addRow("Manufacturer:", self.device_manufacturer)
        layout.addRow(QtWidgets.QLabel("<i>* Required by NWB 2.x Device schema</i>"))

        return widget

    def _create_electrode_tab(self) -> QtWidgets.QWidget:
        widget = QtWidgets.QWidget()
        vbox = QtWidgets.QVBoxLayout(widget)

        form = QtWidgets.QFormLayout()
        form.addRow(QtWidgets.QLabel("<b>Default Intracellular Electrode & Optical Settings:</b>"))
        self.elec_description = QtWidgets.QLineEdit("Intracellular Electrode")
        self.elec_location = QtWidgets.QLineEdit("Soma")
        self.elec_filtering = QtWidgets.QLineEdit("Unknown")

        opt_row = QtWidgets.QHBoxLayout()
        self.optical_indicator = QtWidgets.QLineEdit()
        self.optical_indicator.setPlaceholderText("Indicator (e.g. GCaMP6f)")
        self.excitation_lambda = QtWidgets.QLineEdit()
        self.excitation_lambda.setPlaceholderText("Excitation nm (488)")
        self.emission_lambda = QtWidgets.QLineEdit()
        self.emission_lambda.setPlaceholderText("Emission nm (510)")
        opt_row.addWidget(self.optical_indicator)
        opt_row.addWidget(self.excitation_lambda)
        opt_row.addWidget(self.emission_lambda)

        form.addRow("Electrode Description:", self.elec_description)
        form.addRow("Anatomical Location:", self.elec_location)
        form.addRow("Hardware Filtering:", self.elec_filtering)
        form.addRow("Optical (ophys):", opt_row)
        vbox.addLayout(form)

        vbox.addWidget(QtWidgets.QLabel("<b>Per-Channel NWB Export Role Override:</b>"))
        self.channel_role_table = QtWidgets.QTableWidget(0, 3)
        self.channel_role_table.setHorizontalHeaderLabels(["Channel", "Units", "NWB Export Role"])
        self.channel_role_table.horizontalHeader().setSectionResizeMode(
            0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents
        )
        self.channel_role_table.horizontalHeader().setSectionResizeMode(
            1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents
        )
        self.channel_role_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.channel_role_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        vbox.addWidget(self.channel_role_table, stretch=1)

        return widget

    def _populate_channel_role_table(self) -> None:
        """Populate per-channel NWB role comboboxes from ``self.recording.channels``."""
        self._channel_role_combos.clear()
        self.channel_role_table.setRowCount(0)
        channels = getattr(self.recording, "channels", None) if self.recording is not None else None
        if not isinstance(channels, dict) or not channels:
            return
        for row_idx, (cid, ch_obj) in enumerate(channels.items()):
            self.channel_role_table.insertRow(row_idx)
            ch_name = str(getattr(ch_obj, "name", cid) or cid)
            ch_unit = str(getattr(ch_obj, "units", "") or "")
            self.channel_role_table.setItem(row_idx, 0, QtWidgets.QTableWidgetItem(f"{ch_name} ({cid})"))
            self.channel_role_table.setItem(row_idx, 1, QtWidgets.QTableWidgetItem(ch_unit))
            combo = QtWidgets.QComboBox()
            detected = NWBExporter.classify_channel_role(ch_obj, chan_id=str(cid))
            sel_index = 0
            for idx_opt, (label, role_code) in enumerate(_CHANNEL_ROLE_CHOICES):
                combo.addItem(label, userData=role_code)
                if role_code == detected:
                    sel_index = idx_opt
            combo.setCurrentIndex(sel_index)
            self.channel_role_table.setCellWidget(row_idx, 2, combo)
            self._channel_role_combos[str(cid)] = combo

    def _localize_dt(self, start_dt: datetime) -> datetime:
        """Ensure *start_dt* carries a valid timezone."""
        if start_dt.tzinfo is not None:
            return start_dt
        if tzlocal:
            try:
                return start_dt.replace(tzinfo=tzlocal.get_localzone())
            except Exception:
                return start_dt.replace(tzinfo=timezone.utc)
        return start_dt.replace(tzinfo=timezone.utc)

    def _prefill_session_and_device(self, rec: Any, meta: Dict[str, Any]) -> None:
        """Pre-fill Session and Device tabs from *rec* and ``rec.metadata``."""
        desc = getattr(rec, "imported_protocol_label", "") or ""
        if not desc:
            desc = f"Recording from {rec.source_file.name}" if rec.source_file is not None else "In-memory Recording"
        self.session_description.setText(str(desc))
        if rec.source_file is not None:
            self.session_id.setText(str(meta.get("session_id") or rec.source_file.stem))
        elif meta.get("session_id"):
            self.session_id.setText(str(meta["session_id"]))
        start_dt = getattr(rec, "session_start_time_dt", None)
        if isinstance(start_dt, datetime):
            self.session_start_time.setDateTime(self._localize_dt(start_dt))
        if meta.get("notes"):
            self.notes.setText(str(meta["notes"]))
        self.device_name.setText(str(meta.get("device_name") or "Amplifier"))
        self.device_description.setText(str(meta.get("device_description") or "Electrophysiology Recording System"))
        self.device_manufacturer.setText(str(meta.get("device_manufacturer") or ""))
        exp_val = meta.get("experimenter", "")
        if isinstance(exp_val, (list, tuple)):
            exp_val = "; ".join(str(x) for x in exp_val if x)
        self.experimenter.setText(str(exp_val or ""))
        self.lab.setText(str(meta.get("lab") or ""))
        self.institution.setText(str(meta.get("institution") or ""))
        self.protocol.setText(str(meta.get("protocol") or getattr(rec, "imported_protocol_label", "") or ""))
        self.pharmacology.setText(str(meta.get("pharmacology") or ""))
        self.slices.setText(str(meta.get("slices") or ""))
        temp_val = (
            getattr(rec, "recording_temperature", None)
            if getattr(rec, "recording_temperature", None) is not None
            else meta.get("recording_temperature")
        )
        if temp_val is not None:
            self.recording_temperature.setText(str(temp_val))
        if meta.get("liquid_junction_potential_mv") is not None:
            self.liquid_junction_potential.setText(str(meta["liquid_junction_potential_mv"]))

    def _prefill_subject_and_optical(self, rec: Any, meta: Dict[str, Any]) -> None:
        """Pre-fill Subject and Optical defaults from *rec* and ``rec.metadata``."""
        subj_val = getattr(rec, "subject_id", None) or meta.get("subject_id", "")
        self.subject_id.setText(str(subj_val or ""))
        spec = NWBExporter.normalize_species(meta.get("species"))
        if spec:
            self.species.setCurrentText(spec)
        self.subject_age.setText(str(meta.get("age") or ""))
        if meta.get("age_reference") in ("birth", "gestational"):
            self.age_reference.setCurrentText(str(meta["age_reference"]))
        if meta.get("date_of_birth"):
            self.date_of_birth.setText(str(meta["date_of_birth"]))
        sex_val = meta.get("sex", "")
        if sex_val in ("M", "F", "O", "U"):
            self.subject_sex.setCurrentText(sex_val)
        self.strain.setText(str(meta.get("strain") or ""))
        self.genotype.setText(str(meta.get("genotype") or ""))
        self.weight.setText(str(meta.get("weight") or ""))
        self.subject_description.setText(str(meta.get("subject_description") or ""))
        if meta.get("indicator"):
            self.optical_indicator.setText(str(meta["indicator"]))
        if meta.get("excitation_lambda") is not None:
            self.excitation_lambda.setText(str(meta["excitation_lambda"]))
        if meta.get("emission_lambda") is not None:
            self.emission_lambda.setText(str(meta["emission_lambda"]))

    def _prefill_data(self) -> None:
        """Fill dialog fields from defaults and ``self.recording`` if provided."""
        self.identifier.setText(str(uuid.uuid4()))
        self.device_name.setText("Amplifier")
        self.device_description.setText("Electrophysiology Recording System")
        if not self.recording:
            return
        meta = self.recording.metadata if isinstance(getattr(self.recording, "metadata", None), dict) else {}
        self._prefill_session_and_device(self.recording, meta)
        self._prefill_subject_and_optical(self.recording, meta)
        self._populate_channel_role_table()

    def _on_accept(self) -> None:
        """Validate required fields before closing the dialog."""
        self._validated_metadata = None
        metadata = self._collect_and_validate_metadata()
        if metadata is None:
            return
        self._validated_metadata = metadata
        self.accept()

    def get_metadata(self) -> Optional[Dict[str, Any]]:
        """Return validated metadata stored on accept, or validate current fields."""
        if self._validated_metadata is not None:
            return dict(self._validated_metadata)
        return self._collect_and_validate_metadata()

    @staticmethod
    def _parse_optional_float(widget: QtWidgets.QLineEdit, label: str) -> Tuple[Optional[float], Optional[str]]:
        """Parse an optional float QLineEdit; return ``(value, error_message)``."""
        raw = widget.text().strip()
        if not raw:
            return None, None
        try:
            return float(raw), None
        except ValueError:
            return None, f"{label} must be a valid number (got '{raw}')."

    def _warn_tab(self, tab: QtWidgets.QWidget, msg: str) -> None:
        """Focus *tab* and display a modal validation warning."""
        self.tab_widget.setCurrentWidget(tab)
        QtWidgets.QMessageBox.warning(self, "Validation Error", msg)

    def _build_raw_metadata_dict(
        self,
        desc: str,
        ident: str,
        subj_id: str,
        dev_desc: str,
        temp_val: Optional[float],
        ljp_val: Optional[float],
        ex_nm: Optional[float],
        em_nm: Optional[float],
    ) -> Dict[str, Any]:
        """Assemble the validated metadata dictionary including channel role overrides and provenance."""
        start_time_dt = self.session_start_time.dateTime().toPython()
        if start_time_dt.tzinfo is None:
            start_time_dt = start_time_dt.replace(tzinfo=timezone.utc)
        norm_sp = NWBExporter.normalize_species(self.species.currentText().strip())
        channel_roles = {
            cid: str(combo.currentData()) for cid, combo in self._channel_role_combos.items() if combo.currentData()
        }
        metadata: Dict[str, Any] = {
            "session_description": desc,
            "identifier": ident,
            "session_start_time": start_time_dt,
            "session_id": self.session_id.text().strip() or None,
            "experimenter": self.experimenter.text().strip() or None,
            "lab": self.lab.text().strip() or None,
            "institution": self.institution.text().strip() or None,
            "protocol": self.protocol.text().strip() or None,
            "pharmacology": self.pharmacology.text().strip() or None,
            "slices": self.slices.text().strip() or None,
            "recording_temperature": temp_val,
            "liquid_junction_potential_mv": ljp_val,
            "notes": self.notes.toPlainText().strip() or None,
            "subject_id": subj_id,
            "species": norm_sp,
            "sex": self.subject_sex.currentText(),
            "age": self.subject_age.text().strip() or None,
            "age_reference": self.age_reference.currentText() if self.subject_age.text().strip() else None,
            "date_of_birth": self.date_of_birth.text().strip() or None,
            "strain": self.strain.text().strip() or None,
            "subject_description": self.subject_description.text().strip() or None,
            "genotype": self.genotype.text().strip() or None,
            "weight": self.weight.text().strip() or None,
            "device_name": self.device_name.text().strip() or "Amplifier",
            "device_description": dev_desc,
            "device_manufacturer": self.device_manufacturer.text().strip() or None,
            "electrode_description_default": self.elec_description.text().strip() or "Intracellular Electrode",
            "electrode_location_default": self.elec_location.text().strip() or "Unknown",
            "electrode_filtering_default": self.elec_filtering.text().strip() or "Unknown",
            "indicator": self.optical_indicator.text().strip() or None,
            "excitation_lambda": ex_nm,
            "emission_lambda": em_nm,
            "strict_dandi": bool(self.strict_dandi_checkbox.isChecked()),
        }
        if channel_roles:
            metadata["channel_roles"] = channel_roles
        try:
            if _SessionManager is not None:
                _prep = getattr(_SessionManager(), "preprocessing_settings", None)
                if _prep:
                    metadata["filter_params"] = _prep
        except Exception as _exc_sm:
            log.debug("Could not read SessionManager preprocessing for provenance: %s", _exc_sm)
        return metadata

    def _validate_required_fields(self) -> Optional[Tuple[str, str, str, str]]:
        """Verify mandatory Session, Subject, and Device text inputs; return 4-tuple or None."""
        checks = (
            (self.session_description.text().strip(), self.session_tab, "Session Description is required."),
            (self.identifier.text().strip(), self.session_tab, "Session Identifier is required."),
            (self.subject_id.text().strip(), self.subject_tab, "Subject ID is required for NWB 2.x / DANDI export."),
            (self.device_description.text().strip(), self.device_tab, "Device Description is required for NWB 2.x."),
        )
        values: List[str] = []
        for text_val, tab, err_msg in checks:
            if not text_val:
                self._warn_tab(tab, err_msg)
                return None
            values.append(text_val)
        return values[0], values[1], values[2], values[3]

    def _validate_numeric_and_date_fields(self) -> Tuple[bool, List[Optional[float]]]:
        """Parse optional numeric and ISO date inputs; return ``(ok, parsed_floats)``."""
        parsed_floats: List[Optional[float]] = []
        for widget, label, tab in (
            (self.recording_temperature, "Recording Temperature", self.session_tab),
            (self.liquid_junction_potential, "Liquid Junction Potential", self.session_tab),
            (self.excitation_lambda, "Excitation Wavelength", self.electrode_tab),
            (self.emission_lambda, "Emission Wavelength", self.electrode_tab),
        ):
            val, err = self._parse_optional_float(widget, label)
            if err:
                self._warn_tab(tab, err)
                return False, []
            parsed_floats.append(val)
        dob_raw = self.date_of_birth.text().strip()
        if dob_raw:
            try:
                NWBExporter.parse_date_of_birth(dob_raw)
            except ValueError:
                self._warn_tab(self.subject_tab, f"Date of Birth '{dob_raw}' must use ISO format (YYYY-MM-DD).")
                return False, []
        return True, parsed_floats

    def _collect_and_validate_metadata(self) -> Optional[Dict[str, Any]]:
        """Validate required NWB 2.x and optional Strict DANDI fields and return metadata dict."""
        req = self._validate_required_fields()
        if req is None:
            return None
        ok_num, parsed_floats = self._validate_numeric_and_date_fields()
        if not ok_num:
            return None

        metadata = self._build_raw_metadata_dict(
            req[0], req[1], req[2], req[3], parsed_floats[0], parsed_floats[1], parsed_floats[2], parsed_floats[3]
        )
        if metadata["strict_dandi"]:
            issues = NWBExporter.validate_dandi_metadata(metadata, strict_dandi=False)
            if issues:
                first = issues[0]
                is_sess = first.startswith("session_id") or first.startswith("experimenter")
                self._warn_tab(
                    self.session_tab if is_sess else self.subject_tab,
                    "Strict DANDI compliance error:\n- " + "\n- ".join(issues),
                )
                return None
        return metadata


if __name__ == "__main__":
    # Test harness
    app = QtWidgets.QApplication([])

    # Mock recording
    class MockRec:
        def __init__(self):
            self.imported_protocol_label = "Test Protocol"
            self.source_file = type("Path", (object,), {"name": "test_file.abf", "stem": "test_file"})()
            self.metadata = {}

    dlg = NwbMetadataDialog(recording=MockRec())
    if dlg.exec():
        print("Metadata:", dlg.get_metadata())
    else:
        print("Cancelled")
