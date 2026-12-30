# src/synaptipy/application/gui/dialogs/plot_export_dialog.py
# -*- coding: utf-8 -*-
"""
Dialog for exporting plots with custom settings (Format, DPI, and journal presets).
"""

from PySide6 import QtWidgets


class PlotExportDialog(QtWidgets.QDialog):
    """Dialog to select figure export format (`PNG`, `TIFF`, `JPG`, `SVG`, `PDF`) and DPI."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Export Plot")
        self.resize(340, 175)
        self._setup_ui()

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(10)

        preset_layout = QtWidgets.QHBoxLayout()
        preset_layout.addWidget(QtWidgets.QLabel("Preset:"))
        self.preset_combo = QtWidgets.QComboBox()
        self.preset_combo.addItems(
            [
                "Custom",
                "Journal Quality (300 DPI, PDF)",
                "Journal Raster (600 DPI, TIFF)",
                "Vector Illustration (SVG)",
                "Presentation (150 DPI, PNG)",
                "Web (72 DPI, PNG)",
            ]
        )
        self.preset_combo.currentTextChanged.connect(self._on_preset_changed)
        preset_layout.addWidget(self.preset_combo, 1)
        layout.addLayout(preset_layout)

        sep = QtWidgets.QFrame()
        sep.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        layout.addWidget(sep)

        fmt_layout = QtWidgets.QHBoxLayout()
        fmt_layout.addWidget(QtWidgets.QLabel("Format:"))
        self.format_combo = QtWidgets.QComboBox()
        self.format_combo.addItems(["PNG", "TIFF", "JPG", "SVG", "PDF"])
        fmt_layout.addWidget(self.format_combo, 1)
        layout.addLayout(fmt_layout)

        dpi_layout = QtWidgets.QHBoxLayout()
        dpi_layout.addWidget(QtWidgets.QLabel("DPI:"))
        self.dpi_spin = QtWidgets.QSpinBox()
        self.dpi_spin.setRange(72, 1200)
        self.dpi_spin.setValue(300)
        self.dpi_spin.setSuffix(" dpi")
        dpi_layout.addWidget(self.dpi_spin, 1)
        layout.addLayout(dpi_layout)

        self.info_label = QtWidgets.QLabel("Lossless raster format selected.")
        self.info_label.setWordWrap(True)
        from synaptipy.shared.theme_manager import style_as_subdued

        style_as_subdued(self.info_label)
        layout.addWidget(self.info_label)

        btn_box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        btn_box.accepted.connect(self.accept)
        btn_box.rejected.connect(self.reject)
        layout.addWidget(btn_box)

        self.format_combo.currentTextChanged.connect(self._on_format_changed)
        self._on_format_changed(self.format_combo.currentText())

    def _on_preset_changed(self, text: str) -> None:
        """Apply publication, vector, presentation, or web preset settings."""
        presets = {
            "Journal Quality (300 DPI, PDF)": ("PDF", 300),
            "Journal Raster (600 DPI, TIFF)": ("TIFF", 600),
            "Vector Illustration (SVG)": ("SVG", 300),
            "Presentation (150 DPI, PNG)": ("PNG", 150),
            "Web (72 DPI, PNG)": ("PNG", 72),
        }
        chosen = presets.get(text)
        if chosen is not None:
            self.format_combo.setCurrentText(chosen[0])
            self.dpi_spin.setValue(chosen[1])
            self.format_combo.setEnabled(False)
            self.dpi_spin.setEnabled(False)
        else:
            self.format_combo.setEnabled(True)
            self.dpi_spin.setEnabled(chosen is None and self.format_combo.currentText() != "SVG")

    def _on_format_changed(self, text: str) -> None:
        """Update guidance text and DPI applicability when *text* changes."""
        is_custom = self.preset_combo.currentText() == "Custom"
        if text == "SVG":
            self.info_label.setText(
                "Pure-vector SVG selected (editable text, <= 10,000 peak-preserving vertices/trace)."
            )
            if is_custom:
                self.dpi_spin.setEnabled(False)
        elif text == "PDF":
            self.info_label.setText("Hybrid vector PDF selected (editable TrueType text + high-DPI dense traces).")
            if is_custom:
                self.dpi_spin.setEnabled(True)
        elif text == "TIFF":
            self.info_label.setText("Lossless archival TIFF selected (journal-grade raster).")
            if is_custom:
                self.dpi_spin.setEnabled(True)
        elif text == "JPG":
            self.info_label.setText("High-quality (95) JPEG raster selected.")
            if is_custom:
                self.dpi_spin.setEnabled(True)
        else:
            self.info_label.setText("Lossless PNG raster selected.")
            if is_custom:
                self.dpi_spin.setEnabled(True)

    def get_settings(self):
        return {"format": self.format_combo.currentText().lower(), "dpi": self.dpi_spin.value()}
