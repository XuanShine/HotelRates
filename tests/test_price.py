"""One wrong cell must not produce an absurd price or stop the other nights."""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import captured_logs
from hotelrates import price

PREVIOUS = 77.0
# 7 competitors from 60 to 120 €, empty hotel more than 90 nights ahead: gap -10.
EXPECTED = 82.5


def feuille1(nights=4):
    first = pd.Timestamp.now().normalize() + pd.Timedelta(days=100)
    df = pd.DataFrame(index=pd.date_range(first, periods=nights))
    df["maj"] = pd.Series(dtype=object)
    df["Dispo"] = df["Libre"] = 32.0
    df["Aroma"] = PREVIOUS
    for rank, hotel in enumerate(price.SHORT_NAMES):
        df[hotel] = 60 + 10 * rank
    return df


def prices(df):
    return price.calcul_price_df(df)["Aroma"].tolist()


class CompetitorTests(unittest.TestCase):
    def test_festival_outlier_is_ignored(self):
        # Seen in May 2027: Ibis Budget Cannes at 4545 € made us sell at 3245 €.
        for wrong in (4545, 990, 590, 1, 0, -90):
            df = feuille1()
            df.loc[df.index[1:3], "IbisCannes"] = wrong
            with captured_logs() as logs:
                self.assertEqual(prices(df), [EXPECTED] * 4, wrong)
            self.assertIn("IbisCannes", logs[0])

    def test_real_price_spread_is_kept(self):
        df = feuille1()
        df["Bellaudiere"] = 300  # 3.3 times the median
        with captured_logs() as logs:
            prices(df)
        self.assertEqual(logs, [])

    def test_missing_column_or_blank_cells(self):
        df = feuille1()
        df.loc[df.index[1:], price.SHORT_NAMES] = np.nan
        self.assertEqual(prices(df), [EXPECTED] * 4)
        df = feuille1().drop(columns="LaPoste")  # 70 to 120 €: 6 prices
        self.assertEqual(prices(df), [88.75] * 4)

    def test_no_competitor_price_keeps_the_previous_price(self):
        df = feuille1()
        df[price.SHORT_NAMES] = np.nan
        self.assertEqual(prices(df), [PREVIOUS] * 4)


class OccupancyTests(unittest.TestCase):
    def test_unknown_occupancy_keeps_the_previous_price(self):
        df = feuille1()
        df.iloc[0, df.columns.get_loc("Dispo")] = np.nan
        df.iloc[1, df.columns.get_loc("Libre")] = np.nan
        df.iloc[2, df.columns.get_loc("Aroma")] = np.nan
        with captured_logs() as logs:
            self.assertEqual(prices(df), [PREVIOUS, PREVIOUS, EXPECTED, EXPECTED])
        self.assertIn(f"{df.index[0]:%d/%m/%Y}, {df.index[1]:%d/%m/%Y}", logs[0])


class MajTests(unittest.TestCase):
    def price_for(self, maj):
        df = feuille1(2)
        df["maj"] = [np.nan, maj]
        first, second = prices(df)
        self.assertEqual(first, EXPECTED)  # the other night is never affected
        return second

    def test_documented_forms(self):
        for maj, expected in {
            " ": EXPECTED, 0: EXPECTED, 10: 90.75, "-20": 66.0, "[100, 140]": 115.0,
            "non": PREVIOUS, " Non ": PREVIOUS,
        }.items():
            with captured_logs() as logs:
                self.assertEqual(self.price_for(maj), expected, maj)
            self.assertEqual(logs, [], maj)

    def test_unreadable_forms_keep_the_price_and_warn(self):
        for maj in ("[50; 100]", "[50, 100", "[]", '["50"]', "10 %", "oui"):
            with captured_logs() as logs:
                self.assertEqual(self.price_for(maj), PREVIOUS, maj)
            self.assertEqual(len(logs), 1, maj)

    def test_price_stays_between_the_limits(self):
        self.assertEqual(self.price_for("[900, 950]"), price.MAX_PRICE)
        self.assertEqual(self.price_for("[10, 20]"), price.MIN_PRICE)


if __name__ == "__main__":
    unittest.main()
