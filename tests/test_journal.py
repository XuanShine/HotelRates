"""The interface reads in the journal which jobs succeeded and why the others failed."""
import contextlib
import io
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from loguru import logger

from fakes import FakeWorksheet, data_folder, night, use_worksheets
from hotelrates import journal, scheduler, veille_competitive
from hotelrates.wubook_api import WubookError


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(data_folder()))

    @contextlib.contextmanager
    def scheduler_logs(self):
        with contextlib.redirect_stdout(io.StringIO()):
            scheduler.setup_logging()
            try:
                yield
            finally:
                logger.remove()
                logger.add(sys.stderr)

    def test_no_journal_yet(self):
        self.assertEqual(journal.read_entries(), [])
        with patch.dict("os.environ", DATA_DIR=str(self.folder / "absent")):
            self.assertEqual(journal.read_entries(), [])

    def test_success_and_failure_of_a_job(self):
        sheet = FakeWorksheet("Feuille1", [["  ", "maj", "LaPoste"], [night(0), "", 70]])
        hotels = FakeWorksheet("configHotelsConcurrents", [["nom", "clé"], ["LaPoste", "g1-d1"]])
        with self.scheduler_logs(), use_worksheets(sheet, hotels):
            with patch.object(veille_competitive, "fetch_price", return_value=(75, "xotelo")):
                scheduler.schedule_find_price_today("key")
            with patch.object(veille_competitive, "fetch_price", side_effect=WubookError("page introuvable")):
                scheduler.schedule_update_random_price("key", 30)
            scheduler.cleanup("key")

        entries = journal.read_entries()
        states = journal.job_states(entries)
        self.assertEqual(set(states), {"find_price_today", "update_random_price", "cleanup"})
        self.assertEqual([states[name]["ok"] for name in ("find_price_today", "update_random_price")], [True, False])
        self.assertLess(datetime.now() - states["find_price_today"]["done"], timedelta(minutes=1))
        self.assertNotIn("failed", states["find_price_today"])
        self.assertNotIn("done", states["update_random_price"])
        self.assertEqual(states["update_random_price"]["reason"], "WubookError: page introuvable")
        error, = [entry for entry in entries if entry["level"] == "ERROR"]
        self.assertIn("Traceback", error["details"])

    def test_a_stuck_job_is_a_failure(self):
        with self.scheduler_logs(), patch("os._exit"):
            scheduler._stop_stuck_process("find_price_today")
        state = journal.job_states(journal.read_entries())["find_price_today"]
        self.assertIn("stuck for 3600 s", state["reason"])

    def test_the_previous_file_is_read_after_a_rotation(self):
        line = "2026-12-26 10:00:{:02} | INFO     | hotelrates.scheduler:cleanup:1 - message | {}\n"
        (self.folder / "automate.2026-12-26_10-00-05_000001.log").write_text(line.format(1, "un"), "utf-8")
        (self.folder / "automate.log").write_text(line.format(2, "deux"), "utf-8")
        self.assertEqual([entry["message"] for entry in journal.read_entries()], ["message | un", "message | deux"])

    def test_a_protected_folder_does_not_stop_the_scheduler(self):
        blocked = self.folder / "fichier"
        blocked.write_text("")
        with patch.dict("os.environ", DATA_DIR=str(blocked)), self.scheduler_logs():
            logger.info("toujours là")


if __name__ == "__main__":
    unittest.main()
