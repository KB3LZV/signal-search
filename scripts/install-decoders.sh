#!/usr/bin/env bash
# Builds the digital-voice decoders Signal Search uses (install.sh runs this for you):
#   * DSD-FME  (DMR, P25 Phase 1, YSF, NXDN, D-STAR)    https://github.com/lwvmobile/dsd-fme
#     with mbelib (ambe_tones branch)                    https://github.com/lwvmobile/mbelib
#   * codec2 1.3.0 freedv_rx (FreeDV 1600/700C/700D/700E) https://github.com/drowe67/codec2
#
#   scripts/install-decoders.sh           build whatever is missing
#   scripts/install-decoders.sh --force   rebuild everything
#
# Tested in CI on Debian 12 and 13 (amd64 + arm64, like Raspberry Pi OS 64-bit) and Ubuntu 24.04.
set -euo pipefail

FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1
BUILD="${BUILD_DIR:-$HOME/.cache/signal-search-build}"
JOBS="$(nproc)"
OPT=/opt/signal-search
mkdir -p "$BUILD"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"

say() { printf '\n\033[1;33m==> %s\033[0m\n' "$*"; }
have_dsd()    { command -v dsd-fme >/dev/null 2>&1; }
have_freedv() { [ -x "$OPT/codec2/freedv_rx" ] && command -v freedv_rx >/dev/null 2>&1; }

if [ "$FORCE" = 0 ] && have_dsd && have_freedv; then
  echo "DSD-FME and FreeDV are already installed (use --force to rebuild)."
  exit 0
fi

say "Installing build tools and libraries"
$SUDO apt-get update -qq
$SUDO apt-get install -y git cmake build-essential pkg-config \
  libsndfile1-dev libncurses-dev libpulse-dev libcodec2-dev librtlsdr-dev
# PulseAudio's library is linked by DSD-FME but no sound server is needed: Signal Search
# feeds it audio on stdin and takes decoded voice back over UDP.

clone() { # url dir [branch/tag]
  rm -rf "$2"
  git clone -q --depth 1 ${3:+--branch "$3"} "$1" "$2"
}

if [ "$FORCE" = 1 ] || ! have_dsd; then
  say "Building mbelib (the vocoder library DSD-FME uses)"
  clone https://github.com/lwvmobile/mbelib "$BUILD/mbelib" ambe_tones
  cmake -S "$BUILD/mbelib" -B "$BUILD/mbelib/build" -DCMAKE_BUILD_TYPE=Release >/dev/null
  cmake --build "$BUILD/mbelib/build" -j "$JOBS"
  $SUDO cmake --install "$BUILD/mbelib/build" >/dev/null
  $SUDO ldconfig

  say "Building DSD-FME (DMR, P25, YSF, NXDN, D-STAR)"
  clone https://github.com/lwvmobile/dsd-fme "$BUILD/dsd-fme"
  cmake -S "$BUILD/dsd-fme" -B "$BUILD/dsd-fme/build" -DCMAKE_BUILD_TYPE=Release >/dev/null
  cmake --build "$BUILD/dsd-fme/build" -j "$JOBS"
  $SUDO cmake --install "$BUILD/dsd-fme/build" >/dev/null
  $SUDO ldconfig
fi

if [ "$FORCE" = 1 ] || ! have_freedv; then
  say "Building FreeDV (codec2 1.3.0, the last release with the FreeDV voice modes)"
  clone https://github.com/drowe67/codec2 "$BUILD/codec2" 1.3.0
  cmake -S "$BUILD/codec2" -B "$BUILD/codec2/build" -DCMAKE_BUILD_TYPE=Release -DUNITTEST=OFF >/dev/null
  cmake --build "$BUILD/codec2/build" -j "$JOBS" --target codec2 freedv_rx freedv_tx
  # Kept private in /opt so it never clashes with the system's libcodec2 (which DSD-FME uses).
  $SUDO mkdir -p "$OPT/codec2"
  $SUDO cp -P "$BUILD/codec2/build/src/"libcodec2.so* "$BUILD/codec2/build/src/freedv_rx" \
    "$BUILD/codec2/build/src/freedv_tx" "$OPT/codec2/"
  for t in freedv_rx freedv_tx; do
    printf '#!/bin/sh\nLD_LIBRARY_PATH=%s exec %s/%s "$@"\n' "$OPT/codec2" "$OPT/codec2" "$t" \
      | $SUDO tee "/usr/local/bin/$t" >/dev/null
    $SUDO chmod 755 "/usr/local/bin/$t"
  done
fi

say "Checking the decoders"
ok=1
# (these programs exit non-zero after printing help, so capture first, then look at the text)
out="$(dsd-fme -h 2>&1 </dev/null || true)"
if echo "$out" | grep -qi "dsd-fme\|usage"; then echo "  ✓ DSD-FME  $(command -v dsd-fme)"
else echo "  ✗ DSD-FME did not run: $(echo "$out" | head -3)"; ok=0; fi
out="$(freedv_rx 2>&1 </dev/null || true)"
if echo "$out" | grep -qi "usage"; then echo "  ✓ FreeDV   $(command -v freedv_rx)"
else echo "  ✗ freedv_rx did not run: $(echo "$out" | head -3)"; ok=0; fi
[ "$ok" = 1 ] || exit 1
echo "Restart Signal Search to pick them up:  sudo systemctl restart signal-search"
