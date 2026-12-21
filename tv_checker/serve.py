"""`python -m tv_checker serve`: the dashboard from a small local server that keeps itself up to date
and can mark episodes watched in Plex.

Every few minutes (or on "Sync now") it re-scans the TV folders, which only reads new or changed files,
refreshes Plex watched status and TMDB episode lists, and bumps a version number when anything changed; the page
polls that number and offers a refresh.

The Plex token stays in this process; the page only ever sees Plex's episode ids. The server listens on
127.0.0.1 only and accepts changes only from its own page (Host, Origin and a JSON body are checked),
so other websites open in the same browser can't use it.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import db
from .dashboard import render_dashboard
from .pipeline import enrich, log, scan, sync_plex
from .plex import PlexClient, PlexError
from .report import build_report
from .tmdb import TMDBError

MAX_KEYS = 20000   # a whole library of episodes, marked in one go


class Server(ThreadingHTTPServer):
    # The stdlib default lets a second server share the port on Windows; we want the bind to fail instead.
    allow_reuse_address = False
    daemon_threads = True


class Syncer:
    """Re-syncs the cache in a background thread; `version` goes up whenever the library changed."""

    def __init__(self, db_path, plex, folders, tmdb=None, every_minutes=5.0, settle_minutes=10.0, overrides=None):
        self.db_path, self.plex, self.folders, self.tmdb, self.overrides = db_path, plex, folders, tmdb, overrides
        self.every, self.settle = every_minutes * 60, settle_minutes * 60
        self.lock = threading.Lock()      # one writer at a time: a sync or a watched-status change
        self.wake = threading.Event()
        self.version, self.busy, self.last_sync, self.error, self.settling, self.runs = 0, False, None, None, 0, 0
        self._fp = None

    @staticmethod
    def fingerprint(conn) -> tuple:
        """Cheap summary of everything the dashboard shows; it changes when the library does."""
        return (tuple(conn.execute("SELECT count(*), total(size_bytes), total(mtime), total(tmdb_id), "
                                   "total(length(error)) FROM files").fetchone())
                + tuple(conn.execute("SELECT count(*), total(view_count), total(last_viewed_at) FROM plex_parts").fetchone())
                + tuple(conn.execute("SELECT count(*), total(length(air_date)) FROM episodes").fetchone())
                + tuple(conn.execute("SELECT count(*), total(length(next_air_date)) FROM shows").fetchone()))

    def rebaseline(self, conn) -> None:
        """After a change the page made itself (marking watched), don't report it back as new."""
        self._fp = self.fingerprint(conn)

    def sync_once(self) -> dict:
        with self.lock:
            conn = db.connect(self.db_path)
            try:
                stats = scan(conn, self.folders, settle_seconds=self.settle, verbose=False)
                errors = []
                try:
                    sync_plex(conn, self.plex)
                except PlexError as exc:
                    errors.append(f"Plex: {exc}")
                if self.tmdb:
                    try:
                        enrich(conn, self.tmdb, overrides_path=self.overrides)
                    except TMDBError as exc:
                        errors.append(f"TMDB: {exc}")
                conn.commit()
                fp = self.fingerprint(conn)
                if self._fp is not None and fp != self._fp:
                    self.version += 1
                    log(f"[{dt.datetime.now():%H:%M}] Library changed: {stats['probed']} file(s) read, "
                        f"{stats['removed']} removed. Open pages will offer a refresh.")
                self._fp = fp
                self.error = "; ".join(errors) or None
                self.settling = stats["settling"]
                return stats
            finally:
                conn.close()
                self.last_sync = dt.datetime.now().strftime("%H:%M")
                self.runs += 1

    def run_forever(self) -> None:
        while True:
            self.wake.wait(self.every)
            self.wake.clear()
            self.busy = True
            try:
                self.sync_once()
            except Exception as exc:  # noqa: BLE001  (a bad cycle, e.g. the drive went away, must not stop the loop)
                self.error = str(exc)
                log(f"! Sync failed: {exc}")
            finally:
                self.busy = False

    def status(self) -> dict:
        return {"version": self.version, "busy": self.busy, "last_sync": self.last_sync,
                "error": self.error, "settling": self.settling, "runs": self.runs}


def make_handler(db_path: str, plex: PlexClient, port: int, syncer: Syncer | None = None):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: dict) -> None:
            self._send(code, json.dumps(data).encode(), "application/json")

        def do_GET(self):
            if self.headers.get("Host") not in hosts:  # blocks DNS-rebinding pages
                return self._send(403, b"Forbidden", "text/plain")
            if self.path == "/api/status":
                return self._json(200, syncer.status() if syncer else {"version": 0})
            if self.path.split("?")[0] != "/":
                return self._send(404, b"Not found", "text/plain")
            conn = db.connect(db_path)
            try:
                report = build_report(conn)
            finally:
                conn.close()
            report["live"] = True
            report["version"] = syncer.version if syncer else 0
            report["last_sync"] = syncer.last_sync if syncer else None
            self._send(200, render_dashboard(report).encode("utf-8"), "text/html; charset=utf-8")

        def do_POST(self):
            origin_ok = self.headers.get("Origin") in {f"http://{h}" for h in hosts}
            if (self.path not in ("/api/watched", "/api/sync") or self.headers.get("Host") not in hosts or not origin_ok
                    or self.headers.get("Content-Type", "").split(";")[0] != "application/json"):
                return self._json(403, {"error": "Forbidden"})
            if self.path == "/api/sync":
                if not syncer:
                    return self._json(404, {"error": "Sync is off"})
                syncer.wake.set()
                return self._json(200, {"ok": True})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                keys = list(dict.fromkeys(str(k) for k in body["keys"]))
                watched = body["watched"]
                if not isinstance(watched, bool) or not 0 < len(keys) <= MAX_KEYS or not all(k.isdigit() for k in keys):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                return self._json(400, {"error": "Bad request"})
            done, failed = [], []
            for key in keys:
                try:
                    plex.set_watched(key, watched)
                    done.append(key)
                except PlexError as exc:
                    failed.append(key)
                    error = str(exc)
            with syncer.lock if syncer else threading.Lock():
                conn = db.connect(db_path)
                try:  # keep the cache in step, so a reload shows the change before the next sync
                    conn.executemany("UPDATE plex_parts SET view_count = ?, last_viewed_at = ? WHERE rating_key = ?",
                                     [(1 if watched else 0, int(time.time()) if watched else None, k) for k in done])
                    conn.commit()
                    if syncer:
                        syncer.rebaseline(conn)
                finally:
                    conn.close()
            self._json(200, {"done": done, "failed": failed, "error": error if failed else None})

    return Handler


def already_running(port: int) -> bool:
    """True if our own dashboard server answers on this port."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=3) as resp:
            return "version" in json.load(resp)
    except (OSError, ValueError):
        return False


def serve(db_path: str, plex: PlexClient, port: int = 8766, open_browser: bool = True,
          syncer: Syncer | None = None) -> int:
    url = f"http://127.0.0.1:{port}/"
    try:  # take the port first, so a second launch can just open the running dashboard
        server = Server(("127.0.0.1", port), make_handler(db_path, plex, port, syncer))
    except OSError as exc:
        if already_running(port):
            log(f"The dashboard is already running: opening {url}")
            if open_browser:
                webbrowser.open(url)
            return 0
        log(f"Error: can't use port {port} ({exc}). Try --port with another number.")
        return 2
    if syncer:
        log("Checking the TV folders and Plex for changes ...")
        stats = syncer.sync_once()
        log(f"Up to date: {stats['found']} files, {stats['probed']} new or changed"
            + (f", {stats['settling']} still being written (checked again later)" if stats["settling"] else "")
            + (f". ! {syncer.error}" if syncer.error else ""))
        threading.Thread(target=syncer.run_forever, daemon=True).start()
        log(f"Re-checking every {syncer.every / 60:g} minutes, or when you press Sync now.")
    log(f"Dashboard with Plex controls: {url}  (keep this window open; Ctrl+C or close it to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("Stopped.")
    finally:
        server.server_close()
    return 0
