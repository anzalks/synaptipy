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
from importlib.metadata import requires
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


def prepare_validator() -> None:
    """Build from the installed Synaptipy code, including editable installations."""
    docker = _docker_executable()
    _check_local_docker(docker)
    with tempfile.TemporaryDirectory() as tmp:
        context = Path(tmp)
        shutil.copyfile(DOCKERFILE, context / "Dockerfile")
        deps = [Requirement(item) for item in requires("synaptipy")]
        # Docker resolves platform markers for Linux. Only runtime dependencies are needed.
        runtime = [str(dep) for dep in deps if not dep.marker or "extra" not in str(dep.marker)]
        (context / "requirements.txt").write_text("\n".join(runtime), encoding="utf-8")
        for path in _build_sources():
            target = context / "synaptipy" / path.relative_to(PACKAGE)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        subprocess.run(  # nosec B603 - fixed argument list to resolved docker binary
            [docker, "build", "-t", _image_tag(), "."], cwd=context, check=True
        )


def _run_bounded(command: list[str], name: str, payload: dict) -> bytes:
    # Bound stdin/stdout and execution time independently of the plugin process.
    with subprocess.Popen(  # nosec B603 - network-isolated local docker run with fixed argument vector
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    ) as proc:
        timer = threading.Timer(45, proc.kill)
        timer.start()
        try:
            proc.stdin.write(json.dumps(payload, allow_nan=False).encode())
            proc.stdin.close()
            output = proc.stdout.read(1024 * 1024 + 1)
            if len(output) > 1024 * 1024:
                raise ValueError("Validator output exceeded 1 MiB.")
            code = proc.wait()
            if code < 0:
                raise ValueError("Validator exceeded its time limit.")
            if code:
                raise ValueError(
                    f"Validator failed. {output[-2000:].decode(errors='replace')} "
                    "Start Docker and run synaptipy-mcp --prepare-validator if the image is missing."
                )
            return output
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
            # Killing the client alone can leave a running container behind.
            if proc.wait() < 0:
                subprocess.run(  # nosec B603 - fixed container cleanup argument vector
                    [command[0], "rm", "-f", name], capture_output=True, timeout=10, check=False
                )


def run_worker(payload: dict) -> dict:
    """Execute one draft without network access or workstation mounts."""
    name = f"synaptipy-test-{uuid.uuid4().hex}"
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
        output = _run_bounded(command, name, payload)
    except FileNotFoundError as exc:
        raise ValueError("Install and start Docker, then run synaptipy-mcp --prepare-validator.") from exc
    except (subprocess.SubprocessError, BrokenPipeError) as exc:
        raise ValueError("Could not run the validator. Check that the local Docker engine is running.") from exc
    if not output.strip():
        raise ValueError("Validator returned no report.")
    report = json.loads(output.splitlines()[-1])
    if not isinstance(report, dict) or type(report.get("passed")) is not bool:
        raise ValueError("Validator returned an invalid report.")
    return report
