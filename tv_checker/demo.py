"""A built-in sample library, so the dashboard can be seen without a TMDB key or any files."""

from __future__ import annotations

import datetime as dt
import os
import time

from . import db
from .scanner import resolution_label

WEB_1080 = dict(width=1920, height=1080, video_codec="H.264", video_bitrate_kbps=5200, hdr="SDR",
                color_depth=8, audio_codec="E-AC-3", audio_channels="5.1")
WEB_4K = dict(width=3840, height=2160, video_codec="H.265", video_bitrate_kbps=14000, hdr="DV + HDR10",
              color_depth=10, audio_codec="E-AC-3 Atmos", audio_channels="5.1")
HDTV_720 = dict(width=1280, height=720, video_codec="H.264", video_bitrate_kbps=2400, hdr="SDR",
                color_depth=8, audio_codec="AAC", audio_channels="2.0")
OLD_SD = dict(width=720, height=576, video_codec="MPEG-4", video_bitrate_kbps=1100, hdr="SDR",
              color_depth=8, audio_codec="MPEG Audio", audio_channels="2.0")

# id -> (name, first aired, status, [episodes per season], profile, owned: {season: episodes or "all"})
SHOWS = {
    1: ("Harbour Lights", "2019-03-04", "Ended", [8, 8, 10], WEB_1080, {1: "all", 2: "all", 3: "all"}),
    2: ("The Long Field", "2021-09-12", "Returning Series", [6, 6, 6], WEB_4K, {1: "all", 2: [1, 2, 3, 5, 6]}),
    3: ("Night Shift Kitchen", "2016-01-10", "Ended", [10, 10, 10, 10], HDTV_720, {1: "all", 3: [1, 2]}),
    4: ("Ridgeway", "2003-05-02", "Ended", [13, 13], OLD_SD, {1: "all", 2: "all"}),
}
UNMATCHED = ["/media/TV/_Unsorted/Family.Camping.Trip.2022.mkv", "/media/TV/_Unsorted/Clip 04 FINAL.mp4"]


def _file(path, profile, minutes=48, size_gb=1.6):
    return {"path": path, "size_bytes": int(size_gb * 1024 ** 3), "mtime": time.time() - sum(os.path.dirname(path).encode()) % 400 * 86400, **profile,
            "resolution": resolution_label(profile["width"], profile["height"]),
            "overall_bitrate_kbps": int(size_gb * 1024 ** 3 * 8 / (minutes * 60) / 1000),
            "aspect_ratio": "1.78:1", "frame_rate": 23.976, "duration_min": float(minutes),
            "audio_tracks": [f"{profile['audio_codec']} {profile['audio_channels']} (en)"],
            "subtitle_langs": ["en"], "error": None}


def populate(conn, today: dt.date | None = None) -> None:
    """Fill an (empty) cache with the demo library. The newest season of the running show airs next month."""
    today = today or dt.date.today()
    for sid, (name, first, status, counts, profile, owned) in SHOWS.items():
        start = dt.date.fromisoformat(first)
        eps = []
        for season, count in enumerate(counts, 1):
            for ep in range(1, count + 1):
                aired = start + dt.timedelta(days=365 * (season - 1) + 7 * (ep - 1))
                if sid == 2 and season == 3:   # the running show's next season is still to come
                    aired = today + dt.timedelta(days=30 + 7 * (ep - 1))
                eps.append({"season": season, "episode": ep, "name": f"Episode {ep}", "air_date": aired.isoformat()})
        db.store_show(conn, {"id": sid, "name": name, "first_air_date": first, "status": status,
                             "overview": "Demo entry: run with a TMDB key to see real shows, synopses and posters.",
                             "genres": [{"name": "Drama"}], "vote_average": 7.5, "episodes": eps,
                             "next_episode_to_air": {"air_date": eps[-6]["air_date"]} if sid == 2 else None})
        for season, which in owned.items():
            nums = range(1, counts[season - 1] + 1) if which == "all" else which
            for ep in nums:
                path = f"/media/TV/{name}/Season {season}/{name.replace(' ', '.')}.S{season:02d}E{ep:02d}.mkv"
                db.upsert_file(conn, _file(path, profile), {"show": name, "year": int(first[:4]),
                                                            "season": season, "episodes": [ep]})
                db.set_match(conn, path, sid, "demo")
    for path in UNMATCHED:
        db.upsert_file(conn, _file(path, HDTV_720, 20, 0.4), {"show": path.rsplit("/", 1)[-1].rsplit(".", 1)[0],
                                                              "year": None, "season": None, "episodes": []})

    # Pretend every matched episode is also in Plex, so the demo shows "Play in Plex" buttons.
    rows = conn.execute("SELECT path, size_bytes, tmdb_id, season, episodes FROM files WHERE tmdb_id IS NOT NULL").fetchall()
    db.store_plex(conn, "demo", [
        {"basename": r["path"].rsplit("/", 1)[-1].lower(), "size_bytes": r["size_bytes"],
         "rating_key": str(10000 + i), "show_rating_key": str(r["tmdb_id"]), "show_title": None,
         "season": r["season"], "episode": int(r["episodes"].strip("[]")), "tmdb_id": r["tmdb_id"],
         "tvdb_id": None, "imdb_id": None}
        for i, r in enumerate(rows)
    ])
    conn.commit()
