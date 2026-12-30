"""Preview shows what would be sent, without sending or changing the original database."""
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

import pandas as pd

from fakes import COMPETITORS, FakeWubook, change_settings, data_folder, fill_readings, night
from hotelrates import database, history, prevision, preview
from hotelrates.nights import calendar
from hotelrates.wubook_api import SOLD_ROOM


def preview_dirs():
    return set(Path(tempfile.gettempdir()).glob("hotelrates-preview-*"))


class PreviewTests(unittest.TestCase):
    def test_nothing_is_sent_and_the_original_database_is_unchanged(self):
        with data_folder() as folder, FakeWubook(free_rooms=32) as wubook:
            database.fill_database()
            change_settings(jours_vente=105)
            nights = calendar(105)
            fill_readings([nights[100], nights[103], nights[104]], COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
            history.save_competitor_price(nights[104], "IbisCannes", 4545, "xotelo")
            wubook.prices[SOLD_ROOM, night(100)] = 80.0
            wubook.prices[SOLD_ROOM, night(101)] = 0.0
            wubook.prices[SOLD_ROOM, night(102)] = 82.5
            wubook.prices[SOLD_ROOM, night(103)] = 90.0
            before = history.db_path().read_bytes()
            leftover = preview_dirs()
            changes, summary = preview.compute()
            self.assertEqual(wubook.updates, [])
            self.assertEqual(history.db_path().read_bytes(), before)
            self.assertEqual(os.environ.get("DATA_DIR"), folder)
            self.assertEqual(preview_dirs(), leftover)
            self.assertEqual(summary, {
                "calculees": 5, "inchangees": 1, "hausse": 1, "baisse": 1, "sans_prix": 100,
                "sans_prix_en_place": 2, "ecart_median": 5.0, "ecart_maximal": 7.5,
            })
            first = changes.loc[changes["nuit"] == nights[100]].iloc[0]
            self.assertEqual((first["en_place"], first["calcule"], first["ecart"]), (80.0, 82.5, 2.5))

    def test_preview_uses_applied_strategy(self):
        with data_folder(), FakeWubook(free_rooms=20) as wubook:
            database.fill_database()
            change_settings(jours_vente=5, strategie="prevision")
            nights = calendar(5)
            fill_readings(nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
            wubook.prices[SOLD_ROOM, night(0)] = 80.0
            fake_base = pd.DataFrame(
                {"base": [105.0, float("nan"), float("nan"), float("nan"), float("nan")], "raison": ["ok"] * 5},
                index=nights,
            )
            with patch.object(prevision, "base_prices", return_value=fake_base):
                changes, summary = preview.compute()
            self.assertEqual(wubook.updates, [])
            self.assertEqual(summary["calculees"], 1)
            self.assertEqual(summary["sans_prix"], 4)
            row = changes.iloc[0]
            self.assertEqual((row["nuit"], row["en_place"], row["calcule"], row["ecart"]), (nights[0], 80.0, 105.0, 25.0))
            unknown = changes.loc[changes["nuit"] == nights[101]].iloc[0]
            self.assertEqual((unknown["en_place"], unknown["calcule"], unknown["ecart"]), (None, 82.5, None))

    def test_an_error_restores_data_dir_and_removes_the_copy(self):
        with data_folder() as folder, FakeWubook():
            database.fill_database()
            leftover = preview_dirs()
            with patch.object(preview.nights, "load_nights", side_effect=RuntimeError("calcul")):
                with self.assertRaisesRegex(RuntimeError, "calcul"):
                    preview.compute()
            self.assertEqual(os.environ.get("DATA_DIR"), folder)
            self.assertEqual(preview_dirs(), leftover)

    def test_an_original_database_without_jours_vente_still_computes(self):
        with data_folder() as folder, FakeWubook(free_rooms=32) as wubook:
            database.fill_database()
            change_settings(jours_vente=105)
            nights = calendar(105)
            fill_readings([nights[100], nights[103], nights[104]], COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
            history.save_competitor_price(nights[104], "IbisCannes", 4545, "xotelo")
            wubook.prices[SOLD_ROOM, night(100)] = 80.0
            with closing(sqlite3.connect(history.db_path())) as db:
                db.execute(
                    "CREATE TABLE reglages_old AS SELECT id, jours_suivis, minutes_releve, minutes_prix_manquant, "
                    "minutes_adultes, heure_ce_soir, minutes_calcul, prix_min, prix_max FROM reglages"
                )
                db.execute("DROP TABLE reglages")
                db.execute("ALTER TABLE reglages_old RENAME TO reglages")
                db.commit()
            before = history.db_path().read_bytes()
            leftover = preview_dirs()
            changes, summary = preview.compute()
            self.assertEqual(wubook.updates, [])
            self.assertEqual(history.db_path().read_bytes(), before)
            self.assertEqual(os.environ.get("DATA_DIR"), folder)
            self.assertEqual(preview_dirs(), leftover)
            self.assertEqual(summary["calculees"], 5)
            first = changes.loc[changes["nuit"] == nights[100]].iloc[0]
            self.assertEqual((first["en_place"], first["calcule"], first["ecart"]), (80.0, 82.5, 2.5))

    def test_preview_uses_applied_strategy(self):
        with data_folder(), FakeWubook(free_rooms=20) as wubook:
            database.fill_database()
            change_settings(jours_vente=5, strategie="prevision")
            nights = calendar(5)
            fill_readings(nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
            wubook.prices[SOLD_ROOM, night(0)] = 80.0
            fake_base = pd.DataFrame(
                {"base": [105.0, float("nan"), float("nan"), float("nan"), float("nan")], "raison": ["ok"] * 5},
                index=nights,
            )
            with patch.object(prevision, "base_prices", return_value=fake_base):
                changes, summary = preview.compute()
            self.assertEqual(wubook.updates, [])
            self.assertEqual(summary["calculees"], 1)
            self.assertEqual(summary["sans_prix"], 4)
            row = changes.iloc[0]
            self.assertEqual((row["nuit"], row["en_place"], row["calcule"], row["ecart"]), (nights[0], 80.0, 105.0, 25.0))


if __name__ == "__main__":
    unittest.main()
