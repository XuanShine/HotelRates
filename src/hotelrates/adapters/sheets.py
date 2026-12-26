"""Google Sheets adapter: one gspread client, load/export helpers."""
import json
import os
from functools import lru_cache

import google.auth.exceptions
import gspread
import pandas as pd
import requests
from dotenv import load_dotenv
from gspread.utils import DateTimeOption, ValueInputOption, ValueRenderOption
from gspread_dataframe import get_as_dataframe
from loguru import logger
from oauth2client.service_account import ServiceAccountCredentials

from .http_timeout import mount_http_timeouts

load_dotenv()

pd.set_option("future.no_silent_downcasting", True)

# (connect, read) in seconds. None would wait forever on a stalled socket.
SHEETS_TIMEOUT = (
    float(os.getenv("SHEETS_CONNECT_TIMEOUT", "10")),
    float(os.getenv("SHEETS_READ_TIMEOUT", "60")),
)
SHEETS_RETRIES = int(os.getenv("SHEETS_RETRIES", "2"))

# Google injoignable. Ces exceptions n'héritent pas du ConnectionError de Python.
UNREACHABLE = (
    ConnectionError,
    requests.exceptions.RequestException,
    google.auth.exceptions.TransportError,
)

SCOPES = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

# Public service-account identity. The private key stays in the environment.
_SERVICE_ACCOUNT = {
    "type": "service_account",
    "project_id": "operation-300",
    "private_key_id": "909975fa4d7e452f97f51c2fde66514d54476d78",
    "client_email": "paulxuan@operation-300.iam.gserviceaccount.com",
    "client_id": "105205709115878599213",
    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
    "token_uri": "https://oauth2.googleapis.com/token",
    "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
    "client_x509_cert_url": (
        "https://www.googleapis.com/robot/v1/metadata/x509/"
        "paulxuan%40operation-300.iam.gserviceaccount.com"
    ),
}


def _service_account_info():
    raw = os.getenv("GOOGLE_SHEET_CREDENTIALS_JSON")
    if raw:
        return json.loads(raw)
    path = os.getenv("GOOGLE_SHEET_CREDENTIALS_FILE") or os.getenv(
        "GOOGLE_APPLICATION_CREDENTIALS"
    )
    if path:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    private_key = os.getenv("GOOGLE_SHEET_PRIVATE_KEY")
    if private_key:
        info = dict(_SERVICE_ACCOUNT)
        info["private_key"] = private_key.replace("\\n", "\n")
        return info
    raise RuntimeError(
        "Google Sheets credentials are not configured. "
        "Set GOOGLE_SHEET_CREDENTIALS_JSON, GOOGLE_SHEET_CREDENTIALS_FILE, "
        "or GOOGLE_SHEET_PRIVATE_KEY."
    )


@lru_cache(maxsize=None)
def get_client():
    """Client gspread, créé au premier appel."""
    creds = ServiceAccountCredentials.from_json_keyfile_dict(_service_account_info(), SCOPES)
    client = gspread.authorize(creds)
    client.set_timeout(SHEETS_TIMEOUT)
    mount_http_timeouts(client.http_client.session, SHEETS_TIMEOUT, SHEETS_RETRIES)
    return client


def open_worksheet(sheet_key, title):
    return get_client().open_by_key(sheet_key).worksheet(title)


def _parse_dates(values):
    """Dates jj/mm/aaaa de la première colonne. NaT si la cellule est vide ou illisible."""
    return pd.to_datetime(pd.Series(list(values), dtype=object), dayfirst=True, errors="coerce")


def _read_grid(ws):
    """En-têtes et lignes : formules calculées, nombres bruts, dates telles qu'affichées."""
    header, *lines = ws.get(
        value_render_option=ValueRenderOption.unformatted,
        date_time_render_option=DateTimeOption.formatted_string,
    )
    return header, lines, _parse_dates(line[0] if line else None for line in lines)


def load_df(sheet_key, worksheet="Feuille1"):
    """Feuille indexée et triée par date, sans doublon ni ligne sans date.

    Une ligne qui n'a que sa date est gardée : gspread_dataframe la supprimerait par défaut.
    """
    df = get_as_dataframe(
        open_worksheet(sheet_key, worksheet),
        index_col=0,
        skip_blank_lines=True,
        evaluate_formulas=True,
        drop_empty_rows=False,
    )
    df.index = pd.DatetimeIndex(_parse_dates(df.index))
    undated = df[df.index.isna()].dropna(how="all")
    if len(undated):
        logger.warning(f"{worksheet}: {len(undated)} ligne(s) remplie(s) sans date lisible, ignorée(s)")
    df = df[df.index.notna()]
    duplicated = df.index[df.index.duplicated()]
    if len(duplicated):
        logger.warning(f"{worksheet}: dates en double, première ligne retenue: {describe_dates(duplicated)}")
    return df[~df.index.duplicated()].sort_index()


def describe_dates(dates, limit=5):
    """Liste courte pour les logs : « 12/05/2027, 13/05/2027 (+3) »."""
    dates = list(dates)
    more = f" (+{len(dates) - limit})" if len(dates) > limit else ""
    return ", ".join(f"{day:%d/%m/%Y}" for day in dates[:limit]) + more


def export_values(sheet_key, df, worksheet="Feuille1"):
    """Écrit les valeurs de `df` qui diffèrent du Sheet. NaN laisse la cellule telle quelle.

    Chaque cellule est retrouvée par sa date et son en-tête, relus juste avant l'écriture : une
    ligne vide, insérée ou supprimée entre-temps ne décale pas les valeurs.
    """
    ws = open_worksheet(sheet_key, worksheet)
    header, lines, dates = _read_grid(ws)
    positions = {}
    for position, day in enumerate(dates):
        positions.setdefault(day, position)
    cells = []
    for name in df.columns:
        if name not in header:
            logger.error(f"Colonne {name} introuvable dans {worksheet}")
            continue
        col = header.index(name)
        for day, value in df[name].dropna().items():
            if day not in positions:
                logger.warning(f"{day:%d/%m/%Y} absent de {worksheet}: {name}={value} non écrit")
                continue
            line = lines[positions[day]]
            current = line[col] if col < len(line) else ""
            value = value.item() if hasattr(value, "item") else value
            if value != current:
                cells.append(gspread.Cell(positions[day] + 2, col + 1, value))
    if cells:
        ws.update_cells(cells, value_input_option=ValueInputOption.user_entered)
    return len(cells)


def remove_past_rows(sheet_key, worksheet="Feuille1"):
    """Retire les nuits passées en remontant les lignes suivantes. Renvoie leur nombre.

    Tout tient en une écriture et la feuille garde sa taille : les lignes sans date ou à
    compléter sont conservées, et les plages des autres onglets (Feuille2) restent valables.
    """
    ws = open_worksheet(sheet_key, worksheet)
    _, lines, dates = _read_grid(ws)
    past = dates < pd.Timestamp.now().normalize()
    kept = [line for line, is_past in zip(lines, past) if not is_past]
    removed = len(lines) - len(kept)
    if removed:
        width = max(len(line) for line in lines)
        grid = [line + [""] * (width - len(line)) for line in kept + [[]] * removed]
        ws.update(grid, "A2", value_input_option=ValueInputOption.user_entered)
    return removed
