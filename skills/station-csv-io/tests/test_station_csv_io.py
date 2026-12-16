"""Correctness tests for station-csv-io."""

import json

import numpy as np
import pandas as pd
import pytest
import xarray as xr
from conftest import load_skill, run_skill


@pytest.fixture(scope="module")
def station_csv_io():
    return load_skill("station-csv-io", "station_csv_io").station_csv_io


def _write(tmp_path, text, name="in.csv"):
    path = tmp_path / name
    path.write_text(text)
    return path


def _read(station_csv_io, src, tmp_path, *args):
    out = tmp_path / "out.zarr"
    run_skill(station_csv_io, "--csv", str(src), "-o", str(out), *args)
    return xr.open_zarr(out, consolidated=True)


def _exits_2(station_csv_io, *args):
    with pytest.raises(SystemExit) as exc:
        run_skill(station_csv_io, *args)
    assert exc.value.code == 2


# One column per station, LON/LAT rows under the header, YYYYMMDD days; a February 29 that
# does not exist in 2026, a trace code and a Total row.
STATIONS_ACROSS = (
    "Year/Station,Abetifi,Accra,Ada\n"
    "LON,-0.75,-0.17,0.63\n"
    "LAT,6.67,5.6,5.78\n"
    + "".join(f"202602{d:02d},{d},{d + 0.5},tr\n" for d in range(1, 29))
    + "20260229,0,0,0\n"
    + "".join(f"202603{d:02d},{d},{d},{d}\n" for d in range(1, 11))
    + "Total,1,2,3\n"
)


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_stations_across_with_lat_lon_rows(tmp_path, station_csv_io, capsys, suffix):
    src = _write(tmp_path, STATIONS_ACROSS)
    if suffix == ".xlsx":
        csv = src
        src = tmp_path / "in.xlsx"
        pd.read_csv(csv, header=None).to_excel(src, header=False, index=False)
    res = _read(station_csv_io, src, tmp_path, "--units", "precip=mm", "--replace", "tr=0")
    err = capsys.readouterr().err

    assert res["precip"].dims == ("station_id", "time")
    assert sorted(res["station_id"].values) == ["Abetifi", "Accra", "Ada"]
    assert float(res["latitude"].sel(station_id="Accra")) == pytest.approx(5.6)
    assert float(res["longitude"].sel(station_id="Ada")) == pytest.approx(0.63)
    assert res.sizes["time"] == 38
    assert np.datetime64("2026-03-01") in res["time"].values
    assert float(res["precip"].sel(station_id="Ada").isel(time=0)) == 0.0
    assert res["precip"].attrs["units"] == "mm"
    assert "dates that do not exist (20260229)" in err
    assert "rows with no date" in err and "Total" in err
    left = json.loads(res.attrs["left_out_on_read"])
    assert {e["reason"] for e in left} == {
        "dates that do not exist",
        "rows with no date (totals, notes)",
    }


def test_csv_named_xlsx_is_read_as_csv(tmp_path, station_csv_io, capsys):
    src = _write(tmp_path, STATIONS_ACROSS, name="gauges.xlsx")
    res = _read(station_csv_io, src, tmp_path, "--replace", "tr=0")
    assert res.sizes["station_id"] == 3
    assert "not an Excel workbook; reading it as CSV" in capsys.readouterr().err


def test_days_across_one_row_per_station(tmp_path, station_csv_io):
    src = _write(
        tmp_path,
        "DAILY RAINFALL OCTOBER 2026\n"
        "Station,Lat,Lon,2026-10-15,2026-10-16,2026-10-17\n"
        "LODWAR,3.1,35.6,0.0,1.5,\n"
        "MOYALE,3.5,39.1,4.1,n/a,2\n",
    )
    res = _read(station_csv_io, src, tmp_path, "--max-drop", "0.5")
    assert res["precip"].dims == ("station_id", "time")
    np.testing.assert_allclose(res["precip"].sel(station_id="LODWAR").values, [0.0, 1.5, np.nan])
    assert float(res["longitude"].sel(station_id="MOYALE")) == pytest.approx(39.1)


def test_long_table_with_semicolons_and_decimal_commas(tmp_path, station_csv_io):
    src = _write(
        tmp_path,
        "station;lat;lon;date;rain (mm);tmax (degC)\n"
        "Yoff;14,74;-17,49;03/10/2026;12,5;30,1\n"
        "Yoff;14,74;-17,49;13/10/2026;0;31\n",
    )
    res = _read(station_csv_io, src, tmp_path)
    assert set(res.data_vars) == {"rain", "tmax"}
    assert res["rain"].attrs["units"] == "mm"
    assert [str(t)[:10] for t in res["time"].values] == ["2026-10-03", "2026-10-13"]
    assert float(res["rain"].isel(station_id=0, time=0)) == pytest.approx(12.5)


def test_stations_sheet_gives_locations(tmp_path, station_csv_io, capsys):
    data = _write(tmp_path, "date,A,B,C\n2026-10-01,1,2,3\n2026-10-02,4,5,6\n")
    sites = _write(tmp_path, "Station,Latitude,Longitude\nA,1,36\nB,2,37\n", name="sites.csv")
    _exits_2(station_csv_io, "--csv", str(data), "-o", str(tmp_path / "x.zarr"))
    assert "pass --stations" in capsys.readouterr().err
    res = _read(station_csv_io, data, tmp_path, "--stations", str(sites), "--max-drop", "0.5")
    assert sorted(res["station_id"].values) == ["A", "B"]
    assert "left out 2 values: stations with no location (C)" in capsys.readouterr().err


def test_too_much_left_out_exits_2_naming_the_cause(tmp_path, station_csv_io, capsys):
    src = _write(tmp_path, STATIONS_ACROSS)  # "tr" in a whole column without --replace
    _exits_2(station_csv_io, "--csv", str(src), "-o", str(tmp_path / "x.zarr"))
    assert "most are cells that are not numbers" in capsys.readouterr().err


def test_codes_mean_missing_not_dropped(tmp_path, station_csv_io, capsys):
    src = _write(
        tmp_path, "station,lat,lon,date,rain\nA,1,36,2026-10-01,-99\nA,1,36,2026-10-02,3\n"
    )
    res = _read(station_csv_io, src, tmp_path, "--na-value", "-99")
    np.testing.assert_allclose(res["rain"].values, [[np.nan, 3.0]])
    assert "left out" not in capsys.readouterr().err


def test_conflicting_duplicates_are_left_out(tmp_path, station_csv_io, capsys):
    src = _write(
        tmp_path,
        "station,lat,lon,date,rain\n"
        + "".join(f"A,1,36,2026-10-{d:02d},{d}\n" for d in range(1, 21))
        + "A,1,36,2026-10-01,9\nA,1,36,2026-10-02,2\n",
    )
    res = _read(station_csv_io, src, tmp_path)
    assert np.datetime64("2026-10-01") not in res["time"].values
    assert float(res["rain"].sel(time="2026-10-02").item()) == 2.0
    assert "given twice with different values" in capsys.readouterr().err


def test_ambiguous_day_month_order_exits_2(tmp_path, station_csv_io, capsys):
    src = _write(tmp_path, "station,lat,lon,date,rain\nA,1,36,03/10/2026,1\nA,1,36,04/10/2026,2\n")
    _exits_2(station_csv_io, "--csv", str(src), "-o", str(tmp_path / "x.zarr"))
    assert "--date-format" in capsys.readouterr().err
    res = _read(station_csv_io, src, tmp_path, "--date-format", "%m/%d/%Y")
    assert str(res["time"].values[0])[:10] == "2026-03-10"


def test_day_headers_with_month_and_unlabelled_columns(tmp_path, station_csv_io, capsys):
    # A met-service weekly sheet: no header over lon, lat and station; days as 15th, 16th.
    src = tmp_path / "in.xlsx"
    pd.DataFrame(
        [
            [None, None, None, "15th", "16th", "17th"],
            [35.6, 3.1, "LODWAR", 0, "tr", 1.0],
            [39.1, 3.5, "MOYALE", 4.1, 0.1, None],
        ]
    ).to_excel(src, header=False, index=False)
    _exits_2(station_csv_io, "--csv", str(src), "-o", str(tmp_path / "x.zarr"))
    assert "pass --month YYYY-MM" in capsys.readouterr().err
    _exits_2(
        station_csv_io, "--csv", str(src), "-o", str(tmp_path / "x.zarr"), "--month", "2026-10"
    )
    assert "--columns" in capsys.readouterr().err
    res = _read(
        station_csv_io, src, tmp_path, "--month", "2026-10", "--columns", "lon,lat,station",
        "--replace", "tr=0",
    )  # fmt: skip
    assert [str(t)[:10] for t in res["time"].values] == ["2026-10-15", "2026-10-16", "2026-10-17"]
    assert float(res["longitude"].sel(station_id="MOYALE")) == pytest.approx(39.1)
    np.testing.assert_allclose(res["precip"].sel(station_id="LODWAR").values, [0.0, 0.0, 1.0])
