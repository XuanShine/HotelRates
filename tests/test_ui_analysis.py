"""Calculs et page Dashboard 2 (/analyse)."""
import os
import sys
import unittest
import warnings
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, FakeWorksheet, data_folder, night, use_worksheets  # before nicegui: it sets its folder

from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from hotelrates import history
from hotelrates.adapters import sheets
from hotelrates.ui import analysis, analysis_page, data, theme
from hotelrates.ui.formats import NBSP

PASSWORD = "un mot de passe d'essai"
TODAY = pd.Timestamp.now().normalize()
HEADER = ["  ", "Evenement", "maj", "Dispo", "Libre", "Aroma", "ecart_TO", *COMPETITORS, "EspritDAzur"]


def day(offset):
    return TODAY + pd.Timedelta(days=offset)


def iso(offset):
    return f"{day(offset):%Y-%m-%d}"


def make_table(rows):
    """Tableau minimal de `analysis.night_table`, indexé par nuit."""
    base = {
        "price": float("nan"), "median": float("nan"), "diff": float("nan"),
        "gap": float("nan"), "occupancy": float("nan"), "target": float("nan"),
        "free": float("nan"), "rooms": 32.0, "event": "", "rule": "",
        "market_change": float("nan"), "my_change": float("nan"),
        "no_offer": 0, "read": 0, "rank": float("nan"), "priced": 0,
    }
    index = [day(i) for i in range(len(rows))]
    return pd.DataFrame([base | row for row in rows], index=index)[analysis.NIGHT_COLUMNS]


class AnalysisCalcTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())

    def test_advice_each_rule_both_directions(self):
        table = make_table([
            {"gap": 8.0, "diff": -10.0},                                         # 0: rule 1 up
            {"gap": -8.0, "diff": 10.0},                                         # 1: rule 1 down
            {"no_offer": 3, "read": 5, "free": 4.0, "diff": 5.0},                # 2: rule 2 up
            {"no_offer": 2, "read": 4, "free": 1.0, "diff": float("nan")},       # 3: rule 2 up (diff NaN)
            {"no_offer": 3, "read": 5, "free": 0.0, "diff": 0.0},                # 4: rule 2 blocked (0 free)
            {"no_offer": 3, "read": 5, "free": 4.0, "diff": 12.0},               # 5: rule 2 blocked (diff > 10)
            {"no_offer": 1, "read": 2, "free": 4.0, "diff": 0.0},                # 6: rule 2 blocked (< 2)
            {"no_offer": 2, "read": 5, "free": 4.0, "diff": 0.0},                # 7: rule 2 blocked (< half)
            {"market_change": 15.0, "my_change": 0.0},                           # 8: rule 3 up (stayed flat)
            {"market_change": -15.0, "my_change": 2.0},                          # 9: rule 3 down (went up)
            {"market_change": 15.0, "my_change": 10.0},                          # 10: rule 3 followed -> none
            {"market_change": -15.0, "my_change": -10.0},                        # 11: rule 3 followed -> none
        ])
        by_night = {item["night"]: item for item in analysis.advice(table)}
        self.assertEqual(set(by_night), {day(0), day(1), day(2), day(3), day(8), day(9)})
        self.assertEqual(by_night[day(0)]["way"], "up")
        self.assertIn("en avance", by_night[day(0)]["reasons"][0])
        self.assertEqual(by_night[day(1)]["way"], "down")
        self.assertIn("en retard", by_night[day(1)]["reasons"][0])
        self.assertEqual(by_night[day(2)]["way"], "up")
        self.assertIn("sans offre", by_night[day(2)]["reasons"][0])
        self.assertEqual(by_night[day(3)]["way"], "up")
        self.assertEqual(by_night[day(8)]["way"], "up")
        self.assertIn("n'a pas bougé", by_night[day(8)]["reasons"][0])
        self.assertEqual(by_night[day(9)]["way"], "down")
        self.assertIn("a monté", by_night[day(9)]["reasons"][0])

    def test_advice_exact_thresholds(self):
        table = make_table([
            {"gap": 5.0, "diff": -5.0},                          # 0: exact rule 1 up -> triggers
            {"gap": 4.9, "diff": -5.0},                          # 1: just below -> no
            {"gap": -5.0, "diff": 5.0},                          # 2: exact rule 1 down -> triggers
            {"gap": -5.0, "diff": 4.9},                          # 3: just below -> no
            {"no_offer": 2, "read": 4, "free": 1.0, "diff": 10.0},   # 4: exact rule 2 -> triggers
            {"no_offer": 2, "read": 4, "free": 1.0, "diff": 10.1},   # 5: just above -> no
            {"market_change": 10.0, "my_change": 5.0},           # 6: followed exact half -> no
            {"market_change": 10.0, "my_change": 4.9},           # 7: just under half -> triggers up
            {"market_change": -10.0, "my_change": -5.0},         # 8: followed exact half -> no
            {"market_change": -10.0, "my_change": -4.9},         # 9: just above half -> triggers down
        ])
        by_night = {item["night"]: item["way"] for item in analysis.advice(table)}
        self.assertEqual(by_night, {day(0): "up", day(2): "down", day(4): "up", day(7): "up", day(9): "down"})

    def test_advice_and_figures_with_all_nan_without_numpy_warning(self):
        table = make_table([{}, {}, {}])
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertEqual(analysis.advice(table), [])
            figs = analysis.figures(table)
            wd = analysis.weekdays(table)
        runtime_warnings = [w for w in caught if issubclass(w.category, RuntimeWarning)]
        self.assertEqual(runtime_warnings, [])
        self.assertEqual((figs["cheaper"], figs["dearer"]), (0, 0))
        for key in ("diff", "rank", "priced", "market_change", "my_change", "occupancy", "target"):
            self.assertTrue(pd.isna(figs[key]), key)
        self.assertEqual(list(wd.index), list(range(7)))
        self.assertTrue(wd.isna().all().all())

    def test_figures_and_weekdays(self):
        # Empty table
        empty_figs = analysis.figures(pd.DataFrame(columns=analysis.NIGHT_COLUMNS))
        self.assertEqual((empty_figs["cheaper"], empty_figs["dearer"]), (0, 0))
        self.assertTrue(pd.isna(empty_figs["diff"]))

        # Known rows on specific weekdays
        monday = pd.Timestamp("2026-12-28")  # Monday
        tuesday = pd.Timestamp("2026-12-29")
        next_monday = pd.Timestamp("2027-01-04")
        table = make_table([
            {"price": 80.0, "median": 100.0, "diff": -20.0, "rank": 2.0, "priced": 6, "market_change": 10.0, "my_change": 4.0, "occupancy": 60.0, "target": 50.0},
            {"price": 110.0, "median": 100.0, "diff": 10.0, "rank": 5.0, "priced": 7, "market_change": -2.0, "my_change": 0.0, "occupancy": 40.0, "target": 50.0},
            {"price": 100.0, "median": 100.0, "diff": 0.0, "rank": 3.0, "priced": 5, "market_change": 4.0, "my_change": 2.0, "occupancy": 50.0, "target": 50.0},
        ])
        table.index = pd.DatetimeIndex([monday, tuesday, next_monday])

        figs = analysis.figures(table)
        self.assertEqual(figs["diff"], 0.0)
        self.assertEqual((figs["cheaper"], figs["dearer"]), (1, 1))
        self.assertAlmostEqual(figs["rank"], 10.0 / 3)
        self.assertEqual(figs["priced"], 6.0)
        self.assertEqual(figs["market_change"], 4.0)
        self.assertEqual(figs["my_change"], 2.0)
        self.assertEqual((figs["occupancy"], figs["target"]), (50.0, 50.0))

        wd = analysis.weekdays(table)
        self.assertEqual(list(wd.index), list(range(7)))
        self.assertEqual((wd.loc[0, "price"], wd.loc[0, "median"]), (90.0, 100.0))
        self.assertEqual((wd.loc[1, "price"], wd.loc[1, "median"]), (110.0, 100.0))
        self.assertTrue(wd.loc[2:, "price"].isna().all())

    def test_hotels_and_night_table_with_outliers_and_history(self):
        feuille1 = FakeWorksheet("Feuille1", [
            HEADER,
            [night(0), "", "", 32, 10, 90, "", 80, 90, 100, 110, 4545, 120, 130, 75],
            [night(1), "", "non", 32, 16, 100, "", 90, 95, 100, 105, 110, 115, 120, 80],
        ])
        with patch.object(history, "_now", return_value=f"{TODAY - pd.Timedelta(days=5):%Y-%m-%d} 09:00:00"):
            history.save_competitor_price(iso(0), "LaPoste", 70, "xotelo")
            history.save_competitor_price(iso(1), "LaPoste", 90, "xotelo")
            history.save_competitor_price(iso(0), "Casabella", 80, "xotelo")
            history.save_competitor_price(iso(0), "EspritDAzur", 70, "xotelo")
            history.save_my_prices(pd.DataFrame({"Aroma": [85], "Libre": [10], "Dispo": [32]}, index=[day(0)]))
        with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 09:00:00"):
            history.save_competitor_price(iso(0), "LaPoste", 84, "xotelo")   # +20%
            history.save_competitor_price(iso(1), "LaPoste", 90, "xotelo")   # 0%
            history.save_competitor_price(iso(0), "Casabella", None, "xotelo")  # no offer
            history.save_competitor_price(iso(0), "EspritDAzur", 77, "xotelo")  # +10%, non-competitor
            history.save_my_prices(pd.DataFrame({"Aroma": [90], "Libre": [10], "Dispo": [32]}, index=[day(0)]))

        with use_worksheets(feuille1):
            sheet = data.Sheet(sheets.load_df("key"), history.latest_prices(day(0), adults=2))
        readings = history.public_prices(day(0), day(1), adults=2)
        mine = history.my_prices(day(0), day(1))
        cutoff = TODAY - pd.Timedelta(days=7)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            table = analysis.night_table(sheet, readings, mine, cutoff)
            hotels_df = analysis.hotels(sheet, readings, table, cutoff)
        self.assertEqual([w for w in caught if issubclass(w.category, RuntimeWarning)], [])

        # Competitors come first, followed non-competitor (EspritDAzur) last.
        self.assertEqual(hotels_df["hotel"].tolist(), [*COMPETITORS, "EspritDAzur"])
        by_hotel = hotels_df.set_index("hotel")
        self.assertTrue(by_hotel.loc["LaPoste", "used"])
        self.assertFalse(by_hotel.loc["EspritDAzur", "used"])
        # Outlier 4545 for COMPETITORS[4] on day(0) is excluded, only day(1)=110 remains.
        absurd = COMPETITORS[4]
        self.assertEqual(by_hotel.loc[absurd, "compared"], 1)
        self.assertEqual(by_hotel.loc[absurd, "price"], 110.0)
        # LaPoste: day(0) 84 vs 90 (cheaper), day(1) 90 vs 100 (cheaper), change median of (+20%, 0%) = +10%.
        self.assertEqual((by_hotel.loc["LaPoste", "cheaper"], by_hotel.loc["LaPoste", "compared"]), (2, 2))
        self.assertAlmostEqual(by_hotel.loc["LaPoste", "change"], 10.0)
        # Casabella: day(0) no offer.
        self.assertEqual((by_hotel.loc["Casabella", "no_offer"], by_hotel.loc["Casabella", "read"]), (1, 1))
        # EspritDAzur: +10% change, cheaper both nights.
        self.assertAlmostEqual(by_hotel.loc["EspritDAzur", "change"], 10.0)
        self.assertEqual(by_hotel.loc["EspritDAzur", "cheaper"], 2)


class AnalysisPageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.enterContext(patch.dict(os.environ, UI_PASSWORD=PASSWORD, PYTEST_CURRENT_TEST=self.id()))
        # Night 0: high occupancy (2 free -> ~94% vs target 95%? Use day 10 with 2 free = 94% vs lower target -> big positive gap, low price -> "Monter ?")
        # Night 1: rule "non" so calculated price is "gardé" when advised.
        rows = [HEADER]
        for n in range(35):
            if n == 5:
                # Advance occupancy (~94% at J-5) & cheap price (70 vs 100 median -> -30%): "Monter ?", calculated price shown.
                rows.append([night(n), "Salon", "", 32, 2, 70, "", 90, 95, 100, 100, 105, 110, 115, 85])
            elif n == 6:
                # Same but rule "non" -> "Monter ?", calculated price is "gardé".
                rows.append([night(n), "", "non", 32, 2, 70, "", 90, 95, 100, 100, 105, 110, 115, 85])
            else:
                rows.append([night(n), "", "", 32, 16, 95, "", 85, 90, 95, 95, 100, 105, 110, 88])
        self.feuille1 = FakeWorksheet("Feuille1", rows)
        self.config = FakeWorksheet("config", [["config", "Nom", "value"], ["update_go", "Exécuter", False]])
        self.enterContext(use_worksheets(self.feuille1, self.config))
        data._sheets.clear()
        theme.Automation.requests.clear()

    @asynccontextmanager
    async def user(self):
        async with user_simulation(main_file=ROOT / "run_ui.py") as user:
            await user.open("/")
            user.find("Mot de passe").type(PASSWORD).trigger("keydown.enter")
            await user.should_see("Période d'évolution", retries=20)
            await user.open("/analyse")
            await user.should_see("Nuits à regarder", retries=20)
            yield user

    async def test_analysis_page_display_calendar_click_and_controls(self):
        async with self.user() as user:
            # Caption is readable French on 3 lines without >= / <=.
            caption = analysis_page._rules_caption()
            self.assertEqual(len(caption.splitlines()), 3)
            self.assertNotIn("≥", caption)
            self.assertNotIn("≤", caption)
            await user.should_see("Ce sont des pistes : cette page ne change aucun prix.")

            # Advice table includes "Prix calculé" column between "Mon prix" and "Concurrents", with "gardé" for rule "non".
            advice_table, = [t for t in user.find(ui.table).elements if t.row_key == "night"]
            self.assertEqual(
                [col["label"] for col in advice_table.columns],
                ["Nuit", "Conseil", "Pourquoi", "Mon prix", "Prix calculé", "Concurrents", "Règle"],
            )
            advice_rows = {row["night"]: row for row in advice_table.rows}
            self.assertIn(iso(5), advice_rows)
            self.assertIn(iso(6), advice_rows)
            self.assertNotEqual(advice_rows[iso(5)]["calculated_text"], "gardé")
            self.assertEqual(advice_rows[iso(6)]["calculated_text"], "gardé")

            # Hotels table is populated.
            hotels_table, = [t for t in user.find(ui.table).elements if t.row_key == "hotel"]
            self.assertEqual([row["hotel"] for row in hotels_table.rows], [*COMPETITORS, "EspritDAzur"])

            # Calendar shows renamed measures; switching measure updates legend.
            measure_toggle, = user.find(marker="measure").elements
            self.assertEqual(measure_toggle.options, {"diff": "Écart de prix", "gap": "Remplissage", "market_change": "Leur évolution"})
            await user.should_see("moins cher")
            measure_toggle.set_value("gap")
            await user.should_see("en retard", retries=20)
            measure_toggle.set_value("market_change")
            await user.should_see("en baisse", retries=20)

            # Switching days between 30 and 90 updates calendar count and layout classes.
            await user.should_see(marker=f"cal-{iso(29)}", retries=20)
            await user.should_not_see(marker=f"cal-{iso(30)}")
            days_toggle, = user.find(marker="days").elements
            days_toggle.set_value(90)
            await user.should_see(marker=f"cal-{iso(34)}", retries=20)

            # Switching evolution period updates tile notes.
            since_toggle, = user.find(marker="since").elements
            since_toggle.set_value("Tous")
            await user.should_see("depuis le premier relevé", retries=20)

            # Clicking a calendar cell opens the night dialog.
            user.find(marker=f"cal-{iso(5)}").click()
            await user.should_see("Évolution des prix pour cette nuit", retries=20)
            await user.should_see(f"actuellement 70,00{NBSP}€")


if __name__ == "__main__":
    unittest.main()
