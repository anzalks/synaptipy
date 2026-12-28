#!/usr/bin/env python3
"""
Local CI Verification Script for synaptipy.
Runs the same checks as the GitHub Actions workflow to ensure cross-platform compatibility.
"""

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from typing import List, Mapping, Optional, Tuple


def run_command(
    command: List[str],
    description: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    timeout: Optional[int] = None,
) -> Tuple[bool, str]:
    """Run a shell command and return (success, output)."""
    print(f"Running: {description}...")
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,  # We want to handle the return code manually
            env=env,
            timeout=timeout,
        )
        if result.returncode == 0:
            print(f"[PASS] {description} Passed")
            return True, result.stdout
        else:
            print(f"[FAIL] {description} Failed")
            print(result.stdout)
            print(result.stderr)
            return False, result.stdout + result.stderr
    except FileNotFoundError:
        print(f"[FAIL] {description} Failed: Command not found")
        return False, "Command not found"


def check_dependencies() -> bool:
    """Require the developer environment to contain CI's local test tools.

    This verifier must never mutate the active interpreter by installing
    packages.  Dependency installation belongs to environment setup; silently
    adding packages makes a local pass non-reproducible.
    """
    tools = ["flake8", "black", "isort", "pytest", "pytest-qt", "pytest-mock", "pytest-cov"]
    missing = []
    for tool in tools:
        print(f"Checking for {tool}...")
        try:
            subprocess.run([sys.executable, "-m", "pip", "show", tool], capture_output=True, check=True)
        except subprocess.CalledProcessError:
            missing.append(tool)
    if missing:
        print("[FAIL] Missing CI tools: " + ", ".join(missing))
        print("Activate the synaptipy environment and install the development dependencies before retrying.")
        return False
    return True


def check_black() -> bool:
    """Run black formatting check (matches GitHub Actions)."""
    success, _ = run_command(
        [sys.executable, "-m", "black", "--check", "--diff", "src/", "tests/", "scripts/"],
        "Black Formatting Check",
    )
    return success


def check_isort() -> bool:
    """Run isort import ordering check (matches GitHub Actions)."""
    success, _ = run_command(
        [sys.executable, "-m", "isort", "--check", "--diff", "src/", "tests/", "scripts/"],
        "isort Import Order Check",
    )
    return success


def check_flake8() -> bool:
    """Run flake8 linting with strict settings."""
    success_critical, _ = run_command(
        [sys.executable, "-m", "flake8", ".", "--count", "--select=E9,F63,F7,F82", "--show-source", "--statistics"],
        "Critical Syntax Check",
    )

    success_style, _ = run_command(
        [
            sys.executable,
            "-m",
            "flake8",
            "src/",
            "tests/",
            "scripts/",
            "--count",
            "--statistics",
        ],
        "Style & Complexity Check",
    )

    return success_critical and success_style


def check_bandit() -> bool:
    """Run Bandit static security scanner matching GitHub Actions."""
    if shutil.which("bandit") is None:
        try:
            subprocess.run([sys.executable, "-m", "bandit", "--version"], capture_output=True, check=True)
        except subprocess.CalledProcessError:
            print("[WARN] bandit is not installed in the active environment; skipping security scan.")
            return True
    success, _ = run_command(
        [sys.executable, "-m", "bandit", "-r", "src/synaptipy/", "-c", "bandit.yaml", "-ll", "-q"],
        "Bandit Security Check",
    )
    return success


def check_published_docs() -> bool:
    """Run published documentation boundary and brand-hygiene check."""
    success, _ = run_command(
        [sys.executable, "scripts/check_published_docs.py"],
        "Published Documentation Check",
    )
    return success


def check_algorithm_validation() -> bool:
    """Run ground-truth analytical validation suite."""
    success, _ = run_command(
        [sys.executable, "validation/validate_algorithms.py"],
        "Algorithm Ground-Truth Validation",
    )
    return success


def check_hidpi_tests() -> bool:
    """Run HiDPI GUI verification tests matching GitHub CI."""
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    cmd = [sys.executable, "-m", "pytest", "-m", "hidpi", "-q", "--no-cov"]
    if platform.system() == "Linux":
        if shutil.which("xvfb-run"):
            cmd.insert(0, "xvfb-run")
    success, _ = run_command(cmd, "HiDPI GUI Verification", env=env, timeout=300)
    return success


def check_notebooks() -> bool:
    """Validate Jupyter notebooks under examples/ with nbval-lax."""
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    success, _ = run_command(
        [sys.executable, "-m", "pytest", "--nbval-lax", "examples/", "-q", "--no-cov"],
        "Example Notebook Validation",
        env=env,
        timeout=600,
    )
    return success


def check_tests() -> bool:
    """Run the same primary coverage gate as GitHub's main CI job."""

    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"

    command = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "faulthandler",
        "--cov=src/synaptipy",
        "--cov-report=term-missing",
        "--cov-report=xml",
        "--cov-fail-under=90",
    ]
    if platform.system() == "Linux":
        if not shutil.which("xvfb-run"):
            print("[FAIL] xvfb-run is required on Linux to mirror GitHub CI.")
            return False
        command.insert(0, "xvfb-run")

    print("Running: Pytest with CI coverage gate...")
    try:
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=45 * 60)
        if result.returncode == 0:
            print("[PASS] Pytest Passed")
            return True
        else:
            print("[FAIL] Pytest Failed")
            # print(result.stdout)  # Can be too long, maybe summarize?
            # For now print last 20 lines
            lines = (result.stdout + result.stderr).splitlines()
            print("\n".join(lines[-30:]))
            return False
    except subprocess.TimeoutExpired:
        print("[FAIL] Pytest timed out after 45 minutes, matching GitHub CI's job limit.")
        return False
    except Exception as e:
        print(f"[FAIL] Pytest Execution Failed: {e}")
        return False


def _emoji_scan_path_is_excluded(path: str) -> bool:
    """Return whether a path is excluded, independent of OS separators."""
    normalized = path.replace("\\", "/")
    if normalized.endswith("scripts/verify_ci.py") or normalized.endswith(".agent/rules.md"):
        return True
    return any(
        part in normalized
        for part in [
            "site-packages",
            "dist-packages",
            "venv",
            ".env",
            ".verify_venv_temp",
            "lib/python",
            "docs/",
            "paper/",
            "graphify-out/",
        ]
    )


def check_no_emojis() -> bool:  # noqa: C901
    """Scan codebase for emojis.

    Covers both supplementary-plane emoji (U+10000-U+10FFFF) and the common
    BMP blocks that host decorative emoji used in markdown files:
    - U+2600-U+26FF: Miscellaneous Symbols (e.g. warning sign U+26A0, checkmark
      U+2705 falls nearby)
    - U+2700-U+27BF: Dingbats (e.g. heavy check mark U+2714, cross mark U+274C,
      sparkles U+2728)
    - U+2B50, U+2B55: star and circle symbols used as emoji
    - U+FE00-U+FE0F: Unicode variation selectors (e.g. U+FE0F appended to
      U+26A0 to produce the full-colour warning emoji)

    Excluded intentionally to avoid false positives:
    - U+2300-U+25FF: Misc Technical, Box Drawing, Block Elements, Geometric
      Shapes -- all legitimately used in code comments and YAML as structural
      visual separators (e.g. the section-divider pattern # -- Name --).
    """
    print("Running: Emoji Scanner...")
    # Combined pattern: supplementary-plane emoji AND true BMP emoji blocks.
    # Range U+2600-U+27BF covers Miscellaneous Symbols and Dingbats.
    # Range U+2B50-U+2B55 covers star/circle emoji.
    # Range U+FE00-U+FE0F covers variation selectors (tone/colour modifiers).
    emoji_pattern = re.compile(
        r"[\u2600-\u27BF"  # Misc Symbols (warning ⚠, checkmark ✅) + Dingbats (❌ ✨)
        r"\u2B50\u2B55"  # star and circle emoji
        r"\uFE00-\uFE0F"  # variation selectors (e.g. \uFE0F after ⚠)
        r"\U00010000-\U0010ffff]",  # supplementary plane (😀 🎉 etc.)
        flags=re.UNICODE,
    )

    found_emojis = False
    affected_files = []

    for root, dirs, files in os.walk("."):
        if ".git" in dirs:
            dirs.remove(".git")
        if "__pycache__" in dirs:
            dirs.remove("__pycache__")
        if ".idea" in dirs:
            dirs.remove(".idea")

        for file in files:
            if file.endswith((".py", ".md", ".txt", ".yml", ".yaml")):
                path = os.path.join(root, file)
                if _emoji_scan_path_is_excluded(path):
                    continue

                try:
                    with open(path, "r", encoding="utf-8") as f:
                        content = f.read()
                        if emoji_pattern.search(content):
                            found_emojis = True
                            affected_files.append(path)
                except UnicodeDecodeError:
                    pass  # Skip binary files

    if found_emojis:
        print("[FAIL] Emoji Check Failed: Emojis found in the following files:")
        for f in affected_files:
            print(f"  - {f}")
        return False
    else:
        print("[PASS] Emoji Check Passed")
        return True


def check_screenshots() -> bool:
    """Regenerate documentation screenshots headlessly and verify exit code."""
    script = os.path.join(os.path.dirname(__file__), "capture_screenshots.py")
    if not os.path.exists(script):
        print("[FAIL] capture_screenshots.py not found")
        return False

    print("Running: Screenshot Capture (headless)...")
    env = os.environ.copy()
    env.setdefault("QT_QPA_PLATFORM", "offscreen")

    try:
        result = subprocess.run(
            [sys.executable, script],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.returncode == 0:
            print("[PASS] Screenshot Capture Passed")
            return True
        else:
            print("[FAIL] Screenshot Capture Failed")
            print(result.stdout[-2000:] if len(result.stdout) > 2000 else result.stdout)
            print(result.stderr[-1000:] if len(result.stderr) > 1000 else result.stderr)
            return False
    except subprocess.TimeoutExpired:
        print("[FAIL] Screenshot Capture timed out after 180 seconds")
        return False
    except Exception as exc:
        print(f"[FAIL] Screenshot Capture raised: {exc}")
        return False


def main():
    parser = argparse.ArgumentParser(description="Local CI verification for synaptipy.")
    parser.add_argument(
        "--with-screenshots",
        action="store_true",
        help="Also regenerate docs screenshots (headless; adds ~20 s).",
    )
    parser.add_argument(
        "--with-notebooks",
        action="store_true",
        help="Also validate Jupyter notebooks under examples/ with --nbval-lax.",
    )
    args, _ = parser.parse_known_args()

    print(f"[INFO] Starting Local CI Verification on {platform.system()}...")

    if not check_dependencies():
        sys.exit(1)

    checks = [
        check_black(),
        check_isort(),
        check_flake8(),
        check_bandit(),
        check_published_docs(),
        check_algorithm_validation(),
        check_hidpi_tests(),
        check_tests(),
        check_no_emojis(),
    ]

    if args.with_notebooks:
        checks.append(check_notebooks())

    if args.with_screenshots:
        checks.append(check_screenshots())

    if all(checks):
        print("\n[SUCCESS] All CI Checks Passed! You are ready to push.")
        sys.exit(0)
    else:
        print("\n[FAIL] Some checks failed. Please fix them before pushing.")
        sys.exit(1)


if __name__ == "__main__":
    main()
