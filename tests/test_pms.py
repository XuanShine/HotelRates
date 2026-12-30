"""Tests de la lecture PMS (pagination, statuts, heure de Paris, import CSV, secret)."""
import contextlib
import io
import os
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests
from loguru import logger

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(Path(__file__).parent)]

from fakes import data_folder
from hotelrates import database, pms, scheduler
from hotelrates.wubook_api import SOLD_ROOM


def _res(rid, statut="confirmee", date_creation="2026-07-01T10:00:00Z", annulee_le=None, rcode=None, sejours=None):
    return {
        "id": rid,
        "rcode": rcode,
        "statut": statut,
        "date_creation": date_creation,
        "annulee_le": annulee_le,
        "sejours": sejours if sejours is not None else [
            {"chambre": "101", "date_debut": "2026-07-10", "date_fin": "2026-07-12", "montant_centimes": 18050}
        ],
    }


TYPES_PAYLOAD = {
    "items": [
        {"id": 1, "wubook_id": int(SOLD_ROOM)},
        {"id": 2, "wubook_id": 999999},
    ]
}
ROOMS_PAYLOAD = [
    {"id": 10, "nom": "101", "type_chambre_id": 1},
    {"id": 11, "nom": "102", "type_chambre_id": 1},
    {"id": 12, "nom": "201", "type_chambre_id": 2},
]


class PmsTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(data_folder())
        database.fill_database()
        pms._last_full = None
        self.enterContext(patch.dict(os.environ, PMS_URL="https://pms.example/api/v1", PMS_API_KEY="cle-secrete-pms"))

    def tearDown(self):
        pms._last_full = None

    def test_pagination_deduplication_and_sleep(self):
        pages = {
            0: {"items": [_res(1), _res(2)], "total": 3},
            2: {"items": [_res(2), _res(3)], "total": 4},
        }

        def fake_get(session, path, **params):
            if path == "/types-chambre":
                return TYPES_PAYLOAD
            if path == "/chambres":
                return ROOMS_PAYLOAD
            if path == "/reservations":
                return pages[params["offset"]]
            raise AssertionError(path)

        with patch.object(pms, "_get", side_effect=fake_get), patch.object(pms.time, "sleep") as sleep_mock:
            count = pms.update_stays()

        self.assertEqual(count, 3)
        sleep_mock.assert_called_once_with(0.6)
        stays = pms.read_stays()
        self.assertEqual(sorted(stays["reservation"].tolist()), [1, 2, 3])
        self.assertEqual(pms._last_full, date.today())

    def test_incomplete_read_raises_and_leaves_database_unchanged(self):
        # Une ligne déjà présente en base
        pms._store([{
            "source": "pms", "reservation": 99, "rang": 0, "chambre": "101", "chambre_2c": True,
            "arrivee": "2027-01-01", "depart": "2027-01-03",
            "reserve_le": "2026-12-01 10:00:00", "annule_le": None, "montant": 150.0,
        }], "2020-01-01")

        def fake_get(session, path, **params):
            if path == "/types-chambre":
                return TYPES_PAYLOAD
            if path == "/chambres":
                return ROOMS_PAYLOAD
            if path == "/reservations":
                return {"items": [_res(1)], "total": 5} if params["offset"] == 0 else {"items": [], "total": 5}
            raise AssertionError(path)

        with patch.object(pms, "_get", side_effect=fake_get), patch.object(pms.time, "sleep"):
            with self.assertRaises(RuntimeError):
                pms.update_stays()

        stays = pms.read_stays()
        self.assertEqual(stays["reservation"].tolist(), [99])
        self.assertIsNone(pms._last_full)

    def test_statuses_paris_time_rcode_and_zero_night_stay(self):
        # 2026-07-01T10:00:00Z -> 12:00:00 à Paris (été, UTC+2)
        # 2026-01-15T10:00:00Z -> 11:00:00 à Paris (hiver, UTC+1)
        # rcode = 1767225600 -> 2026-01-01T00:00:00Z -> 2026-01-01 01:00:00 Paris (plus ancien que date_creation)
        reservations = [
            _res(1, statut="option_devis"),
            _res(2, statut="annulee", annulee_le=None),
            _res(3, statut="annulee", date_creation="2026-07-01T10:00:00Z", annulee_le="2026-07-05T14:30:00Z"),
            _res(4, statut="no_show", date_creation="2026-01-15T10:00:00Z", annulee_le="2026-01-16T10:00:00Z",
                 sejours=[
                     {"chambre": "201", "date_debut": "2026-02-01", "date_fin": "2026-02-01", "montant_centimes": 5000},
                     {"chambre": "201", "date_debut": "2026-02-01", "date_fin": "2026-02-03", "montant_centimes": 20000},
                 ]),
            _res(5, statut="confirmee", date_creation="2026-07-01T10:00:00Z", rcode=1767225600),
            # rcode hors plage (trop petit) ignoré
            _res(6, statut="confirmee", date_creation="2026-07-01T10:00:00Z", rcode=12345),
        ]
        rows = {row["reservation"]: row for row in pms._rows(reservations, {"101", "102"})}
        self.assertEqual(sorted(rows), [3, 4, 5, 6])

        self.assertEqual(rows[3]["reserve_le"], "2026-07-01 12:00:00")
        self.assertEqual(rows[3]["annule_le"], "2026-07-05 16:30:00")
        self.assertTrue(rows[3]["chambre_2c"])
        self.assertAlmostEqual(rows[3]["montant"], 180.5)

        self.assertEqual(rows[4]["reserve_le"], "2026-01-15 11:00:00")
        self.assertIsNone(rows[4]["annule_le"])
        self.assertFalse(rows[4]["chambre_2c"])
        self.assertEqual((rows[4]["arrivee"], rows[4]["depart"], rows[4]["rang"]), ("2026-02-01", "2026-02-03", 0))

        self.assertEqual(rows[5]["reserve_le"], "2026-01-01 01:00:00")
        self.assertEqual(rows[6]["reserve_le"], "2026-07-01 12:00:00")

    def test_partial_update_replaces_future_and_keeps_past(self):
        past_end = (date.today() - timedelta(days=5)).strftime("%Y-%m-%d")
        past_start = (date.today() - timedelta(days=7)).strftime("%Y-%m-%d")
        future_start = (date.today() + timedelta(days=5)).strftime("%Y-%m-%d")
        future_end = (date.today() + timedelta(days=7)).strftime("%Y-%m-%d")

        initial = [
            _res(10, sejours=[{"chambre": "101", "date_debut": past_start, "date_fin": past_end, "montant_centimes": 12000}]),
            _res(20, sejours=[
                {"chambre": "101", "date_debut": future_start, "date_fin": future_end, "montant_centimes": 14000},
                {"chambre": "102", "date_debut": future_start, "date_fin": future_end, "montant_centimes": 15000},
            ]),
            _res(30, sejours=[{"chambre": "101", "date_debut": future_start, "date_fin": future_end, "montant_centimes": 16000}]),
        ]
        # Au deuxième passage (lecture partielle, même jour) : #20 n'a plus qu'une chambre modifiée, #30 a disparu.
        updated = [
            _res(20, sejours=[{"chambre": "102", "date_debut": future_start, "date_fin": future_end, "montant_centimes": 19000}]),
        ]
        seen_cutoffs = []
        current = [initial]

        def fake_get(session, path, **params):
            if path == "/types-chambre":
                return TYPES_PAYLOAD
            if path == "/chambres":
                return ROOMS_PAYLOAD
            if path == "/reservations":
                seen_cutoffs.append(params["date_debut"])
                return {"items": current[0], "total": len(current[0])}
            raise AssertionError(path)

        with patch.object(pms, "_get", side_effect=fake_get):
            self.assertEqual(pms.update_stays(), 4)
            current[0] = updated
            self.assertEqual(pms.update_stays(), 1)

        self.assertEqual(seen_cutoffs, [
            (date.today() - timedelta(days=400)).strftime("%Y-%m-%d"),
            date.today().strftime("%Y-%m-%d"),
        ])
        stays = pms.read_stays().sort_values(["reservation", "rang"])
        self.assertEqual(stays["reservation"].tolist(), [10, 20])
        self.assertAlmostEqual(stays.loc[stays["reservation"] == 20, "montant"].iloc[0], 190.0)

    def test_rooms_on_sale_splits_long_ranges(self):
        calls = []

        def fake_get(session, path, **params):
            calls.append((path, params["du"], params["au"]))
            return {"serie": [{"jour": params["du"], "nuits_vendables": 30}, {"jour": params["au"], "nuits_vendables": 28}]}

        with patch.object(pms, "_get", side_effect=fake_get), patch.object(pms.time, "sleep") as sleep_mock:
            series = pms.rooms_on_sale("2027-01-01", "2028-02-01")

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], ("/dashboard/pilotage", "2027-01-01", "2028-01-01"))
        self.assertEqual(calls[1], ("/dashboard/pilotage", "2028-01-02", "2028-02-01"))
        sleep_mock.assert_called_once_with(0.6)
        self.assertEqual(series.loc[pd.Timestamp("2027-01-01")], 30.0)
        self.assertEqual(series.loc[pd.Timestamp("2028-02-01")], 28.0)

    def test_closed_rooms(self):
        rooms = [{"id": i, "nom": str(i)} for i in range(36)]

        def fake_get(session, path, **params):
            if path == "/chambres":
                return rooms
            if path == "/dashboard/pilotage":
                return {
                    "serie": [
                        {"jour": "2027-01-01", "nuits_vendables": 29},
                        {"jour": "2027-01-02", "nuits_vendables": 34},
                        {"jour": "2027-01-03", "nuits_vendables": 36},
                    ]
                }
            raise AssertionError(path)

        with patch.object(pms, "_get", side_effect=fake_get):
            series = pms.closed_rooms("2027-01-01", "2027-01-03")

        self.assertEqual(series.tolist(), [7.0, 2.0, 0.0])
        self.assertEqual(
            series.index.tolist(),
            [pd.Timestamp("2027-01-01"), pd.Timestamp("2027-01-02"), pd.Timestamp("2027-01-03")],
        )

    def test_closed_rooms_empty_rooms_raises(self):
        with patch.object(pms, "_get", return_value=[]):
            with self.assertRaises(RuntimeError):
                pms.closed_rooms("2027-01-01", "2027-01-03")

    def test_import_cancellations(self):
        csv_path = Path(self.folder) / "annulations.csv"
        csv_path.write_text(
            "reservation,arrivee,depart,chambres,reserve_le,annule_le\n"
            "501,2026-05-10,2026-05-12,2,2026-04-01 09:00:00,2026-04-20 18:00:00\n"
            "502,2026-05-10,2026-05-10,1,2026-04-01 09:00:00,2026-04-20 18:00:00\n",
            encoding="utf-8",
        )
        self.assertEqual(pms.import_cancellations(csv_path), 2)
        # Re-importer remplace sans doublon
        self.assertEqual(pms.import_cancellations(csv_path), 2)
        stays = pms.read_stays().sort_values("rang")
        self.assertEqual(len(stays), 2)
        self.assertEqual(stays["source"].tolist(), ["wubook", "wubook"])
        self.assertEqual(stays["rang"].tolist(), [0, 1])
        self.assertTrue(stays["chambre"].isna().all())
        self.assertTrue(stays["montant"].isna().all())

    def test_api_key_never_appears_in_logs_on_401(self):
        response = requests.Response()
        response.status_code = 401
        response.reason = "Unauthorized"
        response.url = "https://pms.example/api/v1/types-chambre?limit=200"

        with (
            patch.object(requests.Session, "get", return_value=response),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            scheduler.setup_logging()
            scheduler.try_price_v2()
            logger.remove()
        logger.add(sys.stderr)
        journal_text = Path(self.folder, "automate.log").read_text(encoding="utf-8")
        for text in (output.getvalue(), journal_text):
            self.assertIn("try_price_v2... FAILED", text)
            self.assertIn("401", text)
            self.assertNotIn("cle-secrete-pms", text)


if __name__ == "__main__":
    unittest.main()
