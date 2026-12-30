"""The interface shows and previews exactly what the scheduler computes and sends."""
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
from sqlalchemy.exc import OperationalError

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, captured_logs, change_settings, data_folder, fill_readings, night
from hotelrates import database, history, price
from hotelrates.models import Hotel
from hotelrates.ui import charts, data
from hotelrates.ui.formats import NBSP, ago, euros, full_day, number, plural, short_day

TODAY = pd.Timestamp.now().normalize()


def day(offset):
    return TODAY + pd.Timedelta(days=offset)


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



class SnapshotTests(unittest.TestCase):
    def setUp(self):
        data._snapshot = (0, None)
        self.enterContext(data_folder())
        database.fill_database()
        change_settings(jours_vente=10)
        self.nights = pd.date_range(TODAY, periods=6)
        fill_readings(self.nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
        history.save_competitor_price(day(1), COMPETITORS[4], 4545, "xotelo")
        for hotel in COMPETITORS:
            history.save_competitor_price(day(1), hotel, 60 + 10 * COMPETITORS.index(hotel) if hotel != COMPETITORS[4] else 4545, "xotelo")
        database.save_choices([day(1)], maj="25")
        database.save_choices([day(2)], maj="[250, 500]")
        database.save_choices([day(3)], maj="non")
        history.save_my_nights(pd.DataFrame({
            "prix": [45, 100, 375, 3245, 80, 200],
            "libre": [32, 10, 16, 16, 0, 28],
            "dispo": 32, "maj": "", "event": "",
        }, index=self.nights))
        history.save_my_nights(pd.DataFrame({"prix": [80], "libre": [0], "dispo": [32]}, index=[day(-1)]))
        self.snapshot = data.read_snapshot(fresh=True)

    def test_competitors_and_market_agree_when_two_sites_answered(self):
        history.save_competitor_price(day(1), "LaPoste", 50, "xotelo")
        history.save_competitor_price(day(1), "LaPoste", 40, "agoda")
        snapshot = data.read_snapshot(fresh=True)
        self.assertEqual(snapshot.competitors.loc[day(1), "LaPoste"], 40)
        self.assertEqual(snapshot.market.loc[day(1), "LaPoste"], 40)

    def test_only_coming_nights_are_shown(self):
        self.assertEqual(self.snapshot.nights.index[0], TODAY)
        tonight = self.snapshot.nights.iloc[0]
        self.assertEqual((tonight["price"], tonight["median"], tonight["low"], tonight["high"]), (45, 90, 60, 120))

    def test_competitors_outside_the_computation_are_told_apart(self):
        self.assertIn("EspritDAzur", list(self.snapshot.competitors))
        self.assertNotIn("EspritDAzur", self.snapshot.used)
        lines = {line["hotel"]: line for line in self.snapshot.night_prices(day(1), history.competitor_prices())}
        self.assertTrue(lines[COMPETITORS[4]]["ignored"])
        self.assertFalse(lines["EspritDAzur"]["used"])

    def test_a_hotel_no_longer_in_the_list_is_no_longer_shown(self):
        with database.open_session() as session:
            session.delete(session.get(Hotel, "espritdazur"))
        self.assertEqual(list(data.read_snapshot(fresh=True).competitors), COMPETITORS)

    def test_the_price_limits_come_from_the_settings(self):
        change_settings(prix_min=70, prix_max=200)
        snapshot = data.read_snapshot(fresh=True)
        self.assertEqual([snapshot.price_with_rule(day(0), maj) for maj in ("", "[900, 950]")], [70, 200])
        with self.assertRaisesRegex(ValueError, "entre 70 et 200"):
            data.rule_cell("fixed", 250)

    def test_preview_equals_the_computed_price(self):
        loaded = __import__("hotelrates.nights", fromlist=["load_nights"]).load_nights()
        releves = history.public_prices(loaded.index[0], loaded.index[-1], adults=2)
        computed = price.calcul_prix(loaded, price.prix_concurrents(releves, loaded.index))
        for maj in ("", 25, -60, "[95]", "[250, 500]", "[75, 100, 150]", 300, "non"):
            rows = loaded.copy()
            rows["maj"] = maj
            sent = price.calcul_prix(rows, price.prix_concurrents(releves, rows.index))["prix"]
            for night_ in (day(0), day(1), day(2)):
                preview = self.snapshot.price_with_rule(night_, maj)
                expected = None if pd.isna(sent.loc[night_]) else sent.loc[night_]
                self.assertEqual(preview, expected, (maj, night_))

    def test_nights_to_check(self):
        self.assertEqual(self.snapshot.nights.loc[day(3), "price"], 3245)
        self.assertEqual(self.snapshot.nights.loc[day(3), "rule"], "non")

    def test_database_readings_are_shown(self):
        history.save_competitor_price(day(0), "LaPoste", 50, "agoda")
        history.save_competitor_price(day(0), "Casabella", None, "xotelo")
        snapshot = data.read_snapshot(fresh=True)
        self.assertEqual(snapshot.competitors.loc[day(0), "LaPoste"], 50)
        self.assertTrue(pd.isna(snapshot.competitors.loc[day(0), "Casabella"]))

    def test_copy_at_midnight_does_not_override_sent_price(self):
        with patch.object(history, "_now", return_value=f"{day(-30):%Y-%m-%d} 00:00:00"):
            history.save_my_nights(pd.DataFrame({"prix": [300], "libre": [10], "dispo": [32]}, index=[day(0)]))
        snapshot = data.read_snapshot(fresh=True)
        self.assertEqual(snapshot.nights.loc[day(0), "price"], 45)

    def test_saving_a_rule_and_a_note(self):
        nights = [day(0), day(1)]
        snapshot = data.save_nights(nights, maj=data.rule_cell("fixed", 95), note="Mipim")
        self.assertEqual(snapshot.nights.loc[nights, "rule"].tolist(), ["[95]", "[95]"])
        self.assertEqual(snapshot.nights.loc[day(1), "note"], "Mipim")
        data.save_nights(nights, maj="")
        self.assertEqual(data.read_snapshot(fresh=True).nights.loc[day(0), "rule"], "")

    def test_the_snapshot_is_read_once_a_minute(self):
        first = data.read_snapshot()
        self.assertIs(data.read_snapshot(), first)

    def test_calculated_prices(self):
        calc_2 = data.calculated_prices(self.snapshot, 2, pd.DataFrame())
        self.assertEqual(calc_2, {n: self.snapshot.price_with_rule(n, rule) for n, rule in self.snapshot.nights["rule"].items()})
        self.assertIsNone(calc_2[day(3)])

    def test_prevision_rule_preview_and_calculated_prices(self):
        change_settings(strategie="prevision")
        history.save_strategies(pd.DataFrame([
            {"nuit": day(0), "strategie": "prevision", "base": 100.0, "prix": 100.0, "raison": "ok"},
            {"nuit": day(1), "strategie": "prevision", "base": 80.0, "prix": 100.0, "raison": "ok"},
            {"nuit": day(2), "strategie": "prevision", "base": 100.0, "prix": 375.0, "raison": "Mon échelle de prix"},
            {"nuit": day(3), "strategie": "prevision", "base": 100.0, "prix": None, "raison": "Prix gardé par ma règle"},
            {"nuit": day(4), "strategie": "prevision", "base": None, "prix": None, "raison": "Pas assez de ventes récentes"},
        ]))
        snapshot = data.read_snapshot(fresh=True)
        self.assertEqual(snapshot.strategy, "prevision")
        self.assertEqual(snapshot.price_with_rule(day(0), ""), 100.0)
        self.assertEqual(snapshot.price_with_rule(day(0), "10"), 110.0)
        self.assertEqual(snapshot.price_with_rule(day(0), "-80"), 45.0)  # borné à prix_min
        self.assertEqual(snapshot.price_with_rule(day(0), "[95]"), 95.0)
        self.assertIsNone(snapshot.price_with_rule(day(0), "non"))
        self.assertIsNone(snapshot.price_with_rule(day(4), ""))  # pas de base -> None
        self.assertEqual(snapshot.price_with_rule(day(4), "[95]"), 95.0)  # prix fixe fonctionne sans base
        # Pour 1, 3 ou 4 adultes : {} car Prévision ne calcule que pour 2 adultes.
        rows = [{"releve_le": pd.Timestamp("2026-12-20 08:00:00"), "nuit": day(0), "hotel": comp, "prix": 120.0, "source": "xotelo", "adulte": 3} for comp in COMPETITORS]
        self.assertEqual(data.calculated_prices(snapshot, 3, pd.DataFrame(rows)), {})
        calc_2 = data.calculated_prices(snapshot, 2, pd.DataFrame())
        self.assertEqual(calc_2[day(0)], 100.0)
        self.assertEqual(calc_2[day(1)], 100.0)  # base 80 + 25 %
        self.assertIsNone(calc_2[day(3)])
        self.assertIsNone(calc_2[day(4)])

    def test_read_strategies_joins_sent_and_competitors(self):
        empty = data.read_strategies()
        self.assertTrue(empty["nights"].empty)
        self.assertEqual((empty["applied"], empty["shown"]), ("v1", ["v1", "prevision"]))

        with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 14:30:00"):
            history.save_strategies(pd.DataFrame([
                {"nuit": day(0), "strategie": "v1", "base": None, "prix": 45.0, "raison": "95 points sous l'objectif"},
                {"nuit": day(0), "strategie": "prevision", "base": 82.0, "prix": 82.0, "raison": "20 ch. attendues sur 25, +4 %"},
                {"nuit": day(1), "strategie": "v1", "base": None, "prix": 100.0, "raison": "Dans l'objectif"},
                {"nuit": day(1), "strategie": "prevision", "base": None, "prix": None, "raison": "Pas assez de ventes récentes"},
            ]))
        payload = data.read_strategies()
        self.assertEqual(payload["computed_at"], pd.Timestamp(f"{TODAY:%Y-%m-%d} 14:30:00"))
        nights = payload["nights"]
        self.assertEqual(list(nights.index), [day(0), day(1)])
        self.assertEqual((nights.loc[day(0), "sent"], nights.loc[day(0), "low"], nights.loc[day(0), "median"], nights.loc[day(0), "high"]), (45.0, 60.0, 90.0, 120.0))
        self.assertEqual((nights.loc[day(0), "price_v1"], nights.loc[day(0), "price_prevision"]), (45.0, 82.0))
        self.assertEqual(nights.loc[day(0), "reason_prevision"], "20 ch. attendues sur 25, +4 %")
        self.assertTrue(pd.isna(nights.loc[day(1), "price_prevision"]))


class UpdateRequestTests(unittest.TestCase):
    def test_a_request_is_stored(self):
        with data_folder():
            database.ask_update()
            self.assertTrue(database.take_requests())
            self.assertFalse(database.take_requests())


class StatusTests(unittest.TestCase):
    now = datetime(2026, 12, 26, 15, 0)

    def journal(self, *entries):
        return [
            {"time": self.now - timedelta(minutes=ago), "level": "INFO", "message": message, "details": "WubookError: refus"}
            for ago, message in entries
        ]

    def status(self, *entries):
        return data.automation_status(self.journal(*entries), now=self.now)

    def test_states(self):
        done, failed = "yield_revenue... DONE", "yield_revenue... FAILED"
        self.assertEqual(self.status((14, done), (4, done), (1, "fill_missing_price... DONE"))[:2],
                         ("ok", f"Prix envoyés à WuBook il y a 4{NBSP}min"))
        self.assertEqual(self.status((14, done), (4, failed)), ("error", "Les prix ne partent plus vers WuBook", "WubookError: refus"))
        self.assertEqual(self.status((14, failed), (4, done))[0], "ok")
        self.assertEqual(self.status((90, done), (4, "fill_missing_price... DONE"))[0], "warning")
        self.assertEqual(self.status((1, "Before Scheduler"))[0], "warning")
        self.assertEqual(self.status((45, done))[:2], ("error", "Automate arrêté depuis le 26/12/2026 à 14:15"))

    def test_rarer_jobs_are_waited_for_longer(self):
        done, reading = "yield_revenue... DONE", "update_oldest_price... DONE"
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
        self.assertEqual(answer((14, "yield_revenue... FAILED"), finished)[0], "ok")
        self.assertEqual(answer((8, "yield_revenue... FAILED"), (3, "yield_revenue... DONE"), finished)[0], "ok")
        self.assertEqual(answer((3, "yield_revenue... FAILED"), finished)[0], "error")
        self.assertEqual(answer((4, "find_price_today... FAILED"), (3, "yield_revenue... DONE"), finished)[0], "error")
        self.assertEqual(answer((3, "watch_requests... FAILED"), minutes=31)[0], "warning")

    def test_without_a_journal(self):
        self.assertEqual(data.automation_status([])[0], "unknown")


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

    def test_a_price_copied_after_the_night_is_its_last_price(self):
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
        history.save_my_nights(pd.DataFrame(
            {"prix": 88.5, "libre": 3, "dispo": 32}, index=[day(1)]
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
            history.save_my_nights(pd.DataFrame(
                {"prix": 90, "libre": 3, "dispo": 32, "event": [event, ""]}, index=[day(1), day(2)]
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
        with data_folder():
            database.fill_database()
            change_settings(jours_vente=6)
            fill_readings(pd.date_range(TODAY, periods=6), COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
            database.save_choices([day(4)], maj="non")
            history.save_my_nights(pd.DataFrame({"prix": 80, "libre": 16, "dispo": 32}, index=pd.date_range(TODAY, periods=6)))
            snapshot = data.read_snapshot(fresh=True)
        calc_2 = data.calculated_prices(snapshot, 2, pd.DataFrame())
        self.assertEqual(calc_2, {n: snapshot.price_with_rule(n, rule) for n, rule in snapshot.nights["rule"].items()})
        self.assertIsNone(calc_2[day(4)])
        rows = []
        for idx, comp in enumerate(COMPETITORS):
            rows.append({"releve_le": pd.Timestamp("2026-12-20 08:00:00"), "nuit": day(0), "hotel": comp, "prix": 120.0 + 10 * idx, "source": "xotelo", "adulte": 3})
            rows.append({"releve_le": pd.Timestamp("2026-12-20 08:00:00"), "nuit": day(4), "hotel": comp, "prix": 150.0, "source": "xotelo", "adulte": 3})
        rows.append({"releve_le": pd.Timestamp("2026-12-20 08:00:00"), "nuit": day(1), "hotel": "EspritDAzur", "prix": 100.0, "source": "xotelo", "adulte": 3})
        rows.append({"releve_le": pd.Timestamp("2026-12-20 08:00:00"), "nuit": day(1), "hotel": "Aroma", "prix": 100.0, "source": "wubook-lu", "adulte": 3})
        readings = pd.DataFrame(rows)
        calc_3 = data.calculated_prices(snapshot, 3, readings)
        self.assertEqual(set(calc_3), {day(0), day(4)})
        self.assertIsNone(calc_3[day(4)])


class ErrorTests(unittest.TestCase):
    def test_database_failures_are_explained(self):
        self.assertIn("maj non enregistré", data.explain(data.NotSaved("maj non enregistré")))
        self.assertIn("boom", data.explain(OperationalError("x", None, Exception("boom"))))


class ChartTests(unittest.TestCase):
    def nights(self, count, **columns):
        index = pd.date_range("2026-12-26", periods=count)
        return pd.DataFrame({"price": 80.0, "median": 90.0, "low": 60.0, "high": 120.0, "occupancy": 40.0, "event": ""} | columns, index=index)

    def test_names_typed_in_a_note_cannot_inject_html(self):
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

    def test_strategies_chart(self):
        nights = pd.DataFrame({
            "sent": [80.0, 90.0],
            "price_v1": [80.0, 88.0],
            "price_prevision": [85.0, None],
            "median": [90.0, 95.0],
            "event": ["", "Festival"],
        }, index=pd.date_range("2026-12-26", periods=2))
        options = charts.strategies(nights, ["v1", "prevision"])
        names = [series.get("name") for series in options["series"]]
        self.assertEqual(names, ["Prix envoyé", "V1", "Prévision", "Concurrents, médiane", None])
        self.assertEqual(options["series"][0]["z"], 5)
        self.assertEqual(options["series"][1]["lineStyle"]["color"], "#c2701c")
        self.assertEqual(options["series"][2]["lineStyle"]["color"], "#6d5bd0")
        self.assertIn("Prévision", options["series"][0]["data"][0]["tip"])
        self.assertEqual(len(charts.strategies_legend(["prevision"])), 4)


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
