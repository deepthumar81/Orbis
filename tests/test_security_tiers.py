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
    port: int, path: str, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        req_lines = [f"GET {path} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
        for k, v in (headers or {}).items():
            req_lines.append(f"{k}: {v}")
        req_lines.extend(["Connection: close", "", ""])
        writer.write("\r\n".join(req_lines).encode("ascii"))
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
        self.assertTrue(ob.OrbisBridge._is_private_peer("192.168.29.5"))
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
            bridge = ob.OrbisBridge(cfg, local_config_path=local_cfg)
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
            bridge = ob.OrbisBridge(cfg, local_config_path=local_cfg)
            bridge.latest_payload = {"type": "telemetry", "ts": 1, "mac": {"awake": True}}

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
                self.assertEqual(json.loads(body_ok)["type"], "telemetry")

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

                with mock.patch.object(ob, "_detect_lan_ips", return_value=["192.168.29.154"]):
                    st_pair_w, _, body_pair_w = await _http_raw(p_wired, "/api/pair-info")
                self.assertEqual(st_pair_w, 200)
                pair_json = json.loads(body_pair_w)
                self.assertTrue(pair_json["lan_enabled"])
                self.assertTrue(pair_json["pair_urls"][0].startswith("http://192.168.29.154:"))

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
                    self.assertFalse(hello["capabilities"]["monitor_ddc"])

                    telem = json.loads(await _ws_read_server_text(reader))
                    self.assertEqual(telem["type"], "telemetry")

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


if __name__ == "__main__":
    unittest.main()
