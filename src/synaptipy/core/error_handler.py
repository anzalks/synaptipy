# src/synaptipy/core/error_handler.py
# -*- coding: utf-8 -*-
"""
Offline, privacy-respecting crash reporter for synaptipy.

This module intercepts fatal unhandled Python exceptions **before** they
silently terminate the process.  It assembles a GitHub-ready Markdown
report containing:

- Synaptipy version
- Python version and platform string
- PySide6 version
- OS description (``platform.platform()``)
- Full formatted stack trace

The report is displayed in a safe emergency ``QDialog`` with two buttons:

- **Copy to Clipboard** -- copies the Markdown string so the user can
  paste it directly into a GitHub Issue.
- **Exit** -- closes the dialog and terminates the process.

Usage
-----
Call :func:`install_excepthook` once, **before** ``QApplication`` is
instantiated, at the very top of the application entry point::

    from synaptipy.core.error_handler import install_excepthook
    install_excepthook()

The hook is safe to call even in headless / test environments: when no
``QApplication`` is running the error falls back to ``sys.__excepthook__``
(stderr output).

Note
----
``SystemExit`` and ``KeyboardInterrupt`` are intentionally *not* intercepted
so that normal shutdown (``sys.exit()``) and Ctrl-C still work as expected.
"""

from __future__ import annotations

import logging
import os
import platform
import sys
import traceback

from synaptipy.shared.error_handling import (
    get_pyside6_version,
    has_running_qapplication,
    show_emergency_crash_dialog,
)

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Public constants
# ---------------------------------------------------------------------------

GITHUB_ISSUES_URL: str = "https://github.com/anzalks/synaptipy/issues/new"


# ---------------------------------------------------------------------------
# Markdown report builder (pure Python, no Qt required)
# ---------------------------------------------------------------------------


def build_crash_markdown(traceback_text: str) -> str:
    """Assemble a GitHub-ready Markdown crash report.

    Parameters
    ----------
    traceback_text : str
        The formatted traceback string from
        ``"".join(traceback.format_exception(...))``.

    Returns
    -------
    str
        Multi-line Markdown string ready for a GitHub Issue body.
    """
    try:
        from synaptipy import __version__ as synaptipy_version
    except Exception:
        synaptipy_version = "unknown"

    os_info = platform.platform(aliased=True, terse=False)
    python_info = f"{sys.version} [{platform.python_implementation()} {platform.python_version()}]"
    pyside_version = get_pyside6_version()

    lines = [
        "# Synaptipy Crash Report",
        "",
        "## Environment",
        "",
        "| Property | Value |",
        "|---|---|",
        f"| **Synaptipy** | `{synaptipy_version}` |",
        f"| **Python** | `{python_info}` |",
        f"| **PySide6** | `{pyside_version}` |",
        f"| **OS** | `{os_info}` |",
        "",
        "## Stack Trace",
        "",
        "```python-traceback",
        traceback_text.rstrip(),
        "```",
        "",
        "*Please paste this report into a new "
        f"[GitHub Issue]({GITHUB_ISSUES_URL}) "
        "so we can fix this. Thank you!*",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Emergency QDialog delegation (keeps core/ free of PySide6 imports)
# ---------------------------------------------------------------------------


def _show_crash_dialog(markdown_report: str) -> None:
    """Display *markdown_report* via the shared GUI emergency dialog helper."""
    show_emergency_crash_dialog(markdown_report, GITHUB_ISSUES_URL)


# ---------------------------------------------------------------------------
# sys.excepthook installer
# ---------------------------------------------------------------------------


def install_excepthook(headless: bool = False) -> None:
    """Install the Synaptipy crash reporter as ``sys.excepthook``."""
    if getattr(sys.excepthook, "_synaptipy_crash_reporter", False):
        log.debug("error_handler: excepthook already installed, skipping.")
        return

    def _excepthook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, (SystemExit, KeyboardInterrupt)):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return

        tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log.critical("Unhandled exception:\n%s", tb_str)

        markdown = build_crash_markdown(tb_str)
        force_headless = headless or os.environ.get("SYNAPTIPY_HEADLESS_CRASH_EXIT") == "1"

        if not force_headless:
            try:
                if has_running_qapplication():
                    _show_crash_dialog(markdown)
                    return
            except Exception as exc:
                log.debug("error_handler: GUI dialog fallback triggered: %s", exc)

        sys.__excepthook__(exc_type, exc_value, exc_tb)
        sys.stderr.write("\n--- Synaptipy Crash Report (Markdown) ---\n")
        sys.stderr.write(f"{markdown}\n")

    _excepthook._synaptipy_crash_reporter = True  # type: ignore[attr-defined]
    sys.excepthook = _excepthook
    log.debug("error_handler: crash-reporter excepthook installed.")
