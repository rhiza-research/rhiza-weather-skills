---
name: station-csv-io
description: "Read a station or rain-gauge sheet (CSV or Excel .xlsx) into a weather-skills station Zarr with latitude and longitude for each station, keeping every value it can read and reporting what it left out (dates that do not exist, total rows, text cells, conflicting duplicates, stations with no location). Finds the layout itself: one column per station with LAT/LON rows, one row per station with one column per day, or a long table. Use when someone uploads their own station or gauge records, especially a messy met-service sheet."
license: MIT
compatibility: Requires Python 3.12 and uv. Reads local files only; no credentials or network.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/station_csv_io.py *)
metadata:
  version: "0.0.1"
  catalog-group: transforms
---

# station-csv-io

Reads a sheet of station records into a `(station_id, time)` Zarr with station `latitude`/`longitude` (and `elevation`). It reads every value it can, never fills or guesses one, and lists on stderr, with examples, every value it left out and why. It stops instead when more than `--max-drop` of the values would be lost.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/station_csv_io.py --csv IN.csv|IN.xlsx -o OUT.zarr [--sheet NAME] [--stations SITES.csv] [--variable NAME] [--units NAME=UNITS ...] [--date-format FMT] [--month YYYY-MM] [--columns A,B,...] [--na-value CODE ...] [--replace TEXT=NUMBER ...] [--max-drop SHARE]
```

### Arguments
- `--csv` — the sheet to read: CSV (comma, semicolon or tab; UTF-8 or Windows-1252) or Excel `.xlsx`. A file named `.xlsx` that is CSV text is read as CSV, with a note.
- `--sheet` — Excel sheet name. Default: the first sheet.
- `--stations` — a second sheet with `station`, `lat`, `lon` (and optionally `elevation`) columns, for a data sheet without locations. Its locations replace any in the data sheet; stations are matched by name as written.
- `--variable` — name for the values when the sheet has one column per station or one column per day. Default: `precip`. A long table names its variables from its headers.
- `--units` — `NAME=UNITS` (CF / UDUNITS: `mm`, `degC`, `m s-1`) for a variable whose header has none; repeatable. Headers carry units as `rain (mm)` or `rain [mm]`.
- `--date-format` — strftime format of the dates when they are written some other way. Without it, `YYYY-MM-DD`, `YYYYMMDD` (text or number), Excel dates and `DD/MM/YYYY` or `MM/DD/YYYY` are read; day-first or month-first is settled by dates that can only be one (`13/10/2026`), and exits 2 when nothing settles it.
- `--month` — `YYYY-MM` for a sheet whose day columns or rows are headed by the day alone (`15th`, `16th`). Without it such a sheet exits 2 asking for it; a day the month lacks (`31st` of November) is left out as a date that does not exist.
- `--columns` — names, left to right, for the columns beside the days on a one-row-per-station sheet whose header leaves them blank, such as `lon,lat,station`.
- `--na-value` — a code meaning missing (`-99`, `M`), matching numbers however written; repeatable. Coded cells are missing values, not left-out ones.
- `--replace` — `TEXT=NUMBER` for a cell code, such as `tr=0` for trace rain; repeatable.
- `--max-drop` — the largest share of values that may be left out before it exits 2. Default: `0.1`.

### Layouts
Found from the cells, with no header or skip-row flags:
- **One column per station:** a column of dates, the station names in the header row above them, and optionally rows labelled `LAT`, `LON`, `ELEV` in the date column holding each station's location. Title lines above the header are skipped.
- **One row per station:** a header row of dates (or days alone, with `--month`), with `station`, `lat`, `lon` columns before them (named with `--columns` when their headers are blank).
- **Long table:** `station`, `date`, `lat`, `lon` columns and one column per variable (`rain (mm)`, `tmax (degC)`).

Stations come from `station`, `station_id`, `site`, `name` or `gauge` headers; locations from `lat`/`latitude`, `lon`/`long`/`longitude`, `elev`/`elevation`/`altitude`. Decimal commas (`12,5`) are read when the sheet has no decimal points.

### What is left out
Each is listed on stderr as `left out N values: REASON (examples)` and saved, as JSON, in the `left_out_on_read` attribute:
- **dates that do not exist** — a row whose date is written like the others but is no day of the calendar (`20260229`).
- **rows with no date** — values on a row whose date cell is text, such as `Total`.
- **cells that are not numbers** — text in a value cell (`tr` without `--replace`, `###`).
- **station-days given twice with different values** — both are left out; repeats with the same value are kept once.
- **stations with no location** — no numeric latitude in −90…90 and longitude.

### Output
- Exit 0: a station Zarr (`featureType` `timeSeries`), one variable per value column; `read N stations x M days; kept K of T values` on stderr.
- Exit 2: no dates or no locations found, dates that could be day-first or month-first, or more than `--max-drop` of the values left out. The message names the largest cause.

## Example

A met-service sheet with one column per station, `LON` and `LAT` rows under a `Year/Station` header, then daily rows written `20260101`, with `tr` for trace rain:

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/station_csv_io.py --csv gauges_2026.xlsx \
  -o gauges.zarr --units precip=mm --replace tr=0
```

Dates such as `20260229` are left out and named on stderr; the stations get their locations from the `LON`/`LAT` rows.
