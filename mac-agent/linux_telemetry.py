#!/usr/bin/env python3
"""Orbis Zero-Dependency Linux / Kubuntu Telemetry Module.

Reads CPU, RAM, and network counters directly from `/proc` (zero subprocess
overhead) and optionally queries `playerctl`, `xdotool`, `qdbus6`/`qdbus`,
`loginctl`, and `xset` when available. Safe against missing desktop tools.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple


def parse_proc_stat_cpu(text: str) -> Optional[Tuple[int, int]]:
    """Parse aggregate `cpu ` line from /proc/stat -> (idle_all, total)."""
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith("cpu "):
            parts = line.split()[1:]
            if len(parts) < 4:
                return None
            try:
                vals = [int(p) for p in parts]
            except ValueError:
                return None
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            total = sum(vals)
            return idle, total
    return None


def parse_proc_meminfo(text: str) -> Dict[str, Any]:
    """Parse /proc/meminfo -> {used_gb, total_gb, pct}."""
    empty = {"used_gb": 0.0, "total_gb": 0.0, "pct": 0.0}
    if not text:
        return empty
    kb: Dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z_()]+):\s+(\d+)\s*kB", line.strip())
        if m:
            kb[m.group(1)] = int(m.group(2))
    total_kb = kb.get("MemTotal", 0)
    if total_kb <= 0:
        return empty
    if "MemAvailable" in kb:
        avail_kb = kb["MemAvailable"]
    else:
        avail_kb = kb.get("MemFree", 0) + kb.get("Buffers", 0) + kb.get("Cached", 0)
    used_kb = max(0, total_kb - min(total_kb, avail_kb))
    total_gb = total_kb / (1024.0 * 1024.0)
    used_gb = used_kb / (1024.0 * 1024.0)
    pct = min(100.0, max(0.0, (used_kb / total_kb) * 100.0))
    return {
        "used_gb": round(used_gb, 1),
        "total_gb": round(total_gb, 1),
        "pct": round(pct, 1),
    }


def parse_proc_net_dev(text: str) -> Tuple[int, int]:
    """Parse /proc/net/dev -> (rx_bytes, tx_bytes) across physical en*/eth*/wl*/ww* NICs."""
    if not text:
        return 0, 0
    rx_total = 0
    tx_total = 0
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        iface = iface.strip()
        if not re.match(r"^(en|eth|wl|ww)", iface):
            continue
        parts = rest.split()
        if len(parts) < 9:
            continue
        try:
            rx_total += int(parts[0])
            tx_total += int(parts[8])
        except ValueError:
            continue
    return rx_total, tx_total


def parse_playerctl_metadata(text: str) -> Dict[str, Any]:
    """Parse `playerctl metadata --format '{{status}}||{{title}}||{{artist}}||{{playerName}}'`."""
    empty = {"title": "", "artist": "", "state": "stopped", "source": ""}
    if not text or "||" not in text:
        return empty
    first_line = text.strip().splitlines()[0]
    parts = first_line.split("||")
    if len(parts) < 4:
        return empty
    status, title, artist, source = [p.strip() for p in parts[:4]]
    if not title:
        return empty
    state_low = status.lower()
    if state_low == "playing":
        state = "playing"
    elif state_low == "paused":
        state = "paused"
    else:
        state = "stopped"
    return {
        "title": title,
        "artist": artist,
        "state": state,
        "source": source or "Linux",
    }


def parse_qdbus_mpris_metadata(text: str, status: str = "", service: str = "") -> Dict[str, Any]:
    """Parse `qdbus6 <svc> /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player.Metadata`."""
    empty = {"title": "", "artist": "", "state": "stopped", "source": ""}
    if not text:
        return empty
    title = ""
    artist = ""
    for line in text.splitlines():
        if line.startswith("xesam:title:"):
            title = line.split(":", 2)[2].strip() if line.count(":") >= 2 else ""
        elif line.startswith("xesam:artist:"):
            artist = line.split(":", 2)[2].strip() if line.count(":") >= 2 else ""
    if not title:
        return empty
    state_low = (status or "").strip().lower()
    if state_low == "playing":
        state = "playing"
    elif state_low == "paused":
        state = "paused"
    else:
        state = "stopped"
    src = service.replace("org.mpris.MediaPlayer2.", "").split(".", 1)[0] if service else "Linux"
    return {
        "title": title,
        "artist": artist,
        "state": state,
        "source": src or "Linux",
    }


def detect_linux_host_label(os_release_text: str = "", desktop_env: str = "") -> str:
    """Return 'KUBUNTU' for Kubuntu/Ubuntu+KDE hosts, else 'LINUX'."""
    rel = (os_release_text or "").lower()
    de = (desktop_env or "").lower()
    if "kubuntu" in rel:
        return "KUBUNTU"
    if "ubuntu" in rel and ("kde" in de or "plasma" in de):
        return "KUBUNTU"
    return "LINUX"


def parse_dumpsys_battery(out: str) -> Dict[str, Any]:
    """Parse non-root `adb shell dumpsys battery` output (shared semantics with macOS)."""
    if not out or "level:" not in out:
        return {
            "connected": False,
            "capacity": None,
            "current_ma": None,
            "temp_c": None,
            "status": "offline",
            "mode": "OFFLINE",
        }

    def find_int(pattern: str) -> Optional[int]:
        m = re.search(pattern, out, re.MULTILINE)
        return int(m.group(1)) if m else None

    level = find_int(r"^\s*level:\s*(\d+)")
    temp_raw = find_int(r"^\s*temperature:\s*(-?\d+)")
    status_code = find_int(r"^\s*status:\s*(\d+)")
    usb_powered = bool(re.search(r"USB powered:\s*true", out, re.I))
    ac_powered = bool(re.search(r"AC powered:\s*true", out, re.I))

    curr_ua = find_int(r"\.batteryCurrent\s*=\s*(-?\d+)")
    current_ma = round(curr_ua / 1000.0, 1) if curr_ua is not None else None
    temp_c = round(temp_raw / 10.0, 1) if temp_raw is not None else None

    status_map = {2: "charging", 3: "discharging", 4: "not_charging", 5: "full"}
    status_str = status_map.get(status_code or 0, "unknown")

    powered = usb_powered or ac_powered
    if powered and current_ma is not None and abs(current_ma) <= 15.0:
        mode = "BYPASS"
    elif status_str == "charging":
        mode = "CHARGING"
    elif status_str == "full":
        mode = "FULL"
    elif powered and status_str in ("discharging", "not_charging"):
        mode = "PAUSED"
    else:
        mode = "BATTERY"

    return {
        "connected": True,
        "capacity": level,
        "current_ma": current_ma,
        "temp_c": temp_c,
        "status": status_str,
        "mode": mode,
    }


async def _default_run_cmd(
    *args: str, timeout: float = 2.0, env: Optional[Dict[str, str]] = None
) -> Tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return (
            proc.returncode or 0,
            out_b.decode("utf-8", errors="replace"),
            err_b.decode("utf-8", errors="replace"),
        )
    except asyncio.TimeoutError:
        return -1, "", "timeout"
    except FileNotFoundError:
        return -1, "", "not_found"
    except Exception as exc:
        return -1, "", str(exc)


class LinuxTelemetry:
    """Passive, zero-dependency Linux/Kubuntu telemetry matching MacTelemetry's interface."""

    def __init__(self, adb_bin: str, adb_env: Optional[Dict[str, str]] = None) -> None:
        self.adb_bin = adb_bin
        self.adb_env = adb_env
        self._nowplaying_cli: Optional[str] = None
        self._playerctl = shutil.which("playerctl")
        self._xdotool = shutil.which("xdotool")
        self._xset = shutil.which("xset")
        self._qdbus = shutil.which("qdbus6") or shutil.which("qdbus")
        self._loginctl = shutil.which("loginctl")
        self._last_cpu: Optional[Tuple[int, int]] = None
        self._last_net: Optional[Tuple[float, int, int]] = None
        self._last_phone_poll = 0.0
        self.phone_state: Dict[str, Any] = {
            "connected": False,
            "capacity": None,
            "current_ma": None,
            "temp_c": None,
            "status": "unknown",
            "mode": "OFFLINE",
        }

    async def init(self) -> None:
        # Prime initial /proc deltas so the first real poll has accurate readings.
        try:
            self._last_cpu = parse_proc_stat_cpu(Path("/proc/stat").read_text(encoding="utf-8"))
        except Exception:
            self._last_cpu = None
        try:
            rx, tx = parse_proc_net_dev(Path("/proc/net/dev").read_text(encoding="utf-8"))
            self._last_net = (time.monotonic(), rx, tx)
        except Exception:
            self._last_net = None

    async def read_cpu(self) -> Tuple[float, Tuple[float, float, float]]:
        load = os.getloadavg()
        load_t = (round(load[0], 2), round(load[1], 2), round(load[2], 2))
        try:
            cur = parse_proc_stat_cpu(Path("/proc/stat").read_text(encoding="utf-8"))
        except Exception:
            cur = None
        if cur is None:
            return 0.0, load_t
        pct = 0.0
        if self._last_cpu is not None:
            prev_idle, prev_total = self._last_cpu
            d_idle = cur[0] - prev_idle
            d_total = cur[1] - prev_total
            if d_total > 0 and d_idle >= 0:
                pct = min(100.0, max(0.0, (1.0 - (d_idle / d_total)) * 100.0))
        self._last_cpu = cur
        return round(pct, 1), load_t

    async def read_ram(self) -> Dict[str, Any]:
        try:
            text = Path("/proc/meminfo").read_text(encoding="utf-8")
            return parse_proc_meminfo(text)
        except Exception:
            return {"used_gb": 0.0, "total_gb": 0.0, "pct": 0.0}

    async def read_net(self) -> Dict[str, float]:
        now = time.monotonic()
        try:
            rx, tx = parse_proc_net_dev(Path("/proc/net/dev").read_text(encoding="utf-8"))
        except Exception:
            return {"down_kbps": 0.0, "up_kbps": 0.0}
        down_kbps = 0.0
        up_kbps = 0.0
        if self._last_net is not None:
            prev_t, prev_rx, prev_tx = self._last_net
            dt = max(0.1, now - prev_t)
            if rx >= prev_rx and tx >= prev_tx:
                down_kbps = (rx - prev_rx) / dt / 1024.0
                up_kbps = (tx - prev_tx) / dt / 1024.0
        self._last_net = (now, rx, tx)
        return {"down_kbps": round(down_kbps, 1), "up_kbps": round(up_kbps, 1)}

    async def read_active_app(self) -> str:
        if self._xdotool and os.environ.get("DISPLAY"):
            rc, out, _ = await _default_run_cmd(
                self._xdotool, "getactivewindow", "getwindowclassname", timeout=0.8
            )
            if rc == 0 and out.strip():
                return out.strip()
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
        if "kde" in desktop.lower() or "plasma" in desktop.lower():
            return "KDE Plasma"
        return desktop.strip() or ""

    async def read_now_playing(self) -> Dict[str, Any]:
        empty = {"title": "", "artist": "", "state": "stopped", "source": ""}
        if self._playerctl:
            rc, out, _ = await _default_run_cmd(
                self._playerctl,
                "metadata",
                "--format",
                "{{status}}||{{title}}||{{artist}}||{{playerName}}",
                timeout=1.0,
            )
            if rc != 0:
                return empty
            return parse_playerctl_metadata(out)

        if self._qdbus:
            rc_ls, out_ls, _ = await _default_run_cmd(self._qdbus, timeout=1.0)
            if rc_ls != 0 or not out_ls:
                return empty
            services = [
                ln.strip()
                for ln in out_ls.splitlines()
                if ln.strip().startswith("org.mpris.MediaPlayer2.")
            ]
            fallback = empty
            for svc in services[:4]:
                rc_st, out_st, _ = await _default_run_cmd(
                    self._qdbus,
                    svc,
                    "/org/mpris/MediaPlayer2",
                    "org.mpris.MediaPlayer2.Player.PlaybackStatus",
                    timeout=0.8,
                )
                status = out_st.strip() if rc_st == 0 else ""
                rc_md, out_md, _ = await _default_run_cmd(
                    self._qdbus,
                    svc,
                    "/org/mpris/MediaPlayer2",
                    "org.mpris.MediaPlayer2.Player.Metadata",
                    timeout=0.8,
                )
                if rc_md != 0:
                    continue
                parsed = parse_qdbus_mpris_metadata(out_md, status=status, service=svc)
                if parsed["state"] == "playing":
                    return parsed
                if parsed["title"] and not fallback["title"]:
                    fallback = parsed
            return fallback

        return empty

    async def is_process_running(self, proc_name: str) -> bool:
        if not proc_name:
            return False
        rc, _, _ = await _default_run_cmd("pgrep", "-x", proc_name, timeout=0.8)
        return rc == 0

    async def read_mac_awake(self) -> Tuple[bool, bool, bool]:
        """Returns (is_awake, is_locked, display_asleep) using KDE D-Bus, loginctl, and X11 DPMS."""
        locked = False
        display_asleep = False

        if self._qdbus:
            rc, out, _ = await _default_run_cmd(
                self._qdbus,
                "org.freedesktop.ScreenSaver",
                "/ScreenSaver",
                "org.freedesktop.ScreenSaver.GetActive",
                timeout=1.0,
            )
            if rc == 0 and out.strip().lower() == "true":
                locked = True

        if not locked and self._loginctl:
            sid = os.environ.get("XDG_SESSION_ID", "").strip()
            cmd = [self._loginctl, "show-session"]
            if sid:
                cmd.append(sid)
            cmd.extend(["-p", "LockedHint", "--value"])
            rc, out, _ = await _default_run_cmd(*cmd, timeout=1.0)
            if rc == 0 and out.strip().lower() == "yes":
                locked = True

        if self._xset and os.environ.get("DISPLAY"):
            rc, out, _ = await _default_run_cmd(self._xset, "q", timeout=1.0)
            if rc == 0 and re.search(
                r"Monitor is\s+(Off|Standby|Suspend)", out, re.IGNORECASE
            ):
                display_asleep = True

        return (not locked and not display_asleep), locked, display_asleep

    async def read_phone_battery(
        self, interval: float, serial: Optional[str] = None
    ) -> Dict[str, Any]:
        now = time.monotonic()
        if now - self._last_phone_poll < interval:
            return self.phone_state
        self._last_phone_poll = now

        cmd = [self.adb_bin]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(["shell", "dumpsys", "battery"])
        rc, out, _ = await _default_run_cmd(*cmd, timeout=4.0, env=self.adb_env)
        if rc != 0:
            self.phone_state = parse_dumpsys_battery("")
            return self.phone_state
        self.phone_state = parse_dumpsys_battery(out)
        return self.phone_state
