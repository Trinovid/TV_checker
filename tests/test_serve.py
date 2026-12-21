import http.client
import json
import socket
import threading
from http.server import ThreadingHTTPServer

import pytest

from tv_checker import db
from tv_checker.plex import PlexError
from tv_checker.serve import Server, Syncer, make_handler, serve


PART = {"basename": "show.s01e01.mkv", "size_bytes": 5, "rating_key": "7", "show_rating_key": "1", "show_title": "Show",
        "season": 1, "episode": 1, "tmdb_id": None, "tvdb_id": None, "imdb_id": None}


class FakePlex:
    def __init__(self):
        self.calls = []

    def set_watched(self, key, watched):
        if key == "99":
            raise PlexError("Plex /:/scrobble failed: HTTP 404")
        self.calls.append((key, watched))


@pytest.fixture
def server(tmp_path):
    path = str(tmp_path / "c.db")
    conn = db.connect(path)
    db.upsert_file(conn, {"path": "/tv/Show/Show.S01E01.mkv", "size_bytes": 5, "mtime": 0},
                   {"show": "Show", "year": None, "season": 1, "episodes": [1]})
    db.store_plex(conn, "srv", [PART])
    conn.commit()
    conn.close()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    plex = FakePlex()
    httpd = Server(("127.0.0.1", port), make_handler(path, plex, port))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield port, plex, path
    httpd.shutdown()
    httpd.server_close()


def _req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers or {})
    r = c.getresponse()
    return r.status, r.read()


def test_page_is_live_and_shows_plex_key(server):
    port, _, _ = server
    status, page = _req(port, "GET", "/")
    assert status == 200 and b'"live":true' in page and b'"plex_keys":["7"]' in page
    assert _req(port, "GET", "/", headers={"Host": "evil.example"})[0] == 403   # DNS rebinding


def test_mark_watched_updates_plex_and_cache(server):
    port, plex, path = server
    ok = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
    status, body = _req(port, "POST", "/api/watched", {"keys": ["7", "7", "99"], "watched": True}, ok)
    out = json.loads(body)
    assert status == 200 and out["done"] == ["7"] and out["failed"] == ["99"] and "404" in out["error"]
    assert plex.calls == [("7", True)]
    assert db.connect(path).execute("SELECT view_count FROM plex_parts").fetchone()[0] == 1


@pytest.mark.parametrize("body,headers,code", [
    ({"keys": ["7"], "watched": True}, {"Content-Type": "application/json", "Origin": "https://evil.example"}, 403),
    ({"keys": ["7"], "watched": True}, {"Content-Type": "text/plain"}, 403),   # no Origin, simple request
    ({"keys": ["7; drop"], "watched": True}, {"Content-Type": "application/json"}, 400),
    ({"keys": ["7"], "watched": "yes"}, {"Content-Type": "application/json"}, 400),
])
def test_rejects_other_sites_and_bad_input(server, body, headers, code):
    port, plex, _ = server
    if code == 400:
        headers = {**headers, "Origin": f"http://localhost:{port}"}
    assert _req(port, "POST", "/api/watched", body, headers)[0] == code
    assert plex.calls == []


class FakeSyncPlex(FakePlex):
    def __init__(self, watched=0):
        super().__init__()
        self.watched = watched

    def machine_id(self):
        return "srv"

    def episodes(self):
        return [{**PART, "view_count": self.watched, "last_viewed_at": None}]


def test_syncer_version_moves_only_when_the_library_changes(tmp_path):
    folder = tmp_path / "Films"
    folder.mkdir()
    path = str(tmp_path / "c.db")
    plex = FakeSyncPlex()
    syncer = Syncer(path, plex, [str(folder)], settle_minutes=0)
    syncer.sync_once()
    syncer.sync_once()
    assert syncer.version == 0 and syncer.runs == 2       # nothing changed
    plex.watched = 1                                      # watched in Plex
    syncer.sync_once()
    assert syncer.version == 1
    with open(folder / "New.Show.S01E01.mkv", "wb") as fh:  # a new file above the 100 MB minimum
        fh.truncate(101 * 1024 * 1024)
    stats = syncer.sync_once()
    assert stats["probed"] == 1 and syncer.version == 2
    assert syncer.sync_once()["skipped"] == 0 and syncer.version == 2   # re-read (it errors) but nothing new


def test_marking_watched_is_not_reported_back_as_a_change(server):
    port, _, path = server
    syncer = Syncer(path, FakeSyncPlex(), [], settle_minutes=0)
    syncer.sync_once()
    conn = db.connect(path)
    conn.execute("UPDATE plex_parts SET view_count = 1")
    syncer.rebaseline(conn)                               # what the watched endpoint does after its update
    conn.close()
    syncer.plex.watched = 1                               # Plex now agrees
    syncer.sync_once()
    assert syncer.version == 0


def test_sync_endpoint_wakes_the_syncer(tmp_path):
    path = str(tmp_path / "c.db")
    db.connect(path).close()
    syncer = Syncer(path, FakeSyncPlex(), [], settle_minutes=0)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    httpd = Server(("127.0.0.1", port), make_handler(path, FakePlex(), port, syncer))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        ok = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
        assert _req(port, "POST", "/api/sync", {}, {"Content-Type": "application/json", "Origin": "https://evil.example"})[0] == 403
        assert _req(port, "POST", "/api/sync", {}, ok)[0] == 200 and syncer.wake.is_set()
        status = json.loads(_req(port, "GET", "/api/status")[1])
        assert set(status) >= {"version", "busy", "last_sync", "runs"}
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_second_launch_opens_the_running_dashboard(server, monkeypatch):
    port, plex, path = server
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    assert serve(path, plex, port=port) == 0          # port taken by our own server: just open it
    assert opened == [f"http://127.0.0.1:{port}/"]
