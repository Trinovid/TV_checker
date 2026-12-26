"""SQLite cache: scanned episode files, TMDB lookups, shows and their episode lists.

The cache is what makes rescans fast (unchanged files are skipped) and keeps TMDB traffic low
(each show is fetched once and refreshed only when stale).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path                 TEXT PRIMARY KEY,
    size_bytes           INTEGER NOT NULL,
    mtime                REAL NOT NULL,
    width                INTEGER,
    height               INTEGER,
    resolution           TEXT,
    video_codec          TEXT,
    video_bitrate_kbps   INTEGER,
    overall_bitrate_kbps INTEGER,
    hdr                  TEXT,
    color_depth          INTEGER,
    aspect_ratio         TEXT,
    frame_rate           REAL,
    duration_min         REAL,
    audio_codec          TEXT,
    audio_channels       TEXT,
    audio_tracks         TEXT,     -- JSON list
    subtitle_langs       TEXT,     -- JSON list
    error                TEXT,
    show_guess           TEXT,
    year_guess           INTEGER,
    season               INTEGER,  -- NULL = unknown (e.g. absolute numbering)
    episodes             TEXT,     -- JSON list of episode numbers (a file can hold several)
    tmdb_id              INTEGER,  -- the show's TMDB id. NULL = not matched yet, -1 = ignored via overrides
    match_source         TEXT,     -- 'search', 'plex', 'override', 'demo'
    scanned_at           REAL
);

CREATE TABLE IF NOT EXISTS search_cache (
    title       TEXT NOT NULL,
    year        INTEGER NOT NULL,  -- 0 when unknown
    tmdb_id     INTEGER,           -- NULL = TMDB found nothing
    searched_at REAL NOT NULL,
    PRIMARY KEY (title, year)
);

CREATE TABLE IF NOT EXISTS shows (
    tmdb_id            INTEGER PRIMARY KEY,
    name               TEXT,
    original_name      TEXT,
    first_air_date     TEXT,
    last_air_date      TEXT,
    status             TEXT,       -- 'Returning Series', 'Ended', 'Canceled', 'In Production', ...
    overview           TEXT,
    poster_path        TEXT,
    genres             TEXT,       -- JSON list
    vote_average       REAL,
    next_air_date      TEXT,
    fetched_at         REAL
);

CREATE TABLE IF NOT EXISTS episodes (
    show_id  INTEGER NOT NULL,
    season   INTEGER NOT NULL,
    episode  INTEGER NOT NULL,
    name     TEXT,
    air_date TEXT,
    PRIMARY KEY (show_id, season, episode)
);

CREATE TABLE IF NOT EXISTS plex_parts (
    basename        TEXT NOT NULL,   -- lower-case file name, used to pair Plex items with scanned files
    size_bytes      INTEGER,
    rating_key      TEXT NOT NULL,   -- Plex's id for the episode, used for "Play in Plex" links
    show_rating_key TEXT,            -- Plex's id for the show
    show_title      TEXT,
    season          INTEGER,
    episode         INTEGER,
    tmdb_id         INTEGER,         -- the show's ids
    tvdb_id         TEXT,
    imdb_id         TEXT
);
CREATE INDEX IF NOT EXISTS plex_parts_basename ON plex_parts (basename);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

FILE_COLUMNS = (
    "path", "size_bytes", "mtime", "width", "height", "resolution", "video_codec",
    "video_bitrate_kbps", "overall_bitrate_kbps", "hdr", "color_depth", "aspect_ratio",
    "frame_rate", "duration_min", "audio_codec", "audio_channels", "audio_tracks",
    "subtitle_langs", "error",
)


def connect(path: str = "tv_checker.db") -> sqlite3.Connection:
    folder = os.path.dirname(path)
    if folder:  # --db can point into a folder that doesn't exist yet (e.g. a new --out-dir)
        os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for col in ("view_count INTEGER", "last_viewed_at INTEGER", "added_at INTEGER"):  # for caches made before these
        try:
            conn.execute(f"ALTER TABLE plex_parts ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass  # already there
    return conn


# --------------------------------------------------------------------------- files

def file_is_current(conn, path: str, size: int, mtime: float) -> bool:
    row = conn.execute("SELECT size_bytes, mtime, error FROM files WHERE path = ?", (path,)).fetchone()
    return bool(row) and row["size_bytes"] == size and abs(row["mtime"] - mtime) < 1 and not row["error"]


def upsert_file(conn, info: dict, guess: dict) -> None:
    values = {c: info.get(c) for c in FILE_COLUMNS}
    values["audio_tracks"] = json.dumps(info.get("audio_tracks") or [])
    values["subtitle_langs"] = json.dumps(info.get("subtitle_langs") or [])
    existing = conn.execute(
        "SELECT show_guess, year_guess, tmdb_id, match_source FROM files WHERE path = ?", (info["path"],)
    ).fetchone()
    # Keep an existing match if the guessed show has not changed (file replaced by an upgrade, say).
    keep = existing and existing["show_guess"] == guess["show"] and existing["year_guess"] == guess["year"]
    values.update(
        show_guess=guess["show"],
        year_guess=guess["year"],
        season=guess["season"],
        episodes=json.dumps(guess["episodes"]),
        tmdb_id=existing["tmdb_id"] if keep else None,
        match_source=existing["match_source"] if keep else None,
        scanned_at=time.time(),
    )
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    conn.execute(f"INSERT OR REPLACE INTO files ({cols}) VALUES ({marks})", tuple(values.values()))


def remove_missing_files(conn, root: str, seen: set[str]) -> int:
    """Delete rows for files under `root` that were not seen on this scan (deleted or moved)."""
    prefix = os.path.join(os.path.abspath(root), "")
    rows = conn.execute("SELECT path FROM files").fetchall()
    gone = [r["path"] for r in rows if r["path"].startswith(prefix) and r["path"] not in seen]
    conn.executemany("DELETE FROM files WHERE path = ?", [(p,) for p in gone])
    return len(gone)


def set_match(conn, path: str, tmdb_id: int | None, source: str | None) -> None:
    conn.execute("UPDATE files SET tmdb_id = ?, match_source = ? WHERE path = ?", (tmdb_id, source, path))


def set_numbers(conn, path: str, season: int | None, episodes: list[int]) -> None:
    conn.execute("UPDATE files SET season = ?, episodes = ? WHERE path = ?", (season, json.dumps(episodes), path))


# --------------------------------------------------------------------------- TMDB cache

def cached_search(conn, title: str, year: int | None):
    """Return (hit, tmdb_id). `hit` is False if this title/year was never searched."""
    row = conn.execute(
        "SELECT tmdb_id FROM search_cache WHERE title = ? AND year = ?", (title.lower(), year or 0)
    ).fetchone()
    return (True, row["tmdb_id"]) if row else (False, None)


def store_search(conn, title: str, year: int | None, tmdb_id: int | None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO search_cache (title, year, tmdb_id, searched_at) VALUES (?, ?, ?, ?)",
        (title.lower(), year or 0, tmdb_id, time.time()),
    )


def store_show(conn, s: dict) -> None:
    """Store a show and replace its episode list (s['episodes'] as returned by TMDBClient.tv)."""
    nxt = s.get("next_episode_to_air") or {}
    conn.execute(
        """INSERT OR REPLACE INTO shows
           (tmdb_id, name, original_name, first_air_date, last_air_date, status, overview, poster_path,
            genres, vote_average, next_air_date, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            s["id"], s.get("name"), s.get("original_name"), s.get("first_air_date") or None,
            s.get("last_air_date") or None, s.get("status"), s.get("overview"), s.get("poster_path"),
            json.dumps([g["name"] for g in s.get("genres", [])]), s.get("vote_average"),
            nxt.get("air_date") or None, time.time(),
        ),
    )
    conn.execute("DELETE FROM episodes WHERE show_id = ?", (s["id"],))
    conn.executemany(
        "INSERT OR REPLACE INTO episodes (show_id, season, episode, name, air_date) VALUES (?, ?, ?, ?, ?)",
        [(s["id"], e["season"], e["episode"], e.get("name"), e.get("air_date"))
         for e in s.get("episodes", []) if e.get("episode") is not None],
    )


def get_meta(conn, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn, key: str, value: str | None) -> None:
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))


def store_plex(conn, machine_id: str, rows: list[dict]) -> None:
    """Replace the Plex snapshot with a fresh one."""
    conn.execute("DELETE FROM plex_parts")
    conn.executemany(
        "INSERT INTO plex_parts (basename, size_bytes, rating_key, show_rating_key, show_title, season, episode,"
        " tmdb_id, tvdb_id, imdb_id, view_count, last_viewed_at, added_at) VALUES (:basename, :size_bytes, :rating_key,"
        " :show_rating_key, :show_title, :season, :episode, :tmdb_id, :tvdb_id, :imdb_id, :view_count, :last_viewed_at,"
        " :added_at)",
        [{"view_count": 0, "last_viewed_at": None, "added_at": None, **r} for r in rows],
    )
    set_meta(conn, "plex_machine_id", machine_id)


def plex_parts_for(conn, path: str, size: int | None) -> list:
    """Plex's entries for a scanned file (one per episode it holds): same file name, and the same
    size when Plex knows it. Empty if Plex doesn't have the file or it's ambiguous."""
    name = re.split(r"[\\/]", path)[-1].lower()
    rows = conn.execute("SELECT * FROM plex_parts WHERE basename = ?", (name,)).fetchall()
    if not rows:
        return []
    same_size = [r for r in rows if r["size_bytes"] and size and r["size_bytes"] == size]
    if same_size:
        return same_size
    if len({r["show_rating_key"] for r in rows}) == 1:   # only one show in Plex has this file name
        return rows
    return []


def stale(fetched_at: float | None, max_age_days: float) -> bool:
    return fetched_at is None or (time.time() - fetched_at) > max_age_days * 86400
