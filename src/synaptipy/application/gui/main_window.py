# src/synaptipy/application/gui/main_window.py
# -*- coding: utf-8 -*-
"""
Main Window for the Synaptipy GUI application using a tabbed interface.
Manages overall window structure, menu, status bar, tabs, and core adapters.
"""

import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from PySide6 import QtCore, QtGui, QtWidgets

from synaptipy.application.controllers.file_io_controller import FileIOController
from synaptipy.application.session_manager import SessionManager

# --- Synaptipy Imports ---
from synaptipy.core.data_model import Recording
from synaptipy.infrastructure.exporters import NWBExporter
from synaptipy.infrastructure.file_readers import NeoAdapter

# Import the new DataLoader for background file loading
from ..data_loader import DataLoader
from .about_dialog import AboutDialog
from .analyser_tab import AnalyserTab

# --- Tab Imports ---
# Use RELATIVE imports for tabs and dialogs within the gui package
from .explorer import ExplorerTab
from .exporter_tab import ExporterTab
from .help_window import show_help_window
from .nwb_dialog import NwbMetadataDialog
from .plot_customization_dialog import PlotCustomizationDialog
from .welcome_screen import DemoDownloadBanner

try:
    import tzlocal  # Optional, for local timezone handling
except ImportError:
    tzlocal = None

# Import styling module for basic styling
from synaptipy.shared.constants import APP_NAME, SETTINGS_SECTION

# Use a specific logger for this module
log = logging.getLogger(__name__)


class MainWindow(QtWidgets.QMainWindow):
    """Main application window managing different functional tabs."""

    # Emitted when the window finished initializing all UI and state
    initialized = QtCore.Signal()

    # Signal for requesting file loading with lazy load flag
    load_request = QtCore.Signal(Path, bool)

    def __init__(self):
        super().__init__()
        log.debug("Initializing MainWindow...")
        self._is_closing = False
        self.session_manager = SessionManager()
        self.setWindowTitle("Synaptipy - Electrophysiology Visualizer")

        # Set Window Icon - prefer the native format for each platform
        if hasattr(sys, "_MEIPASS"):
            icons_dir = Path(sys._MEIPASS) / "synaptipy" / "resources" / "icons"
        else:
            icons_dir = Path(__file__).parent.parent.parent / "resources" / "icons"
        if sys.platform == "darwin":
            icon_path = icons_dir / "logo.icns"
        elif sys.platform == "win32":
            icon_path = icons_dir / "logo.ico"
        else:
            icon_path = icons_dir / "logo.png"
        if not icon_path.exists():
            icon_path = icons_dir / "logo.png"
        if icon_path.exists():
            app_icon = QtGui.QIcon(str(icon_path))
            self.setWindowIcon(app_icon)
            if not (sys.platform == "darwin" and getattr(sys, "frozen", False)):
                QtWidgets.QApplication.setWindowIcon(app_icon)

        # --- Calculate initial size based on screen (70%) ---
        screen = QtWidgets.QApplication.primaryScreen()
        if screen:
            available_geometry = screen.availableGeometry()
            # Reduce to 70% of available screen size
            initial_width = int(available_geometry.width() * 0.7)
            initial_height = int(available_geometry.height() * 0.7)

            # Set maximum dimensions to prevent too large windows on big monitors
            max_width = min(1600, available_geometry.width() - 100)
            max_height = min(850, available_geometry.height() - 100)

            # Apply constraints
            initial_width = min(initial_width, max_width)
            initial_height = min(initial_height, max_height)

            self.resize(initial_width, initial_height)
            # Center the window on screen
            self.move(
                available_geometry.left() + (available_geometry.width() - initial_width) // 2,
                available_geometry.top() + (available_geometry.height() - initial_height) // 2,
            )
            log.debug(f"Set initial size based on screen (70%): {initial_width}x{initial_height}")
        else:
            log.warning("Could not get screen geometry, using default size.")
            # Fallback default geometry (smaller size)
            self.resize(1000, 700)

        # --- Instantiate Adapters/Exporters ---
        try:
            self.neo_adapter = NeoAdapter()
            self.nwb_exporter = NWBExporter()
            log.debug("NeoAdapter and NWBExporter instantiated successfully.")
        except Exception as e:
            log.critical(f"Failed to instantiate NeoAdapter or NWBExporter: {e}", exc_info=True)
            try:
                QtWidgets.QMessageBox.critical(
                    None,
                    "Initialization Error",
                    f"Failed to initialize core components:\n{e}\nPlease check installation and dependencies.",
                )
            except Exception as mb_error:
                log.error(f"Failed to show message box: {mb_error}")
            QtCore.QTimer.singleShot(100, lambda: sys.exit(1))
            return

        # --- Setup Background Data Loading ---
        self._setup_data_loader()

        # --- Settings ---
        self.settings = QtCore.QSettings(APP_NAME, SETTINGS_SECTION)

        # --- Controllers ---
        self.file_io_controller = FileIOController(self, self.settings, self.neo_adapter)

        # --- Initialize State Variables (Specific to MainWindow) ---
        self.saved_analysis_results: List[Dict[str, Any]] = []
        # Each asynchronous load keeps its own context.  A single mutable
        # "pending" context can attach file B's navigation state to file A
        # when users open files in quick succession.
        self._load_request_serial = 0
        self._latest_load_request = 0
        self._pending_load_requests: Dict[Path, List[Dict[str, Any]]] = {}

        # --- Setup Core UI Components ---
        self._setup_menu_and_status_bar()
        self._setup_tabs()
        self.session_manager.current_recording_changed.connect(self._on_current_recording_changed)

        # --- Restore Window State ---
        self._restore_window_state()  # Call after UI is created

        # --- Initial UI State ---
        self.status_bar.showMessage("Ready. Open a file using File > Open...", 5000)
        self._update_menu_state()
        self._refresh_demo_action_state()
        log.info("MainWindow initialization complete.")
        # Notify listeners that initialization is complete
        try:
            self.initialized.emit()
        except Exception as e:
            log.debug(f"Could not emit initialized signal: {e}")

        # After all tabs are ready, offer to restore the previous session.
        # Use a child single-shot QTimer so closeEvent() can cancel it cleanly
        # before C++ teardown if the window closes within 200 ms.
        self._session_restore_timer = QtCore.QTimer(self)
        self._session_restore_timer.setSingleShot(True)
        self._session_restore_timer.timeout.connect(self._offer_session_restore)
        self._session_restore_timer.start(200)

    @QtCore.Slot(object)
    def _on_current_recording_changed(self, _rec: Any) -> None:
        """Refresh menu enabled states when the active recording changes."""
        if not getattr(self, "_is_closing", False):
            self._update_menu_state()

        # Setup auto-save timer (MEDIUM-12)
        self._setup_autosave_timer()

    def _setup_menu_and_status_bar(self):  # noqa: C901
        """Creates the main menu bar and status bar using each OS's native convention."""
        import os

        log.debug("Setting up menu bar and status bar...")
        # --- Status Bar ---
        self.status_bar = QtWidgets.QStatusBar()
        self.setStatusBar(self.status_bar)
        # --- Menu Bar ---
        # macOS (interactive Cocoa): keep the native macOS top-of-screen menu bar,
        # while exposing Preferences/About in BOTH the macOS App menu and Edit/Help
        # so CLI/Conda users and .app users always find every item effortlessly.
        # Windows / Linux / offscreen CI: render an in-window menu bar.
        menu_bar = self.menuBar()
        is_interactive_macos = sys.platform == "darwin" and os.environ.get("QT_QPA_PLATFORM") != "offscreen"
        if not is_interactive_macos:
            menu_bar.setNativeMenuBar(False)
            menu_bar.setVisible(True)

        file_menu = menu_bar.addMenu("&File")
        # Open Action
        self.open_file_action = file_menu.addAction("&Open...")
        self.open_file_action.setShortcut(QtGui.QKeySequence.StandardKey.Open)
        self.open_file_action.setToolTip("Open a recording file (scans folder for siblings)")
        self.open_file_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.open_file_action.triggered.connect(self._open_file_dialog)
        # Export NWB Action
        self.export_nwb_action = file_menu.addAction("Export to &NWB...")
        self.export_nwb_action.setToolTip("Export the currently loaded data (in Explorer tab) to NWB format.")
        self.export_nwb_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.export_nwb_action.setEnabled(False)  # Initially disabled
        self.export_nwb_action.triggered.connect(self._export_to_nwb)
        file_menu.addSeparator()
        # Quit Action
        self.quit_action = file_menu.addAction("&Quit")
        self.quit_action.setShortcut(QtGui.QKeySequence.StandardKey.Quit)
        if not is_interactive_macos:
            self.quit_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.quit_action.triggered.connect(self.close)

        # --- Edit Menu ---
        edit_menu = menu_bar.addMenu("&Edit")

        if is_interactive_macos:
            # Register standard macOS App-menu Settings/Preferences (Cmd+,) AND keep
            # an explicit visible item inside Edit so both locations work on macOS.
            self._macos_app_prefs_action = edit_menu.addAction("Preferences...")
            self._macos_app_prefs_action.setShortcut(QtGui.QKeySequence.StandardKey.Preferences)
            self._macos_app_prefs_action.setMenuRole(QtGui.QAction.MenuRole.PreferencesRole)
            self._macos_app_prefs_action.triggered.connect(self._show_preferences)

        # Preferences Action (always visible inside Edit on every OS)
        self.preferences_action = edit_menu.addAction("&Preferences...")
        if not is_interactive_macos:
            self.preferences_action.setShortcut(QtGui.QKeySequence.StandardKey.Preferences)
        self.preferences_action.setToolTip("Open application preferences")
        self.preferences_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.preferences_action.triggered.connect(self._show_preferences)

        edit_menu.addSeparator()

        # Configure Analysis Defaults Action
        self.configure_analysis_action = edit_menu.addAction("&Configure Analysis Defaults...")
        self.configure_analysis_action.setToolTip("Open the global analysis configuration dialog")
        self.configure_analysis_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.configure_analysis_action.triggered.connect(self._show_analysis_config)

        # --- View Menu ---
        view_menu = menu_bar.addMenu("&View")

        # Theme Submenu (direct 1-click access to Light / Dark / System)
        from synaptipy.shared.theme_manager import ThemeMode

        self.theme_menu = view_menu.addMenu("&Theme")
        self._theme_action_group = QtGui.QActionGroup(self)
        self._theme_action_group.setExclusive(True)
        self.theme_light_action = self.theme_menu.addAction("&Light")
        self.theme_dark_action = self.theme_menu.addAction("&Dark")
        self.theme_system_action = self.theme_menu.addAction("&System")
        for act, tmode in (
            (self.theme_light_action, ThemeMode.LIGHT),
            (self.theme_dark_action, ThemeMode.DARK),
            (self.theme_system_action, ThemeMode.SYSTEM),
        ):
            act.setCheckable(True)
            act.setMenuRole(QtGui.QAction.MenuRole.NoRole)
            self._theme_action_group.addAction(act)
            act.triggered.connect(lambda _checked=False, m=tmode: self._set_theme_from_menu(m))
        self._sync_theme_menu_actions()

        # Plot Customization Action
        self.plot_customization_action = view_menu.addAction("Plot &Customization...")
        self.plot_customization_action.setToolTip("Customize plot colors, widths, and transparency")
        self.plot_customization_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.plot_customization_action.triggered.connect(self._show_plot_customization)

        view_menu.addSeparator()

        # Show Popup Windows Action
        self.show_popup_windows_action = view_menu.addAction("Show Analysis &Popup Windows...")
        self.show_popup_windows_action.setToolTip("Show or restore any analysis popup windows (F-I curve, etc.)")
        self.show_popup_windows_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.show_popup_windows_action.triggered.connect(self._show_popup_windows)

        # Show Analysis Status Action
        self.show_analysis_status_action = view_menu.addAction("Show Analysis &Status...")
        self.show_analysis_status_action.setToolTip(
            "Open the live analysis log to monitor what Synaptipy is doing in real time"
        )
        self.show_analysis_status_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.show_analysis_status_action.triggered.connect(self._toggle_analysis_status_window)

        # --- Help Menu ---
        help_menu = menu_bar.addMenu("&Help")
        self._populate_help_menu(help_menu, is_interactive_macos)

        log.debug("Menu bar and status bar setup complete.")

        # --- Keyboard Shortcuts for File Navigation ---
        self._shortcut_next_file = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Right"), self)
        self._shortcut_next_file.activated.connect(self._navigate_next_file)
        self._shortcut_prev_file = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Left"), self)
        self._shortcut_prev_file.activated.connect(self._navigate_prev_file)
        self._shortcut_next_trial = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Down"), self)
        self._shortcut_next_trial.activated.connect(self._navigate_next_trial)
        self._shortcut_prev_trial = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Up"), self)
        self._shortcut_prev_trial.activated.connect(self._navigate_prev_trial)

        # Connect to plot customization signals
        self._connect_plot_customization_signals()

    def _populate_help_menu(self, help_menu: QtWidgets.QMenu, is_interactive_macos: bool) -> None:
        """Populate Help menu actions including updates, offline docs, plugins, logs, and bug reporting."""
        if is_interactive_macos:
            self._macos_app_about_action = help_menu.addAction("About Synaptipy...")
            self._macos_app_about_action.setMenuRole(QtGui.QAction.MenuRole.AboutRole)
            self._macos_app_about_action.triggered.connect(self._show_about_dialog)
        self.about_action = help_menu.addAction("&About Synaptipy...")
        self.about_action.setToolTip("Show version and citation information")
        self.about_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.about_action.triggered.connect(self._show_about_dialog)

        self.check_updates_action = help_menu.addAction("Check for &Updates...")
        self.check_updates_action.setToolTip("Check GitHub Releases for a newer version of Synaptipy")
        self.check_updates_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.check_updates_action.triggered.connect(self._check_for_updates_manual)

        self.offline_docs_action = help_menu.addAction("&Offline Documentation")
        self.offline_docs_action.setShortcut(QtGui.QKeySequence.StandardKey.HelpContents)
        self.offline_docs_action.setToolTip("Open the bundled offline documentation viewer")
        self.offline_docs_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.offline_docs_action.triggered.connect(lambda: show_help_window(self))

        help_menu.addSeparator()
        self.demo_data_action = help_menu.addAction("Download &Demo Data...")
        self.demo_data_action.setToolTip(
            "Download example ABF/WCP recordings to ~/Documents/SynaptiPy_Demo/ and open in Explorer"
        )
        self.demo_data_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.demo_data_action.triggered.connect(self._show_demo_download_banner)

        self.example_plugins_action = help_menu.addAction("Download Example &Plugins...")
        self.example_plugins_action.setToolTip(
            "Download all example analysis plugins to ~/.synaptipy/plugins/ for use with the Custom Plugins feature"
        )
        self.example_plugins_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.example_plugins_action.triggered.connect(self._show_plugin_download_banner)

        self.review_drafts_action = help_menu.addAction("Review Plugin &Drafts...")
        self.review_drafts_action.setToolTip("Review and install sandboxed assistant-drafted plugins")
        self.review_drafts_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.review_drafts_action.triggered.connect(self._review_plugin_drafts)

        self.open_plugin_folder_action = help_menu.addAction("Open &Plugin Folder")
        self.open_plugin_folder_action.setToolTip("Open ~/.synaptipy/plugins/ in the system file manager")
        self.open_plugin_folder_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.open_plugin_folder_action.triggered.connect(self._open_plugin_folder)

        help_menu.addSeparator()
        self.open_log_folder_action = help_menu.addAction("Open &Log Folder")
        self.open_log_folder_action.setToolTip(
            "Open ~/.synaptipy/logs/ (boot.log, app.log, batch_errors.log) in the system file manager"
        )
        self.open_log_folder_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.open_log_folder_action.triggered.connect(self._open_log_folder)

        self.report_bug_action = help_menu.addAction("Report a &Bug...")
        self.report_bug_action.setToolTip("Open a pre-filled GitHub Bug Report in your web browser")
        self.report_bug_action.setMenuRole(QtGui.QAction.MenuRole.NoRole)
        self.report_bug_action.triggered.connect(self._report_bug_on_github)

    @staticmethod
    def build_bug_report_url() -> str:
        """Build a pre-populated GitHub Issue URL matching .github/ISSUE_TEMPLATE/bug_report.md."""
        import platform
        import urllib.parse

        try:
            from synaptipy import __version__ as synaptipy_version
        except Exception:
            synaptipy_version = "unknown"

        install_mode = (
            "Standalone installer (frozen bundle)" if getattr(sys, "frozen", False) else "Python package (pip / Conda)"
        )
        os_info = platform.platform(aliased=True, terse=False)
        py_info = f"{platform.python_implementation()} {platform.python_version()} (PySide6 {QtCore.__version__})"
        body = "\n".join(
            [
                "## Description",
                "",
                "Describe the bug clearly and concisely.",
                "",
                "## Environment",
                "",
                f"- **OS**: `{os_info}`",
                f"- **Synaptipy version**: `{synaptipy_version}`",
                f"- **Runtime**: `{py_info}`",
                f"- **Installation method**: `{install_mode}`",
                "",
                "## Steps to Reproduce",
                "",
                "1. Open Synaptipy",
                "2. Load file '...'",
                "3. Run '...'",
                "",
                "## Expected vs. Actual Behavior",
                "",
                "",
                "## Logs / Traceback",
                "",
                (
                    "Attach or paste relevant lines from `Help > Open Log Folder` "
                    "(`app.log`, `boot.log`, or `batch_errors.log`):"
                ),
                "```text",
                "",
                "```",
            ]
        )
        params = urllib.parse.urlencode({"labels": "bug", "title": "[BUG] ", "body": body})
        return f"https://github.com/anzalks/synaptipy/issues/new?{params}"

    def _open_plugin_folder(self) -> None:
        """Ensure ~/.synaptipy/plugins/ exists and open it in the OS file manager."""
        from synaptipy.application.plugin_manager import PLUGIN_DIR, PluginManager

        PluginManager.create_plugin_directory()
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(PLUGIN_DIR)))
        self.status_bar.showMessage(f"Opened plugin folder: {PLUGIN_DIR}", 5000)

    def _open_log_folder(self) -> None:
        """Ensure ~/.synaptipy/logs/ (or SYNAPTIPY_LOG_DIR) exists and open it in the OS file manager."""
        import os

        env_dir = os.environ.get("SYNAPTIPY_LOG_DIR")
        log_dir = Path(env_dir).expanduser() if env_dir else (Path.home() / ".synaptipy" / "logs")
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log.warning("Could not create log directory %s: %s", log_dir, exc)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(log_dir)))
        self.status_bar.showMessage(f"Opened log folder: {log_dir}", 5000)

    def _report_bug_on_github(self) -> None:
        """Open a pre-filled GitHub Bug Report URL in the default browser."""
        url = self.build_bug_report_url()
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))
        self.status_bar.showMessage(
            "Opened GitHub Bug Report form. Use Help > Open Log Folder to attach logs if needed.", 7000
        )

    def _setup_data_loader(self):
        """Setup the background data loader with worker thread."""
        log.debug("Setting up background data loader...")

        # Create worker thread
        self.data_loader_thread = QtCore.QThread()

        # Create data loader instance
        self.data_loader = DataLoader()

        # Move the loader to the worker thread
        self.data_loader.moveToThread(self.data_loader_thread)

        # Connect signals
        self.data_loader.data_ready.connect(self._on_data_ready)
        self.data_loader.data_error.connect(self._on_data_error)
        self.data_loader.loading_started.connect(self._on_loading_started)
        self.data_loader.loading_progress.connect(self._on_loading_progress)

        # Connect the load request signal to the data loader
        self.load_request.connect(self.data_loader.load_file)

        # Connect thread finished signal to cleanup
        self.data_loader_thread.finished.connect(self.data_loader.deleteLater)

        # Start the worker thread
        self.data_loader_thread.start()
        log.debug("Background data loader setup complete.")

    def _setup_tabs(self):
        """Creates the QTabWidget and adds the different functional tabs."""
        log.debug("Setting up tabs...")
        self.tab_widget = QtWidgets.QTabWidget()
        self.tab_widget.setTabPosition(QtWidgets.QTabWidget.TabPosition.North)
        self.tab_widget.setMovable(True)

        # --- Instantiate Tabs ---
        log.debug("Instantiating ExplorerTab...")
        self.explorer_tab = ExplorerTab(self.neo_adapter, self.nwb_exporter, self.status_bar, self)
        log.debug("Instantiating AnalyserTab...")
        # --- THIS IS THE LINE TO FIX ---
        # Pass the actual ExplorerTab instance, not self (MainWindow)
        # Pass the neo_adapter instance
        self.analyser_tab = AnalyserTab(neo_adapter=self.neo_adapter, settings_ref=self.settings, parent=self)
        # --- END FIX ---
        log.debug("Instantiating ExporterTab...")
        self.exporter_tab = ExporterTab(
            nwb_exporter_ref=self.nwb_exporter, settings_ref=self.settings, status_bar_ref=self.status_bar, parent=self
        )

        # --- Add Tabs ---
        self.tab_widget.addTab(self.explorer_tab, "Explorer")
        self.tab_widget.addTab(self.analyser_tab, "Analyser")
        self.tab_widget.addTab(self.exporter_tab, "Exporter")

        # --- Connect Signals FROM Tabs TO MainWindow ---
        self.explorer_tab.open_file_requested.connect(self._open_file_dialog)

        # Connect AnalyserTab load request
        if hasattr(self.analyser_tab, "load_file_requested"):
            self.analyser_tab.load_file_requested.connect(self._on_analyser_load_file_request)

        # --- Demo banner + update banner + tab widget packed into the central container ---
        self._demo_banner = DemoDownloadBanner(parent=self)
        self._demo_banner.file_ready.connect(self._on_demo_file_ready)
        self._demo_banner.plugins_ready.connect(self._on_plugins_downloaded)
        # Hide by default; shown via Help menu or _show_demo_download_banner()
        self._demo_banner.setVisible(False)

        # Update-available banner (hidden until VersionCheckerWorker fires)
        self._update_banner = QtWidgets.QFrame(self)
        self._update_banner.setObjectName("UpdateBanner")
        self._update_banner.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        from synaptipy.shared.theme_manager import get_theme_signals, warning_banner_stylesheet

        self._update_banner.setStyleSheet(warning_banner_stylesheet())
        get_theme_signals().theme_changed.connect(self._on_theme_changed)
        _ub_layout = QtWidgets.QHBoxLayout(self._update_banner)
        _ub_layout.setContentsMargins(12, 4, 12, 4)
        self._update_banner_label = QtWidgets.QLabel()
        self._update_banner_label.setOpenExternalLinks(True)
        _ub_layout.addWidget(self._update_banner_label)
        _ub_layout.addStretch()
        _ub_dismiss = QtWidgets.QPushButton("Dismiss")
        _ub_dismiss.clicked.connect(lambda: self._update_banner.setVisible(False))
        _ub_layout.addWidget(_ub_dismiss)
        self._update_banner.setVisible(False)

        central = QtWidgets.QWidget()
        central_layout = QtWidgets.QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self._update_banner)
        central_layout.addWidget(self._demo_banner)
        central_layout.addWidget(self.tab_widget)

        # --- Set Central Widget ---
        self.setCentralWidget(central)
        log.debug("Tabs setup complete.")

    # --- Keyboard Navigation ---

    @staticmethod
    def _is_text_input_focused() -> bool:
        """Return True if an editable text input currently holds focus."""
        fw = QtWidgets.QApplication.focusWidget()
        if fw is None:
            return False
        if isinstance(
            fw,
            (
                QtWidgets.QLineEdit,
                QtWidgets.QAbstractSpinBox,
                QtWidgets.QTextEdit,
                QtWidgets.QPlainTextEdit,
            ),
        ):
            return True
        if isinstance(fw, QtWidgets.QComboBox) and fw.isEditable():
            return True
        return False

    def _navigate_next_file(self) -> None:
        """Navigate to next file in folder (Ctrl+Right) when not editing text."""
        if self._is_text_input_focused():
            return
        active = self.tab_widget.currentWidget() if hasattr(self, "tab_widget") else None
        if active is getattr(self, "analyser_tab", None) and hasattr(self.analyser_tab, "central_analysis_item_combo"):
            combo = self.analyser_tab.central_analysis_item_combo
            if combo.count() > 0:
                combo.setCurrentIndex((combo.currentIndex() + 1) % combo.count())
            return
        if hasattr(self, "explorer_tab") and active is self.explorer_tab:
            self.explorer_tab._next_file_folder()

    def _navigate_prev_file(self) -> None:
        """Navigate to previous file in folder (Ctrl+Left) when not editing text."""
        if self._is_text_input_focused():
            return
        active = self.tab_widget.currentWidget() if hasattr(self, "tab_widget") else None
        if active is getattr(self, "analyser_tab", None) and hasattr(self.analyser_tab, "central_analysis_item_combo"):
            combo = self.analyser_tab.central_analysis_item_combo
            if combo.count() > 0:
                combo.setCurrentIndex((combo.currentIndex() - 1) % combo.count())
            return
        if hasattr(self, "explorer_tab") and active is self.explorer_tab:
            self.explorer_tab._prev_file_folder()

    def _navigate_next_trial(self) -> None:
        """Navigate to next trial/sweep (Ctrl+Down) on the active tab."""
        if self._is_text_input_focused():
            return
        active = self.tab_widget.currentWidget() if hasattr(self, "tab_widget") else None
        if active is getattr(self, "analyser_tab", None):
            sub_tab = self.analyser_tab.sub_tab_widget.currentWidget()
            if sub_tab is not None and hasattr(sub_tab, "_navigate_trial"):
                sub_tab._navigate_trial(1)
            return
        if hasattr(self, "explorer_tab") and hasattr(self.explorer_tab, "_next_trial"):
            self.explorer_tab._next_trial()

    def _navigate_prev_trial(self) -> None:
        """Navigate to previous trial/sweep (Ctrl+Up) on the active tab."""
        if self._is_text_input_focused():
            return
        active = self.tab_widget.currentWidget() if hasattr(self, "tab_widget") else None
        if active is getattr(self, "analyser_tab", None):
            sub_tab = self.analyser_tab.sub_tab_widget.currentWidget()
            if sub_tab is not None and hasattr(sub_tab, "_navigate_trial"):
                sub_tab._navigate_trial(-1)
            return
        if hasattr(self, "explorer_tab") and hasattr(self.explorer_tab, "_prev_trial"):
            self.explorer_tab._prev_trial()

    def _sync_theme_menu_actions(self) -> None:
        """Synchronize View -> Theme radio actions with the persisted theme mode."""
        if not hasattr(self, "theme_light_action"):
            return
        from synaptipy.shared.theme_manager import ThemeMode, get_theme_mode

        current = get_theme_mode()
        mapping = {
            ThemeMode.LIGHT: self.theme_light_action,
            ThemeMode.DARK: self.theme_dark_action,
            ThemeMode.SYSTEM: self.theme_system_action,
        }
        for mode_key, act in mapping.items():
            blocked = act.blockSignals(True)
            act.setChecked(mode_key == current)
            act.blockSignals(blocked)

    def _set_theme_from_menu(self, mode) -> None:
        """Persist and apply a theme mode chosen from View -> Theme."""
        from synaptipy.shared.theme_manager import apply_theme, set_theme_mode

        set_theme_mode(mode, emit_signal=False)
        apply_theme(mode)
        self._sync_theme_menu_actions()

    @QtCore.Slot(str)
    def _on_theme_changed(self, _mode: str) -> None:
        """Refresh inline-styled MainWindow chrome when theme changes."""
        self._sync_theme_menu_actions()
        if hasattr(self, "_update_banner"):
            from synaptipy.shared.theme_manager import warning_banner_stylesheet

            self._update_banner.setStyleSheet(warning_banner_stylesheet())

    def _show_demo_download_banner(self) -> None:
        """Show (or reveal if already visible) the demo download banner."""
        if hasattr(self, "_demo_banner"):
            self._demo_banner.setVisible(True)
            self._demo_banner.raise_()

    def _toggle_analysis_status_window(self) -> None:
        """Show or hide the live Analysis Status window (View menu)."""
        if hasattr(self, "analyser_tab") and hasattr(self.analyser_tab, "analysis_status_window"):
            self.analyser_tab.analysis_status_window.toggle_visible()

    def _show_plugin_download_banner(self) -> None:
        """Show the download banner (which contains the plugin download button)."""
        if hasattr(self, "_demo_banner"):
            self._demo_banner.setVisible(True)
            self._demo_banner.raise_()

    @staticmethod
    def _build_sibling_file_list(path: Path) -> tuple:
        """Return (file_list, index) by scanning *path*'s parent directory.

        Finds all files with the same extension as *path* so that Next/Prev
        navigation is available after loading.
        """
        ext = path.suffix.lower()
        siblings: List[Path] = []
        try:
            if path.parent.exists():
                for p in path.parent.iterdir():
                    if p.is_file() and p.suffix.lower() == ext:
                        siblings.append(p)
            siblings.sort()
        except Exception as scan_err:
            log.debug("Sibling scan failed: %s", scan_err)
        file_list = siblings if siblings else [path]
        try:
            idx = file_list.index(path)
        except ValueError:
            file_list = [path]
            idx = 0
        return file_list, idx

    def _on_demo_file_ready(self, dest_path: object) -> None:
        """Load the downloaded demo file into the Explorer Tab and hide the banner."""
        path = Path(str(dest_path))
        log.info("Loading demo file: %s", path)
        # Disable the Help menu action so it is not shown again this session.
        if hasattr(self, "demo_data_action"):
            self.demo_data_action.setEnabled(False)
            self.demo_data_action.setToolTip("Demo data already downloaded to ~/Documents/SynaptiPy_Demo/")
        try:
            # Scan siblings so Next/Prev navigation is available immediately.
            file_list, current_index = self._build_sibling_file_list(path)
            self._load_in_explorer(path, file_list, current_index, False)
            self.tab_widget.setCurrentWidget(self.explorer_tab)
            self.status_bar.showMessage(f"Loaded demo file: {path.name}", 5000)
        except Exception as exc:
            log.error("Failed to load demo file %s: %s", path, exc)

    @QtCore.Slot(object)
    def _on_plugins_downloaded(self, dest_path: object) -> None:
        """Activate downloaded plugins immediately when extensions are enabled."""
        enabled = self.settings.value("enable_plugins", True, type=bool)
        if not enabled:
            self.status_bar.showMessage(
                "Example plugins downloaded. Enable Custom Plugins in Preferences to activate them.", 8000
            )
            return

        if self._on_plugins_toggled(True):
            self.status_bar.showMessage(f"Example plugins loaded from {Path(str(dest_path))}.", 8000)

    def _refresh_demo_action_state(self) -> None:
        """Disable the Demo Data menu item if all demo files are already present."""
        try:
            from .welcome_screen import _DEMO_DEST_DIR, _DEMO_FILES

            if all((_DEMO_DEST_DIR / f).exists() for f in _DEMO_FILES):
                self.demo_data_action.setEnabled(False)
                self.demo_data_action.setToolTip("Demo data already downloaded to ~/Documents/SynaptiPy_Demo/")
        except Exception as exc:
            log.debug("Could not check demo file state: %s", exc)

    def _check_for_updates_manual(self) -> None:
        """Manually trigger a version check and report the result via status bar or banner."""
        try:
            from synaptipy import __version__
            from synaptipy.application.startup_manager import VersionCheckerWorker

            self.status_bar.showMessage("Checking for updates...", 4000)
            # Keep a reference so Python does not GC the thread before it finishes.
            self._manual_version_checker = VersionCheckerWorker(__version__, parent=self)
            self._manual_version_checker.update_available.connect(self.show_update_banner)
            self._manual_version_checker.finished.connect(self._on_version_check_done)
            self._manual_version_checker.start()
        except Exception as exc:
            log.warning("Could not start version check: %s", exc)

    def _on_version_check_done(self) -> None:
        """Show 'up to date' status message if the update banner was not shown."""
        if hasattr(self, "_update_banner") and not self._update_banner.isVisible():
            self.status_bar.showMessage("You are on the latest version.", 5000)

    def show_update_banner(self, latest_version: str) -> None:
        """Show a non-intrusive update-available banner below the menu bar.

        Called from :class:`~synaptipy.application.startup_manager.VersionCheckerWorker`
        via a cross-thread Qt signal when a newer release is detected.

        Args:
            latest_version: The latest release tag string (e.g. ``"0.2.0"``).
        """
        if not hasattr(self, "_update_banner"):
            return
        release_url = f"https://github.com/anzalks/synaptipy/releases/tag/v{latest_version}"
        self._update_banner_label.setText(
            f"Update Available: <b>v{latest_version}</b> - " f'<a href="{release_url}">View release notes</a>'
        )
        self._update_banner.setVisible(True)
        log.info("Update banner shown: v%s available.", latest_version)

    def _update_menu_state(self):
        """Updates the enabled state of menu actions based on application state."""
        has_data_in_explorer = (
            hasattr(self, "explorer_tab")
            and self.explorer_tab is not None
            and self.explorer_tab.get_current_recording() is not None
        ) or (
            hasattr(self, "session_manager")
            and self.session_manager is not None
            and self.session_manager.current_recording is not None
        )
        nwb_running = bool(getattr(self, "_nwb_export_worker", None) and self._nwb_export_worker.isRunning())
        self.export_nwb_action.setEnabled(has_data_in_explorer and not nwb_running)
        log.debug(f"Updated menu state: Export enabled = {has_data_in_explorer and not nwb_running}")

    def _connect_plot_customization_signals(self):
        """Connect to plot customization signals for automatic plot updates."""
        try:
            from synaptipy.shared.plot_customization import get_plot_customization_signals

            signals = get_plot_customization_signals()
            signals.preferences_updated.connect(self._on_plot_preferences_updated)
            log.debug("Connected to plot customization signals")
        except Exception as e:
            log.warning(f"Failed to connect plot customization signals: {e}")

    def _needs_plot_update(self) -> bool:
        """Check if plot update is actually needed."""
        try:
            # Always allow plot updates when preferences change, even if no plots are currently displayed
            # This ensures that when plots are created later, they use the new preferences

            # Check if we have any active plots that need immediate updating
            has_explorer_plots = (
                hasattr(self, "explorer_tab")
                and self.explorer_tab
                and hasattr(self.explorer_tab, "channel_plot_data_items")
                and self.explorer_tab.channel_plot_data_items
            )

            has_analysis_plots = (
                hasattr(self, "analyser_tab")
                and self.analyser_tab
                and (
                    (hasattr(self.analyser_tab, "count") and self.analyser_tab.count() > 0)
                    or (hasattr(self.analyser_tab, "plot_widget") and self.analyser_tab.plot_widget)
                )
            )

            # If we have active plots, update them immediately
            if has_explorer_plots or has_analysis_plots:
                log.debug("Active plots found - will update immediately")
                return True

            # If no active plots, still allow the update (for future plots)
            log.debug("No active plots found - allowing update for future plots")
            return True

        except Exception as e:
            log.warning(f"Could not check if plot update is needed: {e}")
            return True  # Assume update needed if we can't check

    def _on_plot_preferences_updated(self):
        """Handle plot preferences update signal by efficiently updating pens."""
        # Import the getter function (can be done at top of file too)
        from synaptipy.shared.plot_customization import get_force_opaque_trials

        log.debug(f"[_on_plot_preferences_updated] Handling signal. Force opaque state: {get_force_opaque_trials()}")

        # CRITICAL FIX: Use the optimized _update_plot_pens_only() method instead of the slow update_plot_pens()
        # This updates pen properties in-place without removing/recreating plot items
        if hasattr(self, "explorer_tab") and self.explorer_tab:
            # Use the optimized update_plot_pens() method
            # This updates pen properties in-place immediately
            if hasattr(self.explorer_tab, "update_plot_pens"):
                self.explorer_tab.update_plot_pens()
                log.debug("Updated explorer tab plots using optimized update_plot_pens")
            else:
                log.warning("Explorer tab missing update_plot_pens method")
        if hasattr(self, "analyser_tab") and self.analyser_tab:
            # Analyser tab plot pen updates handled via its own refresh mechanism
            log.debug("Analyser tab plot pens refresh deferred to tab's own mechanism")

    def _update_plot_pens_only(self):  # noqa: C901
        """Update only plot pens when user changes preferences in dialog."""
        try:
            log.debug("=== UPDATING PLOT PENS ONLY ===")

            # Update explorer tab plot pens
            if hasattr(self, "explorer_tab") and self.explorer_tab:
                try:
                    if hasattr(self.explorer_tab, "update_plot_pens"):
                        # Use explorer tab's own pen update method for better performance
                        self.explorer_tab.update_plot_pens()
                        log.debug("Updated plot pens for explorer tab plots (using tab's method)")
                    else:
                        # Fallback to generic method if tab doesn't have its own
                        from synaptipy.shared.plot_customization import update_plot_pens

                        if hasattr(self.explorer_tab, "channel_plots"):
                            plot_widgets = list(self.explorer_tab.channel_plots.values())
                            if plot_widgets:
                                update_plot_pens(plot_widgets)
                                log.debug("Updated plot pens for explorer tab plots (using generic method)")
                except Exception as e:
                    log.debug(f"Could not update plot pens for explorer tab: {e}")

            # Update analysis tab plot pens
            if hasattr(self, "analyser_tab") and self.analyser_tab:
                try:
                    from synaptipy.shared.plot_customization import update_plot_pens

                    # Check if analyser_tab has _loaded_analysis_tabs (AnalyserTab is QWidget)
                    if hasattr(self.analyser_tab, "_loaded_analysis_tabs"):
                        for analysis_widget in self.analyser_tab._loaded_analysis_tabs:
                            if hasattr(analysis_widget, "plot_widget"):
                                update_plot_pens([analysis_widget.plot_widget])
                                log.debug(f"Updated plot pens for analysis tab: {analysis_widget.get_display_name()}")
                except Exception as e:
                    log.debug(f"Could not update plot pens for analysis tabs: {e}")

            log.debug("Plot pen update complete")
        except Exception as e:
            log.error(f"Failed to update plot pens: {e}")

    def _show_plot_customization(self):
        """Show the plot customization dialog."""
        try:
            dialog = PlotCustomizationDialog(self)
            dialog.exec()
            log.debug("Plot customization dialog closed")
        except Exception as e:
            log.error(f"Failed to show plot customization dialog: {e}")
            QtWidgets.QMessageBox.critical(self, "Error", f"Failed to open plot customization:\n{e}")

    def _show_about_dialog(self) -> None:
        """Show the About Synaptipy dialog (Help -> About)."""
        try:
            import synaptipy

            version = getattr(synaptipy, "__version__", "unknown")
        except Exception:
            version = "unknown"
        dialog = AboutDialog(version=version, parent=self)
        dialog.exec()

    def _show_preferences(self):
        """Show the preferences dialog."""
        try:
            from .preferences_dialog import PreferencesDialog

            dialog = PreferencesDialog(self)
            dialog.sigPluginsToggled.connect(self._on_plugins_toggled)
            dialog.sigPerformanceChanged.connect(self._on_performance_settings_changed)
            dialog.exec()
            log.debug("Preferences dialog closed")
        except Exception as e:
            log.error(f"Failed to show preferences dialog: {e}")
            QtWidgets.QMessageBox.critical(self, "Error", f"Failed to open preferences:\n{e}")

    def _review_plugin_drafts(self) -> None:
        from synaptipy.application.gui.dialogs.plugin_draft_dialog import PluginDraftDialog
        from synaptipy.core.analysis.registry import AnalysisRegistry

        dialog = PluginDraftDialog(self, plugins_enabled=self.settings.value("enable_plugins", True, type=bool))
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return

        path = dialog.installed_path
        reloaded = self._on_plugins_toggled(True)
        function = AnalysisRegistry.get_function(path.stem) if reloaded else None
        if getattr(function, "__module__", None) == f"synaptipy_plugin_{path.stem}":
            self.status_bar.showMessage(f"Loaded {path.name} in the Analyser.", 8000)
        else:
            self.status_bar.showMessage(f"Installed {path.name}. Check the plugin reload report for details.", 8000)

    @QtCore.Slot(bool)
    def _on_plugins_toggled(self, enabled: bool) -> bool:
        """Hot-reload plugins and rebuild Analyser tabs when the user toggles the plugin setting."""
        log.info(f"Plugin setting changed to {enabled}. Hot-reloading plugins...")
        try:
            from synaptipy.application.plugin_manager import PluginManager

            failures = PluginManager.reload_plugins(enabled=enabled)
        except Exception as e:
            log.error(f"Failed to reload plugins: {e}")
            self.status_bar.showMessage("Plugin setting could not be applied. See the log for details.", 5000)
            return False

        if failures is None:
            self.status_bar.showMessage("Plugin reload cancelled; current plugins remain active.", 5000)
            return False

        if hasattr(self, "analyser_tab") and self.analyser_tab:
            try:
                self.analyser_tab.rebuild_analysis_tabs()
                log.info("Analyser tabs rebuilt after plugin toggle.")
            except Exception as e:
                log.error(f"Failed to rebuild analyser tabs: {e}")

        if failures:
            QtCore.QTimer.singleShot(0, lambda: self._show_plugin_load_failures(failures))
        return True

    @QtCore.Slot(dict)
    def _on_performance_settings_changed(self, settings: dict) -> None:
        """Publish Preferences performance limits for newly-created batch jobs."""
        self.session_manager.performance_settings = settings

    def _show_plugin_load_failures(self, failures) -> None:
        """Show one non-fatal, OK-only report for optional plugin failures."""
        if not failures:
            return
        details = "\n".join(f"• {failure.path.name}: {failure.reason}" for failure in failures)
        QtWidgets.QMessageBox.warning(
            self,
            "Some Plugins Were Not Loaded",
            "The application remains available, but these optional plugins "
            f"could not be loaded:\n\n{details}\n\n"
            "The remaining analyses can still be used. See the log for details.",
        )

    def _show_analysis_config(self):
        """Show the global analysis configuration dialog."""
        try:
            from .analysis_config_dialog import AnalysisConfigDialog

            dialog = AnalysisConfigDialog(self)
            if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
                # If accepted, we might want to notify active tabs to refresh if they are using defaults
                # But typically defaults apply to NEW actions or Reset.
                # Just log for now.
                log.info("Global analysis defaults updated.")
                self.status_bar.showMessage("Global analysis defaults updated.", 3000)
        except Exception as e:
            log.error(f"Failed to show analysis config dialog: {e}")
            QtWidgets.QMessageBox.critical(self, "Error", f"Failed to open configuration:\n{e}")

    def _show_popup_windows(self):  # noqa: C901
        """Show/restore all popup windows from analysis tabs."""
        log.debug("Show popup windows action triggered")

        popup_count = 0

        # Check if analyser_tab exists
        if hasattr(self, "analyser_tab") and self.analyser_tab:
            # Check for _loaded_analysis_tabs list (AnalyserTab is QWidget now)
            if hasattr(self.analyser_tab, "_loaded_analysis_tabs"):
                for analysis_tab in self.analyser_tab._loaded_analysis_tabs:
                    if hasattr(analysis_tab, "_popup_windows"):
                        for popup in analysis_tab._popup_windows:
                            if popup and not popup.isVisible():
                                popup.show()
                                popup_count += 1
                            elif popup and popup.isVisible():
                                # Bring to front if already visible
                                popup.raise_()
                                popup.activateWindow()
                                popup_count += 1

        if popup_count > 0:
            self.status_bar.showMessage(f"Restored {popup_count} popup window(s)", 3000)
            log.debug(f"Restored {popup_count} popup windows")
        else:
            QtWidgets.QMessageBox.information(
                self,
                "No Popup Windows",
                "No analysis popup windows are currently open.\n\n"
                "Popup windows are created when you run analyses that display\n"
                "additional visualizations (like F-I curves, phase planes, etc.).",
            )
            log.debug("No popup windows to restore")

    # --- Background Data Loading Signal Handlers ---

    def _on_loading_started(self, file_path: str):
        """Handle signal when file loading starts."""
        log.debug(f"Background loading started for: {file_path}")
        self.status_bar.showMessage(f"Loading {Path(file_path).name}...", 0)  # 0 = no timeout

    def _on_loading_progress(self, progress: int):
        """Handle loading progress updates."""
        # Update status bar with progress
        current_msg = self.status_bar.currentMessage()
        if "Loading" in current_msg:
            base_msg = re.sub(r"\s*\(\d+%\)$", "", current_msg)
            while re.search(r"\s*\(\d+%\)$", base_msg):
                base_msg = re.sub(r"\s*\(\d+%\)$", "", base_msg)
            self.status_bar.showMessage(f"{base_msg} ({progress}%)", 0)

    def _on_data_ready(self, recording_data: Recording):  # noqa: C901
        """Handle successful data loading."""
        log.debug(f"Background loading completed successfully for: {recording_data.source_file.name}")

        try:
            request = self._take_pending_load(recording_data.source_file)
            if request is not None and request["id"] != self._latest_load_request:
                log.info("Ignoring stale load completion for %s", recording_data.source_file.name)
                return

            if request is not None:
                file_list = request["file_list"]
                current_index = request["current_index"]

                # CRITICAL FIX: Pass the pre-loaded Recording object directly to avoid double-loading
                log.debug(
                    f"Passing pre-loaded Recording object for '{recording_data.source_file.name}' "
                    f"to ExplorerTab via SessionManager."
                )

                # Update SessionManager
                self.session_manager.set_file_context(file_list, current_index)
                self.session_manager.current_recording = recording_data
                if (
                    self.session_manager.batch_load_context is not None
                    and hasattr(self, "explorer_tab")
                    and self.explorer_tab is not None
                ):
                    self.explorer_tab.apply_batch_load_context()

                self.tab_widget.setCurrentWidget(self.explorer_tab)

                self.status_bar.showMessage(
                    f"Loaded {recording_data.source_file.name} ({len(recording_data.channels)} channels)", 5000
                )
            else:
                log.warning("Data loaded but no pending file list found. Using single file mode.")
                # Fallback: treat as single file
                file_list = [recording_data.source_file]
                current_index = 0
                # CRITICAL FIX: Pass the pre-loaded Recording object directly to avoid double-loading
                log.debug(
                    f"Passing pre-loaded Recording object for '{recording_data.source_file.name}' "
                    f"to ExplorerTab via SessionManager."
                )

                # Update SessionManager
                self.session_manager.set_file_context(file_list, current_index)
                self.session_manager.current_recording = recording_data
                if (
                    self.session_manager.batch_load_context is not None
                    and hasattr(self, "explorer_tab")
                    and self.explorer_tab is not None
                ):
                    self.explorer_tab.apply_batch_load_context()

                self.tab_widget.setCurrentWidget(self.explorer_tab)
                self.status_bar.showMessage(f"Loaded {recording_data.source_file.name}", 5000)

        except Exception as e:
            log.error(f"Error handling loaded data: {e}", exc_info=True)
            QtWidgets.QMessageBox.critical(self, "Data Loading Error", f"Error processing loaded data:\n{e}")
            self.status_bar.showMessage("Error processing loaded data", 5000)
        finally:
            # Update UI state
            self._update_menu_state()
            if hasattr(self, "exporter_tab") and self.exporter_tab:
                try:
                    self.exporter_tab.update_state()
                except Exception as e_export_update:
                    log.error(f"Error updating exporter tab state: {e_export_update}", exc_info=True)

    def _on_data_error(self, file_path, error_message):
        """Handle data loading errors."""
        request = self._take_pending_load(Path(file_path))
        if request is not None and request["id"] != self._latest_load_request:
            log.info("Ignoring stale load failure: %s", error_message)
            return
        log.error(f"Background loading failed: {error_message}")
        QtWidgets.QMessageBox.critical(self, "File Loading Error", f"Failed to load file:\n{error_message}")
        self.status_bar.showMessage("File loading failed", 5000)

        # Update UI state
        self._update_menu_state()
        if hasattr(self, "exporter_tab") and self.exporter_tab:
            try:
                self.exporter_tab.update_state()
            except Exception as e_export_update:
                log.error(f"Error updating exporter tab state: {e_export_update}", exc_info=True)

    @staticmethod
    def _load_path_key(path: Path) -> Path:
        """Normalise paths used to match loader completions to requests."""
        base = str(path).split("::", 1)[0]
        return Path(base).resolve(strict=False)

    def _take_pending_load(self, path: Path):
        """Remove and return the oldest outstanding request for *path*."""
        key = self._load_path_key(path)
        requests = self._pending_load_requests.get(key)
        if not requests:
            return None
        request = requests.pop(0)
        if not requests:
            self._pending_load_requests.pop(key, None)
        return request

    # --- File Handling and Export Logic methods (_open_file_dialog, _load_in_explorer, _export_to_nwb) remain the same
    # as previous answer ---
    # V V V (Keep methods from previous answer here) V V V
    def _open_file_dialog(self):
        """Shows the file open dialog (single file), scans for siblings, and initiates loading."""
        if not hasattr(self, "file_io_controller") or not self.file_io_controller:
            log.error("FileIOController not initialized.")
            return

        context = self.file_io_controller.prompt_and_get_file_context()

        if context:
            selected_filepath, file_list, current_index, lazy_load_enabled = context

            # Initiate loading
            self._load_in_explorer(selected_filepath, file_list, current_index, lazy_load_enabled)
        else:
            self.status_bar.showMessage("File open action cancelled or failed.", 3000)

    # CHANGE: Signature updated to reflect the arguments passed from the modified _open_file_dialog
    def _load_in_explorer(  # noqa: C901
        self, initial_filepath_to_load: Path, file_list: List[Path], current_index: int, lazy_load: bool
    ):
        """Initiates background loading of the initial file and stores context for completion."""
        # CHANGE: Log using the clearer argument name
        log.debug(
            f"Requesting background load of initial file: {initial_filepath_to_load.name} "
            f"(from list of {len(file_list)} siblings)"
        )
        if not (hasattr(self, "explorer_tab") and self.explorer_tab):
            log.error("Cannot load file: Explorer tab not found or not initialized yet.")
            QtWidgets.QMessageBox.critical(self, "Internal Error", "Explorer tab is missing. Cannot load file.")
            self._update_menu_state()
            if hasattr(self, "exporter_tab") and self.exporter_tab:
                self.exporter_tab.update_state()
            if hasattr(self, "analyser_tab") and self.analyser_tab:
                self.analyser_tab.update_state()
            return

        if not (hasattr(self, "data_loader") and self.data_loader):
            log.error("Cannot load file: Data loader not found or not initialized yet.")
            QtWidgets.QMessageBox.critical(self, "Internal Error", "Data loader is missing. Cannot load file.")
            return

        try:
            self._load_request_serial += 1
            request_id = self._load_request_serial
            self._latest_load_request = request_id
            key = self._load_path_key(initial_filepath_to_load)
            self._pending_load_requests.setdefault(key, []).append(
                {"id": request_id, "file_list": list(file_list), "current_index": current_index}
            )

            # Initiate background loading using signal
            log.debug(f"Initiating background load for: {initial_filepath_to_load} (lazy_load: {lazy_load})")
            self.load_request.emit(initial_filepath_to_load, lazy_load)

        except Exception as e:
            log.error(f"Error occurred trying to initiate background load: {e}", exc_info=True)
            QtWidgets.QMessageBox.critical(self, "Load Error", f"An error occurred initiating the file load:\n{e}")

            if "key" in locals():
                requests = self._pending_load_requests.get(key, [])
                self._pending_load_requests[key] = [r for r in requests if r["id"] != request_id]
                if not self._pending_load_requests[key]:
                    self._pending_load_requests.pop(key, None)

            # Update UI state
            self._update_menu_state()
            if hasattr(self, "exporter_tab") and self.exporter_tab:
                try:
                    self.exporter_tab.update_state()
                except Exception as e_export_update:
                    log.error(f"Error updating exporter tab state: {e_export_update}", exc_info=True)
            else:
                log.warning("Cannot update exporter tab state: Exporter tab not found.")
            # else: log.warning("Cannot update analyser tab state: Analyser tab not found.")

    def _on_analyser_load_file_request(self, filepath: Path):
        """Handle request from AnalyserTab to load a specific file."""
        try:
            raw_str = str(filepath)
            phys_str = raw_str.split("::", 1)[0]
            phys_path = Path(phys_str)
            target_path = Path(raw_str)

            if not phys_path.exists():
                QtWidgets.QMessageBox.warning(self, "File Not Found", f"The file could not be found:\n{phys_path}")
                return

            log.debug(f"MainWindow received request to load: {target_path}")

            file_list, idx = self._build_sibling_file_list(phys_path)
            if "::" in raw_str and 0 <= idx < len(file_list):
                file_list = list(file_list)
                file_list[idx] = target_path

            if hasattr(self, "tab_widget") and hasattr(self, "explorer_tab") and self.explorer_tab:
                self.tab_widget.setCurrentWidget(self.explorer_tab)
            self.raise_()
            self.activateWindow()

            self._load_in_explorer(target_path, file_list, idx, False)

        except Exception as e:
            log.error(f"Error handling analyser load request: {e}")

    def _export_to_nwb(self):  # noqa: C901
        """Handles exporting the current recording (from Explorer tab) to NWB."""
        log.debug("Export to NWB action triggered.")
        if getattr(self, "_nwb_export_worker", None) is not None and self._nwb_export_worker.isRunning():
            log.warning("NWB export already in progress.")
            return
        if not hasattr(self, "explorer_tab") or not self.explorer_tab:
            log.error("Cannot export: Explorer tab not found.")
            QtWidgets.QMessageBox.critical(self, "Internal Error", "Explorer tab is missing. Cannot export.")
            return

        current_recording = self.explorer_tab.get_current_recording()
        if not current_recording:
            log.warning("Export requested but no recording loaded in Explorer tab.")
            QtWidgets.QMessageBox.warning(self, "Export Error", "No recording data loaded in Explorer tab to export.")
            return

        log.debug(f"Preparing to export recording from: {current_recording.source_file.name}")

        # Suggest Filename & Get Save Location (using QSettings)
        default_filename = current_recording.source_file.with_suffix(".nwb").name.replace("::", "_")
        last_export_dir = self.settings.value(
            "lastExportDirectory", str(current_recording.source_file.parent), type=str
        )
        default_save_path = str(Path(last_export_dir) / default_filename)

        output_filepath_str, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save NWB File", dir=default_save_path, filter="NWB Files (*.nwb)"
        )

        if not output_filepath_str:
            log.debug("NWB export cancelled by user.")
            self.status_bar.showMessage("NWB export cancelled.", 3000)
            return

        output_filepath = Path(output_filepath_str)
        # Save the chosen directory for next time
        self.settings.setValue("lastExportDirectory", str(output_filepath.parent))

        # Show Metadata Dialog (pre-filled from current_recording)
        dialog = NwbMetadataDialog(recording=current_recording, parent=self)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            nwb_metadata = dialog.get_metadata()
            if nwb_metadata is None:  # Validation failed in dialog
                log.error("Metadata dialog accepted but returned None (validation failed).")
                self.status_bar.showMessage("Metadata validation failed.", 3000)
                return
            log.debug(f"NWB metadata collected: {nwb_metadata}")
        else:
            log.debug("NWB export cancelled during metadata input.")
            self.status_bar.showMessage("NWB export cancelled.", 3000)
            return

        # Perform Export asynchronously via NwbExportWorker so HDF5 writes do not freeze the GUI
        from .analysis_worker import NwbExportWorker

        self.status_bar.showMessage(f"Exporting NWB to '{output_filepath.name}'...")
        self.export_nwb_action.setEnabled(False)
        raw_saved = getattr(self, "saved_analysis_results", None)
        saved_results = None
        if isinstance(raw_saved, list) and raw_saved:
            from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

            filtered = NWBExporter._filter_analysis_rows_for_recording(current_recording, list(raw_saved))
            saved_results = [dict(r) for r in filtered if isinstance(r, dict)] or None
        self._nwb_export_worker = NwbExportWorker(
            exporter=self.nwb_exporter,
            recording=current_recording,
            output_filepath=output_filepath,
            nwb_metadata=nwb_metadata,
            parent=self,
            analysis_results=saved_results,
        )

        def _on_nwb_done(written_path: str) -> None:
            self._update_menu_state()
            self.status_bar.showMessage(f"Export successful: {Path(written_path).name}", 5000)
            QtWidgets.QMessageBox.information(self, "Export Successful", f"Data successfully saved to:\n{written_path}")

        def _on_nwb_err(err_msg: str) -> None:
            self._update_menu_state()
            short_msg = err_msg.strip().splitlines()[-1] if err_msg else "Unknown error"
            self.status_bar.showMessage(f"NWB Export failed: {short_msg}", 5000)
            QtWidgets.QMessageBox.critical(self, "NWB Export Error", f"Failed to export NWB file:\n{short_msg}")

        self._nwb_export_worker.export_finished.connect(_on_nwb_done)
        self._nwb_export_worker.export_error.connect(_on_nwb_err)
        self._nwb_export_worker.start()

    # ^ ^ ^ (Keep methods from previous answer here) ^ ^ ^

    # =========================================================================
    # Window State and Close Event
    # =========================================================================

    def _restore_window_state(self):
        """Restore window geometry, state, and user preferences."""
        log.debug("Restoring window state and preferences...")

        # Get current screen available geometry
        screen = QtWidgets.QApplication.primaryScreen()
        available_geometry = screen.availableGeometry() if screen else None

        # Restore window geometry if available
        if self.settings.contains("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))
            log.debug("Restored window geometry.")

            # Validate restored geometry fits on current screen
            if available_geometry:
                current_geometry = self.geometry()
                # Check if window is mostly off-screen
                visible_width = min(current_geometry.right(), available_geometry.right()) - max(
                    current_geometry.left(), available_geometry.left()
                )
                visible_height = min(current_geometry.bottom(), available_geometry.bottom()) - max(
                    current_geometry.top(), available_geometry.top()
                )

                # If less than 50% visible, reset to fit screen
                if visible_width < current_geometry.width() * 0.5 or visible_height < current_geometry.height() * 0.5:
                    log.warning("Restored geometry doesn't fit current screen. Adjusting...")
                    # Resize to fit available screen (70% of screen)
                    new_width = min(current_geometry.width(), int(available_geometry.width() * 0.8))
                    new_height = min(current_geometry.height(), int(available_geometry.height() * 0.8))
                    self.resize(new_width, new_height)
                    # Move to visible area
                    self.move(
                        available_geometry.left() + (available_geometry.width() - new_width) // 2,
                        available_geometry.top() + (available_geometry.height() - new_height) // 2,
                    )
                    log.debug(f"Adjusted window size to {new_width}x{new_height}")

        # Restore window state if available
        if self.settings.contains("windowState"):
            self.restoreState(self.settings.value("windowState"))
            log.debug("Restored window state.")

        # Theme preference restoration removed - preserving original UI appearance

    def closeEvent(self, event: QtGui.QCloseEvent):  # noqa: C901
        """Handles the main window close event, saving state."""
        log.debug("Close event received. Cleaning up and saving state...")
        self._is_closing = True
        if hasattr(self, "_session_restore_timer") and self._session_restore_timer is not None:
            self._session_restore_timer.stop()
        if hasattr(self, "_autosave_timer") and self._autosave_timer is not None:
            self._autosave_timer.stop()
        for worker_attr in ("_nwb_export_worker", "_manual_version_checker"):
            worker = getattr(self, worker_attr, None)
            if worker is not None and worker.isRunning():
                for sig_name in ("export_finished", "export_error", "update_available", "finished"):
                    sig = getattr(worker, sig_name, None)
                    if sig is not None:
                        try:
                            sig.disconnect()
                        except (TypeError, RuntimeError):
                            pass
                worker.wait(5000 if worker_attr == "_nwb_export_worker" else 1000)
        if hasattr(self, "_demo_banner") and hasattr(self._demo_banner, "cleanup"):
            try:
                self._demo_banner.cleanup()
            except Exception as exc:
                log.warning("Error during DemoDownloadBanner cleanup: %s", exc)
        if hasattr(self, "exporter_tab") and hasattr(self.exporter_tab, "cleanup"):
            try:
                self.exporter_tab.cleanup()
            except Exception as exc:
                log.warning("Error during ExporterTab cleanup: %s", exc)
        try:
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                self.session_manager.current_recording_changed.disconnect(self._on_current_recording_changed)
        except (TypeError, RuntimeError):
            pass

        # --- Cleanup Background Data Loader ---
        if hasattr(self, "data_loader_thread") and self.data_loader_thread:
            log.debug("Stopping background data loader thread...")
            try:
                # Disconnect signals to prevent any pending operations
                if hasattr(self, "data_loader") and self.data_loader:
                    import warnings

                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", RuntimeWarning)
                        for sig in (
                            self.data_loader.data_ready,
                            self.data_loader.data_error,
                            self.data_loader.loading_started,
                            self.data_loader.loading_progress,
                        ):
                            try:
                                sig.disconnect()
                            except (TypeError, RuntimeError):
                                pass

                # Request thread to quit
                self.data_loader_thread.quit()

                # Wait for thread to finish (with timeout)
                if not self.data_loader_thread.wait(3000):  # 3 second timeout
                    log.warning("Data loader thread did not finish within timeout. Terminating...")
                    self.data_loader_thread.terminate()
                    self.data_loader_thread.wait(1000)  # Wait 1 more second after terminate

                log.debug("Background data loader thread cleanup complete.")
            except Exception as e:
                log.warning(f"Error during data loader thread cleanup: {e}")

        # --- Call cleanup on tabs if they exist ---
        if hasattr(self, "explorer_tab") and hasattr(
            self.explorer_tab, "cleanup"
        ):  # Define cleanup() in ExplorerTab if needed
            try:
                log.debug("Calling cleanup for ExplorerTab...")
                self.explorer_tab.cleanup()
            except Exception as e:
                log.warning(f"Error during ExplorerTab cleanup: {e}")

        if hasattr(self, "analyser_tab") and hasattr(self.analyser_tab, "cleanup"):
            try:
                log.debug("Calling cleanup for AnalyserTab...")
                self.analyser_tab.cleanup()
            except Exception as e:
                log.warning(f"Error during AnalyserTab cleanup: {e}")
        # Clear graphics layout explicitly before closing
        if (
            hasattr(self, "explorer_tab")
            and hasattr(self.explorer_tab, "graphics_layout_widget")
            and self.explorer_tab.graphics_layout_widget
        ):
            try:
                self.explorer_tab.graphics_layout_widget.clear()
                log.debug("Cleared explorer tab graphics.")
            except Exception as e:
                log.warning(f"Error clearing graphics layout during close: {e}")
        # --- Save QSettings (geometry / window state) ---
        try:
            log.debug("Saving window geometry and state...")
            self.settings.setValue("geometry", self.saveGeometry())
            self.settings.setValue("windowState", self.saveState())
            self.settings.sync()
            log.debug("Saved window geometry and state.")
        except Exception as e:
            log.warning(f"Could not save settings on close: {e}")

        # --- Persist session state to ~/.synaptipy/session.json ---
        try:
            active_tab = self.tab_widget.currentIndex() if hasattr(self, "tab_widget") else 0
            self.session_manager.save_session(active_tab_index=active_tab)
            log.debug("Session state persisted to disk.")
        except Exception as e:
            log.warning(f"Could not persist session on close: {e}")

        from synaptipy.application.gui.widgets.plot_canvas import SynaptipyPlotCanvas

        SynaptipyPlotCanvas.retain_widget_for_macos_offscreen(self)
        log.debug("Accepting close event.")
        event.accept()

    def _offer_session_restore(self) -> None:  # noqa: C901
        """Prompt the user to restore a previous session from ``~/.synaptipy/session.json``.

        Called once via a single-shot QTimer after all tabs are fully
        initialized so the window is visible before the dialog appears.
        Does nothing if no valid session file is found.
        """
        if getattr(self, "_is_closing", False):
            return
        try:
            session = self.session_manager.load_session()
        except Exception as exc:
            log.warning("Could not check session file: %s", exc)
            return

        if not session:
            return

        file_paths: List[Path] = session.get("file_paths", [])
        if not file_paths:
            # No files to restore - still apply settings silently.
            try:
                self.session_manager.apply_session(session)
            except Exception:
                pass
            return

        reply = QtWidgets.QMessageBox.question(
            self,
            "Restore Previous Session?",
            f"A previous session was found with {len(file_paths)} file(s) loaded.\n" "Would you like to restore it?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.Yes,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            log.debug("_offer_session_restore: user declined restore.")
            return

        # Apply settings (LJP, performance) first.
        try:
            self.session_manager.apply_session(session)
        except Exception as exc:
            log.warning("Could not apply session settings: %s", exc)

        # Load the active file from the saved index; session context is restored via SessionManager.
        raw_index = session.get("current_file_index", 0)
        current_index = raw_index if isinstance(raw_index, int) else 0
        idx = current_index if 0 <= current_index < len(file_paths) else 0
        target_file = file_paths[idx]

        log.info(
            "_offer_session_restore: restoring %d file(s), starting from index %d.",
            len(file_paths),
            idx,
        )
        self._load_in_explorer(
            target_file,
            file_paths,
            idx,
            lazy_load=False,
        )

        # Restore active tab after a short delay (file loading is async).
        active_tab = session.get("active_tab_index", 0)
        if hasattr(self, "tab_widget") and 0 <= active_tab < self.tab_widget.count():
            QtCore.QTimer.singleShot(
                500,
                lambda: self.tab_widget.setCurrentIndex(active_tab),
            )

    def _setup_autosave_timer(self):
        """Setup auto-save timer for session state (idempotent)."""
        existing = getattr(self, "_autosave_timer", None)
        if existing is not None:
            if not existing.isActive():
                existing.start(5 * 60 * 1000)
            return
        self._autosave_timer = QtCore.QTimer(self)
        self._autosave_timer.timeout.connect(self._autosave_session)
        # Auto-save every 5 minutes
        self._autosave_timer.start(5 * 60 * 1000)
        log.debug("Auto-save timer started (5 minutes interval)")

    def _autosave_session(self):
        """Auto-save session state to disk (MEDIUM-12)."""
        try:
            active_tab = self.tab_widget.currentIndex() if hasattr(self, "tab_widget") else 0
            self.session_manager.save_session(active_tab_index=active_tab)
            log.debug("Auto-saved session state")
        except Exception as e:
            log.warning(f"Auto-save failed: {e}")

    # --- ADDED: Method to store analysis results ---
    def add_saved_result(self, result_data: Dict[str, Any]):
        """Appends a dictionary containing analysis results to the central list."""
        if not isinstance(result_data, dict):
            log.error(f"Attempted to add non-dict result: {type(result_data)}")
            return

        # Add a timestamp for when the result was saved
        result_data["timestamp_saved"] = datetime.now(timezone.utc).isoformat()

        self.saved_analysis_results.append(result_data)
        if hasattr(self, "exporter_tab") and self.exporter_tab is not None:
            try:
                self.exporter_tab.populate_saved_results()
            except Exception as exc:
                log.debug(f"Could not auto-refresh ExporterTab results: {exc}")
        log.debug(
            f"Saved analysis result ({result_data.get('analysis_type', '?')} from "
            f"{result_data.get('source_file_name', '?')}). Total saved: {len(self.saved_analysis_results)}"
        )
        # Optional: Update status bar or emit signal
        self.status_bar.showMessage(
            f"Result saved ({result_data.get('analysis_type', '?')}). Total: {len(self.saved_analysis_results)}", 3000
        )

    def add_saved_results_bulk(self, results_list: List[Dict[str, Any]]) -> None:
        """Append multiple analysis result dictionaries and refresh ExporterTab once."""
        if not results_list:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        added = 0
        for item in results_list:
            if not isinstance(item, dict):
                continue
            item.setdefault("timestamp_saved", now_iso)
            self.saved_analysis_results.append(item)
            added += 1
        if added == 0:
            return
        if hasattr(self, "exporter_tab") and self.exporter_tab is not None:
            try:
                self.exporter_tab.populate_saved_results()
            except Exception as exc:
                log.debug(f"Could not auto-refresh ExporterTab results after bulk save: {exc}")
        self.status_bar.showMessage(f"Saved {added} batch results. Total: {len(self.saved_analysis_results)}", 3000)
        # Example signal (define in class header if needed):
        # self.analysis_results_updated.emit(self.saved_analysis_results)

    # --- END ADDED ---

    # Theme toggle methods removed - preserving original UI appearance

    # Plot refresh method removed - preserving original UI appearance
