"""Tests du chargement des nuits et des chambres hors vente lues dans le PMS."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(Path(__file__).parent)]

from fakes import captured_logs, change_settings, data_folder, fill_night_state
from hotelrates import database, nights, pms


class NightsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        database.fill_database()
        change_settings(jours_vente=4)
        self.nuits = nights.calendar(4)

    def test_dispo_defaults_to_hotel_rooms_when_nothing_known(self):
        loaded = nights.load_nights()
        self.assertEqual(loaded["dispo"].tolist(), [32.0, 32.0, 32.0, 32.0])
        self.assertTrue(loaded["libre"].isna().all())

    def test_closed_rooms_subtracted_from_hotel_rooms(self):
        libres = pd.Series(21.0, index=self.nuits)
        fermees = pd.Series(7.0, index=self.nuits)
        loaded = nights.load_nights(libres, fermees)
        self.assertEqual(loaded["libre"].tolist(), [21.0] * 4)
        self.assertEqual(loaded["dispo"].tolist(), [25.0] * 4)

    def test_missing_closed_rooms_uses_last_known_dispo_then_setting(self):
        fill_night_state([self.nuits[0]], libre=20, dispo=25)
        fill_night_state([self.nuits[1]], libre=20, dispo=28)

        loaded_none = nights.load_nights(fermees=None)
        self.assertEqual(loaded_none["dispo"].tolist(), [25.0, 28.0, 32.0, 32.0])

        fermees = pd.Series([2.0, float("nan"), float("nan"), 4.0], index=self.nuits)
        loaded_partial = nights.load_nights(pd.Series(10.0, index=self.nuits), fermees)
        self.assertEqual(loaded_partial["dispo"].tolist(), [30.0, 28.0, 32.0, 28.0])

    def test_dispo_never_below_libre_and_never_above_setting(self):
        fill_night_state([self.nuits[3]], libre=20, dispo=40)
        libres = pd.Series([26.0, 20.0, float("nan"), 20.0], index=self.nuits)
        fermees = pd.Series([10.0, -5.0, 40.0, float("nan")], index=self.nuits)
        loaded = nights.load_nights(libres, fermees)
        self.assertEqual(loaded["dispo"].tolist(), [26.0, 32.0, 0.0, 32.0])

    def test_read_closed_rooms_unconfigured_and_network_error(self):
        closed = nights.read_closed_rooms()
        self.assertEqual(closed.tolist(), [0.0] * 4)
        self.assertTrue(closed.index.equals(self.nuits))

        url = "https://pms.secret-host.example/api/v1"
        key = "cle-secrete-pms"
        error = requests.ConnectionError(f"échec sur {url} avec {key}")
        with (
            patch.dict(os.environ, PMS_URL=url, PMS_API_KEY=key),
            patch.object(pms, "closed_rooms", side_effect=error),
            captured_logs() as logs,
        ):
            result = nights.read_closed_rooms()

        self.assertIsNone(result)
        self.assertTrue(any("WARNING" in line and "ConnectionError" in line for line in logs), logs)
        for line in logs:
            self.assertNotIn("pms.secret-host.example", line)
            self.assertNotIn(key, line)


if __name__ == "__main__":
    unittest.main()
