"""Turn the cache into one report dict that both the Excel writer and the dashboard use."""

from __future__ import annotations

import datetime as dt
import json
import os
from collections import Counter, defaultdict

from . import db
from .plex import play_link
from .tmdb import poster_url

# Below these H.264 video bitrates (kbps) a file is flagged as an upgrade candidate.
BITRATE_FLOOR = {"2160p": 15000, "1080p": 6000, "720p": 3000}
EFFICIENT_CODECS = ("H.265", "AV1", "VP9")
RES_ORDER = {"2160p": 4, "1080p": 3, "720p": 2, "SD": 1, "Unknown": 0}
MISMATCH_MIN_FILES = 5     # a show is "numbering mismatch" with at least this many files that fit no episode,
MISMATCH_SHARE = 0.25      # making up at least this share of its files


def _year(date: str | None) -> int | None:
    return int(date[:4]) if date and date[:4].isdigit() else None


def _loads(text: str | None) -> list:
    try:
        return json.loads(text) if text else []
    except ValueError:
        return []


def bitrate_floor(f: dict) -> int | None:
    """The default bitrate (kbps) below which this file counts as low; None if not rated."""
    floor = BITRATE_FLOOR.get(f.get("resolution") or "Unknown")
    if floor and (f.get("video_codec") or "") in EFFICIENT_CODECS:
        floor //= 2   # HEVC/AV1 need roughly half the bitrate of H.264 for the same quality
    return floor


def upgrade_reasons(f: dict) -> list[str]:
    reasons = []
    res = f.get("resolution") or "Unknown"
    if res in ("SD", "720p"):
        reasons.append(f"Only {res}")
    floor = bitrate_floor(f)
    rate = f.get("video_bitrate_kbps") or f.get("overall_bitrate_kbps")
    if floor and rate and rate < floor:
        reasons.append(f"Low bitrate for {res} ({rate:,} kbps < {floor:,})")
    if (f.get("video_codec") or "") in ("MPEG-4", "MPEG Video", "VC-1", "xvid", "DivX"):
        reasons.append(f"Old codec ({f['video_codec']})")
    if f.get("audio_channels") in ("1.0", "2.0") and res in ("1080p", "2160p"):
        reasons.append("Stereo audio only")
    if f.get("error"):
        reasons.append("Unreadable file")
    return reasons


def episode_label(season: int | None, episodes: list[int]) -> str:
    """'S01E05', 'S01E25-E26', 'E139' (season unknown) or '' when nothing is known."""
    if not episodes:
        return f"S{season:02d}" if season is not None else ""
    eps = f"E{episodes[0]:02d}" + (f"-E{episodes[-1]:02d}" if len(episodes) > 1 else "")
    return (f"S{season:02d}" if season is not None else "") + eps


def ranges(numbers: list[int]) -> str:
    """[1, 2, 3, 5, 7, 8] -> 'E01-E03, E05, E07-E08'."""
    out, nums = [], sorted(numbers)
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(f"E{nums[i]:02d}" + (f"-E{nums[j]:02d}" if j > i else ""))
        i = j + 1
    return ", ".join(out)


def build_report(conn, today: dt.date | None = None, demo: bool = False) -> dict:
    today = today or dt.date.today()
    iso_today = today.isoformat()

    shows = {r["tmdb_id"]: dict(r) for r in conn.execute("SELECT * FROM shows")}
    episodes = defaultdict(dict)          # show -> {(season, episode): row}
    for r in conn.execute("SELECT * FROM episodes"):
        episodes[r["show_id"]][(r["season"], r["episode"])] = dict(r)

    files = [dict(r) for r in conn.execute("SELECT * FROM files WHERE tmdb_id IS NULL OR tmdb_id >= 0")]
    plex_id = db.get_meta(conn, "plex_machine_id")
    copies = Counter((f["tmdb_id"], f["season"], e) for f in files if f["tmdb_id"] and f["season"] is not None
                     for e in _loads(f["episodes"]))

    # ------------------------------------------------------------------ library rows (one per file)
    library = []
    show_plex = {}
    for f in files:
        s = shows.get(f["tmdb_id"]) or {}
        eps = _loads(f["episodes"])
        ep_row = episodes[f["tmdb_id"]].get((f["season"], eps[0])) if f["tmdb_id"] and eps else None
        parts = db.plex_parts_for(conn, f["path"], f["size_bytes"]) if plex_id else []
        if parts and parts[0]["show_rating_key"] and f["tmdb_id"]:
            show_plex.setdefault(f["tmdb_id"], parts[0]["show_rating_key"])
        library.append({
            "show_id": f["tmdb_id"],
            "title": s.get("name") or f["show_guess"] or os.path.basename(f["path"]),
            "year": _year(s.get("first_air_date")) or f["year_guess"],
            "matched": bool(f["tmdb_id"]),
            "season": f["season"],
            "episodes": eps,
            "ep_label": episode_label(f["season"], eps),
            "episode_title": ep_row["name"] if ep_row else None,
            "air_date": ep_row["air_date"] if ep_row else None,
            "placed": bool(ep_row),
            "file_name": os.path.basename(f["path"]),
            "path": f["path"],
            "size_gb": round(f["size_bytes"] / 1024 ** 3, 2),
            "resolution": f["resolution"] or "Unknown",
            "width": f["width"],
            "height": f["height"],
            "video_codec": f["video_codec"],
            "video_bitrate_kbps": f["video_bitrate_kbps"],
            "overall_bitrate_kbps": f["overall_bitrate_kbps"],
            "hdr": f["hdr"] or "Unknown",
            "color_depth": f["color_depth"],
            "aspect_ratio": f["aspect_ratio"],
            "duration_min": f["duration_min"],
            "audio_codec": f["audio_codec"],
            "audio_channels": f["audio_channels"],
            "audio_tracks": _loads(f["audio_tracks"]),
            "subtitles": _loads(f["subtitle_langs"]),
            "poster": poster_url(s.get("poster_path")),
            "duplicate": bool(f["tmdb_id"]) and f["season"] is not None
                         and any(copies[(f["tmdb_id"], f["season"], e)] > 1 for e in eps),
            "upgrade_reasons": upgrade_reasons(f),
            "bitrate_floor": bitrate_floor(f),   # lets the dashboard's threshold slider re-rate the file
            "error": f["error"],
            "match_source": f["match_source"],
            "show_guess": f["show_guess"],
            "year_guess": f["year_guess"],
            "plex_url": play_link(plex_id, parts[0]["rating_key"]) if parts else None,
            # A file can hold several episodes; it counts as watched once all of them are.
            "plex_keys": [p["rating_key"] for p in parts],
            "watched": bool(parts) and all(p["view_count"] for p in parts),
            "watched_on": max((dt.date.fromtimestamp(p["last_viewed_at"]).isoformat() for p in parts
                               if p["view_count"] and p["last_viewed_at"]), default=None),
            # When Plex first saw the episode; the file's own date if Plex doesn't have it.
            "added_on": dt.date.fromtimestamp(max((p["added_at"] or 0 for p in parts), default=0)
                                              or f["mtime"]).isoformat(),
        })
    library.sort(key=lambda r: (r["title"].lower(), r["season"] if r["season"] is not None else 9999,
                                r["episodes"][:1] or [0], r["file_name"].lower()))

    # ------------------------------------------------------------------ shows: owned vs aired, per season
    by_show = defaultdict(list)
    for r in library:
        if r["show_id"]:
            by_show[r["show_id"]].append(r)
    show_rows = []
    for sid, rows in by_show.items():
        s = shows.get(sid)
        if not s:
            continue
        owned = {(r["season"], e) for r in rows if r["season"] is not None for e in r["episodes"]}
        seasons = defaultdict(lambda: {"aired": [], "upcoming": []})
        for (season, ep), e in episodes[sid].items():
            if season == 0:   # specials: shown when owned, never counted as missing
                continue
            aired = bool(e["air_date"]) and e["air_date"] <= iso_today
            seasons[season]["aired" if aired else "upcoming"].append(e)
        season_rows = []
        for n in sorted(seasons):
            aired = sorted(seasons[n]["aired"], key=lambda e: e["episode"])
            have = [e["episode"] for e in aired if (n, e["episode"]) in owned]
            missing = [e for e in aired if (n, e["episode"]) not in owned]
            upcoming = sorted(seasons[n]["upcoming"], key=lambda e: e["episode"])
            if not aired and not upcoming:
                continue
            season_rows.append({
                "season": n,
                "aired": len(aired),
                "owned": len(have),
                "started": bool(have),
                "missing": [{"episode": e["episode"], "name": e["name"], "air_date": e["air_date"]} for e in missing],
                "missing_text": ranges([e["episode"] for e in missing]),
                "upcoming": [{"episode": e["episode"], "name": e["name"], "air_date": e["air_date"]} for e in upcoming],
            })
        aired_total = sum(x["aired"] for x in season_rows)
        owned_total = sum(x["owned"] for x in season_rows)
        gaps = sum(len(x["missing"]) for x in season_rows if x["started"])
        whole = [x for x in season_rows if not x["started"] and x["aired"]]
        upcoming_eps = [dict(e, season=x["season"]) for x in season_rows for e in x["upcoming"]]
        unplaced = sum(1 for r in rows if not r["placed"] and r["season"] != 0)
        # Many files that fit no TMDB episode: a wrong match or a different numbering (a channel's
        # series numbers, absolute or year numbering), so this show's "missing" list can't be trusted.
        mismatch = unplaced >= MISMATCH_MIN_FILES and unplaced >= MISMATCH_SHARE * len(rows)
        show_rows.append({
            "id": sid,
            "name": s["name"],
            "year": _year(s["first_air_date"]),
            "status": s["status"],
            "overview": s["overview"],
            "genres": _loads(s["genres"]),
            "rating": s["vote_average"],
            "poster": poster_url(s["poster_path"]),
            "next_air_date": s["next_air_date"],
            "files": len(rows),
            "size_gb": round(sum(r["size_gb"] for r in rows), 1),
            "owned": owned_total,
            "aired": aired_total,
            "specials_owned": sum(1 for r in rows if r["season"] == 0),
            "unplaced": unplaced,
            "numbering_mismatch": mismatch,
            "gaps": gaps,
            "missing_seasons": [x["season"] for x in whole],
            "missing_season_episodes": sum(x["aired"] for x in whole),
            "complete": aired_total > 0 and owned_total >= aired_total and not mismatch,
            "upcoming": len(upcoming_eps),
            "next_episode": min(upcoming_eps, key=lambda e: (e["air_date"] or "9999", e["season"], e["episode"]),
                                default=None),
            "needs_upgrade": sum(1 for r in rows if r["upgrade_reasons"]),
            "seasons": season_rows,
            "plex_url": play_link(plex_id, show_plex[sid]) if sid in show_plex else None,
        })
    show_rows.sort(key=lambda x: x["name"].lower())

    # ------------------------------------------------------------------ stats
    matched_files = [r for r in library if r["matched"]]
    n = len(library) or 1
    checked = [x for x in show_rows if not x["numbering_mismatch"]]   # missing counts only where numbering fits
    stats = {
        "files": len(library),
        "shows": len(show_rows),
        "episodes": sum(x["owned"] for x in show_rows),
        "total_tb": round(sum(r["size_gb"] for r in library) / 1024, 2),
        "total_hours": round(sum(r["duration_min"] or 0 for r in library) / 60),
        "pct_4k": round(100 * sum(r["resolution"] == "2160p" for r in library) / n),
        "pct_1080": round(100 * sum(r["resolution"] == "1080p" for r in library) / n),
        "pct_hdr": round(100 * sum(r["hdr"] not in ("SDR", "Unknown") for r in library) / n),
        "unmatched": len(library) - len(matched_files),
        "unplaced": sum(x["unplaced"] for x in show_rows),
        "duplicates": sum(1 for r in library if r["duplicate"]),
        "upgrades": sum(1 for r in library if r["upgrade_reasons"]),
        "complete_shows": sum(x["complete"] for x in show_rows),
        "gaps": sum(x["gaps"] for x in checked),
        "shows_with_gaps": sum(1 for x in checked if x["gaps"]),
        "missing_seasons": sum(len(x["missing_seasons"]) for x in checked),
        "missing_season_episodes": sum(x["missing_season_episodes"] for x in checked),
        "numbering_mismatch": len(show_rows) - len(checked),
        "upcoming": sum(x["upcoming"] for x in show_rows),
        "running": sum(1 for x in show_rows if x["status"] in ("Returning Series", "In Production")),
        "plex": bool(plex_id),
        "watched": sum(1 for r in library if r["watched"]),
    }

    def breakdown(key, order=None):
        counts = Counter(r[key] or "Unknown" for r in library)
        items = sorted(counts.items(), key=(lambda kv: -order.get(kv[0], 0)) if order else (lambda kv: -kv[1]))
        return [{"label": k, "count": v} for k, v in items]

    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "today": iso_today,
        "demo": demo,
        "stats": stats,
        "breakdowns": {
            "resolution": breakdown("resolution", RES_ORDER),
            "hdr": breakdown("hdr"),
            "audio": breakdown("audio_codec"),
            "video_codec": breakdown("video_codec"),
        },
        "library": library,
        "shows": show_rows,
    }
