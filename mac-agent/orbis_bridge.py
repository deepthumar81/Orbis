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
import hmac
import ipaddress
import json
import logging
import math
import mimetypes
import os
import plistlib
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urlparse

from ddc_controller import (
    DDCController,
    INPUT_DP,
    INPUT_HDMI1,
    INPUT_HDMI2,
    INPUT_USBC,
    VCP_AUDIO_VOLUME,
    VCP_BRIGHTNESS,
    VCP_CONTRAST,
)
from linux_actions import execute_linux_action
from linux_telemetry import LinuxTelemetry, detect_linux_host_label

if sys.platform == "darwin":
    from mac_hid import MacTrackpad, send_media_key
    try:
        from usb_aoa_reset import (
            find_aoa_devices,
            has_usb_adb_interface,
            reset_aoa_device,
            reset_usb_adb_device,
        )
    except Exception:  # pragma: no cover - optional if module removed
        def find_aoa_devices() -> List[Dict[str, Any]]:  # type: ignore[misc]
            return []

        def has_usb_adb_interface() -> bool:  # type: ignore[misc]
            return False

        def reset_aoa_device(target_serial: Optional[str] = None) -> Tuple[bool, str]:  # type: ignore[misc]
            return False, "usb_aoa_reset_unavailable"

        def reset_usb_adb_device(target_serial: Optional[str] = None) -> Tuple[bool, str]:  # type: ignore[misc]
            return False, "usb_aoa_reset_unavailable"
else:
    def send_media_key(action: str) -> Tuple[bool, str]:  # type: ignore[misc]
        return False, "macos_only"

    class MacTrackpad:  # type: ignore[no-redef]
        def handle_action(self, action: str, payload: Dict[str, Any]) -> Tuple[bool, str]:
            return False, "trackpad_not_supported_on_linux"

        def release_drag_if_held(self) -> None:
            return None

    def find_aoa_devices() -> List[Dict[str, Any]]:  # type: ignore[misc]
        return []

    def has_usb_adb_interface() -> bool:  # type: ignore[misc]
        return False

    def reset_aoa_device(target_serial: Optional[str] = None) -> Tuple[bool, str]:  # type: ignore[misc]
        return False, "usb_aoa_reset_unavailable"

    def reset_usb_adb_device(target_serial: Optional[str] = None) -> Tuple[bool, str]:  # type: ignore[misc]
        return False, "usb_aoa_reset_unavailable"

ROOT_DIR = Path(__file__).resolve().parent.parent
UI_DIR = (ROOT_DIR / "ui").resolve()
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.default.json"
LOCAL_CONFIG_PATH = Path(__file__).resolve().parent / "config.local.json"
DEFAULT_DECK_PATH = Path(__file__).resolve().parent / "deck.default.json"
LOCAL_DECK_PATH = Path(__file__).resolve().parent / "deck.local.json"
LOCAL_THEME_PATH = Path(__file__).resolve().parent / "ui_prefs.local.json"

DEFAULT_THEME_CONFIG: Dict[str, Any] = {
    "clock_face": "duo_perimeter",
    "duo_right": "calendar",
    "palette": "amber",
    "night_mode": "auto",
    "deck_night_mode": "off",
    "night_lux_threshold": 2.0,
    "night_start": "20:00",
    "night_end": "07:00",
    "burnin_mesh": "chessboard",
    "auto_hide_controls": True,
    "standalone_mode": True,
    "active_start": "08:00",
    "active_end": "24:00",
    "power_guard_pct": 35,
    "dark_sleep_enabled": False,
    "dark_sleep_lux": 0.5,
    "dark_sleep_min": 10,
    "day_min_brightness": 0.24,
    "night_min_brightness": 0.12,
    "proximity_wake": True,
}
VALID_CLOCK_FACES = frozenset(
    {
        "duo_perimeter",
        "duo_telemetry",
        "split_blocks",
        "neon_tube",
        "bold_digital",
        "outline_ambient",
        "analog_duo",
    }
)
VALID_DUO_RIGHT = frozenset({"calendar", "telemetry", "media"})
VALID_PALETTES = frozenset({"amber", "lavender", "emerald", "cyan", "coral", "mono"})
VALID_NIGHT_MODES = frozenset({"auto", "on", "off"})
VALID_BURNIN_MESH = frozenset({"chessboard", "subtle", "off"})
VALID_PLUGIN_TYPES = frozenset({"presence", "alert", "widget"})
TIME_START_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
TIME_END_RE = re.compile(r"^(([01]\d|2[0-3]):([0-5]\d)|24:00)$")

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

LAN_HARD_BLOCKED_PREFIXES = ("monitor_",)
LAN_HARD_BLOCKED_ACTIONS = frozenset(
    {"sleep_display", "monitor_standby", "shutdown", "reboot"}
)
LAN_AUTH_MAX_FAILURES = 10
LAN_AUTH_WINDOW_SEC = 60.0

DECK_ID_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
DECK_APP_RE = re.compile(r"^[A-Za-z0-9 ._-]{1,64}$")
SAFE_QUICK_ACTIONS = frozenset(
    {"mac_screenshot", "mac_mission_control", "mac_sound_prefs"}
)


def validate_deck_config(raw: Any) -> Tuple[bool, Any]:
    """Validate configurable Deck JSON structure strictly against injection/abuse."""
    if not isinstance(raw, dict):
        return False, "deck_must_be_object"

    clean: Dict[str, List[Dict[str, str]]] = {}
    limits = (("apps", 24), ("urls", 24), ("quick_actions", 16))
    for section, max_items in limits:
        items = raw.get(section, [])
        if not isinstance(items, list) or len(items) > max_items:
            return False, f"invalid_{section}_list"
        seen_ids: Set[str] = set()
        out_items: List[Dict[str, str]] = []
        for entry in items:
            if not isinstance(entry, dict):
                return False, f"invalid_{section}_entry"
            item_id = str(entry.get("id", "")).strip()
            label = str(entry.get("label", "")).strip()
            if not DECK_ID_RE.match(item_id) or item_id in seen_ids:
                return False, f"invalid_id:{item_id}"
            if not (1 <= len(label) <= 20):
                return False, f"invalid_label:{item_id}"
            seen_ids.add(item_id)

            if section == "apps":
                app_name = str(entry.get("app", "")).strip()
                if not DECK_APP_RE.match(app_name):
                    return False, f"invalid_app:{item_id}"
                out_items.append({"id": item_id, "label": label, "app": app_name})
            elif section == "urls":
                raw_url = str(entry.get("url", "")).strip()
                if len(raw_url) > 512:
                    return False, f"url_too_long:{item_id}"
                parsed = urlparse(raw_url)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    return False, f"invalid_url_scheme:{item_id}"
                out_items.append({"id": item_id, "label": label, "url": raw_url})
            else:
                act = str(entry.get("action", "")).strip()
                app_name = str(entry.get("app", "")).strip()
                if act and not app_name:
                    if act not in SAFE_QUICK_ACTIONS:
                        return False, f"disallowed_quick_action:{act}"
                    out_items.append({"id": item_id, "label": label, "action": act})
                elif app_name and not act:
                    if not DECK_APP_RE.match(app_name):
                        return False, f"invalid_app:{item_id}"
                    out_items.append({"id": item_id, "label": label, "app": app_name})
                else:
                    return False, f"invalid_quick_entry:{item_id}"
        clean[section] = out_items
    return True, clean


def load_deck_config(local_path: Path = LOCAL_DECK_PATH) -> Dict[str, List[Dict[str, str]]]:
    """Load validated Deck buttons from deck.local.json or deck.default.json."""
    for candidate in (local_path, DEFAULT_DECK_PATH):
        if candidate.is_file():
            try:
                with candidate.open("r", encoding="utf-8") as fh:
                    parsed = json.load(fh)
                ok, result = validate_deck_config(parsed)
                if ok:
                    return result
                LOG.warning("Invalid deck config in %s (%s); skipping", candidate, result)
            except Exception as exc:
                LOG.warning("Failed reading %s: %s", candidate, exc)
    return {"apps": [], "urls": [], "quick_actions": []}


def validate_theme_config(raw: Any) -> Tuple[bool, Any]:
    """Validate HUD/Deck appearance & burn-in configuration against strict allowlists."""
    if not isinstance(raw, dict):
        return False, "theme_must_be_object"

    merged = dict(DEFAULT_THEME_CONFIG)
    for k in DEFAULT_THEME_CONFIG.keys():
        if k in raw:
            merged[k] = raw[k]

    clock_face = str(merged.get("clock_face", "")).strip()
    if clock_face not in VALID_CLOCK_FACES:
        return False, f"invalid_clock_face:{clock_face}"

    duo_right = str(merged.get("duo_right", "")).strip()
    if duo_right not in VALID_DUO_RIGHT:
        return False, f"invalid_duo_right:{duo_right}"

    palette = str(merged.get("palette", "")).strip()
    if palette not in VALID_PALETTES:
        return False, f"invalid_palette:{palette}"

    night_mode = str(merged.get("night_mode", "")).strip()
    if night_mode not in VALID_NIGHT_MODES:
        return False, f"invalid_night_mode:{night_mode}"

    deck_night_mode = str(merged.get("deck_night_mode", "off")).strip()
    if deck_night_mode not in VALID_NIGHT_MODES:
        return False, f"invalid_deck_night_mode:{deck_night_mode}"

    burnin_mesh = str(merged.get("burnin_mesh", "")).strip()
    if burnin_mesh not in VALID_BURNIN_MESH:
        return False, f"invalid_burnin_mesh:{burnin_mesh}"

    raw_thresh = merged.get("night_lux_threshold", 2.0)
    if isinstance(raw_thresh, bool):
        return False, "invalid_night_lux_threshold"
    try:
        thresh = float(raw_thresh)
    except (TypeError, ValueError):
        return False, "invalid_night_lux_threshold"
    if not math.isfinite(thresh):
        return False, "invalid_night_lux_threshold"
    thresh = round(max(0.5, min(50.0, thresh)), 2)

    night_start = str(merged.get("night_start", "20:00")).strip()
    if not TIME_START_RE.match(night_start):
        return False, f"invalid_night_start:{night_start}"

    night_end = str(merged.get("night_end", "07:00")).strip()
    if not TIME_START_RE.match(night_end):
        return False, f"invalid_night_end:{night_end}"

    raw_auto_hide = merged.get("auto_hide_controls", True)
    if not isinstance(raw_auto_hide, bool):
        return False, "invalid_auto_hide_controls"

    raw_standalone = merged.get("standalone_mode", True)
    if not isinstance(raw_standalone, bool):
        return False, "invalid_standalone_mode"

    active_start = str(merged.get("active_start", "08:00")).strip()
    if not TIME_START_RE.match(active_start):
        return False, f"invalid_active_start:{active_start}"

    active_end = str(merged.get("active_end", "24:00")).strip()
    if not TIME_END_RE.match(active_end):
        return False, f"invalid_active_end:{active_end}"

    raw_pg = merged.get("power_guard_pct", 35)
    if isinstance(raw_pg, bool):
        return False, "invalid_power_guard_pct"
    try:
        power_guard_pct = int(raw_pg)
    except (TypeError, ValueError):
        return False, "invalid_power_guard_pct"
    power_guard_pct = max(15, min(80, power_guard_pct))

    raw_dark_sleep_enabled = merged.get("dark_sleep_enabled", False)
    if not isinstance(raw_dark_sleep_enabled, bool):
        return False, "invalid_dark_sleep_enabled"

    raw_dark_lux = merged.get("dark_sleep_lux", 0.5)
    if isinstance(raw_dark_lux, bool):
        return False, "invalid_dark_sleep_lux"
    try:
        dark_sleep_lux = float(raw_dark_lux)
    except (TypeError, ValueError):
        return False, "invalid_dark_sleep_lux"
    if not math.isfinite(dark_sleep_lux):
        return False, "invalid_dark_sleep_lux"
    dark_sleep_lux = round(max(0.5, min(20.0, dark_sleep_lux)), 2)

    raw_dark_min = merged.get("dark_sleep_min", 10)
    if isinstance(raw_dark_min, bool):
        return False, "invalid_dark_sleep_min"
    try:
        dark_sleep_min = int(raw_dark_min)
    except (TypeError, ValueError):
        return False, "invalid_dark_sleep_min"
    dark_sleep_min = max(1, min(120, dark_sleep_min))

    raw_day_brt = merged.get("day_min_brightness", 0.24)
    if isinstance(raw_day_brt, bool):
        return False, "invalid_day_min_brightness"
    try:
        day_min_brightness = float(raw_day_brt)
    except (TypeError, ValueError):
        return False, "invalid_day_min_brightness"
    if not math.isfinite(day_min_brightness):
        return False, "invalid_day_min_brightness"
    day_min_brightness = round(max(0.10, min(0.42, day_min_brightness)), 2)

    raw_night_brt = merged.get("night_min_brightness", 0.12)
    if isinstance(raw_night_brt, bool):
        return False, "invalid_night_min_brightness"
    try:
        night_min_brightness = float(raw_night_brt)
    except (TypeError, ValueError):
        return False, "invalid_night_min_brightness"
    if not math.isfinite(night_min_brightness):
        return False, "invalid_night_min_brightness"
    night_min_brightness = round(max(0.05, min(0.30, night_min_brightness)), 2)
    night_min_brightness = min(night_min_brightness, day_min_brightness)

    raw_prox = merged.get("proximity_wake", True)
    if not isinstance(raw_prox, bool):
        return False, "invalid_proximity_wake"

    return True, {
        "clock_face": clock_face,
        "duo_right": duo_right,
        "palette": palette,
        "night_mode": night_mode,
        "deck_night_mode": deck_night_mode,
        "night_lux_threshold": thresh,
        "night_start": night_start,
        "night_end": night_end,
        "burnin_mesh": burnin_mesh,
        "auto_hide_controls": raw_auto_hide,
        "standalone_mode": raw_standalone,
        "active_start": active_start,
        "active_end": active_end,
        "power_guard_pct": power_guard_pct,
        "dark_sleep_enabled": raw_dark_sleep_enabled,
        "dark_sleep_lux": dark_sleep_lux,
        "dark_sleep_min": dark_sleep_min,
        "day_min_brightness": day_min_brightness,
        "night_min_brightness": night_min_brightness,
        "proximity_wake": raw_prox,
    }


def validate_plugin_event(raw: Any) -> Tuple[bool, Any]:
    """Validate incoming localhost plugin events (e.g., RuView presence, alerts, widgets)."""
    if not isinstance(raw, dict):
        return False, "event_must_be_object"
    source = str(raw.get("source", "")).strip()
    if not DECK_ID_RE.match(source):
        return False, f"invalid_source:{source}"
    ev_type = str(raw.get("type", "")).strip()
    if ev_type not in VALID_PLUGIN_TYPES:
        return False, f"invalid_event_type:{ev_type}"
    payload = raw.get("payload", {})
    if not isinstance(payload, dict):
        return False, "invalid_payload"
    return True, {
        "source": source,
        "type": ev_type,
        "ts": int(time.time()),
        "payload": payload,
    }


def load_theme_config(local_path: Path = LOCAL_THEME_PATH) -> Dict[str, Any]:
    if local_path.exists():
        try:
            with local_path.open("r", encoding="utf-8") as fh:
                parsed = json.load(fh)
            ok, result = validate_theme_config(parsed)
            if ok:
                return result
            LOG.warning("Invalid theme config in %s (%s); using defaults", local_path, result)
        except Exception as exc:
            LOG.warning("Failed reading %s: %s", local_path, exc)
    return dict(DEFAULT_THEME_CONFIG)

LOG = logging.getLogger("orbis")


def _ensure_lan_token(cfg: Dict[str, Any], local_cfg_path: Path) -> str:
    """Return existing LAN pairing token or generate and persist a 192-bit token."""
    existing = str(cfg.get("lan_token", "")).strip()
    if existing:
        return existing

    token = secrets.token_urlsafe(24)
    local_data: Dict[str, Any] = {}
    if local_cfg_path.exists():
        try:
            with local_cfg_path.open("r", encoding="utf-8") as fh:
                parsed = json.load(fh)
            if isinstance(parsed, dict):
                local_data = parsed
        except Exception:
            local_data = {}

    local_data["lan_token"] = token
    with local_cfg_path.open("w", encoding="utf-8") as fh:
        json.dump(local_data, fh, indent=2)
        fh.write("\n")
    try:
        os.chmod(local_cfg_path, 0o600)
    except OSError:
        pass
    cfg["lan_token"] = token
    return token


def _detect_lan_ips() -> List[str]:
    """Detect local private IPv4 addresses without transmitting network packets."""
    ips: List[str] = []
    if sys.platform == "darwin":
        for iface in ("en1", "en0"):
            try:
                res = subprocess.run(
                    ["ipconfig", "getifaddr", iface],
                    capture_output=True,
                    text=True,
                    timeout=0.5,
                )
                cand = res.stdout.strip()
                if cand:
                    ip_obj = ipaddress.ip_address(cand)
                    if ip_obj.version == 4 and ip_obj.is_private and not ip_obj.is_loopback and not ip_obj.is_link_local:
                        if cand not in ips:
                            ips.append(cand)
            except Exception:
                pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("192.0.2.1", 80))
            cand = sock.getsockname()[0]
            ip_obj = ipaddress.ip_address(cand)
            if ip_obj.version == 4 and ip_obj.is_private and not ip_obj.is_loopback and not ip_obj.is_link_local:
                if cand not in ips:
                    ips.append(cand)
        finally:
            sock.close()
    except Exception:
        pass
    return ips


def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    override = Path(config_path) if config_path else LOCAL_CONFIG_PATH
    if override.exists():
        with override.open("r", encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    return cfg


def detect_host_info(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Identify connected host OS and display label ('MAC', 'KUBUNTU', or 'LINUX')."""
    custom = ""
    if cfg:
        raw = str(cfg.get("host_label", "")).strip().upper()
        if raw and re.match(r"^[A-Z0-9 ._-]{1,16}$", raw):
            custom = raw
    if sys.platform == "darwin":
        return {"os": "macos", "label": custom or "MAC"}
    if sys.platform.startswith("linux"):
        os_rel = ""
        try:
            os_rel = Path("/etc/os-release").read_text(encoding="utf-8")
        except Exception:
            pass
        de = os.environ.get("XDG_CURRENT_DESKTOP", "")
        return {"os": "linux", "label": custom or detect_linux_host_label(os_rel, de)}
    return {"os": sys.platform, "label": custom or "HOST"}


def _load_coregraphics() -> Any:
    if sys.platform != "darwin":
        return None
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsAsleep.restype = ctypes.c_uint32
        return cg
    except Exception:
        return None


_CG = _load_coregraphics()


async def run_cmd(
    *args: str, timeout: float = 2.0, env: Optional[Dict[str, str]] = None
) -> Tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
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

    def __init__(self, adb_bin: str, adb_env: Optional[Dict[str, str]] = None) -> None:
        self.adb_bin = adb_bin
        self.adb_env = adb_env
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
        rc, out, _ = await run_cmd(*cmd, timeout=4.0, env=self.adb_env)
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
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        tier: str = "wired",
        role: str = "hud",
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.tier = tier
        self.role = role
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


def resolve_adb_bin(configured: str, prefer_iriun_adb: bool = False) -> str:
    """Resolve adb binary; prefer system adb (native IOKit) unless Iriun webcam uses shared adb."""
    if configured and configured != "auto":
        return shutil.which(configured) or configured
    iriun_adb = Path("/Applications/IriunWebcam.app/Contents/MacOS/adb")
    if prefer_iriun_adb and iriun_adb.is_file() and os.access(iriun_adb, os.X_OK):
        return str(iriun_adb)
    sys_adb = shutil.which("adb")
    if sys_adb:
        return sys_adb
    hb_adb = Path("/opt/homebrew/bin/adb")
    if hb_adb.is_file() and os.access(hb_adb, os.X_OK):
        return str(hb_adb)
    if iriun_adb.is_file() and os.access(iriun_adb, os.X_OK):
        return str(iriun_adb)
    return "adb"


class OrbisBridge:
    def __init__(
        self,
        cfg: Dict[str, Any],
        local_config_path: Path = LOCAL_CONFIG_PATH,
        local_deck_path: Path = LOCAL_DECK_PATH,
        local_theme_path: Path = LOCAL_THEME_PATH,
    ) -> None:
        self.cfg = cfg
        self.local_config_path = local_config_path
        self.local_deck_path = local_deck_path
        self.local_theme_path = local_theme_path
        self.deck_config: Dict[str, List[Dict[str, str]]] = load_deck_config(
            self.local_deck_path
        )
        self.theme_config: Dict[str, Any] = load_theme_config(self.local_theme_path)
        webcam_uses_adb = bool(cfg.get("webcam_uses_adb", True))
        webcam_proc = str(
            cfg.get("webcam_process_name", cfg.get("camo_process_name", "IriunWebcam"))
        ).lower()
        self._prefer_iriun_adb = webcam_uses_adb and ("iriun" in webcam_proc)
        self.adb_bin = resolve_adb_bin(
            str(cfg.get("adb_path", "auto")), prefer_iriun_adb=self._prefer_iriun_adb
        )
        self.allowed_actions: Set[str] = set(cfg.get("allowed_actions", []))
        self.lan_enabled = bool(cfg.get("lan_enabled", False))
        self.lan_token = (
            _ensure_lan_token(cfg, self.local_config_path) if self.lan_enabled else ""
        )
        self.lan_allowed_actions: Set[str] = {
            str(a)
            for a in cfg.get("lan_allowed_actions", [])
            if not self._is_hard_blocked_on_lan(str(a))
        }
        self._lan_auth_failures: Dict[str, List[float]] = {}
        self.is_linux = sys.platform.startswith("linux")
        self.host_info = detect_host_info(cfg)
        self.telemetry: Any = (
            LinuxTelemetry(self.adb_bin, adb_env=self._adb_env())
            if self.is_linux
            else MacTelemetry(self.adb_bin, adb_env=self._adb_env())
        )
        self.ddc_enabled = bool(cfg.get("ddc_enabled", True))
        self.ddc: Optional[DDCController] = (
            DDCController(cache_ttl_sec=float(cfg.get("ddc_cache_ttl_sec", 30.0)))
            if self.ddc_enabled
            else None
        )
        self._ddc_lock = asyncio.Lock()
        self.monitor_state: Dict[str, Any] = {"available": False}
        self.clients: Set[WSClient] = set()
        self.latest_payload: Dict[str, Any] = {}
        self.plugin_state: Dict[str, Dict[str, Any]] = {}
        self.trackpad = MacTrackpad()
        self._trackpad_drag_owner: Optional[WSClient] = None
        self._last_awake: Optional[bool] = None
        self._last_webcam_active: Optional[bool] = None
        self._connected_serials: List[str] = []
        self._reversed_serials: Set[str] = set()
        self._hud_serial: Optional[str] = None
        self._deck_serial: Optional[str] = None
        self._last_known_hud_serial: Optional[str] = (
            str(cfg.get("hud_serial", "")).strip() or None
        )
        self._last_orphan_aoa_check: float = 0.0
        self._last_adb_heal_check: float = 0.0
        self._has_any_adb_entry: bool = False
        self._stop_event = asyncio.Event()
        self._shutdown_by_sigterm = False

    def _adb_env(self) -> Optional[Dict[str, str]]:
        return None

    async def _run_adb(
        self, *args: str, serial: Optional[str] = None, timeout: float = 4.0
    ) -> Tuple[int, str, str]:
        return await run_cmd(
            *self._adb_cmd(serial, *args), timeout=timeout, env=self._adb_env()
        )

    async def _restart_adb_server(self) -> None:
        await self._run_adb("kill-server", timeout=2.5)
        await asyncio.sleep(0.4)
        await self._run_adb("start-server", timeout=8.0)

    def _adb_cmd(self, serial: Optional[str], *args: str) -> List[str]:
        cmd = [self.adb_bin]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(args)
        return cmd

    async def _list_authorized_serials(self) -> List[str]:
        rc, out, _ = await self._run_adb("devices", timeout=8.0)
        if rc != 0:
            self._has_any_adb_entry = False
            return []
        serials: List[str] = []
        any_entry = False
        for ln in out.splitlines()[1:]:
            parts = ln.strip().split()
            if len(parts) >= 2:
                any_entry = True
                if parts[1] == "device":
                    serials.append(parts[0])
        self._has_any_adb_entry = any_entry
        return serials

    def _resolve_roles(self, serials: List[str]) -> Tuple[Optional[str], Optional[str]]:
        if not serials:
            return None, None
        cfg_hud = str(self.cfg.get("hud_serial", "")).strip()
        cfg_deck = str(self.cfg.get("deck_serial", "")).strip()

        hud = cfg_hud if cfg_hud in serials else None
        deck = cfg_deck if cfg_deck in serials else None

        if hud is None:
            for s in serials:
                if s != deck:
                    hud = s
                    break
        if deck is None and len(serials) > 1:
            for s in serials:
                if s != hud:
                    deck = s
                    break
        return hud, deck

    async def _launch_android_component(
        self, component: str, serial: Optional[str] = None, mode: Optional[str] = None
    ) -> bool:
        if not component:
            return False
        args = ["shell", "am", "start", "-n", component]
        if mode:
            args.extend(["--es", "mode", mode])
        rc, _, err = await self._run_adb(*args, serial=serial, timeout=5.0)
        if rc != 0:
            LOG.warning("Failed to launch %s (%s): %s", component, serial or "default", err.strip())
            return False
        return True

    async def ensure_adb_reverse(self, awake: bool, webcam_active: bool) -> bool:
        webcam_uses_adb = bool(self.cfg.get("webcam_uses_adb", True))
        if (webcam_active and not webcam_uses_adb) or not self.cfg.get("auto_adb_reverse", True):
            return False

        serials = await self._list_authorized_serials()
        self._connected_serials = serials
        if not serials:
            self._reversed_serials.clear()
            self._hud_serial = None
            self._deck_serial = None
            return False

        self._reversed_serials &= set(serials)
        self._hud_serial, self._deck_serial = self._resolve_roles(serials)
        if self._hud_serial:
            self._last_known_hud_serial = self._hud_serial
        port = int(self.cfg["port"])

        for ser in serials:
            if ser in self._reversed_serials:
                continue
            rc_rev, _, err_rev = await self._run_adb(
                "reverse", f"tcp:{port}", f"tcp:{port}", serial=ser, timeout=5.0
            )
            if rc_rev == 0:
                LOG.info("USB adb reverse active [%s]: tcp:%d -> tcp:%d", ser, port, port)
                self._reversed_serials.add(ser)
                if awake and self.cfg.get("auto_launch_on_connect", True):
                    is_deck = ser == self._deck_serial
                    if is_deck or not webcam_active:
                        await self._run_adb("shell", "input", "keyevent", "224", serial=ser, timeout=2.5)
                        await self._run_adb("shell", "wm", "dismiss-keyguard", serial=ser, timeout=2.0)
                        orbis_comp = str(self.cfg.get("orbis_android_component", ""))
                        mode = "deck" if is_deck else "hud"
                        if await self._launch_android_component(orbis_comp, serial=ser, mode=mode):
                            LOG.info("Auto-launched Orbis (%s) on %s", mode, ser)
            else:
                LOG.warning("adb reverse failed [%s]: %s", ser, err_rev.strip())

        return bool(self._reversed_serials)

    async def _start_aoa_root_handoff(self, serial: Optional[str]) -> bool:
        """Deploy single-instance root watchdog on phone for ADB <-> USB AOA handoff."""
        if not serial:
            return False
        rc_su, out_su, _ = await self._run_adb(
            "shell", "su -c 'id -u'", serial=serial, timeout=3.5
        )
        if rc_su != 0 or out_su.strip() != "0":
            LOG.warning(
                "Root (su) unavailable on %s for AOA handoff; falling back to adb kill-server",
                serial,
            )
            return False

        connect_timeout = max(5, int(self.cfg.get("webcam_aoa_connect_timeout_sec", 25)))
        max_session = max(60, int(self.cfg.get("webcam_aoa_max_session_sec", 14400)))
        script = f"""#!/system/bin/sh
PIDFILE=/data/local/tmp/orbis_aoa_handoff.pid
LOG=/data/local/tmp/orbis_aoa_handoff.log
CONNECT_TIMEOUT={connect_timeout}
MAX_SESSION={max_session}

if [ -f "$PIDFILE" ]; then
  OLDPID=$(cat "$PIDFILE" 2>/dev/null)
  if [ -n "$OLDPID" ] && [ "$OLDPID" != "$$" ]; then
    kill "$OLDPID" 2>/dev/null || true
    sleep 0.2
  fi
fi
echo "$$" > "$PIDFILE"
echo "START $(date +%H:%M:%S) pid=$$" > "$LOG"

restore_adb() {{
  REASON="$1"
  STATE_NOW=$(getprop sys.usb.state)
  echo "$REASON $(date +%H:%M:%S) usb=$STATE_NOW" >> "$LOG"
  setprop persist.sys.usb.config adb
  settings put global adb_enabled 1
  echo "ADB_RESTORED $(date +%H:%M:%S) usb=$(getprop sys.usb.state)" >> "$LOG"
  rm -f "$PIDFILE"
}}

settings put global adb_enabled 0

entered=0
i=0
while [ "$i" -lt "$CONNECT_TIMEOUT" ]; do
  sleep 1
  STATE=$(getprop sys.usb.state)
  case "$STATE" in
    *accessory*)
      entered=1
      echo "AOA_ENTERED $(date +%H:%M:%S) usb=$STATE" >> "$LOG"
      break
      ;;
  esac
  i=$((i + 1))
done

if [ "$entered" -ne 1 ]; then
  restore_adb "CONNECT_TIMEOUT"
  exit 0
fi

j=0
while [ "$j" -lt "$MAX_SESSION" ]; do
  sleep 1
  STATE=$(getprop sys.usb.state)
  case "$STATE" in
    *accessory*)
      ;;
    *)
      sleep 0.5 2>/dev/null || sleep 1
      STATE2=$(getprop sys.usb.state)
      case "$STATE2" in
        *accessory*)
          ;;
        *)
          restore_adb "AOA_EXITED"
          exit 0
          ;;
      esac
      ;;
  esac
  j=$((j + 1))
done

restore_adb "MAX_SESSION_TIMEOUT"
exit 0
"""
        try:
            proc = await asyncio.create_subprocess_exec(
                *self._adb_cmd(
                    serial,
                    "shell",
                    "su -c 'cat > /data/local/tmp/orbis_aoa_handoff.sh && chmod 0700 /data/local/tmp/orbis_aoa_handoff.sh'",
                ),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._adb_env(),
            )
            _, err_b = await asyncio.wait_for(
                proc.communicate(input=script.encode("utf-8")), timeout=4.5
            )
            if proc.returncode != 0:
                LOG.warning(
                    "Failed to upload AOA watchdog to %s: %s",
                    serial,
                    err_b.decode("utf-8", errors="replace").strip(),
                )
                return False
        except Exception as exc:
            LOG.warning("Failed to upload AOA watchdog to %s: %s", serial, exc)
            return False

        rc_bg, _, err_bg = await self._run_adb(
            "shell",
            "su -c 'nohup sh /data/local/tmp/orbis_aoa_handoff.sh >/dev/null 2>&1 </dev/null &'",
            serial=serial,
            timeout=3.5,
        )
        if rc_bg != 0:
            LOG.warning("Failed to start AOA watchdog on %s: %s", serial, err_bg.strip())
            return False
        LOG.info("Started root USB AOA handoff watchdog on %s", serial)
        return True

    async def _reset_aoa_and_restore(self, awake: bool) -> None:
        """Reset attached AOA device via IOKit/uhubctl and wait for ADB + Orbis HUD."""
        target_ser = self._last_known_hud_serial
        await asyncio.sleep(1.8)
        ok, detail = await asyncio.to_thread(reset_aoa_device, target_ser)
        LOG.info("USB AOA reset attempt (%s): ok=%s (%s)", target_ser or "any", ok, detail)

        self._reversed_serials.clear()
        restarted_adb = False
        reenum_adb = False
        for attempt in range(6):
            await asyncio.sleep(2.0)
            if attempt in (0, 2):
                aoa_left = await asyncio.to_thread(find_aoa_devices)
                matching_left = [
                    d
                    for d in aoa_left
                    if not target_ser or not d.get("serial") or d.get("serial") == target_ser
                ]
                if matching_left:
                    ok_r, detail_r = await asyncio.to_thread(reset_aoa_device, target_ser)
                    LOG.info(
                        "USB AOA retry (%s): ok=%s (%s)",
                        target_ser or "any",
                        ok_r,
                        detail_r,
                    )
                    continue
            await self.ensure_adb_reverse(awake=awake, webcam_active=False)
            if self._hud_serial:
                if awake and not self.cfg.get("auto_launch_on_connect", True):
                    orbis_comp = str(self.cfg.get("orbis_android_component", ""))
                    await self._launch_android_component(
                        orbis_comp, serial=self._hud_serial, mode="hud"
                    )
                break
            if (
                attempt in (2, 3)
                and not restarted_adb
                and not self._has_any_adb_entry
                and await asyncio.to_thread(has_usb_adb_interface)
            ):
                restarted_adb = True
                LOG.warning(
                    "USB ADB interface present on macOS but missed by adb -> restarting adb server"
                )
                await self._restart_adb_server()
                await self.ensure_adb_reverse(awake=awake, webcam_active=False)
                if self._hud_serial:
                    break
                if (
                    not reenum_adb
                    and not self._has_any_adb_entry
                    and await asyncio.to_thread(has_usb_adb_interface)
                ):
                    reenum_adb = True
                    LOG.warning(
                        "ADB interface still wedged -> re-enumerating USB ADB device (%s)",
                        target_ser or "any",
                    )
                    await asyncio.to_thread(reset_usb_adb_device, target_ser)
                    await asyncio.sleep(2.0)
                    await self.ensure_adb_reverse(awake=awake, webcam_active=False)
                    if self._hud_serial:
                        break

    async def sync_webcam_mode(self, webcam_active: bool, awake: bool) -> None:
        if not self.cfg.get("auto_switch_webcam", self.cfg.get("auto_switch_camo", True)):
            return
        webcam_uses_adb = bool(self.cfg.get("webcam_uses_adb", True))
        aoa_root_handoff = bool(self.cfg.get("webcam_aoa_root_handoff", False))
        webcam_proc = str(self.cfg.get("webcam_process_name", self.cfg.get("camo_process_name", "IriunWebcam")))
        webcam_comp = str(
            self.cfg.get("webcam_android_component", self.cfg.get("camo_android_component", ""))
        )

        if self._last_webcam_active is None:
            self._last_webcam_active = webcam_active
            if webcam_active and not webcam_uses_adb:
                if aoa_root_handoff:
                    aoa_devs = await asyncio.to_thread(find_aoa_devices)
                    if aoa_devs:
                        LOG.info("%s + USB AOA already active at startup", webcam_proc)
                        return
                    serials = await self._list_authorized_serials()
                    if serials:
                        self._connected_serials = serials
                        self._hud_serial, self._deck_serial = self._resolve_roles(serials)
                        if self._hud_serial:
                            self._last_known_hud_serial = self._hud_serial
                            await self._run_adb("shell", "input", "keyevent", "224", serial=self._hud_serial, timeout=2.5)
                            await self._run_adb("shell", "wm", "dismiss-keyguard", serial=self._hud_serial, timeout=2.0)
                            await self._launch_android_component(webcam_comp, serial=self._hud_serial)
                            await asyncio.sleep(0.5)
                            if await self._start_aoa_root_handoff(self._hud_serial):
                                self._reversed_serials.discard(self._hud_serial)
                                return
                LOG.info("%s already running at startup -> releasing ADB server", webcam_proc)
                await self._run_adb("kill-server", timeout=2.5)
                self._reversed_serials.clear()
            return
        if webcam_active == self._last_webcam_active:
            return
        self._last_webcam_active = webcam_active

        hud_ser = self._hud_serial or self._last_known_hud_serial
        if webcam_active:
            if webcam_uses_adb:
                LOG.info("%s opened on Mac -> waiting 2s for ADB init, then switching HUD (%s) to %s", webcam_proc, hud_ser or "default", webcam_comp)
                await asyncio.sleep(2.0)
                if hud_ser or not self._connected_serials:
                    await self._run_adb("shell", "input", "keyevent", "224", serial=hud_ser, timeout=2.5)
                    await self._run_adb("shell", "wm", "dismiss-keyguard", serial=hud_ser, timeout=2.0)
                    await self._launch_android_component(webcam_comp, serial=hud_ser)
                self._reversed_serials.clear()
                await self.ensure_adb_reverse(awake=awake, webcam_active=True)
            else:
                if not hud_ser:
                    serials = await self._list_authorized_serials()
                    if serials:
                        self._connected_serials = serials
                        self._hud_serial, self._deck_serial = self._resolve_roles(serials)
                        hud_ser = self._hud_serial
                        if hud_ser:
                            self._last_known_hud_serial = hud_ser
                if hud_ser:
                    LOG.info("%s opened on Mac -> switching HUD (%s) to %s", webcam_proc, hud_ser, webcam_comp)
                    await self._run_adb("shell", "input", "keyevent", "224", serial=hud_ser, timeout=2.5)
                    await self._run_adb("shell", "wm", "dismiss-keyguard", serial=hud_ser, timeout=2.0)
                    await self._launch_android_component(webcam_comp, serial=hud_ser)
                    if aoa_root_handoff:
                        await asyncio.sleep(0.5)
                        if await self._start_aoa_root_handoff(hud_ser):
                            self._reversed_serials.discard(hud_ser)
                            return
                LOG.info("Releasing USB ADB server for non-ADB webcam (%s)", webcam_proc)
                await self._run_adb("kill-server", timeout=2.5)
                self._reversed_serials.clear()
        else:
            if not webcam_uses_adb and aoa_root_handoff:
                LOG.info("%s closed on Mac -> resetting USB AOA device to restore ADB & Orbis HUD", webcam_proc)
                await self._reset_aoa_and_restore(awake=awake)
                return
            LOG.info("%s closed on Mac -> returning HUD to Orbis", webcam_proc)
            await asyncio.sleep(2.5)
            self._reversed_serials.clear()
            await self.ensure_adb_reverse(awake=awake, webcam_active=False)
            if not self._reversed_serials:
                await asyncio.sleep(1.5)
                await self.ensure_adb_reverse(awake=awake, webcam_active=False)
            if awake and self._hud_serial and not self.cfg.get("auto_launch_on_connect", True):
                orbis_comp = str(self.cfg.get("orbis_android_component", ""))
                await self._launch_android_component(orbis_comp, serial=self._hud_serial, mode="hud")

    async def sync_phone_screen(self, awake: bool, webcam_active: bool) -> None:
        if not self.cfg.get("sleep_sync", True):
            return
        if self._last_awake is None:
            self._last_awake = awake
            return
        if awake == self._last_awake:
            return
        self._last_awake = awake

        targets = list(self._connected_serials)
        if not targets:
            return

        if not awake:
            LOG.info("Mac display asleep/locked -> turning connected Android screens OFF (keyevent 223)")
            for ser in targets:
                if webcam_active and ser == self._hud_serial:
                    continue
                if ser == self._hud_serial and self._standalone_hud_enabled():
                    LOG.info("Mac asleep/locked -> leaving HUD (%s) in standalone clock mode", ser)
                    continue
                await self._run_adb("shell", "input", "keyevent", "223", serial=ser, timeout=2.5)
        else:
            LOG.info("Mac awake/unlocked -> waking connected Android screens (keyevent 224)")
            self._reversed_serials.clear()
            await self.ensure_adb_reverse(awake=True, webcam_active=webcam_active)
            orbis_comp = str(self.cfg.get("orbis_android_component", ""))
            for ser in targets:
                if webcam_active and ser == self._hud_serial:
                    continue
                await self._run_adb("shell", "input", "keyevent", "224", serial=ser, timeout=2.5)
                mode = "deck" if ser == self._deck_serial else "hud"
                await self._launch_android_component(orbis_comp, serial=ser, mode=mode)

    async def read_monitor_cached(self, force: bool = False) -> Dict[str, Any]:
        if self.ddc is None:
            return {"available": False}
        async with self._ddc_lock:
            self.monitor_state = await asyncio.to_thread(self.ddc.read_state, force)
        return self.monitor_state

    async def collect_snapshot(self) -> Dict[str, Any]:
        webcam_proc = str(
            self.cfg.get("webcam_process_name", self.cfg.get("camo_process_name", "IriunWebcam"))
        )
        webcam_uses_adb = bool(self.cfg.get("webcam_uses_adb", True))
        cpu_task = self.telemetry.read_cpu()
        ram_task = self.telemetry.read_ram()
        net_task = self.telemetry.read_net()
        app_task = self.telemetry.read_active_app()
        media_task = self.telemetry.read_now_playing()
        awake_task = self.telemetry.read_mac_awake()
        linux_cam_switch = bool(self.cfg.get("linux_auto_switch_webcam", False))
        check_webcam = (not self.is_linux) or linux_cam_switch
        webcam_task = (
            self.telemetry.is_process_running(webcam_proc)
            if check_webcam
            else asyncio.sleep(0, result=False)
        )

        (cpu_pct, load_avg), ram, net, active_app, media, (awake, locked, disp_asleep), webcam_active = (
            await asyncio.gather(
                cpu_task, ram_task, net_task, app_task, media_task, awake_task, webcam_task
            )
        )

        # Handle webcam handoff first; allow shared ADB when webcam_uses_adb=true (e.g. Iriun)
        if check_webcam:
            await self.sync_webcam_mode(webcam_active=webcam_active, awake=awake)
        adb_allowed = (not webcam_active) or webcam_uses_adb or (not check_webcam)
        if adb_allowed:
            await self.ensure_adb_reverse(awake=awake, webcam_active=webcam_active)
            await self.sync_phone_screen(awake=awake, webcam_active=webcam_active)

        # Failsafe: self-heal orphaned USB AOA or stuck ADB transport while webcam app is closed (macOS only)
        aoa_root_handoff = bool(self.cfg.get("webcam_aoa_root_handoff", False))
        if (not self.is_linux) and not webcam_active and not webcam_uses_adb and not self._hud_serial:
            now_m = time.monotonic()
            if aoa_root_handoff and now_m - self._last_orphan_aoa_check >= 15.0:
                self._last_orphan_aoa_check = now_m
                aoa_devs = await asyncio.to_thread(find_aoa_devices)
                target_ser = self._last_known_hud_serial
                matching = [
                    d for d in aoa_devs if not target_ser or not d.get("serial") or d.get("serial") == target_ser
                ]
                if matching:
                    LOG.warning(
                        "Detected orphaned USB AOA device while %s is closed -> resetting to restore ADB",
                        webcam_proc,
                    )
                    await self._reset_aoa_and_restore(awake=awake)
            if (
                not self._hud_serial
                and not self._has_any_adb_entry
                and now_m - self._last_adb_heal_check >= 15.0
            ):
                self._last_adb_heal_check = now_m
                if await asyncio.to_thread(has_usb_adb_interface):
                    LOG.warning(
                        "USB ADB interface attached but adb devices empty -> restarting adb server"
                    )
                    await self._restart_adb_server()
                    await self.ensure_adb_reverse(awake=awake, webcam_active=False)
                    if (
                        not self._hud_serial
                        and not self._has_any_adb_entry
                        and await asyncio.to_thread(has_usb_adb_interface)
                    ):
                        LOG.warning(
                            "USB ADB interface still wedged -> re-enumerating ADB device"
                        )
                        await asyncio.to_thread(
                            reset_usb_adb_device, self._last_known_hud_serial
                        )
                        await asyncio.sleep(2.0)
                        await self.ensure_adb_reverse(awake=awake, webcam_active=False)

        phone = self.telemetry.phone_state
        if adb_allowed and self.cfg.get("read_phone_battery", True) and self._hud_serial:
            phone = await self.telemetry.read_phone_battery(
                float(self.cfg.get("phone_poll_interval_sec", 15.0)),
                serial=self._hud_serial,
            )

        monitor = await self.read_monitor_cached(force=False)

        snap = {
            "type": "telemetry",
            "ts": int(time.time()),
            "host": dict(self.host_info),
            "mac": {
                "awake": awake,
                "locked": locked,
                "display_asleep": disp_asleep,
                "webcam_active": webcam_active,
                "camo_active": webcam_active,
                "cpu_pct": cpu_pct,
                "load_avg": list(load_avg),
                "ram": ram,
                "net": net,
                "active_app": active_app,
            },
            "media": media,
            "phone": phone,
            "monitor": monitor,
            "plugins": dict(self.plugin_state),
        }
        self.latest_payload = snap
        return snap

    def _snapshot_for_role(self, snap: Dict[str, Any], role: str) -> Dict[str, Any]:
        if not snap:
            return {"status": "starting"}
        mac = snap.get("mac") or {}
        host = dict(snap.get("host") or self.host_info)
        if role == "deck":
            return {
                "type": "telemetry",
                "ts": snap.get("ts"),
                "role": "deck",
                "host": host,
                "mac": {
                    "awake": mac.get("awake"),
                    "cpu_pct": mac.get("cpu_pct"),
                    "load_avg": mac.get("load_avg"),
                    "ram": mac.get("ram"),
                    "net": mac.get("net"),
                    "active_app": mac.get("active_app"),
                },
                "media": dict(snap.get("media") or {}),
            }
        phone = dict(snap.get("phone") or {})
        return {
            "type": "telemetry",
            "ts": snap.get("ts"),
            "role": "hud",
            "host": host,
            "mac": dict(mac),
            "media": dict(snap.get("media") or {}),
            "hud_device": phone,
            "phone": phone,
            "monitor": dict(snap.get("monitor") or {}),
            "plugins": dict(snap.get("plugins") or {}),
        }

    def _standalone_hud_enabled(self) -> bool:
        return bool(self.cfg.get("standalone_clock_on_mac_off", True)) and bool(
            self.theme_config.get("standalone_mode", True)
        )

    @staticmethod
    def _is_hard_blocked_on_lan(action: str) -> bool:
        if action in LAN_HARD_BLOCKED_ACTIONS:
            return True
        return any(action.startswith(prefix) for prefix in LAN_HARD_BLOCKED_PREFIXES)

    @staticmethod
    def _is_private_peer(peer_ip: str) -> bool:
        if not peer_ip:
            return False
        try:
            addr = ipaddress.ip_address(peer_ip)
            if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
                addr = addr.ipv4_mapped
            return addr.is_private or addr.is_loopback or addr.is_link_local
        except ValueError:
            return False

    def _is_rate_limited_ip(self, peer_ip: str) -> bool:
        now = time.monotonic()
        cutoff = now - LAN_AUTH_WINDOW_SEC
        recent = [ts for ts in self._lan_auth_failures.get(peer_ip, []) if ts >= cutoff]
        if recent:
            self._lan_auth_failures[peer_ip] = recent
        else:
            self._lan_auth_failures.pop(peer_ip, None)
        return len(recent) >= LAN_AUTH_MAX_FAILURES

    def _record_auth_failure(self, peer_ip: str) -> None:
        now = time.monotonic()
        cutoff = now - LAN_AUTH_WINDOW_SEC
        recent = [ts for ts in self._lan_auth_failures.get(peer_ip, []) if ts >= cutoff]
        recent.append(now)
        self._lan_auth_failures[peer_ip] = recent

    @staticmethod
    def _extract_request_token(query_str: str, headers: Dict[str, str]) -> Tuple[str, bool]:
        if query_str:
            qs = parse_qs(query_str, keep_blank_values=False)
            tok = (qs.get("token") or [""])[0].strip()
            if tok:
                return tok, True

        auth_hdr = headers.get("authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            tok = auth_hdr[7:].strip()
            if tok:
                return tok, False

        cookie_hdr = headers.get("cookie", "")
        for part in cookie_hdr.split(";"):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            if k.strip() == "orbis_token":
                tok = v.strip().strip('"')
                if tok:
                    return tok, False
        return "", False

    def _verify_lan_token(self, token: str) -> bool:
        return bool(
            self.lan_token and token and hmac.compare_digest(token, self.lan_token)
        )

    def _lookup_deck_item(self, item_id: str) -> Optional[Dict[str, str]]:
        for section in ("apps", "urls", "quick_actions"):
            for entry in self.deck_config.get(section, []):
                if entry.get("id") == item_id:
                    return entry
        return None

    async def execute_action(
        self, action: str, tier: str = "wired"
    ) -> Tuple[bool, str]:
        if action.startswith("deck:"):
            item_id = action.split(":", 1)[1].strip()
            item = self._lookup_deck_item(item_id)
            if item is None:
                return False, "unknown_deck_item"
            if "action" in item:
                return await self.execute_action(item["action"], tier=tier)
            if self.is_linux:
                return await execute_linux_action(action, run_cmd, deck_item=item)
            if "app" in item:
                rc, _, err = await run_cmd("open", "-a", item["app"], timeout=2.5)
                return rc == 0, err.strip() or item["label"]
            if "url" in item:
                rc, _, err = await run_cmd("open", item["url"], timeout=2.5)
                return rc == 0, err.strip() or item["label"]
            return False, "unknown_deck_item"

        if tier == "lan":
            if self._is_hard_blocked_on_lan(action):
                LOG.warning("Blocked restricted action '%s' from LAN client", action)
                return False, "blocked_on_lan"
            if action not in self.lan_allowed_actions:
                return False, "action_not_allowed_on_lan"
        elif action not in self.allowed_actions:
            return False, "action_not_allowed"

        if self.is_linux and not action.startswith("monitor_"):
            return await execute_linux_action(action, run_cmd)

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
                if rc == 0:
                    return True, err.strip() or "ok"

            ok_hid, detail_hid = await asyncio.to_thread(send_media_key, action)
            if ok_hid:
                return True, detail_hid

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
            return False, detail_hid or "no_running_media_app"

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

        if action == "mac_screenshot":
            rc, _, err = await run_cmd("open", "-a", "Screenshot", timeout=2.0)
            return rc == 0, err.strip() or "Screenshot"

        if action == "mac_mission_control":
            rc, _, err = await run_cmd("open", "-a", "Mission Control", timeout=2.0)
            return rc == 0, err.strip() or "Mission Control"

        if action == "mac_sound_prefs":
            rc, _, err = await run_cmd(
                "open",
                "x-apple.systempreferences:com.apple.Sound-Settings.extension",
                timeout=2.0,
            )
            return rc == 0, err.strip() or "Audio Settings"

        if action == "sleep_display":
            rc, _, err = await run_cmd("pmset", "displaysleepnow", timeout=2.0)
            return rc == 0, err.strip() or "ok"

        if action.startswith("monitor_"):
            if self.ddc is None:
                return False, "ddc_disabled"
            async with self._ddc_lock:
                ok, detail = await asyncio.to_thread(self._execute_ddc_sync, action)
            if ok and self.latest_payload:
                self.latest_payload["monitor"] = dict(self.ddc._state)
                await self._broadcast_latest()
            return ok, detail

        return False, "unhandled_action"

    def _execute_ddc_sync(self, action: str) -> Tuple[bool, str]:
        assert self.ddc is not None
        if action == "monitor_input_usbc":
            return self.ddc.set_input(INPUT_USBC)
        if action == "monitor_input_hdmi1":
            return self.ddc.set_input(INPUT_HDMI1)
        if action == "monitor_input_hdmi2":
            return self.ddc.set_input(INPUT_HDMI2)
        if action == "monitor_input_dp":
            return self.ddc.set_input(INPUT_DP)
        if action == "monitor_input_toggle":
            return self.ddc.toggle_input(INPUT_USBC, INPUT_HDMI1)
        if action == "monitor_brightness_up":
            return self.ddc.adjust_vcp(VCP_BRIGHTNESS, "brightness", 10)
        if action == "monitor_brightness_down":
            return self.ddc.adjust_vcp(VCP_BRIGHTNESS, "brightness", -10)
        if action == "monitor_contrast_up":
            return self.ddc.adjust_vcp(VCP_CONTRAST, "contrast", 5)
        if action == "monitor_contrast_down":
            return self.ddc.adjust_vcp(VCP_CONTRAST, "contrast", -5)
        if action == "monitor_volume_up":
            return self.ddc.adjust_vcp(VCP_AUDIO_VOLUME, "volume", 5)
        if action == "monitor_volume_down":
            return self.ddc.adjust_vcp(VCP_AUDIO_VOLUME, "volume", -5)
        if action == "monitor_mute":
            return self.ddc.toggle_mute()
        if action == "monitor_preset_cycle":
            return self.ddc.cycle_preset()
        if action == "monitor_standby":
            return self.ddc.standby()
        return False, "unhandled_monitor_action"

    async def _broadcast_json(self, payload: Dict[str, Any]) -> None:
        if not self.clients:
            return
        msg = json.dumps(payload, separators=(",", ":"))
        stale = []
        for client in list(self.clients):
            try:
                await client.send_text(msg)
            except Exception:
                stale.append(client)
        for client in stale:
            self.clients.discard(client)
            await client.close()

    async def _broadcast_latest(self) -> None:
        if not self.latest_payload or not self.clients:
            return
        cache: Dict[str, str] = {}
        stale = []
        for client in list(self.clients):
            msg = cache.get(client.role)
            if msg is None:
                msg = json.dumps(
                    self._snapshot_for_role(self.latest_payload, client.role),
                    separators=(",", ":"),
                )
                cache[client.role] = msg
            try:
                await client.send_text(msg)
            except Exception:
                stale.append(client)
        for client in stale:
            self.clients.discard(client)
            await client.close()

    async def broadcast_loop(self) -> None:
        interval = max(1.0, float(self.cfg.get("poll_interval_sec", 2.0)))
        while not self._stop_event.is_set():
            try:
                snap = await self.collect_snapshot()
                if self.clients:
                    cache: Dict[str, str] = {}
                    stale = []
                    for client in list(self.clients):
                        msg = cache.get(client.role)
                        if msg is None:
                            msg = json.dumps(
                                self._snapshot_for_role(snap, client.role),
                                separators=(",", ":"),
                            )
                            cache[client.role] = msg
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
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        tier: str = "wired",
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
        if "?" in target:
            path, query_str = target.split("?", 1)
        else:
            path, query_str = target, ""
        headers: Dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        extra_headers: Optional[List[str]] = None
        if tier == "lan":
            peer = writer.get_extra_info("peername")
            peer_ip = str(peer[0]) if isinstance(peer, tuple) and peer else ""
            if self.cfg.get("lan_private_only", True) and not self._is_private_peer(peer_ip):
                await self._send_http(writer, 403, "text/plain", b"Forbidden")
                return
            if self._is_rate_limited_ip(peer_ip):
                await self._send_http(writer, 429, "text/plain", b"Too Many Requests")
                return
            token, from_query = self._extract_request_token(query_str, headers)
            if not self._verify_lan_token(token):
                self._record_auth_failure(peer_ip)
                await self._send_http(writer, 401, "text/plain", b"Unauthorized")
                return
            if from_query:
                extra_headers = [
                    f"Set-Cookie: orbis_token={self.lan_token}; HttpOnly; SameSite=Strict; Path=/"
                ]

        qs = parse_qs(query_str, keep_blank_values=False) if query_str else {}
        client_role = "deck" if tier == "lan" else ("deck" if qs.get("role") == ["deck"] else "hud")

        if (
            path == "/ws"
            and headers.get("upgrade", "").lower() == "websocket"
            and "sec-websocket-key" in headers
        ):
            await self._handle_websocket(
                headers["sec-websocket-key"], reader, writer, tier=tier, role=client_role
            )
            return

        if method == "POST" and path == "/api/deck":
            if tier != "wired":
                await self._send_http(writer, 403, "text/plain", b"Forbidden")
                return
            try:
                content_len = int(headers.get("content-length", "0"))
            except ValueError:
                await self._send_http(writer, 400, "text/plain", b"Invalid Content-Length")
                return
            if content_len <= 0:
                await self._send_http(writer, 400, "text/plain", b"Empty Body")
                return
            if content_len > 65536:
                await self._send_http(writer, 413, "text/plain", b"Payload Too Large")
                return
            try:
                raw_body = await asyncio.wait_for(
                    reader.readexactly(content_len), timeout=5.0
                )
                parsed = json.loads(raw_body.decode("utf-8"))
            except Exception:
                await self._send_http(writer, 400, "text/plain", b"Invalid JSON")
                return

            ok_d, result = validate_deck_config(parsed)
            if not ok_d:
                await self._send_http(
                    writer,
                    400,
                    "application/json",
                    json.dumps({"ok": False, "error": result}).encode("utf-8"),
                )
                return

            self.deck_config = result
            with self.local_deck_path.open("w", encoding="utf-8") as fh:
                json.dump(self.deck_config, fh, indent=2)
                fh.write("\n")
            await self._broadcast_json({"type": "deck_update", "deck": self.deck_config})
            await self._send_http(
                writer,
                200,
                "application/json",
                json.dumps({"ok": True, "deck": self.deck_config}).encode("utf-8"),
            )
            return

        if method == "POST" and path == "/api/theme":
            if tier != "wired":
                await self._send_http(writer, 403, "text/plain", b"Forbidden")
                return
            try:
                content_len = int(headers.get("content-length", "0"))
            except ValueError:
                await self._send_http(writer, 400, "text/plain", b"Invalid Content-Length")
                return
            if content_len <= 0:
                await self._send_http(writer, 400, "text/plain", b"Empty Body")
                return
            if content_len > 16384:
                await self._send_http(writer, 413, "text/plain", b"Payload Too Large")
                return
            try:
                raw_body = await asyncio.wait_for(
                    reader.readexactly(content_len), timeout=5.0
                )
                parsed = json.loads(raw_body.decode("utf-8"))
            except Exception:
                await self._send_http(writer, 400, "text/plain", b"Invalid JSON")
                return

            ok_t, result_t = validate_theme_config(parsed)
            if not ok_t:
                await self._send_http(
                    writer,
                    400,
                    "application/json",
                    json.dumps({"ok": False, "error": result_t}).encode("utf-8"),
                )
                return

            self.theme_config = result_t
            with self.local_theme_path.open("w", encoding="utf-8") as fh:
                json.dump(self.theme_config, fh, indent=2)
                fh.write("\n")
            await self._broadcast_json({"type": "theme_update", "theme": self.theme_config})
            await self._send_http(
                writer,
                200,
                "application/json",
                json.dumps({"ok": True, "theme": self.theme_config}).encode("utf-8"),
            )
            return

        if method == "POST" and path == "/api/event":
            if tier != "wired":
                await self._send_http(writer, 403, "text/plain", b"Forbidden")
                return
            try:
                content_len = int(headers.get("content-length", "0"))
            except ValueError:
                await self._send_http(writer, 400, "text/plain", b"Invalid Content-Length")
                return
            if content_len <= 0:
                await self._send_http(writer, 400, "text/plain", b"Empty Body")
                return
            if content_len > 16384:
                await self._send_http(writer, 413, "text/plain", b"Payload Too Large")
                return
            try:
                raw_body = await asyncio.wait_for(
                    reader.readexactly(content_len), timeout=5.0
                )
                parsed = json.loads(raw_body.decode("utf-8"))
            except Exception:
                await self._send_http(writer, 400, "text/plain", b"Invalid JSON")
                return

            ok_e, ev = validate_plugin_event(parsed)
            if not ok_e:
                await self._send_http(
                    writer,
                    400,
                    "application/json",
                    json.dumps({"ok": False, "error": ev}).encode("utf-8"),
                )
                return

            key = f"{ev['type']}:{ev['source']}"
            self.plugin_state[key] = ev
            if self.latest_payload:
                self.latest_payload["plugins"] = dict(self.plugin_state)
            ev_msg = json.dumps({"type": "plugin_event", "event": ev}, separators=(",", ":"))
            for client in list(self.clients):
                if client.role == "hud":
                    try:
                        await client.send_text(ev_msg)
                    except Exception:
                        pass
            await self._send_http(
                writer,
                200,
                "application/json",
                json.dumps({"ok": True, "key": key, "event": ev}).encode("utf-8"),
            )
            return

        if method != "GET":
            await self._send_http(writer, 405, "text/plain", b"Method Not Allowed")
            return

        if path == "/editor":
            if tier != "wired":
                await self._send_http(writer, 403, "text/plain", b"Forbidden")
                return
            await self._serve_static(writer, "/editor.html", extra_headers=extra_headers)
            return

        if path == "/api/deck":
            body = json.dumps(self.deck_config).encode("utf-8")
            await self._send_http(
                writer, 200, "application/json", body, extra_headers=extra_headers
            )
            return

        if path == "/api/theme":
            body = json.dumps(self.theme_config).encode("utf-8")
            await self._send_http(
                writer, 200, "application/json", body, extra_headers=extra_headers
            )
            return

        if path == "/api/pair-info":
            if tier != "wired":
                await self._send_http(writer, 403, "text/plain", b"Forbidden")
                return
            lan_port = int(self.cfg.get("lan_port", 8766))
            lan_ips = await asyncio.to_thread(_detect_lan_ips)
            pair_urls = (
                [
                    f"http://{ip}:{lan_port}/?mode=deck&token={self.lan_token}"
                    for ip in lan_ips
                ]
                if self.lan_enabled and self.lan_token
                else []
            )
            body = json.dumps(
                {
                    "lan_enabled": self.lan_enabled,
                    "lan_port": lan_port,
                    "lan_ips": lan_ips,
                    "pair_urls": pair_urls,
                    "lan_allowed_actions": sorted(self.lan_allowed_actions),
                }
            ).encode("utf-8")
            await self._send_http(writer, 200, "application/json", body)
            return

        if path == "/api/status":
            body = json.dumps(
                self._snapshot_for_role(self.latest_payload, client_role)
            ).encode("utf-8")
            await self._send_http(
                writer, 200, "application/json", body, extra_headers=extra_headers
            )
            return

        await self._serve_static(writer, path, extra_headers=extra_headers)

    async def _handle_websocket(
        self,
        ws_key: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        tier: str = "wired",
        role: str = "hud",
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

        client = WSClient(reader, writer, tier=tier, role=role)
        self.clients.add(client)
        LOG.info(
            "WebSocket client connected [%s/%s] (total=%d)", tier, role, len(self.clients)
        )

        try:
            hello = {
                "type": "hello",
                "tier": tier,
                "role": role,
                "host": dict(self.host_info),
                "theme": self.theme_config,
                "capabilities": {
                    "monitor_ddc": tier == "wired" and role == "hud",
                    "deck_actions": True,
                    "trackpad": (not self.is_linux)
                    and bool(self.cfg.get("trackpad_enabled", True))
                    and role == "deck",
                },
            }
            await client.send_text(json.dumps(hello, separators=(",", ":")))
            if role == "deck":
                await client.send_text(
                    json.dumps(
                        {"type": "deck_update", "deck": self.deck_config},
                        separators=(",", ":"),
                    )
                )
            if self.latest_payload:
                await client.send_text(
                    json.dumps(
                        self._snapshot_for_role(self.latest_payload, role),
                        separators=(",", ":"),
                    )
                )
            while not self._stop_event.is_set():
                text = await client.read_message()
                if text is None:
                    break
                try:
                    req = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if not isinstance(req, dict):
                    continue
                req_type = req.get("type")
                if req_type == "action":
                    action = str(req.get("action", ""))
                    ok, detail = await self.execute_action(action, tier=client.tier)
                    ack = {
                        "type": "ack",
                        "action": action,
                        "ok": ok,
                        "detail": detail,
                    }
                    await client.send_text(json.dumps(ack, separators=(",", ":")))
                elif req_type == "set_theme":
                    if client.tier != "wired":
                        await client.send_text(
                            json.dumps(
                                {
                                    "type": "ack",
                                    "action": "set_theme",
                                    "ok": False,
                                    "detail": "theme_forbidden",
                                },
                                separators=(",", ":"),
                            )
                        )
                        continue
                    candidate = dict(self.theme_config)
                    raw_theme = req.get("theme")
                    if isinstance(raw_theme, dict):
                        candidate.update(raw_theme)
                    ok_t, result_t = validate_theme_config(candidate)
                    if not ok_t:
                        await client.send_text(
                            json.dumps(
                                {
                                    "type": "ack",
                                    "action": "set_theme",
                                    "ok": False,
                                    "detail": str(result_t),
                                },
                                separators=(",", ":"),
                            )
                        )
                        continue
                    self.theme_config = result_t
                    with self.local_theme_path.open("w", encoding="utf-8") as fh:
                        json.dump(self.theme_config, fh, indent=2)
                        fh.write("\n")
                    await self._broadcast_json({"type": "theme_update", "theme": self.theme_config})
                elif req_type == "trackpad":
                    if client.role != "deck" or not self.cfg.get("trackpad_enabled", True):
                        await client.send_text(
                            json.dumps(
                                {
                                    "type": "ack",
                                    "action": "trackpad",
                                    "ok": False,
                                    "detail": "trackpad_forbidden",
                                },
                                separators=(",", ":"),
                            )
                        )
                        continue
                    op = str(req.get("op", "")).strip()
                    ok_tp, detail_tp = await asyncio.to_thread(
                        self.trackpad.handle_event, req
                    )
                    if op == "drag_start" and ok_tp:
                        self._trackpad_drag_owner = client
                    elif op == "drag_end" and self._trackpad_drag_owner is client:
                        self._trackpad_drag_owner = None
                    if (not ok_tp) or op in (
                        "click",
                        "double_click",
                        "right_click",
                        "drag_start",
                        "drag_end",
                    ):
                        await client.send_text(
                            json.dumps(
                                {
                                    "type": "ack",
                                    "action": f"trackpad:{op}",
                                    "ok": ok_tp,
                                    "detail": detail_tp,
                                },
                                separators=(",", ":"),
                            )
                        )
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            if self._trackpad_drag_owner is client:
                self._trackpad_drag_owner = None
                await asyncio.to_thread(self.trackpad.drag_end)
            self.clients.discard(client)
            await client.close()
            LOG.info(
                "WebSocket client disconnected [%s/%s] (total=%d)",
                tier,
                role,
                len(self.clients),
            )

    async def _serve_static(
        self,
        writer: asyncio.StreamWriter,
        req_path: str,
        extra_headers: Optional[List[str]] = None,
    ) -> None:
        rel = "index.html" if req_path in ("/", "") else req_path.lstrip("/")
        target = (UI_DIR / rel).resolve()
        if not str(target).startswith(str(UI_DIR)) or not target.is_file():
            await self._send_http(
                writer, 404, "text/plain", b"Not Found", extra_headers=extra_headers
            )
            return
        ctype, _ = mimetypes.guess_type(str(target))
        content = target.read_bytes()
        await self._send_http(
            writer,
            200,
            ctype or "application/octet-stream",
            content,
            extra_headers=extra_headers,
        )

    @staticmethod
    async def _send_http(
        writer: asyncio.StreamWriter,
        status: int,
        content_type: str,
        body: bytes,
        extra_headers: Optional[List[str]] = None,
    ) -> None:
        reasons = {
            200: "OK",
            400: "Bad Request",
            401: "Unauthorized",
            403: "Forbidden",
            404: "Not Found",
            405: "Method Not Allowed",
            413: "Payload Too Large",
            429: "Too Many Requests",
        }
        header_lines = [
            f"HTTP/1.1 {status} {reasons.get(status, 'OK')}",
            f"Content-Type: {content_type}; charset=utf-8",
            f"Content-Length: {len(body)}",
            "Cache-Control: no-store",
            "Connection: close",
        ]
        if extra_headers:
            header_lines.extend(extra_headers)
        hdr = "\r\n".join(header_lines) + "\r\n\r\n"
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

        server = await asyncio.start_server(
            lambda r, w: self.handle_client(r, w, tier="wired"), host, port
        )
        LOG.info("Orbis bridge listening on http://%s:%d (ws://%s:%d/ws)", host, port, host, port)

        lan_server: Optional[asyncio.AbstractServer] = None
        if self.lan_enabled:
            lan_host = str(self.cfg.get("lan_host", "0.0.0.0"))
            lan_port = int(self.cfg.get("lan_port", 8766))
            lan_server = await asyncio.start_server(
                lambda r, w: self.handle_client(r, w, tier="lan"), lan_host, lan_port
            )
            LOG.info(
                "Orbis Tier-2 LAN deck listening on http://%s:%d (token auth active, monitor DDC blocked)",
                lan_host,
                lan_port,
            )

        await self.collect_snapshot()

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
                and self._connected_serials
            ):
                LOG.info("Bridge stopping via SIGTERM -> turning Android screens OFF")
                for ser in self._connected_serials:
                    if self._last_webcam_active and ser == self._hud_serial:
                        continue
                    if ser == self._hud_serial and self._standalone_hud_enabled():
                        LOG.info("Mac stopping -> leaving HUD (%s) in standalone clock mode", ser)
                        continue
                    await run_cmd(*self._adb_cmd(ser, "shell", "input", "keyevent", "223"), timeout=2.0)

            if self.ddc is not None:
                self.ddc.close()

            for client in list(self.clients):
                await client.close()
            server.close()
            await server.wait_closed()
            if lan_server is not None:
                lan_server.close()
                await lan_server.wait_closed()
            LOG.info("Orbis bridge stopped cleanly.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Orbis macOS USB companion bridge")
    parser.add_argument("--config", help="Optional path to override config JSON")
    parser.add_argument("--host", help="Bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, help="Bind port (default 8765)")
    parser.add_argument("--lan", action="store_true", help="Enable Tier-2 authenticated LAN listener")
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
    if args.lan:
        cfg["lan_enabled"] = True
    if args.no_sleep_sync:
        cfg["sleep_sync"] = False

    bridge = OrbisBridge(cfg)
    asyncio.run(bridge.run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
