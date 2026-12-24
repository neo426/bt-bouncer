# BT Bouncer — Linux Bluetooth & Hi-Fi DAC Takeover Hub

Take back control of your home sound system over Wi-Fi when guests dominate your Bluetooth audio.

Designed specifically for a **Linux PC Audio Hub → iFi GO blu (USB-C DAC or Bluetooth) → 4.4mm Balanced → KRK 10s Sub → PreSonus Eris Monitors** rig (with **HiBy R4** and **Linux laptop** support).

---

## How It Works

Instead of pairing guests directly to your **iFi GO blu** (which gives them an exclusive hardware Bluetooth lock), your **Linux PC** acts as the Bluetooth A2DP audio hub feeding your **iFi GO blu**:

```
Guest Phones (BT) ──┐
Your Phone (BT)  ───┼──► Linux PC (BlueZ + PipeWire + BT Bouncer) ──► iFi GO blu (USB-C DAC) ──► KRK 10s ──► PreSonus Eris
HiBy R4 (USB/BT) ───┘                         ▲
                                              │  Wi-Fi (PIN-protected remote)
                             Your Phone / HP Linux Laptop / HiBy R4
```

- **Zero external Python dependencies** — uses only Python 3 standard library + native Linux `bluetoothctl`, `pactl` (PipeWire/PulseAudio), and optional `playerctl`.
- **Host PIN Lock** — guests on your home Wi-Fi cannot unlock the console or bump you off.
- **Automatic DAC & VIP Protection** — your **iFi GO blu** (even if connected over Bluetooth) and any **VIP** devices (your phone, **HiBy R4**, HP laptop) are never disconnected by **Bump All Guests** or **Host Lock**.
- **Built-In Stereo PipeWire DSP & Sound Enhancements (iFi GO blu Studio)** — since the original iFi GO blu has no companion app, this runs a real-time, zero-dependency stereo PipeWire `filter-chain` DSP right ahead of your DAC:
  - **Sound Enhancements DSP Rack:** Digital **XBass+** (62 Hz shelf + 150 Hz cleanup), **XSpace Stereo Width / Headphone Crossfeed**, **Loudness Contour** (Fletcher-Munson), **Subsonic Rumble Filter** (protects KRK 10s + PreSonus Eris), and **L/R Balance**
  - **Live iFi GO blu Hardware Monitor:** Reads ALSA USB-C DAC sample rate/bit depth (`/proc/asound`) or BlueZ codec/battery + physical button & LED color reference
  - **Easy 10-Band Graphic EQ** (`31 Hz`–`16 kHz`) with quick `+Bass`, `-Sub`, and `+Air` tone nudges
  - **Full 10-Band Parametric EQ (PEQ)** with draggable frequency-response curve, `PK`/`LSC`/`HSC`/`HP`/`LP`/`NO` filters, Frequency/Gain/Q controls, **Auto-Preamp** anti-clipping headroom, custom presets, and **AutoEQ / Equalizer APO** import & export
  - **Instant A/B Bypass** (`EQ ON` / `BYPASSED`) plus curated presets (`iFi XBass+`, `KRK + Eris Room Tidy`, `Late Night`, `Vocal & Acoustic`, `Party Energy`)
- **Master Quality & Fake FLAC Analyzer:**
  - Drag-and-drop **FLAC, WAV, AIFF, ALAC, MP3, M4A, or OGG** files—or batch-scan your `~/Music` folder on Linux (`install ffmpeg` for FLAC/MP3/ALAC decoding; WAV works natively)
  - Renders a **Spek-style FFT Spectrogram** + frequency band energy meters from 20 Hz to >22.5 kHz
  - Catches **fake FLACs** (128k MP3 @ ~16 kHz, 192k @ ~18.5 kHz, 320k @ ~20 kHz brickwall shelves), **fake Hi-Res** (44.1 kHz CD upsampled to 96 kHz), **zero-padded 16-bit-in-24-bit** containers, plus Dynamic Range & clipping stats
- **Integrated Latverian TouchTunes Jukebox (`/jukebox`):**
  - Guests open `http://<hub-ip>:8765/jukebox` (or scan the on-screen Wi-Fi QR code) with **no Host PIN needed**—sandboxed so they can only browse your local lossless library (`~/Music`), queue songs in a strict fair **2-songs-per-turn round-robin hierarchy**, or submit missing-song requests to your Host inbox.
  - **Auto-watches `~/Music`** every 4 seconds so newly dropped tracks automatically fulfill pending guest requests and route straight through your PipeWire DSP (`bt_bouncer_eq_sink`) → **iFi GO blu**!
  - One-tap **Engage Latverian Party Mode** bumps & locks guests off Bluetooth while keeping the Wi-Fi TouchTunes Jukebox wide open. *(Also available standalone without BT Bouncer at [`neo426/doombox`](https://github.com/neo426/doombox)!)*
- **Standalone Linux Desktop App:**
  - Launch in a frameless native window with `./launch-app.sh` or add **iFi GO blu Studio** to your Linux app menu via `./scripts/install-desktop-app.sh`
- **One-Tap `TAKE OVER SPEAKERS`**:
  1. Closes the guest pairing window
  2. Disconnects (and optionally blocks) all connected guest devices
  3. Engages **Host Lock** (background watchdog auto-bounces any guest phone that tries to reconnect)
  4. Routes PipeWire/PulseAudio output to your preferred DAC (**iFi GO blu**) and unmutes
  5. Connects your preferred VIP Bluetooth source (optional) or resumes local playback on the Linux PC (`playerctl play`)

---

## Quick Start on Your Linux PC

### 1. Plug in your iFi GO blu
- **Recommended (original iFi GO blu):** Connect the iFi GO blu to your Linux PC via **USB-C** for lossless USB DAC mode straight into the 4.4mm balanced output (no double Bluetooth compression and no battery drain).
- **Alternative (GO blu Air / wireless):** Pair the iFi GO blu to the Linux PC over Bluetooth—BT Bouncer automatically detects it as a protected `DAC OUTPUT`.

### 2. Configure Linux PC as a Bluetooth Audio Receiver
Run the included setup script once on your Linux PC:

```bash
chmod +x scripts/setup-linux-hub.sh
./scripts/setup-linux-hub.sh --configure-bluez --name="Living Room Hi-Fi"
```

This sets BlueZ device class `0x200414` (Hi-Fi Loudspeaker / A2DP Sink) so phones see your Linux PC as a Bluetooth speaker and PipeWire automatically routes incoming Bluetooth audio to your default output (the iFi GO blu).

### 3. Launch BT Bouncer
```bash
python3 run.py --port 8765 --pin 2468
```

- Open the printed **Wi-Fi URL** (e.g. `http://192.168.1.42:8765`) from your **phone**, **HP Linux laptop**, or **HiBy R4** browser.
- On your phone or HiBy R4, tap **Add to Home Screen** to install it like a native remote app.

### 4. Optional: Auto-Start on Boot (`systemd`)
```bash
./scripts/setup-linux-hub.sh --service --port=8765
```

---

## Direct BLE Link (Qualcomm GAIA Auto-Probe)

The iFi GO blu (`LE-GO blu`) exposes a Qualcomm/CSR GAIA BLE service (`00001100-d102-11e1-9b23-00025b00a5a5`). You never need to type manual hex commands:

- **In the App (`iFi GO blu & FX` tab):** Click **Connect & Auto-Probe (Web Bluetooth)** in Chrome/Chromium, or click **Auto-Probe from Linux PC**.
- **From Linux Terminal (or a local coding agent on your PC):**
  ```bash
  python3 -m pip install --user bleak
  python3 scripts/probe-ifi-gaia.py --out ifi-gaia-report.json
  ```

---

## Windows 10/11 Support

- Run `.\scripts\setup-windows-hub.ps1` (in PowerShell as Administrator) to check Python/`ffmpeg`, open LAN firewall port `8765`, and link **Equalizer APO** (`C:\Program Files\EqualizerAPO\config\bt-bouncer-dsp.txt`).
- Double-click **`launch-windows.bat`** to start the hub and open **iFi GO blu Studio** in a standalone desktop window.

---

## Standalone Mobile Apps (Android APK & iOS IPA)

GitHub Actions automatically builds both native mobile apps on every push to `main` (**Actions → Build Desktop Tests, Android APK & iOS IPA → Artifacts**):

- **Android (`android/` → `iFi-GO-blu-Studio-android.apk`):**
  - Real **system-wide Android `DynamicsProcessing`** foreground DSP service (10-band EQ, Preamp, Digital XBass+, Loudness Contour, Subsonic Filter, Safety Limiter) across Spotify, Tidal, YouTube Music, and HiBy Music on Android 9+ (Pixel 10 Pro XL & HiBy R4).
  - On-device **Master Quality & Fake FLAC Analyzer** (`MediaCodec` + Radix-2 FFT + thermal spectrogram).
  - Built-in **BT Bouncer Wi-Fi Remote** tab + **iFi GO blu Guide**.
- **iOS (`ios/` → `iFi-GO-blu-Studio-ios-unsigned.ipa`):**
  - Built-in lossless FLAC/ALAC/WAV player powered by Apple **`AVAudioUnitEQ`** (10-band EQ + Digital XBass+/Loudness/Subsonic), on-device **`Accelerate/vDSP` Fake FLAC Analyzer**, and **BT Bouncer Wi-Fi Remote** (install via AltStore / SideStore / TrollStore; note that iOS sandboxes third-party apps from EQ'ing Spotify/Apple Music directly).

---

## Preview / Demo Mode (No Bluetooth Hardware Needed)

Test the full UI, Host Lock auto-bouncer, and DAC switching anywhere:

```bash
python3 run.py --demo --port 8765
```
Default demo PIN: `1234`.
