# version 0.9
import errno
import http.client
import os
import socket
import ssl
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta
from itertools import zip_longest
from xml.parsers.expat import ExpatError

import xmlrpc.client
from dotenv import load_dotenv
from loguru import logger

C = os.path.abspath(os.path.dirname(__file__))
sys.path.append(C)
load_dotenv()


### ROOM COFIGURATION ###

# différencier chambres "réelles" et chambres "virtuelles"
REAL_ROOMS = {"329039", "329667", "329670", "407751", "469743", "469744"}

type_room = {"329039": "double economic",
             "329667": "double balcony",
             "329670": "triple economic",
             "405126": "single balcony",
             "405127": "single economic",
             "407751": "triple balcony",
             "469743": "familiale",
             "469744": "kichenette"
            }

room_to_code = {"sstd": "405127",
                "sblc": "405126",
                "2C": "329039",
                "dblc": "329667",
                "tstd": "329670",
                "tblc": "407751",
                "fblc": "469743",
                "ktch": "469744"
               }
SOLD_ROOM = room_to_code["2C"]  # seule chambre dont les prix sont envoyés


url = "https://wired.wubook.net/xrws/"


# TODO: faire attention au fichier de logs

# LOAD ID
# Permanent token, created on https://wubook.net/wauth/wauth/dash/wired/
token = os.getenv('WUBOOK_TOKEN')
lcode = os.getenv('WUBOOK_LCODE')

# A stalled WuBook TCP connection used to block the scheduler forever
# (no socket timeout on xmlrpc.client.ServerProxy).
RPC_TIMEOUT = float(os.getenv("WUBOOK_RPC_TIMEOUT", "60"))
RPC_ATTEMPTS = int(os.getenv("WUBOOK_RPC_ATTEMPTS", "3"))
RPC_BACKOFF_SECONDS = float(os.getenv("WUBOOK_RPC_BACKOFF", "2"))
RPC_BACKOFF_MAX = float(os.getenv("WUBOOK_RPC_BACKOFF_MAX", "30"))

def _errnos(*names):
    found = set()
    for name in names:
        value = getattr(errno, name, None)
        if isinstance(value, int):
            found.add(value)
    return found


_TRANSIENT_ERRNOS = _errnos(
    "EAI_AGAIN",
    "EAGAIN",
    "ECONNABORTED",
    "ECONNREFUSED",
    "ECONNRESET",
    "EHOSTDOWN",
    "EHOSTUNREACH",
    "ENETDOWN",
    "ENETRESET",
    "ENETUNREACH",
    "EPIPE",
    "ESHUTDOWN",
    "ETIMEDOUT",
    "EWOULDBLOCK",
)
_gai_again = getattr(socket, "EAI_AGAIN", None)
if isinstance(_gai_again, int):
    _TRANSIENT_ERRNOS.add(_gai_again)


def _is_transient(exc):
    """Timeouts, truncated XML (ExpatError), and dropped connections."""
    if isinstance(exc, xmlrpc.client.Fault):
        return False
    if isinstance(exc, xmlrpc.client.ProtocolError):
        code = exc.errcode or 0
        return code in (408, 429) or code >= 500
    if isinstance(exc, socket.gaierror):
        return True
    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            http.client.IncompleteRead,
            http.client.BadStatusLine,
            ExpatError,
            xmlrpc.client.ResponseError,
            ssl.SSLError,
        ),
    ):
        return True
    return isinstance(exc, OSError) and getattr(exc, "errno", None) in _TRANSIENT_ERRNOS


class _TimeoutMixin:
    """Set a socket timeout on the connection xmlrpc builds for each host."""

    def __init__(self, *args, timeout=RPC_TIMEOUT, **kwargs):
        self._rpc_timeout = timeout
        super().__init__(*args, **kwargs)

    def make_connection(self, host):
        conn = super().make_connection(host)
        if conn is not None:
            conn.timeout = self._rpc_timeout
        return conn


class TimeoutTransport(_TimeoutMixin, xmlrpc.client.Transport):
    """HTTP transport with a socket timeout."""


class TimeoutSafeTransport(_TimeoutMixin, xmlrpc.client.SafeTransport):
    """HTTPS transport with a socket timeout."""


def _server_proxy(endpoint, timeout=None):
    if timeout is None:
        timeout = RPC_TIMEOUT
    scheme = urllib.parse.urlsplit(endpoint).scheme
    if scheme == "https":
        transport = TimeoutSafeTransport(timeout=timeout)
    elif scheme == "http":
        transport = TimeoutTransport(timeout=timeout)
    else:
        raise ValueError(f"Unsupported WuBook URL scheme: {scheme!r}")
    return xmlrpc.client.ServerProxy(endpoint, transport=transport, verbose=False)


def _close_proxy(server):
    transport = getattr(server, "_ServerProxy__transport", None)
    if transport is None:
        return
    try:
        transport.close()
    except Exception:
        logger.debug("WuBook transport close failed")


def _rpc_call(server, method, *args):
    """Call one XML-RPC method. Retry timeouts and other transient errors."""
    func = getattr(server, method)
    attempts = max(1, int(RPC_ATTEMPTS))
    backoff = float(RPC_BACKOFF_SECONDS)
    last_exc = None
    for attempt in range(1, attempts + 1):
        try:
            return func(*args)
        except Exception as exc:
            last_exc = exc
            if attempt >= attempts or not _is_transient(exc):
                logger.error(
                    f"WuBook {method} failed (attempt {attempt}/{attempts}): {exc!r}"
                )
                raise
            delay = min(backoff * (2 ** (attempt - 1)), float(RPC_BACKOFF_MAX))
            logger.warning(
                f"WuBook {method} transient error (attempt {attempt}/{attempts}): "
                f"{exc!r}; retrying in {delay:.1f}s"
            )
            _close_proxy(server)
            if delay > 0:
                time.sleep(delay)
    raise last_exc


class WubookError(RuntimeError):
    """WuBook answered, but refused the request."""

    def __init__(self, message, code=None, reason=None):
        super().__init__(message)
        self.code = code
        self.reason = reason


def _checked_call(server, method, *args):
    """Content of the [code, content] reply. Any non-zero code raises WubookError."""
    code, content = _rpc_call(server, method, *args)
    if code != 0:
        raise WubookError(f"WuBook refused {method} (code {code}): {content}", code=code, reason=content)
    return content


class Wubook:
    """WuBook server, and the permanent token to send first in every call.

    https://tdocs.wubook.net/wired/auth.html
    """

    def __init__(self):
        if not token:
            raise WubookError("WUBOOK_TOKEN is not set")
        self.server = _server_proxy(url)

    def __enter__(self):
        return self.server, token

    def __exit__(self, exception_type, exception_value, exception_traceback):
        if exception_type is not None:
            logger.error(exception_value)
            logger.error(exception_traceback)
        _close_proxy(self.server)
        return False


def fetch_rooms():
    """Fetch room types from WuBook (read-only, max 240 calls per day).

    https://tdocs.wubook.net/wired/rooms.html
    """
    with Wubook() as (server, token):
        return _checked_call(server, "fetch_rooms", token, lcode)


def fetch_prices(dfrom, dto, rooms, pid=0):
    """Fetch daily prices for `rooms` from `dfrom` to `dto` (dd/mm/yyyy), read-only.

    Returns {room id (str): [one price per day]}.
    https://tdocs.wubook.net/wired/prices.html
    """
    with Wubook() as (server, token):
        return _checked_call(
            server, "fetch_plan_prices", token, lcode, pid, dfrom, dto, [int(room) for room in rooms]
        )


def get_avail(dfrom, dto):
    """Get avail from dfrom to dto in the wubook server
    dfrom and dto: dd/mm/yyyy
    if dfrom < dtoday: dfrom = dtoday
    RETURN {<date>: {
                     <code_chambre>:<disponibilité>, ...}
            ...}"""

    if datetime.strptime(dfrom, "%d/%m/%Y").date() < date.today():
        dfrom = date.today().strftime("%d/%m/%Y")
    with Wubook() as (server, token):
        avail = _checked_call(server, "fetch_rooms_values", token, lcode, dfrom, dto)

    dfrom_time = datetime.strptime(dfrom, "%d/%m/%Y")
    dto_time = datetime.strptime(dto, "%d/%m/%Y")
    days_diff = (dto_time - dfrom_time).days

    result = dict()
    for i in range(days_diff):
        temp_dict = dict()
        for room in type_room:
            temp_dict[room] = avail[room][i].get("avail", 0)
        result[(dfrom_time + timedelta(days=i)).strftime("%d/%m/%Y")] = temp_dict
    return result


def get_prices_avail_today():
    """Return prices and avails of today
    If time < 5:00 am: get the price of the previous day"""
    dnow = datetime.now()
    if 0 <= dnow.hour <= 5:
        dnow = datetime.now() - timedelta(days=1)
    dfrom = dto = dnow.strftime("%d/%m/%Y")
    with Wubook() as (server, token):
        return_code, plan_prices = _rpc_call(
            server, "fetch_plan_prices", token, lcode, 0, dfrom, dto
        )
        return_code2, avails = _rpc_call(
            server, "fetch_rooms_values", token, lcode, dfrom, dto
        )
    if return_code != 0:
        raise ConnectionError(f"in get_prices_today(), error: {plan_prices}")
    if return_code2 != 0:
        raise ConnectionError(f"in get_prices_today(), error: {avails}")
    return plan_prices, avails


def _changed_runs(current, wanted):
    """Split `wanted` into the [(first day, prices)] to send, given the `current` prices.

    A None in `wanted` is never sent. Changes less than a week apart share one call:
    WuBook limits both the updated days and the number of calls.
    """
    runs = []
    for day, (old, new) in enumerate(zip_longest(current, wanted)):
        if new is None or (isinstance(old, (int, float)) and abs(old - new) < 0.005):
            continue
        if runs and day - runs[-1][1] <= 7 and None not in wanted[runs[-1][1]:day]:
            runs[-1][1] = day
        else:
            runs.append([day, day])
    return [(first, wanted[first:last + 1]) for first, last in runs]


def upload_prices(dfrom, prices, pid=0):
    """Upload the prices that differ from the ones in WuBook.

    Sending the whole year every 10 minutes exceeds the anti-flood limit (29 200 updated
    days per room in 24 h), after which WuBook refuses every update.
    https://tdocs.wubook.net/wired/policies.html

    Args:
        dfrom (str):  Starting Date (european format: 21/12/2021)
        prices (dict): Keys are Room IDs. Values are array of prices, one per day.
                       Prices must be greater than 0.01. None keeps the price in place.
        pid (int, optional): id of the plan prices. Defaults to 0 (Wubook Parity) 
        
        prices = {
            "1": [100, 101, 102],
            "2": [200, None, 202]
        }
    """
    first_day = datetime.strptime(dfrom, "%d/%m/%Y")

    def day(offset):
        return (first_day + timedelta(days=offset)).strftime("%d/%m/%Y")

    with Wubook() as (server, token):
        try:
            current = _checked_call(
                server, "fetch_plan_prices", token, lcode, pid,
                dfrom, day(max(map(len, prices.values())) - 1), [int(room) for room in prices],
            )
        except WubookError as exc:
            logger.warning(f"{exc}; sending every price")
            current = {}
        for room, wanted in prices.items():
            runs = _changed_runs(current.get(room, []), wanted)
            for offset, values in runs:
                _checked_call(
                    server, "update_plan_prices", token, lcode, pid, day(offset), {room: values}
                )
            logger.info(
                f"Room {room}: {sum(len(values) for _, values in runs)} price(s) sent "
                f"in {len(runs)} call(s)"
            )
