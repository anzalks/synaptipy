"""Store immutable draft snapshots and install a reviewed plugin atomically."""

import hashlib
import json
import keyword
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

from synaptipy import __version__

DRAFT_DIR = Path.home() / ".synaptipy" / "plugin_drafts"


def check_name(name: str) -> None:
    """Require a registry name that is also a portable Python filename."""
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", name)
        or keyword.iskeyword(name)
        or re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", name)
    ):
        raise ValueError("Choose a lowercase Python identifier as the plugin name (up to 80 characters).")


def _encode(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _atomic_write(path: Path, contents: bytes, *, replace: bool = True) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            with handle:
                handle.write(contents)
            if replace:
                temporary.replace(path)
            else:
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    raise
                except (AttributeError, NotImplementedError, OSError):
                    if path.exists():
                        raise FileExistsError(path)
                    temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def save_draft(name: str, definition: str | dict, source: str, test_cases: list[dict]) -> dict[str, str]:
    """Write an immutable draft outside the active plugin search path."""
    check_name(name)
    if not definition or not source.strip() or not test_cases:
        raise ValueError("Supply the measurement definition, Python source, and at least one test case.")
    contents = _encode(dict(name=name, definition=definition, source=source, test_cases=test_cases))
    if len(contents) > 1024 * 1024:
        raise ValueError("A draft can contain up to 1 MiB.")
    revision = hashlib.sha256(contents).hexdigest()
    DRAFT_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    draft_id = uuid.uuid4().hex
    directory = DRAFT_DIR / draft_id
    directory.mkdir(mode=0o700)
    _atomic_write(directory / "draft.json", contents)
    return {"draft_id": draft_id, "revision": revision}


def _draft_path(draft_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", draft_id):
        raise ValueError("Invalid draft ID.")
    return DRAFT_DIR / draft_id / "draft.json"


def read_draft(draft_id: str, revision: str | None = None) -> dict:
    """Read the draft and verify the requested revision against the saved bytes."""
    contents = _draft_path(draft_id).read_bytes()
    actual_revision = hashlib.sha256(contents).hexdigest()
    if revision is not None and revision != actual_revision:
        raise ValueError("The saved contents do not match the requested revision.")
    return {**json.loads(contents), "draft_id": draft_id, "revision": actual_revision}


def validate_draft(draft_id: str, revision: str) -> dict:
    """Run the saved revision in the validator and persist the report."""
    from .sandbox import run_worker

    draft = read_draft(draft_id, revision)
    try:
        report = run_worker({"name": draft["name"], "source": draft["source"], "test_cases": draft["test_cases"]})
        if report["synaptipy_version"] != __version__:
            raise ValueError("Rebuild the validator for this Synaptipy version with synaptipy-mcp --prepare-validator.")
    except (OSError, ValueError, KeyError) as exc:
        report = {"passed": False, "failures": [str(exc)], "cases": [], "synaptipy_version": __version__}
    report = {**report, "draft_id": draft_id, "revision": revision}
    _atomic_write(_draft_path(draft_id).with_name("validation.json"), _encode(report))
    return report


def read_review(draft_id: str) -> dict:
    """Read the draft and its report when both refer to the current revision."""
    draft = read_draft(draft_id)
    try:
        report = json.loads(_draft_path(draft_id).with_name("validation.json").read_bytes())
    except FileNotFoundError:
        report = None
    if report and (
        report.get("draft_id") != draft_id
        or report.get("revision") != draft["revision"]
        or report.get("synaptipy_version") != __version__
    ):
        report = None
    return {**draft, "validation": report}


def list_reviews() -> list[dict]:
    """Return readable drafts and their current reports for the desktop."""
    reviews = []
    for path in DRAFT_DIR.glob("*/draft.json"):
        try:
            reviews.append(read_review(path.parent.name))
        except (ValueError, OSError):
            continue
    return reviews


def install_review(review: dict) -> Path:
    """Install exactly the snapshot displayed by the desktop review dialog."""
    from synaptipy.application.plugin_manager import PLUGIN_DIR, PluginManager
    from synaptipy.core.analysis.registry import AnalysisRegistry

    PluginManager._ensure_core_registry_snapshot()
    current = read_review(review["draft_id"])
    if current != review or not (current["validation"] or {}).get("passed"):
        raise ValueError("This revision needs a current passing validation report.")
    name = current["name"]
    check_name(name)
    destination = PLUGIN_DIR / f"{name}.py"
    source = current["source"].encode("utf-8")
    if destination.exists() and destination.read_bytes() == source:
        return destination
    if name in AnalysisRegistry.list_registered() or any(
        path.stem.casefold() == name for path in PluginManager.get_plugin_files()
    ):
        raise ValueError(f"An analysis or plugin named {name} already exists. Save a draft with a unique name.")
    PLUGIN_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write(destination, source, replace=False)
    return destination
