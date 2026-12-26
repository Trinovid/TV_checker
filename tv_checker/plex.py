"""Optional Plex integration.

Plex has already identified every show and episode in its library, so when Plex details are set we
1. borrow Plex's show id and season/episode numbers for each file (more reliable than the file name), and
2. remember each episode's Plex id so the dashboard can link straight to it ("Play in Plex").

Set PLEX_URL (e.g. http://localhost:32400) and PLEX_TOKEN in .env. The token is only ever
sent in a request header; it is never written to the cache, the Excel file or the dashboard.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_LINK_BASE = "https://app.plex.tv/desktop/"


class PlexError(RuntimeError):
    pass


class PlexClient:
    def __init__(self, url: str, token: str, timeout: float = 60):
        if not url or not token:
            raise PlexError("PLEX_URL and PLEX_TOKEN are both needed for Plex.")
        self.url = url.rstrip("/")
        self.token = token.strip()
        self.timeout = timeout

    def _get(self, path: str, **params) -> dict:
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        req = urllib.request.Request(
            f"{self.url}{path}{query}",
            headers={"Accept": "application/json", "X-Plex-Token": self.token,
                     "X-Plex-Client-Identifier": "tv-checker", "X-Plex-Product": "TV Checker"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read()
            return json.loads(body).get("MediaContainer", {}) if body.strip() else {}  # (un)scrobble replies empty
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise PlexError("Plex rejected the token (401). Check PLEX_TOKEN.") from None
            raise PlexError(f"Plex {path} failed: HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            reason = getattr(exc, "reason", None) or type(exc).__name__
            raise PlexError(f"Could not reach Plex at {self.url}: {reason}") from None

    def machine_id(self) -> str:
        return self._get("/identity").get("machineIdentifier", "")

    def show_sections(self) -> list[dict]:
        """TV libraries, limited to the comma-separated names in PLEX_LIBRARIES when that is set."""
        sections = [d for d in self._get("/library/sections").get("Directory", []) if d.get("type") == "show"]
        wanted = {n.strip().casefold() for n in os.environ.get("PLEX_LIBRARIES", "").split(",") if n.strip()}
        if not wanted:
            return sections
        chosen = [d for d in sections if str(d.get("title", "")).casefold() in wanted]
        if not chosen:  # a typo must not look like an empty library
            names = ", ".join(str(d.get("title")) for d in sections)
            raise PlexError(f"PLEX_LIBRARIES matches no Plex TV library. Available: {names}")
        return chosen

    def set_watched(self, rating_key: str, watched: bool) -> None:
        """Mark an episode (or a whole show or season) played or unplayed for the token's account."""
        self._get("/:/scrobble" if watched else "/:/unscrobble", key=rating_key,
                  identifier="com.plexapp.plugins.library")

    def episodes(self) -> list[dict]:
        """Every episode in every TV library, flattened to one dict per media file and episode."""
        out = []
        for section in self.show_sections():
            shows = self._get(f"/library/sections/{section['key']}/all", type=2, includeGuids=1)
            ids = {str(s.get("ratingKey")): parse_guids(s) for s in shows.get("Metadata", [])}
            data = self._get(f"/library/sections/{section['key']}/all", type=4)
            for item in data.get("Metadata", []):
                out.extend(parse_episode(item, ids.get(str(item.get("grandparentRatingKey")), (None, None, None))))
        return out


def parse_guids(item: dict) -> tuple[int | None, str | None, str | None]:
    """Return (tmdb_id, tvdb_id, imdb_id) from a Plex show, for both the new and the legacy agents."""
    tmdb_id = tvdb_id = imdb_id = None
    ids = [g.get("id", "") for g in item.get("Guid", []) or []]
    ids.append(item.get("guid", "") or "")
    for gid in ids:
        if m := re.match(r"(?:tmdb|com\.plexapp\.agents\.themoviedb)://(\d+)", gid):
            tmdb_id = tmdb_id or int(m.group(1))
        elif m := re.match(r"(?:tvdb|com\.plexapp\.agents\.thetvdb)://(\d+)", gid):
            tvdb_id = tvdb_id or m.group(1)
        elif m := re.match(r"(?:imdb|com\.plexapp\.agents\.imdb)://(tt\d+)", gid):
            imdb_id = imdb_id or m.group(1)
    return tmdb_id, tvdb_id, imdb_id


def parse_episode(item: dict, show_ids: tuple) -> list[dict]:
    tmdb_id, tvdb_id, imdb_id = show_ids
    rows = []
    for media in item.get("Media", []) or []:
        for part in media.get("Part", []) or []:
            path = part.get("file") or ""
            if not path:
                continue
            rows.append({
                "basename": file_basename(path),
                "size_bytes": part.get("size"),
                "rating_key": str(item.get("ratingKey", "")),
                "show_rating_key": str(item.get("grandparentRatingKey", "")),
                "show_title": item.get("grandparentTitle"),
                "season": item.get("parentIndex"),
                "episode": item.get("index"),
                "tmdb_id": tmdb_id,
                "tvdb_id": tvdb_id,
                "imdb_id": imdb_id,
                "view_count": item.get("viewCount") or 0,
                "last_viewed_at": item.get("lastViewedAt"),
                "added_at": item.get("addedAt"),
            })
    return rows


def file_basename(path: str) -> str:
    """Base name that works for Windows and Unix paths (Plex may run on another machine)."""
    return re.split(r"[\\/]", path)[-1].lower()


def play_link(machine_id: str, rating_key: str, base: str | None = None) -> str:
    """Link that opens an episode's or show's page in Plex, one click from playing."""
    base = (base or os.environ.get("PLEX_LINK_BASE") or DEFAULT_LINK_BASE).rstrip("/")
    if not base.endswith(".html"):
        base += "/"
    key = urllib.parse.quote(f"/library/metadata/{rating_key}", safe="")
    return f"{base}#!/server/{machine_id}/details?key={key}"
