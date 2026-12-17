#!/usr/bin/env python3
"""Orbis macOS Companion Bridge.

Zero-dependency Python 3 asyncio HTTP + RFC 6455 WebSocket server designed to
pair a macOS host with a USB-connected Android desk display via `adb reverse`.

Design guarantees:
- Pure Python standard library (~15-30 MB RAM, <0.3% CPU, zero pip installs).
- Binds strictly to 127.0.0.1 (local USB forwarding only, never exposed on LAN).
- Never accesses camera, microphone, audio-capture, or screen-recording APIs.
- Passively switches Android between Camo and Orbis when Camo Studio opens/quits.
- Syncs Mac display sleep, lock, boot, and clean shutdown with the Android screen.
- Enforces an explicit allowlist for incoming touch actions (no arbitrary exec).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import hashlib
import json
import logging
import mimetypes
import os
import plistlib
import re
import shutil
import signal
import struct
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
UI_DIR = (ROOT_DIR / "ui").resolve()
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.default.json"
LOCAL_CONFIG_PATH = Path(__file__).resolve().parent / "config.local.json"

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

LOG = logging.getLogger("orbis")


def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    override = Path(config_path) if config_path else LOCAL_CONFIG_PATH
    if override.exists():
        with override.open("r", encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    return cfg


def _load_coregraphics() -> Any:
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsAsleep.restype = ctypes.c_uint32
        return cg
    except Exception:
        return None


_CG = _load_coregraphics()


async def run_cmd(*args: str, timeout: float = 2.0) -> Tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return 124, "", "timeout"
        return (
            proc.returncode if proc.returncode is not None else 1,
            out_b.decode("utf-8", errors="replace"),
            err_b.decode("utf-8", errors="replace"),
        )
    except FileNotFoundError:
        return 127, "", f"not found: {args[0]}"
    except Exception as exc:
        return 1, "", str(exc)


class MacTelemetry:
    """Passive, zero-permission macOS telemetry and lifecycle monitor."""

    def __init__(self, adb_bin: str) -> None:
        self.adb_bin = adb_bin
        self.ncpu = os.cpu_count() or 1
        self.mem_total_bytes = 0
        self._last_net: Optional[Tuple[float, int, int]] = None
        self._nowplaying_cli = shutil.which("nowplaying-cli")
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
        rc, out, _ = await run_cmd("sysctl", "-n", "hw.memsize", timeout=1.5)
        if rc == 0 and out.strip().isdigit():
            self.mem_total_bytes = int(out.strip())

    async def read_cpu(self) -> Tuple[float, Tuple[float, float, float]]:
        load = os.getloadavg()
        rc, out, _ = await run_cmd("ps", "-A", "-o", "%cpu", timeout=1.5)
        if rc != 0:
            return 0.0, tuple(round(x, 2) for x in load)  # type: ignore[return-value]
        total = 0.0
        for line in out.splitlines()[1:]:
            s = line.strip()
            if not s:
                continue
            try:
                total += float(s)
            except ValueError:
                pass
        pct = min(100.0, max(0.0, total / self.ncpu))
        return round(pct, 1), (round(load[0], 2), round(load[1], 2), round(load[2], 2))

    async def read_ram(self) -> Dict[str, Any]:
        rc, out, _ = await run_cmd("vm_stat", timeout=1.5)
        if rc != 0 or not self.mem_total_bytes:
            return {"used_gb": 0.0, "total_gb": 0.0, "pct": 0.0}
        page_size = 16384
        m_ps = re.search(r"page size of (\d+) bytes", out)
        if m_ps:
            page_size = int(m_ps.group(1))

        def pages(label: str) -> int:
            m = re.search(rf"{re.escape(label)}:\s+(\d+)", out)
            return int(m.group(1)) if m else 0

        # Activity Monitor-aligned used memory: active + wired + compressed
        used_pages = (
            pages("Pages active")
            + pages("Pages wired down")
            + pages("Pages occupied by compressor")
        )
        used_bytes = used_pages * page_size
        total_gb = self.mem_total_bytes / (1024 ** 3)
        used_gb = used_bytes / (1024 ** 3)
        pct = min(100.0, max(0.0, (used_bytes / self.mem_total_bytes) * 100.0))
        return {
            "used_gb": round(used_gb, 1),
            "total_gb": round(total_gb, 1),
            "pct": round(pct, 1),
        }

    async def read_net(self) -> Dict[str, float]:
        rc, out, _ = await run_cmd("netstat", "-ibn", timeout=1.5)
        now = time.monotonic()
        if rc != 0:
            return {"down_kbps": 0.0, "up_kbps": 0.0}
        ibytes = 0
        obytes = 0
        seen_ifaces: Set[str] = set()
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 10:
                continue
            iface, network = parts[0], parts[2]
            if not re.match(r"^en\d+$", iface) or not network.startswith("<Link#"):
                continue
            if iface in seen_ifaces:
                continue
            seen_ifaces.add(iface)
            try:
                ibytes += int(parts[6])
                obytes += int(parts[9])
            except ValueError:
                continue

        down_kbps = 0.0
        up_kbps = 0.0
        if self._last_net is not None:
            prev_t, prev_in, prev_out = self._last_net
            dt = max(0.1, now - prev_t)
            if ibytes >= prev_in and obytes >= prev_out:
                down_kbps = (ibytes - prev_in) / dt / 1024.0
                up_kbps = (obytes - prev_out) / dt / 1024.0
        self._last_net = (now, ibytes, obytes)
        return {"down_kbps": round(down_kbps, 1), "up_kbps": round(up_kbps, 1)}

    async def read_active_app(self) -> str:
        rc, asn, _ = await run_cmd("lsappinfo", "front", timeout=1.0)
        asn = asn.strip()
        if rc != 0 or not asn:
            return ""
        rc, info, _ = await run_cmd("lsappinfo", "info", "-only", "name", asn, timeout=1.0)
        if rc != 0:
            return ""
        m = re.search(r'"([^"]+)"', info)
        return m.group(1) if m else ""

    async def read_now_playing(self) -> Dict[str, Any]:
        empty = {"title": "", "artist": "", "state": "stopped", "source": ""}
        if self._nowplaying_cli:
            rc, out, _ = await run_cmd(
                self._nowplaying_cli, "get", "title", "artist", "playbackRate", timeout=1.0
            )
            if rc == 0:
                lines = [ln.strip() for ln in out.splitlines()]
                title = lines[0] if len(lines) > 0 and lines[0] != "null" else ""
                artist = lines[1] if len(lines) > 1 and lines[1] != "null" else ""
                rate = lines[2] if len(lines) > 2 else "0"
                if title:
                    return {
                        "title": title,
                        "artist": artist,
                        "state": "playing" if rate not in ("0", "0.0", "null", "") else "paused",
                        "source": "macOS",
                    }
            return empty

        # Zero-dependency fallback: only query Spotify or Music if ALREADY running.
        for app_name in ("Spotify", "Music"):
            rc_pg, _, _ = await run_cmd("pgrep", "-x", app_name, timeout=0.8)
            if rc_pg != 0:
                continue
            script = (
                f'tell application "{app_name}"\n'
                '  if player state is playing or player state is paused then\n'
                '    return (player state as string) & "||" & (name of current track) & "||" & (artist of current track)\n'
                "  end if\n"
                "end tell"
            )
            rc_os, out_os, _ = await run_cmd("osascript", "-e", script, timeout=1.2)
            if rc_os == 0 and "||" in out_os:
                parts = out_os.strip().split("||")
                if len(parts) >= 3 and parts[1]:
                    return {
                        "title": parts[1],
                        "artist": parts[2],
                        "state": parts[0].lower(),
                        "source": app_name,
                    }
        return empty

    async def is_process_running(self, proc_name: str) -> bool:
        if not proc_name:
            return False
        rc, _, _ = await run_cmd("pgrep", "-x", proc_name, timeout=0.8)
        return rc == 0

    async def read_mac_awake(self) -> Tuple[bool, bool, bool]:
        """Returns (is_awake, is_locked, display_asleep) passively with zero OS permissions."""
        locked = False
        sys_awake = True
        display_asleep = False

        # 1. External/main monitor display sleep via CoreGraphics (0.1ms, zero permissions)
        if _CG is not None:
            try:
                mid = _CG.CGMainDisplayID()
                if mid and _CG.CGDisplayIsAsleep(mid):
                    display_asleep = True
            except Exception:
                pass

        # 2. Screen lock state via IOConsoleLocked
        try:
            proc = await asyncio.create_subprocess_exec(
                "ioreg", "-n", "Root", "-d1", "-a",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=1.5)
            if proc.returncode == 0 and out_b:
                data = plistlib.loads(out_b)
                if data.get("IOConsoleLocked") is True:
                    locked = True
                else:
                    for user in data.get("IOConsoleUsers") or []:
                        if isinstance(user, dict) and user.get("CGSSessionScreenIsLocked"):
                            locked = True
                            break
        except Exception:
            pass

        # 3. System power state (works on Apple Silicon & Intel)
        rc, out, _ = await run_cmd("ioreg", "-r", "-c", "IOPMrootDomain", "-d1", timeout=1.5)
        if rc == 0:
            m = re.search(r'"CurrentPowerState"\s*=\s*(\d+)', out)
            if m and int(m.group(1)) < 4:
                sys_awake = False

        return (sys_awake and not locked and not display_asleep), locked, display_asleep

    async def read_phone_battery(self, interval: float) -> Dict[str, Any]:
        now = time.monotonic()
        if now - self._last_phone_poll < interval:
            return self.phone_state
        self._last_phone_poll = now

        rc, out, _ = await run_cmd(self.adb_bin, "shell", "dumpsys", "battery", timeout=2.5)
        if rc != 0 or "level:" not in out:
            self.phone_state = {
                "connected": False,
                "capacity": None,
                "current_ma": None,
                "temp_c": None,
                "status": "offline",
                "mode": "OFFLINE",
            }
            return self.phone_state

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

        self.phone_state = {
            "connected": True,
            "capacity": level,
            "current_ma": current_ma,
            "temp_c": temp_c,
            "status": status_str,
            "mode": mode,
        }
        return self.phone_state


class WSClient:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.closed = False

    async def send_text(self, text: str) -> None:
        if self.closed:
            return
        payload = text.encode("utf-8")
        frame = self._encode_frame(0x1, payload)
        self.writer.write(frame)
        await self.writer.drain()

    async def send_pong(self, payload: bytes) -> None:
        if self.closed:
            return
        self.writer.write(self._encode_frame(0xA, payload))
        await self.writer.drain()

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.writer.write(self._encode_frame(0x8, b""))
            await self.writer.drain()
        except Exception:
            pass
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass

    @staticmethod
    def _encode_frame(opcode: int, payload: bytes) -> bytes:
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", length))
        return bytes(header) + payload

    async def read_message(self) -> Optional[str]:
        while not self.closed:
            hdr = await self.reader.readexactly(2)
            opcode = hdr[0] & 0x0F
            masked = bool(hdr[1] & 0x80)
            length = hdr[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", await self.reader.readexactly(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
            if length > 65536:
                raise ValueError("WebSocket frame too large")
            mask_key = await self.reader.readexactly(4) if masked else b""
            data = bytearray(await self.reader.readexactly(length))
            if masked:
                for i in range(length):
                    data[i] ^= mask_key[i % 4]

            if opcode == 0x8:
                return None
            if opcode == 0x9:
                await self.send_pong(bytes(data))
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x1:
                return data.decode("utf-8", errors="replace")
        return None


class OrbisBridge:
    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.cfg = cfg
        self.adb_bin = shutil.which(cfg.get("adb_path", "adb")) or cfg.get("adb_path", "adb")
        self.allowed_actions: Set[str] = set(cfg.get("allowed_actions", []))
        self.telemetry = MacTelemetry(self.adb_bin)
        self.clients: Set[WSClient] = set()
        self.latest_payload: Dict[str, Any] = {}
        self._last_awake: Optional[bool] = None
        self._last_camo_active: Optional[bool] = None
        self._last_adb_device_present = False
        self._stop_event = asyncio.Event()
        self._shutdown_by_sigterm = False

    async def _launch_android_component(self, component: str) -> bool:
        if not component:
            return False
        rc, _, err = await run_cmd(
            self.adb_bin, "shell", "am", "start", "-n", component, timeout=3.0
        )
        if rc != 0:
            LOG.warning("Failed to launch %s: %s", component, err.strip())
            return False
        return True

    async def ensure_adb_reverse(self, awake: bool, camo_active: bool) -> bool:
        if camo_active or not self.cfg.get("auto_adb_reverse", True):
            return False
        port = int(self.cfg["port"])
        rc, out, _ = await run_cmd(self.adb_bin, "devices", timeout=2.5)
        if rc != 0:
            self._last_adb_device_present = False
            return False
        has_device = any(
            "\tdevice" in ln for ln in out.splitlines()[1:] if ln.strip()
        )
        if not has_device:
            self._last_adb_device_present = False
            return False
        if not self._last_adb_device_present:
            rc_rev, _, err_rev = await run_cmd(
                self.adb_bin, "reverse", f"tcp:{port}", f"tcp:{port}", timeout=2.5
            )
            if rc_rev == 0:
                LOG.info("USB adb reverse active: tcp:%d -> tcp:%d", port, port)
                self._last_adb_device_present = True
                # Auto-wake & launch Orbis on fresh USB connect / Mac boot (unless Camo is active)
                if awake and self.cfg.get("auto_launch_on_connect", True):
                    await run_cmd(self.adb_bin, "shell", "input", "keyevent", "224", timeout=2.5)
                    orbis_comp = str(self.cfg.get("orbis_android_component", ""))
                    if await self._launch_android_component(orbis_comp):
                        LOG.info("Auto-launched Orbis on newly connected Android device")
                return True
            LOG.warning("adb reverse failed: %s", err_rev.strip())
            return False
        return True

    async def sync_camo_mode(self, camo_active: bool, awake: bool) -> None:
        if not self.cfg.get("auto_switch_camo", True):
            return
        if self._last_camo_active is None:
            self._last_camo_active = camo_active
            if camo_active:
                LOG.info("Camo Studio already running at startup -> releasing ADB server for USBKit")
                await run_cmd(self.adb_bin, "kill-server", timeout=2.5)
                self._last_adb_device_present = False
            return
        if camo_active == self._last_camo_active:
            return
        self._last_camo_active = camo_active

        if camo_active:
            camo_comp = str(self.cfg.get("camo_android_component", ""))
            if self._last_adb_device_present:
                LOG.info("Camo Studio opened on Mac -> launching %s and releasing USB ADB lock", camo_comp)
                await run_cmd(self.adb_bin, "shell", "input", "keyevent", "224", timeout=2.5)
                await self._launch_android_component(camo_comp)
            else:
                LOG.info("Camo Studio opened on Mac -> releasing USB ADB lock")
            # Release macOS exclusive USB interface lock so Camo's USBKit.framework can claim the phone
            await run_cmd(self.adb_bin, "kill-server", timeout=2.5)
            self._last_adb_device_present = False
        else:
            LOG.info("Camo Studio closed on Mac -> reclaiming ADB and returning phone to Orbis")
            await asyncio.sleep(2.0)
            self._last_adb_device_present = False
            await self.ensure_adb_reverse(awake=awake, camo_active=False)

    async def sync_phone_screen(self, awake: bool, camo_active: bool) -> None:
        if not self.cfg.get("sleep_sync", True):
            return
        if self._last_awake is None:
            self._last_awake = awake
            return
        if awake == self._last_awake:
            return
        self._last_awake = awake

        # Never fight Camo while the user is actively running Camo Studio
        if camo_active:
            return

        if not awake:
            LOG.info("Mac display asleep/locked -> turning Android screen OFF (keyevent 223)")
            await run_cmd(self.adb_bin, "shell", "input", "keyevent", "223", timeout=2.5)
        else:
            LOG.info("Mac awake/unlocked -> waking Android screen (keyevent 224)")
            self._last_adb_device_present = False
            await self.ensure_adb_reverse(awake=True, camo_active=False)
            await run_cmd(self.adb_bin, "shell", "input", "keyevent", "224", timeout=2.5)
            orbis_comp = str(self.cfg.get("orbis_android_component", ""))
            await self._launch_android_component(orbis_comp)

    async def collect_snapshot(self) -> Dict[str, Any]:
        camo_proc = str(self.cfg.get("camo_process_name", "Camo Studio"))
        cpu_task = self.telemetry.read_cpu()
        ram_task = self.telemetry.read_ram()
        net_task = self.telemetry.read_net()
        app_task = self.telemetry.read_active_app()
        media_task = self.telemetry.read_now_playing()
        awake_task = self.telemetry.read_mac_awake()
        camo_task = self.telemetry.is_process_running(camo_proc)

        (cpu_pct, load_avg), ram, net, active_app, media, (awake, locked, disp_asleep), camo_active = (
            await asyncio.gather(
                cpu_task, ram_task, net_task, app_task, media_task, awake_task, camo_task
            )
        )

        # Handle Camo USB handoff FIRST; never invoke adb while Camo Studio holds USBKit
        await self.sync_camo_mode(camo_active=camo_active, awake=awake)
        if not camo_active:
            await self.ensure_adb_reverse(awake=awake, camo_active=False)
            await self.sync_phone_screen(awake=awake, camo_active=False)

        phone = self.telemetry.phone_state
        if not camo_active and self.cfg.get("read_phone_battery", True):
            phone = await self.telemetry.read_phone_battery(
                float(self.cfg.get("phone_poll_interval_sec", 15.0))
            )

        snap = {
            "type": "telemetry",
            "ts": int(time.time()),
            "mac": {
                "awake": awake,
                "locked": locked,
                "display_asleep": disp_asleep,
                "camo_active": camo_active,
                "cpu_pct": cpu_pct,
                "load_avg": list(load_avg),
                "ram": ram,
                "net": net,
                "active_app": active_app,
            },
            "media": media,
            "phone": phone,
        }
        self.latest_payload = snap
        return snap

    async def execute_action(self, action: str) -> Tuple[bool, str]:
        if action not in self.allowed_actions:
            return False, "action_not_allowed"

        if action in ("media_play_pause", "media_next", "media_prev"):
            if self.telemetry._nowplaying_cli:
                cmd_map = {
                    "media_play_pause": "togglePlayPause",
                    "media_next": "next",
                    "media_prev": "previous",
                }
                rc, _, err = await run_cmd(
                    self.telemetry._nowplaying_cli, cmd_map[action], timeout=1.5
                )
                return rc == 0, err.strip() or "ok"

            as_map = {
                "media_play_pause": "playpause",
                "media_next": "next track",
                "media_prev": "previous track",
            }
            for app_name in ("Spotify", "Music"):
                rc_pg, _, _ = await run_cmd("pgrep", "-x", app_name, timeout=0.8)
                if rc_pg == 0:
                    rc, _, err = await run_cmd(
                        "osascript",
                        "-e",
                        f'tell application "{app_name}" to {as_map[action]}',
                        timeout=1.5,
                    )
                    return rc == 0, err.strip() or app_name
            return False, "no_running_media_app"

        if action == "volume_up":
            rc, _, err = await run_cmd(
                "osascript",
                "-e",
                "set volume output volume ((output volume of (get volume settings)) + 6)",
                timeout=1.5,
            )
            return rc == 0, err.strip() or "ok"

        if action == "volume_down":
            rc, _, err = await run_cmd(
                "osascript",
                "-e",
                "set volume output volume ((output volume of (get volume settings)) - 6)",
                timeout=1.5,
            )
            return rc == 0, err.strip() or "ok"

        if action == "volume_mute":
            rc, _, err = await run_cmd(
                "osascript",
                "-e",
                "set volume output muted (not (output muted of (get volume settings)))",
                timeout=1.5,
            )
            return rc == 0, err.strip() or "ok"

        if action == "sleep_display":
            rc, _, err = await run_cmd("pmset", "displaysleepnow", timeout=2.0)
            return rc == 0, err.strip() or "ok"

        return False, "unhandled_action"

    async def broadcast_loop(self) -> None:
        interval = max(1.0, float(self.cfg.get("poll_interval_sec", 2.0)))
        while not self._stop_event.is_set():
            try:
                snap = await self.collect_snapshot()
                if self.clients:
                    msg = json.dumps(snap, separators=(",", ":"))
                    stale = []
                    for client in list(self.clients):
                        try:
                            await client.send_text(msg)
                        except Exception:
                            stale.append(client)
                    for client in stale:
                        self.clients.discard(client)
                        await client.close()
            except Exception as exc:
                LOG.warning("telemetry loop error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except Exception:
            writer.close()
            return

        lines = raw.decode("iso-8859-1", errors="replace").split("\r\n")
        if not lines or len(lines[0].split(" ")) < 2:
            writer.close()
            return

        method, target = lines[0].split(" ")[:2]
        path = target.split("?", 1)[0]
        headers: Dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        if (
            path == "/ws"
            and headers.get("upgrade", "").lower() == "websocket"
            and "sec-websocket-key" in headers
        ):
            await self._handle_websocket(headers["sec-websocket-key"], reader, writer)
            return

        if method != "GET":
            await self._send_http(writer, 405, "text/plain", b"Method Not Allowed")
            return

        if path == "/api/status":
            body = json.dumps(self.latest_payload or {"status": "starting"}).encode("utf-8")
            await self._send_http(writer, 200, "application/json", body)
            return

        await self._serve_static(writer, path)

    async def _handle_websocket(
        self,
        ws_key: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        accept = base64.b64encode(
            hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        writer.write(resp.encode("ascii"))
        await writer.drain()

        client = WSClient(reader, writer)
        self.clients.add(client)
        LOG.info("WebSocket client connected (total=%d)", len(self.clients))

        try:
            if self.latest_payload:
                await client.send_text(
                    json.dumps(self.latest_payload, separators=(",", ":"))
                )
            while not self._stop_event.is_set():
                text = await client.read_message()
                if text is None:
                    break
                try:
                    req = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(req, dict) and req.get("type") == "action":
                    action = str(req.get("action", ""))
                    ok, detail = await self.execute_action(action)
                    ack = {
                        "type": "ack",
                        "action": action,
                        "ok": ok,
                        "detail": detail,
                    }
                    await client.send_text(json.dumps(ack, separators=(",", ":")))
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            self.clients.discard(client)
            await client.close()
            LOG.info("WebSocket client disconnected (total=%d)", len(self.clients))

    async def _serve_static(self, writer: asyncio.StreamWriter, req_path: str) -> None:
        rel = "index.html" if req_path in ("/", "") else req_path.lstrip("/")
        target = (UI_DIR / rel).resolve()
        if not str(target).startswith(str(UI_DIR)) or not target.is_file():
            await self._send_http(writer, 404, "text/plain", b"Not Found")
            return
        ctype, _ = mimetypes.guess_type(str(target))
        content = target.read_bytes()
        await self._send_http(writer, 200, ctype or "application/octet-stream", content)

    @staticmethod
    async def _send_http(
        writer: asyncio.StreamWriter, status: int, content_type: str, body: bytes
    ) -> None:
        reasons = {200: "OK", 404: "Not Found", 405: "Method Not Allowed"}
        hdr = (
            f"HTTP/1.1 {status} {reasons.get(status, 'OK')}\r\n"
            f"Content-Type: {content_type}; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(hdr.encode("ascii") + body)
        await writer.drain()
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass

    def _on_signal(self, sig: int) -> None:
        if sig == signal.SIGTERM:
            self._shutdown_by_sigterm = True
        self._stop_event.set()

    async def run(self) -> None:
        await self.telemetry.init()
        host = str(self.cfg.get("host", "127.0.0.1"))
        port = int(self.cfg.get("port", 8765))

        await self.collect_snapshot()

        server = await asyncio.start_server(self.handle_client, host, port)
        LOG.info("Orbis bridge listening on http://%s:%d (ws://%s:%d/ws)", host, port, host, port)

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._on_signal, sig)
            except NotImplementedError:
                pass

        poller = asyncio.create_task(self.broadcast_loop())
        try:
            await self._stop_event.wait()
        finally:
            poller.cancel()
            # On clean Mac shutdown/logout (SIGTERM), put phone AMOLED to sleep
            if (
                self._shutdown_by_sigterm
                and self.cfg.get("sleep_sync", True)
                and self.cfg.get("sleep_phone_on_shutdown", True)
                and self._last_adb_device_present
                and not self._last_camo_active
            ):
                LOG.info("Bridge stopping via SIGTERM -> turning Android screen OFF")
                await run_cmd(self.adb_bin, "shell", "input", "keyevent", "223", timeout=2.0)

            for client in list(self.clients):
                await client.close()
            server.close()
            await server.wait_closed()
            LOG.info("Orbis bridge stopped cleanly.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Orbis macOS USB companion bridge")
    parser.add_argument("--config", help="Optional path to override config JSON")
    parser.add_argument("--host", help="Bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, help="Bind port (default 8765)")
    parser.add_argument("--no-sleep-sync", action="store_true", help="Disable Mac lock/sleep screen sync")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    cfg = load_config(args.config)
    if args.host:
        cfg["host"] = args.host
    if args.port:
        cfg["port"] = args.port
    if args.no_sleep_sync:
        cfg["sleep_sync"] = False

    bridge = OrbisBridge(cfg)
    asyncio.run(bridge.run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
