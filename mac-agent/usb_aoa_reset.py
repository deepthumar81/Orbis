#!/usr/bin/env python3
"""Orbis Zero-Dependency macOS USB AOA Detector & Resetter.

Detects Android Open Accessory (AOA) devices (VID 0x18D1, PID 0x2D00/0x2D01) via
macOS IOKit (`IOUSBHostDevice` / `IOUSBDevice`) and resets/re-enumerates them
with `USBDeviceOpenSeize` -> `USBDeviceReEnumerate` -> `ResetDevice` fallback,
plus optional `uhubctl` hub power-cycle fallback.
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
from typing import Any, Dict, List, Optional, Tuple

LOG = logging.getLogger("orbis.aoa")

AOA_VID = 0x18D1
AOA_PIDS = (0x2D00, 0x2D01)

kIOMainPortDefault = 0
kCFStringEncodingUTF8 = 0x08000100
kCFNumberSInt64Type = 4

# UUIDs from macOS SDK IOUSBLib.h and IOCFPlugIn.h
_K_IOUSB_DEVICE_USER_CLIENT_TYPE_BYTES = (
    0x9D, 0xC7, 0xB7, 0x80, 0x9E, 0xC0, 0x11, 0xD4,
    0xA5, 0x4F, 0x00, 0x0A, 0x27, 0x05, 0x28, 0x61,
)
_K_IOCF_PLUGIN_INTERFACE_BYTES = (
    0xC2, 0x44, 0xE8, 0x58, 0x10, 0x9C, 0x11, 0xD4,
    0x91, 0xD4, 0x00, 0x50, 0xE4, 0xC6, 0x42, 0x6F,
)
_K_IOUSB_DEVICE_INTERFACE_187_BYTES = (
    0x3C, 0x9E, 0xE1, 0xEB, 0x24, 0x02, 0x11, 0xB2,
    0x8E, 0x7E, 0x00, 0x0A, 0x27, 0x80, 0x1E, 0x86,
)


class _CFUUIDBytes(ctypes.Structure):
    _fields_ = [(f"b{i}", ctypes.c_uint8) for i in range(16)]


def _make_uuid_bytes(raw: Tuple[int, ...]) -> _CFUUIDBytes:
    return _CFUUIDBytes(*raw)


class _IOKitUSB:
    """Thin ctypes wrapper for IOKit USB enumeration and COM device control."""

    def __init__(self) -> None:
        self.iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        self.cf = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )

        # CoreFoundation helpers
        self.cf.CFRelease.argtypes = [ctypes.c_void_p]
        self.cf.CFRelease.restype = None

        self.cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
        self.cf.CFGetTypeID.restype = ctypes.c_ulong

        self.cf.CFStringGetTypeID.argtypes = []
        self.cf.CFStringGetTypeID.restype = ctypes.c_ulong

        self.cf.CFNumberGetTypeID.argtypes = []
        self.cf.CFNumberGetTypeID.restype = ctypes.c_ulong

        self.cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32
        ]
        self.cf.CFStringCreateWithCString.restype = ctypes.c_void_p

        self.cf.CFStringGetCString.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32
        ]
        self.cf.CFStringGetCString.restype = ctypes.c_bool

        self.cf.CFNumberGetValue.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int64)
        ]
        self.cf.CFNumberGetValue.restype = ctypes.c_bool

        self.cf.CFUUIDCreateFromUUIDBytes.argtypes = [ctypes.c_void_p, _CFUUIDBytes]
        self.cf.CFUUIDCreateFromUUIDBytes.restype = ctypes.c_void_p

        # IOKit helpers
        self.iokit.IOServiceMatching.argtypes = [ctypes.c_char_p]
        self.iokit.IOServiceMatching.restype = ctypes.c_void_p

        self.iokit.IOServiceGetMatchingServices.argtypes = [
            ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        self.iokit.IOServiceGetMatchingServices.restype = ctypes.c_int32

        self.iokit.IOIteratorNext.argtypes = [ctypes.c_uint32]
        self.iokit.IOIteratorNext.restype = ctypes.c_uint32

        self.iokit.IOObjectRelease.argtypes = [ctypes.c_uint32]
        self.iokit.IOObjectRelease.restype = ctypes.c_int32

        self.iokit.IORegistryEntryCreateCFProperty.argtypes = [
            ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32
        ]
        self.iokit.IORegistryEntryCreateCFProperty.restype = ctypes.c_void_p

        self.iokit.IORegistryEntryGetChildIterator.argtypes = [
            ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        self.iokit.IORegistryEntryGetChildIterator.restype = ctypes.c_int32

        self.iokit.IOCreatePlugInInterfaceForService.argtypes = [
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_int32),
        ]
        self.iokit.IOCreatePlugInInterfaceForService.restype = ctypes.c_int32

    def _cfstr(self, text: str) -> ctypes.c_void_p:
        return self.cf.CFStringCreateWithCString(
            None, text.encode("utf-8"), kCFStringEncodingUTF8
        )

    def read_int_prop(self, service: int, key: str) -> Optional[int]:
        cf_key = self._cfstr(key)
        if not cf_key:
            return None
        val_ref = None
        try:
            val_ref = self.iokit.IORegistryEntryCreateCFProperty(service, cf_key, None, 0)
            if not val_ref:
                return None
            if self.cf.CFGetTypeID(val_ref) != self.cf.CFNumberGetTypeID():
                return None
            out = ctypes.c_int64(0)
            if self.cf.CFNumberGetValue(val_ref, kCFNumberSInt64Type, ctypes.byref(out)):
                return int(out.value)
            return None
        finally:
            if val_ref:
                self.cf.CFRelease(val_ref)
            self.cf.CFRelease(cf_key)

    def read_str_prop(self, service: int, key: str) -> Optional[str]:
        cf_key = self._cfstr(key)
        if not cf_key:
            return None
        val_ref = None
        try:
            val_ref = self.iokit.IORegistryEntryCreateCFProperty(service, cf_key, None, 0)
            if not val_ref:
                return None
            if self.cf.CFGetTypeID(val_ref) != self.cf.CFStringGetTypeID():
                return None
            buf = ctypes.create_string_buffer(256)
            if self.cf.CFStringGetCString(val_ref, buf, len(buf), kCFStringEncodingUTF8):
                return buf.value.decode("utf-8", errors="replace")
            return None
        finally:
            if val_ref:
                self.cf.CFRelease(val_ref)
            self.cf.CFRelease(cf_key)

    def _device_has_adb_interface(self, device_service: int) -> bool:
        """Return True if any direct IOService child exposes an ADB interface (255/66/1)."""
        child_iter = ctypes.c_uint32(0)
        kr = self.iokit.IORegistryEntryGetChildIterator(
            device_service, b"IOService", ctypes.byref(child_iter)
        )
        if kr != 0:
            return False
        try:
            while True:
                child = self.iokit.IOIteratorNext(child_iter.value)
                if not child:
                    break
                try:
                    cls = self.read_int_prop(child, "bInterfaceClass")
                    sub = self.read_int_prop(child, "bInterfaceSubClass")
                    proto = self.read_int_prop(child, "bInterfaceProtocol")
                    if cls == 255 and sub == 66 and proto == 1:
                        return True
                finally:
                    self.iokit.IOObjectRelease(child)
        finally:
            self.iokit.IOObjectRelease(child_iter.value)
        return False

    def _iter_usb_devices(self, predicate: Any) -> List[Tuple[int, Dict[str, Any]]]:
        """Return [(io_service, info_dict), ...] matching predicate(service, vid, pid)."""
        results: List[Tuple[int, Dict[str, Any]]] = []
        seen_locations = set()
        for class_name in (b"IOUSBHostDevice", b"IOUSBDevice"):
            matching = self.iokit.IOServiceMatching(class_name)
            if not matching:
                continue
            iterator = ctypes.c_uint32(0)
            kr = self.iokit.IOServiceGetMatchingServices(
                kIOMainPortDefault, matching, ctypes.byref(iterator)
            )
            if kr != 0:
                continue
            try:
                while True:
                    service = self.iokit.IOIteratorNext(iterator.value)
                    if not service:
                        break
                    vid = self.read_int_prop(service, "idVendor")
                    pid = self.read_int_prop(service, "idProduct")
                    serial = self.read_str_prop(service, "USB Serial Number") or ""
                    loc = self.read_int_prop(service, "locationID")
                    if predicate(service, vid, pid):
                        dedup_key = (loc, serial, pid)
                        if dedup_key not in seen_locations:
                            seen_locations.add(dedup_key)
                            results.append(
                                (
                                    service,
                                    {
                                        "vid": f"0x{vid:04x}" if vid is not None else None,
                                        "pid": f"0x{pid:04x}" if pid is not None else None,
                                        "serial": serial,
                                        "location_id": f"0x{loc:08x}" if loc is not None else None,
                                    },
                                )
                            )
                            continue
                    self.iokit.IOObjectRelease(service)
            finally:
                self.iokit.IOObjectRelease(iterator.value)
            if results:
                break
        return results

    def iter_usb_services(self) -> List[Tuple[int, Dict[str, Any]]]:
        """Return [(io_service, info_dict), ...] for AOA devices. Caller releases services."""
        return self._iter_usb_devices(lambda _svc, vid, pid: vid == AOA_VID and pid in AOA_PIDS)

    def iter_adb_device_services(self) -> List[Tuple[int, Dict[str, Any]]]:
        """Return [(io_service, info_dict), ...] for USB devices exposing ADB (255/66/1)."""
        return self._iter_usb_devices(lambda svc, _vid, _pid: self._device_has_adb_interface(svc))

    @staticmethod
    def _vtable(com_ptr: ctypes.c_void_p) -> Any:
        vtbl_ptr = ctypes.c_void_p.from_address(com_ptr.value)
        return ctypes.cast(vtbl_ptr, ctypes.POINTER(ctypes.c_void_p))

    def release_com(self, com_ptr: ctypes.c_void_p) -> None:
        if not com_ptr or not com_ptr.value:
            return
        vtbl = self._vtable(com_ptr)
        fn = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(vtbl[3])
        fn(com_ptr)

    def reset_service(self, service: int) -> Tuple[bool, str]:
        type_uuid = self.cf.CFUUIDCreateFromUUIDBytes(
            None, _make_uuid_bytes(_K_IOUSB_DEVICE_USER_CLIENT_TYPE_BYTES)
        )
        plugin_uuid = self.cf.CFUUIDCreateFromUUIDBytes(
            None, _make_uuid_bytes(_K_IOCF_PLUGIN_INTERFACE_BYTES)
        )
        if not type_uuid or not plugin_uuid:
            if type_uuid:
                self.cf.CFRelease(type_uuid)
            if plugin_uuid:
                self.cf.CFRelease(plugin_uuid)
            return False, "cfuuid_create_failed"

        plugin = ctypes.c_void_p(0)
        dev = ctypes.c_void_p(0)
        score = ctypes.c_int32(0)
        try:
            kr = self.iokit.IOCreatePlugInInterfaceForService(
                service, type_uuid, plugin_uuid, ctypes.byref(plugin), ctypes.byref(score)
            )
            if kr != 0 or not plugin.value:
                return False, f"create_plugin_err=0x{kr & 0xFFFFFFFF:08x}"

            plugin_vtbl = self._vtable(plugin)
            query_fn = ctypes.CFUNCTYPE(
                ctypes.c_int32, ctypes.c_void_p, _CFUUIDBytes, ctypes.POINTER(ctypes.c_void_p)
            )(plugin_vtbl[1])
            hr = query_fn(
                plugin, _make_uuid_bytes(_K_IOUSB_DEVICE_INTERFACE_187_BYTES), ctypes.byref(dev)
            )
            if hr != 0 or not dev.value:
                return False, f"query_interface_err=0x{hr & 0xFFFFFFFF:08x}"

            dev_vtbl = self._vtable(dev)
            fn_open = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p)(dev_vtbl[8])
            fn_close = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p)(dev_vtbl[9])
            fn_reset = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p)(dev_vtbl[25])
            fn_open_seize = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p)(dev_vtbl[29])
            fn_reenum = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_uint32)(
                dev_vtbl[37]
            )

            kr_open = fn_open_seize(dev)
            if kr_open != 0:
                kr_open = fn_open(dev)
            if kr_open != 0:
                return False, f"usb_open_err=0x{kr_open & 0xFFFFFFFF:08x}"

            try:
                kr_reenum = fn_reenum(dev, 0)
                if kr_reenum == 0:
                    return True, "iokit_reenumerate"
                kr_reset = fn_reset(dev)
                if kr_reset == 0:
                    return True, "iokit_reset_device"
                return (
                    False,
                    f"reenum_err=0x{kr_reenum & 0xFFFFFFFF:08x},reset_err=0x{kr_reset & 0xFFFFFFFF:08x}",
                )
            finally:
                fn_close(dev)
        finally:
            self.release_com(dev)
            self.release_com(plugin)
            self.cf.CFRelease(type_uuid)
            self.cf.CFRelease(plugin_uuid)

    def has_adb_interface(self) -> bool:
        """Return True if any attached USB interface advertises ADB (0xFF/0x42/0x01)."""
        for class_name in (b"IOUSBHostInterface", b"IOUSBInterface"):
            matching = self.iokit.IOServiceMatching(class_name)
            if not matching:
                continue
            iterator = ctypes.c_uint32(0)
            kr = self.iokit.IOServiceGetMatchingServices(
                kIOMainPortDefault, matching, ctypes.byref(iterator)
            )
            if kr != 0:
                continue
            try:
                saw_any = False
                while True:
                    iface = self.iokit.IOIteratorNext(iterator.value)
                    if not iface:
                        break
                    saw_any = True
                    try:
                        cls = self.read_int_prop(iface, "bInterfaceClass")
                        sub = self.read_int_prop(iface, "bInterfaceSubClass")
                        proto = self.read_int_prop(iface, "bInterfaceProtocol")
                        if cls == 255 and sub == 66 and proto == 1:
                            return True
                    finally:
                        self.iokit.IOObjectRelease(iface)
                if saw_any:
                    return False
            finally:
                self.iokit.IOObjectRelease(iterator.value)
        return False


def has_usb_adb_interface() -> bool:
    """Return True if an Android ADB USB interface (255/66/1) is attached on macOS."""
    try:
        return _IOKitUSB().has_adb_interface()
    except Exception as exc:
        LOG.debug("has_usb_adb_interface failed: %s", exc)
        return False


def find_aoa_devices() -> List[Dict[str, Any]]:
    """Return attached Google AOA USB devices (0x18D1:0x2D00/0x2D01)."""
    try:
        usb = _IOKitUSB()
        services = usb.iter_usb_services()
        devices: List[Dict[str, Any]] = []
        try:
            devices = [info for _, info in services]
        finally:
            for service, _ in services:
                usb.iokit.IOObjectRelease(service)
        return devices
    except Exception as exc:
        LOG.debug("find_aoa_devices failed: %s", exc)
        return []


def _uhubctl_cycle_aoa(
    target_serial: Optional[str] = None, port_regex: str = r"\[(18d1:2d0[01]\b[^\]]*)\]"
) -> Tuple[bool, str]:
    uhubctl = shutil.which("uhubctl")
    if not uhubctl:
        return False, "uhubctl_not_installed"
    try:
        res = subprocess.run([uhubctl], capture_output=True, text=True, timeout=4.0)
        if res.returncode != 0:
            return False, f"uhubctl_scan_rc={res.returncode}"
    except Exception as exc:
        return False, f"uhubctl_scan_err={exc}"

    current_hub: Optional[str] = None
    matches: List[Tuple[str, str]] = []
    for line in res.stdout.splitlines():
        m_hub = re.match(r"Current status for hub (\S+)", line.strip())
        if m_hub:
            current_hub = m_hub.group(1)
            continue
        m_port = re.match(rf"Port\s+(\d+):.*{port_regex}", line.strip(), re.I)
        if m_port and current_hub:
            desc = m_port.group(2)
            if target_serial and target_serial not in desc:
                continue
            matches.append((current_hub, m_port.group(1)))

    if not matches:
        return False, "uhubctl_no_matching_port"

    details: List[str] = []
    ok_any = False
    for hub, port in matches:
        try:
            cy = subprocess.run(
                [uhubctl, "-l", hub, "-p", port, "-a", "cycle", "-d", "1"],
                capture_output=True,
                text=True,
                timeout=6.0,
            )
            if cy.returncode == 0:
                ok_any = True
                details.append(f"uhubctl_cycle:{hub}p{port}")
            else:
                details.append(f"uhubctl_err:{hub}p{port}={cy.returncode}")
        except Exception as exc:
            details.append(f"uhubctl_exc:{hub}p{port}={exc}")
    return ok_any, ",".join(details)


def _reset_service_list(
    usb: _IOKitUSB,
    services: List[Tuple[int, Dict[str, Any]]],
    target_serial: Optional[str],
    empty_err: str,
    no_match_err: str,
    uhubctl_regex: Optional[str] = None,
) -> Tuple[bool, str]:
    if not services:
        return False, empty_err

    matched: List[Tuple[int, Dict[str, Any]]] = []
    try:
        for service, info in services:
            if target_serial and info.get("serial") and info.get("serial") != target_serial:
                usb.iokit.IOObjectRelease(service)
                continue
            matched.append((service, info))

        if not matched:
            return False, no_match_err

        results: List[str] = []
        any_ok = False
        for service, info in matched:
            try:
                ok, detail = usb.reset_service(service)
                ser_label = info.get("serial") or info.get("location_id") or "unknown"
                results.append(f"{ser_label}:{detail}")
                if ok:
                    any_ok = True
            finally:
                usb.iokit.IOObjectRelease(service)
    except Exception as exc:
        for service, _ in matched:
            try:
                usb.iokit.IOObjectRelease(service)
            except Exception:
                pass
        return False, f"iokit_reset_exc={exc}"

    if any_ok:
        return True, ";".join(results)

    if uhubctl_regex:
        hub_ok, hub_detail = _uhubctl_cycle_aoa(
            target_serial=target_serial, port_regex=uhubctl_regex
        )
        results.append(hub_detail)
        return hub_ok, ";".join(results)
    return False, ";".join(results)


def reset_aoa_device(target_serial: Optional[str] = None) -> Tuple[bool, str]:
    """Reset/re-enumerate attached AOA device(s) to exit USB accessory mode."""
    try:
        usb = _IOKitUSB()
        services = usb.iter_usb_services()
    except Exception as exc:
        return False, f"iokit_init_err={exc}"
    return _reset_service_list(
        usb,
        services,
        target_serial=target_serial,
        empty_err="no_aoa_device",
        no_match_err="no_matching_aoa_device",
        uhubctl_regex=r"\[(18d1:2d0[01]\b[^\]]*)\]",
    )


def reset_usb_adb_device(target_serial: Optional[str] = None) -> Tuple[bool, str]:
    """Reset/re-enumerate attached USB device(s) exposing an ADB interface (255/66/1)."""
    try:
        usb = _IOKitUSB()
        services = usb.iter_adb_device_services()
    except Exception as exc:
        return False, f"iokit_init_err={exc}"
    uhub_rx = rf"\[([0-9a-f]{{4}}:[0-9a-f]{{4}}\s+[^\]]*{re.escape(target_serial)}[^\]]*)\]" if target_serial else None
    return _reset_service_list(
        usb,
        services,
        target_serial=target_serial,
        empty_err="no_adb_usb_device",
        no_match_err="no_matching_adb_usb_device",
        uhubctl_regex=uhub_rx,
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect or reset macOS USB AOA devices.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="List attached AOA (0x18D1:0x2D00/0x2D01) devices")
    sub.add_parser("adb-check", help="Check whether any USB ADB interface is attached")
    p_reset = sub.add_parser("reset", help="Reset/re-enumerate attached AOA device")
    p_reset.add_argument("serial", nargs="?", default=None, help="Optional target USB serial")
    p_reset_adb = sub.add_parser("reset-adb", help="Reset/re-enumerate attached USB ADB device")
    p_reset_adb.add_argument("serial", nargs="?", default=None, help="Optional target USB serial")

    args = parser.parse_args(argv)
    if args.cmd == "list":
        print(json.dumps(find_aoa_devices(), indent=2))
        return 0
    if args.cmd == "adb-check":
        print(json.dumps({"adb_interface_present": has_usb_adb_interface()}))
        return 0
    if args.cmd == "reset":
        ok, detail = reset_aoa_device(target_serial=args.serial)
        print(json.dumps({"ok": ok, "detail": detail}))
        return 0 if ok else 1
    if args.cmd == "reset-adb":
        ok, detail = reset_usb_adb_device(target_serial=args.serial)
        print(json.dumps({"ok": ok, "detail": detail}))
        return 0 if ok else 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
