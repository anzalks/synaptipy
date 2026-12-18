# src/synaptipy/application/gui/preferences_dialog.py
# -*- coding: utf-8 -*-
"""
Preferences Dialog for synaptipy.

Provides a unified preferences interface for scroll direction, theme,
plugin, and performance settings.
"""

import logging
import multiprocessing
from typing import Any, Dict, Optional

from PySide6 import QtCore, QtWidgets

from synaptipy.application.headless.settings import write_headless_settings
from synaptipy.application.session_manager import SessionManager
from synaptipy.shared.constants import APP_NAME, SETTINGS_SECTION
from synaptipy.shared.scroll_settings import (
    ScrollDirection,
    get_scroll_direction,
    set_scroll_direction,
)
from synaptipy.shared.theme_manager import (
    ThemeMode,
    apply_theme,
    get_theme_mode,
    set_theme_mode,
    style_as_subdued,
)

log = logging.getLogger(__name__)


def _mirror_headless_preferences(
    enable_plugins: bool,
    performance: Dict[str, Any],
    *,
    allow_unsafe_pickle_files: bool = False,
    mcp_allowed_dirs: str = "",
) -> None:
    """Mirror plugin, security, MCP directory, and performance preferences to Qt-free headless settings."""
    try:
        write_headless_settings(
            {
                "enable_plugins": bool(enable_plugins),
                "allow_unsafe_pickle_files": bool(allow_unsafe_pickle_files),
                "mcp_allowed_dirs": str(mcp_allowed_dirs or "").strip(),
                "performance": dict(performance),
            }
        )
    except (OSError, TypeError, ValueError) as exc:
        log.debug("Could not mirror preferences to headless settings: %s", exc)


class PreferencesDialog(QtWidgets.QDialog):
    """
    Application preferences dialog.

    Contains settings for:
    - Scroll behavior (Natural/Inverted/System)
    - Theme appearance (Light/Dark/System)
    - Extensions (custom plugins)
    """

    # Emitted when the user saves/applies a changed plugin-enable state.
    # The bool argument is the new value (True = plugins enabled).
    sigPluginsToggled = QtCore.Signal(bool)

    # Emitted when performance settings are saved.
    # The dict contains 'max_cpu_cores' (int) and 'max_ram_allocation_gb' (float).
    sigPerformanceChanged = QtCore.Signal(dict)

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle("Preferences")
        self.setMinimumWidth(450)
        self.setMinimumHeight(350)

        self._settings = QtCore.QSettings(APP_NAME, SETTINGS_SECTION)

        # Store original values for cancel
        self._original_scroll_direction = get_scroll_direction()
        self._original_theme_mode = get_theme_mode()
        self._original_enable_plugins = self._settings.value("enable_plugins", True, type=bool)
        self._original_allow_pickle = self._settings.value("allow_unsafe_pickle_files", False, type=bool)
        self._original_mcp_dirs = str(self._settings.value("mcp_allowed_dirs", "", type=str) or "")
        fallback_opengl = self._settings.value("performance/enable_opengl_experimental", False, type=bool)
        self._original_opengl = bool(
            SessionManager().global_settings.get("enable_opengl_experimental", fallback_opengl)
        )
        self._cpu_count = multiprocessing.cpu_count()

        self._setup_ui()
        self._load_current_settings()

    def _setup_ui(self):
        """Set up the dialog UI."""
        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setSpacing(15)

        # Tab widget for different settings categories
        self.tab_widget = QtWidgets.QTabWidget()
        main_layout.addWidget(self.tab_widget)

        # General tab (scroll + appearance)
        self._create_general_tab()

        # Performance tab
        self._create_performance_tab()

        # Button box
        button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
            | QtWidgets.QDialogButtonBox.StandardButton.Apply
            | QtWidgets.QDialogButtonBox.StandardButton.RestoreDefaults
        )
        button_box.accepted.connect(self._on_accepted)
        button_box.rejected.connect(self._on_rejected)
        apply_btn = button_box.button(QtWidgets.QDialogButtonBox.StandardButton.Apply)
        apply_btn.clicked.connect(self._apply_settings)
        reset_btn = button_box.button(QtWidgets.QDialogButtonBox.StandardButton.RestoreDefaults)
        reset_btn.clicked.connect(self._reset_to_defaults)
        main_layout.addWidget(button_box)

    def _create_general_tab(self):
        """Create the General settings tab."""
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.setSpacing(20)

        # --- Scroll Settings Group ---
        scroll_group = QtWidgets.QGroupBox("Scroll Behavior")
        scroll_layout = QtWidgets.QVBoxLayout(scroll_group)

        scroll_description = QtWidgets.QLabel("Controls how mouse wheel and trackpad scrolling affects the view.")
        scroll_description.setWordWrap(True)
        style_as_subdued(scroll_description)
        scroll_layout.addWidget(scroll_description)

        # Radio buttons for scroll direction
        self.scroll_natural_radio = QtWidgets.QRadioButton("Natural")
        self.scroll_natural_radio.setToolTip("Content moves in the same direction as your fingers (macOS-style)")
        natural_desc = QtWidgets.QLabel("Content moves in the same direction as your fingers")
        style_as_subdued(natural_desc)
        natural_desc.setContentsMargins(20, 0, 0, 0)

        self.scroll_inverted_radio = QtWidgets.QRadioButton("Inverted")
        self.scroll_inverted_radio.setToolTip("Traditional mouse wheel behavior (scroll up = content goes down)")
        inverted_desc = QtWidgets.QLabel("Traditional scrolling (scroll up = content goes down)")
        style_as_subdued(inverted_desc)
        inverted_desc.setContentsMargins(20, 0, 0, 0)

        self.scroll_system_radio = QtWidgets.QRadioButton("System")
        self.scroll_system_radio.setToolTip("Follow your operating system's scroll direction setting")
        system_desc = QtWidgets.QLabel("Follow operating system setting")
        style_as_subdued(system_desc)
        system_desc.setContentsMargins(20, 0, 0, 0)

        scroll_layout.addWidget(self.scroll_natural_radio)
        scroll_layout.addWidget(natural_desc)
        scroll_layout.addWidget(self.scroll_inverted_radio)
        scroll_layout.addWidget(inverted_desc)
        scroll_layout.addWidget(self.scroll_system_radio)
        scroll_layout.addWidget(system_desc)

        layout.addWidget(scroll_group)

        # --- Appearance Settings Group ---
        appearance_group = QtWidgets.QGroupBox("Appearance")
        appearance_layout = QtWidgets.QVBoxLayout(appearance_group)

        appearance_description = QtWidgets.QLabel("Application color theme.")
        appearance_description.setWordWrap(True)
        style_as_subdued(appearance_description)
        appearance_layout.addWidget(appearance_description)

        # Radio buttons for theme
        self.theme_light_radio = QtWidgets.QRadioButton("Light")
        self.theme_light_radio.setToolTip("Light color scheme")
        self.theme_light_radio.toggled.connect(self._on_theme_preview)

        self.theme_dark_radio = QtWidgets.QRadioButton("Dark")
        self.theme_dark_radio.setToolTip("Dark color scheme")
        self.theme_dark_radio.toggled.connect(self._on_theme_preview)

        self.theme_system_radio = QtWidgets.QRadioButton("System")
        self.theme_system_radio.setToolTip("Follow operating system theme")
        self.theme_system_radio.toggled.connect(self._on_theme_preview)

        theme_buttons_layout = QtWidgets.QHBoxLayout()
        theme_buttons_layout.addWidget(self.theme_light_radio)
        theme_buttons_layout.addWidget(self.theme_dark_radio)
        theme_buttons_layout.addWidget(self.theme_system_radio)
        theme_buttons_layout.addStretch()

        appearance_layout.addLayout(theme_buttons_layout)

        layout.addWidget(appearance_group)

        # --- Extensions / Plugins Settings Group ---
        plugins_group = QtWidgets.QGroupBox("Extensions")
        plugins_layout = QtWidgets.QVBoxLayout(plugins_group)

        plugins_description = QtWidgets.QLabel(
            "Custom plugins are loaded from <b>~/.synaptipy/plugins/</b> at startup. "
            "Use <b>Help → Download Example Plugins…</b> to install the optional examples."
        )
        plugins_description.setWordWrap(True)
        style_as_subdued(plugins_description)
        plugins_layout.addWidget(plugins_description)

        self.enable_plugins_checkbox = QtWidgets.QCheckBox("Enable Custom Plugins")
        self.enable_plugins_checkbox.setToolTip(
            "When checked, Synaptipy loads Python plugins from your user plugin directory."
        )
        plugins_layout.addWidget(self.enable_plugins_checkbox)

        self.allow_pickle_checkbox = QtWidgets.QCheckBox(
            "Allow Pickle (.pkl / .pickle) Recording Files (Trusted Sources Only)"
        )
        self.allow_pickle_checkbox.setToolTip(
            "Disabled by default for security: Python pickle files can execute arbitrary code when opened. "
            "Enable only when loading trusted local Neo PickleIO recordings."
        )
        plugins_layout.addWidget(self.allow_pickle_checkbox)

        mcp_dirs_label = QtWidgets.QLabel(
            "Extra MCP Allowed Folders (optional, semicolon-separated; "
            "active recording folders are allowed automatically):"
        )
        mcp_dirs_label.setWordWrap(True)
        style_as_subdued(mcp_dirs_label)
        plugins_layout.addWidget(mcp_dirs_label)

        mcp_dirs_row = QtWidgets.QHBoxLayout()
        self.mcp_allowed_dirs_edit = QtWidgets.QLineEdit()
        self.mcp_allowed_dirs_edit.setPlaceholderText("Leave blank for automatic recording-folder permissions")
        self.mcp_allowed_dirs_edit.setToolTip(
            "Additional directories that synaptipy-mcp may access without passing --allowed-dir each time."
        )
        self.mcp_add_dir_btn = QtWidgets.QPushButton("Add Folder...")
        self.mcp_add_dir_btn.clicked.connect(self._on_add_mcp_allowed_dir)
        mcp_dirs_row.addWidget(self.mcp_allowed_dirs_edit, 1)
        mcp_dirs_row.addWidget(self.mcp_add_dir_btn)
        plugins_layout.addLayout(mcp_dirs_row)

        layout.addWidget(plugins_group)

        # Spacer
        layout.addStretch()

        self.tab_widget.addTab(tab, "General")

    def _create_performance_tab(self) -> None:
        """Create the Performance settings tab (CPU cores and RAM allocation)."""
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.setSpacing(20)

        # --- CPU Group ---
        cpu_group = QtWidgets.QGroupBox("Parallel Processing")
        cpu_layout = QtWidgets.QFormLayout(cpu_group)

        cpu_desc = QtWidgets.QLabel(
            "Number of CPU cores used for batch analysis. "
            f"This machine has {self._cpu_count} logical core(s). "
            "Set to 1 to disable parallelism (safer for debugging)."
        )
        cpu_desc.setWordWrap(True)
        style_as_subdued(cpu_desc)
        cpu_layout.addRow(cpu_desc)

        self.cpu_cores_spinbox = QtWidgets.QSpinBox()
        self.cpu_cores_spinbox.setMinimum(1)
        self.cpu_cores_spinbox.setMaximum(max(1, self._cpu_count))
        self.cpu_cores_spinbox.setSuffix(f" / {self._cpu_count}")
        self.cpu_cores_spinbox.setToolTip("Max CPU cores for parallel batch analysis")
        cpu_layout.addRow("Max CPU cores:", self.cpu_cores_spinbox)

        self.parallelize_sweeps_checkbox = QtWidgets.QCheckBox("Parallelize individual sweeps within recordings")
        self.parallelize_sweeps_checkbox.setToolTip(
            "When Max CPU cores > 1, distribute per-trial tasks across sweep chunks on single or few recordings"
        )
        cpu_layout.addRow("", self.parallelize_sweeps_checkbox)

        self.random_seed_spinbox = QtWidgets.QSpinBox()
        self.random_seed_spinbox.setMinimum(-1)
        self.random_seed_spinbox.setMaximum(2147483647)
        self.random_seed_spinbox.setSpecialValueText("Unseeded (None)")
        self.random_seed_spinbox.setToolTip(
            "Optional base seed propagated per (recording, sweep) for custom stochastic plugins (-1 = None)"
        )
        cpu_layout.addRow("Random seed (optional):", self.random_seed_spinbox)
        layout.addWidget(cpu_group)

        # --- RAM Group ---
        ram_group = QtWidgets.QGroupBox("Memory")
        ram_layout = QtWidgets.QFormLayout(ram_group)

        ram_desc = QtWidgets.QLabel(
            "Approximate RAM ceiling for batch analysis. "
            "The engine calls gc.collect() after each file regardless of this setting."
        )
        ram_desc.setWordWrap(True)
        style_as_subdued(ram_desc)
        ram_layout.addRow(ram_desc)

        self.ram_spinbox = QtWidgets.QDoubleSpinBox()
        self.ram_spinbox.setMinimum(0.5)
        self.ram_spinbox.setMaximum(512.0)
        self.ram_spinbox.setDecimals(1)
        self.ram_spinbox.setSingleStep(0.5)
        self.ram_spinbox.setSuffix(" GB")
        self.ram_spinbox.setToolTip("Target maximum RAM for batch analysis (informational; enforced via gc)")
        ram_layout.addRow("Max RAM allocation:", self.ram_spinbox)
        layout.addWidget(ram_group)

        # --- Hardware Acceleration Group ---
        gpu_group = QtWidgets.QGroupBox("Rendering")
        gpu_layout = QtWidgets.QVBoxLayout(gpu_group)

        import sys as _sys

        macos_note = (
            " On macOS, Apple has deprecated system OpenGL drivers; keeping Software Rendering "
            "(unchecked) is strongly recommended to avoid frame-rate stalls."
            if _sys.platform == "darwin"
            else ""
        )
        gpu_desc = QtWidgets.QLabel(
            "Synaptipy supports experimental hardware acceleration via OpenGL. If you experience application "
            "crashes, graphical glitches, or are running on Linux/headless environments, disable this." + macos_note
        )
        gpu_desc.setWordWrap(True)
        style_as_subdued(gpu_desc)
        gpu_layout.addWidget(gpu_desc)

        self.enable_opengl_checkbox = QtWidgets.QCheckBox("Enable Hardware Acceleration (OpenGL) - Experimental")
        self.enable_opengl_checkbox.setToolTip(
            "Requires application restart to take effect."
            + (" Software rendering (QPainter) is recommended on macOS." if _sys.platform == "darwin" else "")
        )
        gpu_layout.addWidget(self.enable_opengl_checkbox)

        layout.addWidget(gpu_group)

        layout.addStretch()
        self.tab_widget.addTab(tab, "Performance")

    def _load_current_settings(self):
        """Load current settings into the UI."""
        # Scroll direction
        current_scroll = get_scroll_direction()
        if current_scroll == ScrollDirection.NATURAL:
            self.scroll_natural_radio.setChecked(True)
        elif current_scroll == ScrollDirection.INVERTED:
            self.scroll_inverted_radio.setChecked(True)
        else:
            self.scroll_system_radio.setChecked(True)

        # Theme - block signals to prevent spurious theme preview on dialog open
        current_theme = get_theme_mode()
        for _radio in (self.theme_light_radio, self.theme_dark_radio, self.theme_system_radio):
            _radio.blockSignals(True)
        if current_theme == ThemeMode.LIGHT:
            self.theme_light_radio.setChecked(True)
        elif current_theme == ThemeMode.DARK:
            self.theme_dark_radio.setChecked(True)
        else:
            self.theme_system_radio.setChecked(True)
        for _radio in (self.theme_light_radio, self.theme_dark_radio, self.theme_system_radio):
            _radio.blockSignals(False)

        # Plugins, pickle safety, and MCP directory settings
        self.enable_plugins_checkbox.setChecked(self._settings.value("enable_plugins", True, type=bool))
        self.allow_pickle_checkbox.setChecked(self._settings.value("allow_unsafe_pickle_files", False, type=bool))
        self.mcp_allowed_dirs_edit.setText(str(self._settings.value("mcp_allowed_dirs", "", type=str) or ""))

        # Performance settings
        saved_cores = self._settings.value("performance/max_cpu_cores", 1, type=int)
        self.cpu_cores_spinbox.setValue(max(1, min(saved_cores, self._cpu_count)))
        saved_ram = self._settings.value("performance/max_ram_allocation_gb", 4.0, type=float)
        self.ram_spinbox.setValue(max(0.5, saved_ram))
        saved_swp = self._settings.value("performance/parallelize_sweeps", False, type=bool)
        self.parallelize_sweeps_checkbox.setChecked(bool(saved_swp))
        saved_seed = self._settings.value("performance/random_seed", -1, type=int)
        self.random_seed_spinbox.setValue(max(-1, int(saved_seed)))

        # OpenGL toggle (read from SessionManager with QSettings fallback)
        fallback_opengl = self._settings.value("performance/enable_opengl_experimental", False, type=bool)
        global_settings = SessionManager().global_settings
        self.enable_opengl_checkbox.setChecked(bool(global_settings.get("enable_opengl_experimental", fallback_opengl)))

    def _get_selected_scroll_direction(self) -> ScrollDirection:
        """Get the currently selected scroll direction."""
        if self.scroll_natural_radio.isChecked():
            return ScrollDirection.NATURAL
        elif self.scroll_inverted_radio.isChecked():
            return ScrollDirection.INVERTED
        else:
            return ScrollDirection.SYSTEM

    def _get_selected_theme_mode(self) -> ThemeMode:
        """Get the currently selected theme mode."""
        if self.theme_light_radio.isChecked():
            return ThemeMode.LIGHT
        elif self.theme_dark_radio.isChecked():
            return ThemeMode.DARK
        else:
            return ThemeMode.SYSTEM

    def _on_add_mcp_allowed_dir(self) -> None:
        """Append a user-selected folder to the optional MCP allowed directories field."""
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, "Select Allowed MCP Folder")
        if not chosen:
            return
        current = self.mcp_allowed_dirs_edit.text().strip()
        parts = [p.strip() for p in current.split(";") if p.strip()] if current else []
        if chosen not in parts:
            parts.append(chosen)
        self.mcp_allowed_dirs_edit.setText("; ".join(parts))

    def _on_theme_preview(self, checked: bool):
        """Preview theme changes in real-time."""
        if not checked:
            return

        # Apply the selected theme immediately for preview
        selected_theme = self._get_selected_theme_mode()
        apply_theme(selected_theme, preview=True)

    def _apply_settings(self):
        """Apply current settings without closing dialog."""
        # Save scroll direction
        new_scroll = self._get_selected_scroll_direction()
        set_scroll_direction(new_scroll)
        log.debug(f"Applied scroll direction: {new_scroll.value}")

        # Save theme mode and apply when modified or previewed
        from synaptipy.shared.theme_manager import is_theme_preview_active

        new_theme = self._get_selected_theme_mode()
        theme_dirty = (new_theme != self._original_theme_mode) or is_theme_preview_active()
        set_theme_mode(new_theme, emit_signal=False)
        if theme_dirty:
            apply_theme(new_theme)
            log.debug(f"Applied theme mode: {new_theme.value}")

        # Save plugins, pickle safety, and MCP directory preferences
        plugins_enabled = self.enable_plugins_checkbox.isChecked()
        allow_pickle = self.allow_pickle_checkbox.isChecked()
        mcp_dirs_text = self.mcp_allowed_dirs_edit.text().strip()
        plugins_changed = plugins_enabled != self._original_enable_plugins
        self._settings.setValue("enable_plugins", plugins_enabled)
        self._settings.setValue("allow_unsafe_pickle_files", allow_pickle)
        self._settings.setValue("mcp_allowed_dirs", mcp_dirs_text)
        self._settings.sync()
        log.debug(f"Applied enable_plugins: {plugins_enabled} (changed={plugins_changed})")

        # Save performance settings and emit if changed
        new_cores = self.cpu_cores_spinbox.value()
        new_ram = self.ram_spinbox.value()
        new_swp = self.parallelize_sweeps_checkbox.isChecked()
        new_seed_raw = self.random_seed_spinbox.value()
        new_seed = None if new_seed_raw < 0 else int(new_seed_raw)
        old_cores = self._settings.value("performance/max_cpu_cores", 1, type=int)
        old_ram = self._settings.value("performance/max_ram_allocation_gb", 4.0, type=float)
        old_swp = self._settings.value("performance/parallelize_sweeps", False, type=bool)
        old_seed_raw = self._settings.value("performance/random_seed", -1, type=int)
        self._settings.setValue("performance/max_cpu_cores", new_cores)
        self._settings.setValue("performance/max_ram_allocation_gb", new_ram)
        self._settings.setValue("performance/parallelize_sweeps", new_swp)
        self._settings.setValue("performance/random_seed", new_seed_raw)
        perf = {
            "max_cpu_cores": new_cores,
            "max_ram_allocation_gb": new_ram,
            "parallelize_sweeps": bool(new_swp),
            "random_seed": new_seed,
        }
        _mirror_headless_preferences(
            plugins_enabled,
            perf,
            allow_unsafe_pickle_files=allow_pickle,
            mcp_allowed_dirs=mcp_dirs_text,
        )
        if (
            new_cores != old_cores
            or new_ram != old_ram
            or bool(new_swp) != bool(old_swp)
            or new_seed_raw != old_seed_raw
        ):
            log.debug("Performance settings changed: %s", perf)
            self.sigPerformanceChanged.emit(perf)

        # Save OpenGL setting
        opengl_enabled = self.enable_opengl_checkbox.isChecked()
        self._settings.setValue("performance/enable_opengl_experimental", opengl_enabled)
        self._settings.sync()
        SessionManager().update_global_setting("enable_opengl_experimental", opengl_enabled)

        # Update original values (so cancel won't revert)
        self._original_scroll_direction = new_scroll
        self._original_theme_mode = new_theme
        self._original_enable_plugins = plugins_enabled
        self._original_allow_pickle = allow_pickle
        self._original_mcp_dirs = mcp_dirs_text
        self._original_opengl = opengl_enabled

        if plugins_changed:
            self.sigPluginsToggled.emit(plugins_enabled)

    def _on_accepted(self):
        """Handle OK button click."""
        self._apply_settings()
        self.accept()

    def _on_rejected(self):
        """Handle Cancel button click - revert any unapplied preview changes."""
        from synaptipy.shared.theme_manager import is_theme_preview_active

        if (self._get_selected_theme_mode() != self._original_theme_mode) or is_theme_preview_active():
            apply_theme(self._original_theme_mode)
        self.reject()

    def _reset_to_defaults(self):
        """Reset dialog controls to default values (Apply/OK commits; Cancel reverts)."""
        self.scroll_system_radio.setChecked(True)
        self.theme_system_radio.setChecked(True)
        self.enable_plugins_checkbox.setChecked(True)
        self.allow_pickle_checkbox.setChecked(False)
        self.mcp_allowed_dirs_edit.setText("")
        self.cpu_cores_spinbox.setValue(1)
        self.parallelize_sweeps_checkbox.setChecked(False)
        self.random_seed_spinbox.setValue(-1)
        self.ram_spinbox.setValue(4.0)
        self.enable_opengl_checkbox.setChecked(False)
        apply_theme(ThemeMode.SYSTEM, preview=True)
        log.debug("Reset preferences dialog controls to defaults")
