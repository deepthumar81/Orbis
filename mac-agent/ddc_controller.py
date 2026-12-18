#!/usr/bin/env python3
"""Orbis Zero-Dependency macOS DDC/CI Monitor Controller.

Uses macOS IOKit `IOAVService` (DCPAVServiceProxy) over DisplayPort Alt Mode /
USB-C via Python's built-in `ctypes` — zero pip dependencies and zero external
binaries required.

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


class DDCController:
    """Thread-safe DDC/CI monitor controller with slow caching to avoid I2C contention."""

    def __init__(self, cache_ttl_sec: float = 30.0) -> None:
        self._lock = threading.Lock()
        self._cache_ttl = cache_ttl_sec
        self._last_read_ts = 0.0
        self._av: Optional[int] = None
        self._backend: Optional[_IOKitDDC] = None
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
        try:
            self._backend = _IOKitDDC()
        except Exception as exc:
            LOG.warning("DDC/CI IOKit backend unavailable: %s", exc)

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
            if self._backend and self._av:
                self._backend.release_av_service(self._av)
                self._av = None

    def get_vcp(self, code: int, retries: int = 3) -> Optional[Tuple[int, int]]:
        """Read (current_value, max_value) for a VCP code."""
        with self._lock:
            return self._get_vcp_locked(code, retries=retries)

    def _get_vcp_locked(self, code: int, retries: int = 3) -> Optional[Tuple[int, int]]:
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

    def set_vcp(self, code: int, value: int, retries: int = 3) -> bool:
        """Write a 16-bit VCP value with standard DDC/CI retries."""
        with self._lock:
            return self._set_vcp_locked(code, value, retries=retries)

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
        ok = self.set_vcp(VCP_INPUT_SOURCE, code)
        if ok:
            with self._lock:
                self._state["input_code"] = code
                self._state["input"] = INPUT_CODE_TO_NAME.get(code, f"0x{code:02X}")
        return ok, INPUT_CODE_TO_NAME.get(code, f"0x{code:02X}")

    def toggle_input(self, primary: int = INPUT_USBC, secondary: int = INPUT_HDMI1) -> Tuple[bool, str]:
        cur = self.get_vcp(VCP_INPUT_SOURCE)
        cur_code = cur[0] if cur else self._state.get("input_code")
        target = secondary if cur_code == primary else primary
        return self.set_input(target)

    def adjust_vcp(self, code: int, field: str, delta: int, lo: int = 0, hi: int = 100) -> Tuple[bool, str]:
        cur = self.get_vcp(code)
        base = cur[0] if cur else (self._state.get(field) if self._state.get(field) is not None else 50)
        new_val = max(lo, min(hi, int(base) + delta))
        ok = self.set_vcp(code, new_val)
        if ok:
            with self._lock:
                self._state[field] = new_val
        return ok, f"{field}={new_val}"

    def toggle_mute(self) -> Tuple[bool, str]:
        cur = self.get_vcp(VCP_AUDIO_MUTE)
        currently_muted = (cur[0] == 1) if cur else bool(self._state.get("muted"))
        new_code = 2 if currently_muted else 1
        ok = self.set_vcp(VCP_AUDIO_MUTE, new_code)
        if ok:
            with self._lock:
                self._state["muted"] = (new_code == 1)
        return ok, "muted" if new_code == 1 else "unmuted"

    def cycle_preset(self) -> Tuple[bool, str]:
        cur = self.get_vcp(VCP_COLOR_PRESET)
        cur_code = cur[0] if cur else self._state.get("preset_code")
        idx = PRESET_CYCLE.index(cur_code) if cur_code in PRESET_CYCLE else -1
        nxt = PRESET_CYCLE[(idx + 1) % len(PRESET_CYCLE)]
        ok = self.set_vcp(VCP_COLOR_PRESET, nxt)
        if ok:
            with self._lock:
                self._state["preset_code"] = nxt
                self._state["preset"] = PRESET_NAMES.get(nxt, f"0x{nxt:02X}")
        return ok, PRESET_NAMES.get(nxt, f"0x{nxt:02X}")

    def standby(self) -> Tuple[bool, str]:
        ok = self.set_vcp(VCP_POWER_MODE, 0x04)
        return ok, "standby"


def main() -> int:
    parser = argparse.ArgumentParser(description="Orbis macOS DDC/CI Monitor Controller CLI")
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
