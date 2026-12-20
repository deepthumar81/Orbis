# Orbis

**Turn a spare Android phone into a burn-in-safe, zero-bloat USB desk companion for macOS — without destroying its battery.**

Orbis pairs an ultra-lightweight, zero-dependency macOS companion bridge with a decoupled pure-black (`#000000`) AMOLED desk interface over local USB (`adb reverse`), alongside reproducible Linux/Android kernel battery-bypass documentation for permanently mounted 12+ hr/day setups.

![Orbis Studio Telemetry running live on Moto G31 AMOLED](assets/orbis-studio-telemetry-live.png)

---

## Why Orbis?

Using an older Android phone mounted above a monitor (for example, as a high-quality USB webcam/mic alongside a permanent desk clock, calendar, and Mac telemetry display) creates two real hardware problems when plugged into a Mac for 12+ hours a day:

1. **Battery swelling & accelerated degradation** from sitting pinned at `100%` voltage continuously.
2. **AMOLED burn-in** from bright, static UI elements left glowing all day.

Orbis solves both cleanly:
- **True `0 mA` Battery Idle / Bypass (Optional, Rooted Android):** Uses kernel charging power-path control via ACC (`/proc/mtk_battery_cmd/current_cmd`) so the phone runs directly off USB power while holding the battery in the low-stress `45%–60%` range—**without ever disconnecting USB data**.
- **Works on Any Android Phone (No Root Needed for Core Companion):** The USB WebSocket bridge, Mac stats HUD, Now Playing strip, touch controls, normal month calendar, and Mac sleep/lock sync work on **both rooted and non-rooted Android 8/9+ phones**.
- **AMOLED Burn-In & Ambient Light Engine:** True `#000000` (`0.0` nit) background, hardware ambient light sensor (`Sensor.TYPE_LIGHT`, non-root) with smoothed OLED safety caps (`8%` dark floor → `42%` hard daylight cap), symmetric punch-hole safe margins, 60-second pixel drift, 30-minute automatic layout mirroring, and automatic screen-off whenever your Mac locks, sleeps displays (`CGDisplayIsAsleep`), or shuts down.
- **On-Demand Webcam Auto-Switch (`IriunWebcam` / Shared USB ADB):** Passively detects when your webcam app opens on macOS (zero camera/mic API access), switches the HUD phone to the webcam app while sharing USB ADB (`adb forward` + `adb reverse` simultaneously with phone Wi-Fi OFF), and returns straight back to Orbis when you quit.
- **Zero-Dependency DDC/CI Monitor Control & Multi-Device Touch Deck (`?mode=deck`):** Controls external DisplayPort/USB-C monitors (`IOAVService` I2C via `ctypes` — input switching `USB-C ↔ HDMI 1/2/DP`, brightness, volume/mute, color preset, standby) from a second USB-connected Android device (e.g., an unrooted IPS phone on your desk) with multi-device `adb -s <serial>` routing.
- **Hands-Free Mac Reboot & Shutdown Recovery:** Releases `FLAG_KEEP_SCREEN_ON` automatically if the Mac disconnects for >20s (so the phone sleeps overnight instead of staying lit), turns the screen off on clean `SIGTERM` shutdown, and auto-wakes over the lock screen (`setShowWhenLocked` + `setTurnScreenOn`) when your Mac boots back up.
- **Zero Interference & Ultra-Low Resource Footprint:** Pure Python 3 standard-library bridge (`~15 MB` RAM, `<0.3%` CPU, zero `pip` installs, zero `sudo`). **Never touches camera, microphone, audio-capture, or screen-recording APIs**—100% safe alongside Camo, Zoom, Meet, OBS, or screen recorders.
- **1-Command Stop & Removal:** `./scripts/stop.sh` and `./scripts/uninstall.sh` leave zero stray background processes or system modifications.

---

## System Architecture

```mermaid
flowchart LR
    subgraph Mac["macOS Host (Zero-Dependency Python 3)"]
        B["orbis_bridge.py<br/>127.0.0.1:8765 (HTTP + WebSocket)"]
        T["Passive Telemetry<br/>CPU · RAM · Net · Active App · Now Playing"]
        S["Sleep/Lock Watcher<br/>IOConsoleLocked + IOPMrootDomain"]
        A["Allowlisted Touch Actions<br/>Media · Volume · Display Sleep"]
        T --> B
        B --> A
        S -->|"adb keyevent 223 / 224"| USB
    end

    USB(("USB Cable<br/>adb reverse tcp:8765"))

    subgraph Phone["Mounted Android Device (AMOLED)"]
        UI["Decoupled Pure-Black UI<br/>Clock · Calendar · Mac HUD · Touch Deck"]
        BI["AMOLED Protection Engine<br/>Pixel Drift · Layout Mirror · Blackout"]
        K["Optional ACC Kernel Daemon (Root)<br/>0 mA Bypass @ 45%–60% · 42°C Guard"]
        UI --- BI
    end

    B <-->|"Local USB WebSocket<br/>(Zero Wi-Fi / LAN)"| USB
    USB <--> UI
```

---

## Verified Hardware Results (Moto G31 Reference Device)

Tested live on a rooted **Motorola Moto G31** (`mt6768` / Helio G85, Android 12, Kernel `4.19.191`, Visionox `RM692Cx` 6.43" FHD+ `1080×2400` AMOLED panel):

| Test Phase | `/proc/mtk_battery_cmd/current_cmd` | Battery Status | Battery Current | Battery Voltage | USB / ADB Link |
| :--- | :---: | :--- | :---: | :---: | :---: |
| **Normal USB Charging** | `0 0` | `Charging` | `+206.6 mA` | `4.154 V` | Connected |
| **Bypass Active (`t+4s`)** | `0 1` | `Discharging` | **`0.0 mA`** | `4.126 V` | Connected |
| **Bypass Settled (`t+7s`)** | `0 1` | `Discharging` | **`+2.2 mA`** | `4.125 V` | Connected |
| **Restored (`t+4s`)** | `0 0` | `Charging` | `+302.0 mA` | `4.195 V` | Connected |

- **Display Verification:** Confirmed Visionox `RM692Cx` AMOLED (`0.0` nit true black, `5–450` nit hardware luminance spline). Running `#000000` canvas at `15–40` nits (`3%–9%` backlight) keeps >90% of pixels powered off.
- See [docs/BUILD_LOG.md](docs/BUILD_LOG.md) and [docs/HARDWARE_BYPASS.md](docs/HARDWARE_BYPASS.md) for the full diagnostic trail (including why consumer monitor USB hubs reporting `ppps` often still keep 5V VBUS hardwired live).

---

## Quick Start

### Prerequisites
- macOS with **Python 3.9+** (no external packages required)
- `adb` (`brew install --cask android-platform-tools`)
- Android device connected over USB with **USB Debugging** enabled

### Build & Install the Native Android App (`Orbis.apk`, ~17 KB)
Requires JDK 17 and Android SDK command-line tools (`platforms;android-34` + `build-tools;34.0.0`, no Android Studio or Gradle needed):
```bash
./android-app/build-apk.sh --install
```
Works on **Android 8.0+ (API 26–34)** — both rooted and non-rooted phones — with true immersive fullscreen, landscape lock, keep-screen-on, and hardware AMOLED brightness control (`0.06` default, `0.01` in Dim/Call mode), requesting **only `INTERNET`** (cleartext restricted strictly to `127.0.0.1` / `localhost`).

### Run Orbis
```bash
# Start in foreground and launch Orbis automatically on the connected Android phone
./scripts/start.sh --open

# Or run in the background as a lightweight daemon
./scripts/start.sh --daemon --open
```

### Stop & Cleanly Uninstall
```bash
# Stop the background bridge and remove USB port forwarding
./scripts/stop.sh

# Optional: auto-start on macOS login (user LaunchAgent)
./scripts/install-launchd.sh

# Complete removal (unloads LaunchAgent, stops bridge, clears adb reverse)
./scripts/uninstall.sh
```

### Run on Kubuntu / Ubuntu Linux (Phase 1: Wired HUD + DDC/CI Monitor Control)
```bash
git clone https://github.com/deepthumar81/Orbis.git && cd Orbis
./scripts/linux/install-kubuntu.sh

# Clean removal at any time
./scripts/linux/uninstall-kubuntu.sh
```
Installs standard apt packages (`android-tools-adb`, `ddcutil`, `i2c-tools`, `playerctl`), configures non-root I2C access (`i2c-dev` + `i2c` group), and starts a lightweight `systemd --user` service (`orbis-bridge.service`). Switching your monitor KVM hub between Mac and Kubuntu flips the Studio Telemetry badge cleanly between **`● MAC`** and **`● KUBUNTU`**.

### Optional: Universal Now Playing Support
Orbis detects already-running **Spotify** and **Apple Music** out of the box with zero extra installs. For browser/YouTube media support, optionally install `nowplaying-cli` (`brew install nowplaying-cli`) and Orbis will use it automatically.

---

## Project Structure

```text
Orbis/
├── README.md
├── LICENSE
├── docs/
│   ├── BUILD_LOG.md            # Full chronological engineering log
│   ├── HARDWARE_BYPASS.md      # Rooted ACC 0 mA bypass + non-rooted options
│   └── LINKEDIN_AND_RESUME.md  # Portfolio write-up & resume notes
├── mac-agent/
│   ├── config.default.json     # Tunable intervals, port, multi-device & DDC settings
│   ├── ddc_controller.py       # Zero-dependency IOKit IOAVService DDC/CI controller
│   └── orbis_bridge.py         # Zero-dependency asyncio HTTP + WebSocket bridge
├── android-app/                # Zero-Gradle ~17 KB native Android app (API 26-34)
│   ├── AndroidManifest.xml     # INTERNET-only, sensorLandscape, loopback-only cleartext
│   ├── build-apk.sh            # Reproducible aapt2 + javac + d8 + zipalign + apksigner build
│   ├── res/                    # Pure-black theme, vector icon, network security config
│   └── src/dev/orbis/companion/MainActivity.java
├── ui/                         # Decoupled v0.1 starter AMOLED theme (easy to swap!)
│   ├── index.html
│   ├── style.css
│   ├── burnin.js               # Pixel-drift, layout-mirror & blackout engine
│   └── app.js                  # Live WebSocket client, calendar & touch actions
└── scripts/
    ├── start.sh                # Launch bridge + adb reverse
    ├── stop.sh                 # Stop bridge cleanly
    ├── install-launchd.sh      # Optional macOS login agent
    ├── uninstall.sh            # Complete clean removal
    └── setup-acc-bypass.sh     # Optional rooted Android ACC setup helper
```

---

## Roadmap
- [x] **Phase 0:** Hardware USB VBUS investigation (`uhubctl`), AMOLED panel verification, and `0 mA` kernel bypass proof via ACC
- [x] **Phase 1–2:** Zero-dependency macOS USB WebSocket bridge (`127.0.0.1:8765`), Mac sleep/lock sync, passive telemetry, allowlisted touch controls, and decoupled v0.1 starter UI
- [x] **Phase 3:** Studio Telemetry UI, capped ambient light sensor (`8%–42%`), reboot/sleep lifecycle, and shared USB ADB webcam auto-switch
- [x] **Phase 4:** Zero-dependency DDC/CI monitor control (`ddc_controller.py`), multi-device `adb -s` support, and `?mode=deck` touch controls (`Orbis.apk v0.2.1`)
- [ ] **Phase 5:** Optional read-only calendar event sync & LinkedIn/GitHub launch media

---

## Security & Privacy Design
- Binds strictly to **`127.0.0.1`** (never exposed on Wi-Fi/LAN).
- Incoming WebSocket touch commands are checked against a strict **action allowlist**—arbitrary shell execution is never accepted.
- Zero cloud services, zero analytics, zero camera/mic/screen-capture permissions requested.

## License
[MIT](LICENSE)
