"""Relevé groupé demandé dans l'interface ; plusieurs scripts (threads) en parallèle ; un seul relevé groupé à la fois.

Chaque prix est enregistré aussitôt, donc un arrêt ne perd rien.
"""
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime

import pandas as pd
from loguru import logger

from . import history, veille_competitive

MAX_FAILURES = 10  # échecs de suite, tous scripts confondus : le site nous bloque sans doute, et l'automate utilise la même adresse IP
SECONDS = {"direct": 6, "xotelo": 4, "agoda": 12, "trip": 5, "booking": 4}  # durées mesurées le 27/12/2026 (booking : mesuré le 29/12/2026) ; direct : 1 s Reservit/SiteMinder, 14 s Accor
BROWSERS = ("agoda", "trip")  # Accor ouvre aussi Chromium, mais via le sémaphore de veille_competitive

_lock = threading.Lock()
_current = None


@dataclass(frozen=True)
class Target:
    night: date
    hotel: str  # Hotel.short
    adults: int
    booking: bool = False  # mon prix sur Booking, sans tirage au sort


@dataclass(frozen=True)
class Result:
    price: float | None
    source: str | None  # None = introuvable ou échec
    read_at: datetime
    failed: bool = False  # exception du site ou de la base

    @property
    def missing(self):
        return not self.failed and self.source is None


class AlreadyRunning(Exception):
    """Un relevé groupé tourne déjà."""


def estimate(count, scripts, delay, methods, booking=0) -> float:
    """Secondes prévues pour `count` relevés et `booking` relevés sur Booking."""
    total = booking * (delay + SECONDS["booking"])
    browsers = booking * SECONDS["booking"]
    if count:
        methods = list(methods)
        average = sum(SECONDS[method] for method in methods) / len(methods)
        total += count * (delay + average)
        browsers += count * sum(SECONDS[method] for method in methods if method in BROWSERS) / len(methods)
    return max(total / scripts, browsers / veille_competitive.MAX_BROWSERS)


class BulkFetch:
    def __init__(self, targets, hotels, scripts, delay, methods):
        self.targets = list(targets)
        self.hotels = hotels
        self.scripts = scripts
        self.delay = delay
        self.methods = tuple(methods)
        self.total = len(self.targets)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._queue = deque(self.targets)
        self._results = {}
        self._done = 0
        self._version = 0
        self._stopped = None
        self._failures = 0  # échecs de suite
        self._started = time.monotonic()
        self._alive = 0

    @property
    def results(self):
        with self._lock:
            return dict(self._results)

    @property
    def done(self):
        with self._lock:
            return self._done

    @property
    def version(self):
        with self._lock:
            return self._version

    @property
    def stopped(self):
        with self._lock:
            return self._stopped

    @property
    def running(self):
        with self._lock:
            return self._stopped is None and self._done < self.total

    def counts(self):
        """(prix trouvés, sans offre, introuvables, échecs)."""
        with self._lock:
            found = none = missing = failed = 0
            for result in self._results.values():
                if result.failed:
                    failed += 1
                elif result.missing:
                    missing += 1
                elif result.price is None:
                    none += 1
                else:
                    found += 1
            return found, none, missing, failed

    def remaining_seconds(self):
        with self._lock:
            left = self.total - self._done
            done = self._done
        if left <= 0:
            return 0.0
        if done >= self.scripts:
            elapsed = time.monotonic() - self._started
            return elapsed / done * left
        booking = sum(target.booking for target in self.targets)
        initial = estimate(self.total - booking, self.scripts, self.delay, self.methods, booking=booking)
        return initial * left / self.total

    def stop(self):
        """Arrêt demandé, sans effet si déjà terminé ou arrêté."""
        with self._lock:
            if self._stopped is not None or self._done >= self.total:
                return
            self._stopped = "asked"
            self._version += 1
        self._stop.set()

    def _launch(self):
        workers = min(self.scripts, self.total)
        self._alive = workers
        logger.info(f"Relevé groupé : {self.total} relevés, {workers} scripts")
        for rank in range(workers):
            threading.Thread(target=self._run, args=(rank,), daemon=True).start()

    def _run(self, rank):
        try:
            # Départs décalés, puis le délai après chaque relevé, sauf s'il ne reste rien.
            if self._stop.wait(self.delay * rank / self.scripts):
                return
            while True:
                with self._lock:
                    if self._stopped is not None or not self._queue:
                        return
                    target = self._queue.popleft()
                self._read(target)
                with self._lock:
                    leftover = bool(self._queue) and self._stopped is None
                if not leftover:
                    return
                if self._stop.wait(self.delay):
                    return
        finally:
            self._finished_worker()

    def _read(self, target):
        hotel = self.hotels[target.hotel]
        price, source, failed = None, None, False
        try:
            if target.booking:
                price, source = veille_competitive.fetch_booking(hotel, pd.Timestamp(target.night), target.adults)
            else:
                price, source = veille_competitive.fetch_reading(
                    hotel, pd.Timestamp(target.night), target.adults, self.methods,
                )
            if source is not None:
                history.save_competitor_price(target.night, target.hotel, price, source, target.adults)
        except Exception as error:
            logger.warning(f"Relevé {target.hotel} {target.night} ({target.adults} adultes) : {error}")
            price, source, failed = None, None, True
        self._record(target, price, source, failed)

    def _record(self, target, price, source, failed):
        with self._lock:
            stored = None if failed or source is None or price is None else float(price)
            self._results[target] = Result(stored, None if failed else source, datetime.now(), failed)
            self._done += 1
            self._version += 1
            if failed:
                self._failures += 1
                # Le dernier relevé de la liste, même en échec, veut dire que tout a été fait.
                if self._failures >= MAX_FAILURES and self._done < self.total and self._stopped is None:
                    self._stopped = "failures"
                    self._stop.set()
                    self._version += 1
            else:
                self._failures = 0

    def _finished_worker(self):
        with self._lock:
            self._alive -= 1
            last = self._alive == 0
        if last:
            found, none, missing, failed = self.counts()
            logger.info(
                f"Relevé groupé terminé : {found} prix, {none} sans offre, {missing} introuvables, {failed} échecs"
            )


def start(targets, hotels, scripts, delay, methods) -> BulkFetch:
    """Lance un relevé, ou lève AlreadyRunning s'il en tourne déjà un."""
    global _current
    targets = list(targets)
    if not targets:
        raise ValueError("Aucun relevé à faire")
    with _lock:
        if _current is not None and _current.running:
            raise AlreadyRunning()
        run = BulkFetch(targets, hotels, scripts, delay, methods)
        _current = run
        run._launch()
        return run


def current() -> BulkFetch | None:
    with _lock:
        return _current
