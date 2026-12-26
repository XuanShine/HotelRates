"""Prices must reach WuBook on the right night, within limits, and only when they change."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import FakeWubook, captured_logs, night
from hotelrates import wubook_api
from hotelrates.internetPrice import upload_prices_df

ROOM = wubook_api.room_to_code["2C"]


def feuille2(prices):
    """Feuille2 from {days from today: price}."""
    today = pd.Timestamp.now().normalize()
    index = [today + pd.Timedelta(days=offset) for offset in prices]
    return pd.DataFrame({"2C": prices.values(), "2B": 999}, index=index)


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.wubook = FakeWubook()
        self.enterContext(self.wubook)

    def in_wubook(self):
        return {day: price for (room, day), price in self.wubook.prices.items()}

    def test_each_price_stays_on_its_night(self):
        # Yesterday is over, night 2 is missing and night 3 has no price.
        upload_prices_df(feuille2({-1: 70, 0: 80, 1: 81, 3: np.nan, 4: 84.126}))
        self.assertEqual(self.in_wubook(), {night(0): 80, night(1): 81, night(4): 84.13})
        self.assertEqual({room for room, _ in self.wubook.prices}, {ROOM})

    def test_prices_are_kept_within_the_limits(self):
        with captured_logs() as logs:
            upload_prices_df(feuille2({0: 3245, 1: 12, 2: 80}))
        self.assertEqual(self.in_wubook(), {night(0): 600, night(1): 45, night(2): 80})
        self.assertTrue(any("maximum (600 €)" in line and night(0) in line for line in logs))

    def test_only_changes_are_sent(self):
        year = {offset: 80 + offset % 7 for offset in range(330)}
        upload_prices_df(feuille2(year))
        self.assertEqual([len(prices) for _, _, prices in self.wubook.updates], [330])

        self.wubook.updates.clear()
        upload_prices_df(feuille2(year))
        self.assertEqual(self.wubook.updates, [])

        upload_prices_df(feuille2(year | {10: 99, 12: 98, 200: 97}))
        self.assertEqual(self.wubook.updates, [
            (ROOM, night(10), [99, year[11], 98]),
            (ROOM, night(200), [97]),
        ])

    def test_refusals_are_errors(self):
        self.wubook.refusals = {"update_plan_prices": [-10, "Too many requests"]}
        with self.assertRaisesRegex(wubook_api.WubookError, "Too many requests"):
            upload_prices_df(feuille2({0: 80}))
        self.assertEqual(self.in_wubook(), {})

    def test_a_missing_or_wrong_token_is_an_error(self):
        for token, message in ((None, "WUBOOK_TOKEN is not set"), ("", "WUBOOK_TOKEN is not set"), ("old", "Wrong token")):
            with patch.object(wubook_api, "token", token):
                with self.assertRaisesRegex(wubook_api.WubookError, message):
                    upload_prices_df(feuille2({0: 80}))
        self.assertEqual(self.in_wubook(), {})

    def test_everything_is_sent_when_current_prices_are_unknown(self):
        upload_prices_df(feuille2({0: 80, 1: 81}))
        self.wubook.updates.clear()
        self.wubook.refusals = {"fetch_plan_prices": [-21, "nope"]}
        upload_prices_df(feuille2({0: 80, 1: 81}))
        self.assertEqual(self.wubook.updates, [(ROOM, night(0), [80, 81])])

    def test_an_empty_sheet_sends_nothing(self):
        for prices in ({}, {-1: 80}, {0: np.nan}):
            with self.assertRaises(ValueError):
                upload_prices_df(feuille2(prices))
        with self.assertRaises(ValueError):
            upload_prices_df(feuille2({0: 80}).rename(columns={"2C": "autre"}))
        self.assertEqual(self.wubook.updates, [])


class ChangedRunsTests(unittest.TestCase):
    def test_distant_changes_and_unknown_nights_split_the_calls(self):
        current = [1] * 20
        wanted = [2] + [1] * 6 + [2] + [1] * 7 + [2, 2, None, 2, 1]
        self.assertEqual(
            wubook_api._changed_runs(current, wanted),
            [(0, wanted[0:8]), (15, [2, 2]), (18, [2])],
        )


if __name__ == "__main__":
    unittest.main()
