# src/synaptipy/application/session_manager.py

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6 import QtCore
from PySide6.QtCore import QObject, Signal

from synaptipy.application.headless.loader import physical_path
from synaptipy.application.headless.settings import write_headless_settings
from synaptipy.core.data_model import Recording
from synaptipy.shared.constants import APP_NAME, SETTINGS_SECTION

log = logging.getLogger(__name__)

# Default directory for session persistence: ~/.synaptipy/
_SESSION_DIR: Path = Path.home() / ".synaptipy"
_SESSION_FILE: Path = _SESSION_DIR / "session.json"
_SESSION_SCHEMA_VERSION: int = 1


def _physical_path(p: Path) -> Path:
    """Strip virtual '::protocol' suffix to obtain the physical filesystem path."""
    return physical_path(p)


def _mirror_headless_settings(
    performance: Dict[str, Any],
    enable_plugins: Optional[bool] = None,
    plugin_security_acknowledged: Optional[str] = None,
) -> None:
    """Mirror performance limits and optional plugin trust/enablement to headless JSON settings."""
    try:
        perf_payload: Dict[str, Any] = {
            "max_cpu_cores": max(1, int(performance.get("max_cpu_cores", 1))),
            "max_ram_allocation_gb": max(0.5, float(performance.get("max_ram_allocation_gb", 4.0))),
            "parallelize_sweeps": bool(performance.get("parallelize_sweeps", False)),
            "random_seed": performance.get("random_seed", None),
        }
        updates: Dict[str, Any] = {"performance": perf_payload}
        if enable_plugins is not None:
            updates["enable_plugins"] = bool(enable_plugins)
        if plugin_security_acknowledged:
            updates["plugin_security_acknowledged"] = str(plugin_security_acknowledged)
        write_headless_settings(updates)
    except (OSError, TypeError, ValueError) as exc:
        log.debug("SessionManager: could not mirror headless settings (%s)", exc)


class SessionManager(QObject):
    """
    Singleton class to manage the global state of the application.
    Holds the current recording, selected analysis items, and global settings.
    """

    _instance = None

    # Signals
    current_recording_changed = Signal(object)  # Emits Recording object or None
    selected_analysis_items_changed = Signal(list)  # Emits List[Dict[str, Any]]
    global_settings_changed = Signal(dict)  # Emits Dict[str, Any]
    preprocessing_settings_changed = Signal(object)  # Emits preprocessing settings dict or None
    file_context_changed = Signal(list, int)  # Emits file_list, current_index
    # Emitted when performance preferences change (max_cpu_cores, max_ram_allocation_gb).
    # Subscribers (e.g. BatchAnalysisEngine) can call update_performance_settings() immediately.
    preferences_changed = Signal(dict)  # Emits performance settings dict

    def __new__(cls, *args, **kwargs):
        if cls._instance is not None:
            try:
                import shiboken6

                if not shiboken6.isValid(cls._instance):
                    cls._instance = None
            except Exception:
                pass
        if cls._instance is None:
            cls._instance = super(SessionManager, cls).__new__(cls, *args, **kwargs)
        return cls._instance

    def __init__(self):
        # Only initialize once
        if hasattr(self, "_initialized") and self._initialized:
            return
        super().__init__()
        self._current_recording: Optional[Recording] = None
        self._selected_analysis_items: List[Dict[str, Any]] = []
        self._global_settings: Dict[str, Any] = {
            "liquid_junction_potential_mv": 0.0,
            "enable_opengl_experimental": False,
        }
        self._preprocessing_settings: Optional[Dict[str, Any]] = None
        self._file_list: List[Path] = []
        self._current_file_index: int = -1
        self._performance_settings: Dict[str, Any] = {
            "max_cpu_cores": 1,
            "max_ram_allocation_gb": 4.0,
            "parallelize_sweeps": False,
            "random_seed": None,
        }
        self._load_persisted_qsettings()
        self._batch_load_context: Optional[Dict[str, Any]] = None  # Context for batch-to-explorer roundtrip
        self._initialized = True
        log.debug("SessionManager initialized.")

    def _load_persisted_qsettings(self) -> None:
        """Read persisted performance and OpenGL preferences from QSettings."""
        try:
            qsettings = QtCore.QSettings(APP_NAME, SETTINGS_SECTION)
            max_cores = max(1, int(qsettings.value("performance/max_cpu_cores", 1, type=int)))
            max_ram = max(0.5, float(qsettings.value("performance/max_ram_allocation_gb", 4.0, type=float)))
            par_sweeps = bool(qsettings.value("performance/parallelize_sweeps", False, type=bool))
            seed_raw = int(qsettings.value("performance/random_seed", -1, type=int))
            opengl_exp = bool(qsettings.value("performance/enable_opengl_experimental", False, type=bool))
            enable_plugins = bool(qsettings.value("enable_plugins", True, type=bool))
            plugin_ack = str(qsettings.value("plugin_security_acknowledged", "", type=str) or "")
            self._global_settings["enable_opengl_experimental"] = opengl_exp
            self._performance_settings = {
                "max_cpu_cores": max_cores,
                "max_ram_allocation_gb": max_ram,
                "parallelize_sweeps": par_sweeps,
                "random_seed": None if seed_raw < 0 else seed_raw,
            }
            _mirror_headless_settings(
                self._performance_settings,
                enable_plugins=enable_plugins,
                plugin_security_acknowledged=plugin_ack or None,
            )
        except Exception as exc:
            log.debug("SessionManager: falling back to default QSettings values (%s)", exc)

    @property
    def liquid_junction_potential_mv(self) -> float:
        """Global Liquid Junction Potential correction (mV). Default 0.0."""
        return float(self._global_settings.get("liquid_junction_potential_mv", 0.0))

    @liquid_junction_potential_mv.setter
    def liquid_junction_potential_mv(self, value: float) -> None:
        """Set the global LJP correction and emit global_settings_changed."""
        self.update_global_setting("liquid_junction_potential_mv", float(value))

    @property
    def current_recording(self) -> Optional[Recording]:
        return self._current_recording

    @current_recording.setter
    def current_recording(self, recording: Optional[Recording]):
        if self._current_recording != recording:
            self._current_recording = recording
            source_file = getattr(recording, "source_file", None) if recording else None
            source_name = getattr(source_file, "name", "In-memory recording") if recording else "None"
            log.debug(f"Current recording changed to: {source_name}")
            self.current_recording_changed.emit(recording)

    @property
    def selected_analysis_items(self) -> List[Dict[str, Any]]:
        return self._selected_analysis_items

    @selected_analysis_items.setter
    def selected_analysis_items(self, items: List[Dict[str, Any]]):
        # We compare lengths or content to decide if we should emit, or just emit always on set
        # For now, assuming if set is called, something might have changed or we want to refresh
        self._selected_analysis_items = items
        log.debug(f"Selected analysis items updated. Count: {len(items)}")
        self.selected_analysis_items_changed.emit(items)

    @property
    def global_settings(self) -> Dict[str, Any]:
        return self._global_settings

    def update_global_setting(self, key: str, value: Any):
        if self._global_settings.get(key) != value:
            self._global_settings[key] = value
            log.debug(f"Global setting updated: {key} = {value}")
            self.global_settings_changed.emit(self._global_settings)

    def set_global_settings(self, settings: Dict[str, Any]):
        if self._global_settings != settings:
            self._global_settings = settings
            log.debug("Global settings replaced.")
            self.global_settings_changed.emit(self._global_settings)

    def set_file_context(self, file_list: List[Path], current_index: int):
        """Updates the list of files and the current index (e.g. for navigation)."""
        self._file_list = file_list
        self._current_file_index = current_index
        # We don't necessarily emit current_recording_changed here, just context
        self.file_context_changed.emit(file_list, current_index)

    @property
    def file_list(self) -> List[Path]:
        return self._file_list

    @property
    def current_file_index(self) -> int:
        return self._current_file_index

    @property
    def preprocessing_settings(self) -> Optional[Dict[str, Any]]:
        """Returns a copy of the current global preprocessing settings as a dict with slots."""
        import copy as _copy

        return _copy.deepcopy(self._preprocessing_settings) if self._preprocessing_settings is not None else None

    @preprocessing_settings.setter
    def preprocessing_settings(self, settings: Optional[Dict[str, Any]]):
        """
        Sets global preprocessing settings and emits signal.

        Settings can be:
        - None: Clear all preprocessing
        - A dict with 'type' key: Update specific slot (reference, baseline, artifact, or filter)
        - A dict with slot keys ('reference', 'baseline', 'artifact', 'artifacts', 'filters'): Set slots directly
        """
        import copy as _copy

        if settings is None:
            self._preprocessing_settings = None
            log.debug("Preprocessing settings cleared")
            self.preprocessing_settings_changed.emit(None)
            return

        slot_keys = {"reference", "baseline", "filters", "artifact", "artifacts"}
        if any(k in settings for k in slot_keys):
            self._preprocessing_settings = _copy.deepcopy(settings)
        else:
            step_type = settings.get("type")
            if self._preprocessing_settings is None:
                self._preprocessing_settings = {}

            if step_type in ("reference", "baseline", "artifact"):
                self._preprocessing_settings[step_type] = _copy.deepcopy(settings)
            elif step_type == "filter":
                filter_method = settings.get("method", "unknown")
                if "filters" not in self._preprocessing_settings:
                    self._preprocessing_settings["filters"] = {}
                self._preprocessing_settings["filters"][filter_method] = _copy.deepcopy(settings)
            else:
                log.warning(f"Unknown preprocessing step type: {step_type}")
                return

        has_ref = self._preprocessing_settings.get("reference") is not None
        has_baseline = self._preprocessing_settings.get("baseline") is not None
        filter_count = len(self._preprocessing_settings.get("filters", {}))
        log.debug(
            "Preprocessing settings updated: reference=%s, baseline=%s, filters=%d",
            has_ref,
            has_baseline,
            filter_count,
        )
        self.preprocessing_settings_changed.emit(_copy.deepcopy(self._preprocessing_settings))

    def clear_preprocessing_slot(self, slot_type: str, filter_method: str = None):
        """Clear a specific preprocessing slot ('reference', 'baseline', 'artifact', or a filter method)."""
        import copy as _copy

        if not self._preprocessing_settings:
            return

        if slot_type in ("reference", "baseline", "artifact") and slot_type in self._preprocessing_settings:
            del self._preprocessing_settings[slot_type]
        elif slot_type == "filter" and filter_method and "filters" in self._preprocessing_settings:
            if filter_method in self._preprocessing_settings["filters"]:
                del self._preprocessing_settings["filters"][filter_method]
                if not self._preprocessing_settings["filters"]:
                    del self._preprocessing_settings["filters"]

        if not self._preprocessing_settings:
            self._preprocessing_settings = None
        log.debug(f"Cleared preprocessing slot: {slot_type} {filter_method or ''}")
        self.preprocessing_settings_changed.emit(
            _copy.deepcopy(self._preprocessing_settings) if self._preprocessing_settings is not None else None
        )

    def get_preprocessing_steps(self) -> List[Dict[str, Any]]:
        """
        Returns preprocessing steps in canonical order:
        1. Reference subtraction
        2. Baseline subtraction
        3. Artifact subtraction
        4. Sorted digital filters
        """
        import copy as _copy

        steps: List[Dict[str, Any]] = []
        if self._preprocessing_settings:
            for slot_key in ("reference", "baseline", "artifact"):
                slot_val = self._preprocessing_settings.get(slot_key)
                if isinstance(slot_val, dict):
                    steps.append(_copy.deepcopy(slot_val))
            raw_arts = self._preprocessing_settings.get("artifacts")
            if isinstance(raw_arts, list):
                for entry in raw_arts:
                    if isinstance(entry, dict):
                        steps.append(_copy.deepcopy(entry))
            if "filters" in self._preprocessing_settings and isinstance(self._preprocessing_settings["filters"], dict):
                for method in sorted(self._preprocessing_settings["filters"].keys()):
                    f_val = self._preprocessing_settings["filters"][method]
                    if isinstance(f_val, dict):
                        steps.append(_copy.deepcopy(f_val))
        return steps

    # ------------------------------------------------------------------
    # Performance settings — pub/sub
    # ------------------------------------------------------------------

    @property
    def performance_settings(self) -> Dict[str, Any]:
        """Current performance settings (max_cpu_cores, max_ram_allocation_gb)."""
        return dict(self._performance_settings)

    @performance_settings.setter
    def performance_settings(self, settings: Dict[str, Any]) -> None:
        """Update performance settings and emit :attr:`preferences_changed`.

        This is the *publisher* side of the pub/sub architecture.  Connecting
        a :class:`~synaptipy.core.analysis.batch_engine.BatchAnalysisEngine`'s
        :meth:`~BatchAnalysisEngine.update_performance_settings` slot to
        :attr:`preferences_changed` keeps the engine in sync without restarts.

        Args:
            settings: Dict with any subset of ``"max_cpu_cores"`` (int) and
                      ``"max_ram_allocation_gb"`` (float).
        """
        if not isinstance(settings, dict):
            log.warning("performance_settings must be a dict, got %s.", type(settings).__name__)
            return
        sanitized = dict(settings)
        if "max_cpu_cores" in sanitized and sanitized["max_cpu_cores"] is not None:
            sanitized["max_cpu_cores"] = max(1, int(sanitized["max_cpu_cores"]))
        if "max_ram_allocation_gb" in sanitized and sanitized["max_ram_allocation_gb"] is not None:
            sanitized["max_ram_allocation_gb"] = max(0.5, float(sanitized["max_ram_allocation_gb"]))
        self._performance_settings.update(sanitized)
        _mirror_headless_settings(self._performance_settings)
        log.debug(f"SessionManager: performance_settings updated: {self._performance_settings}")
        self.preferences_changed.emit(dict(self._performance_settings))

    def emit_preferences_changed(self) -> None:
        """Re-emit the current performance settings (e.g. on app start-up)."""
        self.preferences_changed.emit(dict(self._performance_settings))

    # ------------------------------------------------------------------
    # Session persistence  (JSON save / restore)
    # ------------------------------------------------------------------

    def save_session(
        self,
        active_tab_index: int = 0,
        analysis_params: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Persist the current application state to ``~/.synaptipy/session.json``.

        Saves:

        * The list of currently loaded file paths (as POSIX strings).
        * The active tab index.
        * The global settings (LJP, etc.).
        * The performance settings.
        * Optional per-tab analysis parameter snapshots.

        Parameters
        ----------
        active_tab_index : int
            Zero-based index of the currently visible tab in the main
            ``QTabWidget``.
        analysis_params : dict, optional
            Arbitrary key/value mapping of analysis slider / spinbox values
            that the caller wants to persist (e.g. threshold, window sizes).

        Returns
        -------
        bool
            ``True`` on success, ``False`` if the write failed.
        """
        payload: Dict[str, Any] = {
            "schema_version": _SESSION_SCHEMA_VERSION,
            "active_tab_index": active_tab_index,
            "file_paths": [str(p) for p in self._file_list if p is not None],
            "current_file_index": self._current_file_index,
            "global_settings": dict(self._global_settings),
            "performance_settings": dict(self._performance_settings),
            "analysis_params": analysis_params or {},
        }
        try:
            _SESSION_DIR.mkdir(parents=True, exist_ok=True)
            _SESSION_FILE.write_text(
                json.dumps(payload, indent=2, default=str),
                encoding="utf-8",
            )
            _mirror_headless_settings(self._performance_settings)
            log.debug(
                "SessionManager.save_session: wrote %d file path(s) to %s.",
                len(payload["file_paths"]),
                _SESSION_FILE,
            )
            return True
        except Exception as exc:
            log.warning("SessionManager.save_session failed: %s", exc)
            return False

    @staticmethod
    def load_session() -> Optional[Dict[str, Any]]:
        """Read ``~/.synaptipy/session.json`` and return its contents.

        This is a **pure read** method — it does not modify any singleton
        state.  The caller (e.g. ``MainWindow``) is responsible for prompting
        the user and applying the returned values.

        Returns
        -------
        dict or None
            The parsed session dict, or ``None`` if the file does not exist,
            cannot be parsed, or has an incompatible schema version.
        """
        if not _SESSION_FILE.is_file():
            return None
        try:
            raw = json.loads(_SESSION_FILE.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("SessionManager.load_session: cannot read %s: %s", _SESSION_FILE, exc)
            return None

        if not isinstance(raw, dict):
            return None
        if raw.get("schema_version") != _SESSION_SCHEMA_VERSION:
            log.info(
                "SessionManager.load_session: schema_version mismatch "
                "(got %s, expected %s) — ignoring session file.",
                raw.get("schema_version"),
                _SESSION_SCHEMA_VERSION,
            )
            return None

        # Coerce file_paths back to Path objects (supporting virtual '::protocol' suffixes)
        raw_paths = [Path(p) for p in raw.get("file_paths", [])]
        orig_idx = raw.get("current_file_index", -1)
        target_path = raw_paths[orig_idx] if isinstance(orig_idx, int) and 0 <= orig_idx < len(raw_paths) else None

        valid_paths = [p for p in raw_paths if _physical_path(p).is_file()]
        raw["file_paths"] = valid_paths

        if not valid_paths:
            raw["current_file_index"] = -1
        elif target_path is not None and target_path in valid_paths:
            raw["current_file_index"] = valid_paths.index(target_path)
        else:
            raw["current_file_index"] = 0

        log.debug(
            "SessionManager.load_session: found %d valid file path(s) (current_file_index=%d).",
            len(raw["file_paths"]),
            raw["current_file_index"],
        )
        return raw

    def apply_session(self, session: Dict[str, Any]) -> None:
        """Apply a previously loaded session dict to the singleton's internal state.

        Restores global settings and performance settings only — file context
        and tab index are left for ``MainWindow`` to handle, since those
        require triggering Qt signals and loading data asynchronously.

        Parameters
        ----------
        session : dict
            A dict returned by :meth:`load_session`.
        """
        if not isinstance(session, dict):
            return
        if "global_settings" in session:
            self.set_global_settings(session["global_settings"])
        if "performance_settings" in session:
            self.performance_settings = session["performance_settings"]
        log.debug("SessionManager.apply_session: global and performance settings restored.")

    @property
    def batch_load_context(self) -> Optional[Dict[str, Any]]:
        """Get batch-to-explorer load context (file, channel, trial)."""
        return self._batch_load_context

    @batch_load_context.setter
    def batch_load_context(self, context: Optional[Dict[str, Any]]):
        """Set batch-to-explorer load context for Explorer to consume."""
        self._batch_load_context = context
        log.debug(f"Batch load context set: {context}")
