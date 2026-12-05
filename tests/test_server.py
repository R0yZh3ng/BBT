from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from dock import market, news, player, stock
from dock.server import create_app


class P:
    def __init__(self, data=None): self.data, self.updated, self.error = data, 1.0, None
    def start(self): pass
    def stop(self): pass


class Feed: source = "yahoo"


CFG = {
    "watchlist": ["US.SPY"],
    "commands": [
        {"id": "hi", "label": "Hi", "argv": ["echo", "hello"]},
        {"id": "missing", "label": "X", "argv": ["definitely-not-a-binary"]},
    ],
}


@pytest.fixture
def client(tmp_path):
    q = P({"US.SPY": {"symbol": "US.SPY", "price": 1}})
    cfg = {**CFG, "watchlist_file": str(tmp_path / "wl.json")}  # never read/write the real data/watchlist.json
    with TestClient(create_app(cfg, "secret", (Feed(), q, None))) as c:
        yield c


def h(t="secret"): return {"x-token": t}


def test_market_endpoint(client):
    d = client.get("/api/market", headers=h()).json()
    assert d["seconds"] > 0 and isinstance(d["open"], bool) and d["indices"] == []
    assert client.get("/api/market", headers=h("nope")).status_code == 401


@pytest.mark.parametrize("now,is_open,seconds", [
    ("2026-12-03 15:13", True, 47 * 60),          # ordinary Thursday
    ("2026-12-03 09:00", False, 30 * 60),         # before the bell
    ("2026-11-27 12:00", True, 3600),             # early close after Thanksgiving
    ("2026-12-24 14:00", False, 91.5 * 3600),     # over Christmas and the weekend
    ("2026-04-02 16:00", False, 89.5 * 3600),     # Good Friday
    ("2026-03-06 16:00", False, 64.5 * 3600),     # spring-forward weekend loses an hour
])
def test_market_session(now, is_open, seconds):
    t = datetime.fromisoformat(now).replace(tzinfo=market.NY)
    assert market.session(t) == {"open": is_open, "seconds": int(seconds)}


def test_news_parse_and_queries(client, monkeypatch):
    xml = b"""<rss><channel><item><title>Big &amp; news - Wire</title><link>https://news.google.com/a</link>
      <pubDate>Fri, 04 Dec 2026 10:00:00 GMT</pubDate><source url="x">Wire</source></item>
      <item><title>Bad link</title><link>javascript:alert(1)</link></item></channel></rss>"""
    [item] = news.parse(xml)
    assert item["title"] == "Big & news" and item["source"] == "Wire" and item["time"] > 0
    assert news.stock_query(["US.NVDA", "HK.00700", "BTC-USD"]) == "(NVDA OR BTC) stock when:2d"
    monkeypatch.setattr(news, "headlines", lambda topic, watch: [item])
    assert client.get("/api/news?topic=tech", headers=h()).json()["items"] == [item]
    assert client.get("/api/news?topic=nope", headers=h()).status_code == 400
    assert client.get("/api/news", headers=h("nope")).status_code == 401


def test_rejects_bad_token(client):
    for path in ("/api/quotes", "/api/portfolio", "/api/nowplaying"):
        assert client.get(path, headers=h("nope")).status_code == 401
    assert client.post("/api/run/hi").status_code == 401
    assert client.post("/api/player/next").status_code == 401


def test_quotes_ordered_and_portfolio_disabled(client):
    assert client.get("/api/quotes", headers=h()).json()["quotes"][0]["symbol"] == "US.SPY"
    assert client.get("/api/portfolio", headers=h()).json() == {"enabled": False}


def test_run_known_command(client):
    assert client.post("/api/run/hi", headers=h()).json() == {"ok": True, "output": "hello"}


def test_unknown_command_and_player_action_404(client):
    assert client.post("/api/run/rm -rf /", headers=h()).status_code == 404
    assert client.post("/api/player/stop-everything", headers=h()).status_code == 404


def test_missing_binary_reported(client):
    assert client.post("/api/run/missing", headers=h()).json()["ok"] is False


def test_command_list_hides_argv(client):
    assert all("argv" not in c for c in client.get("/api/commands", headers=h()).json())


def test_parse_lrc():
    lines = player.parse_lrc("[00:01.50] hello\n[01:02.00]world\njunk")
    assert lines == [{"t": 1.5, "text": "hello"}, {"t": 62.0, "text": "world"}]


def test_manifest_start_url_carries_token_only_if_valid(client):
    ok = client.get("/manifest.webmanifest?t=secret").json()
    assert ok["start_url"] == "/s/secret"
    assert client.get("/manifest.webmanifest?t=wrong").json()["start_url"] == "/"


def test_token_path_serves_page(client):
    r = client.get("/s/secret")
    assert r.status_code == 200 and "<title>Dock</title>" in r.text


def test_token_page_bakes_token_into_manifest_link(client):
    assert 'href="/manifest.webmanifest?t=secret"' in client.get("/s/secret").text
    assert "?t=" not in client.get("/s/wrong").text.split('rel="manifest"')[1].split(">")[0]


def test_watchlist_add_remove_persist(tmp_path):
    class F:
        source = "yahoo"; symbols = None
        def fetch(self, syms): return {s: {"symbol": s, "price": 1} for s in syms if s != "US.NOPE"}
    cfg = {**CFG, "watchlist_file": str(tmp_path / "wl.json")}
    with TestClient(create_app(cfg, "secret", (F(), P({}), None))) as c:
        r = c.post("/api/watchlist", json={"symbol": "nvda"}, headers=h())
        assert r.json()["watchlist"] == ["US.SPY", "US.NVDA"]
        assert c.post("/api/watchlist", json={"symbol": "700"}, headers=h()).json()["symbol"] == "HK.00700"
        assert c.post("/api/watchlist", json={"symbol": "nope"}, headers=h()).status_code == 404
        assert c.post("/api/watchlist", json={"symbol": "a b;"}, headers=h()).status_code == 400
        assert c.post("/api/watchlist", json={"symbol": "x"}).status_code == 401
        assert c.delete("/api/watchlist/US.SPY", headers=h()).json()["watchlist"] == ["US.NVDA", "HK.00700"]
    with TestClient(create_app(cfg, "secret", (F(), P({}), None))) as c:  # reloaded from disk
        assert c.get("/api/quotes", headers=h()).json()["watchlist"] == ["US.NVDA", "HK.00700"]


def test_seek_endpoint(client, monkeypatch):
    calls = []
    monkeypatch.setattr(player, "_run", lambda args: calls.append(args) or "")
    assert client.post("/api/player/seek/12.5").status_code == 401
    assert client.post("/api/player/seek/12.5", headers=h()).json() == {"ok": True}
    assert calls == [["position", "12.500"]]
    assert client.post("/api/player/seek/-3", headers=h()).status_code == 400
    assert client.post("/api/player/seek/999999", headers=h()).status_code == 400


def test_launchers(tmp_path, monkeypatch):
    from dock import launch
    spawned = []
    monkeypatch.setattr(launch, "active_workspace", lambda: 3)
    monkeypatch.setattr(launch, "bring_here", lambda cls, ws: cls == "running-app")
    monkeypatch.setattr(launch, "spawn", lambda argv, ws: spawned.append((argv, ws)) or True)
    cfg = {**CFG, "watchlist_file": str(tmp_path / "wl.json"), "browser": ["echo", "--new-window"], "launchers": [
        {"id": "site", "label": "Site", "url": "https://example.com/x"},
        {"id": "run", "label": "Run", "argv": ["echo", "~/x"], "window_class": "running-app"},
        {"id": "app", "label": "App", "argv": ["echo", "~/x"]},
    ]}
    with TestClient(create_app(cfg, "secret", (Feed(), P({}), None))) as c:
        assert c.post("/api/launch/site").status_code == 401
        assert [l["id"] for l in c.get("/api/launchers", headers=h()).json()] == ["site", "run", "app"]
        assert c.post("/api/launch/nope", headers=h()).status_code == 404
        assert c.post("/api/launch/site", headers=h()).json()["ok"]
        assert spawned[-1] == (["echo", "--new-window", "https://example.com/x"], 3)  # same workspace
        assert c.post("/api/launch/run", headers=h()).json()["output"] == "brought here"  # existing window moved, not respawned
        assert len(spawned) == 1
        assert c.post("/api/launch/app", headers=h()).json()["ok"]
        assert "~" not in spawned[-1][0][1]  # ~ expanded


def test_launcher_config_validated():
    from dock.server import load_config
    import pytest as _pt, yaml, tempfile, pathlib
    f = pathlib.Path(tempfile.mkdtemp()) / "c.yaml"
    f.write_text(yaml.safe_dump({"watchlist": [], "launchers": [{"id": "x", "label": "X"}]}))
    with _pt.raises(ValueError):
        load_config(f)


def test_running_url_opens_existing_ui_instead_of_respawning(monkeypatch):
    from dock import launch
    spawned = []
    monkeypatch.setattr(launch, "active_workspace", lambda: 1)
    monkeypatch.setattr(launch, "spawn", lambda argv, ws: spawned.append(argv) or True)
    item = {"id": "n", "argv": ["echo", "ui"], "running_url": "http://127.0.0.1:8765"}
    monkeypatch.setattr(launch, "is_up", lambda url: True)
    launch.launch(item, ["echo", "--new-window"])
    assert spawned == [["echo", "--new-window", "http://127.0.0.1:8765"]]
    monkeypatch.setattr(launch, "is_up", lambda url: False)
    launch.launch(item, ["echo", "--new-window"])
    assert spawned[-1] == ["echo", "ui"]


def test_spotify_flow(tmp_path, monkeypatch):
    from dock import spotify as sp, launch
    calls = []
    def fake_http(url, data=None, headers=None):
        calls.append((url, data, headers))
        if url == sp.TOKEN:
            return {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600}
        if "/me/playlists" in url:
            return {"items": [{"id": "p1", "uri": "spotify:playlist:" + "a" * 22, "name": "Mix", "owner": {"display_name": "me"}, "images": [{"url": "big"}, {"url": "small"}]}, None], "next": None}
        if "/me/albums" in url:
            return {"items": [{"album": {"id": "a1", "uri": "spotify:album:" + "b" * 22, "name": "LP", "artists": [{"name": "X"}, {"name": "Y"}], "images": []}}], "next": None}
        raise AssertionError(url)
    monkeypatch.setattr(sp, "_http", fake_http)
    opened = []
    monkeypatch.setattr(launch, "launch", lambda item, browser=None: opened.append(item["url"]) or {"ok": True, "output": ""})
    played = []
    monkeypatch.setattr(sp.subprocess, "run", lambda argv, **k: played.append(argv) or type("R", (), {"returncode": 0})())
    cfg = {**CFG, "port": 8787, "watchlist_file": str(tmp_path / "wl.json"), "spotify_token_file": str(tmp_path / "sp.json"), "spotify": {"client_id": "CID"}}
    with TestClient(create_app(cfg, "secret", (Feed(), P({}), None))) as c:
        st = c.get("/api/spotify/status", headers=h()).json()
        assert st == {"configured": True, "connected": False, "redirect_uri": "http://127.0.0.1:8787/spotify/callback"}
        assert c.get("/api/spotify/library/playlists", headers=h()).status_code == 409
        assert c.post("/api/spotify/connect").status_code == 401
        assert c.post("/api/spotify/connect", headers=h()).json()["ok"]
        url = opened[0]
        q = dict(x.split("=", 1) for x in url.split("?", 1)[1].split("&"))
        assert q["code_challenge_method"] == "S256" and q["client_id"] == "CID"
        assert c.get("/spotify/callback?code=C&state=forged").status_code == 400  # state must match
        assert c.get(f"/spotify/callback?code=C&state={q['state']}").status_code == 200
        assert c.get(f"/spotify/callback?code=C&state={q['state']}").status_code == 400  # one-time
        tok_call = [x for x in calls if x[0] == sp.TOKEN][0]
        assert tok_call[1]["grant_type"] == "authorization_code" and "client_secret" not in tok_call[1]
        pl = c.get("/api/spotify/library/playlists", headers=h()).json()["items"]
        assert pl == [{"id": "p1", "uri": "spotify:playlist:" + "a" * 22, "name": "Mix", "sub": "me", "image": "small"}]
        assert c.get("/api/spotify/library/albums", headers=h()).json()["items"][0]["sub"] == "X, Y"
        assert c.get("/api/spotify/library/nope", headers=h()).status_code == 404
        assert c.post("/api/spotify/play", json={"uri": "spotify:playlist:" + "a" * 22}, headers=h()).json()["ok"]
        assert played[-1] == ["playerctl", "-p", "spotify", "open", "spotify:playlist:" + "a" * 22]
        assert not c.post("/api/spotify/play", json={"uri": "file:///etc/passwd"}, headers=h()).json()["ok"]
        assert not c.post("/api/spotify/play", json={"uri": "spotify:track:x; rm -rf"}, headers=h()).json()["ok"]


def test_bluetooth_power_sequence(tmp_path, monkeypatch):
    from dock import bluetooth as bt
    st = {"powered": False, "blocked": True}
    log = []
    def fake_run(argv):
        log.append(" ".join(argv))
        out = ""
        if argv[:2] == ["bluetoothctl", "show"]:
            out = f"Controller AA:BB (public)\n\tPowered: {'yes' if st['powered'] else 'no'}\n"
        elif argv[:2] == ["rfkill", "list"]:
            out = f"0: hci0: Bluetooth\n\tSoft blocked: {'yes' if st['blocked'] else 'no'}\n"
        elif argv[:2] == ["rfkill", "unblock"]:
            st["blocked"] = False
        elif argv[:2] == ["rfkill", "block"]:
            st["blocked"] = True
        elif argv[:3] == ["bluetoothctl", "power", "on"]:
            if not st["blocked"]:  # real behaviour: cannot power on while rfkill-blocked
                st["powered"] = True
        elif argv[:3] == ["bluetoothctl", "power", "off"]:
            st["powered"] = False
        return type("R", (), {"returncode": 0, "stdout": out})()
    monkeypatch.setattr(bt, "_run", fake_run)
    monkeypatch.setattr(bt.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(bt.time, "sleep", lambda s: None)
    cfg = {**CFG, "watchlist_file": str(tmp_path / "wl.json")}
    with TestClient(create_app(cfg, "secret", (Feed(), P({}), None))) as c:
        assert c.post("/api/bluetooth/on").status_code == 401
        assert c.get("/api/bluetooth", headers=h()).json() == {"available": True, "powered": False, "blocked": True, "reason": ""}
        r = c.post("/api/bluetooth/toggle", headers=h()).json()  # blocked + off -> must unblock first
        assert r["ok"] and r["powered"] and not r["blocked"]
        assert log.index("rfkill unblock bluetooth") < log.index("bluetoothctl power on")
        r = c.post("/api/bluetooth/toggle", headers=h()).json()
        assert r["ok"] and not r["powered"] and r["blocked"]
        assert c.post("/api/bluetooth/nope", headers=h()).status_code == 404
    monkeypatch.setattr(bt.shutil, "which", lambda n: None)
    assert bt.state()["available"] is False


def test_app_shell_is_not_cached(client):
    assert client.get("/").headers["cache-control"] == "no-store"
    assert client.get("/s/secret").headers["cache-control"] == "no-store"
    assert client.get("/static/icon.svg").headers["cache-control"] == "no-cache"


class Stocks:
    def chart(self, s, tf): return {"symbol": s, "tf": tf, "bars": []}
    def stats(self, s): return {"price": 1}


def test_chart_endpoints_validate_input(tmp_path):
    cfg = {**CFG, "watchlist_file": str(tmp_path / "wl.json")}
    with TestClient(create_app(cfg, "secret", (Feed(), P({}), None), stocks=Stocks())) as c:
        assert c.get("/api/chart/US.SPY?tf=day", headers=h()).json()["tf"] == "day"
        assert c.get("/api/stock/BTC-USD", headers=h()).json() == {"price": 1}
        assert c.get("/api/chart/US.SPY?tf=2h", headers=h()).status_code == 400
        assert c.get("/api/chart/bad symbol", headers=h()).status_code == 400
        assert c.get("/api/stock/US.SPY", headers=h("nope")).status_code == 401


def test_bars_trim_and_yearly():
    bars = [[f"2026-01-0{d} 10:00", 1, 2, 0, 1, 5] for d in range(1, 8)]
    assert [b[0][:10] for b in stock.trim(bars, "time")] == ["2026-01-07"]
    assert len(stock.trim(bars, "5d")) == 5
    months = [["2025-11-01", 1, 5, 1, 4, 10], ["2025-12-01", 4, 9, 3, 8, 10], ["2026-01-01", 8, 8, 6, 7, 1]]
    assert stock.yearly(months) == [["2025-12-01", 1, 9, 1, 8, 20], ["2026-01-01", 8, 8, 6, 7, 1]]
