"""Fake Open-Meteo, shaped like the real API: answers with the requested date range and models.

Multi-model responses suffix each variable with the model ID (temperature_2m_gfs_seamless).
"""

import json
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

from weather_model_accuracy import ERA5_STATUS_URL, MEASURES, PAST_FORECASTS_URL

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
PAST_URL = PAST_FORECASTS_URL
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
STATUS_URL = ERA5_STATUS_URL

# The fake ERA5 records stop at the start of this day (UTC), so the day before is the last full one
ERA5_FIRST_MISSING = datetime(2026, 11, 23, tzinfo=timezone.utc)
LAST_DAY = date(2026, 11, 22)
HOURS_PER_DAY = 24  # the fakes answer whole days of hourly values

# Constant "actual" weather, so each model's miss is exactly its offset
ACTUAL = {"temperature_2m": 10.0, "precipitation": 0.2, "wind_speed_10m": 5.0}


def _query(request):
    return {k: v[0] for k, v in parse_qs(urlparse(request.url).query).items()}


def _hours(q):
    start, end = date.fromisoformat(q["start_date"]), date.fromisoformat(q["end_date"])
    return [f"{start + timedelta(days=d)}T{h:02d}:00"
            for d in range((end - start).days + 1) for h in range(HOURS_PER_DAY)]


def era5_status(first_missing=ERA5_FIRST_MISSING, next_update_in=timedelta(days=1)):
    """Callback for ERA5's metadata: data up to `first_missing`, next update `next_update_in` from now."""
    def callback(request):
        interval = timedelta(days=1).total_seconds()
        return 200, {}, json.dumps({
            "data_end_time": int(first_missing.timestamp()),
            "last_run_availability_time": int(time.time() + next_update_in.total_seconds() - interval),
            "update_interval_seconds": int(interval),
        })
    return callback


def archive(request):
    times = _hours(_query(request))
    hourly = {"time": times, **{var: [value] * len(times) for var, value in ACTUAL.items()}}
    return 200, {}, json.dumps({"hourly": hourly})


MEASURE_OF = {variable: measure for measure, variable in MEASURES.items()}
FORECAST_START = date(2026, 11, 29)


def forecast(values):
    """Callback for the forecast API, hourly: each requested model's values are all values[model]
    (its position in the request if not listed), for `forecast_days` days from FORECAST_START."""
    def callback(request):
        q = _query(request)
        times = [f"{FORECAST_START + timedelta(days=d)}T{h:02d}:00"
                 for d in range(int(q["forecast_days"])) for h in range(HOURS_PER_DAY)]
        hourly, units = {"time": times}, {}
        for position, model in enumerate(q["models"].split(",")):
            for variable in q["hourly"].split(","):
                hourly[f"{variable}_{model}"] = [values.get(model, position)] * len(times)
                units[f"{variable}_{model}"] = f"unit of {variable}"
        return 200, {}, json.dumps({"timezone": "Europe/Athens", "utc_offset_seconds": 7200,
                                    "hourly_units": units, "hourly": hourly})
    return callback


def past_forecasts(offsets, default=3.0):
    """Callback for the Previous Runs API: each model's forecast is the actual weather plus an offset.

    offsets[model] is one offset for everything, a {measure: offset} dict, a {days_ahead: either
    of those} dict, or None for no coverage. None anywhere means no values there. Models not listed
    get default + their position, so no two look identical.
    """
    def callback(request):
        q = _query(request)
        times = _hours(q)
        hourly = {"time": times}
        for position, model in enumerate(q["models"].split(",")):
            own_default = default + position
            for name in q["hourly"].split(","):
                variable, _, days = name.partition("_previous_day")
                off = offsets.get(model, own_default)
                if isinstance(off, dict) and any(isinstance(key, int) for key in off):
                    off = off.get(int(days or 0), own_default)
                if isinstance(off, dict):
                    off = off.get(MEASURE_OF[variable], own_default)
                hourly[f"{name}_{model}"] = [None if off is None else ACTUAL[variable] + off] * len(times)
        return 200, {}, json.dumps({"hourly": hourly})
    return callback
