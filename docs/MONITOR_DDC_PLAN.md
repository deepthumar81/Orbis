# Monitor DDC/CI Control Plan (Acer Nitro XV275K P5 + Honor 7X Touch Deck)

> **Status:** Implemented & verified live (Dec 18, 2026) — `mac-agent/ddc_controller.py`, multi-device `orbis_bridge.py`, `Orbis.apk v0.2.1` (`--es mode deck`), and `?mode=deck` UI are all live.
> **Goal:** Replace all fragile physical buttons on the Acer Nitro XV275K P5 — especially **Input Switching (USB-C / DP Alt ↔ HDMI 1)** — with zero-dependency software DDC/CI controls inside Orbis, operated from the **Honor 7X touch deck (`?mode=deck`)**.

### Live 5-Second Auto-Revert Verification (Dec 18, 2026)
- `ddc_controller.py status` read live: `input: "USB-C" (0x10)`, `brightness: 26`, `contrast: 60`, `volume: 17`, `muted: false`, `preset: "6500K" (0x05)`.
- `ddc_controller.py test-input-revert --wait 5`:
  - `Before: (16, 1)` (`USB-C`)
  - `Sent VCP 0x60 = 0x11 (HDMI 1): ok=True` (switched cleanly)
  - `Reverted VCP 0x60 = 0x10 (USB-C): ok=True` → follow-up `status` after DP link retrain (~2s) confirmed `"available": true`, `"input": "USB-C"`, `XV275K P5: Online: Yes`. *(Note: 2-way USB-C ↔ HDMI 1 switching works via DDC/CI without touching the broken physical button; allow ~2–3s for DisplayPort Alt Mode link retrain after reverting back to USB-C.)*

---

## 1. Motivation

The physical exterior plastic buttons on the **Acer Nitro XV275K P5** are fragile; the exterior plastic on the input-switch button is already broken (hardware switch underneath still works), and the remaining buttons are at high risk of breaking with daily use.

Because the monitor is connected to the Mac over **USB-C (DisplayPort 1.4 Alt Mode)** and supports **MCCS 2.1 DDC/CI**, macOS can control input selection, brightness, contrast, audio volume/mute, color presets, and power/standby directly over the display cable — allowing the Honor 7X desk companion to replace the monitor's physical buttons completely.

---

## 2. Verified Hardware & System Specs

Probed live on Dec 17, 2026 via `system_profiler`, `ioreg`, and a read-only `IOAVService` I2C DDC/CI test:

| Property | Verified Value |
| :--- | :--- |
| **Monitor Model** | Acer Nitro **XV275K P5** (`ManufacturerID: ACR`, `ProductID: 3953`, Week 39 / 2025) |
| **Panel** | 27" (`60 × 34 cm`), 16:9, native `3840 × 2160` (4K), 10-bit color |
| **macOS Mode** | Scaled HiDPI (`2560 × 1440` UI, rendered `5120 × 2880`) @ `160 Hz` (VRR `48–160 Hz`) |
| **HDR / Luminance** | HDR10 (`PQ EOTF`), BT.2020 signalling, ~1,015 nits peak / ~910 nits frame avg (DisplayHDR 1000) |
| **Connection** | DisplayPort 1.4 over USB-C Alt Mode (`DFP Type: DP`, `SinkDeviceID: Dp1.4`) + USB2/USB3 passthrough |
| **Host Mac** | Apple M6 (`Mac18,5`), macOS `27.0` (`26A425`) |
| **IOKit DDC Service** | `DCPAVServiceProxy` with `"Location" = "External"` |
| **Existing Display Tool** | `MonitorControl.app` installed & running (confirmed DDC/CI is enabled in monitor OSD) |

---

## 3. Live DDC/CI Probe Results (Acer XV275K P5)

### Raw MCCS 2.1 Capabilities String (`0xF3`, 379 bytes)
```text
(prot(monitor)type(lcd)model(XV275K P5)cmds(01 02 03 07 0C E3 F3)vcp(02 04 05 08 0B 0C 10 12 14(05 06 08 0B) 16 18 1A 52 54(00 01) 59 5A 5B 5C 5D 5E 60( 11 12 0F 10) 62 9B 9C 9D 9E 9F A0 AC AE B6 C0 C6 C8 C9 CC(01 02 03 04 05 06 08 09 0A 0C 0D 0E 14 16 1E)D6(01 04 05) DF E3 E5 E7(00 01 02 03 ) E8(00 01 02 03 ) E0(00 04 05 06) E1(00 01 02) )mswhql(1)asset_eep(32)mccs_ver(2.1))
```

### Verified VCP Feature Map

| VCP Code | Feature | Verified Live Read | Supported Values |
| :---: | :--- | :--- | :--- |
| **`0x60`** | **Input Source** | `0x0010` (`16`) — **confirmed USB-C (DP Alt)** | **`0x10`** = USB-C (DP Alt)<br>**`0x11`** = HDMI 1<br>**`0x12`** = HDMI 2<br>**`0x0F`** = DisplayPort |
| **`0x10`** | **Brightness** | `25` / `100` | `0–100` |
| **`0x12`** | **Contrast** | `60` / `100` | `0–100` |
| **`0x14`** | **Color Preset** | `0x05` | `0x05` (6500K), `0x06` (7500K), `0x08` (9300K), `0x0B` (User) |
| **`0x62`** | **Audio Volume** | `17` / `100` | `0–100` |
| **`0x8D`** | **Audio Mute** | `2` (unmuted) | `1` (Mute), `2` (Unmute) |
| **`0xD6`** | **Power Mode** | `0x01` (On) | `0x01` (On), `0x04` (Standby/Off), `0x05` (Power Off) |
| **`0xDF`** | **VCP Version** | `0x0201` (MCCS 2.1) | Read-only |
| **`0xDC`** | Display Mode | Unsupported | Use Acer vendor codes below if needed |
| **`0xE0` / `0xE1` / `0xE7` / `0xE8`** | Acer Vendor-Specific | Not probed yet | `E0(00 04 05 06)`, `E1(00 01 02)`, `E7(00 01 02 03)`, `E8(00 01 02 03)` — likely picture modes, overdrive, blue light, or HDR/dimming |

---

## 4. Architecture Inside Orbis

### 4.1 Zero-Dependency Python DDC Module (`mac-agent/ddc_controller.py`)
Keep Orbis 100% pure Python standard library (zero `pip`, zero Homebrew `m1ddc` binary required), matching how `orbis_bridge.py` already calls `CoreGraphics` via `ctypes`:

- Load `IOKit.framework` and `CoreFoundation.framework` via `ctypes.CDLL`.
- Match `DCPAVServiceProxy` in IORegistry where `"Location" == "External"` and open via `IOAVServiceCreateWithService(kCFAllocatorDefault, service)`.
- I2C DDC/CI transport (`chipAddress = 0x37`, write `dataAddress = 0x51`, read `offset = 0x00`):
  - **Get VCP (`0x01`)**: `[0x82, 0x01, code, chk]` where `chk = 0x6E ^ 0x51 ^ 0x82 ^ 0x01 ^ code`; sleep ~60 ms; read 12 bytes (`recv[2] == 0x02`, `recv[4] == code`, `max = (recv[6]<<8)|recv[7]`, `cur = (recv[8]<<8)|recv[9]`).
  - **Set VCP (`0x03`)**: `[0x84, 0x03, code, (val >> 8) & 0xFF, val & 0xFF, chk]` where `chk = 0x6E ^ 0x51 ^ 0x84 ^ 0x03 ^ code ^ hi ^ lo`; retry up to 3× with ~50–60 ms spacing.
- **I2C Bus Hygiene (important with `MonitorControl.app` running):**
  - Wrap DDC read/write calls in an `asyncio.Lock` and run blocking I2C I/O in `asyncio.to_thread(...)` so the WebSocket loop never stalls.
  - Do **not** poll DDC every 2 seconds in `collect_snapshot()`. Only query VCP values on startup, after a monitor action, or on a slow ~30 s cache so Orbis never contends with `MonitorControl.app` on the I2C bus.

### 4.2 Bridge Actions & Config (`mac-agent/config.default.json` & `mac-agent/orbis_bridge.py`)
Add explicit allowlisted actions (no arbitrary shell or arbitrary VCP writes):

- **Input Switching (Primary Goal):**
  - `monitor_input_usbc` → `VCP 0x60 = 0x10`
  - `monitor_input_hdmi1` → `VCP 0x60 = 0x11`
  - `monitor_input_hdmi2` → `VCP 0x60 = 0x12`
  - `monitor_input_dp` → `VCP 0x60 = 0x0F`
  - `monitor_input_toggle` → Reads `0x60`; if `0x10` sends `0x11`, else sends `0x10`
- **Button Replacements (Secondary):**
  - `monitor_brightness_up` / `monitor_brightness_down` (`VCP 0x10`, ±10 clamped `0..100`)
  - `monitor_contrast_up` / `monitor_contrast_down` (`VCP 0x12`, ±5 clamped `0..100`)
  - `monitor_volume_up` / `monitor_volume_down` / `monitor_mute` (`VCP 0x62` / `0x8D`)
  - `monitor_preset_cycle` (`VCP 0x14` cycling `0x05 → 0x06 → 0x08 → 0x0B`)
  - `monitor_standby` (`VCP 0xD6 = 0x04`)
- Optionally add a small `"monitor": {"input": "USB-C", "brightness": 25}` block to WebSocket telemetry so the Honor 7X deck highlights the active input button.

### 4.3 Honor 7X Touch Deck UI (`ui/index.html`, `ui/style.css`, `ui/app.js`)
- Keep the **Moto G31** default view clean and burn-in-safe (no extra clutter on the above-monitor HUD).
- Expand **`?mode=deck`** (Honor 7X close-up touch deck) with a dedicated **Monitor Controls** button group alongside existing media/volume controls:
  - Large input buttons: **`USB-C`**, **`HDMI 1`** (plus compact `HDMI 2` / `DP` if needed)
  - Brightness **`BRT -`** / **`BRT +`** and Power **`STANDBY`**
  - Visual active-state highlight and instant WebSocket `ack` feedback on button tap.

### 4.4 Multi-Device USB ADB Support (Moto G31 + Honor 7X Together)
Currently `orbis_bridge.py` runs bare `adb` commands assuming a single attached Android device. Once both phones are connected via USB simultaneously:
- Parse all attached device serials from `adb devices`.
- Add optional device role mapping in `config.local.json` (e.g., `hud_serial` for Moto G31, `deck_serial` for Honor 7X).
- Run `adb -s <serial> reverse tcp:8765 tcp:8765` for **every** connected phone.
- Scope webcam auto-switch (`IriunWebcam`) and ACC/AMOLED sleep-sync strictly to the `hud_serial` (or configurable per device), and auto-launch `?mode=deck` on the `deck_serial`.

---

## 5. Hardware Verification Checklist (When Cables Arrive)

Before finalizing the UI and shortcuts, run these quick live checks:

1. **Safe 2-Way Input Switch Test (USB-C → HDMI 1 → USB-C):**
   - Run a small auto-reverting script from the Mac: send `VCP 0x60 = 0x11` (HDMI 1), wait 5 seconds, then automatically send `VCP 0x60 = 0x10` (USB-C).
   - **If it switches back automatically:** The Acer XV275K P5 keeps USB-C DP AUX / DDC awake while displaying HDMI 1 → the Honor 7X gives full 2-way switching regardless of what is plugged into HDMI 1 (PC, console, media box).
   - **If it stays on HDMI 1:** Switching *to* HDMI 1 still works from the Honor 7X; for switching *back*, either use monitor Auto Source (sleep the HDMI 1 device) or run a lightweight DDC switcher on the HDMI 1 host (if it's a Windows/Linux/Mac machine).
2. **USB Cabling Topology:**
   - Connect the **Honor 7X directly to the Mac** (or a Mac-attached USB hub) rather than the Acer monitor's built-in USB hub, so switching away from USB-C never drops the Honor 7X's `adb` connection.
3. **Optional Vendor VCP Mapping:**
   - If you also want HDR, Overdrive, or Picture Mode buttons on the Honor 7X, read `0xE0`, `0xE1`, `0xE7`, `0xE8` before and after toggling each OSD setting once to record their exact values.
4. **Build Order in Orbis Chat:**
   1. Run the 5-second auto-revert DDC switch test.
   2. Implement `mac-agent/ddc_controller.py` + wire actions into `orbis_bridge.py` and `config.default.json`.
   3. Add multi-device `adb -s <serial>` handling for Moto G31 + Honor 7X.
   4. Expand `?mode=deck` UI for the Honor 7X with monitor input/brightness/standby tiles.
