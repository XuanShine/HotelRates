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

from hotelrates.scraper import scrape_accor, scrape_agoda, scrape_booking, scrape_kayak, scrape_reservit, scrape_siteminder, scrape_trip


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

    def test_hotel_price_passes_adults(self):
        seen = {}

        @contextmanager
        def fake_browser(headless=True):
            yield None

        def fake_price(page, name, ville, checkin, checkout, adults=2, rooms=1):
            seen["adults"] = adults
            return scrape_agoda.HotelPrice(name, ville, 80)

        with (
            patch.object(scrape_agoda, "find_city", return_value=10550),
            patch.object(scrape_agoda, "_browser_page", fake_browser),
            patch.object(scrape_agoda, "_price_on_page", side_effect=fake_price),
        ):
            scrape_agoda.hotel_price("Hotel X", "Grasse", date(2026, 7, 31), adults=3)
        self.assertEqual(seen["adults"], 3)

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

    def test_hotel_price_passes_adults(self):
        fake_page = MagicMock()
        fake_page.wait_for_selector.side_effect = PlaywrightTimeoutError("timeout")

        @contextmanager
        def fake_browser():
            yield fake_page

        place = {"type": "H", "id": 1, "name": "Hotel X", "ville": "Grasse", "cityId": 10550, "provinceId": 1, "countryId": 31}
        with (
            patch.object(scrape_trip, "_browser_page", fake_browser),
            patch.object(scrape_trip, "build_params", wraps=scrape_trip.build_params) as build,
        ):
            scrape_trip._PLACES[("Hotel X", "Grasse")] = place
            self.assertIsNone(scrape_trip.hotel_price("Hotel X", "Grasse", date(2026, 7, 31), adults=1))
        self.assertEqual(build.call_args.kwargs["adults"], 1)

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


def _http(payload, status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    response.raise_for_status.side_effect = None if status == 200 else Exception(f"HTTP {status}")
    if status != 200:
        response.raise_for_status.side_effect = httpx_error(status)
    return response


def httpx_error(status):
    error = Exception(f"HTTP {status}")
    return error


class OfficialSiteTests(unittest.TestCase):
    def test_reservit_price_unavailable_and_http_error(self):
        night = date(2027, 2, 5)
        with patch.object(scrape_reservit.httpx, "get", return_value=_http({"bestPrice_unFormatted": 85.5})) as get:
            self.assertEqual(scrape_reservit.lowest_price("233/477513", night, 3), 85.5)
        self.assertEqual(get.call_args.kwargs["params"]["roomAge1"], "40,40,40")
        with patch.object(scrape_reservit.httpx, "get", return_value=_http({"bestPrice_unFormatted": -1.0})):
            self.assertIsNone(scrape_reservit.lowest_price("233/477513", night))
        failing = _http({}, 500)
        failing.raise_for_status.side_effect = RuntimeError("HTTP 500")
        with patch.object(scrape_reservit.httpx, "get", return_value=failing):
            with self.assertRaises(RuntimeError):
                scrape_reservit.lowest_price("233/477513", night)

    def test_siteminder_keeps_rooms_large_enough_and_checks_the_night(self):
        scrape_siteminder._capacities.clear()
        night = date(2027, 2, 5)
        rooms = {"data": {"roomTypes": [{"uuid": "109426", "maxOccupancy": 2}, {"uuid": "big", "maxOccupancy": 3}]}}
        quotes = {"data": {"quoteSets": [{
            "roomTypeId": "109426", "available": 11,
            "quotes": [{"available": 11, "errors": [], "breakdown": [{"date": "2027-02-05"}],
                        "summary": {"extraAdults": {"amount": 0}, "price": {"gross": 45.9}}}],
        }, {
            "roomTypeId": "big", "available": 2,
            "quotes": [{"available": 2, "errors": [], "breakdown": [{"date": "2027-02-05"}],
                        "summary": {"extraAdults": {"amount": 10}, "price": {"gross": 70}}}],
        }]}}

        def fake_get(url, params=None, **kwargs):
            payload = rooms if params["operationName"] == "roomTypes" else quotes
            return _http(payload)

        with patch.object(scrape_siteminder.httpx, "get", side_effect=fake_get):
            self.assertEqual(scrape_siteminder.lowest_price("HotelEspritdAzurdirect/15760", night, 2), 45.9)
            self.assertEqual(scrape_siteminder.lowest_price("HotelEspritdAzurdirect/15760", night, 3), 80.0)
        quotes["data"]["quoteSets"][1]["quotes"][0]["breakdown"][0]["date"] = "2027-02-06"
        with patch.object(scrape_siteminder.httpx, "get", side_effect=fake_get):
            with self.assertRaises(RuntimeError):
                scrape_siteminder.lowest_price("HotelEspritdAzurdirect/15760", night, 3)
        with patch.object(scrape_siteminder.httpx, "get", return_value=_http({"errors": [{"message": "no"}]})):
            with self.assertRaises(RuntimeError):
                scrape_siteminder._room_caps("x", "2027-02-05", "2027-02-06")

    def test_accor_public_price_without_city_tax(self):
        night = date(2027, 1, 22)
        offer = {
            "dateIn": "2027-01-22", "occupancy": {"adults": 2},
            "pricing": {
                "currency": "EUR",
                "main": {"amount": 55.03, "categories": ["MEMBER_RATE"]},
                "alternative": {"amount": 57.79, "categories": ["STANDARD"]},
                "deduction": [{"percent": 5, "type": "MEMBER_RATE"}],
            },
        }
        data = {"hotelOffers": {"offersSelection": {"offers": [offer]}, "availability": {"status": "AVAILABLE"}}}
        self.assertEqual(scrape_accor._lowest({"dateIn": "2027-01-22"}, data, night, 2), 55.2)
        with self.assertRaises(RuntimeError):
            scrape_accor._lowest({"dateIn": "2027-01-21"}, data, night, 2)
        empty = {"hotelOffers": {"offersSelection": {"offers": []}, "availability": {"status": "UNAVAILABLE"}}}
        self.assertIsNone(scrape_accor._lowest({"dateIn": "2027-01-22"}, empty, night, 2))
        bad = {"hotelOffers": {"offersSelection": {"offers": [offer | {"pricing": {"currency": "USD"}}]},
                               "availability": {"status": "AVAILABLE"}}}
        with self.assertRaises(RuntimeError):
            scrape_accor._lowest({"dateIn": "2027-01-22"}, bad, night, 2)
        with self.assertRaises(RuntimeError):
            scrape_accor._lowest({"dateIn": "2027-01-22"}, {}, night, 2)

    def test_agoda_prices_without_city_tax(self):
        payload = {"data": {"citySearch": {"properties": [{
            "content": {"informationSummary": {"localeName": "Hotel A", "defaultName": "Hotel A", "displayName": "A"}},
            "pricing": {"offers": [{"roomOffers": [{"room": {"pricing": [{"price": {"perNight": {
                "exclusive": {"display": 62.4}, "inclusive": {"display": 72.92},
            }}}]}}]}]},
        }, {
            "content": {"informationSummary": {"localeName": "Loueur"}},
            "pricing": {"offers": [{"roomOffers": [{"room": {"pricing": [{"price": {"perNight": {
                "exclusive": {"display": 169.92}, "inclusive": {"display": 172.06},
            }}}]}}]}]},
        }]}}}
        prices = scrape_agoda._prices_without_city_tax(payload)
        self.assertEqual(prices["Hotel A"], 68.64)
        self.assertEqual(prices["Loueur"], 172.06)
        self.assertEqual(scrape_agoda._prices_without_city_tax({}), {})

    def test_trip_prices_without_city_tax(self):
        self.assertEqual(scrape_trip.parse_euros("1 234,50 €"), 1234.50)
        layer = {
            "payAtHotel": {"items": [{"title": "Taxe de séjour", "content": "4,02 €"}]},
            "total": {"content": "72,78 €"},
        }
        hotel = {"hotelInfo": {"nameInfo": {"name": "Hotel A"}}, "roomInfo": [{"priceInfoLayer": layer}]}
        blob = 'xx:' + __import__("json").dumps([{"initListData": {"hotelList": [hotel]}}])
        html = '<script>self.__next_f.push([1,' + __import__("json").dumps("priceInfoLayer\n" + blob) + '])</script>'
        # Build a simpler HTML payload the parser can read.
        text = "meta\n1:" + __import__("json").dumps({"hotelList": [hotel]})
        html = "<script>self.__next_f.push([1," + __import__("json").dumps(text) + "])</script>"
        found = scrape_trip._prices_without_city_tax(html)
        self.assertEqual(found["Hotel A"], (72.78, 68.76))
        layer["payAtHotel"]["items"] = []
        text = "1:" + __import__("json").dumps({"hotelList": [hotel]})
        html = "<script>self.__next_f.push([1," + __import__("json").dumps(text) + "])</script>"
        self.assertEqual(scrape_trip._prices_without_city_tax(html)["Hotel A"], (72.78, 72.78))
        self.assertEqual(scrape_trip._prices_without_city_tax("<html></html>"), {})

    def test_booking_lowest_price_without_city_tax(self):
        night = date(2027, 2, 12)
        charges = [
            {"type": "percentage__included", "value": "6.67270000000009"},
            {"type": "per_person_per_night__included", "value": "6.00000000000009"},
        ]

        def payload(offers, checkin="2027-02-12", checkout="2027-02-13", currency="EUR"):
            return {"checkin": checkin, "checkout": checkout, "currency": currency, "offers": offers}

        # Taxe de séjour retirée (79.40 -> 73.4), offre 1 personne moins chère ignorée pour 2 adultes.
        offers = [
            {"price": "60.00", "persons": 1, "charges": charges},
            {"price": "79.40", "persons": 2, "charges": charges},
            {"price": "95.00", "persons": 3, "charges": charges},
        ]
        self.assertEqual(scrape_booking._lowest(payload(offers), night, 2), 73.4)
        # Offre 3 personnes acceptée pour 2 adultes.
        triple = [{"price": "85.50", "persons": 3, "charges": [
            {"type": "percentage__included", "value": "7.0"},
            {"type": "per_person_per_night__included", "value": "4.0"},
        ]}]
        self.assertEqual(scrape_booking._lowest(payload(triple), night, 2), 81.5)
        # Liste vide ou aucune chambre assez grande -> None.
        self.assertIsNone(scrape_booking._lowest(payload([]), night, 2))
        self.assertIsNone(scrape_booking._lowest(payload([{"price": "60.00", "persons": 1, "charges": charges}]), night, 2))
        # Mauvaise date, autre devise, taxes non détaillées -> RuntimeError.
        with self.assertRaises(RuntimeError):
            scrape_booking._lowest(payload(offers, checkin="2027-02-13", checkout="2027-02-14"), night, 2)
        with self.assertRaises(RuntimeError):
            scrape_booking._lowest(payload(offers, checkout="2027-02-14"), night, 2)
        with self.assertRaises(RuntimeError):
            scrape_booking._lowest(payload(offers, currency="USD"), night, 2)
        no_vat = [{"price": "79.40", "persons": 2, "charges": [{"type": "per_person_per_night__included", "value": "6.0"}]}]
        with self.assertRaisesRegex(RuntimeError, "détaillé les taxes"):
            scrape_booking._lowest(payload(no_vat), night, 2)


if __name__ == "__main__":
    unittest.main()
