"""The pages, driven by a simulated user on a fake Google Sheet."""
import asyncio
import os
import sqlite3
import sys
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, FakeWorksheet, data_folder, night, use_worksheets  # before nicegui: it sets its folder

from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from hotelrates import database, history
from hotelrates.adapters import sheets
from hotelrates.paths import data_dir
from hotelrates.ui import data, settings, theme
from hotelrates.ui.formats import NBSP, full_day

PASSWORD = "un mot de passe d'essai"
TODAY = pd.Timestamp.now().normalize()


def iso(offset):
    return f"{TODAY + pd.Timedelta(days=offset):%Y-%m-%d}"


def write_journal(*lines):
    """Journal of the scheduler from (minutes ago, level, message) tuples."""
    with open(data_dir() / "automate.log", "a", encoding="utf-8") as journal:
        for ago, level, message in lines:
            moment = datetime.now() - timedelta(minutes=ago)
            journal.write(f"{moment:%Y-%m-%d %H:%M:%S} | {level: <8} | hotelrates.scheduler:run:80 - {message}\n")


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.05)


class PagesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(data_folder())
        # NiceGUI only simulates users under pytest, which it recognises by this variable.
        self.enterContext(patch.dict(os.environ, UI_PASSWORD=PASSWORD, PYTEST_CURRENT_TEST=self.id()))
        self.feuille1 = FakeWorksheet("Feuille1", [
            ["  ", "Evenement", "maj", "Dispo", "Libre", "Aroma", "ecart_TO", *COMPETITORS],
            *([night(n), "", "", 32, 20, 80, "", 60, 70, 80, 90, 100, 110, 120] for n in range(3)),
            [night(3), "Festival", "non", 32, 20, 3245, "", 60, 70, 80, 90, 100, 110, 120],
        ])
        self.config = FakeWorksheet("config", [["config", "Nom", "value"], ["update_go", "Exécuter", False]])
        self.enterContext(use_worksheets(self.feuille1, self.config))
        data._sheets.clear()
        theme.Automation.requests.clear()

    @asynccontextmanager
    async def user(self, log_in=True):
        async with user_simulation(main_file=ROOT / "run_ui.py") as user:
            await user.open("/")
            if log_in:
                user.find("Mot de passe").type(PASSWORD).trigger("keydown.enter")
                await user.should_see("À vérifier seulement", retries=20)
            yield user

    def table(self, user):
        table, = user.find(ui.table).elements
        return table

    async def open_night(self, user, offset):
        user.find(ui.table).trigger("rowClick", [{}, {"night": iso(offset)}, 0])
        await user.should_see("Évolution des prix pour cette nuit", retries=20)

    async def test_nothing_is_shown_without_the_password(self):
        async with self.user(log_in=False) as user:
            await user.should_not_see("Prix des prochaines nuits")
            user.find("Mot de passe").type("au hasard").trigger("keydown.enter")
            await user.should_see("Mot de passe incorrect", retries=20)
            for path in ("/", "/historique", "/automate", "/parametres/hotel", "/parametres/hotels", "/parametres/reglages", "/n-importe-quoi"):
                response = await user.http_client.get(path)
                self.assertEqual((response.status_code, response.headers["location"]), (307, "/login"), path)

    async def test_the_interface_stays_closed_until_a_password_is_chosen(self):
        with patch.dict(os.environ, UI_PASSWORD=""):
            async with self.user(log_in=False) as user:
                await user.should_see("Ajouter cette ligne au fichier .env")
                await user.should_not_see(ui.input)

    async def test_prices(self):
        async with self.user() as user:
            await user.should_see(f"80,00{NBSP}€")
            await user.should_see("20 sur 32")
            rows = self.table(user).rows
            self.assertEqual([row["night"] for row in rows], [iso(n) for n in range(4)])
            self.assertEqual((rows[3]["price"], rows[3]["event"], rows[3]["rule"]), (600, "Festival", "Figé"))
            user.find(marker="to-check").click()
            await user.should_see(f"1{NBSP}nuit à vérifier")
            self.assertEqual([row["night"] for row in self.table(user).rows], [iso(3)])

    async def test_a_rule_is_previewed_then_saved(self):
        async with self.user() as user:
            await self.open_night(user, 1)
            await user.should_see(f"actuellement 80,00{NBSP}€")
            user.find(marker="rule-kind").click()
            user.find("Prix fixe").click()
            user.find(marker="rule-fixed").clear().type("20")
            await user.should_see("Prix attendu entre 45 et")
            user.find("Enregistrer").click()  # disabled
            self.assertEqual(self.feuille1.written, [])

            user.find(marker="rule-fixed").clear().type("95")
            await user.should_see(f"Prix calculé : 95,00{NBSP}€")
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains(f"Règle enregistrée pour 1{NBSP}nuit"))
            dialog, = user.find(ui.dialog).elements
            self.assertFalse(dialog.value)
            self.assertEqual(self.table(user).rows[1]["rule"], f"Prix fixe, 95{NBSP}€")
        self.assertEqual(self.feuille1.column("maj"), {night(0): "", night(1): "[95]", night(2): "", night(3): "non"})
        self.assertEqual(len(self.feuille1.written), 1)

    async def test_a_failed_save_is_told(self):
        async with self.user() as user:
            await self.open_night(user, 0)
            user.find(marker="rule-kind").click()
            user.find("Garder le prix actuel").click()
            with patch.object(sheets, "export_values", side_effect=ConnectionError("coupure")):
                user.find("Enregistrer").click()
                await until(lambda: user.notify.messages)
                dialog, = user.find(ui.dialog).elements
                self.assertTrue(dialog.value)  # the entry is not lost
        self.assertEqual(user.notify.messages, ["Règle non enregistrée. Google est injoignable."])

    async def test_update_request(self):
        write_journal((1, "INFO", "yield_revenue... DONE"))
        async with self.user() as user:
            await user.should_see("Prix envoyés à WuBook", retries=20)
            user.find("Mettre à jour").click()
            await user.should_see("En attente", retries=20)
            self.assertEqual(self.config.written, [(2, 3)])
            write_journal((-1, "INFO", "UPDATE_GO... DONE"))
            await user.open("/")
            await until(lambda: user.notify.contains("Mise à jour terminée"))
            await user.should_see("Mettre à jour")


    async def test_google_out_of_reach(self):
        with patch.object(sheets, "open_worksheet", side_effect=ConnectionError("coupure")):
            async with user_simulation(main_file=ROOT / "run_ui.py") as user:
                await user.open("/")
                user.find("Mot de passe").type(PASSWORD).trigger("keydown.enter")
                await user.should_see("Google Sheet illisible", retries=20)
                await user.should_see("Google est injoignable")

    async def test_history(self):
        async with self.user() as user:
            await user.open("/historique")
            await user.should_see("Aucun prix enregistré pour l'instant", retries=20)

            for days_ago, value in ((40, 70), (2, 82), (1, 75)):
                with patch.object(history, "_now", return_value=f"{TODAY - pd.Timedelta(days=days_ago):%Y-%m-%d} 08:00:00"):
                    history.save_competitor_price(iso(1), "LaPoste", value, "xotelo")
                    history.save_competitor_price(iso(1), "IbisCannes", 60, "agoda")
            history.save_competitor_price(iso(1 - 364), "LaPoste", 66, "xotelo")
            await user.open("/historique")
            await user.should_see(ui.table, retries=20)
            await user.should_see("7 prix de concurrents")
            row = self.table(user).rows[1]
            self.assertEqual((row["night"], row["current"]["text"], row["before"]["text"]), (iso(1), "75", "66"))
            shown = [(row[column["name"]] or {}).get("way") for column in self.table(user).columns[3:]]
            self.assertEqual(shown, ["", "up", "down"])

            user.find(ui.table).trigger("rowClick", [{}, {"night": iso(1)}, 0])
            await user.should_see(full_day(TODAY + pd.Timedelta(days=1)).capitalize(), retries=20)
            user.find(marker="export-all").click()
            exported = await user.download.next()
            self.assertIn(f"LaPoste;{iso(1)};75,00;{iso(-1)};xotelo", exported.text)
            user.find(marker="backup").click()
            copy = data_dir() / "copie.db"
            copy.write_bytes((await user.download.next()).content)
            with sqlite3.connect(copy) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM prix_concurrents").fetchone(), (7,))
            db.close()

    async def test_history_from_an_old_copy_of_the_sheet(self):
        tomorrow = TODAY + pd.Timedelta(days=1)
        year_before = tomorrow - data.A_YEAR
        copied = year_before - pd.Timedelta(days=20)
        with patch.object(history, "_now", return_value=f"{copied:%Y-%m-%d} 00:00:00"):
            history.save_competitor_price(year_before, "LaPoste", 66, "sheet")
        history.save_competitor_price(tomorrow, "LaPoste", 75, "xotelo")
        async with self.user() as user:
            await user.open("/historique")
            await user.should_see("1 prix sur 1 datent de plus de 14 jours avant la nuit", retries=20)
            self.assertEqual(self.table(user).rows[1]["before"]["tip"], f"66{NBSP}€ le {copied:%d/%m/%Y}")

            month, = [label for label, (first, last) in data.periods(year_before, tomorrow).items() if first <= year_before <= last]
            user.find(marker="period").click()
            user.find(month).click()
            await user.should_see(f"La comparaison commence avec la nuit du {tomorrow:%d/%m/%Y}", retries=20)
            # A single reading day: it is a column of its own, not counted back from each night.
            self.assertEqual([column["label"] for column in self.table(user).columns], ["Nuit", "Dernier prix", f"{copied:%d/%m}"])

    async def test_automation(self):
        write_journal((30, "INFO", "cleanup... DONE"), (4, "ERROR", "yield_revenue... FAILED"))
        with open(data_dir() / "automate.log", "a", encoding="utf-8") as journal:
            journal.write("Traceback (most recent call last):\n  File ...\nWubookError: refus de WuBook\n")
        async with self.user() as user:
            await user.open("/automate")
            await user.should_see("Les prix ne partent plus vers WuBook", retries=20)
            await user.should_see("Échec : Calculer les prix et les envoyer à WuBook")
            await user.should_see("WubookError: refus de WuBook")
            await user.should_see("toutes les 10 minutes environ")
            await user.should_see("chaque jour à 01:10")
            await user.should_not_see("cleanup... DONE")
            user.find("Alertes et erreurs seulement").click()
            await user.should_see("cleanup... DONE")

    async def test_the_settings_menu(self):
        async with self.user() as user:
            links, = [menu for menu in user.find(ui.menu).elements]
            self.assertEqual([link.props["href"] for link in links.descendants() if isinstance(link, ui.link)], list(theme.SETTINGS_PAGES))

    async def test_my_hotel(self):
        async with self.user() as user:
            await user.open("/parametres/hotel")
            await user.should_see("ses prix sont dans la colonne Aroma")
            user.find("Note Google").clear().type("8")
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains(f"1{NBSP}champ à corriger"))
            field, = user.find("Note Google").elements
            self.assertEqual(field.error, "Nombre entre 0 et 5, une décimale au plus")
            user.find("Note Google").clear().type("3.5")
            self.assertIsNone(field.error)
            user.find("Étoiles").click()
            user.find("3 étoiles").click()
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains("Hôtel enregistré"))
        mine = database.read_hotels()[0]
        self.assertEqual((mine.short, mine.etoiles, mine.note_google, mine.chambres), ("Aroma", 3, 3.5, 32))

    def choose(self, user, hotel_id):
        user.find(ui.table).trigger("rowClick", [{}, {"id": hotel_id}, 0])

    async def test_hotels_are_added_changed_and_removed(self):
        async with self.user() as user:
            await user.open("/parametres/hotels")
            await user.should_see(f"7{NBSP}concurrents sur 8{NBSP}hôtels suivis")
            self.assertEqual([row["role"][0] for row in self.table(user).rows], ["Mon hôtel", *["Concurrent"] * 7, "Suivi seulement"])

            self.choose(user, "espritdazur")
            await user.should_see("Colonne EspritDAzur du Sheet", retries=20)
            user.find("C'est un concurrent").click()
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains("Hotel Esprit d'Azur Nice enregistré"))
            await user.should_see(f"8{NBSP}concurrents sur 8{NBSP}hôtels suivis")
            self.assertIn("EspritDAzur", database.competitors())

            user.find("Ajouter un hôtel").click()
            await user.should_see("Titre de sa colonne dans le Sheet", retries=20)
            user.find("Nom").type("Hôtel des Mimosas").trigger("blur")
            user.find("TripAdvisor").type("https://www.tripadvisor.fr/Hotel_Review-g187224-d1-Reviews.html")
            user.find(marker="save").click()
            await until(lambda: user.notify.contains("Hôtel ajouté"))
            added = self.table(user).rows[-1]
            self.assertEqual((added["name"], added["short"], added["role"][0], added["stars"]), ("Hôtel des Mimosas", "HotelDesMimosas", "Suivi seulement", "–"))

            self.choose(user, "hoteldesmimosas")
            await user.should_see("Colonne HotelDesMimosas du Sheet", retries=20)
            for answer, left in (("Annuler", 10), ("Retirer de la liste", 9)):
                user.find(marker="remove").click()
                await user.should_see("Retirer Hôtel des Mimosas ?", retries=20)
                user.find(answer).click()
                await until(lambda: len(self.table(user).rows) == left)
                await user.should_not_see("Retirer Hôtel des Mimosas ?", retries=20)
            self.assertNotIn("HotelDesMimosas", database.followed())

    async def test_other_settings(self):
        write_journal((1, "INFO", "yield_revenue... DONE"))
        async with self.user() as user:
            await user.open("/parametres/reglages")
            await user.should_see(f"Avec 8{NBSP}hôtels suivis, un même prix est relevé tous les 5{NBSP}jours en moyenne.")
            user.find("Relever un prix toutes les").clear().type("20")
            await user.should_see(f"tous les 10{NBSP}jours")
            user.find("Prix maximum").clear().type("40")
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains(f"1{NBSP}champ à corriger"))
            self.assertEqual(database.read_settings().minutes_releve, 10)
            user.find("Prix maximum").clear().type("450")
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains("L'automate les applique dans la minute."))
        self.assertEqual((database.read_settings().minutes_releve, database.read_settings().prix_max), (20, 450))

    async def test_a_failed_change_is_told(self):
        async with self.user() as user:
            await user.open("/parametres/reglages")
            with patch.object(settings, "save_settings", side_effect=settings.Refused("Essai")):
                user.find("Enregistrer").click()
                await until(lambda: user.notify.contains("Non enregistré. Essai."))


if __name__ == "__main__":
    unittest.main()
