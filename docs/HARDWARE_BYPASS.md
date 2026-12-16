# Hardware Battery Bypass & Display Longevity Guide

Orbis's core Mac companion works on **any Android 8/9+ device without root**. For permanently mounted 12+ hr/day setups, this guide covers how to protect both the battery and OLED screen.

---

## 1. Rooted Android: True `0 mA` Kernel Bypass (Recommended)

When an Android device is rooted (e.g., via Magisk), **ACC (Advanced Charging Controller)** controls the internal charging IC directly so USB data (webcam/ADB) **never disconnects**.

### Verified Reference: MediaTek Helio G85 (Moto G31, Android 12)
1. Install official **VR-25 ACC** (`v2023.10.16` or newer) via Magisk.
2. Verify `/proc/mtk_battery_cmd/current_cmd` exists and supports `0 0` (charge) / `0 1` (bypass/idle).
3. Run the included helper script:
   ```bash
   ./scripts/setup-acc-bypass.sh
   ```
   Or configure manually via ADB:
   ```bash
   adb shell 'su -c "acc -s discharge_polarity=- s=\"/proc/mtk_battery_cmd/current_cmd 0::0 0::1 --\" pbim=true pc=60 rc=45 sc=5 mt=42 rt=38 && acc -D restart"'
   ```
4. Reboot once so Magisk registers the module for automatic startup on boot.

### Recommended Thresholds for Permanent Desk Use
- **Pause Capacity (`pc`):** `60%` (holds lithium-ion cell near low-stress ~3.8–3.9 V resting range)
- **Resume Capacity (`rc`):** `45%`
- **Max Temp (`mt`):** `42°C` / **Resume Temp (`rt`):** `38°C`
- **One-time full charge (when taking the phone out):**
  ```bash
  adb shell 'su -c "acc -f 100"'
  ```
  Automatically reverts to `60%` after unplugging.

### USB Port Power Notes
- **Monitor built-in USB-A port:** Great for clean cable routing. If the port is limited to `500 mA` (USB 2.0) and the battery slowly drifts down during long high-resolution webcam calls, switch to a direct Mac USB port or a powered USB 3.0 hub (`900 mA–1.5 A`).
- **Avoid unpowered/ganged multi-port hubs** shared with keyboard/mouse dongles for webcam + bypass workloads.

---

## 2. Non-Rooted Android (e.g., Android 9 Honor 7X)

Without root, kernel charging switches are inaccessible, so external power control is required if the device stays plugged in 12+ hr/day:

| Approach | Keeps USB Data Active? | Automated? | Notes |
| :--- | :---: | :---: | :--- |
| **USB Hub with Physical Port Switches** | Yes (when ON) | Manual | Flip ON for calls/low battery, OFF when idle; cheapest zero-DIY option |
| **`uhubctl` Verified PPPS Hub** *(e.g., VIA VL817 `2109:2817`)* | Only when ON | Auto (between calls) | Verify physical VBUS MOSFET cutoff—many hubs report `ppps` but keep 5V hardwired |
| **Wi-Fi Smart Plug + MacroDroid** | No (Wi-Fi mode only) | Full Auto | Use a slow `5V / 1A` charger to minimize heat; cycle `35%–65%` |
| **Touch-Deck Only (No USB Webcam)** | Optional | Full Auto | Can run Orbis over local Wi-Fi or USB with a smart plug/switch |

> **Warning:** Cheap Wi-Fi inline USB switches (such as classic Wi-Fi Sonoff Micro or generic Tuya 5V USB adapters) generally **do not pass USB data (`D+`/`D-`)**—only power.

---

## 3. AMOLED Burn-In Mitigation Checklist

Orbis's UI engine enforces 5 layers of protection for OLED panels:
1. **True `#000000` black canvas** (`0.0` nits — pixels physically powered off).
2. **Low luminance operation** (`15–40` nits / `3%–9%` backlight indoors).
3. **60-second pixel drift** (`±8px` smooth offset so no glyph stays on the same subpixel row/column).
4. **30-minute layout mirroring** (swaps left/right columns to equalize cumulative subpixel aging).
5. **Hardware sleep sync & call blackout** (Mac locks/sleeps → `adb shell input keyevent 223` turns panel completely off; tap blackout button during video calls).
