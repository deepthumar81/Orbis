#!/usr/bin/env python3
"""Orbis Zero-Dependency Cross-Platform DDC/CI Monitor Controller.

On macOS: uses IOKit `IOAVService` (DCPAVServiceProxy) over DisplayPort Alt
Mode / USB-C via Python's built-in `ctypes` — zero pip dependencies and zero
external binaries required.

On Linux: wraps standard `ddcutil` with cached `--bus N` detection (never
blindly probes raw motherboard/SMBus `/dev/i2c-*` buses) and enforces the exact
same VCP allowlist, bounds checks, and EEPROM write cooldowns.

Verified against Acer Nitro XV275K P5 (MCCS 2.1):
  VCP 0x60 Input Source: 0x10=USB-C, 0x11=HDMI 1, 0x12=HDMI 2, 0x0F=DP
  VCP 0x10 Brightness:   0..100
  VCP 0x12 Contrast:     0..100
  VCP 0x14 Color Preset: 0x05(6500K), 0x06(7500K), 0x08(9300K), 0x0B(User)
  VCP 0x62 Audio Volume: 0..100
  VCP 0x8D Audio Mute:   1=Mute, 2=Unmute
  VCP 0xD6 Power Mode:   1=On, 4=Standby, 5=Off
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Optional, Tuple

LOG = logging.getLogger("orbis.ddc")

VCP_BRIGHTNESS = 0x10
VCP_CONTRAST = 0x12
VCP_COLOR_PRESET = 0x14
VCP_INPUT_SOURCE = 0x60
VCP_AUDIO_VOLUME = 0x62
VCP_AUDIO_MUTE = 0x8D
VCP_POWER_MODE = 0xD6

POWER_ON = 0x01
POWER_STANDBY = 0x04

ALLOWED_VCP_CODES = frozenset({
    VCP_BRIGHTNESS,
    VCP_CONTRAST,
    VCP_COLOR_PRESET,
    VCP_INPUT_SOURCE,
    VCP_AUDIO_VOLUME,
    VCP_AUDIO_MUTE,
    VCP_POWER_MODE,
})

DEFAULT_MIN_WRITE_INTERVAL_SEC = 0.5
VCP_COOLDOWN_SEC = {
    VCP_INPUT_SOURCE: 2.0,
    VCP_POWER_MODE: 3.0,
}

INPUT_USBC = 0x10
INPUT_HDMI1 = 0x11
INPUT_HDMI2 = 0x12
INPUT_DP = 0x0F

INPUT_CODE_TO_NAME = {
    INPUT_USBC: "USB-C",
    INPUT_HDMI1: "HDMI 1",
    INPUT_HDMI2: "HDMI 2",
    INPUT_DP: "DP",
}

PRESET_CYCLE = [0x05, 0x06, 0x08, 0x0B]
PRESET_NAMES = {0x05: "6500K", 0x06: "7500K", 0x08: "9300K", 0x0B: "User"}

_VCP_ALLOWED_SETS = {
    VCP_INPUT_SOURCE: frozenset(INPUT_CODE_TO_NAME.keys()),
    VCP_COLOR_PRESET: frozenset(PRESET_CYCLE),
    VCP_AUDIO_MUTE: frozenset({1, 2}),
    VCP_POWER_MODE: frozenset({POWER_ON, POWER_STANDBY}),
}
_VCP_PERCENT_CODES = frozenset({VCP_BRIGHTNESS, VCP_CONTRAST, VCP_AUDIO_VOLUME})


def validate_vcp_write(code: int, value: int) -> Tuple[bool, str]:
    """Validate VCP code against the safe allowlist and hardware bounds."""
    if isinstance(code, bool) or not isinstance(code, int) or code not in ALLOWED_VCP_CODES:
        return False, "vcp_not_allowed"
    if isinstance(value, bool) or not isinstance(value, int):
        return False, "value_out_of_range"
    if code in _VCP_PERCENT_CODES:
        return (True, "ok") if 0 <= value <= 100 else (False, "value_out_of_range")
    allowed = _VCP_ALLOWED_SETS.get(code)
    if allowed is not None:
        return (True, "ok") if value in allowed else (False, "value_out_of_range")
    return False, "vcp_not_allowed"

DDC_CHIP_ADDR = 0x37
DDC_DATA_ADDR = 0x51
DDC_WRITE_ADDR = 0x6E


class _IOKitDDC:
    """Thin ctypes wrapper around macOS IOKit IOAVService I2C DDC/CI calls."""

    def __init__(self) -> None:
        self._iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        self._cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

        self._cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        self._cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self._cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        self._cf.CFStringGetCString.restype = ctypes.c_bool
        self._cf.CFRelease.argtypes = [ctypes.c_void_p]
        self._cf.CFRelease.restype = None

        self._iokit.IOServiceMatching.argtypes = [ctypes.c_char_p]
        self._iokit.IOServiceMatching.restype = ctypes.c_void_p
        self._iokit.IOServiceGetMatchingServices.argtypes = [
            ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        self._iokit.IOServiceGetMatchingServices.restype = ctypes.c_int
        self._iokit.IOIteratorNext.argtypes = [ctypes.c_uint32]
        self._iokit.IOIteratorNext.restype = ctypes.c_uint32
        self._iokit.IOObjectRelease.argtypes = [ctypes.c_uint32]
        self._iokit.IOObjectRelease.restype = ctypes.c_int
        self._iokit.IORegistryEntryCreateCFProperty.argtypes = [
            ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32
        ]
        self._iokit.IORegistryEntryCreateCFProperty.restype = ctypes.c_void_p

        self._iokit.IOAVServiceCreateWithService.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self._iokit.IOAVServiceCreateWithService.restype = ctypes.c_void_p
        self._iokit.IOAVServiceWriteI2C.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32
        ]
        self._iokit.IOAVServiceWriteI2C.restype = ctypes.c_int
        self._iokit.IOAVServiceReadI2C.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32
        ]
        self._iokit.IOAVServiceReadI2C.restype = ctypes.c_int

        self._kCFStringEncodingUTF8 = 0x08000100

    def _get_location_str(self, service: int) -> str:
        key = self._cf.CFStringCreateWithCString(None, b"Location", self._kCFStringEncodingUTF8)
        if not key:
            return ""
        try:
            prop = self._iokit.IORegistryEntryCreateCFProperty(service, key, None, 0)
            if not prop:
                return ""
            try:
                buf = ctypes.create_string_buffer(64)
                if self._cf.CFStringGetCString(prop, buf, 64, self._kCFStringEncodingUTF8):
                    return buf.value.decode("utf-8", errors="replace")
                return ""
            finally:
                self._cf.CFRelease(prop)
        finally:
            self._cf.CFRelease(key)

    def open_external_av_service(self) -> Optional[int]:
        matching = self._iokit.IOServiceMatching(b"DCPAVServiceProxy")
        if not matching:
            return None
        iterator = ctypes.c_uint32(0)
        kr = self._iokit.IOServiceGetMatchingServices(0, matching, ctypes.byref(iterator))
        if kr != 0 or not iterator.value:
            return None

        fallback_svc = 0
        chosen_svc = 0
        try:
            while True:
                svc = self._iokit.IOIteratorNext(iterator.value)
                if not svc:
                    break
                loc = self._get_location_str(svc)
                if loc == "External":
                    chosen_svc = svc
                    break
                if not fallback_svc:
                    fallback_svc = svc
                else:
                    self._iokit.IOObjectRelease(svc)

            target = chosen_svc or fallback_svc
            if not target:
                return None
            av = self._iokit.IOAVServiceCreateWithService(None, target)
            return int(av) if av else None
        finally:
            if chosen_svc:
                self._iokit.IOObjectRelease(chosen_svc)
            if fallback_svc:
                self._iokit.IOObjectRelease(fallback_svc)
            self._iokit.IOObjectRelease(iterator.value)

    def release_av_service(self, av: Optional[int]) -> None:
        if av:
            self._cf.CFRelease(ctypes.c_void_p(av))

    def write_i2c(self, av: int, payload: bytes) -> int:
        buf = (ctypes.c_uint8 * len(payload))(*payload)
        return int(self._iokit.IOAVServiceWriteI2C(
            ctypes.c_void_p(av), DDC_CHIP_ADDR, DDC_DATA_ADDR, buf, len(payload)
        ))

    def read_i2c(self, av: int, length: int = 12) -> Tuple[int, bytes]:
        buf = (ctypes.c_uint8 * length)()
        kr = int(self._iokit.IOAVServiceReadI2C(
            ctypes.c_void_p(av), DDC_CHIP_ADDR, 0x00, buf, length
        ))
        return kr, bytes(buf)


def parse_ddcutil_detect_bus(output: str) -> Optional[int]:
    """Extract the first valid external display I2C bus from `ddcutil detect --brief`.

    Ignores `Invalid display` blocks (such as built-in laptop eDP panels) even
    when they appear before a valid `Display <N>` block.
    """
    if not output:
        return None
    in_valid_display = False
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if re.match(r"^Display\s+\d+", stripped, re.IGNORECASE):
            in_valid_display = True
            continue
        if re.match(r"^Invalid\s+display", stripped, re.IGNORECASE):
            in_valid_display = False
            continue
        if in_valid_display:
            m = re.search(r"I2C bus:\s*/dev/i2c-(\d+)", stripped, re.IGNORECASE)
            if m:
                return int(m.group(1))
    return None


def parse_ddcutil_brief_vcp(output: str, code: int) -> Optional[Tuple[int, int]]:
    """Parse `ddcutil --brief getvcp 0xXX` into (current_value, max_value)."""
    if not output:
        return None
    target_hex = f"{code & 0xFF:02X}"
    for line in output.splitlines():
        parts = line.strip().split()
        if len(parts) < 4 or parts[0].upper() != "VCP":
            continue
        if parts[1].upper() != target_hex:
            continue
        kind = parts[2].upper()
        if kind == "C" and len(parts) >= 5:
            try:
                return int(parts[3]), int(parts[4])
            except ValueError:
                return None
        if kind in ("SNC", "SL"):
            raw_val = parts[3].lower()
            try:
                val = int(raw_val[1:], 16) if raw_val.startswith("x") else int(raw_val, 0)
                return val, 255
            except ValueError:
                return None
    return None


class _LinuxDDC:
    """Thin subprocess wrapper around `ddcutil` with cached display I2C bus."""

    def __init__(self, ddcutil_bin: Optional[str] = None) -> None:
        resolved = ddcutil_bin or shutil.which("ddcutil")
        if not resolved:
            raise RuntimeError("ddcutil_not_found")
        self._bin = resolved
        self._bus: Optional[int] = None

    def open_bus(self, force: bool = False) -> Optional[int]:
        if self._bus is not None and not force:
            return self._bus
        try:
            res = subprocess.run(
                [self._bin, "detect", "--brief"],
                capture_output=True,
                text=True,
                timeout=5.0,
            )
            if res.returncode == 0:
                bus = parse_ddcutil_detect_bus(res.stdout)
                if bus is not None:
                    self._bus = bus
                    return bus
        except Exception as exc:
            LOG.debug("ddcutil detect failed: %s", exc)
        return None

    def get_vcp(self, code: int, retries: int = 2) -> Optional[Tuple[int, int]]:
        for attempt in range(max(1, retries)):
            bus = self.open_bus(force=(attempt > 0))
            if bus is None:
                return None
            try:
                res = subprocess.run(
                    [self._bin, "--bus", str(bus), "--brief", "getvcp", f"0x{code:02X}"],
                    capture_output=True,
                    text=True,
                    timeout=3.5,
                )
                if res.returncode == 0:
                    parsed = parse_ddcutil_brief_vcp(res.stdout, code)
                    if parsed is not None:
                        return parsed
            except Exception as exc:
                LOG.debug("ddcutil getvcp 0x%02X failed: %s", code, exc)
            time.sleep(0.06)
        return None

    def set_vcp(self, code: int, value: int, retries: int = 2) -> bool:
        for attempt in range(max(1, retries)):
            bus = self.open_bus(force=(attempt > 0))
            if bus is None:
                return False
            try:
                res = subprocess.run(
                    [
                        self._bin,
                        "--bus",
                        str(bus),
                        "setvcp",
                        f"0x{code:02X}",
                        f"0x{value:02X}",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=4.0,
                )
                if res.returncode == 0:
                    return True
            except Exception as exc:
                LOG.debug("ddcutil setvcp 0x%02X=0x%02X failed: %s", code, value, exc)
            time.sleep(0.08)
        return False

    def close(self) -> None:
        return None


class DDCController:
    """Thread-safe DDC/CI monitor controller with caching and EEPROM write protection."""

    def __init__(
        self,
        cache_ttl_sec: float = 30.0,
        min_write_interval_sec: float = DEFAULT_MIN_WRITE_INTERVAL_SEC,
        backend: Optional[Any] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._cache_ttl = cache_ttl_sec
        self._min_write_interval = max(
            DEFAULT_MIN_WRITE_INTERVAL_SEC, float(min_write_interval_sec)
        )
        self._last_read_ts = 0.0
        self._last_write_ts: Dict[int, float] = {}
        self._av: Optional[int] = None
        self._backend: Optional[Any] = backend
        self._state: Dict[str, Any] = {
            "available": False,
            "input_code": None,
            "input": None,
            "brightness": None,
            "contrast": None,
            "volume": None,
            "muted": None,
            "preset_code": None,
            "preset": None,
        }
        if self._backend is None:
            if sys.platform == "darwin":
                try:
                    self._backend = _IOKitDDC()
                except Exception as exc:
                    LOG.warning("DDC/CI IOKit backend unavailable: %s", exc)
            elif sys.platform.startswith("linux"):
                try:
                    self._backend = _LinuxDDC()
                except Exception as exc:
                    LOG.warning("DDC/CI Linux ddcutil backend unavailable: %s", exc)
            else:
                LOG.info("DDC/CI backend not configured for platform: %s", sys.platform)

    def _is_high_level_backend(self) -> bool:
        return (
            self._backend is not None
            and hasattr(self._backend, "get_vcp")
            and hasattr(self._backend, "set_vcp")
        )

    def _ensure_av(self, reopen: bool = False) -> Optional[int]:
        if self._backend is None:
            return None
        if reopen and self._av:
            self._backend.release_av_service(self._av)
            self._av = None
        if not self._av:
            self._av = self._backend.open_external_av_service()
        return self._av

    def close(self) -> None:
        with self._lock:
            if self._backend:
                if self._av and hasattr(self._backend, "release_av_service"):
                    self._backend.release_av_service(self._av)
                    self._av = None
                elif hasattr(self._backend, "close"):
                    self._backend.close()

    def get_vcp(self, code: int, retries: int = 3) -> Optional[Tuple[int, int]]:
        """Read (current_value, max_value) for a VCP code."""
        with self._lock:
            return self._get_vcp_locked(code, retries=retries)

    def _get_vcp_locked(self, code: int, retries: int = 3) -> Optional[Tuple[int, int]]:
        if isinstance(code, bool) or not isinstance(code, int) or code not in ALLOWED_VCP_CODES:
            LOG.warning("Blocked DDC/CI read for disallowed VCP code: %r", code)
            return None
        if self._is_high_level_backend():
            return self._backend.get_vcp(code, retries=min(retries, 2))  # type: ignore[union-attr]
        av = self._ensure_av()
        if not av or self._backend is None:
            return None
        chk = DDC_WRITE_ADDR ^ DDC_DATA_ADDR ^ 0x82 ^ 0x01 ^ code
        packet = bytes([0x82, 0x01, code & 0xFF, chk & 0xFF])

        for attempt in range(retries):
            if attempt > 0:
                av = self._ensure_av(reopen=(attempt == retries - 1))
                if not av:
                    return None
            kr_w = self._backend.write_i2c(av, packet)
            if kr_w != 0:
                time.sleep(0.06)
                continue
            time.sleep(0.06)
            kr_r, data = self._backend.read_i2c(av, 12)
            if kr_r == 0 and len(data) >= 10 and data[2] == 0x02 and data[3] == 0x00 and data[4] == (code & 0xFF):
                max_val = (data[6] << 8) | data[7]
                cur_val = (data[8] << 8) | data[9]
                return cur_val, max_val
            time.sleep(0.05)
        return None

    def set_vcp_checked(self, code: int, value: int, retries: int = 3) -> Tuple[bool, str]:
        """Validate, rate-limit, and write a 16-bit VCP value safely."""
        with self._lock:
            return self._set_vcp_checked_locked(code, value, retries=retries)

    def _set_vcp_checked_locked(
        self, code: int, value: int, retries: int = 3
    ) -> Tuple[bool, str]:
        ok_v, reason = validate_vcp_write(code, value)
        if not ok_v:
            LOG.warning("Blocked DDC/CI write VCP 0x%02X=%r (%s)", code, value, reason)
            return False, reason

        now = time.monotonic()
        cooldown = max(
            self._min_write_interval, VCP_COOLDOWN_SEC.get(code, self._min_write_interval)
        )
        last_ts = self._last_write_ts.get(code)
        if last_ts is not None and (now - last_ts) < cooldown:
            LOG.debug(
                "Rate-limited DDC/CI write VCP 0x%02X=%d (%.2fs < %.2fs)",
                code,
                value,
                now - last_ts,
                cooldown,
            )
            return False, "rate_limited"

        if self._is_high_level_backend():
            self._last_write_ts[code] = time.monotonic()
            ok = bool(self._backend.set_vcp(code, value, retries=min(retries, 2)))  # type: ignore[union-attr]
            return (True, "ok") if ok else (False, "ddcutil_write_failed")

        av = self._ensure_av()
        if not av or self._backend is None:
            return False, "ddc_unavailable"

        self._last_write_ts[code] = time.monotonic()
        ok = self._set_vcp_locked(code, value, retries=retries)
        return (True, "ok") if ok else (False, "i2c_write_failed")

    def set_vcp(self, code: int, value: int, retries: int = 3) -> bool:
        """Write a 16-bit VCP value with validation, rate-limiting, and retries."""
        return self.set_vcp_checked(code, value, retries=retries)[0]

    def _set_vcp_locked(self, code: int, value: int, retries: int = 3) -> bool:
        av = self._ensure_av()
        if not av or self._backend is None:
            return False
        hi = (value >> 8) & 0xFF
        lo = value & 0xFF
        chk = DDC_WRITE_ADDR ^ DDC_DATA_ADDR ^ 0x84 ^ 0x03 ^ (code & 0xFF) ^ hi ^ lo
        packet = bytes([0x84, 0x03, code & 0xFF, hi, lo, chk & 0xFF])

        ok = False
        for attempt in range(retries):
            if attempt == 2:
                av = self._ensure_av(reopen=True)
                if not av:
                    return False
            kr = self._backend.write_i2c(av, packet)
            if kr == 0:
                ok = True
            time.sleep(0.055)
            if ok and attempt >= 1:
                break
        return ok

    def read_state(self, force: bool = False) -> Dict[str, Any]:
        """Returns cached monitor state; queries I2C only every cache_ttl_sec or when forced."""
        now = time.monotonic()
        if not force and (now - self._last_read_ts) < self._cache_ttl:
            return dict(self._state)

        with self._lock:
            now = time.monotonic()
            if not force and (now - self._last_read_ts) < self._cache_ttl:
                return dict(self._state)
            self._last_read_ts = now

            inp = self._get_vcp_locked(VCP_INPUT_SOURCE)
            brt = self._get_vcp_locked(VCP_BRIGHTNESS)
            con = self._get_vcp_locked(VCP_CONTRAST)
            vol = self._get_vcp_locked(VCP_AUDIO_VOLUME)
            mut = self._get_vcp_locked(VCP_AUDIO_MUTE)
            pre = self._get_vcp_locked(VCP_COLOR_PRESET)

            available = any(x is not None for x in (inp, brt, con, vol))
            input_code = inp[0] if inp else self._state.get("input_code")
            preset_code = pre[0] if pre else self._state.get("preset_code")

            self._state = {
                "available": available,
                "input_code": input_code,
                "input": INPUT_CODE_TO_NAME.get(input_code, f"0x{input_code:02X}") if input_code is not None else None,
                "brightness": brt[0] if brt else self._state.get("brightness"),
                "contrast": con[0] if con else self._state.get("contrast"),
                "volume": vol[0] if vol else self._state.get("volume"),
                "muted": (mut[0] == 1) if mut else self._state.get("muted"),
                "preset_code": preset_code,
                "preset": PRESET_NAMES.get(preset_code, f"0x{preset_code:02X}") if preset_code is not None else None,
            }
            return dict(self._state)

    def set_input(self, code: int) -> Tuple[bool, str]:
        ok_v, reason = validate_vcp_write(VCP_INPUT_SOURCE, code)
        if not ok_v:
            return False, reason
        name = INPUT_CODE_TO_NAME.get(code, f"0x{code:02X}")
        cur = self.get_vcp(VCP_INPUT_SOURCE)
        cur_code = cur[0] if cur else self._state.get("input_code")
        if cur_code == code:
            return True, f"{name} (unchanged)"
        ok, err_reason = self.set_vcp_checked(VCP_INPUT_SOURCE, code)
        if ok:
            with self._lock:
                self._state["input_code"] = code
                self._state["input"] = name
            return True, name
        return False, err_reason

    def toggle_input(self, primary: int = INPUT_USBC, secondary: int = INPUT_HDMI1) -> Tuple[bool, str]:
        cur = self.get_vcp(VCP_INPUT_SOURCE)
        cur_code = cur[0] if cur else self._state.get("input_code")
        target = secondary if cur_code == primary else primary
        return self.set_input(target)

    def adjust_vcp(self, code: int, field: str, delta: int, lo: int = 0, hi: int = 100) -> Tuple[bool, str]:
        cur = self.get_vcp(code)
        if cur is not None:
            base = cur[0]
            has_known = True
        elif self._state.get(field) is not None:
            base = int(self._state[field])
            has_known = True
        else:
            base = 50
            has_known = False
        new_val = max(lo, min(hi, int(base) + delta))
        if has_known and new_val == int(base):
            return True, f"{field}={new_val} (unchanged)"
        ok, err_reason = self.set_vcp_checked(code, new_val)
        if ok:
            with self._lock:
                self._state[field] = new_val
            return True, f"{field}={new_val}"
        return False, err_reason

    def toggle_mute(self) -> Tuple[bool, str]:
        cur = self.get_vcp(VCP_AUDIO_MUTE)
        currently_muted = (cur[0] == 1) if cur else bool(self._state.get("muted"))
        new_code = 2 if currently_muted else 1
        ok, err_reason = self.set_vcp_checked(VCP_AUDIO_MUTE, new_code)
        if ok:
            with self._lock:
                self._state["muted"] = (new_code == 1)
            return True, "muted" if new_code == 1 else "unmuted"
        return False, err_reason

    def cycle_preset(self) -> Tuple[bool, str]:
        cur = self.get_vcp(VCP_COLOR_PRESET)
        cur_code = cur[0] if cur else self._state.get("preset_code")
        idx = PRESET_CYCLE.index(cur_code) if cur_code in PRESET_CYCLE else -1
        nxt = PRESET_CYCLE[(idx + 1) % len(PRESET_CYCLE)]
        name = PRESET_NAMES.get(nxt, f"0x{nxt:02X}")
        if cur_code == nxt:
            return True, f"{name} (unchanged)"
        ok, err_reason = self.set_vcp_checked(VCP_COLOR_PRESET, nxt)
        if ok:
            with self._lock:
                self._state["preset_code"] = nxt
                self._state["preset"] = name
            return True, name
        return False, err_reason

    def standby(self) -> Tuple[bool, str]:
        ok, err_reason = self.set_vcp_checked(VCP_POWER_MODE, POWER_STANDBY)
        return (True, "standby") if ok else (False, err_reason)


def main() -> int:
    parser = argparse.ArgumentParser(description="Orbis DDC/CI Monitor Controller CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Read current monitor VCP status (read-only)")
    t = sub.add_parser("test-input-revert", help="Safe 2-way input test: switch to HDMI 1, wait N sec, auto-revert to USB-C")
    t.add_argument("--wait", type=float, default=5.0, help="Seconds before reverting to USB-C (default 5.0)")
    args = parser.parse_args()

    ctrl = DDCController(cache_ttl_sec=0.0)
    try:
        if args.cmd == "status":
            print(json.dumps(ctrl.read_state(force=True), indent=2))
            return 0
        if args.cmd == "test-input-revert":
            before = ctrl.get_vcp(VCP_INPUT_SOURCE)
            print(f"Before: {before}")
            try:
                ok_to = ctrl.set_vcp(VCP_INPUT_SOURCE, INPUT_HDMI1)
                print(f"Sent VCP 0x60 = 0x11 (HDMI 1): ok={ok_to}")
                time.sleep(args.wait)
                mid = ctrl.get_vcp(VCP_INPUT_SOURCE)
                print(f"During HDMI 1 (t+{args.wait:.1f}s): {mid}")
            finally:
                ok_back = ctrl.set_vcp(VCP_INPUT_SOURCE, INPUT_USBC)
                print(f"Reverted VCP 0x60 = 0x10 (USB-C): ok={ok_back}")
                time.sleep(1.0)
                after = ctrl.get_vcp(VCP_INPUT_SOURCE)
                print(f"After revert: {after}")
            return 0
    finally:
        ctrl.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
