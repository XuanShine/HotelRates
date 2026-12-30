"""The hotels and the settings of the database, and what the scheduler does with them."""
import os
import sqlite3
import sys
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import schedule
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, captured_logs, change_settings, data_folder, fill_readings
from hotelrates import database, history, price, scheduler, veille_competitive
from hotelrates.limits import price_bounds
from hotelrates.models import Hotel, Settings, TypeChambre


class FailingBackup(sqlite3.Connection):
    def backup(self, *args, **kwargs):
        raise OSError("disque plein")


class HotelsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.addCleanup(schedule.clear)

    def test_the_first_start_fills_the_database(self):
        scheduler.plan_jobs()
        with closing(sqlite3.connect(history.db_path())) as db:
            rows = db.execute("SELECT short, mon_hotel, concurrent FROM hotel ORDER BY rowid").fetchall()
        self.assertEqual(rows, [("Aroma", 1, 0), *((short, 0, 1) for short in COMPETITORS), ("EspritDAzur", 0, 0)])
        self.assertEqual(database.read_hotels(), database.first_hotels())

    def test_first_start_creates_price_tables(self):
        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(logs, [])
        self.assertEqual(list(history.db_path().parent.glob("hotelrates-avant-*.db")), [])
        with closing(sqlite3.connect(history.db_path())) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2,))
        self.assertEqual(history.summary()["count"], 0)
        history.save_competitor_price("2027-05-12", "LaPoste", 75, "xotelo")
        history.save_competitor_price("2027-05-13", "LaPoste", 80, "xotelo")
        self.assertEqual(history.competitor_prices()["prix"].tolist(), [75.0, 80.0])

    def test_simultaneous_starts_fill_the_database_without_error(self):
        for _ in range(5):
            with data_folder(), captured_logs() as logs:
                ready = threading.Barrier(4)

                def start():
                    ready.wait()
                    database.fill_database()

                threads = [threading.Thread(target=start) for _ in range(4)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                self.assertEqual(logs, [])
                with closing(sqlite3.connect(history.db_path())) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM hotel").fetchone(), (9,))
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM reglages").fetchone(), (1,))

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
            nuit = pd.Timestamp.now().normalize() + pd.Timedelta(days=100)
            fill_readings([nuit], COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
            history.save_competitor_price(nuit, "EspritDAzur", 50, "xotelo")
            nuits = pd.DataFrame({"maj": "", "libre": 32, "dispo": 32}, index=[nuit])
            market = price.prix_concurrents(history.public_prices(nuit, nuit, adults=2), nuits.index)
            return price.calcul_prix(nuits, market)["prix"].iloc[0]

        self.assertEqual(my_price(), 82.5)
        with database.open_session() as session:
            session.get(Hotel, "espritdazur").concurrent = True
        with captured_logs() as logs:
            self.assertEqual(my_price(), 76.25)
        self.assertEqual(logs, [])

    def test_hotels_that_do_not_count_are_followed_too(self):
        with patch.object(veille_competitive, "fetch_price", return_value=(75, "xotelo")) as fetch:
            scheduler.find_price_today()
        found = set(history.competitor_prices()["hotel"])
        self.assertEqual(found, set(COMPETITORS) | {"EspritDAzur"})
        self.assertIn(("EspritDAzur", "g187234-d197206"), [call.args[:2] for call in fetch.call_args_list])

    def test_the_own_site_of_a_hotel_comes_first(self):
        self.assertEqual(database.find_hotel("Casabella").direct, "scrape_reservit:233/477513")
        self.assertIsNone(database.find_hotel("Inconnu"))
        with (
            patch.object(veille_competitive, "_read_direct", return_value=90),
            patch.object(veille_competitive, "_xotelo_price", return_value=95),
        ):
            self.assertEqual(veille_competitive.fetch_price("Casabella", "g666506-d6869362", None), (90, "direct"))

    def test_migration_adds_ville_and_minutes_adultes_to_an_existing_database(self):
        # Exact schema of commit 7e4d907 (before ville and minutes_adultes existed).
        history.db_path().parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("""
                CREATE TABLE hotel (
                    id VARCHAR NOT NULL,
                    name VARCHAR NOT NULL,
                    short VARCHAR NOT NULL,
                    id_tripadvisor VARCHAR NOT NULL,
                    url_expedia VARCHAR,
                    direct VARCHAR,
                    mon_hotel BOOLEAN NOT NULL,
                    concurrent BOOLEAN NOT NULL,
                    etoiles INTEGER,
                    chambres INTEGER,
                    note_booking FLOAT,
                    note_google FLOAT,
                    PRIMARY KEY (id),
                    UNIQUE (short),
                    UNIQUE (id_tripadvisor),
                    CONSTRAINT mon_hotel_n_est_pas_un_concurrent CHECK (NOT (mon_hotel AND concurrent)),
                    CONSTRAINT etoiles_de_0_a_5 CHECK (etoiles BETWEEN 0 AND 5),
                    CONSTRAINT chambres_positives CHECK (chambres > 0),
                    CONSTRAINT note_booking_sur_10 CHECK (note_booking BETWEEN 0 AND 10),
                    CONSTRAINT note_google_sur_5 CHECK (note_google BETWEEN 0 AND 5)
                )
            """)
            db.execute("""
                CREATE TABLE reglages (
                    id INTEGER NOT NULL,
                    jours_suivis INTEGER NOT NULL,
                    minutes_releve INTEGER NOT NULL,
                    minutes_prix_manquant INTEGER NOT NULL,
                    heure_ce_soir VARCHAR NOT NULL,
                    minutes_calcul INTEGER NOT NULL,
                    prix_min FLOAT NOT NULL,
                    prix_max FLOAT NOT NULL,
                    PRIMARY KEY (id),
                    CONSTRAINT une_seule_ligne CHECK (id = 1),
                    CONSTRAINT jours_positifs CHECK (jours_suivis > 0),
                    CONSTRAINT minutes_positives CHECK (minutes_releve > 0 AND minutes_prix_manquant > 0 AND minutes_calcul > 0),
                    CONSTRAINT heure_valide CHECK (heure_ce_soir GLOB '[01][0-9]:[0-5][0-9]' OR heure_ce_soir GLOB '2[0-3]:[0-5][0-9]'),
                    CONSTRAINT prix_min_sous_prix_max CHECK (prix_min > 0 AND prix_min < prix_max)
                )
            """)
            # Known hotel with user edit (note_booking=9.1) and custom id, known hotel at Peymeinade, user-added hotel;
            # other starter hotels (like casabella) were removed by the user.
            db.executemany(
                "INSERT INTO hotel VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?)",
                [
                    ("panorama", "Hotel Panorama", "Aroma", "g187224-d219923", 1, 0, None, 32, 7.2, 3.2),
                    ("poste_custom", "Hotel de la Poste", "LaPoste", "g1380878-d2184159", 0, 1, None, 13, 7.2, 3.8),
                    ("espritdazur", "Hotel Esprit d'Azur Nice", "EspritDAzur", "g187234-d197206", 0, 0, 3, 37, 9.1, 4.5),
                    ("f1", "F1", "F1", "g187247-d507525", 0, 0, None, None, None, None),
                ],
            )
            db.execute("INSERT INTO reglages VALUES (1, 60, 15, 20, '02:00', 12, 55, 500)")
            db.commit()

        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(logs, [])

        found = {hotel.short: hotel for hotel in database.read_hotels()}
        self.assertEqual(set(found), {"Aroma", "LaPoste", "EspritDAzur", "F1"})
        self.assertEqual(found["Aroma"].ville, "Grasse")
        self.assertEqual(found["LaPoste"].ville, "Peymeinade")
        self.assertEqual((found["EspritDAzur"].ville, found["EspritDAzur"].note_booking), ("Nice", 9.1))
        self.assertIsNone(found["F1"].ville)
        saved = database.read_settings()
        self.assertEqual((saved.minutes_adultes, saved.jours_suivis, saved.prix_min), (30, 60, 55))

        # A second startup never overwrites a city or minutes_adultes edited by the user.
        with database.open_session() as session:
            session.get(Hotel, "espritdazur").ville = "Nice Centre"
            session.get(Hotel, "poste_custom").ville = None
            session.get(Settings, 1).minutes_adultes = 45
        database.fill_database()
        found = {hotel.short: hotel for hotel in database.read_hotels()}
        self.assertEqual(found["EspritDAzur"].ville, "Nice Centre")
        self.assertIsNone(found["LaPoste"].ville)
        self.assertEqual(database.read_settings().minutes_adultes, 45)

    def test_merge_old_tables_from_eea628f(self):
        # Exact schema of commit eea628f, filled in raw SQL.
        def create_old_tables(db):
            db.executescript("""
                CREATE TABLE IF NOT EXISTS prix_concurrents (
                    releve_le TEXT NOT NULL, nuit TEXT NOT NULL, hotel TEXT NOT NULL, prix REAL NOT NULL, source TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mes_prix (
                    releve_le TEXT NOT NULL, nuit TEXT NOT NULL, hotel TEXT NOT NULL, prix REAL,
                    libre INTEGER, dispo INTEGER, maj TEXT, evenement TEXT
                );
                CREATE TABLE IF NOT EXISTS prix_par_adultes (
                    releve_le TEXT NOT NULL, nuit TEXT NOT NULL, hotel TEXT NOT NULL, adultes INTEGER NOT NULL,
                    prix REAL, source TEXT NOT NULL
                );
            """)
            db.executemany(
                "INSERT INTO prix_concurrents VALUES (?, ?, ?, ?, ?)",
                [
                    ("2026-12-20 08:00:00", "2027-05-12", "LaPoste", 70, "xotelo"),
                    ("2026-12-20 08:00:00", "2027-05-12", "LaPoste", 75, "agoda"),  # same key: later rowid wins
                    ("2026-12-21 09:00:00", "2027-05-13", "IbisCannes", 110, "trip"),
                ],
            )
            db.executemany(
                "INSERT INTO prix_par_adultes VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("2026-12-20 10:00:00", "2027-05-12", "Aroma", 2, 88, "xotelo"),
                    ("2026-12-20 10:00:00", "2027-05-12", "LaPoste", 1, 65, "xotelo"),
                    ("2026-12-20 10:00:00", "2027-05-12", "LaPoste", 3, None, "xotelo"),  # no offer: kept
                ],
            )
            db.executemany(
                "INSERT INTO mes_prix VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("2026-12-20 11:00:00", "2027-05-12", "Aroma", 92, 10, 32, "20", "Festival"),
                    ("2026-12-20 12:00:00", "2027-05-12", "Aroma", 92, 8, 32, "20", "Festival"),  # same price, libre changed
                    ("2026-12-20 13:00:00", "2027-05-13", "Aroma", None, 15, 32, None, None),  # NULL price: etatnuit only
                ],
            )
            db.commit()

        # Start from a database with user-edited hotels and settings, then add the old price tables.
        with database.open_session() as session:
            session.get(Hotel, "espritdazur").note_booking = 9.1
            session.get(Settings, 1).prix_min = 55
        with closing(sqlite3.connect(history.db_path())) as db:
            create_old_tables(db)

        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(len(logs), 1, logs)
        self.assertIn("hotelrates-avant-fusion-", logs[0])

        copies = sorted(history.db_path().parent.glob("hotelrates-avant-fusion-*.db"))
        self.assertEqual(len(copies), 1)

        with closing(sqlite3.connect(history.db_path())) as db:
            tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"prixhotel", "etatnuit", "hotel", "reglages"} <= tables)
            self.assertFalse(tables & {"prix_concurrents", "prix_par_adultes", "mes_prix"})
            prices = db.execute(
                "SELECT releve_le, nuit, hotel, prix, source, adulte FROM prixhotel "
                "ORDER BY nuit, hotel, adulte, releve_le"
            ).fetchall()
            nights = db.execute(
                "SELECT releve_le, nuit, hotel, libre, dispo, maj, evenement FROM etatnuit "
                "ORDER BY nuit, hotel, releve_le"
            ).fetchall()
        self.assertEqual(prices, [
            ("2026-12-20 10:00:00", "2027-05-12", "Aroma", 88.0, "xotelo", 2),
            ("2026-12-20 11:00:00", "2027-05-12", "Aroma", 92.0, "wubook", 2),
            ("2026-12-20 12:00:00", "2027-05-12", "Aroma", 92.0, "wubook", 2),
            ("2026-12-20 10:00:00", "2027-05-12", "LaPoste", 65.0, "xotelo", 1),
            ("2026-12-20 08:00:00", "2027-05-12", "LaPoste", 75.0, "agoda", 2),
            ("2026-12-20 10:00:00", "2027-05-12", "LaPoste", None, "xotelo", 3),
            ("2026-12-21 09:00:00", "2027-05-13", "IbisCannes", 110.0, "trip", 2),
        ])
        self.assertEqual(nights, [
            ("2026-12-20 11:00:00", "2027-05-12", "Aroma", 10, 32, "20", "Festival"),
            ("2026-12-20 12:00:00", "2027-05-12", "Aroma", 8, 32, "20", "Festival"),
            ("2026-12-20 13:00:00", "2027-05-13", "Aroma", 15, 32, None, None),
        ])

        # The backup contains the exact pre-merge state.
        with closing(sqlite3.connect(copies[0])) as copy_db:
            self.assertEqual(copy_db.execute("SELECT COUNT(*) FROM prix_concurrents").fetchone(), (3,))
            self.assertEqual(copy_db.execute("SELECT COUNT(*) FROM prix_par_adultes").fetchone(), (3,))
            self.assertEqual(copy_db.execute("SELECT COUNT(*) FROM mes_prix").fetchone(), (3,))

        # User edits in hotel and reglages survived.
        self.assertEqual(database.find_hotel("EspritDAzur").note_booking, 9.1)
        self.assertEqual(database.read_settings().prix_min, 55)

        # A second start does nothing and creates no new backup.
        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(logs, [])
        self.assertEqual(sorted(history.db_path().parent.glob("hotelrates-avant-fusion-*.db")), copies)

        # If an old process recreates the old tables, merging again produces no duplicates.
        with closing(sqlite3.connect(history.db_path())) as db:
            create_old_tables(db)
        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(len(logs), 1, logs)
        with closing(sqlite3.connect(history.db_path())) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM prixhotel").fetchone(), (7,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM etatnuit").fetchone(), (3,))

    def test_merge_aborts_cleanly_when_backup_fails(self):
        history.db_path().parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("CREATE TABLE prix_concurrents (releve_le TEXT, nuit TEXT, hotel TEXT, prix REAL, source TEXT)")
            db.execute("INSERT INTO prix_concurrents VALUES ('2026-12-20 08:00:00', '2027-05-12', 'LaPoste', 70, 'xotelo')")
            db.commit()

        real_connect = sqlite3.connect
        with (
            patch.object(database.sqlite3, "connect", side_effect=lambda *a, **kw: real_connect(*a, factory=FailingBackup, **kw)),
            captured_logs() as logs,
        ):
            database.fill_database()
        self.assertTrue(any(line.startswith("ERROR") for line in logs), logs)
        with closing(sqlite3.connect(history.db_path())) as db:
            self.assertEqual(db.execute("SELECT hotel, prix FROM prix_concurrents").fetchall(), [("LaPoste", 70.0)])
        self.assertEqual(list(history.db_path().parent.glob("hotelrates-avant-fusion-*.db")), [])

    def test_vat_is_added_once_to_old_prices(self):
        database.fill_database()
        rows = [
            ("2026-12-20 08:00:00", "2027-05-12", "LaPoste", 75, "xotelo", 2),
            ("2026-12-20 08:00:00", "2027-05-12", "LaPoste", None, "xotelo", 3),
            ("2026-12-20 09:00:00", "2027-05-12", "LaPoste", 81, "sheet", 2),
            ("2026-12-20 10:00:00", "2027-05-12", "LaPoste", 100, "agoda", 2),
            ("2026-12-20 11:00:00", "2027-05-12", "LaPoste", 110, "trip", 2),
            ("2026-12-20 12:00:00", "2027-05-12", "LaPoste", 90, "direct", 2),
            ("2026-12-20 13:00:00", "2027-05-12", "Aroma", 92.5, "wubook", 2),
            ("2026-12-20 14:00:00", "2027-05-12", "Aroma", 95, "wubook-lu", 2),
        ]
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("PRAGMA user_version = 0")
            db.executemany(
                "INSERT INTO prixhotel (releve_le, nuit, hotel, prix, source, adulte) VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            db.commit()

        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(len(logs), 1, logs)
        self.assertIn("hotelrates-avant-tva-", logs[0])

        copies = sorted(history.db_path().parent.glob("hotelrates-avant-tva-*.db"))
        self.assertEqual(len(copies), 1)

        query = "SELECT source, adulte, prix FROM prixhotel ORDER BY releve_le, adulte"
        with closing(sqlite3.connect(history.db_path())) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2,))
            self.assertEqual(db.execute(query).fetchall(), [
                ("xotelo", 2, 83.0),
                ("xotelo", 3, None),
                ("sheet", 2, 89.0),
                ("agoda", 2, 100.0),
                ("trip", 2, 110.0),
                ("direct", 2, 90.0),
                ("wubook", 2, 92.5),
                ("wubook-lu", 2, 95.0),
            ])
        # The backup contains the exact pre-VAT prices.
        with closing(sqlite3.connect(copies[0])) as copy_db:
            self.assertEqual(copy_db.execute(query).fetchall(), [
                ("xotelo", 2, 75.0),
                ("xotelo", 3, None),
                ("sheet", 2, 81.0),
                ("agoda", 2, 100.0),
                ("trip", 2, 110.0),
                ("direct", 2, 90.0),
                ("wubook", 2, 92.5),
                ("wubook-lu", 2, 95.0),
            ])

        # A second start changes nothing, logs nothing and creates no new backup.
        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(logs, [])
        self.assertEqual(sorted(history.db_path().parent.glob("hotelrates-avant-tva-*.db")), copies)
        with closing(sqlite3.connect(history.db_path())) as db:
            self.assertEqual(db.execute(query).fetchall()[0], ("xotelo", 2, 83.0))

        # A xotelo price added afterwards is untouched by a third start.
        history.save_competitor_price("2027-05-15", "LaPoste", 80, "xotelo")
        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(logs, [])
        self.assertEqual(history.competitor_prices("2027-05-15", "2027-05-15", "LaPoste")["prix"].tolist(), [80.0])

    def test_vat_is_not_added_when_the_backup_fails(self):
        database.fill_database()
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("PRAGMA user_version = 0")
            db.execute(
                "INSERT INTO prixhotel (releve_le, nuit, hotel, prix, source, adulte) "
                "VALUES ('2026-12-20 08:00:00', '2027-05-12', 'LaPoste', 75, 'xotelo', 2)"
            )
            db.commit()

        real_connect = sqlite3.connect
        with (
            patch.object(database.sqlite3, "connect", side_effect=lambda *a, **kw: real_connect(*a, factory=FailingBackup, **kw)),
            captured_logs() as logs,
        ):
            database.fill_database()
        self.assertTrue(any(line.startswith("ERROR") for line in logs), logs)
        with closing(sqlite3.connect(history.db_path())) as db:
            self.assertEqual(db.execute("SELECT prix FROM prixhotel").fetchall(), [(75.0,)])
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (0,))
        self.assertEqual(list(history.db_path().parent.glob("hotelrates-avant-tva-*.db")), [])

    def test_simultaneous_starts_add_vat_once(self):
        for _ in range(3):
            with data_folder(), captured_logs() as logs:
                database.fill_database()
                with closing(sqlite3.connect(history.db_path())) as db:
                    db.execute("PRAGMA user_version = 0")
                    db.execute(
                        "INSERT INTO prixhotel (releve_le, nuit, hotel, prix, source, adulte) "
                        "VALUES ('2026-12-20 08:00:00', '2027-05-12', 'LaPoste', 70, 'xotelo', 2)"
                    )
                    db.commit()

                ready = threading.Barrier(4)

                def start(barrier=ready):
                    barrier.wait()
                    database.fill_database()

                threads = [threading.Thread(target=start) for _ in range(4)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()

                self.assertFalse([line for line in logs if line.startswith("ERROR")], logs)
                self.assertEqual(len(list(history.db_path().parent.glob("hotelrates-avant-tva-*.db"))), 1)
                with closing(sqlite3.connect(history.db_path())) as db:
                    self.assertEqual(db.execute("SELECT prix FROM prixhotel").fetchall(), [(77.0,)])

    def test_simultaneous_starts_merge_once_without_error(self):
        for _ in range(3):
            with data_folder(), captured_logs() as logs:
                history.db_path().parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(history.db_path())) as db:
                    db.execute("CREATE TABLE prix_concurrents (releve_le TEXT, nuit TEXT, hotel TEXT, prix REAL, source TEXT)")
                    db.execute("INSERT INTO prix_concurrents VALUES ('2026-12-20 08:00:00', '2027-05-12', 'LaPoste', 70, 'xotelo')")
                    db.commit()

                ready = threading.Barrier(4)

                def start():
                    ready.wait()
                    database.fill_database()

                threads = [threading.Thread(target=start) for _ in range(4)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()

                self.assertFalse([line for line in logs if line.startswith("ERROR")], logs)
                self.assertEqual(len(list(history.db_path().parent.glob("hotelrates-avant-fusion-*.db"))), 1)
                with closing(sqlite3.connect(history.db_path())) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM prixhotel").fetchone(), (1,))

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
        for wrong in ({"prix_min": 700}, {"prix_min": 0}, {"minutes_calcul": 0}, {"minutes_adultes": 0}, {"jours_suivis": 0}, {"jours_vente": 0}, {"id": 2},
                      {"heure_ce_soir": "25:00"}, {"heure_ce_soir": "1:10"}, {"strategie": "inconnue"}):
            with self.assertRaises(IntegrityError, msg=wrong):
                change_settings(**wrong)
        self.assertEqual(database.read_settings(), Settings())

    def test_the_scheduler_follows_the_settings(self):
        scheduler.plan_jobs()
        first = {
            "watch_requests": 10, "watch_settings": 1, "yield_revenue": 10, "read_my_prices": 10,
            "update_oldest_price": 10, "fill_missing_price": (7, 13), "update_prices_by_adults": 30,
            "find_price_today": "01:10", "read_stays": 60,
        }
        self.assertEqual((self.jobs(), len(schedule.get_jobs())), (first, len(first)))
        stays_job, = [job for job in schedule.get_jobs() if scheduler._job_name(job.job_func) == "read_stays"]
        self.assertTrue(stays_job.should_run)
        adults_job, = [job for job in schedule.get_jobs() if scheduler._job_name(job.job_func) == "update_prices_by_adults"]
        self.assertEqual(adults_job.job_func.args, (90,))
        planned = schedule.get_jobs(scheduler.ADJUSTABLE)

        with captured_logs() as logs:
            scheduler.watch_settings()
        self.assertEqual(logs, [])
        self.assertEqual(list(map(id, schedule.get_jobs(scheduler.ADJUSTABLE))), list(map(id, planned)))  # countdowns go on

        change_settings(minutes_calcul=20, minutes_releve=5, minutes_prix_manquant=60, minutes_adultes=45, heure_ce_soir="03:30", jours_suivis=30)
        with captured_logs() as logs:
            scheduler.watch_settings()
        self.assertEqual(len(logs), 1)
        self.assertEqual((self.jobs(), len(schedule.get_jobs())), (first | {
            "yield_revenue": 20, "read_my_prices": 20, "update_oldest_price": 5,
            "fill_missing_price": (42, 78), "update_prices_by_adults": 45, "find_price_today": "03:30",
        }, len(first)))
        reading, = [job for job in schedule.get_jobs() if scheduler._job_name(job.job_func) == "update_oldest_price"]
        self.assertEqual(reading.job_func.args, (30,))
        adults_job, = [job for job in schedule.get_jobs() if scheduler._job_name(job.job_func) == "update_prices_by_adults"]
        self.assertEqual(adults_job.job_func.args, (30,))



    def test_the_price_limits_apply_to_the_next_computation(self):
        nuit = pd.Timestamp.now().normalize()
        nuits = pd.DataFrame({"maj": "[900]", "libre": 32, "dispo": 32}, index=[nuit])
        market = pd.DataFrame(index=[nuit])
        self.assertEqual(price.calcul_prix(nuits, market)["prix"].iloc[0], 600)
        change_settings(prix_max=250)
        self.assertEqual(price.calcul_prix(nuits, market)["prix"].iloc[0], 250)


class ModelTests(unittest.TestCase):
    def test_a_hotel_is_only_followed_unless_told_otherwise(self):
        with data_folder(), database.open_session() as session:
            session.add(Hotel(id="f1", name="F1", short="F1", id_tripadvisor="g187247-d507525"))
            session.flush()
            hotel = session.exec(select(Hotel).where(Hotel.id == "f1")).one()
            self.assertEqual((hotel.concurrent, hotel.mon_hotel), (False, False))
            self.assertEqual({hotel.ville, hotel.url_expedia, hotel.direct, hotel.etoiles, hotel.chambres, hotel.note_booking, hotel.note_google}, {None})

    def test_read_rooms_order_and_missing_parent(self):
        with data_folder():
            self.assertEqual(database.read_rooms(), [])
            with database.open_session() as session:
                session.add_all([
                    TypeChambre(id=3, nom="Familiale", code="fblc", personnes=3, adultes=2, enfants=1, telecharge_le="2026-12-26 15:30:00"),
                    TypeChambre(id=2, nom="Single éco", code="sstd", personnes=1, adultes=1, parent=1, prix_lie=1, telecharge_le="2026-12-26 15:30:00"),
                    TypeChambre(id=4, nom="Balcon virtuel", code="sblc", personnes=1, adultes=1, parent=1, telecharge_le="2026-12-26 15:30:00"),
                    TypeChambre(id=5, nom="Orpheline", code="orph", personnes=2, adultes=2, parent=999, telecharge_le="2026-12-26 15:30:00"),
                    TypeChambre(id=1, nom="Double éco", code="2C", personnes=2, adultes=2, telecharge_le="2026-12-26 15:30:00"),
                ])
            self.assertEqual([room.id for room in database.read_rooms()], [1, 4, 2, 3, 5])

            for wrong in (0, 5):
                with self.assertRaises(IntegrityError, msg=wrong), database.open_session() as session:
                    session.get(TypeChambre, 1).synchro_adulte = wrong
            with database.open_session() as session:
                session.get(TypeChambre, 1).synchro_adulte = 2
            self.assertEqual(database.read_rooms()[0].synchro_adulte, 2)

    def test_database_from_a22681d_gets_typechambre_without_losing_data(self):
        with data_folder():
            history.db_path().parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(history.db_path())) as db:
                db.executescript("""
                    CREATE TABLE hotel (
                        id VARCHAR NOT NULL, name VARCHAR NOT NULL, ville VARCHAR, short VARCHAR NOT NULL,
                        id_tripadvisor VARCHAR NOT NULL, url_expedia VARCHAR, direct VARCHAR,
                        mon_hotel BOOLEAN NOT NULL, concurrent BOOLEAN NOT NULL, etoiles INTEGER,
                        chambres INTEGER, note_booking FLOAT, note_google FLOAT,
                        PRIMARY KEY (id), UNIQUE (short), UNIQUE (id_tripadvisor)
                    );
                    CREATE TABLE reglages (
                        id INTEGER NOT NULL, jours_suivis INTEGER NOT NULL, minutes_releve INTEGER NOT NULL,
                        minutes_prix_manquant INTEGER NOT NULL, minutes_adultes INTEGER NOT NULL,
                        heure_ce_soir VARCHAR NOT NULL, minutes_calcul INTEGER NOT NULL,
                        prix_min FLOAT NOT NULL, prix_max FLOAT NOT NULL, PRIMARY KEY (id)
                    );
                    CREATE TABLE prixhotel (
                        releve_le VARCHAR NOT NULL, nuit VARCHAR NOT NULL, hotel VARCHAR NOT NULL,
                        prix FLOAT, source VARCHAR NOT NULL, adulte INTEGER NOT NULL,
                        PRIMARY KEY (nuit, hotel, adulte, releve_le)
                    ) WITHOUT ROWID;
                    CREATE TABLE etatnuit (
                        releve_le VARCHAR NOT NULL, nuit VARCHAR NOT NULL, hotel VARCHAR NOT NULL,
                        libre INTEGER, dispo INTEGER, maj VARCHAR, evenement VARCHAR,
                        PRIMARY KEY (nuit, hotel, releve_le)
                    ) WITHOUT ROWID;
                    INSERT INTO hotel VALUES ('panorama', 'Hotel Panorama', 'Grasse', 'Aroma', 'g187224-d219923', NULL, NULL, 1, 0, NULL, 32, 7.2, 3.2);
                    INSERT INTO hotel VALUES ('laposte', 'Hotel de la Poste', 'Peymeinade', 'LaPoste', 'g1380878-d2184159', NULL, NULL, 0, 1, NULL, 13, 7.2, 3.8);
                    INSERT INTO reglages VALUES (1, 60, 15, 20, 45, '02:00', 12, 55, 500);
                    INSERT INTO prixhotel VALUES ('2026-12-20 10:00:00', '2027-05-12', 'LaPoste', 75, 'xotelo', 2);
                    INSERT INTO etatnuit VALUES ('2026-12-20 10:00:00', '2027-05-12', 'Aroma', 10, 32, '20', 'Festival');
                """)
                db.commit()

            before = history.db_path().read_bytes()
            self.assertEqual(database.read_rooms(), [])
            self.assertEqual(history.db_path().read_bytes(), before)

            with captured_logs() as logs:
                database.fill_database()
            self.assertEqual(len(logs), 2, logs)
            self.assertIn("hotelrates-avant-tva-", logs[0])
            self.assertIn("1 nuit reprise", logs[1])

            with closing(sqlite3.connect(history.db_path())) as db:
                tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertIn("typechambre", tables)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM prixhotel").fetchone(), (1,))
                self.assertEqual(db.execute("SELECT prix FROM prixhotel").fetchall(), [(83.0,)])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM etatnuit").fetchone(), (1,))
            self.assertEqual(len(database.read_hotels()), 2)
            self.assertEqual(database.read_settings().prix_min, 55)


class ChoiceMigrationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())

    def _etat(self, nuit, maj=None, evenement=None, hotel="Aroma", releve="2026-12-20 10:00:00"):
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute(
                "INSERT INTO etatnuit (releve_le, nuit, hotel, libre, dispo, maj, evenement) VALUES (?, ?, ?, 10, 32, ?, ?)",
                (releve, nuit, hotel, maj, evenement),
            )
            db.commit()

    def test_rules_notes_and_frozen_prices_are_taken_once(self):
        database.fill_database()
        today = pd.Timestamp.now().normalize()
        coming = (today + pd.Timedelta(days=3)).strftime("%Y-%m-%d")
        past = (today - pd.Timedelta(days=2)).strftime("%Y-%m-%d")
        frozen = (today + pd.Timedelta(days=4)).strftime("%Y-%m-%d")
        self._etat(coming, "20", "Festival")
        self._etat(past, "10", "Ancien")
        self._etat(frozen, "NON", None)
        history.save_my_nights(pd.DataFrame({"prix": [300], "libre": [8], "dispo": [32], "maj": ["non"], "event": [""]}, index=[pd.Timestamp(frozen)]))
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("DROP TABLE choixnuit")
            db.commit()
        with captured_logs() as logs:
            database.fill_database()
        self.assertTrue(any("reprise" in line for line in logs), logs)
        choices = database.read_choices()
        self.assertEqual((choices[coming].maj, choices[coming].note), ("20", "Festival"))
        self.assertNotIn(past, choices)
        self.assertEqual(choices[frozen].maj, "[300]")
        database.save_choices([coming], maj="", note="")
        database.fill_database()
        self.assertNotIn(coming, database.read_choices())

    def test_a_frozen_rule_without_a_known_price_stays_non(self):
        database.fill_database()
        coming = (pd.Timestamp.now().normalize() + pd.Timedelta(days=2)).strftime("%Y-%m-%d")
        self._etat(coming, "non", None)
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("DROP TABLE choixnuit")
            db.commit()
        database.fill_database()
        self.assertEqual(database.read_choices()[coming].maj, "non")

    def test_a_new_database_and_one_without_jours_vente(self):
        database.fill_database()
        self.assertEqual(database.read_choices(), {})
        self.assertEqual(database.read_settings().jours_vente, 365)
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("CREATE TABLE reglages_old AS SELECT id, jours_suivis, minutes_releve, minutes_prix_manquant, minutes_adultes, heure_ce_soir, minutes_calcul, prix_min, prix_max FROM reglages")
            db.execute("DROP TABLE reglages")
            db.execute("ALTER TABLE reglages_old RENAME TO reglages")
            db.commit()
        database.fill_database()
        self.assertEqual(database.read_settings().jours_vente, 365)

    def test_two_simultaneous_openings_take_choices_once(self):
        database.fill_database()
        coming = (pd.Timestamp.now().normalize() + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        self._etat(coming, "15", "Note")
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("DROP TABLE choixnuit")
            db.commit()
        ready = threading.Barrier(2)

        def start():
            ready.wait()
            database.fill_database()

        threads = [threading.Thread(target=start) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(database.read_choices()[coming].maj, "15")
        with closing(sqlite3.connect(history.db_path())) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM choixnuit").fetchone(), (1,))

    def test_official_sites_are_filled_once_without_changing_prices(self):
        database.fill_database()
        history.save_competitor_price("2027-05-12", "LaPoste", 75, "xotelo")
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("UPDATE hotel SET direct = NULL")
            db.execute("UPDATE hotel SET direct = 'scrape_casabella' WHERE id = 'casabella'")
            db.execute("UPDATE hotel SET direct = 'keep-me' WHERE id = 'bellaudiere'")
            db.execute("PRAGMA user_version = 1")
            db.commit()
        database.fill_database()
        hotels = {hotel.id: hotel.direct for hotel in database.read_hotels()}
        self.assertEqual(hotels["casabella"], "scrape_reservit:233/477513")
        self.assertEqual(hotels["bellaudiere"], "keep-me")
        self.assertEqual(hotels["ibismouans"], "scrape_accor:6866")
        self.assertIsNone(hotels["laposte"])
        with closing(sqlite3.connect(history.db_path())) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2,))
            self.assertEqual(db.execute("SELECT prix FROM prixhotel").fetchone(), (75.0,))
            db.execute("UPDATE hotel SET direct = NULL WHERE id = 'casabella'")
            db.commit()
        database.fill_database()
        self.assertIsNone(database.find_hotel("Casabella").direct)

    def test_a_new_database_already_has_official_sites(self):
        database.fill_database()
        self.assertEqual(database.find_hotel("Casabella").direct, "scrape_reservit:233/477513")
        self.assertEqual(database.find_hotel("EspritDAzur").direct, "scrape_siteminder:HotelEspritdAzurdirect/15760")
        with closing(sqlite3.connect(history.db_path())) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2,))

    def test_read_choices_raises_when_the_database_is_broken(self):
        history.db_path().write_bytes(b"ceci n'est pas une base SQLite" * 100)
        with self.assertRaises(Exception):
            database.read_choices()

    def test_migration_adds_url_booking_once_and_handles_empty_defaults(self):
        database.fill_database()
        expected = database.my_hotel().url_booking
        self.assertIsNotNone(expected)
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute(
                "CREATE TABLE hotel_old AS SELECT id, name, ville, short, id_tripadvisor, url_expedia, direct, "
                "mon_hotel, concurrent, etoiles, chambres, note_booking, note_google FROM hotel"
            )
            db.execute("DROP TABLE hotel")
            db.execute("ALTER TABLE hotel_old RENAME TO hotel")
            db.commit()

        with captured_logs() as logs:
            database.fill_database()
        self.assertEqual(logs, [])
        self.assertEqual(database.my_hotel().url_booking, expected)
        self.assertIsNone(database.find_hotel("LaPoste").url_booking)

        # Un second démarrage n'écrase pas une valeur vidée par l'utilisateur.
        with database.open_session() as session:
            session.get(Hotel, "panorama").url_booking = None
        database.fill_database()
        self.assertIsNone(database.my_hotel().url_booking)

        # first_hotels sans aucune url_booking ne casse pas la mise à niveau.
        without_booking = [hotel.model_copy(update={"url_booking": None}) for hotel in database.first_hotels()]
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute(
                "CREATE TABLE hotel_old AS SELECT id, name, ville, short, id_tripadvisor, url_expedia, direct, "
                "mon_hotel, concurrent, etoiles, chambres, note_booking, note_google FROM hotel"
            )
            db.execute("DROP TABLE hotel")
            db.execute("ALTER TABLE hotel_old RENAME TO hotel")
            db.commit()
        with patch.object(database, "first_hotels", return_value=without_booking), captured_logs() as logs:
            database.fill_database()
        self.assertEqual(logs, [])
        self.assertIsNone(database.my_hotel().url_booking)

    def test_old_database_without_strategy_columns_upgrades_to_v1(self):
        database.fill_database()
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute(
                "CREATE TABLE reglages_old AS SELECT id, jours_suivis, jours_vente, minutes_releve, "
                "minutes_prix_manquant, minutes_adultes, heure_ce_soir, minutes_calcul, prix_min, prix_max FROM reglages"
            )
            db.execute("DROP TABLE reglages")
            db.execute("ALTER TABLE reglages_old RENAME TO reglages")
            db.commit()
        database.fill_database()
        saved = database.read_settings()
        self.assertEqual(saved.strategie, "v1")
        self.assertEqual(saved.strategies_affichees, "v1,prevision")
        self.assertEqual(saved.shown_strategies, ["v1", "prevision"])


if __name__ == "__main__":
    unittest.main()
