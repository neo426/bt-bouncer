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
- **Built-In PipeWire DSP Equalizer (Easy + Parametric PEQ)** — since the original iFi GO blu has no companion EQ app, BT Bouncer runs a real-time, zero-dependency PipeWire `filter-chain` biquad DSP right before your DAC:
  - **Easy 10-Band Graphic EQ** (`31 Hz`–`16 kHz`) with quick `+Bass`, `-Sub`, and `+Air` tone nudges
  - **Full 10-Band Parametric EQ (PEQ)** with draggable frequency-response curve, `PK`/`LSC`/`HSC`/`HP`/`LP`/`NO` filters, Frequency/Gain/Q controls, **Auto-Preamp** anti-clipping headroom, custom presets, and **AutoEQ / Equalizer APO** import & export
  - **Instant A/B Bypass** (`EQ ON` / `BYPASSED`) plus curated presets (`iFi XBass+`, `KRK + Eris Room Tidy`, `Late Night`, `Vocal & Acoustic`, `Party Energy`)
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

## Preview / Demo Mode (No Bluetooth Hardware Needed)

Test the full UI, Host Lock auto-bouncer, and DAC switching anywhere:

```bash
python3 run.py --demo --port 8765
```
Default demo PIN: `1234`.
