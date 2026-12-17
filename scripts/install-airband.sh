#!/usr/bin/env bash
# Builds the aircraft decoders Signal Search hands the radio to (install.sh runs this for you):
#   * readsb    (ADS-B / Mode S on 1090 MHz)   https://github.com/wiedehopf/readsb
#   * libacars  (ACARS/ARINC message decoding)  https://github.com/szpajder/libacars
#   * dumpvdl2  (VDL Mode 2 on 136 MHz)         https://github.com/szpajder/dumpvdl2
#   * dumphfdl  (HFDL on HF)                    https://github.com/szpajder/dumphfdl
# ACARS and AIS need nothing extra: Signal Search decodes them itself.
#
#   scripts/install-airband.sh           build whatever is missing
#   scripts/install-airband.sh --force   rebuild everything
set -euo pipefail

FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1
BUILD="${BUILD_DIR:-$HOME/.cache/signal-search-build}"
JOBS="$(nproc)"
mkdir -p "$BUILD"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"

say() { printf '\n\033[1;33m==> %s\033[0m\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

if [ "$FORCE" = 0 ] && have readsb && have dumpvdl2 && have dumphfdl; then
  echo "readsb, dumpvdl2 and dumphfdl are already installed (use --force to rebuild)."
  exit 0
fi

say "Installing build tools and libraries for the aircraft decoders"
$SUDO apt-get update -qq
$SUDO apt-get install -y git cmake build-essential pkg-config zlib1g-dev libzstd-dev libncurses-dev \
  libxml2-dev libglib2.0-dev libconfig++-dev libliquid-dev libfftw3-dev

clone() { rm -rf "$2"; git clone -q --depth 1 ${3:+--branch "$3"} "$1" "$2"; }

if [ "$FORCE" = 1 ] || ! have readsb; then
  say "Building readsb (ADS-B)"
  clone https://github.com/wiedehopf/readsb "$BUILD/readsb"
  # Signal Search owns the radio and pipes IQ in, so no SDR drivers are compiled in
  make -C "$BUILD/readsb" -j "$JOBS" >/dev/null
  $SUDO install -m 755 "$BUILD/readsb/readsb" /usr/local/bin/readsb
fi

if [ "$FORCE" = 1 ] || ! have dumpvdl2 || ! have dumphfdl; then
  say "Building libacars"
  clone https://github.com/szpajder/libacars "$BUILD/libacars"
  cmake -S "$BUILD/libacars" -B "$BUILD/libacars/build" -DCMAKE_BUILD_TYPE=Release >/dev/null
  cmake --build "$BUILD/libacars/build" -j "$JOBS" >/dev/null
  $SUDO cmake --install "$BUILD/libacars/build" >/dev/null
  $SUDO ldconfig
fi

if [ "$FORCE" = 1 ] || ! have dumpvdl2; then
  say "Building dumpvdl2 (VDL Mode 2)"
  clone https://github.com/szpajder/dumpvdl2 "$BUILD/dumpvdl2"
  cmake -S "$BUILD/dumpvdl2" -B "$BUILD/dumpvdl2/build" -DCMAKE_BUILD_TYPE=Release >/dev/null
  cmake --build "$BUILD/dumpvdl2/build" -j "$JOBS" >/dev/null
  $SUDO cmake --install "$BUILD/dumpvdl2/build" >/dev/null
fi

if [ "$FORCE" = 1 ] || ! have dumphfdl; then
  say "Building dumphfdl (HFDL)"
  clone https://github.com/szpajder/dumphfdl "$BUILD/dumphfdl"
  cmake -S "$BUILD/dumphfdl" -B "$BUILD/dumphfdl/build" -DCMAKE_BUILD_TYPE=Release >/dev/null
  cmake --build "$BUILD/dumphfdl/build" -j "$JOBS" >/dev/null
  $SUDO cmake --install "$BUILD/dumphfdl/build" >/dev/null
fi
$SUDO ldconfig

say "Checking the aircraft decoders"
ok=1
for t in readsb dumpvdl2 dumphfdl; do
  out="$($t --help 2>&1 </dev/null || true)"
  if have "$t" && echo "$out" | grep -qi "usage\|options\|$t"; then echo "  ✓ $t  $(command -v $t)"
  else echo "  ✗ $t did not run: $(echo "$out" | head -2)"; ok=0; fi
done
[ "$ok" = 1 ] || exit 1
