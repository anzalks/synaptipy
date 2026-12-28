#!/usr/bin/env python3
"""
Plot Save Dialog for Synaptipy

This module provides a dialog for saving plots as PNG or PDF files.
Users can select the file path, name, and format.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import logging
import os
from pathlib import Path
from typing import Tuple

from PySide6 import QtWidgets

from synaptipy.shared.constants import APP_NAME

log = logging.getLogger(__name__)


class PlotSaveDialog(QtWidgets.QDialog):
    """Dialog for saving plots as PNG or PDF files."""

    def __init__(self, parent=None, default_filename: str = "plot"):
        super().__init__(parent)
        self.setWindowTitle("Save Plot")
        self.setModal(True)
        self.setMinimumWidth(500)

        self.default_filename = default_filename
        self.selected_path = ""
        self.selected_format = "png"

        # Load last save location from settings
        self.last_save_location = self._load_last_save_location()
        self._setup_ui()
        self._connect_signals()

    def _load_last_save_location(self) -> str:
        """Load the last save location from QSettings."""
        try:
            from PySide6.QtCore import QSettings

            settings = QSettings(APP_NAME, "PlotSaveDialog")
            last_location = settings.value("last_save_location", "")

            log.debug(f"QSettings - Organization: {settings.organizationName()}, App: {settings.applicationName()}")
            log.debug(f"QSettings - Raw last_save_location value: {last_location}")

            # Use the last location if it's not empty, regardless of whether it exists
            # This allows remembering directories that might have been deleted or are on different systems
            if last_location and last_location.strip():
                log.debug(f"Loaded last save location: {last_location}")
                return last_location
            else:
                log.debug("No last save location found, using default")
                return os.path.expanduser("~/Desktop")

        except Exception as e:
            log.warning(f"Failed to load last save location: {e}")
            return os.path.expanduser("~/Desktop")

    def _save_last_save_location(self, path: str):
        """Save the last save location to QSettings."""
        try:
            from PySide6.QtCore import QSettings

            settings = QSettings(APP_NAME, "PlotSaveDialog")
            log.debug(f"QSettings - Organization: {settings.organizationName()}, App: {settings.applicationName()}")
            log.debug(f"QSettings - Setting last_save_location to: {path}")
            settings.setValue("last_save_location", path)
            settings.sync()  # Force immediate write
            log.debug(f"Saved last save location: {path}")
        except Exception as e:
            log.warning(f"Failed to save last save location: {e}")

    def _setup_ui(self):
        """Setup the user interface."""
        layout = QtWidgets.QVBoxLayout(self)

        # File path selection
        path_group = QtWidgets.QGroupBox("File Path")
        path_layout = QtWidgets.QHBoxLayout(path_group)

        self.path_edit = QtWidgets.QLineEdit()
        self.path_edit.setPlaceholderText("Select file path...")
        self.path_edit.setText(self.last_save_location)

        self.browse_button = QtWidgets.QPushButton("Browse...")
        self.browse_button.setToolTip("Browse for save location")

        path_layout.addWidget(self.path_edit)
        path_layout.addWidget(self.browse_button)

        layout.addWidget(path_group)

        # File name and format
        file_group = QtWidgets.QGroupBox("File Details")
        file_layout = QtWidgets.QGridLayout(file_group)

        # File name
        file_layout.addWidget(QtWidgets.QLabel("File Name:"), 0, 0)
        self.filename_edit = QtWidgets.QLineEdit()
        self.filename_edit.setText(self.default_filename)
        file_layout.addWidget(self.filename_edit, 0, 1)

        # File format
        file_layout.addWidget(QtWidgets.QLabel("Format:"), 1, 0)
        self.format_combo = QtWidgets.QComboBox()
        self.format_combo.addItems(["PNG", "PDF"])
        self.format_combo.setCurrentText("PNG")
        file_layout.addWidget(self.format_combo, 1, 1)

        # File extension (read-only)
        file_layout.addWidget(QtWidgets.QLabel("Extension:"), 2, 0)
        self.extension_label = QtWidgets.QLabel(".png")
        from synaptipy.shared.theme_manager import style_as_subdued

        style_as_subdued(self.extension_label)
        file_layout.addWidget(self.extension_label, 2, 1)

        layout.addWidget(file_group)

        # Preview of full path
        preview_group = QtWidgets.QGroupBox("Full Path Preview")
        preview_layout = QtWidgets.QVBoxLayout(preview_group)

        self.preview_label = QtWidgets.QLabel()
        from synaptipy.shared.theme_manager import is_dark_mode

        if is_dark_mode():
            self.preview_label.setStyleSheet(
                "font-family: monospace; padding: 5px; border: 1px solid #555; background-color: #2a2a2a;"
            )
        else:
            self.preview_label.setStyleSheet(
                "font-family: monospace; padding: 5px; border: 1px solid #ccc; background-color: #f9f9f9;"
            )
        self.preview_label.setWordWrap(True)
        self._update_preview()

        preview_layout.addWidget(self.preview_label)
        layout.addWidget(preview_group)

        # Buttons
        button_layout = QtWidgets.QHBoxLayout()
        button_layout.addStretch()

        self.cancel_button = QtWidgets.QPushButton("Cancel")
        self.save_button = QtWidgets.QPushButton("Save Plot")
        self.save_button.setDefault(True)

        button_layout.addWidget(self.cancel_button)
        button_layout.addWidget(self.save_button)

        layout.addLayout(button_layout)

    def _connect_signals(self):
        """Connect UI signals."""
        self.browse_button.clicked.connect(self._browse_path)
        self.path_edit.textChanged.connect(self._update_preview)
        self.filename_edit.textChanged.connect(self._update_preview)
        self.format_combo.currentTextChanged.connect(self._update_preview)

        self.cancel_button.clicked.connect(self.reject)
        self.save_button.clicked.connect(self._save_plot)

    def _browse_path(self):
        """Browse for save directory."""
        current_path = self.path_edit.text()
        if not current_path or not os.path.exists(current_path):
            current_path = self.last_save_location

        directory = QtWidgets.QFileDialog.getExistingDirectory(self, "Select Save Directory", current_path)

        if directory:
            self.path_edit.setText(directory)
            # Update the last save location when browsing
            self.last_save_location = directory

    def _update_preview(self):
        """Update the full path preview."""
        path = self.path_edit.text()
        filename = self.filename_edit.text()
        fmt = self.format_combo.currentText()
        format_text = fmt.lower()
        if hasattr(self, "extension_label") and self.extension_label is not None:
            self.extension_label.setText(".pdf" if fmt.upper() == "PDF" else ".png")

        if path and filename:
            full_path = str(Path(path) / f"{filename}.{format_text}")
            self.preview_label.setText(full_path)
        else:
            self.preview_label.setText("")

    def _save_plot(self):
        """Save the plot and close dialog."""
        path = self.path_edit.text()
        filename = self.filename_edit.text()
        format_text = self.format_combo.currentText().lower()

        if not path or not filename:
            QtWidgets.QMessageBox.warning(self, "Invalid Input", "Please provide both a path and filename.")
            return

        if not os.path.exists(path):
            QtWidgets.QMessageBox.warning(self, "Invalid Path", f"The selected path does not exist:\n{path}")
            return

        # Store the selected values
        self.selected_path = path
        self.selected_format = format_text

        # Save the selected path as the last save location
        self._save_last_save_location(path)

        # Close dialog with accept
        self.accept()

    def get_save_info(self) -> Tuple[str, str]:
        """Get the selected save path and format.

        Returns:
            Tuple[str, str]: (full_file_path, format)
        """
        path = self.path_edit.text()
        filename = self.filename_edit.text()
        format_text = self.format_combo.currentText().lower()

        full_path = str(Path(path) / f"{filename}.{format_text}")
        return full_path, format_text


def save_plot_as_image(plot_widget, file_path: str, format_type: str = "png") -> bool:  # noqa: C901
    """Save a plot widget as an image file.

    Args:
        plot_widget: The PyQtGraph plot widget or graphics layout widget to save
        file_path: Full path where to save the file
        format_type: File format ("png" or "pdf")

    Returns:
        bool: True if save was successful, False otherwise
    """
    try:
        if format_type.lower() == "png":
            # Save as PNG - works for both single plots and graphics layout widgets
            plot_widget.grab().save(file_path, "PNG")
            log.debug(f"Plot saved as PNG: {file_path}")
            return True

        elif format_type.lower() == "pdf":
            try:
                from synaptipy.shared.plot_exporter import PlotExporter

                PlotExporter(recording=None, plot_canvas_widget=plot_widget).export(file_path, "pdf", 300)
                if Path(file_path).is_file() and Path(file_path).stat().st_size > 0:
                    log.debug(f"Plot saved as vector PDF: {file_path}")
                    return True
            except Exception as vec_err:
                log.debug(f"Vector PDF export fell back to QPrinter: {vec_err}")

            # Fallback: save as PDF using high-quality pixmap conversion
            try:
                from PySide6.QtCore import QSizeF
                from PySide6.QtGui import QPainter
                from PySide6.QtPrintSupport import QPrinter

                # Capture the plot as a high-quality pixmap
                # Use a larger size for better quality
                original_size = plot_widget.size()
                _capture_size = QSizeF(original_size.width() * 2, original_size.height() * 2)  # noqa: F841

                # Create a high-resolution pixmap
                pixmap = plot_widget.grab()
                if pixmap.isNull():
                    log.error(f"Failed to capture plot as pixmap for PDF: {file_path}")
                    return False

                # Create PDF printer with high resolution
                printer = QPrinter(QPrinter.PrinterMode.HighResolution)
                printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
                printer.setOutputFileName(file_path)
                # Use standard A4 page size for simplicity
                from PySide6.QtGui import QPageSize

                printer.setPageSize(QPageSize.A4)

                painter = QPainter()
                if painter.begin(printer):
                    try:
                        # Calculate scaling to fit the pixmap on the page
                        page_rect = printer.pageRect(QPrinter.Unit.DevicePixel)
                        pixmap_rect = pixmap.rect()

                        # Scale to fit while maintaining aspect ratio
                        scale_x = page_rect.width() / pixmap_rect.width()
                        scale_y = page_rect.height() / pixmap_rect.height()
                        scale = min(scale_x, scale_y)

                        # Center the plot on the page
                        scaled_width = pixmap_rect.width() * scale
                        scaled_height = pixmap_rect.height() * scale
                        x_offset = (page_rect.width() - scaled_width) / 2
                        y_offset = (page_rect.height() - scaled_height) / 2

                        # Draw the pixmap
                        painter.drawPixmap(int(x_offset), int(y_offset), int(scaled_width), int(scaled_height), pixmap)

                        painter.end()
                        log.debug(f"Plot saved as high-quality PDF: {file_path}")
                        return True

                    except Exception as render_error:
                        painter.end()
                        log.error(f"Failed to render pixmap to PDF: {render_error}")
                        return False
                else:
                    log.error(f"Failed to begin painting for PDF: {file_path}")
                    return False

            except Exception as e:
                log.error(f"Failed to create high-quality PDF: {e}")
                return False
        else:
            log.error(f"Unsupported format: {format_type}")
            return False

    except Exception as e:
        log.error(f"Failed to save plot as {format_type}: {e}")
        return False


def save_plot_with_dialog(plot_widget, parent=None, default_filename: str = "plot") -> bool:
    """Show save plot dialog and save the plot if user confirms.

    Args:
        plot_widget: The PyQtGraph plot widget, graphics layout widget, or other plot widget to save
        parent: Parent widget for the dialog
        default_filename: Default filename (without extension)

    Returns:
        bool: True if plot was saved successfully, False otherwise
    """
    try:
        dialog = PlotSaveDialog(parent, default_filename)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            file_path, format_type = dialog.get_save_info()
            return save_plot_as_image(plot_widget, file_path, format_type)
        return False

    except Exception as e:
        log.error(f"Failed to show save plot dialog: {e}")
        return False
