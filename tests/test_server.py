import pytest
from fastapi.testclient import TestClient

from dock import player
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
