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

import requests
import schedule
from loguru import logger

from fakes import COMPETITORS, FakeWorksheet, FakeWubook, captured_logs, data_folder, night, use_worksheets
from hotelrates import history, scheduler, wubook_api
from hotelrates.adapters import sheets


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

    def test_unreachable_sheet_skips_the_run(self):
        error = requests.exceptions.ConnectTimeout("timed out")
        with patch.object(sheets, "open_worksheet", side_effect=error):
            with captured_logs() as logs:
                scheduler.watch_config("key", {})
        self.assertFalse([line for line in logs if line.startswith("ERROR")], logs)


class Feuille2(FakeWorksheet):
    """Follows Feuille1 through its formulas, like the real one."""

    def __init__(self, feuille1):
        self._feuille1 = feuille1
        super().__init__("Feuille2", [])

    @property
    def grid(self):
        prices = self._feuille1.column("Aroma").items()
        return [["  ", "2C"]] + [[day, value] for day, value in prices]

    @grid.setter
    def grid(self, rows):
        pass


class YieldRevenueTests(unittest.TestCase):
    def setUp(self):
        header = ["  ", "maj", "Dispo", "Libre", "Aroma", "ecart_TO", *COMPETITORS]
        competitors = [60, 70, 80, 90, 100, 110, 120]
        self.feuille1 = FakeWorksheet("Feuille1", [
            header,
            [night(100), "", 32, 1, 50, "", *competitors],
            [night(101)],
            [night(103), "non", 32, 1, 250, "", *competitors],
            [night(104), "", 32, 1, 3245, "", *competitors[:4], 4545, *competitors[5:]],
        ])
        self.wubook = FakeWubook(free_rooms=32)
        self.folder = self.enterContext(data_folder())
        self.enterContext(use_worksheets(self.feuille1, Feuille2(self.feuille1)))
        self.enterContext(self.wubook)

    def test_prices_go_from_the_sheet_to_wubook(self):
        with captured_logs() as logs:
            scheduler.yield_revenue("key")
        self.assertIn("INFO yield_revenue... DONE\n", logs)
        expected = {night(100): 82.5, night(103): 250, night(104): 82.5}
        self.assertEqual({day: value for (_, day), value in self.wubook.prices.items()}, expected)
        self.assertEqual(self.feuille1.column("Aroma"), expected | {night(101): ""})
        self.assertEqual(self.feuille1.column("Libre"), dict.fromkeys(expected, 32) | {night(101): 32})
        sent = history.my_prices()
        self.assertEqual(dict(zip(sent["nuit"].dt.strftime("%d/%m/%Y"), sent["prix"])), expected)

    def test_a_refusal_stops_the_cycle_and_is_logged(self):
        for method in ("fetch_rooms_values", "update_plan_prices"):
            self.wubook.refusals = {method: [-10, "Too many requests"]}
            with captured_logs() as logs:
                scheduler.yield_revenue("key")
            self.assertTrue([line for line in logs if line.startswith("ERROR") and "Too many" in line])
            self.assertNotIn("INFO yield_revenue... DONE\n", logs)
        self.assertTrue(history.my_prices().empty)

    def test_logs_never_show_the_wubook_token(self):
        self.wubook.refusals = {"fetch_rooms_values": [-1, "Wrong login"]}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            scheduler.setup_logging()
            scheduler.yield_revenue("key")
            logger.remove()
        logger.add(sys.stderr)
        journal = Path(self.folder, "automate.log").read_text(encoding="utf-8")
        for text in (output.getvalue(), journal):
            self.assertIn("yield_revenue... FAILED", text)
            self.assertIn("Wrong login", text)
            self.assertNotIn(wubook_api.token, text)

    def test_read_my_prices_failure_does_not_block_upload_or_update_go_reset(self):
        cfg = FakeWorksheet("config", [["config", "Nom", "value"], ["update_go", "Exécuter", True]])
        with (
            use_worksheets(self.feuille1, Feuille2(self.feuille1), cfg),
            patch.object(scheduler.internetPrice, "read_my_prices", side_effect=wubook_api.WubookError("refus lecture", -10, "refus lecture")),
            captured_logs() as logs,
        ):
            scheduler.watch_config("key", {"calcul": True, "channelManager": True, "dispo": True})
        expected = {night(100): 82.5, night(103): 250, night(104): 82.5}
        self.assertEqual({day: value for (_, day), value in self.wubook.prices.items()}, expected)
        self.assertIs(cfg.grid[1][2], False)
        self.assertIn("INFO UPDATE_GO... DONE\n", logs)
        self.assertTrue(any(line.startswith("ERROR read_my_prices... FAILED") for line in logs), logs)


if __name__ == "__main__":
    unittest.main()
