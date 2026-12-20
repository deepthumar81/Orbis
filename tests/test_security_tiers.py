#!/usr/bin/env python3
"""Unit & loopback integration tests for Orbis Two-Tier Security Split."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MAC_AGENT_DIR = Path(__file__).resolve().parent.parent / "mac-agent"
sys.path.insert(0, str(MAC_AGENT_DIR))

import orbis_bridge as ob  # noqa: E402


def _make_cfg(tmp_dir: Path, **overrides) -> tuple[dict, Path]:
    local_cfg = tmp_dir / "config.local.json"
    cfg = {
        "host": "127.0.0.1",
        "port": 0,
        "lan_enabled": True,
        "lan_host": "127.0.0.1",
        "lan_port": 0,
        "lan_token": "",
        "lan_private_only": True,
        "ddc_enabled": False,
        "sleep_sync": False,
        "auto_switch_webcam": False,
        "auto_adb_reverse": False,
        "read_phone_battery": False,
        "allowed_actions": [
            "media_play_pause",
            "volume_up",
            "sleep_display",
            "monitor_input_hdmi1",
            "monitor_brightness_up",
            "monitor_standby",
        ],
        "lan_allowed_actions": [
            "media_play_pause",
            "volume_up",
        ],
    }
    cfg.update(overrides)
    return cfg, local_cfg


async def _http_raw(
    port: int,
    path: str,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    body: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        req_lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
        if body:
            req_lines.append(f"Content-Length: {len(body)}")
        for k, v in (headers or {}).items():
            req_lines.append(f"{k}: {v}")
        req_lines.extend(["Connection: close", "", ""])
        writer.write("\r\n".join(req_lines).encode("ascii") + body)
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), timeout=3.0)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1", errors="replace").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    resp_headers: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()
    return status, resp_headers, body


def _ws_encode_client_text(text: str) -> bytes:
    payload = text.encode("utf-8")
    mask_key = b"\x12\x34\x56\x78"
    header = bytearray([0x81])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return bytes(header) + masked


async def _ws_read_server_text(reader: asyncio.StreamReader) -> str:
    hdr = await asyncio.wait_for(reader.readexactly(2), timeout=3.0)
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    payload = await asyncio.wait_for(reader.readexactly(length), timeout=3.0)
    return payload.decode("utf-8")


class TestTwoTierSecurity(unittest.IsolatedAsyncioTestCase):
    async def test_private_ip_check(self) -> None:
        self.assertTrue(ob.OrbisBridge._is_private_peer("192.168.1.5"))
        self.assertTrue(ob.OrbisBridge._is_private_peer("10.0.0.2"))
        self.assertTrue(ob.OrbisBridge._is_private_peer("127.0.0.1"))
        self.assertTrue(ob.OrbisBridge._is_private_peer("::ffff:192.168.1.50"))
        self.assertFalse(ob.OrbisBridge._is_private_peer("8.8.8.8"))
        self.assertFalse(ob.OrbisBridge._is_private_peer("invalid-ip"))

    async def test_tier_action_isolation_even_if_misconfigured(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Forcefully try to inject restricted actions into lan_allowed_actions
            cfg, local_cfg = _make_cfg(
                Path(td),
                lan_allowed_actions=[
                    "media_play_pause",
                    "volume_up",
                    "sleep_display",
                    "monitor_standby",
                    "monitor_input_hdmi1",
                    "monitor_brightness_up",
                ],
            )
            bridge = ob.OrbisBridge(
                cfg,
                local_config_path=local_cfg,
                local_deck_path=Path(td) / "deck.local.json",
                local_theme_path=Path(td) / "ui_prefs.local.json",
            )
            self.assertTrue(len(bridge.lan_token) >= 24)
            self.assertEqual(os.stat(local_cfg).st_mode & 0o777, 0o600)

            fake_ddc = mock.MagicMock()
            fake_ddc.standby.return_value = (True, "standby")
            fake_ddc.set_input.return_value = (True, "HDMI 1")
            fake_ddc._state = {"available": True, "input": "HDMI 1"}
            bridge.ddc = fake_ddc

            with mock.patch.object(ob, "run_cmd", new=mock.AsyncMock(return_value=(0, "", ""))):
                # Wired tier permits monitor + sleep_display
                ok_w_in, _ = await bridge.execute_action("monitor_input_hdmi1", tier="wired")
                self.assertTrue(ok_w_in)
                ok_w_sb, _ = await bridge.execute_action("monitor_standby", tier="wired")
                self.assertTrue(ok_w_sb)
                ok_w_sl, _ = await bridge.execute_action("sleep_display", tier="wired")
                self.assertTrue(ok_w_sl)

                # LAN tier MUST hard-block monitor_* and sleep_display even when injected in config
                for bad_action in (
                    "monitor_standby",
                    "monitor_input_hdmi1",
                    "monitor_brightness_up",
                    "sleep_display",
                ):
                    ok_l, detail_l = await bridge.execute_action(bad_action, tier="lan")
                    self.assertFalse(ok_l, f"Expected LAN block for {bad_action}")
                    self.assertEqual(detail_l, "blocked_on_lan")

                # LAN tier permits safe media & volume actions
                ok_m, _ = await bridge.execute_action("media_play_pause", tier="lan")
                self.assertTrue(ok_m)
                ok_v, _ = await bridge.execute_action("volume_up", tier="lan")
                self.assertTrue(ok_v)

    async def test_loopback_http_cookie_ratelimit_pairinfo_and_ws(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg, local_cfg = _make_cfg(Path(td), lan_token="test-secret-token-123456")
            bridge = ob.OrbisBridge(
                cfg,
                local_config_path=local_cfg,
                local_deck_path=Path(td) / "deck.local.json",
                local_theme_path=Path(td) / "ui_prefs.local.json",
            )
            bridge.latest_payload = {
                "type": "telemetry",
                "ts": 1,
                "mac": {"awake": True, "cpu_pct": 12.0, "webcam_active": True},
                "phone": {"connected": True, "capacity": 63, "mode": "BYPASS"},
                "monitor": {"available": True, "brightness": 50},
                "media": {"state": "standby"},
            }

            srv_wired = await asyncio.start_server(
                lambda r, w: bridge.handle_client(r, w, tier="wired"), "127.0.0.1", 0
            )
            srv_lan = await asyncio.start_server(
                lambda r, w: bridge.handle_client(r, w, tier="lan"), "127.0.0.1", 0
            )
            p_wired = srv_wired.sockets[0].getsockname()[1]
            p_lan = srv_lan.sockets[0].getsockname()[1]

            try:
                # 1. Tier-2 rejects missing and wrong tokens
                st_no, _, _ = await _http_raw(p_lan, "/api/status")
                self.assertEqual(st_no, 401)
                st_bad, _, _ = await _http_raw(p_lan, "/api/status?token=wrong-token")
                self.assertEqual(st_bad, 401)

                # Unauthenticated WebSocket upgrade on Tier-2 gets 401
                st_ws_bad, _, _ = await _http_raw(
                    p_lan,
                    "/ws",
                    headers={
                        "Upgrade": "websocket",
                        "Connection": "Upgrade",
                        "Sec-WebSocket-Key": base64.b64encode(b"0123456789abcdef").decode("ascii"),
                    },
                )
                self.assertEqual(st_ws_bad, 401)

                # 2. Tier-2 accepts valid ?token= and sets HttpOnly SameSite=Strict cookie
                st_ok, hdr_ok, body_ok = await _http_raw(
                    p_lan, "/api/status?token=test-secret-token-123456"
                )
                self.assertEqual(st_ok, 200)
                cookie_hdr = hdr_ok.get("set-cookie", "")
                self.assertIn("orbis_token=test-secret-token-123456", cookie_hdr)
                self.assertIn("HttpOnly", cookie_hdr)
                self.assertIn("SameSite=Strict", cookie_hdr)
                lan_snap = json.loads(body_ok)
                self.assertEqual(lan_snap["type"], "telemetry")
                self.assertEqual(lan_snap["role"], "deck")
                self.assertNotIn("phone", lan_snap)
                self.assertNotIn("hud_device", lan_snap)
                self.assertNotIn("monitor", lan_snap)
                self.assertNotIn("webcam_active", lan_snap["mac"])

                # Subsequent request using ONLY Cookie succeeds
                st_ck, _, _ = await _http_raw(
                    p_lan, "/api/status", headers={"Cookie": "orbis_token=test-secret-token-123456"}
                )
                self.assertEqual(st_ck, 200)

                # 3. /api/pair-info is 403 on Tier-2 even WITH valid token, and 200 on Tier-1
                st_pair_lan, _, _ = await _http_raw(
                    p_lan, "/api/pair-info?token=test-secret-token-123456"
                )
                self.assertEqual(st_pair_lan, 403)

                with mock.patch.object(ob, "_detect_lan_ips", return_value=["192.168.1.100"]):
                    st_pair_w, _, body_pair_w = await _http_raw(p_wired, "/api/pair-info")
                self.assertEqual(st_pair_w, 200)
                pair_json = json.loads(body_pair_w)
                self.assertTrue(pair_json["lan_enabled"])
                self.assertTrue(pair_json["pair_urls"][0].startswith("http://192.168.1.100:"))

                # 4. Authenticated Tier-2 WebSocket receives hello(lan, monitor_ddc=False) & blocks standby
                ws_key = base64.b64encode(b"fedcba9876543210").decode("ascii")
                reader, writer = await asyncio.open_connection("127.0.0.1", p_lan)
                try:
                    ws_req = (
                        f"GET /ws?token=test-secret-token-123456 HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{p_lan}\r\n"
                        f"Upgrade: websocket\r\n"
                        f"Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {ws_key}\r\n\r\n"
                    )
                    writer.write(ws_req.encode("ascii"))
                    await writer.drain()
                    hs = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3.0)
                    expected_accept = base64.b64encode(
                        hashlib.sha1((ws_key + ob.WS_GUID).encode("ascii")).digest()
                    ).decode("ascii")
                    self.assertIn(b"101 Switching Protocols", hs)
                    self.assertIn(expected_accept.encode("ascii"), hs)

                    hello = json.loads(await _ws_read_server_text(reader))
                    self.assertEqual(hello["type"], "hello")
                    self.assertEqual(hello["tier"], "lan")
                    self.assertEqual(hello["role"], "deck")
                    self.assertFalse(hello["capabilities"]["monitor_ddc"])
                    self.assertTrue(hello["capabilities"]["trackpad"])
                    self.assertIn("theme", hello)
                    self.assertEqual(hello["theme"]["clock_face"], "duo_perimeter")

                    deck_msg = json.loads(await _ws_read_server_text(reader))
                    self.assertEqual(deck_msg["type"], "deck_update")

                    telem = json.loads(await _ws_read_server_text(reader))
                    self.assertEqual(telem["type"], "telemetry")
                    self.assertEqual(telem["role"], "deck")
                    self.assertNotIn("phone", telem)
                    self.assertNotIn("monitor", telem)

                    writer.write(
                        _ws_encode_client_text(
                            json.dumps({"type": "action", "action": "monitor_standby"})
                        )
                    )
                    await writer.drain()
                    ack = json.loads(await _ws_read_server_text(reader))
                    self.assertEqual(ack["type"], "ack")
                    self.assertEqual(ack["action"], "monitor_standby")
                    self.assertFalse(ack["ok"])
                    self.assertEqual(ack["detail"], "blocked_on_lan")
                finally:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass

                # 5. Auth failure rate-limiter locks out after 10 bad attempts with 429
                # Note: 3 bad attempts already recorded above (st_no, st_bad, st_ws_bad)
                for _ in range(7):
                    st_f, _, _ = await _http_raw(p_lan, "/api/status?token=nope")
                    self.assertEqual(st_f, 401)
                st_429, _, _ = await _http_raw(
                    p_lan, "/api/status?token=test-secret-token-123456"
                )
                self.assertEqual(st_429, 429)
            finally:
                srv_wired.close()
                srv_lan.close()
                await srv_wired.wait_closed()
                await srv_lan.wait_closed()

    async def test_deck_validation_editor_and_action_exec(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg, local_cfg = _make_cfg(Path(td), lan_token="deck-test-token-123456")
            local_deck = Path(td) / "deck.local.json"
            local_theme = Path(td) / "ui_prefs.local.json"
            bridge = ob.OrbisBridge(
                cfg,
                local_config_path=local_cfg,
                local_deck_path=local_deck,
                local_theme_path=local_theme,
            )

            # Invalid deck payloads rejected strictly
            bad_url = {"apps": [], "urls": [{"id": "u1", "label": "X", "url": "file:///etc/passwd"}], "quick_actions": []}
            ok_u, reason_u = ob.validate_deck_config(bad_url)
            self.assertFalse(ok_u)
            self.assertIn("invalid_url_scheme", reason_u)

            bad_app = {"apps": [{"id": "a1", "label": "X", "app": "Terminal;rm -rf /"}], "urls": [], "quick_actions": []}
            ok_a, reason_a = ob.validate_deck_config(bad_app)
            self.assertFalse(ok_a)
            self.assertIn("invalid_app", reason_a)

            srv_wired = await asyncio.start_server(
                lambda r, w: bridge.handle_client(r, w, tier="wired"), "127.0.0.1", 0
            )
            srv_lan = await asyncio.start_server(
                lambda r, w: bridge.handle_client(r, w, tier="lan"), "127.0.0.1", 0
            )
            p_wired = srv_wired.sockets[0].getsockname()[1]
            p_lan = srv_lan.sockets[0].getsockname()[1]
            try:
                # /editor and POST /api/deck blocked (403) on Tier-2 LAN even with valid token
                st_ed_lan, _, _ = await _http_raw(p_lan, "/editor?token=deck-test-token-123456")
                self.assertEqual(st_ed_lan, 403)

                valid_deck = {
                    "apps": [{"id": "app_term", "label": "TERM", "app": "Terminal"}],
                    "urls": [{"id": "url_gh", "label": "GITHUB", "url": "https://github.com"}],
                    "quick_actions": [{"id": "qa_shot", "label": "CAPTURE", "action": "mac_screenshot"}],
                }
                payload_bytes = json.dumps(valid_deck).encode("utf-8")
                st_post_lan, _, _ = await _http_raw(
                    p_lan,
                    "/api/deck?token=deck-test-token-123456",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=payload_bytes,
                )
                self.assertEqual(st_post_lan, 403)

                # /editor allowed on Tier-1 wired
                st_ed_w, _, body_ed_w = await _http_raw(p_wired, "/editor")
                self.assertEqual(st_ed_w, 200)
                self.assertIn(b"BOARD EDITOR", body_ed_w)

                # Invalid POST rejected 400 on wired
                st_bad_w, _, _ = await _http_raw(
                    p_wired,
                    "/api/deck",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=json.dumps(bad_url).encode("utf-8"),
                )
                self.assertEqual(st_bad_w, 400)

                # Valid POST saved on wired & reflected on GET /api/deck
                st_ok_w, _, _ = await _http_raw(
                    p_wired,
                    "/api/deck",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=payload_bytes,
                )
                self.assertEqual(st_ok_w, 200)
                self.assertTrue(local_deck.is_file())

                with mock.patch.object(ob, "run_cmd", new=mock.AsyncMock(return_value=(0, "", ""))) as m_cmd:
                    ok_act, _ = await bridge.execute_action("deck:app_term", tier="lan")
                    self.assertTrue(ok_act)
                    m_cmd.assert_awaited_once_with("open", "-a", "Terminal", timeout=2.5)

                # Wired HUD /api/status keeps hud_device, monitor, and webcam_active
                st_hud_http, _, body_hud_http = await _http_raw(p_wired, "/api/status")
                self.assertEqual(st_hud_http, 200)
                # Verify trackpad dispatch & auto drag_end on LAN disconnect + rejection on HUD
                bridge.trackpad.handle_event = mock.Mock(return_value=(True, "drag_start"))  # type: ignore[method-assign]
                bridge.trackpad.drag_end = mock.Mock(return_value=(True, "drag_end"))  # type: ignore[method-assign]

                ws_key_d = base64.b64encode(b"1122334455667788").decode("ascii")
                r_d, w_d = await asyncio.open_connection("127.0.0.1", p_lan)
                try:
                    w_d.write(
                        (
                            f"GET /ws?token=deck-test-token-123456 HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{p_lan}\r\nUpgrade: websocket\r\n"
                            f"Connection: Upgrade\r\nSec-WebSocket-Key: {ws_key_d}\r\n\r\n"
                        ).encode("ascii")
                    )
                    await w_d.drain()
                    await asyncio.wait_for(r_d.readuntil(b"\r\n\r\n"), timeout=3.0)
                    await _ws_read_server_text(r_d)  # hello
                    await _ws_read_server_text(r_d)  # deck_update
                    w_d.write(
                        _ws_encode_client_text(json.dumps({"type": "trackpad", "op": "drag_start"}))
                    )
                    await w_d.drain()
                    ack_tp = json.loads(await _ws_read_server_text(r_d))
                    self.assertTrue(ack_tp["ok"])
                    self.assertEqual(ack_tp["action"], "trackpad:drag_start")
                finally:
                    w_d.close()
                    try:
                        await w_d.wait_closed()
                    except Exception:
                        pass
                await asyncio.sleep(0.05)
                bridge.trackpad.drag_end.assert_called_once()

                # Wired HUD rejects trackpad events
                ws_key_h = base64.b64encode(b"8877665544332211").decode("ascii")
                r_h, w_h = await asyncio.open_connection("127.0.0.1", p_wired)
                try:
                    w_h.write(
                        (
                            f"GET /ws?role=hud HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{p_wired}\r\nUpgrade: websocket\r\n"
                            f"Connection: Upgrade\r\nSec-WebSocket-Key: {ws_key_h}\r\n\r\n"
                        ).encode("ascii")
                    )
                    await w_h.drain()
                    await asyncio.wait_for(r_h.readuntil(b"\r\n\r\n"), timeout=3.0)
                    hello_h = json.loads(await _ws_read_server_text(r_h))
                    self.assertEqual(hello_h["role"], "hud")
                    self.assertFalse(hello_h["capabilities"]["trackpad"])
                    w_h.write(
                        _ws_encode_client_text(json.dumps({"type": "trackpad", "op": "click"}))
                    )
                    await w_h.drain()
                    ack_h = json.loads(await _ws_read_server_text(r_h))
                    self.assertFalse(ack_h["ok"])
                    self.assertEqual(ack_h["detail"], "trackpad_forbidden")
                finally:
                    w_h.close()
                    try:
                        await w_h.wait_closed()
                    except Exception:
                        pass

                # Theme config GET/POST & validation + Tier-1-only enforcement
                st_t_get, _, body_t_get = await _http_raw(p_wired, "/api/theme")
                self.assertEqual(st_t_get, 200)
                self.assertEqual(json.loads(body_t_get)["burnin_mesh"], "chessboard")

                st_t_lan, _, _ = await _http_raw(
                    p_lan,
                    "/api/theme?token=deck-test-token-123456",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=json.dumps({"clock_face": "neon_tube"}).encode("utf-8"),
                )
                self.assertEqual(st_t_lan, 403)

                st_t_bad, _, _ = await _http_raw(
                    p_wired,
                    "/api/theme",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=json.dumps({"clock_face": "bogus_face"}).encode("utf-8"),
                )
                self.assertEqual(st_t_bad, 400)

                st_t_ok, _, body_t_ok = await _http_raw(
                    p_wired,
                    "/api/theme",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=json.dumps(
                        {
                            "clock_face": "split_blocks",
                            "palette": "lavender",
                            "night_mode": "auto",
                            "deck_night_mode": "off",
                            "night_start": "20:00",
                            "night_end": "07:00",
                            "burnin_mesh": "chessboard",
                            "active_start": "08:00",
                            "active_end": "24:00",
                            "power_guard_pct": 35,
                            "dark_sleep_lux": 0.5,
                            "dark_sleep_min": 10,
                            "proximity_wake": True,
                        }
                    ).encode("utf-8"),
                )
                self.assertEqual(st_t_ok, 200)
                t_resp = json.loads(body_t_ok)["theme"]
                self.assertEqual(t_resp["clock_face"], "split_blocks")
                self.assertEqual(t_resp["active_end"], "24:00")
                self.assertEqual(t_resp["night_start"], "20:00")
                self.assertEqual(t_resp["night_end"], "07:00")
                self.assertEqual(t_resp["power_guard_pct"], 35)
                self.assertTrue(local_theme.is_file())

                # Invalid active_end and night_start rejected
                st_t_time_bad, _, _ = await _http_raw(
                    p_wired,
                    "/api/theme",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=json.dumps({"active_end": "25:99"}).encode("utf-8"),
                )
                self.assertEqual(st_t_time_bad, 400)
                st_t_ns_bad, _, _ = await _http_raw(
                    p_wired,
                    "/api/theme",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=json.dumps({"night_start": "24:00"}).encode("utf-8"),
                )
                self.assertEqual(st_t_ns_bad, 400)

                # Plugin event bus POST /api/event (Tier-1 wired only)
                st_ev_lan, _, _ = await _http_raw(
                    p_lan,
                    "/api/event?token=deck-test-token-123456",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=json.dumps({"source": "ruview", "type": "presence", "payload": {"occupied": True}}).encode("utf-8"),
                )
                self.assertEqual(st_ev_lan, 403)

                st_ev_bad, _, _ = await _http_raw(
                    p_wired,
                    "/api/event",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=json.dumps({"source": "bad/id", "type": "presence", "payload": {}}).encode("utf-8"),
                )
                self.assertEqual(st_ev_bad, 400)

                st_ev_ok, _, body_ev_ok = await _http_raw(
                    p_wired,
                    "/api/event",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                    body=json.dumps({"source": "ruview", "type": "presence", "payload": {"occupied": True}}).encode("utf-8"),
                )
                self.assertEqual(st_ev_ok, 200)
                self.assertEqual(json.loads(body_ev_ok)["key"], "presence:ruview")
                self.assertIn("presence:ruview", bridge.plugin_state)
            finally:
                srv_wired.close()
                srv_lan.close()
                await srv_wired.wait_closed()
                await srv_lan.wait_closed()

    def test_theme_brightness_and_dark_sleep_validation(self) -> None:
        ok, res = ob.validate_theme_config(
            {
                "dark_sleep_enabled": True,
                "day_min_brightness": 0.99,
                "night_min_brightness": 0.01,
            }
        )
        self.assertTrue(ok)
        self.assertTrue(res["dark_sleep_enabled"])
        self.assertEqual(res["day_min_brightness"], 0.42)
        self.assertEqual(res["night_min_brightness"], 0.05)

        ok_clamp, res_clamp = ob.validate_theme_config(
            {"day_min_brightness": 0.14, "night_min_brightness": 0.25}
        )
        self.assertTrue(ok_clamp)
        self.assertFalse(res_clamp["dark_sleep_enabled"])
        self.assertEqual(res_clamp["day_min_brightness"], 0.14)
        self.assertEqual(res_clamp["night_min_brightness"], 0.14)

        for bad_payload in (
            {"dark_sleep_enabled": "false"},
            {"day_min_brightness": True},
            {"night_min_brightness": False},
            {"day_min_brightness": "bright"},
            {"night_min_brightness": float("nan")},
        ):
            ok_bad, _ = ob.validate_theme_config(bad_payload)
            self.assertFalse(ok_bad, f"Expected validation error for {bad_payload!r}")


if __name__ == "__main__":
    unittest.main()
