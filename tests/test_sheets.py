"""Values must land on their own date, whatever happened to the rows of the Sheet."""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import FakeWorksheet, captured_logs, night, use_worksheets
from hotelrates.adapters import sheets

HEADER = ["  ", "Evenement", "Dispo", "Libre"]


def day(offset):
    return pd.Timestamp.now().normalize() + pd.Timedelta(days=offset)


class LoadTests(unittest.TestCase):
    def test_rows_with_only_a_date_are_kept(self):
        ws = FakeWorksheet("Feuille1", [HEADER, [night(0), "", 32, 5], [night(1)], [night(2), "", 32, 7]])
        with use_worksheets(ws):
            df = sheets.load_df("key")
        self.assertEqual(list(df.index), [day(0), day(1), day(2)])
        self.assertTrue(np.isnan(df["Libre"].iloc[1]))

    def test_blank_undated_and_duplicate_rows_are_dropped(self):
        ws = FakeWorksheet("Feuille1", [
            HEADER, [night(1), "", 32, 1], [night(0), "", 32, 0], ["", "", "", ""],
            ["total", "", 64, 9], [night(1), "", 32, 9],
        ])
        with use_worksheets(ws), captured_logs() as logs:
            df = sheets.load_df("key")
        self.assertEqual(df["Libre"].to_dict(), {day(0): 0, day(1): 1})
        self.assertIn("1 ligne(s) remplie(s) sans date", logs[0])
        self.assertIn(night(1), logs[1])


class ExportValuesTests(unittest.TestCase):
    def test_a_blank_or_moved_row_does_not_shift_the_values(self):
        ws = FakeWorksheet("Feuille1", [
            HEADER, [night(0), "", 32, 1], [], ["note"], [night(2), "Festival"], [night(1), "", 32, 1],
        ])
        df = pd.DataFrame({"Libre": [10, 11, 12]}, index=[day(0), day(1), day(2)])
        with use_worksheets(ws):
            sheets.export_values("key", df)
        self.assertEqual(ws.column("Libre"), {night(0): 10, "note": "", night(2): 12, night(1): 11})
        self.assertEqual(ws.column("Evenement")[night(2)], "Festival")

    def test_nan_and_unchanged_values_are_not_written(self):
        ws = FakeWorksheet("Feuille1", [HEADER] + [[night(i), "", 32, 5] for i in range(3)])
        df = pd.DataFrame({"Libre": [np.nan, 5.0, 6.0]}, index=[day(0), day(1), day(2)])
        with use_worksheets(ws):
            sheets.export_values("key", df)
        self.assertEqual(ws.written, [(4, 4)])
        self.assertEqual(list(ws.column("Libre").values()), [5, 5, 6])

    def test_unknown_date_or_column_is_reported(self):
        ws = FakeWorksheet("Feuille1", [HEADER, [night(0), "", 32, 5]])
        df = pd.DataFrame({"Libre": [6, 7], "Aroma": [80, 81]}, index=[day(0), day(9)])
        with use_worksheets(ws), captured_logs() as logs:
            sheets.export_values("key", df)
        self.assertEqual(ws.written, [(2, 4)])
        self.assertIn(night(9), logs[0])
        self.assertIn("Aroma", logs[1])


class RemovePastRowsTests(unittest.TestCase):
    def test_only_past_nights_go_and_the_sheet_keeps_its_size(self):
        ws = FakeWorksheet("Feuille1", [
            HEADER, [night(-2), "", 32, 1], [night(-1), "", 32, 2], [night(0), "Marché", 32, 3],
            [night(1)], ["note"], [night(2), "", 32, 4], ["", "", "", ""],
        ])
        with use_worksheets(ws):
            removed = sheets.remove_past_rows("key")
            self.assertEqual(sheets.remove_past_rows("key"), 0)
        self.assertEqual(removed, 2)
        self.assertEqual(ws.get(), [HEADER, [night(0), "Marché", 32, 3], [night(1)], ["note"], [night(2), "", 32, 4]])
        self.assertEqual(ws.row_count, 8)


if __name__ == "__main__":
    unittest.main()
