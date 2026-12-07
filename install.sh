#!/bin/bash
#
# Set up Podcast Editor on a Mac, from nothing to an icon you can double-click.
#
#   ./install.sh                 the whole thing
#   ./install.sh --skip-model    don't pre-download the models
#   ./install.sh --fast-model    also get whisper.cpp's weights (1.5 GB more)
#   ./install.sh --name "Editor" call the app something else
#   ./install.sh --projects DIR  keep episodes somewhere other than ~/<name>
#
# Safe to run again: it skips whatever is already done.

set -euo pipefail

cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

#: Where the app ends up living. Everything -- the code, its private Python,
#: its packages -- goes here, so the folder this was run from is disposable
#: afterwards. That removes the trap of installing from Downloads and then
#: tidying Downloads, which leaves an app that bounces once and quits.
HOME_DIR="$HOME/Library/Application Support/Podcast Editor"

APP_NAME="Podcast Editor"
PROJECTS=""
SKIP_MODEL=0
FAST_MODEL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --skip-model) SKIP_MODEL=1; shift ;;
    --fast-model) FAST_MODEL=1; shift ;;
    --name) APP_NAME="$2"; shift 2 ;;
    --projects) PROJECTS="$2"; shift 2 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Don't know the option $1. Try --help."; exit 1 ;;
  esac
done

# The HIGHEST `bold "N. ..."` heading number below -- not the count of them,
# because the headings start at 0. So step 0 is the bar at empty and step 6
# is the bar full, which is what you want: the last step is running, not
# finished. The GUI installer needs this up front to size its bar, and
# reading it from here rather than hardcoding it there means adding a step
# cannot leave the bar quietly lying. tests/test_installer_progress.py
# checks this against the headings that are actually present.
TOTAL_STEPS=6

#: When the GUI installer is driving this, it follows a file instead of
#: trying to parse coloured terminal output. Unset -- someone running this
#: in a terminal -- and every one of these is a no-op.
say() {
  [ -n "${PODCUT_PROGRESS_FILE:-}" ] || return 0
  printf '%s\n' "$1" >>"$PODCUT_PROGRESS_FILE" 2>/dev/null || true
}

bold() {
  printf '\033[1m%s\033[0m\n' "$1"
  # Report the numbered headings only, so the banner and "Done." do not
  # register as steps. Done here rather than at the six call sites because a
  # seventh step added later should not have to remember to report itself.
  case "$1" in
    [0-9].*) say "STEP|${1%%.*}|${1#*. }" ;;
  esac
}
ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; say "INFO|$1"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$1"; say "INFO|$1"; }
die()  {
  say "FAIL|$1"
  printf '\n\033[31m✗ %s\033[0m\n' "$1" >&2
  exit 1
}

#: Anything that takes long enough for someone to wonder if it has hung.
note() { printf '  %s\n' "$1"; say "INFO|$1"; }

[ "$(uname)" = "Darwin" ] || die "This installer is for macOS."

say "TOTAL|$TOTAL_STEPS"
bold "Podcast Editor — setting up"
echo

# ---------------------------------------------------------------- move in

# Run from the downloaded folder, this copies itself somewhere permanent and
# continues there. Run from that permanent place (an upgrade, or a second
# attempt), it just carries on.
if [ "$PWD" != "$HOME_DIR" ]; then
  bold "0. Making room for it"
  mkdir -p "$HOME_DIR"
  # Keep .venv and runtime from any previous install; replace the code.
  for item in podcut scripts tests install.sh pyproject.toml requirements.lock \
              README.md GUIDE.md .env.example; do
    [ -e "$item" ] || continue
    rm -rf "$HOME_DIR/${item:?}"
    cp -R "$item" "$HOME_DIR/$item"
  done
  ok "installed into $HOME_DIR"
  echo "  (you can delete the folder you downloaded once this finishes)"
  echo
  cd "$HOME_DIR"
fi

# ---------------------------------------------------------------- python

# No Homebrew, no Xcode tools, nothing to install first. That matters more
# than it sounds: the previous version of this script stopped with "install
# Homebrew, then run me again", which for someone non-technical is not an
# instruction, it is the end of the attempt. macOS ships Python 3.9, which is
# older than this needs, so when there is no usable one we fetch a private
# copy -- 24 MB, used only by this app, and removed with it.

PY_VERSION="3.12.16"
PY_TAG="20261201"
case "$(uname -m)" in
  arm64)  PY_ARCH="aarch64"; PY_SHA="0e261d16dc690890b864c7e4895dd353b2b90d53177822ad3c16c5949e1417c2" ;;
  x86_64) PY_ARCH="x86_64";  PY_SHA="5f511089f588c511ed3c26bbbc1de5047dcbead229d2a715160f4dd159c0180e" ;;
  *) die "Unexpected processor: $(uname -m). This installer handles arm64 and x86_64." ;;
esac
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PY_TAG}/cpython-${PY_VERSION}+${PY_TAG}-${PY_ARCH}-apple-darwin-install_only.tar.gz"

bold "1. Python"
PY=""
if [ -x runtime/python/bin/python3 ]; then
  PY="$PWD/runtime/python/bin/python3"
  ok "reusing the private copy — $("$PY" -V)"
else
  for candidate in python3.13 python3.12 python3.11; do
    if command -v "$candidate" >/dev/null 2>&1 &&
       "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PY="$(command -v "$candidate")"; break
    fi
  done
  if [ -n "$PY" ]; then
    ok "found $($PY -V) already on this Mac"
  else
    note "this Mac has no Python new enough, fetching a private copy (24 MB)…"
    mkdir -p runtime
    if ! curl -fsSL --retry 3 -o runtime/python.tar.gz "$PY_URL"; then
      die "Could not download Python. Check the internet connection and run this again."
    fi
    GOT="$(shasum -a 256 runtime/python.tar.gz | cut -d' ' -f1)"
    if [ "$GOT" != "$PY_SHA" ]; then
      rm -f runtime/python.tar.gz
      die "The Python download did not match its checksum. Nothing was installed."
    fi
    tar xzf runtime/python.tar.gz -C runtime
    rm -f runtime/python.tar.gz
    PY="$PWD/runtime/python/bin/python3"
    [ -x "$PY" ] || die "The Python download unpacked into something unexpected."
    ok "installed a private Python $("$PY" -V | cut -d' ' -f2) just for this app"
  fi
fi
echo

# ---------------------------------------------------------------- ffmpeg

bold "2. ffmpeg (reads and writes the audio)"
if command -v ffmpeg >/dev/null 2>&1; then
  ok "already on this Mac — $(ffmpeg -version 2>/dev/null | head -1 | cut -d' ' -f1-3)"
else
  # Not a problem any more: a working ffmpeg comes in with the Python
  # packages in step 3 (imageio-ffmpeg), so there is nothing to install and
  # no Homebrew needed. podcut.audio prefers a system one when there is one.
  ok "none on this Mac — one comes with the app's packages"
fi
echo

# ---------------------------------------------------------------- venv

bold "3. The app's own Python packages"
if [ ! -x .venv/bin/python ]; then
  "$PY" -m venv .venv
  ok "created .venv"
else
  ok "reusing .venv"
fi
LOG="$(mktemp -t podcut-install)"
trap 'rm -f "$LOG"' EXIT
.venv/bin/python -m pip install --quiet --upgrade pip >>"$LOG" 2>&1
note "installing, this is the slow part…"
if .venv/bin/python -m pip install --quiet -e ".[app]" >>"$LOG" 2>&1; then
  ok "installed"
else
  sed 's/^/  /' "$LOG"
  die "Could not install the packages."
fi
echo

# ---------------------------------------------------------------- model

bold "4. The models"
if [ "$SKIP_MODEL" = "1" ]; then
  warn "skipped — they download the first time an episode is opened"
else
  note "downloading about 1.5 GB, once, so the first episode isn't a surprise…"
  # Whichever backend the app is actually configured to use: faster-whisper
  # with large-v3-turbo, whose word timings are the ones the cutting needs.
  # config.py explains why whisper.cpp is not it.
  .venv/bin/python - <<'PY'
import os
from podcut.config import Settings

cfg = Settings.from_env().whisper
try:
    if cfg.backend in ("whisper.cpp", "whispercpp"):
        from pywhispercpp.model import Model

        Model(cfg.model, redirect_whispercpp_logs_to=os.devnull)
    else:
        from faster_whisper import WhisperModel

        WhisperModel(cfg.model, device="cpu", compute_type="int8")
    print(f"  model '{cfg.model}' ready")
except Exception as exc:                       # offline, or a bad mirror
    print(f"  could not fetch '{cfg.model}' now ({exc.__class__.__name__}).")
    print("  Not fatal: it downloads the first time an episode is opened.")
PY
  # 36 MB more, and optional: without these the episode still transcribes and
  # cuts, only without "who said this" on each paragraph.
  note "and 36 MB for working out who is speaking…"
  if ! .venv/bin/python scripts/get_diarization_models.py; then
    warn "could not fetch the speaker models — everything else still works"
  fi
  # whisper.cpp keeps its own copy of the weights, in its own format. Only
  # worth 1.5 GB for a fast rough pass: it runs at 6.6x realtime against 3.0x,
  # but its word timings are too loose to cut on. See config.py.
  if [ "$FAST_MODEL" = "1" ]; then
    note "and whisper.cpp's weights for a fast rough pass, another 1.5 GB…"
    .venv/bin/python - <<'FAST' || warn "could not fetch them; they download on first use if ever needed"
import os

from podcut.config import DEFAULT_MODELS
from pywhispercpp.model import Model

Model(DEFAULT_MODELS["whisper.cpp"], redirect_whispercpp_logs_to=os.devnull)
print("  whisper.cpp weights ready")
FAST
  fi
  ok "done"
fi
echo

# ---------------------------------------------------------------- the app

bold "5. The app itself"
[ -n "$PROJECTS" ] || PROJECTS="$HOME/$APP_NAME"
.venv/bin/python scripts/make_mac_app.py --name "$APP_NAME" --projects "$PROJECTS" | sed 's/^/  /'
echo

# ---------------------------------------------------------------- check

bold "6. Checking it all works"
if .venv/bin/podcut doctor >"$LOG" 2>&1; then
  ok "ready"
else
  sed 's/^/  /' "$LOG"
  die "Something is not right — see above."
fi
echo

say "DONE|$APP_NAME"
bold "Done."
cat <<EOF

  Open "$APP_NAME" from Spotlight (⌘-space, start typing the name),
  or find it in ~/Applications and drag it onto the Dock.

  Episodes are kept in $PROJECTS.

  For AI suggestions, open the app, click the gear, and paste an
  Anthropic API key. About 60¢ an hour-long episode. Everything else — writing
  out the words, cutting, saving — works without one, and offline.

EOF
