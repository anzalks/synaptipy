"""
Wire-hygiene utilities for stdio JSON-RPC MCP transport.

Ensures Matplotlib uses the headless Agg backend and redirects all Python
logging handlers and runtime warnings away from ``sys.stdout`` so third-party
scientific libraries (Neo, PyNWB, HDMF, SciPy) never corrupt JSON-RPC frames.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import logging
import os
import sys
import warnings
from typing import Any


def _is_stdout_stream(stream: Any) -> bool:
    """Return True when *stream* points to process standard output."""
    if stream is None:
        return False
    if stream is sys.stdout or stream is sys.__stdout__:
        return True
    return getattr(stream, "name", None) == "<stdout>"


def _redirect_handler_if_stdout(handler: logging.Handler) -> bool:
    """Redirect a non-file StreamHandler from stdout to stderr."""
    if isinstance(handler, logging.FileHandler) or not isinstance(handler, logging.StreamHandler):
        return False
    if not _is_stdout_stream(getattr(handler, "stream", None)):
        return False
    if hasattr(handler, "setStream"):
        handler.setStream(sys.stderr)
    else:
        handler.stream = sys.stderr
    return True


def _redirect_all_loggers_to_stderr() -> int:
    """Inspect root, synaptipy, and registered loggers and move stdout handlers to stderr."""
    redirected = 0
    seen_ids: set[int] = set()
    candidates: list[Any] = [
        logging.getLogger(),
        logging.getLogger("synaptipy"),
        *list(logging.root.manager.loggerDict.values()),
    ]
    for candidate in candidates:
        if not isinstance(candidate, logging.Logger):
            continue
        if id(candidate) in seen_ids:
            continue
        seen_ids.add(id(candidate))
        for handler in list(candidate.handlers):
            if _redirect_handler_if_stdout(handler):
                redirected += 1

    syn_logger = logging.getLogger("synaptipy")
    root_logger = logging.getLogger()
    if not syn_logger.handlers and not root_logger.handlers:
        stderr_handler = logging.StreamHandler(sys.stderr)
        stderr_handler.setLevel(logging.WARNING)
        stderr_handler.setFormatter(logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
        syn_logger.addHandler(stderr_handler)
    return redirected


def _stderr_showwarning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: Any = None,
    line: str | None = None,
) -> None:
    """Route warnings exclusively to stderr unless an explicit non-stdout stream was provided."""
    target = sys.stderr if (file is None or _is_stdout_stream(file)) else file
    try:
        formatted = warnings.formatwarning(message, category, filename, lineno, line)
        target.write(formatted)
        if hasattr(target, "flush"):
            target.flush()
    except OSError:
        pass


setattr(_stderr_showwarning, "_synaptipy_stdio_hygiene", True)


def configure_stdio_hygiene() -> None:
    """Harden process environment, logging, and warnings before stdio MCP transport starts."""
    os.environ.setdefault("MPLBACKEND", "Agg")
    _redirect_all_loggers_to_stderr()
    if not getattr(warnings.showwarning, "_synaptipy_stdio_hygiene", False):
        warnings.showwarning = _stderr_showwarning
