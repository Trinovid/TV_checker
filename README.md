# TV Checker

TV Checker scans your TV folders and reads each episode file's technical details: resolution, HDR, codecs, bitrate and every audio track. It identifies each show on [TMDB](https://www.themoviedb.org/), fetches its full episode list, then tells you:

- **what you have**: an Excel workbook and an interactive HTML dashboard of every show, season and episode
- **what's missing**: aired episodes missing from seasons you have, whole seasons you don't own, and announced episodes that haven't aired yet
- **what to upgrade**: episodes that are SD or 720p, have a low bitrate for their resolution, use an old codec or only have stereo sound
- **what's wrong**: duplicate episodes, unreadable files and files that couldn't be identified

It's the TV companion to [Movie Checker](https://github.com/Trinovid/Movie_checker) and works the same way.

## Quick start

```bash
pip install -r requirements.txt
```

See what the dashboard looks like using built-in sample data (no key or files needed):

```bash
python -m tv_checker demo
```

That writes `demo_dashboard.html` and `demo_tv_list.xlsx`. Open the HTML file in any browser.

### Run it on your own library

1. Get your own free TMDB API key: create an account, then go to **Settings → API** at https://www.themoviedb.org/settings/api. Either the "API Read Access Token" or the "API Key" works.
2. Copy `.env.example` to `.env` and put your key in it:

```
TMDB_API_KEY=your_key_here
```

3. Run:

```bash
python -m tv_checker /path/to/TV
```

`python TV_Checker.py` does the same and asks for the folder if you don't give one.

Without a key it still scans and writes the Excel file and dashboard, but it can't identify shows or find missing episodes.

### Keeping your key private

- `.env` is listed in `.gitignore`, so the key in it is never committed. Only the empty `.env.example` template is.
- You can also set `TMDB_API_KEY` as an environment variable instead. A variable that's already set takes priority over `.env`.
- Avoid `--tmdb-key` on the command line: it ends up in your shell history.
- The key is never written to the cache, the Excel file or the dashboard. Error messages never include it.
- `tests/test_secrets.py` fails if anything that looks like a TMDB key or Plex token is committed, or if `.env` stops being ignored.

## Plex (optional, recommended if you use Plex)

Plex has already identified your shows and numbered your episodes, so TV Checker uses that when it can:

- **Better matching.** Each file Plex knows gets Plex's show (its TMDB id, or its TheTVDB or IMDb id converted to TMDB) and Plex's season and episode numbers. That fixes abbreviated folder names, absolute-numbered anime and files holding two episodes. A line in `overrides.csv` still beats Plex for the show.
- **Play in Plex.** A ▶ button on show posters, in the show and episode panels and in the Episodes and Upgrades tables opens the show or episode in Plex.
- **Recently added.** The Overview lists the newest additions, and the Episodes and Upgrades tables have a sortable **Added** column. The date is when Plex first saw the item, so replacing a file with a better copy doesn't make it new again. Without Plex, it's the file's own date.
- **Watched status.** Each run reads what you've watched in Plex. Watched files get a ✓ Watched tag and a Watched column, and the Episodes and Upgrades tabs can filter on it. A file holding two episodes counts as watched once both are. The Overview gets a **Watched** tile, a **Watched vs not yet watched** panel (shows in progress, hours left) and **Recently watched**.
- **Mark watched from the dashboard.** In the live dashboard (below), tick episodes in the Episodes or Upgrades table, or tick the box in the heading to select every match, then use **✓ Mark watched** or **Mark unwatched** in the bar at the bottom. An episode's panel has its own button, and a show's panel can mark all its files at once. The change is made in Plex itself, for the account the token belongs to.

Add these lines to your `.env`:

```
PLEX_URL=http://localhost:32400
PLEX_TOKEN=<your Plex token>
PLEX_LIBRARIES=TV shows
```

- `PLEX_URL` is your Plex server's address.
- To find your token: sign in to Plex Web, open any item, choose **⋯ → Get Info → View XML**, and copy the value after `X-Plex-Token=` in the address bar. Treat it like a password: it goes only in `.env`, which git ignores.
- `PLEX_LIBRARIES` names the Plex TV libraries to read, comma-separated. Leave it empty to read every TV library.

Files are paired with Plex by file name (and size), so this works even if Plex sees the drive under a different path. If Plex can't be reached, the run carries on using the last Plex snapshot. Use `--no-plex` to skip Plex for one run.

## Live dashboard

```bash
python -m tv_checker serve
```

Or double-click **TV Dashboard.cmd**. This opens the dashboard at `http://127.0.0.1:8766` and keeps it up to date while the window stays open:

- Every 5 minutes it re-scans the TV folders your last scan used, refreshes Plex watched status and TMDB episode lists. **Sync now** in the header does it straight away.
- When something changed, a **Your library changed… Refresh** banner appears.
- Files changed in the last 10 minutes are left for the next check, as they may still be copying or downloading.
- Starting it again while it's running just opens the running dashboard.

Options: `serve FOLDER...` to watch other folders, `--port`, `--sync-every MINUTES`, `--settle MINUTES` and `--no-browser`. It needs `PLEX_URL` and `PLEX_TOKEN`. It only accepts connections from this computer, and the Plex token stays in the server: the page never sees it.

## Outputs

| File | What's in it |
|---|---|
| `dashboard.html` | A single self-contained page with no server needed. Tabs: **Overview** (headline numbers, quality breakdowns, shows closest to complete, coming up next), **Shows** (poster grid with progress bars; click a show for its seasons, missing episodes and your files), **Missing** (gaps in seasons you have, optionally whole seasons you don't own), **Episodes** (searchable, sortable table of every file), **Upgrades** (tick-box filters by resolution, reason, HDR, audio and watched status, and a sortable table with every file's full details) and **Unmatched**. Follows your system's light/dark mode; S/M/L/XL changes poster size. |
| `tv_list.xlsx` | Sheets: **Episodes** (one row per file), **Shows**, **Missing** (one row per missing or upcoming episode), **Upgrades** (with HDR, bit depth, aspect ratio, codecs, channels and size) and **Unmatched**. |
| `tv_checker.db` | The cache (SQLite). Keep it: it makes later runs fast. |

## How it works

```
scan  ──▶  identify  ──▶  enrich  ──▶  report
MediaInfo   show, season,   TMDB show +    Excel + HTML
            episode from    episode list   dashboard
            names (or Plex)
                  └──── all cached in tv_checker.db ────┘
```

1. **Scan.** Walks the folders and reads each video with MediaInfo, 4 files at a time. Unchanged files are skipped and deleted files are removed from the cache. Samples, trailers, `Extras`/`Featurettes` folders inside a show and files under 20 MB are ignored.
2. **Identify.** Reads the show, season and episode from the file name (`S01E02`, `1x02`, `S01E01-E02`, `E03`, `Season 1` folders, absolute numbers like `Show 066`), falling back to the show's folder name, using [guessit](https://github.com/guessit-io/guessit) if it's installed. Then Plex's numbers are applied, and the remaining shows are searched on TMDB.
3. **Enrich.** Fetches each show's details and every season's episode list from TMDB. Shows still running are refreshed weekly and finished ones every 60 days, so new episodes and air dates show up.
4. **Report.** Compares each show's aired episodes with what you have. Episodes with a future air date count as **upcoming**, not missing. Specials (season 0) are listed when you have them but never counted as missing.

### Fixing wrong matches

Copy `overrides.example.csv` to `overrides.csv` and add lines like these:

```csv
match,tmdb_id
got.s01.complete,1399
Home Videos,ignore
```

`match` is any part of the file or folder name. `tmdb_id` is the number in the show's TMDB URL (`themoviedb.org/tv/NUMBER`), or `ignore` to hide the file. Overrides are applied on every run.

## Upgrade rules

- **Resolution** is classified by frame width; **HDR** can be `DV + HDR10`, `HDR10+`, `HDR10`, `HLG` or `SDR`; **Audio** shows the best track in the file.
- **Upgrade?** lists the reasons a file is flagged. Bitrate floors are 15/6/3 Mbps for 2160p/1080p/720p H.264, and half that for HEVC and AV1. On the dashboard's **Upgrades** tab, the **Bitrate threshold** slider scales these from 0% (bitrate ignored) to 200% and updates every tab straight away. Next to it, **Flag stereo-only audio** is off by default, since stereo is no loss on TV speakers; tick it if you use a surround system. Both settings are remembered. Below them, tick boxes narrow the list: ticks in one row add up (2160p or 1080p), ticks in different rows narrow it (2160p and Dolby Vision). Each box shows how many files it would give.

A file whose first 64 KB are all empty is reported as **Starts with empty data**: an unfinished download that reserved its space but never filled it. Re-download it. The Excel file always uses the defaults, which you can change in `tv_checker/report.py`.

## Commands and options

```bash
python -m tv_checker run FOLDER...   # everything (the default command)
python -m tv_checker scan FOLDER...  # only refresh the file cache
python -m tv_checker enrich          # only refresh TMDB and Plex data
python -m tv_checker report          # only rebuild Excel and the dashboard from the cache
python -m tv_checker demo            # sample dashboard
python -m tv_checker serve           # live dashboard: keeps itself up to date, marks watched in Plex
```

| Option | Effect |
|---|---|
| `--out-dir DIR` | Where to write the outputs |
| `--db FILE` | Cache location (default `tv_checker.db`) |
| `--full` | Re-read every file, even unchanged ones |
| `--refresh` | Re-fetch all TMDB data and retry shows that weren't found |
| `--min-size-mb N` | Ignore files smaller than N MB (default 20) |
| `--workers N` | Number of files read in parallel (default 4) |
| `--language xx-XX` | TMDB language for names (default `en-US`) |
| `--overrides FILE` | Overrides CSV (default `overrides.csv`) |
| `--no-plex` | Don't use Plex for this run |
| `--no-excel` / `--no-dashboard` | Skip that output |

## Development

```bash
pip install -r requirements.txt
python -m pytest
```

The tests use a fake TMDB client and a fake Plex server, so they need no network access.

```
tv_checker/
  scanner.py      find files + MediaInfo extraction
  naming.py       show / season / episode parsing
  tmdb.py         TMDB API client + best-match scoring
  plex.py         Plex TV libraries
  db.py           SQLite cache
  pipeline.py     scan / enrich stages, overrides, Plex matches
  report.py       builds the data behind both outputs
  excel.py        Excel writer
  dashboard.py    HTML dashboard (template in dashboard_template.html)
  demo.py         built-in sample library
  cli.py          command line
```

## Notes and limits

- Missing episodes follow TMDB's episode numbering. When a show is numbered differently elsewhere (some anime and long-running cartoons), let Plex number the files or fix the show in `overrides.csv`.
- Files whose season can't be worked out (absolute numbering that Plex doesn't know) still count as files, but not towards a season.
- Posters load from TMDB's image server, so the dashboard needs internet access to show them. Without it, you see coloured title cards instead.
- This product uses the TMDB API but is not endorsed or certified by TMDB.
