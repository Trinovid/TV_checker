import datetime as dt
import json
import os

import openpyxl

from tv_checker import db
from tv_checker.dashboard import render_dashboard
from tv_checker.demo import populate
from tv_checker.excel import write_excel
from tv_checker.pipeline import apply_overrides, enrich, scan
from tv_checker.report import bitrate_floor, build_report, episode_label, ranges, upgrade_reasons

TODAY = dt.date(2026, 1, 1)
HD = dict(width=1920, height=1080, resolution="1080p", video_codec="H.265", video_bitrate_kbps=5000,
          audio_codec="E-AC-3", audio_channels="5.1", hdr="SDR")


def add_file(conn, path, show, season, episodes, profile=HD, size=10 ** 9):
    info = {"path": path, "size_bytes": size, "mtime": 0.0, **profile}
    db.upsert_file(conn, info, {"show": show, "year": None, "season": season, "episodes": episodes})


class FakeTMDB:
    """Stands in for TMDBClient: one show with two aired seasons and one still to come."""

    SHOW = {"id": 100, "name": "Harbour Lights", "first_air_date": "2019-01-01", "status": "Returning Series",
            "genres": [], "episodes": (
                [{"season": 0, "episode": 1, "name": "Special", "air_date": "2019-12-25"}]
                + [{"season": 1, "episode": e, "name": f"One {e}", "air_date": "2019-01-0%d" % e} for e in range(1, 5)]
                + [{"season": 2, "episode": e, "name": f"Two {e}", "air_date": "2020-01-0%d" % e} for e in range(1, 4)]
                + [{"season": 3, "episode": 1, "name": "Three 1", "air_date": "2099-01-01"}]),
            "next_episode_to_air": {"air_date": "2099-01-01"}}

    def __init__(self):
        self.calls = []

    def search_tv(self, title, year=None):
        self.calls.append(("search", title))
        return [{"id": 100, "name": "Harbour Lights", "first_air_date": "2019-01-01"}] if "harbour" in title.lower() else []

    def tv(self, tmdb_id):
        self.calls.append(("tv", tmdb_id))
        return self.SHOW if tmdb_id == 100 else {}

    def find_tv(self, ext, source):
        return None


def test_helpers():
    assert episode_label(1, [5]) == "S01E05"
    assert episode_label(1, [25, 26]) == "S01E25-E26"
    assert episode_label(None, [139]) == "E139"
    assert ranges([1, 2, 3, 5, 7, 8]) == "E01-E03, E05, E07-E08"
    assert bitrate_floor({"resolution": "1080p", "video_codec": "H.264"}) == 6000
    assert bitrate_floor({"resolution": "2160p", "video_codec": "H.265"}) == 7500
    assert "Stereo audio only" in upgrade_reasons({"resolution": "1080p", "audio_channels": "2.0"})


def test_enrich_and_report_find_gaps_seasons_and_upcoming(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    for e in (1, 2, 4):
        add_file(conn, f"/tv/Harbour Lights/S01/Harbour.Lights.S01E0{e}.mkv", "Harbour Lights", 1, [e])
    add_file(conn, "/tv/Harbour Lights/S01/Harbour.Lights.S01E04.720p.mkv", "Harbour Lights", 1, [4],
             dict(HD, width=1280, height=720, resolution="720p"))
    add_file(conn, "/tv/Harbour Lights/Specials/Harbour.Lights.S00E01.mkv", "Harbour Lights", 0, [1])
    add_file(conn, "/tv/Unknown/clip.mkv", "Totally Unknown", None, [])
    client = FakeTMDB()
    stats = enrich(conn, client)
    assert stats["matched"] == 5 and stats["unmatched"] == 1 and stats["shows_fetched"] == 1
    # Cached: a second run makes no TMDB calls.
    client.calls.clear()
    enrich(conn, client)
    assert client.calls == []

    r = build_report(conn, today=TODAY)
    (show,) = r["shows"]
    assert (show["owned"], show["aired"]) == (3, 7)
    assert show["gaps"] == 1                       # S01E03
    assert show["missing_seasons"] == [2]          # season 2 aired but none owned
    assert show["upcoming"] == 1 and show["next_episode"]["season"] == 3
    assert show["specials_owned"] == 1 and not show["complete"]
    s1 = show["seasons"][0]
    assert s1["missing_text"] == "E03" and s1["owned"] == 3
    dupes = [m for m in r["library"] if m["duplicate"]]
    assert len(dupes) == 2                         # both copies of S01E04
    assert r["stats"]["unmatched"] == 1
    assert r["stats"]["gaps"] == 1 and r["stats"]["missing_season_episodes"] == 3


def test_overrides_ignore_and_force(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    add_file(conn, "/tv/GBBO/bake.s01e01.mkv", "bake", 1, [1])
    add_file(conn, "/tv/Home Videos/a.mkv", "Home Videos", None, [])
    apply_overrides(conn, [("gbbo", "100"), ("home videos", "ignore")])
    rows = {r["path"]: (r["tmdb_id"], r["match_source"]) for r in conn.execute("SELECT * FROM files")}
    assert rows["/tv/GBBO/bake.s01e01.mkv"] == (100, "override")
    assert rows["/tv/Home Videos/a.mkv"] == (-1, "override")
    assert len(build_report(conn, today=TODAY)["library"]) == 1   # ignored files are left out


def test_demo_outputs(tmp_path):
    conn = db.connect(":memory:")
    populate(conn, today=TODAY)
    r = build_report(conn, today=TODAY, demo=True)
    assert r["stats"]["shows"] == 4 and r["stats"]["unmatched"] == 2
    long_field = next(s for s in r["shows"] if s["name"] == "The Long Field")
    assert long_field["gaps"] == 1 and long_field["upcoming"] == 6
    html = render_dashboard(r)
    assert "__REPORT_JSON__" not in html and "</script><script" not in json.dumps(r)
    out = tmp_path / "t.xlsx"
    write_excel(r, str(out))
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames == ["Episodes", "Shows", "Missing", "Upgrades", "Unmatched"]
    assert [c.value for c in wb["Upgrades"][1]] == ["Show", "Episode", "Resolution", "HDR", "Bit Depth", "Aspect Ratio",
                                                   "Video Codec", "Video kbps", "Audio Codec", "Channels", "Size GB",
                                                   "Reasons", "File"]


def test_numbering_mismatch_is_not_counted_as_missing(tmp_path):
    # A channel's own series numbers (S16) that TMDB doesn't have: no fake "missing" episodes.
    conn = db.connect(str(tmp_path / "t.db"))
    for e in range(1, 7):
        add_file(conn, f"/tv/Harbour/Harbour.Lights.S16E0{e}.mkv", "Harbour Lights", 16, [e])
    enrich(conn, FakeTMDB())
    r = build_report(conn, today=TODAY)
    (show,) = r["shows"]
    assert show["numbering_mismatch"] and show["unplaced"] == 6 and not show["complete"]
    assert r["stats"]["numbering_mismatch"] == 1
    assert r["stats"]["gaps"] == 0 and r["stats"]["missing_seasons"] == 0


def test_scan_leaves_files_still_being_written_for_later(tmp_path):
    root = tmp_path / "TV" / "Show"
    root.mkdir(parents=True)
    old, fresh = root / "Show.S01E01.mkv", root / "Show.S01E02.mkv"
    for f in (old, fresh):
        f.write_bytes(b"not really a video")
    os.utime(old, (1_000_000, 1_000_000))
    conn = db.connect(":memory:")
    stats = scan(conn, [str(tmp_path / "TV")], min_size_mb=0, settle_seconds=600, verbose=False)
    assert (stats["settling"], stats["probed"]) == (1, 1)
    assert scan(conn, [str(tmp_path / "TV")], min_size_mb=0, verbose=False)["probed"] == 2   # E02 now, E01 retried (error)


def test_double_episode_is_watched_only_when_both_halves_are(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    db.upsert_file(conn, {"path": "/tv/Show/double.mkv", "size_bytes": 500, "mtime": 0},
                   {"show": "Show", "year": None, "season": 1, "episodes": [5, 6]})
    part = {"basename": "double.mkv", "size_bytes": 500, "show_rating_key": "1", "show_title": "Show", "season": 1,
            "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "last_viewed_at": 1_700_000_000}
    db.store_plex(conn, "srv", [{**part, "rating_key": "5", "episode": 5, "view_count": 1},
                                {**part, "rating_key": "6", "episode": 6, "view_count": 0}])
    [row] = build_report(conn)["library"]
    assert row["plex_keys"] == ["5", "6"] and not row["watched"]
    conn.execute("UPDATE plex_parts SET view_count = 1")
    [row] = build_report(conn)["library"]
    assert row["watched"] and row["watched_on"] == dt.date.fromtimestamp(1_700_000_000).isoformat()


def test_added_date_is_plexs_or_else_the_files():
    conn = db.connect(":memory:")
    for ep in (1, 2):
        db.upsert_file(conn, {"path": f"/tv/Show/e{ep}.mkv", "size_bytes": 500, "mtime": 1_700_000_000},
                       {"show": "Show", "year": None, "season": 1, "episodes": [ep]})
    db.store_plex(conn, "srv", [{"basename": "e1.mkv", "size_bytes": 500, "rating_key": "5", "show_rating_key": "1",
                                 "show_title": "Show", "season": 1, "episode": 1, "tmdb_id": None, "tvdb_id": None,
                                 "imdb_id": None, "added_at": 1_600_000_000}])
    assert [r["added_on"] for r in build_report(conn)["library"]] == [
        dt.date.fromtimestamp(t).isoformat() for t in (1_600_000_000, 1_700_000_000)]
