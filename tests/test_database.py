"""The hotels and the settings of the database, and what the scheduler does with them."""
import os
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import schedule
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, FakeWorksheet, captured_logs, change_settings, data_folder, night, use_worksheets
from hotelrates import database, history, price, scheduler, veille_competitive
from hotelrates.limits import price_bounds
from hotelrates.models import Hotel, Settings


class HotelsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.addCleanup(schedule.clear)

    def test_the_first_start_fills_the_database(self):
        with patch.object(scheduler, "read_clients", return_value={}):
            scheduler.load_clients()
        with closing(sqlite3.connect(history.db_path())) as db:
            rows = db.execute("SELECT short, mon_hotel, concurrent FROM hotel ORDER BY rowid").fetchall()
        self.assertEqual(rows, [("Aroma", 1, 0), *((short, 0, 1) for short in COMPETITORS), ("EspritDAzur", 0, 0)])
        self.assertEqual(database.read_hotels(), database.first_hotels())

    def test_changes_survive_a_restart(self):
        with database.open_session() as session:
            session.get(Hotel, "espritdazur").note_booking = 9.1
            session.delete(session.get(Hotel, "casabella"))
            session.add(Hotel(id="f1", name="F1", short="F1", id_tripadvisor="g187247-d507525"))
        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(logs, [])
        found = {hotel.short: hotel for hotel in database.read_hotels()}
        self.assertEqual(found["EspritDAzur"].note_booking, 9.1)
        self.assertNotIn("Casabella", found)
        self.assertEqual(list(database.followed())[-1], "F1")
        self.assertNotIn("F1", database.competitors())

    def test_only_competitors_count_in_my_price(self):
        def my_price():
            df = pd.DataFrame(index=[pd.Timestamp.now().normalize() + pd.Timedelta(days=100)])
            df[["maj", "Dispo", "Libre", "Aroma"]] = [None, 32, 32, 77]
            df[COMPETITORS] = [60, 70, 80, 90, 100, 110, 120]
            df["EspritDAzur"] = 50
            return price.calcul_price_df(df)["Aroma"].iloc[0]

        self.assertEqual(my_price(), 82.5)
        with database.open_session() as session:
            session.get(Hotel, "espritdazur").concurrent = True
        with captured_logs() as logs:
            self.assertEqual(my_price(), 76.25)
        self.assertEqual(logs, [])

    def test_hotels_that_do_not_count_are_followed_too(self):
        sheet = FakeWorksheet("Feuille1", [["  ", "maj", "Aroma"], [night(0), "", 80]])
        with use_worksheets(sheet), patch.object(veille_competitive, "fetch_price", return_value=(75, "xotelo")) as fetch:
            scheduler.schedule_find_price_today("key")
        self.assertEqual(sheet.grid[0], ["  ", "maj", "Aroma", *COMPETITORS, "EspritDAzur"])
        self.assertEqual(sheet.grid[1], [night(0), "", 80, *[75] * 8])
        self.assertIn(("EspritDAzur", "g187234-d197206"), [call.args[:2] for call in fetch.call_args_list])

    def test_the_own_site_of_a_hotel_comes_first(self):
        with database.open_session() as session:
            session.get(Hotel, "casabella").direct = "scrape_casabella"
        with patch.object(veille_competitive, "_direct_price", return_value=90) as direct:
            self.assertEqual(veille_competitive.fetch_price("Casabella", "g666506-d6869362", None), (90, "direct"))
        direct.assert_called_once_with("scrape_casabella", None)

    def test_impossible_values_are_refused_and_nothing_is_saved(self):
        for wrong in ({"note_google": 8.4}, {"note_booking": 11}, {"etoiles": 6}, {"chambres": 0},
                      {"mon_hotel": True}, {"short": "LaPoste"}):
            with self.assertRaises(IntegrityError, msg=wrong), database.open_session() as session:
                session.get(Hotel, "bellaudiere").name = "Changé"
                session.get(Hotel, "casabella").sqlmodel_update(wrong)
        self.assertEqual(database.read_hotels(), database.first_hotels())

    def test_reading_never_writes(self):
        self.assertEqual(database.read_hotels(), database.first_hotels())
        self.assertFalse(history.db_path().exists())

        history.save_competitor_price("2027-05-12", "LaPoste", 80, "xotelo")  # a database older than the table
        before = history.db_path().read_bytes()
        self.assertEqual(database.read_hotels(), database.first_hotels())
        self.assertEqual(history.db_path().read_bytes(), before)

        database.fill_database()
        self.assertEqual(history.competitor_prices()["prix"].tolist(), [80])

    def test_a_broken_database_is_told_and_the_last_known_values_are_kept(self):
        broken = b"ceci n'est pas une base SQLite" * 100
        history.db_path().write_bytes(broken)
        with captured_logs() as logs:
            database.fill_database()
            self.assertEqual(database.competitors(), COMPETITORS)
        self.assertTrue(logs[0].startswith("ERROR Hôtels et réglages non enregistrés dans la base"), logs)
        self.assertEqual(logs[1], "ERROR Table hotel illisible, dernières valeurs connues gardées: file is not a database\n")

        history.db_path().unlink()
        change_settings(prix_min=60)
        with database.open_session() as session:
            session.delete(session.get(Hotel, "casabella"))
        self.assertEqual((price_bounds(), len(database.competitors())), ((60, 600), 6))
        history.db_path().write_bytes(broken)
        with captured_logs():
            self.assertEqual((price_bounds(), len(database.competitors())), ((60, 600), 6))


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.enterContext(patch.dict(os.environ))
        for name in ("MIN_PRICE", "MAX_PRICE"):
            os.environ.pop(name, None)
        self.enterContext(patch.object(scheduler, "_applied_settings", None))
        self.enterContext(patch.object(scheduler, "start_history"))
        schedule.clear()
        self.addCleanup(schedule.clear)

    def jobs(self):
        """{job: interval in minutes, or time of the day}"""
        return {
            scheduler._job_name(job.job_func): f"{job.at_time:%H:%M}" if job.at_time else
            (job.interval, job.latest) if job.latest else job.interval
            for job in schedule.get_jobs()
        }

    def test_env_only_gives_the_first_price_limits(self):
        os.environ.update(MIN_PRICE="50", MAX_PRICE="400")
        self.assertEqual(price_bounds(), (50, 400))
        database.fill_database()
        os.environ.update(MIN_PRICE="70", MAX_PRICE="800")
        self.assertEqual(price_bounds(), (50, 400))

    def test_impossible_settings_are_refused(self):
        for wrong in ({"prix_min": 700}, {"prix_min": 0}, {"minutes_calcul": 0}, {"jours_suivis": 0}, {"id": 2},
                      {"heure_ce_soir": "25:00"}, {"heure_ce_soir": "1:10"}):
            with self.assertRaises(IntegrityError, msg=wrong):
                change_settings(**wrong)
        self.assertEqual(database.read_settings(), Settings())

    def test_the_scheduler_follows_the_settings(self):
        scheduler.load_clients()
        first = {
            "watch_config": 2, "cleanup": "00:05", "watch_settings": 1, "yield_revenue": 10, "update_random_price": 10,
            "fill_one_missing_price_random": (7, 13), "find_price_today": "01:10",
        }
        self.assertEqual((self.jobs(), len(schedule.get_jobs())), (first, len(first)))
        planned = schedule.get_jobs(scheduler.ADJUSTABLE)

        with captured_logs() as logs:
            scheduler.watch_settings()
        self.assertEqual(logs, [])
        self.assertEqual(list(map(id, schedule.get_jobs(scheduler.ADJUSTABLE))), list(map(id, planned)))  # countdowns go on

        change_settings(minutes_calcul=20, minutes_releve=5, minutes_prix_manquant=60, heure_ce_soir="03:30", jours_suivis=30)
        with captured_logs() as logs:
            scheduler.watch_settings()
        self.assertEqual(len(logs), 1)
        self.assertEqual((self.jobs(), len(schedule.get_jobs())), (first | {
            "yield_revenue": 20, "update_random_price": 5, "fill_one_missing_price_random": (42, 78), "find_price_today": "03:30",
        }, len(first)))
        reading, = [job for job in schedule.get_jobs() if scheduler._job_name(job.job_func) == "update_random_price"]
        self.assertEqual(reading.job_func.args[1], 30)

    def test_the_price_limits_apply_to_the_next_computation(self):
        df = pd.DataFrame({"maj": "[900]", "Dispo": 32, "Libre": 32, "Aroma": 80}, index=[pd.Timestamp.now().normalize()])
        self.assertEqual(price.calcul_price_df(df.copy())["Aroma"].iloc[0], 600)
        change_settings(prix_max=250)
        self.assertEqual(price.calcul_price_df(df.copy())["Aroma"].iloc[0], 250)


class ModelTests(unittest.TestCase):
    def test_a_hotel_is_only_followed_unless_told_otherwise(self):
        with data_folder(), database.open_session() as session:
            session.add(Hotel(id="f1", name="F1", short="F1", id_tripadvisor="g187247-d507525"))
            session.flush()
            hotel = session.exec(select(Hotel).where(Hotel.id == "f1")).one()
            self.assertEqual((hotel.concurrent, hotel.mon_hotel), (False, False))
            self.assertEqual({hotel.url_expedia, hotel.direct, hotel.etoiles, hotel.chambres, hotel.note_booking, hotel.note_google}, {None})


if __name__ == "__main__":
    unittest.main()
