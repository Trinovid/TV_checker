"""Render the report as a single self-contained HTML dashboard (no server needed)."""

from __future__ import annotations

import json
from importlib import resources


def render_dashboard(report: dict) -> str:
    template = resources.files("tv_checker").joinpath("dashboard_template.html").read_text(encoding="utf-8")
    data = json.dumps(report, ensure_ascii=False, separators=(",", ":"))
    data = data.replace("</", "<\\/")  # keep the JSON from closing the <script> tag
    return template.replace("__REPORT_JSON__", data)


def write_dashboard(report: dict, output_file: str) -> None:
    with open(output_file, "w", encoding="utf-8") as fh:
        fh.write(render_dashboard(report))
