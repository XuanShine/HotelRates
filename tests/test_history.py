"""Every price read or sent is kept for the years to come, and never blocks the price updates."""
import os
import sqlite3
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import captured_logs, data_folder, night, use_hotels
from hotelrates import database, history, scheduler, veille_competitive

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
        nights = {"prix": [80, 90], "libre": [32, 30], "dispo": 32, "maj": ["", 25.0], "event": ["", "Mipim"]}
        return pd.DataFrame(nights | columns, index=[day(0), day(1)])

    def test_nothing_recorded_yet(self):
        self.assertTrue(history.competitor_prices().empty)
        self.assertTrue(history.my_prices().empty)
        self.assertTrue(history.my_nights().empty)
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

    def test_a_reading_can_be_saved_for_three_adults(self):
        history.save_competitor_price("2027-05-12", "LaPoste", 140, "xotelo", adults=3)
        found = history.public_prices("2027-05-12", "2027-05-12", "LaPoste", adults=3)
        self.assertEqual(found["prix"].tolist(), [140])
        self.assertEqual(found["adulte"].tolist(), [3])
        self.assertTrue(history.public_prices("2027-05-12", "2027-05-12", "LaPoste", adults=2).empty)

    def test_only_changes_of_my_nights_are_kept(self):
        with at("2026-12-26 10:00:00"):
            self.assertEqual(history.save_my_nights(self.my_nights()), 4)  # 2 prices + 2 night states
        with at("2026-12-26 10:10:00"):
            self.assertEqual(history.save_my_nights(self.my_nights()), 0)
        with at("2026-12-26 10:20:00"):
            self.assertEqual(history.save_my_nights(self.my_nights(libre=[31, 30])), 1)  # 1 etatnuit
        with at("2026-12-26 10:30:00"):
            self.assertEqual(history.save_my_nights(self.my_nights(libre=[31, 30], maj=["", ""])), 1)  # 1 etatnuit
        with at("2026-12-26 10:40:00"):
            self.assertEqual(history.save_my_nights(self.my_nights()), 2)  # 2 etatnuit
        with at("2026-12-26 10:50:00"):
            self.assertEqual(history.save_my_nights(self.my_nights(prix=[85, 90])), 1)  # 1 prixhotel

        self.assertEqual(history.my_prices(first=day(1))["prix"].tolist(), [90])
        self.assertEqual(history.my_prices(first=day(0), last=day(0))["prix"].tolist(), [80, 85])
        first, *_, last = history.my_nights(first=day(1)).to_dict("records")
        self.assertEqual((first["libre"], first["dispo"], first["maj"], first["evenement"]), (30, 32, "25", "Mipim"))
        self.assertEqual(last["maj"], "25")

    def test_my_price_is_the_one_sent_to_wubook(self):
        nights = self.my_nights(prix=[3245, 12.345]).rename(index={day(1): day(-1)})
        history.save_my_nights(nights)
        self.assertEqual(history.my_prices()["prix"].tolist(), [3245])  # yesterday is over, clipping is done before send

    def test_my_sent_and_public_prices_are_never_mixed(self):
        with at("2026-12-26 08:00:00"):
            history.save_my_nights(self.my_nights())
        with at("2026-12-26 08:30:00"):
            history.save_read_prices({2: {day(0): 82.5}, 1: {day(0): 70.0}})
        with at("2026-12-26 09:00:00"):
            history.save_prices_by_adults(day(0), [("Aroma", 2, 95), ("Aroma", 1, 75)])
            history.save_competitor_price(day(0), "LaPoste", 72, "xotelo")

        self.assertEqual(history.my_prices(day(0), day(0))["prix"].tolist(), [80])
        self.assertEqual(history.my_current_prices(day(0), day(0), adults=2)["prix"].tolist(), [82.5])
        self.assertEqual(history.competitor_prices(day(0), day(0))["hotel"].tolist(), ["LaPoste"])
        pub = history.public_prices(day(0), day(0), adults=2).set_index("hotel")["prix"].to_dict()
        self.assertEqual(pub, {"Aroma": 95, "LaPoste": 72})

        all_latest = history.latest_prices(day(0), day(0), adults=2, sent=None)
        aroma = all_latest[all_latest["hotel"] == "Aroma"].set_index("source")["prix"].to_dict()
        self.assertEqual(aroma, {"wubook": 80, "wubook-lu": 82.5, "xotelo": 95})
        self.assertEqual(history.latest_prices(day(0), day(0), adults=2, sent=True)["prix"].tolist(), [80])
        self.assertEqual(
            history.latest_prices(day(0), day(0), adults=2, sent=False).set_index("hotel")["prix"].to_dict(),
            {"Aroma": 95, "LaPoste": 72},
        )
        # sent=False excludes both wubook and wubook-lu even without latest.
        self.assertFalse(set(r["source"] for r in history.find_prices(sent=False)) & {"wubook", "wubook-lu"})

    def test_save_read_prices_keeps_only_changes_and_never_overwrites_sent_same_second(self):
        with at("2026-12-26 10:00:00"):
            self.assertEqual(history.save_read_prices({1: {day(0): 70.0}, 2: {day(0): 85.0}}), 2)
        with at("2026-12-26 10:10:00"):
            self.assertEqual(history.save_read_prices({1: {day(0): 70.0}, 2: {day(0): 85.0}}), 0)
        with at("2026-12-26 10:20:00"):
            self.assertEqual(history.save_read_prices({1: {day(0): 70.0}, 2: {day(0): 88.0}}), 1)
        self.assertEqual(history.my_current_prices(day(0), day(0), adults=1)["prix"].tolist(), [70.0])
        self.assertEqual(history.my_current_prices(day(0), day(0), adults=2)["prix"].tolist(), [85.0, 88.0])

        # Same second as a sent price (wubook): wubook-lu must not overwrite it.
        with at("2026-12-26 11:00:00"):
            history.save_my_nights(self.my_nights(prix=[80, 90]))
            self.assertEqual(history.save_read_prices({2: {day(0): 99.0}}), 0)
        sent = history.my_prices(day(0), day(0))
        self.assertEqual(sent["prix"].tolist(), [80.0])
        self.assertEqual(sent["source"].tolist(), ["wubook"])
        self.assertEqual(history.my_current_prices(day(0), day(0), adults=2)["prix"].tolist(), [85.0, 88.0])

    def test_price_query_filters_sent_latest_since_and_offer(self):
        with at("2026-12-26 08:00:00"):
            history.save_competitor_price(day(0), "LaPoste", 80, "xotelo")
            history.save_competitor_price(day(0), "IbisCannes", None, "xotelo")
            history.save_my_nights(pd.DataFrame({"prix": [85], "libre": [10], "dispo": [32]}, index=[day(0)]))
        with at("2026-12-26 12:00:00"):
            history.save_competitor_price(day(0), "LaPoste", None, "xotelo")  # now sold out
            history.save_competitor_price(day(0), "IbisCannes", 90, "agoda")  # now has an offer

        self.assertEqual(
            [row["hotel"] for row in history.find_prices(since="2026-12-26 10:00:00")],
            ["IbisCannes", "LaPoste"],
        )
        self.assertEqual(len(history.find_prices(sent=True)), 1)
        self.assertEqual(len(history.find_prices(sent=False)), 4)

        # offer without latest
        self.assertEqual(len(history.find_prices(offer=True)), 3)
        self.assertEqual(len(history.find_prices(offer=False)), 2)

        # offer with latest: applied AFTER picking the latest reading
        latest_all = {row["hotel"]: row["prix"] for row in history.find_prices(latest=True, sent=False)}
        self.assertEqual(latest_all, {"IbisCannes": 90.0, "LaPoste": None})
        latest_with_offer = history.find_prices(latest=True, sent=False, offer=True)
        self.assertEqual([(r["hotel"], r["prix"]) for r in latest_with_offer], [("IbisCannes", 90.0)])
        latest_no_offer = history.find_prices(latest=True, sent=False, offer=False)
        self.assertEqual([(r["hotel"], r["prix"]) for r in latest_no_offer], [("LaPoste", None)])

    def test_add_prices_is_atomic_and_rejects_duplicates(self):
        row = {"releve_le": "2026-12-26 10:00:00", "nuit": "2027-05-12", "hotel": "LaPoste", "prix": 80.0, "source": "manuel", "adulte": 2}
        self.assertEqual(history.add_prices([row]), 1)
        other = row | {"nuit": "2027-05-13", "prix": None}
        with self.assertRaises(IntegrityError):
            history.add_prices([other, row])
        self.assertEqual(len(history.find_prices()), 1)

    def test_csv_export_keeps_the_last_price_of_each_day_and_skips_no_offers(self):
        for time, price in (
            ("2026-12-26 08:00:00", 80),
            ("2026-12-26 19:00:00", 82.5),
            ("2026-12-27 08:00:00", 85),
            ("2026-12-28 08:00:00", None),
        ):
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
            self.assertEqual(db.execute("SELECT hotel, prix FROM prixhotel").fetchall(), [("LaPoste", 80)])
        db.close()

    def test_the_interface_cannot_write(self):
        history.save_competitor_price(day(3), "LaPoste", 80, "xotelo")
        with database.open_to_read() as connection:
            with self.assertRaisesRegex(OperationalError, "readonly"):
                connection.execute(text("DELETE FROM prixhotel"))

    def test_latest_prices_by_adults_keeps_last_reading_and_merges_competitors_for_two_adults(self):
        with at("2026-12-26 08:00:00"):
            history.save_prices_by_adults(day(0), [("Aroma", 1, 70), ("LaPoste", 1, 65), ("Aroma", 2, 85), ("LaPoste", 3, 120)])
            history.save_competitor_price(day(0), "LaPoste", 75, "agoda")
        with at("2026-12-26 12:00:00"):
            history.save_prices_by_adults(day(0), [("Aroma", 1, 72), ("LaPoste", 1, None)])
            history.save_competitor_price(day(0), "LaPoste", 78, "xotelo")

        one = history.latest_prices(day(0), day(2), adults=1, sent=False).set_index("hotel")
        self.assertEqual(one.loc["Aroma", "prix"], 72)
        self.assertEqual(one.loc["Aroma", "releve_le"], pd.Timestamp("2026-12-26 12:00:00"))
        self.assertTrue(pd.isna(one.loc["LaPoste", "prix"]))
        self.assertEqual(one.loc["LaPoste", "source"], "xotelo")

        two = history.latest_prices(day(0), day(2), adults=2, sent=False).set_index("hotel")
        self.assertEqual(set(two.index), {"Aroma", "LaPoste"})
        self.assertEqual((two.loc["Aroma", "prix"], two.loc["LaPoste", "prix"]), (85, 78))
        self.assertEqual(two.loc["LaPoste", "source"], "xotelo")

        three = history.latest_prices(day(0), day(2), adults=3, sent=False).set_index("hotel")
        self.assertEqual(list(three.index), ["LaPoste"])
        self.assertEqual(three.loc["LaPoste", "prix"], 120)
        self.assertTrue(history.latest_prices(day(0), day(2), adults=4, sent=False).empty)

    def test_next_night_by_adults_picks_unseen_nearest_then_oldest(self):
        self.assertEqual(history.next_night_by_adults(3), day(0))
        with at("2026-12-26 09:30:00"):
            history.save_read_prices({1: {day(0): 70.0}, 3: {day(0): 120.0}})  # wubook-lu does not count as public reading
        self.assertEqual(history.next_night_by_adults(3), day(0))
        with at("2026-12-26 10:00:00"):
            history.save_prices_by_adults(day(0), [("Aroma", 1, None)])  # no offer still counts as read
        self.assertEqual(history.next_night_by_adults(3), day(1))
        with at("2026-12-26 09:00:00"):
            history.save_prices_by_adults(day(1), [("Aroma", 1, 71)])
        with at("2026-12-26 11:00:00"):
            history.save_prices_by_adults(day(2), [("Aroma", 1, 72)])
        self.assertEqual(history.next_night_by_adults(3), day(1))  # oldest reading

    def test_summary_counts_all_prices_and_export_stays_competitors_two_adults(self):
        history.save_prices_by_adults(day(0), [("Aroma", 1, 70), ("LaPoste", 3, 110)])
        self.assertEqual(history.summary()["count"], 2)
        self.assertEqual(history.summary()["hotels"], ["LaPoste"])
        self.assertEqual(history.export_csv(), "concurrent;date_sejour;prix;date_releve;source\r\n")

    def test_same_second_keeps_different_sources_and_replaces_same_source(self):
        with at("2026-12-26 10:00:00"):
            history.save_my_nights(pd.DataFrame({"prix": [80], "libre": [20], "dispo": [32]}, index=[day(0)]))
            self.assertEqual(history.save_competitor_price(day(0), "Aroma", 88, "xotelo"), 1)
            self.assertEqual(history.save_competitor_price(day(0), "Aroma", 73.4, "booking"), 1)
            self.assertEqual(history.save_competitor_price(day(0), "Aroma", 75.5, "booking"), 1)
        rows = history.find_prices(first=day(0), last=day(0), hotel="Aroma", adults=2)
        by_source = {row["source"]: row["prix"] for row in rows}
        self.assertEqual(by_source, {"wubook": 80.0, "xotelo": 88.0, "booking": 75.5})
        self.assertEqual(len(rows), 3)

    def test_booking_prices_are_separate_and_ignored_by_next_night_by_adults(self):
        with at("2026-12-26 08:00:00"):
            history.save_my_nights(self.my_nights())
        with at("2026-12-26 09:00:00"):
            history.save_read_prices({2: {day(0): 82.5}})
            history.save_competitor_price(day(0), "Aroma", 73.4, "booking", adults=2)
            history.save_competitor_price(day(0), "Aroma", 65.2, "booking", adults=1)
            history.save_competitor_price(day(0), "Aroma", 88, "xotelo", adults=2)
            history.save_competitor_price(day(0), "LaPoste", 72, "xotelo", adults=2)

        booking_2 = history.my_booking_prices(day(0), day(0), adults=2)
        self.assertEqual(booking_2["prix"].tolist(), [73.4])
        self.assertEqual(booking_2["source"].tolist(), ["booking"])
        self.assertEqual(history.my_booking_prices(day(0), day(0), adults=1)["prix"].tolist(), [65.2])
        self.assertEqual(history.my_prices(day(0), day(0))["prix"].tolist(), [80.0])
        self.assertEqual(history.my_current_prices(day(0), day(0), adults=2)["prix"].tolist(), [82.5])
        self.assertEqual(history.competitor_prices(day(0), day(0))["hotel"].tolist(), ["LaPoste"])
        # Un relevé Booking pour 1 adulte ne compte pas comme un relevé concurrent de cette nuit.
        self.assertEqual(history.next_night_by_adults(3), day(0))


class RecordingTests(unittest.TestCase):
    """What the scheduler records on its own."""

    def setUp(self):
        self.folder = Path(self.enterContext(data_folder()))
        self.enterContext(use_hotels(LaPoste="g1-d1", IbisCannes="g1-d2", IbisMouans="g1-d3", Casabella="g1-d4"))

    def test_each_price_is_recorded_with_its_source(self):
        def fetch(hotel, tr_key, night):
            return {"g1-d1": (75, "xotelo"), "g1-d2": (0, None)}.get(tr_key, (95, "agoda"))

        with patch.object(veille_competitive, "fetch_price", fetch):
            scheduler.find_price_today()
        found = history.competitor_prices(day(0), day(0))
        self.assertEqual(
            sorted(found[["hotel", "prix", "source"]].values.tolist()),
            [["Casabella", 95, "agoda"], ["IbisMouans", 95, "agoda"], ["LaPoste", 75, "xotelo"]],
        )

    def test_a_broken_history_stops_the_reading_job(self):
        history.db_path().write_bytes(b"ceci n'est pas une base SQLite" * 100)
        with patch.object(veille_competitive, "fetch_price", return_value=(75, "xotelo")):
            with captured_logs() as logs:
                scheduler.find_price_today()
        self.assertTrue([line for line in logs if "FAILED" in line], logs)


class CheapestTests(unittest.TestCase):
    def frame(self, rows):
        return pd.DataFrame(rows, columns=["releve_le", "nuit", "hotel", "prix", "source", "adulte"])

    def test_cheapest_keeps_order_and_raw_api_readings(self):
        rows = self.frame([
            (pd.Timestamp("2027-01-01 10:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 90.0, "xotelo", 2),
            (pd.Timestamp("2027-01-01 11:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 80.0, "agoda", 2),
            (pd.Timestamp("2027-01-01 12:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 95.0, "xotelo", 2),
            (pd.Timestamp("2027-01-01 12:00:00"), pd.Timestamp("2027-02-01"), "Casabella", 70.0, "xotelo", 2),
            (pd.Timestamp("2027-01-01 12:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 60.0, "xotelo", 3),
        ])
        found = history.cheapest(rows)
        self.assertEqual(found["releve_le"].tolist(), rows["releve_le"].tolist())
        self.assertEqual(found["prix"].tolist(), [90.0, 80.0, 80.0, 70.0, 60.0])
        self.assertEqual(found["source"].tolist(), ["xotelo", "agoda", "agoda", "xotelo", "xotelo"])
        risen = history.cheapest(self.frame([
            (pd.Timestamp("2027-01-01 10:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 80.0, "xotelo", 2),
            (pd.Timestamp("2027-01-01 11:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 100.0, "xotelo", 2),
        ]))
        self.assertEqual(risen["prix"].tolist(), [80.0, 100.0])
        old = history.cheapest(self.frame([
            (pd.Timestamp("2027-01-01 10:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 70.0, "agoda", 2),
            (pd.Timestamp("2027-01-02 10:00:01"), pd.Timestamp("2027-02-01"), "LaPoste", 90.0, "xotelo", 2),
        ]))
        self.assertEqual(old["prix"].tolist(), [70.0, 90.0])
        edge = history.cheapest(self.frame([
            (pd.Timestamp("2027-01-01 10:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 70.0, "agoda", 2),
            (pd.Timestamp("2027-01-02 10:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 90.0, "xotelo", 2),
        ]))
        self.assertEqual(edge["prix"].tolist(), [70.0, 70.0])
        none = history.cheapest(self.frame([
            (pd.Timestamp("2027-01-01 10:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 80.0, "agoda", 2),
            (pd.Timestamp("2027-01-01 11:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", None, "xotelo", 2),
        ]))
        self.assertEqual(none["prix"].tolist()[1], 80.0)
        both = history.cheapest(self.frame([
            (pd.Timestamp("2027-01-01 10:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", None, "agoda", 2),
            (pd.Timestamp("2027-01-01 11:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", None, "xotelo", 2),
        ]))
        self.assertTrue(both["prix"].isna().all())
        self.assertEqual(both["source"].tolist(), ["agoda", "xotelo"])
        # Le même site n'a plus de chambre : son ancien prix ne compte plus, même récent.
        full = history.cheapest(self.frame([
            (pd.Timestamp("2027-01-01 10:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", 80.0, "xotelo", 2),
            (pd.Timestamp("2027-01-01 10:30:00"), pd.Timestamp("2027-02-01"), "LaPoste", 85.0, "agoda", 2),
            (pd.Timestamp("2027-01-01 11:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", None, "xotelo", 2),
            (pd.Timestamp("2027-01-03 11:00:00"), pd.Timestamp("2027-02-01"), "LaPoste", None, "xotelo", 2),
        ]))
        self.assertEqual(full["prix"].tolist()[:3], [80.0, 80.0, 85.0])
        self.assertTrue(pd.isna(full["prix"].iloc[3]))
        # « sheet » avait été lu sur Xotelo : il ne masque pas un prix Xotelo plus récent, mais compte face à un autre site.
        copied = history.cheapest(self.frame([
            (pd.Timestamp("2027-01-01 10:00:00"), pd.Timestamp("2027-03-15"), "IbisCannes", 88.0, "sheet", 2),
            (pd.Timestamp("2027-01-01 10:30:00"), pd.Timestamp("2027-03-15"), "IbisCannes", 90.0, "direct", 2),
            (pd.Timestamp("2027-01-01 11:00:00"), pd.Timestamp("2027-03-15"), "IbisCannes", 235.0, "xotelo", 2),
            (pd.Timestamp("2027-01-02 10:45:00"), pd.Timestamp("2027-03-15"), "IbisCannes", None, "xotelo", 2),
        ]))
        self.assertEqual(copied["prix"].tolist()[:3], [88.0, 88.0, 90.0])
        self.assertEqual(copied["source"].tolist()[:3], ["sheet", "sheet", "direct"])
        self.assertTrue(pd.isna(copied["prix"].iloc[3]))
        self.assertTrue(history.cheapest(rows.iloc[0:0]).empty)

    def test_public_prices_apply_cheapest_and_find_prices_stay_raw(self):
        self.enterContext(data_folder())
        with at("2026-12-26 10:00:00"):
            history.save_competitor_price("2027-05-12", "LaPoste", 90, "xotelo")
        with at("2026-12-26 11:00:00"):
            history.save_competitor_price("2027-05-12", "LaPoste", 80, "agoda")
        public = history.competitor_prices("2027-05-12", "2027-05-12", "LaPoste")
        self.assertEqual(public["prix"].tolist(), [90.0, 80.0])
        raw = history.find_prices(hotel="LaPoste", sent=False)
        self.assertEqual([row["prix"] for row in raw], [90.0, 80.0])
        self.assertEqual([row["source"] for row in raw], ["xotelo", "agoda"])


if __name__ == "__main__":
    unittest.main()
