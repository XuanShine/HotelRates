"""One wrong cell must not produce an absurd price or stop the other nights."""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, captured_logs, data_folder
from hotelrates import price

PREVIOUS = 77.0
# 7 competitors from 60 to 120 €, empty hotel more than 90 nights ahead: gap -10.
EXPECTED = 82.5


def nights_frame(nights=4, offset=100):
    first = pd.Timestamp.now().normalize() + pd.Timedelta(days=offset)
    index = pd.date_range(first, periods=nights)
    return pd.DataFrame({"maj": "", "libre": 32.0, "dispo": 32.0}, index=index)


def readings_for(index, prices=None, missing=()):
    rows = []
    prices = prices or {hotel: 60 + 10 * rank for rank, hotel in enumerate(COMPETITORS)}
    now = pd.Timestamp.now()
    for nuit in index:
        for hotel, value in prices.items():
            if (nuit, hotel) in missing:
                continue
            rows.append({
                "releve_le": now, "nuit": nuit, "hotel": hotel, "prix": value, "source": "xotelo", "adulte": 2,
            })
    return pd.DataFrame(rows)


def market(index, **kwargs):
    return price.prix_concurrents(readings_for(index, **kwargs), index)


def computed(nuits, concurrents=None):
    concurrents = market(nuits.index) if concurrents is None else concurrents
    return price.calcul_prix(nuits, concurrents)["prix"]


class CompetitorMarketTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())

    def test_festival_outlier_is_ignored(self):
        index = nights_frame().index
        for wrong in (4545, 990, 590, 1, 0, -90):
            prices = {hotel: 60 + 10 * rank for rank, hotel in enumerate(COMPETITORS)}
            rows = readings_for(index, prices)
            rows.loc[rows["nuit"].isin(index[1:3]) & (rows["hotel"] == "IbisCannes"), "prix"] = wrong
            with captured_logs() as logs:
                found = price.prix_concurrents(rows, index)
            self.assertEqual(computed(nights_frame(), found).tolist(), [EXPECTED] * 4, wrong)
            self.assertTrue(any("IbisCannes" in line for line in logs), logs)

    def test_real_price_spread_is_kept(self):
        index = nights_frame().index
        prices = {hotel: 60 + 10 * rank for rank, hotel in enumerate(COMPETITORS)}
        prices["Bellaudiere"] = 300
        with captured_logs() as logs:
            price.prix_concurrents(readings_for(index, prices), index)
        self.assertEqual(logs, [])

    def test_fourteen_days_keeps_then_drops_a_price_after_no_offer(self):
        index = nights_frame(1).index
        now = pd.Timestamp("2026-12-27 12:00:00")
        rows = []
        for rank, hotel in enumerate(COMPETITORS):
            rows.append({"releve_le": now - pd.Timedelta(days=14), "nuit": index[0], "hotel": hotel, "prix": 60 + 10 * rank, "source": "xotelo", "adulte": 2})
            rows.append({"releve_le": now, "nuit": index[0], "hotel": hotel, "prix": None, "source": "xotelo", "adulte": 2})
        kept = price.prix_concurrents(pd.DataFrame(rows), index, maintenant=now)
        self.assertEqual(kept.loc[index[0]].tolist(), [60, 70, 80, 90, 100, 110, 120])
        rows[0]["releve_le"] = now - pd.Timedelta(days=14, seconds=1)
        dropped = price.prix_concurrents(pd.DataFrame(rows), index, maintenant=now)
        self.assertTrue(pd.isna(dropped.loc[index[0], COMPETITORS[0]]))
        self.assertEqual(dropped.loc[index[0], COMPETITORS[1:]].tolist(), [70, 80, 90, 100, 110, 120])

    def test_a_hole_of_three_nights_is_filled_and_four_is_not(self):
        index = nights_frame(6).index
        prices = {hotel: 60 + 10 * rank for rank, hotel in enumerate(COMPETITORS)}
        rows = readings_for(index, prices)
        hole3 = rows[~((rows["nuit"].isin(index[1:4])) & (rows["hotel"] == "LaPoste"))]
        found = price.prix_concurrents(hole3, index)
        self.assertEqual(found.loc[index[1:4], "LaPoste"].tolist(), [60, 60, 60])
        hole4 = rows[~((rows["nuit"].isin(index[1:5])) & (rows["hotel"] == "LaPoste"))]
        found = price.prix_concurrents(hole4, index)
        self.assertTrue(found.loc[index[1:5], "LaPoste"].isna().all())

    def test_a_hole_at_the_start_takes_the_next_price(self):
        index = nights_frame(4).index
        prices = {hotel: 60 + 10 * rank for rank, hotel in enumerate(COMPETITORS)}
        rows = readings_for(index, prices)
        rows = rows[~((rows["nuit"].isin(index[:2])) & (rows["hotel"] == "LaPoste"))]
        found = price.prix_concurrents(rows, index)
        self.assertEqual(found.loc[index[:2], "LaPoste"].tolist(), [60, 60])

    def test_an_outlier_followed_by_a_hole_is_filled_from_the_neighbour(self):
        index = nights_frame(4).index
        prices = {hotel: 60 + 10 * rank for rank, hotel in enumerate(COMPETITORS)}
        rows = readings_for(index, prices)
        rows.loc[(rows["nuit"] == index[1]) & (rows["hotel"] == "IbisCannes"), "prix"] = 4545
        rows = rows[~((rows["nuit"] == index[2]) & (rows["hotel"] == "IbisCannes"))]
        with captured_logs():
            found = price.prix_concurrents(rows, index)
        self.assertEqual(found.loc[index[1:3], "IbisCannes"].tolist(), [100, 100])

    def test_fewer_than_three_prices_leave_the_night_empty(self):
        index = nights_frame(1).index
        prices = {hotel: 60 + 10 * rank for rank, hotel in enumerate(COMPETITORS[:2])}
        found = price.prix_concurrents(readings_for(index, prices), index)
        self.assertTrue(found.loc[index[0]].isna().all())

    def test_two_competitors_need_two_prices(self):
        from unittest.mock import patch
        index = nights_frame(1).index
        with patch.object(price, "competitors", lambda: COMPETITORS[:2]):
            prices = {hotel: 60 + 10 * rank for rank, hotel in enumerate(COMPETITORS[:2])}
            found = price.prix_concurrents(readings_for(index, prices), index)
            self.assertEqual(found.loc[index[0], COMPETITORS[:2]].tolist(), [60, 70])
            found = price.prix_concurrents(readings_for(index, {COMPETITORS[0]: 60}), index)
            self.assertTrue(found.loc[index[0]].isna().all())

    def test_no_competitor_price_keeps_the_previous_price(self):
        nuits = nights_frame()
        empty = pd.DataFrame(np.nan, index=nuits.index, columns=COMPETITORS)
        self.assertTrue(computed(nuits, empty).isna().all())


class OccupancyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())

    def test_unknown_occupancy_keeps_the_previous_price(self):
        nuits = nights_frame()
        nuits.iloc[0, nuits.columns.get_loc("dispo")] = np.nan
        nuits.iloc[1, nuits.columns.get_loc("libre")] = np.nan
        with captured_logs() as logs:
            found = computed(nuits)
        self.assertTrue(found.iloc[:2].isna().all())
        self.assertEqual(found.iloc[2:].tolist(), [EXPECTED, EXPECTED])
        self.assertIn(f"{nuits.index[0]:%d/%m/%Y}, {nuits.index[1]:%d/%m/%Y}", logs[0])


class MajTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())

    def price_for(self, maj):
        nuits = nights_frame(2)
        nuits["maj"] = ["", maj]
        first, second = computed(nuits)
        self.assertEqual(first, EXPECTED)
        return second

    def test_documented_forms(self):
        for maj, expected in {
            " ": EXPECTED, 0: EXPECTED, 10: 90.75, "-20": 66.0, "[100, 140]": 115.0,
            "non": np.nan, " Non ": np.nan,
        }.items():
            with captured_logs() as logs:
                value = self.price_for(maj)
                if pd.isna(expected):
                    self.assertTrue(pd.isna(value), maj)
                else:
                    self.assertEqual(value, expected, maj)
            self.assertEqual(logs, [], maj)

    def test_unreadable_forms_keep_the_price_and_warn(self):
        for maj in ("[50; 100]", "[50, 100", "[]", '["50"]', "10 %", "oui"):
            with captured_logs() as logs:
                self.assertTrue(pd.isna(self.price_for(maj)), maj)
            self.assertEqual(len(logs), 1, maj)

    def test_price_stays_between_the_limits(self):
        self.assertEqual(self.price_for("[900, 950]"), 600)
        self.assertEqual(self.price_for("[10, 20]"), 45)


if __name__ == "__main__":
    unittest.main()
