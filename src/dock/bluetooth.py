"""Bluetooth power control.

`bluetoothctl power on` alone fails when the adapter is rfkill soft-blocked (the default on
many installs), so turning it ON is `rfkill unblock bluetooth` + `bluetoothctl power on`, and
turning it OFF is `power off` + `rfkill block bluetooth` (fully off, saves power). Both work
without root because /dev/rfkill is ACL-granted to the logged-in user.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import time


def _run(argv: list[str]) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return None


def state() -> dict:
    if not shutil.which("bluetoothctl"):
        return {"available": False, "powered": False, "blocked": False, "reason": "bluetoothctl not installed"}
    show = _run(["bluetoothctl", "show"])
    if show is None or show.returncode != 0 or "Controller" not in show.stdout:
        return {"available": False, "powered": False, "blocked": False, "reason": "no Bluetooth adapter"}
    blocked = False
    rf = _run(["rfkill", "list", "bluetooth"]) if shutil.which("rfkill") else None
    if rf is not None:
        blocked = bool(re.search(r"Soft blocked:\s*yes", rf.stdout))
    return {"available": True, "powered": bool(re.search(r"Powered:\s*yes", show.stdout)), "blocked": blocked, "reason": ""}


def set_power(on: bool) -> dict:
    st = state()
    if not st["available"]:
        return {**st, "ok": False}
    if on:
        if shutil.which("rfkill"):
            _run(["rfkill", "unblock", "bluetooth"])
        _run(["bluetoothctl", "power", "on"])
    else:
        _run(["bluetoothctl", "power", "off"])
        if shutil.which("rfkill"):
            _run(["rfkill", "block", "bluetooth"])
    for _ in range(8):  # the adapter takes a moment to report the new state
        st = state()
        if st["powered"] == on:
            break
        time.sleep(0.4)
    return {**st, "ok": st["powered"] == on}


def toggle() -> dict:
    return set_power(not state()["powered"])
