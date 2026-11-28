#!/usr/bin/env python3
"""
Weather Model Accuracy Checker
Finds which weather model has forecast temperature, rain and wind best for a given location,
judged against the ERA5 weather records.
"""

import requests
import json
import logging
import os
import time
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from statistics import mean
from typing import Optional, Dict, List
from concurrent.futures import ThreadPoolExecutor

import typer
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table
from rich.panel import Panel
from rich import box

console = Console()
log = logging.getLogger(__name__)
app = typer.Typer(help="Find the most accurate weather models for your location")

# Shared session for connection pooling across all API calls.
# Open-Meteo answers bursts of parallel requests with 429; retry those (0s, then 1s backoff)
# instead of silently scoring that model on fewer days. Retry-After is ignored so one
# throttled call can't stall a whole API request.
SESSION = requests.Session()
SESSION.mount("https://", HTTPAdapter(max_retries=Retry(
    total=2, backoff_factor=0.5, status_forcelist=[429],
    respect_retry_after_header=False, raise_on_status=False,
)))

# Saved comparisons, one per place. A comparison stays valid until ERA5 publishes newer records.
CACHE_FILE = Path.home() / ".weather_model_cache.json"


def load_cache() -> Dict:
    """Load cache from JSON file."""
    if not CACHE_FILE.exists():
        return {}

    try:
        with open(CACHE_FILE, 'r') as f:
            return json.load(f)
    except Exception:
        return {}


def save_cache(cache_data: Dict) -> None:
    """Save cache to JSON file."""
    try:
        with open(CACHE_FILE, 'w') as f:
            json.dump(cache_data, f, indent=2)
    except Exception as e:
        console.print(f"[yellow]Warning: Could not save cache: {e}[/yellow]")


def get_cache_key(lat: float, lon: float) -> str:
    """Generate cache key from coordinates (rounded to 2 decimals = ~1km precision)."""
    return f"{lat:.2f},{lon:.2f}"


def get_cached_result(lat: float, lon: float, cache: Dict, start: date, end: date) -> Optional[Dict]:
    """The saved comparison for this place, if it covers exactly start..end.

    Entries saved by older versions (without results per days ahead) never match, so they're ignored.
    """
    hit = cache.get(get_cache_key(lat, lon))
    if hit and "by_days_ahead" in hit and (hit.get("start"), hit.get("end")) == (start.isoformat(), end.isoformat()):
        return hit
    return None


def cache_result(lat: float, lon: float, analysis: Dict, location_str: str) -> None:
    """Save a comparison for this place, replacing any older one."""
    cache = load_cache()
    cache[get_cache_key(lat, lon)] = {**analysis, "location_str": location_str}
    save_cache(cache)


def clear_cache() -> None:
    """Clear the cache file."""
    if CACHE_FILE.exists():
        CACHE_FILE.unlink()
        console.print("[green]✓ Cache cleared successfully[/green]")
    else:
        console.print("[yellow]No cache file found[/yellow]")


def show_cache() -> None:
    """Display saved comparisons."""
    saved = {key: data for key, data in load_cache().items() if "by_days_ahead" in data}

    if not saved:
        console.print("[yellow]Cache is empty[/yellow]")
        return

    table = Table(title="Saved Comparisons", box=box.ROUNDED)
    table.add_column("Location", style="cyan")
    table.add_column("Compared over", justify="right")
    for key, data in saved.items():
        table.add_row(data.get("location_str", key), f"{data['start']} to {data['end']}")

    console.print("\n", table, "\n")
    console.print(f"[dim]Cache file: {CACHE_FILE}[/dim]")
    console.print(f"[dim]A saved comparison is reused until {REFEREE_NAME} publishes newer records.[/dim]")


def get_json(url: str, params: Dict, what: str, timeout: int = 30) -> Optional[Dict]:
    """GET an Open-Meteo endpoint. On failure, log why and return None.

    Open-Meteo explains errors in a JSON "reason" (e.g. which model ID is invalid), so it's logged.
    """
    try:
        response = SESSION.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()
    except requests.HTTPError as e:
        try:
            reason = e.response.json().get("reason", "")
        except ValueError:
            reason = e.response.text[:200]
        log.warning("Open-Meteo HTTP %s fetching %s: %s", e.response.status_code, what, reason)
    except (requests.RequestException, ValueError) as e:
        log.warning("Fetching %s failed: %s", what, e)
    return None


# What's compared, and the hourly variable each measure comes from. Each measure gets its own
# winner: misses in °C, mm and km/h are never added together.
MEASURES = {"temp": "temperature_2m", "rain": "precipitation", "wind": "wind_speed_10m"}
MEASURE_NAMES = {"temp": "temperature", "rain": "rain", "wind": "wind"}
# Temperature and wind are compared hour by hour; rain as daily totals, the way forecasts show it
MISS_UNITS = {"temp": "°C, average per hour", "rain": "mm, average per day", "wind": "km/h, average per hour"}

# The referee: ERA5 weather records (ERA5-Land's finer grid where it has the variable). Global,
# but published days late; Open-Meteo's metadata says up to when.
REFEREE = "era5_seamless"
REFEREE_NAME = "ERA5"
ERA5_STATUS_URL = "https://archive-api.open-meteo.com/data/copernicus_era5/static/meta.json"
_era5_status: Dict = {}


def era5_last_day() -> Optional[date]:
    """The last full day (UTC) the ERA5 records cover, or None if Open-Meteo can't say.

    Remembered until Open-Meteo's next scheduled ERA5 update, which its metadata also gives.
    """
    if _era5_status and time.time() < _era5_status["recheck"]:
        return _era5_status["day"]

    meta = get_json(ERA5_STATUS_URL, {}, what="ERA5 data status", timeout=10)
    try:
        first_missing = datetime.fromtimestamp(meta["data_end_time"], timezone.utc)
        recheck = meta["last_run_availability_time"] + meta["update_interval_seconds"]
    except (TypeError, KeyError, ValueError, OverflowError, OSError):
        return None
    # data_end_time is the first hour without data, so the day before it is the last full one
    _era5_status.update(day=first_missing.date() - timedelta(days=1), recheck=recheck)
    return _era5_status["day"]


# Past forecasts come from Open-Meteo's Previous Runs API, which keeps what each model said up to
# 7 days before. 0 days ahead means the same day: the first hours of each model run.
PAST_FORECASTS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
MAX_DAYS_AHEAD = 7  # the furthest back the Previous Runs API keeps forecasts
DAYS_AHEAD = list(range(MAX_DAYS_AHEAD + 1))


def past_variable(variable: str, days_ahead: int) -> str:
    """The Previous Runs API's name for a variable as forecast `days_ahead` days earlier."""
    return variable if days_ahead == 0 else f"{variable}_previous_day{days_ahead}"


def fetch_past_forecasts(lat: float, lon: float, start_date: str, end_date: str,
                         models: List[str]) -> Optional[Dict]:
    """What each model forecast for a past date range, made 0 to 7 days ahead, in one request.

    With several models, Open-Meteo suffixes each variable with the model ID
    (temperature_2m_previous_day3_gfs_seamless); where a model has no data the values are nulls.
    """
    return get_json(PAST_FORECASTS_URL, {
        "latitude": lat,
        "longitude": lon,
        "start_date": start_date,
        "end_date": end_date,
        "hourly": ",".join(past_variable(variable, ahead) for variable in MEASURES.values() for ahead in DAYS_AHEAD),
        "models": ",".join(models),
    }, what="past forecasts")


def fetch_actual_weather(lat: float, lon: float, start_date: str, end_date: str) -> Optional[Dict]:
    """Fetch the ERA5 weather records for a past date range from the Historical Weather API.

    ERA5 is asked for by name: the API's default mixes in ECMWF IFS, one of the models being judged.
    """
    return get_json("https://archive-api.open-meteo.com/v1/archive", {
        "latitude": lat,
        "longitude": lon,
        "start_date": start_date,
        "end_date": end_date,
        "hourly": ",".join(MEASURES.values()),
        "models": REFEREE,
    }, what="ERA5 weather records")


def calculate_mae(forecasted: List, actual: List) -> Optional[float]:
    """Calculate Mean Absolute Error between forecasted and actual values."""
    if not forecasted or not actual:
        return None

    # Filter out None values
    pairs = [(f, a) for f, a in zip(forecasted, actual) if f is not None and a is not None]
    if not pairs:
        return None

    errors = [abs(f - a) for f, a in pairs]
    return mean(errors)


# WMO Weather interpretation codes with emoji indicators
WEATHER_CODES = {
    0: ("☀  ", "Clear sky"),
    1: ("🌤  ", "Mainly clear"),
    2: ("⛅ ", "Partly cloudy"),
    3: ("☁  ", "Overcast"),
    45: ("🌫  ", "Foggy"),
    48: ("🌫  ", "Rime fog"),
    51: ("💧 ", "Light drizzle"),
    53: ("💧 ", "Moderate drizzle"),
    55: ("💧 ", "Dense drizzle"),
    61: ("🌧  ", "Slight rain"),
    63: ("🌧  ", "Moderate rain"),
    65: ("🌧  ", "Heavy rain"),
    71: ("❄  ", "Slight snow"),
    73: ("❄  ", "Moderate snow"),
    75: ("❄  ", "Heavy snow"),
    77: ("🌨  ", "Snow grains"),
    80: ("🌦  ", "Slight showers"),
    81: ("🌦  ", "Moderate showers"),
    82: ("⛈  ", "Violent showers"),
    85: ("🌨  ", "Slight snow showers"),
    86: ("🌨  ", "Heavy snow showers"),
    95: ("⛈  ", "Thunderstorm"),
    96: ("⛈  ", "Thunderstorm with hail"),
    99: ("⛈  ", "Thunderstorm with heavy hail"),
}


def geocode_location(city_name: str, count: int = 5) -> Optional[List[Dict]]:
    """Geocode a city name to coordinates using Open-Meteo Geocoding API."""
    url = "https://geocoding-api.open-meteo.com/v1/search"
    params = {
        "name": city_name,
        "count": count,
        "language": "en",
        "format": "json"
    }

    data = get_json(url, params, what=f"places matching '{city_name}'", timeout=10)
    return None if data is None else data.get("results", [])


def select_location(locations: List[Dict]) -> Optional[Dict]:
    """Display location options and let user select one."""
    if not locations:
        console.print("[yellow]No locations found. Please try a different search.[/yellow]")
        return None

    # Create selection table
    table = Table(title="Found Locations - Select One", box=box.ROUNDED)
    table.add_column("#", style="cyan", justify="center", width=4)
    table.add_column("City", style="green", width=25)
    table.add_column("Country", style="yellow", width=20)
    table.add_column("Coordinates", style="white", width=25)

    for idx, loc in enumerate(locations, 1):
        city = loc.get("name", "Unknown")
        country = loc.get("country", "Unknown")
        admin1 = loc.get("admin1", "")
        lat = loc.get("latitude", 0)
        lon = loc.get("longitude", 0)

        # Add state/region if available
        location_str = f"{city}, {admin1}" if admin1 else city

        table.add_row(
            str(idx),
            location_str,
            country,
            f"{lat:.4f}, {lon:.4f}"
        )

    console.print("\n", table, "\n")

    # Get user selection
    while True:
        try:
            choice = typer.prompt("Enter number", type=int)
            if 1 <= choice <= len(locations):
                return locations[choice - 1]
            else:
                console.print(f"[red]Please enter a number between 1 and {len(locations)}[/red]")
        except (ValueError, typer.Abort):
            console.print("[yellow]Selection cancelled[/yellow]")
            return None


BLEND = "best_match"  # Open-Meteo's blend of its models, used where no single model won

# Forecast variables, and the measure whose winner supplies each one (None: always the blend).
# The weather icon follows the rain winner, so it agrees with the rain shown next to it.
DAILY_VARIABLES = {
    "weather_code": "rain",
    "temperature_2m_max": "temp",
    "temperature_2m_min": "temp",
    "precipitation_sum": "rain",
    "wind_speed_10m_max": "wind",
}
HOURLY_VARIABLES = {
    "weather_code": "rain",
    "temperature_2m": "temp",
    "precipitation": "rain",
    "relative_humidity_2m": None,
    "wind_speed_10m": "wind",
    "is_day": None,
}


def winners_for_day(analysis: Dict, day: int) -> Dict[str, Optional[str]]:
    """The winners to use for the forecast's day `day` (0 = today): those judged that many days ahead.

    Days beyond the furthest that can be judged use the furthest-ahead winners.
    """
    by_days_ahead = analysis["by_days_ahead"]
    return by_days_ahead[min(day, len(by_days_ahead) - 1)]["best"]


def forecast_models(analysis: Dict) -> List[str]:
    """The models to ask for: every winner once (Open-Meteo repeats keys for a repeated ID), plus the blend."""
    winners = [model for lead in analysis["by_days_ahead"] for model in lead["best"].values() if model]
    return list(dict.fromkeys([*winners, BLEND]))


def combine_forecast(block: Dict, variables: Dict[str, Optional[str]], analysis: Dict) -> Dict:
    """Take each value from its day's winner for that measure, and from the blend where there's none.

    `block` is Open-Meteo's multi-model "daily" or "hourly" section, keys suffixed with the model ID.
    A value's day is its date's position in the forecast (0 = today). Where the winner has no value
    (its forecast doesn't reach that far) the blend fills in.
    """
    times = block.get("time", [])
    dates = sorted({t[:10] for t in times})
    day_of = [dates.index(t[:10]) for t in times]
    combined = {"time": times}
    for variable, measure in variables.items():
        blend = block.get(f"{variable}_{BLEND}") or []
        values = []
        for i, day in enumerate(day_of):
            model = winners_for_day(analysis, day).get(measure) or BLEND
            own = block.get(f"{variable}_{model}") or []
            value = own[i] if i < len(own) else None
            values.append(value if value is not None else (blend[i] if i < len(blend) else None))
        combined[variable] = values
    return combined


def fetch_forecast(lat: float, lon: float, analysis: Dict, forecast_type: str = "daily",
                   duration: int = 7, whole_days: bool = False) -> Optional[Dict]:
    """Fetch a forecast with each day's values from the models that won that many days ahead.

    Args:
        lat: Latitude
        lon: Longitude
        analysis: What analyze_model_accuracy returned
        forecast_type: "daily" or "hourly"
        duration: Number of days (for daily) or hours (for hourly)
        whole_days: For hourly, count `duration` in days from today instead of hours from now
    """
    variables = DAILY_VARIABLES if forecast_type == "daily" else HOURLY_VARIABLES
    in_days = forecast_type == "daily" or whole_days
    params = {
        "latitude": lat,
        "longitude": lon,
        forecast_type: ",".join(variables),
        "forecast_days" if in_days else "forecast_hours": duration,
        "timezone": "auto",
        "models": ",".join(forecast_models(analysis)),
    }

    data = get_json("https://api.open-meteo.com/v1/forecast", params, what="forecast")
    if data is None or forecast_type not in data:
        return None
    return {**data, forecast_type: combine_forecast(data[forecast_type], variables, analysis)}


def display_forecast(forecast_data: Dict, model_name: str, location_str: str,
                     forecast_type: str = "daily", duration: int = 7) -> None:
    """Display weather forecast in a beautiful Rich table."""
    if forecast_type == "daily":
        display_daily_forecast(forecast_data, model_name, location_str, duration)
    else:
        display_hourly_forecast(forecast_data, model_name, location_str, duration)


def display_daily_forecast(forecast_data: Dict, model_name: str, location_str: str, days: int) -> None:
    """Display daily weather forecast."""
    if not forecast_data or "daily" not in forecast_data:
        console.print("[yellow]No forecast data available.[/yellow]")
        return

    daily = forecast_data["daily"]
    dates = daily.get("time", [])
    weather_codes = daily.get("weather_code", [])
    temp_max = daily.get("temperature_2m_max", [])
    temp_min = daily.get("temperature_2m_min", [])
    precipitation = daily.get("precipitation_sum", [])
    wind_speed = daily.get("wind_speed_10m_max", [])

    # Create forecast panel
    console.print()
    forecast_panel = Panel(
        f"[bold cyan]{location_str}[/bold cyan]\n"
        f"Using: [bold green]{model_name}[/bold green]",
        title=f"📍 {days}-Day Weather Forecast",
        border_style="cyan",
        box=box.DOUBLE
    )
    console.print(forecast_panel)

    # Create forecast table
    table = Table(box=box.ROUNDED, show_header=True, header_style="bold magenta")
    table.add_column("Date", style="cyan", width=12)
    table.add_column("Weather", style="white", width=25)
    table.add_column("Temp (°C)", justify="center", width=12)
    table.add_column("Rain (mm)", justify="right", width=11)
    table.add_column("Wind", justify="right", width=15)

    for i in range(len(dates)):
        date = dates[i]
        code = weather_codes[i] if i < len(weather_codes) else 0
        t_max = temp_max[i] if i < len(temp_max) else None
        t_min = temp_min[i] if i < len(temp_min) else None
        precip = precipitation[i] if i < len(precipitation) else 0
        wind = wind_speed[i] if i < len(wind_speed) else 0

        # Get weather indicator and description
        indicator, description = WEATHER_CODES.get(code, ("❓ ", "Unknown"))

        # Color code temperatures
        if t_max is not None and t_min is not None:
            if t_max >= 30:
                temp_color = "red"
            elif t_max >= 20:
                temp_color = "yellow"
            elif t_max >= 10:
                temp_color = "white"
            else:
                temp_color = "cyan"
            temp_str = f"[{temp_color}]{t_min:.0f}° - {t_max:.0f}°[/{temp_color}]"
        else:
            temp_str = "—"

        # Color code precipitation
        if precip > 10:
            precip_color = "blue"
        elif precip > 0:
            precip_color = "cyan"
        else:
            precip_color = "white"
        precip_str = f"[{precip_color}]{precip:.1f}[/{precip_color}]"

        # Color code wind speed
        if wind >= 60:
            wind_color = "red"
        elif wind >= 40:
            wind_color = "orange1"
        elif wind >= 20:
            wind_color = "yellow"
        else:
            wind_color = "green"
        wind_str = f"[{wind_color}]{wind:.0f} km/h[/{wind_color}]"

        table.add_row(
            date,
            f"{indicator} {description}",
            temp_str,
            precip_str,
            wind_str
        )

    console.print("\n", table)


def display_hourly_forecast(forecast_data: Dict, model_name: str, location_str: str, hours: int) -> None:
    """Display hourly weather forecast."""
    if not forecast_data or "hourly" not in forecast_data:
        console.print("[yellow]No forecast data available.[/yellow]")
        return

    hourly = forecast_data["hourly"]
    times = hourly.get("time", [])
    weather_codes = hourly.get("weather_code", [])
    temperatures = hourly.get("temperature_2m", [])
    precipitation = hourly.get("precipitation", [])
    humidity = hourly.get("relative_humidity_2m", [])
    wind_speed = hourly.get("wind_speed_10m", [])

    # Create forecast panel
    console.print()
    forecast_panel = Panel(
        f"[bold cyan]{location_str}[/bold cyan]\n"
        f"Using: [bold green]{model_name}[/bold green]",
        title=f"📍 {hours}-Hour Weather Forecast",
        border_style="cyan",
        box=box.DOUBLE
    )
    console.print(forecast_panel)

    # Create forecast table (show up to requested hours)
    table = Table(box=box.ROUNDED, show_header=True, header_style="bold magenta")
    table.add_column("Date & Time", style="cyan", width=18)
    table.add_column("Weather", style="white", width=25)
    table.add_column("Temp", justify="center", width=8)
    table.add_column("Rain(mm)", justify="right", width=10)
    table.add_column("Humidity", justify="right", width=10)
    table.add_column("Wind", justify="right", width=12)

    # Limit to requested hours
    display_count = min(hours, len(times))

    for i in range(display_count):
        # Parse datetime
        time_str = times[i]
        try:
            dt = datetime.fromisoformat(time_str.replace('Z', '+00:00'))
            # Format as "Oct 08 10:00"
            formatted_time = dt.strftime("%b %d %H:%M")
        except:
            formatted_time = time_str

        code = weather_codes[i] if i < len(weather_codes) else 0
        temp = temperatures[i] if i < len(temperatures) else None
        precip = precipitation[i] if i < len(precipitation) else 0
        humid = humidity[i] if i < len(humidity) else None
        wind = wind_speed[i] if i < len(wind_speed) else 0

        # Get weather indicator and description
        indicator, description = WEATHER_CODES.get(code, ("❓ ", "Unknown"))

        # Color code temperature
        if temp is not None:
            if temp >= 30:
                temp_color = "red"
            elif temp >= 20:
                temp_color = "yellow"
            elif temp >= 10:
                temp_color = "white"
            else:
                temp_color = "cyan"
            temp_str = f"[{temp_color}]{temp:.0f}°C[/{temp_color}]"
        else:
            temp_str = "—"

        # Color code precipitation
        if precip > 5:
            precip_color = "blue"
        elif precip > 0:
            precip_color = "cyan"
        else:
            precip_color = "white"
        precip_str = f"[{precip_color}]{precip:.1f}[/{precip_color}]"

        # Color code humidity
        if humid is not None:
            if humid >= 80:
                humid_color = "blue"
            elif humid >= 60:
                humid_color = "white"
            else:
                humid_color = "yellow"
            humid_str = f"[{humid_color}]{humid:.0f}%[/{humid_color}]"
        else:
            humid_str = "—"

        # Color code wind speed
        if wind >= 60:
            wind_color = "red"
        elif wind >= 40:
            wind_color = "orange1"
        elif wind >= 20:
            wind_color = "yellow"
        else:
            wind_color = "green"
        wind_str = f"[{wind_color}]{wind:.0f} km/h[/{wind_color}]"

        table.add_row(
            formatted_time,
            f"{indicator} {description}",
            temp_str,
            precip_str,
            humid_str,
            wind_str
        )

    console.print("\n", table)


# Models to test (Open-Meteo model ID -> display name)
# Global models work everywhere, regional models have specific coverage areas
MODELS = {
    # Global Models
    "ecmwf_ifs025": "ECMWF IFS",  # ecmwf_ifs04 was retired; Open-Meteo returns it as all nulls
    "gfs_seamless": "NOAA GFS",
    "icon_seamless": "DWD ICON Global",
    "gem_seamless": "GEM Canada",
    "jma_seamless": "JMA Japan",
    "meteofrance_seamless": "Météo-France",
    "cma_grapes_global": "CMA GRAPES China",
    "ukmo_seamless": "UK Met Office",
    "arpege_seamless": "ARPEGE",
    # bom_access_global left out: the historical API has no data for it anywhere

    # Regional High-Resolution Models (nulls outside their area, so they drop out of the ranking)
    "icon_eu": "ICON Europe (7km)",           # Europe only
    "icon_d2": "ICON D2 (2km)",               # Central Europe only
    "arome_seamless": "AROME France (2.5km)", # France
    "ncep_hrrr_conus": "HRRR US (3km)",       # US only
    "ncep_nam_conus": "NAM US (3km)",         # US only
}
# Every ID must be valid: one unknown ID makes Open-Meteo reject the whole batched request.


def analyze_model_accuracy(lat: float, lon: float, days: int = 7, quiet: bool = False) -> Optional[Dict]:
    """Compare every model's past forecasts with the ERA5 records for the latest `days` days ERA5 covers.

    Each "days ahead" (0 = forecasts for the same day, up to MAX_DAYS_AHEAD) is judged on its own:
    the best model 3 days ahead needn't be the best on the day.

    Costs three Open-Meteo requests: ERA5's data status (remembered between calls), then, in
    parallel, the records and all models' past forecasts for that period. Returns None if any of
    them is unavailable, else
        {"start", "end": the period compared (ISO dates, UTC days),
         "by_days_ahead": [{"days_ahead": 0, "models": [...], "best": {...}}, ... one per days ahead]}
    with "models" as [{"id", "name", "also": models with identical forecasts, "temp", "rain", "wind"}],
    each measure being that model's average miss (see MISS_UNITS, None if it didn't take part), and
    "best" as {measure: the winning model's ID, or None when there's no single winner}.

    quiet=True suppresses the terminal output (for use from the API).
    """
    out = Console(quiet=True) if quiet else console
    end = era5_last_day()
    if end is None:
        return None
    start = end - timedelta(days=days - 1)

    out.print(f"\n[bold cyan]Analyzing weather models for location ({lat}, {lon})[/bold cyan]")
    out.print(f"Comparing {len(MODELS)} models' forecasts, made up to {MAX_DAYS_AHEAD} days ahead, "
              f"with the {REFEREE_NAME} records for {start} to {end}\n")

    with out.status("[cyan]Fetching past forecasts and weather records..."), ThreadPoolExecutor(2) as pool:
        actual_job = pool.submit(fetch_actual_weather, lat, lon, start.isoformat(), end.isoformat())
        forecast_job = pool.submit(fetch_past_forecasts, lat, lon, start.isoformat(), end.isoformat(), list(MODELS))
        actual, forecast = actual_job.result(), forecast_job.result()
    if not actual or not forecast:
        return None

    observed = actual.get("hourly", {})
    predicted = forecast.get("hourly", {})
    times = observed.get("time", [])
    by_days_ahead = []
    for ahead in DAYS_AHEAD:
        forecasts = merge_identical(model_forecasts(predicted, ahead, observed))
        misses = score(forecasts, observed, times)
        models = [{"id": model, "name": MODELS[model], "also": also, **misses[model]}
                  for model, (_, also) in forecasts.items()]
        by_days_ahead.append({"days_ahead": ahead, "models": models, "best": pick_winners(models)})
    return {"start": start.isoformat(), "end": end.isoformat(), "by_days_ahead": by_days_ahead}


def has_results(analysis: Optional[Dict]) -> bool:
    """Whether a comparison judged any model at all."""
    return bool(analysis) and any(lead["models"] for lead in analysis["by_days_ahead"])


def model_forecasts(predicted: Dict, days_ahead: int, observed: Dict) -> Dict[str, Dict[str, Optional[List]]]:
    """Each model's hourly values per measure, as forecast `days_ahead` days earlier.

    A model takes part in a measure only if it has a value for every hour the ERA5 records have,
    so every model is judged on exactly the same hours; None marks a measure it sits out. Models
    sitting out every measure (regional models outside their area) are left out.
    """
    forecasts = {}
    for model in MODELS:
        series = {}
        for measure, variable in MEASURES.items():
            actual = observed.get(variable) or []
            values = predicted.get(f"{past_variable(variable, days_ahead)}_{model}")
            complete = (bool(values) and len(values) == len(actual)
                        and any(a is not None for a in actual)
                        and all(v is not None for v, a in zip(values, actual) if a is not None))
            series[measure] = values if complete else None
        if any(series.values()):
            forecasts[model] = series
    return forecasts


def merge_identical(forecasts: Dict[str, Dict]) -> Dict[str, tuple]:
    """One entry per distinct forecast, as {model: (its values per measure, names of its copies)}.

    Outside their home areas some models are copies of another (Météo-France's is ARPEGE there),
    so they'd be listed and judged twice. The first in MODELS keeps the entry.
    """
    merged: Dict[str, tuple] = {}
    first_with: Dict[tuple, str] = {}
    for model, series in forecasts.items():
        key = tuple(tuple(series[measure]) if series[measure] else None for measure in MEASURES)
        if key in first_with:
            merged[first_with[key]][1].append(MODELS[model])
        else:
            first_with[key] = model
            merged[model] = (series, [])
    return merged


def score(forecasts: Dict[str, tuple], observed: Dict, times: List[str]) -> Dict[str, Dict[str, Optional[float]]]:
    """Each model's average miss per measure, over every hour the ERA5 records have.

    Rain is compared as daily totals, over the days ERA5 has every hour of.
    """
    day_hours: Dict[str, List[int]] = {}
    for i, hour in enumerate(times):
        day_hours.setdefault(hour[:10], []).append(i)

    misses = {model: {measure: None for measure in MEASURES} for model in forecasts}
    for measure, variable in MEASURES.items():
        actual = observed.get(variable) or []
        if len(actual) != len(times):
            continue
        recorded = [i for i in range(len(times)) if actual[i] is not None]

        if measure == "rain":
            full_days = [hours for hours in day_hours.values() if all(actual[i] is not None for i in hours)]

            def compared(values):
                return ([sum(values[i] for i in hours) for hours in full_days],
                        [sum(actual[i] for i in hours) for hours in full_days])
        else:
            def compared(values):
                return [values[i] for i in recorded], [actual[i] for i in recorded]

        for model, (series, _) in forecasts.items():
            if series[measure]:
                misses[model][measure] = calculate_mae(*compared(series[measure]))
    return misses


def pick_winners(models: List[Dict]) -> Dict[str, Optional[str]]:
    """The model with the smallest average miss, for each measure on its own.

    None when nobody forecast that measure, or when several share the smallest miss (a tie):
    the forecast then uses the blend rather than letting list order decide.
    """
    best = {}
    for measure in MEASURES:
        scored = [(model[measure], model["id"]) for model in models if model[measure] is not None]
        lowest = min((miss for miss, _ in scored), default=None)
        winners = [model_id for miss, model_id in scored if miss == lowest]
        best[measure] = winners[0] if len(winners) == 1 else None
    return best


def winner_name(lead: Dict, measure: str) -> str:
    """A measure's winner at one days-ahead, by name, or why the blend is used instead."""
    model_id = lead["best"].get(measure)
    if model_id:
        return next((m["name"] for m in lead["models"] if m["id"] == model_id), model_id)
    if any(m.get(measure) is not None for m in lead["models"]):
        return "tie, so the blend"
    return "no data, so the blend"


def days_ahead_label(days_ahead: int) -> str:
    return "Same day" if days_ahead == 0 else f"{days_ahead} day{'s' if days_ahead > 1 else ''} ahead"


def display_scores(lead: Dict) -> None:
    """Every model's average miss at one days-ahead, the smallest in each column highlighted."""
    models = lead["models"]
    table = Table(title=f"{days_ahead_label(lead['days_ahead'])}: average miss (lower is better)",
                  box=box.ROUNDED, show_header=True, header_style="bold magenta")
    table.add_column("Model", style="white")
    for measure in MEASURES:
        table.add_column(f"{MEASURE_NAMES[measure].capitalize()} ({MISS_UNITS[measure]})", justify="right")

    lowest = {measure: min((m[measure] for m in models if m[measure] is not None), default=None)
              for measure in MEASURES}
    for m in models:
        name = m["name"] + (f" [dim](same as {', '.join(m['also'])} here)[/dim]" if m["also"] else "")
        cells = []
        for measure in MEASURES:
            miss = m[measure]
            if miss is None:
                cells.append("—")
            elif miss == lowest[measure]:
                cells.append(f"[bold green]{miss:.2f}[/bold green]")
            else:
                cells.append(f"{miss:.2f}")
        table.add_row(name, *cells)
    console.print(table)


def display_results(analysis: Dict, all_scores: bool = False) -> None:
    """Show the winner per measure for each days-ahead; with all_scores, every model's misses too."""
    console.print()
    if not has_results(analysis):
        console.print("[yellow]No model data available for this location.[/yellow]")
        return

    console.print(f"[bold]Compared past forecasts with the {REFEREE_NAME} records for "
                  f"{analysis['start']} to {analysis['end']}.[/bold]\n")
    if all_scores:
        for lead in analysis["by_days_ahead"]:
            if lead["models"]:
                display_scores(lead)

    table = Table(title="🏆 Best model for each measure, by how far ahead the forecast was made",
                  box=box.DOUBLE, border_style="green", header_style="bold green")
    table.add_column("Forecast made")
    table.add_column("Models judged", justify="right")
    for measure in MEASURES:
        table.add_column(MEASURE_NAMES[measure].capitalize())
    for lead in analysis["by_days_ahead"]:
        table.add_row(days_ahead_label(lead["days_ahead"]), str(len(lead["models"])),
                      *(winner_name(lead, measure) for measure in MEASURES))
    console.print(table)
    if not all_scores:
        console.print("[dim]Add --all-scores to see every model's misses.[/dim]")


@app.command()
def main(
    city: Optional[str] = typer.Option(None, "--city", "-c", help="City name to search for"),
    latitude: Optional[float] = typer.Option(None, "--lat", "-l", help="Latitude of the location"),
    longitude: Optional[float] = typer.Option(None, "--lon", "-g", help="Longitude of the location"),
    days: int = typer.Option(7, "--days", "-d", help="Number of days to analyze (1-14)", min=1, max=14),
    forecast_type: Optional[str] = typer.Option(None, "--forecast-type", "-ft", help="Forecast type: daily or hourly"),
    forecast_days: Optional[int] = typer.Option(None, "--forecast-days", "-fd", help="Days for daily forecast (3, 7, 14)", min=3, max=14),
    forecast_hours: Optional[int] = typer.Option(None, "--forecast-hours", "-fh", help="Hours for hourly forecast (24, 48, 72, 120)", min=24, max=120),
    all_scores: bool = typer.Option(False, "--all-scores", help="Show every model's misses for each days-ahead"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Force re-analysis, ignore cache"),
    show_cache_flag: bool = typer.Option(False, "--show-cache", help="Display cached results and exit"),
    clear_cache_flag: bool = typer.Option(False, "--clear-cache", help="Clear cache and exit"),
):
    """
    Find the most accurate weather forecast models for your location.

    Compares what each weather model forecast, the same day and up to 7 days ahead, for the
    latest days the ERA5 weather records cover. Finds the best model for temperature, for rain
    and for wind, each on its own, for each of those days ahead. Then shows a forecast where
    each day's values come from the models that were best that many days ahead.

    Saves each comparison, and reuses it until ERA5 publishes newer records.
    """
    # Show warnings (e.g. rate limiting) in the terminal UI
    logging.basicConfig(level=logging.WARNING, format="%(message)s",
                        handlers=[RichHandler(console=console, show_time=False, show_path=False)])

    # Handle cache management commands first
    if show_cache_flag:
        show_cache()
        return

    if clear_cache_flag:
        clear_cache()
        return
    # Display header
    header = Panel(
        "[bold cyan]Weather Model Accuracy Finder[/bold cyan]\n\n"
        f"Finds which of {len(MODELS)} weather models forecasts temperature, rain and wind best where you are,\n"
        f"judged against the {REFEREE_NAME} weather records",
        box=box.DOUBLE,
        border_style="cyan"
    )
    console.print(header)

    location_str = None

    # Handle city search if provided
    if city:
        console.print(f"\n[cyan]Searching for: {city}...[/cyan]")
        locations = geocode_location(city)

        if not locations:
            console.print(f"[red]No locations found for '{city}'. Please try again.[/red]")
            raise typer.Exit(code=1)

        selected = select_location(locations)
        if not selected:
            console.print("[yellow]No location selected. Exiting.[/yellow]")
            raise typer.Exit(code=1)

        latitude = selected.get("latitude")
        longitude = selected.get("longitude")
        city_name = selected.get("name", "Unknown")
        country = selected.get("country", "")
        admin1 = selected.get("admin1", "")

        # Build location string
        if admin1:
            location_str = f"{city_name}, {admin1}, {country}"
        else:
            location_str = f"{city_name}, {country}"

        console.print(f"\n[green]Selected: {location_str}[/green]")
        console.print(f"[dim]Coordinates: {latitude:.4f}, {longitude:.4f}[/dim]\n")

    # Get location if not provided - prioritize city search in interactive mode
    if latitude is None or longitude is None:
        # First, try to get city name
        if city is None:
            console.print("\n[yellow]Enter your location:[/yellow]")
            city_input = typer.prompt("City name (or press Enter to use coordinates)", default="", show_default=False)

            if city_input.strip():
                # User provided city name, search for it
                console.print(f"\n[cyan]Searching for: {city_input}...[/cyan]")
                locations = geocode_location(city_input)

                if locations:
                    selected = select_location(locations)
                    if selected:
                        latitude = selected.get("latitude")
                        longitude = selected.get("longitude")
                        city_name = selected.get("name", "Unknown")
                        country = selected.get("country", "")
                        admin1 = selected.get("admin1", "")

                        # Build location string
                        if admin1:
                            location_str = f"{city_name}, {admin1}, {country}"
                        else:
                            location_str = f"{city_name}, {country}"

                        console.print(f"\n[green]Selected: {location_str}[/green]")
                        console.print(f"[dim]Coordinates: {latitude:.4f}, {longitude:.4f}[/dim]\n")
                else:
                    console.print(f"[yellow]No locations found for '{city_input}'.[/yellow]")

        # Fall back to coordinates if still not provided
        if latitude is None or longitude is None:
            console.print("\n[yellow]Enter your location coordinates:[/yellow]")
            console.print("(Find yours at https://www.latlong.net/)\n")

            if latitude is None:
                latitude = typer.prompt("Latitude", type=float)
            if longitude is None:
                longitude = typer.prompt("Longitude", type=float)

    # Validate coordinates
    if not (-90 <= latitude <= 90):
        console.print("[red]Error: Latitude must be between -90 and 90[/red]")
        raise typer.Exit(code=1)
    if not (-180 <= longitude <= 180):
        console.print("[red]Error: Longitude must be between -180 and 180[/red]")
        raise typer.Exit(code=1)

    # Default location string if not set
    if not location_str:
        location_str = f"Lat {latitude:.4f}, Lon {longitude:.4f}"

    # Prompt for forecast preferences if not provided
    if forecast_type is None:
        console.print("\n[yellow]Forecast preferences:[/yellow]")
        forecast_type_input = typer.prompt("Forecast type (daily/hourly)", default="daily", show_default=True)
        forecast_type = forecast_type_input.lower()

    # Validate forecast type
    if forecast_type not in ["daily", "hourly"]:
        console.print("[red]Error: forecast-type must be 'daily' or 'hourly'[/red]")
        raise typer.Exit(code=1)

    # Prompt for duration if not provided
    if forecast_type == "daily" and forecast_days is None:
        forecast_days = typer.prompt("Number of days to forecast", default=7, type=int, show_default=True)
        # Validate range
        if not (3 <= forecast_days <= 14):
            console.print("[red]Error: Days must be between 3 and 14[/red]")
            raise typer.Exit(code=1)
    elif forecast_type == "hourly" and forecast_hours is None:
        forecast_hours = typer.prompt("Number of hours to forecast", default=48, type=int, show_default=True)
        # Validate range
        if not (24 <= forecast_hours <= 120):
            console.print("[red]Error: Hours must be between 24 and 120[/red]")
            raise typer.Exit(code=1)

    # Set defaults if still None
    if forecast_days is None:
        forecast_days = 7
    if forecast_hours is None:
        forecast_hours = 48

    # Determine forecast duration
    forecast_duration = forecast_days if forecast_type == "daily" else forecast_hours

    try:
        # Reuse the saved comparison when it covers the latest ERA5 days (unless --no-cache)
        analysis = None
        end = era5_last_day()
        if end is None:
            console.print(f"\n[yellow]Couldn't find out how recent the {REFEREE_NAME} records are. "
                          "Please try again later.[/yellow]")
            raise typer.Exit(code=1)
        if not no_cache:
            analysis = get_cached_result(latitude, longitude, load_cache(), end - timedelta(days=days - 1), end)
            if analysis:
                console.print(f"\n[green]✓ Using the saved comparison for {analysis['start']} to {analysis['end']}[/green]")
                console.print("[dim]  Use --no-cache to compare again[/dim]")

        if analysis is None:
            analysis = analyze_model_accuracy(latitude, longitude, days=days)
            if not has_results(analysis):
                console.print("\n[yellow]No data available to analyze. Please try again later.[/yellow]")
                return
            cache_result(latitude, longitude, analysis, location_str)

        display_results(analysis, all_scores=all_scores)
    except KeyboardInterrupt:
        console.print("\n\n[yellow]Analysis interrupted by user.[/yellow]")
        raise typer.Exit()
    except typer.Exit:
        raise
    except Exception as e:
        console.print(f"\n[red]An error occurred during analysis: {e}[/red]")
        raise typer.Exit(code=1)

    # Forecast with each day's values from the models that won that many days ahead
    try:
        console.print(f"\n[cyan]Fetching {forecast_type} forecast from the best models...[/cyan]")
        forecast_data = fetch_forecast(latitude, longitude, analysis,
                                       forecast_type=forecast_type, duration=forecast_duration)

        if forecast_data:
            display_forecast(forecast_data, "each day from the models most accurate that many days ahead (table above)",
                             location_str,
                             forecast_type=forecast_type, duration=forecast_duration)
        else:
            console.print("[yellow]Could not fetch forecast data.[/yellow]")
    except Exception as e:
        console.print(f"[red]Error fetching forecast: {e}[/red]")


if __name__ == "__main__":
    app()
