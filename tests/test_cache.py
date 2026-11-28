"""Tests for the saved comparisons (the terminal tool's cache file)."""

import tempfile
from datetime import date
from pathlib import Path

import pytest

from weather_model_accuracy import (
    cache_result,
    get_cache_key,
    get_cached_result,
    load_cache,
    save_cache,
)

START, END = date(2026, 11, 16), date(2026, 11, 22)


def comparison(winner="gfs_seamless", start=START, end=END):
    """A saved comparison, as analyze_model_accuracy returns it."""
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "by_days_ahead": [{
            "days_ahead": 0,
            "models": [{"id": winner, "name": winner, "also": [], "temp": 1.0, "rain": 0.5, "wind": 2.0}],
            "best": {"temp": winner, "rain": winner, "wind": winner},
        }],
    }


def best(result, measure):
    return result["by_days_ahead"][0]["best"][measure]


@pytest.fixture
def temp_cache_file(monkeypatch):
    """Point the cache at a temporary file."""
    temp_file = Path(tempfile.gettempdir()) / "test_weather_cache.json"
    monkeypatch.setattr("weather_model_accuracy.CACHE_FILE", temp_file)
    yield temp_file
    if temp_file.exists():
        temp_file.unlink()


class TestCacheBasics:
    def test_get_cache_key(self):
        """Keys are coordinates rounded to ~1 km."""
        assert get_cache_key(40.7128, -74.0060) == "40.71,-74.01"
        assert get_cache_key(51.5, -0.1) == "51.50,-0.10"

    def test_load_cache_empty(self, temp_cache_file):
        assert load_cache() == {}

    def test_save_and_load_cache(self, temp_cache_file):
        save_cache({"40.71,-74.01": comparison()})
        assert load_cache() == {"40.71,-74.01": comparison()}

    def test_save_cache_invalid_path(self, monkeypatch, capsys):
        """A cache that can't be written warns instead of crashing."""
        monkeypatch.setattr("weather_model_accuracy.CACHE_FILE", Path("/nonexistent/dir/cache.json"))
        save_cache({"key": "value"})
        assert "Could not save cache" in capsys.readouterr().out


class TestCachedResult:
    def test_same_period_is_reused(self):
        cache = {"40.71,-74.01": comparison()}
        assert best(get_cached_result(40.7128, -74.0060, cache, START, END), "temp") == "gfs_seamless"

    def test_newer_era5_records_mean_comparing_again(self):
        cache = {"40.71,-74.01": comparison()}
        assert get_cached_result(40.7128, -74.0060, cache, date(2026, 11, 17), date(2026, 11, 23)) is None

    def test_a_different_number_of_days_means_comparing_again(self):
        cache = {"40.71,-74.01": comparison()}
        assert get_cached_result(40.7128, -74.0060, cache, date(2026, 11, 20), END) is None

    @pytest.mark.parametrize("old", [
        {"best_model_id": "gfs_seamless", "overall_error": 2.0, "timestamp": "2026-11-20T10:00:00"},
        {"start": START.isoformat(), "end": END.isoformat(), "models": [], "best": {"temp": "gfs_seamless"}},
    ], ids=["one overall best model", "one result for every days ahead"])
    def test_entries_from_older_versions_are_ignored(self, old):
        assert get_cached_result(40.7128, -74.0060, {"40.71,-74.01": old}, START, END) is None

    def test_unknown_place(self):
        assert get_cached_result(40.7128, -74.0060, {}, START, END) is None


class TestCacheResult:
    def test_saves_the_comparison_and_place_name(self, temp_cache_file):
        cache_result(51.5074, -0.1278, comparison("ecmwf_ifs025"), "London, England, United Kingdom")

        saved = load_cache()[get_cache_key(51.5074, -0.1278)]
        assert best(saved, "temp") == "ecmwf_ifs025"
        assert saved["location_str"] == "London, England, United Kingdom"

    def test_overwrites_the_older_comparison(self, temp_cache_file):
        cache_result(51.5, -0.1, comparison("model_a"), "Location A")
        cache_result(51.5, -0.1, comparison("model_b"), "Location A")

        assert best(load_cache()[get_cache_key(51.5, -0.1)], "temp") == "model_b"

    def test_several_places(self, temp_cache_file):
        places = [(40.7, -74.0, "model_ny"), (51.5, -0.1, "model_london"), (35.7, 139.7, "model_tokyo")]
        for lat, lon, model in places:
            cache_result(lat, lon, comparison(model), model)

        cache = load_cache()
        assert len(cache) == 3
        for lat, lon, model in places:
            assert best(get_cached_result(lat, lon, cache, START, END), "wind") == model
