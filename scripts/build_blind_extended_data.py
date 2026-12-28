#!/usr/bin/env python3
"""Build an anonymized Extended Data 1 ZIP archive for double-blind review.

Exports the Synaptipy source tree without repository history, cached Allen NWB
datasets, compiled bytecode, or local graph/IDE directories, and scrubs author,
ORCID, institutional affiliation, and GitHub owner identifiers inside the
exported archive only (leaving the local working tree untouched).

Usage
-----
    python scripts/build_blind_extended_data.py
    python scripts/build_blind_extended_data.py --output dist/Extended_Data_1.zip --verify
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

EXCLUDED_DIRS = {
    ".git",
    ".github",
    ".agent",
    ".agents",
    ".claude",
    ".cursor",
    ".idea",
    ".vscode",
    ".pytest_cache",
    ".ruff_cache",
    ".verify_venv",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "graphify-out",
    "allen_cache",
    "raw_nwb_plots",
}

EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".pyd", ".so", ".dylib", ".dmg", ".exe", ".AppImage"}
EXCLUDED_FILENAMES = {".DS_Store", ".coverage", "coverage.xml", "build_blind_extended_data.py"}

TEXT_EXTENSIONS = {
    ".py",
    ".md",
    ".rst",
    ".txt",
    ".toml",
    ".yml",
    ".yaml",
    ".cff",
    ".json",
    ".iss",
    ".desktop",
    ".spec",
    ".bib",
    ".html",
    ".cfg",
    ".ini",
}

REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"Anzal\s+K\.?\s+Shahul", re.IGNORECASE), "Anonymous Author(s)"),
    (re.compile(r"Shahul,\s*Anzal\s+K\.?", re.IGNORECASE), "Anonymous Author(s)"),
    (re.compile(r"A\.?\s*K\.?\s+Shahul", re.IGNORECASE), "Anonymous Author(s)"),
    (re.compile(r"Shahul,\s*A\.?\s*K\.?", re.IGNORECASE), "Anonymous Author(s)"),
    (re.compile(r"Shahul\s+A\.?\s*K\.?", re.IGNORECASE), "Anonymous Author(s)"),
    (re.compile(r"shahul(\d{4})", re.IGNORECASE), r"anonymous\1"),
    (re.compile(r'family-names:\s*"Shahul"'), 'family-names: "Anonymous"'),
    (re.compile(r'given-names:\s*"Anzal[^"]*"'), 'given-names: "Author"'),
    (re.compile(r"\bShahul\b", re.IGNORECASE), "Anonymous"),
    (re.compile(r"anzal\.ks@gmail\.com", re.IGNORECASE), "anonymous@example.org"),
    (re.compile(r"0009-0006-9932-7944"), "0000-0000-0000-0000"),
    (
        re.compile(
            r"Institute(?:\s+of)?\s+(?:Neurosciences\s+Cellulaires\s+Et\s+Int[ée]gratives"
            r"|Cellular\s+and\s+Integrative\s+Neurosciences)[^\n\"]*",
            re.IGNORECASE,
        ),
        "[Affiliation redacted for double-blind review]",
    ),
    (re.compile(r"University of Strasbourg[^\n\"]*", re.IGNORECASE), "[Affiliation redacted for double-blind review]"),
    (
        re.compile(r"https?://github\.com/anzalks/synaptipy[^\s)\"'>]*", re.IGNORECASE),
        "[URL redacted for double-blind review]",
    ),
    (
        re.compile(r"https?://raw\.githubusercontent\.com/anzalks/synaptipy[^\s)\"'>]*", re.IGNORECASE),
        "[URL redacted for double-blind review]",
    ),
    (
        re.compile(r"https?://(?:app\.)?codecov\.io/gh/anzalks/synaptipy[^\s)\"'>]*", re.IGNORECASE),
        "[URL redacted for double-blind review]",
    ),
    (
        re.compile(r"https?://flat\.badgen\.net/github/[^\s)\"'>]*anzalks[^\s)\"'>]*", re.IGNORECASE),
        "[URL redacted for double-blind review]",
    ),
    (
        re.compile(r"https?://img\.shields\.io/github/[^\s)\"'>]*anzalks[^\s)\"'>]*", re.IGNORECASE),
        "[URL redacted for double-blind review]",
    ),
    (
        re.compile(r"https?://synaptipy\.readthedocs\.io[^\s)\"'>]*", re.IGNORECASE),
        "[URL redacted for double-blind review]",
    ),
    (re.compile(r"\banzalks\b", re.IGNORECASE), "anonymous-author"),
]

FORBIDDEN_TOKENS = ("shahul", "anzalks", "anzal.ks@gmail.com", "0009-0006-9932-7944")


def _should_include(path: Path) -> bool:
    rel = path.relative_to(ROOT)
    if any(part in EXCLUDED_DIRS or part.endswith(".egg-info") for part in rel.parts):
        return False
    if path.name in EXCLUDED_FILENAMES or path.suffix in EXCLUDED_SUFFIXES:
        return False
    return path.is_file()


def scrub_text(content: str) -> str:
    """Return *content* with author and repository identifiers anonymized."""
    out = content
    for pattern, replacement in REDACTION_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def build_archive(output_path: Path, archive_prefix: str = "SynaptiPy_Extended_Data_1") -> int:
    """Build the anonymized ZIP archive and return the number of packaged files."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(ROOT.rglob("*")):
            if file_path.resolve() == output_path.resolve():
                continue
            if not _should_include(file_path):
                continue
            rel_posix = file_path.relative_to(ROOT).as_posix()
            arcname = f"{archive_prefix}/{rel_posix}"
            if file_path.suffix.lower() in TEXT_EXTENSIONS:
                try:
                    raw_text = file_path.read_text(encoding="utf-8")
                    zf.writestr(arcname, scrub_text(raw_text).encode("utf-8"))
                    count += 1
                    continue
                except UnicodeDecodeError:
                    pass
            zf.write(file_path, arcname=arcname)
            count += 1
    return count


BINARY_HEADER_EXTENSIONS = {".abf", ".wcp"}
BINARY_FORBIDDEN_TOKENS = FORBIDDEN_TOKENS + ("anzal_upi", "anzal", "20230411")


def verify_archive(output_path: Path) -> list[str]:
    """Scan text entries and binary recording headers in *output_path* for residual identifying tokens."""
    leaks: list[str] = []
    with zipfile.ZipFile(output_path, "r") as zf:
        for info in zf.infolist():
            suffix = Path(info.filename).suffix.lower()
            if suffix in TEXT_EXTENSIONS:
                text = zf.read(info.filename).decode("utf-8", errors="ignore").lower()
                for token in FORBIDDEN_TOKENS:
                    if token in text:
                        leaks.append(f"{info.filename}: contains '{token}'")
            elif suffix in BINARY_HEADER_EXTENSIONS:
                hdr_text = zf.read(info.filename)[:16384].decode("latin1", errors="ignore").lower()
                for token in BINARY_FORBIDDEN_TOKENS:
                    if token in hdr_text:
                        leaks.append(f"{info.filename} (binary header): contains '{token}'")
    return leaks


def main() -> int:
    parser = argparse.ArgumentParser(description="Build anonymized Extended Data 1 ZIP for double-blind review.")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "dist" / "Extended_Data_1.zip",
        help="Destination ZIP path (default: dist/Extended_Data_1.zip).",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify that no author/handle/ORCID tokens remain in packaged text files.",
    )
    args = parser.parse_args()

    n_files = build_archive(args.output)
    print(f"Packaged {n_files} files into {args.output}")
    if args.verify:
        leaks = verify_archive(args.output)
        if leaks:
            print("ERROR: Residual identifying strings detected:", file=sys.stderr)
            for item in leaks[:20]:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print("Anonymity verification passed: 0 identifying tokens found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
