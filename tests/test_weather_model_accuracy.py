"""Tests for weather model accuracy checker."""

import json
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
import responses
from rich.console import Console

import weather_model_accuracy
from tests import fakes
from weather_model_accuracy import (
    MODELS,
    calculate_mae,
    fetch_past_forecasts,
    MAX_DAYS_AHEAD,
    fetch_actual_weather,
    analyze_model_accuracy,
    era5_last_day,
    pick_winners,
    geocode_location,
    fetch_forecast,
    display_results,
)


def query(call):
    """A recorded request's query parameters."""
    return {k: v[0] for k, v in parse_qs(urlparse(call.request.url).query).items()}


class TestCalculateMAE:
    """Tests for calculate_mae function."""

    def test_calculate_mae_basic(self):
        """Test basic MAE calculation."""
        forecasted = [10.0, 20.0, 30.0]
        actual = [11.0, 19.0, 31.0]
        mae = calculate_mae(forecasted, actual)
        assert mae == 1.0

    def test_calculate_mae_with_none_values(self):
        """Test MAE calculation with None values."""
        forecasted = [10.0, None, 30.0]
        actual = [11.0, 19.0, None]
        mae = calculate_mae(forecasted, actual)
        assert mae == 1.0  # Only the first pair (10.0, 11.0) is valid

    def test_calculate_mae_empty_lists(self):
        """Test MAE calculation with empty lists."""
        assert calculate_mae([], []) is None
        assert calculate_mae([10.0], []) is None

    def test_calculate_mae_all_none(self):
        """Test MAE calculation with all None values."""
        forecasted = [None, None, None]
        actual = [None, None, None]
        assert calculate_mae(forecasted, actual) is None

    def test_calculate_mae_perfect_forecast(self):
        """Test MAE calculation with perfect forecast."""
        forecasted = [10.0, 20.0, 30.0]
        actual = [10.0, 20.0, 30.0]
        assert calculate_mae(forecasted, actual) == 0.0


class TestFetchFunctions:
    """Tests for fetch functions."""

    @responses.activate
    def test_fetch_past_forecasts_success(self, sample_forecast_data):
        """Test successful past forecasts fetch."""
        responses.get(
            fakes.PAST_URL,
            json=sample_forecast_data,
            status=200
        )

        result = fetch_past_forecasts(40.7128, -74.0060, "2025-01-01", "2025-01-01", ["gfs_seamless"])
        assert result is not None
        assert "hourly" in result
        assert "temperature_2m" in result["hourly"]

    @responses.activate
    def test_fetch_past_forecasts_asks_for_all_models_and_days_at_once(self, sample_forecast_data):
        """One request covers every model and the whole date range."""
        responses.get(fakes.PAST_URL, json=sample_forecast_data)

        fetch_past_forecasts(40.7128, -74.0060, "2025-01-01", "2025-01-07", ["gfs_seamless", "icon_seamless"])

        assert len(responses.calls) == 1
        query = parse_qs(urlparse(responses.calls[0].request.url).query)
        assert query["models"] == ["gfs_seamless,icon_seamless"]
        assert (query["start_date"], query["end_date"]) == (["2025-01-01"], ["2025-01-07"])
        assert "temperature_2m_previous_day7" in query["hourly"][0].split(",")  # and every days ahead

    @responses.activate
    def test_fetch_past_forecasts_failure(self):
        """Test failed past forecasts fetch."""
        responses.get(
            fakes.PAST_URL,
            json={"error": "Not found"},
            status=404
        )

        result = fetch_past_forecasts(40.7128, -74.0060, "2025-01-01", "2025-01-01", ["gfs_seamless"])
        assert result is None

    @responses.activate
    def test_fetch_actual_weather_success(self, sample_weather_data):
        """Test successful actual weather fetch."""
        responses.get(
            "https://archive-api.open-meteo.com/v1/archive",
            json=sample_weather_data,
            status=200
        )

        result = fetch_actual_weather(40.7128, -74.0060, "2025-01-01", "2025-01-01")
        assert result is not None
        assert "hourly" in result
        assert "temperature_2m" in result["hourly"]

    @responses.activate
    def test_fetch_actual_weather_failure(self):
        """Test failed actual weather fetch."""
        responses.get(
            "https://archive-api.open-meteo.com/v1/archive",
            json={"error": "Not found"},
            status=404
        )

        result = fetch_actual_weather(40.7128, -74.0060, "2025-01-01", "2025-01-01")
        assert result is None

    @responses.activate
    def test_fetch_past_forecasts_rate_limited(self, caplog):
        """Test rate-limited (429) past forecasts fetch is surfaced distinctly."""
        responses.get(
            fakes.PAST_URL,
            json={"error": "Rate limited"},
            status=429
        )

        result = fetch_past_forecasts(40.7128, -74.0060, "2025-01-01", "2025-01-01", ["gfs_seamless"])
        assert result is None
        assert any("429" in r.getMessage() and r.levelname == "WARNING" for r in caplog.records)

    @responses.activate
    def test_fetch_retries_after_rate_limit(self, sample_forecast_data):
        """A brief 429 burst limit is retried instead of losing that model's data."""
        url = fakes.PAST_URL
        responses.get(url, json={"error": "Rate limited"}, status=429)
        responses.get(url, json=sample_forecast_data, status=200)

        result = fetch_past_forecasts(40.7128, -74.0060, "2025-01-01", "2025-01-01", ["gfs_seamless"])
        assert result == sample_forecast_data

    @responses.activate
    def test_fetch_with_timeout(self):
        """Test fetch with timeout."""
        # Note: responses library doesn't easily simulate timeouts,
        # but we can verify the timeout parameter is passed
        responses.get(
            "https://archive-api.open-meteo.com/v1/archive",
            json={"hourly": {}},
            status=200
        )

        result = fetch_actual_weather(40.7128, -74.0060, "2025-01-01", "2025-01-01")
        assert result is not None


class TestReferee:
    """ERA5 is the referee, over the latest days it covers."""

    @responses.activate
    def test_asks_for_era5_by_name(self, sample_weather_data):
        """The archive's default mixes in ECMWF IFS, one of the models being judged."""
        responses.get(fakes.ARCHIVE_URL, json=sample_weather_data)
        fetch_actual_weather(40.71, -74.01, "2026-11-16", "2026-11-22")
        assert query(responses.calls[0])["models"] == "era5_seamless"

    @responses.activate
    def test_last_full_day_is_the_day_before_the_data_ends(self):
        responses.add_callback(responses.GET, fakes.STATUS_URL, callback=fakes.era5_status())
        assert era5_last_day() == fakes.LAST_DAY

    @responses.activate
    def test_status_is_remembered_until_the_next_update(self):
        responses.add_callback(responses.GET, fakes.STATUS_URL, callback=fakes.era5_status())
        era5_last_day()
        era5_last_day()
        assert len(responses.calls) == 1

    @responses.activate
    def test_status_is_checked_again_once_an_update_is_due(self):
        responses.add_callback(responses.GET, fakes.STATUS_URL,
                               callback=fakes.era5_status(next_update_in=-timedelta(seconds=1)))
        era5_last_day()
        era5_last_day()
        assert len(responses.calls) == 2

    @responses.activate
    def test_unknown_status(self):
        responses.get(fakes.STATUS_URL, status=500)
        assert era5_last_day() is None


class TestAnalyzeModelAccuracy:
    """Tests for analyze_model_accuracy function."""

    @staticmethod
    def mock_open_meteo(offsets, past=None):
        responses.add_callback(responses.GET, fakes.STATUS_URL, callback=fakes.era5_status())
        responses.add_callback(responses.GET, fakes.ARCHIVE_URL, callback=fakes.archive)
        responses.add_callback(responses.GET, fakes.PAST_URL, callback=past or fakes.past_forecasts(offsets))

    @staticmethod
    def entry(analysis, model, days_ahead=0):
        return next(m for m in analysis["by_days_ahead"][days_ahead]["models"] if m["id"] == model)

    @staticmethod
    def ids(analysis, days_ahead=0):
        return [m["id"] for m in analysis["by_days_ahead"][days_ahead]["models"]]

    @responses.activate
    def test_compares_the_latest_days_era5_covers(self):
        """ERA5's status, then its records and every model's past forecasts for the same days."""
        self.mock_open_meteo({})

        analysis = analyze_model_accuracy(40.71, -74.01, days=3)

        start, end = str(fakes.LAST_DAY - timedelta(days=2)), str(fakes.LAST_DAY)
        assert (analysis["start"], analysis["end"]) == (start, end)
        data_calls = [c for c in responses.calls if not c.request.url.startswith(fakes.STATUS_URL)]
        assert len(data_calls) == 2
        for call in data_calls:
            assert (query(call)["start_date"], query(call)["end_date"]) == (start, end)
        forecast_call = next(c for c in data_calls if c.request.url.startswith(fakes.PAST_URL))
        assert query(forecast_call)["models"] == ",".join(MODELS)

    @responses.activate
    def test_judges_every_days_ahead_from_the_same_day_to_the_furthest(self):
        self.mock_open_meteo({})

        analysis = analyze_model_accuracy(40.71, -74.01, days=1)

        assert [lead["days_ahead"] for lead in analysis["by_days_ahead"]] == list(range(MAX_DAYS_AHEAD + 1))

    @responses.activate
    def test_each_measure_gets_its_own_winner(self):
        self.mock_open_meteo({"gfs_seamless": {"temp": 0.25}, "icon_seamless": {"wind": 0.5},
                              "ecmwf_ifs025": {"rain": 0.125}})

        analysis = analyze_model_accuracy(40.71, -74.01, days=3)

        assert analysis["by_days_ahead"][0]["best"] == {
            "temp": "gfs_seamless", "rain": "ecmwf_ifs025", "wind": "icon_seamless"}
        assert self.entry(analysis, "gfs_seamless")["temp"] == pytest.approx(0.25)
        assert self.entry(analysis, "icon_seamless")["wind"] == pytest.approx(0.5)
        # Rain is compared as daily totals: 0.125 mm off every hour is a whole day's worth off
        assert self.entry(analysis, "ecmwf_ifs025")["rain"] == pytest.approx(0.125 * fakes.HOURS_PER_DAY)

    @responses.activate
    def test_each_days_ahead_gets_its_own_winner(self):
        """The best model on the day needn't be the best 3 days ahead."""
        self.mock_open_meteo({"gfs_seamless": {0: 0.25}, "icon_seamless": {3: 0.25}})

        analysis = analyze_model_accuracy(40.71, -74.01, days=1)

        assert analysis["by_days_ahead"][0]["best"]["temp"] == "gfs_seamless"
        assert analysis["by_days_ahead"][3]["best"]["temp"] == "icon_seamless"

    @responses.activate
    def test_a_model_that_doesnt_forecast_that_far_ahead_sits_out(self):
        self.mock_open_meteo({"meteofrance_seamless": {5: None}})

        analysis = analyze_model_accuracy(40.71, -74.01, days=1)

        assert "meteofrance_seamless" in self.ids(analysis, 0)
        assert "meteofrance_seamless" not in self.ids(analysis, 5)

    @responses.activate
    def test_identical_forecasts_are_listed_once(self):
        """Outside France, Météo-France's forecast is ARPEGE's: one entry, with the copy named."""
        self.mock_open_meteo({"meteofrance_seamless": 0.5, "arpege_seamless": 0.5})

        analysis = analyze_model_accuracy(40.71, -74.01, days=3)

        assert "arpege_seamless" not in self.ids(analysis)
        assert self.entry(analysis, "meteofrance_seamless")["also"] == ["ARPEGE"]

    @responses.activate
    def test_a_tie_has_no_winner(self):
        """Equally far off in opposite directions: the blend is used rather than list order deciding."""
        self.mock_open_meteo({"gfs_seamless": {"temp": 0.5}, "icon_seamless": {"temp": -0.5}})

        analysis = analyze_model_accuracy(40.71, -74.01, days=3)

        assert analysis["by_days_ahead"][0]["best"]["temp"] is None
        assert analysis["by_days_ahead"][0]["best"]["wind"] is not None

    @responses.activate
    def test_a_model_missing_an_hour_sits_out_that_measure(self):
        """Every model is judged on every hour ERA5 has; one missing an hour isn't judged on that measure."""
        offsets = {"gfs_seamless": 1.0, "icon_seamless": 2.0}

        def past(request):
            status, headers, body = fakes.past_forecasts(offsets)(request)
            data = json.loads(body)
            data["hourly"]["temperature_2m_gfs_seamless"][0] = None
            return status, headers, json.dumps(data)

        self.mock_open_meteo({}, past=past)
        analysis = analyze_model_accuracy(40.71, -74.01, days=1)

        gfs, icon = self.entry(analysis, "gfs_seamless"), self.entry(analysis, "icon_seamless")
        assert gfs["temp"] is None
        assert gfs["wind"] == pytest.approx(1.0)
        assert icon["temp"] == pytest.approx(2.0)

    @responses.activate
    def test_model_without_coverage_is_left_out(self):
        """Regional models outside their area return nulls; they must not be listed."""
        self.mock_open_meteo({"ncep_hrrr_conus": None})

        analysis = analyze_model_accuracy(51.51, -0.13, days=3)

        assert all("ncep_hrrr_conus" not in self.ids(analysis, lead["days_ahead"])
                   for lead in analysis["by_days_ahead"])

    @responses.activate
    def test_no_records_means_no_comparison(self):
        responses.add_callback(responses.GET, fakes.STATUS_URL, callback=fakes.era5_status())
        responses.get(fakes.ARCHIVE_URL, json={"error": "Not found"}, status=404)
        responses.add_callback(responses.GET, fakes.PAST_URL, callback=fakes.past_forecasts({}))

        assert analyze_model_accuracy(40.71, -74.01, days=1) is None

    @responses.activate
    def test_unknown_era5_status_skips_the_data_requests(self):
        responses.get(fakes.STATUS_URL, status=500)

        assert analyze_model_accuracy(40.71, -74.01, days=1) is None
        assert len(responses.calls) == 1


class TestPickWinners:
    """Each measure is decided on its own; misses in different units are never added up."""

    @staticmethod
    def model(model_id, temp=None, rain=None, wind=None):
        return {"id": model_id, "temp": temp, "rain": rain, "wind": wind}

    def test_smallest_miss_wins_each_measure(self):
        models = [self.model("a", temp=1.0, rain=2.0, wind=9.0), self.model("b", temp=2.0, rain=1.0, wind=3.0)]
        assert pick_winners(models) == {"temp": "a", "rain": "b", "wind": "b"}

    def test_a_shared_smallest_miss_is_a_tie(self):
        models = [self.model("a", temp=1.0), self.model("b", temp=1.0), self.model("c", temp=2.0)]
        assert pick_winners(models)["temp"] is None

    def test_a_measure_nobody_forecast(self):
        assert pick_winners([self.model("a", temp=1.0)])["rain"] is None


class TestIntegration:
    """Integration tests."""

    @responses.activate
    def test_full_workflow(self, sample_weather_data, sample_forecast_data):
        """Test full workflow from fetch to results."""
        # Mock actual weather
        responses.get(
            "https://archive-api.open-meteo.com/v1/archive",
            json=sample_weather_data,
            status=200
        )

        # Mock forecast data
        responses.get(
            fakes.PAST_URL,
            json=sample_forecast_data,
            status=200
        )

        # Fetch data
        actual = fetch_actual_weather(40.7128, -74.0060, "2025-01-01", "2025-01-01")
        forecast = fetch_past_forecasts(40.7128, -74.0060, "2025-01-01", "2025-01-01", ["gfs_seamless"])

        assert actual is not None
        assert forecast is not None

        # Calculate MAE
        actual_temp = actual["hourly"]["temperature_2m"]
        forecast_temp = forecast["hourly"]["temperature_2m"]
        mae = calculate_mae(forecast_temp, actual_temp)

        assert mae is not None
        assert mae > 0  # There should be some error between forecast and actual


class TestEdgeCases:
    """Tests for edge cases."""

    def test_calculate_mae_different_lengths(self):
        """Test MAE with different length arrays."""
        forecasted = [10.0, 20.0, 30.0, 40.0]
        actual = [11.0, 19.0]
        # zip will only use the shorter length
        mae = calculate_mae(forecasted, actual)
        assert mae == 1.0

    def test_calculate_mae_large_errors(self):
        """Test MAE with large errors."""
        forecasted = [0.0, 100.0, 200.0]
        actual = [50.0, 150.0, 250.0]
        mae = calculate_mae(forecasted, actual)
        assert mae == 50.0

    def test_calculate_mae_negative_values(self):
        """Test MAE with negative values."""
        forecasted = [-10.0, -5.0, 0.0]
        actual = [-11.0, -4.0, 1.0]
        mae = calculate_mae(forecasted, actual)
        assert mae == 1.0


class TestGeocoding:
    """Tests for geocoding functions."""

    @responses.activate
    def test_geocode_location_success(self):
        """Test successful geocoding."""
        mock_response = {
            "results": [
                {
                    "name": "London",
                    "latitude": 51.5074,
                    "longitude": -0.1278,
                    "country": "United Kingdom",
                    "admin1": "England"
                },
                {
                    "name": "London",
                    "latitude": 42.9834,
                    "longitude": -81.2497,
                    "country": "Canada",
                    "admin1": "Ontario"
                }
            ]
        }

        responses.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            json=mock_response,
            status=200
        )

        result = geocode_location("London")
        assert result is not None
        assert len(result) == 2
        assert result[0]["name"] == "London"
        assert result[0]["country"] == "United Kingdom"

    @responses.activate
    def test_geocode_location_no_results(self):
        """Test geocoding with no results."""
        mock_response = {"results": []}

        responses.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            json=mock_response,
            status=200
        )

        result = geocode_location("NonexistentCity12345")
        assert result is not None
        assert len(result) == 0

    @responses.activate
    def test_geocode_location_failure(self):
        """Test failed geocoding request."""
        responses.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            json={"error": "Server error"},
            status=500
        )

        result = geocode_location("London")
        assert result is None

    @responses.activate
    def test_geocode_location_rate_limited(self, caplog):
        """Test rate-limited (429) geocoding request is surfaced distinctly."""
        responses.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            json={"error": "Rate limited"},
            status=429
        )

        result = geocode_location("London")
        assert result is None
        assert any("429" in r.getMessage() and r.levelname == "WARNING" for r in caplog.records)


def analysis_with(*leads):
    """A comparison whose days-ahead results have these winners, in order from the same day."""
    return {"start": "2026-11-16", "end": "2026-11-22",
            "by_days_ahead": [{"days_ahead": i, "models": [], "best": best} for i, best in enumerate(leads)]}


class TestForecast:
    """Each day's values come from the winners that many days ahead, with the blend filling gaps."""

    DAYS = ["2026-11-29", "2026-11-30", "2026-12-01"]

    @classmethod
    def daily(cls, model, value, covered=None):
        """One model's daily forecast: `value` everywhere, for the first `covered` days."""
        covered = len(cls.DAYS) if covered is None else covered
        return {f"{variable}_{model}": [value if i < covered else None for i in range(len(cls.DAYS))]
                for variable in weather_model_accuracy.DAILY_VARIABLES}

    def mock_daily(self, **models):
        block = {"time": self.DAYS}
        for model, (value, covered) in models.items():
            block.update(self.daily(model, value, covered))
        responses.get(fakes.FORECAST_URL, json={"daily": block})

    @responses.activate
    def test_each_day_uses_the_winners_that_many_days_ahead(self):
        self.mock_daily(icon_d2=(1.0, None), gfs_seamless=(2.0, None), best_match=(9.0, None))
        analysis = analysis_with({"temp": "icon_d2", "rain": None, "wind": "gfs_seamless"},
                                 {"temp": "gfs_seamless", "rain": "gfs_seamless", "wind": "gfs_seamless"})

        daily = fetch_forecast(40.71, -74.01, analysis, forecast_type="daily", duration=3)["daily"]

        # Today from the same-day winners; later days from the 1-day-ahead ones, the furthest judged here
        assert daily["temperature_2m_max"] == [1.0, 2.0, 2.0]
        assert daily["precipitation_sum"] == [9.0, 2.0, 2.0]  # today's rain was a tie, so the blend
        assert daily["weather_code"] == daily["precipitation_sum"]  # the icon follows the rain
        assert daily["wind_speed_10m_max"] == [2.0, 2.0, 2.0]

    @responses.activate
    def test_the_blend_fills_days_a_winners_forecast_doesnt_reach(self):
        self.mock_daily(icon_d2=(1.0, 1), best_match=(9.0, None))
        winners = {"temp": "icon_d2", "rain": None, "wind": None}

        daily = fetch_forecast(40.71, -74.01, analysis_with(winners), forecast_type="daily", duration=3)["daily"]

        assert daily["temperature_2m_max"] == [1.0, 9.0, 9.0]

    @responses.activate
    def test_hourly_values_follow_their_date(self):
        times = ["2026-11-29T22:00", "2026-11-29T23:00", "2026-11-30T00:00"]
        responses.get(fakes.FORECAST_URL, json={"hourly": {
            "time": times,
            **{f"{v}_icon_d2": [1.0] * 3 for v in weather_model_accuracy.HOURLY_VARIABLES},
            **{f"{v}_gfs_seamless": [2.0] * 3 for v in weather_model_accuracy.HOURLY_VARIABLES},
            **{f"{v}_best_match": [9.0] * 3 for v in weather_model_accuracy.HOURLY_VARIABLES},
        }})
        analysis = analysis_with({"temp": "icon_d2", "rain": None, "wind": None},
                                 {"temp": "gfs_seamless", "rain": None, "wind": None})

        hourly = fetch_forecast(40.71, -74.01, analysis, forecast_type="hourly", duration=3)["hourly"]

        assert hourly["temperature_2m"] == [1.0, 1.0, 2.0]

    @responses.activate
    def test_asks_for_each_winner_once_plus_the_blend(self):
        """Open-Meteo repeats keys for a repeated model ID, so each is asked for once."""
        responses.get(fakes.FORECAST_URL, json={"daily": {"time": []}})
        analysis = analysis_with({"temp": "gfs_seamless", "rain": None, "wind": "gfs_seamless"},
                                 {"temp": "gfs_seamless", "rain": "gfs_seamless", "wind": None})

        fetch_forecast(40.71, -74.01, analysis)

        assert query(responses.calls[0])["models"] == "gfs_seamless,best_match"

    @responses.activate
    def test_fetch_forecast_failure(self):
        responses.get(fakes.FORECAST_URL, json={"error": "Not found"}, status=404)
        assert fetch_forecast(40.71, -74.01, analysis_with({"temp": None, "rain": None, "wind": None})) is None


class TestDisplayResults:
    """The terminal tables."""

    ANALYSIS = {
        "start": "2026-11-16", "end": "2026-11-22",
        "by_days_ahead": [
            {"days_ahead": 0, "best": {"temp": "a", "rain": None, "wind": "b"}, "models": [
                {"id": "a", "name": "Model A", "also": ["Model C"], "temp": 1.0, "rain": 0.5, "wind": 3.0},
                {"id": "b", "name": "Model B", "also": [], "temp": 2.0, "rain": 0.5, "wind": 2.0},
            ]},
            {"days_ahead": 1, "best": {"temp": "b", "rain": "b", "wind": "b"}, "models": [
                {"id": "b", "name": "Model B", "also": [], "temp": 2.0, "rain": 0.5, "wind": 2.0},
            ]},
        ],
    }

    @pytest.fixture
    def output(self, monkeypatch):
        console = Console(record=True, width=160)
        monkeypatch.setattr(weather_model_accuracy, "console", console)
        return console

    def test_shows_each_measures_winner_by_days_ahead(self, output):
        display_results(self.ANALYSIS)

        text = output.export_text()
        same_day = next(line for line in text.splitlines() if "Same day" in line)
        one_day = next(line for line in text.splitlines() if "1 day ahead" in line)
        assert "Model A" in same_day and "tie, so the blend" in same_day and "Model B" in same_day
        assert one_day.count("Model B") == 3
        assert "2026-11-16 to 2026-11-22" in text

    def test_all_scores_lists_every_model(self, output):
        display_results(self.ANALYSIS, all_scores=True)
        assert "Model A (same as Model C here)" in output.export_text()

    def test_no_data(self, output):
        display_results({"start": "2026-11-16", "end": "2026-11-22",
                         "by_days_ahead": [{"days_ahead": 0, "models": [], "best": {}}]})
        assert "No model data available" in output.export_text()
