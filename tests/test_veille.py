"""Competitor prices: pick a plausible source, never lose a known price."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import captured_logs, change_settings, data_folder, fill_readings, night, use_hotels
from hotelrates import database, history, scheduler, veille_competitive
from hotelrates.nights import calendar
from hotelrates.models import Hotel
from hotelrates.scraper import scrape_agoda, scrape_trip, xotelo
from hotelrates.scraper.scrape_trip import parse_euros

HOTELS = {"LaPoste": "g1-d1", "IbisCannes": "g1-d2", "IbisMouans": "g1-d3"}


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.enterContext(use_hotels(**HOTELS))
        veille_competitive._attempts.clear()
        database.fill_database()
        change_settings(jours_vente=5, jours_suivis=5)

    def fetch(self, price, source="xotelo"):
        return patch.object(veille_competitive, "fetch_price", return_value=(price, source))

    def test_a_failed_refresh_records_nothing(self):
        with self.fetch(0, None):
            scheduler.update_oldest_price(5)
            scheduler.find_price_today()
        self.assertTrue(history.competitor_prices().empty)

    def test_no_offer_records_null(self):
        with self.fetch(None, "xotelo"):
            scheduler.find_price_today()
        found = history.competitor_prices()
        self.assertEqual(sorted(found["hotel"]), ["IbisCannes", "IbisMouans", "LaPoste"])
        self.assertTrue(found["prix"].isna().all())
        self.assertEqual(found["source"].unique().tolist(), ["xotelo"])

    def test_only_the_oldest_pair_is_refreshed(self):
        nights = calendar(5)
        fill_readings(nights, list(HOTELS), 70)
        with database.open_session() as session:
            session.connection().exec_driver_sql(
                "UPDATE prixhotel SET releve_le = '2026-01-01 10:00:00' WHERE nuit = ? AND hotel = 'IbisCannes'",
                (nights[2].strftime("%Y-%m-%d"),),
            )
        with self.fetch(99) as fetch:
            scheduler.update_oldest_price(5)
        self.assertEqual(fetch.call_args.args[0], "IbisCannes")
        self.assertEqual(pd.Timestamp(fetch.call_args.args[2]).normalize(), nights[2])

    def test_today_is_refreshed_for_every_hotel(self):
        with self.fetch(99):
            scheduler.find_price_today()
        found = history.competitor_prices(calendar(1)[0], calendar(1)[0])
        self.assertEqual(sorted(found["prix"].tolist()), [99, 99, 99])

    def test_missing_and_absurd_prices_are_fetched_again(self):
        nights = calendar(5)
        fill_readings(nights, list(HOTELS), 70)
        history.save_competitor_price(nights[1], "IbisCannes", 4545, "xotelo")
        with self.fetch(82) as fetch:
            scheduler.fill_missing_price()
        self.assertEqual(fetch.call_args.args[0], "IbisCannes")

    def test_nothing_is_fetched_when_nothing_is_missing(self):
        fill_readings(calendar(5), list(HOTELS), 70)
        with self.fetch(99) as fetch, captured_logs() as logs:
            scheduler.fill_missing_price()
        fetch.assert_not_called()
        self.assertTrue(any("Aucun prix manquant" in line for line in logs), logs)

    def test_a_failed_pair_does_not_starve_the_queue(self):
        calls = []

        def fetch(hotel, tr_key, night):
            calls.append((pd.Timestamp(night).normalize(), hotel))
            return (0, None) if hotel == "LaPoste" and pd.Timestamp(night).normalize() == calendar(5)[0] else (80, "xotelo")

        with patch.object(veille_competitive, "fetch_price", fetch):
            scheduler.update_oldest_price(5)
            scheduler.update_oldest_price(5)
        self.assertNotEqual(calls[1], calls[0])

    def test_a_new_hotel_is_followed(self):
        from hotelrates.models import Hotel
        with database.open_session() as session:
            session.add(Hotel(id="casabella", name="Casabella", short="Casabella", id_tripadvisor="g1-d4", concurrent=True))
        with self.fetch(99):
            scheduler.find_price_today()
        self.assertIn("Casabella", set(history.competitor_prices()["hotel"]))


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.enterContext(patch.object(veille_competitive, "_read_direct", return_value=0))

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
                veille_competitive.find_price(day, ["LaPoste"])
        self.assertTrue(history.competitor_prices().empty)

    def test_xotelo_no_offer_records_null_when_other_sources_find_nothing(self):
        day = veille_competitive.date(2027, 5, 12)
        with (
            patch.object(xotelo, "lowest_price", return_value=None),
            patch.object(veille_competitive, "_agoda_price", return_value=0),
            patch.object(veille_competitive, "_trip_price", return_value=0),
        ):
            self.assertEqual(veille_competitive.fetch_price("LaPoste", "g1380878-d2184159", day), (None, "xotelo"))
            saved = veille_competitive.find_price(day, ["LaPoste"])
        self.assertEqual(saved, 1)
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
        agoda.assert_called_once_with("Hotel de la Poste", "Peymeinade", day, headless=True, adults=2)
        trip.assert_called_once_with("Hotel de la Poste", "Peymeinade", day, adults=2)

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
        agoda.assert_called_once_with("Hôtel des Mimosas", "Grasse", day, headless=True, adults=2)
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

    def hotel(self, short="LaPoste"):
        database.fill_database()
        return next(row for row in database.read_hotels() if row.short == short)

    def test_fetch_reading_follows_the_drawn_order(self):
        hotel = self.hotel()
        day = pd.Timestamp("2027-05-12")
        seen = []

        def reader(name, price):
            def read(hotel, night, adults):
                seen.append((name, adults))
                return price
            return read

        with (
            patch.dict(veille_competitive.METHODS, {
                "xotelo": reader("xotelo", 0), "agoda": reader("agoda", 88), "trip": reader("trip", 70),
            }),
            patch.object(veille_competitive.random, "sample", return_value=["trip", "xotelo", "agoda"]),
        ):
            self.assertEqual(veille_competitive.fetch_reading(hotel, day, 3), (70, "trip"))
        self.assertEqual(seen, [("trip", 3)])

    def test_fetch_reading_tries_the_next_method_after_an_error_or_a_missing_price(self):
        hotel = self.hotel()
        day = pd.Timestamp("2027-05-12")
        calls = []

        def xotelo_read(hotel, night, adults):
            calls.append("xotelo")
            raise ConnectionError("coupure")

        def agoda_read(hotel, night, adults):
            calls.append("agoda")
            return 0

        def trip_read(hotel, night, adults):
            calls.append("trip")
            return 91

        with (
            patch.dict(veille_competitive.METHODS, {"xotelo": xotelo_read, "agoda": agoda_read, "trip": trip_read}),
            patch.object(veille_competitive.random, "sample", return_value=["xotelo", "agoda", "trip"]),
            captured_logs(),
        ):
            self.assertEqual(veille_competitive.fetch_reading(hotel, day), (91, "trip"))
        self.assertEqual(calls, ["xotelo", "agoda", "trip"])

    def test_fetch_reading_never_tries_the_same_method_twice_and_only_chosen_ones(self):
        hotel = self.hotel()
        calls = []

        def reader(name):
            def read(hotel, night, adults):
                calls.append(name)
                return 0
            return read

        with (
            patch.dict(veille_competitive.METHODS, {
                "xotelo": reader("xotelo"), "agoda": reader("agoda"), "trip": reader("trip"),
            }),
            patch.object(veille_competitive.random, "sample", side_effect=lambda items, n: list(items)),
        ):
            self.assertEqual(veille_competitive.fetch_reading(hotel, pd.Timestamp("2027-05-12"), methods=("agoda", "trip")), (0, None))
        self.assertEqual(calls, ["agoda", "trip"])

    def test_fetch_reading_keeps_a_xotelo_night_without_offer(self):
        hotel = self.hotel()
        with patch.dict(veille_competitive.METHODS, {
            "xotelo": lambda hotel, night, adults: None,
            "agoda": lambda hotel, night, adults: 0,
            "trip": lambda hotel, night, adults: 0,
        }):
            self.assertEqual(veille_competitive.fetch_reading(hotel, pd.Timestamp("2027-05-12")), (None, "xotelo"))

    def test_fetch_reading_raises_when_no_method_answers(self):
        hotel = self.hotel()

        def fail(hotel, night, adults):
            raise ConnectionError("coupure")

        with patch.dict(veille_competitive.METHODS, {"xotelo": fail, "agoda": fail}), captured_logs():
            with self.assertRaises(veille_competitive.NoAnswer):
                veille_competitive.fetch_reading(hotel, pd.Timestamp("2027-05-12"), methods=("xotelo", "agoda"))

    def test_fetch_reading_passes_adults_and_skips_agoda_without_a_city(self):
        hotel = self.hotel()
        day = pd.Timestamp("2027-05-12")
        with patch.object(xotelo, "lowest_price", return_value=101) as lowest:
            self.assertEqual(veille_competitive.fetch_reading(hotel, day, 4, methods=("xotelo",)), (101, "xotelo"))
        lowest.assert_called_once_with(hotel.id_tripadvisor, day, 4)

        bare = Hotel(id="f1", name="F1", short="F1", id_tripadvisor="g1-d9")
        with patch.object(scrape_agoda, "hotel_price") as agoda:
            self.assertEqual(veille_competitive._read_agoda(bare, day, 3), 0)
        agoda.assert_not_called()

    def test_fetch_price_still_tries_xotelo_then_agoda_then_trip(self):
        day = veille_competitive.date(2027, 5, 12)
        order = []
        with (
            patch.object(xotelo, "lowest_price", side_effect=lambda *args, **kwargs: order.append("xotelo") or None),
            patch.object(veille_competitive, "_agoda_price", side_effect=lambda *args: order.append("agoda") or 0),
            patch.object(veille_competitive, "_trip_price", side_effect=lambda *args: order.append("trip") or 77),
        ):
            self.assertEqual(veille_competitive.fetch_price("LaPoste", "g1380878-d2184159", day), (77, "trip"))
        self.assertEqual(order, ["xotelo", "agoda", "trip"])

    def test_plausible_price_rounds_half_up(self):
        self.assertEqual(veille_competitive._plausible_price(85.5), 86)
        self.assertEqual(veille_competitive._plausible_price(85.4), 85)

    def test_fetch_price_keeps_the_cheaper_of_the_official_site_and_xotelo(self):
        day = veille_competitive.date(2027, 5, 12)
        with (
            patch.object(veille_competitive, "_read_direct", return_value=70),
            patch.object(veille_competitive, "_xotelo_price", return_value=90),
        ):
            self.assertEqual(veille_competitive.fetch_price("Casabella", "g666506-d6869362", day), (70, "direct"))
        with (
            patch.object(veille_competitive, "_read_direct", return_value=95),
            patch.object(veille_competitive, "_xotelo_price", return_value=80),
        ):
            self.assertEqual(veille_competitive.fetch_price("Casabella", "g666506-d6869362", day), (80, "xotelo"))

    def test_an_official_price_far_below_every_known_price_is_ignored(self):
        day = veille_competitive.date(2026, 12, 27)
        database.fill_database()
        hotel = next(row for row in database.read_hotels() if row.short == "Bellaudiere")
        read_direct = veille_competitive.METHODS["direct"]  # la vraie lecture, remplacée dans setUp
        reservit = patch("hotelrates.scraper.scrape_reservit.lowest_price", return_value=30.0)
        with reservit:
            self.assertEqual(read_direct(hotel, day), 30)  # rien à quoi le comparer
            # Ni un ancien prix du site lui-même, ni un autre hôtel, ne sert de repère.
            history.save_competitor_price(night(1), "Bellaudiere", 30, "direct")
            history.save_competitor_price(night(2), "Bellaudiere", 75, "xotelo")
            history.save_competitor_price(night(3), "Bellaudiere", None, "xotelo")
            history.save_competitor_price(night(4), "EspritDAzur", 33, "xotelo")
            with captured_logs() as logs:
                self.assertEqual(read_direct(hotel, day), 0)
            self.assertTrue(any("trop bas: 30 €" in line for line in logs), logs)
            # Écarté n'est pas « complet » : les autres sites sont interrogés, puis rien n'est inventé.
            with (
                patch.object(veille_competitive, "_read_direct", read_direct),
                patch.object(veille_competitive, "_agoda_price", return_value=0),
                patch.object(veille_competitive, "_trip_price", return_value=0),
                captured_logs(),
            ):
                for found, expected in ((None, (None, "xotelo")), (80, (80, "xotelo")), (0, (0, None))):
                    with patch.object(veille_competitive, "_xotelo_price", return_value=found):
                        self.assertEqual(veille_competitive.fetch_price("Bellaudiere", "g1", day), expected)
        for price in (38.0, 73.0):
            with patch("hotelrates.scraper.scrape_reservit.lowest_price", return_value=price):
                self.assertEqual(read_direct(hotel, day), price)

    def test_fetch_price_falls_back_when_the_official_site_fails(self):
        day = veille_competitive.date(2027, 5, 12)
        with (
            patch.object(veille_competitive, "_read_direct", side_effect=RuntimeError("coupure")),
            patch.object(veille_competitive, "_xotelo_price", return_value=88),
            captured_logs(),
        ):
            self.assertEqual(veille_competitive.fetch_price("Casabella", "g666506-d6869362", day), (88, "xotelo"))

    def test_fetch_price_reports_no_offer_from_xotelo_then_the_official_site(self):
        day = veille_competitive.date(2027, 5, 12)
        with (
            patch.object(veille_competitive, "_read_direct", return_value=None),
            patch.object(veille_competitive, "_xotelo_price", return_value=None),
            patch.object(veille_competitive, "_agoda_price", return_value=0),
            patch.object(veille_competitive, "_trip_price", return_value=0),
        ):
            self.assertEqual(veille_competitive.fetch_price("Casabella", "g666506-d6869362", day), (None, "xotelo"))
        with (
            patch.object(veille_competitive, "_read_direct", return_value=None),
            patch.object(veille_competitive, "_xotelo_price", return_value=0),
            patch.object(veille_competitive, "_agoda_price", return_value=0),
            patch.object(veille_competitive, "_trip_price", return_value=0),
        ):
            self.assertEqual(veille_competitive.fetch_price("Casabella", "g666506-d6869362", day), (None, "direct"))
        with (
            patch.object(veille_competitive, "_read_direct", return_value=0),
            patch.object(veille_competitive, "_xotelo_price", return_value=0),
            patch.object(veille_competitive, "_agoda_price", return_value=0),
            patch.object(veille_competitive, "_trip_price", return_value=0),
        ):
            self.assertEqual(veille_competitive.fetch_price("Casabella", "g666506-d6869362", day), (0, None))

    def test_fetch_reading_can_use_the_official_site(self):
        database.fill_database()
        hotel = next(row for row in database.read_hotels() if row.short == "Casabella")
        with (
            patch.dict(veille_competitive.METHODS, {"direct": lambda hotel, night, adults: 77}),
            patch.object(veille_competitive.random, "sample", return_value=["direct"]),
        ):
            self.assertEqual(veille_competitive.fetch_reading(hotel, pd.Timestamp("2027-05-12"), 2, methods=("direct",)), (77, "direct"))

    def test_trip_amounts(self):
        amounts = {"177 €": 177, "1\u202f234 €": 1234, "89,50\xa0€": 89.5, "1.234 €": None, "Complet": None, "": None}
        self.assertEqual({text: parse_euros(text) for text in amounts}, amounts)

    def test_fetch_booking_keeps_cents_none_and_refuses_missing_url(self):
        mine = self.hotel("Aroma")
        day = pd.Timestamp("2027-02-12")
        with patch("hotelrates.scraper.scrape_booking.lowest_price", return_value=73.4) as lowest:
            self.assertEqual(veille_competitive.fetch_booking(mine, day, adults=3), (73.4, "booking"))
        lowest.assert_called_once_with(mine.url_booking, day.date(), 3)
        with patch("hotelrates.scraper.scrape_booking.lowest_price", return_value=None):
            self.assertEqual(veille_competitive.fetch_booking(mine, day), (None, "booking"))
        other = self.hotel("LaPoste")
        with self.assertRaises(veille_competitive.NoAnswer):
            veille_competitive.fetch_booking(other, day)


if __name__ == "__main__":
    unittest.main()
