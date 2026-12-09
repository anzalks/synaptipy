#!/usr/bin/env bash
# Reproducible sandbox environment provisioning for the Comment #3 alternative options workflow audit.
# Creates isolated virtual environments under /tmp/alternative_options_audit following each tool's
# documented upstream Python and dependency specifications, without modifying global packages.

set -euo pipefail

AUDIT_ROOT="/tmp/alternative_options_audit"
mkdir -p "${AUDIT_ROOT}"

echo "=== 1. SynaptiPy (Python 3.13, pyproject.toml / conda-forge synaptipy_py313) ==="
echo "Uses existing isolated conda environment: /Users/anzalks/miniconda3/envs/synaptipy_py313"

echo "=== 2. SanPy (sanpy-ephys 0.2.3.post13 [gui]) ==="
# Note: SanPy's README suggests Python 3.9 (`pip install "sanpy-ephys[gui]"`), while PyPI
# metadata specifies `Requires-Python: >=3.8` and GitHub HEAD specifies `>=3.13,<3.14`.
# On macOS arm64 (MacOSX26.sdk / Clang 21), Python 3.9 fails compiling sdist `tables-3.9.2`
# (zlib fdopen macro clash), whereas Python 3.11 installs prebuilt arm64 wheels for all
# `sanpy-ephys[gui]` dependencies cleanly.
if [ ! -d "${AUDIT_ROOT}/sanpy_py313_env" ]; then
  /Users/anzalks/miniconda3/envs/synaptipy/bin/python -m venv "${AUDIT_ROOT}/sanpy_py313_env"
  "${AUDIT_ROOT}/sanpy_py313_env/bin/pip" install --upgrade pip
  "${AUDIT_ROOT}/sanpy_py313_env/bin/pip" install "sanpy-ephys[gui]==0.2.3.post13" openpyxl
fi

echo "=== 3. PatchView (patchview 0.3.7, official Python 3.10 specification) ==="
# Follows patchview.readthedocs.io (Python 3.10 + ZeitgeberH GitHub forks) and exact version
# bounds in patchview-0.3.7 METADATA (`numpy<1.24,>=1.22`, `scipy<1.13`, `pyqtgraph==0.13.1`,
# `pylru==1.2.1`, `pycairo`, `PyQt5`), plus `hdmf==3.14.6` & `pynwb==2.8.2` because unpinned
# `hdmf>=4.0` removed `hdmf.utils.call_docval_func` imported by PatchView at startup.
if [ ! -d "${AUDIT_ROOT}/patchview_037_env" ]; then
  /opt/homebrew/opt/python@3.10/bin/python3.10 -m venv "${AUDIT_ROOT}/patchview_037_env"
  "${AUDIT_ROOT}/patchview_037_env/bin/pip" install --upgrade pip
  "${AUDIT_ROOT}/patchview_037_env/bin/pip" install --no-deps patchview==0.3.7
  "${AUDIT_ROOT}/patchview_037_env/bin/pip" install \
    "git+https://github.com/ZeitgeberH/NeuroM@patchview#egg=NeuroM" \
    "git+https://github.com/jeremysanders/pyemf3#egg=pyemf3" \
    "numpy>=1.22,<1.24" "scipy<1.13" "pyqtgraph==0.13.1" "pylru==1.2.1" \
    "hdmf==3.14.6" "pynwb==2.8.2" \
    PyQt5 PyOpenGL pycairo pyabf neo h5py pandas matplotlib seaborn \
    scikit-image scikit-learn morphio morphopy colorcet appdirs Pillow \
    tqdm joblib "future>=0.18.3" pyYAML python-dateutil pytz dictdiffer openpyxl
fi

echo "=== 4. Regenerate all audit JSON logs and screenshots ==="
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
/Users/anzalks/miniconda3/envs/synaptipy_py313/bin/python "${SCRIPT_DIR}/run_synaptipy_audit.py"
"${AUDIT_ROOT}/sanpy_py313_env/bin/python" "${SCRIPT_DIR}/run_sanpy_audit.py"
"${AUDIT_ROOT}/patchview_037_env/bin/python" "${SCRIPT_DIR}/run_patchview_audit.py"
echo "Done. All logs and screenshots written to $(dirname "${SCRIPT_DIR}")."
