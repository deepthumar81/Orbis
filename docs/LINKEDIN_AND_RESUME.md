# LinkedIn & Resume Portfolio Guide — Orbis

Keep this file updated as you capture real desk photos, telemetry screenshots, and finalize the custom UI in Phase 3.

---

## Resume Bullet Points (STAR / Metric-Driven)

Pick 2–3 bullets tailored to the role (Systems / Backend / Full-Stack / DevOps):

- **Orbis (Open-Source macOS–Android USB Desk Companion):** Engineered a zero-dependency Python 3 `asyncio` HTTP/WebSocket bridge over local USB (`adb reverse`), streaming live macOS telemetry (CPU, Activity Monitor-accurate RAM, network throughput, active app, Now Playing) and allowlisted touch controls at `<0.3%` CPU and `~15 MB` RAM with zero camera/mic/screen-capture API interference.
- **Linux/Android Kernel Power-Path Optimization:** Investigated USB hub VBUS hardware switching (`uhubctl`), verified true `0 mA` hardware battery bypass via `/proc/mtk_battery_cmd/current_cmd` on MediaTek `mt6768`, and resolved an ACC daemon `flock` lock-leak deadlock by isolating nested `set_dp()` subshells—enabling safe 12+ hr/day mounted operation at `45%–60%` charge and `42°C` thermal cutoff.
- **Hardware-Aware AMOLED Protection & OS Lifecycle Sync:** Built an OLED burn-in mitigation engine (`#000000` true-black canvas, 60s pixel drift, 30m layout mirroring) paired with zero-permission macOS lock/sleep detection (`IOConsoleLocked` / `IOPMrootDomain`) that automatically powers down the secondary display via ADB.

---

## LinkedIn Post Draft (Outline)

**Hook:**
> I turned a spare Android phone mounted above my monitor into a 12+ hr/day USB webcam, live Mac telemetry HUD, and desk companion — **at 0 mA battery draw and $0 extra hardware**.

**The Problem (Relatable & Technical):**
> Plugging an old phone into a Mac all day destroys the battery (swelling from sitting at 100%) and burns in the AMOLED screen. First I tested `uhubctl` on my monitor's built-in USB hub—it reported `ppps`, toggled ports to `0000 off`, and dropped USB data... yet the phone kept charging because the monitor PCB hardwires 5V VBUS.

**The Breakthrough:**
> Instead of buying external smart plugs or sacrificing USB latency for Wi-Fi, I inspected the rooted Moto G31's kernel power-supply nodes (`/proc/mtk_battery_cmd/current_cmd`) and verified **true hardware battery bypass**: battery current drops from `+302 mA` straight to **`0.0 mA`** while USB data stays alive 24/7.

**What I Built (`Orbis`):**
- Zero-dependency Python 3 macOS bridge over local USB WebSockets (`adb reverse`) — `<0.3%` CPU, `~15 MB` RAM, zero Wi-Fi lag, zero interference with Camo/Zoom/screen recording.
- Automatic Mac lock/sleep screen sync (turns the AMOLED panel completely off whenever the Mac locks).
- Decoupled pure-black AMOLED UI with live Mac CPU/RAM/Net stats, Now Playing, normal calendar, allowlisted touch controls, pixel shifting, and periodic layout mirroring.
- Works on **non-rooted** Android phones too for the core Mac companion & touch deck!

**Call to Action:**
> Open-sourced the full code, architecture, and reproducible hardware bypass guide on GitHub: `[LINK]`
> Curious how others repurpose old phones on their desk—drop your setups below!

---

## Media Shot Checklist (Before Posting)
- [ ] **Photo 1:** Clean wide desk shot showing the Moto G31 mounted above the monitor displaying the finalized custom Orbis UI (hide any personal emails/tabs on the monitor!).
- [ ] **Photo 2:** Close-up of the phone screen showing `0 mA BYPASS` alongside live Mac CPU/RAM/Net & clock.
- [ ] **Visual 3:** Architecture diagram from `README.md` + the `+302 mA → 0.0 mA` live test table.
- [ ] **Short Clip (15–20s):** Locking the Mac → phone AMOLED turns off instantly → unlocking Mac → phone wakes cleanly; plus tapping a touch button on the phone to mute/play media on Mac.
