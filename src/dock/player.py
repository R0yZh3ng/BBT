"""Now-playing via MPRIS (playerctl) + synced lyrics from LRCLIB."""
from __future__ import annotations

import json
import re
import subprocess
import urllib.parse
import urllib.request

FMT = "{{status}}\t{{artist}}\t{{title}}\t{{mpris:length}}\t{{position}}\t{{mpris:artUrl}}\t{{album}}"
ACTIONS = {"play-pause": ["play-pause"], "next": ["next"], "previous": ["previous"]}
_cache: dict[str, dict] = {}
_LRC = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)")


def _run(args: list[str]) -> str | None:
    try:
        p = subprocess.run(["playerctl", *args], capture_output=True, text=True, timeout=3)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 else None


def now_playing() -> dict:
    out = _run(["metadata", "--format", FMT])
    if not out or "\t" not in out:
        return {"status": "Stopped"}
    status, artist, title, length, pos, art, album = (out.rstrip("\n").split("\t") + [""] * 7)[:7]
    try:
        dur, position = int(length or 0) / 1e6, int(pos or 0) / 1e6
    except ValueError:
        dur = position = 0.0
    return {"status": status, "artist": artist, "title": title, "album": album,
            "duration": dur, "position": position, "art": art,
            "key": f"{artist}|{title}|{round(dur)}"}


def parse_lrc(text: str) -> list[dict]:
    lines = []
    for raw in text.splitlines():
        m = _LRC.match(raw.strip())
        if m:
            lines.append({"t": int(m[1]) * 60 + float(m[2]), "text": m[3].strip()})
    return sorted(lines, key=lambda x: x["t"])


def lyrics(artist: str, title: str, duration: float) -> dict:
    key = f"{artist}|{title}|{round(duration)}"
    if key in _cache:
        return _cache[key]
    q = urllib.parse.urlencode({"artist_name": artist, "track_name": title,
                                "duration": round(duration)})
    result: dict = {"synced": False, "lines": []}
    try:
        req = urllib.request.Request(f"https://lrclib.net/api/get?{q}",
                                     headers={"User-Agent": "dock/0.1"})
        with urllib.request.urlopen(req, timeout=6) as r:
            d = json.load(r)
        if d.get("syncedLyrics"):
            result = {"synced": True, "lines": parse_lrc(d["syncedLyrics"])}
        elif d.get("plainLyrics"):
            result = {"synced": False,
                      "lines": [{"t": 0, "text": x} for x in d["plainLyrics"].splitlines()]}
    except Exception:
        return result  # don't cache failures (network blips)
    _cache[key] = result
    return result


def seek(seconds: float) -> bool:
    """Jump to an absolute position (MPRIS `playerctl position <s>`)."""
    return _run(["position", f"{max(0.0, seconds):.3f}"]) is not None


def control(action: str) -> bool:
    return action in ACTIONS and _run(ACTIONS[action]) is not None
