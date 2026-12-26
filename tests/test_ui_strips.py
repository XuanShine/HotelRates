"""Dashboard 3: price strips, axis, and the night panel."""
import gc
import os
import sys
import unittest
from contextlib import asynccontextmanager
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
from hotelrates.models import Hotel
from hotelrates.ui import data, strips, strips_page
from hotelrates.ui.formats import NBSP

PASSWORD = "un mot de passe d'essai"
TODAY = pd.Timestamp.now().normalize()


def iso(offset):
    return f"{TODAY + pd.Timedelta(days=offset):%Y-%m-%d}"


def _hotel(short, concurrent=True, mine=False):
    return Hotel(
        id=short.lower(), name=short, short=short, id_tripadvisor=f"g1-d{short}",
        concurrent=concurrent, mon_hotel=mine,
    )


def _readings(rows):
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["nuit"] = pd.to_datetime(frame["nuit"])
    frame["releve_le"] = pd.to_datetime(frame["releve_le"])
    return frame.sort_values("releve_le")


class AxisTests(unittest.TestCase):
    def test_axis_without_prices_is_the_default_scale(self):
        low, high, ticks = strips.axis([])
        self.assertEqual((low, high), (50.0, 150.0))
        self.assertGreaterEqual(len(ticks), 4)
        self.assertLessEqual(len(ticks), 8)

    def test_axis_rounds_to_tens_and_keeps_at_least_forty_euros(self):
        rows = [_row_with_prices([83])]
        low, high, ticks = strips.axis(rows)
        self.assertEqual(low, 80.0)
        self.assertGreaterEqual(high - low, 40)
        self.assertGreaterEqual(len(ticks), 4)
        self.assertLessEqual(len(ticks), 8)

    def test_axis_uses_the_ninety_seventh_percentile(self):
        prices = [60] * 20 + [400]
        low, high, _ticks = strips.axis([_row_with_prices(prices)])
        self.assertEqual(low, 60.0)
        self.assertLess(high, 400)
        self.assertGreaterEqual(high, 60)

    def test_position_is_clamped(self):
        self.assertEqual(strips.position(40, 50, 150), 0.0)
        self.assertEqual(strips.position(200, 50, 150), 100.0)
        self.assertEqual(strips.position(100, 50, 150), 50.0)

    def test_last_tick_is_never_closer_than_one_step(self):
        rows = [_row_with_prices([83])]
        _low, _high, ticks = strips.axis(rows)
        self.assertGreaterEqual(len(ticks), 2)
        gaps = [ticks[i + 1] - ticks[i] for i in range(len(ticks) - 1)]
        step = min(gaps)
        self.assertGreaterEqual(ticks[-1] - ticks[-2], step - 1e-9)


def _row_with_prices(prices):
    return {
        "marks": [{"price": price} for price in prices],
        "mine": None,
        "calculated_known": False,
        "calculated": None,
    }


class NightRowsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        database.fill_database()
        data._sheets.clear()
        self.feuille1 = FakeWorksheet("Feuille1", [
            ["  ", "Evenement", "maj", "Dispo", "Libre", "Aroma", "ecart_TO", *COMPETITORS],
            *([night(n), "", "", 32, 20, 80, "", 60, 70, 80, 90, 100, 110, 120] for n in range(3)),
            [night(3), "Festival", "non", 32, 20, 90, "", 60, 70, 80, 90, 100, 110, 120],
        ])
        self.config = FakeWorksheet("config", [["config", "Nom", "value"], ["update_go", "Exécuter", False]])
        self.enterContext(use_worksheets(self.feuille1, self.config))
        self.sheet = data.read_sheet("sheet")
        self.hotels = [hotel for hotel in database.read_hotels() if hotel.concurrent]
        self.nights = list(pd.date_range(TODAY, periods=3))

    def _public(self, extra=()):
        rows = []
        read = f"{TODAY:%Y-%m-%d} 15:30:00"
        for stay in self.nights:
            for hotel, price in zip(self.hotels, (60, 70, 80, 90, 100, 110, 120)):
                rows.append({
                    "nuit": stay, "hotel": hotel.short, "prix": price, "releve_le": read,
                    "source": "agoda", "adulte": 2,
                })
        rows.extend(extra)
        return _readings(rows)

    def test_median_uses_competitors_only(self):
        followed = _hotel("EspritDAzur", concurrent=False)
        readings = self._public([{
            "nuit": TODAY, "hotel": "EspritDAzur", "prix": 300, "releve_le": f"{TODAY:%Y-%m-%d} 15:30:00",
            "source": "xotelo", "adulte": 2,
        }])
        rows = strips.night_rows(
            self.sheet, self.nights, self.hotels + [followed], 2, readings,
            pd.DataFrame(), pd.DataFrame(), pd.Timedelta(days=7), False,
        )
        self.assertEqual(rows[0]["median"], 90)
        self.assertTrue(any(mark["hotel"] == "EspritDAzur" and not mark["used"] for mark in rows[0]["marks"]))

    def test_outlier_is_kept_off_the_axis(self):
        readings = self._public()
        readings.loc[readings["hotel"] == "IbisCannes", "prix"] = 4545
        rows = strips.night_rows(
            self.sheet, self.nights, self.hotels, 2, readings,
            pd.DataFrame(), pd.DataFrame(), None, False,
        )
        self.assertTrue(any(item["hotel"] == "IbisCannes" for item in rows[0]["ignored"]))
        self.assertFalse(any(mark["hotel"] == "IbisCannes" for mark in rows[0]["marks"]))
        self.assertLess(rows[0]["high"], 200)

    def test_no_offer_counts_competitors_without_a_price(self):
        readings = self._public()
        readings.loc[(readings["hotel"] == "Casabella") & (readings["nuit"] == TODAY), "prix"] = float("nan")
        rows = strips.night_rows(
            self.sheet, [TODAY], self.hotels, 2, readings,
            pd.DataFrame(), pd.DataFrame(), None, False,
        )
        self.assertIn("Casabella", rows[0]["no_offer"])
        self.assertEqual(rows[0]["read"], len(self.hotels))

    def test_my_price_origin_in_three_cases(self):
        readings = self._public()
        sent = _readings([{
            "nuit": TODAY, "hotel": "Aroma", "prix": 80, "releve_le": f"{TODAY:%Y-%m-%d} 10:00:00",
            "source": "wubook", "adulte": 2,
        }])
        current = _readings([{
            "nuit": TODAY, "hotel": "Aroma", "prix": 82, "releve_le": f"{TODAY:%Y-%m-%d} 11:00:00",
            "source": "wubook-lu", "adulte": 2,
        }])
        read = strips.night_rows(self.sheet, [TODAY], self.hotels, 2, readings, current, sent, None, True)
        self.assertEqual(read[0]["mine"]["origin"], "lu dans WuBook")
        self.assertEqual(read[0]["mine"]["price"], 82)
        sent_only = strips.night_rows(self.sheet, [TODAY], self.hotels, 2, readings, pd.DataFrame(), sent, None, False)
        self.assertEqual(sent_only[0]["mine"]["origin"], "envoyé à WuBook")
        self.assertEqual(sent_only[0]["mine"]["price"], 80)
        other = strips.night_rows(self.sheet, [TODAY], self.hotels, 3, readings, pd.DataFrame(), sent, None, False)
        self.assertIsNone(other[0]["mine"])

    def test_sheet_none_keeps_prices_and_unknown_occupancy(self):
        readings = self._public()
        sent = _readings([{
            "nuit": TODAY, "hotel": "Aroma", "prix": 77, "releve_le": f"{TODAY:%Y-%m-%d} 10:00:00",
            "source": "wubook", "adulte": 2,
        }])
        rows = strips.night_rows(None, [TODAY], self.hotels, 2, readings, pd.DataFrame(), sent, None, False)
        self.assertIsNone(rows[0]["occupancy"])
        self.assertFalse(rows[0]["calculated_known"])
        self.assertEqual(rows[0]["mine"]["price"], 77)
        self.assertTrue(rows[0]["marks"])

    def test_hotel_lane_stays_the_same_when_another_hotel_is_missing(self):
        readings = self._public()
        later = self.nights[1]
        readings = readings[~((readings["nuit"] == later) & (readings["hotel"] == self.hotels[0].short))]
        rows = strips.night_rows(
            self.sheet, self.nights, self.hotels, 2, readings,
            pd.DataFrame(), pd.DataFrame(), None, False,
        )
        hotel = self.hotels[1].short
        self.assertEqual(rows[0]["lanes"][hotel], rows[1]["lanes"][hotel])
        self.assertEqual(rows[0]["lanes"], rows[1]["lanes"])


class WeeksAndDetailTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        database.fill_database()

    def test_weeks_group_monday_to_sunday(self):
        friday = TODAY + pd.Timedelta(days=(4 - TODAY.weekday()) % 7)
        rows = [
            {"night": friday, "occupancy": 40.0, "diff": -10.0},
            {"night": friday + pd.Timedelta(days=1), "occupancy": 50.0, "diff": -6.0},
            {"night": friday + pd.Timedelta(days=3), "occupancy": 60.0, "diff": 2.0},
        ]
        groups = strips.weeks(rows)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]["monday"].weekday(), 0)
        self.assertEqual(len(groups[0]["rows"]), 2)
        self.assertEqual(groups[0]["occupancy"], 45.0)
        self.assertEqual(groups[0]["diff"], -8.0)

    def test_night_detail_sorts_and_places_my_price(self):
        hotels = [hotel for hotel in database.read_hotels() if not hotel.mon_hotel]
        read = f"{TODAY:%Y-%m-%d} 15:30:00"
        readings = _readings([
            {"nuit": TODAY, "hotel": "Casabella", "prix": 96, "releve_le": read, "source": "agoda", "adulte": 2},
            {"nuit": TODAY, "hotel": "LaPoste", "prix": 70, "releve_le": read, "source": "xotelo", "adulte": 2},
            {"nuit": TODAY, "hotel": "Aroma", "prix": 88, "releve_le": read, "source": "xotelo", "adulte": 2},
            {"nuit": TODAY, "hotel": "BestWestern", "prix": float("nan"), "releve_le": read, "source": "xotelo", "adulte": 2},
        ])
        current = _readings([
            {"nuit": TODAY, "hotel": "Aroma", "prix": 80, "releve_le": read, "source": "wubook-lu", "adulte": 2},
        ])
        lines = strips.night_detail(TODAY, hotels, readings, current, None)
        names = [line["name"] for line in lines]
        self.assertEqual(names[:4], ["LaPoste", "Mon prix", "Mon prix public", "Casabella"])
        western = next(line for line in lines if line["name"] == "BestWestern")
        self.assertEqual(western["cells"][2]["status"], "no_offer")
        self.assertGreater(names.index("BestWestern"), names.index("Casabella"))


class StripHtmlTests(unittest.TestCase):
    def _row(self, **changes):
        row = {
            "marks": [{
                "hotel": "Casabella", "price": 96, "before": 96.2, "change": 0.2,
                "read_at": pd.Timestamp(f"{TODAY:%Y-%m-%d} 15:30:00"), "source": "agoda",
                "old": False, "used": True,
            }],
            "ignored": [],
            "median": 96,
            "low": 96,
            "high": 96,
            "mine": {"price": 80, "change": None, "read_at": None, "origin": "envoyé à WuBook"},
            "calculated": 82,
            "calculated_known": True,
            "no_offer": [],
            "period": "1 semaine",
        }
        row.update(changes)
        return row

    def test_hotel_names_are_escaped(self):
        row = self._row()
        row["marks"][0]["hotel"] = 'Casa<script>bella'
        html = strips.strip_html(row, (50, 150, [50, 75, 100, 125, 150]), None)
        self.assertNotIn("<script>", html)
        self.assertIn("Casa&lt;script&gt;bella", html)

    def test_no_trail_under_one_euro(self):
        html = strips.strip_html(self._row(), (50, 150, [50, 75, 100, 125, 150]), None)
        self.assertNotIn("strip-trail", html)

    def test_low_edge_label_does_not_repeat_the_highlighted_price(self):
        row = self._row(
            marks=[{
                "hotel": "Casabella", "price": 186, "before": None, "change": None,
                "read_at": pd.Timestamp(f"{TODAY:%Y-%m-%d} 15:30:00"), "source": "agoda",
                "old": False, "used": True,
            }],
            mine={"price": 174, "change": None, "read_at": None, "origin": "envoyé à WuBook"},
            calculated=120,
            lanes={"Casabella": 28},
        )
        html = strips.strip_html(row, (50, 150, [50, 75, 100, 125, 150]), "Casabella")
        self.assertIn("strip-edge-low", html)
        self.assertNotIn("strip-hi-price", html)
        self.assertIn("174 · 186 ›", html)

    def test_highlight_writes_the_price_beside_the_point(self):
        html = strips.strip_html(self._row(), (50, 150, [50, 75, 100, 125, 150]), "Casabella")
        self.assertIn("strip-dot-hi", html)
        self.assertIn("96", html)
        self.assertIn("#c08a3e", html)

    def test_off_axis_label_is_grouped_and_outside_the_diamond(self):
        row = self._row(
            marks=[{
                "hotel": "Casabella", "price": 186, "before": None, "change": None,
                "read_at": pd.Timestamp(f"{TODAY:%Y-%m-%d} 15:30:00"), "source": "agoda",
                "old": False, "used": True,
            }],
            mine={"price": 174, "change": None, "read_at": None, "origin": "envoyé à WuBook"},
            calculated=159,
            lanes={"Casabella": 28},
        )
        html = strips.strip_html(row, (50, 150, [50, 75, 100, 125, 150]), None)
        self.assertEqual(html.count("strip-edge"), 1)
        self.assertIn("159 · 174 · 186 ›", html)
        calc = html.split('class="strip-calc', 1)[1].split("</span>", 1)[0]
        self.assertNotIn("strip-edge", calc)

    def test_merged_point_draws_each_trail(self):
        read = pd.Timestamp(f"{TODAY:%Y-%m-%d} 15:30:00")
        row = self._row(
            marks=[
                {"hotel": "LaPoste", "price": 96, "before": 90, "change": 6, "read_at": read, "source": "xotelo", "old": False, "used": True},
                {"hotel": "IbisCannes", "price": 96, "before": 102, "change": -6, "read_at": read, "source": "agoda", "old": False, "used": True},
            ],
            lanes={"LaPoste": 28, "IbisCannes": 28},
        )
        html = strips.strip_html(row, (50, 150, [50, 75, 100, 125, 150]), None)
        self.assertEqual(html.count('class="strip-trail '), 2)
        self.assertIn("strip-trail-up", html)
        self.assertIn("strip-trail-down", html)


class PageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.enterContext(patch.dict(os.environ, UI_PASSWORD=PASSWORD, PYTEST_CURRENT_TEST=self.id()))
        self.feuille1 = FakeWorksheet("Feuille1", [
            ["  ", "Evenement", "maj", "Dispo", "Libre", "Aroma", "ecart_TO", *COMPETITORS],
            *([night(n), "", "", 32, 20, 80, "", 60, 70, 80, 90, 100, 110, 120] for n in range(3)),
            [night(3), "Festival", "non", 32, 20, 90, "", 60, 70, 80, 90, 100, 110, 120],
        ])
        self.config = FakeWorksheet("config", [["config", "Nom", "value"], ["update_go", "Exécuter", False]])
        self.enterContext(use_worksheets(self.feuille1, self.config))
        data._sheets.clear()

    def _seed(self):
        read = f"{TODAY:%Y-%m-%d} 15:30:00"
        with patch.object(history, "_now", return_value=read):
            for offset in range(4):
                history.save_competitor_price(iso(offset), "Casabella", 96, "agoda")
                history.save_competitor_price(iso(offset), "LaPoste", 70, "xotelo")
                history.save_prices_by_adults(iso(offset), [("Aroma", 2, 88), ("Casabella", 1, 90)])
            history.save_my_prices(pd.DataFrame(
                {"Aroma": [80, 80, 80, 90], "Libre": [20, 20, 20, 20], "Dispo": [32, 32, 32, 32]},
                index=pd.date_range(TODAY, periods=4),
            ))

    @asynccontextmanager
    async def user(self):
        async with user_simulation(main_file=ROOT / "run_ui.py") as user:
            await user.open("/")
            user.find("Mot de passe").type(PASSWORD).trigger("keydown.enter")
            await user.should_see("Mettre à jour", retries=30)
            await user.open("/dashboard-3")
            yield user

    async def test_page_is_shown(self):
        self._seed()
        async with self.user() as user:
            await user.should_see("30 nuits", retries=20)
            await user.should_see("Mettre en avant")
            await user.should_see("Semaine du", retries=30)
            await user.should_see("un concurrent")
            await user.should_see(f"80,00{NBSP}€")

    async def test_choosing_a_night_opens_the_panel(self):
        self._seed()
        async with self.user() as user:
            await user.should_see("Semaine du", retries=30)
            user.find(marker=f"night-{iso(1)}").click()
            await user.should_see("Médiane des concurrents", retries=20)
            await user.should_see("Règle et évolution")
            await user.should_see("Mon prix")
            await user.should_see("1")
            await user.should_see("4")

    async def test_period_change_does_not_reread_history(self):
        self._seed()
        async with self.user() as user:
            await user.should_see("Semaine du", retries=30)
            with patch.object(history, "public_prices", wraps=history.public_prices) as public:
                user.find(marker="since").click()
                user.find("1j").click()
                await user.should_see("Semaine du", retries=20)
                self.assertEqual(public.call_count, 0)

    async def test_unreadable_sheet_shows_a_banner(self):
        with patch.object(sheets, "open_worksheet", side_effect=ConnectionError("coupure")):
            async with self.user() as user:
                await user.should_see("Google Sheet illisible", retries=20)
                await user.should_see("Google est injoignable")

    async def test_rule_button_opens_night_dialog(self):
        self._seed()
        async with self.user() as user:
            await user.should_see("Semaine du", retries=30)
            user.find("Règle et évolution").click()
            await user.should_see("Évolution des prix pour cette nuit", retries=20)

    async def test_panel_refills_after_leaving_ninety_nights(self):
        self._seed()
        read = f"{TODAY:%Y-%m-%d} 15:30:00"
        with patch.object(history, "_now", return_value=read):
            history.save_competitor_price(iso(40), "Casabella", 110, "agoda")
            history.save_competitor_price(iso(40), "LaPoste", 88, "xotelo")
        async with self.user() as user:
            await user.should_see("Semaine du", retries=30)
            nights, = user.find(marker="nights").elements
            nights.set_value("90")
            await user.should_see(marker=f"night-{iso(40)}", retries=40)
            user.find(marker=f"night-{iso(40)}").click()
            await user.should_see("dans 40 jours", retries=20)
            await user.should_see("Casabella")
            nights.set_value("30")
            await user.should_not_see(marker=f"night-{iso(40)}", retries=40)
            await user.should_see("ce soir", retries=20)
            await user.should_not_see("dans 40 jours")
            await user.should_see("Médiane des concurrents")
            await user.should_see("Casabella")

    async def test_people_header_reloads_history_once(self):
        self._seed()
        async with self.user() as user:
            await user.should_see("Semaine du", retries=30)
            user.find(marker=f"night-{iso(0)}").click()
            await user.should_see("Médiane des concurrents", retries=20)
            with patch.object(history, "public_prices", wraps=history.public_prices) as public:
                user.find(marker="adults-3").click()
                await user.should_see("pour 3 personnes", retries=20)
                adults_calls = [
                    call for call in public.call_args_list
                    if call.kwargs.get("adults") == 3 or (len(call.args) > 2 and call.args[2] == 3)
                ]
                self.assertEqual(len(adults_calls), 1, public.call_args_list)

    async def test_rule_button_is_disabled_without_the_sheet(self):
        with patch.object(sheets, "open_worksheet", side_effect=ConnectionError("coupure")):
            async with self.user() as user:
                await user.should_see("Google Sheet illisible", retries=20)
                await user.should_see("Semaine du", retries=30)
                button, = user.find("Règle et évolution").elements
                self.assertFalse(button.enabled)

    def _view(self):
        return next(obj for obj in gc.get_objects() if isinstance(obj, strips_page.StripsView))

    async def test_saving_a_rule_updates_the_row_and_the_panel(self):
        self._seed()
        async with self.user() as user:
            await user.should_see("Semaine du", retries=30)
            user.find("Règle et évolution").click()
            await user.should_see("Évolution des prix pour cette nuit", retries=20)
            user.find(marker="rule-kind").click()
            user.find("Prix fixe").click()
            user.find(marker="rule-fixed").clear().type("95")
            await user.should_see(f"Prix calculé : 95,00{NBSP}€")
            user.find("Enregistrer").click()
            await user.should_see(f"95,00{NBSP}€", retries=20)
            await user.should_see(f"Prix fixe, 95{NBSP}€", retries=20)
            dialog, = user.find(ui.dialog).elements
            self.assertFalse(dialog.value)

    async def test_the_highlight_can_be_removed_and_is_remembered(self):
        self._seed()
        async with self.user() as user:
            await user.should_see("Semaine du", retries=30)
            select, = user.find(marker="highlight").elements
            select.set_value("Casabella")
            await user.should_see(content="strip-hi-price", retries=20)
            await user.open("/dashboard-3")
            await user.should_see(content="strip-hi-price", retries=30)
            select, = user.find(marker="highlight").elements
            self.assertEqual(select.value, "Casabella")
            select.set_value("")
            await user.should_not_see(content="strip-hi-price", retries=20)
            self.assertEqual(select.value, "")
            await user.open("/dashboard-3")
            await user.should_see("Semaine du", retries=30)
            await user.should_not_see(content="strip-hi-price")

    async def test_a_second_load_keeps_the_same_rows(self):
        self._seed()
        async with self.user() as user:
            await user.should_see("Semaine du", retries=30)
            view = self._view()
            before = [element.id for element in view._row_elements.values()]
            await view.load()
            after = [element.id for element in view._row_elements.values()]
            self.assertEqual(before, after)
            self.feuille1.update_cell(2, 3, "[95]")
            data._sheets.clear()
            await view.load()
            rebuilt = [element.id for element in view._row_elements.values()]
            self.assertNotEqual(before, rebuilt)
            await user.should_see(f"95,00{NBSP}€", retries=20)


if __name__ == "__main__":
    unittest.main()
