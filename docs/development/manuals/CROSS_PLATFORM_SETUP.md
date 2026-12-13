# Cross-Platform Installation and Development Setup

Synaptipy supports Windows, macOS, and Linux with Python 3.13 recommended (`>=3.11,<3.14` supported for `pip` installs). The
published package is the normal Python installation path; Conda is recommended for
development and for the repository's reproducible validation environment.

## Install the application with pip

```bash
python -m pip install --upgrade pip
python -m pip install synaptipy
synaptipy
```

This installs the application and its required runtime dependencies, including
the project-pinned `PySide6==6.11.3`. Do not substitute an untested PySide6 release:
the pin protects against known Qt/PyQtGraph crashes and is part of the tested
application configuration.

## Use a standalone application bundle

Windows installers (`.exe`), macOS disk images (`.dmg` for both `arm64` Apple
Silicon and `x86_64` Intel architectures), and Linux AppImages (`.AppImage`)
are published at the
[Latest Stable Release on GitHub](https://github.com/anzalks/synaptipy/releases/latest)
(older versions are archived under
[all GitHub Releases](https://github.com/anzalks/synaptipy/releases)).
Select the asset matching your operating system and processor architecture;
release filenames include the release version and architecture suffix. Standalone
bundles include the desktop GUI (`synaptipy`), the headless batch CLI
(`synaptipy-batch`), the local MCP plugin server (`synaptipy-mcp`), all core and
`[formats]` file readers (`pyabf`), the four example plugins, and the compiled
offline manual.

| Capability | Standalone Installer (`.exe` / `.dmg` / `.AppImage`) | Python Package (`pip` / Conda) |
|---|---|---|
| Python installation required | None (frozen Python 3.13 runtime included) | Python 3.11-3.13 (`3.13` recommended) |
| Desktop GUI, 6 core modules, 8 preprocessors | Included | Included |
| `[formats]` readers (`pyabf` rescue) | Pre-bundled | Install `"synaptipy[formats]"` |
| Headless batch CLI (`synaptipy-batch`) | Pre-bundled (`synaptipy-batch.exe`, `Synaptipy.app/Contents/MacOS/synaptipy-batch`, or `.AppImage --batch` / `synaptipy-batch` symlink) | Installed on `PATH` |
| Local MCP server (`synaptipy-mcp`) | Pre-bundled (`synaptipy-mcp.exe`, `Synaptipy.app/Contents/MacOS/synaptipy-mcp`, or `.AppImage --mcp` / `synaptipy-mcp` symlink) | Install `"synaptipy[mcp]"` |
| Offline documentation (`Help > Offline Documentation`) | Pre-built and bundled | Pre-built and bundled in published PyPI wheels (`pip install synaptipy`); editable source checkouts run `python scripts/build_offline_help.py` |
| Example plugins vs. demo recordings offline | Example plugins pre-bundled for offline copy; **Help > Download Demo Data...** fetches `examples/data/` from GitHub when online | Both download from GitHub when online (or open from `examples/` in a repo checkout) |
| Custom NumPy/SciPy & MCP-drafted plugins | Supported (`~/.synaptipy/plugins/`) | Supported (`~/.synaptipy/plugins/`) |
| External framework plugins (`spikeinterface`, `tensorflow` + `miniML`) | Requires a `pip` / Conda install (cannot `pip install` into a frozen bundle) | Supported via `pip install` in the environment |
| Python / Jupyter scripting (`from synaptipy...`) | Not applicable | Full Python API |
| Applying updates | Download new installer from the [Latest Stable Release](https://github.com/anzalks/synaptipy/releases/latest) (`~/.synaptipy/` preserved) | `python -m pip install --upgrade synaptipy` |

- **Windows:** run the downloaded `Synaptipy_Setup_*.exe` installer and follow
  the setup wizard (optional tasks allow adding `synaptipy`, `synaptipy-batch`,
  and `synaptipy-mcp` to `PATH` and registering electrophysiology file
  associations).
- **macOS:** download `Synaptipy_*_macOS_arm64.dmg` on Apple Silicon Macs (M1
  and newer) or `Synaptipy_*_macOS_x86_64.dmg` on Intel Macs, open the disk
  image, and drag `Synaptipy.app` to `Applications` (optionally add
  `/Applications/Synaptipy.app/Contents/MacOS` to `PATH` for terminal access to
  `synaptipy-batch` and `synaptipy-mcp`). Because releases use
  ad-hoc signatures without Apple Developer ID notarization, approve the first
  launch in **System Settings -> Privacy & Security -> Open Anyway** or clear
  the download quarantine attribute in Terminal:

  ```bash
  xattr -dr com.apple.quarantine /Applications/Synaptipy.app
  ```

- **Linux:** make the AppImage executable, then run it (or symlink
  `~/.local/bin/synaptipy`, `~/.local/bin/synaptipy-batch`, and
  `~/.local/bin/synaptipy-mcp` to the `.AppImage` so all three CLI entry points
  resolve directly on `PATH`):

  ```bash
  chmod +x Synaptipy-*.AppImage
  ./Synaptipy-*.AppImage
  ```

  Some distributions require `libfuse2` to launch AppImages.

## Development environment

The repository provides the `synaptipy` Conda environment. Recreate it only
when required; otherwise use the existing environment:

```bash
conda env create -f environment.yml   # first-time setup only
conda activate synaptipy
python -m pip install -e ".[dev]"
```

Run development checks from that environment:

```bash
conda run -n synaptipy python scripts/verify_ci.py
```

The GitHub Actions matrix is the authority for platform compatibility. It
tests Ubuntu, Windows, and macOS on Python 3.13, while the
release workflow also validates the package built for publication.

## Common issues

- **The app does not start after changing dependencies:** reinstall the
  supported package configuration rather than changing the PySide6 pin.
- **macOS blocks an unnotarized `.dmg` bundle after dragging to Applications:**
  verify that the downloaded `.dmg` matches your Mac architecture (`arm64` vs
  `x86_64`) and run `xattr -dr com.apple.quarantine /Applications/Synaptipy.app`
  if Gatekeeper retains quarantine flags on nested frameworks. Startup logs are
  written to `~/.synaptipy/logs/boot.log` and `~/.synaptipy/logs/app.log`.
- **A plugin does not appear:** open Preferences and toggle **Enable Custom
  Plugins** off and on. A broken plugin is reported without preventing other
  plugins or the app from loading.
- **An offline manual is required:** installed application bundles include the
  packaged manual; open it through **Help > Offline Documentation**.
- **Reporting bugs or inspecting startup failures:** use **Help > Open Log
  Folder** (which opens `~/.synaptipy/logs/` containing `boot.log`, `app.log`,
  and `batch_errors.log`) and **Help > Report a Bug...** to open a pre-filled
  GitHub Issue report. Unhandled exceptions also open the built-in Crash Report
  dialog automatically.
