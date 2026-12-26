"""In-memory stand-ins for the Google Sheet and the WuBook account."""
import atexit
import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from xmlrpc.server import SimpleXMLRPCServer

from gspread.utils import a1_to_rowcol, fill_gaps
from loguru import logger

from hotelrates import database, wubook_api
from hotelrates.adapters import sheets
from hotelrates.models import Hotel, Settings

# The history, the journal and the sessions of the tests never go to the project folder.
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="hotelrates-tests-")
os.environ["NICEGUI_STORAGE_PATH"] = os.path.join(os.environ["DATA_DIR"], "sessions")
atexit.register(shutil.rmtree, os.environ["DATA_DIR"], ignore_errors=True)


# Columns of the Sheet that count in the price, in a new database.
COMPETITORS = [hotel.short for hotel in database.first_hotels() if hotel.concurrent]


def change_settings(**changes):
    """What the settings page of the interface saves."""
    with database.open_session() as session:
        session.get(Settings, 1).sqlmodel_update(changes)


def use_hotels(**trip_keys):
    """Make a new database hold my hotel and these competitors, given as column=TripAdvisor id."""
    return patch.object(database, "first_hotels", lambda: [
        Hotel(id="panorama", name="Hotel Panorama", short="Aroma", id_tripadvisor="g187224-d219923", mon_hotel=True),
        *[
            Hotel(id=short.lower(), name=short, short=short, id_tripadvisor=trip_key, concurrent=True)
            for short, trip_key in trip_keys.items()
        ],
    ])


def night(offset):
    """The night `offset` days from today, as the Sheet displays it."""
    return (datetime.now() + timedelta(days=offset)).strftime("%d/%m/%Y")


def _without_trailing(items, is_blank):
    items = list(items)
    while items and is_blank(items[-1]):
        items.pop()
    return items


class FakeWorksheet:
    """The gspread.Worksheet methods the project uses, on a list of rows."""

    def __init__(self, title, grid):
        self.title = title
        self.grid = [list(row) for row in grid]
        self.written = []  # (row, col) of every cell sent, 1-based
        self.spreadsheet = SimpleNamespace(
            values_get=lambda *args, **kwargs: {"values": self.get()}
        )

    row_count = property(lambda self: len(self.grid))
    col_count = property(lambda self: max(map(len, self.grid)))

    def get(self, **options):
        # Like the API, leave out trailing blank cells and trailing blank rows.
        rows = [_without_trailing(row, lambda value: value == "") for row in self.grid]
        return _without_trailing(rows, lambda row: not row)

    def get_all_values(self):
        return fill_gaps([[str(value) for value in row] for row in self.get()])

    def row_values(self, row):
        return _without_trailing(self.grid[row - 1], lambda value: value == "")

    def add_cols(self, count):
        pass

    def resize(self, rows=None, cols=None):
        pass

    def update_cell(self, row, col, value):
        line = self.grid[row - 1]
        line += [""] * (col - len(line))
        line[col - 1] = value
        self.written.append((row, col))

    def update_cells(self, cells, **options):
        for cell in cells:
            self.update_cell(cell.row, cell.col, cell.value)

    def update(self, values, range_name, **options):
        first_row, first_col = a1_to_rowcol(range_name)
        for row, line in enumerate(values, first_row):
            for col, value in enumerate(line, first_col):
                self.update_cell(row, col, value)

    def column(self, name):
        """{date: value} of one column."""
        col = self.grid[0].index(name)
        return {row[0]: row[col] if col < len(row) else "" for row in self.grid[1:] if row}


def use_worksheets(*worksheets):
    """Make the project read and write these worksheets."""
    by_title = {worksheet.title: worksheet for worksheet in worksheets}
    return patch.object(sheets, "open_worksheet", lambda sheet_key, title: by_title[title])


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
    """An empty data folder inside `with`."""
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, DATA_DIR=folder):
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
