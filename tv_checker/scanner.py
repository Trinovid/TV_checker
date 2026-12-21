"""Walk a TV folder tree and extract technical metadata from video files with MediaInfo."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, asdict
from typing import Iterator

VIDEO_EXTENSIONS = (
    ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".ts", ".m2ts", ".wmv", ".webm", ".mpg", ".mpeg",
)

# Folders and filename fragments that mark extras rather than the main feature.
EXTRA_FOLDERS = {
    "extras", "featurettes", "behind the scenes", "deleted scenes", "interviews",
    "scenes", "shorts", "trailers", "samples", "sample", "other", "bonus",
}
EXTRA_NAME_RE = re.compile(
    r"(?:^|[\s._\-\[(])(sample|trailer|featurette|teaser|behindthescenes|deleted)(?:$|[\s._\-\])])",
    re.IGNORECASE,
)

DEFAULT_MIN_SIZE_MB = 20   # short cartoons and old SD episodes can be small


@dataclass
class FileInfo:
    path: str
    size_bytes: int
    mtime: float
    width: int | None = None
    height: int | None = None
    resolution: str = "Unknown"
    video_codec: str | None = None
    video_bitrate_kbps: int | None = None
    overall_bitrate_kbps: int | None = None
    hdr: str = "Unknown"
    color_depth: int | None = None
    aspect_ratio: str | None = None
    frame_rate: float | None = None
    duration_min: float | None = None
    audio_codec: str | None = None
    audio_channels: str | None = None
    audio_tracks: list[str] = field(default_factory=list)
    subtitle_langs: list[str] = field(default_factory=list)
    error: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- helpers

def first_number(value) -> float | None:
    """MediaInfo fields can be ints, floats or strings like '1234 / 5678'. Return the first number."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"\d+(?:\.\d+)?", str(value))
    return float(match.group()) if match else None


def resolution_label(width: int | None, height: int | None) -> str:
    """Classify by width so letterboxed films (e.g. 3840x1600) are labelled correctly."""
    if not width and not height:
        return "Unknown"
    w = width or 0
    h = height or 0
    if w >= 3200 or h >= 1800:
        return "2160p"
    if w >= 1800 or h >= 1000:
        return "1080p"
    if w >= 1200 or h >= 700:
        return "720p"
    return "SD"


def hdr_label(hdr_format: str | None, transfer: str | None) -> str:
    """Turn MediaInfo's HDR fields into a short label such as 'DV + HDR10'."""
    fmt = (hdr_format or "").lower()
    trc = (transfer or "").lower()
    labels = []
    if "dolby vision" in fmt:
        labels.append("DV")
    if "hdr10+" in fmt or "2094 app 4" in fmt:
        labels.append("HDR10+")
    elif "2086" in fmt or "hdr10" in fmt or "pq" in trc or "2084" in trc:
        labels.append("HDR10")
    if "hlg" in fmt or "hlg" in trc or "b67" in trc:
        labels.append("HLG")
    return " + ".join(labels) if labels else "SDR"


def channel_layout(channels: float | None) -> str | None:
    if not channels:
        return None
    n = int(channels)
    return {1: "1.0", 2: "2.0", 3: "2.1", 6: "5.1", 7: "6.1", 8: "7.1"}.get(n, f"{n}ch")


_AUDIO_RANK = {
    "truehd": 9, "mlp fba": 9, "dts-hd ma": 8, "dts xll": 8, "dts:x": 9, "flac": 7, "pcm": 7,
    "dts-hd": 6, "e-ac-3": 5, "dts": 4, "ac-3": 3, "opus": 3, "aac": 2, "mpeg audio": 1,
}


def audio_name(track) -> str:
    """Human-friendly codec name, e.g. 'TrueHD Atmos', 'DTS-HD MA', 'E-AC-3'."""
    commercial = (getattr(track, "commercial_name", None) or "")
    fmt = track.format or "Unknown"
    features = f"{getattr(track, 'format_additionalfeatures', '') or ''} {commercial}"
    name = fmt
    low = fmt.lower()
    if low in ("mlp fba", "truehd"):
        name = "TrueHD"
    elif low == "dts" and ("xll" in features.lower() or "master audio" in commercial.lower()):
        name = "DTS-HD MA"
    if "atmos" in commercial.lower() or "joc" in features.lower() or "16-ch" in features.lower():
        name += " Atmos"
    elif "dts:x" in commercial.lower() or "xll x" in features.lower():
        name = "DTS:X"
    return name


def audio_score(name: str, channels: float | None) -> float:
    low = name.lower()
    rank = max((v for k, v in _AUDIO_RANK.items() if k in low), default=0)
    if "atmos" in low:
        rank += 1
    return rank * 10 + (channels or 0)


# --------------------------------------------------------------------------- scanning

def is_extra(path: str, root: str) -> bool:
    rel = os.path.relpath(path, root)
    # The first folder is the show itself, and a show can be called 'Extras'.
    parts = [p.lower() for p in rel.split(os.sep)[1:-1]]
    if any(p in EXTRA_FOLDERS for p in parts):
        return True
    stem = os.path.splitext(os.path.basename(path))[0]
    return bool(EXTRA_NAME_RE.search(stem))


def find_video_files(root: str, min_size_mb: float = DEFAULT_MIN_SIZE_MB) -> Iterator[str]:
    min_bytes = min_size_mb * 1024 * 1024
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in filenames:
            if not name.lower().endswith(VIDEO_EXTENSIONS) or name.startswith("."):
                continue
            path = os.path.join(dirpath, name)
            try:
                if os.path.getsize(path) < min_bytes:
                    continue
            except OSError:
                continue
            if is_extra(path, root):
                continue
            yield path


def _starts_empty(path: str) -> bool:
    """True if the first 64 KB are all zero bytes: a torrent client reserved the file but never wrote its start."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(65536)
        return bool(head) and not any(head)
    except OSError:
        return False


def probe(path: str) -> FileInfo:
    """Extract metadata for one file. Never raises: failures are recorded in `error`."""
    stat = os.stat(path)
    info = FileInfo(path=path, size_bytes=stat.st_size, mtime=stat.st_mtime)
    try:
        from pymediainfo import MediaInfo
        media = MediaInfo.parse(path)
    except Exception as exc:  # noqa: BLE001 - record and carry on
        info.error = f"MediaInfo failed: {exc}"
        return info

    try:
        _fill_from_tracks(info, media.tracks)
    except Exception as exc:  # noqa: BLE001
        info.error = f"Could not read tracks: {exc}"
        return info
    if not any(t.track_type == "Video" for t in media.tracks):
        info.error = ("Starts with empty data: an unfinished download (space reserved but never filled). Re-download it"
                      if _starts_empty(path) else "No video track: the file may be damaged or an unfinished download")
    return info


def _fill_from_tracks(info: FileInfo, tracks) -> None:
    general = next((t for t in tracks if t.track_type == "General"), None)
    videos = [t for t in tracks if t.track_type == "Video"]
    audios = [t for t in tracks if t.track_type == "Audio"]
    texts = [t for t in tracks if t.track_type == "Text"]

    if general is not None:
        duration_ms = first_number(general.duration)
        if duration_ms:
            info.duration_min = round(duration_ms / 60000, 1)
        overall = first_number(general.overall_bit_rate)
        if overall:
            info.overall_bitrate_kbps = int(overall // 1000)
    if not info.overall_bitrate_kbps and info.duration_min:
        info.overall_bitrate_kbps = int(info.size_bytes * 8 / (info.duration_min * 60) / 1000)

    if videos:
        # The base layer is the largest stream; Dolby Vision dual-layer files carry a small EL track.
        video = max(videos, key=lambda t: (first_number(t.width) or 0) * (first_number(t.height) or 0))
        info.width = int(first_number(video.width) or 0) or None
        info.height = int(first_number(video.height) or 0) or None
        info.resolution = resolution_label(info.width, info.height)
        info.video_codec = _video_codec_name(video.format)
        bitrate = first_number(video.bit_rate) or first_number(getattr(video, "bit_rate_nominal", None))
        if bitrate:
            info.video_bitrate_kbps = int(bitrate // 1000)
        hdr_formats = " ".join(filter(None, (getattr(v, "hdr_format", None) for v in videos)))
        info.hdr = hdr_label(hdr_formats, video.transfer_characteristics)
        depth = first_number(video.bit_depth)
        info.color_depth = int(depth) if depth else None
        info.aspect_ratio = _aspect(video)
        fps = first_number(video.frame_rate)
        info.frame_rate = round(fps, 3) if fps else None

    if audios:
        described = []
        for track in audios:
            name = audio_name(track)
            channels = first_number(track.channel_s)
            lang = getattr(track, "language", None) or "und"
            described.append((audio_score(name, channels), name, channels, lang))
            layout = channel_layout(channels) or "?"
            info.audio_tracks.append(f"{name} {layout} ({lang})")
        _, name, channels, _ = max(described, key=lambda d: d[0])
        info.audio_codec = name
        info.audio_channels = channel_layout(channels)

    info.subtitle_langs = sorted({(getattr(t, "language", None) or "und") for t in texts})


def _video_codec_name(fmt: str | None) -> str | None:
    if not fmt:
        return None
    return {"AVC": "H.264", "HEVC": "H.265", "AV1": "AV1", "VP9": "VP9", "MPEG-4 Visual": "MPEG-4"}.get(fmt, fmt)


def _aspect(video) -> str | None:
    ratio = first_number(video.display_aspect_ratio)
    if not ratio:
        w, h = first_number(video.width), first_number(video.height)
        ratio = (w / h) if w and h else None
    return f"{ratio:.2f}:1" if ratio else None
