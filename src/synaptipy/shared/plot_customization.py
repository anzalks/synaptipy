#!/usr/bin/env python3
"""
Centralized Plot Customization for Synaptipy

This module provides a unified system for managing plot styling preferences
including colors, line widths, and transparency for different plot types.

Author: Anzal K Shahul
Email: anzal.ks@gmail.com
"""

import logging
import math
from typing import Any, Dict, Optional, Tuple

import pyqtgraph as pg
from PySide6 import QtCore

from synaptipy.shared.constants import APP_NAME

log = logging.getLogger(__name__)

# --- Performance Mode Flag ---
_force_opaque_trials = False  # Global flag


def set_force_opaque_trials(force_opaque: bool):
    """Globally enable/disable forcing opaque trial plots for performance."""
    global _force_opaque_trials
    if _force_opaque_trials == force_opaque:
        return  # Avoid unnecessary updates
    _force_opaque_trials = force_opaque
    log.debug(f"Setting force_opaque_trials globally to: {_force_opaque_trials}")
    # Trigger a preference update signal so plots refresh immediately
    manager = get_plot_customization_manager()
    manager._pen_cache.clear()  # Clear cache to force pen regeneration
    manager._settings.setValue("performance/force_opaque_trials", _force_opaque_trials)
    QtCore.QTimer.singleShot(0, manager._settings.sync)
    # Direct emission for immediate response
    _plot_signals.preferences_updated.emit()


def get_force_opaque_trials() -> bool:
    """Check if trial plots should be forced opaque."""
    return _force_opaque_trials


# --- End Performance Mode Flag ---


# Global signal for plot customization updates
class PlotCustomizationSignals(QtCore.QObject):
    """Global signals for plot customization updates."""

    preferences_updated = QtCore.Signal()


# Global signal instance
_plot_signals = PlotCustomizationSignals()

# Debouncing mechanism
_update_timer = None


def _debounced_emit_preferences_updated():
    """Emit preferences updated signal with debouncing to prevent rapid successive emissions."""
    global _update_timer

    try:
        if _update_timer is None:
            _update_timer = QtCore.QTimer()
            _update_timer.setSingleShot(True)
            _update_timer.timeout.connect(_plot_signals.preferences_updated.emit)

        # Reset timer - will emit signal after 100ms of no updates
        _update_timer.start(100)
        log.debug("Timer started successfully")
    except Exception as e:
        # If timer fails, emit signal immediately as fallback
        log.debug(f"Timer failed: {e}")
        log.warning(f"Debouncing failed, emitting signal immediately: {e}")
        _plot_signals.preferences_updated.emit()
        log.debug("Fallback signal emitted")


class PlotCustomizationManager:
    """
    Centralized manager for plot customization settings.

    This class manages all plotting preferences and provides methods to
    retrieve styled pens and brushes for different plot types.
    """

    def __init__(self):
        """Initialize with default plotting preferences."""
        global _force_opaque_trials
        self._settings = QtCore.QSettings(APP_NAME, "PlotCustomization")
        self._load_defaults()
        self._load_user_preferences()
        _force_opaque_trials = self._settings.value("performance/force_opaque_trials", False, type=bool)

        # Cache for pens to avoid recreating them every time
        self._pen_cache = {}
        self._cache_dirty = False

    def _load_defaults(self):
        """Set default plotting preferences."""
        # Import original constants to maintain backward compatibility
        try:
            from .constants import AVERAGE_COLOR, TRIAL_ALPHA, TRIAL_COLOR

            # Convert RGB tuple to hex string
            if isinstance(TRIAL_COLOR, (tuple, list)) and len(TRIAL_COLOR) >= 3:
                trial_color = f"#{TRIAL_COLOR[0]:02x}{TRIAL_COLOR[1]:02x}{TRIAL_COLOR[2]:02x}"
            else:
                trial_color = "#377eb8"  # Fallback to matplotlib blue

            if isinstance(AVERAGE_COLOR, (tuple, list)) and len(AVERAGE_COLOR) >= 3:
                average_color = f"#{AVERAGE_COLOR[0]:02x}{AVERAGE_COLOR[1]:02x}{AVERAGE_COLOR[2]:02x}"
            else:
                average_color = "#000000"  # Fallback to black

            # Convert alpha from 0-255 to 0-100 percentage
            if isinstance(TRIAL_ALPHA, (int, float)):
                trial_transparency = max(0, min(100, int((TRIAL_ALPHA / 255.0) * 100)))
            else:
                trial_transparency = 100  # Default to fully opaque

            log.debug(
                f"Loaded constants: TRIAL_COLOR={TRIAL_COLOR} -> {trial_color}, "
                f"AVERAGE_COLOR={AVERAGE_COLOR} -> {average_color}, "
                f"TRIAL_ALPHA={TRIAL_ALPHA} -> {trial_transparency}%"
            )
        except ImportError:
            # Fallback to hardcoded values if constants not available
            trial_color = "#377eb8"  # Matplotlib blue
            average_color = "#000000"  # Black
            trial_transparency = 100
            log.debug("Using fallback colors (constants not available)")

        # Get default pen width from constants
        try:
            from .constants import DEFAULT_PLOT_PEN_WIDTH

            default_width = DEFAULT_PLOT_PEN_WIDTH
        except ImportError:
            default_width = 1

        self.defaults = {
            "average": {
                "color": average_color,
                "width": default_width,  # Use constant (1 pixel)
                "opacity": 100,  # 100% = fully opaque (alpha 1.0)
            },
            "single_trial": {
                "color": trial_color,
                "width": default_width,  # Use constant (1 pixel)
                "opacity": trial_transparency,
            },
            "grid": {
                "enabled": True,  # Whether grid is visible
                "color": "#808080",  # Gray
                "width": default_width,  # Use constant (1 pixel)
                "opacity": 70,  # 70% = 70% opaque (alpha 0.7)
            },
            # --- Advanced analysis marker styling ---
            "scatter_points": {
                "color": "#000000",  # Semi-transparent black scatter markers on plot canvas
                "opacity": 65,
                "size": 8,  # Symbol size in pixels
                "symbol": "o",  # 'o', 't', 'd', 's', '+', 'star'
            },
            "selection_windows": {
                "color": "#00aaff",  # Cyan-blue
                "opacity": 30,  # Semi-transparent fill
                "line_style": "dash",  # 'solid', 'dash', 'dot', 'dashdot'
            },
            "auc_fill": {
                "color": "#ff7f0e",  # Matplotlib orange (shared color with event_fit_overlay, translucent fill)
                "opacity": 25,  # 25% translucent area fill so trace, baseline, and crisp fit curve remain clear
            },
            "hv_lines": {
                "color": "#ff0000",  # Red
                "opacity": 80,
                "width": default_width,
                "line_style": "dash",  # 'solid', 'dash', 'dot', 'dashdot'
            },
            # --- Visual validation overlays (Phase 10) ---
            "trace_overlay": {
                "color": "#ff7f0e",  # Matplotlib orange - highlights analyzed regions on the raw trace
                "width": 2.5,
                "opacity": 60,
            },
            "event_fit_overlay": {
                "color": "#ff7f0e",  # Same Matplotlib orange as auc_fill, high opacity for crisp fitted curve
                "width": 2.5,
                "opacity": 95,
            },
            "baseline_overlay": {
                "color": "#2ca02c",  # Distinct Matplotlib green for baseline / extrapolated baseline curves
                "width": 2,
                "opacity": 85,
                "line_style": "dash",
            },
            "blanked_spike": {
                "color": "#9467bd",  # Distinct Matplotlib purple for blanked spike + fall-off curves and fitted AUCs
                "width": 2.2,
                "opacity": 28,
                "line_style": "solid",
            },
        }

    def _load_user_preferences(self):  # noqa: C901
        """Load user preferences from QSettings."""
        try:
            # Check if we have old preferences that need to be cleared
            needs_reset = False

            for plot_type in self.defaults.keys():
                for property_name in self.defaults[plot_type].keys():
                    key = f"{plot_type}/{property_name}"
                    default_value = self.defaults[plot_type][property_name]

                    if property_name in ["transparency", "opacity"]:
                        value = self._settings.value(key, default_value, type=int)
                    elif property_name == "width":
                        value = self._settings.value(key, default_value, type=float)
                    elif property_name == "enabled":
                        value = self._settings.value(key, default_value, type=bool)
                    else:
                        value = self._settings.value(key, default_value)

                    # Check if this is an old preference that needs to be reset
                    if plot_type == "average" and property_name == "color" and value == "orange":
                        log.debug("Detected old orange average color preference - will reset to defaults")
                        needs_reset = True
                    elif plot_type == "single_trial" and property_name == "color" and value == "orange":
                        log.debug("Detected old orange single trial color preference - will reset to defaults")
                        needs_reset = True
                    elif plot_type == "single_trial" and property_name == "width" and value == 3:
                        log.debug("Detected old width 3 preference - will reset to defaults")
                        needs_reset = True
                    elif (
                        plot_type == "trace_overlay"
                        and property_name == "color"
                        and str(value).strip().lower() == "#00cfff"
                    ):
                        log.debug("Migrating legacy cyan trace_overlay preference (#00cfff) to Matplotlib orange")
                        value = "#ff7f0e"
                        self._settings.setValue(key, value)
                    elif (
                        plot_type == "event_fit_overlay"
                        and property_name == "color"
                        and str(value).strip().lower() in ("#ff9900", "#00cfff")
                    ):
                        log.debug("Migrating legacy event_fit_overlay color to Matplotlib orange (#ff7f0e)")
                        value = "#ff7f0e"
                        self._settings.setValue(key, value)
                    elif (
                        plot_type == "scatter_points"
                        and property_name == "color"
                        and str(value).strip().lower() in ("#e41a1c", "#ffffff", "white")
                    ):
                        log.debug("Migrating legacy scatter_points color to semi-transparent black (#000000)")
                        value = "#000000"
                        self._settings.setValue(key, value)
                        if self._settings.value("scatter_points/opacity", 65, type=int) == 100:
                            self._settings.setValue("scatter_points/opacity", 65)

                    self.defaults[plot_type][property_name] = value
                    log.debug(f"Loaded preference: {plot_type}/{property_name} = {value}")

            # If we detected old preferences, reset to defaults
            if needs_reset:
                log.debug("Old preferences detected - resetting to new defaults")
                self._load_defaults()  # Reload the defaults
                # Clear the old preferences from QSettings
                for plot_type in self.defaults.keys():
                    for property_name in self.defaults[plot_type].keys():
                        key = f"{plot_type}/{property_name}"
                        self._settings.remove(key)
                # Async sync to prevent blocking
                QtCore.QTimer.singleShot(0, self._settings.sync)
                log.debug("Old preferences cleared from QSettings")

            log.debug("User plot preferences loaded successfully")
            log.debug(f"Final defaults: {self.defaults}")
        except Exception as e:
            log.warning(f"Failed to load user plot preferences: {e}")

    def save_preferences(self):
        """Save current preferences to QSettings."""
        try:
            for plot_type in self.defaults.keys():
                for property_name in self.defaults[plot_type].keys():
                    key = f"{plot_type}/{property_name}"
                    value = self.defaults[plot_type][property_name]
                    self._settings.setValue(key, value)
                    log.debug(f"Saving preference: {key} = {value}")

            # Async sync
            QtCore.QTimer.singleShot(0, self._settings.sync)
            log.debug("Plot preferences saved successfully")

            # Clear pen cache since preferences changed
            self._pen_cache.clear()
            self._cache_dirty = False  # Reset cache state
            log.debug("Cleared pen cache after preference change")

            # Emit signal to notify about preference changes (queued to keep UI responsive)
            try:
                QtCore.QTimer.singleShot(0, _plot_signals.preferences_updated.emit)
            except Exception:
                _plot_signals.preferences_updated.emit()
            log.debug("Scheduled plot preferences update signal (queued)")

        except Exception as e:
            log.error(f"Failed to save plot preferences: {e}")

    def get_average_pen(self) -> pg.mkPen:
        """Get pen for average plots."""
        # Check cache first
        cached_pen = self._get_cached_pen("average")
        if cached_pen:
            return cached_pen

        # Create new pen with proper opacity handling
        color_str = self.defaults["average"]["color"]
        width = self._safe_width(self.defaults["average"]["width"])
        opacity = self._safe_opacity(self.defaults["average"]["opacity"])
        alpha = opacity / 100.0
        color = self._make_qcolor(color_str, opacity, fallback="#000000")

        pen = pg.mkPen(color=color, width=width)
        log.debug(
            f"Created average pen: color={color}, width={width}, alpha={color.alpha()} "
            f"(opacity: {opacity}%, alpha: {alpha:.3f})"
        )
        self._cache_pen("average", pen)
        return pen

    def get_single_trial_pen(self, trial_index: int = 0, force_opaque: bool = False) -> pg.mkPen:
        """Get pen for single trial plots (100% opaque when *force_opaque* is True for solo-trial views)."""
        effective_opaque = bool(force_opaque or _force_opaque_trials)
        cache_key = f"single_trial_{trial_index}_opaque" if effective_opaque else f"single_trial_{trial_index}"
        cached_pen = self._get_cached_pen(cache_key)
        if cached_pen:
            return cached_pen

        color_str = self.defaults["single_trial"]["color"]
        width = self._safe_width(self.defaults["single_trial"]["width"])
        opacity = 100 if effective_opaque else self._safe_opacity(self.defaults["single_trial"]["opacity"])
        alpha = opacity / 100.0

        color = self._make_qcolor(color_str, round(alpha * 100), fallback="#377eb8")

        pen = pg.mkPen(color=color, width=width)
        log.debug(
            f"Created single trial pen: color={color}, width={width}, alpha={color.alpha()} "
            f"(opacity: {opacity}%, alpha: {alpha:.3f}, force_opaque: {effective_opaque})"
        )
        self._cache_pen(cache_key, pen)
        return pen

    def get_grid_pen(self) -> Optional[pg.mkPen]:
        """Get pen for grid lines. Returns None if grid is disabled."""
        # Check if grid is enabled
        if not self.defaults["grid"]["enabled"]:
            return None

        # Check cache first
        cached_pen = self._get_cached_pen("grid")
        if cached_pen:
            return cached_pen

        # Create new pen with proper opacity handling
        width = self._safe_width(self.defaults["grid"]["width"])
        opacity = self._safe_opacity(self.defaults["grid"]["opacity"])

        # Convert opacity to alpha: opacity 100% = fully opaque (alpha 1.0), opacity 0% = invisible (alpha 0.0)
        alpha = opacity / 100.0

        # Grid colour is intentionally fixed to black by the customization UI.
        color = self._make_qcolor("#000000", opacity, fallback="#000000")

        pen = pg.mkPen(color=color, width=width)
        log.debug(
            f"Created grid pen: color={color}, width={width}, alpha={color.alpha()} "
            f"(opacity: {opacity}%, alpha: {alpha:.3f})"
        )
        self._cache_pen("grid", pen)
        return pen

    def is_grid_enabled(self) -> bool:
        """Check if grid is currently enabled."""
        return self.defaults["grid"]["enabled"]

    def has_preferences_changed(self, new_preferences: Dict[str, Dict[str, Any]]) -> bool:
        """Check if the given preferences differ from current ones."""
        try:
            for plot_type in new_preferences:
                if plot_type not in self.defaults:
                    return True
                for property_name in new_preferences[plot_type]:
                    if property_name not in self.defaults[plot_type]:
                        return True
                    if self.defaults[plot_type][property_name] != new_preferences[plot_type][property_name]:
                        return True
            return False
        except Exception as e:
            log.warning(f"Could not check preference changes: {e}")
            return True  # Assume changed if we can't check

    def update_preferences_batch(  # noqa: C901
        self, new_preferences: Dict[str, Dict[str, Any]], emit_signal: bool = True
    ):
        """Update multiple preferences at once and optionally emit signal."""
        try:
            # Check if anything actually changed
            if not self.has_preferences_changed(new_preferences):
                log.debug("No preference changes detected - skipping update")
                return False

            # Update all preferences
            for plot_type in new_preferences:
                if plot_type in self.defaults:
                    for property_name in new_preferences[plot_type]:
                        if property_name in self.defaults[plot_type]:
                            self.defaults[plot_type][property_name] = new_preferences[plot_type][property_name]

            # Clear and reset pen cache so subsequent get_* calls create and reuse fresh pens once
            try:
                self._pen_cache.clear()
            except Exception as e:
                log.debug(f"Could not clear pen cache: {e}")
            self._cache_dirty = False

            # Save to QSettings for persistence
            for plot_type in self.defaults.keys():
                for property_name in self.defaults[plot_type].keys():
                    key = f"{plot_type}/{property_name}"
                    value = self.defaults[plot_type][property_name]
                    self._settings.setValue(key, value)
            # Async sync
            QtCore.QTimer.singleShot(0, self._settings.sync)

            log.debug("Updated preferences in batch, saved to QSettings, and reset pen cache")

            # Emit signal if requested (queued to allow dialogs to close first)
            if emit_signal:
                try:
                    QtCore.QTimer.singleShot(0, _plot_signals.preferences_updated.emit)
                except Exception:
                    _plot_signals.preferences_updated.emit()
                log.debug("Scheduled preferences update signal after batch update (queued)")

            return True

        except Exception as e:
            log.error(f"Failed to update preferences in batch: {e}")
            return False

    def update_preference(self, plot_type: str, property_name: str, value: Any):
        """Update a specific preference."""
        if plot_type in self.defaults and property_name in self.defaults[plot_type]:
            self.defaults[plot_type][property_name] = value
            # Mark cache as dirty when preferences change
            self._cache_dirty = True
            log.debug(f"Updated {plot_type}/{property_name} to {value}")
        else:
            log.warning(f"Invalid preference: {plot_type}/{property_name}")

    def _get_cached_pen(self, plot_type: str) -> Optional[pg.mkPen]:
        """Get a cached pen if available; flush stale cache once when dirty."""
        if self._cache_dirty:
            self._pen_cache.clear()
            self._cache_dirty = False
        if plot_type in self._pen_cache:
            log.debug(f"Cache HIT for {plot_type} pen")
            return self._pen_cache[plot_type]
        log.debug(f"Cache MISS for {plot_type} pen")
        return None

    def _cache_pen(self, plot_type: str, pen: pg.mkPen):
        """Cache a pen for future use."""
        self._pen_cache[plot_type] = pen

    def get_all_preferences(self) -> Dict[str, Dict[str, Any]]:
        """Get all current preferences."""
        return self.defaults.copy()

    def reset_to_defaults(self):
        """Reset all preferences to default values."""
        self._load_defaults()
        # Clear any saved preferences in QSettings
        try:
            for plot_type in self.defaults.keys():
                for property_name in self.defaults[plot_type].keys():
                    key = f"{plot_type}/{property_name}"
                    self._settings.remove(key)
            # Async sync
            QtCore.QTimer.singleShot(0, self._settings.sync)
            log.debug("Cleared saved preferences from QSettings")
        except Exception as e:
            log.warning(f"Failed to clear saved preferences: {e}")

        # Clear pen cache and mark as dirty
        self._pen_cache.clear()
        self._cache_dirty = True
        log.debug("Plot preferences reset to defaults")

        # Emit signal to notify about preference changes (queued to keep UI responsive)
        try:
            QtCore.QTimer.singleShot(0, _plot_signals.preferences_updated.emit)
        except Exception:
            _plot_signals.preferences_updated.emit()
        log.debug("Scheduled preferences update signal after reset (queued)")

    def update_grid_visibility(self, plot_widgets: list):  # noqa: C901
        """Update grid visibility for a list of plot widgets."""
        try:
            if not plot_widgets:
                return

            is_enabled = self.defaults["grid"]["enabled"]
            grid_pen = self.get_grid_pen() if is_enabled else None

            for plot_widget in plot_widgets:
                try:
                    if hasattr(plot_widget, "showGrid"):
                        if is_enabled and grid_pen:
                            # Get alpha value from pen color
                            alpha = 0.3  # Default alpha
                            if hasattr(grid_pen, "color") and hasattr(grid_pen.color(), "alpha"):
                                alpha = grid_pen.color().alpha() / 255.0
                                log.debug(f"Using grid pen alpha: {alpha} (opacity: {alpha * 100:.1f}%)")
                            else:
                                log.debug("Using default grid alpha: 0.3")

                            plot_widget.showGrid(x=True, y=True, alpha=alpha)
                        else:
                            plot_widget.showGrid(x=False, y=False)

                    # Also try to update PlotItem if available
                    if hasattr(plot_widget, "getPlotItem"):
                        plot_item = plot_widget.getPlotItem()
                        if plot_item and hasattr(plot_item, "showGrid"):
                            if is_enabled and grid_pen:
                                # Get alpha value from pen color
                                alpha = 0.3  # Default alpha
                                if hasattr(grid_pen, "color") and hasattr(grid_pen.color(), "alpha"):
                                    alpha = grid_pen.color().alpha() / 255.0
                                    log.debug(f"Using grid pen alpha: {alpha} (opacity: {alpha * 100:.1f}%)")
                                else:
                                    log.debug("Using default grid alpha: 0.3")

                                plot_item.showGrid(x=True, y=True, alpha=alpha)
                            else:
                                plot_item.showGrid(x=False, y=False)

                except Exception as e:
                    log.debug(f"Could not update grid for plot widget: {e}")
                    continue

            log.debug(f"Updated grid visibility for {len(plot_widgets)} plot widgets (enabled: {is_enabled})")

        except Exception as e:
            log.warning(f"Failed to update grid visibility: {e}")

    def update_plot_pens(self, plot_widgets: list):  # noqa: C901
        """Update plot pens for existing plots when preferences change."""
        try:
            if not plot_widgets:
                return

            # Get current pens
            average_pen = self.get_average_pen()
            single_trial_pen = self.get_single_trial_pen()

            for plot_widget in plot_widgets:
                try:
                    target_item = None
                    if isinstance(plot_widget, pg.PlotItem):
                        target_item = plot_widget
                    elif hasattr(plot_widget, "getPlotItem"):
                        target_item = plot_widget.getPlotItem()
                    elif hasattr(plot_widget, "plotItem") and callable(plot_widget.plotItem):
                        target_item = plot_widget.plotItem()

                    if target_item is not None:
                        self._update_plot_item_pens(target_item, average_pen, single_trial_pen)
                        self.update_grid_visibility([target_item])

                except Exception as e:
                    log.debug(f"Could not update pens for plot widget: {e}")
                    continue

            log.debug(f"Updated plot pens for {len(plot_widgets)} plot widgets")

        except Exception as e:
            log.warning(f"Failed to update plot pens: {e}")

    def _update_plot_item_pens(self, plot_item, average_pen, single_trial_pen):  # noqa: C901
        """Update pens/brushes for traces and tagged analysis overlays in a PlotItem."""
        try:
            if not plot_item or not hasattr(plot_item, "items"):
                return

            trace_overlay_pen = get_trace_overlay_pen()
            fit_overlay_pen = get_event_fit_overlay_pen()
            baseline_overlay_pen = get_baseline_overlay_pen()
            blanked_spike_brush = get_blanked_spike_brush()
            blanked_spike_pen = get_blanked_spike_pen()
            solo_trial_pen = self.get_single_trial_pen(force_opaque=True)
            hv_pen = self.get_hv_line_pen()
            sel_brush = self.get_selection_window_brush()
            sel_pen = self.get_selection_window_pen()
            auc_brush = self.get_auc_brush()
            scatter_pen, scatter_brush = self.get_scatter_pen_and_brush()
            scatter_size = self.get_scatter_size()
            scatter_symbol = self.get_scatter_symbol()

            for item in plot_item.items:
                role = getattr(item, "_synaptipy_role", None)
                if role == "skip_pen_update" or role in ("bracket", "artifact_overlay", "cursor_connector"):
                    continue
                if role == "baseline_overlay":
                    item.setPen(baseline_overlay_pen)
                    continue
                if role == "baseline_calc_trace":
                    bl_solid_brush, bl_solid_pen, bl_trace_pen = get_baseline_window_brush_and_pens()
                    item.setPen(bl_trace_pen)
                    continue
                if role == "baseline_window_region" and isinstance(item, pg.LinearRegionItem):
                    bl_solid_brush, bl_solid_pen, _ = get_baseline_window_brush_and_pens()
                    item.setBrush(bl_solid_brush)
                    for line in getattr(item, "lines", []):
                        line.setPen(bl_solid_pen)
                    continue
                if role == "blanked_spike_fill" and isinstance(item, pg.FillBetweenItem):
                    item.setBrush(blanked_spike_brush)
                    continue
                if role == "blanked_spike_outline":
                    item.setPen(blanked_spike_pen)
                    continue
                if role == "blanked_spike_region" and isinstance(item, pg.LinearRegionItem):
                    item.setBrush(get_blanked_spike_region_brush())
                    for line in getattr(item, "lines", []):
                        line.setPen(blanked_spike_pen)
                    continue
                if role == "trace_overlay":
                    item.setPen(trace_overlay_pen)
                    continue
                if role in ("overlay_fit", "event_fit_overlay"):
                    item.setPen(fit_overlay_pen)
                    continue
                if role == "hv_line" and isinstance(item, pg.InfiniteLine):
                    item.setPen(hv_pen)
                    continue
                if role == "selection_window" and isinstance(item, pg.LinearRegionItem):
                    item.setBrush(sel_brush)
                    for line in getattr(item, "lines", []):
                        line.setPen(sel_pen)
                    continue
                if role == "auc_fill" and isinstance(item, pg.FillBetweenItem):
                    item.setBrush(auc_brush)
                    continue
                if role == "scatter_markers" and isinstance(item, pg.ScatterPlotItem):
                    if not getattr(item, "_synaptipy_fixed_color", False):
                        item.setPen(scatter_pen)
                        item.setBrush(scatter_brush)
                    item.setSize(scatter_size)
                    if not getattr(item, "_synaptipy_fixed_symbol", False):
                        item.setSymbol(scatter_symbol)
                    continue

                if isinstance(item, (pg.PlotDataItem, pg.PlotCurveItem)) and hasattr(item, "opts"):
                    raw_name = item.opts.get("name") or ""
                    item_name = str(raw_name).lower()
                    if "average" in item_name or "avg" in item_name:
                        item.setPen(average_pen)
                        log.debug(f"Updated average pen for item: {item_name}")
                    elif getattr(item, "_synaptipy_solo_trial", False):
                        item.setPen(solo_trial_pen)
                    else:
                        item.setPen(single_trial_pen)
                        log.debug(f"Updated single trial pen for item: {item_name}")

        except Exception as e:
            log.debug(f"Could not update plot item pens: {e}")

    @staticmethod
    def _safe_opacity(value: Any, default: int = 100) -> int:
        """Coerce persisted opacity safely into the UI's 0–100 range."""
        try:
            return max(0, min(100, int(float(value))))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _safe_width(value: Any, default: float = 1.0) -> float:
        """Coerce persisted pen widths to finite positive values."""
        try:
            width = float(value)
            return width if math.isfinite(width) and width > 0 else default
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _safe_size(value: Any, default: int = 8) -> int:
        """Coerce persisted marker sizes to a finite positive integer."""
        try:
            size = int(float(value))
            return size if size > 0 else default
        except (TypeError, ValueError):
            return default

    def _make_qcolor(self, color_str: Any, opacity: Any, fallback: str = "#000000"):
        """Convert a persisted colour safely, falling back when it is invalid."""
        from PySide6.QtGui import QColor

        color = QColor(str(color_str))
        if not color.isValid():
            log.warning("Invalid saved plot colour %r; using %s.", color_str, fallback)
            color = QColor(fallback)
        color.setAlpha(int(self._safe_opacity(opacity) / 100.0 * 255))
        return color

    @staticmethod
    def _line_style_to_qt(style: str):
        """Map a line-style name to the corresponding Qt.PenStyle."""
        from PySide6.QtCore import Qt

        mapping = {
            "solid": Qt.PenStyle.SolidLine,
            "dash": Qt.PenStyle.DashLine,
            "dot": Qt.PenStyle.DotLine,
            "dashdot": Qt.PenStyle.DashDotLine,
        }
        return mapping.get(style, Qt.PenStyle.SolidLine)

    def get_scatter_pen_and_brush(self) -> "Tuple[pg.mkPen, pg.mkBrush]":
        """
        Return (pen, brush) for scatter point items (detected spikes/peaks).

        Uses a contrasting dark border automatically when a high-luminance fill
        color (such as yellow) is selected so markers remain legible on white canvases.
        """
        prefs = self.defaults.get("scatter_points", {})
        color_str = prefs.get("color", "#000000")
        opacity = self._safe_opacity(prefs.get("opacity", 65))
        fill_color = self._make_qcolor(color_str, opacity, fallback="#000000")
        luminance = (0.299 * fill_color.red() + 0.587 * fill_color.green() + 0.114 * fill_color.blue()) / 255.0
        border_opacity = min(100, max(opacity, int(round(opacity * 1.2))))
        if luminance > 0.72:
            border_color = self._make_qcolor("#222222", border_opacity, fallback="#222222")
        else:
            border_color = self._make_qcolor(color_str, border_opacity, fallback="#000000")
        pen = pg.mkPen(color=border_color, width=1.2)
        brush = pg.mkBrush(color=fill_color)
        return pen, brush

    def get_scatter_symbol(self) -> str:
        """Return the symbol string for scatter point items."""
        return self.defaults.get("scatter_points", {}).get("symbol", "o")

    def get_scatter_size(self) -> int:
        """Return the symbol size (pixels) for scatter point items."""
        return self._safe_size(self.defaults.get("scatter_points", {}).get("size", 8))

    def get_selection_window_brush(self) -> "pg.mkBrush":
        """Return brush for LinearRegionItem selection windows."""
        prefs = self.defaults.get("selection_windows", {})
        color_str = prefs.get("color", "#00aaff")
        opacity = self._safe_opacity(prefs.get("opacity", 30))
        fill_color = self._make_qcolor(color_str, opacity, fallback="#00aaff")
        return pg.mkBrush(color=fill_color)

    def get_selection_window_pen(self) -> "pg.mkPen":
        """Return border pen for LinearRegionItem selection windows."""
        prefs = self.defaults.get("selection_windows", {})
        color_str = prefs.get("color", "#00aaff")
        line_style = prefs.get("line_style", "dash")
        border_color = self._make_qcolor(color_str, 100, fallback="#00aaff")
        qt_style = self._line_style_to_qt(line_style)
        return pg.mkPen(color=border_color, width=1, style=qt_style)

    def get_auc_brush(self) -> "pg.mkBrush":
        """Return brush for AUC / synaptic-charge area fills (FillBetweenItem)."""
        prefs = self.defaults.get("auc_fill", {})
        color_str = prefs.get("color", "#ff7f0e")
        opacity = self._safe_opacity(prefs.get("opacity", 25))
        fill_color = self._make_qcolor(color_str, opacity, fallback="#ff7f0e")
        return pg.mkBrush(color=fill_color)

    def get_hv_line_pen(self) -> "pg.mkPen":
        """Return pen for horizontal/vertical InfiniteLine markers (thresholds, stim onset)."""
        prefs = self.defaults.get("hv_lines", {})
        color_str = prefs.get("color", "#ff0000")
        opacity = self._safe_opacity(prefs.get("opacity", 80))
        width = self._safe_width(prefs.get("width", 1))
        line_style = prefs.get("line_style", "dash")
        color = self._make_qcolor(color_str, opacity, fallback="#ff0000")
        qt_style = self._line_style_to_qt(line_style)
        return pg.mkPen(color=color, width=width, style=qt_style)


# Global instance for application-wide access
_plot_customization_manager = None


def get_plot_customization_manager() -> PlotCustomizationManager:
    """Get the global plot customization manager instance."""
    global _plot_customization_manager
    if _plot_customization_manager is None:
        _plot_customization_manager = PlotCustomizationManager()
    return _plot_customization_manager


# Convenience functions for easy access
def get_average_pen() -> pg.mkPen:
    """Get pen for average plots."""
    return get_plot_customization_manager().get_average_pen()


def get_single_trial_pen(trial_index: int = 0, force_opaque: bool = False) -> pg.mkPen:
    """Get pen for single trial plots (100% opaque when *force_opaque* is True)."""
    return get_plot_customization_manager().get_single_trial_pen(trial_index, force_opaque=force_opaque)


def get_grid_pen() -> pg.mkPen:
    """Get pen for grid lines."""
    return get_plot_customization_manager().get_grid_pen()


def is_grid_enabled() -> bool:
    """Check if grid is currently enabled."""
    return get_plot_customization_manager().is_grid_enabled()


def get_scatter_pen_and_brush():
    """Get pen and brush for scatter point markers."""
    return get_plot_customization_manager().get_scatter_pen_and_brush()


def get_scatter_size() -> int:
    """Get symbol size (pixels) for scatter point markers."""
    return get_plot_customization_manager().get_scatter_size()


def get_scatter_symbol() -> str:
    """Get symbol shape string for scatter point markers."""
    return get_plot_customization_manager().get_scatter_symbol()


def get_selection_window_brush():
    """Get brush for LinearRegionItem selection windows."""
    return get_plot_customization_manager().get_selection_window_brush()


def get_selection_window_pen():
    """Get border pen for LinearRegionItem selection windows."""
    return get_plot_customization_manager().get_selection_window_pen()


def get_auc_brush():
    """Get brush for AUC / synaptic charge area fills."""
    return get_plot_customization_manager().get_auc_brush()


def get_hv_line_pen():
    """Get pen for horizontal/vertical InfiniteLine markers."""
    return get_plot_customization_manager().get_hv_line_pen()


def update_grid_visibility(plot_widgets: list):
    """Update grid visibility for a list of plot widgets."""
    get_plot_customization_manager().update_grid_visibility(plot_widgets)


def update_plot_pens(plot_widgets: list):
    """Update plot pens for existing plots when preferences change."""
    get_plot_customization_manager().update_plot_pens(plot_widgets)


def update_plot_preference(plot_type: str, property_name: str, value: Any):
    """Update a plot preference."""
    get_plot_customization_manager().update_preference(plot_type, property_name, value)


def save_plot_preferences():
    """Save all plot preferences."""
    get_plot_customization_manager().save_preferences()


def get_plot_customization_signals():
    """Get the global plot customization signals."""
    return _plot_signals


def get_trace_overlay_pen():
    """Get the pen for trace region highlight overlays."""
    mgr = get_plot_customization_manager()
    prefs = mgr.defaults.get("trace_overlay", {})
    import pyqtgraph as pg

    color = mgr._make_qcolor(prefs.get("color", "#ff7f0e"), prefs.get("opacity", 60), fallback="#ff7f0e")
    return pg.mkPen(color=color, width=mgr._safe_width(prefs.get("width", 2.5), default=2.5))


def get_event_fit_overlay_pen():
    """Get the pen for event bi-exponential fit curve overlays (shares color family with AUC fill)."""
    mgr = get_plot_customization_manager()
    prefs = mgr.defaults.get("event_fit_overlay", {})
    import pyqtgraph as pg

    color = mgr._make_qcolor(prefs.get("color", "#ff7f0e"), prefs.get("opacity", 95), fallback="#ff7f0e")
    return pg.mkPen(color=color, width=mgr._safe_width(prefs.get("width", 2.5), default=2.5))


def get_baseline_overlay_pen():
    """Get the distinct pen for baseline / extrapolated baseline curve overlays."""
    mgr = get_plot_customization_manager()
    prefs = mgr.defaults.get("baseline_overlay", {})
    import pyqtgraph as pg

    color = mgr._make_qcolor(prefs.get("color", "#2ca02c"), prefs.get("opacity", 85), fallback="#2ca02c")
    qt_style = mgr._line_style_to_qt(str(prefs.get("line_style", "dash")))
    return pg.mkPen(color=color, width=mgr._safe_width(prefs.get("width", 2.0), default=2.0), style=qt_style)


def get_baseline_window_brush_and_pens():
    """Return ``(region_brush, region_edge_pen, sampled_trace_pen)`` for baseline calculation window overlays."""
    mgr = get_plot_customization_manager()
    prefs = mgr.defaults.get("baseline_overlay", {})
    import pyqtgraph as pg

    hex_c = prefs.get("color", "#2ca02c")
    reg_brush = pg.mkBrush(color=mgr._make_qcolor(hex_c, 16, fallback="#2ca02c"))
    edge_pen = pg.mkPen(
        color=mgr._make_qcolor(hex_c, 65, fallback="#2ca02c"),
        width=1.3,
        style=mgr._line_style_to_qt("dash"),
    )
    trace_pen = pg.mkPen(
        color=mgr._make_qcolor(hex_c, 92, fallback="#2ca02c"),
        width=max(2.4, mgr._safe_width(prefs.get("width", 2.0), default=2.0) + 0.6),
    )
    return reg_brush, edge_pen, trace_pen


def get_blanked_spike_brush():
    """Get translucent brush for blanked suprathreshold spike + exponential fall-off AUC shading."""
    mgr = get_plot_customization_manager()
    prefs = mgr.defaults.get("blanked_spike", {})
    import pyqtgraph as pg

    color = mgr._make_qcolor(prefs.get("color", "#9467bd"), prefs.get("opacity", 28), fallback="#9467bd")
    return pg.mkBrush(color=color)


def get_blanked_spike_region_brush():
    """Get subtle vertical region tint brush marking blanked spike time intervals."""
    mgr = get_plot_customization_manager()
    prefs = mgr.defaults.get("blanked_spike", {})
    import pyqtgraph as pg

    base_op = max(6, min(22, int(round(mgr._safe_opacity(prefs.get("opacity", 28)) * 0.35))))
    color = mgr._make_qcolor(prefs.get("color", "#9467bd"), base_op, fallback="#9467bd")
    return pg.mkBrush(color=color)


def get_blanked_spike_pen():
    """Get crisp outline pen for purple spike + fitted exponential fall-off curves."""
    mgr = get_plot_customization_manager()
    prefs = mgr.defaults.get("blanked_spike", {})
    import pyqtgraph as pg

    color = mgr._make_qcolor(prefs.get("color", "#9467bd"), 88, fallback="#9467bd")
    qt_style = mgr._line_style_to_qt(str(prefs.get("line_style", "solid")))
    return pg.mkPen(color=color, width=mgr._safe_width(prefs.get("width", 2.2), default=2.2), style=qt_style)


def get_overlay_fit_pen():
    """Get the pen for primary fitted curve overlays (e.g. Tau, PPR, Capacitance exponential fits)."""
    return get_event_fit_overlay_pen()


def get_plot_pens(is_average: bool, trial_index: int = 0) -> pg.Qt.QtGui.QPen:
    """
    Creates a QPen object based on the current customization settings.

    Args:
        is_average: True if the pen is for an averaged trace, False otherwise.
        trial_index: The index of the trial (used for potential future color cycling).

    Returns:
        A configured QPen object.
    """
    manager = get_plot_customization_manager()
    return manager.get_average_pen() if is_average else manager.get_single_trial_pen(trial_index)


def apply_plot_theme(plot_widget, background_color: str = "white", axis_color: str = "black"):
    """
    Apply consistent theme/styling to a PlotItem or PlotWidget.

    This ensures all plot widgets have the same visual appearance
    (axis colors, labels, background, etc.) throughout the application.

    Args:
        plot_widget: A pyqtgraph PlotItem or PlotWidget
        background_color: Color for the background (default: white)
        axis_color: Color for axis lines and labels (default: black)
    """
    from PySide6.QtGui import QColor, QFont

    if plot_widget is None:
        return

    try:
        # Set background color on ViewBox
        vb = plot_widget.getViewBox() if hasattr(plot_widget, "getViewBox") else None
        if vb:
            vb.setBackgroundColor(background_color)

        # Get axes
        axes = ["bottom", "left", "top", "right"]
        for axis_name in axes:
            try:
                axis = plot_widget.getAxis(axis_name)
                if axis:
                    # Set axis line color (pen)
                    axis.setPen(pg.mkPen(color=axis_color, width=1))

                    # Set tick text color
                    axis.setTextPen(pg.mkPen(color=axis_color))

                    # Set label style (text color) using cross-platform sans-serif font
                    import sys

                    tick_font = QFont()
                    tick_font.setStyleHint(QFont.StyleHint.SansSerif)
                    tick_font.setPointSize(10 if sys.platform == "darwin" else 9)
                    axis.setStyle(tickFont=tick_font)
                    axis.label.setDefaultTextColor(QColor(axis_color))
            except Exception:
                pass  # Some axes may not exist

        # Set title color if exists
        title_item = plot_widget.titleLabel
        if hasattr(title_item, "setDefaultTextColor"):
            title_item.setDefaultTextColor(QColor(axis_color))

        log.debug(f"Applied plot theme to {type(plot_widget).__name__}")

    except Exception as e:
        log.warning(f"Could not fully apply plot theme: {e}")


def apply_theme_to_all_plots(plot_widgets: list, background_color: str = "white", axis_color: str = "black"):
    """
    Apply consistent theme to a list of plot widgets.

    Args:
        plot_widgets: List of PlotItem or PlotWidget objects
        background_color: Color for the background (default: white)
        axis_color: Color for axis lines and labels (default: black)
    """
    for widget in plot_widgets:
        apply_plot_theme(widget, background_color, axis_color)
