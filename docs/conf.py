# docs/conf.py
# Configuration file for the Sphinx documentation builder.
# https://www.sphinx-doc.org/en/master/usage/configuration.html

import concurrent.futures as _futures
import datetime as _dt
import os
import sys
import tempfile as _tempfile
import time as _time
import urllib.request as _urlreq
from pathlib import Path as _Path
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# Path setup
# ---------------------------------------------------------------------------
# Add the project src/ directory to sys.path so that autodoc can import the
# package without requiring a full installation.
sys.path.insert(0, os.path.abspath("../src"))

# ---------------------------------------------------------------------------
# Mock heavy / platform-specific import dependencies so that Sphinx autodoc
# can import every module even in a minimal CI / ReadTheDocs build environment
# where PySide6, pyqtgraph, etc. are not installed.
# ---------------------------------------------------------------------------
_MOCK_MODULES = [
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtOpenGL",
    "pyqtgraph",
    "pyqtgraph.opengl",
    "neo",
    "neo.io",
    "neo.core",
    "neo.rawio",
    "pynwb",
    "h5py",
    "hdmf",
    "quantities",
    "scipy",
    "scipy.signal",
    "scipy.optimize",
    "scipy.stats",
    "scipy.interpolate",
    "scipy.ndimage",
    "pywt",
    "pandas",
]

for _mod in _MOCK_MODULES:
    sys.modules[_mod] = MagicMock()

# ---------------------------------------------------------------------------
# Project information
# ---------------------------------------------------------------------------
project = "Synaptipy"
copyright = f"2024-{_dt.datetime.now().year}, Anzal K. Shahul"
author = "Anzal K. Shahul"

# Retrieve version from the package itself; fall back to pyproject.toml
# so docs build correctly even when synaptipy is not installed.
try:
    from synaptipy import __version__ as _version  # noqa: E402

    release = _version
    version = _version
except Exception:
    import re as _re

    _pyproject = os.path.join(os.path.abspath(os.path.dirname(__file__)), "..", "pyproject.toml")
    with open(_pyproject, encoding="utf-8") as _f:
        _m = _re.search(r'^version\s*=\s*"([^"]+)"', _f.read(), _re.MULTILINE)
    version = _m.group(1) if _m else "0.0.0"
    release = version

# ---------------------------------------------------------------------------
# General configuration
# ---------------------------------------------------------------------------
extensions = [
    # Core
    "sphinx.ext.autodoc",
    "sphinx.ext.autosummary",
    "sphinx.ext.napoleon",  # Google / NumPy docstring support
    "sphinx.ext.viewcode",  # Add [source] links
    "sphinx.ext.intersphinx",  # Cross-references to external docs
    "sphinx.ext.todo",  # .. todo:: directives
    "sphinx.ext.coverage",  # Coverage checks
    "sphinx.ext.mathjax",  # Render LaTeX math in HTML output
    # Third-party
    "myst_parser",  # Parse .md files with MyST
    "sphinx_copybutton",  # Copy-button on code blocks
    "sphinx_design",  # Cards, grids, tabs, etc.
]

# Autosummary: generate stub files automatically
autosummary_generate = True

# Napoleon settings
napoleon_google_docstring = True
napoleon_numpy_docstring = True
napoleon_preprocess_types = True
napoleon_use_param = True
napoleon_use_rtype = True
napoleon_attr_annotations = True

# Autodoc settings
autodoc_default_options = {
    "members": True,
    "undoc-members": False,
    "private-members": False,
    "show-inheritance": True,
    "member-order": "bysource",
}
autodoc_typehints = "none"
autodoc_typehints_description_target = "documented"
autoclass_content = "both"

# MyST parser settings
myst_enable_extensions = [
    "colon_fence",
    "deflist",
    "dollarmath",
    "fieldlist",
    "html_image",
    "tasklist",
]
myst_heading_anchors = 3
# Suppress false-positive warnings for same-page #anchor links in ToC lists.
# MyST validates '#anchor' hrefs as cross-document references during parse before
# heading IDs are assigned; the links are correct in the rendered HTML.
suppress_warnings = ["myst.xref_missing", "intersphinx", "intersphinx.external"]

# Source suffixes
source_suffix = {
    ".rst": "restructuredtext",
    ".md": "markdown",
}

# Intersphinx mapping - prefetch external objects.inv files concurrently with a
# short timeout and pass validated local inventory files to Sphinx. This keeps
# cross-references active whenever upstream hosts respond while guaranteeing
# transient third-party outages (e.g. docs.scipy.org timeouts on CI runners) or
# offline build environments never trigger untyped Sphinx fetch warnings under -W.
intersphinx_timeout = 10
_CANDIDATE_INTERSPHINX_URLS: dict[str, str] = {
    "python": "https://docs.python.org/3",
    "numpy": "https://numpy.org/doc/stable/",
    "scipy": "https://docs.scipy.org/doc/scipy/",
    "pandas": "https://pandas.pydata.org/docs/",
    "neo": "https://neo.readthedocs.io/en/latest/",
    "pynwb": "https://pynwb.readthedocs.io/en/stable/",
    "pyqtgraph": "https://pyqtgraph.readthedocs.io/en/latest/",
}
_INTERSPHINX_CACHE_DIR = _Path(_tempfile.gettempdir()) / "synaptipy_intersphinx_cache"
_INTERSPHINX_TTL_SECONDS = 3600


def _fetch_single_inventory(name: str, base_url: str, timeout: float = 5.0) -> tuple[str, str] | None:
    """Download and cache a valid Sphinx objects.inv file, returning (base_url, local_path) or None."""
    cache_file = _INTERSPHINX_CACHE_DIR / f"{name}_objects.inv"
    try:
        if cache_file.is_file() and (_time.time() - cache_file.stat().st_mtime) < _INTERSPHINX_TTL_SECONDS:
            if cache_file.read_bytes().startswith(b"# Sphinx inventory version"):
                return (base_url, str(cache_file))
    except OSError:
        pass

    inv_url = f"{base_url.rstrip('/')}/objects.inv"
    req = _urlreq.Request(inv_url, headers={"User-Agent": "Synaptipy-Sphinx/1.0"})
    try:
        with _urlreq.urlopen(req, timeout=timeout) as resp:  # nosec B310
            payload = resp.read()
    except Exception:
        return None

    if not payload.startswith(b"# Sphinx inventory version"):
        return None

    try:
        _INTERSPHINX_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp_file = _INTERSPHINX_CACHE_DIR / f".{name}_{os.getpid()}.tmp"
        tmp_file.write_bytes(payload)
        os.replace(tmp_file, cache_file)
        return (base_url, str(cache_file))
    except OSError:
        return None


def _build_intersphinx_mapping(candidates: dict[str, str]) -> dict[str, tuple[str, str]]:
    """Build intersphinx_mapping from all reachable, header-validated upstream inventories."""
    with _futures.ThreadPoolExecutor(max_workers=max(1, len(candidates))) as pool:
        futures = {name: pool.submit(_fetch_single_inventory, name, url) for name, url in candidates.items()}
    resolved: dict[str, tuple[str, str]] = {}
    for name in candidates:
        spec = futures[name].result()
        if spec is not None:
            resolved[name] = spec
    return resolved


intersphinx_mapping = _build_intersphinx_mapping(_CANDIDATE_INTERSPHINX_URLS)

# The master toctree document
master_doc = "index"

# Patterns to exclude from documentation build
exclude_patterns = [
    "_build",
    "Thumbs.db",
    ".DS_Store",
    ".agent/*",
    ".github/*",
    "development/decisions/**",
    "development/manuals/MANUAL_TESTING_GUIDE.md",
    "development/manuals/index.md",
    "development_logs/**",
]

# Pygments syntax highlighting style
pygments_style = "sphinx"
# Use "none" so code blocks without an explicit language tag are not lexed
# (avoids warnings for ASCII-art / emoji-containing blocks in dev logs)
highlight_language = "none"

# ---------------------------------------------------------------------------
# HTML output options - ReadTheDocs theme
# ---------------------------------------------------------------------------
html_theme = "sphinx_rtd_theme"

html_theme_options = {
    "logo_only": False,
    "prev_next_buttons_location": "bottom",
    "style_external_links": True,
    "collapse_navigation": False,
    "sticky_navigation": True,
    "navigation_depth": 4,
    "includehidden": True,
    "titles_only": False,
}

html_context = {
    "display_github": True,
    "github_user": "anzalks",
    "github_repo": "synaptipy",
    "github_version": "main",
    "conf_py_path": "/docs/",
}

# Custom static files (CSS overrides, images, etc.)
html_static_path = ["_static"]

html_css_files = [
    "custom.css",
]

html_logo = "_static/logo.png"
html_favicon = "_static/logo.png"

html_last_updated_fmt = "%b %d, %Y"

# ---------------------------------------------------------------------------
# LaTeX / PDF output options
# ---------------------------------------------------------------------------
latex_elements: dict = {}
latex_documents = [
    (
        master_doc,
        "synaptipy.tex",
        "Synaptipy Documentation",
        "Anzal K. Shahul",
        "manual",
    ),
]

# ---------------------------------------------------------------------------
# Todo extension
# ---------------------------------------------------------------------------
todo_include_todos = True

# ---------------------------------------------------------------------------
# Linkcheck options
# ---------------------------------------------------------------------------
# Skip URLs that return 403 to automated bots (publisher paywalls / crawl
# protection) but are genuinely valid links. Using regex patterns.
linkcheck_ignore = [
    r"https://pubs\.acs\.org/",  # ACS - blocks crawlers with 403
    r"https://direct\.mit\.edu/",  # MIT Press - blocks crawlers with 403
    r"https://journals\.physiology\.org/",  # APS - blocks crawlers with 403
    r"https://www\.physiology\.org/",  # APS (new redirect host) - blocks crawlers with 403
    r"https://elifesciences\.org/",  # eLife - blocks crawlers with 406
    r"https://physoc\.onlinelibrary\.wiley\.com/",  # Wiley/J.Physiol - blocks crawlers with 403
    r"https://www\.jneurosci\.org/",  # JNeurosci - blocks crawlers with 403
    r"https://www\.tandfonline\.com/",  # Taylor & Francis - blocks crawler checks with 403
    r"https://rupress\.org/",  # Rockefeller University Press - blocks crawler checks with 403
    r"https://www\.annualreviews\.org/",  # Annual Reviews - blocks crawler checks with 403
    r"https://digital-library\.theiet\.org/",  # IET Digital Library - blocks crawler checks with 403
    r"https?://link\.springer\.com/",  # Springer Nature WAF - blocks automated crawlers with 404/403
    r"https://www\.nature\.com/",  # Springer Nature WAF - blocks automated crawlers with 404/403
    r"https://github\.com/anzalks/synaptipy#dependencies-and-citations",  # anchor check can be flaky in CI
    r"https://codecov\.io/",  # badge endpoint returns 504 under CI load
    r"https://img\.shields\.io/",  # dynamic badge endpoint times out under CI load
    r"https://flat\.badgen\.net/",  # dynamic badge endpoint times out under CI load
    r"https://docs\.scipy\.org/",  # SciPy docs CDN times out automated CI linkcheck bursts
    # DOI links whose publisher blocks automated checks. Include both publisher
    # domains above and doi.org prefixes here so Sphinx 7/8 and Sphinx 9 both
    # ignore crawler-blocked publisher redirects cleanly.
    r"https://doi\.org/10\.1007/",  # Springer - WAF blocks automated crawlers
    r"https://doi\.org/10\.1038/",  # Nature - WAF blocks automated crawlers
    r"https://doi\.org/10\.1101/cshperspect\.a005702",  # CSH Perspectives - 403 to crawlers
    r"https://doi\.org/10\.3389/fninf\.2014\.00010",  # Frontiers - read timeout to crawlers
    r"https://doi\.org/10\.1146/annurev\.",  # Annual Reviews - 403 to crawlers
    r"https://doi\.org/10\.1049/pi-3\.1949\.0101",  # IET Digital Library - 403 to crawlers
    r"https://doi\.org/10\.1152/",  # APS (www.physiology.org) - 403 to crawlers
]
# Allow redirects without treating them as broken (DOI resolvers always redirect)
linkcheck_allowed_redirects = {
    r"https://doi\.org/.*": r".*",
    r"https://github\.com/anzalks/synaptipy/releases/latest.*": r"https://github\.com/anzalks/synaptipy/releases/.*",
}
linkcheck_timeout = 15
linkcheck_retries = 2

# ---------------------------------------------------------------------------
# Qt Help output options
# qthelp_basename  - stem for the generated .qch / .qhc artefacts
# qthelp_namespace - unique reverse-DNS identifier required by QHelpEngine
# qthelp_theme     - standalone HTML theme (no inter-page JS dependencies)
# ---------------------------------------------------------------------------
qthelp_basename = "synaptipy"
qthelp_namespace = "org.synaptipy.docs"
qthelp_theme = "nonav"
