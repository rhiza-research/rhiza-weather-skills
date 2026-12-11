"""Correctness tests for clim-fetch (mocked GCS)."""

import io
import json
from unittest.mock import patch

import pytest
from conftest import load_skill, run_skill


@pytest.fixture(scope="module")
def mod():
    return load_skill("clim-fetch", "fetch")


def test_missing_pair_lists_available_climatologies(tmp_path, mod, capsys):
    listing = {
        "prefixes": [
            "climatologies/era5_precip_1d.zarr/",
            "climatologies/gefs_tmp2m_1d.zarr/",
            "climatologies/imerg_final_precip_1d.zarr/",
        ]
    }

    def _urlopen(url, timeout=None):
        return io.BytesIO(json.dumps(listing).encode())

    with (
        patch.object(mod, "_open_zarr_or_none", return_value=None),
        patch("urllib.request.urlopen", _urlopen),
        pytest.raises(SystemExit) as exc,
    ):
        run_skill(
            mod.fetch,
            "--dataset",
            "era5",
            "--variable",
            "tmp2m",
            "--start-time",
            "2026-09-01",
            "--end-time",
            "2026-09-02",
            "-o",
            str(tmp_path / "out.zarr"),
        )
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "no climatology for --dataset era5 --variable tmp2m" in err
    assert "--dataset gefs --variable tmp2m" in err
    assert "--dataset imerg_final --variable precip" in err


@pytest.mark.parametrize(
    "start, end",
    [("2021-02-27", "2021-03-02"), ("2020-02-28", "2020-03-01"), ("2021-12-30", "2022-01-01")],
)
def test_each_date_gets_its_own_calendar_days_climatology(mod, start, end):
    """Match by month/day in the 1904 cycle: a non-leap Mar 1 is not 1904's Feb 29."""
    import numpy as np
    import pandas as pd
    import xarray as xr

    cycle = pd.date_range("1904-01-01", "1904-12-31", freq="D")
    clim = xr.Dataset(
        {"precip_avg": ("time", (cycle.month * 100 + cycle.day).to_numpy(dtype=float))},
        coords={"time": cycle},
    )
    out = mod._expand_climatology(clim, pd.Timestamp(start), pd.Timestamp(end))
    dates = pd.DatetimeIndex(out["time"].values)
    assert out["precip_avg"].values.tolist() == (dates.month * 100 + dates.day).tolist()
    assert np.isfinite(out["precip_avg"].values).all()


def test_lead_with_no_source_value_past_dec31_warns_and_stays_nan(tmp_path, mod, capsys):
    """At lead N the mirrors hold NaN for the last N inits (valid date past Dec 31),
    so valid Jan 1..Jan N have no climatology: they stay NaN and are reported."""
    import numpy as np
    import pandas as pd
    import xarray as xr

    inits = pd.date_range("1904-01-01", "1904-12-31", freq="D")
    leads = np.array([0, 7], dtype="timedelta64[D]").astype("timedelta64[ns]")
    values = np.ones((len(inits), 2, 2, 2), dtype="float32")
    values[-7:, 1] = np.nan  # ecmwf_ifs-style: lead 7 empty for Dec 25..31 inits
    source = xr.Dataset(
        {
            "avg": (("init_time", "prediction_timedelta", "lat", "lon"), values),
            "std": (("init_time", "prediction_timedelta", "lat", "lon"), values),
        },
        coords={
            "init_time": inits,
            "prediction_timedelta": leads,
            "lat": [0.0, 1.5],
            "lon": [36.0, 37.5],
        },
        attrs={"variable": "precip", "units": "mm / day"},
    )
    out_path = tmp_path / "out.zarr"
    with patch.object(mod, "_open_zarr_or_none", return_value=source):
        run_skill(
            mod.fetch,
            "--dataset",
            "ecmwf_ifs",
            "--prediction-timedelta",
            "7",
            "--start-time",
            "2025-12-30",
            "--end-time",
            "2026-01-09",
            "-o",
            str(out_path),
        )
    out = xr.open_zarr(out_path)
    empty = out["precip_avg"].isnull().all(["latitude", "longitude"]).values
    assert pd.DatetimeIndex(out["time"].values[empty]).strftime("%m-%d").tolist() == [
        f"01-0{d}" for d in range(1, 8)
    ]
    assert np.isfinite(out["precip_avg"].isel(time=~empty).values).all()
    err = capsys.readouterr().err
    assert "7 of 11 dates have no climatology value" in err
    assert "2026-01-01" in err and "2026-01-07" in err and "2026-01-08" not in err


@pytest.mark.parametrize("recorded", [True, False])
def test_base_period_is_carried_through_or_reported_missing(tmp_path, mod, capsys, recorded):
    import numpy as np
    import pandas as pd
    import xarray as xr

    inits = pd.date_range("1904-01-01", "1904-12-31", freq="D")
    values = np.ones((len(inits), 1, 2, 2), dtype="float32")
    attrs = {"variable": "precip", "units": "mm / day"}
    if recorded:
        attrs.update(start_time="1998-01-01", end_time="2024-12-31")
    source = xr.Dataset(
        {
            "avg": (("init_time", "prediction_timedelta", "lat", "lon"), values),
            "std": (("init_time", "prediction_timedelta", "lat", "lon"), values),
        },
        coords={
            "init_time": inits,
            "prediction_timedelta": np.array([0], dtype="timedelta64[D]").astype("timedelta64[ns]"),
            "lat": [0.0, 0.1],
            "lon": [36.0, 36.1],
        },
        attrs=attrs,
    )
    out_path = tmp_path / "out.zarr"
    with patch.object(mod, "_open_zarr_or_none", return_value=source):
        run_skill(
            mod.fetch,
            "--dataset",
            "imerg_final",
            "--start-time",
            "2026-03-01",
            "--end-time",
            "2026-03-02",
            "-o",
            str(out_path),
        )
    out = xr.open_zarr(out_path)
    err = capsys.readouterr().err
    if recorded:
        assert out.attrs["climatology_start_time"] == "1998-01-01"
        assert out.attrs["climatology_end_time"] == "2024-12-31"
        assert "averaged over 1998-01-01 to 2024-12-31" in err
        assert "does not record which years" not in err
    else:
        assert "climatology_start_time" not in out.attrs
        assert "does not record which years" in err


def test_rfe_reads_its_mirror_key(tmp_path, mod):
    import numpy as np
    import pandas as pd
    import xarray as xr

    inits = pd.date_range("1904-01-01", "1904-12-31", freq="D")
    values = np.ones((len(inits), 1, 2, 2), dtype="float32")
    source = xr.Dataset(
        {
            "avg": (("init_time", "prediction_timedelta", "lat", "lon"), values),
            "std": (("init_time", "prediction_timedelta", "lat", "lon"), values),
        },
        coords={
            "init_time": inits,
            "prediction_timedelta": np.array([0], dtype="timedelta64[D]").astype("timedelta64[ns]"),
            "lat": [0.0, 0.1],
            "lon": [36.0, 36.1],
        },
        attrs={"variable": "precip", "units": "mm day-1"},
    )
    keys = []

    def _open(key):
        keys.append(key)
        return source

    with patch.object(mod, "_open_zarr_or_none", _open):
        run_skill(
            mod.fetch,
            "--dataset",
            "rfe",
            "--start-time",
            "2026-03-01",
            "--end-time",
            "2026-03-02",
            "-o",
            str(tmp_path / "out.zarr"),
        )
    assert keys == ["climatologies/rfe_precip_1d.zarr"]
    out = xr.open_zarr(tmp_path / "out.zarr")
    assert out.attrs["climatology_dataset"] == "rfe"
    assert float(out["precip_avg"].isel(time=0).mean()) == 1.0


def _lead_source():
    """Climatology whose value is init day-of-year * 100 + lead, so a wrong init or lead shows."""
    import numpy as np
    import pandas as pd
    import xarray as xr

    inits = pd.date_range("1904-01-01", "1904-12-31", freq="D")
    leads = np.arange(0, 10)
    values = (inits.day_of_year.to_numpy()[:, None] * 100 + leads[None, :]).astype("float32")
    values = np.broadcast_to(values[:, :, None, None], (len(inits), len(leads), 2, 2)).copy()
    values[-3:, 5:] = np.nan  # lead 5+ from Dec 29..31 runs past Dec 31
    dims = ("init_time", "prediction_timedelta", "lat", "lon")
    return xr.Dataset(
        {"avg": (dims, values), "std": (dims, values)},
        coords={
            "init_time": inits,
            "prediction_timedelta": leads.astype("timedelta64[D]").astype("timedelta64[ns]"),
            "lat": [0.0, 1.5],
            "lon": [36.0, 37.5],
        },
        attrs={"variable": "precip", "units": "mm / day"},
    )


def _run_leads(mod, out, *args):
    import xarray as xr

    with patch.object(mod, "_open_zarr_or_none", return_value=_lead_source()):
        run_skill(mod.fetch, "--dataset", "ecmwf_ifs", *args, "-o", str(out))
    return xr.open_zarr(out)


def test_max_lead_is_laid_out_like_a_forecast(tmp_path, mod, capsys):
    import numpy as np
    import pandas as pd

    one = _run_leads(
        mod, tmp_path / "one.zarr",
        "--start-time", "2026-11-28", "--end-time", "2026-11-28", "--max-lead", "7D",
    )  # fmt: skip
    assert one["precip_avg"].dims == ("step", "latitude", "longitude")
    assert pd.Timestamp(one["time"].values) == pd.Timestamp("2026-11-28")
    assert (one["step"].values // np.timedelta64(1, "D")).tolist() == list(range(7))
    doy = pd.Timestamp("1904-11-28").day_of_year
    assert one["precip_avg"].isel(latitude=0, longitude=0).values.tolist() == [
        doy * 100 + n for n in range(7)
    ]
    assert one.attrs["climatology_prediction_timedelta_days"] == list(range(7))
    assert one["precip_avg"].attrs["aggregation_period"] == "1 day"

    many = _run_leads(
        mod, tmp_path / "many.zarr",
        "--start-time", "2026-12-30", "--end-time", "2026-12-31", "--max-lead", "7D",
    )  # fmt: skip
    assert many["precip_avg"].dims == ("time", "step", "latitude", "longitude")
    assert many.sizes["time"] == 2
    err = capsys.readouterr().err
    assert "init 2026-12-30 has no climatology value anywhere in the grid at leads [5, 6]" in err


def test_like_copies_the_forecast_inits_and_steps(tmp_path, mod):
    import numpy as np
    import pandas as pd
    import xarray as xr

    inits = pd.to_datetime(["2026-11-28T12:00", "2026-12-05T12:00"])
    steps = np.array([1, 2, 3], dtype="timedelta64[D]").astype("timedelta64[ns]")
    xr.Dataset(
        {"precip": (("time", "step"), np.zeros((2, 3)))},
        coords={"time": inits, "step": steps},
    ).to_zarr(tmp_path / "fc.zarr")

    out = _run_leads(mod, tmp_path / "out.zarr", "--like-forecast", str(tmp_path / "fc.zarr"))
    assert out["precip_avg"].dims == ("time", "step", "latitude", "longitude")
    assert pd.DatetimeIndex(out["time"].values).equals(inits)
    assert (out["step"].values == steps).all()
    doy = pd.Timestamp("1904-12-05").day_of_year
    assert out["precip_avg"].isel(time=1, latitude=0, longitude=0).values.tolist() == [
        doy * 100 + n for n in (1, 2, 3)
    ]


@pytest.mark.parametrize("args", [
    ["--start-time", "2026-11-28", "--end-time", "2026-11-28", "--max-lead", "28D", "--window", "7"],
    ["--start-time", "2026-11-28", "--end-time", "2026-11-28", "--max-lead", "12h"],
    ["--start-time", "2026-11-28", "--end-time", "2026-11-28", "--max-lead", "week"],
    ["--start-time", "2026-11-28", "--end-time", "2026-11-28", "--max-lead", "7D",
     "--prediction-timedelta", "3"],
    ["--like-forecast", "fc.zarr", "--start-time", "2026-11-28"],
    ["--max-lead", "7D"],
])  # fmt: skip
def test_bad_lead_options_exit_before_reading(tmp_path, mod, args):
    with (
        patch.object(mod, "_open_zarr_or_none") as opened,
        pytest.raises(SystemExit) as exc,
    ):
        run_skill(mod.fetch, "--dataset", "ecmwf_ifs", *args, "-o", str(tmp_path / "out.zarr"))
    assert exc.value.code == 2
    opened.assert_not_called()
