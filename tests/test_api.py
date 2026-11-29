"""Tests for the HTTP API. Only Open-Meteo is mocked; the comparison runs for real."""

from datetime import timedelta

import pytest
import responses
from fastapi.testclient import TestClient

import weather_api
from tests import fakes
from weather_model_accuracy import MAX_DAYS_AHEAD

# GFS forecasts temperature best, ICON wind, ECMWF rain; every other model is further off
OFFSETS = {"gfs_seamless": {"temp": 0.25}, "icon_seamless": {"wind": 0.5}, "ecmwf_ifs025": {"rain": 0.125}}
PARAMS = {"lat": 40.64, "lon": 22.94, "days": 1}

client = TestClient(weather_api.app)


@pytest.fixture(autouse=True)
def empty_cache():
    weather_api.clear_cache()


def mock_open_meteo(mock, status=None):
    mock.add_callback(responses.GET, fakes.STATUS_URL, callback=status or fakes.era5_status())
    mock.add_callback(responses.GET, fakes.ARCHIVE_URL, callback=fakes.archive)
    mock.add_callback(responses.GET, fakes.PAST_URL, callback=fakes.past_forecasts(OFFSETS))


@pytest.fixture
def open_meteo():
    with responses.RequestsMock() as mock:
        mock_open_meteo(mock)
        yield mock


def test_names_the_best_model_for_each_measure_and_days_ahead(open_meteo):
    res = client.get("/best-model", params=PARAMS)

    assert res.status_code == 200
    body = res.json()
    assert [lead["days_ahead"] for lead in body["by_days_ahead"]] == list(range(MAX_DAYS_AHEAD + 1))
    for lead in body["by_days_ahead"]:  # the fake models are equally good however far ahead
        assert lead["best"] == {"temp": "gfs_seamless", "rain": "ecmwf_ifs025", "wind": "icon_seamless"}
    gfs = next(m for m in body["by_days_ahead"][0]["models"] if m["id"] == "gfs_seamless")
    assert gfs["name"] == "NOAA GFS"
    assert gfs["temp"] == pytest.approx(0.25)
    assert set(gfs) == {"id", "name", "also", "temp", "rain", "wind"}
    assert body["cached"] is False


def test_says_what_it_compared_with(open_meteo):
    body = client.get("/best-model", params={**PARAMS, "days": 3}).json()

    assert body["referee"] == "ERA5"
    assert (body["start"], body["end"]) == (str(fakes.LAST_DAY - timedelta(days=2)), str(fakes.LAST_DAY))
    assert set(body["units"]) == {"temp", "rain", "wind"}


def test_nearby_repeat_request_is_served_from_cache(open_meteo):
    client.get("/best-model", params=PARAMS)
    calls_after_first = len(open_meteo.calls)

    res = client.get("/best-model", params={**PARAMS, "lat": 40.6412, "lon": 22.9431})  # same ~1 km cell

    assert res.status_code == 200
    assert res.json()["cached"] is True
    assert len(open_meteo.calls) == calls_after_first


def test_a_new_era5_day_means_a_new_comparison():
    days_published = [fakes.ERA5_FIRST_MISSING]

    def status(request):  # an update is always due, so every request checks; the test publishes a day
        return fakes.era5_status(days_published[-1], next_update_in=-timedelta(seconds=1))(request)

    with responses.RequestsMock() as mock:
        mock_open_meteo(mock, status=status)
        first = client.get("/best-model", params=PARAMS).json()
        days_published.append(fakes.ERA5_FIRST_MISSING + timedelta(days=1))
        second = client.get("/best-model", params=PARAMS).json()

    assert second["cached"] is False
    assert second["end"] == str(fakes.LAST_DAY + timedelta(days=1)) != first["end"]
    assert len(weather_api._cache) == 1  # the outdated comparison was dropped


@pytest.mark.parametrize("params", [{"lat": 91, "lon": 0}, {"lat": 0, "lon": -181}, {"lat": "abc", "lon": 0}, {"lat": 0}])
def test_rejects_invalid_coordinates(params):
    with responses.RequestsMock():  # fails the test if any upstream call is made
        res = client.get("/best-model", params=params)
    assert res.status_code == 422


def test_upstream_outage_returns_503_and_is_not_cached():
    def archive_calls(mock):
        return sum(c.request.url.startswith(fakes.ARCHIVE_URL) for c in mock.calls)

    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        mock.add_callback(responses.GET, fakes.STATUS_URL, callback=fakes.era5_status())
        mock.get(fakes.ARCHIVE_URL, status=500)
        mock.add_callback(responses.GET, fakes.PAST_URL, callback=fakes.past_forecasts(OFFSETS))
        first = client.get("/best-model", params=PARAMS)
        calls_after_first = archive_calls(mock)
        client.get("/best-model", params=PARAMS)
        assert archive_calls(mock) > calls_after_first  # tried again, not served a cached failure

    assert first.status_code == 503
    assert "try again" in first.json()["detail"].lower()


def test_unknown_era5_status_returns_503():
    with responses.RequestsMock() as mock:
        mock.get(fakes.STATUS_URL, status=500)
        res = client.get("/best-model", params=PARAMS)
    assert res.status_code == 503


def test_hourly_forecast_takes_each_measure_from_its_winner(open_meteo):
    values = {"gfs_seamless": 1.0, "icon_seamless": 2.0, "ecmwf_ifs025": 3.0, "best_match": 9.0}
    open_meteo.add_callback(responses.GET, fakes.FORECAST_URL, callback=fakes.forecast(values))

    res = client.get("/hourly-forecast", params={"lat": 40.64, "lon": 22.94, "forecast_days": 2})

    assert res.status_code == 200
    body = res.json()
    hourly = body["hourly"]
    assert len(hourly["time"]) == 2 * fakes.HOURS_PER_DAY
    assert set(hourly["temperature_2m"]) == {1.0}  # GFS won temperature
    assert set(hourly["precipitation"]) == {3.0}  # ECMWF won rain
    assert set(hourly["weather_code"]) == {3.0}  # the weather code follows the rain
    assert set(hourly["wind_speed_10m"]) == {2.0}  # ICON won wind
    assert set(hourly["relative_humidity_2m"]) == {9.0}  # not judged, so the blend
    assert body["hourly_units"]["temperature_2m"] == "unit of temperature_2m"
    assert (body["timezone"], body["utc_offset_seconds"]) == ("Europe/Athens", 7200)
    assert [day["temp"] for day in body["by_day"]] == ["NOAA GFS", "NOAA GFS"]
    assert [day["days_ahead"] for day in body["by_day"]] == [0, 1]
    assert body["compared"]["referee"] == "ERA5"


def test_hourly_forecast_goes_only_as_far_as_models_can_be_judged():
    with responses.RequestsMock():  # fails the test if any upstream call is made
        res = client.get("/hourly-forecast", params={**PARAMS, "forecast_days": MAX_DAYS_AHEAD + 2})
    assert res.status_code == 422


def test_hourly_forecast_outage_returns_503(open_meteo):
    open_meteo.get(fakes.FORECAST_URL, status=500)
    res = client.get("/hourly-forecast", params={"lat": 40.64, "lon": 22.94})
    assert res.status_code == 503
    assert "try again" in res.json()["detail"].lower()


def test_other_sites_can_call_it(open_meteo):
    res = client.get("/best-model", params=PARAMS, headers={"Origin": "https://weather.example.com"})
    assert res.headers["access-control-allow-origin"] == "*"


# --- Calendar files for the running site ----------------------------------------------------

GOOD_TIME = "20261202T080000Z/20261202T120000Z/10/11/13"


def calendar(**params):
    return client.get("/calendar.ics", params={"name": "Athens, Attica, Greece", "lat": 37.98, "lon": 23.73,
                                               "e": GOOD_TIME, **params})


def test_calendar_file_opens_as_a_calendar():
    """Safari on iPhone offers "Add to Calendar" only for text/calendar from an https address."""
    with responses.RequestsMock():  # no upstream calls: everything comes from the address
        res = calendar()
    assert res.status_code == 200
    assert res.headers["content-type"] == "text/calendar; charset=utf-8"
    assert res.headers["content-disposition"] == 'inline; filename="run-athens.ics"'
    assert res.headers["cache-control"] == "no-store"
    text = res.text
    assert text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n")
    assert "DTSTART:20261202T080000Z\r\n" in text and "DTEND:20261202T120000Z\r\n" in text
    assert "SUMMARY:Run in Athens\r\n" in text
    assert "LOCATION:Athens\\, Attica\\, Greece\r\n" in text  # commas escaped
    assert "TRANSP:TRANSPARENT\r\n" in text  # free time
    assert "UID:20261202T080000Z-37.98-23.73@run.panoulis.dev\r\n" in text
    unfolded = text.replace("\r\n ", "")
    assert "heat-stress 10–11°\\, wind up to 13 km/h\\, dry" in unfolded
    assert "https://run.panoulis.dev/?lat=37.98&lon=23.73&name=Athens%2C+Attica%2C+Greece&run=1" in unfolded
    assert all(len(line.encode()) <= weather_api.ICS_LINE_OCTETS for line in text.split("\r\n"))  # folded


def test_calendar_file_with_several_times_as_a_download():
    res = client.get("/calendar.ics", params={"name": "Athens", "lat": 37.98, "lon": 23.73, "run": 2, "daylight": True,
                                              "download": True,
                                              "e": [GOOD_TIME, "20261203T060000Z/20261203T090000Z/12/12/9"]})
    assert res.status_code == 200
    assert res.headers["content-disposition"] == 'attachment; filename="runs-athens.ics"'
    assert res.text.count("BEGIN:VEVENT") == 2
    assert "heat-stress 12°" in res.text  # one value when low and high match
    assert "run=2&daylight=1" in res.text.replace("\r\n ", "")


def test_calendar_file_for_your_location():
    res = calendar(name="Your location")
    assert "SUMMARY:Run\r\n" in res.text
    assert "LOCATION:37.98\\, 23.73\r\n" in res.text
    assert res.headers["content-disposition"] == 'inline; filename="run-here.ics"'


@pytest.mark.parametrize("bad", [
    "20261202T080000Z/20261202T080000Z/10/11/13",  # ends when it starts
    "20261202T080000Z/20261202T120000Z/12/10/13",  # heat-stress low above high
    "BEGIN:VEVENT",                                # not a good time at all
    "20261202T080000Z/20261202T120000Z/10/11/13/extra",
])
def test_calendar_file_refuses_anything_but_good_times(bad):
    assert calendar(e=bad).status_code == 422


def test_calendar_file_limits():
    assert calendar(e=[GOOD_TIME] * (weather_api.MAX_EVENTS + 1)).status_code == 422
    assert calendar(name="x" * (weather_api.PLACE_NAME_MAX + 1)).status_code == 422
    assert client.get("/calendar.ics", params={"name": "Athens", "lat": 37.98, "lon": 23.73}).status_code == 422
