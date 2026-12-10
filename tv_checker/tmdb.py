"""Minimal TMDB (themoviedb.org) API client.

Get a free key at https://www.themoviedb.org/settings/api. Either the v3 "API Key" or the
v4 "API Read Access Token" works; pass it with --tmdb-key or the TMDB_API_KEY variable.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

API_ROOT = "https://api.themoviedb.org/3"
IMAGE_ROOT = "https://image.tmdb.org/t/p"


class TMDBError(RuntimeError):
    pass


class TMDBClient:
    def __init__(self, api_key: str, language: str = "en-US", min_interval: float = 0.03):
        if not api_key:
            raise TMDBError("A TMDB API key is required (set TMDB_API_KEY or pass --tmdb-key).")
        self.api_key = api_key.strip()
        self.language = language
        self.min_interval = min_interval
        self._last = 0.0
        # v4 read-access tokens are JWTs and go in a header; v3 keys go in the query string.
        self._bearer = self.api_key.startswith("eyJ")

    def _get(self, path: str, **params) -> dict:
        params = {k: v for k, v in params.items() if v is not None}
        params.setdefault("language", self.language)
        if not self._bearer:
            params["api_key"] = self.api_key
        url = f"{API_ROOT}{path}?{urllib.parse.urlencode(params)}"
        headers = {"Accept": "application/json", "User-Agent": "tv-checker/1.0"}
        if self._bearer:
            headers["Authorization"] = f"Bearer {self.api_key}"

        for attempt in range(5):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as resp:
                    return json.load(resp)
            except urllib.error.HTTPError as exc:
                if exc.code == 429:
                    time.sleep(float(exc.headers.get("Retry-After", 2 ** attempt)))
                    continue
                if exc.code == 404:
                    return {}
                if exc.code == 401:
                    raise TMDBError("TMDB rejected the API key (401). Check TMDB_API_KEY.") from exc
                if exc.code >= 500 and attempt < 4:
                    time.sleep(2 ** attempt)
                    continue
                raise TMDBError(f"TMDB {path} failed: HTTP {exc.code}") from exc
            except urllib.error.URLError as exc:
                if attempt < 4:
                    time.sleep(2 ** attempt)
                    continue
                raise TMDBError(f"Could not reach TMDB: {exc.reason}") from exc
            except OSError as exc:  # timeouts, resets: never echo the URL, it can contain the key
                if attempt < 4:
                    time.sleep(2 ** attempt)
                    continue
                raise TMDBError(f"Could not reach TMDB: {type(exc).__name__}") from None
        raise TMDBError(f"TMDB {path} kept rate-limiting; try again later.")

    # ------------------------------------------------------------------ endpoints

    def search_tv(self, title: str, year: int | None = None) -> list[dict]:
        """Search shows: with the first-air year first, then without it if nothing fits the title."""
        want = _words(title)
        found: dict[int, dict] = {}
        for extra in ([{"first_air_date_year": year}] if year else []) + [{}]:
            for r in self._get("/search/tv", query=title, **extra).get("results", []):
                found.setdefault(r["id"], r)
            if want and any(_words(r.get(k) or "")[: len(want)] == want
                            for r in found.values() for k in ("name", "original_name")):
                break
        return list(found.values())

    def tv(self, tmdb_id: int) -> dict:
        """Show details plus every season's episode list (seasons are appended 20 at a time)."""
        show = self._get(f"/tv/{tmdb_id}")
        if not show:
            return {}
        numbers = [s["season_number"] for s in show.get("seasons", []) if s.get("season_number") is not None]
        show["episodes"] = []
        for i in range(0, len(numbers), 20):
            batch = numbers[i:i + 20]
            data = self._get(f"/tv/{tmdb_id}", append_to_response=",".join(f"season/{n}" for n in batch))
            for n in batch:
                for e in (data.get(f"season/{n}") or {}).get("episodes", []):
                    show["episodes"].append({"season": n, "episode": e.get("episode_number"),
                                             "name": e.get("name"), "air_date": e.get("air_date") or None})
        return show

    def find_tv(self, external_id: str, source: str) -> int | None:
        """TMDB show id for an IMDb ('imdb_id') or TheTVDB ('tvdb_id') id, or None."""
        results = self._get(f"/find/{external_id}", external_source=source).get("tv_results", [])
        return results[0]["id"] if results else None


# --------------------------------------------------------------------------- matching

def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z0-9]+", text.lower().replace("&", "and"))


def _norm(text: str) -> str:
    return "".join(_words(text))


def best_match(results: list[dict], title: str, year: int | None) -> dict | None:
    """Pick the most likely show: exact name and first-air year beat popularity."""
    if not results:
        return None
    want = _norm(title)

    def score(r: dict) -> float:
        s = 0.0
        names = {_norm(r.get("name") or ""), _norm(r.get("original_name") or "")}
        if want in names:
            s += 100
        elif any(want and (want in n or n in want) for n in names if n):
            s += 30
        r_year = (r.get("first_air_date") or "")[:4]
        if year and r_year.isdigit():
            diff = abs(int(r_year) - year)
            s += 50 if diff == 0 else 20 if diff == 1 else 0
        s += min(r.get("popularity") or 0, 50) / 10   # small tie-breaker
        s += min(r.get("vote_count") or 0, 5000) / 1000
        return s

    return max(results, key=score)


def poster_url(path: str | None, size: str = "w342") -> str | None:
    return f"{IMAGE_ROOT}/{size}{path}" if path else None
