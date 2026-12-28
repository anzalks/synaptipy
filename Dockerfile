FROM python:3.13-slim-trixie

LABEL maintainer="Anzal K Shahul <anzal.ks@gmail.com>"
LABEL description="Synaptipy: Reproducible electrophysiology analysis environment"

# System dependencies for Qt6 offscreen/Xvfb rendering and git-backed release tests
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    xvfb \
    libgl1 \
    libegl1 \
    libxkbcommon0 \
    libxkbcommon-x11-0 \
    libxcb-cursor0 \
    libxcb-icccm4 \
    libxcb-image0 \
    libxcb-keysyms1 \
    libxcb-randr0 \
    libxcb-render-util0 \
    libxcb-shape0 \
    libxcb-xfixes0 \
    libxcb-xinerama0 \
    libxcb-xkb1 \
    libdbus-1-3 \
    libfontconfig1 \
    libglib2.0-0t64 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy repository manifests, workflows, installer configs, scripts, source, and tests
COPY pyproject.toml README.md LICENSE CHANGELOG.md CITATION.cff MANIFEST.in requirements.txt environment.yml synaptipy.spec bandit.yaml .flake8 .readthedocs.yaml ./
COPY .github/ .github/
COPY installer/ installer/
COPY scripts/ scripts/
COPY src/ src/
COPY tests/ tests/
COPY validation/ validation/
COPY examples/ examples/
RUN pip install --no-cache-dir ".[dev]"

# Default to offscreen rendering for headless environments
ENV QT_QPA_PLATFORM=offscreen

# Test and validation entry point
ENTRYPOINT ["python", "-m", "pytest"]
CMD ["tests/", "-v"]
