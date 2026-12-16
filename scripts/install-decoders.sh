#!/usr/bin/env bash
# Builds the digital-voice decoders Signal Search uses:
#   * DSD-FME  (DMR, P25 Phase 1, YSF, NXDN, D-STAR)   https://github.com/lwvmobile/dsd-fme
#   * codec2 1.3.0 freedv_rx (FreeDV 1600/700C/700D/700E) https://github.com/drowe67/codec2
# Tested on Raspberry Pi OS Bookworm (64-bit), Debian 12 and Ubuntu 24.04.
set -euo pipefail

BUILD="${BUILD_DIR:-$HOME/.cache/signal-search-build}"
JOBS="$(nproc)"
mkdir -p "$BUILD"

echo "==> Installing build dependencies"
sudo apt-get update
sudo apt-get install -y git cmake build-essential pkg-config libsndfile1-dev libitpp-dev \
  libncurses-dev libpulse-dev librtlsdr-dev || true

clone() { # url dir [ref]
  if [ -d "$2/.git" ]; then git -C "$2" fetch --depth 1 origin "${3:-HEAD}" && git -C "$2" checkout -q FETCH_HEAD
  else git clone --depth 1 ${3:+--branch "$3"} "$1" "$2"; fi
}

echo "==> mbelib (vocoder library used by DSD-FME)"
clone https://github.com/lwvmobile/mbelib "$BUILD/mbelib"
cmake -S "$BUILD/mbelib" -B "$BUILD/mbelib/build" -DCMAKE_BUILD_TYPE=Release
cmake --build "$BUILD/mbelib/build" -j "$JOBS"
sudo cmake --install "$BUILD/mbelib/build"
sudo ldconfig

echo "==> DSD-FME"
clone https://github.com/lwvmobile/dsd-fme "$BUILD/dsd-fme"
cmake -S "$BUILD/dsd-fme" -B "$BUILD/dsd-fme/build" -DCMAKE_BUILD_TYPE=Release
cmake --build "$BUILD/dsd-fme/build" -j "$JOBS"
sudo cmake --install "$BUILD/dsd-fme/build"

echo "==> codec2 1.3.0 (last release with the FreeDV voice modes)"
clone https://github.com/drowe67/codec2 "$BUILD/codec2" 1.3.0
cmake -S "$BUILD/codec2" -B "$BUILD/codec2/build" -DCMAKE_BUILD_TYPE=Release -DUNITTEST=OFF
cmake --build "$BUILD/codec2/build" -j "$JOBS" --target codec2 freedv_rx freedv_tx
sudo install -m 755 "$BUILD/codec2/build/src/freedv_rx" "$BUILD/codec2/build/src/freedv_tx" /usr/local/bin/
sudo install -m 644 "$BUILD/codec2/build/src/libcodec2.so"* /usr/local/lib/ 2>/dev/null || \
  sudo cp -P "$BUILD/codec2/build/src/"libcodec2.so* /usr/local/lib/
sudo ldconfig

echo
command -v dsd-fme && echo "DSD-FME installed"
command -v freedv_rx && echo "freedv_rx installed"
echo "Restart Signal Search (sudo systemctl restart signal-search) to pick them up."
