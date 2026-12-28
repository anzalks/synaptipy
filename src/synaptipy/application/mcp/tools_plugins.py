"""
Plugin draft authoring, validation, inspection, and reload MCP tools.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import sys
from pathlib import Path
from typing import Any, Callable


def _is_user_plugin_path(path: Path, user_dir: Path) -> bool:
    """Return True if *path* resides inside the user's plugin directory."""
    try:
        resolved = path.resolve(strict=False)
        resolved_user = user_dir.resolve(strict=False)
        return resolved == resolved_user or resolved.is_relative_to(resolved_user)
    except (OSError, ValueError):
        return False


def list_plugin_drafts_impl() -> dict[str, Any]:
    """Return summaries of all saved plugin drafts and their validation states."""
    from synaptipy.application.plugin_drafts import store

    reviews = store.list_reviews()
    items: list[dict[str, Any]] = []
    sorted_reviews = sorted(reviews, key=lambda r: (str(r.get("name", "")), str(r.get("draft_id", ""))))
    for review in sorted_reviews:
        validation = review.get("validation")
        has_report = isinstance(validation, dict)
        items.append(
            {
                "draft_id": review.get("draft_id"),
                "name": review.get("name"),
                "revision": review.get("revision"),
                "definition": review.get("definition"),
                "validated": has_report,
                "passed": validation.get("passed") if has_report else None,
                "failures": list(validation.get("failures", [])) if has_report else [],
            }
        )
    return {
        "count": len(items),
        "draft_dir": str(store.DRAFT_DIR),
        "drafts": items,
    }


def list_loaded_plugins_impl(ws: Any) -> dict[str, Any]:
    """List discovered plugin files and currently registered non-core plugin analyses."""
    if hasattr(ws, "list_loaded_plugins") and callable(ws.list_loaded_plugins):
        delegated = ws.list_loaded_plugins()
        if isinstance(delegated, dict):
            result = dict(delegated)
            result.setdefault("count", len(result.get("loaded_plugin_analyses", [])))
            return result

    from synaptipy.application import plugin_manager
    from synaptipy.core.analysis.registry import AnalysisRegistry

    plugin_manager.PluginManager._ensure_core_registry_snapshot()
    core_names = set(AnalysisRegistry._core_analyses)
    loaded_analyses = sorted(name for name in AnalysisRegistry.list_registered() if name not in core_names)
    files = [
        {
            "stem": path.stem,
            "filename": path.name,
            "path": str(path),
            "is_user_plugin": _is_user_plugin_path(path, plugin_manager.PLUGIN_DIR),
            "module_loaded": f"synaptipy_plugin_{path.stem}" in sys.modules,
        }
        for path in plugin_manager.PluginManager.get_plugin_files()
    ]
    return {
        "user_plugin_dir": str(plugin_manager.PLUGIN_DIR),
        "discovered_plugin_files": files,
        "loaded_plugin_analyses": loaded_analyses,
        "count": len(loaded_analyses),
    }


def reload_approved_plugins_impl(ws: Any) -> dict[str, Any]:
    """Reload bundled and explicitly GUI-approved user plugins without executing unapproved code."""
    if hasattr(ws, "reload_approved_plugins") and callable(ws.reload_approved_plugins):
        delegated = ws.reload_approved_plugins()
        if isinstance(delegated, dict):
            result = dict(delegated)
            result.setdefault("reloaded", True)
            result.setdefault("count", len(result.get("loaded_plugin_analyses", [])))
            return result

    from synaptipy.application.plugin_manager import PluginManager
    from synaptipy.core.analysis.registry import AnalysisRegistry

    PluginManager._ensure_core_registry_snapshot()
    try:
        failures = PluginManager.reload_plugins(require_explicit_trust=True)
    except TypeError:
        failures = PluginManager.reload_plugins()

    core_names = set(AnalysisRegistry._core_analyses)
    loaded_analyses = sorted(name for name in AnalysisRegistry.list_registered() if name not in core_names)
    failure_dicts = [
        {"file": item.path.name, "path": str(item.path), "reason": str(item.reason)} for item in (failures or [])
    ]
    return {
        "reloaded": True,
        "require_explicit_plugin_trust": True,
        "loaded_plugin_analyses": loaded_analyses,
        "count": len(loaded_analyses),
        "load_failures": failure_dicts,
    }


def register_draft_only_tools(server: Any) -> None:
    """Register strictly the three plugin draft tools for mode='drafts'."""
    from synaptipy.application.plugin_drafts.server import (
        get_plugin_context,
        save_plugin_draft,
        validate_plugin_draft,
    )

    from ._sdk_compat import add_mcp_tool

    for tool in (get_plugin_context, save_plugin_draft, validate_plugin_draft):
        add_mcp_tool(server, tool, structured_output=True)


def register_full_plugin_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register the complete six-tool plugin lifecycle group for mode='full'."""
    register_draft_only_tools(server)

    def list_plugin_drafts() -> dict[str, Any]:
        """List saved plugin drafts and their latest isolated validation results."""
        return list_plugin_drafts_impl()

    def list_loaded_plugins() -> dict[str, Any]:
        """List discovered plugin files and currently registered approved plugin analyses."""
        return list_loaded_plugins_impl(get_workspace())

    def reload_approved_plugins() -> dict[str, Any]:
        """Reload bundled and explicitly GUI-approved user plugins (require_explicit_plugin_trust=True)."""
        return reload_approved_plugins_impl(get_workspace())

    from ._sdk_compat import add_mcp_tool

    for tool in (list_plugin_drafts, list_loaded_plugins, reload_approved_plugins):
        add_mcp_tool(server, tool, structured_output=True)
