"""Form checks for a grouped reading, and the page that starts it."""
import os
import sys
import threading
import time
import unittest
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import data_folder
from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from hotelrates import bulk_fetch, database, history, veille_competitive
from hotelrates.ui import fetch, fetch_page, settings
from hotelrates.ui.formats import NBSP, euros, plural, short_day


def iso(offset):
    return (date.today() + timedelta(days=offset)).isoformat()


def form(**changes):
    hotels = [hotel.short for hotel in database.read_hotels() if not hotel.mon_hotel]
    values = {
        "premiere_nuit": iso(0), "derniere_nuit": iso(6), "jours": list(range(7)),
        "hotels": hotels, "adultes": [2], "methodes": list(veille_competitive.METHODS), "scripts": 3, "delai": 2,
    }
    return values | changes


def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


class FetchFormTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        database.fill_database()

    def refused(self, **changes):
        with self.assertRaises(settings.Refused) as refusal:
            fetch.checked(form(**changes))
        return refusal.exception.fields or str(refusal.exception)

    def test_each_refusal(self):
        self.assertEqual(self.refused(premiere_nuit=iso(-1)), {"premiere_nuit": "Une nuit passée n'a plus de prix"})
        self.assertEqual(self.refused(premiere_nuit=""), {"premiere_nuit": "Date attendue, par exemple 2027-03-15"})
        self.assertEqual(self.refused(derniere_nuit=iso(-1), premiere_nuit=iso(0)), {"derniere_nuit": "Avant la première nuit"})
        self.assertEqual(self.refused(derniere_nuit=iso(701))["derniere_nuit"], "Au plus dans 700 jours")
        self.assertEqual(self.refused(jours=[]), {"jours": "Choisir au moins un jour"})
        self.assertEqual(self.refused(hotels=[]), {"hotels": "Choisir au moins un hôtel"})
        self.assertEqual(self.refused(hotels=["Missing"]), {"hotels": "Hôtel retiré de la liste : Missing"})
        self.assertEqual(self.refused(adultes=[]), {"adultes": "Choisir au moins un nombre d'adultes"})
        self.assertEqual(set(self.refused(adultes=[5])), {"adultes"})
        self.assertEqual(set(self.refused(scripts=0)), {"scripts"})
        self.assertEqual(set(self.refused(scripts=7)), {"scripts"})
        self.assertEqual(set(self.refused(delai=0.5)), {"delai"})
        self.assertEqual(set(self.refused(delai=61)), {"delai"})
        both = self.refused(jours=[], hotels=[])
        self.assertEqual(set(both), {"jours", "hotels"})
        self.assertEqual(self.refused(methodes=[]), {"methodes": "Choisir au moins une méthode"})
        self.assertEqual(self.refused(methodes=["booking"]), {"methodes": "Méthode inconnue : booking"})
        missing = self.refused(methodes=["direct"], hotels=["LaPoste", "Casabella"])
        self.assertIn("Pas de site lu pour LaPoste", missing["methodes"])

    def test_weekday_filter_and_target_order(self):
        monday = date.today()
        while monday.weekday() != 0:
            monday += timedelta(days=1)
        sunday = monday + timedelta(days=6)
        targets, scripts, delay, methods = fetch.checked(form(
            premiere_nuit=monday.isoformat(), derniere_nuit=sunday.isoformat(), jours=[0, 2],
            hotels=["Casabella", "LaPoste"], adultes=[3, 1], methodes=["agoda"],
        ))
        self.assertEqual((scripts, delay, methods), (3, 2, ["agoda"]))
        nights = [monday, monday + timedelta(days=2)]
        hotels = [hotel.short for hotel in database.read_hotels() if hotel.short in ("Casabella", "LaPoste")]
        expected = [(night, hotel, adults) for night in nights for hotel in hotels for adults in (1, 3)]
        self.assertEqual([(target.night, target.hotel, target.adults) for target in targets], expected)
        self.assertEqual(self.refused(
            premiere_nuit=monday.isoformat(), derniere_nuit=monday.isoformat(), jours=[1],
        ), {"jours": "Aucune nuit pour ces jours"})

    def test_too_many_readings(self):
        hotels = [hotel.short for hotel in database.read_hotels()]
        message = self.refused(derniere_nuit=iso(699), hotels=hotels, adultes=[1, 2, 3, 4])
        self.assertIn("relevés au plus à la fois", message)

    def test_describe_duration_status_and_grid(self):
        text = fetch.describe(form())
        self.assertIn(plural(56, "relevé"), text)
        self.assertIn(plural(7, "nuit"), text)
        self.assertIn(plural(8, "hôtel"), text)
        self.assertIn(fetch.duration(bulk_fetch.estimate(56, 3, 2, list(veille_competitive.METHODS))), text)
        self.assertEqual(fetch.describe(form(jours=[])), "")
        many = fetch.describe(form(adultes=[1, 2, 3]))
        self.assertIn("nombres d'adultes", many)
        self.assertEqual(fetch.duration(20), "moins d'une minute")
        self.assertEqual(fetch.duration(300), f"environ 5{NBSP}min")
        self.assertEqual(fetch.duration(4800), f"environ 1{NBSP}h 20")
        self.assertEqual(fetch.duration(3600), f"environ 1{NBSP}h")

        entered = threading.Event()
        release = threading.Event()

        def stuck(hotel, night, adults, methods):
            entered.set()
            release.wait(5)
            return 80, "xotelo"

        hotels = {hotel.short: hotel for hotel in database.read_hotels()}
        targets = [bulk_fetch.Target(date.today(), "LaPoste", 2), bulk_fetch.Target(date.today(), "Casabella", 2)]
        with patch.object(veille_competitive, "fetch_reading", side_effect=stuck):
            run = bulk_fetch.start(targets, hotels, 1, 0, ("xotelo",))
            self.assertTrue(entered.wait(2))
            level, title, detail = fetch.status(run)
            self.assertEqual(level, "unknown")
            self.assertIn("Relevé en cours", title)
            rows = fetch.grid_rows(run, 2)
            self.assertEqual(rows[0]["hotel-LaPoste"]["kind"], "waiting")
            self.assertEqual(rows[0]["hotel-LaPoste"]["text"], "…")
            run.stop()
            self.assertEqual(fetch.grid_rows(run, 2)[0]["hotel-Casabella"]["text"], "")
            release.set()
            wait_until(lambda: run.done >= 1)
            wait_until(lambda: run._alive == 0)
        bulk_fetch._current = None

        class Fake:
            running = False
            stopped = None
            done = 3
            total = 3
            def counts(self):
                return 2, 1, 0, 0
            def remaining_seconds(self):
                return 0

        self.assertEqual(fetch.status(Fake())[:2], ("ok", "Relevé terminé"))
        Fake.counts = lambda self: (1, 0, 0, 1)
        self.assertEqual(fetch.status(Fake())[0], "warning")
        Fake.stopped = "asked"
        Fake.running = False
        Fake.done = 1
        Fake.total = 3
        self.assertEqual(fetch.status(Fake())[1], "Relevé arrêté : 1 sur 3")
        Fake.stopped = "failures"
        level, title, detail = fetch.status(Fake())
        self.assertEqual(level, "error")
        self.assertIn("10 échecs de suite", title)
        self.assertIn("moins de scripts", detail)

        class Done:
            running = False
            stopped = None
            targets = [bulk_fetch.Target(date.today(), "LaPoste", 2), bulk_fetch.Target(date.today(), "Casabella", 2)]
            results = {
                bulk_fetch.Target(date.today(), "LaPoste", 2): bulk_fetch.Result(88, "agoda", None),
                bulk_fetch.Target(date.today(), "Casabella", 2): bulk_fetch.Result(None, "xotelo", None),
            }
        rows = fetch.grid_rows(Done(), 2)
        self.assertEqual(rows[0]["label"], short_day(date.today()))
        self.assertEqual(rows[0]["hotel-LaPoste"], {"text": euros(88), "note": "Agoda", "kind": "price"})
        self.assertEqual(rows[0]["hotel-Casabella"]["kind"], "none")
        Done.results[bulk_fetch.Target(date.today(), "LaPoste", 2)] = bulk_fetch.Result(None, None, None, True)
        self.assertEqual(fetch.grid_rows(Done(), 2)[0]["hotel-LaPoste"]["kind"], "failed")
        Done.results[bulk_fetch.Target(date.today(), "LaPoste", 2)] = bulk_fetch.Result(None, None, None)
        self.assertEqual(fetch.grid_rows(Done(), 2)[0]["hotel-LaPoste"], {"text": "Introuvable", "note": "", "kind": "missing"})
        Done.results[bulk_fetch.Target(date.today(), "LaPoste", 2)] = bulk_fetch.Result(90, "xotelo", None)
        self.assertEqual(fetch.grid_rows(Done(), 2)[0]["hotel-LaPoste"]["note"], "Xotelo")

    def test_booking_form_order_describe_refusal_columns_and_cents(self):
        # Booking seul : hôtels et méthodes peuvent être vides.
        targets, scripts, delay, methods = fetch.checked(form(
            premiere_nuit=iso(0), derniere_nuit=iso(1), hotels=[], methodes=[], adultes=[3, 1], booking=True,
        ))
        self.assertEqual((scripts, delay, methods), (3, 2, []))
        self.assertEqual(
            [(t.night, t.hotel, t.adults, t.booking) for t in targets],
            [
                (date.today(), "Aroma", 1, True),
                (date.today(), "Aroma", 3, True),
                (date.today() + timedelta(days=1), "Aroma", 1, True),
                (date.today() + timedelta(days=1), "Aroma", 3, True),
            ],
        )
        # Booking seul avec méthode = ["direct"] : sans effet car aucun hôtel tiré au sort.
        targets_direct, *_ = fetch.checked(form(
            premiere_nuit=iso(0), derniere_nuit=iso(0), hotels=[], methodes=["direct"], booking=True,
        ))
        self.assertEqual(len(targets_direct), 1)
        # Booking avec hôtels : par nuit, les hôtels puis Booking, adultes croissants à l'intérieur.
        mixed, *_ = fetch.checked(form(
            premiere_nuit=iso(0), derniere_nuit=iso(0), hotels=["LaPoste"], adultes=[2, 1], booking=True,
        ))
        self.assertEqual(
            [(t.hotel, t.adults, t.booking) for t in mixed],
            [("LaPoste", 1, False), ("LaPoste", 2, False), ("Aroma", 1, True), ("Aroma", 2, True)],
        )
        # Textes de describe.
        with_hotels = fetch.describe(form(booking=True))
        self.assertTrue(with_hotels.startswith(f"{plural(63, 'relevé')} ({plural(7, 'nuit')} × {plural(8, 'hôtel')}, et mes prix Booking), "), with_hotels)
        only_booking = fetch.describe(form(hotels=[], methodes=[], booking=True))
        self.assertTrue(only_booking.startswith(f"{plural(7, 'relevé')} ({plural(7, 'nuit')}, mes prix Booking), "), only_booking)
        multi_adults = fetch.describe(form(adultes=[1, 2], booking=True))
        self.assertIn(f"{plural(8, 'hôtel')} × {plural(2, 'nombre')} d'adultes, et mes prix Booking", multi_adults)
        only_multi = fetch.describe(form(hotels=[], methodes=[], adultes=[1, 2], booking=True))
        self.assertIn(f"{plural(7, 'nuit')} × {plural(2, 'nombre')} d'adultes, mes prix Booking", only_multi)
        # columns, grid_rows et prix à 2 décimales (rond sans décimale).
        day = date.today()
        class Mixed:
            running = False
            stopped = None
            targets = [
                bulk_fetch.Target(day, "LaPoste", 2),
                bulk_fetch.Target(day, "Aroma", 2, booking=True),
            ]
            results = {
                bulk_fetch.Target(day, "LaPoste", 2): bulk_fetch.Result(88.0, "xotelo", None),
                bulk_fetch.Target(day, "Aroma", 2, booking=True): bulk_fetch.Result(73.4, "booking", None),
            }
        self.assertEqual(fetch.columns(Mixed()), {"hotel-LaPoste": "LaPoste", "booking": "Mon prix Booking"})
        rows = fetch.grid_rows(Mixed(), 2)
        self.assertEqual(rows[0]["hotel-LaPoste"], {"text": euros(88), "note": "Xotelo", "kind": "price"})
        self.assertEqual(rows[0]["booking"], {"text": euros(73.4, 2), "note": "Booking", "kind": "price"})
        # Refus si mon hôtel n'a pas de page Booking.
        with database.open_session() as session:
            session.get(database.Hotel, "panorama").url_booking = None
        self.assertEqual(
            self.refused(hotels=[], methodes=[], booking=True),
            {"hotels": "Pas de page Booking pour mon hôtel : la remplir dans Paramètres, Mon hôtel"},
        )


class PageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(data_folder())
        database.fill_database()
        self.enterContext(patch.dict(os.environ, PYTEST_CURRENT_TEST=self.id()))
        self.addCleanup(self.stop_runs)

    def stop_runs(self):
        run = bulk_fetch.current()
        if run is not None:
            run.stop()
            wait_until(lambda: run._alive == 0)
        bulk_fetch._current = None

    @asynccontextmanager
    async def user(self):
        async with user_simulation(fetch_page.page) as user:
            await user.open("/")
            await user.should_see("Récupérer les prix")
            await user.should_see("Site de l'hôtel : seulement pour")
            yield user

    async def test_default_form_fetches_and_saves_prices(self):
        with patch.object(veille_competitive, "fetch_reading", return_value=(91, "xotelo")):
            async with self.user() as user:
                await user.should_see("relevés")
                user.find("Dernière nuit").clear().type(iso(0))
                for hotel in database.read_hotels():
                    if hotel.short != "LaPoste":
                        box = user.find(hotel.name if not hotel.mon_hotel else f"{hotel.name} (mon prix public)")
                        element, = box.elements
                        if element.value:
                            box.click()
                    if hotel.mon_hotel:
                        booking_box = user.find(f"{hotel.name} (mes prix sur Booking)")
                        booking_el, = booking_box.elements
                        if booking_el.value:
                            booking_box.click()
                delay, = user.find("Délai entre chaque relevé d'un script").elements
                delay.value = 1
                user.find(marker="fetch").click()
                await user.should_see("Relevé terminé", retries=40)
                table, = user.find(ui.table).elements
                self.assertEqual(table.rows[0]["hotel-LaPoste"]["text"], euros(91))
        found = history.competitor_prices(iso(0), iso(0), "LaPoste")
        self.assertEqual(found["prix"].tolist(), [91])

    async def test_a_refusal_is_shown_and_nothing_starts(self):
        async with self.user() as user:
            for day in ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."):
                user.find(day).click()
            user.find(marker="fetch").click()
            await user.should_see("Relevé non lancé")
            self.assertIsNone(bulk_fetch.current())

    async def test_stop_and_reopening_the_page(self):
        entered = threading.Event()
        release = threading.Event()

        def stuck(hotel, night, adults, methods):
            entered.set()
            release.wait(8)
            return 77, "xotelo"

        with patch.object(veille_competitive, "fetch_reading", side_effect=stuck):
            async with self.user() as user:
                user.find("Dernière nuit").clear().type(iso(0))
                for hotel in database.read_hotels():
                    if hotel.short != "LaPoste":
                        box = user.find(hotel.name if not hotel.mon_hotel else f"{hotel.name} (mon prix public)")
                        element, = box.elements
                        if element.value:
                            box.click()
                    if hotel.mon_hotel:
                        booking_box = user.find(f"{hotel.name} (mes prix sur Booking)")
                        booking_el, = booking_box.elements
                        if booking_el.value:
                            booking_box.click()
                delay, = user.find("Délai entre chaque relevé d'un script").elements
                delay.value = 1
                user.find(marker="fetch").click()
                self.assertTrue(entered.wait(3))
                await user.should_see("Relevé en cours", retries=20)
                fetch_button, = user.find(marker="fetch").elements
                self.assertFalse(fetch_button.enabled)
            async with self.user() as user:
                await user.should_see("Relevé en cours", retries=20)
                fetch_button, = user.find(marker="fetch").elements
                self.assertFalse(fetch_button.enabled)
                user.find(marker="stop").click()
                await user.should_see("Relevé arrêté", retries=20)
        release.set()

    async def test_checked_methods_are_passed_to_fetch_reading(self):
        seen = []

        def fetch_reading(hotel, night, adults, methods):
            seen.append(tuple(methods))
            return 91, "xotelo"

        with patch.object(veille_competitive, "fetch_reading", side_effect=fetch_reading):
            async with self.user() as user:
                user.find("Dernière nuit").clear().type(iso(0))
                for hotel in database.read_hotels():
                    if hotel.short != "LaPoste":
                        box = user.find(hotel.name if not hotel.mon_hotel else f"{hotel.name} (mon prix public)")
                        element, = box.elements
                        if element.value:
                            box.click()
                    if hotel.mon_hotel:
                        booking_box = user.find(f"{hotel.name} (mes prix sur Booking)")
                        booking_el, = booking_box.elements
                        if booking_el.value:
                            booking_box.click()
                user.find("Site de l'hôtel").click()
                user.find("Agoda").click()
                user.find("Trip.com").click()
                delay, = user.find("Délai entre chaque relevé d'un script").elements
                delay.value = 1
                user.find(marker="fetch").click()
                await user.should_see("Relevé terminé", retries=40)
        self.assertEqual(seen, [("xotelo",)])

    async def test_booking_only_after_unchecking_all(self):
        mine = database.my_hotel()
        with (
            patch.object(veille_competitive, "fetch_reading", side_effect=AssertionError("must not call fetch_reading")),
            patch.object(veille_competitive, "fetch_booking", return_value=(73.4, "booking")),
        ):
            async with self.user() as user:
                user.find("Dernière nuit").clear().type(iso(0))
                user.find("Tout cocher").click()
                user.find("Tout décocher").click()
                user.find(f"{mine.name} (mes prix sur Booking)").click()
                delay, = user.find("Délai entre chaque relevé d'un script").elements
                delay.value = 1
                user.find(marker="fetch").click()
                await user.should_see("Relevé terminé", retries=40)
                table, = user.find(ui.table).elements
                self.assertEqual([col["label"] for col in table.columns], ["Nuit", "Mon prix Booking"])
                self.assertEqual(table.rows[0]["booking"]["text"], euros(73.4, 2))
        self.assertEqual(history.my_booking_prices(iso(0), iso(0), adults=2)["prix"].tolist(), [73.4])


if __name__ == "__main__":
    unittest.main()
