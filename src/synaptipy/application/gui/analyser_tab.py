# src/synaptipy/application/gui/analyser_tab.py
# (Keep imports: logging, pkgutil, importlib, Path, typing, PySide6, BaseAnalysisTab, ExplorerTab, Recording)
import copy
import importlib
import logging
import pkgutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Union

from PySide6 import QtCore, QtGui, QtWidgets

from synaptipy.application.session_manager import SessionManager
from synaptipy.infrastructure.file_readers import NeoAdapter
from synaptipy.shared.styling import style_button

from .analysis_tabs.base import BaseAnalysisTab, _normalize_preprocessing_slots

log = logging.getLogger(__name__)


@dataclass
class _LazyTabSlot:
    """Metadata and lazy widget state for one sub-tab in AnalyserTab."""

    analysis_name: Optional[str]
    display_name: str
    covered_names: Set[str]
    instance: Optional[BaseAnalysisTab] = None
    placeholder: Optional[QtWidgets.QWidget] = None


class _LazySubTabWidget(QtWidgets.QTabWidget):
    """QTabWidget that materializes lazy analysis sub-tabs on programmatic widget access."""

    def __init__(self, analyser: "AnalyserTab") -> None:
        """Bind the tab widget to its owning AnalyserTab."""
        super().__init__(analyser)
        self._analyser: Optional["AnalyserTab"] = analyser

    def raw_widget(self, index: int) -> Optional[QtWidgets.QWidget]:
        """Return the underlying tab widget at *index* without triggering lazy construction."""
        return super().widget(index)

    def widget(self, index: int) -> Optional[QtWidgets.QWidget]:
        """Materialize and return the analysis sub-tab at *index*."""
        if self._analyser is not None and not self._analyser._in_tab_swap:
            self._analyser._ensure_tab_materialized(index)
        return super().widget(index)

    def currentWidget(self) -> Optional[QtWidgets.QWidget]:
        """Materialize and return the currently selected analysis sub-tab."""
        if self._analyser is not None and not self._analyser._in_tab_swap:
            idx = self.currentIndex()
            if idx >= 0:
                self._analyser._ensure_tab_materialized(idx)
        return super().currentWidget()


class _LazyLoadedTabsView:
    """Sequence view over AnalyserTab slots providing O(1) len() and on-demand materialization."""

    def __init__(self, analyser: "AnalyserTab") -> None:
        """Bind the lazy sequence view to *analyser*."""
        self._analyser = analyser

    def __len__(self) -> int:
        """Return total number of registered sub-tab slots without materializing widgets."""
        return len(self._analyser._tab_slots)

    def __bool__(self) -> bool:
        """Return True when at least one sub-tab slot is registered."""
        return len(self._analyser._tab_slots) > 0

    def __getitem__(self, item: Union[int, slice]) -> Union[BaseAnalysisTab, List[BaseAnalysisTab]]:
        """Materialize only the requested slot index (or slice) and return the tab widget(s)."""
        n_slots = len(self._analyser._tab_slots)
        if isinstance(item, slice):
            indices = range(*item.indices(n_slots))
            return [tab for i in indices if (tab := self._analyser._ensure_tab_materialized(i)) is not None]
        idx = item + n_slots if item < 0 else item
        if idx < 0 or idx >= n_slots:
            raise IndexError(f"Analysis tab index {item} out of range (count={n_slots})")
        tab = self._analyser._ensure_tab_materialized(idx)
        if tab is None:
            raise IndexError(f"Analysis tab at index {item} could not be materialized")
        return tab

    def __iter__(self) -> Iterator[BaseAnalysisTab]:
        """Materialize and yield each registered BaseAnalysisTab in tab order."""
        for idx in range(len(self._analyser._tab_slots)):
            tab = self._analyser._ensure_tab_materialized(idx)
            if tab is not None:
                yield tab

    def __contains__(self, obj: object) -> bool:
        """Return True if *obj* matches an already-materialized sub-tab instance."""
        return any(slot.instance is obj for slot in self._analyser._tab_slots if slot.instance is not None)


class AnalysisSourceListWidget(QtWidgets.QTreeWidget):
    """Custom TreeWidget that accepts file drops for analysis."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setDragDropMode(QtWidgets.QAbstractItemView.DragDropMode.DropOnly)
        self.session_manager = SessionManager()  # Access singleton
        self.setHeaderHidden(True)

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QtGui.QDropEvent):
        if event.mimeData().hasUrls():
            urls = event.mimeData().urls()
            new_items = []
            current_items = self.session_manager.selected_analysis_items

            for url in urls:
                file_path = Path(url.toLocalFile())
                if file_path.is_file():
                    # Create analysis item
                    item = {"path": file_path, "target_type": "Recording", "trial_index": None}

                    # Check for duplicates
                    is_duplicate = any(
                        existing.get("path") == file_path and existing.get("target_type") == "Recording"
                        for existing in current_items
                    )
                    if not is_duplicate:
                        new_items.append(item)
                        log.debug(f"Dropped file added to analysis: {file_path.name}")

            if new_items:
                # Update SessionManager (append new items)
                updated_list = current_items + new_items
                self.session_manager.selected_analysis_items = updated_list
                event.acceptProposedAction()
            else:
                event.ignore()
        else:
            event.ignore()


class AnalyserTab(QtWidgets.QWidget):
    """Main Analyser Widget containing dynamically loaded sub-tabs."""

    # Signal to request loading a file (e.g. from Batch Dialog result)
    load_file_requested = QtCore.Signal(str)

    def __init__(self, neo_adapter: NeoAdapter, settings_ref: Optional[QtCore.QSettings] = None, parent=None):
        super().__init__(parent)
        log.debug("Initializing Main AnalyserTab (dynamic loading)")
        self.session_manager = SessionManager()
        self._neo_adapter = neo_adapter
        self._settings = settings_ref
        self._analysis_items: List[Dict[str, Any]] = []
        self._tab_slots: List[_LazyTabSlot] = []
        self._in_tab_swap: bool = False
        self._lazy_tabs_view = _LazyLoadedTabsView(self)

        # --- Global Preprocessing State ---
        self._global_preprocessing_settings: Optional[Dict[str, Any]] = None
        self._global_preprocessing_confirmed: bool = False  # Tracks if user confirmed for this session
        self._preprocessing_popup_active: bool = False  # Prevent double popups
        self._syncing_session_preprocessing: bool = False
        self._last_active_tab_ref: Optional[QtWidgets.QWidget] = None
        self._batch_dialog: Optional[QtWidgets.QDialog] = None

        # --- UI References ---
        # self.source_file_label: Optional[QtWidgets.QLabel] = None  # Replaced by list
        self.source_list_widget: Optional[QtWidgets.QListWidget] = None
        self.sub_tab_widget: Optional[QtWidgets.QTabWidget] = None
        self.central_analysis_item_combo: Optional[QtWidgets.QComboBox] = None
        self.splitter: Optional[QtWidgets.QSplitter] = None
        self.preprocessing_indicator: Optional[QtWidgets.QLabel] = None

        self._setup_ui()
        self._load_analysis_tabs()
        # Connect the signal from SessionManager
        self.session_manager.selected_analysis_items_changed.connect(self.update_analysis_sources)
        self.session_manager.preprocessing_settings_changed.connect(self._on_session_preprocessing_changed)
        from synaptipy.shared.theme_manager import get_theme_signals

        get_theme_signals().theme_changed.connect(self._on_theme_changed)
        # Initialize with current session state
        self.update_analysis_sources(self.session_manager.selected_analysis_items)

        # Analysis status window - permanently attached; never auto-shown
        from synaptipy.application.gui.widgets.log_streamer import (
            AnalysisStatusWindow,
            QtLoggingHandler,
        )

        self._log_handler = QtLoggingHandler(parent=self)
        app_logger = logging.getLogger("synaptipy")
        if app_logger.level == logging.NOTSET or app_logger.level > logging.DEBUG:
            app_logger.setLevel(logging.DEBUG)
        app_logger.addHandler(self._log_handler)
        handler_ref = self._log_handler
        self.destroyed.connect(lambda *_: app_logger.removeHandler(handler_ref))
        self.analysis_status_window = AnalysisStatusWindow(parent=self)
        self.analysis_status_window.connect_handler(self._log_handler)

    @property
    def _loaded_analysis_tabs(self) -> _LazyLoadedTabsView:
        """Return a lazy sequence view of all registered analysis sub-tabs."""
        return self._lazy_tabs_view

    @_loaded_analysis_tabs.setter
    def _loaded_analysis_tabs(self, value: List[BaseAnalysisTab]) -> None:
        """Reset or replace sub-tab slots when assigned an explicit list."""
        if not value:
            self._tab_slots = []
        else:
            self._tab_slots = [
                _LazyTabSlot(
                    analysis_name=tab.get_registry_name(),
                    display_name=tab.get_display_name(),
                    covered_names=(
                        set(tab.get_covered_analysis_names())
                        if hasattr(tab, "get_covered_analysis_names")
                        else {tab.get_registry_name()}
                    ),
                    instance=tab,
                )
                for tab in value
            ]

    @property
    def _last_active_tab(self) -> Optional[QtWidgets.QWidget]:
        """Return the last active materialized sub-tab, materializing currentIndex on demand if unset."""
        if self._last_active_tab_ref is not None:
            return self._last_active_tab_ref
        if self.sub_tab_widget is not None and self._tab_slots:
            cur_idx = self.sub_tab_widget.currentIndex()
            if 0 <= cur_idx < len(self._tab_slots):
                return self._ensure_tab_materialized(cur_idx)
        return None

    @_last_active_tab.setter
    def _last_active_tab(self, value: Optional[QtWidgets.QWidget]) -> None:
        self._last_active_tab_ref = value

    def _iter_materialized_tabs(self) -> List[BaseAnalysisTab]:
        """Return only sub-tab instances that have already been constructed."""
        return [slot.instance for slot in self._tab_slots if slot.instance is not None]

    def _slot_registry_name(self, index: int) -> Optional[str]:
        """Return the registry name for slot *index* without forcing materialization."""
        if index < 0 or index >= len(self._tab_slots):
            return None
        slot = self._tab_slots[index]
        if slot.instance is not None:
            return slot.instance.get_registry_name()
        return slot.analysis_name

    def _sync_newly_materialized_tab(self, index: int, tab_instance: BaseAnalysisTab) -> None:
        """Apply current analysis items, global preprocessing, and active controls to a freshly built sub-tab."""
        if self._analysis_items:
            tab_instance.update_state(self._analysis_items)
        if self._global_preprocessing_settings is not None and hasattr(tab_instance, "apply_global_preprocessing"):
            tab_instance.apply_global_preprocessing(copy.deepcopy(self._global_preprocessing_settings))

        if self.sub_tab_widget is not None and index == self.sub_tab_widget.currentIndex():
            if hasattr(tab_instance, "set_global_controls"):
                tab_instance.set_global_controls(self.source_list_widget, self.central_analysis_item_combo)
            if (
                self.central_analysis_item_combo is not None
                and self.central_analysis_item_combo.isEnabled()
                and self.central_analysis_item_combo.count() > 0
                and self._analysis_items
                and not getattr(self, "_pending_initial_selection", False)
            ):
                sel_idx = self.central_analysis_item_combo.currentIndex()
                if 0 <= sel_idx < len(self._analysis_items):
                    tab_instance._on_analysis_item_selected(sel_idx)
            if self._last_active_tab_ref is None:
                self._last_active_tab_ref = tab_instance

    def _find_slot_index_by_name(self, name: str) -> Optional[int]:
        """Locate the sub-tab slot index matching *name* or covering *name* via method_selector."""
        for slot_i, slot in enumerate(self._tab_slots):
            if slot.analysis_name == name or name in slot.covered_names:
                return slot_i
        return None

    def _ensure_tab_materialized(self, index: Union[int, str]) -> Optional[BaseAnalysisTab]:
        """Construct the MetadataDrivenAnalysisTab for *index* (or registry name) on first use."""
        if isinstance(index, str):
            resolved = self._find_slot_index_by_name(index)
            return self._ensure_tab_materialized(resolved) if resolved is not None else None

        if index < 0 or index >= len(self._tab_slots):
            return None
        slot = self._tab_slots[index]
        if slot.instance is not None:
            return slot.instance
        if not slot.analysis_name or self.sub_tab_widget is None:
            return None

        from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab

        tab_instance = MetadataDrivenAnalysisTab(
            analysis_name=slot.analysis_name,
            neo_adapter=self._neo_adapter,
            settings_ref=self._settings,
            parent=self,
        )
        old_placeholder = slot.placeholder
        self._in_tab_swap = True
        was_blocked = self.sub_tab_widget.blockSignals(True)
        try:
            prev_current = self.sub_tab_widget.currentIndex()
            self.sub_tab_widget.removeTab(index)
            self.sub_tab_widget.insertTab(index, tab_instance, slot.display_name)
            if prev_current >= 0:
                self.sub_tab_widget.setCurrentIndex(prev_current)
            slot.instance = tab_instance
            slot.placeholder = None
        finally:
            self.sub_tab_widget.blockSignals(was_blocked)
            self._in_tab_swap = False

        if old_placeholder is not None:
            old_placeholder.deleteLater()

        self._sync_newly_materialized_tab(index, tab_instance)
        return tab_instance

    def _ensure_all_tabs_materialized(self) -> List[BaseAnalysisTab]:
        """Materialize all registered sub-tab slots and return their BaseAnalysisTab instances."""
        return [tab for i in range(len(self._tab_slots)) if (tab := self._ensure_tab_materialized(i)) is not None]

    # --- Global Preprocessing Methods ---
    def get_global_preprocessing(self) -> Optional[Dict[str, Any]]:
        """Returns the currently active global preprocessing settings."""
        return self._global_preprocessing_settings

    def set_global_preprocessing(self, settings: Optional[Dict[str, Any]]):  # noqa: C901
        """
        Sets global preprocessing and propagates to all sub-tabs.
        Called by sub-tabs when user applies preprocessing.
        Supports multiple filters - same filter type replaces, different types accumulate.
        """
        if settings is None:
            # Clear all
            self._global_preprocessing_settings = None
            # Reset the confirmation flag so the popup can re-appear
            # if preprocessing is later re-applied from the Explorer tab
            self._global_preprocessing_confirmed = False
        elif "reference" in settings or "baseline" in settings or "filters" in settings:
            # Already in slot format - strip any 'none' entries and deep-copy
            self._global_preprocessing_settings = _normalize_preprocessing_slots(settings)
        else:
            # Single step - accumulate by type
            step_copy = copy.deepcopy(settings)
            step_type = step_copy.get("type")
            if self._global_preprocessing_settings is None:
                self._global_preprocessing_settings = {}
            else:
                self._global_preprocessing_settings = copy.deepcopy(self._global_preprocessing_settings)

            if step_type == "reference":
                if str(step_copy.get("method", "")).strip().lower() in ("none", "") or not step_copy.get(
                    "reference_file"
                ):
                    self._global_preprocessing_settings.pop("reference", None)
                else:
                    self._global_preprocessing_settings["reference"] = step_copy
            elif step_type == "baseline":
                if str(step_copy.get("method", "")).strip().lower() in ("none", ""):
                    self._global_preprocessing_settings.pop("baseline", None)
                else:
                    self._global_preprocessing_settings["baseline"] = step_copy
            elif step_type == "filter":
                filter_method = step_copy.get("method", "unknown")
                if str(filter_method).strip().lower() in ("none", ""):
                    self._global_preprocessing_settings.pop("filters", None)
                else:
                    if "filters" not in self._global_preprocessing_settings:
                        self._global_preprocessing_settings["filters"] = {}
                    # Same filter method replaces old one
                    self._global_preprocessing_settings["filters"][filter_method] = step_copy

            self._global_preprocessing_settings = _normalize_preprocessing_slots(self._global_preprocessing_settings)

        # Keep SessionManager in sync without re-entering _on_session_preprocessing_changed
        if not getattr(self, "_syncing_session_preprocessing", False):
            self._syncing_session_preprocessing = True
            try:
                self.session_manager.preprocessing_settings = copy.deepcopy(self._global_preprocessing_settings)
            finally:
                self._syncing_session_preprocessing = False

        log.debug(f"Global preprocessing set: {self._global_preprocessing_settings is not None}")

        # Update preprocessing indicator banner
        self._update_preprocessing_indicator()

        # Propagate deep-copied accumulated settings to already-materialized sub-tabs;
        # unvisited lazy tabs inherit _global_preprocessing_settings upon construction.
        for tab in self._iter_materialized_tabs():
            if hasattr(tab, "apply_global_preprocessing"):
                try:
                    tab.apply_global_preprocessing(copy.deepcopy(self._global_preprocessing_settings))
                except Exception as e:
                    log.error(f"Failed to apply global preprocessing to {tab.get_display_name()}: {e}")

    def _update_preprocessing_indicator(self):
        """Update the visual indicator banner showing active preprocessing steps."""
        if not self.preprocessing_indicator:
            return

        if not self._global_preprocessing_settings:
            self.preprocessing_indicator.setVisible(False)
            return

        # Build description of active preprocessing
        steps = []

        if "reference" in self._global_preprocessing_settings:
            ref_cfg = self._global_preprocessing_settings["reference"]
            ref_name = ref_cfg.get("reference_name") or Path(str(ref_cfg.get("reference_file", "Ref"))).name
            steps.append(f"Ref Sub: {ref_name} ({ref_cfg.get('method', 'sweep_by_sweep')})")

        if "baseline" in self._global_preprocessing_settings:
            baseline = self._global_preprocessing_settings["baseline"]
            method = baseline.get("method", "unknown")
            steps.append(f"Baseline: {method}")

        if "filters" in self._global_preprocessing_settings:
            filters = self._global_preprocessing_settings["filters"]
            for filter_method, filter_settings in filters.items():
                cutoff = filter_settings.get("cutoff", "")
                steps.append(f"Filter: {filter_method} ({cutoff} Hz)")

        if steps:
            text = "[PREPROCESSING ACTIVE] " + " | ".join(steps)
            self.preprocessing_indicator.setText(text)
            self.preprocessing_indicator.setVisible(True)
        else:
            self.preprocessing_indicator.setVisible(False)

    @QtCore.Slot(str)
    def _on_theme_changed(self, _mode: str = "") -> None:
        """Refresh theme-sensitive banner styling on live theme switch."""
        try:
            if self.preprocessing_indicator is not None:
                from synaptipy.shared.theme_manager import warning_label_stylesheet

                self.preprocessing_indicator.setStyleSheet(warning_label_stylesheet())
        except RuntimeError:
            pass

    def _show_global_preprocessing_popup(self, settings: Dict[str, Any]) -> str:
        """
        Shows popup asking user if they want to apply preprocessing globally.
        Returns 'global', 'tab_only', or 'reset'.
        """
        from PySide6.QtWidgets import QMessageBox

        # Build description of current preprocessing (slot-based or single-step)
        steps = []
        if "baseline" in settings or "filters" in settings:
            if "baseline" in settings and isinstance(settings["baseline"], dict):
                steps.append(f"Baseline: {settings['baseline'].get('method', 'unknown')}")
            if "filters" in settings and isinstance(settings["filters"], dict):
                for f_method, f_cfg in settings["filters"].items():
                    cutoff = f_cfg.get("cutoff", "") if isinstance(f_cfg, dict) else ""
                    steps.append(f"Filter: {f_method} ({cutoff} Hz)" if cutoff != "" else f"Filter: {f_method}")
            settings_desc = " | ".join(steps) if steps else "Active preprocessing pipeline"
        else:
            settings_type = settings.get("type", "unknown")
            method = settings.get("method", "unknown")
            if settings_type == "baseline":
                settings_desc = f"Baseline: {method}"
            elif settings_type == "filter":
                cutoff = settings.get("cutoff", "")
                settings_desc = f"Filter: {method} ({cutoff} Hz)"
            else:
                settings_desc = f"{settings_type}: {method}"

        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Apply Preprocessing Globally?")
        msg_box.setText(f"Preprocessing is active:\n{settings_desc}")
        msg_box.setInformativeText(
            "Do you want to apply this preprocessing to all files during analysis?\n\n"
            "This will be applied across all analysis sub-tabs."
        )

        apply_btn = msg_box.addButton("Apply Globally", QMessageBox.ButtonRole.AcceptRole)
        msg_box.addButton("This Tab Only", QMessageBox.ButtonRole.RejectRole)
        reset_btn = msg_box.addButton("Reset Preprocessing", QMessageBox.ButtonRole.DestructiveRole)

        msg_box.setDefaultButton(apply_btn)
        msg_box.exec()

        clicked = msg_box.clickedButton()
        if clicked == apply_btn:
            return "global"
        elif clicked == reset_btn:
            return "reset"
        else:
            return "tab_only"

    def showEvent(self, event):
        """Materialize the visible sub-tab on first display and check pending preprocessing confirmation."""
        super().showEvent(event)

        if self.sub_tab_widget is not None and self.sub_tab_widget.count() > 0:
            cur_idx = max(0, self.sub_tab_widget.currentIndex())
            self._ensure_tab_materialized(cur_idx)

        # Check SessionManager for preprocessing settings from Explorer
        session_preprocessing = self.session_manager.preprocessing_settings
        if session_preprocessing and not self._global_preprocessing_confirmed:
            # Defer popup to after event processing
            QtCore.QTimer.singleShot(100, self._check_preprocessing_on_enter)

    def _check_preprocessing_on_enter(self):  # noqa: C901
        """Called when entering Analyser tab to check preprocessing state."""
        if getattr(self, "_preprocessing_popup_active", False):
            return

        session_preprocessing = self.session_manager.preprocessing_settings
        if session_preprocessing and not self._global_preprocessing_confirmed:
            self._preprocessing_popup_active = True
            try:
                choice = self._show_global_preprocessing_popup(session_preprocessing)
                if choice == "global":
                    self._global_preprocessing_confirmed = True
                    self.set_global_preprocessing(session_preprocessing)
                elif choice == "reset":
                    self._global_preprocessing_settings = None
                    self._global_preprocessing_confirmed = False
                    self.session_manager.preprocessing_settings = None
                    self._update_preprocessing_indicator()
                    for tab in self._iter_materialized_tabs():
                        if hasattr(tab, "apply_global_preprocessing"):
                            tab.apply_global_preprocessing(None)
                else:
                    # This Tab Only - keep global cleared and apply only to current active sub-tab
                    self._global_preprocessing_confirmed = True
                    self._global_preprocessing_settings = None
                    self._update_preprocessing_indicator()
                    current_tab = self.sub_tab_widget.currentWidget() if self.sub_tab_widget else None
                    if current_tab and hasattr(current_tab, "apply_global_preprocessing"):
                        try:
                            current_tab.apply_global_preprocessing(copy.deepcopy(session_preprocessing), tab_only=True)
                        except TypeError:
                            current_tab.apply_global_preprocessing(copy.deepcopy(session_preprocessing))
            finally:
                self._preprocessing_popup_active = False

        # Process deferred initial selection if any
        if getattr(self, "_pending_initial_selection", False):
            log.debug("Processing deferred initial selection after preprocessing check.")
            self._pending_initial_selection = False
            if self.central_analysis_item_combo.count() > 0:
                self._on_central_item_selected(0)

    @QtCore.Slot(object)
    def _on_session_preprocessing_changed(self, settings: Optional[Dict[str, Any]]):
        """
        Handle updates to global preprocessing from SessionManager (e.g. from ExplorerTab).
        If global preprocessing is already confirmed/active, we update and propagate immediately.
        """
        if getattr(self, "_syncing_session_preprocessing", False):
            return

        if self._global_preprocessing_confirmed:
            log.debug("Session preprocessing changed. Updating active global settings.")
            self._syncing_session_preprocessing = True
            try:
                self.set_global_preprocessing(copy.deepcopy(settings) if settings is not None else None)
            finally:
                self._syncing_session_preprocessing = False
        else:
            log.debug("Session preprocessing changed (not yet confirmed globally).")

    def _setup_ui(self):
        """Setup UI with sub-tabs only. Global controls are injected into each tab's left panel."""
        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setContentsMargins(10, 8, 10, 10)
        main_layout.setSpacing(5)

        # --- Top Toolbar with Batch Analysis Button ---
        toolbar_layout = QtWidgets.QHBoxLayout()
        toolbar_layout.setContentsMargins(0, 0, 0, 5)

        # Batch Analysis Button
        self.batch_analysis_btn = QtWidgets.QPushButton("Run Batch Analysis...")
        self.batch_analysis_btn.setToolTip("Run analysis on multiple files.")
        self.batch_analysis_btn.clicked.connect(self._on_batch_analysis_clicked)
        style_button(self.batch_analysis_btn, style="primary")
        toolbar_layout.addWidget(self.batch_analysis_btn)

        # Copy Methods Button
        self.copy_methods_btn = QtWidgets.QPushButton("Copy Methods Text")
        self.copy_methods_btn.setToolTip("Copy a description of the current analysis methods to clipboard.")
        self.copy_methods_btn.clicked.connect(self._copy_methods_to_clipboard)
        style_button(self.copy_methods_btn, style="secondary")
        toolbar_layout.addWidget(self.copy_methods_btn)

        toolbar_layout.addStretch()

        # Info label showing number of files
        self.files_info_label = QtWidgets.QLabel("No files loaded")
        from synaptipy.shared.theme_manager import style_as_subdued

        style_as_subdued(self.files_info_label)
        toolbar_layout.addWidget(self.files_info_label)

        main_layout.addLayout(toolbar_layout)

        # --- Preprocessing Indicator Banner ---
        self.preprocessing_indicator = QtWidgets.QLabel()
        self.preprocessing_indicator.setWordWrap(True)
        from synaptipy.shared.theme_manager import warning_label_stylesheet

        self.preprocessing_indicator.setStyleSheet(warning_label_stylesheet())
        self.preprocessing_indicator.setVisible(False)
        main_layout.addWidget(self.preprocessing_indicator)

        # Create Global Controls widgets (they will be injected into the active tab)
        self.source_list_widget = AnalysisSourceListWidget(self)
        self.source_list_widget.setToolTip("Items added from the Explorer tab for analysis.")
        self.source_list_widget.setMinimumHeight(60)
        self.source_list_widget.setMaximumHeight(120)
        self.source_list_widget.setVisible(False)

        self.central_analysis_item_combo = QtWidgets.QComboBox(self)
        self.central_analysis_item_combo.setToolTip("Select the specific file or data item to analyze.")
        self.central_analysis_item_combo.currentIndexChanged.connect(self._on_central_item_selected)
        self.central_analysis_item_combo.setVisible(False)

        # Connect Sidebar Selection Signal (Cross-Tab Navigation)
        self.source_list_widget.currentItemChanged.connect(self._on_sidebar_selection_changed)

        # --- Sub-Tab Widget (Analysis Tabs) - Takes full width ---
        self.sub_tab_widget = _LazySubTabWidget(self)
        self.sub_tab_widget.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding
        )
        self.sub_tab_widget.setTabPosition(QtWidgets.QTabWidget.TabPosition.North)
        self.sub_tab_widget.setMovable(True)

        # Add sub_tab_widget directly to main layout
        main_layout.addWidget(self.sub_tab_widget)

        # Connect tab change signal
        self.sub_tab_widget.currentChanged.connect(self._on_tab_changed)

        self.setLayout(main_layout)
        log.debug("Main AnalyserTab UI setup complete (Global controls will be injected into tabs).")

    # _connect_explorer_signals removed as we use SessionManager now

    def _load_analysis_tabs(self):  # noqa: C901
        # ... (Dynamic loading logic remains exactly the same as the previous correct version) ...
        log.debug("Loading analysis sub-tabs...")
        # Block signals during tab loading to prevent premature currentChanged signals
        # before central_analysis_item_combo is populated
        self.sub_tab_widget.blockSignals(True)
        self._loaded_analysis_tabs = []
        analysis_pkg_path = ["synaptipy", "application", "gui", "analysis_tabs"]
        analysis_module_prefix = ".".join(analysis_pkg_path) + "."
        # --- Get NeoAdapter instance ---
        neo_adapter_instance = self._neo_adapter
        if neo_adapter_instance is None:
            log.error("Cannot load analysis tabs: NeoAdapter not available from ExplorerTab.")
            # Show error in tab area
            placeholder = QtWidgets.QLabel("Error: Core NeoAdapter missing.")
            placeholder.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.sub_tab_widget.addTab(placeholder, "Error")
            self.sub_tab_widget.blockSignals(False)  # Re-enable signals before returning
            return
        # --- END Get NeoAdapter ---
        try:
            pkg = importlib.import_module(".".join(analysis_pkg_path))
            if not hasattr(pkg, "__path__") or not pkg.__path__:
                log.error(f"No path for analysis pkg: {'.'.join(analysis_pkg_path)}")
                return
            pkg_dir = Path(pkg.__path__[0])
            log.debug(f"Scanning analysis modules in: {pkg_dir}")
            modules_found = list(pkgutil.iter_modules([str(pkg_dir)]))  # Get list first
            log.debug(f"Modules found by pkgutil: {[m.name for m in modules_found]}")

            for finder, name, ispkg in modules_found:
                log.debug(f"Processing module: name='{name}', ispkg={ispkg}")  # Log each module attempt
                if not ispkg and name not in ("base", "metadata_driven"):
                    module_name = f"{analysis_module_prefix}{name}"
                    log.debug(f"Attempting to import module: {module_name}")  # Log before import
                    try:
                        module = importlib.import_module(module_name)
                        log.debug(f"Successfully imported module: {module_name}")  # Log after import
                        found_tab = False
                        # --- UPDATED: Look for ANALYSIS_TAB_CLASS ---
                        tab_class = getattr(module, "ANALYSIS_TAB_CLASS", None)
                        if tab_class and isinstance(tab_class, type) and issubclass(tab_class, BaseAnalysisTab):
                            log.debug(f"Found analysis tab class via ANALYSIS_TAB_CLASS: {tab_class.__name__}")
                            try:
                                # --- UPDATED: Pass neo_adapter directly ---
                                tab_instance = tab_class(
                                    neo_adapter=neo_adapter_instance, settings_ref=self._settings, parent=self
                                )
                                tab_name = tab_instance.get_display_name()
                                covered = (
                                    set(tab_instance.get_covered_analysis_names())
                                    if hasattr(tab_instance, "get_covered_analysis_names")
                                    else {tab_instance.get_registry_name()}
                                )
                                self.sub_tab_widget.addTab(tab_instance, tab_name)
                                self._tab_slots.append(
                                    _LazyTabSlot(
                                        analysis_name=tab_instance.get_registry_name(),
                                        display_name=tab_name,
                                        covered_names=covered,
                                        instance=tab_instance,
                                    )
                                )
                                log.debug(f"Loaded analysis tab: '{tab_name}'")
                                found_tab = True
                            except NotImplementedError as nie:
                                log.error(f"{tab_class.__name__} missing method: {nie}")
                            except Exception as e_inst:
                                log.error(f"Failed instantiate/add tab {tab_class.__name__}: {e_inst}", exc_info=True)
                        # --- END UPDATE ---
                        if not found_tab:
                            log.warning(
                                f"No ANALYSIS_TAB_CLASS constant found or it's not a BaseAnalysisTab "
                                f"subclass in: {module_name}"
                            )
                    except ImportError as e_imp:
                        log.error(f"Failed import module '{module_name}': {e_imp}", exc_info=True)
                    except Exception as e_load:
                        log.error(f"Failed load/process module '{module_name}': {e_load}", exc_info=True)
        except ModuleNotFoundError:
            log.error(f"Could not find analysis pkg path: {'.'.join(analysis_pkg_path)}")
        except Exception as e_pkg:
            log.error(f"Failed discovery analysis tabs: {e_pkg}", exc_info=True)
        finally:
            # Re-enable signals after all tabs are loaded
            self.sub_tab_widget.blockSignals(False)
        import synaptipy.core.analysis  # noqa: F401 - side-effect: registers all built-in analyses
        from synaptipy.core.analysis.registry import AnalysisRegistry

        registered_analyses = AnalysisRegistry.list_analysis()

        # Collect all covered analysis names from loaded manual tabs
        loaded_registry_names: Set[str] = set()
        for slot in self._tab_slots:
            loaded_registry_names.update(slot.covered_names)

        # Enforce a fixed logical order for the core module tabs.
        CORE_ORDER = [
            "passive_properties",
            "single_spike",
            "firing_dynamics",
            "synaptic_events",
            "evoked_responses",
            "ion_channels",
        ]

        def _tab_sort_key(name):
            meta = AnalysisRegistry.get_metadata(name) or {}
            has_selector = "method_selector" in meta
            try:
                core_rank = CORE_ORDER.index(name)
            except ValueError:
                # Not a core module: module-level non-core tabs before leaf tabs, then alpha
                core_rank = len(CORE_ORDER) + (0 if has_selector else 1)
            return (core_rank, name)

        self.sub_tab_widget.blockSignals(True)
        try:
            for analysis_name in sorted(registered_analyses, key=_tab_sort_key):
                if analysis_name not in loaded_registry_names:
                    meta = AnalysisRegistry.get_metadata(analysis_name) or {}
                    display_name = str(meta.get("label") or analysis_name.replace("_", " ").title())
                    method_sel = meta.get("method_selector")
                    covered = {analysis_name} | (set(method_sel.values()) if isinstance(method_sel, dict) else set())
                    loaded_registry_names.update(covered)

                    placeholder = QtWidgets.QWidget(self.sub_tab_widget)
                    slot = _LazyTabSlot(
                        analysis_name=analysis_name,
                        display_name=display_name,
                        covered_names=covered,
                        instance=None,
                        placeholder=placeholder,
                    )
                    self._tab_slots.append(slot)
                    self.sub_tab_widget.addTab(placeholder, display_name)
        finally:
            self.sub_tab_widget.blockSignals(False)

        if not self._tab_slots:
            log.warning("No analysis sub-tabs loaded.")
            placeholder = QtWidgets.QLabel("No analysis modules found.")
            placeholder.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.sub_tab_widget.addTab(placeholder, "Info")
            self._last_active_tab = None
        else:
            first_slot = self._tab_slots[0]
            if first_slot.instance is not None and hasattr(first_slot.instance, "set_global_controls"):
                first_slot.instance.set_global_controls(self.source_list_widget, self.central_analysis_item_combo)
                self._last_active_tab = first_slot.instance
            else:
                self._last_active_tab = None

    def _teardown_existing_tabs(self) -> None:
        """Mark, detach, clean up, and remove all currently loaded or placeholder sub-tabs."""
        for tab in self._iter_materialized_tabs():
            tab._unmounting = True

        if self.source_list_widget is not None:
            self.source_list_widget.setParent(self)
            self.source_list_widget.setVisible(False)
        if self.central_analysis_item_combo is not None:
            self.central_analysis_item_combo.setParent(self)
            self.central_analysis_item_combo.setVisible(False)

        self._in_tab_swap = True
        self.sub_tab_widget.blockSignals(True)
        try:
            while self.sub_tab_widget.count() > 0:
                widget = self.sub_tab_widget.raw_widget(0)
                self.sub_tab_widget.removeTab(0)
                if widget is not None:
                    if hasattr(widget, "cleanup"):
                        try:
                            widget.cleanup()
                        except Exception as exc_cleanup:
                            log.debug(f"Error cleaning up tab widget during rebuild: {exc_cleanup}")
                    widget.deleteLater()
        finally:
            self.sub_tab_widget.blockSignals(False)
            self._in_tab_swap = False

        self._tab_slots = []
        self._last_active_tab = None

    def rebuild_analysis_tabs(self):
        """
        Clear and rebuild the analysis sub-tabs after a plugin reload.

        This method is called by the main window when the user toggles the
        "Enable Custom Plugins" preference so that the UI reflects the new
        registry state without requiring an application restart.
        """
        log.debug("Rebuilding analysis sub-tabs after plugin reload.")

        current_registry_name = self._slot_registry_name(self.sub_tab_widget.currentIndex())

        self._teardown_existing_tabs()

        # Rebuild from the (now updated) registry
        self._load_analysis_tabs()

        # Re-apply current source items so the new tabs are populated
        self.update_analysis_sources(self.session_manager.selected_analysis_items)

        target_index = 0
        if current_registry_name is not None:
            for index in range(len(self._tab_slots)):
                if self._slot_registry_name(index) == current_registry_name:
                    target_index = index
                    break

        # Preserve the user's current analysis when it still exists.
        if self.sub_tab_widget.count() > 0:
            was_blocked = self.sub_tab_widget.blockSignals(True)
            self.sub_tab_widget.setCurrentIndex(target_index)
            self.sub_tab_widget.blockSignals(was_blocked)
            if self.isVisible():
                self._on_tab_changed(target_index)

        log.debug("Analysis sub-tabs rebuilt successfully.")

    # --- Batch Analysis Handler ---
    @QtCore.Slot()
    def _on_batch_analysis_clicked(self):  # noqa: C901
        """Open the Batch Analysis Dialog."""
        if not self._analysis_items:
            QtWidgets.QMessageBox.warning(self, "No Files", "Please load files in the Explorer tab first.")
            return

        # Filter for Recording items only
        recording_items = [item for item in self._analysis_items if item["target_type"] == "Recording"]
        if not recording_items:
            QtWidgets.QMessageBox.warning(
                self, "No Recordings", "No valid recording files selected for batch analysis."
            )
            return

        from synaptipy.application.gui.batch_dialog import BatchAnalysisDialog

        # Extract files to process (Recording objects or Paths)
        # Prefer in-memory Recording objects to fix Split-Brain issues
        files_to_process = []
        for item in recording_items:
            if item.get("recording_ref"):
                files_to_process.append(item["recording_ref"])
            else:
                files_to_process.append(item["path"])

        # Ensure uniqueness (though ExplorerTab largely handles this)
        # We invoke set() but Recording objects are hashable by id, Paths by value.
        # Given ExplorerTab prevents duplicate Paths for same target type, this list should be unique per file.
        # But to be safe if multiple sources add items:
        # actually, simply passing the list is fine as BatchDialog handles list.
        # But let's keep the set() behavior for safety if logic changes elsewhere,
        # BUT set() might lose order. List is better for order.
        # Let's trust ExplorerTab uniqueness for now.

        # Gather current configuration from active tab if possible
        pipeline_config = None
        default_channels = None

        current_tab = self.sub_tab_widget.currentWidget()
        if current_tab and isinstance(current_tab, BaseAnalysisTab):
            try:
                from synaptipy.core.analysis.registry import AnalysisRegistry

                # 1. Gather current parameters
                params = current_tab._gather_analysis_parameters()
                if params is not None:
                    # 2. Prefer active sub-analysis name over module-level aggregator stub
                    registry_name = (
                        getattr(current_tab, "analysis_name", None)
                        or getattr(current_tab, "get_registry_name", lambda: None)()
                    )

                    # Handle special case for method-selector tabs which may return registry_key in params
                    if "registry_key" in params:
                        registry_name = params.pop("registry_key")

                    # If registry_name is still a module aggregator, resolve from method_combobox
                    meta_check = AnalysisRegistry.get_metadata(registry_name) if registry_name else {}
                    if meta_check and "method_selector" in meta_check:
                        method_cb = getattr(current_tab, "method_combobox", None)
                        method_map = getattr(current_tab, "_method_map", {})
                        if method_cb is not None and method_cb.currentText() in method_map:
                            registry_name = method_map[method_cb.currentText()]
                        elif meta_check["method_selector"]:
                            registry_name = next(iter(meta_check["method_selector"].values()))
                        meta_check = AnalysisRegistry.get_metadata(registry_name) if registry_name else {}

                    # Remove internal keys
                    params.pop("method_display", None)

                    if registry_name:
                        scope = "all_trials"
                        batch_cfg = (
                            meta_check.get("batch_config")
                            if meta_check and isinstance(meta_check.get("batch_config"), dict)
                            else {}
                        )
                        if meta_check and (
                            meta_check.get("requires_multi_trial", False)
                            or meta_check.get("expects_list", False)
                            or batch_cfg.get("expects_list", False)
                        ):
                            scope = "channel_set"
                        elif getattr(current_tab, "data_source_combobox", None) is not None:
                            ds_val = current_tab.data_source_combobox.currentData()
                            if ds_val == "average":
                                scope = "average"
                            elif ds_val == "waveform_average":
                                scope = "waveform_average"
                                params["force_waveform_average"] = True

                        task_entry: Dict[str, Any] = {
                            "analysis": registry_name,
                            "scope": scope,
                            "params": params,
                        }
                        sec_combo = getattr(current_tab, "_secondary_channel_combobox", None)
                        if sec_combo is not None and sec_combo.currentData() is not None:
                            task_entry["secondary_channel"] = str(sec_combo.currentData())
                        pipeline_config = [task_entry]

                        # --- PREPEND Global or Tab-Local Preprocessing ---
                        global_prep = self.get_global_preprocessing()
                        if not global_prep:
                            global_prep = getattr(current_tab, "_active_preprocessing_settings", None)
                        start_steps = []
                        if global_prep:
                            # Convert settings to steps (reference subtraction first, then baseline, then filters)
                            if "reference" in global_prep and isinstance(global_prep["reference"], dict):
                                r = global_prep["reference"]
                                if str(r.get("method", "")).strip().lower() not in ("none", ""):
                                    ref_params = copy.deepcopy(r)
                                    ref_params.pop("_reference_trials", None)
                                    start_steps.append(
                                        {
                                            "analysis": "reference_subtraction",
                                            "scope": "all_trials",
                                            "params": ref_params,
                                        }
                                    )

                            if "baseline" in global_prep and isinstance(global_prep["baseline"], dict):
                                b = global_prep["baseline"]
                                if str(b.get("method", "")).strip().lower() not in ("none", ""):
                                    start_steps.append(
                                        {
                                            "analysis": b.get("method_id", "baseline_subtraction"),
                                            "scope": "all_trials",
                                            "params": copy.deepcopy(b),
                                        }
                                    )

                            if "filters" in global_prep and isinstance(global_prep["filters"], dict):
                                for method, settings in global_prep["filters"].items():
                                    if not isinstance(settings, dict):
                                        continue
                                    if str(settings.get("method", method)).strip().lower() in ("none", ""):
                                        continue
                                    analysis_name = settings.get(
                                        "method_id", settings.get("method", "").lower().replace(" ", "_")
                                    )
                                    if "filter" not in analysis_name:
                                        analysis_name += "_filter"  # basic heuristic

                                    start_steps.append(
                                        {
                                            "analysis": analysis_name,
                                            "scope": "all_trials",
                                            "params": copy.deepcopy(settings),
                                        }
                                    )

                        if start_steps:
                            log.debug(f"Prepending {len(start_steps)} preprocessing steps to batch pipeline.")
                            pipeline_config = start_steps + pipeline_config
                        # ------------------------------------

                        log.debug(f"Pre-filling batch pipeline with settings from {current_tab.get_display_name()}")

                # 3. Get channel selection
                if hasattr(current_tab, "signal_channel_combobox") and current_tab.signal_channel_combobox:
                    channel_id = current_tab.signal_channel_combobox.currentData()
                    if channel_id is not None:
                        default_channels = [str(channel_id)]

            except Exception as e:
                log.warning(f"Could not gather batch parameters from current tab: {e}")

        # Open dialog with pre-filled config
        # Note: The init signature of BatchAnalysisDialog is (files, pipeline_config, default_channels, parent)
        # We need to make sure we match it.
        # Checking previous files... BatchAnalysisDialog declaration was:
        # def __init__(self, files: List[Path], pipeline_config: Optional[List[Dict[str, Any]]] = None,
        # default_channels: Optional[List[str]] = None, parent=None):

        if self._batch_dialog is not None:
            try:
                if getattr(self._batch_dialog, "worker", None) and self._batch_dialog.worker.isRunning():
                    self._batch_dialog.show()
                    self._batch_dialog.raise_()
                    self._batch_dialog.activateWindow()
                    return
                self._batch_dialog.close()
                self._batch_dialog.deleteLater()
            except RuntimeError:
                pass
            self._batch_dialog = None

        dialog = BatchAnalysisDialog(
            files=files_to_process, pipeline_config=pipeline_config, default_channels=default_channels, parent=self
        )
        dialog.setWindowModality(QtCore.Qt.WindowModality.NonModal)
        dialog.setModal(False)
        # Keep WA_DeleteOnClose disabled (matching export_manager and log_streamer):
        # dropping the last Python wrapper reference inside a QObject.destroyed slot
        # triggers Shiboken tp_dealloc re-entrantly during ~QObject() on PySide6 6.11+.
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose, False)
        dialog.load_file_request.connect(self._handle_batch_load_request)
        self._batch_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _handle_batch_load_request(self, file_path, params, channel, trial):
        """
        Handle request to load a file from batch results.
        Emits signal for MainWindow to handle and stores context for Explorer.
        """
        log.debug(f"Batch Analysis requested load: {file_path}, Ch={channel}, Trial={trial}")

        # Store context in SessionManager for Explorer to pick up
        from pathlib import Path

        context = {
            "source": "batch_analysis",
            "file_path": Path(file_path),
            "channel_id": channel,
            "trial_index": trial if trial is not None else 0,
            "params": params,
        }
        self.session_manager.batch_load_context = context

        # Emit signal for MainWindow to load file
        self.load_file_requested.emit(file_path)

    @QtCore.Slot()
    def _copy_methods_to_clipboard(self):
        """Generates methods text for the current analysis result and copies to clipboard."""
        from synaptipy.application.controllers.analysis_formatter import generate_methods_text

        current_tab = self.sub_tab_widget.currentWidget()
        if not current_tab:
            return

        # Try to find a result object on the tab
        result = (
            getattr(current_tab, "_last_analysis_result", None)
            or getattr(current_tab, "last_result", None)
            or getattr(current_tab, "current_result", None)
        )

        if result:
            if isinstance(result, dict):
                result = dict(result)
                if "parameters" not in result and hasattr(current_tab, "_gather_analysis_parameters"):
                    try:
                        result["parameters"] = current_tab._gather_analysis_parameters()
                    except Exception:
                        pass
                if "analysis_name" not in result and hasattr(current_tab, "analysis_name"):
                    result["analysis_name"] = current_tab.analysis_name
            methods_text = generate_methods_text(result)
            clipboard = QtWidgets.QApplication.clipboard()
            clipboard.setText(methods_text)

            # Feedback
            self.window().statusBar().showMessage("Methods description copied to clipboard.", 3000)
            log.info("Copied methods text to clipboard.")
        else:
            QtWidgets.QMessageBox.information(self, "No Result", "Run an analysis first to generate methods text.")

    # --- Slot for Explorer Signal ---
    @QtCore.Slot(list)
    def update_analysis_sources(self, analysis_items: List[Dict[str, Any]]):  # noqa: C901
        """
        Called when the analysis set changes in the ExplorerTab.
        Updates the list widget, central combo box, and internal state.
        """
        log.debug(f"Received updated analysis set with {len(analysis_items)} items.")
        self._analysis_items = analysis_items  # Store the latest list

        # Update files info label
        unique_files: Set[Path] = set()
        for item in analysis_items:
            file_path = item.get("path")
            if file_path and isinstance(file_path, Path) and not str(file_path).startswith("__mfa__"):
                unique_files.add(file_path)

        if unique_files:
            n_items = len(analysis_items)
            n_files = len(unique_files)
            if n_items == n_files:
                self.files_info_label.setText(f"{n_items} item(s) loaded")
            else:
                self.files_info_label.setText(f"{n_items} items ({n_files} file(s))")
            from synaptipy.shared.theme_manager import clear_subdued_style

            clear_subdued_style(self.files_info_label)
        else:
            self.files_info_label.setText("No files loaded")
            from synaptipy.shared.theme_manager import style_as_subdued

            style_as_subdued(self.files_info_label)

        # Update the Tree Widget display
        self.source_list_widget.clear()
        if not analysis_items:
            no_item = QtWidgets.QTreeWidgetItem(["No items selected for analysis."])
            self.source_list_widget.addTopLevelItem(no_item)
            self.source_list_widget.setEnabled(False)
        else:
            self.source_list_widget.setEnabled(True)

            # Group by protocol, then file
            protocol_nodes = {}
            for i, item in enumerate(analysis_items):
                target = item.get("target_type", "Unknown")
                path = item.get("path", Path("Unknown"))

                if target == "MultifileAverage":
                    display_text = item.get("display_label", f"multifile_average({path.name})")
                    tree_item = QtWidgets.QTreeWidgetItem([display_text])
                    tree_item.setToolTip(0, str(path))
                    tree_item.setData(0, QtCore.Qt.ItemDataRole.UserRole, i)
                    self.source_list_widget.addTopLevelItem(tree_item)
                    continue

                recording = item.get("recording_ref")

                # Extract file and protocol
                path_str = str(path)
                if "::" in path_str:
                    file_str, protocol = path_str.split("::", 1)
                else:
                    file_str = path_str
                    protocol = getattr(recording, "imported_protocol_label", None) if recording else None

                file_name = Path(file_str).name

                if protocol:
                    # Get or create Protocol node
                    if protocol not in protocol_nodes:
                        proto_item = QtWidgets.QTreeWidgetItem([f"Protocol: {protocol}"])
                        self.source_list_widget.addTopLevelItem(proto_item)
                        protocol_nodes[protocol] = {"node": proto_item, "files": {}}
                        proto_item.setExpanded(True)

                    proto_dict = protocol_nodes[protocol]
                    parent_node = proto_dict["node"]

                    # Get or create File node under Protocol
                    if file_str not in proto_dict["files"]:
                        file_item = QtWidgets.QTreeWidgetItem([f"File: {file_name}"])
                        parent_node.addChild(file_item)
                        proto_dict["files"][file_str] = file_item
                        file_item.setExpanded(True)

                    parent_node = proto_dict["files"][file_str]
                else:
                    # No protocol (e.g. ABF file), place File at top level
                    # We can store these in protocol_nodes under a special key, or just a separate dict
                    if file_str not in protocol_nodes.setdefault("__no_protocol__", {}):
                        file_item = QtWidgets.QTreeWidgetItem([f"File: {file_name}"])
                        self.source_list_widget.addTopLevelItem(file_item)
                        protocol_nodes["__no_protocol__"][file_str] = file_item
                        file_item.setExpanded(True)

                    parent_node = protocol_nodes["__no_protocol__"][file_str]

                if target == "Current Trial":
                    trial_idx = item.get("trial_index")
                    trial_info = f"Trial {trial_idx + 1}" if trial_idx is not None else "Trial"
                    leaf_item = QtWidgets.QTreeWidgetItem([trial_info])
                else:
                    leaf_item = QtWidgets.QTreeWidgetItem(["Recording"])

                leaf_item.setToolTip(0, str(path))
                leaf_item.setData(0, QtCore.Qt.ItemDataRole.UserRole, i)
                parent_node.addChild(leaf_item)

        # Update the Central ComboBox
        self.central_analysis_item_combo.blockSignals(True)
        self.central_analysis_item_combo.clear()
        if not analysis_items:
            self.central_analysis_item_combo.addItem("No Analysis Items Available")
            self.central_analysis_item_combo.setEnabled(False)
        else:
            self.central_analysis_item_combo.setEnabled(True)
            for i, item in enumerate(analysis_items):
                target = item.get("target_type", "Unknown")
                if target == "MultifileAverage":
                    display_text = item.get("display_label", f"multifile_average({item.get('path', Path('?')).name})")
                elif target == "Recording":
                    recording = item.get("recording_ref")
                    path_str = str(item["path"])
                    if "::" in path_str:
                        file_name, protocol = path_str.split("::", 1)
                        file_name = Path(file_name).name
                        display_text = f"{protocol} [{file_name}]"
                    else:
                        protocol = getattr(recording, "imported_protocol_label", None) if recording else None
                        if protocol:
                            display_text = f"{protocol} [{item['path'].name}]"
                        else:
                            display_text = f"{item['path'].name}"
                elif target == "Current Trial":
                    recording = item.get("recording_ref")
                    trial_info = f" (Trial {item.get('trial_index', 0) + 1})"
                    path_str = str(item["path"])
                    if "::" in path_str:
                        file_name, protocol = path_str.split("::", 1)
                        file_name = Path(file_name).name
                        display_text = f"{protocol} [{file_name}] - {trial_info}"
                    else:
                        protocol = getattr(recording, "imported_protocol_label", None) if recording else None
                        if protocol:
                            display_text = f"{protocol} [{item['path'].name}] - {trial_info}"
                        else:
                            display_text = f"{item['path'].name} [{target}{trial_info}]"
                else:
                    display_text = f"{item.get('path', Path('?')).name} [{target}]"
                self.central_analysis_item_combo.addItem(display_text)
        self.central_analysis_item_combo.blockSignals(False)

        # Trigger state update for all sub-tabs
        self.update_state()

        # Check if we should defer selection due to pending global preprocessing check
        # This prevents loading raw data before the user has a chance to apply global preprocessing
        session_preprocessing = self.session_manager.preprocessing_settings
        if session_preprocessing and not self._global_preprocessing_confirmed and analysis_items:
            log.debug("Deferring initial selection until global preprocessing check matches.")
            self._pending_initial_selection = True
            # Trigger check immediately in case we are already visible and missed the event
            QtCore.QTimer.singleShot(50, self._check_preprocessing_on_enter)
        else:
            self._pending_initial_selection = False
            # Trigger initial selection if items exist
            if analysis_items:
                self._on_central_item_selected(0)

    # --- Central Item Selection Handler ---
    @QtCore.Slot(int)
    def _on_central_item_selected(self, index: int):
        """
        Called when user changes selection in the central analysis item combo box.
        Forwards the selection to the currently active analysis tab when visible or already materialized.
        """
        log.debug(f"Central combo item selected: index={index}")
        cur_idx = self.sub_tab_widget.currentIndex() if self.sub_tab_widget is not None else -1
        if cur_idx < 0:
            return
        raw_cur = self.sub_tab_widget.raw_widget(cur_idx)
        if not isinstance(raw_cur, BaseAnalysisTab) and not self.isVisible():
            return
        current_tab = self._ensure_tab_materialized(cur_idx)
        if current_tab and isinstance(current_tab, BaseAnalysisTab):
            try:
                current_tab._on_analysis_item_selected(index)
                log.debug(f"Forwarded selection to {current_tab.get_display_name()}")
            except Exception as e:
                log.error(f"Error forwarding selection to tab: {e}", exc_info=True)

    @QtCore.Slot(int)
    def _on_tab_changed(self, tab_index: int):  # noqa: C901
        """
        Called when user switches between analysis tabs.
        Updates the newly visible tab with the current combo selection.
        """
        log.debug(f"Analysis tab changed to index: {tab_index}")
        if tab_index < 0:
            return

        current_tab = self.sub_tab_widget.widget(tab_index)

        # --- Sync Zoom from Previous Tab ---
        synced_x_range = None
        prev_tab = self._last_active_tab_ref
        if (
            prev_tab is not None
            and prev_tab is not current_tab
            and current_tab
            and getattr(prev_tab, "_current_plot_data", None)
        ):
            try:
                if (
                    hasattr(prev_tab, "plot_widget")
                    and prev_tab.plot_widget
                    and hasattr(current_tab, "plot_widget")
                    and current_tab.plot_widget
                ):
                    x_range = prev_tab.plot_widget.viewRange()[0]
                    if x_range is not None and len(x_range) == 2 and x_range[1] > x_range[0]:
                        synced_x_range = (float(x_range[0]), float(x_range[1]))
                        log.debug(f"Captured X-range from previous tab for sync: {synced_x_range}")
            except Exception as e:
                log.warning(f"Failed to read zoom for sync: {e}")

        self._last_active_tab_ref = current_tab
        # -----------------------------------

        # Inject global controls into the current tab
        if current_tab and isinstance(current_tab, BaseAnalysisTab):
            try:
                current_tab.set_global_controls(self.source_list_widget, self.central_analysis_item_combo)
                log.debug(f"Injected global controls into {current_tab.get_display_name()}")
            except Exception as e:
                log.error(f"Error injecting global controls: {e}", exc_info=True)

            # Only forward selection if combo box is enabled (has valid items) and has items
            # This prevents forwarding invalid indices during initialization before
            # update_analysis_sources() populates the combo box
            item_selection_triggered = False
            if (
                self.central_analysis_item_combo.isEnabled()
                and self.central_analysis_item_combo.count() > 0
                and len(self._analysis_items) > 0
            ):
                selected_index = self.central_analysis_item_combo.currentIndex()
                if selected_index >= 0 and selected_index < len(self._analysis_items):
                    try:
                        current_tab._pending_synced_x_range = synced_x_range
                        current_tab._on_analysis_item_selected(selected_index)
                        item_selection_triggered = True
                        log.debug(f"Updated {current_tab.get_display_name()} with selection index {selected_index}")
                    except Exception as e:
                        log.error(f"Error updating tab on switch: {e}", exc_info=True)
                else:
                    log.debug(
                        f"Skipping tab update: invalid combo index {selected_index} "
                        f"(items count: {len(self._analysis_items)})"
                    )
            else:
                is_enabled = self.central_analysis_item_combo.isEnabled()
                count = self.central_analysis_item_combo.count()
                items_len = len(self._analysis_items)
                log.debug(
                    f"Skipping tab update: combo box not ready (enabled={is_enabled}, "
                    f"count={count}, items={items_len})"
                )

            if not item_selection_triggered and synced_x_range is not None:
                if getattr(current_tab, "_current_plot_data", None):
                    current_tab._pending_synced_x_range = synced_x_range
                    current_tab._apply_pending_synced_x_range(current_tab._current_plot_data.get("time"))

    # --- Update State Method ---
    def update_state(self, _=None):
        """Updates the state of already-materialized sub-tabs; lazy tabs sync on construction."""
        materialized = self._iter_materialized_tabs()
        log.debug(
            f"Updating state for {len(materialized)}/{len(self._tab_slots)} materialized sub-tabs with "
            f"{len(self._analysis_items)} analysis items."
        )
        for tab in materialized:
            try:
                tab.update_state(self._analysis_items)
            except Exception as e_update:
                log.error(f"Error updating state for tab '{tab.get_display_name()}': {e_update}", exc_info=True)

    # --- Cross-Tab Navigation Handler ---
    @QtCore.Slot(QtWidgets.QTreeWidgetItem, QtWidgets.QTreeWidgetItem)
    def _on_sidebar_selection_changed(  # noqa: C901
        self, current: QtWidgets.QTreeWidgetItem, previous: QtWidgets.QTreeWidgetItem
    ):
        """
        Handle selection changes in the sidebar (Analysis Source List).
        If a specific trial is selected, notify the current analysis tab to highlight it.
        """
        if not current:
            return

        # Determine index in the list
        row_data = current.data(0, QtCore.Qt.ItemDataRole.UserRole)
        if row_data is None:
            return  # Clicked on a parent node (File or Protocol)

        row = int(row_data)
        if row < 0 or row >= len(self._analysis_items):
            return

        selected_item = self._analysis_items[row]
        target_type = selected_item.get("target_type")

        # Sync the central combo box to match the sidebar selection
        self.central_analysis_item_combo.blockSignals(True)
        self.central_analysis_item_combo.setCurrentIndex(row)
        self.central_analysis_item_combo.blockSignals(False)

        # Forward item selection so active recording and plot switch to the clicked item
        current_tab = self.sub_tab_widget.currentWidget()
        if current_tab and isinstance(current_tab, BaseAnalysisTab):
            if getattr(current_tab, "_selected_item_index", -1) != row:
                self._on_central_item_selected(row)

        trial_index = -1
        if target_type == "Current Trial":
            trial_index = selected_item.get("trial_index", -1)

        if current_tab and isinstance(current_tab, BaseAnalysisTab):
            if hasattr(current_tab, "highlight_trial"):
                try:
                    current_tab.highlight_trial(trial_index)
                    log.debug(f"Highlighted trial {trial_index} in {current_tab.get_display_name()}")
                except Exception as e:
                    log.error(f"Error highlighting trial in tab: {e}")

    # --- Cleanup ---

    def cleanup(self):
        log.debug("Cleaning up main AnalyserTab and sub-tabs.")
        if getattr(self, "_log_handler", None) is not None:
            logging.getLogger("synaptipy").removeHandler(self._log_handler)
        try:
            import warnings

            from synaptipy.shared.theme_manager import get_theme_signals

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                get_theme_signals().theme_changed.disconnect(self._on_theme_changed)
        except (TypeError, RuntimeError):
            pass
        if self._batch_dialog is not None:
            try:
                self._batch_dialog.close()
                self._batch_dialog.deleteLater()
            except Exception:
                pass
            self._batch_dialog = None
        for tab in self._iter_materialized_tabs():
            try:
                tab.cleanup()
            except Exception as e_cleanup:
                log.error(f"Error during cleanup for tab '{tab.get_display_name()}': {e_cleanup}")
        self._tab_slots = []

    # --- State Persistence ---
    # Methods removed as splitter is no longer used in this version of AnalyserTab

    def reset_current_tab_parameters(self):
        """Resets the parameters of the currently active analysis sub-tab."""
        current_tab = self.sub_tab_widget.currentWidget()
        if current_tab:
            if hasattr(current_tab, "reset_parameters"):
                current_tab.reset_parameters()
                log.info(f"Reset parameters for {current_tab.get_display_name()}")
                # Status bar update via parent if available?
                # self.window().statusBar().showMessage("Parameters reset.", 3000)
            else:
                log.warning(f"Tab '{current_tab.get_display_name()}' does not support parameter reset.")
                QtWidgets.QMessageBox.information(
                    self, "Not Supported", f"Reset is not supported for {current_tab.get_display_name()}."
                )
