"""Quick-open: launch apps / websites on the PC, on the workspace the user is currently on.

On Hyprland, spawning goes through `hyprctl dispatch exec` (detached, so we never block or
kill a freshly started app) pinned to the focused workspace; an already-running app window
is moved to that workspace instead of being started twice. Elsewhere it falls back to a
detached subprocess.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
from urllib.parse import urlparse

_BROWSERS = ("chromium", "google-chrome-stable", "google-chrome", "firefox", "brave", "librewolf", "zen-browser")


def _hypr(*args: str) -> str | None:
    if not (os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl")):
        return None
    try:
        p = subprocess.run(["hyprctl", *args], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def active_workspace() -> int | None:
    out = _hypr("activeworkspace", "-j")
    try:
        return int(json.loads(out)["id"]) if out else None
    except (ValueError, KeyError, TypeError):
        return None


def default_browser() -> list[str]:
    """argv prefix that opens a URL in a NEW window of the user's default browser."""
    try:
        name = subprocess.run(["xdg-settings", "get", "default-web-browser"], capture_output=True,
                              text=True, timeout=3).stdout.strip().removesuffix(".desktop")
    except (OSError, subprocess.TimeoutExpired):
        name = ""
    if name in _BROWSERS and shutil.which(name):
        return [name, "--new-window"]
    return ["xdg-open"]


def build_argv(item: dict, browser: list[str] | None = None) -> list[str]:
    if item.get("url"):
        return [*(browser or default_browser()), item["url"]]
    argv = [os.path.expanduser(str(a)) for a in item["argv"]]
    return argv


def bring_here(window_class: str, ws: int) -> bool:
    """Move an already-open window of this class to workspace `ws` and focus it."""
    out = _hypr("clients", "-j")
    try:
        clients = json.loads(out) if out else []
    except ValueError:
        return False
    for c in clients:
        if c.get("class", "").lower() == window_class.lower():
            addr = f"address:{c['address']}"
            if c["workspace"]["id"] != ws:
                _hypr("dispatch", "movetoworkspacesilent", f"{ws},{addr}")
            _hypr("dispatch", "focuswindow", addr)
            return True
    return False


def spawn(argv: list[str], ws: int | None) -> bool:
    cmd = shlex.join(argv)
    if ws is not None and _hypr("dispatch", "exec", f"[workspace {ws}] {cmd}") is not None:
        return True
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    return True


def is_up(url: str) -> bool:
    u = urlparse(url)
    try:
        socket.create_connection((u.hostname, u.port or (443 if u.scheme == "https" else 80)), timeout=0.5).close()
        return True
    except OSError:
        return False


def launch(item: dict, browser: list[str] | None = None) -> dict:
    ws = active_workspace()
    running = item.get("running_url")
    if running and is_up(running):  # e.g. a local web UI that is already serving: just open it
        item = {"url": running}
    cls = item.get("window_class")
    if cls and ws is not None and bring_here(cls, ws):
        return {"ok": True, "output": "brought here"}
    argv = build_argv(item, browser)
    if shutil.which(argv[0]) is None:
        return {"ok": False, "output": f"not installed: {argv[0]}"}
    return {"ok": spawn(argv, ws), "output": ""}
