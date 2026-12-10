import os

import pytest

from tv_checker.naming import guess_episode

ROOT = os.path.join("G:" + os.sep, "TV")


@pytest.mark.parametrize("rel, show, year, season, episodes", [
    (r"Zero Day (2025) S01 (1080p NF WEB-DL)\Zero Day (2025) S01E05 (1080p NF WEB-DL).mkv", "Zero Day", 2025, 1, [5]),
    # An abbreviated folder: the file name names the show better.
    (r"GBBO\The.Great.British.Bake.Off.S17E01.Cake.Week.1080p.ALL4.WEB-DL.mkv", "The Great British Bake Off", None, 17, [1]),
    (r"suits\Suits Season 1\Suits S01E09 - Undefeated.mkv", "Suits", None, 1, [9]),
    # Multi-episode file.
    (r"CatDog (1998-2005)\Season 1 (1998)\CatDog - S01 E25-E26 - Safety Dog.mp4", "CatDog", 1998, 1, [25, 26]),
    (r"Ozark\Ozark 1x02.mkv", "Ozark", None, 1, [2]),
    # A season numbered by year is not the show's year.
    (r"Looney Tunes\1948\Looney Tunes - S1948E15 - Bugs Bunny Rides Again.mp4", "Looney Tunes", None, 1948, [15]),
    # Absolute numbering: the season is unknown.
    (r"Yu-Gi-Oh\Yu-Gi-Oh! Duel Monsters 066.mkv", "Yu-Gi-Oh", None, None, [66]),
    (r"BeyBlade\beyblade 139 a majestic battle - RebourneD.mkv", "BeyBlade", None, None, [139]),
    # Episode number only: a mini-series is season 1.
    (r"Band.Of.Brothers.HBO.Mini-Series.1080p\Band.Of.Brothers.E03.Carentan.1080p.mkv", "Band Of Brothers", None, 1, [3]),
    # No numbers at all: the show folder names the show.
    (r"austin stevens snake master\HDTV.Discovery.Austin.Stevens.Giant.Lizard.DivX6.avi", "austin stevens snake master", None, None, []),
    # A loose file in the library root.
    (r"The.Bear.S00E01.Gary.2160p.DSNP.WEB-DL.mkv", "The Bear", None, 0, [1]),
])
def test_guess_episode(rel, show, year, season, episodes):
    g = guess_episode(os.path.join(ROOT, *rel.split("\\")), ROOT)
    assert (g["show"], g["year"], g["season"], g["episodes"]) == (show, year, season, episodes)
