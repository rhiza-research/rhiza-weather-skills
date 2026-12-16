# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "numpy",
#   "openpyxl",
#   "pandas",
#   "weather-skills-core>=0.4.2",
#   "xarray",
# ]
# ///
"""Read a station or rain-gauge sheet (CSV or Excel) into a station Zarr, keeping every value
it can read and reporting what it left out."""

import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from weather_skills_core import UsageError, weather_skill
from weather_skills_core.units import units_convertible

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.1"

EXCEL_SUFFIXES = (".xlsx", ".xlsm")
# Header or row label (cleaned, lowercased) -> role.
ROLES = {
    **dict.fromkeys(
        ["station", "station_id", "station_name", "site", "name", "gauge"], "station_id"
    ),
    **dict.fromkeys(["lat", "latitude"], "latitude"),
    **dict.fromkeys(["lon", "long", "lng", "longitude"], "longitude"),
    **dict.fromkeys(["elev", "elevation", "alt", "altitude"], "elevation"),
    **dict.fromkeys(["date", "time", "day", "datetime"], "time"),
}
SITE_ROLES = ("latitude", "longitude", "elevation")
HEADER_UNITS = re.compile(r"^\s*(?P<name>.+?)\s*(\[(?P<u1>[^\]]*)\]|\((?P<u2>[^)]*)\))\s*$")
# Written like a date: 20260229, 2026-02-29, 29/02/2026, 2026/2/29 (with or without a time).
DATE_SHAPE = re.compile(r"^(\d{8}|\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4})(\s.*)?$")
DECIMAL_COMMA = re.compile(r"^[+-]?\d+,\d+$")
# A day of the month alone, as a met-service sheet heads its day columns: 15th, 1st.
ORDINAL_DAY = re.compile(r"^(\d{1,2})(st|nd|rd|th)$", re.IGNORECASE)


def _empty(cell):
    return cell is None or (isinstance(cell, float) and np.isnan(cell)) or str(cell).strip() == ""


def _text(cell):
    """A cell as text; Excel's 20260101.0 as '20260101'."""
    if _empty(cell):
        return ""
    if isinstance(cell, float) and cell.is_integer():
        return str(int(cell))
    return str(cell).strip()


def _clean(header):
    """'Rain (mm)' -> ('Rain', 'mm'); 'Year/Station' -> ('Year_Station', None)."""
    m = HEADER_UNITS.match(_text(header))
    name = m["name"] if m else _text(header)
    units = (m["u1"] if m["u1"] is not None else m["u2"]) if m else None
    return re.sub(r"\W+", "_", name).strip("_"), units


def _role(cell):
    return None if _empty(cell) or not isinstance(cell, str) else ROLES.get(_clean(cell)[0].lower())


def _read_grid(path, sheet):
    """Every cell of the sheet as written (text, numbers, Excel dates), no header row."""
    data = path.read_bytes()
    if path.suffix.lower() in EXCEL_SUFFIXES:
        # An .xlsx is a zip file; anything else under that name is read as CSV text.
        if data.startswith(b"PK"):
            try:
                return pd.read_excel(path, sheet_name=sheet or 0, header=None, dtype=object)
            except ValueError as exc:
                raise UsageError(f"{path.name}: {exc}") from None
        print(f"note: {path.name} is not an Excel workbook; reading it as CSV", file=sys.stderr)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
        print(f"note: {path.name} is not UTF-8; reading it as Windows-1252", file=sys.stderr)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise UsageError(f"{path.name} is empty")
    sep = max([",", ";", "\t"], key="\n".join(lines[:50]).count)
    rows = [[cell.strip().strip('"') for cell in line.split(sep)] for line in lines]
    width = max(len(r) for r in rows)
    return pd.DataFrame([r + [""] * (width - len(r)) for r in rows], dtype=object)


def _parse_dates(cells, date_format, month=None):
    """Cells -> (Timestamps, written like a date). A cell written like a date that is no
    day of the calendar (20260229, 31st of November) is NaT but written like a date. A day
    alone (15th) is a date in --month, NaT without one."""
    cells = pd.Series(list(cells), dtype=object)
    out = pd.Series(pd.NaT, index=cells.index, dtype="datetime64[ns]")
    native = cells.map(lambda c: isinstance(c, (dt.date, pd.Timestamp)))
    if native.any():
        out[native] = pd.to_datetime(list(cells[native]))
    text = cells.map(_text)
    days = text.str.extract(ORDINAL_DAY)[0]
    if month is not None and days.notna().any():
        out[days.notna()] = pd.to_datetime(
            month + "-" + days[days.notna()].str.zfill(2), format="%Y-%m-%d", errors="coerce"
        )
    shaped = ~native & text.str.match(DATE_SHAPE)
    looks = native | shaped | days.notna()
    if not shaped.any():
        return out, looks
    text = text[shaped]
    if date_format:
        out[text.index] = pd.to_datetime(text, format=date_format, errors="coerce")
        return out, looks
    compact = text.str.fullmatch(r"\d{8}")
    out[text.index[compact]] = pd.to_datetime(text[compact], format="%Y%m%d", errors="coerce")
    rest = text[~compact]
    iso = rest.str.match(r"^\d{4}[-/.]")
    out[rest.index[iso]] = pd.to_datetime(
        rest[iso].str.replace(r"[/.]", "-", regex=True), format="ISO8601", errors="coerce"
    )
    # 03/10/2026: day-first or month-first, settled by cells that can only be one.
    rest = rest[~iso]
    if len(rest):
        parts = rest.str.extract(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})").astype(int)
        day_first, month_first = (parts[0] > 12).any(), (parts[1] > 12).any()
        if day_first == month_first and (day_first or (parts[0] != parts[1]).any()):
            raise UsageError(
                f"dates like {rest.iloc[0]!r} could be day-first or month-first; pass "
                "--date-format %d/%m/%Y or %m/%d/%Y"
            )
        order = "%m/%d/%Y" if month_first else "%d/%m/%Y"
        if parts[2].max() < 100:
            order = order.replace("%Y", "%y")
        out[rest.index] = pd.to_datetime(
            rest.str.split().str[0].str.replace(r"[-.]", "/", regex=True),
            format=order,
            errors="coerce",
        )
    return out, looks


def _layout(grid, date_format, month, columns):
    """Find the dates and the stations. Returns (long, sites): long has station_id, time,
    variable, value as written; sites has one row per station of latitude/longitude/elevation
    cells as written."""
    filled = ~grid.map(_empty)
    grid = grid.loc[filled.any(axis=1), filled.any(axis=0)].reset_index(drop=True)
    grid.columns = range(grid.shape[1])
    filled = ~grid.map(_empty)
    looks = grid.apply(lambda col: _parse_dates(col, date_format, month)[1].set_axis(col.index))
    down = looks.sum() / filled.sum().clip(lower=1)
    across = looks.sum(axis=1) / filled.sum(axis=1).clip(lower=1)
    date_col = down.idxmax() if down.max() >= 0.5 and looks.sum().max() >= 2 else None
    date_row = across.idxmax() if across.max() >= 0.5 and looks.sum(axis=1).max() >= 3 else None
    if date_col is None and date_row is None:
        raise UsageError(
            "found no column or row of dates (YYYY-MM-DD, YYYYMMDD, DD/MM/YYYY or Excel dates); "
            "pass --date-format if they are written another way"
        )
    across = date_row is not None and (
        date_col is None or looks.loc[date_row].sum() > looks[date_col].sum()
    )
    axis = (grid.loc[date_row] if across else grid[date_col]).map(_text)
    alone = axis[axis.str.fullmatch(ORDINAL_DAY)]
    if month is None and len(alone):
        raise UsageError(
            f"the dates are days of the month alone ({alone.iloc[0]}, ...); pass --month YYYY-MM"
        )
    if across:
        # One row per station, one column per day: a met-service monthly sheet.
        header = grid.loc[date_row]
        day_cols = [c for c in grid.columns if looks.loc[date_row, c]]
        labels = {c: _role(header[c]) for c in grid.columns if c not in day_cols}
        if columns:
            # Names for the columns beside the days, left to right, where the header has none.
            names = [n.strip() for n in columns.split(",")]
            if len(names) != len(labels):
                raise UsageError(
                    f"--columns has {len(names)} names for the {len(labels)} columns beside "
                    "the days"
                )
            labels = {
                c: ROLES.get(_clean(n)[0].lower()) for c, n in zip(labels, names, strict=True)
            }
        station_col = next((c for c, r in labels.items() if r == "station_id"), None)
        if station_col is None:
            text_cols = [c for c, r in labels.items() if r is None]
            if not text_cols:
                raise UsageError("found dates across a row but no column of station names")
            station_col = text_cols[0]
        body = grid.loc[date_row + 1 :]
        long = body.melt(
            id_vars=[station_col], value_vars=day_cols, var_name="col", value_name="value"
        )
        long["time"] = long["col"].map(header)
        long["station_id"] = long[station_col]
        long["variable"] = None
        sites = body.set_index(station_col)[[c for c, r in labels.items() if r in SITE_ROLES]]
        sites.columns = [labels[c] for c in sites.columns]
        return long[["station_id", "time", "variable", "value"]], sites

    first_date = looks.index[looks[date_col]][0]
    above = grid.loc[: first_date - 1, date_col]
    # Rows above the dates labelled LAT/LON/ELEV in the date column hold station locations.
    site_rows = {_role(above[r]): r for r in above.index if _role(above[r]) in SITE_ROLES}
    header_rows = [r for r in above.index if r not in site_rows.values()]
    if not header_rows:
        raise UsageError("found a column of dates but no header row above it")
    header = grid.loc[header_rows[-1]]
    other = [c for c in grid.columns if c != date_col]
    labels = {c: _role(header[c]) for c in other}
    body = grid.loc[first_date:]
    if "station_id" in labels.values():
        # A long table: station, date, lat/lon, then one column per variable.
        station_col = next(c for c, r in labels.items() if r == "station_id")
        site_cols = [c for c, r in labels.items() if r in SITE_ROLES]
        value_cols = [c for c, r in labels.items() if r is None]
        long = body.melt(
            id_vars=[station_col, date_col],
            value_vars=value_cols,
            var_name="col",
            value_name="value",
        )
        long = long.rename(columns={station_col: "station_id", date_col: "time"})
        long["variable"] = long["col"].map(header)
        sites = body[[station_col, *site_cols]].set_axis(
            ["station_id", *[labels[c] for c in site_cols]], axis=1
        )
        sites = sites[sites["station_id"].map(_text) != ""]
        sites = sites.groupby(sites["station_id"].map(_text)).first().drop(columns="station_id")
        return long[["station_id", "time", "variable", "value"]], sites
    # One column per station, its name in the header.
    names = {c: _text(header[c]) for c in other if _text(header[c])}
    long = body.melt(id_vars=[date_col], value_vars=list(names), var_name="col", value_name="value")
    long = long.rename(columns={date_col: "time"})
    long["station_id"] = long["col"].map(names)
    long["variable"] = None
    sites = pd.DataFrame(index=list(names.values()))
    for role, r in site_rows.items():
        sites[role] = [grid.loc[r, c] for c in names]
    return long[["station_id", "time", "variable", "value"]], sites


@weather_skill(name="station-csv-io", version=_SKILL_VERSION)
@weather_skill.argument(
    "--csv",
    type=Path,
    external_input=True,
    required=True,
    help="Station sheet to read, CSV or Excel (.xlsx); -o names the .zarr to write.",
)
@weather_skill.argument("--sheet", help="Excel sheet name. Default: the first sheet.")
@weather_skill.argument(
    "--stations",
    type=Path,
    external_input=True,
    help="Sheet of station locations (station, lat, lon[, elevation]) for one without them.",
)
@weather_skill.argument(
    "--variable",
    "-v",
    help="Name for the values of a sheet with one column per station or per day (default precip).",
)
@weather_skill.argument(
    "--units",
    action="append",
    help="NAME=UNITS for a variable whose header has none, e.g. precip=mm.",
)
@weather_skill.argument("--date-format", help="strftime format of the dates, e.g. %%d/%%m/%%Y.")
@weather_skill.argument(
    "--month", help="YYYY-MM of a sheet whose days are headed by the day alone (15th, 16th)."
)
@weather_skill.argument(
    "--columns",
    help="Names of the columns beside the days, left to right, for a sheet whose header leaves "
    "them blank, e.g. lon,lat,station.",
)
@weather_skill.argument("--na-value", action="append", help="Code meaning missing, e.g. -99.")
@weather_skill.argument(
    "--replace", action="append", help="TEXT=NUMBER for a cell code, e.g. tr=0."
)
@weather_skill.argument(
    "--max-drop",
    type=float,
    default=0.1,
    help="Largest share of values that may be left out before it stops (default 0.1).",
)
def station_csv_io(
    output,
    csv,
    sheet,
    stations,
    variable,
    units,
    date_format,
    month,
    columns,
    na_value,
    replace,
    max_drop,
    **kwargs,
):
    """Read a station or rain-gauge sheet into a station Zarr, reporting what it left out."""
    if output.suffix.lower() in (".csv", *EXCEL_SUFFIXES):
        raise UsageError("-o names the .zarr to write")
    if not 0 <= max_drop < 1:
        raise UsageError("--max-drop is a share between 0 and 1, e.g. 0.1")
    codes = {c.strip(): np.nan for c in na_value or []}
    for spec in replace or []:
        code, _, number = spec.partition("=")
        try:
            codes[code.strip()] = float(number)
        except ValueError:
            raise UsageError(f"--replace expects TEXT=NUMBER, e.g. tr=0; got {spec!r}") from None
    unit_of = {}
    for spec in units or []:
        name, sep, unit = spec.partition("=")
        if not sep:
            raise UsageError(f"--units expects NAME=UNITS, e.g. precip=mm; got {spec!r}")
        unit_of[name.strip()] = unit.strip()

    if month is not None and not re.fullmatch(r"\d{4}-\d{2}", month):
        raise UsageError(f"--month is YYYY-MM, e.g. 2026-10; got {month!r}")
    long, sites = _layout(_read_grid(csv, sheet), date_format, month, columns)
    if stations is not None:
        # Locations from their own sheet replace any in the data sheet.
        grid = _read_grid(stations, None)
        header = [_role(c) for c in grid.iloc[0]]
        if "station_id" not in header or not {"latitude", "longitude"} <= set(header):
            raise UsageError(f"--stations {stations.name} needs station, lat and lon columns")
        sites = grid.iloc[1:].set_axis(header, axis=1)
        sites = sites[[h for h in dict.fromkeys(header) if h in ("station_id", *SITE_ROLES)]]
        sites = sites.set_index("station_id")

    # Everything left out is reported: (reason, values lost, examples).
    lost = []
    long["station_id"] = long["station_id"].map(_text)
    long["variable"] = long["variable"].map(lambda h: (variable or "precip") if _empty(h) else h)
    total = int((long["value"].map(_text) != "").sum())
    if total == 0:
        raise UsageError("found dates and stations but no values")

    # Dates.
    long["raw_time"] = long["time"].map(_text)
    long["time"], looks = _parse_dates(long["time"], date_format, month)
    has_value = long["value"].map(_text) != ""
    for reason, rows in (
        ("dates that do not exist", long["time"].isna() & looks),
        ("rows with no date (totals, notes)", long["time"].isna() & ~looks),
    ):
        rows &= has_value
        lost.append((reason, int(rows.sum()), long.loc[rows, "raw_time"].unique()[:5]))
    long = long[long["time"].notna()]

    # Values: codes first, decimal commas when the sheet has no decimal points.
    cells = long["value"].map(_text)
    coded = pd.Series(np.nan, index=cells.index)
    is_code = pd.Series(False, index=cells.index)
    for code, number in codes.items():
        coded[cells == code] = number
        is_code |= cells == code
    cells = cells.mask(is_code, "")
    decimal_comma = (
        cells.str.match(DECIMAL_COMMA).any() and not cells.str.match(r"^[+-]?\d+\.\d+$").any()
    )
    if decimal_comma:
        cells = cells.str.replace(",", ".", regex=False)
        print("note: reading decimal commas (12,5 as 12.5)", file=sys.stderr)
    numbers = pd.to_numeric(cells.replace("", np.nan), errors="coerce")
    not_numbers = (cells != "") & numbers.isna()
    lost.append(
        (
            "cells that are not numbers",
            int(not_numbers.sum()),
            cells[not_numbers].value_counts().index[:5],
        )
    )
    long["value"] = numbers.where(~is_code, coded).astype(float)
    long = long[(cells != "") | is_code]

    # The same station, day and variable twice: kept once if equal, left out if not.
    key = ["variable", "station_id", "time"]
    dup = long.duplicated(key, keep=False)
    clash = dup & long.groupby(key)["value"].transform(lambda v: v.nunique(dropna=False) > 1)
    lost.append(
        (
            "station-days given twice with different values",
            int(clash.sum()),
            [
                f"{s} {pd.Timestamp(t):%Y-%m-%d}"
                for s, t in long.loc[clash, ["station_id", "time"]].drop_duplicates().values[:5]
            ],
        )
    )
    long = long[~clash].drop_duplicates(key)

    # Locations: numbers in range; stations without one are left out.
    sites = sites.copy()
    sites.index = sites.index.map(_text)
    sites = sites[~sites.index.duplicated()]
    for role in SITE_ROLES:
        if role in sites.columns:
            text = sites[role].map(_text)
            if decimal_comma:
                text = text.str.replace(",", ".", regex=False)
            sites[role] = pd.to_numeric(text, errors="coerce")
    if not {"latitude", "longitude"} <= set(sites.columns):
        raise UsageError(
            "found no station locations (lat/lon columns, or LAT/LON rows above the dates); "
            "name unlabelled columns with --columns (e.g. lon,lat,station), or pass --stations "
            "with a sheet of station, lat, lon"
        )
    sites["longitude"] = ((sites["longitude"] + 180) % 360) - 180
    located = sites["latitude"].between(-90, 90) & sites["longitude"].notna()
    unlocated = long["station_id"].map(lambda s: not located.get(s, False))
    lost.append(
        (
            "stations with no location",
            int(unlocated.sum()),
            long.loc[unlocated, "station_id"].unique()[:5],
        )
    )
    long = long[~unlocated]

    lost = [(r, n, ex) for r, n, ex in lost if n]
    dropped = sum(n for _, n, _ in lost)
    for reason, n, examples in lost:
        print(f"left out {n:,} values: {reason} ({', '.join(map(str, examples))})", file=sys.stderr)
    if long.empty or dropped > max_drop * total:
        worst = max(lost, key=lambda x: x[1])[0] if lost else "none"
        raise UsageError(
            f"would leave out {dropped:,} of {total:,} values ({dropped / total:.0%}), over "
            f"--max-drop {max_drop:g}; most are {worst}. Check the layout, codes (--na-value, "
            "--replace) and --date-format, or raise --max-drop to keep the rest"
        )

    # One variable per name, on (station_id, time).
    data_vars = {}
    for name, part in long.groupby("variable", sort=True):
        clean, header_unit = _clean(name)
        unit = unit_of.get(clean) or header_unit
        if unit and not units_convertible(unit, unit):
            raise UsageError(
                f"units {unit!r} of {clean} not understood; pass --units {clean}=UNITS"
            )
        data_vars[clean] = (part.set_index(["station_id", "time"])["value"], unit)
    ds = pd.DataFrame({k: v for k, (v, _) in data_vars.items()}).to_xarray()
    ids = ds["station_id"].values
    ds = ds.assign_coords(
        {role: ("station_id", sites.loc[ids, role].values) for role in SITE_ROLES if role in sites}
    )
    for name, (_, unit) in data_vars.items():
        if unit:
            ds[name].attrs["units"] = unit
        else:
            print(f"note: no units for {name}; pass --units {name}=UNITS", file=sys.stderr)
    ds["station_id"].attrs["cf_role"] = "timeseries_id"
    ds["latitude"].attrs.update(standard_name="latitude", units="degrees_north")
    ds["longitude"].attrs.update(standard_name="longitude", units="degrees_east")
    if "elevation" in ds.coords:
        ds["elevation"].attrs.update(standard_name="height_above_mean_sea_level", units="m")
    ds["time"].attrs.update(standard_name="time", axis="T")
    ds.attrs.update(
        Conventions="CF-1.13",
        featureType="timeSeries",
        weather_skills_source=f"csv:{csv.name}",
        source_csv_sha256=hashlib.sha256(csv.read_bytes()).hexdigest(),
        left_out_on_read=json.dumps(
            [{"reason": r, "values": n, "examples": [str(e) for e in ex]} for r, n, ex in lost]
        ),
    )
    print(
        f"read {int(ds.sizes['station_id'])} stations x {int(ds.sizes['time'])} days; "
        f"kept {total - dropped:,} of {total:,} values",
        file=sys.stderr,
    )
    return ds


if __name__ == "__main__":
    station_csv_io()
