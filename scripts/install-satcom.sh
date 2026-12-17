#!/usr/bin/env bash
# Builds the SATCOM decoders Signal Search hands L-band signals to (install.sh runs this for you):
#   * SatDump 1.2.2, command line only, Inmarsat plugin + network source
#       (Inmarsat STD-C and Aero)                         https://github.com/SatDump/SatDump
#   * gr-iridium (Iridium burst detector, GNU Radio)      https://github.com/muccc/gr-iridium
#   * iridium-toolkit (Iridium frame parser/reassembler)  https://github.com/muccc/iridium-toolkit
# Receiving these needs an L-band patch antenna and LNA; the software is ready either way.
#
#   scripts/install-satcom.sh           build whatever is missing (about 30-60 min on a Pi 5)
#   scripts/install-satcom.sh --force   rebuild everything
set -euo pipefail

FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1
BUILD="${BUILD_DIR:-$HOME/.cache/signal-search-build}"
JOBS="$(nproc)"
OPT=/opt/signal-search
SATDUMP_VERSION=1.2.2
mkdir -p "$BUILD"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"

say() { printf '\n\033[1;33m==> %s\033[0m\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }
have_satdump() { have satdump && [ -f /usr/share/satdump/pipelines/Inmarsat.json ]; }
have_iridium() { have iridium-extractor && [ -f "$OPT/iridium-toolkit/iridium-parser.py" ]; }
apt_one_of() { for p in "$@"; do $SUDO apt-get install -y "$p" >/dev/null 2>&1 && return 0; done; return 1; }

if [ "$FORCE" = 0 ] && have_satdump && have_iridium; then
  echo "SatDump and gr-iridium are already installed (use --force to rebuild)."
  exit 0
fi

clone() { rm -rf "$2"; git clone -q --depth 1 ${3:+--branch "$3"} "$1" "$2"; }
$SUDO apt-get update -qq

if [ "$FORCE" = 1 ] || ! have_satdump; then
  say "Installing SatDump's build libraries"
  $SUDO apt-get install -y git cmake build-essential pkg-config libpng-dev libtiff-dev libjemalloc-dev \
    libnng-dev libzstd-dev libsqlite3-dev libcurl4-openssl-dev libfftw3-dev libjpeg-dev zlib1g-dev >/dev/null
  apt_one_of libvolk-dev libvolk2-dev || { echo "VOLK (libvolk-dev) is not available"; exit 1; }
  say "Building SatDump $SATDUMP_VERSION (Inmarsat STD-C and Aero; command line only)"
  clone https://github.com/SatDump/SatDump "$BUILD/satdump" "$SATDUMP_VERSION"
  cmake -S "$BUILD/satdump" -B "$BUILD/satdump/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr \
    -DBUILD_GUI=OFF -DBUILD_OPENCL=OFF -DPLUGINS_ALL=OFF -DPLUGIN_INMARSAT=ON \
    -DPLUGIN_NET_SOURCE_SDR_SUPPORT=ON -DPLUGIN_REMOTE_SDR_SUPPORT=OFF >/dev/null
  cmake --build "$BUILD/satdump/build" -j "$JOBS" >/dev/null
  $SUDO cmake --install "$BUILD/satdump/build" >/dev/null
  $SUDO ldconfig
fi

if [ "$FORCE" = 1 ] || ! have_iridium; then
  say "Installing GNU Radio (for gr-iridium)"
  $SUDO apt-get install -y gnuradio-dev cmake build-essential pkg-config pybind11-dev python3-numpy \
    python3-crcmod python3-pyproj git >/dev/null
  say "Building gr-iridium"
  clone https://github.com/muccc/gr-iridium "$BUILD/gr-iridium"
  cmake -S "$BUILD/gr-iridium" -B "$BUILD/gr-iridium/build" -DCMAKE_BUILD_TYPE=Release >/dev/null
  cmake --build "$BUILD/gr-iridium/build" -j "$JOBS" >/dev/null
  $SUDO cmake --install "$BUILD/gr-iridium/build" >/dev/null
  $SUDO ldconfig
  say "Installing iridium-toolkit"
  $SUDO rm -rf "$OPT/iridium-toolkit"
  $SUDO mkdir -p "$OPT"
  $SUDO git clone -q --depth 1 https://github.com/muccc/iridium-toolkit "$OPT/iridium-toolkit"
fi

say "Checking the SATCOM decoders"
ok=1
out="$(satdump 2>&1 </dev/null || true)"
if have_satdump && echo "$out" | grep -qi "usage\|satdump\|pipeline"; then echo "  ✓ SatDump  $(command -v satdump)"
else echo "  ✗ SatDump did not run: $(echo "$out" | head -2)"; ok=0; fi
out="$(iridium-extractor -h 2>&1 </dev/null || true)"
if echo "$out" | grep -qi "usage"; then echo "  ✓ gr-iridium  $(command -v iridium-extractor)"
else echo "  ✗ iridium-extractor did not run: $(echo "$out" | tail -2)"; ok=0; fi
out="$(cd "$OPT/iridium-toolkit" && python3 iridium-parser.py -h 2>&1 || true)"
if echo "$out" | grep -qi "usage"; then echo "  ✓ iridium-toolkit  $OPT/iridium-toolkit"
else echo "  ✗ iridium-parser.py did not run: $(echo "$out" | tail -2)"; ok=0; fi
[ "$ok" = 1 ] || exit 1
