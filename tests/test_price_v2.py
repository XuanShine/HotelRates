"""Tests de la V2 du calcul des prix (« Glissant »), sans appel réseau ni WuBook."""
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

from fakes import COMPETITORS, change_settings, data_folder, fill_choices, fill_readings
from hotelrates import database, history, pms, price_v2
from hotelrates.models import EssaiV2, SejourPms
from hotelrates.nights import calendar


def _stay(reservation, arrivee, depart, reserve_le, annule_le=None, chambre_2c=True, montant=100.0, rang=0, source="pms"):
    return {
        "source": source,
        "reservation": reservation,
        "rang": rang,
        "chambre": "101" if chambre_2c else "201",
        "chambre_2c": chambre_2c,
        "arrivee": arrivee,
        "depart": depart,
        "reserve_le": reserve_le,
        "annule_le": annule_le,
        "montant": montant,
    }


class SlidingPriceTests(unittest.TestCase):
    def test_reference_curve_at_j14(self):
        expected = {2: 45, 3: 45, 4: 47.5, 5: 50, 8: 56, 10: 60, 15: 70, 25: 110}
        for booked, target in expected.items():
            value, reason = price_v2.sliding_price(14, booked, 36, 5, 50, [45, 70, 110])
            self.assertAlmostEqual(value, target, places=6, msg=f"booked={booked} ({reason})")
        _, r_drop = price_v2.sliding_price(14, 4, 36, 5, 50, [45, 70, 110])
        self.assertEqual(r_drop, "1,0 ch. de retard : −5 % par chambre")
        _, r_floor = price_v2.sliding_price(14, 2, 36, 5, 50, [45, 70, 110])
        self.assertEqual(r_floor, "3,0 ch. de retard : au prix du moins cher")
        _, r_same = price_v2.sliding_price(14, 5, 36, 5, 50, [45, 70, 110])
        self.assertEqual(r_same, "Même rythme que l'an passé")
        _, r_mid = price_v2.sliding_price(14, 10, 36, 5, 50, [45, 70, 110])
        self.assertEqual(r_mid, "5,0 ch. d'avance : vers le prix médian")
        _, r_top = price_v2.sliding_price(14, 19, 36, 5, 50, [45, 70, 110])
        self.assertEqual(r_top, "14,0 ch. d'avance : vers le plus cher")

    def test_base_and_competitor_cases(self):
        value, reason = price_v2.sliding_price(14, 3, 36, 5, 80, [45, 70, 110])
        self.assertAlmostEqual(value, 72)
        self.assertEqual(reason, "2,0 ch. de retard : −5 % par chambre")

        value, _ = price_v2.sliding_price(14, 3, 36, 5, 50, [60, 80, 120])
        self.assertAlmostEqual(value, 60)

        value, _ = price_v2.sliding_price(14, 15, 36, 5, 80, [90, 180, 400])
        self.assertAlmostEqual(value, 180)

    def test_drop_guards(self):
        # J-1, 31/36 >= 0.85 : presque plein, pas de baisse
        value, reason = price_v2.sliding_price(1, 31, 36, 33, 70, [45, 70, 110])
        self.assertAlmostEqual(value, 70)
        self.assertIn("presque plein", reason)

        # J-60 > 30 : trop tôt pour baisser
        value, reason = price_v2.sliding_price(60, 0, 36, 3, 50, [45, 70, 110])
        self.assertAlmostEqual(value, 50)
        self.assertIn("trop tôt", reason)

        # J-30 : la baisse s'applique à partir de 30 jours
        value, _ = price_v2.sliding_price(30, 3, 36, 5, 80, [45, 70, 110])
        self.assertAlmostEqual(value, 72)

    def test_missing_inputs(self):
        cases = [
            ((14, 5, 36, 5, 50, []), "Pas assez de prix concurrents"),
            ((14, 5, 36, 5, 50, [np.nan, None]), "Pas assez de prix concurrents"),
            ((14, 5, 36, np.nan, 50, [45, 70, 110]), "Pas de données de l'an passé"),
            ((14, 5, 36, 5, np.nan, [45, 70, 110]), "Pas de prix comparable l'an passé"),
            ((14, 5, np.nan, 5, 50, [45, 70, 110]), "Chambres en vente inconnues"),
            ((14, 5, 0, 5, 50, [45, 70, 110]), "Chambres en vente inconnues"),
        ]
        for args, expected_reason in cases:
            value, reason = price_v2.sliding_price(*args)
            self.assertTrue(np.isnan(value), args)
            self.assertEqual(reason, expected_reason, args)


class BookedLastYearTests(unittest.TestCase):
    def test_cancellation_hour_sunday_and_unknown_history(self):
        # 2027-06-06 est un dimanche ; 2026-06-07 (nuit - 364 j) est un dimanche aussi.
        sunday = pd.Timestamp("2027-06-06")
        tuesday = pd.Timestamp("2027-06-08")  # comparable : 2026-06-09 (mardi)
        now = pd.Timestamp("2027-05-23 12:00:00")  # J-14 à midi pour le dimanche

        # Aucune nuit connue -> NaN
        empty = price_v2._by_night(pd.DataFrame())
        self.assertTrue(price_v2.booked_last_year(empty, [sunday], now).isna().all())

        # Historique qui commence le 2026-06-07 (dimanche comparable pour k=0).
        # Pour sunday (2027-06-06), seul k in {0, 7, 14} est >= first_known et dimanche (3 dimanches).
        # À k=0, moment comparable = 2026-05-24 12:00:00.
        stays = pd.DataFrame([
            # Annulée après 12:00 -> compte à 12:00, ne compte plus à 14:00
            _stay(1, "2026-06-07", "2026-06-08", "2026-05-20 10:00:00", annule_le="2026-05-24 13:00:00"),
            # Réservée 1 h après le moment comparable (13:00) -> ne compte pas à 12:00, compte à 14:00
            _stay(2, "2026-06-07", "2026-06-08", "2026-05-24 13:00:00"),
            # Séjour un lundi (non-dimanche) -> ne compte pas pour un dimanche, compte pour un mardi
            _stay(3, "2026-06-08", "2026-06-09", "2026-05-01 08:00:00"),
            _stay(4, "2026-06-08", "2026-06-09", "2026-05-01 08:00:00"),
            _stay(5, "2026-06-08", "2026-06-09", "2026-05-01 08:00:00"),
        ])
        by_night = price_v2._by_night(stays)

        # À 12:00 : sur les 3 dimanches (2026-06-07, 14, 21), seul #1 compte sur 2026-06-07 -> 1 / 3.
        at_noon = price_v2.booked_last_year(by_night, [sunday], now)
        self.assertAlmostEqual(at_noon.loc[sunday], 1 / 3)

        # À 14:00 : #1 est annulée (13:00 <= 14:00), mais #2 est réservée (13:00 <= 14:00) -> toujours 1 / 3.
        # Si on retire #2, à 14:00 #1 ne compte plus -> 0.
        only_cancelled = price_v2._by_night(stays[stays["reservation"] == 1])
        self.assertAlmostEqual(price_v2.booked_last_year(only_cancelled, [sunday], now).loc[sunday], 1 / 3)
        self.assertAlmostEqual(
            price_v2.booked_last_year(only_cancelled, [sunday], now + pd.Timedelta(hours=2)).loc[sunday], 0.0
        )

        # Même heure : #2 seule ne compte pas à 12:00, mais compte à 13:00.
        only_late = price_v2._by_night(stays[stays["reservation"] == 2])
        self.assertAlmostEqual(price_v2.booked_last_year(only_late, [sunday], now).loc[sunday], 0.0)
        self.assertAlmostEqual(
            price_v2.booked_last_year(only_late, [sunday], now + pd.Timedelta(hours=1)).loc[sunday], 1 / 3
        )

        # Un mardi ne regarde pas le dimanche 2026-06-07, mais compte les 3 séjours du lundi 2026-06-08.
        # Pour tuesday (2027-06-08), center = 2026-06-09, fenêtre [2026-05-26..2026-06-23], first_known = 2026-06-07 :
        # les nuits >= 2026-06-07 non-dimanches sont 14 nuits (8..13, 15..20, 22..23).
        tue_avg = price_v2.booked_last_year(by_night, [tuesday], now).loc[tuesday]
        self.assertAlmostEqual(tue_avg, 3 / 14)

        # Avant toute nuit connue -> NaN
        too_early = pd.Timestamp("2026-05-01")
        self.assertTrue(pd.isna(price_v2.booked_last_year(by_night, [too_early], now).loc[too_early]))


class LastYearPriceTests(unittest.TestCase):
    def test_filters_and_window_widening(self):
        night = pd.Timestamp("2027-06-15")  # mardi, comparable = 2026-06-16 (mardi)
        base_night = pd.Timestamp("2026-06-16")
        reserve_ok = "2026-06-02 10:00:00"  # délai 14 j (dans [7, 24.4] pour days=14)

        rows = []
        rid = 1
        # 5 ventes valides dans ±14 j à 80 € (insuffisant pour 15, donc va chercher plus large)
        for _ in range(5):
            rows.append(_stay(rid, "2026-06-16", "2026-06-17", reserve_ok, montant=80.0))
            rid += 1
        # Ventes à écarter :
        # - séjour > 7 nuits (8 nuits à 300 €/nuit)
        rows.append(_stay(rid, "2026-06-15", "2026-06-23", reserve_ok, montant=2400.0))
        rid += 1
        # - groupe de 5 chambres (> 4)
        for rank in range(5):
            rows.append(_stay(rid, "2026-06-16", "2026-06-17", reserve_ok, montant=300.0, rang=rank))
        rid += 1
        # - autre type (chambre_2c=False)
        rows.append(_stay(rid, "2026-06-16", "2026-06-17", reserve_ok, chambre_2c=False, montant=300.0))
        rid += 1
        # - annulée
        rows.append(_stay(rid, "2026-06-16", "2026-06-17", reserve_ok, annule_le="2026-06-10 10:00:00", montant=300.0))
        rid += 1
        # - prix < 20 €
        rows.append(_stay(rid, "2026-06-16", "2026-06-17", reserve_ok, montant=15.0))
        rid += 1

        # Avec seulement ces 5 ventes valides : fallback ±28 j quel que soit le délai (>= 5) -> 80 €
        self.assertAlmostEqual(price_v2.last_year_price(price_v2._by_night(pd.DataFrame(rows)), night, 14), 80.0)

        # Moins de 5 ventes valides -> NaN
        self.assertTrue(np.isnan(price_v2.last_year_price(price_v2._by_night(pd.DataFrame(rows[:4])), night, 14)))

        # Ajout de 10 ventes valides à +18 jours (dans ±21 j, hors ±14 j) à 100 € -> total 15 dans ±21 j -> médiane 100 €
        n21 = base_night + pd.Timedelta(days=18)
        r21 = (n21 - pd.Timedelta(days=14)).strftime("%Y-%m-%d 10:00:00")
        for _ in range(10):
            rows.append(_stay(rid, n21.strftime("%Y-%m-%d"), (n21 + pd.Timedelta(days=1)).strftime("%Y-%m-%d"), r21, montant=100.0))
            rid += 1
        self.assertAlmostEqual(price_v2.last_year_price(price_v2._by_night(pd.DataFrame(rows)), night, 14), 100.0)

        # Si on décale ces 10 ventes à +25 jours (dans ±28 j, hors ±21 j) avec délai OK -> toujours 15 dans ±28 j -> 100 €
        rows_28 = rows[:-10]
        n28 = base_night + pd.Timedelta(days=25)
        r28 = (n28 - pd.Timedelta(days=14)).strftime("%Y-%m-%d 10:00:00")
        for _ in range(10):
            rows_28.append(_stay(rid, n28.strftime("%Y-%m-%d"), (n28 + pd.Timedelta(days=1)).strftime("%Y-%m-%d"), r28, montant=120.0))
            rid += 1
        self.assertAlmostEqual(price_v2.last_year_price(price_v2._by_night(pd.DataFrame(rows_28)), night, 14), 120.0)


class ComputeTrialTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        database.fill_database()
        change_settings(jours_vente=6, prix_min=50, prix_max=105)

    def _seed_pms_stays(self, nights):
        rows = []
        rid = 1
        for offset in range(-14, 15 + len(nights)):
            day = nights[0] - price_v2.A_YEAR + pd.Timedelta(days=offset)
            # 6 ventes 2C l'an passé à 70 € sur chaque nuit de la fenêtre
            for _ in range(6):
                rows.append(_stay(
                    rid,
                    day.strftime("%Y-%m-%d"),
                    (day + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
                    (day - pd.Timedelta(days=3)).strftime("%Y-%m-%d 09:00:00"),
                    montant=70.0,
                ))
                rid += 1
        # Cette année : 16 réservations sur chaque nuit (avance +10 ch. -> vise médiane = 90 €)
        for nuit in nights:
            for _ in range(16):
                rows.append(_stay(
                    rid,
                    nuit.strftime("%Y-%m-%d"),
                    (nuit + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
                    (nuit - pd.Timedelta(days=2)).strftime("%Y-%m-%d 09:00:00"),
                    montant=85.0,
                ))
                rid += 1
        pms._store(rows, "2020-01-01")

    def test_maj_bounds_and_trial_persistence(self):
        nights = calendar(6)
        fill_readings(nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
        history.save_my_nights(pd.DataFrame(
            {"prix": 82.0, "libre": 16, "dispo": 32, "maj": "", "event": ""}, index=nights
        ))
        fill_choices([nights[1]], maj="10")
        fill_choices([nights[2]], maj="30")  # 90 * 1.3 = 117 -> borné à prix_max=105
        fill_choices([nights[3]], maj="-60")  # 90 * 0.4 = 36 -> borné à prix_min=50
        fill_choices([nights[4]], maj="[95]")
        fill_choices([nights[5]], maj="non")
        self._seed_pms_stays(nights)

        on_sale = pd.Series(36.0, index=nights)
        now = nights[0] + pd.Timedelta(hours=10)
        with patch.object(pms, "rooms_on_sale", return_value=on_sale):
            trial = price_v2.compute_trial(now=now)

        # Nuit 0 : maj vide -> 90.0
        self.assertAlmostEqual(trial.loc[nights[0], "prix_v1"], 82.0)
        self.assertAlmostEqual(trial.loc[nights[0], "prix_v2"], 90.0)
        # Nuit 1 : maj 10 -> 99.0
        self.assertAlmostEqual(trial.loc[nights[1], "prix_v2"], 99.0)
        # Nuit 2 : borné à prix_max (105)
        self.assertAlmostEqual(trial.loc[nights[2], "prix_v2"], 105.0)
        # Nuit 3 : borné à prix_min (50)
        self.assertAlmostEqual(trial.loc[nights[3], "prix_v2"], 50.0)
        # Nuits 4 et 5 : règles manuelles -> pas de prix V2, concurrents quand même remplis
        for idx in (4, 5):
            self.assertTrue(pd.isna(trial.loc[nights[idx], "prix_v2"]))
            self.assertEqual(trial.loc[nights[idx], "raison"], "Règle manuelle : la V2 ne s'applique pas")
            self.assertEqual(
                (trial.loc[nights[idx], "moins_cher"], trial.loc[nights[idx], "median"], trial.loc[nights[idx], "plus_cher"]),
                (60.0, 90.0, 120.0),
            )

        # Enregistrer deux fois le même jour garde une seule ligne par nuit, et last_trial renvoie la dernière.
        day = nights[0].strftime("%Y-%m-%d")
        with patch.object(history, "_now", return_value=f"{day} 09:00:00"):
            self.assertEqual(history.save_trial(trial), 6)
        trial_updated = trial.copy()
        trial_updated.loc[nights[0], "prix_v2"] = 91.5
        with patch.object(history, "_now", return_value=f"{day} 10:00:00"):
            self.assertEqual(history.save_trial(trial_updated), 6)

        with database.open_to_read() as connection:
            total_rows = connection.execute(select(func.count()).select_from(EssaiV2)).scalar()
        self.assertEqual(total_rows, 6)

        loaded = history.last_trial()
        self.assertEqual(len(loaded), 6)
        self.assertEqual(loaded["calcule_le"].iloc[0], pd.Timestamp(f"{day} 10:00:00"))
        self.assertAlmostEqual(loaded.iloc[0]["prix_v2"], 91.5)
        self.assertTrue(pd.isna(loaded.iloc[4]["prix_v2"]))
        # Sanity check: table SejourPms bien présente
        with database.open_to_read() as connection:
            self.assertGreater(connection.execute(select(func.count()).select_from(SejourPms)).scalar(), 0)


if __name__ == "__main__":
    unittest.main()
