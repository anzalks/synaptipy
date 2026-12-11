FROM python:3.13-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libegl1 libxkbcommon0 libdbus-1-3 libfontconfig1 libglib2.0-0t64 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /build/requirements.txt
RUN pip install --no-cache-dir -r /build/requirements.txt
COPY synaptipy /opt/validator/synaptipy
ENV PYTHONPATH=/opt/validator QT_QPA_PLATFORM=offscreen OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 HOME=/tmp
WORKDIR /tmp
USER 65534:65534
ENTRYPOINT ["python", "-B", "-m", "synaptipy.application.plugin_drafts.worker"]
