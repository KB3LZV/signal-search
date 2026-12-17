#!/usr/bin/env bash
# Signal Search installer for Raspberry Pi 5 (Raspberry Pi OS Bookworm 64-bit), Debian 12 and Ubuntu 24.04.
#
#   ./install.sh                         everything: app, SoapySDR + RTL-SDR/Airspy/HackRF/SoapyRemote modules,
#                                        the DSD-FME + FreeDV digital voice decoders (~10 min to build on a Pi 5),
#                                        and the data-mode tools: Dire Wolf (APRS), WSJT-X (FT8/FT4/JT65/JT9/WSPR),
#                                        JS8Call (JS8), and the aircraft decoders readsb (ADS-B), dumpvdl2 (VDL2)
#                                        and dumphfdl (HFDL), and the SATCOM decoders SatDump (Inmarsat STD-C/Aero)
#                                        and gr-iridium + iridium-toolkit (Iridium). PSK31, RTTY, ACARS and AIS
#                                        are built in. Allow about an hour on a Pi 5 the first time.
#   ./install.sh --sdrplay download      also download + install the SDRplay API 3.15.2 (RSP1A/RSPdx/RSPduo…)
#                                        and SoapySDRPlay3; you accept SDRplay's licence when it runs
#   ./install.sh --sdrplay ~/Downloads/SDRplay_RSP_API-Linux-3.15.2.run   (same, with a file you downloaded)
#   ./install.sh --rtl-v4                build the RTL-SDR Blog driver (needed for RTL-SDR Blog V4 dongles)
#   ./install.sh --no-decoders           skip the digital voice decoders and data-mode tools
#   ./install.sh --no-satcom             skip the SATCOM decoders (the longest build)
#   ./install.sh --no-service            don't install the systemd service
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
USER="${USER:-$(id -un)}"
SDRPLAY_RUN=""; RTL_V4=0; DECODERS=1; SERVICE=1; SATCOM=1
while [ $# -gt 0 ]; do
  case "$1" in
    --sdrplay) SDRPLAY_RUN="$2"; shift 2 ;;
    --rtl-v4) RTL_V4=1; shift ;;
    --decoders) DECODERS=1; shift ;;          # default now; kept for old instructions
    --no-decoders) DECODERS=0; shift ;;
    --no-service) SERVICE=0; shift ;;
    --no-satcom) SATCOM=0; shift ;;
    -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
    *) echo "unknown option $1"; exit 1 ;;
  esac
done
BUILD="$HOME/.cache/signal-search-build"; mkdir -p "$BUILD"

say() { printf '\n\033[1;33m==> %s\033[0m\n' "$*"; }
apt_try() { for p in "$@"; do sudo apt-get install -y "$p" >/dev/null 2>&1 && echo "  ✓ $p" || echo "  - $p not available, skipped"; done; }

say "Installing Python and SDR packages"
sudo apt-get update
sudo apt-get install -y python3 python3-numpy python3-scipy python3-aiohttp python3-websocket git cmake build-essential curl
apt_try python3-soapysdr soapysdr-tools libsoapysdr-dev soapysdr-module-airspy soapysdr-module-airspyhf \
        soapysdr-module-hackrf soapysdr-module-remote gpsd gpsd-clients
if [ "$RTL_V4" = 0 ]; then apt_try rtl-sdr soapysdr-module-rtlsdr; fi

# keep the DVB-T TV driver from grabbing RTL-SDR dongles
if [ ! -e /etc/modprobe.d/rtl-sdr-blacklist.conf ] && [ ! -e /etc/modprobe.d/blacklist-rtl.conf ]; then
  printf 'blacklist dvb_usb_rtl28xxu\nblacklist rtl2832\nblacklist rtl2830\n' | sudo tee /etc/modprobe.d/blacklist-rtl.conf >/dev/null
fi
sudo usermod -aG plugdev "$USER" || true

if [ "$RTL_V4" = 1 ]; then
  say "Building the RTL-SDR Blog driver (V4 support) and SoapyRTLSDR"
  sudo apt-get purge -y '^librtlsdr' || true
  sudo apt-get install -y libusb-1.0-0-dev pkg-config
  rm -rf "$BUILD/rtl-sdr-blog" "$BUILD/SoapyRTLSDR"
  git clone --depth 1 https://github.com/rtlsdrblog/rtl-sdr-blog "$BUILD/rtl-sdr-blog"
  cmake -S "$BUILD/rtl-sdr-blog" -B "$BUILD/rtl-sdr-blog/build" -DINSTALL_UDEV_RULES=ON -DDETACH_KERNEL_DRIVER=ON
  cmake --build "$BUILD/rtl-sdr-blog/build" -j "$(nproc)" && sudo cmake --install "$BUILD/rtl-sdr-blog/build"
  sudo ldconfig
  git clone --depth 1 https://github.com/pothosware/SoapyRTLSDR "$BUILD/SoapyRTLSDR"
  cmake -S "$BUILD/SoapyRTLSDR" -B "$BUILD/SoapyRTLSDR/build"
  cmake --build "$BUILD/SoapyRTLSDR/build" -j "$(nproc)" && sudo cmake --install "$BUILD/SoapyRTLSDR/build"
fi

if [ "$SDRPLAY_RUN" = "download" ]; then
  say "Downloading the SDRplay API 3.15.2"
  SDRPLAY_RUN="$BUILD/SDRplay_RSP_API-Linux-3.15.2.run"
  curl -fL --retry 3 -o "$SDRPLAY_RUN" https://www.sdrplay.com/software/SDRplay_RSP_API-Linux-3.15.2.run \
    || { echo "  Download failed; get it from https://www.sdrplay.com/api/ and use --sdrplay <file>"; SDRPLAY_RUN=""; }
fi
if [ -n "$SDRPLAY_RUN" ] && [ ! -f "$SDRPLAY_RUN" ]; then
  echo "  SDRplay API file not found: $SDRPLAY_RUN"
  echo "  Skipping the RSP driver for now. Re-run later with:  ./install.sh --sdrplay download"
  SDRPLAY_RUN=""
fi
if [ -n "$SDRPLAY_RUN" ]; then
  say "Installing the SDRplay API (you will be asked to accept SDRplay's licence)"
  chmod +x "$SDRPLAY_RUN"
  sudo "$SDRPLAY_RUN"
  rm -rf "$BUILD/SoapySDRPlay3"
  git clone --depth 1 https://github.com/pothosware/SoapySDRPlay3 "$BUILD/SoapySDRPlay3"
  cmake -S "$BUILD/SoapySDRPlay3" -B "$BUILD/SoapySDRPlay3/build"
  cmake --build "$BUILD/SoapySDRPlay3/build" -j "$(nproc)" && sudo cmake --install "$BUILD/SoapySDRPlay3/build"
  sudo systemctl enable --now sdrplay.service 2>/dev/null || sudo systemctl restart sdrplay 2>/dev/null || true
elif ! SoapySDRUtil --info 2>/dev/null | grep -qi sdrplay; then
  echo
  echo "  RSP1A note: SDRplay's API needs a licence click-through, so it can't be downloaded automatically."
  echo "  To add it, run:  ./install.sh --sdrplay download"
fi

DECODER_NOTE=""
if [ "$DECODERS" = 1 ]; then
  say "Digital voice decoders (DSD-FME + FreeDV)"
  if ! bash "$APP_DIR/scripts/install-decoders.sh"; then
    DECODER_NOTE="  ⚠ The digital voice decoders did not build. Analog modes work; retry with: scripts/install-decoders.sh --force"
  fi
  say "Aircraft decoders (readsb for ADS-B, dumpvdl2, dumphfdl)"
  if ! bash "$APP_DIR/scripts/install-airband.sh"; then
    DECODER_NOTE="${DECODER_NOTE:+$DECODER_NOTE
}  ⚠ The aircraft decoders did not build. ACARS and AIS still work; retry with: scripts/install-airband.sh --force"
  fi
  if [ "$SATCOM" = 1 ]; then
    say "SATCOM decoders (SatDump for Inmarsat, gr-iridium for Iridium)"
    if ! bash "$APP_DIR/scripts/install-satcom.sh"; then
      DECODER_NOTE="${DECODER_NOTE:+$DECODER_NOTE
}  ⚠ The SATCOM decoders did not build. Everything else works; retry with: scripts/install-satcom.sh --force"
    fi
  fi
  say "Data-mode tools (Dire Wolf for APRS, WSJT-X for FT8/FT4/JT65/JT9/WSPR, JS8Call for JS8)"
  # --no-install-recommends keeps the WSJT-X / JS8Call desktop extras off a headless Pi
  for p in direwolf wsjtx js8call; do
    sudo apt-get install -y --no-install-recommends "$p" >/dev/null 2>&1 && echo "  ✓ $p" || echo "  - $p not available from apt, skipped"
  done
  # weak-signal modes need an accurate clock
  if command -v timedatectl >/dev/null && ! timedatectl show -p NTPSynchronized --value 2>/dev/null | grep -q yes; then
    sudo timedatectl set-ntp true 2>/dev/null || true
    echo "  ⓘ Turned on network time sync (FT8 and friends need the clock within about a second)"
  fi
fi

if [ "$SERVICE" = 1 ]; then
  say "Installing the signal-search service"
  sed -e "s|@USER@|$USER|g" -e "s|@APP_DIR@|$APP_DIR|g" "$APP_DIR/scripts/signal-search.service" \
    | sudo tee /etc/systemd/system/signal-search.service >/dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable signal-search
  sudo systemctl restart signal-search
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
say "Done"
[ -n "$DECODER_NOTE" ] && echo "$DECODER_NOTE"
echo "  Open http://${IP:-<pi-address>}:8073/ on any phone, tablet or computer on your network."
echo "  Detected radios:"; SoapySDRUtil --find 2>/dev/null | grep -E "driver|label" | sed 's/^/    /' || true
echo "  If you just plugged in an RTL-SDR for the first time, reboot once so the TV driver blacklist applies."
