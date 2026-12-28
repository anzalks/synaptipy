# src/synaptipy/application/gui/help_window.py
# -*- coding: utf-8 -*-
"""
Offline Help viewer for synaptipy.

Provides :class:`HelpWindow`, a standalone desktop window that displays the
bundled documentation without requiring an internet connection.

Three-tier resolution strategy
-------------------------------
1. **QHelpEngine** (`.qhc` / `.qch` artefacts) - full Contents/Index/Search
   navigation.  Available when :func:`build_offline_help.py` has been run,
   i.e. always in the PyInstaller bundle and in development after running the
   build script.

2. **Local HTML fallback** - ``QTextBrowser`` loading the Sphinx-built HTML
   tree.  Triggered when no ``.qhc`` is found but an ``index.html`` exists in
   one of the standard locations (e.g. plain ``pip install`` with HTML docs
   bundled in the wheel, or a dev checkout after ``make html``).

3. **Graceful message** - shown only when neither artefact type is present,
   with instructions for building them and a link to the online docs.

Path resolution order
----------------------
For each tier the search order is:

* ``sys._MEIPASS/...`` - PyInstaller frozen bundle.
* ``<package_root>/resources/docs/...`` - installed package (site-packages) or
  editable install.  ``<package_root>`` is
  ``Path(__file__).resolve().parents[2]`` which equals
  ``src/synaptipy/`` for an editable install and
  ``<site-packages>/Synaptipy/`` for a regular install.
* ``<repo_root>/docs/_build/...`` - development checkout after running
  ``make html`` / ``make qthelp``.
"""

import logging
import re
import sys
from pathlib import Path
from typing import Optional

import shiboken6
from PySide6 import QtCore, QtGui, QtHelp, QtWidgets

from synaptipy.shared.theme_manager import get_theme_signals, is_dark_mode

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Resource path resolution
# ---------------------------------------------------------------------------

# Relative to sys._MEIPASS root
_QHC_MEIPASS = Path("synaptipy") / "resources" / "docs" / "synaptipy.qhc"
_HTML_MEIPASS = Path("synaptipy") / "resources" / "docs" / "html"


def _pkg_root() -> Path:
    """Return the package root directory.

    * Editable install: ``src/synaptipy/``
    * Regular install:  ``<site-packages>/Synaptipy/``

    ``help_window.py`` lives two levels below the package root::

        <pkg_root>/application/gui/help_window.py
    """
    return Path(__file__).resolve().parents[2]


def _repo_root() -> Path:
    """Return the repository root (only meaningful in a source checkout).

    ``help_window.py`` lives four levels below the repo root::

        <repo_root>/src/synaptipy/application/gui/help_window.py
    """
    return Path(__file__).resolve().parents[4]


def resolve_qhc_path() -> Optional[Path]:
    """Return the absolute path to ``synaptipy.qhc``, or *None* if not found.

    Search order:

    1. ``sys._MEIPASS`` (PyInstaller frozen bundle).
    2. ``<package_root>/resources/docs/synaptipy.qhc`` (pip install or editable
       install after running ``build_offline_help.py``).
    3. ``<repo_root>/docs/_build/qthelp/synaptipy.qhc`` (development checkout
       after ``make qthelp``).
    """
    if hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / _QHC_MEIPASS
        if candidate.exists():
            return candidate

    candidate = _pkg_root() / "resources" / "docs" / "synaptipy.qhc"
    if candidate.exists():
        return candidate

    candidate = _repo_root() / "docs" / "_build" / "qthelp" / "synaptipy.qhc"
    if candidate.exists():
        return candidate

    return None


def resolve_html_path() -> Optional[Path]:
    """Return the directory containing offline HTML docs, or *None* if absent.

    Search order:

    1. ``sys._MEIPASS/.../docs/html/`` (PyInstaller frozen bundle).
    2. ``<package_root>/resources/docs/html/`` (pip install or editable
       install after running ``build_offline_help.py``).
    3. ``<repo_root>/docs/_build/html/`` (development checkout after
       ``make html``).
    """
    if hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / _HTML_MEIPASS
        if (candidate / "index.html").exists():
            return candidate

    candidate = _pkg_root() / "resources" / "docs" / "html"
    if (candidate / "index.html").exists():
        return candidate

    candidate = _repo_root() / "docs" / "_build" / "html"
    if (candidate / "index.html").exists():
        return candidate

    return None


# ---------------------------------------------------------------------------
# QTextBrowser subclass for qthelp:// URLs (tier 1)
# ---------------------------------------------------------------------------


def _build_help_css(dark: bool) -> str:
    """Return theme-aware RichText CSS for QTextBrowser offline help pages."""
    if dark:
        bg = "#232323"
        fg = "#e6edf3"
        link = "#58a6ff"
        code_bg = "#2f353d"
        code_fg = "#f0f6fc"
        pre_bg = "#1b1f24"
        border = "#444c56"
        th_bg = "#2d333b"
        note_bg = "#2b313a"
    else:
        bg = "#ffffff"
        fg = "#1f2328"
        link = "#0969da"
        code_bg = "#f0f3f6"
        code_fg = "#1f2328"
        pre_bg = "#f6f8fa"
        border = "#d0d7de"
        th_bg = "#f0f3f6"
        note_bg = "#f6f8fa"

    return f"""
        body {{ background-color: {bg}; color: {fg}; font-size: 11pt; line-height: 1.45; margin: 12px; }}
        h1, h2, h3, h4 {{ color: {fg}; margin-top: 16px; margin-bottom: 6px; }}
        a, a:link, a:visited {{ color: {link}; text-decoration: none; }}
        code, tt {{ background-color: {code_bg}; color: {code_fg}; padding: 1px 4px; font-family: monospace; }}
        pre, div.highlight {{
            background-color: {pre_bg}; color: {code_fg}; padding: 10px; border: 1px solid {border};
        }}
        table {{ border-collapse: collapse; margin: 10px 0; }}
        th {{
            background-color: {th_bg}; color: {fg}; padding: 6px 10px;
            border: 1px solid {border}; font-weight: bold;
        }}
        td {{ background-color: {bg}; color: {fg}; padding: 6px 10px; border: 1px solid {border}; }}
        div.admonition, div.note, div.warning, div.tip, div.important, div.sidebar {{
            background-color: {note_bg}; color: {fg}; border: 1px solid {border}; padding: 8px 12px; margin: 10px 0;
        }}
    """


_RE_LINK_STYLESHEET = re.compile(r"<link\b[^>]*rel=[\"']?stylesheet[\"']?[^>]*>", re.IGNORECASE)
_RE_SCRIPT_BLOCK = re.compile(r"<script\b[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL)
_RE_STYLE_BLOCK = re.compile(r"<style\b[^>]*>.*?</style>", re.IGNORECASE | re.DOTALL)
_RE_RTD_NAV = re.compile(
    r"<nav\b[^>]*class=[\"'][^\"']*wy-nav-side[^\"']*[\"'][^>]*>.*?</nav>", re.IGNORECASE | re.DOTALL
)
_RE_RTD_HEADER = re.compile(
    r"<nav\b[^>]*class=[\"'][^\"']*wy-nav-top[^\"']*[\"'][^>]*>.*?</nav>", re.IGNORECASE | re.DOTALL
)
_RE_BREADCRUMBS = re.compile(
    r"<div\b[^>]*role=[\"']navigation[\"'][^>]*aria-label=[\"']Page navigation[\"'][^>]*>.*?</div>",
    re.IGNORECASE | re.DOTALL,
)
_RE_FOOTER = re.compile(r"<footer\b[^>]*>.*?</footer>", re.IGNORECASE | re.DOTALL)
_RE_REMOTE_IMG = re.compile(
    r"<a\b[^>]*>\s*<img\b[^>]*src=[\"']https?://[^\"']+[\"'][^>]*>\s*</a>"
    r"|<img\b[^>]*src=[\"']https?://[^\"']+[\"'][^>]*>",
    re.IGNORECASE | re.DOTALL,
)
_RE_HEADERLINK = re.compile(
    r"<a\b[^>]*class=[\"'][^\"']*headerlink[^\"']*[\"'][^>]*>.*?</a>",
    re.IGNORECASE | re.DOTALL,
)


def _sanitize_sphinx_html(raw_html: str) -> str:
    """Strip Sphinx ReadTheDocs sidebar/stylesheets so QTextBrowser renders clean themed content."""
    cleaned = _RE_LINK_STYLESHEET.sub("", raw_html)
    cleaned = _RE_SCRIPT_BLOCK.sub("", cleaned)
    cleaned = _RE_STYLE_BLOCK.sub("", cleaned)
    cleaned = _RE_RTD_NAV.sub("", cleaned)
    cleaned = _RE_RTD_HEADER.sub("", cleaned)
    cleaned = _RE_BREADCRUMBS.sub("", cleaned)
    cleaned = _RE_FOOTER.sub("", cleaned)
    cleaned = _RE_REMOTE_IMG.sub("", cleaned)
    cleaned = _RE_HEADERLINK.sub("", cleaned)
    # Remove inline Pygments light-mode token styles if dark mode is active so code stays legible
    if is_dark_mode():
        cleaned = re.sub(r'<span\s+class="[^"]*"[^>]*>', "<span>", cleaned)
    return cleaned


def _notify_missing_help_target(widget: QtWidgets.QWidget, target: object) -> None:
    """Log a debug note and display a brief status-bar hint instead of rendering a broken page."""
    log.debug("Offline help target not bundled locally: %s", target)
    win = widget.window()
    if isinstance(win, QtWidgets.QMainWindow):
        bar = win.statusBar()
        if bar is not None:
            bar.showMessage("Requested source or page is not included in offline help; see online documentation.", 4000)


class _HelpBrowser(QtWidgets.QTextBrowser):
    """``QTextBrowser`` subclass that can render ``qthelp://`` URLs."""

    def __init__(self, help_engine: QtHelp.QHelpEngine, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self._engine = help_engine
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._navigate)
        self.apply_theme_css()

    def apply_theme_css(self) -> None:
        """Refresh RichText CSS for current Light/Dark mode."""
        self.document().setDefaultStyleSheet(_build_help_css(is_dark_mode()))
        if not self.source().isEmpty():
            self.reload()

    def loadResource(self, resource_type: int, url: QtCore.QUrl) -> object:  # noqa: N802
        """Intercept ``qthelp://`` requests and serve sanitized HTML/assets from the engine."""
        if url.scheme() == "qthelp":
            if url.path().lower().endswith(".css"):
                return QtCore.QByteArray(b"")
            data = self._engine.fileData(url)
            if data:
                if url.path().lower().endswith((".html", ".htm")):
                    text = bytes(data).decode("utf-8", errors="replace")
                    return _sanitize_sphinx_html(text).encode("utf-8")
                return data
        return super().loadResource(resource_type, url)

    def setSource(self, url: QtCore.QUrl, *args: object) -> None:  # noqa: N802
        """Guard navigation against unbundled qthelp:// targets (such as _modules/[source])."""
        if url.scheme() in ("http", "https"):
            QtGui.QDesktopServices.openUrl(url)
            return
        if url.scheme() == "qthelp":
            probe = QtCore.QUrl(url)
            probe.setFragment("")
            probe.setQuery("")
            if not self._engine.fileData(probe):
                _notify_missing_help_target(self, url.toString())
                return
        super().setSource(url, *args)  # type: ignore[arg-type]

    def _navigate(self, url: QtCore.QUrl) -> None:
        """Handle link clicks inside the browser pane."""
        if url.scheme() in ("http", "https"):
            QtGui.QDesktopServices.openUrl(url)
            return
        if not url.scheme() and not self.source().isEmpty():
            url = self.source().resolved(url)
        self.setSource(url)


# ---------------------------------------------------------------------------
# QTextBrowser subclass for local HTML file:// tree (tier 2)
# ---------------------------------------------------------------------------


class _LocalHtmlBrowser(QtWidgets.QTextBrowser):
    """``QTextBrowser`` that serves a local Sphinx HTML tree with theme-aware sanitization."""

    def __init__(self, html_root: Path, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self._html_root = html_root.resolve()
        self._home = QtCore.QUrl.fromLocalFile(str(self._html_root / "index.html"))
        self.setSearchPaths([str(self._html_root)])
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._navigate)
        self.apply_theme_css()

    def apply_theme_css(self) -> None:
        """Refresh RichText CSS for current Light/Dark mode."""
        self.document().setDefaultStyleSheet(_build_help_css(is_dark_mode()))
        if not self.source().isEmpty():
            self.reload()

    def _resolve_local_candidate(self, url: QtCore.QUrl) -> Optional[Path]:
        """Resolve *url* to an on-disk Path under ``_html_root`` (ignoring URL fragments)."""
        path_str = url.toLocalFile() if url.isLocalFile() else url.path()
        if not path_str:
            return None
        candidate = Path(path_str)
        if not candidate.is_absolute():
            candidate = (self._html_root / path_str.lstrip("/")).resolve()
        return candidate

    def loadResource(self, resource_type: int, url: QtCore.QUrl) -> object:  # noqa: N802
        """Serve sanitized local HTML files and suppress conflicting Sphinx RTD CSS."""
        path_str = url.toLocalFile() if url.isLocalFile() else url.path()
        if path_str.lower().endswith(".css"):
            return ""
        if path_str.lower().endswith((".html", ".htm")):
            candidate = self._resolve_local_candidate(url)
            if candidate is not None and candidate.is_file():
                try:
                    raw = candidate.read_text(encoding="utf-8", errors="replace")
                    return _sanitize_sphinx_html(raw)
                except OSError:
                    pass
        return super().loadResource(resource_type, url)

    def go_home(self) -> None:
        """Navigate to the documentation index page."""
        self.setSource(self._home)

    def setSource(self, url: QtCore.QUrl, *args: object) -> None:  # noqa: N802
        """Navigate to *url* only when the local target exists, keeping the current page otherwise."""
        if url.scheme() in ("http", "https"):
            QtGui.QDesktopServices.openUrl(url)
            return
        resolved = url
        if not resolved.isLocalFile() and not resolved.scheme():
            if not resolved.path() and resolved.fragment() and not self.source().isEmpty():
                super().setSource(resolved, *args)  # type: ignore[arg-type]
                return
            base = self.source() if not self.source().isEmpty() else self._home
            resolved = base.resolved(resolved)
        if resolved.isEmpty():
            return
        candidate = self._resolve_local_candidate(resolved)
        if candidate is None or not candidate.is_file():
            _notify_missing_help_target(self, candidate if candidate is not None else resolved.toString())
            return
        super().setSource(resolved, *args)  # type: ignore[arg-type]

    def _navigate(self, url: QtCore.QUrl) -> None:
        """Delegate external URLs to the system browser; resolve relative local links cleanly."""
        if url.scheme() in ("http", "https"):
            QtGui.QDesktopServices.openUrl(url)
            return
        if not url.isLocalFile() and not url.scheme():
            if not url.path() and url.fragment() and not self.source().isEmpty():
                self.setSource(url)
                return
            base = self.source() if not self.source().isEmpty() else self._home
            url = base.resolved(url)
        self.setSource(url)


# ---------------------------------------------------------------------------
# Main Help Window
# ---------------------------------------------------------------------------


class HelpWindow(QtWidgets.QMainWindow):
    """Standalone offline documentation viewer.

    Tries three rendering strategies in order:

    1. Full ``QHelpEngine`` viewer (Contents / Index / Search tabs + browser).
    2. Local HTML viewer using ``QTextBrowser`` with back/forward/home toolbar.
    3. Informational fallback message with build instructions.

    Instantiation never raises; the window always shows *something*.

    Args:
        parent: Optional parent widget.  Pass *None* (default) for a
                top-level window.
    """

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Synaptipy - Offline Documentation")
        self.resize(1100, 700)
        self._browser: Optional[QtWidgets.QTextBrowser] = None
        get_theme_signals().theme_changed.connect(self._on_theme_changed)

        # --- Tier 1: QHelpEngine ---
        qhc_path = resolve_qhc_path()
        if qhc_path is not None:
            engine = QtHelp.QHelpEngine(str(qhc_path), self)
            if engine.setupData():
                self._engine = engine
                self._build_help_ui()
                return
            log.warning("QHelpEngine.setupData() failed for %s: %s", qhc_path, engine.error())

        # --- Tier 2: local HTML ---
        html_path = resolve_html_path()
        if html_path is not None:
            self._build_html_viewer_ui(html_path)
            return

        # --- Tier 3: graceful message ---
        self._build_no_docs_ui()

    @QtCore.Slot(str)
    def _on_theme_changed(self, _mode: str) -> None:
        """Refresh document CSS when application theme changes."""
        if self._browser is not None and hasattr(self._browser, "apply_theme_css"):
            self._browser.apply_theme_css()

    # ------------------------------------------------------------------
    # UI construction helpers
    # ------------------------------------------------------------------

    def _build_help_ui(self) -> None:
        """Construct the full QHelpEngine two-pane viewer (tier 1).

        Left pane layout::

            ┌──────────────────────┐
            │  QTabWidget          │  Contents / Index / Search
            │  (stretch = 1)       │
            ├──────────────────────┤
            │  QLabel (online link)│  fixed height; opens system browser
            └──────────────────────┘
        """
        self._browser = _HelpBrowser(self._engine, self)
        self._browser.setMinimumWidth(400)

        nav_tabs = QtWidgets.QTabWidget()
        nav_tabs.addTab(self._engine.contentWidget(), "Contents")
        nav_tabs.addTab(self._engine.indexWidget(), "Index")
        nav_tabs.addTab(self._build_search_tab(), "Search")

        # Online documentation link pinned to the bottom of the left pane.
        # setOpenExternalLinks(True) delegates the click to the OS browser
        # via QDesktopServices - no custom slot required.
        online_link = QtWidgets.QLabel(
            '<a href="https://synaptipy.readthedocs.io/en/latest/">' "View Online Documentation</a>"
        )
        online_link.setOpenExternalLinks(True)
        online_link.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        online_link.setContentsMargins(6, 4, 6, 6)
        online_link.setToolTip("Open the online documentation in your web browser")

        left_pane = QtWidgets.QWidget()
        left_layout = QtWidgets.QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)
        left_layout.addWidget(nav_tabs)
        left_layout.addWidget(online_link)

        left_pane.setMinimumWidth(240)
        left_pane.setMaximumWidth(380)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        splitter.addWidget(left_pane)
        splitter.addWidget(self._browser)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([280, 820])
        self.setCentralWidget(splitter)

        self._engine.contentWidget().linkActivated.connect(self._browser.setSource)
        self._engine.indexWidget().linkActivated.connect(self._on_index_activated)
        self._open_home_page()

    def _build_search_tab(self) -> QtWidgets.QWidget:
        """Return the QHelpEngine full-text search widget."""
        search_engine = self._engine.searchEngine()
        search_engine.reindexDocumentation()

        container = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(container)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        query_widget = search_engine.queryWidget()
        layout.addWidget(query_widget)
        result_widget = search_engine.resultWidget()
        layout.addWidget(result_widget)

        query_widget.search.connect(lambda: search_engine.search(query_widget.searchInput()))
        result_widget.requestShowLink.connect(self._browser.setSource)
        return container

    def _build_html_viewer_ui(self, html_root: Path) -> None:
        """Construct a simple HTML browser with navigation toolbar (tier 2).

        ``QTextBrowser`` renders Sphinx HTML acceptably without JavaScript.
        A lightweight toolbar provides back / forward / home navigation and
        displays the current page title.
        """
        browser = _LocalHtmlBrowser(html_root, self)
        self._browser = browser

        # --- Toolbar ---
        toolbar = self.addToolBar("Navigation")
        toolbar.setMovable(False)

        back_action = toolbar.addAction("\u25c0  Back")
        back_action.setToolTip("Go to the previous page")
        back_action.triggered.connect(browser.backward)
        browser.backwardAvailable.connect(back_action.setEnabled)
        back_action.setEnabled(False)

        fwd_action = toolbar.addAction("Forward  \u25b6")
        fwd_action.setToolTip("Go to the next page")
        fwd_action.triggered.connect(browser.forward)
        browser.forwardAvailable.connect(fwd_action.setEnabled)
        fwd_action.setEnabled(False)

        toolbar.addSeparator()

        home_action = toolbar.addAction("\u2302  Home")
        home_action.setToolTip("Return to the documentation index")
        home_action.triggered.connect(browser.go_home)

        toolbar.addSeparator()

        self._html_title_label = QtWidgets.QLabel()
        toolbar.addWidget(self._html_title_label)
        browser.sourceChanged.connect(
            lambda url: self._html_title_label.setText(browser.documentTitle() or url.fileName())
        )

        self.setCentralWidget(browser)
        # Load home page after the window is assembled
        browser.go_home()

    def _build_no_docs_ui(self) -> None:
        """Show instructions when no documentation artefacts are found (tier 3)."""
        message = QtWidgets.QLabel(
            "<h3>Offline documentation not available</h3>"
            "<p>Neither compiled Qt Help files (<code>synaptipy.qhc</code>) nor"
            " pre-built HTML documentation were found.</p>"
            "<p>To build both and make them available for future runs:</p>"
            "<pre>  python scripts/build_offline_help.py</pre>"
            "<p>For development, building only the HTML is sufficient:</p>"
            "<pre>  cd docs &amp;&amp; make html</pre>"
            "<p>Online documentation is always available at "
            "<a href='https://synaptipy.readthedocs.io'>"
            "synaptipy.readthedocs.io</a>.</p>"
        )
        message.setOpenExternalLinks(True)
        message.setWordWrap(True)
        message.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        message.setContentsMargins(24, 24, 24, 24)
        self.setCentralWidget(message)

    # ------------------------------------------------------------------
    # Navigation helpers (tier 1 only)
    # ------------------------------------------------------------------

    def _open_home_page(self) -> None:
        """Navigate to the documentation start page (QHelpEngine tier)."""
        for name in ("index.html", "user_guide.html"):
            url = QtCore.QUrl(f"qthelp://org.synaptipy.docs/doc/{name}")
            if self._engine.fileData(url):
                self._browser.setSource(url)
                return
        log.debug("HelpWindow: could not locate a home page in the Qt Help archive.")

    def _on_index_activated(self, url: QtCore.QUrl, keyword: str) -> None:  # noqa: ARG002
        """Navigate to *url* when a keyword index entry is activated."""
        self._browser.setSource(url)

    def closeEvent(self, event) -> None:
        """Disconnect singleton theme signals when the help window closes."""
        try:
            from synaptipy.shared.theme_manager import get_theme_signals

            get_theme_signals().theme_changed.disconnect(self._on_theme_changed)
        except (TypeError, RuntimeError):
            pass
        from synaptipy.application.gui.widgets.plot_canvas import SynaptipyPlotCanvas

        SynaptipyPlotCanvas.retain_widget_for_macos_offscreen(self)
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# Convenience: re-use a single instance per session
# ---------------------------------------------------------------------------

_instance: Optional[HelpWindow] = None


def show_help_window(parent: Optional[QtWidgets.QWidget] = None) -> HelpWindow:
    """Return (and show/raise) the singleton :class:`HelpWindow`."""
    global _instance
    if _instance is None or not shiboken6.isValid(_instance):
        _instance = HelpWindow(parent)
    _instance.show()
    _instance.raise_()
    _instance.activateWindow()
    return _instance
