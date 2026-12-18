import math
import sys
import unittest
from pathlib import Path
from unittest import mock

MAC_AGENT_DIR = Path(__file__).resolve().parent.parent / "mac-agent"
if str(MAC_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(MAC_AGENT_DIR))

import mac_hid  # noqa: E402


class _FakeFrameworks:
    def __init__(self) -> None:
        self.posted_mouse = []
        self.posted_scroll = []
        self.cursor = [100.0, 100.0]

        class _CG:
            def __init__(self, outer: "_FakeFrameworks") -> None:
                self._o = outer

        class _CF:
            def CFRelease(self, _ptr):
                return None

        self.cg = mock.Mock()
        self.cf = _CF()

    def ensure_loaded(self) -> None:
        return None


class TestMacHID(unittest.TestCase):
    def test_clamp_finite_handles_nan_inf_and_bounds(self) -> None:
        self.assertEqual(mac_hid._clamp_finite(float("nan"), 100.0), 0.0)
        self.assertEqual(mac_hid._clamp_finite(float("inf"), 100.0), 0.0)
        self.assertEqual(mac_hid._clamp_finite("bad", 100.0), 0.0)
        self.assertEqual(mac_hid._clamp_finite(999.0, 250.0), 250.0)
        self.assertEqual(mac_hid._clamp_finite(-999.0, 250.0), -250.0)
        self.assertAlmostEqual(mac_hid._clamp_finite(12.5, 250.0), 12.5)

    def test_trackpad_move_click_drag_and_scroll_with_mocks(self) -> None:
        fw = _FakeFrameworks()
        tp = mac_hid.MacTrackpad(fw=fw)  # type: ignore[arg-type]

        posted = []

        def fake_post_mouse(ev_type, x, y, button, click_state=1):
            posted.append((ev_type, round(x, 1), round(y, 1), button, click_state))
            return True

        tp._current_cursor = mock.Mock(return_value=(100.0, 200.0))  # type: ignore[method-assign]
        tp._combined_display_bounds = mock.Mock(return_value=(0.0, 0.0, 1919.0, 1079.0))  # type: ignore[method-assign]
        tp._post_mouse = mock.Mock(side_effect=fake_post_mouse)  # type: ignore[method-assign]

        # Normal move + oversized move clamped to MAX_MOVE_DELTA
        ok_m1, _ = tp.handle_event({"op": "move", "dx": 15, "dy": -10})
        self.assertTrue(ok_m1)
        self.assertEqual(posted[-1], (mac_hid.kCGEventMouseMoved, 115.0, 190.0, 0, 1))

        ok_m2, _ = tp.handle_event({"op": "move", "dx": 5000, "dy": math.nan})
        self.assertTrue(ok_m2)
        self.assertEqual(posted[-1], (mac_hid.kCGEventMouseMoved, 350.0, 200.0, 0, 1))

        # Drag start -> move emits LeftMouseDragged -> drag end emits LeftMouseUp
        ok_ds, _ = tp.handle_event({"op": "drag_start"})
        self.assertTrue(ok_ds)
        self.assertEqual(posted[-1][0], mac_hid.kCGEventLeftMouseDown)

        tp.handle_event({"op": "move", "dx": 5, "dy": 5})
        self.assertEqual(posted[-1][0], mac_hid.kCGEventLeftMouseDragged)

        ok_de, _ = tp.handle_event({"op": "drag_end"})
        self.assertTrue(ok_de)
        self.assertEqual(posted[-1][0], mac_hid.kCGEventLeftMouseUp)

        # Double click sets click states 1 and 2
        posted.clear()
        ok_dc, _ = tp.handle_event({"op": "double_click"})
        self.assertTrue(ok_dc)
        self.assertEqual([p[4] for p in posted], [1, 1, 2, 2])

        # Right click uses button=right
        posted.clear()
        ok_rc, _ = tp.handle_event({"op": "right_click"})
        self.assertTrue(ok_rc)
        self.assertEqual(
            [p[0] for p in posted],
            [mac_hid.kCGEventRightMouseDown, mac_hid.kCGEventRightMouseUp],
        )

        # Scroll creates and posts CGEventCreateScrollWheelEvent2
        fw.cg.CGEventCreateScrollWheelEvent2.return_value = object()
        ok_sc, _ = tp.handle_event({"op": "scroll", "dx": -5, "dy": 500})
        self.assertTrue(ok_sc)
        fw.cg.CGEventCreateScrollWheelEvent2.assert_called_once_with(
            None, mac_hid.kCGScrollEventUnitPixel, 2, 120, -5, 0
        )
        fw.cg.CGEventPost.assert_called_once()

        # Unknown op rejected cleanly
        ok_bad, detail_bad = tp.handle_event({"op": "drop_table"})
        self.assertFalse(ok_bad)
        self.assertEqual(detail_bad, "unknown_trackpad_op")

    def test_send_media_key_mapping_and_validation(self) -> None:
        ok_bad, detail_bad = mac_hid.send_media_key("invalid_key")
        self.assertFalse(ok_bad)
        self.assertEqual(detail_bad, "unknown_media_key")

        fake_fw = mock.Mock()
        fake_fw.libc.mach_task_self.return_value = 1
        fake_fw.iokit.IOServiceMatching.return_value = 2
        fake_fw.iokit.IOServiceGetMatchingService.return_value = 3
        fake_fw.iokit.IOServiceOpen.side_effect = lambda svc, task, kind, ptr: (
            setattr(ptr._obj, "value", 42) or 0
        )
        fake_fw.iokit.IOHIDPostEvent.return_value = 0

        with mock.patch.object(mac_hid, "_FW", fake_fw):
            ok_play, detail_play = mac_hid.send_media_key("media_play_pause")
            self.assertTrue(ok_play)
            self.assertEqual(detail_play, "media_play_pause")
            self.assertEqual(fake_fw.iokit.IOHIDPostEvent.call_count, 2)
            fake_fw.iokit.IOServiceClose.assert_called_once_with(42)


if __name__ == "__main__":
    unittest.main()
