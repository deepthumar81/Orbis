#!/usr/bin/env python3
"""Unit tests for Orbis DDC/CI hardware safety guardrails (zero hardware I2C writes)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

MAC_AGENT_DIR = Path(__file__).resolve().parent.parent / "mac-agent"
sys.path.insert(0, str(MAC_AGENT_DIR))

import ddc_controller as ddc  # noqa: E402


class _FakeIOKitBackend:
    """In-memory mock of _IOKitDDC recording every I2C packet without touching hardware."""

    def __init__(self, initial_vcp: dict[int, tuple[int, int]] | None = None) -> None:
        self.vcp: dict[int, tuple[int, int]] = dict(
            initial_vcp
            or {
                ddc.VCP_INPUT_SOURCE: (ddc.INPUT_USBC, 0xFF),
                ddc.VCP_BRIGHTNESS: (30, 100),
                ddc.VCP_CONTRAST: (60, 100),
                ddc.VCP_AUDIO_VOLUME: (20, 100),
                ddc.VCP_AUDIO_MUTE: (2, 2),
                ddc.VCP_COLOR_PRESET: (0x05, 0xFF),
                ddc.VCP_POWER_MODE: (ddc.POWER_ON, 0xFF),
            }
        )
        self.writes: list[tuple[int, int]] = []
        self.reads: list[int] = []
        self._last_read_code: int = 0

    def open_external_av_service(self) -> int:
        return 1

    def release_av_service(self, av: int | None) -> None:
        return None

    def write_i2c(self, av: int, payload: bytes) -> int:
        if len(payload) >= 3 and payload[0] == 0x82 and payload[1] == 0x01:
            self._last_read_code = payload[2]
            self.reads.append(payload[2])
            return 0
        if len(payload) >= 5 and payload[0] == 0x84 and payload[1] == 0x03:
            code = payload[2]
            val = (payload[3] << 8) | payload[4]
            self.writes.append((code, val))
            max_val = self.vcp.get(code, (0, 100))[1]
            self.vcp[code] = (val, max_val)
            return 0
        return -1

    def read_i2c(self, av: int, length: int = 12) -> tuple[int, bytes]:
        code = self._last_read_code
        cur_val, max_val = self.vcp.get(code, (0, 100))
        buf = bytearray(length)
        buf[2] = 0x02
        buf[3] = 0x00
        buf[4] = code & 0xFF
        buf[6] = (max_val >> 8) & 0xFF
        buf[7] = max_val & 0xFF
        buf[8] = (cur_val >> 8) & 0xFF
        buf[9] = cur_val & 0xFF
        return 0, bytes(buf)


def _make_controller(initial_vcp=None, min_write_interval_sec: float = 0.5):
    backend = _FakeIOKitBackend(initial_vcp=initial_vcp)
    with mock.patch.object(ddc, "_IOKitDDC", return_value=backend):
        ctrl = ddc.DDCController(
            cache_ttl_sec=30.0, min_write_interval_sec=min_write_interval_sec
        )
    return ctrl, backend


class TestDDCSafetyGuardrails(unittest.TestCase):
    def test_disallowed_vcp_writes_blocked_zero_i2c(self) -> None:
        ctrl, backend = _make_controller()
        for bad_code in (0x04, 0x05, 0xE0, 0xFF):
            ok, reason = ctrl.set_vcp_checked(bad_code, 1)
            self.assertFalse(ok)
            self.assertEqual(reason, "vcp_not_allowed")
        self.assertEqual(backend.writes, [])

    def test_disallowed_vcp_reads_blocked_zero_i2c(self) -> None:
        ctrl, backend = _make_controller()
        for bad_code in (0x04, 0xFF):
            self.assertIsNone(ctrl.get_vcp(bad_code))
        self.assertEqual(backend.reads, [])

    def test_out_of_range_values_blocked_zero_i2c(self) -> None:
        ctrl, backend = _make_controller()
        invalid_cases = [
            (ddc.VCP_BRIGHTNESS, -1),
            (ddc.VCP_BRIGHTNESS, 101),
            (ddc.VCP_CONTRAST, 200),
            (ddc.VCP_AUDIO_VOLUME, 105),
            (ddc.VCP_INPUT_SOURCE, 0x99),
            (ddc.VCP_COLOR_PRESET, 0x01),
            (ddc.VCP_AUDIO_MUTE, 3),
            (ddc.VCP_POWER_MODE, 0x05),  # Hard power-off must be blocked
        ]
        for code, val in invalid_cases:
            ok, reason = ctrl.set_vcp_checked(code, val)
            self.assertFalse(ok, f"Expected reject for 0x{code:02X}={val}")
            self.assertEqual(reason, "value_out_of_range")
        self.assertEqual(backend.writes, [])

    def test_eeprom_500ms_rate_limit_and_hard_floor(self) -> None:
        # Even if caller passes 0.01s, 500ms floor must be enforced
        ctrl, backend = _make_controller(min_write_interval_sec=0.01)
        clock = [100.0]

        def fake_monotonic() -> float:
            return clock[0]

        with mock.patch.object(ddc.time, "monotonic", side_effect=fake_monotonic), mock.patch.object(
            ddc.time, "sleep", return_value=None
        ):
            ok1, r1 = ctrl.set_vcp_checked(ddc.VCP_BRIGHTNESS, 40)
            self.assertTrue(ok1)
            self.assertEqual(r1, "ok")
            writes_after_first = len(backend.writes)
            self.assertGreater(writes_after_first, 0)

            clock[0] = 100.25  # 250ms < 500ms floor
            ok2, r2 = ctrl.set_vcp_checked(ddc.VCP_BRIGHTNESS, 45)
            self.assertFalse(ok2)
            self.assertEqual(r2, "rate_limited")
            self.assertEqual(len(backend.writes), writes_after_first)

            clock[0] = 100.55  # 550ms >= 500ms floor
            ok3, r3 = ctrl.set_vcp_checked(ddc.VCP_BRIGHTNESS, 50)
            self.assertTrue(ok3)
            self.assertEqual(r3, "ok")
            self.assertGreater(len(backend.writes), writes_after_first)

    def test_input_and_standby_stricter_cooldowns(self) -> None:
        ctrl, backend = _make_controller()
        clock = [200.0]

        with mock.patch.object(
            ddc.time, "monotonic", side_effect=lambda: clock[0]
        ), mock.patch.object(ddc.time, "sleep", return_value=None):
            ok_in1, _ = ctrl.set_vcp_checked(ddc.VCP_INPUT_SOURCE, ddc.INPUT_HDMI1)
            self.assertTrue(ok_in1)
            w_in1 = len(backend.writes)

            clock[0] = 201.0  # 1.0s < 2.0s input cooldown
            ok_in2, r_in2 = ctrl.set_vcp_checked(ddc.VCP_INPUT_SOURCE, ddc.INPUT_USBC)
            self.assertFalse(ok_in2)
            self.assertEqual(r_in2, "rate_limited")
            self.assertEqual(len(backend.writes), w_in1)

            clock[0] = 202.2  # 2.2s >= 2.0s input cooldown
            ok_in3, _ = ctrl.set_vcp_checked(ddc.VCP_INPUT_SOURCE, ddc.INPUT_USBC)
            self.assertTrue(ok_in3)

            ok_sb1, _ = ctrl.standby()
            self.assertTrue(ok_sb1)
            w_sb1 = len(backend.writes)

            clock[0] = 204.0  # 1.8s < 3.0s standby cooldown
            ok_sb2, r_sb2 = ctrl.standby()
            self.assertFalse(ok_sb2)
            self.assertEqual(r_sb2, "rate_limited")
            self.assertEqual(len(backend.writes), w_sb1)

    def test_redundant_noop_writes_suppressed(self) -> None:
        ctrl, backend = _make_controller(
            initial_vcp={
                ddc.VCP_INPUT_SOURCE: (ddc.INPUT_USBC, 0xFF),
                ddc.VCP_BRIGHTNESS: (0, 100),
            }
        )
        ok_in, detail_in = ctrl.set_input(ddc.INPUT_USBC)
        self.assertTrue(ok_in)
        self.assertIn("unchanged", detail_in)

        ok_brt, detail_brt = ctrl.adjust_vcp(ddc.VCP_BRIGHTNESS, "brightness", -10)
        self.assertTrue(ok_brt)
        self.assertIn("unchanged", detail_brt)
        self.assertEqual(backend.writes, [])


if __name__ == "__main__":
    unittest.main()
