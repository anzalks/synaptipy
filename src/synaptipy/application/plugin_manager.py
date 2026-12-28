# src/synaptipy/application/plugin_manager.py
# -*- coding: utf-8 -*-
"""
Plugin Manager for synaptipy.

Scans the user plugin directory and, when running from a source checkout or
desktop bundle, an optional example-plugin directory.
Any script using the @AnalysisRegistry.register decorator will automatically
populate the UI and Batch Engine.

Search order:

1. Example plugins: available in source checkouts and desktop bundles, and
   downloadable from the application's Help menu.
2. User plugins: ``~/.synaptipy/plugins/`` - personal, downloaded, or
   third-party additions.

When the same stem name appears in both directories the user's copy takes
precedence and a warning is logged.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import copy
import hashlib
import importlib.machinery
import importlib.resources
import importlib.util
import logging
import os
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional

from synaptipy.application.headless.settings import read_headless_settings, write_headless_settings
from synaptipy.shared.constants import APP_NAME, SETTINGS_SECTION

log = logging.getLogger(__name__)
_PLUGIN_LOCK = threading.RLock()

# Default location for 3rd-party user plugins
PLUGIN_DIR = Path.home() / ".synaptipy" / "plugins"

_THIS_FILE = Path(__file__).resolve()

_LEGACY_SYNAPTIPY_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+Synaptipy\b", re.MULTILINE)


def _has_legacy_capital_synaptipy_import(p_file: Path) -> bool:
    """Return True if *p_file* imports legacy capitalized ``Synaptipy``."""
    try:
        text = p_file.read_text(encoding="utf-8", errors="ignore")
        return bool(_LEGACY_SYNAPTIPY_IMPORT_RE.search(text))
    except OSError:
        return False


def _rewrite_legacy_synaptipy_imports(source: str) -> str:
    """Rewrite legacy ``Synaptipy`` import statements to lowercase ``synaptipy`` in memory."""
    patched = re.sub(r"^(\s*from\s+)Synaptipy(\b)", r"\1synaptipy\2", source, flags=re.MULTILINE)
    patched = re.sub(
        r"^(\s*import\s+)Synaptipy(\.[A-Za-z0-9_.]+)(\s+as\s+[A-Za-z_][A-Za-z0-9_]*)",
        r"\1synaptipy\2\3",
        patched,
        flags=re.MULTILINE,
    )
    patched = re.sub(
        r"^(\s*import\s+)Synaptipy(\s+as\s+[A-Za-z_][A-Za-z0-9_]*)",
        r"\1synaptipy\2",
        patched,
        flags=re.MULTILINE,
    )
    patched = re.sub(
        r"^(\s*import\s+)Synaptipy(\s*(?:#.*)?)$",
        r"\1synaptipy as Synaptipy\2",
        patched,
        flags=re.MULTILINE,
    )
    return patched


def __getattr__(name: str) -> Any:
    """Lazily expose QSettings for backward compatibility without importing PySide6 at import time."""
    if name == "QSettings":
        from PySide6.QtCore import QSettings as _QSettings

        return _QSettings
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _get_settings() -> Any:
    """Return the canonical application settings namespace."""
    qsettings_cls = globals().get("QSettings")
    if qsettings_cls is None:
        from PySide6.QtCore import QSettings as qsettings_cls
    return qsettings_cls(APP_NAME, SETTINGS_SECTION)


def _coerce_setting_value(raw: Any, default: Any, value_type: type) -> Any:
    """Coerce a raw settings value from JSON or QSettings to *value_type*."""
    if raw is None:
        return default
    if value_type is bool:
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            return raw.strip().lower() not in ("false", "0", "no", "")
        return bool(raw)
    if value_type is str:
        return str(raw)
    try:
        return value_type(raw)
    except (TypeError, ValueError):
        return default


def _is_qt_settings_active() -> bool:
    """Return True when QSettings is patched/loaded or PySide6.QtCore is already imported."""
    return ("QSettings" in globals()) or ("PySide6.QtCore" in sys.modules)


def _read_plugin_setting(key: str, default: Any, value_type: type) -> Any:
    """Read a plugin setting without importing PySide6 in pure headless processes."""
    if _is_qt_settings_active():
        raw_val = _get_settings().value(key, default, type=value_type)
        return _coerce_setting_value(raw_val, default, value_type)

    headless_data = read_headless_settings()
    plugins_sub = headless_data.get("plugins") if isinstance(headless_data.get("plugins"), dict) else {}
    if key in headless_data:
        return _coerce_setting_value(headless_data[key], default, value_type)
    if key in plugins_sub:
        return _coerce_setting_value(plugins_sub[key], default, value_type)

    return default


def _write_plugin_setting(key: str, value: Any) -> None:
    """Write a plugin setting to QSettings (when loaded) and mirror to headless settings."""
    if _is_qt_settings_active():
        _get_settings().setValue(key, value)
    try:
        write_headless_settings({key: value})
    except (OSError, RuntimeError, TypeError, ValueError, ImportError) as exc:
        log.debug("Could not mirror plugin setting '%s' to headless settings: %s", key, exc)


@dataclass(frozen=True)
class PluginLoadFailure:
    """A plugin that failed to import without stopping the application."""

    path: Path
    reason: str


def _get_bundled_plugin_dir() -> Optional[Path]:
    """Return an optional example-plugin directory if it exists.

    Tries three strategies in order so the lookup works in all deployment
    The normal pip wheel deliberately does not contain downloadable examples;
    users obtain those through Help -> Download Example Plugins.  Source-tree
    and PyInstaller builds may include examples for development/demo use.
    Returns ``None`` when no optional directory is present.
    """
    # Strategy 0: PyInstaller one-folder bundle
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / "synaptipy" / "examples" / "plugins"
        if candidate.is_dir():
            return candidate

    # Strategy 1: repo / editable-install layout
    # _THIS_FILE is src/synaptipy/application/plugin_manager.py
    # four parents up reaches the repository root
    candidate = _THIS_FILE.parents[3] / "examples" / "plugins"
    if candidate.is_dir():
        return candidate

    # Strategy 2: examples included by a desktop bundle as package data.
    try:
        ref = importlib.resources.files("synaptipy") / "examples" / "plugins"
        resolved = Path(str(ref))
        if resolved.is_dir():
            return resolved
    except (TypeError, FileNotFoundError, AttributeError):
        pass

    log.debug("Optional example plugin dir not found; downloaded plugins remain available.")
    return None


class PluginManager:
    """Manages the discovery, loading, and registration of third-party plugins."""

    @classmethod
    def _ensure_core_registry_snapshot(cls) -> None:
        """Ensure plugin reloads cannot mistake built-ins for plugin entries.

        GUI startup normally creates this snapshot before loading extensions,
        but the CLI, tests, and embedders can invoke the manager directly.
        Without it, disabling plugins removes every registered analysis.
        """
        from synaptipy.core.analysis.registry import AnalysisRegistry

        if AnalysisRegistry._core_analyses:
            return

        import synaptipy.core.analysis  # noqa: F401 - registration side effect

        # Direct callers may already have loaded third-party functions. Only
        # registrations owned by the core package belong in the immutable set.
        AnalysisRegistry._core_analyses = {
            name
            for name, function in AnalysisRegistry._registry.items()
            if getattr(function, "__module__", "").startswith("synaptipy.core.analysis")
        }
        log.debug("Core analysis snapshot ensured: %d entries.", len(AnalysisRegistry._core_analyses))

    @staticmethod
    def _remove_user_plugin_dir_from_sys_path() -> None:
        """Remove ``PLUGIN_DIR`` from ``sys.path`` when user plugins are disabled or untrusted."""
        targets = {str(PLUGIN_DIR), str(PLUGIN_DIR.resolve())}
        sys.path[:] = [
            entry for entry in sys.path if entry not in targets and str(Path(entry).resolve()) not in targets
        ]

    @classmethod
    def _purge_plugin_modules(cls) -> None:
        """Discard dynamically loaded plugin modules and helper modules imported from ``PLUGIN_DIR``."""
        user_dir_resolved = PLUGIN_DIR.resolve()
        for module_name, mod in list(sys.modules.items()):
            if module_name.startswith("synaptipy_plugin_"):
                sys.modules.pop(module_name, None)
                continue
            mod_file = getattr(mod, "__file__", None)
            if mod_file and not module_name.startswith("synaptipy."):
                try:
                    mod_path = Path(mod_file).resolve()
                    if mod_path == user_dir_resolved or mod_path.is_relative_to(user_dir_resolved):
                        sys.modules.pop(module_name, None)
                except (OSError, ValueError):
                    continue
        importlib.invalidate_caches()

    @classmethod
    def create_plugin_directory(cls):
        """Ensures the user plugin directory exists."""
        try:
            PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
            log.debug(f"Plugin directory verified at: {PLUGIN_DIR}")
        except Exception as e:
            log.error(f"Failed to create plugin directory {PLUGIN_DIR}: {e}")

    @classmethod
    def get_plugin_files(cls, *, include_user_plugins: bool = True) -> List[Path]:  # noqa: C901
        """
        Returns a deduplicated list of plugin ``.py`` files from both
        ``examples/plugins/`` (if found) and ``~/.synaptipy/plugins/``.

        The user directory takes precedence unless *include_user_plugins* is False
        or a user file is an outdated pre-rename copy (importing ``Synaptipy``) of
        an updated bundled example. A missing bundled plugin dir is silently ignored.
        """
        bundled_dir = _get_bundled_plugin_dir()
        bundled_map = {}
        if bundled_dir is not None and bundled_dir.exists() and bundled_dir.is_dir():
            bundled_map = {p.stem: p for p in sorted(bundled_dir.glob("*.py")) if p.name != "__init__.py"}

        search_dirs = ([bundled_dir] if bundled_dir is not None else []) + (
            [PLUGIN_DIR] if include_user_plugins else []
        )
        seen_stems: dict = {}  # stem -> Path that claimed it first (user wins)
        result: List[Path] = []

        # Collect user plugins first so they shadow examples
        for search_dir in reversed(search_dirs):
            if not (search_dir.exists() and search_dir.is_dir()):
                continue
            is_user_dir = search_dir.resolve() == PLUGIN_DIR.resolve()
            for p_file in sorted(search_dir.glob("*.py")):
                if p_file.name == "__init__.py":
                    continue
                stem = p_file.stem
                if is_user_dir and stem == "ap_repolarization":
                    try:
                        head = p_file.read_text(encoding="utf-8", errors="ignore")[:512]
                    except OSError:
                        head = ""
                    if _has_legacy_capital_synaptipy_import(p_file) or (
                        "Maximum Action Potential Repolarization Rate" in head
                    ):
                        log.info(
                            "Skipping retired legacy example plugin '%s' in %s.",
                            p_file.name,
                            search_dir,
                        )
                        continue
                if is_user_dir and stem in bundled_map:
                    bundled_file = bundled_map[stem]
                    if _has_legacy_capital_synaptipy_import(p_file) and not _has_legacy_capital_synaptipy_import(
                        bundled_file
                    ):
                        log.info(
                            "Skipping outdated pre-rename plugin copy '%s' in %s in favor of "
                            "updated bundled plugin (use Help -> Download Example Plugins to refresh).",
                            p_file.name,
                            search_dir,
                        )
                        continue
                if stem in seen_stems:
                    log.warning(
                        "Plugin name collision: '%s' in %s is shadowed by the "
                        "user copy at %s. The user copy will be used.",
                        p_file.name,
                        search_dir,
                        seen_stems[stem],
                    )
                else:
                    seen_stems[stem] = p_file
                    result.append(p_file)

        return result

    @classmethod
    def _load_single_plugin(cls, p_file: Path) -> Optional[PluginLoadFailure]:  # noqa: C901
        """Attempt to import one plugin file without stopping other plugins."""
        # A plugin can execute registration decorators before a later import or
        # top-level statement fails.  Keep a complete registry snapshot so a
        # reported failure cannot leave a half-loaded analysis visible in the
        # application.
        from synaptipy.core.analysis.registry import AnalysisRegistry

        registry_before = dict(AnalysisRegistry._registry)
        metadata_before = copy.deepcopy(AnalysisRegistry._metadata)
        original_metadata_before = copy.deepcopy(AnalysisRegistry._original_metadata)
        module_name = f"synaptipy_plugin_{p_file.stem}"
        try:
            # Always evict any cached module so @AnalysisRegistry.register
            # decorators fire from the correct file path on every load call.
            # importlib.reload() would re-use the old __spec__ path (which may
            # point to a stale temp directory in tests), so we always do a
            # fresh load instead.
            if module_name in sys.modules:
                del sys.modules[module_name]
            spec = importlib.util.spec_from_file_location(module_name, str(p_file))
            if spec is None or spec.loader is None:
                reason = "Could not create an import specification."
                log.warning("Could not load plugin specification for %s", p_file.name)
                return PluginLoadFailure(p_file, reason)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
            log.info(f"Successfully loaded plugin: {p_file.name}")
            return None
        except ImportError as e:
            cls._restore_registry_after_failed_plugin(
                AnalysisRegistry, registry_before, metadata_before, original_metadata_before, module_name
            )
            missing_mod = str(getattr(e, "name", "") or "")
            if missing_mod == "Synaptipy" or missing_mod.startswith("Synaptipy.") or "'Synaptipy'" in str(e):
                try:
                    raw_src = p_file.read_text(encoding="utf-8")
                    migrated_src = _rewrite_legacy_synaptipy_imports(raw_src)
                    if migrated_src != raw_src:
                        migrated_bytes = migrated_src.encode("utf-8")

                        class _LegacyCompatLoader(importlib.machinery.SourceFileLoader):
                            def get_data(self, _path):
                                return migrated_bytes

                        loader = _LegacyCompatLoader(module_name, str(p_file))
                        spec = importlib.util.spec_from_loader(module_name, loader, origin=str(p_file))
                        if spec is not None and spec.loader is not None:
                            compat_mod = importlib.util.module_from_spec(spec)
                            sys.modules[module_name] = compat_mod
                            spec.loader.exec_module(compat_mod)
                            log.warning(
                                "Loaded legacy plugin '%s' by mapping 'Synaptipy' imports to lowercase "
                                "'synaptipy'. Update imports in %s or use Help -> Download Example Plugins.",
                                p_file.name,
                                p_file,
                            )
                            return None
                except Exception as compat_err:
                    cls._restore_registry_after_failed_plugin(
                        AnalysisRegistry, registry_before, metadata_before, original_metadata_before, module_name
                    )
                    log.error(
                        "Legacy import compatibility failed for '%s': %s",
                        p_file.name,
                        compat_err,
                        exc_info=False,
                    )
                    return PluginLoadFailure(p_file, f"{type(compat_err).__name__}: {compat_err}")
            log.error(f"ImportError while loading plugin '{p_file.name}': {e}", exc_info=False)
            return PluginLoadFailure(p_file, f"ImportError: {e}")
        except SyntaxError as e:
            cls._restore_registry_after_failed_plugin(
                AnalysisRegistry, registry_before, metadata_before, original_metadata_before, module_name
            )
            log.error(f"SyntaxError in plugin '{p_file.name}': {e}", exc_info=False)
            return PluginLoadFailure(p_file, f"SyntaxError: {e}")
        except Exception as e:
            cls._restore_registry_after_failed_plugin(
                AnalysisRegistry, registry_before, metadata_before, original_metadata_before, module_name
            )
            log.error(f"Unexpected error loading plugin '{p_file.name}': {e}", exc_info=False)
            return PluginLoadFailure(p_file, f"{type(e).__name__}: {e}")

    @staticmethod
    def _restore_registry_after_failed_plugin(
        registry, registry_before, metadata_before, original_metadata_before, module_name: str
    ) -> None:
        """Restore the analysis registry and discard a partially imported module."""
        registry._registry.clear()
        registry._registry.update(registry_before)
        registry._metadata.clear()
        registry._metadata.update(metadata_before)
        registry._original_metadata.clear()
        registry._original_metadata.update(original_metadata_before)
        sys.modules.pop(module_name, None)

    @staticmethod
    def _fingerprint_plugin_files(user_plugin_files: List[Path]) -> str:
        """Compute a deterministic SHA-256 content digest across sorted plugin files."""
        hasher = hashlib.sha256()
        for p in sorted(user_plugin_files, key=lambda f: f.name):
            try:
                hasher.update(p.read_bytes())
            except OSError as exc:
                log.warning("Could not read plugin file for fingerprinting: %s (%s)", p, exc)
        return hasher.hexdigest()

    @staticmethod
    def _handle_noninteractive_plugin_trust(*, require_explicit_trust: bool) -> bool:
        """Decide whether unacknowledged user plugins may load without an interactive GUI."""
        if require_explicit_trust:
            log.warning(
                "Blocking unacknowledged external user plugins (require_explicit_trust=True, "
                "no interactive GUI session)."
            )
            return False
        log.warning(
            "Plugin security dialog skipped (no interactive session). "
            "User plugins loaded for this non-interactive process without persisting consent."
        )
        return True

    @staticmethod
    def _show_plugin_security_dialog(app: Any, user_plugin_files: List[Path]) -> bool:
        """Display the modal security confirmation dialog and return True if accepted."""
        from PySide6 import QtCore
        from PySide6.QtWidgets import QMessageBox

        parent_win = app.activeWindow()
        if parent_win is None:
            for widget in app.topLevelWidgets():
                if widget.isVisible():
                    parent_win = widget
                    break
        msg = QMessageBox(parent_win)
        msg.setWindowFlag(QtCore.Qt.WindowType.WindowStaysOnTopHint, True)
        msg.setWindowTitle("Plugin Security Warning")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText("<b>External plugins detected in ~/.synaptipy/plugins/</b>")
        msg.setInformativeText(
            "The following user-provided Python files will be executed with "
            "the same system privileges as Synaptipy:<br><br>"
            + "<br>".join(f"&nbsp;&nbsp;- {p.name}" for p in user_plugin_files)
            + "<br><br>"
            "Only load plugins from sources you trust. "
            "Malicious plugins could modify your data or harm your system."
        )
        msg.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
        msg.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return msg.exec() == QMessageBox.StandardButton.Ok

    @classmethod
    def _warn_user_plugins(  # noqa: C901
        cls,
        user_plugin_files: List[Path],
        *,
        require_explicit_trust: bool = False,
    ) -> bool:
        """Show a one-time security warning when user plugins are about to be loaded.

        User-provided code in ``~/.synaptipy/plugins/`` is executed with the
        same privileges as the running Python process. This dialog informs the
        user before loading and records acknowledgement in settings so it only
        fires once per plugin directory contents hash.

        Args:
            user_plugin_files: List of ``.py`` plugin files from the user directory.
            require_explicit_trust: When ``True`` and no interactive GUI session is
                active, block unacknowledged user plugins instead of loading them.

        Returns:
            ``True`` if loading should proceed, ``False`` if declined or untrusted.
        """
        if not user_plugin_files:
            return True

        fingerprint = cls._fingerprint_plugin_files(user_plugin_files)
        acknowledged_key = "plugin_security_acknowledged"
        last_ack = _read_plugin_setting(acknowledged_key, "", str)
        if last_ack == fingerprint:
            # Ensure GUI QSettings trust hash is mirrored to headless_settings.json for CLI/MCP/batch workers
            try:
                hs_cur = read_headless_settings()
                if hs_cur.get(acknowledged_key) != fingerprint:
                    write_headless_settings({acknowledged_key: fingerprint})
            except Exception as exc:
                log.debug("Could not sync acknowledged plugin hash to headless settings: %s", exc)
            return True
        if last_ack == f"DECLINED:{fingerprint}":
            log.info("Skipping external user plugins previously declined by user.")
            return False

        if "PySide6.QtWidgets" not in sys.modules:
            return cls._handle_noninteractive_plugin_trust(require_explicit_trust=require_explicit_trust)

        try:
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            _offscreen = getattr(app, "platformName", lambda: "")() == "offscreen"
            _testing = bool(os.environ.get("PYTEST_CURRENT_TEST"))
            if app is None or _offscreen or _testing:
                return cls._handle_noninteractive_plugin_trust(require_explicit_trust=require_explicit_trust)

            if not cls._show_plugin_security_dialog(app, user_plugin_files):
                log.info("User declined to load external plugins.")
                _write_plugin_setting(acknowledged_key, f"DECLINED:{fingerprint}")
                return False
        except Exception as exc:
            log.warning("Plugin security dialog could not be shown (%s); blocking untrusted plugins.", exc)
            return False

        _write_plugin_setting(acknowledged_key, fingerprint)
        return True

    @classmethod
    def load_plugins(  # noqa: C901
        cls,
        *,
        require_explicit_trust: bool = False,
        _force_enabled: Optional[bool] = None,
    ) -> List[PluginLoadFailure]:
        """
        Dynamically imports all plugins discovered by ``get_plugin_files()``.

        Plugins from ``examples/plugins/`` are loaded first, then approved user plugins.
        A bad plugin (``ImportError``, ``SyntaxError``, or any other exception)
        is skipped gracefully so it does not crash the main application.

        Loading is skipped entirely when the ``enable_plugins`` setting
        is ``False`` (set via Preferences -> Extensions), unless ``_force_enabled=True``.
        """
        with _PLUGIN_LOCK:
            cls._ensure_core_registry_snapshot()

            is_enabled = (
                bool(_force_enabled)
                if _force_enabled is not None
                else _read_plugin_setting("enable_plugins", True, bool)
            )
            if not is_enabled:
                cls._remove_user_plugin_dir_from_sys_path()
                log.info("Plugin loading is disabled via Preferences (enable_plugins=False). Skipping.")
                return []

            cls.create_plugin_directory()
            all_discovered = cls.get_plugin_files(include_user_plugins=True)

            if not all_discovered:
                cls._remove_user_plugin_dir_from_sys_path()
                log.debug("No plugins found.")
                return []

            log.info("Discovered %d plugin(s). Attempting to load...", len(all_discovered))

            # Separate user plugins (require security confirmation) from bundled examples.
            user_dir_resolved = PLUGIN_DIR.resolve()
            user_plugins = [
                p for p in (sorted(PLUGIN_DIR.glob("*.py")) if PLUGIN_DIR.is_dir() else []) if p.name != "__init__.py"
            ]
            user_plugins_approved = bool(user_plugins) and cls._warn_user_plugins(
                user_plugins, require_explicit_trust=require_explicit_trust
            )
            if not user_plugins_approved:
                # Never expose ~/.synaptipy/plugins on sys.path or allow untrusted user plugins to shadow bundled ones
                cls._remove_user_plugin_dir_from_sys_path()
                plugin_files = [
                    p
                    for p in cls.get_plugin_files(include_user_plugins=False)
                    if p.parent.resolve() != user_dir_resolved
                ]
                if not plugin_files:
                    log.info("No example plugins to load after skipping external plugins.")
                    return []
            else:
                plugin_files = all_discovered

            # Only add approved plugin directories to sys.path.
            bundled_dir = _get_bundled_plugin_dir()
            sys_path_dirs: List[Path] = []
            if bundled_dir is not None:
                sys_path_dirs.append(bundled_dir)
            if user_plugins_approved:
                sys_path_dirs.append(PLUGIN_DIR)
            for search_dir in sys_path_dirs:
                dir_str = str(search_dir)
                if search_dir.is_dir() and dir_str not in sys.path:
                    sys.path.insert(0, dir_str)

            failures = []
            for p_file in plugin_files:
                failure = cls._load_single_plugin(p_file)
                if failure is not None:
                    failures.append(failure)

            log.info("Finished loading plugins (%d failed).", len(failures))
            return failures

    @classmethod
    def reload_plugins(
        cls,
        enabled: Optional[bool] = None,
        *,
        require_explicit_trust: bool = False,
    ) -> Optional[List[PluginLoadFailure]]:
        """
        Hot-reload plugins without restarting the application.

        Purges all plugin-contributed analyses from ``AnalysisRegistry``,
        then re-loads plugins if *enabled* (or the ``enable_plugins`` setting) is ``True``.
        Returns ``None`` when the user cancels the security confirmation.
        """
        from synaptipy.core.analysis.registry import AnalysisRegistry

        with _PLUGIN_LOCK:
            cls._ensure_core_registry_snapshot()

            eff_enabled = bool(enabled) if enabled is not None else _read_plugin_setting("enable_plugins", True, bool)

            if not eff_enabled:
                AnalysisRegistry.unregister_plugins()
                cls._purge_plugin_modules()
                cls._remove_user_plugin_dir_from_sys_path()
                log.info("Plugin reload: enable_plugins is False - plugins will not be re-loaded.")
                return []

            cls.create_plugin_directory()
            plugin_files = cls.get_plugin_files(include_user_plugins=True)

            if not plugin_files:
                log.debug("No plugins found during hot-reload.")
                AnalysisRegistry.unregister_plugins()
                cls._purge_plugin_modules()
                cls._remove_user_plugin_dir_from_sys_path()
                return []

            # Confirm changed user code *before* discarding working registrations.
            user_plugins = [
                p for p in (sorted(PLUGIN_DIR.glob("*.py")) if PLUGIN_DIR.is_dir() else []) if p.name != "__init__.py"
            ]
            if user_plugins and not cls._warn_user_plugins(user_plugins, require_explicit_trust=require_explicit_trust):
                if not require_explicit_trust:
                    log.info("Plugin reload cancelled; keeping the currently loaded plugins.")
                    return None
                log.info("Skipping unapproved external user plugins during explicit-trust reload.")

            AnalysisRegistry.unregister_plugins()
            cls._purge_plugin_modules()
            log.debug("Plugin analyses unregistered for hot-reload.")

            log.info("Hot-reloading %d plugin(s)...", len(plugin_files))

            failures = cls.load_plugins(
                require_explicit_trust=require_explicit_trust,
                _force_enabled=eff_enabled,
            )
            log.info("Hot-reload complete (%d failed).", len(failures))
            return failures
