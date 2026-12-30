"""Tests du calcul de la stratégie « Prévision » (prix de départ, remplissage, plancher, vitesse)."""
import sys
import time
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, data_folder, use_hotels
from hotelrates import database, prevision

NOW = pd.Timestamp("2026-07-15 12:00:00")  # mercredi
TODAY = NOW.normalize()


def _stay(
    rid, arrivee, depart, reserve_le, montant=100.0,
    annule_le=None, chambre_2c=True, rang=0, source="pms",
):
    return {
        "source": source,
        "reservation": rid,
        "rang": rang,
        "chambre": "101" if chambre_2c else "201",
        "chambre_2c": chambre_2c,
        "arrivee": pd.Timestamp(arrivee),
        "depart": pd.Timestamp(depart),
        "reserve_le": pd.Timestamp(reserve_le),
        "annule_le": pd.NaT if annule_le is None else pd.Timestamp(annule_le),
        "montant": montant,
    }


def _market(nights, prices):
    """DataFrame `market` avec 3 concurrents (min, médiane, max) pour chaque nuit."""
    if isinstance(prices, tuple):
        low, mid, high = prices
        return pd.DataFrame(
            {"LaPoste": low, "Casabella": mid, "IbisCannes": high},
            index=nights,
            dtype=float,
        )
    return pd.DataFrame(
        {
            "LaPoste": [p[0] for p in prices],
            "Casabella": [p[1] for p in prices],
            "IbisCannes": [p[2] for p in prices],
        },
        index=nights,
        dtype=float,
    )


def _loaded(nights, libre=10.0, dispo=25.0):
    return pd.DataFrame({"libre": libre, "dispo": dispo, "maj": "", "note": "", "event": ""}, index=nights)


def _past_readings(nights, prices, read_at):
    rows = []
    for nuit in nights:
        low, mid, high = prices
        for hotel, value in (("LaPoste", low), ("Casabella", mid), ("IbisCannes", high)):
            rows.append({
                "releve_le": pd.Timestamp(read_at),
                "nuit": pd.Timestamp(nuit),
                "hotel": hotel,
                "prix": float(value),
                "source": "xotelo",
                "adulte": 2,
            })
    return pd.DataFrame(rows)


class PrevisionCalculationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.enterContext(use_hotels(LaPoste="g1-d1", Casabella="g1-d2", IbisCannes="g1-d3"))
        database.fill_database()

    def test_start_price_two_benchmarks_and_occupancy_adjustment(self):
        # 20 nuits à venir : les nuits 0..19 ont une médiane de 100 €, sauf nuit 10 qui vaut 140 € (pic isolé).
        # Médiane glissante sur 15 nuits autour de nuit 10 = 100 €, mais médiane de nuit 10 = 140 €.
        # 8 ventes récentes (chambre 2C, lead 10 jours) sur des nuits à médiane=100 et level=100, vendues 80 € :
        # share_night = 0.80, share_level = 0.80.
        # Pour nuit 10 : start = moyenne(0.80 * 100, 0.80 * 140) = moyenne(80, 112) = 96.0 €.
        # Pas de nuits passées -> pickup inconnu si on ne met pas de nuits passées ; ici on met 5 nuits passées
        # (non-dimanche) avec 6 chambres réservées tardivement (pickup_recent = 6), et libre = 10 sur 25 (taken = 15) :
        # expected = 15 + 6 = 21 sur 25, objectif 0.72 * 25 = 18 -> +3 ch. -> +6 % -> base = 96 * 1.06 = 101.76 €.
        nights = pd.date_range(TODAY, periods=20)
        prices = [(60, 140, 180) if i == 10 else (60, 100, 140) for i in range(20)]
        market = _market(nights, prices)
        loaded = _loaded(nights, libre=10.0, dispo=25.0)

        stays = []
        rid = 1
        # 8 ventes récentes sur nuits 1..8 (toutes non-dimanche ou dimanche, on évite dimanche pour coller à nuit 10 = samedi).
        sale_days = [d for d in nights[:14] if d != nights[10] and d.weekday() != 6][:8]
        for nuit in sale_days:
            stays.append(_stay(rid, nuit, nuit + pd.Timedelta(days=1), nuit - pd.Timedelta(days=10), montant=80.0))
            rid += 1

        # 5 nuits passées récentes (non-dimanche) avec 6 chambres réservées la veille (non-2C pour ne pas toucher aux ventes)
        past_weekdays = [TODAY - pd.Timedelta(days=k) for k in range(1, 15) if (TODAY - pd.Timedelta(days=k)).weekday() != 6][:5]
        for past in past_weekdays:
            for _ in range(6):
                stays.append(_stay(rid, past, past + pd.Timedelta(days=1), past - pd.Timedelta(days=1), montant=90.0, chambre_2c=False))
                rid += 1

        # Relevés passés pour calculer le niveau sur la fenêtre glissante.
        past_all = pd.date_range(TODAY - pd.Timedelta(days=14), TODAY - pd.Timedelta(days=1))
        past_read = _past_readings(past_all, (60, 100, 140), NOW - pd.Timedelta(days=1))

        res = prevision.base_prices(loaded, market, pd.DataFrame(stays), past_read, NOW)
        row = res.loc[nights[10]]
        self.assertAlmostEqual(row["base"], 96.0 * 1.06, places=6)
        self.assertEqual(row["raison"], "21 ch. attendues sur 25, +6 %")

    def test_start_price_capped_at_one_times_competitor_level(self):
        # Ventes récentes à 150 € alors que la médiane des concurrents est 100 € -> share = 1.5, plafonné à 1.0.
        nights = pd.date_range(TODAY, periods=15)
        market = _market(nights, (60, 100, 140))
        loaded = _loaded(nights, libre=7.0, dispo=25.0)  # taken = 18 = 0.72 * 25 -> 0 %

        stays = []
        for i in range(8):
            nuit = nights[i]
            stays.append(_stay(i + 1, nuit, nuit + pd.Timedelta(days=1), NOW - pd.Timedelta(days=5), montant=150.0))
        # Aucune nuit passée -> sans prévision de remplissage -> base = start = min(1.0, 1.5) * 100 = 100.
        res = prevision.base_prices(loaded, market, pd.DataFrame(stays), pd.DataFrame(), NOW)
        row = res.loc[nights[10]]
        self.assertAlmostEqual(row["base"], 100.0, places=6)
        self.assertEqual(row["raison"], "Ventes récentes, sans prévision de remplissage")

    def test_floor_at_cheapest_competitor_and_negative_adjustment(self):
        nights = pd.date_range(TODAY, periods=15)
        market = _market(nights, (75, 100, 140))
        # 5 nuits passées non-dimanche avec 2 ch. réservées tard -> pickup = 2.
        # Pour nuit 10 (samedi) : libre = 13 sur 25 -> taken = 12, expected = 14 sur 25 (objectif 18) -> -8 %.
        # start = 80 -> 80 * 0.92 = 73.6 < floor 75 -> plancher à 75.
        # Pour nuit 11 : libre = 11 sur 25 -> taken = 14, expected = 16 -> -4 % -> 80 * 0.96 = 76.8 > 75.
        loaded = _loaded(nights, libre=13.0, dispo=25.0)
        loaded.loc[nights[9], "libre"] = 11.0  # vendredi

        stays = []
        rid = 1
        for i in range(8):
            nuit = nights[i]
            stays.append(_stay(rid, nuit, nuit + pd.Timedelta(days=1), NOW - pd.Timedelta(days=5), montant=80.0))
            rid += 1
        past_weekdays = [TODAY - pd.Timedelta(days=k) for k in range(1, 15) if (TODAY - pd.Timedelta(days=k)).weekday() != 6][:5]
        for past in past_weekdays:
            for _ in range(2):
                stays.append(_stay(rid, past, past + pd.Timedelta(days=1), past - pd.Timedelta(days=1), montant=80.0, chambre_2c=False))
                rid += 1

        res = prevision.base_prices(loaded, market, pd.DataFrame(stays), pd.DataFrame(), NOW)
        self.assertAlmostEqual(res.loc[nights[10], "base"], 75.0, places=6)
        self.assertEqual(res.loc[nights[10], "raison"], "14 ch. attendues sur 25, au prix du moins cher")
        self.assertAlmostEqual(res.loc[nights[9], "base"], 80.0 * 0.96, places=6)
        self.assertEqual(res.loc[nights[9], "raison"], "16 ch. attendues sur 25, −4 %")

    def test_four_sales_groups_fallback_and_fewer_than_eight_sales(self):
        # Cible : un dimanche à d = 11 jours (2026-07-26, dimanche).
        # Plage lead : [0.5*11, 1.6*11 + 2] = [5.5, 19.6].
        # Seuil groupe 3 : lead >= 0.5 * min(11, 60) = 5.5.
        nights = pd.date_range(TODAY, periods=40)
        market = _market(nights, (40, 100, 160))
        loaded = _loaded(nights, libre=7.0, dispo=25.0)
        target_sun = next(d for d in nights[8:15] if d.weekday() == 6)
        other_sun = next(d for d in nights[1:8] if d.weekday() == 6)
        weekday = next(d for d in nights[1:4] if d.weekday() != 6)

        def run(stays):
            return prevision.base_prices(loaded, market, pd.DataFrame(stays), pd.DataFrame(), NOW).loc[target_sun]

        # Moins de 8 ventes (7 ventes sur other_sun + 1 vente sur target_sun elle-même qui est exclue) -> pas de prix.
        few = [
            _stay(i + 1, other_sun, other_sun + pd.Timedelta(days=1), other_sun - pd.Timedelta(days=10), montant=70.0)
            for i in range(7)
        ] + [
            _stay(99, target_sun, target_sun + pd.Timedelta(days=1), target_sun - pd.Timedelta(days=15), montant=70.0)
        ]
        r_few = run(few)
        self.assertTrue(pd.isna(r_few["base"]))
        self.assertEqual(r_few["raison"], "Pas assez de ventes récentes")

        # Groupe 4 uniquement : 8 ventes avec lead = 2 (< 5.5) -> utilisées en groupe 4 (prix 50).
        g4 = [
            _stay(i + 1, weekday, weekday + pd.Timedelta(days=1), weekday - pd.Timedelta(days=2), montant=50.0)
            for i in range(8)
        ]
        self.assertAlmostEqual(run(g4)["base"], 50.0, places=6)

        # Groupe 3 : on ajoute 8 ventes avec lead = 30 (>= 5.5, mais > 19.6) à 60 €.
        far_day = nights[25]
        g3 = g4 + [
            _stay(100 + i, far_day, far_day + pd.Timedelta(days=1), far_day - pd.Timedelta(days=30), montant=60.0)
            for i in range(8)
        ]
        self.assertAlmostEqual(run(g3)["base"], 60.0, places=6)

        # Groupe 2 : on ajoute 8 ventes en semaine avec lead = 10 (dans [5.5, 19.6]) à 70 €.
        mid_week = next(d for d in nights[5:9] if d.weekday() != 6)
        g2 = g3 + [
            _stay(200 + i, mid_week, mid_week + pd.Timedelta(days=1), mid_week - pd.Timedelta(days=10), montant=70.0)
            for i in range(8)
        ]
        self.assertAlmostEqual(run(g2)["base"], 70.0, places=6)

        # Groupe 1 : on ajoute 8 ventes le dimanche (autre que target_sun) avec lead = 10 à 85 €.
        g1 = g2 + [
            _stay(300 + i, other_sun, other_sun + pd.Timedelta(days=1), other_sun - pd.Timedelta(days=10), montant=85.0)
            for i in range(8)
        ]
        self.assertAlmostEqual(run(g1)["base"], 85.0, places=6)

    def test_filtered_sales_are_excluded(self):
        # 8 ventes valides à 80 € + des ventes qui doivent toutes être écartées (sinon la médiane monterait à 99 €) :
        # séjour de 8 nuits (>7), groupe de 5 chambres (>4), annulée, non-2C, prix 15 € (<20), réservée il y a 57 j, réservée à now.
        nights = pd.date_range(TODAY, periods=20)
        market = _market(nights, (40, 100, 160))
        loaded = _loaded(nights, libre=7.0, dispo=25.0)

        stays = [
            _stay(i + 1, nights[1], nights[2], NOW - pd.Timedelta(days=5), montant=80.0)
            for i in range(8)
        ]
        # Séjour long : 8 nuits à 100 €/nuit
        stays.append(_stay(100, nights[1], nights[9], NOW - pd.Timedelta(days=5), montant=800.0))
        # Groupe de 5 chambres à 99 €
        for rang in range(5):
            stays.append(_stay(101, nights[1], nights[2], NOW - pd.Timedelta(days=5), montant=99.0, rang=rang))
        # Annulée à 99 €
        stays.append(_stay(102, nights[1], nights[2], NOW - pd.Timedelta(days=5), montant=99.0, annule_le=NOW - pd.Timedelta(days=1)))
        # Non-2C à 99 €
        stays.append(_stay(103, nights[1], nights[2], NOW - pd.Timedelta(days=5), montant=99.0, chambre_2c=False))
        # Prix < 20 €
        for k in range(10):
            stays.append(_stay(110 + k, nights[1], nights[2], NOW - pd.Timedelta(days=5), montant=15.0))
        # Réservée il y a 57 jours (> 8 semaines)
        for k in range(10):
            stays.append(_stay(130 + k, nights[1], nights[2], NOW - pd.Timedelta(days=57), montant=99.0))
        # Réservée exactement à now (strictement < now requis)
        for k in range(10):
            stays.append(_stay(150 + k, nights[1], nights[2], NOW, montant=99.0))

        res = prevision.base_prices(loaded, market, pd.DataFrame(stays), pd.DataFrame(), NOW)
        self.assertAlmostEqual(res.loc[nights[10], "base"], 80.0, places=6)

    def test_expected_rooms_recent_year_cancellation_and_future_ignored(self):
        # Cible : nuit 5 (lundi 2026-07-20, d = 5).
        # 1) 8 dernières semaines : 6 nuits passées non-dimanche, chacune a :
        #    - 1 résa faite tôt et gardée -> booked(t)=1, final=1 (pickup 0)
        #    - 1 résa faite tôt mais annulée APRÈS t (et avant final) -> booked(t)=1, final=0 (annulation comptée jusqu'à sa date !)
        #    - 3 résas faites après t et avant m+36h -> booked(t)=0, final=3
        #    Moyenne(final) = 4, Moyenne(booked(t)) = 2 -> pickup_recent = 2.0.
        # 2) An passé : autour de target - 364 j (2025-07-21), fenêtre ±14 j non-dimanche (25 nuits, toutes < today et >= first_known).
        #    On pose first_known = target - 364 j (exactement) : alors seules les nuits de k=0..14 (non-dimanche : 13 nuits) sont >= first_known.
        #    Sur chacune de ces 13 nuits, 6 résas faites après t et avant m+36h -> pickup_year = 6.0.
        #    Donc pickup = moyenne(2.0, 6.0) = 4.0 !
        # 3) On teste aussi une nuit cible à d = 365 : n - 364 = tomorrow, donc les k >= -1 (m >= today) sont ignorés !
        nights = pd.date_range(TODAY, periods=370)
        market = _market(nights, (40, 100, 160))
        loaded = _loaded(nights, libre=9.0, dispo=25.0)  # taken = 16
        target = nights[5]
        year_center = target - prevision.A_YEAR

        stays = []
        rid = 1
        # 8 ventes récentes à 100 € sur nuit 1
        for _ in range(8):
            stays.append(_stay(rid, nights[1], nights[2], NOW - pd.Timedelta(days=3), montant=100.0))
            rid += 1

        # Nuits de l'an passé à partir de year_center (fixe first_known = year_center)
        year_nights = [
            year_center + pd.Timedelta(days=k)
            for k in range(0, prevision.YEAR_WINDOW + 1)
            if (year_center + pd.Timedelta(days=k)).weekday() != 6
        ]
        for m in year_nights:
            # Réservé 1 jour avant m (après t = m - 5j + 12h)
            for _ in range(6):
                stays.append(_stay(rid, m, m + pd.Timedelta(days=1), m - pd.Timedelta(days=1), montant=100.0, chambre_2c=False))
                rid += 1

        # 8 dernières semaines : toutes les nuits non-dimanche de k=1..56 (48 nuits)
        recent_weekdays = [
            TODAY - pd.Timedelta(days=k)
            for k in range(1, 57)
            if (TODAY - pd.Timedelta(days=k)).weekday() != 6
        ]
        for m in recent_weekdays:
            t_snap = m - pd.Timedelta(days=5) + pd.Timedelta(hours=12)
            # 1 résa tôt gardée
            stays.append(_stay(rid, m, m + pd.Timedelta(days=1), t_snap - pd.Timedelta(days=2), montant=100.0, chambre_2c=False))
            rid += 1
            # 1 résa tôt annulée APRÈS t_snap (1 heure après) mais avant m+36h
            stays.append(_stay(
                rid, m, m + pd.Timedelta(days=1), t_snap - pd.Timedelta(days=2),
                annule_le=t_snap + pd.Timedelta(hours=1), montant=100.0, chambre_2c=False,
            ))
            rid += 1
            # 3 résas tardives (1 jour avant m, donc après t_snap)
            for _ in range(3):
                stays.append(_stay(rid, m, m + pd.Timedelta(days=1), m - pd.Timedelta(days=1), montant=100.0, chambre_2c=False))
                rid += 1

        # Ajouter une énorme résa sur TODAY (pas encore passée) : elle ne doit PAS être incluse dans pickup_year de nights[364]!
        for _ in range(20):
            stays.append(_stay(rid, TODAY, TODAY + pd.Timedelta(days=1), TODAY + pd.Timedelta(hours=20), montant=100.0, chambre_2c=False))
            rid += 1

        res = prevision.base_prices(loaded, market, pd.DataFrame(stays), pd.DataFrame(), NOW)
        # Pour target (d=5) : taken=16, pickup=(2+6)/2=4 -> expected=20 sur 25 (obj 18) -> +4 % -> base = 104.0.
        self.assertAlmostEqual(res.loc[target, "base"], 104.0, places=6)
        self.assertEqual(res.loc[target, "raison"], "20 ch. attendues sur 25, +4 %")

        # Pour nights[364] (TODAY + 364, même jour de semaine = mercredi) :
        # n - 364 = TODAY, les k >= 0 (dont TODAY avec ses 20 résas tardives) sont >= TODAY donc ignorés !
        # Les nuits k = -14..-1 (non-dimanche, 12 nuits) sont toutes dans recent_weekdays, où final = 4 et booked à d=364 est 0 -> pickup_year = 4.0, pickup_recent = 4.0 -> pickup = 4.0 !
        # Si TODAY avait été inclus, pickup_year aurait dépassé 5.0.
        self.assertAlmostEqual(res.loc[nights[364], "base"], 104.0, places=6)

    def test_past_readings_older_than_60_days_are_ignored(self):
        # Ventes récentes sur une nuit passée (TODAY - 10 j) vendue 80 €.
        # Un relevé de 65 jours donnait médiane 200 €, un relevé de 20 jours donnait médiane 100 €.
        # Si le relevé de 65 jours est bien ignoré, seul celui de 20 jours compte -> share = 80/100 = 0.80 -> start = 80 €.
        # Et si SEUL un relevé de 65 jours existe, la nuit passée n'a pas de médiane -> vente écartée -> pas assez de ventes.
        nights = pd.date_range(TODAY, periods=15)
        market = _market(nights, (40, 100, 160))
        loaded = _loaded(nights, libre=7.0, dispo=25.0)
        past_day = TODAY - pd.Timedelta(days=10)
        stays = pd.DataFrame([
            _stay(i + 1, past_day, past_day + pd.Timedelta(days=1), NOW - pd.Timedelta(days=15), montant=80.0)
            for i in range(8)
        ])

        past_range = pd.date_range(past_day - pd.Timedelta(days=7), TODAY - pd.Timedelta(days=1))
        only_old = _past_readings(past_range, (150, 200, 250), NOW - pd.Timedelta(days=65))
        res_old = prevision.base_prices(loaded, market, stays, only_old, NOW)
        self.assertTrue(pd.isna(res_old.loc[nights[5], "base"]))
        self.assertEqual(res_old.loc[nights[5], "raison"], "Pas assez de ventes récentes")

        # Avec un relevé frais (20 jours) en plus du relevé trop vieux (65 jours) :
        fresh = _past_readings(past_range, (60, 100, 140), NOW - pd.Timedelta(days=20))
        res_mixed = prevision.base_prices(loaded, market, stays, pd.concat([only_old, fresh]), NOW)
        self.assertAlmostEqual(res_mixed.loc[nights[5], "base"], 80.0, places=6)

    def test_missing_data_reasons_and_zero_dispo(self):
        nights = pd.date_range(TODAY, periods=10)
        market = _market(nights, (60, 100, 140))
        loaded = _loaded(nights, libre=10.0, dispo=25.0)

        # Aucun séjour PMS
        res_empty = prevision.base_prices(loaded, market, pd.DataFrame(), pd.DataFrame(), NOW)
        self.assertTrue(res_empty["base"].isna().all())
        self.assertEqual(set(res_empty["raison"]), {"Aucun séjour lu dans le PMS"})

        stays = pd.DataFrame([
            _stay(i + 1, nights[1], nights[2], NOW - pd.Timedelta(days=5), montant=80.0)
            for i in range(8)
        ])
        # Marché vide sur nuit 2, libre NaN sur nuit 3, dispo NaN sur nuit 4, dispo == 0 sur nuit 5
        market.loc[nights[2]] = np.nan
        loaded.loc[nights[3], "libre"] = np.nan
        loaded.loc[nights[4], "dispo"] = np.nan
        loaded.loc[nights[5], ["libre", "dispo"]] = [0.0, 0.0]

        res = prevision.base_prices(loaded, market, stays, pd.DataFrame(), NOW)
        self.assertTrue(pd.isna(res.loc[nights[2], "base"]))
        self.assertEqual(res.loc[nights[2], "raison"], "Pas assez de prix concurrents")
        self.assertTrue(pd.isna(res.loc[nights[3], "base"]))
        self.assertEqual(res.loc[nights[3], "raison"], "Chambres libres inconnues")
        self.assertTrue(pd.isna(res.loc[nights[4], "base"]))
        self.assertEqual(res.loc[nights[4], "raison"], "Chambres libres inconnues")
        self.assertAlmostEqual(res.loc[nights[5], "base"], 80.0, places=6)
        self.assertEqual(res.loc[nights[5], "raison"], "Ventes récentes, sans prévision de remplissage")

    def test_speed_365_nights_and_20000_room_nights(self):
        rng = np.random.default_rng(42)
        nights = pd.date_range(TODAY, periods=365)
        market = _market(nights, (60, 100, 140))
        loaded = _loaded(nights, libre=12.0, dispo=30.0)

        # 10 000 séjours de 2 nuits = 20 000 lignes dans by_night, répartis sur 400 jours.
        n_stays = 10_000
        offsets = rng.integers(-370, 30, size=n_stays)
        arrivee = TODAY + pd.to_timedelta(offsets, unit="D")
        depart = arrivee + pd.Timedelta(days=2)
        lead = rng.integers(1, 50, size=n_stays)
        reserve_le = arrivee - pd.to_timedelta(lead, unit="D")
        cancelled_mask = rng.random(n_stays) < 0.15
        annule_le = pd.Series(pd.NaT, index=range(n_stays), dtype="datetime64[ns]")
        annule_le[cancelled_mask] = reserve_le[cancelled_mask] + pd.Timedelta(days=1)

        stays = pd.DataFrame({
            "source": "pms",
            "reservation": np.arange(1, n_stays + 1),
            "rang": 0,
            "chambre": "101",
            "chambre_2c": True,
            "arrivee": arrivee,
            "depart": depart,
            "reserve_le": reserve_le,
            "annule_le": annule_le,
            "montant": 160.0,
        })
        past_range = pd.date_range(TODAY - pd.Timedelta(days=65), TODAY - pd.Timedelta(days=1))
        past_read = _past_readings(past_range, (60, 100, 140), NOW - pd.Timedelta(days=5))

        started = time.perf_counter()
        res = prevision.base_prices(loaded, market, stays, past_read, NOW)
        elapsed = time.perf_counter() - started

        self.assertEqual(len(res), 365)
        self.assertLess(elapsed, 5.0, f"trop lent : {elapsed:.2f} s")
        self.assertTrue(res["base"].notna().any())


if __name__ == "__main__":
    unittest.main()
