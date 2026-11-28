"""HTTP API: which weather model has forecast temperature, rain and wind best at a location.

Run locally:  uvicorn weather_api:app --reload
Docs:         http://localhost:8000/docs
"""

from typing import Dict

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

import weather_model_accuracy as wma

app = FastAPI(
    title="Weather model accuracy API",
    description=(
        f"Compares {len(wma.MODELS)} weather models' past forecasts, made the same day and up to "
        f"{wma.MAX_DAYS_AHEAD} days ahead, with the ERA5 weather records. For each of those days ahead "
        "it names the best model for temperature, for rain and for wind, each on its own."
    ),
)

# Public, read-only, no cookies or auth, so any site may call it
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])

# A comparison stays right until ERA5 publishes another day, so entries are keyed by its last day.
# ponytail: per-instance memory; move to Firestore/Redis once more than one instance runs
_cache: Dict[str, dict] = {}

UNAVAILABLE = "Forecast history is unavailable for this location right now. Try again in a few minutes."


def clear_cache() -> None:
    _cache.clear()
    wma._era5_status.clear()


@app.get("/best-model")
def best_model(
    lat: float = Query(ge=-90, le=90, description="Latitude"),
    lon: float = Query(ge=-180, le=180, description="Longitude"),
    days: int = Query(7, ge=1, le=14, description="How many of the latest days ERA5 covers to compare"),
):
    # ~1 km cells: weather doesn't change within one, and nearby requests share a cache entry
    lat, lon = round(lat, 2), round(lon, 2)
    end = wma.era5_last_day()
    if end is None:
        raise HTTPException(503, UNAVAILABLE)

    key = f"{lat},{lon},{days},{end}"
    if key in _cache:
        return {**_cache[key], "cached": True}

    analysis = wma.analyze_model_accuracy(lat, lon, days=days, quiet=True)
    if not wma.has_results(analysis):
        raise HTTPException(503, UNAVAILABLE)

    body = {"lat": lat, "lon": lon, "days": days, "referee": wma.REFEREE_NAME, "units": wma.MISS_UNITS, **analysis}
    # Comparisons made before ERA5's latest day are outdated now
    for old in [k for k in _cache if not k.endswith(f",{end}")]:
        del _cache[old]
    _cache[key] = body
    return {**body, "cached": False}
