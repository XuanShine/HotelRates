"""Events and public holidays of the database."""
import re
import sqlite3
import sys
import unittest
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import data_folder
from hotelrates import database, history
from hotelrates.events import night_labels, public_holidays
from hotelrates.models import Evenement as EventModel
from hotelrates.first_events import first_events
from hotelrates.models import Evenement


class Clock:
    def __init__(self, year):
        self.year = year

    def now(self):
        return datetime(self.year, 6, 15)


def in_year(year):
    """Freeze the year used when holidays are added."""
    return patch.object(database, "datetime", Clock(year))


def holiday(year, nom):
    return next(event for event in public_holidays(year) if event.nom == nom)


def holiday_rows(year):
    return [(event.nom, event.premiere_nuit, event.derniere_nuit, event.importance) for event in public_holidays(year)]


class EventsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.enterContext(in_year(2026))

    def rows(self):
        with closing(sqlite3.connect(history.db_path())) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM evenement ORDER BY premiere_nuit, nom")]

    def test_holiday_nights_include_the_weekend_and_the_bridge(self):
        expected = {
            (2027, "Ascension"): ("2027-05-05", "2027-05-08", 2),
            (2027, "Lundi de Pâques"): ("2027-03-26", "2027-03-28", 2),
            (2026, "Fête nationale"): ("2026-07-10", "2026-07-13", 2),
            (2027, "Fête nationale"): ("2027-07-13", "2027-07-13", 1),
            (2027, "Fête du Travail"): ("2027-04-30", "2027-05-01", 1),
            (2027, "Assomption"): ("2027-08-13", "2027-08-14", 1),
            (2027, "Jour de l'an"): ("2026-12-31", "2027-01-02", 2),
            (2028, "Noël"): ("2028-12-22", "2028-12-24", 2),
        }
        for (year, nom), nights in expected.items():
            event = holiday(year, nom)
            self.assertEqual((event.premiere_nuit, event.derniere_nuit, event.importance), nights, nom)
            self.assertEqual(event.type, "ferie")
            self.assertTrue(event.confirme)
            self.assertIsNone(event.ville)

    def test_each_year_has_the_same_eleven_holidays(self):
        names = sorted(event.nom for event in public_holidays(2026))
        self.assertEqual(len(names), 11)
        self.assertEqual(names, sorted(event.nom for event in public_holidays(2027)))
        self.assertEqual(names, sorted(event.nom for event in public_holidays(2028)))

    def test_the_first_start_adds_holidays_from_last_year_to_two_years_ahead(self):
        database.fill_database()
        holidays = [row for row in self.rows() if row["type"] == "ferie"]
        expected = [item for year in range(2025, 2029) for item in holiday_rows(year)]
        self.assertEqual(
            [(row["nom"], row["premiere_nuit"], row["derniere_nuit"], row["importance"]) for row in holidays],
            expected,
        )
        database.fill_database()
        self.assertEqual(len([row for row in self.rows() if row["type"] == "ferie"]), 44)

    def test_the_next_year_adds_only_one_year_of_holidays(self):
        database.fill_database()
        with in_year(2027):
            database.fill_database()
        holidays = [row for row in self.rows() if row["type"] == "ferie"]
        expected = [item for year in range(2025, 2030) for item in holiday_rows(year)]
        self.assertEqual(
            [(row["nom"], row["premiere_nuit"], row["derniere_nuit"], row["importance"]) for row in holidays],
            expected,
        )

    def test_an_edited_holiday_keeps_its_values_and_a_deleted_one_does_not_come_back(self):
        database.fill_database()
        christmas = holiday(2027, "Noël")
        assumption = holiday(2027, "Assomption")
        with database.open_session() as session:
            edited = session.exec(
                select(Evenement).where(Evenement.nom == "Noël", Evenement.premiere_nuit == christmas.premiere_nuit)
            ).one()
            edited.note = "complet"
            deleted = session.exec(
                select(Evenement).where(
                    Evenement.nom == "Assomption", Evenement.premiere_nuit == assumption.premiere_nuit
                )
            ).one()
            session.delete(deleted)
        database.fill_database()
        found = {(row["nom"], row["premiere_nuit"]): row for row in self.rows() if row["type"] == "ferie"}
        self.assertEqual(found[("Noël", christmas.premiere_nuit)]["note"], "complet")
        self.assertNotIn(("Assomption", assumption.premiere_nuit), found)

    def test_an_existing_database_without_the_table_receives_it_filled(self):
        database.fill_database()
        with closing(sqlite3.connect(history.db_path())) as db:
            db.execute("DROP TABLE evenement")
            db.commit()
        database.fill_database()
        holidays = [row for row in self.rows() if row["type"] == "ferie"]
        expected = [item for year in range(2025, 2029) for item in holiday_rows(year)]
        self.assertEqual(
            [(row["nom"], row["premiere_nuit"], row["derniere_nuit"], row["importance"]) for row in holidays],
            expected,
        )

    def test_a_hand_entered_christmas_does_not_block_the_other_holidays(self):
        database.fill_database()
        christmas = holiday(2029, "Noël")
        with database.open_session() as session:
            session.add(Evenement(
                nom="Noël", premiere_nuit=christmas.premiere_nuit, derniere_nuit=christmas.derniere_nuit,
                type="evenement", confirme=True,
            ))
        with in_year(2027):
            database.fill_database()
        found = {(row["nom"], row["premiere_nuit"]): row for row in self.rows()}
        for event in public_holidays(2029):
            if event.nom == "Noël":
                self.assertEqual(found[(event.nom, event.premiere_nuit)]["type"], "evenement")
            else:
                self.assertEqual(found[(event.nom, event.premiere_nuit)]["type"], "ferie")

    def test_first_events_are_inserted_only_when_no_local_event_exists(self):
        local = Evenement(nom="MIPIM", ville="Cannes", premiere_nuit="2027-03-14", derniere_nuit="2027-03-18", confirme=True)
        with patch.object(database, "first_events", lambda: [local]):
            database.fill_database()
            self.assertEqual([row["nom"] for row in self.rows() if row["type"] != "ferie"], ["MIPIM"])
            database.fill_database()
            self.assertEqual([row["nom"] for row in self.rows() if row["type"] != "ferie"], ["MIPIM"])

        with data_folder(), in_year(2026):
            with patch.object(database, "first_events", lambda: []):
                database.fill_database()
                with database.open_session() as session:
                    session.add(Evenement(nom="Festival", ville="Grasse", premiere_nuit="2027-07-01", derniere_nuit="2027-07-03"))
            with patch.object(database, "first_events", lambda: [local]):
                database.fill_database()
            self.assertEqual([row["nom"] for row in self.rows() if row["type"] != "ferie"], ["Festival"])

    def test_the_starting_list_is_inserted_in_full(self):
        database.fill_database()
        rows = [row for row in self.rows() if row["type"] != "ferie"]
        self.assertEqual(len(rows), len(first_events()))
        for row in rows:
            date.fromisoformat(row["premiere_nuit"])
            date.fromisoformat(row["derniere_nuit"])
            self.assertIsNone(re.search(r"\d{4}", row["nom"]), row["nom"])
            self.assertTrue(row["source"].startswith("https"), row["nom"])
            self.assertTrue(row["note"], row["nom"])
            if not row["confirme"]:
                self.assertIn("estimée", row["note"], row["nom"])

    def test_a_few_known_editions_keep_their_nights(self):
        database.fill_database()
        found = {(row["nom"], row["premiere_nuit"]): row["derniere_nuit"] for row in self.rows()}
        expected = {
            ("MIPIM", "2027-03-15"): "2027-03-18",
            ("Festival de Cannes", "2027-05-10"): "2027-05-22",
            ("ExpoRose", "2027-05-07"): "2027-05-08",
            ("Vacances d'hiver zone B", "2027-02-19"): "2027-03-06",
            ("Vacances d'été", "2027-07-02"): "2027-08-31",
        }
        for key, last in expected.items():
            self.assertEqual(found[key], last, key)

    def test_impossible_events_are_refused(self):
        database.fill_database()
        with database.open_session() as session:
            session.add(Evenement(nom="MIPIM", premiere_nuit="2027-03-14", derniere_nuit="2027-03-18"))
        for wrong in (
            {"nom": "MIPIM", "premiere_nuit": "2027-03-14", "derniere_nuit": "2027-03-18"},
            {"nom": "Autre", "premiere_nuit": "2027-03-18", "derniere_nuit": "2027-03-14"},
            {"nom": "Autre", "premiere_nuit": "2027-04-01", "derniere_nuit": "2027-04-02", "importance": 4},
            {"nom": "Autre", "premiere_nuit": "2027-04-01", "derniere_nuit": "2027-04-02", "type": "inconnu"},
        ):
            with self.assertRaises(IntegrityError, msg=wrong), database.open_session() as session:
                session.add(Evenement(**wrong))

    def test_night_labels_put_the_note_first_and_skip_vacations_and_repeats(self):
        events = [
            Evenement(nom="MIPIM", type="evenement", premiere_nuit="2027-03-15", derniere_nuit="2027-03-18", importance=3),
            Evenement(nom="Fête", type="ferie", premiere_nuit="2027-03-16", derniere_nuit="2027-03-16", importance=1),
            Evenement(nom="Vacances d'hiver", type="vacances", premiere_nuit="2027-03-15", derniere_nuit="2027-03-18", importance=2),
        ]
        labels = night_labels(
            [pd.Timestamp("2027-03-16")],
            events,
            {"2027-03-16": "mipim"},
        )
        self.assertEqual(labels[pd.Timestamp("2027-03-16")], "mipim · Fête")


if __name__ == "__main__":
    unittest.main()
