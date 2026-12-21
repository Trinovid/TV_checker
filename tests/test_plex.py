import json

from tv_checker import db
from tv_checker.pipeline import apply_plex_matches, sync_plex
from tv_checker.plex import file_basename, parse_episode, parse_guids, play_link


def test_parse_guids_new_and_legacy_agents():
    assert parse_guids({"Guid": [{"id": "tvdb://81189"}, {"id": "tmdb://1396"}, {"id": "imdb://tt0903747"}]}) \
        == (1396, "81189", "tt0903747")
    assert parse_guids({"guid": "com.plexapp.agents.thetvdb://81189?lang=en"}) == (None, "81189", None)
    assert parse_guids({"guid": "local://123"}) == (None, None, None)


def test_parse_episode_rows():
    item = {"ratingKey": "7", "grandparentRatingKey": "3", "grandparentTitle": "Ozark", "parentIndex": 3, "index": 2,
            "Media": [{"Part": [{"file": "G:\\TV\\Ozark\\Ozark S03E02.mp4", "size": 99}]}]}
    (r,) = parse_episode(item, (69740, None, None))
    assert (r["basename"], r["season"], r["episode"], r["tmdb_id"], r["show_rating_key"]) == \
        ("ozark s03e02.mp4", 3, 2, 69740, "3")
    assert (r["view_count"], r["last_viewed_at"]) == (0, None)
    (r,) = parse_episode({**item, "viewCount": 2, "lastViewedAt": 1_700_000_000}, (69740, None, None))
    assert (r["view_count"], r["last_viewed_at"]) == (2, 1_700_000_000)


def test_file_basename_and_play_link():
    assert file_basename("G:\\TV\\A\\A.S01E01.MKV") == "a.s01e01.mkv"
    assert play_link("abc", "42").endswith("details?key=%2Flibrary%2Fmetadata%2F42")


class FakePlex:
    def machine_id(self):
        return "srv1"

    def episodes(self):
        row = dict(size_bytes=500, show_rating_key="3", show_title="Yu-Gi-Oh!", tmdb_id=None, tvdb_id="113561",
                   imdb_id=None)
        # Plex knows the absolute-numbered file is S01E66, and that the double episode file holds two.
        return [dict(row, basename="yu-gi-oh! duel monsters 066.mkv", rating_key="9", season=1, episode=66),
                dict(row, basename="double.mkv", rating_key="10", season=2, episode=5),
                dict(row, basename="double.mkv", rating_key="11", season=2, episode=6)]


class FakeTMDB:
    def find_tv(self, ext, source):
        return 4000 if (ext, source) == ("113561", "tvdb_id") else None


def test_plex_sets_show_and_numbers(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    for path in ("/tv/Yu-Gi-Oh/Yu-Gi-Oh! Duel Monsters 066.mkv", "/tv/Yu-Gi-Oh/double.mkv"):
        db.upsert_file(conn, {"path": path, "size_bytes": 500, "mtime": 0},
                       {"show": "Yu-Gi-Oh", "year": None, "season": None, "episodes": [66]})
    assert sync_plex(conn, FakePlex()) == {"plex_files": 2, "plex_shows": 1}
    assert apply_plex_matches(conn, FakeTMDB()) == 2
    rows = {r["path"].rsplit("/", 1)[-1]: r for r in conn.execute("SELECT * FROM files")}
    a, b = rows["Yu-Gi-Oh! Duel Monsters 066.mkv"], rows["double.mkv"]
    assert (a["tmdb_id"], a["season"], json.loads(a["episodes"]), a["match_source"]) == (4000, 1, [66], "plex")
    assert (b["season"], json.loads(b["episodes"])) == (2, [5, 6])
