FROM python:3.13-slim-trixie

LABEL maintainer="Anzal K Shahul <anzal.ks@gmail.com>"
LABEL description="Synaptipy: Reproducible electrophysiology analysis environment"

# System dependencies for Qt6 offscreen rendering
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libegl1 \
    libxkbcommon0 \
    libdbus-1-3 \
    libfontconfig1 \
    libglib2.0-0t64 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY pyproject.toml README.md requirements.txt ./
COPY src/ src/
COPY tests/ tests/
COPY validation/ validation/
COPY examples/ examples/
COPY paper/ paper/
RUN pip install --no-cache-dir ".[dev]"

# Default to offscreen rendering for headless environments
ENV QT_QPA_PLATFORM=offscreen

# Test and validation entry point
ENTRYPOINT ["python", "-m", "pytest"]
CMD ["tests/", "-v"]
