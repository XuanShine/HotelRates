"""Grouped readings: every target once, several scripts at a time, a stop that loses nothing."""
import sys
import threading
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import captured_logs, data_folder
from hotelrates import bulk_fetch, database, history, veille_competitive
from hotelrates.bulk_fetch import Target


def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


class BulkFetchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        database.fill_database()
        self.hotels = {hotel.short: hotel for hotel in database.read_hotels()}
        self.addCleanup(self.stop_runs)

    def stop_runs(self):
        run = bulk_fetch.current()
        if run is not None:
            run.stop()
            wait_until(lambda: run._alive == 0)
        bulk_fetch._current = None

    def targets(self, count, hotel="LaPoste", adults=2, first=0):
        start = date.today() + timedelta(days=first)
        return [Target(start + timedelta(days=offset), hotel, adults) for offset in range(count)]

    def start(self, targets, scripts=1, delay=0, fetch=None, methods=("xotelo",)):
        fetch = fetch or (lambda hotel, night, adults, methods: (80, "xotelo"))
        patcher = patch.object(veille_competitive, "fetch_reading", side_effect=fetch)
        patcher.start()
        self.addCleanup(patcher.stop)
        return bulk_fetch.start(targets, self.hotels, scripts, delay, methods)

    def test_each_target_is_read_once_and_saved_with_adults_and_source(self):
        seen = []

        def fetch(hotel, night, adults, methods):
            seen.append((hotel.short, pd_day(night), adults))
            return (90 + adults, "agoda" if adults == 2 else "xotelo")

        targets = [
            Target(date.today(), "LaPoste", 2),
            Target(date.today(), "LaPoste", 3),
            Target(date.today() + timedelta(days=1), "Casabella", 2),
        ]
        run = self.start(targets, scripts=2, delay=0, fetch=fetch)
        wait_until(lambda: not run.running)
        self.assertEqual(sorted(seen), sorted((target.hotel, target.night.isoformat(), target.adults) for target in targets))
        self.assertEqual(run.done, 3)
        self.assertEqual(run.counts(), (3, 0, 0, 0))
        saved = history.find_prices(sent=False)
        rows = {(row["hotel"], row["nuit"], row["adulte"], row["source"], row["prix"]) for row in saved}
        self.assertEqual(rows, {
            ("LaPoste", date.today().isoformat(), 2, "agoda", 92.0),
            ("LaPoste", date.today().isoformat(), 3, "xotelo", 93.0),
            ("Casabella", (date.today() + timedelta(days=1)).isoformat(), 2, "agoda", 92.0),
        })

    def test_three_scripts_run_at_the_same_time(self):
        barrier = threading.Barrier(3)

        def fetch(hotel, night, adults, methods):
            barrier.wait(timeout=2)
            return 70, "xotelo"

        run = self.start(self.targets(3), scripts=3, delay=0, fetch=fetch)
        wait_until(lambda: not run.running)
        self.assertEqual(run.counts(), (3, 0, 0, 0))

    def test_a_script_waits_the_delay_between_two_readings(self):
        stamps = []

        def fetch(hotel, night, adults, methods):
            stamps.append(time.monotonic())
            return 70, "xotelo"

        run = self.start(self.targets(2), scripts=1, delay=0.25, fetch=fetch)
        wait_until(lambda: not run.running)
        self.assertEqual(len(stamps), 2)
        self.assertGreaterEqual(stamps[1] - stamps[0], 0.25)

    def test_the_last_reading_is_not_followed_by_the_delay(self):
        started = time.monotonic()
        run = self.start(self.targets(1), scripts=1, delay=30)
        wait_until(lambda: not run.running, timeout=2)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(run.done, 1)

    def test_stop_interrupts_a_long_wait_and_allows_another_start(self):
        run = self.start(self.targets(3), scripts=1, delay=30)
        wait_until(lambda: run.done == 1)
        begun = time.monotonic()
        run.stop()
        self.assertFalse(run.running)
        self.assertEqual(run.stopped, "asked")
        wait_until(lambda: run.done == 1, timeout=1)
        self.assertLess(time.monotonic() - begun, 2)
        self.assertEqual(len(run.results), 1)
        again = self.start(self.targets(1, first=10), scripts=1, delay=0)
        wait_until(lambda: not again.running)
        self.assertEqual(again.counts(), (1, 0, 0, 0))

    def test_a_script_stuck_in_a_reading_does_not_block_a_new_start_after_stop(self):
        entered = threading.Event()
        release = threading.Event()

        def stuck(hotel, night, adults, methods):
            entered.set()
            release.wait(5)
            return 70, "xotelo"

        run = self.start(self.targets(2), scripts=1, delay=0, fetch=stuck)
        self.assertTrue(entered.wait(2))
        run.stop()
        self.assertFalse(run.running)
        with patch.object(veille_competitive, "fetch_reading", return_value=(88, "xotelo")):
            again = bulk_fetch.start(self.targets(1, first=8), self.hotels, 1, 0, ("xotelo",))
            wait_until(lambda: not again.running)
        self.assertEqual(again.counts(), (1, 0, 0, 0))
        release.set()
        wait_until(lambda: run.done == 1)

    def test_a_failure_is_not_saved(self):
        def fail(hotel, night, adults, methods):
            raise veille_competitive.NoAnswer()

        run = self.start(self.targets(1), fetch=fail)
        wait_until(lambda: not run.running)
        self.assertEqual(run.counts(), (0, 0, 0, 1))
        self.assertTrue(history.competitor_prices().empty)

    def test_a_missing_price_is_not_saved_and_resets_consecutive_failures(self):
        answers = [veille_competitive.NoAnswer()] * 9 + [(0, None)] + [veille_competitive.NoAnswer()] * 10 + [(80, "xotelo")]

        def fetch(hotel, night, adults, methods):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        run = self.start(self.targets(21), scripts=1, delay=0, fetch=fetch)
        wait_until(lambda: not run.running)
        self.assertEqual(run.stopped, "failures")
        self.assertEqual(run.counts(), (0, 0, 1, 19))
        self.assertTrue(history.competitor_prices().empty)

    def test_ten_failures_in_a_row_stop_the_run_unless_everything_was_read(self):
        def fail(hotel, night, adults, methods):
            raise veille_competitive.NoAnswer()

        run = self.start(self.targets(12), scripts=1, delay=0, fetch=fail)
        wait_until(lambda: not run.running)
        self.assertEqual(run.stopped, "failures")
        self.assertEqual(run.done, bulk_fetch.MAX_FAILURES)
        self.stop_runs()

        answers = [veille_competitive.NoAnswer()] * 9 + [(None, "xotelo")] + [veille_competitive.NoAnswer()] * 10
        answers += [(80, "xotelo")] * 2

        def fetch(hotel, night, adults, methods):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        run = self.start(self.targets(22), scripts=1, delay=0, fetch=fetch)
        wait_until(lambda: not run.running)
        self.assertEqual(run.stopped, "failures")
        self.assertEqual(run.counts(), (0, 1, 0, 19))
        self.stop_runs()

        run = self.start(self.targets(10), scripts=1, delay=0, fetch=fail)
        wait_until(lambda: not run.running)
        self.assertIsNone(run.stopped)
        self.assertEqual(run.done, 10)

    def test_a_save_error_counts_as_a_failure_and_the_run_goes_on(self):
        calls = {"n": 0}

        def save(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("disque plein")
            return 1

        with patch.object(history, "save_competitor_price", side_effect=save), captured_logs() as logs:
            run = self.start(self.targets(2), scripts=1, delay=0)
            wait_until(lambda: not run.running)
        self.assertEqual(run.counts(), (1, 0, 0, 1))
        self.assertTrue(any("disque plein" in line for line in logs), logs)

    def test_a_second_start_is_refused_while_a_run_is_going(self):
        entered = threading.Event()
        release = threading.Event()

        def stuck(hotel, night, adults, methods):
            entered.set()
            release.wait(5)
            return 70, "xotelo"

        self.start(self.targets(1), fetch=stuck)
        self.assertTrue(entered.wait(2))
        with self.assertRaises(bulk_fetch.AlreadyRunning):
            bulk_fetch.start(self.targets(1, first=3), self.hotels, 1, 0, ("xotelo",))
        release.set()
        wait_until(lambda: not bulk_fetch.current().running)

    def test_an_empty_list_is_refused(self):
        with self.assertRaises(ValueError):
            bulk_fetch.start([], self.hotels, 1, 0, ("xotelo",))

    def test_estimate_with_and_without_a_browser_method(self):
        self.assertEqual(bulk_fetch.estimate(3, 3, 2, ("xotelo",)), 6)
        browser = bulk_fetch.estimate(3, 3, 2, ("agoda",))
        self.assertEqual(browser, 3 * max((2 + 12) / 3, 12 / 1 / veille_competitive.MAX_BROWSERS))
        mixed = bulk_fetch.estimate(6, 2, 1, ("xotelo", "agoda", "trip"))
        average = (4 + 12 + 5) / 3
        self.assertEqual(mixed, 6 * max((1 + average) / 2, (12 + 5) / 3 / veille_competitive.MAX_BROWSERS))
        self.assertEqual(
            bulk_fetch.estimate(0, 3, 2, (), booking=6),
            max(6 * (2 + 4) / 3, 6 * 4 / veille_competitive.MAX_BROWSERS),
        )
        self.assertEqual(
            bulk_fetch.estimate(4, 2, 1, ("xotelo",), booking=2),
            max((4 * (1 + 4) + 2 * (1 + 4)) / 2, (2 * 4) / veille_competitive.MAX_BROWSERS),
        )

    def test_booking_target_calls_fetch_booking_and_keeps_xotelo_same_night(self):
        day = date.today()
        targets = [
            Target(day, "Aroma", 2),
            Target(day, "Aroma", 2, booking=True),
        ]
        booking_calls = []

        def fake_booking(hotel, night, adults):
            booking_calls.append((hotel.short, pd_day(night), adults))
            return 73.4, "booking"

        with (
            patch.object(history, "_now", return_value="2026-12-29 10:00:00"),
            patch.object(veille_competitive, "fetch_reading", return_value=(85, "xotelo")) as reading,
            patch.object(veille_competitive, "fetch_booking", side_effect=fake_booking),
        ):
            run = bulk_fetch.start(targets, self.hotels, scripts=2, delay=0, methods=("xotelo",))
            wait_until(lambda: not run.running)
        self.assertEqual(reading.call_count, 1)
        self.assertEqual(booking_calls, [("Aroma", day.isoformat(), 2)])
        self.assertEqual(run.counts(), (2, 0, 0, 0))
        saved = history.find_prices(first=day, last=day, hotel="Aroma", adults=2)
        self.assertEqual({row["source"]: row["prix"] for row in saved}, {"xotelo": 85.0, "booking": 73.4})

    def test_booking_only_never_calls_fetch_reading(self):
        day = date.today()
        targets = [Target(day, "Aroma", 2, booking=True)]
        with (
            patch.object(veille_competitive, "fetch_reading", side_effect=AssertionError("must not call fetch_reading")),
            patch.object(veille_competitive, "fetch_booking", return_value=(73.4, "booking")),
        ):
            run = bulk_fetch.start(targets, self.hotels, scripts=1, delay=0, methods=())
            wait_until(lambda: not run.running)
        self.assertEqual(run.counts(), (1, 0, 0, 0))
        self.assertEqual(history.my_booking_prices(day, day, adults=2)["prix"].tolist(), [73.4])


def pd_day(night):
    return night.strftime("%Y-%m-%d") if hasattr(night, "strftime") else str(night)[:10]


if __name__ == "__main__":
    unittest.main()
