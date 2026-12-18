#!/usr/bin/env python3
"""Native macOS IOKit HID media keys and CoreGraphics Magic Trackpad backend."""

from __future__ import annotations

import ctypes
import math
import threading
from typing import Any, Dict, Tuple

# CoreGraphics / IOKit constants verified against MacOSX.sdk headers
kCGHIDEventTap = 0
kCGMouseButtonLeft = 0
kCGMouseButtonRight = 1
kCGScrollEventUnitPixel = 0
kCGMouseEventClickState = 1

kCGEventLeftMouseDown = 1
kCGEventLeftMouseUp = 2
kCGEventRightMouseDown = 3
kCGEventRightMouseUp = 4
kCGEventMouseMoved = 5
kCGEventLeftMouseDragged = 6

NX_SYSDEFINED = 14
NX_SUBTYPE_AUX_CONTROL_BUTTONS = 8
kNXEventDataVersion = 2
kIOHIDParamConnectType = 1

NX_KEYTYPE_PLAY = 16
NX_KEYTYPE_NEXT = 17
NX_KEYTYPE_PREVIOUS = 18

MEDIA_KEY_MAP: Dict[str, int] = {
    "media_play_pause": NX_KEYTYPE_PLAY,
    "media_next": NX_KEYTYPE_NEXT,
    "media_prev": NX_KEYTYPE_PREVIOUS,
}

MAX_MOVE_DELTA = 250.0
MAX_SCROLL_DELTA = 120.0


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


class IOGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int16), ("y", ctypes.c_int16)]


class NXCompoundEventData(ctypes.Structure):
    _fields_ = [
        ("reserved", ctypes.c_int16),
        ("subType", ctypes.c_int16),
        ("L", ctypes.c_int32 * 11),
    ]


class NXEventDataUnion(ctypes.Union):
    _fields_ = [
        ("compound", NXCompoundEventData),
        ("_raw", ctypes.c_uint8 * 64),
    ]


class _MacFrameworks:
    """Lazy loader for CoreGraphics, CoreFoundation, IOKit, and ApplicationServices."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded = False
        self.cg = None
        self.cf = None
        self.iokit = None
        self.libc = None
        self.app_services = None

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            app_services = ctypes.CDLL(
                "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
            )

            cf.CFRelease.argtypes = [ctypes.c_void_p]
            cf.CFRelease.restype = None

            app_services.AXIsProcessTrusted.argtypes = []
            app_services.AXIsProcessTrusted.restype = ctypes.c_bool

            cg.CGEventCreate.argtypes = [ctypes.c_void_p]
            cg.CGEventCreate.restype = ctypes.c_void_p
            cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
            cg.CGEventGetLocation.restype = CGPoint
            cg.CGEventCreateMouseEvent.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint32,
                CGPoint,
                ctypes.c_uint32,
            ]
            cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
            cg.CGEventCreateScrollWheelEvent2.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_int32,
            ]
            cg.CGEventCreateScrollWheelEvent2.restype = ctypes.c_void_p
            cg.CGEventSetIntegerValueField.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_int64,
            ]
            cg.CGEventSetIntegerValueField.restype = None
            cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
            cg.CGEventPost.restype = None
            cg.CGMainDisplayID.argtypes = []
            cg.CGMainDisplayID.restype = ctypes.c_uint32
            cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
            cg.CGDisplayBounds.restype = CGRect
            cg.CGGetActiveDisplayList.argtypes = [
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint32),
            ]
            cg.CGGetActiveDisplayList.restype = ctypes.c_int32

            libc.mach_task_self.argtypes = []
            libc.mach_task_self.restype = ctypes.c_uint32

            iokit.IOServiceMatching.argtypes = [ctypes.c_char_p]
            iokit.IOServiceMatching.restype = ctypes.c_void_p
            iokit.IOServiceGetMatchingService.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
            iokit.IOServiceGetMatchingService.restype = ctypes.c_uint32
            iokit.IOServiceOpen.argtypes = [
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint32),
            ]
            iokit.IOServiceOpen.restype = ctypes.c_int32
            iokit.IOServiceClose.argtypes = [ctypes.c_uint32]
            iokit.IOServiceClose.restype = ctypes.c_int32
            iokit.IOHIDPostEvent.argtypes = [
                ctypes.c_uint32,
                ctypes.c_uint32,
                IOGPoint,
                ctypes.POINTER(NXEventDataUnion),
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_uint32,
            ]
            iokit.IOHIDPostEvent.restype = ctypes.c_int32

            self.cg = cg
            self.cf = cf
            self.iokit = iokit
            self.libc = libc
            self.app_services = app_services
            self._loaded = True


_FW = _MacFrameworks()


def is_accessibility_trusted() -> bool:
    try:
        _FW.ensure_loaded()
        return bool(_FW.app_services.AXIsProcessTrusted())
    except Exception:
        return False


def send_media_key(action: str) -> Tuple[bool, str]:
    """Post a system-wide macOS media key event (Works for Chrome/YouTube/Spotify/Music)."""
    key_code = MEDIA_KEY_MAP.get(action)
    if key_code is None:
        return False, "unknown_media_key"

    try:
        _FW.ensure_loaded()
        iokit = _FW.iokit
        libc = _FW.libc
        matching = iokit.IOServiceMatching(b"IOHIDSystem")
        svc = iokit.IOServiceGetMatchingService(0, matching)
        if not svc:
            return False, "iohid_service_unavailable"

        conn = ctypes.c_uint32(0)
        kr_open = int(iokit.IOServiceOpen(svc, libc.mach_task_self(), kIOHIDParamConnectType, ctypes.byref(conn)))
        if kr_open != 0 or not conn.value:
            return False, f"hid_open_err_{kr_open}"

        try:
            loc = IOGPoint(0, 0)
            for key_state in (0x0A, 0x0B):  # down, up
                ev = NXEventDataUnion()
                ctypes.memset(ctypes.byref(ev), 0, ctypes.sizeof(ev))
                ev.compound.reserved = 0
                ev.compound.subType = NX_SUBTYPE_AUX_CONTROL_BUTTONS
                ev.compound.L[0] = (key_code << 16) | (key_state << 8)
                kr = int(
                    iokit.IOHIDPostEvent(
                        conn.value,
                        NX_SYSDEFINED,
                        loc,
                        ctypes.byref(ev),
                        kNXEventDataVersion,
                        0,
                        0,
                    )
                )
                if kr != 0:
                    return False, f"hid_err_{kr}"
            return True, action
        finally:
            iokit.IOServiceClose(conn.value)
    except Exception as exc:
        return False, f"hid_exception:{exc}"


def _clamp_finite(val: Any, limit: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num):
        return 0.0
    return max(-limit, min(limit, num))


class MacTrackpad:
    """Thread-safe CoreGraphics relative cursor, click, drag, and 2-finger scroll injector."""

    def __init__(self, fw: _MacFrameworks = _FW) -> None:
        self._fw = fw
        self._lock = threading.Lock()
        self._drag_active = False

    def _current_cursor(self) -> Tuple[float, float]:
        self._fw.ensure_loaded()
        ev = self._fw.cg.CGEventCreate(None)
        if not ev:
            return 0.0, 0.0
        try:
            pt = self._fw.cg.CGEventGetLocation(ev)
            return float(pt.x), float(pt.y)
        finally:
            self._fw.cf.CFRelease(ev)

    def _combined_display_bounds(self) -> Tuple[float, float, float, float]:
        self._fw.ensure_loaded()
        cg = self._fw.cg
        ids = (ctypes.c_uint32 * 16)()
        count = ctypes.c_uint32(0)
        rc = int(cg.CGGetActiveDisplayList(16, ids, ctypes.byref(count)))
        rects = []
        if rc == 0 and count.value > 0:
            for idx in range(min(16, int(count.value))):
                rects.append(cg.CGDisplayBounds(ids[idx]))
        else:
            rects.append(cg.CGDisplayBounds(cg.CGMainDisplayID()))

        min_x = min(float(r.origin.x) for r in rects)
        min_y = min(float(r.origin.y) for r in rects)
        max_x = max(float(r.origin.x + r.size.width) for r in rects)
        max_y = max(float(r.origin.y + r.size.height) for r in rects)
        return min_x, min_y, max(min_x, max_x - 1.0), max(min_y, max_y - 1.0)

    def _post_mouse(self, ev_type: int, x: float, y: float, button: int, click_state: int = 1) -> bool:
        self._fw.ensure_loaded()
        ev = self._fw.cg.CGEventCreateMouseEvent(None, ev_type, CGPoint(x, y), button)
        if not ev:
            return False
        try:
            if click_state >= 2:
                self._fw.cg.CGEventSetIntegerValueField(ev, kCGMouseEventClickState, click_state)
            self._fw.cg.CGEventPost(kCGHIDEventTap, ev)
            return True
        finally:
            self._fw.cf.CFRelease(ev)

    def move_relative(self, dx: Any, dy: Any) -> Tuple[bool, str]:
        mdx = _clamp_finite(dx, MAX_MOVE_DELTA)
        mdy = _clamp_finite(dy, MAX_MOVE_DELTA)
        with self._lock:
            cx, cy = self._current_cursor()
            min_x, min_y, max_x, max_y = self._combined_display_bounds()
            nx = max(min_x, min(max_x, cx + mdx))
            ny = max(min_y, min(max_y, cy + mdy))
            ev_type = kCGEventLeftMouseDragged if self._drag_active else kCGEventMouseMoved
            ok = self._post_mouse(ev_type, nx, ny, kCGMouseButtonLeft)
            return (True, "ok") if ok else (False, "cgevent_failed")

    def click(self, button: str = "left", clicks: int = 1) -> Tuple[bool, str]:
        is_right = button == "right"
        down_t = kCGEventRightMouseDown if is_right else kCGEventLeftMouseDown
        up_t = kCGEventRightMouseUp if is_right else kCGEventLeftMouseUp
        btn = kCGMouseButtonRight if is_right else kCGMouseButtonLeft
        count = 2 if clicks == 2 else 1

        with self._lock:
            if self._drag_active and not is_right:
                cx, cy = self._current_cursor()
                self._post_mouse(kCGEventLeftMouseUp, cx, cy, kCGMouseButtonLeft)
                self._drag_active = False
            cx, cy = self._current_cursor()
            for state in range(1, count + 1):
                if not self._post_mouse(down_t, cx, cy, btn, click_state=state):
                    return False, "cgevent_failed"
                if not self._post_mouse(up_t, cx, cy, btn, click_state=state):
                    return False, "cgevent_failed"
            label = "right_click" if is_right else ("double_click" if count == 2 else "click")
            return True, label

    def drag_start(self) -> Tuple[bool, str]:
        with self._lock:
            if self._drag_active:
                return True, "drag_active"
            cx, cy = self._current_cursor()
            if not self._post_mouse(kCGEventLeftMouseDown, cx, cy, kCGMouseButtonLeft):
                return False, "cgevent_failed"
            self._drag_active = True
            return True, "drag_start"

    def drag_end(self) -> Tuple[bool, str]:
        with self._lock:
            if not self._drag_active:
                return True, "drag_idle"
            cx, cy = self._current_cursor()
            ok = self._post_mouse(kCGEventLeftMouseUp, cx, cy, kCGMouseButtonLeft)
            self._drag_active = False
            return (True, "drag_end") if ok else (False, "cgevent_failed")

    def scroll(self, dx: Any, dy: Any) -> Tuple[bool, str]:
        sdx = int(round(_clamp_finite(dx, MAX_SCROLL_DELTA)))
        sdy = int(round(_clamp_finite(dy, MAX_SCROLL_DELTA)))
        if sdx == 0 and sdy == 0:
            return True, "ok"
        with self._lock:
            self._fw.ensure_loaded()
            ev = self._fw.cg.CGEventCreateScrollWheelEvent2(
                None, kCGScrollEventUnitPixel, 2, sdy, sdx, 0
            )
            if not ev:
                return False, "cgevent_failed"
            try:
                self._fw.cg.CGEventPost(kCGHIDEventTap, ev)
                return True, "scroll"
            finally:
                self._fw.cf.CFRelease(ev)

    def handle_event(self, payload: Dict[str, Any]) -> Tuple[bool, str]:
        op = str(payload.get("op", "")).strip()
        if op == "move":
            return self.move_relative(payload.get("dx", 0), payload.get("dy", 0))
        if op == "scroll":
            return self.scroll(payload.get("dx", 0), payload.get("dy", 0))
        if op == "click":
            return self.click(button="left", clicks=1)
        if op == "double_click":
            return self.click(button="left", clicks=2)
        if op == "right_click":
            return self.click(button="right", clicks=1)
        if op == "drag_start":
            return self.drag_start()
        if op == "drag_end":
            return self.drag_end()
        return False, "unknown_trackpad_op"
