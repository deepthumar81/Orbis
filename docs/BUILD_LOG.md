# Orbis — Engineering Build Log

A chronological engineering record of hardware tests, dead ends, root-cause fixes, and architectural choices while building **Orbis**.

---

## Phase 0 — Hardware Power & Display Investigation

### 1. Problem Statement
Goal: Permanently mount a spare Android smartphone above a desktop monitor to act as:
1. A low-latency USB webcam & microphone (via Camo).
2. A 12+ hr/day desk clock, calendar, Mac telemetry HUD, and touch-action companion.

Key hardware constraints:
- **Battery safety:** Keeping a Li-ion/Li-poly battery pinned at `100%` for 12+ hours daily accelerates voltage stress and swelling.
- **USB data continuity:** External 5V power switches (smart plugs, relays, `uhubctl`) cut VBUS, which drops USB data enumeration—unusable while a USB webcam is active.
- **AMOLED longevity:** Static bright UI on an OLED display causes permanent burn-in.

---

### 2. Testing External USB Power Switching (`uhubctl`)
Inspected available USB hubs on an Apple Silicon Mac mini via `uhubctl`:
- Monitor built-in KVM hub: `05e3:0610 GenesysLogic USB2.1 Hub` (advertised `ppps`, 4 ports).
- Secondary external hub attached to monitor Port 3: `214b:7250 USB2.0 HUB` (`ganged` — no per-port switching).
- Mac mini built-in hubs: `05ac:800f` (USB 2.0) and `05ac:8010` (USB 3.1).

**Live VBUS Cutoff Experiment (Monitor Hub `05e3:0610`):**
- Turned off all three unused monitor ports (`1, 2, 4`) via `uhubctl -l 0-1 -p 1,2,4 -a off` while leaving the keyboard/mouse hub on Port 3 untouched.
- Confirmed `uhubctl` reported `0000 off` on Ports 1, 2, and 4.
- **Finding:** The connected phone switched to **"Charging slowly"** (500 mA USB fallback) instead of stopping charging.
- **Conclusion:** Although the GenesysLogic `05e3:0610` controller advertises `ppps` in its USB descriptor, the monitor PCB omits the physical VBUS MOSFET switch—`uhubctl` only disables USB data signaling while 5V remains hardwired live.

---

### 3. Pivoting to Rooted Kernel Power-Path Control (Moto G31)
Identified a rooted **Motorola Moto G31** (`mt6768` / MediaTek Helio G85, Android 12, Kernel `4.19.191`, Magisk `30.7`, battery health `GOOD` with only 19 charge cycles).

#### Display Hardware Verification (`/sys/class/graphics/fb0` & `dumpsys display`)
- **Panel:** `mipi_mot_vid_visionox_rm692cx_gt9885_fhd_643`
- **Supplier / IC:** `visionox_rm692cx` — Visionox 6.43" FHD+ (`1080×2400`, 60 Hz) **AMOLED** with Raydium `RM692Cx` driver IC.
- **Luminance calibration (`DisplayDeviceConfig`):** `0.0` nits (off) → `5` nits (`0.8%`) → `16` nits (`3.1%`) → `40` nits (`9.1%`) → `450` nits max (`500` nits HBM, `hbm=0`).
- **Implication:** True `#000000` pixels draw `0.0` nits (zero wear/heat). Running UI text at `15–40` nits (`3%–9%` backlight) with pixel drift, layout mirroring, and Mac sleep sync keeps panel wear negligible.

#### Kernel Charging Switch Discovery
Read-only root inspection uncovered three hardware charging interfaces:
1. `/proc/mtk_battery_cmd/current_cmd` (default `0 0`) and `/proc/mtk_battery_cmd/en_power_path` (`1`)
2. `/sys/devices/platform/moto_chg_tcmd/` (`force_chg_auto_enable`, `force_chg_usb_suspend`, `force_chg_ibatt`, `force_chg_iusb`)
3. `/sys/devices/platform/charger/` (`chg1_current`, `input_current`, `force_demo_mode`, `sc_tuisoc=80`)

#### Live Reversible Bypass Proof (`/proc/mtk_battery_cmd/current_cmd`)
Ran an atomic, `trap`-protected 11-second test toggling `0 1` and restoring `0 0`:

| Stage | `current_cmd` | `status` | `current_now` | `voltage_now` | ADB Link |
| :--- | :---: | :--- | :---: | :---: | :---: |
| Before | `0 0` | `Charging` | `+206.6 mA` | `4.154 V` | Active |
| During (`t+4s`) | `0 1` | `Discharging` | **`0.0 mA`** | `4.126 V` | Active |
| During (`t+7s`) | `0 1` | `Discharging` | **`+2.2 mA`** | `4.125 V` | Active |
| After Restore (`t+4s`) | `0 0` | `Charging` | `+302.0 mA` | `4.195 V` | Active |

**Result:** Confirmed **true hardware battery idle/bypass mode** (`~0 mA` battery current) while USB data stayed uninterrupted.

---

### 4. ACC Installation & Root-Cause Fix of `flock` Deadlock
Installed official **VR-25 ACC `v2023.10.16` (`202310160`)** via `magisk --install-module`.

**Bug Encountered:**
Running `acc -t` hung indefinitely inside `release-lock.sh` at `flock 0`.

**Root Cause Analysis:**
- On first startup while plugged in, `dischargePolarity` in `config.txt` was unset (`""`).
- `accd.sh` entered `set_dp()`, which spawns two nested subshells waiting for an unplug event to auto-detect discharge polarity.
- Both nested subshells inherited file descriptor `4` pointing to `/dev/.vr25/acc/acc.lock`.
- When `release-lock.sh` killed only the top-level PID recorded in `acc.lock`, the orphaned subshells kept holding the lock indefinitely.

**Fix:**
- Because live telemetry already proved positive current during charging (`+206 mA` to `+344 mA`), discharge polarity is definitively `-`.
- Stopped the orphaned subshells, configured ACC with explicit `discharge_polarity=-`, and pinned the verified switch with `--`:
  ```sh
  acc -s discharge_polarity=- \
         s="/proc/mtk_battery_cmd/current_cmd 0::0 0::1 --" \
         pbim=true pc=60 rc=45 sc=5 mt=42 rt=38
  ```
- **Verification:** `acc -D restart` completed cleanly with zero lock hang; live battery held at **`0 mA`** (`current_cmd: 0 1`) at `79%` (> `60%` pause threshold) with USB/ADB active.

---

## Phase 1 & Phase 2 — Orbis v0.1 Architecture & Core Implementation

### Key Design Decisions
1. **Local USB Transport (`adb reverse tcp:8765 tcp:8765`):**
   - Zero Wi-Fi latency/reliability issues, zero LAN exposure (`127.0.0.1` only), works offline.
2. **Zero-Dependency Python 3 Standard Library Bridge (`mac-agent/orbis_bridge.py`):**
   - No `pip install`, no Electron/Node bloat, no `sudo`.
   - Implements lightweight `asyncio` HTTP static serving + native RFC 6455 WebSockets.
   - **Zero interference guarantee:** Never opens camera, microphone, audio-capture, or screen-capture APIs—100% safe alongside Camo, Zoom, OBS, and screen recorders.
3. **Apple Silicon & Intel macOS Telemetry Without Permission Popups:**
   - Lock/sleep detection via `ioreg -n Root -d1 -a` (`IOConsoleLocked`) and `ioreg -r -c IOPMrootDomain -d1` (`CurrentPowerState`), avoiding deprecated Intel-only `IODisplayWrangler`.
   - Memory parsed dynamically using `vm_stat` page size (`16384` on Apple Silicon, `4096` on Intel) + `sysctl -n hw.memsize`.
   - Network RX/TX rates from `netstat -ibn` `<Link#` counters on `en*` interfaces.
   - Active app from `lsappinfo`; Now Playing from optional `nowplaying-cli` or passive check of already-running Spotify/Music (never launches closed apps).
   - Phone battery telemetry via non-root `adb shell dumpsys battery` so **unrooted phones (e.g., Android 9 Honor 7X)** get full core features too.
4. **Decoupled UI Layer (`ui/`):**
   - v0.1 ships a minimal pure-black `#000000` starter theme with clock, normal month calendar, Mac CPU/RAM/Net HUD, Now Playing, allowlisted touch buttons, and the `burnin.js` protection engine (60s pixel drift, 30m layout mirror, tap-to-blackout).
   - Separating `mac-agent/` from `ui/` allows complete visual redesigns in Phase 3 without touching backend or transport logic.

---

## Phase 2.5 — Zero-Gradle 17 KB Native Android App (`android-app/`)

### Bugs Found & Fixed During Live Device Testing
1. **macOS Bash 3.2 empty-array bug in `scripts/start.sh`:** Under `set -u`, expanding `"${EXTRA_ARGS[@]}"` when no optional flags were passed threw `EXTRA_ARGS[@]: unbound variable` on stock macOS Bash 3.2. Fixed using `${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}`.
2. **Default Android browser interception:** Opening `http://127.0.0.1:8765` via generic `ACTION_VIEW` routed into third-party browsers (such as Opera) whose proxy/HTTPS-upgrade behavior breaks loopback URLs and displays browser chrome.
3. **`dumpsys battery` regex multiline bug:** Added `re.MULTILINE` in `MacTelemetry.read_phone_battery()` so `level:`, `temperature:`, and `status:` parse cleanly alongside `batteryCurrent` (`3.8 mA` / `BYPASS`) without root.

### Native App Implementation (`dev.orbis.companion`)
- Built directly with official Android SDK CLI tools (`aapt2` → `javac --release 8` → `d8` → `zipalign` → `apksigner`) via `android-app/build-apk.sh` — **zero Gradle daemon, zero Maven downloads, 17 KB signed APK**, targeting **API 26–34** (Android 8.0 through 14, covering both rooted Moto G31 and unrooted Android 9 devices).
- **Hardware controls verified live on Moto G31:**
  - `mCurrentFocus`: `dev.orbis.companion/dev.orbis.companion.MainActivity`
  - `mAppliedScreenBrightnessOverride=true`, `Display Brightness=0.06` (~25 nits on Visionox `RM692Cx` AMOLED; drops to `0.01` ~5 nits in Dim/Call mode via `OrbisNative.setBrightness()`).
  - Live USB WebSocket connection confirmed (`WebSocket client connected (total=1)`).
  - Security: requests only `android.permission.INTERNET` with `network_security_config.xml` permitting cleartext strictly for `127.0.0.1` and `localhost`.

---

## Phase 3 — Studio Telemetry UI, Ambient Light Caps, Reboot Safety & Camo Auto-Switch (v0.2.0)

### Real-World Practicality Fixes Implemented
1. **Hardware Ambient Light Sensor with OLED Safety Caps (`MainActivity.java`):**
   - Verified Moto G31 hardware lux sensor (`MN78911DKDN Light`, `Sensor.TYPE_LIGHT`, works without root on Android 8+).
   - Implemented an EMA-smoothed (`alpha=0.25`) brightness curve with `±0.015` deadband hysteresis and hard OLED safety caps: `0.08` floor (~35 nits dark room) → `0.28` indoor lit desk → **`0.42` hard daylight cap** (~180 nits max, preventing high-wear 300–500 nit operation).
   - Calibrated directly against real desk readings (`LUX 8` → `15%` brightness override applied cleanly).
2. **Mac Shutdown / Reboot / Display-Sleep Lifecycle:**
   - Added passive CoreGraphics external display-sleep detection (`CGDisplayIsAsleep(CGMainDisplayID())` via `ctypes`, ~0.1ms, zero permissions) alongside `IOConsoleLocked` and `IOPMrootDomain`.
   - Added dynamic `FLAG_KEEP_SCREEN_ON`: cleared automatically if WebSocket disconnects for >20s so the phone sleeps naturally after Mac shutdown/unplug instead of glowing overnight.
   - Added `SIGTERM` screen-off hook in `orbis_bridge.py` + `setShowWhenLocked(true)` / `setTurnScreenOn(true)` in `MainActivity.java` + `auto_launch_on_connect` so Mac reboot/login wakes the phone hands-free back into Orbis.
3. **Passive Camo Studio Auto-Switch & Exclusive USB Interface Handoff (`USBKit.framework` vs. `adb`):**
   - **Root cause found during live Camo testing:** Camo Studio on macOS uses `USBKit.framework` to claim an exclusive lock on the Android device's USB ADB bulk interface. While macOS's `adb fork-server` stays running (or is polled for battery/reverse), `USBKit.framework` cannot claim the device and Camo Studio does not detect the phone over USB.
   - **Fix:** When `pgrep -x "Camo Studio"` detects Camo Studio opening (zero camera/mic APIs touched), `orbis_bridge.py` launches `com.reincubate.camo/.connection.ui.ConnectionUi`, immediately executes `adb kill-server` to release macOS's exclusive USB ADB interface lock, and pauses **all** `adb` calls (`ensure_adb_reverse`, `read_phone_battery`, `sync_phone_screen`) for the duration of the Camo session. When Camo Studio quits, Orbis waits 2s for `USBKit` to release USB, reclaims ADB automatically, restores `adb reverse`, and relaunches Orbis.
4. **Studio Telemetry Monitor-Distance UI & Visual Verification:**
   - Removed tiny touch buttons from default monitor mode (preserved under `?mode=deck` for close-up secondary touch-deck devices).
   - Enforced symmetric `54px` horizontal safe margins (`max(54px, env(safe-area-inset-left/right))`) to clear the `100 px` (`38 CSS px`) center punch-hole in both landscape rotations and after 30-minute layout mirroring.
   - Visually verified via lossless `2400×1080` device screenshot (`assets/orbis-studio-telemetry-live.png`), confirming `BAT 77% BYPASS · 0 mA · 28.2°C`, `LUX 8 · BRT 15%`, crisp circular today highlight, and full cutout clearance.

---

## Phase 4 — Direct USB-C Webcam Stability, DDC/CI Monitor Control & Multi-Device Deck (v0.2.1 / v0.3)

### 1. Eliminating Webcam USB Drops (Camo AOA vs. Iriun ADB + Direct Port)
- **Camo Studio forensic finding:** Camo Studio on macOS only supports Android via AOA (`AndroidAOAUSBDeviceConnection`) and logs `ADB device (...), refusing to put into AOA mode` whenever USB Debugging is ON, while dropping packets through USB hubs (`WARNING: USB hub detected`).
- **Iriun Webcam (`2.9.1`) over shared ADB:** Switched webcam stack to Iriun Webcam (`com.jacksoftw.webcam` + macOS Camera Extension + `Iriun Mic #0`), sharing its bundled `adb 34.0.5` binary on port `5037` so both `adb forward` (Iriun `4600→4697`, `4699→4699`) and `adb reverse` (Orbis `8765→8765`) run over one USB cable without Wi-Fi.
- **Monitor hub bottleneck resolved:** Even Iriun stalled after ~10s through the monitor's built-in `05e3:0610` hub; moving the Moto G31 directly to a Mac mini USB-C port resolved drops completely (15s continuous live stream, `adb forward` stable, ACC bypass holding **`-2.2 mA` at `28.6°C`**).

### 2. Zero-Dependency DDC/CI Monitor Controller (`mac-agent/ddc_controller.py`)
- Built pure-Python `ctypes` wrapper around macOS `IOKit.framework` (`DCPAVServiceProxy` → `IOAVServiceCreateWithService` / `IOAVServiceWriteI2C` / `IOAVServiceReadI2C`) with `threading.Lock` + 30s state cache (`asyncio.Lock` + `asyncio.to_thread` in `orbis_bridge.py`) to avoid I2C contention with `MonitorControl.app`.
- Verified live against Acer Nitro XV275K P5 (`VCP 0x60=0x10 USB-C`, `0x10 Brightness=26`, `0x12 Contrast=60`, `0x62 Volume=17`, `0x14 Preset=6500K`), plus safe 5-second `test-input-revert` (`USB-C → HDMI 1 → USB-C` auto-recovery confirmed).

### 3. Multi-Device USB ADB & Honor 7X Touch Deck (`?mode=deck`)
- Upgraded `orbis_bridge.py`, `scripts/start.sh`, and `scripts/stop.sh` to enumerate all authorized `adb devices` serials and maintain `adb -s <serial> reverse tcp:8765` per device (`hud_serial` for Moto G31 HUD + Iriun auto-switch; `deck_serial` for Honor 7X `?mode=deck` launch).
- Upgraded `Orbis.apk` to `v0.2.1` (`versionCode="3"`) with `--es mode deck` intent routing (`onCreate` + `onNewIntent`), and expanded `ui/` `?mode=deck` with large-tile Monitor DDC/CI controls (`USB-C`, `HDMI 1`, `HDMI 2`, `DP`, `BRT −/+`, `MON MUTE`, `STANDBY`, `PRESET`) and an unrooted battery plug/unplug reminder. Verified both HUD (`assets/orbis-studio-telemetry-live.png`) and Deck (`assets/orbis-deck-live.png`) via live device screenshots.

---

## Phase 5 — Native macOS `Orbis.app` Bundle, Brightness Calibration & Standalone Clock Fixes (v0.8.0)

### 1. Native macOS App Bundle (`~/Applications/Orbis.app`)
- **Root cause:** Launching bare `python3 .../orbis_bridge.py` via `launchd` caused macOS Sequoia TCC prompts (`Local Network`, `Removable Volume`) and Login Items to display generic `Python` / `python3.14` instead of **Orbis**.
- **Fix:** Added a minimal C launcher (`mac-agent/launcher/orbis_launcher.c`) embedding `libpython` in-process via `Py_BytesMain` and packaged it into an ad-hoc signed `LSUIElement` bundle (`CFBundleIdentifier=dev.orbis.bridge`, `Orbis.icns`, `NSLocalNetworkUsageDescription`) via `scripts/build-mac-app.sh`. Updated `scripts/install-launchd.sh` to launch `Orbis.app/Contents/MacOS/Orbis` with `AssociatedBundleIdentifiers = ["dev.orbis.bridge"]`, and updated `scripts/uninstall.sh` to remove `Orbis.app`.

### 2. Time-Aware Brightness Calibration & Chessboard Compensation
- **Root cause:** In its monitor-mounted position, the Moto G31 `MN78911DKDN Light` sensor reads `0.00 lux` continuously even in daylight. The old `0.08` floor combined with 50% Chessboard OLED dimming cut effective brightness to `~0.04` (~15 nits).
- **Fix:** Added configurable `day_min_brightness` (`0.24` default) and `night_min_brightness` (`0.12` default) in `orbis_bridge.py`, `/editor`, and `MainActivity.java` (`Orbis.apk` v0.4.2, `versionCode="8"`), plus automatic Chessboard compensation (`+0.06` daytime / `+0.03` nighttime, capped at `0.42`). Verified live `mScreenBrightness=0.30` during daytime with Chessboard ON.

### 3. Reliable Standalone Fallback & Daytime/Night Clock Fixes
- **Root cause (Stuck on Mac Telemetry):** `ui/app.js` `onDisconnected()` reset `wsDisconnectedAt = Date.now()` on every 3-second reconnect failure, preventing `OFFLINE_FALLBACK_MS` (`10s`) from ever elapsing when the Mac shut down and the monitor switched to Linux.
- **Root cause (Screen Turning Off After 10m):** `MainActivity.java` P3b dark-room auto-sleep triggered whenever `rawLux < 0.5` for 10 min—even in broad daylight or during the evening clock (`20:00–24:00`) because the mounted sensor reported `0.00 lux`. Once asleep, `onPause()` unregistered the light sensor, keeping the screen off.
- **Fix:** Preserved `wsDisconnectedAt` across failed reconnect retries (and auto-returned to Page 0 on fallback), added `dark_sleep_enabled` (default `false`, strictly gated to `isWithinNightWindow()` when opted in), treated uninitialized `-1` lux as dark inside the night window for Red Night Mode, and restored mapped brightness whenever waking from sleep.
- **Live verification (Moto G31):** Confirmed `duo_telemetry` (`0.30` brightness) → simulated Mac off (`launchctl bootout` + `adb reverse --remove`) → automatic switch to `duo_perimeter` + Monday-first Calendar after >10s with `mScreenState=ON` & `KEEP_SCREEN_ON` → automatic recovery back to live `duo_telemetry` when `Orbis.app` restarted.

---

## Phase 6 — Kubuntu Linux Support & `● MAC` / `● KUBUNTU` Host Indicator (v0.9.0)

### 1. Cross-Platform Linux Backend (Zero Forked Codebase)
- **`mac-agent/ddc_controller.py`:** Added `_LinuxDDC` wrapping standard `ddcutil` with cached `--bus N` detection (never blindly probes raw motherboard/SMBus `/dev/i2c-*` buses). Preserves the exact same `DDCController` VCP allowlist, bounds checks, and 500 ms / 2s / 3s EEPROM write cooldowns as macOS IOKit.
- **`mac-agent/linux_telemetry.py`:** Direct `/proc/stat`, `/proc/meminfo`, and `/proc/net/dev` readers (zero subprocess overhead), plus `playerctl` (MPRIS), `xdotool`, KDE `org.freedesktop.ScreenSaver` D-Bus / `loginctl` `LockedHint`, and X11 `xset q` DPMS detection.
- **`mac-agent/linux_actions.py`:** PipeWire `wpctl` (`pactl` fallback) volume/mute, `playerctl` media controls, `kscreen-doctor --dpms off` (`xset` fallback) display sleep, `spectacle`, KDE Overview, and `xdg-open`.
- **`mac-agent/orbis_bridge.py`:** Guarded macOS-only imports (`mac_hid`, `usb_aoa_reset`, `CoreGraphics`) and added `detect_host_info()` emitting `"host": {"os": "macos"|"linux", "label": "MAC"|"KUBUNTU"|"LINUX"}` (with optional `host_label` override in `config.local.json`) across `hello` and `telemetry`.

### 2. Host Indicator (`● MAC` / `● KUBUNTU`) & Kubuntu Service Scripts
- **UI (`ui/index.html`, `ui/style.css`, `ui/app.js`):** Added compact **`● MAC`** (amber) / **`● KUBUNTU`** (cyan) pill **strictly on Studio Telemetry** (`face-duo-telemetry`), keeping pure clock faces uncluttered. Dynamically updates the Monitor DDC/CI page title (`MONITOR DDC/CI · MAC` ↔ `KUBUNTU`) and sleep button label/confirm text; turns monochrome red in Night Mode and hides cleanly offline. Rebuilt `Orbis.apk` **v0.4.3** (`versionCode="9"`).
- **Installer/Uninstaller:** Added `scripts/linux/install-kubuntu.sh` (installs `android-tools-adb`, `ddcutil`, `i2c-tools`, `playerctl`, sets up `i2c-dev` + `45-orbis-i2c.rules`, enables `orbis-bridge.service` user unit) and `scripts/linux/uninstall-kubuntu.sh`.
- **Verification:** `19/19` unit tests passed (`tests/test_linux_support.py` + all existing suites), `py_compile`, `bash -n`, ES2018 check clean. Visually verified live `● MAC` pill on `duo_telemetry` and clean uncluttered `duo_perimeter` on Moto G31.
