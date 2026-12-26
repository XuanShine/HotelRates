"""Competitor prices: pick a plausible source, never lose a known price."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import FakeWorksheet, night, use_worksheets
from hotelrates import scheduler, veille_competitive
from hotelrates.scraper import xotelo
from hotelrates.scraper.scrape_trip_grasse import parse_euros

HOTELS = {"LaPoste": "g1-d1", "IbisCannes": "g1-d2", "IbisMouans": "g1-d3"}


class SheetTests(unittest.TestCase):
    def setUp(self):
        self.feuille1 = FakeWorksheet("Feuille1", [
            ["  ", "maj", "LaPoste", "IbisCannes", "IbisMouans"],
            [night(-1), "", "", "", ""],
            [night(0), "", 70, 80, 90],
            [night(1), "", 71, 81, 91],
        ])
        hotels = FakeWorksheet("configHotelsConcurrents", [["nom", "clé"], *HOTELS.items(), ["", ""]])
        self.enterContext(use_worksheets(self.feuille1, hotels))
        self.before = [list(row) for row in self.feuille1.grid]

    def fetch(self, price):
        return patch.object(veille_competitive, "fetch_price", return_value=(price, "xotelo"))

    def test_a_failed_refresh_keeps_the_known_price(self):
        with self.fetch(0):
            scheduler.schedule_update_random_price("key", 30)
            scheduler.schedule_find_price_today("key")
        self.assertEqual(self.feuille1.grid, self.before)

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
        with patch.dict(HOTELS, Casabella="g1-d4"):
            self.setUp()
        with self.fetch(99):
            scheduler.schedule_find_price_today("key")
        self.assertEqual(self.feuille1.column("Casabella")[night(0)], 99)


class SourceTests(unittest.TestCase):
    def test_an_absurd_price_falls_back_to_the_next_source(self):
        with (
            patch.object(xotelo, "cost", return_value=4545),
            patch.object(veille_competitive, "_agoda_price", return_value=0),
            patch.object(veille_competitive, "_trip_price", return_value=95) as trip,
        ):
            found = veille_competitive.fetch_price("IbisCannes", "g1-d2", night(0))
            self.assertEqual(found, (95, "trip"))
        trip.assert_called_once()

    def test_xotelo_takes_the_lowest_full_price(self):
        def cost(payload):
            transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
            with patch.object(xotelo, "r", httpx.Client(transport=transport)):
                return xotelo.cost("g1-d1", veille_competitive.date(2027, 5, 12))

        rates = [{"rate": None}, {"rate": 80, "tax": 10}, {"rate": 85, "tax": None}, {"rate": 0}]
        self.assertEqual(cost({"result": {"rates": rates}}), 85)
        self.assertEqual(cost({"result": {"rates": []}}), 0)
        self.assertEqual(cost({"error": "unknown hotel", "result": None}), 0)

    def test_trip_amounts(self):
        amounts = {"177 €": 177, "1\u202f234 €": 1234, "89,50\xa0€": 89.5, "1.234 €": None, "Complet": None, "": None}
        self.assertEqual({text: parse_euros(text) for text in amounts}, amounts)


if __name__ == "__main__":
    unittest.main()
