<p align="center"><img src="web/img/badge-480.png" width="300" alt="Signal Warden"></p>

<h1 align="center">Signal Search</h1>
<p align="center"><b>A Signal Warden web SDR receiver for Linux, the Raspberry Pi 5 and Windows.</b><br>
Use it on the computer it runs on, or from any phone, tablet or computer on your network through a web browser.</p>
<p align="center"><a href="https://github.com/KB3LZV/signal-search/actions/workflows/test.yml"><img src="https://github.com/KB3LZV/signal-search/actions/workflows/test.yml/badge.svg" alt="tests"></a></p>

<p align="center"><img src="docs/img/screenshot-desktop.png" alt="Signal Search on a desktop browser"></p>

<p align="center"><b>📖 <a href="docs/Signal-Search-Manual.pdf">User manual (PDF)</a></b> · also built into the app at <code>http://&lt;receiver&gt;:8073/manual/</code> and on the project page as <code>docs/manual.html</code>.<br>
New to SDR? The manual takes you from choosing a radio to decoding aircraft, ships and satellites.</p>

---

## What it does

- **Every common mode.** AM, synchronous AM, USB, LSB, CW, narrow FM and broadcast FM. Digital voice covers DMR, P25 Phase 1, YSF (Fusion), NXDN 48/96, D-STAR and FreeDV (700D/700E/1600/700C). There's an "auto" digital mode too.
- **Data modes** (the **Data** panel):
  - **APRS** with a live map. Dire Wolf decodes 1200-baud packets off the air; stations show with their symbol, callsign, track, speed, altitude and weather. Messages and a packet log are kept too, and you can add stations heard by internet gateways near you (APRS-IS, receive only).
  - **FT8, FT4, JT65, JT9 and WSPR** through WSJT-X's own decoders, and **JS8** through JS8Call's. Decodes arrive at the end of each UTC slot in a table, CQs are highlighted, and every station with a grid square goes on a world map with its distance.
  - **PSK31 and RTTY** decoded inside Signal Search, with automatic tuning correction (AFC). RTTY has 45.45/50/75/100 baud, 170–850 Hz shift and reverse.
  - One-tap calling frequencies for every mode and band.
- **Aircraft and ships** (Data → **Aircraft** / **Ships**). Each of these *takes over the radio*: it retunes to its band (and sample rate) and a red banner shows it's in use until you press **Stop**, which puts the radio back where it was.
  - **ADS-B** on 1090 MHz through readsb: live aircraft map with heading, altitude labels and trails, plus a table sorted by distance.
  - **ACARS**: decoded inside Signal Search on every ACARS channel the radio can cover at once (North America 131.550, 130.025, 130.450, 131.125… or Europe 131.725…). Positions found in message text go on the map.
  - **VDL2** (136.x MHz) through dumpvdl2 and **HFDL** (HF, pick a band) through dumphfdl. HFDL needs an HF-capable radio such as the RSP1A.
  - **AIS** ships on 161.975 and 162.025 MHz, decoded inside Signal Search: names, types, course and speed, destinations, aids to navigation, all on a map with tracks.
- **SATCOM** (Data → **SATCOM**), also by taking over the radio. Needs an L-band patch antenna and an LNA (1.5–1.6 GHz); everything else is installed and ready.
  - **Inmarsat STD-C** (EGC safety broadcasts, NAVAREA warnings) and **Inmarsat Aero** (600 / 1200 / 10500 bps, ACARS from aircraft) through SatDump: the radio parks on the band and you click the carrier you want on the waterfall; Signal Search streams that channel to SatDump and shows the decoded messages.
  - **Iridium** through gr-iridium and iridium-toolkit: ring alerts put the satellites and their spot beams on a map, plus pager messages and ACARS over Iridium.
- **Better DSP.** A shared FFT channelizer gives brick-wall channel filters and runs several receivers at once on a Pi 5. Each receiver has adjustable passband edges you can drag on the spectrum, fast/medium/slow AGC with look-ahead, and spectral noise reduction. There's also an automatic notch for carriers and heterodynes, a manual notch, a wideband noise blanker, a CTCSS tone filter, FM de-emphasis, and automatic or manual squelch.
- **Frequency Finder.** Set your location by typing coordinates or a grid square, tapping the map, or using a USB GPS (gpsd). It then lists the repeaters and channels around you on a map:
  - Amateur and GMRS repeaters from **RepeaterBook**
  - County fire, EMS, law, interop and public-works channels from **RadioReference**
  - Built-in reference channels: NOAA weather, GMRS/FRS, MURS, marine VHF, NIFOG interop, calling frequencies and FT8.

  One tap tunes the channel in the right mode. You can also save channels to Memories or add them to the scanner.
- **HF and band searching**
  - *Band sweep* steps the radio across a whole band, or all of 0.5–30 MHz, and builds one wide panorama of the activity.
  - *Search scan* steps a receiver through a range and stops on anything that opens the squelch.
  - *Signals* lists live detections with an activity log.
  - The *shortwave schedule* (EiBi) shows which broadcasters are on air now.
  - *Auto sideband* picks LSB below 10 MHz and USB above it.
  - The band plan overlay marks the CW/data and phone segments.
- **Scanner and Memories.** Memories are shared by every device on your network. The scanner has dwell and hold times and exports to CSV.
- **Multi-receiver.** Each browser gets its own receiver inside the captured span, and you can add more. You can listen to any receiver from any device.
- **Recording.** Record a receiver's audio to WAV or wideband IQ to WAV, then play IQ back as a source. You can save each digital call as its own file. You can also record the screen with audio to `.webm`.
- **Interface.** It uses the Signal Warden palette and has:
  - 2D, 3D-terrain or waterfall-only views with 5 colour palettes
  - an analog S-meter and seven-segment frequency digits you scroll or swipe
  - pinch-zoom on phones
  - an installable web app (PWA)
- **Rig control.** A Hamlib "NET rigctl"-compatible port (4532) lets logging programs and Gpredict follow or set the frequency.

<p align="center"><img src="docs/img/screenshot-3d.png" width="70%" alt="3D spectrum"> <img src="docs/img/screenshot-mobile.png" width="22%" alt="Phone"></p>

## Supported radios

| Radio | How | Notes |
|---|---|---|
| SDRplay RSP1A / RSP1B / RSPdx / RSPduo | SoapySDRPlay3 + SDRplay API | 1 kHz – 2 GHz, HF without an upconverter. The API needs a licence click-through, see below. **Linux / Pi only for now** |
| RTL-SDR v3 / v4, Nooelec | SoapyRTLSDR | V4 needs `./install.sh --rtl-v4`. HF: the V4 has a built-in upconverter; the v3 and NESDR SMArt v5 switch to direct sampling by themselves below 24 MHz |
| Airspy R2 / Mini / HF+ | SoapyAirspy / SoapyAirspyHF | |
| HackRF One | SoapyHackRF | |
| SoapyRemote server | SoapyRemote | any Soapy radio on another machine |
| rtl_tcp server | built in | no extra modules needed |
| KiwiSDR | built in (experimental) | ~12 kHz IQ; retunes the Kiwi as you tune |
| IQ recordings | built in | 2-channel WAV, `.cu8`, `.cs16`, `.cf32` |
| Demo band | built in | synthetic 2 m and HF signals for trying it without hardware |

## Install on a Raspberry Pi 5

Raspberry Pi OS Bookworm **64-bit** (Debian 12 and Ubuntu 24.04 work too):

```bash
git clone https://github.com/KB3LZV/signal-search.git ~/signal-search
cd ~/signal-search
./install.sh            # everything, including all the decoders (about an hour on a Pi 5 the first time;
                        # ./install.sh --no-satcom skips the SATCOM decoders, the longest part)
```

For an **RSP1A**, also install SDRplay's driver. The installer downloads it, and you accept SDRplay's licence when it runs:

```bash
./install.sh --sdrplay download     # downloads SDRplay API 3.15.2; you accept its licence when it runs
```

Then open `http://<pi-address>:8073/` on any device and choose your radio in **Settings → Receiver hardware**.

Running the installer again is safe. It updates what's needed and skips the decoders if they're already built. To skip the decoders altogether, use `--no-decoders`.

An SDR can only be used by one program at a time. If another program on the Pi has the radio, such as a repeater monitor, stop it first (`sudo systemctl stop <service>`), then `sudo systemctl restart signal-search`.

Try it without a radio: `python3 -m signalsearch --demo`

The service runs as `signal-search` (`sudo systemctl status signal-search`). Settings are kept in `~/.config/signal-search/config.json`, readable only by your user.

## Install on Windows 10 / 11

1. Download **`Signal-Search-Windows-<version>.zip`** from the [latest release](https://github.com/KB3LZV/signal-search/releases/latest) and extract it (or click **Code → Download ZIP**, or `git clone` the repository).
2. Double-click **`Install Signal Search (Windows).cmd`**. If Windows SmartScreen warns about a downloaded file, choose *More info → Run anyway*.
3. Windows asks once for permission to add a firewall rule. The rule only covers your home (Private) network, and it lets phones and tablets connect.
4. Start it from the **Signal Search** shortcut on the desktop or Start menu. Your browser opens at `http://localhost:8073/`.

The installer puts everything in `%LOCALAPPDATA%\SignalSearch`, and no admin rights are needed apart from the firewall rule. It installs a private Python with SoapySDR, the RTL-SDR, Airspy, Airspy HF+, HackRF and SoapyRemote drivers, and DSD-FME for DMR, P25, YSF, NXDN and D-STAR. Settings are kept in `%APPDATA%\SignalSearch` and recordings in `Documents\Signal Search`.

- **RTL-SDR and HackRF** need the WinUSB driver once. Install it with [Zadig](https://zadig.akeo.ie); for an RTL-SDR, choose "Bulk-In, Interface (Interface 0)".
- **To update:** download the new release, extract it and run the installer again. Your settings, bookmarks and recordings are kept.
- **Not on Windows yet:** SDRplay RSPs (there is no ready-made SoapySDR module for Windows), FreeDV, APRS, the WSJT-X modes, ADS-B, VDL2, HFDL and SATCOM. PSK31, RTTY, ACARS and AIS work on Windows, as do the tuning knob, Finder, band search and every analog and DMR/P25/YSF/NXDN/D-STAR mode. Use the Pi/Linux install for those, or serve the RSP from a Linux machine with SoapyRemote.
- Options for PowerShell: `windows\install.ps1 -AutoStart` starts it at log-in, and `-NoDecoders` skips DSD-FME. To uninstall, run `windows\uninstall.cmd`.

## Setting up the Frequency Finder

Open **Settings → Data sources**:

- **RepeaterBook:** paste your API token and a contact email. RepeaterBook requires that email in the User-Agent of every request.
- **RadioReference:** enter your Premium username and password, plus an **application key**. Request the key at <https://www.radioreference.com/account/api>. The SOAP API needs the key as well as the subscription.

Keys are stored only on the receiver and are never sent back to browsers.

Signal Search follows RepeaterBook's API rules:
- it only uses token authentication;
- it never follows redirects and backs off on HTTP 429;
- it shows "Data courtesy of RepeaterBook.com";
- it keeps results **in memory only**, with no offline mirror.

Channels you deliberately save with ★ go into your own Memories.

Location comes from what you type, a grid square, a tap on the map, or a USB GPS through gpsd (**Settings → Location & GPS**). Browsers only share their own location over HTTPS, so on a plain-http LAN page use one of the other methods.

## Using it

| Action | Desktop | Phone |
|---|---|---|
| Tune | click the spectrum, mouse wheel, ← → keys | tap the spectrum |
| Tune a digit | scroll over it, click its top or bottom half | swipe it up or down |
| Type a frequency | double-click the display, or just type `146.52` / `7074k` | long-press the display |
| Zoom / pan | Ctrl+wheel or `+`/`−`, drag | pinch, drag |
| Filter width | drag the passband edges | presets in Controls |
| Re-centre the radio | double-click the spectrum | – |
| Step up / down the band | turn the tuning knob, or the ‹ › buttons (hold to repeat), « » for 10 steps | same |
| Jump to the next signal | ⏮ / ⏭ SEEK | same |

Clicking near a detected signal snaps to its centre. The knob moves one STEP per click; spin it fast and it speeds up, hold Shift for ×10.

**Data modes:** pick the mode under **Mode → Data**, then use a calling-frequency button in the **Data** panel. FT8 and the other WSJT modes need the receiver's clock right to within about a second (the installer turns on network time). PSK31 and RTTY: click right on the signal in the waterfall (for RTTY, halfway between its two tones).

## Troubleshooting

**No radio listed in Settings → Receiver hardware**
1. Check the SDR is plugged in: `lsusb` should list it (an RTL-SDR shows up as "Realtek RTL2838").
2. **Reboot once after running install.sh.** The reboot stops the TV-tuner driver from grabbing RTL-SDRs and applies the USB permissions for your user.
3. Run `SoapySDRUtil --find`. If it doesn't list the radio, the driver is missing: install `soapysdr-module-rtlsdr` (RTL-SDR), run `./install.sh --sdrplay …` (RSP1A), and so on.
4. Run `rtl_test -t` (RTL-SDR only). "usb_claim_interface error" means the TV driver still has it, so reboot. "Access denied" means your user lacks permission, so log out and back in, or reboot.

**ALSA / JACK / UHD messages in the terminal** are harmless. They come from extra SoapySDR modules that Debian installs, such as the sound-card and USRP drivers.

**rtl_tcp, KiwiSDR and SoapyRemote** are for radios on *another* machine. Choose them only when you have that server's address.

## Ports and security

- `8073/tcp` web interface. `4532/tcp` rigctl.
- There is **no login** by design (LAN use). **Do not forward these ports to the internet.** For remote access, use a VPN such as Tailscale or WireGuard.
- Digital decoding plays **unencrypted voice only**. Encrypted calls are marked ENC and stay silent.

## How it works

```
SDR ─▶ reader thread ─▶ DSP thread: DC removal ▸ noise blanker ▸ overlap-save FFT
                                     ├─▶ spectrum / waterfall / signal detection ─▶ browsers (binary WS)
                                     └─▶ per-receiver bin extraction ▸ filter ▸ demod ▸ AGC/NR ─▶ audio (binary WS)
                                                                         ├─▶ DSD-FME / freedv_rx / direwolf (subprocess)
                                                                         ├─▶ jt9 / wsprd / js8 (once per UTC slot)
                                                                         └─▶ PSK31 / RTTY / ACARS / AIS (built in)
                     └─▶ raw IQ ─▶ readsb (ADS-B) / dumpvdl2 (VDL2) / dumphfdl (HFDL) while a monitor owns the radio
aiohttp server: REST API, WebSocket, Frequency Finder (RepeaterBook, RadioReference SOAP, FCC Area API), EiBi, gpsd, rigctl
```

Python 3 + NumPy/SciPy on the server; plain JavaScript (no build step) in the browser; Leaflet for maps. Everything the interface needs, fonts included, is served from the Pi, so it works with no internet. Maps and the online data sources do need internet.

Run the tests with `python3 tests/test_dsp.py`, `python3 tests/smoke_server.py`, `python3 tests/test_decoders.py` and `python3 tests/test_datamodes.py`. The data-mode test makes real APRS packets with Dire Wolf's `gen_packets`, FM-modulates them and checks the stations appear; makes an FT8 transmission with `ft8sim`, plays it through the receiver lined up with the real 15-second slot and checks `jt9` decodes it; decodes simulated JT65 and WSPR; and sends PSK31 and RTTY with tuning errors through the receiver. `python3 tests/test_airsea.py` sends real AIS bursts (the same framing AIS-catcher decodes) and ACARS blocks (checked with acarsdec) through the receiver, pipes DF17 squitters through readsb from the radio's raw IQ, checks dumpvdl2/dumphfdl run on stdin, and checks that monitors take the radio and give it back. `python3 tests/test_satcom.py` checks the Iridium and SatDump parsers, runs SatDump live on IQ streamed from the receiver (it must report the signal's SNR), and feeds gr-iridium's synthetic Iridium burst through iridium-extractor on stdin. The decoder test makes a real FreeDV 700D transmission, plays it through the receiver and checks it decodes; it also starts DSD-FME in every digital mode. The smoke test is end-to-end: it starts the server on the demo band and checks the spectrum, audio, receivers, Finder, band sweep and the DSD-FME decoder. GitHub Actions runs on every push. It runs the full Linux installer, decoder builds included, on Debian 12 arm64 (like Raspberry Pi OS 64-bit), Debian 13 and Ubuntu 24.04, with the decoder and data-mode tests on each. It also runs the DSD and end-to-end tests on Linux, the DSP tests on 32-bit ARM, and the full Windows installer.

## Roadmap

- Speech-to-text and translation of receiver audio (the audio tap is ready; the engine is undecided for the Pi 5)
- P25 / DMR trunk following, P25 Phase 2
- Spectrum-wide scan with automatic mode recognition
- DX cluster spots on the spectrum (from the KB3LZV Situation Board)

## Credits and licence

Signal Search is © KB3LZV and released under the **GNU GPL v3** (see `LICENSE`).

It builds on the following projects, used under their own licences:
- [SoapySDR](https://github.com/pothosware/SoapySDR)
- [DSD-FME](https://github.com/lwvmobile/dsd-fme)
- [codec2 / FreeDV](https://github.com/drowe67/codec2)
- [Dire Wolf](https://github.com/wb2osz/direwolf) (APRS)
- [readsb](https://github.com/wiedehopf/readsb) (ADS-B), [dumpvdl2](https://github.com/szpajder/dumpvdl2), [dumphfdl](https://github.com/szpajder/dumphfdl) and [libacars](https://github.com/szpajder/libacars)
- [SatDump](https://github.com/SatDump/SatDump) (Inmarsat STD-C / Aero), [gr-iridium](https://github.com/muccc/gr-iridium) and [iridium-toolkit](https://github.com/muccc/iridium-toolkit) (Iridium)
- The ACARS demodulator is a Python port of [acarsdec](https://github.com/TLeconte/acarsdec)'s
- [WSJT-X](https://wsjt.sourceforge.io/) (FT8, FT4, JT65, JT9, WSPR) and [JS8Call](http://js8call.com/) (JS8)
- PSK31 varicode and Baudot tables as used by [fldigi](https://www.w1hkj.org/)
- [Leaflet](https://leafletjs.com)
- Exo 2, Inter, JetBrains Mono and DSEG fonts (SIL OFL)
- [EiBi](http://www.eibispace.de) schedules
- [RepeaterBook](https://www.repeaterbook.com) and [RadioReference](https://www.radioreference.com) data
- © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors

Signal Warden name and badge © KB3LZV.

Project page: <https://kb3lzv.us>
