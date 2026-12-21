import os
import shutil
import subprocess

import pytest

from tv_checker.scanner import (channel_layout, find_video_files, first_number, hdr_label, is_extra, probe,
                                   resolution_label)


@pytest.mark.parametrize("w, h, label", [
    (3840, 2160, "2160p"), (3840, 1600, "2160p"), (1920, 800, "1080p"), (1920, 1080, "1080p"),
    (1280, 536, "720p"), (720, 576, "SD"), (None, None, "Unknown"),
])
def test_resolution_uses_width(w, h, label):
    assert resolution_label(w, h) == label


@pytest.mark.parametrize("fmt, trc, label", [
    ("Dolby Vision, Version 1.0, dvhe.08.06, BL+RPU, HDR10 compatible / SMPTE ST 2086, HDR10 compatible", "PQ", "DV + HDR10"),
    ("SMPTE ST 2094 App 4, Version 1, HDR10+ Profile B compatible", "PQ", "HDR10+"),
    ("SMPTE ST 2086, HDR10 compatible", "PQ", "HDR10"),
    (None, "PQ", "HDR10"),
    (None, "HLG", "HLG"),
    (None, "BT.709", "SDR"),
    (None, None, "SDR"),
])
def test_hdr_label(fmt, trc, label):
    assert hdr_label(fmt, trc) == label


def test_first_number_handles_mediainfo_strings():
    assert first_number("1234 / 5678") == 1234
    assert first_number(8) == 8
    assert first_number("") is None
    assert first_number(None) is None


def test_channel_layout():
    assert channel_layout(8) == "7.1"
    assert channel_layout(6.0) == "5.1"
    assert channel_layout(2) == "2.0"
    assert channel_layout(None) is None


def test_is_extra(tmp_path):
    root = str(tmp_path)
    assert is_extra(os.path.join(root, "Alien (1979)", "Featurettes", "making.mkv"), root)
    assert is_extra(os.path.join(root, "Alien (1979)", "alien-sample.mkv"), root)
    assert is_extra(os.path.join(root, "Alien (1979)", "Alien-trailer.mkv"), root)
    assert not is_extra(os.path.join(root, "Alien (1979)", "Alien.1979.mkv"), root)
    # A show can be called "Extras": only folders inside a show mark extras.
    assert not is_extra(os.path.join(root, "Extras", "Season 1", "Extras.S01E01.mkv"), root)


def test_find_video_files_respects_size_and_extras(tmp_path):
    (tmp_path / "A (2000)").mkdir()
    (tmp_path / "A (2000)" / "A.mkv").write_bytes(b"x" * 2048)
    (tmp_path / "A (2000)" / "A-sample.mkv").write_bytes(b"x" * 2048)
    (tmp_path / "A (2000)" / "notes.txt").write_text("hi")
    (tmp_path / "tiny.mp4").write_bytes(b"x")
    found = sorted(os.path.basename(p) for p in find_video_files(str(tmp_path), min_size_mb=0.001))
    assert found == ["A.mkv"]


def test_probe_never_raises_on_garbage(tmp_path):
    bad = tmp_path / "broken.mkv"
    bad.write_bytes(b"not a video at all")
    info = probe(str(bad))
    assert info.size_bytes == len(b"not a video at all")
    assert info.resolution == "Unknown"
    assert info.error   # counted as an error, not silently "Unknown"


def test_probe_names_a_reserved_but_empty_download(tmp_path):
    empty = tmp_path / "Show.S01E01.mp4"
    empty.write_bytes(bytes(200_000))          # what a torrent client leaves before any data arrives
    assert probe(str(empty)).error.startswith("Starts with empty data")


def make_video(path, width=1920, height=800, channels=6):
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc=size={width}x{height}:rate=24:duration=1",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration=1",
         "-ac", str(channels), "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(path)],
        check=True,
    )


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_probe_real_file(tmp_path):
    path = tmp_path / "Movie.2010.mkv"
    make_video(path)
    info = probe(str(path))
    assert info.error is None
    assert (info.width, info.height) == (1920, 800)
    assert info.resolution == "1080p"          # letterboxed 1080p, not "800p"
    assert info.video_codec == "H.264"
    assert info.hdr == "SDR"
    assert info.audio_codec == "AAC"
    assert info.audio_channels == "5.1"
    assert info.duration_min is not None
    assert info.overall_bitrate_kbps
