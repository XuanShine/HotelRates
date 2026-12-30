"""The pages, driven by a simulated user."""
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

from fakes import COMPETITORS, FakeWubook, change_settings, data_folder, seed_nights  # before nicegui: it sets its folder

from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from hotelrates import database, history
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
        database.fill_database()
        theme.Automation.requests = None

    def seed(self):
        change_settings(jours_vente=4, jours_suivis=4)
        with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 00:00:01"):  # before any reading of the tests
            nights = seed_nights(4, free=20, price=80)
            history.save_my_nights(pd.DataFrame({"prix": 3245, "libre": 20, "dispo": 32}, index=[nights[3]]))
        database.save_choices([nights[3]], maj="non", note="Festival")
        data._snapshot = (0, None)

    @asynccontextmanager
    async def user(self, log_in=True):
        async with user_simulation(main_file=ROOT / "run_ui.py") as user:
            await user.open("/")
            if log_in:
                user.find("Mot de passe").type(PASSWORD).trigger("keydown.enter")
                await user.should_see("Période d'évolution", retries=20)
                await user.open("/prix")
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
            for path in (*theme.PAGES, *theme.SETTINGS_PAGES, "/n-importe-quoi"):
                response = await user.http_client.get(path)
                self.assertEqual((response.status_code, response.headers["location"]), (307, "/login"), path)

    async def test_api_authentication(self):
        with patch.dict(os.environ, API_TOKEN="secret-token"):
            async with self.user(log_in=False) as user:
                # Without token or session: 401 JSON, never a redirect.
                for path in ("/api/prix", "/api/hotels", "/api/chambres", "/api/docs"):
                    response = await user.http_client.get(path)
                    self.assertEqual(response.status_code, 401, path)
                    self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
                    self.assertIn("detail", response.json())

                # Wrong token -> 401.
                response = await user.http_client.get("/api/prix", headers={"Authorization": "Bearer wrong"})
                self.assertEqual(response.status_code, 401)

                # Valid token -> 200 on API, never opens web pages or /apixyz.
                headers = {"Authorization": "Bearer secret-token"}
                self.assertEqual((await user.http_client.get("/api/prix", headers=headers)).status_code, 200)
                self.assertEqual((await user.http_client.get("/api/hotels", headers=headers)).status_code, 200)
                self.assertEqual((await user.http_client.get("/api/chambres", headers=headers)).status_code, 200)
                for path in ("/", "/historique", "/apixyz"):
                    response = await user.http_client.get(path, headers=headers)
                    self.assertEqual((response.status_code, response.headers["location"]), (307, "/login"), path)

        # Empty API_TOKEN refuses even an empty Bearer header.
        with patch.dict(os.environ, API_TOKEN=""):
            async with self.user(log_in=False) as user:
                response = await user.http_client.get("/api/prix", headers={"Authorization": "Bearer "})
                self.assertEqual(response.status_code, 401)

        # Logged-in session can access the API and its documentation.
        async with self.user() as user:
            self.assertEqual((await user.http_client.get("/api/prix")).status_code, 200)
            self.assertEqual((await user.http_client.get("/api/docs")).status_code, 200)

    async def test_the_interface_stays_closed_until_a_password_is_chosen(self):
        with patch.dict(os.environ, UI_PASSWORD=""):
            async with self.user(log_in=False) as user:
                await user.should_see("Ajouter cette ligne au fichier .env")
                await user.should_not_see(ui.input)

    async def test_prices(self):
        self.seed()
        async with self.user() as user:
            await user.should_see(f"80,00{NBSP}€")
            await user.should_see("20 sur 32")
            rows = self.table(user).rows
            self.assertEqual([row["night"] for row in rows], [iso(n) for n in range(4)])
            event = rows[3]["event"].split(" · ")[0]  # a public holiday may follow the note
            self.assertEqual((rows[3]["price"], event, rows[3]["rule"]), (3245, "Festival", "Figé"))

    async def test_a_rule_is_previewed_then_saved(self):
        self.seed()
        async with self.user() as user:
            await self.open_night(user, 1)
            await user.should_see(f"actuellement 80,00{NBSP}€")
            user.find(marker="rule-kind").click()
            user.find("Prix fixe").click()
            user.find(marker="rule-fixed").clear().type("20")
            await user.should_see("Prix attendu entre 45 et")
            user.find("Enregistrer").click()  # disabled
            self.assertNotIn(iso(1), database.read_choices())

            user.find(marker="rule-fixed").clear().type("95")
            await user.should_see(f"Prix calculé : 95,00{NBSP}€")
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains(f"Règle enregistrée pour 1{NBSP}nuit"))
            dialog, = user.find(ui.dialog).elements
            self.assertFalse(dialog.value)
            self.assertEqual(self.table(user).rows[1]["rule"], f"Prix fixe, 95{NBSP}€")
        self.assertEqual(database.read_choices()[iso(1)].maj, "[95]")

    async def test_a_failed_save_is_told(self):
        self.seed()
        async with self.user() as user:
            await self.open_night(user, 0)
            user.find(marker="rule-kind").click()
            user.find("Garder le prix actuel").click()
            with patch.object(data, "save_nights", side_effect=ConnectionError("coupure")):
                user.find("Enregistrer").click()
                await until(lambda: user.notify.messages)
                dialog, = user.find(ui.dialog).elements
                self.assertTrue(dialog.value)  # the entry is not lost
        self.assertTrue(user.notify.messages)

    async def test_update_request(self):
        write_journal((1, "INFO", "yield_revenue... DONE"))
        async with self.user() as user:
            await user.should_see("Prix envoyés à WuBook", retries=20)
            user.find("Mettre à jour").click()
            await user.should_see("En attente", retries=20)
            self.assertTrue(database.take_requests())
            write_journal((-1, "INFO", "UPDATE_GO... DONE"))
            await user.open("/")
            await until(lambda: user.notify.contains("Mise à jour terminée"))
            await user.should_see("Mettre à jour")


    async def test_database_out_of_reach(self):
        with patch.object(data, "read_snapshot", side_effect=ConnectionError("coupure")):
            async with user_simulation(main_file=ROOT / "run_ui.py") as user:
                await user.open("/")
                user.find("Mot de passe").type(PASSWORD).trigger("keydown.enter")
                await user.should_see("Base de données illisible", retries=20)
                await user.should_see("coupure")
                for path in ("/prix", "/analyse"):
                    await user.open(path)
                    await user.should_see("Base de données illisible", retries=20)

    async def test_night_dialog_shows_dash_for_no_offer(self):
        self.seed()
        with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 14:20:00"):
            history.save_competitor_price(iso(0), "Casabella", None, "xotelo")
        async with self.user() as user:
            await self.open_night(user, 0)
            await user.should_see(f"Xotelo, {TODAY:%d/%m} à 14:20")
            await user.should_not_see("aucune offre")

    async def test_history(self):
        async with self.user() as user:
            await user.open("/historique")
            await user.should_see("Aucun prix enregistré pour l'instant", retries=20)

            for days_ago, value in ((40, 70), (2, 82), (1, 75)):
                with patch.object(history, "_now", return_value=f"{TODAY - pd.Timedelta(days=days_ago):%Y-%m-%d} 08:00:00"):
                    history.save_competitor_price(iso(1), "LaPoste", value, "xotelo")
                    history.save_competitor_price(iso(1), "IbisCannes", 60, "agoda")
            with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 09:00:00"):
                history.save_competitor_price(iso(1), "IbisCannes", None, "xotelo")  # latest reading: no offer
                history.save_competitor_price(iso(1 - 364), "LaPoste", 66, "xotelo")
                history.save_prices_by_adults(iso(1), [("LaPoste", 3, 125), ("Aroma", 2, 93), ("Aroma", 3, 130)])
            with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 09:05:00"):
                history.save_my_nights(pd.DataFrame({"prix": [88], "libre": [15], "dispo": [32]}, index=[TODAY + pd.Timedelta(days=1)]))

            await user.open("/historique")
            await user.should_see(ui.table, retries=20)
            await user.should_see("12 relevés depuis")
            await user.should_see("Documentation de l'API")
            row = self.table(user).rows[1]
            self.assertEqual((row["night"], row["current"]["text"], row["before"]["text"]), (iso(1), "75", "66"))
            shown = [(row[column["name"]] or {}).get("way") for column in self.table(user).columns[3:]]
            self.assertEqual(shown, ["", "up", "down"])

            # IbisCannes: latest reading is no offer -> "Prix actuel" is "–" with date tip, today's cell is "–" with "Aucune offre".
            hotel_select, = user.find(marker="hotel").elements
            hotel_select.set_value("IbisCannes")
            await user.should_see("IbisCannes, 2 adultes : prix de chaque nuit au fil des relevés", retries=20)
            ibis_row = self.table(user).rows[1]
            self.assertEqual(ibis_row["current"], {"text": "–", "way": "", "tip": f"Aucune offre le {TODAY:%d/%m/%Y}"})
            today_col = self.table(user).columns[-1]["name"]
            self.assertEqual(ibis_row[today_col], {"text": "–", "way": "", "tip": "Aucune offre"})
            self.assertIsNone(self.table(user).rows[0].get(today_col))  # no reading for night 0

            # Switch back to LaPoste, then adults to 3 -> shows 125 for LaPoste.
            hotel_select.set_value("LaPoste")
            await user.should_see("LaPoste, 2 adultes : prix de chaque nuit au fil des relevés", retries=20)
            adults_select, = user.find(marker="adults").elements
            adults_select.set_value(3)
            await user.should_see("LaPoste, 3 adultes : prix de chaque nuit au fil des relevés", retries=20)
            self.assertEqual(self.table(user).rows[1]["current"]["text"], "125")

            # Switch hotel to Aroma (prix envoyé à WuBook) -> resets adults to 2 and disables it, shows 88.
            hotel_select.set_value("wubook")
            await user.should_see("Aroma (prix envoyé à WuBook), 2 adultes", retries=20)
            self.assertEqual(adults_select.value, 2)
            self.assertFalse(adults_select.enabled)
            self.assertEqual(self.table(user).rows[1]["current"]["text"], "88")

            # Switch hotel to Aroma (prix public) -> re-enables adults, shows 93 (2 adults) and 130 (3 adults).
            hotel_select.set_value("Aroma")
            await user.should_see("Aroma (prix public), 2 adultes", retries=20)
            self.assertTrue(adults_select.enabled)
            self.assertEqual(self.table(user).rows[1]["current"]["text"], "93")
            adults_select.set_value(3)
            await user.should_see("Aroma (prix public), 3 adultes", retries=20)
            self.assertEqual(self.table(user).rows[1]["current"]["text"], "130")

            # Night dialog on "Aroma (prix public)" + 2 adults: shows Aroma's public price (93 €), not WuBook (88 €),
            # and IbisCannes has "–" in Dernier prix & Variation.
            adults_select.set_value(2)
            await user.should_see("Aroma (prix public), 2 adultes", retries=20)
            user.find(ui.table).trigger("rowClick", [{}, {"night": iso(1)}, 0])
            await user.should_see(full_day(TODAY + pd.Timedelta(days=1)).capitalize(), retries=20)
            dialog_table, = [table for table in user.find(ui.table).elements if table.row_key == "hotel"]
            dialog_rows = {row["hotel"]: row for row in dialog_table.rows}
            self.assertEqual(dialog_rows["Aroma"]["last"], f"93{NBSP}€")
            self.assertEqual((dialog_rows["IbisCannes"]["last"], dialog_rows["IbisCannes"]["change"]), ("–", "–"))
            self.assertIn(f"60{NBSP}€", dialog_rows["IbisCannes"]["first"])
            await user.should_not_see("Aucune offre au dernier relevé")

            user.find(marker="export-all").click()
            exported = await user.download.next()
            self.assertIn(f"LaPoste;{iso(1)};75,00;{iso(-1)};xotelo", exported.text)
            user.find(marker="backup").click()
            copy = data_dir() / "copie.db"
            copy.write_bytes((await user.download.next()).content)
            with sqlite3.connect(copy) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM prixhotel").fetchone(), (12,))
            db.close()

    async def test_history_only_no_offer_and_past_period(self):
        # Casabella only has no-offer readings on the coming period -> table shown with "–", not empty message.
        with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 08:00:00"):
            history.save_competitor_price(iso(1), "Casabella", None, "xotelo")
        # Past month: LaPoste had 66 € then a no-offer reading -> "Dernier prix" keeps 66, no-offer day shows "–".
        past_night = (TODAY.replace(day=1) - pd.Timedelta(days=5)).normalize()
        d1 = past_night - pd.Timedelta(days=2)
        d2 = past_night - pd.Timedelta(days=1)
        with patch.object(history, "_now", return_value=f"{d1:%Y-%m-%d} 08:00:00"):
            history.save_competitor_price(past_night, "LaPoste", 66, "xotelo")
        with patch.object(history, "_now", return_value=f"{d2:%Y-%m-%d} 08:00:00"):
            history.save_competitor_price(past_night, "LaPoste", None, "xotelo")

        async with self.user() as user:
            await user.open("/historique")
            await user.should_see("LaPoste, 2 adultes", retries=20)

            hotel_select, = user.find(marker="hotel").elements
            hotel_select.set_value("Casabella")
            await user.should_see("Casabella, 2 adultes", retries=20)
            await user.should_not_see("Aucun prix relevé pour cet hôtel sur cette période.")
            row = self.table(user).rows[1]
            self.assertEqual(row["current"], {"text": "–", "way": "", "tip": f"Aucune offre le {TODAY:%d/%m/%Y}"})
            self.assertEqual(row[self.table(user).columns[-1]["name"]], {"text": "–", "way": "", "tip": "Aucune offre"})

            hotel_select.set_value("LaPoste")
            await user.should_see("LaPoste, 2 adultes", retries=20)
            past_month, = [
                label for label, (first, last) in data.periods(past_night, TODAY + pd.Timedelta(days=1)).items()
                if first <= past_night <= last and not label.endswith("nuits")
            ]
            period_select, = user.find(marker="period").elements
            period_select.set_value(past_month)
            await user.should_see(ui.table, retries=20)
            self.assertEqual(self.table(user).columns[1]["label"], "Dernier prix")
            past_row = next(r for r in self.table(user).rows if r["night"] == f"{past_night:%Y-%m-%d}")
            self.assertEqual(past_row["current"]["text"], "66")
            self.assertEqual(past_row[self.table(user).columns[-1]["name"]], {"text": "–", "way": "", "tip": "Aucune offre"})

    async def test_history_works_with_my_prices_only(self):
        history.save_my_nights(pd.DataFrame({"prix": [88], "libre": [15], "dispo": [32]}, index=[TODAY + pd.Timedelta(days=1)]))
        async with self.user() as user:
            await user.open("/historique")
            await user.should_see("Aroma (prix envoyé à WuBook), 2 adultes", retries=20)
            self.assertEqual(self.table(user).rows[1]["current"]["text"], "88")
            adults_select, = user.find(marker="adults").elements
            self.assertFalse(adults_select.enabled)

    async def test_history_from_an_old_copy(self):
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
        write_journal((30, "INFO", "fill_missing_price... DONE"), (4, "ERROR", "yield_revenue... FAILED"))
        with open(data_dir() / "automate.log", "a", encoding="utf-8") as journal:
            journal.write("Traceback (most recent call last):\n  File ...\nWubookError: refus de WuBook\n")
        async with self.user() as user:
            await user.open("/automate")
            await user.should_see("Les prix ne partent plus vers WuBook", retries=20)
            await user.should_see("Échec : Calculer les prix et les envoyer à WuBook")
            await user.should_see("WubookError: refus de WuBook")
            await user.should_see("toutes les 10 minutes environ")
            await user.should_see("Relever une nuit pour 1 à 4 adultes")
            await user.should_see("toutes les 30 minutes")
            await user.should_see("chaque jour à 01:10")
            await user.should_see("Lire les réservations dans le PMS")
            await user.should_not_see("fill_missing_price... DONE")
            user.find("Alertes et erreurs seulement").click()
            await user.should_see("fill_missing_price... DONE")

    async def test_the_navigation_menus(self):
        async with self.user() as user:
            nav, = [el for el in user.find(ui.element).elements if el.tag == "nav"]
            nav_links = [child.props["href"] for child in nav.default_slot.children if isinstance(child, ui.link)]
            self.assertEqual(nav_links, list(theme.PAGES))
            settings_menu, = user.find(ui.menu).elements
            settings_links = [link.props["href"] for link in settings_menu.descendants() if isinstance(link, ui.link)]
            self.assertEqual(settings_links, list(theme.SETTINGS_PAGES))
            self.assertEqual(settings_links, ["/parametres/hotel", "/parametres/hotels", "/parametres/wubook", "/parametres/reglages"])

    async def test_dashboard(self):
        self.seed()
        change_settings(jours_suivis=10)
        with FakeWubook():
            settings.download_rooms()
            settings.save_room_adults(329039, 2)

        twenty_days_ago = f"{TODAY - pd.Timedelta(days=20):%Y-%m-%d} 09:00:00"
        ten_days_ago = f"{TODAY - pd.Timedelta(days=10):%Y-%m-%d} 09:00:00"
        recent = f"{TODAY:%Y-%m-%d} 14:00:00"
        with patch.object(history, "_now", return_value=twenty_days_ago):
            history.save_competitor_price(iso(0), "LaPoste", 70, "xotelo")
            history.save_competitor_price(iso(0), "EspritDAzur", 61, "xotelo")
            history.save_read_prices({2: {iso(0): 75.0}})
            history.save_competitor_price(iso(0), "Aroma", 68.4, "booking", adults=2)
        with patch.object(history, "_now", return_value=ten_days_ago):
            history.save_competitor_price(iso(0), "LaPoste", 76, "xotelo")
            history.save_read_prices({2: {iso(0): 80.0}})
            history.save_competitor_price(iso(0), "Aroma", 70.0, "booking", adults=2)
        with patch.object(history, "_now", return_value=recent):
            history.save_competitor_price(iso(0), "LaPoste", 82, "xotelo")
            history.save_competitor_price(iso(0), "Casabella", None, "xotelo")
            history.save_read_prices({2: {iso(0): 78.0}})
            history.save_competitor_price(iso(0), "Aroma", 73.4, "booking", adults=2)
            history.save_competitor_price(iso(1), "Aroma", None, "booking", adults=2)

        async with self.user() as user:
            with (
                patch.object(history, "public_prices", wraps=history.public_prices) as read_public,
                patch.object(history, "my_current_prices", wraps=history.my_current_prices) as read_mine,
                patch.object(history, "my_booking_prices", wraps=history.my_booking_prices) as read_booking,
            ):
                await user.open("/")
                await user.should_see(ui.table, retries=20)
                await until(lambda: bool(self.table(user).rows))

                # 4 tabs present; default is 1 personne (no room selected -> "–" and link to /parametres/wubook, no Booking -> link to /recuperer).
                tabs_el, = user.find(marker="adults").elements
                tab_labels = [tab.props["label"] for tab in tabs_el.descendants() if isinstance(tab, ui.tab)]
                self.assertEqual(tab_labels, ["1 personne", "2 personnes", "3 personnes", "4 personnes"])
                await user.should_see("aucun type de chambre n'est choisi pour 1 personne")
                wubook_links = [el.props["href"] for el in user.find(ui.link).elements if el.props.get("href") == "/parametres/wubook"]
                self.assertTrue(wubook_links)
                await user.should_see("Prix Booking : pas encore relevé pour 1 personne.")
                fetch_links = [el.props["href"] for el in user.find(ui.link).elements if el.props.get("href") == "/recuperer"]
                self.assertTrue(fetch_links)
                self.assertEqual(self.table(user).rows[0]["current"]["text"], "–")
                self.assertIsNone(self.table(user).rows[0]["booking"])

                # Column order matches mockup: Date, Occupation, Prix actuel WuBook, Prix Booking, Prix calculé, MAJ, then competitors.
                self.assertEqual(
                    [col.get("short_label", col["label"]) for col in self.table(user).columns],
                    ["Date", "Occupation", "Prix actuel WuBook", "Prix Booking", "Prix calculé", "MAJ", *COMPETITORS],
                )

                # Switch to 2 personnes: room is selected, shows current price, Booking price, arrows and deltas.
                tabs_el.set_value(2)
                await until(lambda: self.table(user).rows[0]["current"]["text"] == f"78,00{NBSP}€")
                tonight = self.table(user).rows[0]
                self.assertEqual(tonight["current"]["delta"], {"way": "down", "icon": "keyboard_arrow_down", "text": "−2"})
                self.assertEqual(tonight["booking"]["text"], f"73,40{NBSP}€")
                self.assertEqual(tonight["booking"]["delta"], {"way": "up", "icon": "keyboard_arrow_up", "text": "+3"})
                self.assertEqual(self.table(user).rows[1]["booking"]["text"], "–")
                self.assertIsNone(self.table(user).rows[2]["booking"])
                self.assertEqual(tonight["hotel_laposte"]["text"], f"82{NBSP}€")
                self.assertEqual(tonight["hotel_laposte"]["delta"], {"way": "up", "icon": "keyboard_arrow_up", "text": "+6"})
                self.assertEqual(tonight["hotel_casabella"]["text"], "–")

                # Changing period updates deltas without re-reading history.
                pub_calls, mine_calls, booking_calls = read_public.call_count, read_mine.call_count, read_booking.call_count
                since_toggle, = user.find(marker="since").elements
                since_toggle.set_value("Tous")
                await until(lambda: self.table(user).rows[0]["hotel_laposte"]["delta"]["text"] == "+12")
                self.assertEqual(self.table(user).rows[0]["current"]["delta"], {"way": "up", "icon": "keyboard_arrow_up", "text": "+3"})
                self.assertEqual(self.table(user).rows[0]["booking"]["delta"], {"way": "up", "icon": "keyboard_arrow_up", "text": "+5"})
                self.assertEqual((read_public.call_count, read_mine.call_count, read_booking.call_count), (pub_calls, mine_calls, booking_calls))

                # Toggle "Tous les hôtels suivis" adds EspritDAzur.
                hotels_toggle, = user.find(marker="hotels").elements
                hotels_toggle.set_value("all")
                await until(lambda: "EspritDAzur" in [col["label"] for col in self.table(user).columns])
                self.assertEqual(self.table(user).rows[0]["hotel_espritdazur"]["text"], f"61{NBSP}€")
                self.assertTrue(self.table(user).rows[0]["hotel_espritdazur"]["old"])

                # Clicking a row opens the night dialog.
                user.find(ui.table).trigger("rowClick", [{}, {"night": iso(0)}, 0])
                await user.should_see("Évolution des prix pour cette nuit", retries=20)

    async def test_dashboard_keeps_database_prices_when_snapshot_fails(self):
        self.seed()
        change_settings(jours_suivis=5)
        with FakeWubook():
            settings.download_rooms()
            settings.save_room_adults(405127, 1)
        with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 10:00:00"):
            history.save_read_prices({1: {iso(0): 68.5}})
            history.save_prices_by_adults(iso(0), [("LaPoste", 1, 74)])

        with patch.object(data, "read_snapshot", side_effect=ConnectionError("coupure")):
            async with user_simulation(main_file=ROOT / "run_ui.py") as user:
                await user.open("/")
                user.find("Mot de passe").type(PASSWORD).trigger("keydown.enter")
                await user.should_see("Base de données illisible", retries=20)
                await until(lambda: bool(self.table(user).rows))
                tonight = self.table(user).rows[0]
                self.assertEqual(tonight["current"]["text"], f"68,50{NBSP}€")
                self.assertEqual(tonight["hotel_laposte"]["text"], f"74{NBSP}€")
                self.assertEqual(tonight["occupancy"]["text"], "–")
                self.assertEqual(tonight["calculated"]["text"], "–")

    async def test_my_hotel(self):
        async with self.user() as user:
            await user.open("/parametres/hotel")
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
            self.assertEqual((self.table(user).rows[0]["ville"], self.table(user).rows[1]["ville"], self.table(user).rows[-1]["ville"]),
                             ("Grasse", "Peymeinade", "Nice"))

            self.choose(user, "espritdazur")
            await user.should_see("Nom court EspritDAzur", retries=20)
            user.find("C'est un concurrent").click()
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains("Hotel Esprit d'Azur Nice enregistré"))
            await user.should_see(f"8{NBSP}concurrents sur 8{NBSP}hôtels suivis")
            self.assertIn("EspritDAzur", database.competitors())

            user.find("Ajouter un hôtel").click()
            await user.should_see("Nom court", retries=20)
            name, = [field for field in user.find(ui.input).elements if field.props.get("label") == "Nom"]
            with user:
                name.value = "Hôtel des Mimosas"
            user.find(ui.input).trigger("blur")
            user.find("TripAdvisor").type("https://www.tripadvisor.fr/Hotel_Review-g187224-d1-Reviews.html")
            user.find(marker="save").click()
            await until(lambda: user.notify.contains(f"1{NBSP}champ à corriger"))
            user.find("Ville").type("Grasse")
            user.find(marker="save").click()
            await until(lambda: user.notify.contains("Hôtel ajouté"))
            added = self.table(user).rows[-1]
            self.assertEqual((added["name"], added["ville"], added["short"], added["role"][0], added["stars"]),
                             ("Hôtel des Mimosas", "Grasse", "HotelDesMimosas", "Suivi seulement", "–"))

            self.choose(user, "hoteldesmimosas")
            await user.should_see("Nom court HotelDesMimosas", retries=20)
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
            await user.should_see("Stratégies de prix")
            await user.should_see("A besoin du PMS.")
            await user.should_see(f"Avec 8{NBSP}hôtels suivis, un même prix est relevé tous les 5{NBSP}jours.")
            await user.should_see(f"Pour 1 à 4 adultes, chaque nuit est relevée toutes les 45{NBSP}heures.")
            user.find("Relever un prix toutes les").clear().type("20")
            await user.should_see(f"tous les 10{NBSP}jours")
            user.find("Relever une nuit pour 1 à 4 adultes toutes les").clear().type("60")
            await user.should_see(f"tous les 4{NBSP}jours")
            user.find("Prix maximum").clear().type("40")
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains(f"1{NBSP}champ à corriger"))
            self.assertEqual(database.read_settings().minutes_releve, 10)
            user.find("Prix maximum").clear().type("450")
            shown_select, = user.find(marker="strategies-affichees").elements
            shown_select.set_value(["prevision"])
            user.find("Enregistrer").click()
            await until(lambda: user.notify.contains("L'automate les applique dans la minute."))
        saved = database.read_settings()
        self.assertEqual(
            (saved.minutes_releve, saved.minutes_adultes, saved.prix_max, saved.strategie, saved.strategies_affichees),
            (20, 60, 450, "v1", "prevision"),
        )

    async def test_a_failed_change_is_told(self):
        async with self.user() as user:
            await user.open("/parametres/reglages")
            with patch.object(settings, "save_settings", side_effect=settings.Refused("Essai")):
                user.find("Enregistrer").click()
                await until(lambda: user.notify.contains("Non enregistré. Essai."))

    async def test_wubook_rooms(self):
        with FakeWubook() as wubook:
            async with self.user() as user:
                await user.open("/parametres/wubook")
                await user.should_see("Aucun type de chambre pour l'instant")
                await user.should_see("Le bouton « Télécharger les types de chambres » les lit dans WuBook. Il n'y change rien.")

                user.find("Télécharger les types de chambres").click()
                await until(lambda: user.notify.contains(f"3{NBSP}types de chambres téléchargés"))
                await user.should_see(f"3{NBSP}types de chambres, téléchargés le", retries=20)
                await user.should_see("Double économique")
                await user.should_see("2C · 2 personnes")
                await user.should_see("Single économique")
                await user.should_see("sstd · 1 personne · virtuelle, liée à Double économique · suit le prix de Double économique")
                await user.should_see("Familiale")
                await user.should_see("fblc · 3 personnes, dont 1 enfant")

                double_select, = user.find(marker="synchro-329039").elements
                double_select.set_value(2)
                await until(lambda: user.notify.contains("Double économique : 2 adultes"))
                self.assertEqual(next(r for r in database.read_rooms() if r.id == 329039).synchro_adulte, 2)

                await user.open("/parametres/wubook")
                await user.should_see("Double économique", retries=20)
                double_select, = user.find(marker="synchro-329039").elements
                self.assertEqual(double_select.value, 2)

                with patch.object(settings, "save_room_adults", side_effect=settings.Refused("Essai")) as save_mock:
                    double_select.set_value(4)
                    await until(lambda: user.notify.contains("Non enregistré. Essai."))
                self.assertEqual(double_select.value, 2)
                self.assertEqual(save_mock.call_count, 1)

                double_select.set_value(None)
                await until(lambda: user.notify.contains("Double économique : aucun"))
                self.assertIsNone(next(r for r in database.read_rooms() if r.id == 329039).synchro_adulte)

                double_select.set_value(2)
                await until(lambda: next(r for r in database.read_rooms() if r.id == 329039).synchro_adulte == 2)

                wubook.refusals = {"fetch_rooms": [-10, "Trop de requêtes"]}
                user.find("Télécharger les types de chambres").click()
                await until(lambda: user.notify.contains("Non téléchargé. WuBook a répondu : Trop de requêtes (code -10)."))
                await user.should_see("Double économique")
                self.assertEqual(len(database.read_rooms()), 3)

    async def test_strategies_page(self):
        async with self.user() as user:
            await user.open("/strategies")
            await user.should_see("Aucun calcul pour l'instant", retries=20)
            await user.should_see("Il apparaîtra au prochain calcul de l'automate.")

            self.seed()
            nights = pd.date_range(TODAY, periods=3)
            with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 14:30:00"):
                history.save_strategies(pd.DataFrame([
                    {"nuit": nights[0], "strategie": "v1", "base": None, "prix": 80.0, "raison": "Dans l'objectif"},
                    {"nuit": nights[0], "strategie": "prevision", "base": 90.0, "prix": 90.0, "raison": "21 ch. attendues sur 25, +6 %"},
                    {"nuit": nights[1], "strategie": "v1", "base": None, "prix": 84.0, "raison": "5 points au-dessus de l'objectif"},
                    {"nuit": nights[1], "strategie": "prevision", "base": 78.0, "prix": 78.0, "raison": "16 ch. attendues sur 25, −4 %"},
                    {"nuit": nights[2], "strategie": "v1", "base": None, "prix": 95.0, "raison": "Prix fixe"},
                    {"nuit": nights[2], "strategie": "prevision", "base": None, "prix": None, "raison": "Pas assez de ventes récentes"},
                ]))
            data._snapshot = (0, None)

            # Deux stratégies affichées (v1, prevision)
            await user.open("/strategies")
            await user.should_see("Stratégie appliquée : V1", retries=20)
            await user.should_see(f"Calculé le {TODAY:%d/%m/%Y} à 14:30")
            # Sur les 2 nuits avec tous les prix (nights[0] et nights[1]) : envoyé moyen = 80,00 €, V1 = 82,00 € (+2,00 €), Prévision = 84,00 € (+4,00 €).
            await user.should_see(f"80,00{NBSP}€")
            await user.should_see(f"+2,00{NBSP}€ face au prix envoyé")
            await user.should_see(f"+4,00{NBSP}€ face au prix envoyé")
            self.assertEqual([col["label"] for col in self.table(user).columns], ["Nuit", "Prix envoyé", "V1", "Prévision", "Concurrents"])
            rows = self.table(user).rows
            self.assertEqual([row["night"] for row in rows], [iso(0), iso(1), iso(2)])
            self.assertEqual(rows[0]["price_prevision_text"], f"90,00{NBSP}€")
            self.assertEqual(rows[0]["reason_prevision"], "21 ch. attendues sur 25, +6 %")
            self.assertEqual(rows[0]["market_text"], "60 · 90 · 120")
            self.assertEqual(rows[2]["price_prevision_text"], "–")

            # Une seule stratégie affichée (prevision)
            change_settings(strategies_affichees="prevision")
            await user.open("/strategies")
            await user.should_see("Stratégie appliquée : V1", retries=20)
            self.assertEqual([col["label"] for col in self.table(user).columns], ["Nuit", "Prix envoyé", "Prévision", "Concurrents"])


if __name__ == "__main__":
    unittest.main()
