"""Contrôles des événements et saisie par la page."""
import asyncio
import os
import sys
import unittest
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import data_folder
from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from hotelrates import database
from hotelrates.models import Evenement
from hotelrates.ui import events, events_page, settings
from hotelrates.ui.formats import NBSP, full_day, night_range


def iso(offset):
    return (date.today() + timedelta(days=offset)).isoformat()


def edition(first, last=None, name="MIPIM", **values):
    return Evenement(nom=name, premiere_nuit=iso(first), derniere_nuit=iso(first if last is None else last), **values)


def seed(test):
    test.enterContext(data_folder())
    test.enterContext(patch.object(database, "public_holidays", return_value=[]))
    test.enterContext(patch.object(database, "first_events", return_value=[
        edition(2, 5, ville="Cannes", importance=3, source="https://example.org"),
        edition(-362, -359, confirme=True),
        edition(-2, name="Salon"),
        edition(-1, 0, "Vacances de Noël", type="vacances", confirme=True),
        edition(0, name="Noël", type="ferie", confirme=True),
        edition(1, name="<b>Jazz</b>"),
    ]))
    database.fill_database()


def find(name):
    return next(event for event in database.read_events() if event.nom == name)


class EventTests(unittest.TestCase):
    def setUp(self):
        seed(self)
        self.form = edition(10, 12, " Festival ", ville=" Cannes ", regle=" [250, 500] ", note=" ").model_dump(exclude={"id"})

    def refused(self, action, *args):
        before = [event.model_dump() for event in database.read_events()]
        with self.assertRaises(settings.Refused) as refusal:
            action(*args)
        self.assertEqual([event.model_dump() for event in database.read_events()], before)
        return refusal.exception.fields or str(refusal.exception)

    def test_night_ranges(self):
        for first, last, expected in (
            ("2027-07-13", "2027-07-13", "mar. 13 juil. 2027"),
            ("2027-03-15", "2027-03-18", "lun. 15 → jeu. 18 mars 2027"),
            ("2027-07-02", "2027-08-31", "ven. 2 juil. → mar. 31 août 2027"),
            ("2026-12-18", "2027-01-02", "ven. 18 déc. 2026 → sam. 2 janv. 2027"),
        ):
            self.assertEqual(night_range(date.fromisoformat(first), date.fromisoformat(last)), expected)
        self.assertEqual(events.nights(edition(0)), 1)
        self.assertEqual(events.nights(edition(0, 3)), 4)

    def test_previous_edition(self):
        current = edition(0)
        for offset in (-364, -295, -244, -484):
            old = edition(offset)
            self.assertIs(events.previous_edition(current, [old, current]), old)
        closest = edition(-366)
        self.assertIs(events.previous_edition(current, [edition(-377), closest, edition(-358)]), closest)
        self.assertIsNone(events.previous_edition(current, [edition(-485), edition(-243), edition(-364, name="Autre")]))

    def test_next_edition(self):
        current = edition(0, 3, type="vacances", ville="Nice", importance=1, confirme=True, regle="20",
                          source="https://example.org", note="Ancienne note")
        following = events.next_edition(current)
        self.assertEqual(following.model_dump(), current.model_dump() | {
            "premiere_nuit": iso(364), "derniere_nuit": iso(367), "confirme": False,
            "note": f"Dates estimées d'après {date.today().year}.",
        })
        self.assertFalse(events.has_later_edition(current, [edition(180), edition(200, name="Autre")]))
        self.assertTrue(events.has_later_edition(current, [edition(181)]))

    def test_add_edit_and_remove(self):
        events.add_event(self.form)
        event = find("Festival")
        self.assertEqual((event.ville, event.regle, event.note, event.source), ("Cannes", "[250, 500]", None, None))
        events.save_event(event.id, self.form | {"ville": " ", "note": " Essai ", "regle": "20", "derniere_nuit": iso(109)})
        edited = find("Festival")
        self.assertEqual((edited.ville, edited.regle, edited.note, events.nights(edited)), (None, "20", "Essai", 100))
        events.remove_event(event.id)
        self.assertNotIn("Festival", [row.nom for row in database.read_events()])
        for action, args in [(events.save_event, (event.id, self.form)), (events.remove_event, (event.id,))]:
            self.assertEqual(self.refused(action, *args), "Cet événement n'est plus dans la liste")

    def test_invalid_fields(self):
        for field, errors in {
            "nom": [" ", "Festival 2027"], "type": ["ferie", "inconnu"],
            "premiere_nuit": ["", "2019-12-31", "2027-02-29", "20270301"],
            "derniere_nuit": ["", "2101-01-01", iso(9), iso(110)],
            "importance": [None, 0, 4, True, 2.5], "regle": ["?", "[]"], "source": ["javascript:alert(1)"],
        }.items():
            for value in errors:
                with self.subTest(field=field, value=value):
                    self.assertEqual(set(self.refused(events.add_event, self.form | {field: value})), {field})

    def test_duplicate(self):
        existing = self.form | {"nom": " MIPIM ", "premiere_nuit": iso(2)}
        message = {"nom": "Déjà dans la liste, à la même première nuit"}
        self.assertEqual(self.refused(events.add_event, existing), message)
        self.assertEqual(self.refused(events.save_event, find("Salon").id, existing), message)

    def test_holidays(self):
        holiday = find("Noël")
        form = holiday.model_dump(exclude={"id", "type"})
        for key, value in (("type", "vacances"), ("nom", "Autre"), ("premiere_nuit", iso(-16))):
            self.assertEqual(set(self.refused(events.save_event, holiday.id, form | {key: value})), {key})
        self.assertIn("type", self.refused(events.save_event, find("Salon").id, self.form | {"type": "ferie"}))
        events.save_event(holiday.id, form | {"premiere_nuit": iso(-15)})
        self.assertEqual((find("Noël").type, find("Noël").premiere_nuit), ("ferie", iso(-15)))


class PageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        seed(self)
        self.enterContext(patch.dict(os.environ, PYTEST_CURRENT_TEST=self.id()))

    @asynccontextmanager
    async def user(self):
        async with user_simulation(events_page.page) as user:
            await user.open("/")
            await user.should_see("Ajouter un événement")
            yield user

    def rows(self, user):
        table, = user.find(ui.table).elements
        return table.rows

    def choose(self, user, name):
        row = next(row for row in self.rows(user) if row["name"] == name)
        user.find(ui.table).trigger("rowClick", [{}, {"id": row["id"]}, 0])

    async def save(self, user, message):
        user.find(marker="save").click()
        async with asyncio.timeout(5):
            while not user.notify.contains(message):
                await asyncio.sleep(0.05)

    async def test_upcoming_past_and_filters(self):
        async with self.user() as user:
            rows = self.rows(user)
            self.assertEqual([row["name"] for row in rows], ["Vacances de Noël", "Noël", "<b>Jazz</b>", "MIPIM"])
            for row, when in zip(rows, ["en cours", "ce soir", "demain", f"dans{NBSP}2{NBSP}jours"]):
                self.assertIn(when, row["duration"])
            period, = user.find("Passés").elements
            period.set_value("Passés")
            self.assertEqual([row["name"] for row in self.rows(user)], ["Salon", "MIPIM"])
            self.assertEqual(self.rows(user)[0]["duration"], f"1{NBSP}nuit")
            period.set_value("À venir")
            kind, = user.find(marker="event-types").elements
            kind.set_value("vacances")
            self.assertEqual([row["name"] for row in self.rows(user)], ["Vacances de Noël"])
            user.find("Dates à confirmer seulement").click()
            await user.should_see("Aucun événement pour cette sélection")
            kind.set_value("all")
            self.assertEqual([row["name"] for row in self.rows(user)], ["<b>Jazz</b>", "MIPIM"])

    async def test_correct_dates_and_confirm(self):
        async with self.user() as user:
            self.choose(user, "MIPIM")
            await user.should_see("Édition précédente")
            user.find("Première nuit").clear().type(iso(4))
            user.find("Dernière nuit").clear().type(iso(3))
            stay, = user.find(marker="stay").elements
            self.assertEqual(stay.text, "")
            user.find("Dernière nuit").clear().type(iso(6))
            await user.should_see(f"3{NBSP}nuits, départ le {full_day(date.fromisoformat(iso(7)))}")
            user.find("Dates confirmées").click()
            await self.save(user, "Événement enregistré")
            database.fill_database()
            self.assertEqual([(e.premiere_nuit, e.derniere_nuit, e.confirme) for e in database.read_events() if e.nom == "MIPIM"],
                             [(iso(-362), iso(-359), True), (iso(4), iso(6), True)])

    async def test_add_after_a_mistake(self):
        async with self.user() as user:
            user.find("Ajouter un événement").click()
            user.find("Nom").type("Expo 2027")
            user.find("Ville").type("Grasse")
            user.find("Première nuit").type(iso(8))
            user.find("Dernière nuit").type(iso(9))
            await self.save(user, "à corriger")
            name, = user.find("Nom").elements
            self.assertIn("Sans l'année", name.error)
            user.find("Nom").clear().type("Expo")
            await self.save(user, "Événement ajouté")
            self.assertEqual((find("Expo").ville, find("Expo").premiere_nuit), ("Grasse", iso(8)))

    async def test_cancel_then_delete(self):
        async with self.user() as user:
            self.choose(user, "MIPIM")
            for answer in ("Annuler", "Confirmer la suppression"):
                user.find(marker="remove").click()
                await user.should_see("Supprimer MIPIM, du", retries=20)
                user.find(answer).click()
                await user.should_not_see("Supprimer MIPIM, du", retries=20)
                if answer == "Annuler":
                    self.assertIn("MIPIM", [row["name"] for row in self.rows(user)])
            async with asyncio.timeout(5):
                while not user.notify.contains("Événement supprimé"):
                    await asyncio.sleep(0.05)
            database.fill_database()
            self.assertEqual([e.premiere_nuit for e in database.read_events() if e.nom == "MIPIM"], [iso(-362)])

    async def test_prepare_another_edition(self):
        async with self.user() as user:
            self.choose(user, "MIPIM")
            user.find("Préparer l'édition suivante").click()
            await user.should_see("Dates estimées d'après")
            self.assertEqual(len(database.read_events()), 6)
            await self.save(user, "Événement ajouté")
            added = database.read_events()[-1]
            self.assertEqual((added.nom, added.premiere_nuit, added.confirme), ("MIPIM", iso(366), False))
            self.choose(user, "MIPIM")
            await user.should_not_see("Préparer l'édition suivante")

    async def test_holiday_is_locked(self):
        async with self.user() as user:
            self.choose(user, "Noël")
            name, = user.find("Nom").elements
            self.assertFalse(name.enabled)
            self.assertEqual(name.value, "Noël")
            await user.should_not_see("Préparer l'édition suivante")


if __name__ == "__main__":
    unittest.main()
