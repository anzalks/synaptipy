# src/synaptipy/application/gui/widgets/plot_canvas.py
# -*- coding: utf-8 -*-
"""
Unified Plot Canvas Base Class.
Wraps PyQtGraph's GraphicsLayoutWidget with standard Synaptipy configuration.
"""

import logging
import os
import sys
from typing import Any, Dict, Optional

import pyqtgraph as pg
from PySide6 import QtCore

from synaptipy.shared.plot_factory import SynaptipyPlotFactory
from synaptipy.shared.viewbox import SynaptipyViewBox

log = logging.getLogger(__name__)


class SynaptipyPlotCanvas(QtCore.QObject):
    """
    Base class for plot canvases in synaptipy.
    Wraps a GraphicsLayoutWidget and manages plot items.
    """

    # Signals for range changes
    x_range_changed = QtCore.Signal(str, object)  # (plot_id, range_tuple)
    y_range_changed = QtCore.Signal(str, object)  # (plot_id, range_tuple)
    _OFFSCREEN_RETIRED_WIDGETS: list = []

    def __init__(self, parent=None):
        super().__init__(parent)

        # Create the widget using factory for Windows safety
        self.widget = SynaptipyPlotFactory.create_graphics_layout(parent)
        self.widget.setBackground("white")

        # State storage
        self.plot_items: Dict[str, pg.PlotItem] = {}
        self._main_plot_id: Optional[str] = None
        self._plot_row_layout = None

    @property
    def main_plot(self) -> Optional[pg.PlotItem]:
        """Convenience accessor for the 'main' plot (usually the first one added)."""
        if self._main_plot_id and self._main_plot_id in self.plot_items:
            return self.plot_items[self._main_plot_id]
        # Fallback to first item
        if self.plot_items:
            return next(iter(self.plot_items.values()))
        return None

    def add_plot(self, plot_id: str, row: int = None, col: int = None, **kwargs) -> pg.PlotItem:  # noqa: C901
        """
        Add a plot item to the layout.

        Args:
            plot_id: Unique identifier for the plot
            row: Row index in layout
            col: Column index in layout
            **kwargs: Arguments passed to addPlot (e.g. title)

        Returns:
            The created PlotItem
        """
        if plot_id in self.plot_items:
            log.warning(f"Plot ID '{plot_id}' already exists. Returning existing.")
            return self.plot_items[plot_id]

        # In headless/offscreen mode (CI), ViewBoxMenu.__init__ calls
        # QWidgetAction which crashes PySide6 on Windows and macOS without a
        # real display.  PyQtGraph's own enableMenu=False flag tells ViewBox
        # to skip menu creation entirely -- no monkey-patching required.
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            kwargs.setdefault("enableMenu", False)
            # Execute any pending deferred callbacks (ViewBox geometry /
            # layout recalculations) queued by previous clear() or widget
            # construction before entering PlotItem.__init__.  On Windows +
            # PySide6 >= 6.9 those callbacks dereference C++ pointers inside
            # __init__ causing an access violation when they fire there instead
            # of being processed first.  processEvents() *executes* them (safe
            # on Win/Linux) whereas removePostedEvents() would discard them.
            #
            # macOS is excluded: _unlink_all_plots() + _close_all_plots()
            # disconnect all signals before widget.clear(), so no stale
            # callbacks are queued by the time add_plot() is called.
            # Calling processEvents() on macOS can execute post-widget.clear()
            # callbacks that reference freed C++ ViewBox objects -> SIGSEGV.
            if sys.platform != "darwin":
                try:
                    QtCore.QCoreApplication.processEvents()
                except Exception:
                    pass

        # Inject custom ViewBox: left=pan, right=rectangle-zoom.
        # Propagate enableMenu so that the ViewBox itself does not create
        # ViewBoxMenu when running offscreen (enableMenu=False was set above).
        # Without this, pg.ViewBox.__init__ still calls initMenu() inside
        # SynaptipyViewBox() even though enableMenu=False is in kwargs, because
        # the ViewBox is constructed here before addPlot() sees the kwarg.
        if "viewBox" not in kwargs:
            kwargs["viewBox"] = SynaptipyViewBox(enableMenu=kwargs.get("enableMenu", True))

        # Add to layout
        plot_item = self.widget.addPlot(row=row, col=col, **kwargs)

        # Windows fix: pyqtgraph bug #3195 — set stretch factors immediately so
        # the QGraphicsGridLayout allocates equal space to each row/column on
        # Windows.  A single synchronous invalidate is issued by the canvas
        # subclass (e.g. ExplorerPlotCanvas) after all plots are added, which is
        # more reliable than N per-plot deferred QTimer callbacks that can race
        # with rapid file cycling.
        try:
            internal_layout = self.widget.ci.layout
            actual_row = row if row is not None else (internal_layout.rowCount() - 1)
            actual_col = col if col is not None else 0
            internal_layout.setRowStretchFactor(actual_row, 1)
            internal_layout.setColumnStretchFactor(actual_col, 1)
        except Exception:
            pass  # Non-fatal; fall back to default layout behaviour

        # Apply standard configuration
        self._configure_plot_item(plot_item, plot_id)

        # Store
        self.plot_items[plot_id] = plot_item
        if self._main_plot_id is None:
            self._main_plot_id = plot_id
        if (
            getattr(self, "_x_scrollbar", None) is not None
            and getattr(self, "_connected_vb", None) is None
            and (getattr(self, "_scrollbar_plot_id", None) in (None, plot_id) or plot_id == self._main_plot_id)
        ):
            self._bind_scrollbar_viewbox(plot_item.getViewBox())

        return plot_item

    def _configure_plot_item(self, plot_item: pg.PlotItem, plot_id: str):  # noqa: C901
        """Apply standard configuration to a plot item."""
        # Respect saved user grid customization (enabled state + opacity)
        try:
            from synaptipy.shared.plot_customization import get_grid_pen, is_grid_enabled

            if is_grid_enabled():
                g_pen = get_grid_pen()
                g_alpha = (g_pen.color().alpha() / 255.0) if (g_pen is not None and hasattr(g_pen, "color")) else 0.3
                plot_item.showGrid(x=True, y=True, alpha=g_alpha)
            else:
                plot_item.showGrid(x=False, y=False)
        except Exception:
            plot_item.showGrid(x=True, y=True, alpha=0.3)

        # Disable automatic SI double-prefixing (e.g. 'kpA', 'mmV') on pre-scaled channel units
        for _ax_name in ("left", "right"):
            try:
                _ax = plot_item.getAxis(_ax_name)
                if _ax is not None and hasattr(_ax, "enableAutoSIPrefix"):
                    _ax.enableAutoSIPrefix(False)
            except Exception:
                pass

        # White background for ViewBox
        if plot_item.getViewBox():
            plot_item.getViewBox().setBackgroundColor("white")
            # Mouse mode is handled by SynaptipyViewBox (left=pan, right=rect-zoom).
            # Remove the default ~2% padding so data fills the view edge-to-edge.
            # autoRange() and any setXRange/setYRange call that omits padding=
            # will then default to 0 instead of adding blank space around data.
            plot_item.getViewBox().setDefaultPadding(0.0)

            # Connect range signals.
            # Use default-arg capture (pid=plot_id) so each lambda closes over
            # the correct plot_id value, not a shared late-binding reference.
            # Use 'r' not 'range' to avoid shadowing the Python builtin.
            plot_item.getViewBox().sigXRangeChanged.connect(lambda _, r, pid=plot_id: self.x_range_changed.emit(pid, r))
            plot_item.getViewBox().sigYRangeChanged.connect(lambda _, r, pid=plot_id: self.y_range_changed.emit(pid, r))

        # Apply consistent styling to axis colors and labels.
        # Background is always white; only explicit user customisation should change it.
        try:
            from synaptipy.shared.plot_customization import apply_plot_theme

            apply_plot_theme(plot_item, background_color="white", axis_color="black")
        except ImportError:
            log.debug("plot_customization module not available for theming")

    def get_plot(self, plot_id: str) -> Optional[pg.PlotItem]:
        return self.plot_items.get(plot_id)

    @staticmethod
    def _remove_posted_events():
        """Discard all pending posted events — Win/Linux only.

        macOS is excluded: pyqtgraph on macOS queues internal layout/range
        update events that it must process to keep its internal state
        (ViewBox geometry, AllViews registry) consistent.  Discarding them
        on macOS corrupts that state and causes later widget.clear() calls
        to segfault.  On macOS, _unlink_all_plots() is the sole pre-clear
        safety measure needed.
        """
        if sys.platform == "darwin":
            return
        try:
            from PySide6.QtCore import QCoreApplication

            QCoreApplication.removePostedEvents(None, 0)
        except Exception:
            pass

    def _unlink_all_plots(self):
        """Break all X/Y axis links between plots before C++ teardown.

        When multiple plots are X-linked (via PlotItem.setXLink / ViewBox
        linkView), pyqtgraph connects sigXRangeChanged and sigResized between
        the corresponding ViewBoxes.  During widget.clear(), Qt removes each
        PlotItem from the scene one by one.  Each removal triggers itemChange
        which can cascade range-change signals through the still-alive linked
        ViewBoxes.  On macOS PySide6 ≥ 6.7 this cascade through partially-
        destroyed C++ objects causes a segfault inside widget.clear().

        ViewBox.linkView(axis, None) disconnects only the XLink-specific
        slots (linkedXChanged, linkedYChanged, and sigResized).  It does NOT
        touch pyqtgraph's own internal connections or our signal lambdas, so
        it is safe to call on every platform immediately before clearing.
        """
        for plot_item in list(self.plot_items.values()):
            try:
                vb = plot_item.getViewBox()
                if vb is not None:
                    vb.setXLink(None)
                    vb.setYLink(None)
            except Exception:
                pass

    # Exact (ctrl_widget_attr, signal_name, plotitem_slot_name) triples
    # from PlotItem.__init__ (pyqtgraph 0.13.x lines 119, 213-239).
    # Used by _disconnect_ctrl_signals() to break the C++ signal-table ->
    # Python bound-method -> PlotItem reference cycles without warnings.
    _CTRL_CONNECTIONS = (
        ("alphaGroup", "toggled", "updateAlpha"),
        ("alphaSlider", "valueChanged", "updateAlpha"),
        ("autoAlphaCheck", "toggled", "updateAlpha"),
        ("xGridCheck", "toggled", "updateGrid"),
        ("yGridCheck", "toggled", "updateGrid"),
        ("gridAlphaSlider", "valueChanged", "updateGrid"),
        ("fftCheck", "toggled", "updateSpectrumMode"),
        ("subtractMeanCheck", "toggled", "updateSubtractMeanMode"),
        ("logXCheck", "toggled", "updateLogMode"),
        ("logYCheck", "toggled", "updateLogMode"),
        ("derivativeCheck", "toggled", "updateDerivativeMode"),
        ("phasemapCheck", "toggled", "updatePhasemapMode"),
        ("downsampleSpin", "valueChanged", "updateDownsampling"),
        ("downsampleCheck", "toggled", "updateDownsampling"),
        ("autoDownsampleCheck", "toggled", "updateDownsampling"),
        ("subsampleRadio", "toggled", "updateDownsampling"),
        ("meanRadio", "toggled", "updateDownsampling"),
        ("clipToViewCheck", "toggled", "updateDownsampling"),
        ("avgParamList", "itemClicked", "avgParamListClicked"),
        ("averageGroup", "toggled", "avgToggled"),
        ("maxTracesCheck", "toggled", "_handle_max_traces_toggle"),
        ("forgetTracesCheck", "toggled", "updateDecimation"),
        ("maxTracesSpin", "valueChanged", "updateDecimation"),
    )

    @staticmethod
    def _disconnect_ctrl_signals(plot_item):
        """Disconnect PlotItem ctrl-widget signals to break reference cycles.

        Each entry in _CTRL_CONNECTIONS is (widget_attr, signal_name,
        slot_method_name).  We call signal.disconnect(slot) with the specific
        bound method rather than signal.disconnect() (no args) so that Qt
        does NOT emit a qWarning when the connection does not exist — the
        specific-slot form raises RuntimeError silently instead.
        """
        ctrl = getattr(plot_item, "ctrl", None)
        if ctrl is None:
            return
        for widget_attr, sig_name, method_name in SynaptipyPlotCanvas._CTRL_CONNECTIONS:
            widget = getattr(ctrl, widget_attr, None)
            if widget is None:
                continue
            sig = getattr(widget, sig_name, None)
            slot = getattr(plot_item, method_name, None)
            if sig is not None and slot is not None:
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        # autoBtn.clicked → autoBtnClicked (line 119 of PlotItem.__init__)
        try:
            btn = getattr(plot_item, "autoBtn", None)
            if btn is not None:
                btn.clicked.disconnect(plot_item.autoBtnClicked)
        except (RuntimeError, TypeError, AttributeError):
            pass

    def _close_all_plots(self):  # noqa: C901
        """Disconnect ctrl/ViewBox signals and call PlotItem.close() for every plot.

        Must be called while items still have a valid scene() because
        PlotItem.close() internally calls scene().removeItem(self.vb).
        """
        import warnings

        for plot_item in list(self.plot_items.values()):
            try:
                vb = plot_item.getViewBox()
                if vb is not None:
                    for sig_name in ("sigXRangeChanged", "sigYRangeChanged", "sigResized", "sigStateChanged"):
                        sig = getattr(vb, sig_name, None)
                        if sig is not None:
                            try:
                                with warnings.catch_warnings():
                                    warnings.simplefilter("ignore", RuntimeWarning)
                                    sig.disconnect()
                            except (TypeError, RuntimeError):
                                pass
                self._disconnect_ctrl_signals(plot_item)
                plot_item.close()
            except Exception:
                pass

    def _cancel_pending_qt_events(self):
        """Execute (not discard) stale posted events BEFORE C++ teardown (Win/Linux).

        pyqtgraph queues geometry/range-update callbacks in ViewBox deferred
        events.  On PySide6 ≥ 6.9 (Windows), these fire DURING subsequent
        Qt signal-connection calls (e.g. inside PlotItem.__init__ at the
        ctrl-widget connect() calls) if they are still pending when the next
        widget.addPlot() runs.  Simply discarding them with removePostedEvents()
        does NOT prevent the crash on 6.10.x because PySide6 internally
        re-queues some callbacks during the connect() sequence itself.

        Executing them with processEvents() while ALL current C++ objects are
        still alive (before widget.clear()) is the only reliable fix.  At this
        point _unlink_all_plots() + _close_all_plots() have NOT yet run, so
        all signals are still connected, and executing the callbacks against
        live objects is safe.

        macOS is excluded: see _flush_qt_registry() for the macOS drain path.
        _unlink_all_plots() on macOS prevents new callbacks from queuing during
        widget.clear(), so no pre-clear drain is needed.
        """
        if sys.platform == "darwin":
            return
        try:
            QtCore.QCoreApplication.processEvents()
        except Exception:
            pass

    def _flush_qt_registry(self):
        """Drain events posted BY widget.clear().

        On Win/Linux: discards with removePostedEvents().  The processEvents()
        guard in add_plot() executes any stragglers in a controlled window
        before PlotItem.__init__ runs.

        On macOS: executes with processEvents().  At this point
        _unlink_all_plots() + _close_all_plots() have already disconnected all
        signals so widget.clear() cannot have queued any new callbacks that
        reference freed C++ objects.  Executing the queued events now keeps
        pyqtgraph's AllViews / geometry caches consistent across repeated
        rebuild loops, preventing cumulative segfaults.  (On macOS
        removePostedEvents is a no-op per _remove_posted_events() guard --
        this is the only safe drain path there.)
        """
        if sys.platform == "darwin":
            try:
                QtCore.QCoreApplication.processEvents()
            except Exception:
                pass
        else:
            self._remove_posted_events()

    def _detach_and_replace_in_layout(self, old_widget, new_widget) -> bool:
        """Swap *old_widget* for *new_widget* inside its owning Qt layout if present."""
        from PySide6 import QtWidgets  # noqa: PLC0415

        if self._plot_row_layout is not None:
            idx = self._plot_row_layout.indexOf(old_widget)
            if idx >= 0:
                self._plot_row_layout.removeWidget(old_widget)
                self._plot_row_layout.insertWidget(idx, new_widget, stretch=1)
                return True

        parent = old_widget.parentWidget()
        parent_layout = parent.layout() if parent is not None else None
        if isinstance(parent_layout, QtWidgets.QGridLayout):
            idx = parent_layout.indexOf(old_widget)
            if idx >= 0:
                row, col, rspan, cspan = parent_layout.getItemPosition(idx)
                parent_layout.removeWidget(old_widget)
                parent_layout.addWidget(new_widget, row, col, rspan, cspan)
                return True
        elif isinstance(parent_layout, QtWidgets.QBoxLayout):
            idx = parent_layout.indexOf(old_widget)
            if idx >= 0:
                parent_layout.removeWidget(old_widget)
                parent_layout.insertWidget(idx, new_widget)
                return True
        return False

    @classmethod
    def retain_widget_for_macos_offscreen(cls, widget: Any) -> None:
        """Retain closed top-level/canvas-owning widgets on macOS offscreen CI until hard exit."""
        if widget is None:
            return
        if sys.platform == "darwin" and os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            cls._OFFSCREEN_RETIRED_WIDGETS.append(widget)

    def prepare_for_teardown(self, owner_widget: Any = None) -> None:
        """Unbind scrollbars, unlink plot axes, and retain *owner_widget* on macOS offscreen CI."""
        try:
            self._unbind_scrollbar_viewbox()
            self._unlink_all_plots()
        except Exception:
            pass
        self.retain_widget_for_macos_offscreen(owner_widget)

    @staticmethod
    def _retire_graphics_widget(old_widget) -> None:
        """Detach *old_widget* and schedule deletion (or retain safely in offscreen CI mode)."""
        if old_widget is None:
            return
        try:
            old_widget.hide()
            old_widget.setParent(None)
            if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
                SynaptipyPlotCanvas._OFFSCREEN_RETIRED_WIDGETS.append(old_widget)
            else:
                old_widget.deleteLater()
        except RuntimeError:
            pass

    def _replace_graphics_widget(self) -> None:
        """Replace ``self.widget`` with a fresh ``GraphicsLayoutWidget`` instance.

        Reusing a cleared ``GraphicsLayoutWidget`` on PySide6 >= 6.10 allows
        deferred ViewBox callbacks to re-fire inside ``PlotItem.__init__`` and
        dereference freed C++ ViewBox pointers. Swapping in a fresh widget via
        ``deleteLater()`` guarantees a clean QGraphicsScene on every rebuild.
        """
        old_widget = self.widget
        if old_widget is None:
            return
        try:
            parent = old_widget.parentWidget()
            top_win = old_widget.window()
        except RuntimeError:
            # C++ wrapper already destroyed during parent window teardown.
            self.widget = None
            return

        if getattr(top_win, "_is_closing", False):
            return

        new_widget = SynaptipyPlotFactory.create_graphics_layout(parent=parent)
        new_widget.setBackground("white")
        try:
            self._detach_and_replace_in_layout(old_widget, new_widget)
            self._retire_graphics_widget(old_widget)
        except RuntimeError:
            pass
        self.widget = new_widget

    def clear_plots(self):
        """Remove all plots and swap in a pristine GraphicsLayoutWidget."""
        has_ci_items = False
        try:
            has_ci_items = bool(getattr(getattr(self.widget, "ci", None), "items", None))
        except RuntimeError:
            self.plot_items.clear()
            self._main_plot_id = None
            return

        if not self.plot_items and not has_ci_items:
            return

        # Step 1: Disconnect any scrollbar ViewBox bindings before closing plots.
        self._unbind_scrollbar_viewbox()
        # Step 1b: Break axis links between plots.
        self._unlink_all_plots()
        # Step 2: Disconnect ctrl/ViewBox signals and call PlotItem.close() while scene is live.
        self._close_all_plots()
        # Step 3: Drain pending events while C++ objects remain valid.
        if sys.platform == "darwin":
            try:
                QtCore.QCoreApplication.processEvents()
            except Exception:
                pass
        else:
            self._cancel_pending_qt_events()
        # Step 4: Drop Python references to closed PlotItems.
        self.plot_items.clear()
        self._main_plot_id = None
        # Step 5: Swap in a fresh GraphicsLayoutWidget and schedule old_widget for deleteLater().
        self._replace_graphics_widget()
        # Step 6: Flush any residual posted events.
        self._flush_qt_registry()

    def clear_items(self, plot_id: str):
        """Clear data items from a specific plot (keeping axis/labels)."""
        plot = self.get_plot(plot_id)
        if not plot:
            return

        # Robust clearing
        for item in plot.listDataItems():
            try:
                plot.removeItem(item)
            except Exception as e:
                log.debug(f"Could not remove plot item during clearing: {e}")

        # Also remove any InfiniteLines or other items if needed?
        # Typically we just want to remove data.
        # CAUTION: plot.clear() removes everything including labels sometimes?
        # PG's plot.clear() usually removes all items.
        # Let's try to be specific if we want to keep grid/labels,
        # or just rely on re-adding them if we used plot.clear().
        # Actually plot.clear() is usually fine for PlotItem.
        plot.clear()

    def set_main_plot(self, plot_id: str):
        if plot_id in self.plot_items:
            self._main_plot_id = plot_id

    # ------------------------------------------------------------------
    # Scrollbar synchronisation (Phase 3 delegation)
    # ------------------------------------------------------------------

    def _unbind_scrollbar_viewbox(self) -> None:
        """Disconnect scrollbar listeners from the current ViewBox prior to plot swap."""
        vb = getattr(self, "_connected_vb", None)
        self._connected_vb = None
        if vb is None:
            return
        for sig_name, slot in (
            ("sigXRangeChanged", self._on_viewbox_x_range_changed),
            ("sigYRangeChanged", self._on_viewbox_y_range_changed),
        ):
            try:
                getattr(vb, sig_name).disconnect(slot)
            except (TypeError, RuntimeError, AttributeError):
                pass

    def _bind_scrollbar_viewbox(self, vb: Any) -> None:
        """Connect scrollbar listeners to *vb*."""
        self._unbind_scrollbar_viewbox()
        if vb is not None:
            try:
                vb.sigXRangeChanged.connect(self._on_viewbox_x_range_changed)
                vb.sigYRangeChanged.connect(self._on_viewbox_y_range_changed)
                self._connected_vb = vb
            except (TypeError, RuntimeError, AttributeError):
                self._connected_vb = None

    def setup_scrollbars(self, layout, plot_id: Optional[str] = None):
        """Create X and Y scrollbars and wire them to the ViewBox of *plot_id*.

        The scrollbars are inserted into *layout* around the canvas widget:
        - X scrollbar is appended below the entire layout.
        - Y scrollbar is placed to the right of the canvas in a new
          :class:`~PySide6.QtWidgets.QHBoxLayout` that replaces the direct
          ``addWidget(self.widget)`` call.

        Call this method **after** the canvas widget has already been added to
        *layout* — or instead of adding it directly, as this method adds both
        the canvas widget and the scrollbars.

        Args:
            layout: :class:`~PySide6.QtWidgets.QVBoxLayout` that receives the
                    canvas and scrollbar widgets.
            plot_id: Key of the plot whose ViewBox to synchronise.  Defaults
                     to the canvas's *main_plot*.
        """
        from PySide6 import QtWidgets  # noqa: PLC0415

        target_plot = self.plot_items.get(plot_id) if plot_id else self.main_plot
        vb = target_plot.getViewBox() if target_plot else None

        # --- Scrollbar state ---
        self._base_x_range: Optional[tuple] = None
        self._base_y_range: Optional[tuple] = None
        self._x_scroll_updating: bool = False
        self._y_scroll_updating: bool = False

        # --- Y scrollbar (right of plot) ---
        from PySide6.QtCore import Qt  # noqa: PLC0415

        self._x_scrollbar = QtWidgets.QScrollBar(Qt.Orientation.Horizontal)
        self._x_scrollbar.setRange(0, 10000)
        self._x_scrollbar.setFixedHeight(15)
        self._x_scrollbar.setValue(5000)
        self._x_scrollbar.setPageStep(10000)

        self._y_scrollbar = QtWidgets.QScrollBar(Qt.Orientation.Vertical)
        self._y_scrollbar.setRange(0, 10000)
        self._y_scrollbar.setFixedWidth(15)
        self._y_scrollbar.setValue(5000)
        self._y_scrollbar.setPageStep(10000)

        # Row with canvas + Y scrollbar
        plot_row = QtWidgets.QHBoxLayout()
        self._plot_row_layout = plot_row
        plot_row.addWidget(self.widget, stretch=1)
        plot_row.addWidget(self._y_scrollbar)
        layout.addLayout(plot_row, stretch=1)

        # X scrollbar below
        layout.addWidget(self._x_scrollbar)

        # Connect scrollbar value changes
        self._x_scrollbar.valueChanged.connect(self._on_x_scrollbar_changed)
        self._y_scrollbar.valueChanged.connect(self._on_y_scrollbar_changed)

        # Connect ViewBox range signals
        self._scrollbar_plot_id = plot_id
        self._bind_scrollbar_viewbox(vb)

    def set_data_ranges(
        self,
        x_range: Optional[tuple] = None,
        y_range: Optional[tuple] = None,
    ) -> None:
        """Update the base data ranges used to scale scrollbar positions.

        Args:
            x_range: ``(x_min, x_max)`` of the full data extent, or ``None``
                     to leave the current X range unchanged.
            y_range: ``(y_min, y_max)`` of the full data extent, or ``None``
                     to leave the current Y range unchanged.
        """
        if x_range is not None:
            self._base_x_range = x_range
        if y_range is not None:
            self._base_y_range = y_range

    def _on_x_scrollbar_changed(self, value: int) -> None:
        """Pan the main plot horizontally when the X scrollbar moves."""
        if getattr(self, "_x_scroll_updating", False):
            return
        base = getattr(self, "_base_x_range", None)
        if not base:
            return
        target = self.main_plot
        if not target:
            return
        vb = target.getViewBox()
        if not vb:
            return
        self._x_scroll_updating = True
        try:
            x_range = vb.viewRange()[0]
            visible_span = x_range[1] - x_range[0]
            total_min, total_max = base
            total_span = total_max - total_min
            if total_span <= 0 or visible_span >= total_span:
                return
            min_center = total_min + visible_span / 2
            max_center = total_max - visible_span / 2
            if min_center >= max_center:
                return
            scroll_ratio = value / 10000.0
            center = min_center + (max_center - min_center) * scroll_ratio
            target.setXRange(center - visible_span / 2, center + visible_span / 2, padding=0)
        finally:
            self._x_scroll_updating = False

    def _on_viewbox_x_range_changed(self, vb, x_range) -> None:
        """Update X scrollbar when the ViewBox X range changes."""
        if getattr(self, "_x_scroll_updating", False):
            return
        base = getattr(self, "_base_x_range", None)
        if not base:
            return
        sb = getattr(self, "_x_scrollbar", None)
        if not sb:
            return
        self._x_scroll_updating = True
        try:
            x_min, x_max = x_range
            total_min, total_max = base
            total_span = total_max - total_min
            if total_span <= 0:
                return
            visible_span = x_max - x_min
            center = (x_min + x_max) / 2
            min_center = total_min + visible_span / 2
            max_center = total_max - visible_span / 2
            if max_center <= min_center:
                scroll_val = 5000
            else:
                ratio = (center - min_center) / (max_center - min_center)
                scroll_val = int(max(0.0, min(1.0, ratio)) * 10000)
            page_step = max(1, int(max(0.0, min(1.0, visible_span / total_span)) * 10000))
            sb.blockSignals(True)
            sb.setValue(scroll_val)
            sb.setPageStep(page_step)
            sb.blockSignals(False)
        except Exception as exc:
            log.debug("Error updating x-scrollbar: %s", exc)
        finally:
            self._x_scroll_updating = False

    def _on_y_scrollbar_changed(self, value: int) -> None:
        """Pan the main plot vertically when the Y scrollbar moves."""
        if getattr(self, "_y_scroll_updating", False):
            return
        base = getattr(self, "_base_y_range", None)
        if not base:
            return
        target = self.main_plot
        if not target:
            return
        vb = target.getViewBox()
        if not vb:
            return
        self._y_scroll_updating = True
        try:
            y_range = vb.viewRange()[1]
            visible_span = y_range[1] - y_range[0]
            total_min, total_max = base
            total_span = total_max - total_min
            if total_span <= 0 or visible_span >= total_span:
                return
            min_center = total_min + visible_span / 2
            max_center = total_max - visible_span / 2
            if min_center >= max_center:
                return
            scroll_ratio = 1.0 - (value / 10000.0)
            center = min_center + (max_center - min_center) * scroll_ratio
            target.setYRange(center - visible_span / 2, center + visible_span / 2, padding=0)
        finally:
            self._y_scroll_updating = False

    def _on_viewbox_y_range_changed(self, vb, y_range) -> None:
        """Update Y scrollbar when the ViewBox Y range changes."""
        if getattr(self, "_y_scroll_updating", False):
            return
        base = getattr(self, "_base_y_range", None)
        if not base:
            return
        sb = getattr(self, "_y_scrollbar", None)
        if not sb:
            return
        self._y_scroll_updating = True
        try:
            y_min, y_max = y_range
            total_min, total_max = base
            total_span = total_max - total_min
            if total_span <= 0:
                return
            visible_span = y_max - y_min
            center = (y_min + y_max) / 2
            min_center = total_min + visible_span / 2
            max_center = total_max - visible_span / 2
            if max_center <= min_center:
                scroll_val = 5000
            else:
                ratio = (center - min_center) / (max_center - min_center)
                scroll_val = int((1.0 - max(0.0, min(1.0, ratio))) * 10000)
            page_step = max(1, int(max(0.0, min(1.0, visible_span / total_span)) * 10000))
            sb.blockSignals(True)
            sb.setValue(scroll_val)
            sb.setPageStep(page_step)
            sb.blockSignals(False)
        except Exception as exc:
            log.debug("Error updating y-scrollbar: %s", exc)
        finally:
            self._y_scroll_updating = False
