"""Competitor prices: pick a plausible source, never lose a known price."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import FakeWorksheet, captured_logs, data_folder, night, use_hotels, use_worksheets
from hotelrates import database, history, scheduler, veille_competitive
from hotelrates.models import Hotel
from hotelrates.scraper import scrape_agoda, scrape_trip, xotelo
from hotelrates.scraper.scrape_trip import parse_euros

HOTELS = {"LaPoste": "g1-d1", "IbisCannes": "g1-d2", "IbisMouans": "g1-d3"}


class SheetTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.feuille1 = FakeWorksheet("Feuille1", [
            ["  ", "maj", "LaPoste", "IbisCannes", "IbisMouans"],
            [night(-1), "", "", "", ""],
            [night(0), "", 70, 80, 90],
            [night(1), "", 71, 81, 91],
        ])
        self.enterContext(use_hotels(**HOTELS))
        self.enterContext(use_worksheets(self.feuille1))
        self.before = [list(row) for row in self.feuille1.grid]

    def fetch(self, price, source="xotelo"):
        return patch.object(veille_competitive, "fetch_price", return_value=(price, source))

    def test_a_failed_refresh_keeps_the_known_price(self):
        with self.fetch(0, None):
            scheduler.schedule_update_random_price("key", 30)
            scheduler.schedule_find_price_today("key")
        self.assertEqual(self.feuille1.grid, self.before)
        self.assertTrue(history.competitor_prices().empty)

    def test_no_offer_records_null_and_keeps_the_sheet_unchanged(self):
        with self.fetch(None, "xotelo"):
            scheduler.schedule_find_price_today("key")
        self.assertEqual(self.feuille1.grid, self.before)
        found = history.competitor_prices()
        self.assertEqual(sorted(found["hotel"]), ["IbisCannes", "IbisMouans", "LaPoste"])
        self.assertTrue(found["prix"].isna().all())
        self.assertEqual(found["source"].unique().tolist(), ["xotelo"])

    def test_only_the_refreshed_price_is_written(self):
        with self.fetch(99) as fetch:
            scheduler.schedule_update_random_price("key", 1)
        self.assertEqual(len(self.feuille1.written), 1)
        self.assertEqual(fetch.call_args.args[2].strftime("%d/%m/%Y"), night(0))
        self.assertIn(99, self.feuille1.grid[2])

    def test_today_is_refreshed_for_every_hotel(self):
        with self.fetch(99):
            scheduler.schedule_find_price_today("key")
        self.assertEqual(self.feuille1.grid[2], [night(0), "", 99, 99, 99])
        self.assertEqual(self.feuille1.grid[3], self.before[3])

    def test_blank_and_absurd_prices_are_fetched_again(self):
        for value in ("", 4545):
            self.feuille1.grid[3][3] = value
            with self.fetch(82):
                scheduler.schedule_fill_one_missing_price_random("key")
            self.assertEqual(self.feuille1.grid, self.before[:3] + [[night(1), "", 71, 82, 91]])

    def test_nothing_is_fetched_when_nothing_is_missing(self):
        with self.fetch(99) as fetch:
            scheduler.schedule_fill_one_missing_price_random("key")
        fetch.assert_not_called()

    def test_a_new_hotel_gets_its_column(self):
        with use_hotels(**HOTELS, Casabella="g1-d4"), self.fetch(99):
            scheduler.schedule_find_price_today("key")
        self.assertEqual(self.feuille1.column("Casabella")[night(0)], 99)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())

    def test_an_absurd_price_falls_back_to_the_next_source(self):
        with (
            patch.object(xotelo, "lowest_price", return_value=4545),
            patch.object(veille_competitive, "_agoda_price", return_value=0),
            patch.object(veille_competitive, "_trip_price", return_value=95) as trip,
        ):
            found = veille_competitive.fetch_price("IbisCannes", "g1-d2", night(0))
            self.assertEqual(found, (95, "trip"))
        trip.assert_called_once()

    def test_xotelo_failure_and_absurd_price_record_nothing_when_others_fail(self):
        day = veille_competitive.date(2027, 5, 12)
        for effect in (ConnectionError("coupure"), 4545):
            kwargs = {"side_effect": effect} if isinstance(effect, Exception) else {"return_value": effect}
            with (
                patch.object(xotelo, "lowest_price", **kwargs),
                patch.object(veille_competitive, "_agoda_price", return_value=0),
                patch.object(veille_competitive, "_trip_price", return_value=0),
                captured_logs(),
            ):
                self.assertEqual(veille_competitive.fetch_price("LaPoste", "g1380878-d2184159", day), (0, None))
                veille_competitive.find_price({"LaPoste": "g1380878-d2184159"}, day)
        self.assertTrue(history.competitor_prices().empty)

    def test_xotelo_no_offer_records_null_when_other_sources_find_nothing(self):
        day = veille_competitive.date(2027, 5, 12)
        with (
            patch.object(xotelo, "lowest_price", return_value=None),
            patch.object(veille_competitive, "_agoda_price", return_value=0),
            patch.object(veille_competitive, "_trip_price", return_value=0),
        ):
            self.assertEqual(veille_competitive.fetch_price("LaPoste", "g1380878-d2184159", day), (None, "xotelo"))
            df = veille_competitive.find_price({"LaPoste": "g1380878-d2184159"}, day)
        self.assertTrue(pd.isna(df.loc[pd.Timestamp(day), "LaPoste"]))
        found = history.competitor_prices(day, day, "LaPoste")
        self.assertEqual(len(found), 1)
        self.assertTrue(pd.isna(found["prix"].iloc[0]))
        self.assertEqual(found["source"].iloc[0], "xotelo")

    def test_xotelo_no_offer_uses_agoda_price_when_found(self):
        day = veille_competitive.date(2027, 5, 12)
        with (
            patch.object(xotelo, "lowest_price", return_value=None),
            patch.object(veille_competitive, "_agoda_price", return_value=88),
            patch.object(veille_competitive, "_trip_price") as trip,
        ):
            self.assertEqual(veille_competitive.fetch_price("LaPoste", "g1380878-d2184159", day), (88, "agoda"))
        trip.assert_not_called()

    def test_agoda_and_trip_receive_hotel_name_and_ville(self):
        day = veille_competitive.date(2027, 5, 12)
        with (
            patch.object(xotelo, "lowest_price", return_value=None),
            patch.object(scrape_agoda, "hotel_price", return_value=None) as agoda,
            patch.object(scrape_trip, "hotel_price", return_value=scrape_trip.HotelPrice("Hôtel de La Poste", "", 79)) as trip,
        ):
            self.assertEqual(veille_competitive.fetch_price("LaPoste", "g1380878-d2184159", day), (79, "trip"))
        agoda.assert_called_once_with("Hotel de la Poste", "Peymeinade", day, headless=True)
        trip.assert_called_once_with("Hotel de la Poste", "Peymeinade", day)

    def test_added_hotel_with_ville_is_searched_on_agoda(self):
        day = veille_competitive.date(2027, 5, 12)
        with database.open_session() as session:
            session.add(Hotel(id="mimosas", name="Hôtel des Mimosas", ville="Grasse", short="Mimosas", id_tripadvisor="g187224-d1"))
        with (
            patch.object(xotelo, "lowest_price", return_value=None),
            patch.object(scrape_agoda, "hotel_price", return_value=scrape_agoda.HotelPrice("Hôtel des Mimosas", "Grasse", 88)) as agoda,
            patch.object(scrape_trip, "hotel_price") as trip,
        ):
            self.assertEqual(veille_competitive.fetch_price("Mimosas", "g187224-d1", day), (88, "agoda"))
        agoda.assert_called_once_with("Hôtel des Mimosas", "Grasse", day, headless=True)
        trip.assert_not_called()

    def test_hotel_without_ville_skips_agoda_and_trip(self):
        day = veille_competitive.date(2027, 5, 12)
        with database.open_session() as session:
            session.add(Hotel(id="f1", name="F1", short="F1", id_tripadvisor="g187247-d507525"))
        with (
            patch.object(xotelo, "lowest_price", return_value=None),
            patch.object(scrape_agoda, "hotel_price") as agoda,
            patch.object(scrape_trip, "hotel_price") as trip,
        ):
            self.assertEqual(veille_competitive.fetch_price("F1", "g187247-d507525", day), (None, "xotelo"))
            self.assertEqual(veille_competitive.fetch_price("Inconnu", "g0-d0", day), (None, "xotelo"))
        agoda.assert_not_called()
        trip.assert_not_called()

    def test_xotelo_takes_the_lowest_full_price(self):
        seen = []

        def run_with(payload, status=200):
            def handler(request):
                seen.append(dict(request.url.params))
                return httpx.Response(status, json=payload)

            return patch.object(xotelo, "r", httpx.Client(transport=httpx.MockTransport(handler)))

        day = veille_competitive.date(2027, 5, 12)
        rates = [
            {"name": "Vio.com", "rate": None},
            {"name": "Agoda.com", "rate": 85, "tax": None},
            {"name": "Booking.com", "rate": 80, "tax": 10},
            {"name": "Trip.com", "rate": 0},
        ]
        with run_with({"result": {"rates": rates}}):
            self.assertEqual(
                xotelo.rates("g1-d1", day),
                [xotelo.Rate("Booking.com", 88.0), xotelo.Rate("Agoda.com", 93.5)],
            )
            self.assertEqual(xotelo.cost("g1-d1", day), 88)
            self.assertEqual(xotelo.lowest_price("g1-d1", day, adults=3), 88)
        self.assertEqual([params["adults"] for params in seen], ["2", "2", "3"])

        with run_with({"result": {"rates": [{"name": "ibis", "rate": 78, "tax": None}]}}):
            self.assertEqual(xotelo.rates("g1-d1", day), [xotelo.Rate("ibis", 85.8)])
            self.assertEqual(xotelo.lowest_price("g1-d1", day), 86)

        with run_with({"result": {"rates": [
            {"name": "ZenHotels.com", "rate": 60},
            {"name": "Booking.com", "rate": 75},
        ]}}):
            self.assertEqual(
                xotelo.rates("g1-d1", day),
                [xotelo.Rate("ZenHotels.com", 66.0), xotelo.Rate("Booking.com", 82.5)],
            )
            self.assertEqual(xotelo.lowest_price("g1-d1", day), 83)

        with run_with({"result": {"rates": [{"name": "Vio.com", "rate": 60}]}}):
            self.assertEqual(len(xotelo.rates("g1-d1", day)), 1)
            self.assertIsNone(xotelo.lowest_price("g1-d1", day))
            self.assertEqual(xotelo.cost("g1-d1", day), 0)

        for site in ("Official Site", "B&B Hotels", "ibis", "ibis Budget"):
            with self.subTest(site=site), run_with({"result": {"rates": [{"name": site, "rate": 50}]}}):
                self.assertEqual(xotelo.lowest_price("g1-d1", day), 55)

        with run_with({"result": {"rates": []}}):
            self.assertEqual(xotelo.rates("g1-d1", day), [])
            self.assertEqual(xotelo.cost("g1-d1", day), 0)
            self.assertIsNone(xotelo.lowest_price("g1-d1", day, adults=1))

        with run_with({"error": "unknown hotel", "result": None}):
            self.assertEqual(xotelo.cost("g1-d1", day), 0)
            with self.assertRaises(TypeError):
                xotelo.lowest_price("g1-d1", day, adults=4)

        with run_with({"error": "down"}, status=500):
            self.assertEqual(xotelo.cost("g1-d1", day), 0)
            with self.assertRaises(httpx.HTTPStatusError):
                xotelo.lowest_price("g1-d1", day, adults=2)

    def test_update_prices_by_adults_reads_four_for_mine_and_three_for_others(self):
        hotels = [
            Hotel(id="aroma", name="Hotel Panorama", short="Aroma", id_tripadvisor="g1-d0", mon_hotel=True),
            Hotel(id="laposte", name="Hotel de la Poste", short="LaPoste", id_tripadvisor="g1-d1", concurrent=True),
            Hotel(id="esprit", name="Esprit", short="Esprit", id_tripadvisor="g1-d2", concurrent=False),
        ]
        calls = []

        def fake_lowest(key, night, adults=2):
            calls.append((key, adults))
            if key == "g1-d1" and adults == 3:
                return 2500  # absurd, must be skipped
            if key == "g1-d2" and adults == 4:
                return None  # no offer, must be saved as NULL
            return 50 + adults * 10

        with (
            patch.object(database, "first_hotels", lambda: hotels),
            patch.object(xotelo, "lowest_price", side_effect=fake_lowest),
        ):
            chosen_night, count = veille_competitive.update_prices_by_adults(30)

        self.assertEqual(count, 9)  # 4 for Aroma + 2 for LaPoste (3 skipped) + 3 for Esprit (4 is None)
        self.assertEqual(sorted(calls), [
            ("g1-d0", 1), ("g1-d0", 2), ("g1-d0", 3), ("g1-d0", 4),
            ("g1-d1", 1), ("g1-d1", 3), ("g1-d1", 4),
            ("g1-d2", 1), ("g1-d2", 3), ("g1-d2", 4),
        ])
        for adults, expected in (
            (1, {"Aroma": 60.0, "LaPoste": 60.0, "Esprit": 60.0}),
            (2, {"Aroma": 70.0}),
            (3, {"Aroma": 80.0, "Esprit": 80.0}),
        ):
            found = history.latest_prices(chosen_night, chosen_night, adults=adults, sent=False).set_index("hotel")["prix"].to_dict()
            self.assertEqual(found, expected)
        four = history.latest_prices(chosen_night, chosen_night, adults=4, sent=False).set_index("hotel")
        self.assertEqual(four.loc["Aroma", "prix"], 90.0)
        self.assertTrue(four["prix"].isna().loc["Esprit"])

    def test_night_without_offer_is_not_picked_again_immediately(self):
        hotels = [
            Hotel(id="aroma", name="Hotel Panorama", short="Aroma", id_tripadvisor="g1-d0", mon_hotel=True),
            Hotel(id="laposte", name="Hotel de la Poste", short="LaPoste", id_tripadvisor="g1-d1", concurrent=True),
        ]
        with (
            patch.object(database, "first_hotels", lambda: hotels),
            patch.object(xotelo, "lowest_price", return_value=None),
        ):
            first_night, count = veille_competitive.update_prices_by_adults(10)
            second_night, _ = veille_competitive.update_prices_by_adults(10)
        self.assertEqual(count, 7)
        self.assertEqual(second_night, first_night + pd.Timedelta(days=1))

    def test_update_prices_by_adults_tolerates_one_failing_hotel_and_raises_if_all_fail(self):
        hotels = [
            Hotel(id="aroma", name="Hotel Panorama", short="Aroma", id_tripadvisor="g1-d0", mon_hotel=True),
            Hotel(id="laposte", name="Hotel de la Poste", short="LaPoste", id_tripadvisor="g1-d1", concurrent=True),
        ]

        def one_fails(key, night, adults=2):
            if key == "g1-d1" and adults == 3:
                raise ConnectionError("xotelo coupé")
            return 70 + adults

        with (
            patch.object(database, "first_hotels", lambda: hotels),
            patch.object(xotelo, "lowest_price", side_effect=one_fails),
            captured_logs() as logs,
        ):
            chosen_night, count = veille_competitive.update_prices_by_adults(10)
        self.assertEqual(count, 5)  # 4 for Aroma + 1 (adults=1) kept for LaPoste before error on 3
        self.assertTrue(any("LaPoste" in line for line in logs), logs)
        self.assertEqual(set(history.latest_prices(chosen_night, chosen_night, adults=1, sent=False)["hotel"]), {"Aroma", "LaPoste"})
        self.assertEqual(set(history.latest_prices(chosen_night, chosen_night, adults=4, sent=False)["hotel"]), {"Aroma"})

        with (
            patch.object(database, "first_hotels", lambda: hotels),
            patch.object(xotelo, "lowest_price", side_effect=ConnectionError("tout coupé")),
            captured_logs(),
            self.assertRaisesRegex(RuntimeError, "aucun hôtel"),
        ):
            veille_competitive.update_prices_by_adults(10)
        # Next night (day+1) was picked and nothing was saved for it.
        next_night = chosen_night + veille_competitive.pd.Timedelta(days=1)
        self.assertTrue(history.latest_prices(next_night, next_night, adults=1, sent=False).empty)

    def test_trip_amounts(self):
        amounts = {"177 €": 177, "1\u202f234 €": 1234, "89,50\xa0€": 89.5, "1.234 €": None, "Complet": None, "": None}
        self.assertEqual({text: parse_euros(text) for text in amounts}, amounts)


if __name__ == "__main__":
    unittest.main()
