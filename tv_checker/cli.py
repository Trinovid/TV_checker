"""Command-line interface.

    python -m tv_checker run /path/to/TV                 # scan + TMDB + Excel + dashboard
    python -m tv_checker scan /path/to/TV                # just refresh the file cache
    python -m tv_checker enrich                          # just refresh TMDB data
    python -m tv_checker report                          # rebuild Excel + dashboard from the cache
    python -m tv_checker demo                            # sample dashboard, no key or files needed
"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__, db
from .dashboard import write_dashboard
from .excel import write_excel
from .pipeline import enrich, log, scan, sync_plex
from .plex import PlexClient, PlexError
from .report import build_report
from .scanner import DEFAULT_MIN_SIZE_MB
from .tmdb import TMDBClient, TMDBError


def _outputs(conn, args, demo=False) -> None:
    report = build_report(conn, demo=demo)
    os.makedirs(args.out_dir, exist_ok=True)
    if not args.no_excel:
        path = os.path.join(args.out_dir, args.excel_name)
        write_excel(report, path)
        log(f"Excel workbook:  {path}")
    if not args.no_dashboard:
        path = os.path.join(args.out_dir, args.dashboard_name)
        write_dashboard(report, path)
        log(f"Dashboard:       {path}")
    s = report["stats"]
    log(f"{s['shows']} shows · {s['episodes']} episodes in {s['files']} files · {s['complete_shows']} complete · "
        f"{s['gaps']} episodes missing from seasons you have · {s['missing_seasons']} seasons not owned · "
        f"{s['upcoming']} upcoming · {s['upgrades']} upgrade candidates"
        + (f" · {s['unmatched']} unmatched" if s["unmatched"] else ""))


def load_env_file(path: str = ".env") -> None:
    """Load KEY=value lines from a local .env file into the environment (existing values win).

    Keeps the TMDB key out of the code and the command line. The .env file is git-ignored.
    """
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip().removeprefix("export ").strip()
            value = value.strip().strip('"').strip("'")
            if key and value:
                os.environ.setdefault(key, value)


def _client(args) -> TMDBClient | None:
    key = args.tmdb_key or os.environ.get("TMDB_API_KEY")
    if not key:
        log("No TMDB key (set TMDB_API_KEY or pass --tmdb-key): skipping matching and episode lists.")
        return None
    return TMDBClient(key, language=args.language)


def _sync_plex(conn, args) -> None:
    url, token = os.environ.get("PLEX_URL"), os.environ.get("PLEX_TOKEN")
    if args.no_plex or not (url and token):
        return
    try:
        stats = sync_plex(conn, PlexClient(url, token))
        log(f"Plex: {stats['plex_shows']} shows ({stats['plex_files']} files) read from your Plex server")
    except PlexError as exc:
        log(f"! Plex skipped: {exc} (using the last Plex snapshot, if any)")


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default="tv_checker.db", help="cache database file (default: %(default)s)")
    common.add_argument("--out-dir", default=".", help="where to write the Excel file and dashboard")
    common.add_argument("--excel-name", default="tv_list.xlsx")
    common.add_argument("--dashboard-name", default="dashboard.html")
    common.add_argument("--no-excel", action="store_true")
    common.add_argument("--no-dashboard", action="store_true")

    scan_opts = argparse.ArgumentParser(add_help=False)
    scan_opts.add_argument("folders", nargs="*", help="folders to scan (default: ask)")
    scan_opts.add_argument("--full", action="store_true", help="re-read every file, even unchanged ones")
    scan_opts.add_argument("--min-size-mb", type=float, default=DEFAULT_MIN_SIZE_MB,
                           help="ignore smaller files, e.g. samples (default: %(default)s)")
    scan_opts.add_argument("--workers", type=int, default=4, help="parallel MediaInfo readers")

    tmdb_opts = argparse.ArgumentParser(add_help=False)
    tmdb_opts.add_argument("--tmdb-key", help="TMDB API key or read-access token. Prefer TMDB_API_KEY in a .env file: "
                           "a key typed on the command line ends up in your shell history")
    tmdb_opts.add_argument("--language", default="en-US", help="TMDB language for titles (default: %(default)s)")
    tmdb_opts.add_argument("--overrides", default="overrides.csv", help="manual matches CSV (default: %(default)s)")
    tmdb_opts.add_argument("--no-plex", action="store_true", help="don't use Plex even if PLEX_URL/PLEX_TOKEN are set")
    tmdb_opts.add_argument("--refresh", action="store_true", help="re-fetch all TMDB data and retry failed matches")

    parser = argparse.ArgumentParser(prog="tv_checker", description="Scan a TV library, check quality, "
                                     "and find missing episodes and seasons.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", parents=[common, scan_opts, tmdb_opts], help="scan + TMDB + outputs (default)")
    sub.add_parser("scan", parents=[common, scan_opts], help="scan files into the cache only")
    sub.add_parser("enrich", parents=[common, tmdb_opts], help="match files and fetch episode lists from TMDB")
    sub.add_parser("report", parents=[common], help="write Excel and dashboard from the cache")
    sub.add_parser("demo", parents=[common], help="write a demo dashboard from built-in sample data")

    load_env_file()
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in {"run", "scan", "enrich", "report", "demo", "-h", "--help", "--version"}:
        argv = ["run", *argv]
    args = parser.parse_args(argv)

    if args.command == "demo":
        from .demo import populate
        conn = db.connect(":memory:")
        populate(conn)
        args.dashboard_name = args.dashboard_name if args.dashboard_name != "dashboard.html" else "demo_dashboard.html"
        args.excel_name = args.excel_name if args.excel_name != "tv_list.xlsx" else "demo_tv_list.xlsx"
        _outputs(conn, args, demo=True)
        return 0

    conn = db.connect(args.db)
    try:
        if args.command in ("run", "scan"):
            folders = args.folders or [input("Enter the directory to scan: ").strip().strip('"')]
            stats = scan(conn, folders, full=args.full, min_size_mb=args.min_size_mb, workers=args.workers)
            log(f"Scan: {stats['found']} video files · {stats['probed']} read · {stats['skipped']} unchanged · "
                f"{stats['removed']} removed · {stats['errors']} errors")
        if args.command in ("run", "enrich"):
            _sync_plex(conn, args)
            client = _client(args)
            if client:
                if args.refresh:
                    conn.execute("DELETE FROM search_cache WHERE tmdb_id IS NULL")
                stats = enrich(conn, client, overrides_path=args.overrides, refresh=args.refresh)
                if stats["from_plex"]:
                    log(f"Plex: {stats['from_plex']} file(s) matched using Plex's own identification")
                log(f"TMDB: {stats['matched']} matched · {stats['unmatched']} not found · "
                    f"{stats['shows_fetched']} shows fetched")
        if args.command in ("run", "report"):
            _outputs(conn, args)
    except TMDBError as exc:
        log(f"Error: {exc}")
        return 2
    except KeyboardInterrupt:
        log("Interrupted; progress so far is saved in the cache.")
        return 130
    finally:
        conn.commit()
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
