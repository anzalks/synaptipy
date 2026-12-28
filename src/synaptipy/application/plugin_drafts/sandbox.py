"""Prepare and invoke the local, network-isolated validation worker."""

import hashlib
import json
import os
import shutil
import subprocess  # nosec B404 - invokes verified local Docker CLI without shell=True
import sys
import tempfile
import threading
import uuid
from importlib.metadata import PackageNotFoundError, requires
from pathlib import Path

from packaging.requirements import Requirement

import synaptipy


def _resolve_package_root() -> Path:
    """Locate Synaptipy source and MCP Dockerfile across source, wheel, and frozen bundles."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        bundled = Path(sys._MEIPASS) / "synaptipy"
        if (bundled / "templates" / "mcp" / "Dockerfile").is_file():
            return bundled
    return Path(synaptipy.__file__).parent


PACKAGE = _resolve_package_root()
DOCKERFILE = PACKAGE / "templates" / "mcp" / "Dockerfile"


def _build_sources() -> list[Path]:
    excluded = {"resources", "examples"}
    return sorted(path for path in PACKAGE.rglob("*.py") if not (excluded & set(path.relative_to(PACKAGE).parts)))


def _image_tag() -> str:
    digest = hashlib.sha256()
    for path in [DOCKERFILE, *_build_sources()]:
        digest.update(path.relative_to(PACKAGE).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return f"synaptipy-validator:{synaptipy.__version__}-{digest.hexdigest()[:16]}"


def _docker_executable() -> str:
    location = shutil.which("docker")
    if location:
        return location
    # Desktop assistants launched from Finder or Start Menu may have a shorter PATH than the shell.
    win_docker = (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Docker"
        / "Docker"
        / "resources"
        / "bin"
        / "docker.exe"
    )
    for path in (
        Path.home() / ".docker/bin/docker",
        Path("/usr/local/bin/docker"),
        Path("/opt/homebrew/bin/docker"),
        win_docker,
    ):
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise FileNotFoundError("docker")


def _check_local_docker(docker: str) -> None:
    host = os.environ.get("DOCKER_HOST")
    if os.environ.get("DOCKER_CONTEXT") or not host:
        host = subprocess.check_output(  # nosec B603 - fixed argument list to resolved docker binary
            [docker, "context", "inspect", "--format", '{{ (index .Endpoints "docker").Host }}'],
            text=True,
            timeout=10,
        ).strip()
    if not host.startswith(("unix://", "npipe://")):
        raise ValueError("Select a local Docker context for draft validation.")


_FALLBACK_VALIDATOR_REQUIREMENTS = (
    "numpy>=2.0.0,<2.5",
    "scipy>=1.14.0,<1.18",
    "pandas>=2.2.2,<3.1",
    "neo>=0.14.0,<0.15",
    "quantities>=0.16.1,<0.17",
    "dask[array]>=2024.5.0",
    "packaging>=24.0",
    "platformdirs>=4.2.0",
    "ruamel.yaml>=0.18.6",
    "tzlocal>=5.2",
)


def _resolve_runtime_requirements() -> list[str]:
    """Return runtime requirement strings from package metadata, falling back for frozen/uninstalled trees."""
    try:
        raw_reqs = requires("synaptipy")
    except PackageNotFoundError:
        raw_reqs = None
    if not raw_reqs:
        return list(_FALLBACK_VALIDATOR_REQUIREMENTS)
    deps = [Requirement(item) for item in raw_reqs]
    return [str(dep) for dep in deps if not dep.marker or "extra" not in str(dep.marker)]


def prepare_validator() -> None:
    """Build from the installed Synaptipy code, including editable installations."""
    docker = _docker_executable()
    _check_local_docker(docker)
    with tempfile.TemporaryDirectory() as tmp:
        context = Path(tmp)
        shutil.copyfile(DOCKERFILE, context / "Dockerfile")
        runtime = _resolve_runtime_requirements()
        (context / "requirements.txt").write_text("\n".join(runtime), encoding="utf-8")
        for path in _build_sources():
            target = context / "synaptipy" / path.relative_to(PACKAGE)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        subprocess.run(  # nosec B603 - fixed argument list to resolved docker binary
            [docker, "build", "-t", _image_tag(), "."], cwd=context, check=True
        )


def _run_bounded(command: list[str], name: str, payload: dict) -> tuple[bytes, bytes]:
    # Bound stdin/stdout/stderr and execution time independently of the plugin process.
    timed_out = threading.Event()
    force_cleanup = False
    with subprocess.Popen(  # nosec B603 - network-isolated local docker run with fixed argument vector
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as proc:

        def _kill_on_timeout() -> None:
            timed_out.set()
            proc.kill()

        stderr_chunks: list[bytes] = []

        def _drain_stderr() -> None:
            if proc.stderr is not None:
                stderr_chunks.append(proc.stderr.read(256 * 1024))

        err_thread = threading.Thread(target=_drain_stderr, daemon=True)
        err_thread.start()
        timer = threading.Timer(45, _kill_on_timeout)
        timer.start()
        try:
            proc.stdin.write(json.dumps(payload, allow_nan=False).encode())
            proc.stdin.close()
            output = proc.stdout.read(1024 * 1024 + 1)
            if len(output) > 1024 * 1024:
                force_cleanup = True
                proc.kill()
                raise ValueError("Validator output exceeded 1 MiB.")
            code = proc.wait()
            err_thread.join(timeout=2.0)
            stderr_bytes = b"".join(stderr_chunks)
            if timed_out.is_set() or code < 0:
                force_cleanup = True
                raise ValueError("Validator exceeded its time limit.")
            if code:
                force_cleanup = True
                tail = (output + b"\n" + stderr_bytes)[-2000:].decode(errors="replace")
                raise ValueError(
                    f"Validator failed. {tail} "
                    "Start Docker and run synaptipy-mcp --prepare-validator if the image is missing."
                )
            return output, stderr_bytes
        finally:
            timer.cancel()
            if proc.poll() is None:
                force_cleanup = True
                proc.kill()
            wait_rc = proc.wait()
            err_thread.join(timeout=1.0)
            # Killing the docker CLI client on Windows/macOS/Linux can leave the daemon container running.
            if force_cleanup or timed_out.is_set() or wait_rc != 0:
                subprocess.run(  # nosec B603 - fixed container cleanup argument vector
                    [command[0], "rm", "-f", name], capture_output=True, timeout=10, check=False
                )


def _extract_framed_report(stdout_bytes: bytes, sentinel: str) -> dict:
    """Parse sentinel-framed JSON report (or fallback to clean stdout JSON line for older images)."""
    text = stdout_bytes.decode("utf-8", errors="replace")
    if sentinel:
        start_pos = text.rfind(sentinel)
        if start_pos > 0:
            first_pos = text.rfind(sentinel, 0, start_pos)
            if first_pos >= 0:
                framed = text[first_pos + len(sentinel) : start_pos].strip()
                report = json.loads(framed)
                if isinstance(report, dict) and type(report.get("passed")) is bool:
                    return report
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("Validator returned no report.")
    report = json.loads(lines[-1])
    if not isinstance(report, dict) or type(report.get("passed")) is not bool:
        raise ValueError("Validator returned an invalid report.")
    return report


def run_worker(payload: dict) -> dict:
    """Execute one draft without network access or workstation mounts."""
    name = f"synaptipy-test-{uuid.uuid4().hex}"
    sentinel = f"__SYNAPTIPY_VALIDATOR_REPORT_{uuid.uuid4().hex}__"
    framed_payload = {**payload, "_report_sentinel": sentinel}
    command = [
        "docker",
        "run",
        "--pull=never",
        "--rm",
        "-i",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=1g",
        "--memory-swap=1g",
        "--cpus=1",
        "--pids-limit=64",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=32m,mode=1777",
        "--log-driver=none",
        _image_tag(),
    ]
    try:
        command[0] = _docker_executable()
        _check_local_docker(command[0])
        output, _stderr = _run_bounded(command, name, framed_payload)
    except FileNotFoundError as exc:
        raise ValueError("Install and start Docker, then run synaptipy-mcp --prepare-validator.") from exc
    except (subprocess.SubprocessError, BrokenPipeError) as exc:
        raise ValueError("Could not run the validator. Check that the local Docker engine is running.") from exc
    return _extract_framed_report(output, sentinel)
