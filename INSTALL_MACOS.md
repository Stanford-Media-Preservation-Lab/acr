# Installation — macOS (Apple Silicon)

## 1. Install Homebrew

If not already installed:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

---

## 2. Install FFmpeg, MediaInfo, MediaConch, and ExifTool

```bash
brew install ffmpeg mediainfo mediaconch exiftool
```

Also install the lab's **checksum-tools** (acr uses it to verify each file against its checksum
sidecar, and stops with a clear message if it is missing). Follow its
[INSTALL_MACOS.md](https://github.com/Stanford-Media-Preservation-Lab/checksum-tools), then
check with `checksum-tools --version` and `acr check-tools`.

MediaTrace has no standalone binary — it's provided by `mediaconch --Mediatrace`,
so no separate install is needed for it.

Verify:

```bash
ffmpeg -version
ffprobe -version
mediainfo --version
mediaconch --version
exiftool -ver
```

---

## 3. Install Python 3.11+

```bash
brew install python@3.12
```

`acr` needs Python 3.11+ for stdlib `tomllib` (used to read policy profiles —
no third-party TOML dependency).

---

## 4. Install pipx (if not already present)

```bash
brew install pipx
pipx ensurepath
```

Open a new shell afterward so pipx's bin directory is on `PATH`.

---

## 5. Install acr

```bash
pipx install git+https://github.com/Stanford-Media-Preservation-Lab/acr.git
```

pipx installs the console script into an isolated environment, matching this
lab's other tools (`cta`, `srw`, `vdg`). Pushing a commit to the repo does
**not** automatically update an already-installed copy — after any update:

```bash
pipx reinstall acr
```

### Development install (contributing to acr itself)

```bash
git clone https://github.com/Stanford-Media-Preservation-Lab/acr.git
cd acr
pip3 install -e .
```

---

## 6. Verify installation

```bash
acr --help
acr --version
```

---

## Running tests

```bash
pip3 install pytest
pytest
```

Tests mock all external tool subprocess calls — no real `ffmpeg`/`mediainfo`/
`mediaconch`/`exiftool` invocation happens in the test suite. Validate actual
tool integration by running `acr` against a real or synthetic file.
