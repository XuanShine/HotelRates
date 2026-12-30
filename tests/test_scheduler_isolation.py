"""A failed or stuck scheduler cycle must not block the jobs that are also due."""
import contextlib
import datetime
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd
import requests
import schedule
from loguru import logger

from fakes import COMPETITORS, FakeWubook, captured_logs, change_settings, data_folder, fill_choices, fill_readings, night
from hotelrates import database, history, pms, price, scheduler, wubook_api
from hotelrates.nights import calendar
from hotelrates.wubook_api import SOLD_ROOM


class SchedulerIsolationTests(unittest.TestCase):
    def setUp(self):
        schedule.clear()

    def tearDown(self):
        schedule.clear()

    def test_failed_job_does_not_block_the_next_job_or_the_next_cycle(self):
        calls = []

        def boom():
            calls.append("boom")
            raise RuntimeError("cycle failed")

        def ok():
            calls.append("ok")

        failed = schedule.every(10).minutes.do(boom)
        healthy = schedule.every(10).minutes.do(ok)
        past = datetime.datetime.now() - datetime.timedelta(seconds=1)
        failed.next_run = past
        healthy.next_run = past

        scheduler.run_due_jobs()

        self.assertEqual(calls, ["boom", "ok"])
        self.assertFalse(failed.should_run)
        self.assertFalse(healthy.should_run)
        self.assertGreater(failed.next_run, datetime.datetime.now())

        calls.clear()
        scheduler.run_due_jobs()
        self.assertEqual(calls, [])

    def test_a_stuck_job_stops_the_process(self):
        code = """
import datetime, time, schedule
from hotelrates import scheduler
scheduler.setup_logging()
job = schedule.every(10).minutes.do(time.sleep, 60)
job.next_run = datetime.datetime.now()
scheduler.run_due_jobs()
"""
        result = subprocess.run(
            [sys.executable, "-c", code],
            env=os.environ | {"PYTHONPATH": str(ROOT / "src"), "MAX_JOB_SECONDS": "0.2"},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("sleep... FAILED: stuck for 0.2 s", result.stdout)


class YieldRevenueTests(unittest.TestCase):
    def setUp(self):
        self.wubook = FakeWubook(free_rooms=32)
        self.folder = self.enterContext(data_folder())
        self.enterContext(self.wubook)
        database.fill_database()
        change_settings(jours_vente=10)
        nights = calendar(10)
        fill_readings(nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
        fill_choices([nights[3]], maj="non")
        history.save_my_nights(pd.DataFrame(
            {"prix": [250], "libre": [32], "dispo": [32], "maj": ["non"], "event": [""]},
            index=[nights[3]],
        ))

    def test_prices_go_from_the_database_to_wubook(self):
        with captured_logs() as logs:
            scheduler.yield_revenue()
        self.assertIn("INFO yield_revenue... DONE\n", logs)
        sent = {day: value for (_, day), value in self.wubook.prices.items()}
        self.assertNotIn(night(3), sent)  # non is not sent
        self.assertIn(night(0), sent)
        self.assertFalse(history.my_prices().empty)

    def test_a_refusal_stops_the_cycle_and_is_logged(self):
        for method in ("fetch_rooms_values", "update_plan_prices"):
            self.wubook.refusals = {method: [-10, "Too many requests"]}
            with captured_logs() as logs:
                scheduler.yield_revenue()
            self.assertTrue([line for line in logs if line.startswith("ERROR") and "Too many" in line])
            self.assertNotIn("INFO yield_revenue... DONE\n", logs)

    def test_logs_never_show_the_wubook_token(self):
        self.wubook.refusals = {"fetch_rooms_values": [-1, "Wrong login"]}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            scheduler.setup_logging()
            scheduler.yield_revenue()
            logger.remove()
        logger.add(sys.stderr)
        journal = Path(self.folder, "automate.log").read_text(encoding="utf-8")
        for text in (output.getvalue(), journal):
            self.assertIn("yield_revenue... FAILED", text)
            self.assertIn("Wrong login", text)
            self.assertNotIn(wubook_api.token, text)

    def test_read_my_prices_failure_does_not_block_upload_or_update_go_done(self):
        database.ask_update()
        with (
            patch.object(scheduler.internetPrice, "read_my_prices", side_effect=wubook_api.WubookError("refus lecture", -10, "refus lecture")),
            patch.object(scheduler.veille_competitive, "fetch_price", return_value=(80, "xotelo")),
            captured_logs() as logs,
        ):
            scheduler.watch_requests()
        self.assertTrue(self.wubook.prices)
        self.assertIn("INFO UPDATE_GO... DONE\n", logs)
        self.assertTrue(any(line.startswith("ERROR read_my_prices... FAILED") for line in logs), logs)
        self.assertFalse(database.take_requests())

    def test_a_broken_choices_table_sends_nothing(self):
        history.db_path().write_bytes(b"ceci n'est pas une base SQLite" * 100)
        with captured_logs() as logs:
            scheduler.yield_revenue()
        self.assertEqual(self.wubook.updates, [])
        self.assertTrue(any("FAILED" in line for line in logs), logs)

    def test_a_choice_saved_during_the_computation_survives(self):
        nights = calendar(10)
        target = nights[1]
        real = price.prix_concurrents

        def during(releves, nuits, maintenant=None):
            database.save_choices([target], maj="[95]", note="Festival")
            return real(releves, nuits, maintenant)

        with patch.object(scheduler.price, "prix_concurrents", side_effect=during), captured_logs():
            scheduler.yield_revenue()
        choice = database.read_choices()[target.strftime("%Y-%m-%d")]
        self.assertEqual((choice.maj, choice.note), ("[95]", "Festival"))
        self.wubook.prices.clear()
        self.wubook.updates.clear()
        with captured_logs():
            scheduler.yield_revenue()
        self.assertEqual(self.wubook.prices.get((SOLD_ROOM, night(1))), 95.0)

    def test_365_nights_skip_missing_and_frozen_prices(self):
        change_settings(jours_vente=365, jours_suivis=90)
        nights = calendar(365)
        fill_readings(nights[:5], COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
        fill_choices([nights[1]], maj="non")
        with captured_logs():
            scheduler.yield_revenue()
        sent = {day for (_, day), _ in self.wubook.prices.items()}
        self.assertNotIn(night(1), sent)
        self.assertTrue(night(0) in sent)
        self.assertNotIn(night(20), sent)

    def test_closed_rooms_reduce_dispo_and_survive_pms_outage(self):
        change_settings(jours_vente=95)
        nights = calendar(95)
        target = nights[90]
        fill_readings([target], COMPETITORS, [60, 70, 80, 90, 100, 110, 120])

        self.wubook.free_rooms = 32
        with captured_logs():
            scheduler.yield_revenue()
        empty_price = self.wubook.prices[SOLD_ROOM, night(90)]

        self.wubook.free_rooms = 25
        self.wubook.prices.clear()
        with (
            patch.object(pms, "configured", return_value=True),
            patch.object(pms, "closed_rooms", return_value=pd.Series(7.0, index=nights)),
            captured_logs(),
        ):
            scheduler.yield_revenue()
        self.assertEqual(self.wubook.prices[SOLD_ROOM, night(90)], empty_price)
        state = history.my_nights(target, target).iloc[-1]
        self.assertEqual((state["libre"], state["dispo"]), (25, 25))
        self.assertEqual(price.calcul_ecart(90, state["libre"], state["dispo"]), price.calcul_ecart(90, 32, 32))

        self.wubook.prices.clear()
        with (
            patch.object(pms, "configured", return_value=True),
            patch.object(pms, "closed_rooms", side_effect=requests.ConnectionError("PMS en panne")),
            captured_logs() as logs,
        ):
            scheduler.yield_revenue()
        self.assertIn("INFO yield_revenue... DONE\n", logs)
        self.assertEqual(self.wubook.prices[SOLD_ROOM, night(90)], empty_price)
        self.assertEqual(history.my_nights(target, target).iloc[-1]["dispo"], 25)


class ExactPriceTests(unittest.TestCase):
    def test_sparse_readings_send_the_exact_filled_prices(self):
        with data_folder(), FakeWubook(free_rooms=32) as wubook:
            database.fill_database()
            change_settings(jours_vente=105)
            nights = calendar(105)
            fill_readings([nights[100], nights[103], nights[104]], COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
            history.save_competitor_price(nights[104], "IbisCannes", 4545, "xotelo")
            fill_choices([nights[103]], maj="non")
            with captured_logs():
                scheduler.yield_revenue()
            sent = {day: value for (room, day), value in wubook.prices.items() if room == SOLD_ROOM}
            expected = {night(100): 82.5, night(101): 82.5, night(102): 82.5, night(104): 82.5}
            self.assertEqual(sent, expected)
            mine = history.my_prices()
            recorded = {
                pd.Timestamp(row.nuit).strftime("%d/%m/%Y"): row.prix
                for row in mine.itertuples()
            }
            self.assertEqual(recorded, expected)


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        database.fill_database()

    def test_a_request_runs_once_and_is_removed_even_if_a_step_fails(self):
        database.ask_update()
        database.ask_update()
        with (
            FakeWubook(),
            patch.object(scheduler, "find_price_today", side_effect=RuntimeError("échec")),
            captured_logs() as logs,
        ):
            scheduler.watch_requests()
        self.assertTrue(any("UPDATE_GO..." in line for line in logs), logs)
        self.assertFalse(database.take_requests())
        with captured_logs() as logs:
            scheduler.watch_requests()
        self.assertFalse(any("UPDATE_GO" in line for line in logs), logs)


class TryPriceV2Tests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.wubook = self.enterContext(FakeWubook(free_rooms=32))
        database.fill_database()
        change_settings(jours_vente=5)
        pms._last_full = None

    def tearDown(self):
        pms._last_full = None

    def test_without_key_does_nothing(self):
        with patch.dict(os.environ, PMS_URL="", PMS_API_KEY=""), captured_logs() as logs:
            scheduler.try_price_v2()
        self.assertEqual(logs, [])
        self.assertTrue(history.last_trial().empty)
        self.assertEqual(self.wubook.updates, [])

    def test_pms_failure_is_logged_and_sends_nothing(self):
        with (
            patch.dict(os.environ, PMS_URL="https://pms.example/api/v1", PMS_API_KEY="secret-key"),
            patch.object(pms, "update_stays", side_effect=RuntimeError("PMS en panne")),
            captured_logs() as logs,
        ):
            scheduler.try_price_v2()
        self.assertTrue(any("try_price_v2... FAILED" in line for line in logs), logs)
        self.assertEqual(self.wubook.updates, [])

    def test_successful_trial_never_updates_wubook(self):
        nights = calendar(5)
        fill_readings(nights, COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
        with (
            patch.dict(os.environ, PMS_URL="https://pms.example/api/v1", PMS_API_KEY="secret-key"),
            patch.object(pms, "update_stays", return_value=0),
            patch.object(pms, "rooms_on_sale", return_value=pd.Series(36.0, index=nights)),
            captured_logs() as logs,
        ):
            scheduler.try_price_v2()
        self.assertIn("INFO try_price_v2... DONE\n", logs)
        self.assertEqual(len(history.last_trial()), 5)
        self.assertEqual(self.wubook.updates, [])


if __name__ == "__main__":
    unittest.main()
