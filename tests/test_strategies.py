"""Tests des stratégies (V1 intacte, Prévision, règles, bornes, panne isolée, historique)."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
from sqlalchemy import func
from sqlmodel import select

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, captured_logs, change_settings, data_folder, fill_readings
from hotelrates import database, history, pms, prevision, price, strategies
from hotelrates.models import PrixStrategie

TODAY = pd.Timestamp.now().normalize()


def _loaded(nights, libre=10.0, dispo=25.0, majs=None):
    return pd.DataFrame({
        "maj": majs if majs is not None else [""] * len(nights),
        "note": [""] * len(nights),
        "event": [""] * len(nights),
        "libre": libre,
        "dispo": dispo,
    }, index=nights)


def _stays_for_base(nights, amount=80.0, now=None):
    now = pd.Timestamp.now() if now is None else pd.Timestamp(now)
    rows = []
    for i in range(8):
        nuit = nights[i % len(nights)]
        rows.append({
            "source": "pms",
            "reservation": i + 1,
            "rang": 0,
            "chambre": "101",
            "chambre_2c": True,
            "arrivee": nuit,
            "depart": nuit + pd.Timedelta(days=1),
            "reserve_le": now - pd.Timedelta(days=5),
            "annule_le": pd.NaT,
            "montant": amount,
        })
    return pd.DataFrame(rows)


class StrategiesTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        database.fill_database()
        change_settings(jours_vente=10, prix_min=45, prix_max=600)

    def test_v1_matches_price_calcul_prix_exactly(self):
        nights = pd.date_range(TODAY, periods=8)
        fill_readings(nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
        releves = history.public_prices(nights[0], nights[-1], adults=2)
        majs = ["", "10", "-15", "[80]", "[60, 120]", "non", "10%", ""]
        loaded = _loaded(nights, libre=[25, 20, 10, 5, 12, 10, 10, np.nan], dispo=25.0, majs=majs)

        expected = price.calcul_prix(loaded, price.prix_concurrents(releves, loaded.index))
        computed, table = strategies.compute(loaded, releves)

        pd.testing.assert_series_equal(computed["prix"], expected["prix"])
        pd.testing.assert_series_equal(computed["ecart_TO"], expected["ecart_TO"])

        v1 = table[table["strategie"] == "v1"].set_index("nuit")
        pd.testing.assert_series_equal(v1["prix"], expected["prix"], check_names=False, check_freq=False)
        self.assertTrue(v1["base"].isna().all())
        self.assertEqual(v1.loc[nights[3], "raison"], "Prix fixe")
        self.assertEqual(v1.loc[nights[4], "raison"], "Mon échelle de prix")
        self.assertEqual(v1.loc[nights[5], "raison"], "Prix gardé par ma règle")
        self.assertEqual(v1.loc[nights[6], "raison"], "Règle illisible")
        self.assertEqual(v1.loc[nights[7], "raison"], "Remplissage inconnu")
        # Nuit 0 : 0 % rempli face à objectif 95 % -> 95 points sous l'objectif
        self.assertEqual(v1.loc[nights[0], "raison"], "95 points sous l'objectif")

    def test_price_with_rule_all_cases_and_bounds(self):
        # Règle vide -> base
        self.assertAlmostEqual(strategies.price_with_rule(100.0, "", 0, 45), 100.0)
        # Pourcentage
        self.assertAlmostEqual(strategies.price_with_rule(100.0, "10", 0, 45), 110.0)
        self.assertAlmostEqual(strategies.price_with_rule(100.0, -20, 0, 45), 80.0)
        # Prix fixe et échelle (comme la V1, même si base est NaN)
        self.assertAlmostEqual(strategies.price_with_rule(np.nan, "[80]", 0, 45), 80.0)
        self.assertAlmostEqual(
            strategies.price_with_rule(np.nan, "[60, 120]", -5, 45),
            price.prix_selon_maj("[60, 120]", -5, [], 45),
        )
        # non et illisible -> NaN
        for bad in ("non", "NON", "10%", "[bad", "[]", "inf"):
            self.assertTrue(np.isnan(strategies.price_with_rule(100.0, bad, 0, 45)), bad)

    def test_prevision_bounds_rounding_and_rule_reasons(self):
        nights = pd.date_range(TODAY, periods=6)
        fill_readings(nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
        releves = history.public_prices(nights[0], nights[-1], adults=2)
        majs = ["", "10", "[80]", "[60, 120]", "non", "10%"]
        loaded = _loaded(nights, libre=10.0, dispo=25.0, majs=majs)
        change_settings(prix_min=50, prix_max=95)

        fake_base = pd.DataFrame({
            "base": [90.0, 90.0, 90.0, 90.0, 90.0, 90.0],
            "raison": ["Ventes récentes, sans prévision de remplissage"] * 6,
        }, index=nights)

        with patch.object(prevision, "base_prices", return_value=fake_base):
            _, table = strategies.compute(loaded, releves)

        prev = table[table["strategie"] == "prevision"].set_index("nuit")
        self.assertEqual(prev.loc[nights[0], "prix"], 90.0)
        self.assertEqual(prev.loc[nights[0], "raison"], "Ventes récentes, sans prévision de remplissage")
        # 90 * 1.10 = 99 -> borné à prix_max = 95
        self.assertEqual(prev.loc[nights[1], "prix"], 95.0)
        self.assertEqual(prev.loc[nights[2], "prix"], 80.0)
        self.assertEqual(prev.loc[nights[2], "raison"], "Prix fixe")
        self.assertEqual(prev.loc[nights[3], "raison"], "Mon échelle de prix")
        self.assertTrue(pd.isna(prev.loc[nights[4], "prix"]))
        self.assertEqual(prev.loc[nights[4], "raison"], "Prix gardé par ma règle")
        self.assertTrue(pd.isna(prev.loc[nights[5], "prix"]))
        self.assertEqual(prev.loc[nights[5], "raison"], "Règle illisible")

    def test_prevision_failure_never_blocks_v1(self):
        nights = pd.date_range(TODAY, periods=4)
        fill_readings(nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
        releves = history.public_prices(nights[0], nights[-1], adults=2)
        loaded = _loaded(nights, libre=10.0, dispo=25.0)
        expected_v1 = price.calcul_prix(loaded, price.prix_concurrents(releves, loaded.index))["prix"]

        with (
            patch.object(pms, "read_stays", side_effect=RuntimeError("panne PMS")),
            captured_logs() as logs,
        ):
            computed, table = strategies.compute(loaded, releves)

        pd.testing.assert_series_equal(computed["prix"], expected_v1)
        self.assertTrue(any("Calcul de la stratégie Prévision impossible" in line for line in logs), logs)
        prev = table[table["strategie"] == "prevision"]
        self.assertTrue(prev["prix"].isna().all())
        self.assertTrue(prev["base"].isna().all())
        self.assertEqual(set(prev["raison"]), {"Calcul impossible"})

    def test_prevision_applied_sends_prevision_and_never_falls_back_to_v1(self):
        nights = pd.date_range(TODAY, periods=4)
        fill_readings(nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
        releves = history.public_prices(nights[0], nights[-1], adults=2)
        loaded = _loaded(nights, libre=10.0, dispo=25.0, majs=["", "", "non", ""])
        change_settings(strategie="prevision")

        fake_base = pd.DataFrame({
            "base": [111.116, np.nan, 90.0, np.nan],
            "raison": [
                "20 ch. attendues sur 25, +4 %",
                "Pas assez de ventes récentes",
                "20 ch. attendues sur 25, +4 %",
                "Pas assez de ventes récentes",
            ],
        }, index=nights)

        with (
            patch.object(prevision, "base_prices", return_value=fake_base),
            captured_logs() as logs,
        ):
            computed, _ = strategies.compute(loaded, releves)

        self.assertEqual(computed.loc[nights[0], "prix"], 111.12)
        self.assertTrue(pd.isna(computed.loc[nights[1], "prix"]))  # jamais la V1 !
        self.assertTrue(pd.isna(computed.loc[nights[2], "prix"]))  # règle non
        self.assertTrue(pd.isna(computed.loc[nights[3], "prix"]))
        warning = [line for line in logs if line.startswith("WARNING") and "Prévision" in line]
        self.assertEqual(len(warning), 1, logs)
        self.assertIn(nights[1].strftime("%d/%m/%Y"), warning[0])
        self.assertIn(nights[3].strftime("%d/%m/%Y"), warning[0])
        self.assertNotIn(nights[2].strftime("%d/%m/%Y"), warning[0])  # non exclu du warning

    def test_save_and_last_strategies_replace_same_day_and_skip_past(self):
        nights = pd.date_range(TODAY - pd.Timedelta(days=1), periods=4)
        table1 = pd.DataFrame([
            {"nuit": n, "strategie": s, "base": None if s == "v1" else 80.0, "prix": 80.0, "raison": "ok"}
            for n in nights for s in ("v1", "prevision")
        ])
        table2 = pd.DataFrame([
            {"nuit": n, "strategie": s, "base": None if s == "v1" else 95.0, "prix": 95.0, "raison": "maj"}
            for n in nights for s in ("v1", "prevision")
        ])

        with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 10:00:00"):
            self.assertEqual(history.save_strategies(table1), 8)
        with patch.object(history, "_now", return_value=f"{TODAY:%Y-%m-%d} 11:00:00"):
            self.assertEqual(history.save_strategies(table2), 8)

        with database.open_to_read() as connection:
            total = connection.execute(select(func.count()).select_from(PrixStrategie)).scalar()
        self.assertEqual(total, 8)  # remplacé pour le même jour

        loaded = history.last_strategies()
        self.assertEqual(len(loaded), 6)  # nuit passée exclue
        self.assertTrue((loaded["nuit"] >= TODAY).all())
        self.assertEqual(set(loaded["prix"]), {95.0})
        self.assertEqual(loaded["nuit"].is_monotonic_increasing, True)


if __name__ == "__main__":
    unittest.main()
