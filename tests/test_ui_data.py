"""The interface shows and previews exactly what the scheduler computes and sends."""
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import gspread
import pandas as pd
import requests

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, FakeWorksheet, captured_logs, change_settings, data_folder, night, use_worksheets
from hotelrates import config, database, history, price
from hotelrates.adapters import sheets
from hotelrates.models import Hotel
from hotelrates.ui import charts, data
from hotelrates.ui.formats import NBSP, ago, euros, full_day, number, plural, short_day

TODAY = pd.Timestamp.now().normalize()
HEADER = ["  ", "Evenement", "maj", "Dispo", "Libre", "Aroma", "ecart_TO", *COMPETITORS, "EspritDAzur", "Notes"]


def day(offset):
    return TODAY + pd.Timedelta(days=offset)


def feuille1(*nights):
    """Feuille1 from (offset, maj, free, price, competitors...) tuples."""
    return FakeWorksheet("Feuille1", [HEADER] + [
        [night(offset), "", maj, 32, free, mine, "", *competitors, 50, "à voir"]
        for offset, maj, free, mine, *competitors in nights
    ])


def simple_feuille1():
    return feuille1(
        (-1, "", 0, 80, 60, 70, 80, 90, 100, 110, 120),
        (0, "", 32, 45, 60, 70, 80, 90, 100, 110, 120),
        (1, 25.0, 10, 100, 60, 70, 80, 90, 4545, 110, 120),
        (2, "[250, 500]", 16, 375, 60, "", 80, 90, 100, 110, 120),
        (4, "non", 16, 3245, 60, 70, 80, 90, 100, 110, 120),
        (5, "10%", "", "", 60, 70, 80, 90, 100, 110, 120),
        (100, "", 28, 200, 60, 70, 80, 90, 100, 110, 120),
    )


class RuleTests(unittest.TestCase):
    def test_rules_are_read_like_the_price_computation(self):
        self.assertEqual(
            [data.parse_rule(maj) for maj in ("", float("nan"), 0, 25.0, "-10", "12.5", "non", "NON ")],
            [("follow", None)] * 3 + [("percent", 25), ("percent", -10), ("percent", 12.5), ("frozen", None), ("frozen", None)],
        )
        self.assertEqual(data.parse_rule("[500, 250]"), ("scale", [250, 500]))
        self.assertEqual(data.parse_rule("[95]"), ("fixed", 95))
        for maj in ("10%", "[95", "[]", "peut-être"):
            self.assertEqual(data.parse_rule(maj), ("unreadable", maj))
            self.assertTrue(pd.isna(price.prix_selon_maj(maj, 0, [80, 90], 45)), maj)

    def test_the_editor_writes_what_the_scheduler_understands(self):
        for kind, value, cell, computed in (
            ("follow", None, "", 90),
            ("percent", 10, 10, 99),
            ("percent", 0, "", 90),
            ("fixed", 95, "[95]", 95),
            ("fixed", 95.5, "[95.5]", 95.5),
            ("scale", "500, 250", "[250, 500]", 375),
            ("scale", "75 100 150", "[75, 100, 150]", 100),
        ):
            self.assertEqual(data.rule_cell(kind, value), cell)
            self.assertAlmostEqual(price.prix_selon_maj(cell, -5, [60, 90, 120], 45), computed)
        self.assertEqual(data.rule_cell("frozen"), "non")

    def test_wrong_entries_are_refused(self):
        for kind, value in (("percent", None), ("percent", -95), ("fixed", None), ("fixed", 20), ("fixed", 3245),
                            ("scale", ""), ("scale", None), ("scale", "250"), ("scale", "250 6000")):
            with self.assertRaises(ValueError, msg=(kind, value)):
                data.rule_cell(kind, value)

    def test_labels(self):
        labels = {
            "": "Suit les concurrents", 25.0: f"Concurrents +25{NBSP}%", -12.5: f"Concurrents −12,5{NBSP}%",
            "[95]": f"Prix fixe, 95{NBSP}€", "[82.5]": f"Prix fixe, 82,50{NBSP}€",
            "[250, 500]": f"Échelle, 250 à 500{NBSP}€", "non": "Figé", "10%": "Illisible : 10%",
        }
        self.assertEqual({maj: data.rule_label(maj) for maj in labels}, labels)


class SheetTests(unittest.TestCase):
    def setUp(self):
        data._sheets.clear()
        self.feuille1 = simple_feuille1()
        self.enterContext(use_worksheets(self.feuille1))
        self.enterContext(data_folder())
        self.sheet = data.read_sheet("key")

    def test_only_coming_nights_are_shown(self):
        self.assertEqual(self.sheet.nights.index.tolist(), [day(n) for n in (0, 1, 2, 4, 5, 100)])
        tonight = self.sheet.nights.iloc[0]
        self.assertEqual((tonight["price"], tonight["median"], tonight["low"], tonight["high"]), (45, 90, 60, 120))
        self.assertEqual((tonight["occupancy"], tonight["target"], tonight["gap"]), (0, 95, -95))

    def test_competitors_outside_the_computation_are_told_apart(self):
        self.assertEqual(list(self.sheet.competitors), [*COMPETITORS, "EspritDAzur"])
        self.assertNotIn("EspritDAzur", self.sheet.used)
        lines = {line["hotel"]: line for line in self.sheet.night_prices(day(1), history.competitor_prices())}
        absurd = COMPETITORS[4]
        self.assertTrue(lines[absurd]["ignored"])
        self.assertFalse(lines["EspritDAzur"]["used"])
        self.assertEqual(self.sheet.nights.loc[day(1), "high"], 120)

    def test_a_hotel_no_longer_in_the_list_is_no_longer_shown(self):
        with database.open_session() as session:
            session.delete(session.get(Hotel, "espritdazur"))
        self.assertEqual(list(data.read_sheet("key", fresh=True).competitors), COMPETITORS)

    def test_the_price_limits_come_from_the_settings(self):
        change_settings(prix_min=70, prix_max=200)
        sheet = data.read_sheet("key", fresh=True)
        self.assertEqual(sheet.nights.loc[[day(0), day(4)], "price"].tolist(), [70, 200])
        self.assertIn(f"ramenés à 200{NBSP}€", sheet.nights.loc[day(4), "problems"][0])
        self.assertEqual([sheet.price_with_rule(day(0), maj) for maj in ("", "[900, 950]")], [70, 200])
        with self.assertRaisesRegex(ValueError, "entre 70 et 200"):
            data.rule_cell("fixed", 250)

    def test_preview_equals_the_computed_price(self):
        for maj in ("", 25, -60, "[95]", "[250, 500]", "[75, 100, 150]", 300):
            df = self.sheet.df.copy()
            df["maj"] = maj
            computed = price.calcul_price_df(df)["Aroma"].clip(45, 600)
            for night_ in (day(0), day(1), day(2), day(100)):
                self.assertEqual(self.sheet.price_with_rule(night_, maj), computed[night_], (maj, night_))
        self.assertIsNone(self.sheet.price_with_rule(day(0), "non"))
        self.assertIsNone(self.sheet.price_with_rule(day(5), ""))  # chambres libres inconnues

    def test_nights_to_check(self):
        problems = self.sheet.nights["problems"].map(len).to_dict()
        self.assertEqual(problems, {day(0): 0, day(1): 0, day(2): 0, day(4): 1, day(5): 3, day(100): 1})
        self.assertIn(f"3{NBSP}245{NBSP}€ dans le Sheet", self.sheet.nights.loc[day(4), "problems"][0])
        self.assertIn("2,2 fois", self.sheet.nights.loc[day(100), "problems"][0])
        self.assertEqual(self.sheet.nights.loc[day(4), "price"], 600)
        self.assertEqual(data.key_figures(self.sheet.nights)["to_check"], 3)

    def test_database_overrides_sheet_and_sheet_fills_gaps(self):
        with patch.object(history, "_now", return_value="2026-12-20 09:00:00"):
            history.save_competitor_price(day(0), "LaPoste", 77, "agoda")  # overrides Sheet 60
            history.save_competitor_price(day(0), "Casabella", None, "xotelo")  # no offer overrides Sheet 70
            history.save_my_prices(pd.DataFrame({"Aroma": [88], "Libre": [10], "Dispo": [32]}, index=[day(0)]))
        sheet = data.read_sheet("key", fresh=True)
        # DB overrides Sheet where present; Sheet fills where DB has no reading.
        self.assertEqual(sheet.competitors.loc[day(0), "LaPoste"], 77)
        self.assertTrue(pd.isna(sheet.competitors.loc[day(0), "Casabella"]))  # no offer wins over Sheet 70
        self.assertEqual(sheet.competitors.loc[day(0), "BestWestern"], 80)  # from Sheet
        self.assertEqual(sheet.nights.loc[day(0), "price"], 88)  # wubook price wins over Sheet 45
        self.assertEqual(sheet.nights.loc[day(0), "sheet_price"], 45)
        self.assertEqual(sheet.nights.loc[day(1), "price"], 100)  # no wubook in DB -> Sheet fallback

        # night_prices keeps the date and source for the no-offer reading too.
        lines = {line["hotel"]: line for line in sheet.night_prices(day(0), history.competitor_prices(day(0), day(0)))}
        self.assertIsNone(lines["Casabella"]["price"])
        self.assertEqual((lines["Casabella"]["source"], lines["Casabella"]["read_at"]), ("xotelo", pd.Timestamp("2026-12-20 09:00:00")))

        # Rule preview still follows the Sheet, unchanged by DB readings.
        self.assertEqual(sheet.price_with_rule(day(0), ""), self.sheet.price_with_rule(day(0), ""))

    def test_broken_database_falls_back_to_sheet_prices(self):
        history.db_path().write_bytes(b"pas une base sqlite" * 50)
        with captured_logs() as logs:
            sheet = data.read_sheet("key", fresh=True)
        self.assertTrue(any(line.startswith("WARNING Historique illisible") for line in logs), logs)
        self.assertEqual(sheet.competitors.loc[day(0), "LaPoste"], 60)
        self.assertEqual(sheet.nights.loc[day(0), "price"], 45)

    def test_copy_at_midnight_does_not_override_sheet_price(self):
        copy = pd.DataFrame({"Aroma": [300], "Libre": [10], "Dispo": [32]}, index=[day(0)])
        history.save_copy(copy, [], day(-30))  # releve_le at 00:00:00
        sheet = data.read_sheet("key", fresh=True)
        self.assertEqual(sheet.nights.loc[day(0), "price"], 45)  # Sheet price kept, copy ignored
        with patch.object(history, "_now", return_value="2026-12-26 10:15:00"):
            history.save_my_prices(pd.DataFrame({"Aroma": [92], "Libre": [10], "Dispo": [32]}, index=[day(0)]))
        self.assertEqual(data.read_sheet("key", fresh=True).nights.loc[day(0), "price"], 92)

    def test_the_last_reading_dates_the_price(self):
        with patch.object(history, "_now", return_value="2026-12-20 08:00:00"):
            history.save_competitor_price(day(0), "LaPoste", 60, "xotelo")
            history.save_competitor_price(day(0), "Casabella", 999, "xotelo")
        lines = {line["hotel"]: line for line in
                 self.sheet.night_prices(day(0), history.competitor_prices(day(0), day(0)))}
        self.assertEqual(lines["LaPoste"]["read_at"], pd.Timestamp("2026-12-20 08:00:00"))
        self.assertIsNone(lines["Casabella"]["read_at"])  # le Sheet a une autre valeur

    def test_saving_a_rule_and_an_event(self):
        nights = [day(0), day(1)]
        sheet = data.save_nights("key", nights, maj=data.rule_cell("fixed", 95), Evenement="Mipim")
        self.assertEqual(sheet.nights.loc[nights, "rule"].tolist(), ["[95]", "[95]"])
        self.assertEqual(self.feuille1.column("Evenement")[night(1)], "Mipim")
        self.assertEqual(self.feuille1.column("maj")[night(2)], "[250, 500]")
        data.save_nights("key", nights, maj="")
        self.assertEqual(self.feuille1.column("maj")[night(0)], "")
        self.assertEqual({col for _, col in self.feuille1.written}, {2, 3})

    def test_a_lost_change_is_reported(self):
        with patch.object(sheets, "export_values"):
            with self.assertRaisesRegex(data.NotSaved, night(0)):
                data.save_nights("key", [day(0)], maj=10)

    def test_the_sheet_is_read_once_a_minute(self):
        with patch.object(sheets, "load_df", side_effect=ConnectionError("Google injoignable")) as load:
            self.assertIs(data.read_sheet("key"), self.sheet)
            load.assert_not_called()
            data._sheets["key"] = (data._sheets["key"][0] - 61, self.sheet)
            self.assertIs(data.read_sheet("key"), self.sheet)  # panne : la dernière lecture reste affichée
            load.assert_called_once()
            for key, fresh in (("key", True), ("autre", False)):
                with self.assertRaises(ConnectionError):
                    data.read_sheet(key, fresh)

    def test_an_empty_sheet(self):
        self.feuille1.grid = self.feuille1.grid[:2]
        sheet = data.read_sheet("key", fresh=True)
        self.assertTrue(sheet.nights.empty)
        self.assertIsNone(data.key_figures(sheet.nights)["tonight"])


class UpdateRequestTests(unittest.TestCase):
    def test_only_the_checkbox_is_written(self):
        tab = FakeWorksheet("config", [
            ["config", "Nom", "value"], [], ["update_go", "Exécuter la mise à jour:", False],
            ["time_last_update", "Dernière mise à jour manuelle"], [], ["", ""],
        ])
        with use_worksheets(tab):
            config.request_update("key")
        self.assertEqual(tab.written, [(3, 3)])
        self.assertIs(tab.grid[2][2], True)


class StatusTests(unittest.TestCase):
    now = datetime(2026, 12, 26, 15, 0)

    def journal(self, *entries):
        """Journal from (minutes ago, message) tuples."""
        return [
            {"time": self.now - timedelta(minutes=ago), "level": "INFO", "message": message, "details": "WubookError: refus"}
            for ago, message in entries
        ]

    def status(self, *entries):
        return data.automation_status(self.journal(*entries), now=self.now)

    def test_states(self):
        done, failed = "yield_revenue... DONE", "yield_revenue... FAILED"
        self.assertEqual(self.status((14, done), (4, done), (1, "cleanup... DONE"))[:2],
                         ("ok", f"Prix envoyés à WuBook il y a 4{NBSP}min"))
        self.assertEqual(self.status((14, done), (4, failed)), ("error", "Les prix ne partent plus vers WuBook", "WubookError: refus"))
        self.assertEqual(self.status((14, failed), (4, done))[0], "ok")
        self.assertEqual(self.status((90, done), (4, "cleanup... DONE"))[0], "warning")
        self.assertEqual(self.status((1, "Before Scheduler"))[0], "warning")
        self.assertEqual(self.status((45, done))[:2], ("error", "Automate arrêté depuis le 26/12/2026 à 14:15"))

    def test_rarer_jobs_are_waited_for_longer(self):
        done, reading = "yield_revenue... DONE", "update_random_price... DONE"
        with data_folder():
            change_settings(minutes_calcul=120, minutes_releve=30, minutes_prix_manquant=30)
            self.assertEqual(self.status((110, done), (45, reading))[0], "ok")
            self.assertEqual(self.status((400, done), (45, reading))[0], "warning")
            self.assertEqual(self.status((110, done), (100, reading))[0], "error")

    def test_answer_to_an_update_request(self):
        def answer(*entries, minutes=10):
            return data.update_answer(self.journal(*entries), self.now - timedelta(minutes=minutes), now=self.now)

        finished = (2, "UPDATE_GO... DONE")
        self.assertIsNone(answer((90, "UPDATE_GO... DONE"), (3, "yield_revenue... DONE")))
        self.assertEqual(answer((14, "yield_revenue... FAILED"), finished)[0], "ok")  # failed before the request
        self.assertEqual(answer((8, "yield_revenue... FAILED"), (3, "yield_revenue... DONE"), finished)[0], "ok")
        self.assertEqual(answer((3, "yield_revenue... FAILED"), finished)[0], "error")
        self.assertEqual(answer((4, "find_price_today... FAILED"), (3, "yield_revenue... DONE"), finished)[0], "error")
        self.assertEqual(answer((3, "watch_config... FAILED"), minutes=31)[0], "warning")

    def test_without_a_journal_the_sheet_gives_a_hint(self):
        with use_worksheets(feuille1((-13, "", 0, 80, *range(60, 67)), (0, "", 0, 80, *range(60, 67)))):
            stopped = data.Sheet(sheets.load_df("key"))
        self.assertEqual(data.automation_status([], stopped)[1], f"Automate arrêté depuis le {day(-13):%d/%m/%Y}")
        with use_worksheets(simple_feuille1()):
            self.assertEqual(data.automation_status([], data.Sheet(sheets.load_df("key")))[0], "unknown")


class EvolutionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        for time, night_, value in (
            ("2026-12-01 08:00:00", "2027-01-02", 80), ("2026-12-01 09:00:00", "2027-01-02", 82),
            ("2026-12-02 08:00:00", "2027-01-03", 70), ("2026-12-03 08:00:00", "2027-01-02", 75),
            ("2026-12-04 08:00:00", "2027-01-02", 75), ("2026-12-04 08:00:00", "2027-01-03", 90),
        ):
            with patch.object(history, "_now", return_value=time):
                history.save_competitor_price(night_, "LaPoste", value, "xotelo")

    def rows(self, frame):
        return [[None if pd.isna(value) else value for value in row] for row in frame.values.tolist()]

    def test_each_reading_is_compared_with_the_previous_one(self):
        prices, changes, no_offer = data.evolution(history.competitor_prices())
        self.assertEqual([day.day for day in prices.columns], [1, 2, 3, 4])
        self.assertEqual(self.rows(prices), [[82, None, 75, 75], [None, 70, None, 90]])
        self.assertEqual(self.rows(changes), [[None, None, -7, 0], [None, None, None, 20]])
        self.assertFalse(no_offer.any().any())

    def test_past_nights_are_aligned_on_the_days_before_each_night(self):
        prices, changes, no_offer = data.evolution(history.competitor_prices(), before_night=True)
        self.assertEqual(list(prices.columns), [-32, -30, -29])
        self.assertEqual(self.rows(prices), [[82, 75, 75], [70, 90, None]])
        self.assertEqual(self.rows(changes), [[None, -7, 0], [None, 20, None]])
        self.assertFalse(no_offer.any().any())

    def test_readings_long_before_the_night_only_give_the_change(self):
        with patch.object(history, "_now", return_value="2026-05-16 00:00:00"):
            history.save_competitor_price("2027-01-02", "LaPoste", 100, "sheet")
        prices, changes, _ = data.evolution(history.competitor_prices(), before_night=True)
        self.assertEqual(list(prices.columns), [-32, -30, -29])
        self.assertEqual(self.rows(changes)[0], [-18, -7, 0])

    def test_a_price_copied_from_the_sheet_after_the_night_is_its_last_price(self):
        with patch.object(history, "_now", return_value="2027-01-10 08:00:00"):
            history.save_competitor_price("2027-01-02", "LaPoste", 99, "sheet")
        prices, changes, _ = data.evolution(history.competitor_prices(), before_night=True)
        self.assertEqual(list(prices.columns), [-32, -30, -29, 0])
        self.assertEqual((prices.iloc[0, -1], changes.iloc[0, -1]), (99, 24))

    def test_evolution_tracks_no_offer_days_and_same_day_override(self):
        # Day 5: no offer only; Day 6: price 80 then no offer the same day; Day 7: price 90 (variation vs 75 on day 4)
        for moment, value in (
            ("2026-12-05 08:00:00", None),
            ("2026-12-06 08:00:00", 80),
            ("2026-12-06 12:00:00", None),
            ("2026-12-07 08:00:00", 90),
        ):
            with patch.object(history, "_now", return_value=moment):
                history.save_competitor_price("2027-01-02", "LaPoste", value, "xotelo")
        readings = history.competitor_prices(hotel="LaPoste")
        prices, changes, no_offer = data.evolution(readings)
        self.assertEqual([d.day for d in prices.columns], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(self.rows(prices)[0], [82, None, 75, 75, None, None, 90])
        self.assertEqual(self.rows(changes)[0], [None, None, -7, 0, None, None, 15])
        self.assertEqual(no_offer.iloc[0].tolist(), [False, False, False, False, True, True, False])
        self.assertEqual(data.reading_days(readings), 7)

        # Hotel with only no-offer readings still produces a full grid with no_offer=True on read days.
        with patch.object(history, "_now", return_value="2026-12-05 09:00:00"):
            history.save_competitor_price("2027-01-02", "Casabella", None, "xotelo")
        casabella = history.competitor_prices(hotel="Casabella")
        c_prices, c_changes, c_no_offer = data.evolution(casabella)
        self.assertEqual(c_prices.shape, (1, 1))
        self.assertTrue(c_prices.isna().all().all())
        self.assertTrue(c_changes.isna().all().all())
        self.assertTrue(c_no_offer.iloc[0, 0])
        self.assertEqual(data.reading_days(casabella), 1)

    def test_a_night_day_by_day(self):
        history.save_my_prices(pd.DataFrame(
            {"Aroma": 88.5, "Libre": 3, "Dispo": 32}, index=[day(1)]
        ))
        with patch.object(history, "_now", return_value="2026-12-03 18:00:00"):
            for hotel, value in (("IbisCannes", 85), ("BnBMouans", 4545)):
                history.save_competitor_price("2027-01-02", hotel, value, "xotelo")
        prices = data.by_day(history.competitor_prices("2027-01-02", "2027-01-02"), history.my_prices("2027-01-02", "2027-01-02"))
        self.assertEqual([day.day for day in prices.index], [1, 2, 3, 4])
        self.assertEqual(prices["LaPoste"].tolist(), [82, 82, 75, 75])  # known until the next reading
        self.assertTrue(prices["BnBMouans"].isna().all())  # absurd
        self.assertEqual(data.by_day(history.competitor_prices(day(1), day(1)), history.my_prices())["Aroma"].tolist(), [88.5])

    def test_last_prices_events_and_empty_history(self):
        last = data.last_prices(history.competitor_prices())
        self.assertEqual(last["prix"].tolist(), [75, 90])
        self.assertEqual(last["releve_le"].dt.day.tolist(), [4, 4])
        self.assertEqual(data.reading_days(history.competitor_prices()), 4)
        nothing = history.competitor_prices(hotel="IbisCannes")
        self.assertTrue(data.evolution(nothing)[0].empty)
        self.assertTrue(data.by_day(nothing, history.my_prices()).empty)
        with patch.object(history, "_now", return_value="2026-12-05 08:00:00"):
            history.save_competitor_price("2027-01-05", "Casabella", None, "xotelo")
        self.assertTrue(data.by_day(history.competitor_prices("2027-01-05", "2027-01-05")).empty)
        self.assertTrue(data.last_prices(history.my_prices()).empty)
        self.assertEqual(data.reading_days(nothing), 0)
        self.assertEqual(data.last_events(history.my_nights()), {})
        for event in ("Mipim", "Festival de Cannes"):
            history.save_my_prices(pd.DataFrame(
                {"Aroma": 90, "Libre": 3, "Dispo": 32, "Evenement": [event, ""]}, index=[day(1), day(2)]
            ))
        self.assertEqual(data.last_events(history.my_nights()), {day(1): "Festival de Cannes"})

    def test_periods(self):
        periods = data.periods(pd.Timestamp("2026-12-13"), pd.Timestamp("2027-02-28"))
        self.assertEqual(list(periods), ["30 prochaines nuits", "90 prochaines nuits", "Février 2027", "Janvier 2027", "Décembre 2026"])
        self.assertEqual(periods["Février 2027"], (pd.Timestamp("2027-02-01"), pd.Timestamp("2027-02-28")))
        self.assertEqual(periods["30 prochaines nuits"], (day(0), day(29)))
        self.assertEqual((pd.Timestamp("2027-05-12") - data.A_YEAR).day_name(), "Wednesday")

    def test_compare(self):
        # Empty frame -> empty DataFrame with COMPARE_COLUMNS.
        empty = data.compare(pd.DataFrame(columns=["releve_le", "nuit", "hotel", "prix", "source", "adulte"]))
        self.assertTrue(empty.empty)
        self.assertEqual(list(empty.columns), data.COMPARE_COLUMNS)

        readings = pd.DataFrame([
            # Start before cutoff, no offer in the middle, final reading after cutoff.
            {"releve_le": pd.Timestamp("2026-12-01 08:00:00"), "nuit": day(0), "hotel": "LaPoste", "prix": 70.0, "source": "xotelo", "adulte": 2},
            {"releve_le": pd.Timestamp("2026-12-05 08:00:00"), "nuit": day(0), "hotel": "LaPoste", "prix": 75.0, "source": "agoda", "adulte": 2},
            {"releve_le": pd.Timestamp("2026-12-07 08:00:00"), "nuit": day(0), "hotel": "LaPoste", "prix": None, "source": "xotelo", "adulte": 2},
            {"releve_le": pd.Timestamp("2026-12-10 08:00:00"), "nuit": day(0), "hotel": "LaPoste", "prix": 90.0, "source": "xotelo", "adulte": 2},
            # Only readings after cutoff, starting with a no-offer (must be skipped as start).
            {"releve_le": pd.Timestamp("2026-12-07 08:00:00"), "nuit": day(0), "hotel": "Casabella", "prix": None, "source": "xotelo", "adulte": 2},
            {"releve_le": pd.Timestamp("2026-12-08 08:00:00"), "nuit": day(0), "hotel": "Casabella", "prix": 80.0, "source": "xotelo", "adulte": 2},
            {"releve_le": pd.Timestamp("2026-12-10 08:00:00"), "nuit": day(0), "hotel": "Casabella", "prix": 92.0, "source": "agoda", "adulte": 2},
            # Last reading is no offer -> prix & change NaN, before still kept.
            {"releve_le": pd.Timestamp("2026-12-04 08:00:00"), "nuit": day(0), "hotel": "IbisCannes", "prix": 60.0, "source": "xotelo", "adulte": 2},
            {"releve_le": pd.Timestamp("2026-12-10 08:00:00"), "nuit": day(0), "hotel": "IbisCannes", "prix": None, "source": "xotelo", "adulte": 2},
            # Only no-offer readings.
            {"releve_le": pd.Timestamp("2026-12-10 08:00:00"), "nuit": day(0), "hotel": "IbisMouans", "prix": None, "source": "xotelo", "adulte": 2},
        ])

        cmp_since = data.compare(readings, since=pd.Timestamp("2026-12-06 00:00:00")).set_index("hotel")
        self.assertEqual((cmp_since.loc["LaPoste", "prix"], cmp_since.loc["LaPoste", "before"], cmp_since.loc["LaPoste", "change"]), (90.0, 75.0, 15.0))
        self.assertEqual(cmp_since.loc["LaPoste", "before_source"], "agoda")
        self.assertEqual((cmp_since.loc["Casabella", "prix"], cmp_since.loc["Casabella", "before"], cmp_since.loc["Casabella", "change"]), (92.0, 80.0, 12.0))
        self.assertTrue(pd.isna(cmp_since.loc["IbisCannes", "prix"]))
        self.assertEqual(cmp_since.loc["IbisCannes", "before"], 60.0)
        self.assertTrue(pd.isna(cmp_since.loc["IbisCannes", "change"]))
        self.assertTrue(pd.isna(cmp_since.loc["IbisMouans", "before"]))
        self.assertTrue(pd.isna(cmp_since.loc["IbisMouans", "change"]))

        # since=None ("Tous") starts at the first priced reading.
        cmp_all = data.compare(readings, since=None).set_index("hotel")
        self.assertEqual((cmp_all.loc["LaPoste", "before"], cmp_all.loc["LaPoste", "change"]), (70.0, 20.0))
        self.assertEqual((cmp_all.loc["Casabella", "before"], cmp_all.loc["Casabella", "change"]), (80.0, 12.0))

        # All no-offer frame -> no crash, all before/change NaN.
        only_none = readings[readings["hotel"] == "IbisMouans"]
        cmp_none = data.compare(only_none, since=pd.Timestamp("2026-12-06 00:00:00"))
        self.assertEqual(len(cmp_none), 1)
        self.assertTrue(pd.isna(cmp_none.loc[0, "before"]))
        self.assertTrue(pd.isna(cmp_none.loc[0, "change"]))

    def test_calculated_prices(self):
        with use_worksheets(simple_feuille1()):
            sheet = data.Sheet(sheets.load_df("key"))

        # 2 adults: identical to sheet.price_with_rule for every night, including "non" -> None.
        calc_2 = data.calculated_prices(sheet, 2, pd.DataFrame())
        self.assertEqual(
            calc_2,
            {n: sheet.price_with_rule(n, rule) for n, rule in sheet.nights["rule"].items()},
        )
        self.assertIsNone(calc_2[day(4)])  # rule "non" -> None

        # 3 adults: uses 3-adult competitor readings only; unseen nights omitted; "non" -> None.
        rows = []
        for idx, comp in enumerate(COMPETITORS):
            rows.append({"releve_le": pd.Timestamp("2026-12-20 08:00:00"), "nuit": day(0), "hotel": comp, "prix": 120.0 + 10 * idx, "source": "xotelo", "adulte": 3})
            rows.append({"releve_le": pd.Timestamp("2026-12-20 08:00:00"), "nuit": day(4), "hotel": comp, "prix": 150.0, "source": "xotelo", "adulte": 3})
        # Non-competitor and wubook-lu must be ignored.
        rows.append({"releve_le": pd.Timestamp("2026-12-20 08:00:00"), "nuit": day(1), "hotel": "EspritDAzur", "prix": 100.0, "source": "xotelo", "adulte": 3})
        rows.append({"releve_le": pd.Timestamp("2026-12-20 08:00:00"), "nuit": day(1), "hotel": "Aroma", "prix": 100.0, "source": "wubook-lu", "adulte": 3})
        readings = pd.DataFrame(rows)

        calc_3 = data.calculated_prices(sheet, 3, readings)
        self.assertEqual(set(calc_3), {day(0), day(4)})  # day(1), day(2), day(5), day(100) never read for competitors
        self.assertIsNone(calc_3[day(4)])  # rule "non" -> None
        expected_day0 = sheet.price_with_rule(day(0), sheet.nights.loc[day(0), "rule"], [120.0 + 10 * i for i in range(len(COMPETITORS))])
        self.assertEqual(calc_3[day(0)], expected_day0)
        self.assertNotEqual(calc_3[day(0)], calc_2[day(0)])


class ChartTests(unittest.TestCase):
    def nights(self, count, **columns):
        index = pd.date_range("2026-12-26", periods=count)
        return pd.DataFrame({"price": 80.0, "median": 90.0, "low": 60.0, "high": 120.0, "occupancy": 40.0, "event": ""} | columns, index=index)

    def test_names_typed_in_the_sheet_cannot_inject_html(self):
        nights = self.nights(3, event=["", "<img src=x onerror=alert(1)>", "{a|Salon}"])
        options = charts.prices(nights)
        tips = [point["tip"] for point in options["series"][0]["data"]]
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", tips[1])
        self.assertNotIn("<img", "".join(tips))
        labels = [point["label"]["formatter"] for point in options["series"][-1]["data"]]
        self.assertEqual(labels, ["", "<img src=x onerror=alert(1)>", "(a|Salon}"])  # drawn on a canvas, not HTML

    def test_missing_prices_leave_a_gap(self):
        nights = self.nights(2, price=[80.0, None], low=[60.0, None], high=[120.0, None])
        mine, _, low, high, _ = charts.prices(nights)["series"]
        self.assertEqual([point["value"] for point in mine["data"]], [80, None])
        self.assertEqual((low["data"], high["data"]), ([60, None], [60, None]))
        self.assertIn(">–<", mine["data"][1]["tip"])

    def test_the_date_axis_follows_the_period(self):
        days = pd.date_range("2026-12-26", periods=120)
        self.assertEqual(len(charts._ticks(days[:14])), 14)
        self.assertEqual(list(charts._ticks(days[:30]).values()), ["26/12", "02/01", "09/01", "16/01", "23/01"])
        self.assertEqual(charts._ticks(days), {6: "janv. 27", 37: "févr. 27", 65: "mars 27", 96: "avr. 27"})

    def test_the_highlighted_hotel_carries_the_tooltips(self):
        by_day = pd.DataFrame({"IbisCannes": [60, 62], "LaPoste": [70, None]}, index=pd.date_range("2026-12-25", periods=2))
        first, second = charts.evolution(by_day, "LaPoste")["series"]
        self.assertEqual((first["name"], first["lineStyle"]["color"]), ("LaPoste", charts.MINE))
        self.assertEqual((second["name"], second["lineStyle"]["color"]), ("IbisCannes", charts.OTHERS))
        self.assertIn("IbisCannes", first["data"][1]["tip"])
        self.assertNotIn("LaPoste", first["data"][1]["tip"])

    def test_a_year_before(self):
        nights = pd.DataFrame({
            "current": [320.0], "event": ["Festival"], "before": [280.0],
            "night_before": [pd.Timestamp("2026-05-13")], "event_before": ["Festival 2026"],
        }, index=[pd.Timestamp("2027-05-12")])
        tip = charts.years(nights, "LaPoste")["series"][0]["data"][0]["tip"]
        for text in ("mer. 12 mai 2027, Festival", f"320{NBSP}€", "mer. 13 mai 2026, Festival 2026", f"280{NBSP}€"):
            self.assertIn(text, tip)


class ErrorTests(unittest.TestCase):
    def test_google_failures_are_explained(self):
        def refused(code):
            response = SimpleNamespace(json=lambda: {"error": {"code": code, "message": "refus", "status": "X"}}, text="")
            return gspread.exceptions.APIError(response)

        with patch.dict(os.environ, {"GOOGLE_SHEET_PRIVATE_KEY": "", "GOOGLE_SHEET_CREDENTIALS_JSON": "", "GOOGLE_SHEET_CREDENTIALS_FILE": "", "GOOGLE_APPLICATION_CREDENTIALS": ""}):
            with self.assertRaises(RuntimeError) as no_key:
                sheets._service_account_info()
        for error, text in (
            (ConnectionError("coupure"), "Google est injoignable"),
            (requests.exceptions.ReadTimeout("lent"), "Google est injoignable"),
            (refused(429), "Google limite le nombre de requêtes : réessayer dans une minute"),
            (PermissionError(), "Le compte Google de l'automate n'a pas accès à ce Sheet"),
            (no_key.exception, "Clé Google absente : définir GOOGLE_SHEET_PRIVATE_KEY dans le fichier .env"),
            (data.NotSaved("maj non enregistré"), "maj non enregistré"),
        ):
            self.assertIn(text, data.explain(error))


class FormatTests(unittest.TestCase):
    def test_french_formats(self):
        self.assertEqual(
            [euros(3245), euros(55.05, 2), euros(float("nan")), number(-0.2), number(-51)],
            [f"3{NBSP}245{NBSP}€", f"55,05{NBSP}€", "–", "0", "−51"],
        )
        self.assertEqual([plural(1, "nuit"), plural(0, "nuit"), plural(15, "nuit")], [f"1{NBSP}nuit", f"0{NBSP}nuit", f"15{NBSP}nuits"])
        self.assertEqual(short_day(datetime(2026, 12, 26)), "sam. 26 déc. 2026")
        self.assertEqual(full_day(datetime(2027, 8, 1)), "dimanche 1er août 2027")
        now = datetime(2026, 12, 26, 0, 30)
        self.assertEqual(ago(datetime(2026, 12, 25, 23, 0), now), "hier à 23:00")
        self.assertEqual(ago(datetime(2026, 12, 13, 10, 20), now), "le 13/12/2026 à 10:20")


if __name__ == "__main__":
    unittest.main()
