"""
Custom Exception classes for synaptipy.

This module defines a hierarchy of exception classes specific to synaptipy.
All custom exceptions inherit from the base SynaptipyError class, which
itself inherits from Python's Exception class.

These custom exceptions provide more specific error handling for various
application components and help route errors to appropriate handlers.
"""


class SynaptipyError(Exception):
    """Base class for Synaptipy specific errors."""

    pass


class FileReadError(SynaptipyError, IOError):
    """Error occurred during file reading or parsing by an adapter."""

    pass


class SynaptipyFileNotFoundError(SynaptipyError, FileNotFoundError):
    """Error raised when a specified file does not exist."""

    pass


class UnsupportedFormatError(SynaptipyError, ValueError):
    """File format is not supported by any available reader."""

    pass


class ProcessingError(SynaptipyError):
    """Error occurred during signal processing."""

    pass


class PlottingError(SynaptipyError):
    """Error occurred during plot generation or update."""

    pass


class ExportError(SynaptipyError, IOError):
    """Error occurred during file saving/exporting."""

    pass


class ConfigurationError(SynaptipyError):
    """Error occurred during application configuration."""

    pass


class AnalysisError(SynaptipyError):
    """Error occurred during data analysis operations."""

    pass


class UnitError(SynaptipyError, ValueError):
    """Error raised when signal units or sampling rate are invalid (e.g. <100Hz)."""

    pass


class AnalysisNotConfigured(SynaptipyError):
    """An analysis cannot run yet because the user or caller has not finished setting it up.

    This indicates an unconfigured setup state (for example, missing protocol parameters
    or stimulus channel selection) rather than an application crash.
    """

    pass


def get_pyside6_version() -> str:
    """Return installed PySide6 version string, or 'unknown' if unavailable."""
    try:
        import PySide6

        return str(PySide6.__version__)
    except Exception:
        return "unknown"


def has_running_qapplication() -> bool:
    """Return True when a QApplication singleton is currently instantiated."""
    try:
        from PySide6.QtWidgets import QApplication

        return QApplication.instance() is not None
    except Exception:
        return False


def show_emergency_crash_dialog(markdown_report: str, github_issues_url: str) -> None:
    """Display *markdown_report* in a minimal emergency PySide6 QDialog."""
    import sys

    try:
        from PySide6 import QtGui, QtWidgets

        app = QtWidgets.QApplication.instance()
        if app is None:
            app = QtWidgets.QApplication(sys.argv)

        dialog = QtWidgets.QDialog()
        dialog.setWindowTitle("Synaptipy - Unexpected Error")
        dialog.setMinimumSize(720, 460)

        layout = QtWidgets.QVBoxLayout(dialog)

        header = QtWidgets.QLabel(
            "<b>An unexpected error occurred.</b><br>"
            "The crash report below is formatted for GitHub Issues. "
            "Click <i>Copy to Clipboard</i> and paste it into a "
            f'<a href="{github_issues_url}">GitHub Issue</a> so we can fix this.'
        )
        header.setWordWrap(True)
        header.setOpenExternalLinks(True)
        layout.addWidget(header)

        text_area = QtWidgets.QPlainTextEdit()
        text_area.setReadOnly(True)
        text_area.setPlainText(markdown_report)
        font = QtGui.QFont("Courier New", 9)
        font.setStyleHint(QtGui.QFont.StyleHint.Monospace)
        text_area.setFont(font)
        layout.addWidget(text_area)

        btn_box = QtWidgets.QDialogButtonBox()
        copy_btn = btn_box.addButton(
            "Copy to Clipboard",
            QtWidgets.QDialogButtonBox.ButtonRole.ActionRole,
        )
        exit_btn = btn_box.addButton(
            "Exit",
            QtWidgets.QDialogButtonBox.ButtonRole.RejectRole,
        )
        copy_btn.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(markdown_report))
        exit_btn.clicked.connect(dialog.reject)
        layout.addWidget(btn_box)

        dialog.exec()
    except Exception as dlg_err:
        sys.stderr.write(f"[Synaptipy] Emergency dialog failed: {dlg_err}\n")
        sys.stderr.write(f"{markdown_report}\n")
