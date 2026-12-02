"""Spotify library browsing (playlists / albums) via the Web API with PKCE login, plus
local playback through MPRIS (`playerctl -p spotify open <uri>`), which needs no Premium
device juggling: the PC's Spotify client just starts the context.

You register your own app at developer.spotify.com (redirect URI
http://127.0.0.1:<dock port>/spotify/callback) and put its client_id in config.yaml.
Tokens are stored in data/spotify.json (gitignored).
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

AUTH = "https://accounts.spotify.com/authorize"
TOKEN = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPES = "playlist-read-private playlist-read-collaborative user-library-read"
URI_RE = re.compile(r"^spotify:(playlist|album|track|artist|show):[A-Za-z0-9]{22}$|^spotify:collection:tracks$")


def _http(url: str, data: dict | None = None, headers: dict | None = None) -> dict:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers or {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


class Spotify:
    def __init__(self, client_id: str | None, redirect_uri: str, store: Path):
        self.client_id, self.redirect_uri, self.store = client_id, redirect_uri, store
        self._pending: dict[str, str] = {}  # state -> code_verifier
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, list]] = {}

    # ---- login (PKCE, no client secret) ----
    @property
    def configured(self) -> bool:
        return bool(self.client_id)

    def _load(self) -> dict | None:
        try:
            return json.loads(self.store.read_text())
        except (OSError, ValueError):
            return None

    @property
    def connected(self) -> bool:
        return bool(self._load())

    def auth_url(self) -> str:
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        with self._lock:
            self._pending = {state: verifier}  # one login at a time
        q = urllib.parse.urlencode({"client_id": self.client_id, "response_type": "code", "redirect_uri": self.redirect_uri,
                                    "scope": SCOPES, "state": state, "code_challenge_method": "S256", "code_challenge": challenge})
        return f"{AUTH}?{q}"

    def _save(self, tok: dict, old_refresh: str | None = None) -> None:
        self.store.parent.mkdir(parents=True, exist_ok=True)
        data = {"access_token": tok["access_token"], "refresh_token": tok.get("refresh_token") or old_refresh,
                "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 30}
        self.store.write_text(json.dumps(data))
        self.store.chmod(0o600)

    def handle_callback(self, code: str, state: str) -> bool:
        with self._lock:
            verifier = self._pending.pop(state, None)
        if not verifier:
            return False
        tok = _http(TOKEN, {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
                            "client_id": self.client_id, "code_verifier": verifier})
        self._save(tok)
        return True

    def _access(self) -> str:
        t = self._load()
        if not t:
            raise PermissionError("not connected")
        if time.time() >= t["expires_at"]:
            tok = _http(TOKEN, {"grant_type": "refresh_token", "refresh_token": t["refresh_token"], "client_id": self.client_id})
            self._save(tok, t["refresh_token"])
            t = self._load()
        return t["access_token"]

    # ---- library ----
    def _get(self, url: str) -> dict:
        return _http(url, headers={"Authorization": f"Bearer {self._access()}"})

    def library(self, kind: str) -> list[dict]:
        if kind not in ("playlists", "albums"):
            raise ValueError("kind")
        hit = self._cache.get(kind)
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        url = f"{API}/me/{kind}?limit=50"
        out: list[dict] = []
        while url and len(out) < 300:
            page = self._get(url)
            for it in page.get("items") or []:
                if kind == "albums":
                    it = (it or {}).get("album")  # saved-album wrapper
                if not it:
                    continue
                imgs = it.get("images") or []
                if kind == "albums":
                    sub = ", ".join(a["name"] for a in it.get("artists", []))
                else:
                    sub = (it.get("owner") or {}).get("display_name") or ""
                out.append({"id": it["id"], "uri": it["uri"], "name": it["name"], "sub": sub,
                            "image": imgs[-1]["url"] if imgs else None})
            url = page.get("next")
        self._cache[kind] = (time.time(), out)
        return out


def play(uri: str) -> bool:
    """Start a Spotify context on this PC's Spotify client."""
    if not URI_RE.match(uri):
        return False
    try:
        p = subprocess.run(["playerctl", "-p", "spotify", "open", uri], capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0
