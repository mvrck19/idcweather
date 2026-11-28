"""HTTP API: which weather model has forecast temperature, rain and wind best at a location,
and an hourly forecast built from those models.

Run locally:  uvicorn weather_api:app --reload
Docs:         http://localhost:8000/docs
"""

from typing import Dict, Tuple

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

import weather_model_accuracy as wma

app = FastAPI(
    title="Weather model accuracy API",
    description=(
        f"Compares {len(wma.MODELS)} weather models' past forecasts, made the same day and up to "
        f"{wma.MAX_DAYS_AHEAD} days ahead, with the ERA5 weather records. For each of those days ahead "
        "it names the best model for temperature, for rain and for wind, each on its own, and builds "
        "an hourly forecast from them."
    ),
)

# Public, read-only, no cookies or auth, so any site may call it
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])

# A comparison stays right until ERA5 publishes another day, so entries are keyed by its last day.
# ponytail: per-instance memory; move to Firestore/Redis once more than one instance runs
_cache: Dict[str, dict] = {}

DEFAULT_COMPARE_DAYS = 7  # a week of ERA5 records
UNAVAILABLE = "Forecast history is unavailable for this location right now. Try again in a few minutes."
NO_FORECAST = "The forecast is unavailable right now. Try again in a few minutes."


def clear_cache() -> None:
    _cache.clear()
    wma._era5_status.clear()


def comparison(lat: float, lon: float, days: int) -> Tuple[dict, bool]:
    """The comparison for a place (coordinates already rounded), and whether it came from the cache."""
    end = wma.era5_last_day()
    if end is None:
        raise HTTPException(503, UNAVAILABLE)

    key = f"{lat},{lon},{days},{end}"
    if key in _cache:
        return _cache[key], True

    analysis = wma.analyze_model_accuracy(lat, lon, days=days, quiet=True)
    if not wma.has_results(analysis):
        raise HTTPException(503, UNAVAILABLE)

    body = {"lat": lat, "lon": lon, "days": days, "referee": wma.REFEREE_NAME, "units": wma.MISS_UNITS, **analysis}
    # Comparisons made before ERA5's latest day are outdated now
    for old in [k for k in _cache if not k.endswith(f",{end}")]:
        del _cache[old]
    _cache[key] = body
    return body, False


def nearby(lat: float, lon: float) -> Tuple[float, float]:
    """~1 km cells: weather doesn't change within one, and nearby requests share a cache entry."""
    return round(lat, 2), round(lon, 2)


@app.get("/best-model")
def best_model(
    lat: float = Query(ge=-90, le=90, description="Latitude"),
    lon: float = Query(ge=-180, le=180, description="Longitude"),
    days: int = Query(DEFAULT_COMPARE_DAYS, ge=1, le=14, description="How many of the latest days ERA5 covers to compare"),
):
    body, cached = comparison(*nearby(lat, lon), days)
    return {**body, "cached": cached}


@app.get("/hourly-forecast")
def hourly_forecast(
    lat: float = Query(ge=-90, le=90, description="Latitude"),
    lon: float = Query(ge=-180, le=180, description="Longitude"),
    forecast_days: int = Query(7, ge=1, le=wma.MAX_DAYS_AHEAD + 1,
                               description="Days to forecast from today, as far as models can be judged ahead"),
):
    """The coming days hour by hour, each day's values from the models judged best that many days ahead.

    Temperature, rain (and the weather code, which follows the rain) and wind each come from their own
    winner; humidity and day/night from Open-Meteo's blend, since those aren't judged.
    """
    lat, lon = nearby(lat, lon)
    compared, _ = comparison(lat, lon, DEFAULT_COMPARE_DAYS)
    data = wma.fetch_forecast(lat, lon, compared, "hourly", forecast_days, whole_days=True)
    if data is None:
        raise HTTPException(503, NO_FORECAST)

    hourly = data["hourly"]
    dates = sorted({t[:10] for t in hourly["time"]})
    units = data.get("hourly_units", {})
    by_day = []
    for day, date in enumerate(dates):
        lead = compared["by_days_ahead"][min(day, len(compared["by_days_ahead"]) - 1)]
        by_day.append({"date": date, "days_ahead": lead["days_ahead"],
                       **{measure: wma.winner_name(lead, measure) for measure in wma.MEASURES}})

    return {
        "lat": lat,
        "lon": lon,
        "timezone": data.get("timezone"),
        "utc_offset_seconds": data.get("utc_offset_seconds"),
        "compared": {"start": compared["start"], "end": compared["end"], "referee": compared["referee"]},
        "by_day": by_day,
        "hourly_units": {variable: units.get(f"{variable}_{wma.BLEND}") for variable in wma.HOURLY_VARIABLES},
        "hourly": hourly,
    }
