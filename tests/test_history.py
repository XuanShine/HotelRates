"""Every price read or sent is kept for the years to come, and never blocks the price updates."""
import os
import sqlite3
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import FakeWorksheet, captured_logs, data_folder, night, use_hotels, use_worksheets
from hotelrates import history, scheduler, veille_competitive

TODAY = pd.Timestamp.now().normalize()


def day(offset):
    return TODAY + pd.Timedelta(days=offset)


def at(text):
    """Records are dated `text` inside `with`."""
    return patch.object(history, "_now", return_value=text)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(data_folder()))

    def my_nights(self, **columns):
        nights = {"Aroma": [80, 90], "Libre": [32, 30], "Dispo": 32, "maj": ["", 25.0], "Evenement": ["", "Mipim"]}
        return pd.DataFrame(nights | columns, index=[day(0), day(1)])

    def test_nothing_recorded_yet(self):
        self.assertTrue(history.competitor_prices().empty)
        self.assertTrue(history.my_prices("Aroma").empty)
        self.assertEqual(
            history.summary(), {"count": 0, "since": None, "first": None, "last": None, "hotels": [], "size": 0}
        )
        self.assertEqual(history.export_csv(), "concurrent;date_sejour;prix;date_releve;source\r\n")
        self.assertEqual(os.listdir(self.folder), [])

    def test_readings_add_up_and_can_be_filtered(self):
        with at("2026-05-01 10:00:00"):
            history.save_competitor_price("2027-05-12", "IbisCannes", 120, "xotelo")
            history.save_competitor_price("2027-05-12", "LaPoste", 70, "agoda")
        with at("2027-05-10 23:59:59"):
            history.save_competitor_price(datetime(2027, 5, 12), "IbisCannes", 240, "trip")
            history.save_competitor_price("2027-05-14", "IbisCannes", 99, "xotelo")

        found = history.competitor_prices("2027-05-12", "2027-05-13", "IbisCannes")
        self.assertEqual(found["prix"].tolist(), [120, 240])
        self.assertEqual(found["source"].tolist(), ["xotelo", "trip"])
        self.assertEqual(found["nuit"].unique().tolist(), [pd.Timestamp("2027-05-12")])
        self.assertEqual(found["releve_le"].iloc[1], pd.Timestamp("2027-05-10 23:59:59"))
        self.assertEqual(len(history.competitor_prices()), 4)
        summary = history.summary()
        self.assertEqual((summary["count"], summary["since"]), (4, pd.Timestamp("2026-05-01 10:00:00")))
        self.assertEqual((summary["first"], summary["last"]), (pd.Timestamp("2027-05-12"), pd.Timestamp("2027-05-14")))
        self.assertEqual(summary["hotels"], ["IbisCannes", "LaPoste"])

    def test_only_changes_of_my_nights_are_kept(self):
        self.assertEqual(history.save_my_prices("Aroma", self.my_nights()), 2)
        self.assertEqual(history.save_my_prices("Aroma", self.my_nights()), 0)
        self.assertEqual(history.save_my_prices("Aroma", self.my_nights(Libre=[31, 30])), 1)
        self.assertEqual(history.save_my_prices("Aroma", self.my_nights(Libre=[31, 30], maj=["", ""])), 1)
        self.assertEqual(history.save_my_prices("Aroma", self.my_nights()), 2)
        self.assertEqual(history.save_my_prices("LaPoste", self.my_nights()), 2)

        first, *_, last = history.my_prices("Aroma", first=day(1)).to_dict("records")
        self.assertEqual((first["prix"], first["libre"], first["maj"], first["evenement"]), (90, 30, "25", "Mipim"))
        self.assertEqual(last["maj"], "25")

    def test_my_price_is_the_one_sent_to_wubook(self):
        nights = self.my_nights(Aroma=[3245, 12.345]).rename(index={day(1): day(-1)})
        history.save_my_prices("Aroma", nights)
        self.assertEqual(history.my_prices("Aroma")["prix"].tolist(), [600])  # yesterday is over

    def test_csv_export_keeps_the_last_price_of_each_day(self):
        for time, price in (("2026-12-26 08:00:00", 80), ("2026-12-26 19:00:00", 82.5), ("2026-12-27 08:00:00", 85)):
            with at(time):
                history.save_competitor_price("2027-01-02", "LaPoste", price, "xotelo")
        self.assertEqual(
            history.export_csv("2027-01-01").splitlines(),
            [
                "concurrent;date_sejour;prix;date_releve;source",
                "LaPoste;2027-01-02;82,50;2026-12-26;xotelo",
                "LaPoste;2027-01-02;85,00;2026-12-27;xotelo",
            ],
        )

    def test_backup_is_a_working_database(self):
        history.save_competitor_price(day(3), "LaPoste", 80, "xotelo")
        copy = self.folder / "copie.db"
        copy.write_bytes(history.backup())
        with sqlite3.connect(copy) as db:
            self.assertEqual(db.execute("SELECT hotel, prix FROM prix_concurrents").fetchall(), [("LaPoste", 80)])
        db.close()

    def test_the_interface_cannot_write(self):
        history.save_competitor_price(day(3), "LaPoste", 80, "xotelo")
        db = history._connect_to_read()
        self.addCleanup(db.close)
        with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
            db.execute("DELETE FROM prix_concurrents")

    def test_prices_by_adults_keeps_last_reading_and_merges_competitors_for_two_adults(self):
        with at("2026-12-26 08:00:00"):
            history.save_prices_by_adults(day(0), [("Aroma", 1, 70), ("LaPoste", 1, 65), ("Aroma", 2, 85), ("LaPoste", 3, 120)])
            history.save_competitor_price(day(0), "LaPoste", 75, "agoda")
        with at("2026-12-26 12:00:00"):
            history.save_prices_by_adults(day(0), [("Aroma", 1, 72), ("LaPoste", 1, None)])
            history.save_competitor_price(day(0), "LaPoste", 78, "xotelo")

        one = history.prices_by_adults(1, day(0), day(2)).set_index("hotel")
        self.assertEqual(one.loc["Aroma", "prix"], 72)
        self.assertEqual(one.loc["Aroma", "releve_le"], pd.Timestamp("2026-12-26 12:00:00"))
        self.assertTrue(pd.isna(one.loc["LaPoste", "prix"]))
        self.assertEqual(one.loc["LaPoste", "source"], "xotelo")

        two = history.prices_by_adults(2, day(0), day(2)).set_index("hotel")
        self.assertEqual(set(two.index), {"Aroma", "LaPoste"})
        self.assertEqual((two.loc["Aroma", "prix"], two.loc["LaPoste", "prix"]), (85, 78))
        self.assertEqual(two.loc["LaPoste", "source"], "xotelo")

        three = history.prices_by_adults(3, day(0), day(2)).set_index("hotel")
        self.assertEqual(list(three.index), ["LaPoste"])
        self.assertEqual(three.loc["LaPoste", "prix"], 120)
        self.assertTrue(history.prices_by_adults(4, day(0), day(2)).empty)

    def test_next_night_by_adults_picks_unseen_nearest_then_oldest(self):
        self.assertEqual(history.next_night_by_adults(3), day(0))
        with at("2026-12-26 10:00:00"):
            history.save_prices_by_adults(day(0), [("Aroma", 1, 70)])
        self.assertEqual(history.next_night_by_adults(3), day(1))
        with at("2026-12-26 09:00:00"):
            history.save_prices_by_adults(day(1), [("Aroma", 1, 71)])
        with at("2026-12-26 11:00:00"):
            history.save_prices_by_adults(day(2), [("Aroma", 1, 72)])
        self.assertEqual(history.next_night_by_adults(3), day(1))  # oldest reading

    def test_summary_and_export_ignore_prices_by_adults(self):
        history.save_prices_by_adults(day(0), [("Aroma", 1, 70), ("LaPoste", 3, 110)])
        self.assertEqual(history.summary()["count"], 0)
        self.assertEqual(history.summary()["hotels"], [])
        self.assertEqual(history.export_csv(), "concurrent;date_sejour;prix;date_releve;source\r\n")


class RecordingTests(unittest.TestCase):
    """What the scheduler records on its own."""

    def setUp(self):
        self.folder = Path(self.enterContext(data_folder()))
        self.feuille1 = FakeWorksheet("Feuille1", [
            ["  ", "maj", "LaPoste", "IbisCannes", "IbisMouans", "Casabella"],
            [night(-1), "", 60, 70, 80, ""],
            [night(0), "", 70, 4545, 90, ""],
        ])
        self.enterContext(use_hotels(LaPoste="g1-d1", IbisCannes="g1-d2", IbisMouans="g1-d3", Casabella="g1-d4"))
        self.enterContext(use_worksheets(self.feuille1))

    def test_the_sheet_fills_what_the_history_lacks(self):
        history.save_competitor_price(day(0), "LaPoste", 75, "xotelo")  # the first start could not read the Sheet
        scheduler.start_history("key")
        scheduler.start_history("key")
        found = history.competitor_prices()
        self.assertEqual(found["source"].tolist(), ["xotelo"] + ["sheet"] * 4)
        self.assertEqual(found.groupby("hotel")["prix"].apply(list).to_dict(), {
            "IbisCannes": [70], "IbisMouans": [80, 90], "LaPoste": [75, 60],
        })

    def test_an_old_copy_of_the_sheet_is_taken_once_with_its_date(self):
        copy = FakeWorksheet("Copie", [
            ["", "Evenement", "maj", "Dispo", "Libre", "Aroma", "LaPoste", "IbisCannes"],
            [night(-200), "Festival", 20, 24, 4, 98.44, 88, 251],
            [night(0), "", "", 32, 30, 3000, 65, 4545],
        ])
        copies = {"Copie": date(2026, 5, 16)}
        with use_worksheets(self.feuille1, copy):
            scheduler.start_history("key", copies)
        scheduler.start_history("key", copies)  # the tab can be deleted afterwards

        found = history.competitor_prices()
        old = found[found["releve_le"] == "2026-05-16"]
        self.assertEqual(old[["nuit", "hotel", "prix", "source"]].values.tolist(), [
            [day(-200), "LaPoste", 88, "sheet"], [day(0), "LaPoste", 65, "sheet"], [day(-200), "IbisCannes", 251, "sheet"],
        ])
        self.assertEqual(history.competitor_prices(day(0), day(0), "LaPoste")["prix"].tolist(), [65, 70])
        mine = history.my_prices("key")
        self.assertEqual(mine["releve_le"].unique().tolist(), [pd.Timestamp("2026-05-16")])
        self.assertEqual(mine[["prix", "libre", "dispo"]].values.tolist(), [[98.44, 4, 24], [600, 30, 32]])
        self.assertEqual((mine["maj"][0], mine["evenement"][0]), ("20", "Festival"))

    def test_a_missing_copy_is_told_and_the_sheet_is_still_taken(self):
        with captured_logs() as logs:
            scheduler.start_history("key", {"Copie": date(2026, 5, 16)})
        self.assertEqual(len(history.competitor_prices()), 5)
        self.assertTrue([line for line in logs if line.startswith("ERROR start_history... FAILED")], logs)

    def test_each_price_is_recorded_with_its_source_even_if_the_sheet_fails(self):
        def fetch(hotel, tr_key, night):
            return {"g1-d1": (75, "xotelo"), "g1-d2": (0, None)}.get(tr_key, (95, "agoda"))

        with patch.object(veille_competitive, "fetch_price", fetch):
            with patch.object(scheduler.sheets, "export_values", side_effect=ConnectionError("Sheets injoignable")):
                scheduler.schedule_find_price_today("key")
        found = history.competitor_prices(day(0), day(0))
        self.assertEqual(
            found[["hotel", "prix", "source"]].values.tolist(),
            [["LaPoste", 75, "xotelo"], ["IbisMouans", 95, "agoda"], ["Casabella", 95, "agoda"]],
        )

    def test_a_broken_history_does_not_stop_the_prices(self):
        history.db_path().write_bytes(b"ceci n'est pas une base SQLite" * 100)
        with patch.object(veille_competitive, "fetch_price", return_value=(75, "xotelo")):
            with captured_logs() as logs:
                scheduler.schedule_find_price_today("key")
        self.assertEqual(self.feuille1.column("LaPoste")[night(0)], 75)
        self.assertIn("INFO find_price_today... DONE\n", logs)
        self.assertTrue([line for line in logs if line.startswith("ERROR Historique non enregistré")], logs)


if __name__ == "__main__":
    unittest.main()
