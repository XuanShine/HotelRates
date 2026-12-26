"""City/hotel lookup and URL building for Agoda, Trip.com and KAYAK, without network."""
import sys
import unittest
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src")]

from hotelrates.scraper import scrape_agoda, scrape_kayak, scrape_trip


def _fake_response(payload):
    return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)


AGODA_SUGGESTIONS = {
    "Peymeinade": {
        "ViewModelList": [
            {"Name": "Peymeinade", "CityName": None, "CityId": 0, "ObjectId": 555875, "IsHotel": False, "CountryId": 0},
            {"Name": "Peymeinade", "CityName": "Saint-Vallier-de-Thiey", "CityId": 78396, "ObjectId": 555875, "IsHotel": False, "CountryId": 153},
            {"Name": "Villa Peymeinade", "CityName": "Saint-Vallier-de-Thiey", "CityId": 78396, "ObjectId": 999, "IsHotel": True, "CountryId": 153},
        ]
    },
    "Mouans-Sartoux": {
        "ViewModelList": [
            {"Name": "Mouans-Sartoux", "CityName": "Mougins", "CityId": 576, "ObjectId": 123, "IsHotel": False, "CountryId": 153},
        ]
    },
    "Nice": {
        "ViewModelList": [
            {"Name": "Niceville (FL)", "CityName": "Niceville", "CityId": 9999, "ObjectId": 9999, "IsHotel": False, "CountryId": 181},
            {"Name": "Nice", "CityName": "Nice", "CityId": 5277, "ObjectId": 5277, "IsHotel": False, "CountryId": 153},
        ]
    },
    "Cannes": {
        "ViewModelList": [
            {"Name": "Cannes Ecluse", "CityName": "Cannes-Ecluse", "CityId": 99007, "ObjectId": 99007, "IsHotel": False, "CountryId": 153},
            {"Name": "Cannes", "CityName": "Cannes", "CityId": 14503, "ObjectId": 14503, "IsHotel": False, "CountryId": 153},
        ]
    },
    "Grasse": {
        "ViewModelList": [
            {"Name": "Grasse", "CityName": "Grasse", "CityId": 10550, "ObjectId": 10550, "IsHotel": False, "CountryId": 153},
        ]
    },
    "Hotel Esprit d'Azur Nice Nice": {
        "ViewModelList": [
            {"Name": "Hotel Esprit d'Azur", "CityName": "Nice", "CityId": 5277, "ObjectId": 10558406, "IsHotel": True, "CountryId": 153},
        ]
    },
    "Hotel Bellaudiere Grasse": {
        "ViewModelList": [
            {"Name": "Logis Hotel La Bellaudiere", "CityName": "Grasse", "CityId": 10550, "ObjectId": 314460, "IsHotel": True, "CountryId": 153},
            {"Name": "Hôtel La Bellaudière", "CityName": "Grasse", "CityId": 10550, "ObjectId": 65340802, "IsHotel": True, "CountryId": 153},
        ]
    },
    "Hotel de la Poste Peymeinade": {"ViewModelList": []},
    "Hotel Casabella Mouans-Sartoux": {"ViewModelList": []},
}


class AgodaTests(unittest.TestCase):
    def setUp(self):
        scrape_agoda._CITIES.clear()
        scrape_agoda.find_properties.cache_clear()
        self.addCleanup(scrape_agoda._CITIES.clear)
        self.addCleanup(scrape_agoda.find_properties.cache_clear)

    def _fake_get(self, url, params=None, **kwargs):
        return _fake_response(AGODA_SUGGESTIONS.get((params or {}).get("searchText"), {"ViewModelList": []}))

    def test_find_city(self):
        with patch.object(scrape_agoda.requests, "get", side_effect=self._fake_get):
            self.assertEqual(scrape_agoda.find_city("Peymeinade"), 78396)
            self.assertEqual(scrape_agoda.find_city("Mouans-Sartoux"), 576)
            self.assertEqual(scrape_agoda.find_city("Nice"), 5277)
            self.assertEqual(scrape_agoda.find_city("Cannes"), 14503)
            self.assertEqual(scrape_agoda.find_city("Grasse"), 10550)
            self.assertIsNone(scrape_agoda.find_city("Atlantide"))

    def test_missing_city_is_not_cached(self):
        replies = [_fake_response({"ViewModelList": []}), _fake_response(AGODA_SUGGESTIONS["Nice"])]
        with patch.object(scrape_agoda.requests, "get", side_effect=replies) as get:
            self.assertIsNone(scrape_agoda.find_city("Nice"))
            self.assertEqual(scrape_agoda.find_city("Nice"), 5277)
            self.assertEqual(scrape_agoda.find_city("Nice"), 5277)
        self.assertEqual(get.call_count, 2)

    def test_hotel_price_raises_on_unknown_city(self):
        with patch.object(scrape_agoda.requests, "get", side_effect=self._fake_get):
            with self.assertRaisesRegex(RuntimeError, "Ville inconnue d'Agoda : Atlantide"):
                scrape_agoda.hotel_price("Hotel X", "Atlantide", date(2026, 7, 31))

    def test_find_properties(self):
        with patch.object(scrape_agoda.requests, "get", side_effect=self._fake_get):
            self.assertEqual(scrape_agoda.find_properties("Hotel Esprit d'Azur Nice", "Nice"), (10558406,))
            self.assertEqual(scrape_agoda.find_properties("Hotel Bellaudiere", "Grasse"), (65340802, 314460))
            self.assertEqual(scrape_agoda.find_properties("Hotel de la Poste", "Peymeinade"), ())
            self.assertEqual(scrape_agoda.find_properties("Hotel Casabella", "Mouans-Sartoux"), ())

        many = {
            **AGODA_SUGGESTIONS,
            "Hotel Bellaudiere Grasse": {
                "ViewModelList": [
                    {"Name": "Logis Hotel La Bellaudiere", "CityName": "Grasse", "CityId": 10550, "ObjectId": 314460, "IsHotel": True, "CountryId": 153},
                    {"Name": "Hôtel La Bellaudière", "CityName": "Grasse", "CityId": 10550, "ObjectId": 65340802, "IsHotel": True, "CountryId": 153},
                    {"Name": "Hôtel La Bellaudière", "CityName": "Grasse", "CityId": 10550, "ObjectId": 65340802, "IsHotel": True, "CountryId": 153},
                    {"Name": "Hotel La Bellaudiere Spa", "CityName": "Grasse", "CityId": 10550, "ObjectId": 3, "IsHotel": True, "CountryId": 153},
                    {"Name": "Hotel La Bellaudiere Spa Jardin", "CityName": "Grasse", "CityId": 10550, "ObjectId": 4, "IsHotel": True, "CountryId": 153},
                ]
            },
        }
        scrape_agoda.find_properties.cache_clear()
        with patch.object(scrape_agoda.requests, "get", side_effect=lambda url, params=None, **kw: _fake_response(many.get((params or {}).get("searchText"), {"ViewModelList": []}))):
            self.assertEqual(scrape_agoda.find_properties("Hotel Bellaudiere", "Grasse"), (65340802, 314460, 3))

    def test_build_search_url(self):
        city_url = scrape_agoda.build_search_url(10550, date(2026, 7, 31), date(2026, 8, 2))
        self.assertIn("?city=10550&checkIn=2026-07-31&checkOut=2026-08-02", city_url)
        self.assertIn("&los=2", city_url)
        self.assertNotIn("hotel=", city_url)
        self.assertNotIn("textToSearch", city_url)

        pinned = scrape_agoda.build_search_url(5277, date(2026, 7, 31), date(2026, 8, 1), hotel_id=10558406)
        self.assertIn("?hotel=10558406&selectedproperty=10558406&city=5277&", pinned)

    def test_price_on_page_pinned_city_list_and_unknown_city(self):
        checkin, checkout = date(2026, 7, 31), date(2026, 8, 1)
        nice_cards = [
            scrape_agoda.HotelPrice("Hotel Esprit d'Azur", "Nice centre, Nice - À 0,3 km du centre", 47),
            scrape_agoda.HotelPrice("OKKO Hotels Nice Aeroport", "Aéroport Nice, Nice", 80),
        ]
        peymeinade_cards = [
            scrape_agoda.HotelPrice("Hotel de la Poste Piscine", "Peymeinade, Saint-Vallier-de-Thiey", 57),
            scrape_agoda.HotelPrice("Hotel Panorama", "Centre-ville de Grasse, Grasse", 61),
        ]
        with (
            patch.object(scrape_agoda.requests, "get", side_effect=self._fake_get),
            patch.object(scrape_agoda, "_open_results", side_effect=[nice_cards, peymeinade_cards]) as open_results,
        ):
            found = scrape_agoda._price_on_page(None, "Hotel Esprit d'Azur Nice", "Nice", checkin, checkout)
            self.assertEqual(found, nice_cards[0])
            self.assertEqual(open_results.call_args_list[0].kwargs, {"limit": 20, "hotel_id": 10558406})

            found = scrape_agoda._price_on_page(None, "Hotel de la Poste", "Peymeinade", checkin, checkout)
            self.assertEqual(found, peymeinade_cards[0])
            self.assertEqual(open_results.call_args_list[1].kwargs, {"limit": 50, "hotel_id": None})

            self.assertIsNone(scrape_agoda._price_on_page(None, "Hotel X", "Atlantide", checkin, checkout))
            self.assertEqual(open_results.call_count, 2)

    def test_price_on_page_tries_each_pinned_property_without_city_fallback(self):
        checkin, checkout = date(2026, 7, 31), date(2026, 8, 1)
        second_card = scrape_agoda.HotelPrice("Logis Hotel La Bellaudiere", "Centre-ville de Grasse, Grasse", 76)
        other = scrape_agoda.HotelPrice("Hotel Panorama", "Centre-ville de Grasse, Grasse", 61)
        with (
            patch.object(scrape_agoda.requests, "get", side_effect=self._fake_get),
            patch.object(scrape_agoda, "_open_results", side_effect=[[other], [second_card]]) as open_results,
        ):
            found = scrape_agoda._price_on_page(None, "Hotel Bellaudiere", "Grasse", checkin, checkout)
            self.assertEqual(found, second_card)
            self.assertEqual(
                [call.kwargs for call in open_results.call_args_list],
                [{"limit": 20, "hotel_id": 65340802}, {"limit": 20, "hotel_id": 314460}],
            )

        with (
            patch.object(scrape_agoda.requests, "get", side_effect=self._fake_get),
            patch.object(scrape_agoda, "_open_results", side_effect=[[], [other]]) as open_results,
        ):
            self.assertIsNone(scrape_agoda._price_on_page(None, "Hotel Bellaudiere", "Grasse", checkin, checkout))
            self.assertEqual(
                [call.kwargs for call in open_results.call_args_list],
                [{"limit": 20, "hotel_id": 65340802}, {"limit": 20, "hotel_id": 314460}],
            )


class TripTests(unittest.TestCase):
    def setUp(self):
        scrape_trip._PLACES.clear()
        self.addCleanup(scrape_trip._PLACES.clear)

    def test_choose_city(self):
        suggestions = [
            {"type": "H", "id": 1, "name": "Peymeinade Hotel", "ville": "Peymeinade", "cityId": 48275, "provinceId": 10216, "countryId": 31},
            {"type": "CT", "id": 999, "name": "Peymeinade", "ville": "Peymeinade", "cityId": 999, "provinceId": 1, "countryId": 99},
            {"type": "CT", "id": 48275, "name": "Peymeinade", "ville": "Peymeinade", "cityId": 48275, "provinceId": 10216, "countryId": 31},
        ]
        self.assertEqual(scrape_trip.choose_city(suggestions, "Peymeinade")["cityId"], 48275)
        self.assertIsNone(scrape_trip.choose_city(suggestions, "Nice"))

    def test_choose_hotel(self):
        suggestions = [
            {"type": "H", "id": 3439581, "name": "ibis Cannes Mouans-Sartoux", "ville": "Mouans-Sartoux", "cityId": 10, "provinceId": 10216, "countryId": 31},
            {"type": "H", "id": 3727163, "name": "B&B HOTEL Cannes Mouans Sartoux", "ville": "Mouans-Sartoux", "cityId": 10, "provinceId": 10216, "countryId": 31},
            {"type": "H", "id": 21890373, "name": "B&B HOTEL Bordeaux Centre Gare Saint-Jean", "ville": "Bordeaux", "cityId": 20, "provinceId": 10217, "countryId": 31},
        ]
        chosen = scrape_trip.choose_hotel(suggestions, "BnB Hotel Mouans Sartoux", "Mouans-Sartoux")
        self.assertEqual(chosen["id"], 3727163)
        self.assertIsNone(scrape_trip.choose_hotel(suggestions, "Hotel Casabella", "Mouans-Sartoux"))

    def test_build_params_for_hotel_and_city(self):
        hotel = {"type": "H", "id": 2542683, "name": "Hôtel Esprit d'Azur", "ville": "Nice", "cityId": 775, "provinceId": 10216, "countryId": 31}
        params = scrape_trip.build_params(hotel, date(2026, 7, 31), date(2026, 8, 1))
        self.assertEqual(params["searchType"], "H")
        self.assertEqual(params["optionId"], "2542683")
        self.assertEqual(params["searchValue"], "31|2542683*31*2542683")
        self.assertEqual((params["cityId"], params["cityName"]), ("775", "Nice"))
        self.assertEqual((params["destName"], params["searchWord"]), ("Hôtel Esprit d'Azur", "Hôtel Esprit d'Azur"))

        city = {"type": "CT", "id": 48275, "name": "Peymeinade", "ville": "Peymeinade", "cityId": 48275, "provinceId": 10216, "countryId": 31}
        params = scrape_trip.build_params(city, date(2026, 7, 31), date(2026, 8, 1))
        self.assertEqual(params["searchType"], "CT")
        self.assertEqual(params["optionId"], "48275")
        self.assertEqual(params["searchValue"], "19|48275*19*48275")
        self.assertEqual((params["cityId"], params["cityName"]), ("48275", "Peymeinade"))

    def test_hotel_price_returns_none_without_opening_results_when_hotel_missing(self):
        fake_page = MagicMock()

        @contextmanager
        def fake_browser():
            yield fake_page

        other = [{"type": "CT", "id": 10, "name": "Mouans-Sartoux", "ville": "Mouans-Sartoux", "cityId": 10, "provinceId": 10216, "countryId": 31}]
        with (
            patch.object(scrape_trip, "_browser_page", fake_browser),
            patch.object(scrape_trip, "_suggestions", return_value=other) as suggest,
        ):
            self.assertIsNone(scrape_trip.hotel_price("Hotel Casabella", "Mouans-Sartoux", date(2026, 7, 31)))
        suggest.assert_called_once_with(fake_page, "Hotel Casabella Mouans-Sartoux", 20)
        fake_page.goto.assert_not_called()

    def test_suggestions_retries_on_timeout_and_raises_after_four_failures(self):
        payload = {
            "data": {
                "mainKeywordList": {
                    "keywords": [
                        {
                            "keyword": {"keywordContentInfo": {"tripType": "CT", "keywordId": 48275, "keyword": "Peymeinade"}},
                            "controlInfo": {
                                "regionInfo": {
                                    "displayCityModel": {"cityName": "Peymeinade"},
                                    "basicCityModel": {"cityId": 48275, "provinceId": 10216, "countryId": 31},
                                }
                            },
                        }
                    ]
                }
            }
        }

        class FakeField:
            def __init__(self):
                self.fills = []

            def wait_for(self, **kwargs):
                pass

            def click(self):
                pass

            def fill(self, text):
                self.fills.append(text)

        class FakePage:
            def __init__(self, outcomes):
                self.outcomes = iter(outcomes)
                self.field = FakeField()
                self.goto_timeouts = []

            def goto(self, url, **kwargs):
                self.goto_timeouts.append(kwargs.get("timeout"))

            def locator(self, selector):
                return SimpleNamespace(first=self.field)

            @contextmanager
            def expect_response(self, predicate, timeout=None):
                outcome = next(self.outcomes)
                holder = SimpleNamespace(value=None)
                yield holder
                if isinstance(outcome, Exception):
                    raise outcome
                holder.value = SimpleNamespace(json=lambda: outcome)

        page = FakePage([PlaywrightTimeoutError("timeout"), payload])
        results = scrape_trip._suggestions(page, "Peymeinade", timeout=20)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["cityId"], 48275)
        self.assertEqual(page.field.fills, ["Peymeinade", "", "Peymeinade"])
        self.assertEqual(page.goto_timeouts, [45000])

        failing_page = FakePage([PlaywrightTimeoutError("timeout")] * 4)
        with self.assertRaises(PlaywrightTimeoutError):
            scrape_trip._suggestions(failing_page, "Peymeinade", timeout=20)
        self.assertEqual(failing_page.field.fills, ["Peymeinade", "", "Peymeinade", "", "Peymeinade", "", "Peymeinade"])


class KayakTests(unittest.TestCase):
    def test_find_city_and_url(self):
        payloads = {
            "Peymeinade": [
                {"id": "89267", "loctype": "city", "ctid": 89267, "cc": "FR", "cityonly": "Peymeinade"},
            ],
            "Grasse": [
                {"id": "1", "loctype": "hotel", "ctid": 43800, "cc": "FR", "cityonly": "Grasse"},
                {"id": "2", "loctype": "city", "ctid": 999, "cc": "US", "cityonly": "Grasse"},
                {"id": "43800", "loctype": "city", "ctid": 43800, "cc": "FR", "cityonly": "Grasse"},
            ],
        }
        fake_get = lambda url, params=None, **kwargs: _fake_response(payloads.get((params or {}).get("where"), []))
        with patch.object(scrape_kayak.requests, "get", side_effect=fake_get):
            self.assertEqual(scrape_kayak.find_city("Peymeinade"), "Peymeinade,France-c89267")
            self.assertEqual(scrape_kayak.find_city("Grasse"), "Grasse,France-c43800")
            self.assertIsNone(scrape_kayak.find_city("Atlantide"))

        self.assertEqual(
            scrape_kayak.build_search_url("Peymeinade,France-c89267", date(2026, 7, 31), date(2026, 8, 1), 2),
            "https://www.kayak.fr/hotels/Peymeinade,France-c89267/2026-07-31/2026-08-01/2adults;map?sort=rank_a",
        )


if __name__ == "__main__":
    unittest.main()
