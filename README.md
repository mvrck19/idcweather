# Weather Model Accuracy Finder

A Python tool that finds which weather model has forecast temperature, rain and wind best at your location, judged separately for forecasts made the same day and 1 to 7 days ahead. It then gives you a forecast where each day comes from the models that were best that many days ahead.

## ✨ Features

- 🔍 **City Search** - Just type a city name, no coordinates needed
- 📊 **14 Weather Models** - Compares global models (ECMWF, GFS, ICON, etc.) + regional high-res models
- ⚖️ **Fair referee** - Judged against the [ERA5](https://open-meteo.com/en/docs/historical-weather-api) weather records, not against one of the models being judged
- 🎯 **A winner per measure** - Separate winners for temperature, rain and wind; misses in °C, mm and km/h are never added together
- 📅 **A winner per days ahead** - The best model for tomorrow needn't be the best for next week, so each is judged on forecasts made that far ahead
- 🌤️ **Smart Forecast** - Daily (3-14 days) OR hourly (24-120 hours) forecasts
- 💾 **Caching** - Reuses a comparison until ERA5 publishes newer records
- 🎨 **Beautiful CLI** - Rich terminal UI with colors and emoji weather icons
- ⚡ **Tested** - Unit, API and browser tests

## Concept

Different weather models perform differently across regions. This tool:
1. Takes your location (city name or coordinates)
2. Finds the latest days the ERA5 weather records cover (ERA5 is published a few days late; Open-Meteo's metadata says up to when)
3. Fetches the ERA5 records for those days, and what every model forecast for them the same day and 1 to 7 days before (two requests; the past forecasts come from Open-Meteo's [Previous Runs API](https://open-meteo.com/en/docs/previous-runs-api))
4. For each of those days ahead, works out each model's average miss: temperature and wind per hour, rain per day (as forecasts show it). A model takes part only if it forecast every hour ERA5 has, so all are judged on the same hours; models that don't forecast that far ahead sit out
5. Picks the model with the smallest miss for each measure and each days ahead on its own. A tie means no winner, so that measure comes from Open-Meteo's blend
6. Lists models whose forecasts are identical once (outside France, Météo-France's forecast is ARPEGE's)
7. Shows a forecast where today comes from the same-day winners, tomorrow from the 1-day-ahead winners, and so on (days past 7 use the 7-days-ahead winners)

Why days ahead matter: "the same day" forecasts are stitched from the first few hours of each model run, when every model knows the current weather and they're all close. Models really differ further ahead, which is what a 7-day forecast needs.

Why ERA5 and not Open-Meteo's default historical data: for recent days that default is ECMWF IFS's own output, so ECMWF would be graded against itself. ERA5 covers the whole globe.

## Installation

No API key or account needed — it uses [Open-Meteo](https://open-meteo.com/)'s free, unauthenticated APIs.

### Install directly (recommended)

Use [pipx](https://pypa.github.io/pipx/) — it installs the tool in its own isolated environment and automatically makes sure the command ends up on your `PATH`, on Windows, macOS, and Linux alike:

```bash
pipx install git+https://github.com/mvrck19/idcweather
```

Don't have `pipx`? `python -m pip install --user pipx && pipx ensurepath`, then re-run the command above (open a new terminal afterward so the PATH change takes effect).

```bash
weather-model-accuracy --city "London"
```

### Alternative: plain pip

```bash
pip install git+https://github.com/mvrck19/idcweather
```

With plain `pip`, the `weather-model-accuracy` command may not be on your `PATH` afterward — this is general `pip`/Windows behavior (a user-site install's Scripts folder isn't on `PATH` by default), not specific to this tool. If the command isn't found after installing this way, use `pipx` above instead, or add your Python user Scripts/bin directory to `PATH` manually.

### Run from source (for development)

```bash
git clone https://github.com/mvrck19/idcweather
cd idcweather
pip install -r requirements.txt
python weather_model_accuracy.py --city "London"
```

## Usage

The examples below use `python weather_model_accuracy.py`, matching a from-source setup. If you installed via `pip install git+...`, use `weather-model-accuracy` instead — both forms take identical arguments.

### 🆕 Search by City Name (Easiest!)

```bash
# Search for a city - tool will show options to select from
python weather_model_accuracy.py --city "London"
python weather_model_accuracy.py -c "New York"
```

The tool will:
1. Find all matching locations
2. Show you a table to pick from (e.g., London UK vs London Canada)
3. Auto-fill coordinates from your selection

### Specify Coordinates Directly

```bash
# Use exact coordinates
python weather_model_accuracy.py --lat 40.7128 --lon -74.0060

# Customize analysis period (1-14 days)
python weather_model_accuracy.py --lat 40.7128 --lon -74.0060 --days 14

# Short flags
python weather_model_accuracy.py -l 40.7128 -g -74.0060 -d 7
```

### Interactive Mode

```bash
# Run without arguments to be prompted
python weather_model_accuracy.py
```

You'll be prompted to enter coordinates manually. Find yours at [latlong.net](https://www.latlong.net/).

### Get Help

```bash
python weather_model_accuracy.py --help
```

### 🆕 Forecast Type & Duration

Choose between **daily** or **hourly** forecasts:

```bash
# Daily forecast (default: 7 days, range: 3-14)
python weather_model_accuracy.py -c "Tokyo" --forecast-type daily --forecast-days 3

# Hourly forecast (default: 48 hours, range: 24-120)
python weather_model_accuracy.py -c "Paris" --forecast-type hourly --forecast-hours 72

# Short flags
python weather_model_accuracy.py -c "Berlin" -ft hourly -fh 48
```

### 💾 Caching (Faster Repeated Runs)

The tool **automatically saves** each comparison, and reuses it until ERA5 publishes newer records:

```bash
# First run: compares all 14 models (about a second)
python weather_model_accuracy.py -c "London"

# Later runs, until ERA5 adds another day: reuses the saved comparison (instant!)
python weather_model_accuracy.py -c "London"
# → ✓ Using the saved comparison for 2026-11-16 to 2026-11-22

# Force re-analysis (ignore cache)
python weather_model_accuracy.py -c "London" --no-cache

# View all cached results
python weather_model_accuracy.py --show-cache

# Clear the cache
python weather_model_accuracy.py --clear-cache
```

**Cache benefits:**
- ⚡ Instant results for repeated locations
- 🌍 Remembers the best models per city
- 📅 Replaced as soon as ERA5 has newer records (comparisons saved by older versions are ignored)
- 💽 Stored in `~/.weather_model_cache.json`

## Web API

The same analysis over HTTP, for the website or any other project:

```bash
pip install ".[api]"
uvicorn weather_api:app --reload
# GET http://localhost:8000/best-model?lat=51.51&lon=-0.13   (interactive docs at /docs)
```

The answer names the period compared and the referee, then for each days ahead (0 = the same day, up to 7) every model's average miss per measure and the winner per measure:

```json
{
  "start": "2026-11-16", "end": "2026-11-22", "referee": "ERA5",
  "units": {"temp": "°C, average per hour", "rain": "mm, average per day", "wind": "km/h, average per hour"},
  "by_days_ahead": [
    {"days_ahead": 0,
     "models": [{"id": "gem_seamless", "name": "GEM Canada", "also": [], "temp": 1.08, "rain": 0.0, "wind": 3.23}, "..."],
     "best": {"temp": "gem_seamless", "rain": null, "wind": "gfs_seamless"}},
    "... one entry per days ahead, up to 7"
  ],
  "cached": false
}
```

`null` in `best` means no single winner (a tie), so that measure comes from the blend. A comparison is kept until ERA5 publishes another day.

`GET /hourly-forecast?lat=51.51&lon=-0.13&forecast_days=7` gives the coming days hour by hour, built from those winners: each day's temperature, rain (with the weather code) and wind come from the models judged best that many days ahead, humidity and day/night from the blend. It also returns the place's time zone, which models supplied each day (`by_day`) and the period they were judged on. The running site ([running_hours_web](https://github.com/mvrck19/running_hours_web)) uses it.

`GET /calendar.ics?name=Athens&lat=37.98&lon=23.73&e=20261202T080000Z/20261202T120000Z/10/11/13` is a calendar file with the running site's good times (one `e` per time: start and end in UTC, heat-stress low and high in °C, strongest wind in km/h; `download=1` sends it as a file to save). Safari on iPhone only offers "Add to Calendar" for a calendar file from an https address, so the running site links here. It's built from those structured values only, so it can't serve arbitrary calendar content.

**Privacy:** the API keeps nothing about visitors. On the server it runs without access logs, so coordinates are never stored with an IP address.

Or as a container: `docker build -t idcweather-api . && docker run -p 8000:8000 idcweather-api`.
CI builds, smoke-tests and publishes the image to `ghcr.io/mvrck19/idcweather-api` on every push to `master`.

## Server

https://weather.panoulis.dev (the page and the API), https://run.panoulis.dev (the running site, [running_hours_web](https://github.com/mvrck19/running_hours_web)), https://bright.panoulis.dev (the DDCBright site, [ddcbright](https://github.com/mvrck19/ddcbright) `docs/`) and https://panoulis.dev (the home page, [coming-soon](https://github.com/mvrck19/coming-soon)) run on the same AWS Lightsail server as the jobs board (instance `debian`, eu-central-1), behind Caddy. Deploy all of them from this folder, after `aws login`:

    powershell -ExecutionPolicy Bypass -File deploy\lightsail\deploy.ps1

It checks that every address points to the server, uploads the API and the three sites, and checks each address. On the server ([deploy/lightsail/setup.sh](deploy/lightsail/setup.sh)):

- **API:** `weather-api.service`, as the user `weather`, on 127.0.0.1:8090; each release in `/opt/weather/releases/` with its own Python venv, `/opt/weather/current` pointing to the live one (the previous one is kept). No access log (it would keep visitors' IPs with their coordinates); start-up and errors only: `sudo journalctl -u weather-api -f`.
- **Sites:** `/srv/sites/{weather,run,bright,home}`.
- **Caddy:** starts from `/etc/caddy/main.caddy`, which imports the jobs board's `/etc/caddy/Caddyfile` (rewritten by its `jobs-login`) and `/etc/caddy/sites/panoulis.caddy` (these sites).

## Website

`web/` is a static page: an instant forecast from Open-Meteo, upgraded once the API answers, with temperature, rain and wind each from its own most accurate model.

```bash
cd web && python -m http.server 8765   # http://localhost:8765
npm install && npm test                # Playwright tests
```

## Output

### Model Accuracy Analysis

The tool features a beautiful, colorized CLI output with:
- **Spinner** while the past forecasts and the ERA5 records download
- **A table of winners**: one row per days ahead (same day, 1 day ahead … 7 days ahead), one column per measure, plus how many models were judged that far ahead ("tie, so the blend" where there's no single winner)
- **With `--all-scores`**, every model's average miss for each days ahead, one column per measure, the best in each column highlighted:
  - Temperature (°C, average per hour)
  - Rain (mm, average per day)
  - Wind (km/h, average per hour)
- Models with identical forecasts are listed once

There's no overall ranking: each measure and each days ahead has its own winner.

### 🆕 Forecast Display (Using the Best Models)

Shows a forecast where each day's temperature, rain and wind come from the models that won that measure that many days ahead. The weather icon follows the rain winner. Where a winner's forecast doesn't reach a day, the blend fills in.

#### Daily Forecast (3-14 days)

- **Weather conditions** with emoji indicators (☀️ ☁️ 🌧️ ⛈️ ❄️)
- **Daily temperature range** (min/max, color-coded by temperature)
- **Precipitation amounts** (rainfall in mm)
- **Wind speed** (max daily wind speed)

Example:
```
📍 7-Day Weather Forecast
London, England, United Kingdom
Using: each day from the models most accurate that many days ahead (table above)

┌────────────┬──────────────────┬─────────────┬────────────┬──────────────┐
│ Date       │ Weather          │ Temp (°C)   │ Rain (mm)  │ Wind (km/h)  │
├────────────┼──────────────────┼─────────────┼────────────┼──────────────┤
│ 2025-10-08 │ ⛅ Partly cloudy │ 8° - 15°    │ 0.0        │ 12           │
│ 2025-10-09 │ 🌧️ Moderate rain│ 10° - 13°   │ 5.2        │ 18           │
│ ...        │ ...              │ ...         │ ...        │ ...          │
└────────────┴──────────────────┴─────────────┴────────────┴──────────────┘
```

#### Hourly Forecast (24-120 hours)

- **Hourly weather conditions** with timestamps
- **Temperature** (color-coded)
- **Precipitation** per hour
- **Relative humidity** (%)
- **Wind speed**

Example:
```
📍 48-Hour Weather Forecast
Tokyo, Japan
Using: each day from the models most accurate that many days ahead (table above)

┌──────────────────┬──────────────────┬─────────┬───────────┬───────────┬──────┐
│ Date & Time      │ Weather          │ Temp    │ Rain(mm)  │ Humidity  │ Wind │
├──────────────────┼──────────────────┼─────────┼───────────┼───────────┼──────┤
│ Oct 08 14:00     │ ☀️ Clear sky     │ 22°C    │ 0.0       │ 55%       │ 8    │
│ Oct 08 15:00     │ 🌤️ Mainly clear  │ 23°C    │ 0.0       │ 52%       │ 9    │
│ ...              │ ...              │ ...     │ ...       │ ...       │ ...  │
└──────────────────┴──────────────────┴─────────┴───────────┴───────────┴──────┘
```

## Models Tested

### Global Models (work worldwide)
- **ECMWF IFS** - European Centre for Medium-Range Weather Forecasts
- **NOAA GFS** - Global Forecast System (US)
- **DWD ICON** - German Weather Service
- **GEM** - Canadian Meteorological Centre
- **JMA** - Japan Meteorological Agency
- **Météo-France** - French National Weather Service
- **BOM** - Australian Bureau of Meteorology
- **CMA GRAPES** - China Meteorological Administration
- **UK Met Office** - United Kingdom

### Regional High-Resolution Models
- **HRRR** (3km) - US only
- **NAM** (3km) - US only
- **ICON Europe** (7km) - Europe
- **ICON D2** (2km) - Central Europe
- **ARPEGE** (11km) - Europe
- **AROME** (2.5km) - France

*Note: Regional models are only tested if your location is within their coverage area.*

## Data Source

Uses [Open-Meteo](https://open-meteo.com/) APIs:
- Previous Runs API for past predictions, made the same day and 1 to 7 days ahead
- Historical Weather (archive) API for the ERA5 weather records (`models=era5_seamless`)
- ERA5's metadata (`/data/copernicus_era5/static/meta.json`) for the last day ERA5 covers
- Forecast API for the forecast itself

## Testing

### Run Tests

```bash
# Install development dependencies
pip install -r requirements-dev.txt

# Run all tests
pytest

# Run with coverage report
pytest --cov=weather_model_accuracy --cov-report=term-missing

# Run specific test file
pytest tests/test_weather_model_accuracy.py

# Run with verbose output
pytest -v
```

### Test Coverage

The test suite covers:
- Unit tests for MAE calculations
- Mocked API requests (using `responses` library)
- Integration tests for the full workflow
- Edge case testing (empty data, large errors, negative values)
- Error handling tests
- **Geocoding tests** (city search, no results, failures)
- **Forecast fetch tests** (success and error cases, daily/hourly)
- **Comparison tests** (ERA5 period, a winner per measure and per days ahead, ties, identical models, models that don't forecast that far ahead, same hours for all)
- **Forecast tests** (each day from its days-ahead winners, the blend filling gaps)
- **Display results tests** (winners table, every model's misses)
- **Caching tests** (save/load, reuse until newer ERA5 records, older entries ignored)

## Dependencies

### Production
- `requests` - HTTP library for API calls
- `rich` - Beautiful terminal output
- `typer` - Modern CLI framework

### Development
- `pytest` - Testing framework
- `responses` - HTTP request mocking
- `pytest-cov` - Coverage reporting

## CLI Reference

### Location Options
```
--city, -c TEXT            City name to search for
--lat, -l FLOAT            Latitude of the location
--lon, -g FLOAT            Longitude of the location
```

### Analysis Options
```
--days, -d INTEGER         Number of days to analyze (1-14) [default: 7]
```

### Forecast Options
```
--forecast-type, -ft       Forecast type: daily or hourly [default: daily]
--forecast-days, -fd       Days for daily forecast (3-14) [default: 7]
--forecast-hours, -fh      Hours for hourly forecast (24-120) [default: 48]
```

### Cache Options
```
--all-scores               Show every model's misses for each days ahead
--no-cache                 Force re-analysis, ignore cache
--show-cache               Display cached results and exit
--clear-cache              Clear cache and exit
```

### Complete Examples
```bash
# Quick 3-day forecast for a city (uses cache if available)
python weather_model_accuracy.py -c "Seattle" -fd 3

# Hourly 72-hour forecast, force new analysis
python weather_model_accuracy.py -c "Mumbai" -ft hourly -fh 72 --no-cache

# Analyze 14 days of history, show 14-day forecast
python weather_model_accuracy.py --city "Sydney" --days 14 --forecast-days 14

# Check what's in the cache
python weather_model_accuracy.py --show-cache
```

## Limitations

- Judges the latest days ERA5 covers, which end a few days before today
- ERA5 is made by ECMWF too (an older version of its model, combined with measurements), so ECMWF models may still have a slight home advantage
- Free API has rate limits
- Accuracy depends on data availability for your region
- Regional models only provide data within their coverage area (e.g., HRRR works only in US)
- Fewer models can be judged further ahead: in Athens, 10 the same day and up to 3 days ahead, 6 at 5 days, 4 at 7 days. NAM US has no past forecasts at all, so it's never judged
- Cache is location-based (rounded to ~1km precision)

## Possible future tests

- **Do the winners stay the same from week to week?** The comparison uses ERA5's latest days, which end a few days before today, so visitors get winners from a week that's already over. That's only fine if winners don't change much from one week to the next. A first check, made with the earlier same-day scoring (5 cities × 8 weeks, 28 Sep to 22 Nov 2026), found:
  - the exact winner was the same the next week only about 1 time in 3;
  - but last week's temperature and wind winners still beat the middle model the next week about 9 times in 10 (31 of 35 and 30 of 35);
  - for rain it was a coin flip (16 of 31).

  Worth re-running with the days-ahead scoring: for each days ahead, compare each week's winners with the next week's, and count how often last week's winner still beats the middle model.
