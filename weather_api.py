"""HTTP API: which weather model has forecast temperature, rain and wind best at a location,
an hourly forecast built from those models, and calendar files for the running site.

Run locally:  uvicorn weather_api:app --reload
Docs:         http://localhost:8000/docs

Privacy: nothing about visitors is kept. The server runs uvicorn without access logs, so the
coordinates people look up are never written down with their IP address.
"""

import re
import unicodedata
from datetime import datetime, timezone
from typing import Dict, List, Tuple
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Query, Response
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


# --- Calendar files for the running site ----------------------------------------------------
# Safari on iPhone only offers "Add to Calendar" for a calendar file that arrives from an https
# address as text/calendar (it refuses to open one the page builds itself), so the running site
# links here. Computers get the same file as a download.
#
# The file is built from structured values only (times and numbers, plus the place's name), so this
# address can't be used to serve arbitrary calendar content from this domain.

RUNNING_SITE = "https://run.panoulis.dev"
HOURS_PER_DAY = 24
# There can't be more good stretches than forecast hours
MAX_EVENTS = (wma.MAX_DAYS_AHEAD + 1) * HOURS_PER_DAY
PLACE_NAME_MAX = 200  # far longer than any place name; keeps the address and the file small
ICS_LINE_OCTETS = 75  # RFC 5545: longer lines are folded onto continuation lines
ICS_TIME = "%Y%m%dT%H%M%SZ"
# One good time: start/end (UTC)/heat-stress low/heat-stress high (°C)/strongest wind (km/h)
EVENT = re.compile(r"^(\d{8}T\d{6}Z)/(\d{8}T\d{6}Z)/(-?\d+)/(-?\d+)/(\d+)$")


def ics_text(text: str) -> str:
    """Escape a value for an iCalendar text property."""
    escaped = text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return escaped.replace("\r\n", "\\n").replace("\n", "\\n")


def ics_fold(line: str) -> str:
    """Fold a line at ICS_LINE_OCTETS bytes; each continuation starts with a space."""
    lines, current = [], ""
    for ch in line:
        if len((current + ch).encode()) > ICS_LINE_OCTETS:
            lines.append(current)
            current = " " + ch
        else:
            current += ch
    lines.append(current)
    return "\r\n".join(lines)


def slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or "here"


@app.get("/calendar.ics", response_class=Response)
def calendar_file(
    name: str = Query(max_length=PLACE_NAME_MAX, description="The place, as the running site shows it"),
    lat: float = Query(ge=-90, le=90, description="Latitude"),
    lon: float = Query(ge=-180, le=180, description="Longitude"),
    run: int = Query(1, ge=1, le=HOURS_PER_DAY, description="How long the run is, in hours"),
    daylight: bool = Query(False, description="Whether the site was showing daylight hours only"),
    e: List[str] = Query(description="Each good time: start/end in UTC (20261202T080000Z), heat-stress "
                                     "low and high in °C and strongest wind in km/h, joined with /"),
    download: bool = Query(False, description="Send it as a file to save rather than one to open"),
):
    """A calendar file (.ics) with the running site's good times to run."""
    if len(e) > MAX_EVENTS:
        raise HTTPException(422, f"At most {MAX_EVENTS} good times.")
    events = []
    for value in e:
        match = EVENT.match(value)
        if not match:
            raise HTTPException(422, f"Not a good time: {value!r}")
        start, end = (datetime.strptime(t, ICS_TIME).replace(tzinfo=timezone.utc) for t in match.group(1, 2))
        low, high, wind = (int(v) for v in match.group(3, 4, 5))
        if end <= start or high < low:
            raise HTTPException(422, f"Not a good time: {value!r}")
        events.append((start, end, low, high, wind))

    lat, lon = nearby(lat, lon)
    city = "" if name == "Your location" else name.split(",")[0].strip()
    share = {"lat": lat, "lon": lon, "name": name, "run": run, **({"daylight": 1} if daylight else {})}
    link = f"{RUNNING_SITE}/?{urlencode(share)}"
    stamp = datetime.now(timezone.utc).strftime(ICS_TIME)

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//panoulis.dev//Running hours//EN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    title = f"Run in {city}" if city else "Run"
    location = name if city else f"{lat}, {lon}"
    for start, end, low, high, wind in events:
        heat = str(low) if low == high else f"{low}–{high}"
        details = (f"Good running weather: heat-stress {heat}°, wind up to {wind} km/h, dry. "
                   f"Forecasts change, so check before you go: {link}")
        lines += [
            "BEGIN:VEVENT",
            # The same good time keeps the same ID, so most apps update it instead of adding a copy
            f"UID:{start.strftime(ICS_TIME)}-{lat}-{lon}@run.panoulis.dev",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{start.strftime(ICS_TIME)}",
            f"DTEND:{end.strftime(ICS_TIME)}",
            f"SUMMARY:{ics_text(title)}",
            f"LOCATION:{ics_text(location)}",
            f"DESCRIPTION:{ics_text(details)}",
            f"URL:{link}",
            "TRANSP:TRANSPARENT",  # free time: it doesn't block the calendar
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")

    file_name = ("run" if len(events) == 1 else "runs") + f"-{slug(city)}.ics"
    disposition = "attachment" if download else "inline"
    return Response(
        "".join(ics_fold(line) + "\r\n" for line in lines),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'{disposition}; filename="{file_name}"', "Cache-Control": "no-store"},
    )
