"""The scan and enrich stages of the pipeline."""

from __future__ import annotations

import csv
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import db
from .naming import guess_episode
from .scanner import DEFAULT_MIN_SIZE_MB, find_video_files, probe
from .tmdb import TMDBClient, best_match

ENDED_MAX_AGE_DAYS = 60     # finished shows rarely change
RUNNING_MAX_AGE_DAYS = 7    # running shows gain episodes and air dates, so refresh weekly
ENDED = ("Ended", "Canceled")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- scan

def scan(conn, roots: list[str], full: bool = False, min_size_mb: float = DEFAULT_MIN_SIZE_MB,
         workers: int = 4, settle_seconds: float = 0, verbose: bool = True) -> dict:
    """Scan folders into the cache. Unchanged files are skipped unless `full` is set.

    Files modified in the last `settle_seconds` are left for a later scan: they may still be copying
    or downloading, and reading them now would record a half-written file.
    """
    stats = {"found": 0, "probed": 0, "skipped": 0, "errors": 0, "removed": 0, "settling": 0}
    say = log if verbose else (lambda msg: None)
    for root in roots:
        root = os.path.abspath(os.path.expanduser(root))
        if not os.path.isdir(root):
            log(f"! Not a folder, skipping: {root}")
            continue
        say(f"Scanning {root} ...")
        paths = list(find_video_files(root, min_size_mb))
        stats["found"] += len(paths)

        todo = []
        now = time.time()
        for path in paths:
            st = os.stat(path)
            if settle_seconds and now - st.st_mtime < settle_seconds:
                stats["settling"] += 1
            elif not full and db.file_is_current(conn, path, st.st_size, st.st_mtime):
                stats["skipped"] += 1
            else:
                todo.append(path)

        # MediaInfo is I/O-bound on network shares, so a few threads help a lot.
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for i, info in enumerate(pool.map(probe, todo), 1):
                db.upsert_file(conn, info.as_dict(), guess_episode(info.path, root))
                stats["probed"] += 1
                if info.error:
                    stats["errors"] += 1
                    say(f"  ! {info.path}: {info.error}")
                if i % 25 == 0 or i == len(todo):
                    say(f"  probed {i}/{len(todo)}")
                    conn.commit()

        stats["removed"] += db.remove_missing_files(conn, root, set(paths))
        conn.commit()
    return stats


# --------------------------------------------------------------------------- overrides

def load_overrides(path: str | None) -> list[tuple[str, str]]:
    """Read overrides.csv: columns `match` (filename/folder text) and `tmdb_id` (show number or 'ignore')."""
    if not path or not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = [
            ((r.get("match") or "").strip().lower(), (r.get("tmdb_id") or "").strip().lower())
            for r in csv.DictReader(fh)
        ]
    return [(m, t) for m, t in rows if m and t and not m.startswith("#")]


def apply_overrides(conn, overrides: list[tuple[str, str]]) -> int:
    changed = 0
    for row in conn.execute("SELECT path, tmdb_id, match_source FROM files").fetchall():
        path = row["path"].lower()
        for match, target in overrides:
            if match in path:
                new_id = -1 if target == "ignore" else int(target)
                if row["tmdb_id"] != new_id or row["match_source"] != "override":
                    db.set_match(conn, row["path"], new_id, "override")
                    changed += 1
                break
        else:
            if row["match_source"] == "override":   # override was removed from the CSV
                db.set_match(conn, row["path"], None, None)
                changed += 1
    conn.commit()
    return changed


# --------------------------------------------------------------------------- plex

def sync_plex(conn, plex) -> dict:
    """Take a fresh snapshot of the Plex TV libraries."""
    machine_id = plex.machine_id()
    rows = plex.episodes()
    db.store_plex(conn, machine_id, rows)
    conn.commit()
    return {"plex_files": len({(r["basename"], r["size_bytes"]) for r in rows}),
            "plex_shows": len({r["show_rating_key"] for r in rows})}


def apply_plex_matches(conn, client) -> int:
    """Use Plex's show and season/episode numbers for every file Plex knows (overrides still win
    for the show; Plex's numbers are used either way)."""
    if not conn.execute("SELECT 1 FROM plex_parts LIMIT 1").fetchone():
        return 0
    changed = 0
    converted: dict[tuple, int | None] = {}
    rows = conn.execute("SELECT path, size_bytes, tmdb_id, match_source, season, episodes FROM files").fetchall()
    for row in rows:
        parts = db.plex_parts_for(conn, row["path"], row["size_bytes"])
        if not parts:
            continue
        seasons = {p["season"] for p in parts if p["season"] is not None}
        eps = sorted({p["episode"] for p in parts if p["episode"] is not None})
        if len(seasons) == 1 and eps:
            season = next(iter(seasons))
            if (row["season"], json.loads(row["episodes"] or "[]")) != (season, eps):
                db.set_numbers(conn, row["path"], season, eps)
        if row["match_source"] == "override":
            continue
        p = parts[0]
        tmdb_id = p["tmdb_id"]
        for source, ext in (("tvdb_id", p["tvdb_id"]), ("imdb_id", p["imdb_id"])):
            if tmdb_id or not ext or client is None:
                continue
            if (source, ext) not in converted:
                converted[(source, ext)] = client.find_tv(ext, source)
            tmdb_id = converted[(source, ext)]
        if tmdb_id and (row["tmdb_id"] != tmdb_id or row["match_source"] != "plex"):
            if row["tmdb_id"] and row["tmdb_id"] != tmdb_id:
                log(f"  Plex corrects {os.path.basename(row['path'])}: TMDB {row['tmdb_id']} -> {tmdb_id}")
            db.set_match(conn, row["path"], tmdb_id, "plex")
            changed += 1
    conn.commit()
    return changed


# --------------------------------------------------------------------------- enrich

def enrich(conn, client: TMDBClient, overrides_path: str | None = None, refresh: bool = False) -> dict:
    stats = {"matched": 0, "unmatched": 0, "shows_fetched": 0, "from_plex": 0}
    apply_overrides(conn, load_overrides(overrides_path))
    stats["from_plex"] = apply_plex_matches(conn, client)

    # 1. Match the remaining files to shows, one search per distinct show name.
    pending = conn.execute(
        "SELECT path, show_guess, year_guess FROM files WHERE tmdb_id IS NULL AND show_guess IS NOT NULL"
    ).fetchall()
    if pending:
        log(f"Matching {len(pending)} file(s) against TMDB ...")
    unmatched_names = set()
    for row in pending:
        title, year = row["show_guess"], row["year_guess"]
        hit, tmdb_id = db.cached_search(conn, title, year)
        if not hit:
            result = best_match(client.search_tv(title, year), title, year)
            tmdb_id = result["id"] if result else None
            db.store_search(conn, title, year, tmdb_id)
        if tmdb_id:
            db.set_match(conn, row["path"], tmdb_id, "search")
            stats["matched"] += 1
        else:
            stats["unmatched"] += 1
            if (title, year) not in unmatched_names:
                unmatched_names.add((title, year))
                log(f"  ? no match: {title} ({year or 'no year'}) <- {os.path.basename(row['path'])}")
    conn.commit()

    # 2. Fetch every owned show with its full episode list; running shows are refreshed more often.
    owned = [r[0] for r in conn.execute("SELECT DISTINCT tmdb_id FROM files WHERE tmdb_id > 0")]
    if owned:
        log(f"Checking {len(owned)} show(s) on TMDB ...")
    for tmdb_id in owned:
        row = conn.execute("SELECT fetched_at, status FROM shows WHERE tmdb_id = ?", (tmdb_id,)).fetchone()
        max_age = ENDED_MAX_AGE_DAYS if row and row["status"] in ENDED else RUNNING_MAX_AGE_DAYS
        if refresh or not row or db.stale(row["fetched_at"], max_age):
            data = client.tv(tmdb_id)
            if data:
                db.store_show(conn, data)
                stats["shows_fetched"] += 1
                conn.commit()
    conn.commit()
    return stats
