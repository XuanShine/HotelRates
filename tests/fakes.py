"""In-memory stand-ins for the WuBook account, and helpers to fill the database."""
import atexit
import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch
from xmlrpc.server import SimpleXMLRPCServer

from loguru import logger

from hotelrates import database, history, wubook_api
from hotelrates.models import Hotel, Settings

# The history, the journal and the sessions of the tests never go to the project folder.
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="hotelrates-tests-")
os.environ["NICEGUI_STORAGE_PATH"] = os.path.join(os.environ["DATA_DIR"], "sessions")
atexit.register(shutil.rmtree, os.environ["DATA_DIR"], ignore_errors=True)


# Competitors that count in the price, in a new database.
COMPETITORS = [hotel.short for hotel in database.first_hotels() if hotel.concurrent]


def change_settings(**changes):
    """What the settings page of the interface saves."""
    with database.open_session() as session:
        session.get(Settings, 1).sqlmodel_update(changes)


def use_hotels(**trip_keys):
    """Make a new database hold my hotel and these competitors, given as short=TripAdvisor id."""
    return patch_first_hotels([
        Hotel(id="panorama", name="Hotel Panorama", short="Aroma", id_tripadvisor="g187224-d219923", mon_hotel=True, chambres=32),
        *[
            Hotel(id=short.lower(), name=short, short=short, id_tripadvisor=trip_key, concurrent=True)
            for short, trip_key in trip_keys.items()
        ],
    ])


def patch_first_hotels(hotels):
    return patch.object(database, "first_hotels", lambda: hotels)


def night(offset):
    """The night `offset` days from today, as displayed."""
    return (datetime.now() + timedelta(days=offset)).strftime("%d/%m/%Y")


def iso(offset):
    return (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")


def fill_readings(nights, hotels=None, price=80, source="xotelo"):
    """Public 2-adult readings for these nights and hotels."""
    hotels = hotels or COMPETITORS
    read_at = history._now()
    rows = []
    for night_ in nights:
        for rank, hotel in enumerate(hotels):
            value = price[rank] if isinstance(price, (list, tuple)) else price
            rows.append(history._price_row(read_at, night_, hotel, value, source))
    history._save(prices=rows)


def fill_choices(nights, **changes):
    database.save_choices(nights, **changes)


def seed_nights(count=4, competitors=None, free=20, price=80, rules=None, notes=None):
    """Fill coming nights so the interface can show prices, occupancy and rules."""
    import pandas as pd
    database.fill_database()
    nights = pd.date_range(pd.Timestamp.now().normalize(), periods=count)
    fill_readings(nights, competitors or COMPETITORS, [60, 70, 80, 90, 100, 110, 120])
    rules = rules or {}
    notes = notes or {}
    for night_ in nights:
        key = night_.strftime("%Y-%m-%d")
        if key in rules or night_ in rules or key in notes or night_ in notes:
            database.save_choices(
                [night_],
                maj=rules.get(night_, rules.get(key, "")),
                note=notes.get(night_, notes.get(key, "")),
            )
    history.save_my_nights(pd.DataFrame({
        "prix": price, "libre": free, "dispo": 32, "maj": "", "event": "",
    }, index=nights))
    return nights


def fill_night_state(nights, **columns):
    """Last known state of my nights, as the scheduler records it."""
    history.save_my_nights(_nights_frame(nights, **columns))


def _nights_frame(nights, **columns):
    import pandas as pd
    index = pd.DatetimeIndex(pd.to_datetime(list(nights)))
    data = {"libre": 32, "dispo": 32, "maj": "", "event": "", "prix": float("nan")} | columns
    return pd.DataFrame(data, index=index)


class FakeWubook:
    """A WuBook account behind a real XML-RPC server. Inside `with`, the project uses it."""

    def __init__(self, free_rooms=32):
        self.free_rooms = free_rooms
        self.prices = {}  # {(room, date): price}
        self.updates = []  # (room, first date, prices) of every update
        self.refusals = {}  # {method: [code, message]}
        self.rooms = [
            {
                "id": 329039, "name": "Double économique", "shortname": "2C",
                "occupancy": 2, "men": 2, "children": 0, "subroom": 0, "anchorate": 0,
            },
            {
                "id": 405127, "name": "Single économique", "shortname": "sstd",
                "occupancy": 1, "men": 1, "children": 0, "subroom": 329039, "anchorate": 329039,
            },
            {
                "id": 469743, "name": "Familiale", "shortname": "fblc",
                "occupancy": 3, "men": 2, "children": 1, "subroom": 0,
            },
        ]

    def __enter__(self):
        self._server = SimpleXMLRPCServer(("127.0.0.1", 0), logRequests=False)
        self._server.register_instance(self)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self._thread.start()
        self._patch = patch.multiple(
            wubook_api,
            url=f"http://127.0.0.1:{self._server.server_address[1]}/",
            token="the-token", lcode="1",
            RPC_TIMEOUT=5, RPC_BACKOFF_SECONDS=0,
        )
        self._patch.start()
        return self

    def __exit__(self, *exc_info):
        self._patch.stop()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def _dispatch(self, method, params):
        if params[0] != "the-token":
            return [-1, "Wrong token"]
        return self.refusals.get(method) or [0, getattr(self, method)(*params)]

    def fetch_rooms(self, token, lcode):
        return self.rooms

    def fetch_rooms_values(self, token, lcode, dfrom, dto):
        free = {"329039": self.free_rooms}
        days = len(self._days(dfrom, dto))
        return {room: [{"avail": free.get(room, 0)}] * days for room in wubook_api.type_room}

    def fetch_plan_prices(self, token, lcode, pid, dfrom, dto, rooms):
        days = self._days(dfrom, dto)
        return {str(room): [self.prices.get((str(room), day), 0.0) for day in days] for room in rooms}

    def update_plan_prices(self, token, lcode, pid, dfrom, prices):
        for room, values in prices.items():
            self.updates.append((room, dfrom, values))
            last = datetime.strptime(dfrom, "%d/%m/%Y") + timedelta(days=len(values) - 1)
            for day, value in zip(self._days(dfrom, last.strftime("%d/%m/%Y")), values):
                self.prices[room, day] = value
        return "Ok"

    @staticmethod
    def _days(dfrom, dto):
        first, last = (datetime.strptime(day, "%d/%m/%Y") for day in (dfrom, dto))
        return [
            (first + timedelta(days=offset)).strftime("%d/%m/%Y")
            for offset in range((last - first).days + 1)
        ]


@contextmanager
def data_folder():
    """An empty data folder inside `with`, without PMS credentials from the environment."""
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, DATA_DIR=folder):
        os.environ.pop("PMS_URL", None)
        os.environ.pop("PMS_API_KEY", None)
        yield folder


@contextmanager
def captured_logs():
    """List of the "LEVEL message" lines logged inside `with`."""
    lines = []
    handler = logger.add(lines.append, format="{level} {message}", backtrace=False, diagnose=False)
    try:
        yield lines
    finally:
        logger.remove(handler)
