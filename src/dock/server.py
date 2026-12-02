from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
import secrets
import socket
import subprocess
from pathlib import Path

import psutil
import uvicorn
import yaml
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import player
from .futu_src import FutuSource
from .quotes import Poller, QuoteFeed

ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).parent / "static"
TOKEN_FILE = ROOT / ".dock_token"


def load_config(path: Path | None = None) -> dict:
    path = path or ROOT / "config.yaml"
    if not path.exists():
        path = ROOT / "config.example.yaml"
    cfg = yaml.safe_load(path.read_text())
    ids = [c["id"] for c in cfg.get("commands", [])]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate command ids in config")
    return cfg


def load_token() -> str:
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_urlsafe(24))
        TOKEN_FILE.chmod(0o600)
    return TOKEN_FILE.read_text().strip()


def build_pollers(cfg: dict):
    fc = cfg.get("futu") or {}
    futu = FutuSource(fc.get("host", "127.0.0.1"), fc.get("port", 11111), fc.get("markets")) if fc.get("enabled") else None
    feed = QuoteFeed(cfg["watchlist"], futu)
    quotes = Poller(feed, cfg.get("refresh_seconds", 5))
    pos = Poller(futu.positions, 30) if futu else None
    return feed, quotes, pos


def create_app(cfg: dict, token: str, pollers=None) -> FastAPI:
    feed, quotes_p, pos_p = pollers or build_pollers(cfg)
    all_p = [p for p in (quotes_p, pos_p) if p]

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        for p in all_p:
            p.start()
        yield
        for p in all_p:
            p.stop()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    commands = {c["id"]: c for c in cfg.get("commands", [])}

    def auth(request: Request) -> None:
        got = request.headers.get("x-token", "")
        if not hmac.compare_digest(got, token):
            raise HTTPException(401, "bad token")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/s/{tok}")
    def index_with_token(tok: str) -> FileResponse:
        # The token lives in the path so Add to Home Screen bookmarks it (iOS drops #fragments).
        # Bake the token into the manifest link server-side: iOS reads the manifest at
        # Add-to-Home-Screen time, before any JS could set it.
        html = (STATIC / "index.html").read_text()
        if hmac.compare_digest(tok, token):
            html = html.replace('href="/manifest.webmanifest"', f'href="/manifest.webmanifest?t={tok}"', 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/manifest.webmanifest")
    def manifest(t: str = "") -> JSONResponse:
        # start_url carries the token so the Home Screen icon opens already authorised.
        start = "/s/" + t if t and hmac.compare_digest(t, token) else "/"
        return JSONResponse({
            "id": start, "scope": "/", "name": "Dock", "short_name": "Dock", "display": "standalone",
            "orientation": "any", "background_color": "#000000", "theme_color": "#000000",
            "start_url": start,
            "icons": [{"src": "/static/icon-180.png", "sizes": "180x180", "type": "image/png"},
                      {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"}],
        }, media_type="application/manifest+json")

    @app.get("/api/quotes", dependencies=[Depends(auth)])
    def quotes() -> dict:
        d = quotes_p.data or {}
        order = cfg["watchlist"]
        return {"updated": quotes_p.updated, "error": quotes_p.error, "source": feed.source,
                "quotes": [d[s] for s in order if s in d]}

    @app.get("/api/portfolio", dependencies=[Depends(auth)])
    def portfolio() -> dict:
        if pos_p is None:
            return {"enabled": False}
        return {"enabled": True, "updated": pos_p.updated, "error": pos_p.error,
                **(pos_p.data or {"positions": [], "totals": {"market_val": 0, "pl_val": 0}})}

    @app.get("/api/nowplaying", dependencies=[Depends(auth)])
    def nowplaying() -> dict:
        return player.now_playing()

    @app.get("/api/lyrics", dependencies=[Depends(auth)])
    def lyrics(artist: str, title: str, duration: float) -> dict:
        return player.lyrics(artist, title, duration)

    @app.post("/api/player/{action}", dependencies=[Depends(auth)])
    def player_ctl(action: str) -> dict:
        if action not in player.ACTIONS:
            raise HTTPException(404, "unknown action")
        return {"ok": player.control(action)}

    @app.get("/api/commands", dependencies=[Depends(auth)])
    def list_commands() -> list[dict]:
        return [
            {k: c.get(k) for k in ("id", "label", "icon", "confirm")}
            for c in commands.values()
        ]

    @app.post("/api/run/{cmd_id}", dependencies=[Depends(auth)])
    def run(cmd_id: str) -> dict:
        cmd = commands.get(cmd_id)
        if cmd is None:
            raise HTTPException(404, "unknown command")
        try:
            p = subprocess.run(
                cmd["argv"], capture_output=True, text=True, timeout=10, shell=False
            )
        except FileNotFoundError:
            return {"ok": False, "output": f"not installed: {cmd['argv'][0]}"}
        except subprocess.TimeoutExpired:
            return {"ok": False, "output": "timed out"}
        return {"ok": p.returncode == 0, "output": (p.stdout + p.stderr).strip()[:500]}

    @app.get("/api/status", dependencies=[Depends(auth)])
    def status() -> dict:
        vm = psutil.virtual_memory()
        return {
            "host": socket.gethostname(),
            "cpu": psutil.cpu_percent(interval=None),
            "mem": vm.percent,
        }

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main() -> None:
    cfg, token = load_config(), load_token()
    port = cfg.get("port", 8765)
    print(f"\n  Open on your iPhone:  http://{lan_ip()}:{port}/s/{token}\n")
    uvicorn.run(create_app(cfg, token), host="0.0.0.0", port=port, log_level="warning")
