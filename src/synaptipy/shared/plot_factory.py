#!/usr/bin/env python3
"""
Unified Plot Factory for Synaptipy

This module provides a centralized way to create and configure PyQtGraph plots
with proper Windows compatibility and consistent styling across the application.

Author: Anzal K Shahul
Email: anzal.ks@gmail.com
"""

import importlib
import logging
import os
from typing import Any, Optional

import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from .plot_customization import get_plot_customization_manager
from .viewbox import SynaptipyViewBox

log = logging.getLogger(__name__)


class _OffscreenNoopWidgetAction(QtGui.QAction):
    """Headless QAction stand-in retaining Ui_Form group boxes without QWidgetAction."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._retained_widget = None

    def setDefaultWidget(self, widget):
        self._retained_widget = widget
        if widget is not None:
            widget.setParent(None)


class _OffscreenSafeMenu(QtWidgets.QMenu):
    """Construct submenus in Python so Shiboken registers wrappers cleanly (avoids stale QLayoutItem reuse)."""

    def addMenu(self, *args):  # type: ignore[override]
        if len(args) == 1 and isinstance(args[0], str):
            sub = _OffscreenSafeMenu(args[0], self)
            self.addAction(sub.menuAction())
            return sub
        if len(args) == 2 and isinstance(args[0], QtGui.QIcon) and isinstance(args[1], str):
            sub = _OffscreenSafeMenu(args[1], self)
            sub.setIcon(args[0])
            self.addAction(sub.menuAction())
            return sub
        return super().addMenu(*args)


def _install_offscreen_viewbox_safeguards() -> None:
    """Default ``ViewBox(enableMenu=False)`` and guard ``ViewBoxMenu`` in offscreen mode."""
    vb_mod = importlib.import_module("pyqtgraph.graphicsItems.ViewBox.ViewBox")
    vb_cls = vb_mod.ViewBox
    if not getattr(vb_cls.__init__, "_synaptipy_offscreen_guarded", False):
        orig_vb_init = vb_cls.__init__

        def _guarded_vb_init(self, *args, **kwargs):
            if os.environ.get("QT_QPA_PLATFORM") == "offscreen" and len(args) < 6:
                kwargs.setdefault("enableMenu", False)
            return orig_vb_init(self, *args, **kwargs)

        _guarded_vb_init._synaptipy_offscreen_guarded = True  # type: ignore[attr-defined]
        vb_cls.__init__ = _guarded_vb_init

    vbm_mod = importlib.import_module("pyqtgraph.graphicsItems.ViewBox.ViewBoxMenu")
    vbm_cls = vbm_mod.ViewBoxMenu
    if not getattr(vbm_cls.__init__, "_synaptipy_offscreen_guarded", False):
        orig_vbm_init = vbm_cls.__init__
        vbm_qtwidgets = vbm_mod.QtWidgets

        def _guarded_vbm_init(self, *args, **kwargs):
            if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
                return orig_vbm_init(self, *args, **kwargs)
            saved_qwa = vbm_qtwidgets.QWidgetAction
            saved_qm = vbm_qtwidgets.QMenu
            vbm_qtwidgets.QWidgetAction = _OffscreenNoopWidgetAction
            vbm_qtwidgets.QMenu = _OffscreenSafeMenu
            try:
                return orig_vbm_init(self, *args, **kwargs)
            finally:
                if saved_qwa is not _OffscreenNoopWidgetAction:
                    vbm_qtwidgets.QWidgetAction = saved_qwa
                if saved_qm is not _OffscreenSafeMenu:
                    vbm_qtwidgets.QMenu = saved_qm

        _guarded_vbm_init._synaptipy_offscreen_guarded = True  # type: ignore[attr-defined]
        vbm_cls.__init__ = _guarded_vbm_init


def install_offscreen_pyqtgraph_safeguards() -> None:
    """Prevent Qt6 QOffscreenIntegration QWidgetAction/QMenu crashes inside PlotItem/ViewBox.

    In ``pyqtgraph`` 0.14.x, ``ViewBox.__init__`` skips ``ViewBoxMenu`` when
    ``enableMenu=False``, whereas ``PlotItem.__init__`` unconditionally creates
    ``QtWidgets.QMenu`` submenus populated with ``QtWidgets.QWidgetAction``
    widgets even when ``enableMenu=False``.  Under ``QT_QPA_PLATFORM=offscreen``
    on macOS and Windows (PySide6 6.11.x), tearing down and recreating
    ``QWidgetAction`` default widgets inside offscreen popup ``QMenu`` instances
    segfaults inside ``sm.addAction(act)`` (``PlotItem.py`` line 237).

    Substituting a plain ``QtGui.QAction`` stand-in inside ``PlotItem.__init__``
    when ``QT_QPA_PLATFORM == "offscreen"`` keeps ``self.ctrl`` and
    ``self.stateGroup`` functional while avoiding offscreen ``QWidgetAction``
    registration.
    """
    if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        return

    _install_offscreen_viewbox_safeguards()
    plotitem_mod = importlib.import_module("pyqtgraph.graphicsItems.PlotItem.PlotItem")
    plot_cls = plotitem_mod.PlotItem
    if getattr(plot_cls.__init__, "_synaptipy_offscreen_guarded", False):
        return

    orig_init = plot_cls.__init__
    pg_qtwidgets = plotitem_mod.QtWidgets

    def _guarded_plotitem_init(self, *args, **kwargs):
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            return orig_init(self, *args, **kwargs)
        if len(args) < 7:
            kwargs.setdefault("enableMenu", False)
        saved_qwidget_action = pg_qtwidgets.QWidgetAction
        saved_qmenu = pg_qtwidgets.QMenu
        pg_qtwidgets.QWidgetAction = _OffscreenNoopWidgetAction
        pg_qtwidgets.QMenu = _OffscreenSafeMenu
        try:
            return orig_init(self, *args, **kwargs)
        finally:
            if saved_qwidget_action is not _OffscreenNoopWidgetAction:
                pg_qtwidgets.QWidgetAction = saved_qwidget_action
            if saved_qmenu is not _OffscreenSafeMenu:
                pg_qtwidgets.QMenu = saved_qmenu

    _guarded_plotitem_init._synaptipy_offscreen_guarded = True  # type: ignore[attr-defined]
    plot_cls.__init__ = _guarded_plotitem_init


install_offscreen_pyqtgraph_safeguards()


class SynaptipyPlotFactory:
    """
    Centralized factory for creating PyQtGraph plots with Windows compatibility.

    This factory ensures all plots are created with consistent styling and
    proper error handling to prevent null pointer errors on Windows.
    """

    @staticmethod
    def create_plot_widget(
        parent: Optional[QtWidgets.QWidget] = None,
        background: str = "white",
        enable_grid: bool = True,
        mouse_mode: str = "rect",
    ) -> pg.PlotWidget:
        """
        Create a properly configured PlotWidget with Windows compatibility.

        Args:
            parent: Parent widget
            background: Background color ('white' or 'black')
            enable_grid: Whether to enable grid
            mouse_mode: Mouse interaction mode ('rect', 'pan', etc.)

        Returns:
            Configured PlotWidget
        """
        try:
            import os

            enable_menu = os.environ.get("QT_QPA_PLATFORM") != "offscreen"
            # Create the plot widget with custom ViewBox (left=pan, right=rect-zoom)
            plot_widget = pg.PlotWidget(
                parent=parent,
                viewBox=SynaptipyViewBox(enableMenu=enable_menu),
                enableMenu=enable_menu,
            )

            # Set background immediately and apply consistent axis/tick theme
            plot_widget.setBackground(background)
            try:
                from .plot_customization import apply_plot_theme

                axis_fg = "white" if str(background).lower() in ("black", "k", "#000000", "#232323") else "black"
                apply_plot_theme(plot_widget.getPlotItem(), background_color=background, axis_color=axis_fg)
            except Exception as theme_err:
                log.debug(f"Could not apply plot theme in factory: {theme_err}")

            # Configure view box
            viewbox = plot_widget.getViewBox()
            if viewbox:
                viewbox.mouseEnabled = True

            # Windows Fix: Explicitly set SizePolicy and Minimum Size
            size_policy = QtWidgets.QSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding
            )
            plot_widget.setSizePolicy(size_policy)
            plot_widget.setMinimumHeight(50)

            # Defer grid configuration to prevent Windows issues
            if enable_grid:
                QtCore.QTimer.singleShot(50, lambda: SynaptipyPlotFactory._configure_grid_safe(plot_widget))

            # Apply system theme colors to the selection rectangle
            try:
                from .zoom_theme import apply_theme_with_custom_selection

                # Apply custom selection rectangle with theme
                apply_theme_with_custom_selection(plot_widget.getViewBox())
            except Exception as e:
                log.debug(f"Failed to apply theme to plot widget: {e}")

            log.debug("Created plot widget successfully")
            return plot_widget

        except Exception as e:
            log.error(f"Failed to create plot widget: {e}")
            # Return a basic plot widget as fallback
            # Return a basic plot widget as fallback
            return pg.PlotWidget(parent=parent)

    @staticmethod
    def create_graphics_layout(
        parent: Optional[QtWidgets.QWidget] = None, background: str = "white"
    ) -> pg.GraphicsLayoutWidget:
        """
        Create a properly configured GraphicsLayoutWidget with Windows compatibility.
        """
        try:
            widget = pg.GraphicsLayoutWidget(parent=parent)
            widget.setBackground(background)

            # Windows Fix: Explicitly set SizePolicy and Minimum Size
            size_policy = QtWidgets.QSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding
            )
            widget.setSizePolicy(size_policy)
            widget.setMinimumHeight(50)

            log.debug("Created GraphicsLayoutWidget successfully")
            return widget
        except Exception as e:
            log.error(f"Failed to create GraphicsLayoutWidget: {e}")
            return pg.GraphicsLayoutWidget(parent=parent)

    @staticmethod
    def get_average_pen() -> pg.mkPen:
        """Get pen for average plots with current customization."""
        try:
            return get_plot_customization_manager().get_average_pen()
        except Exception as e:
            log.warning(f"Failed to get average pen, using default: {e}")
            return pg.mkPen(color="black", width=2)

    @staticmethod
    def get_single_trial_pen() -> pg.mkPen:
        """Get pen for single trial plots with current customization."""
        try:
            return get_plot_customization_manager().get_single_trial_pen()
        except Exception as e:
            log.warning(f"Failed to get single trial pen, using default: {e}")
            return pg.mkPen(color="blue", width=1)

    @staticmethod
    def get_grid_pen() -> Optional[pg.mkPen]:
        """Get pen for grid lines with current customization."""
        try:
            return get_plot_customization_manager().get_grid_pen()
        except Exception as e:
            log.warning(f"Failed to get grid pen, using default: {e}")
            return pg.mkPen(color="gray", width=1, alpha=0.3)

    @staticmethod
    def _configure_grid_safe(plot_widget: pg.PlotWidget) -> None:  # noqa: C901
        """
        Safely configure grid with Windows compatibility.
        Uses multiple retry attempts and extensive error checking.
        """
        max_retries = 3
        retry_delay = 25  # ms

        def attempt_grid_config(attempt: int = 0):
            try:
                import shiboken6

                if not shiboken6.isValid(plot_widget):
                    return
                plot_item = plot_widget.getPlotItem()
                if not plot_item:
                    if attempt < max_retries:
                        QtCore.QTimer.singleShot(retry_delay, lambda: attempt_grid_config(attempt + 1))
                    return

                # Enable grid safely with error handling
                try:
                    from .plot_customization import get_grid_pen, is_grid_enabled

                    if is_grid_enabled():
                        grid_pen = get_grid_pen()
                        if grid_pen:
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
                    else:
                        plot_item.showGrid(x=False, y=False)
                except Exception:
                    # Fallback to enabled grid
                    plot_item.showGrid(x=True, y=True, alpha=0.3)

                # Get Z_ORDER with fallback
                try:
                    from synaptipy.shared.constants import Z_ORDER

                    grid_z_value = Z_ORDER["grid"]
                except (ImportError, KeyError):
                    grid_z_value = -1000

                # Configure each axis safely
                for axis_name in ["bottom", "left"]:
                    try:
                        axis = plot_item.getAxis(axis_name)
                        if not axis or not hasattr(axis, "grid") or axis.grid is None:
                            continue

                        # Check if grid item is ready for configuration
                        grid_item = axis.grid
                        if not SynaptipyPlotFactory._is_graphics_item_ready(grid_item):
                            continue

                        # Configure grid properties
                        if hasattr(axis, "setGrid"):
                            axis.setGrid(255)  # Full opacity

                        if hasattr(grid_item, "setZValue"):
                            grid_item.setZValue(grid_z_value)

                        if hasattr(grid_item, "setPen"):
                            from synaptipy.shared.styling import get_grid_pen

                            grid_pen = get_grid_pen()
                            if grid_pen:
                                grid_item.setPen(grid_pen)
                                log.debug(f"Applied grid pen to axis {axis_name}")
                            else:
                                log.debug(f"Grid pen is None for axis {axis_name}")

                    except Exception as e:
                        log.debug(f"Grid config failed for axis {axis_name}: {e}")
                        continue

                log.debug("Grid configuration completed successfully")

            except Exception as e:
                log.debug(f"Grid configuration attempt {attempt + 1} failed: {e}")
                if attempt < max_retries:
                    QtCore.QTimer.singleShot(retry_delay, lambda: attempt_grid_config(attempt + 1))

        # Start the configuration attempt
        attempt_grid_config()

    @staticmethod
    def _is_graphics_item_ready(item: Any) -> bool:
        """
        Check if a graphics item is ready for configuration.
        Prevents Windows null pointer errors.
        """
        try:
            if not item:
                return False

            # Check if item has required methods
            required_attrs = ["scene", "parentItem"]
            for attr in required_attrs:
                if not hasattr(item, attr):
                    return False

            # Check if item is properly connected to graphics scene
            scene = item.scene()
            parent = item.parentItem()

            if scene is None or parent is None:
                return False

            # Additional Windows safety check
            if hasattr(item, "isVisible") and not item.isVisible():
                return False

            return True

        except Exception:
            return False

    @staticmethod
    def configure_existing_plot(plot_widget: pg.PlotWidget) -> None:
        """
        Configure an existing plot widget with safe grid setup.
        Use this for plots that were created elsewhere.
        """
        try:
            # Set background
            plot_widget.setBackground("white")

            # Configure grid with delay
            QtCore.QTimer.singleShot(50, lambda: SynaptipyPlotFactory._configure_grid_safe(plot_widget))

        except Exception as e:
            log.debug(f"Failed to configure existing plot: {e}")
