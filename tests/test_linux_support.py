#!/usr/bin/env python3
"""Unit tests for Orbis Kubuntu/Linux support and MAC/KUBUNTU host indicator."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MAC_AGENT = Path(__file__).resolve().parent.parent / "mac-agent"
if str(MAC_AGENT) not in sys.path:
    sys.path.insert(0, str(MAC_AGENT))

import ddc_controller as ddc_mod
import linux_actions as la
import linux_telemetry as lt
import orbis_bridge as ob


class _FakeLinuxBackend:
    def __init__(self) -> None:
        self.reads: list[int] = []
        self.writes: list[tuple[int, int]] = []
        self.values: dict[int, tuple[int, int]] = {
            ddc_mod.VCP_INPUT_SOURCE: (ddc_mod.INPUT_HDMI1, 255),
            ddc_mod.VCP_BRIGHTNESS: (40, 100),
            ddc_mod.VCP_AUDIO_VOLUME: (20, 100),
            ddc_mod.VCP_AUDIO_MUTE: (2, 2),
            ddc_mod.VCP_COLOR_PRESET: (0x05, 255),
        }

    def get_vcp(self, code: int, retries: int = 2):
        self.reads.append(code)
        return self.values.get(code)

    def set_vcp(self, code: int, value: int, retries: int = 2) -> bool:
        self.writes.append((code, value))
        self.values[code] = (value, 100)
        return True

    def close(self) -> None:
        return None


class TestLinuxSupport(unittest.IsolatedAsyncioTestCase):
    def test_ddcutil_parsers(self) -> None:
        detect_out = (
            "Display 1\n"
            "   I2C bus:  /dev/i2c-5\n"
            "   DRM connector: card1-HDMI-A-1\n"
            "   Monitor: ACR:XV275K P5\n"
        )
        self.assertEqual(ddc_mod.parse_ddcutil_detect_bus(detect_out), 5)
        detect_invalid_first = (
            "Invalid display\n"
            "   I2C bus:  /dev/i2c-11\n"
            "   DRM connector: card1-eDP-1\n"
            "\n"
            "Display 1\n"
            "   I2C bus:  /dev/i2c-3\n"
            "   DRM connector: card1-HDMI-A-1\n"
        )
        self.assertEqual(ddc_mod.parse_ddcutil_detect_bus(detect_invalid_first), 3)
        self.assertIsNone(ddc_mod.parse_ddcutil_detect_bus("Invalid display\n   I2C bus: /dev/i2c-11\n"))

        self.assertEqual(
            ddc_mod.parse_ddcutil_brief_vcp("VCP 10 C 42 100\n", 0x10), (42, 100)
        )
        self.assertEqual(
            ddc_mod.parse_ddcutil_brief_vcp("VCP 60 SNC x11\n", 0x60), (0x11, 255)
        )
        self.assertEqual(
            ddc_mod.parse_ddcutil_brief_vcp("VCP 60 SL x0f\n", 0x60), (0x0F, 255)
        )
        self.assertIsNone(
            ddc_mod.parse_ddcutil_brief_vcp("VCP 10 C 42 100\n", 0x12)
        )

    def test_linux_ddc_controller_safety_and_routing(self) -> None:
        backend = _FakeLinuxBackend()
        ctrl = ddc_mod.DDCController(cache_ttl_sec=0.0, backend=backend)

        # Disallowed VCP codes blocked before reaching backend
        self.assertIsNone(ctrl.get_vcp(0x04))
        ok_bad, reason_bad = ctrl.set_vcp_checked(0x04, 1)
        self.assertFalse(ok_bad)
        self.assertEqual(reason_bad, "vcp_not_allowed")
        ok_bad2, reason_bad2 = ctrl.set_vcp_checked(0xFF, 1)
        self.assertFalse(ok_bad2)
        self.assertEqual(reason_bad2, "vcp_not_allowed")
        self.assertEqual(backend.reads, [])
        self.assertEqual(backend.writes, [])

        # Out-of-range value blocked
        ok_oor, reason_oor = ctrl.set_vcp_checked(ddc_mod.VCP_BRIGHTNESS, 150)
        self.assertFalse(ok_oor)
        self.assertEqual(reason_oor, "value_out_of_range")

        # Valid input switch and brightness adjustment succeed
        ok_in, detail_in = ctrl.set_input(ddc_mod.INPUT_USBC)
        self.assertTrue(ok_in)
        self.assertEqual(detail_in, "USB-C")
        self.assertEqual(backend.writes[-1], (ddc_mod.VCP_INPUT_SOURCE, ddc_mod.INPUT_USBC))

        # Rate-limit blocks immediate second input write
        ok_rl, reason_rl = ctrl.set_vcp_checked(ddc_mod.VCP_INPUT_SOURCE, ddc_mod.INPUT_HDMI1)
        self.assertFalse(ok_rl)
        self.assertEqual(reason_rl, "rate_limited")

        ok_brt, detail_brt = ctrl.adjust_vcp(ddc_mod.VCP_BRIGHTNESS, "brightness", 10)
        self.assertTrue(ok_brt)
        self.assertEqual(detail_brt, "brightness=50")

        # Immediate second brightness write blocked by 500ms floor
        ok_brt_rl, reason_brt_rl = ctrl.set_vcp_checked(ddc_mod.VCP_BRIGHTNESS, 60)
        self.assertFalse(ok_brt_rl)
        self.assertEqual(reason_brt_rl, "rate_limited")

    def test_proc_and_playerctl_parsers(self) -> None:
        cpu_line = "cpu  100 10 40 800 50 0 0 0 0 0\ncpu0 50 5 20 400 25 0 0 0 0 0\n"
        self.assertEqual(lt.parse_proc_stat_cpu(cpu_line), (850, 1000))

        meminfo = (
            "MemTotal:       16384000 kB\n"
            "MemFree:         2000000 kB\n"
            "MemAvailable:    8192000 kB\n"
        )
        ram = lt.parse_proc_meminfo(meminfo)
        self.assertEqual(ram["pct"], 50.0)
        self.assertAlmostEqual(ram["total_gb"], 15.6, delta=0.1)

        net_dev = (
            "Inter-|   Receive | Transmit\n"
            " face |bytes packets | bytes packets\n"
            "    lo: 99999 1 0 0 0 0 0 0 99999 1 0 0 0 0 0 0\n"
            "  enp3s0: 1000 1 0 0 0 0 0 0 2000 1 0 0 0 0 0 0\n"
            "  wlan0: 500 1 0 0 0 0 0 0 700 1 0 0 0 0 0 0\n"
        )
        self.assertEqual(lt.parse_proc_net_dev(net_dev), (1500, 2700))

        meta = lt.parse_playerctl_metadata("Playing||Midnight City||M83||spotify\n")
        self.assertEqual(meta["state"], "playing")
        self.assertEqual(meta["title"], "Midnight City")
        self.assertEqual(meta["artist"], "M83")
        self.assertEqual(meta["source"], "spotify")

        qmeta = lt.parse_qdbus_mpris_metadata(
            "mpris:trackid: /org/1\nxesam:title: Lo-Fi Focus\nxesam:artist: Chillhop\n",
            status="Playing",
            service="org.mpris.MediaPlayer2.chromium.instance2",
        )
        self.assertEqual(qmeta["state"], "playing")
        self.assertEqual(qmeta["title"], "Lo-Fi Focus")
        self.assertEqual(qmeta["artist"], "Chillhop")
        self.assertEqual(qmeta["source"], "chromium")

        self.assertEqual(lt.detect_linux_host_label('ID=ubuntu\nPRETTY_NAME="Ubuntu 24.04"', "KDE"), "KUBUNTU")
        self.assertEqual(lt.detect_linux_host_label('PRETTY_NAME="Kubuntu 24.04.1 LTS"', ""), "KUBUNTU")
        self.assertEqual(lt.detect_linux_host_label('ID=fedora\nPRETTY_NAME="Fedora 41"', "GNOME"), "LINUX")

    async def test_linux_actions_wpctl_pactl_playerctl_and_dpms(self) -> None:
        calls: list[tuple[str, ...]] = []

        async def fake_run(*args: str, timeout: float = 2.0):
            calls.append(args)
            return 0, "", ""

        def which_wpctl(name: str):
            return f"/usr/bin/{name}" if name in ("wpctl", "playerctl", "kscreen-doctor") else None

        ok_v, _ = await la.execute_linux_action("volume_up", fake_run, which_fn=which_wpctl)
        self.assertTrue(ok_v)
        self.assertEqual(calls[-1][:2], ("/usr/bin/wpctl", "set-volume"))

        ok_m, _ = await la.execute_linux_action("media_play_pause", fake_run, which_fn=which_wpctl)
        self.assertTrue(ok_m)
        self.assertEqual(calls[-1], ("/usr/bin/playerctl", "play-pause"))

        ok_s, d_s = await la.execute_linux_action("sleep_display", fake_run, which_fn=which_wpctl)
        self.assertTrue(ok_s)
        self.assertEqual(d_s, "kscreen-doctor")
        self.assertEqual(calls[-1], ("/usr/bin/kscreen-doctor", "--dpms", "off"))

        # Fallbacks: pactl & xset
        def which_fallback(name: str):
            return f"/usr/bin/{name}" if name in ("pactl", "xset") else None

        ok_mu, _ = await la.execute_linux_action("volume_mute", fake_run, which_fn=which_fallback)
        self.assertTrue(ok_mu)
        self.assertEqual(calls[-1][:2], ("/usr/bin/pactl", "set-sink-mute"))

        ok_dpms, d_dpms = await la.execute_linux_action("sleep_display", fake_run, which_fn=which_fallback)
        self.assertTrue(ok_dpms)
        self.assertEqual(d_dpms, "xset")
        self.assertEqual(calls[-1], ("/usr/bin/xset", "dpms", "force", "off"))

        # qdbus6 MPRIS fallback when playerctl is missing
        async def fake_qdbus_run(*args: str, timeout: float = 2.0):
            calls.append(args)
            if args == ("/usr/bin/qdbus6",):
                return 0, "org.freedesktop.DBus\norg.mpris.MediaPlayer2.chromium.instance2\n", ""
            return 0, "", ""

        def which_qdbus(name: str):
            return "/usr/bin/qdbus6" if name == "qdbus6" else None

        ok_q, d_q = await la.execute_linux_action("media_play_pause", fake_qdbus_run, which_fn=which_qdbus)
        self.assertTrue(ok_q)
        self.assertEqual(d_q, "chromium.instance2")
        self.assertEqual(
            calls[-1],
            (
                "/usr/bin/qdbus6",
                "org.mpris.MediaPlayer2.chromium.instance2",
                "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player.PlayPause",
            ),
        )

    def test_host_info_in_snapshot_and_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = {
                "host": "127.0.0.1",
                "port": 0,
                "lan_enabled": False,
                "ddc_enabled": False,
                "host_label": "KUBUNTU",
            }
            bridge = ob.OrbisBridge(
                cfg,
                local_config_path=Path(td) / "config.local.json",
                local_deck_path=Path(td) / "deck.local.json",
                local_theme_path=Path(td) / "ui_prefs.local.json",
            )
            self.assertEqual(bridge.host_info["label"], "KUBUNTU")
            snap = {
                "type": "telemetry",
                "ts": 123,
                "host": {"os": "linux", "label": "KUBUNTU"},
                "mac": {"awake": True, "cpu_pct": 5.0},
                "media": {"state": "stopped"},
                "phone": {"connected": True, "capacity": 55},
                "monitor": {"available": True},
                "plugins": {},
            }
            hud_snap = bridge._snapshot_for_role(snap, "hud")
            deck_snap = bridge._snapshot_for_role(snap, "deck")
            self.assertEqual(hud_snap["host"], {"os": "linux", "label": "KUBUNTU"})
            self.assertEqual(deck_snap["host"], {"os": "linux", "label": "KUBUNTU"})
            self.assertNotIn("monitor", deck_snap)
            self.assertNotIn("phone", deck_snap)


if __name__ == "__main__":
    unittest.main()
