"""Work out an episode's show, season and episode numbers from its file and folder names."""

from __future__ import annotations

import os
import re

# 'S01E02', 's01 e02', 'S01_E01', '1x02', 'S1948E15': an explicit season-and-episode marker.
SE_RE = re.compile(r"(?i)(?<![a-z0-9])s(\d{1,4})[\s._-]*e(\d{1,4})(?:[\s._-]*e?-?[\s._-]*e(\d{1,4}))?|(?<!\d)(\d{1,2})x(\d{2,3})(?!\d)")
SEASON_DIR_RE = re.compile(r"(?i)^(?:season|series|s)[\s._-]*(\d{1,4})\b")
EP_ONLY_RE = re.compile(r"(?i)(?<![a-z0-9])(?:e|ep|episode)[\s._-]*(\d{1,4})(?!\d)")
ABSOLUTE_RE = re.compile(r"(?<![\dx])(\d{2,4})(?![\dp])")   # 'Show 066' or 'show 139 title': absolute numbering
YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")


def _clean(text: str) -> str:
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"\[[^\]]*\]|\{[^}]*\}|\([^)]*\)", " ", text)
    return re.sub(r"\s+", " ", text).strip(" -")


def _guessit(name: str) -> dict:
    try:
        from guessit import guessit  # type: ignore
    except ImportError:
        return {}
    try:
        return dict(guessit(name, {"type": "episode"}))
    except Exception:  # noqa: BLE001 - fall back to the regex parser
        return {}


def _text(value) -> str | None:
    if isinstance(value, list):
        value = " ".join(str(v) for v in value)
    return str(value) if value else None


def _first_int(value) -> int | None:
    if isinstance(value, list):
        value = value[0] if value else None
    return int(value) if isinstance(value, int) else None


def show_folder(path: str, root: str | None) -> str | None:
    """The top folder under the library root, which is normally the show; None for loose files."""
    if not root:
        return os.path.basename(os.path.dirname(path)) or None
    parts = os.path.relpath(path, root).split(os.sep)
    return parts[0] if len(parts) > 1 else None


def guess_episode(path: str, root: str | None = None) -> dict:
    """Best guess at {show, year, season, episodes} for an episode file.

    The file name gives the show and numbers when it has an S01E02-style marker; otherwise the
    show folder names the show. `season` is None when it can't be known (absolute numbering,
    loose specials), and `episodes` is a list because one file can hold several episodes.
    """
    name = os.path.basename(path)
    stem = os.path.splitext(name)[0]
    folder = show_folder(path, root)
    g = _guessit(name)
    f = _guessit(folder) if folder else {}

    marker = SE_RE.search(stem)
    named = bool(marker)   # the file name itself carries the episode numbers
    season = episodes = None
    if marker:
        if marker.group(4):
            season, episodes = int(marker.group(4)), [int(marker.group(5))]
        else:
            season = int(marker.group(1))
            first = int(marker.group(2))
            last = int(marker.group(3)) if marker.group(3) else first
            episodes = list(range(first, last + 1)) if 0 <= last - first < 10 else [first]
    else:
        season_dir = next((int(m.group(1)) for p in reversed(path.split(os.sep)[:-1])
                           if (m := SEASON_DIR_RE.match(p))), None)
        ep = EP_ONLY_RE.search(stem)
        if ep:
            season, episodes, named = season_dir or 1, [int(ep.group(1))], True
        elif season_dir is not None and (num := ABSOLUTE_RE.search(stem)):
            season, episodes = season_dir, [int(num.group(1))]
        elif (num := ABSOLUTE_RE.search(stem)) and not YEAR_RE.fullmatch(num.group(1)):
            episodes = [int(num.group(1))]   # absolute number: the season is unknown

    # A file name with a marker names the show well ('The.Great.British.Bake.Off.S17E01' in 'GBBO');
    # without one, the guessed title is often the episode title, so the show folder is safer.
    show = (_text(g.get("title")) if named else None) or _text(f.get("title")) or (_clean(folder) if folder else None)
    if not show:
        show = _text(g.get("title")) or _clean(SE_RE.split(stem)[0] if marker else stem) or stem
    year = _first_int(g.get("year")) if named else None
    if year and year == season:   # "S1948E15": the season is a year, not the show's first air year
        year = None
    year = year or _first_int(f.get("year"))
    return {"show": show.strip(), "year": year, "season": season, "episodes": episodes or []}
