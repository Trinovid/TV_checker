"""Write the report to an Excel workbook: Episodes, Shows, Missing, Upgrades, Unmatched."""

from __future__ import annotations

import pathlib

import xlsxwriter

TMDB_TV = "https://www.themoviedb.org/tv/{}"


def _file_url(path: str) -> str:
    try:
        return pathlib.Path(path).as_uri()
    except ValueError:
        return "file:///" + path.replace("\\", "/")


def write_excel(report: dict, output_file: str) -> None:
    wb = xlsxwriter.Workbook(output_file)
    header = wb.add_format({"bold": True, "bg_color": "#1F2937", "font_color": "#FFFFFF", "border": 1})
    link = wb.add_format({"font_color": "#1B64BE", "underline": True})
    num = wb.add_format({"num_format": "#,##0"})
    dec = wb.add_format({"num_format": "0.00"})
    warn = wb.add_format({"bg_color": "#FFF4D6"})
    good = wb.add_format({"bg_color": "#E3F5E6"})

    def sheet(name, columns):
        ws = wb.add_worksheet(name)
        for col, (title, width) in enumerate(columns):
            ws.write(0, col, title, header)
            ws.set_column(col, col, width)
        ws.freeze_panes(1, 0)
        return ws

    # ------------------------------------------------------------------ Episodes
    cols = [
        ("Show", 30), ("Season", 7), ("Episode", 11), ("Episode Title", 30), ("Air Date", 11),
        ("Resolution", 11), ("Video Codec", 11), ("Video kbps", 11), ("Overall kbps", 12), ("HDR", 12),
        ("Audio", 16), ("Channels", 9), ("All Audio Tracks", 40), ("Subtitles", 18), ("Size (GB)", 10),
        ("Duration (min)", 13), ("Upgrade?", 40), ("Duplicate", 9), ("TMDB", 8), ("File", 60),
    ]
    ws = sheet("Episodes", cols)
    for row, m in enumerate(report["library"], 1):
        values = [
            m["title"], m["season"], m["ep_label"], m["episode_title"], m["air_date"],
            m["resolution"], m["video_codec"], m["video_bitrate_kbps"], m["overall_bitrate_kbps"], m["hdr"],
            m["audio_codec"], m["audio_channels"], "; ".join(m["audio_tracks"]), ", ".join(m["subtitles"]),
            m["size_gb"], m["duration_min"], "; ".join(m["upgrade_reasons"]), "Yes" if m["duplicate"] else "",
        ]
        for col, value in enumerate(values):
            fmt = num if col in (7, 8) else dec if col == 14 else None
            if value is None or value == "":
                ws.write_blank(row, col, None)
            else:
                ws.write(row, col, value, fmt)
        if m["show_id"]:
            ws.write_url(row, 18, TMDB_TV.format(m["show_id"]), link, "Open")
        ws.write_url(row, 19, _file_url(m["path"]), link, m["path"])
    last = len(report["library"])
    ws.autofilter(0, 0, max(last, 1), len(cols) - 1)
    if last:
        ws.conditional_format(1, 16, last, 16, {"type": "no_blanks", "format": warn})

    # ------------------------------------------------------------------ Shows
    ws = sheet("Shows", [("Show", 32), ("First Aired", 11), ("Status", 16), ("Episodes Owned", 14),
                         ("Episodes Aired", 14), ("Complete", 9), ("Gaps in Started Seasons", 20),
                         ("Seasons Not Owned", 24), ("Upcoming", 9), ("Next Episode", 22), ("Files", 7),
                         ("Size (GB)", 10), ("TMDB", 8), ("Numbering Matches TMDB", 22)])
    for row, s in enumerate(report["shows"], 1):
        nxt = s["next_episode"]
        ws.write_row(row, 0, [s["name"], s["year"], s["status"], s["owned"], s["aired"]])
        ws.write(row, 5, "Yes" if s["complete"] else "No", good if s["complete"] else warn)
        ws.write_row(row, 6, [s["gaps"], ", ".join(f"S{n:02d}" for n in s["missing_seasons"]), s["upcoming"],
                              f"S{nxt['season']:02d}E{nxt['episode']:02d} {nxt['air_date'] or 'TBA'}" if nxt else "",
                              s["files"], s["size_gb"]])
        ws.write_url(row, 12, TMDB_TV.format(s["id"]), link, "Open")
        ws.write(row, 13, f"No: {s['unplaced']} of {s['files']} files fit no TMDB episode" if s["numbering_mismatch"] else "Yes",
                 warn if s["numbering_mismatch"] else None)
    ws.autofilter(0, 0, max(len(report["shows"]), 1), 11)

    # ------------------------------------------------------------------ Missing (one row per missing episode)
    ws = sheet("Missing", [("Show", 32), ("Season", 7), ("Episode", 8), ("Title", 36), ("Air Date", 11),
                           ("Kind", 22), ("TMDB", 8)])
    row = 0
    for s in report["shows"]:
        if s["numbering_mismatch"]:   # its missing list can't be trusted; the Shows sheet says why
            continue
        for x in s["seasons"]:
            kind = "Gap in a season you have" if x["started"] else "Season not owned"
            for e in x["missing"]:
                row += 1
                ws.write_row(row, 0, [s["name"], x["season"], e["episode"], e["name"], e["air_date"], kind])
                ws.write_url(row, 6, TMDB_TV.format(s["id"]) + f"/season/{x['season']}", link, "Open")
            for e in x["upcoming"]:
                row += 1
                ws.write_row(row, 0, [s["name"], x["season"], e["episode"], e["name"], e["air_date"] or "TBA",
                                      "Upcoming"])
    ws.autofilter(0, 0, max(row, 1), 5)

    # ------------------------------------------------------------------ Upgrades
    ws = sheet("Upgrades", [("Show", 30), ("Episode", 11), ("Resolution", 11), ("HDR", 12), ("Bit Depth", 10),
                            ("Aspect Ratio", 12), ("Video Codec", 11), ("Video kbps", 11), ("Audio Codec", 14),
                            ("Channels", 9), ("Size GB", 9), ("Reasons", 60), ("File", 60)])
    ups = [m for m in report["library"] if m["upgrade_reasons"]]
    for row, m in enumerate(ups, 1):
        ws.write_row(row, 0, [m["title"], m["ep_label"], m["resolution"], m["hdr"], m["color_depth"], m["aspect_ratio"],
                              m["video_codec"], m["video_bitrate_kbps"] or m["overall_bitrate_kbps"],
                              m["audio_codec"], m["audio_channels"], m["size_gb"], "; ".join(m["upgrade_reasons"])])
        ws.write_url(row, 12, _file_url(m["path"]), link, m["path"])
    ws.autofilter(0, 0, max(len(ups), 1), 12)

    # ------------------------------------------------------------------ Unmatched
    ws = sheet("Unmatched", [("Guessed Show", 34), ("Guessed Year", 12), ("Episode", 10), ("File", 80)])
    unmatched = [m for m in report["library"] if not m["matched"]]
    for row, m in enumerate(unmatched, 1):
        ws.write_row(row, 0, [m["title"], m["year"], m["ep_label"]])
        ws.write_url(row, 3, _file_url(m["path"]), link, m["path"])
    ws.write(len(unmatched) + 2, 0, "Fix these by adding a line to overrides.csv: match,tmdb_id (the show's TMDB number)")

    wb.close()
