#!/usr/bin/env python3
"""Orbis Zero-Dependency Linux / Kubuntu Action Handler.

Executes strictly allowlisted desktop actions using standard Linux / KDE Plasma
utilities (`playerctl`, `wpctl`/`pactl`, `kscreen-doctor`/`xset`, `spectacle`,
`qdbus6`/`qdbus`, `xdg-open`). Never invokes a shell (`shell=True`).
"""

from __future__ import annotations

import shutil
import subprocess
from typing import Any, Callable, Dict, Optional, Tuple


def _spawn_detached(cmd: list[str]) -> Tuple[bool, str]:
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, cmd[0]
    except Exception as exc:
        return False, str(exc)


async def execute_linux_action(
    action: str,
    run_cmd_fn: Callable[..., Any],
    deck_item: Optional[Dict[str, str]] = None,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    spawn_fn: Callable[[list[str]], Tuple[bool, str]] = _spawn_detached,
) -> Tuple[bool, str]:
    """Dispatch an allowlisted Orbis action on Linux / Kubuntu."""
    if action.startswith("deck:"):
        if deck_item is None:
            return False, "unknown_deck_item"
        if "url" in deck_item:
            xdg = which_fn("xdg-open")
            if not xdg:
                return False, "xdg_open_not_installed"
            rc, _, err = await run_cmd_fn(xdg, deck_item["url"], timeout=2.5)
            return rc == 0, err.strip() or deck_item.get("label", "url")
        if "app" in deck_item:
            app_name = deck_item["app"].strip()
            app_bin = which_fn(app_name) or which_fn(app_name.lower())
            if app_bin:
                return spawn_fn([app_bin])
            gtk_launch = which_fn("gtk-launch")
            if gtk_launch:
                rc, _, err = await run_cmd_fn(gtk_launch, app_name.lower(), timeout=2.5)
                return rc == 0, err.strip() or deck_item.get("label", app_name)
            return False, "app_not_found"
        return False, "unknown_deck_item"

    if action in ("media_play_pause", "media_next", "media_prev"):
        playerctl = which_fn("playerctl")
        if playerctl:
            p_map = {
                "media_play_pause": "play-pause",
                "media_next": "next",
                "media_prev": "previous",
            }
            rc, _, err = await run_cmd_fn(playerctl, p_map[action], timeout=1.5)
            return rc == 0, err.strip() or "ok"

        qdbus = which_fn("qdbus6") or which_fn("qdbus")
        if qdbus:
            m_map = {
                "media_play_pause": "PlayPause",
                "media_next": "Next",
                "media_prev": "Previous",
            }
            rc_ls, out_ls, _ = await run_cmd_fn(qdbus, timeout=1.0)
            services = (
                [
                    ln.strip()
                    for ln in out_ls.splitlines()
                    if ln.strip().startswith("org.mpris.MediaPlayer2.")
                ]
                if rc_ls == 0 and out_ls
                else []
            )
            if services:
                rc, _, err = await run_cmd_fn(
                    qdbus,
                    services[0],
                    "/org/mpris/MediaPlayer2",
                    f"org.mpris.MediaPlayer2.Player.{m_map[action]}",
                    timeout=1.5,
                )
                return rc == 0, err.strip() or services[0].replace("org.mpris.MediaPlayer2.", "")
            return False, "no_active_mpris_player"

        return False, "playerctl_not_installed"

    if action in ("volume_up", "volume_down", "volume_mute"):
        wpctl = which_fn("wpctl")
        if wpctl:
            if action == "volume_up":
                rc, _, err = await run_cmd_fn(
                    wpctl, "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "6%+", timeout=1.5
                )
            elif action == "volume_down":
                rc, _, err = await run_cmd_fn(
                    wpctl, "set-volume", "@DEFAULT_AUDIO_SINK@", "6%-", timeout=1.5
                )
            else:
                rc, _, err = await run_cmd_fn(
                    wpctl, "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle", timeout=1.5
                )
            return rc == 0, err.strip() or "ok"

        pactl = which_fn("pactl")
        if pactl:
            if action == "volume_up":
                rc, _, err = await run_cmd_fn(
                    pactl, "set-sink-volume", "@DEFAULT_SINK@", "+6%", timeout=1.5
                )
            elif action == "volume_down":
                rc, _, err = await run_cmd_fn(
                    pactl, "set-sink-volume", "@DEFAULT_SINK@", "-6%", timeout=1.5
                )
            else:
                rc, _, err = await run_cmd_fn(
                    pactl, "set-sink-mute", "@DEFAULT_SINK@", "toggle", timeout=1.5
                )
            return rc == 0, err.strip() or "ok"
        return False, "audio_tool_not_installed"

    if action == "sleep_display":
        kscreen = which_fn("kscreen-doctor")
        if kscreen:
            rc, _, err = await run_cmd_fn(kscreen, "--dpms", "off", timeout=2.5)
            if rc == 0:
                return True, "kscreen-doctor"
        xset = which_fn("xset")
        if xset:
            rc, _, err = await run_cmd_fn(xset, "dpms", "force", "off", timeout=2.0)
            return rc == 0, err.strip() or "xset"
        return False, "dpms_tool_not_installed"

    if action == "mac_screenshot":
        spectacle = which_fn("spectacle")
        if spectacle:
            return spawn_fn([spectacle])
        return False, "spectacle_not_installed"

    if action == "mac_mission_control":
        qdbus = which_fn("qdbus6") or which_fn("qdbus")
        if qdbus:
            rc, _, err = await run_cmd_fn(
                qdbus,
                "org.kde.kglobalaccel",
                "/component/kwin",
                "invokeShortcut",
                "Overview",
                timeout=2.0,
            )
            return rc == 0, err.strip() or "Overview"
        return False, "qdbus_not_installed"

    if action == "mac_sound_prefs":
        sysset = which_fn("systemsettings")
        if sysset:
            return spawn_fn([sysset, "kcm_pulseaudio"])
        return False, "systemsettings_not_installed"

    return False, "unhandled_action"
