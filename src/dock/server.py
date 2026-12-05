from __future__ import annotations

import hmac
import json
import re
from contextlib import asynccontextmanager
import secrets
import socket
import subprocess
import urllib.error
from pathlib import Path

import psutil
import uvicorn
import yaml
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import bluetooth, launch, market, news, player, spotify as spotify_mod, stock
from .futu_src import FutuSource
from .quotes import Poller, QuoteFeed, yahoo_fetch

ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).parent / "static"
TOKEN_FILE = ROOT / ".dock_token"


def load_config(path: Path | None = None) -> dict:
    path = path or ROOT / "config.yaml"
    if not path.exists():
        path = ROOT / "config.example.yaml"
    cfg = yaml.safe_load(path.read_text())
    for key in ("commands", "launchers"):
        ids = [c["id"] for c in cfg.get(key, [])]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate {key} ids in config")
        for c in cfg.get(key, []):
            if key == "launchers" and not (c.get("url") or c.get("argv")):
                raise ValueError(f"launcher {c['id']!r} needs a url or argv")
    return cfg


def load_token() -> str:
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_urlsafe(24))
        TOKEN_FILE.chmod(0o600)
    return TOKEN_FILE.read_text().strip()


def normalize_symbol(raw: str) -> str:
    """'nvda' -> US.NVDA, '700' -> HK.00700, '600519.SS' -> SH.600519, BTC-USD stays."""
    s = raw.strip().upper().replace(" ", "")
    if not re.fullmatch(r"[A-Z0-9.\-=^]{1,15}", s):
        raise ValueError("invalid symbol")
    if s.startswith(("US.", "HK.", "SH.", "SZ.")):
        return s
    if m := re.fullmatch(r"(\d{1,5})(\.HK)?", s):
        return "HK." + m[1].zfill(5)
    if m := re.fullmatch(r"(\d{6})\.(SS|SH)", s):
        return "SH." + m[1]
    if m := re.fullmatch(r"(\d{6})\.SZ", s):
        return "SZ." + m[1]
    if re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", s):
        return "US." + s
    return s  # crypto/FX/index etc: Yahoo format


def load_watchlist(cfg: dict, path: Path) -> list[str]:
    if path.exists():
        try:
            return [str(x) for x in json.loads(path.read_text())]
        except (ValueError, OSError):
            pass
    return list(cfg["watchlist"])


def build_pollers(cfg: dict):
    fc = cfg.get("futu") or {}
    futu = FutuSource(fc.get("host", "127.0.0.1"), fc.get("port", 11111), fc.get("markets")) if fc.get("enabled") else None
    feed = QuoteFeed(cfg["watchlist"], futu)
    quotes = Poller(feed, cfg.get("refresh_seconds", 5))
    pos = Poller(futu.positions, 30) if futu else None
    return feed, quotes, pos


def create_app(cfg: dict, token: str, pollers=None, index_p=None, stocks=None) -> FastAPI:
    if index_p is None and pollers is None:
        index_p = Poller(lambda: yahoo_fetch(list(market.INDICES)), 30)
    feed, quotes_p, pos_p = pollers or build_pollers(cfg)
    all_p = [p for p in (quotes_p, pos_p, index_p) if p]
    stocks = stocks or stock.StockData(getattr(feed, "futu", None))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        for p in all_p:
            p.start()
        yield
        for p in all_p:
            p.stop()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    commands = {c["id"]: c for c in cfg.get("commands", [])}
    launchers = {l["id"]: l for l in cfg.get("launchers", [])}
    sp_cfg = cfg.get("spotify") or {}
    sp = spotify_mod.Spotify(
        sp_cfg.get("client_id"),
        f"http://127.0.0.1:{cfg.get('port', 8765)}/spotify/callback",
        Path(cfg.get("spotify_token_file") or ROOT / "data" / "spotify.json"))
    wl_file = Path(cfg.get("watchlist_file") or ROOT / "data" / "watchlist.json")
    watch = load_watchlist(cfg, wl_file)
    if hasattr(feed, "symbols"):
        feed.symbols = watch  # same list object: edits are picked up by the poller
    futu_cfg = cfg.get("futu") or {}

    def auth(request: Request) -> None:
        got = request.headers.get("x-token", "")
        if not hmac.compare_digest(got, token):
            raise HTTPException(401, "bad token")

    @app.get("/")
    def index() -> FileResponse:
        # no-store: Safari (esp. iPad) otherwise keeps serving an old copy of the app shell
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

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
        return {"updated": quotes_p.updated, "error": quotes_p.error, "source": feed.source,
                "futu": {"enabled": bool(futu_cfg.get("enabled")), "error": getattr(getattr(feed, "futu", None), "error", None)},
                "watchlist": list(watch),
                "quotes": [d[s] for s in watch if s in d]}

    def save_watch() -> None:
        wl_file.parent.mkdir(parents=True, exist_ok=True)
        wl_file.write_text(json.dumps(watch))

    @app.post("/api/watchlist", dependencies=[Depends(auth)])
    def watch_add(body: dict) -> dict:
        try:
            sym = normalize_symbol(str(body.get("symbol", "")))
        except ValueError:
            raise HTTPException(400, "invalid symbol")
        if sym in watch:
            return {"ok": True, "symbol": sym, "watchlist": list(watch)}
        if len(watch) >= 40:
            raise HTTPException(400, "watchlist full (40)")
        fetch = getattr(feed, "fetch", None)
        if fetch:
            try:
                got = fetch([sym])
            except Exception:
                got = {}
            if sym not in got:
                raise HTTPException(404, f"no quotes found for {sym}")
            if isinstance(quotes_p.data, dict):
                quotes_p.data = {**quotes_p.data, **got}
        watch.append(sym)
        save_watch()
        return {"ok": True, "symbol": sym, "watchlist": list(watch)}

    @app.delete("/api/watchlist/{sym}", dependencies=[Depends(auth)])
    def watch_remove(sym: str) -> dict:
        if sym in watch:
            watch.remove(sym)
            save_watch()
        return {"ok": True, "watchlist": list(watch)}

    @app.put("/api/watchlist", dependencies=[Depends(auth)])
    def watch_reorder(body: dict) -> dict:
        order = [s for s in body.get("order", []) if s in watch]
        order += [s for s in watch if s not in order]
        watch[:] = order
        save_watch()
        return {"ok": True, "watchlist": list(watch)}

    @app.post("/api/clipboard", dependencies=[Depends(auth)])
    def clipboard(body: dict) -> dict:
        text = str(body.get("text", ""))[:20000]
        try:
            p = subprocess.run(["wl-copy"], input=text, text=True, timeout=5,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # wl-copy forks; piped output would hang
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return {"ok": False, "output": "wl-copy unavailable"}
        return {"ok": p.returncode == 0, "output": ""}

    @app.get("/api/portfolio", dependencies=[Depends(auth)])
    def portfolio() -> dict:
        if pos_p is None:
            return {"enabled": False}
        return {"enabled": True, "updated": pos_p.updated, "error": pos_p.error,
                **(pos_p.data or {"positions": [], "totals": {"market_val": 0, "pl_val": 0}})}

    def check_symbol(sym: str) -> str:
        if not re.fullmatch(r"[A-Z0-9.\-=^]{1,15}", sym):
            raise HTTPException(400, "invalid symbol")
        return sym

    @app.get("/api/chart/{sym}", dependencies=[Depends(auth)])
    def chart(sym: str, tf: str = "time") -> dict:
        if tf not in stock.TIMEFRAMES:
            raise HTTPException(400, "unknown timeframe")
        try:
            return stocks.chart(check_symbol(sym), tf)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(502, f"no chart data: {e}")

    @app.get("/api/stock/{sym}", dependencies=[Depends(auth)])
    def stock_stats(sym: str) -> dict:
        try:
            return stocks.stats(check_symbol(sym))
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(502, f"no stock data: {e}")

    @app.get("/api/news", dependencies=[Depends(auth)])
    def headlines(topic: str = "top") -> dict:
        if topic != "stocks" and topic not in news.TOPICS:
            raise HTTPException(400, "unknown topic")
        try:
            return {"items": news.headlines(topic, list(watch))}
        except Exception as e:
            raise HTTPException(502, f"Google News unreachable: {e}")

    @app.get("/api/market", dependencies=[Depends(auth)])
    def market_state() -> dict:
        data = (index_p.data if index_p else None) or {}
        return {**market.session(), "indices": [
            {"name": name, "price": data[s]["price"], "pct": data[s]["pct"]}
            for s, name in market.INDICES.items() if s in data]}

    @app.get("/api/nowplaying", dependencies=[Depends(auth)])
    def nowplaying() -> dict:
        return player.now_playing()

    @app.get("/api/lyrics", dependencies=[Depends(auth)])
    def lyrics(artist: str, title: str, duration: float) -> dict:
        return player.lyrics(artist, title, duration)

    @app.post("/api/player/seek/{secs}", dependencies=[Depends(auth)])
    def player_seek(secs: float) -> dict:
        if not 0 <= secs <= 86400:
            raise HTTPException(400, "bad position")
        return {"ok": player.seek(secs)}

    @app.post("/api/player/{action}", dependencies=[Depends(auth)])
    def player_ctl(action: str) -> dict:
        if action not in player.ACTIONS:
            raise HTTPException(404, "unknown action")
        return {"ok": player.control(action)}

    @app.get("/api/commands", dependencies=[Depends(auth)])
    def list_commands() -> list[dict]:
        return [
            {k: c.get(k) for k in ("id", "label", "icon", "confirm", "bar")}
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

    @app.get("/api/launchers", dependencies=[Depends(auth)])
    def list_launchers() -> list[dict]:
        return [{k: l.get(k) for k in ("id", "label", "icon")} for l in launchers.values()]

    @app.post("/api/launch/{lid}", dependencies=[Depends(auth)])
    def do_launch(lid: str) -> dict:
        item = launchers.get(lid)
        if item is None:
            raise HTTPException(404, "unknown launcher")
        return launch.launch(item, cfg.get("browser"))

    @app.get("/api/spotify/status", dependencies=[Depends(auth)])
    def sp_status() -> dict:
        return {"configured": sp.configured, "connected": sp.connected, "redirect_uri": sp.redirect_uri}

    @app.post("/api/spotify/connect", dependencies=[Depends(auth)])
    def sp_connect() -> dict:
        if not sp.configured:
            raise HTTPException(400, "spotify.client_id missing in config.yaml")
        # The login must happen in a browser ON THE PC (the redirect goes to 127.0.0.1 there).
        return launch.launch({"url": sp.auth_url()}, cfg.get("browser"))

    @app.get("/spotify/callback")
    def sp_callback(code: str = "", state: str = "", error: str = "") -> PlainTextResponse:
        # Unauthenticated by design (Spotify redirects the PC's browser here); the one-time
        # `state` minted by /api/spotify/connect is what authorises it.
        try:
            ok = bool(code) and not error and sp.handle_callback(code, state)
        except Exception:
            ok = False
        return PlainTextResponse("Spotify connected. You can close this tab." if ok else "Spotify login failed or expired. Try Connect again.", status_code=200 if ok else 400)

    @app.get("/api/spotify/library/{kind}", dependencies=[Depends(auth)])
    def sp_library(kind: str) -> dict:
        if not sp.connected:
            raise HTTPException(409, "not connected")
        try:
            return {"items": sp.library(kind)}
        except ValueError:
            raise HTTPException(404, "unknown kind")
        except urllib.error.HTTPError as e:
            raise HTTPException(502, f"Spotify API {e.code}")
        except (OSError, PermissionError) as e:
            raise HTTPException(502, str(e))

    @app.post("/api/spotify/play", dependencies=[Depends(auth)])
    def sp_play(body: dict) -> dict:
        ok = spotify_mod.play(str(body.get("uri", "")))
        return {"ok": ok, "output": "" if ok else "Is Spotify open on the PC?"}

    @app.get("/api/bluetooth", dependencies=[Depends(auth)])
    def bt_state() -> dict:
        return bluetooth.state()

    @app.post("/api/bluetooth/{action}", dependencies=[Depends(auth)])
    def bt_set(action: str) -> dict:
        if action not in ("on", "off", "toggle"):
            raise HTTPException(404, "unknown action")
        return bluetooth.toggle() if action == "toggle" else bluetooth.set_power(action == "on")

    @app.get("/api/status", dependencies=[Depends(auth)])
    def status() -> dict:
        vm = psutil.virtual_memory()
        return {
            "host": socket.gethostname(),
            "cpu": psutil.cpu_percent(interval=None),
            "mem": vm.percent,
        }

    @app.middleware("http")
    async def no_cache_static(request: Request, call_next):
        resp = await call_next(request)
        if request.url.path.startswith("/static/") or request.url.path == "/manifest.webmanifest":
            resp.headers["Cache-Control"] = "no-cache"  # always revalidate; stays cheap via ETag
        return resp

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
    url = f"http://{lan_ip()}:{port}/s/{token}"
    print(f"\n  Open on your iPhone / iPad:  {url}")
    print(f"  (token alone, if the link wraps or the app asks for it):\n\n  {token}\n")
    try:  # scan with the phone/iPad camera: no typing or copy-paste needed
        import segno
        print("  Or scan this with the camera:\n")
        segno.make(url, error="m").terminal(compact=True, border=2)
        print()
    except Exception:
        pass
    uvicorn.run(create_app(cfg, token), host="0.0.0.0", port=port, log_level="warning")
