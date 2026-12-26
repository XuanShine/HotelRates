"""Historique des prix, dans une base SQLite : un seul fichier, sans serveur.

Le Google Sheet ne garde que le dernier prix de chaque nuit, et une nuit passée en disparaît.
Ici chaque relevé s'ajoute aux précédents, pour suivre les prix d'une année sur l'autre.

L'automate écrit, l'interface lit. Les heures sont celles de Paris.
"""
import sqlite3
from contextlib import closing
from datetime import datetime

import pandas as pd
from loguru import logger

from .limits import outliers, price_bounds
from .models import SCHEMA
from .paths import db_path


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _day(night):
    return pd.Timestamp(night).strftime("%Y-%m-%d")


def _start_of(day):
    return f"{_day(day)} 00:00:00"


# --- Écriture, par l'automate ---
# Un disque plein ou une base abîmée est signalé dans le journal, sans arrêter les prix.
never_blocks = logger.catch(message="Historique non enregistré")


def _save(**tables):
    """_save(mes_prix=lignes) : tout est enregistré, ou rien. Renvoie le nombre de lignes."""
    tables = {table: rows for table, rows in tables.items() if rows}
    if tables:
        db_path().parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(db_path(), timeout=30)) as db, db:
            db.executescript(SCHEMA)
            for table, rows in tables.items():
                db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)
    return sum(len(rows) for rows in tables.values())


def _competitor_rows(df, hotels, read_at):
    """Prix d'un onglet du Sheet, sans les montants aberrants."""
    prices = df.reindex(columns=list(hotels)).apply(pd.to_numeric, errors="coerce")
    prices = prices.mask(outliers(prices))
    return [
        (read_at, _day(night), hotel, float(price), "sheet")
        for hotel in prices
        for night, price in prices[hotel].dropna().items()
    ]


def _my_rows(hotel, df, read_at):
    """Mon prix, les chambres, la règle et l'événement de chaque nuit d'un onglet du Sheet."""
    numbers = df[["Aroma", "Libre", "Dispo"]].apply(pd.to_numeric, errors="coerce")
    numbers["Aroma"] = numbers["Aroma"].clip(*price_bounds()).round(2)
    texts = df.reindex(columns=["maj", "Evenement"])
    rows = []
    for night in df.index:
        price, free, rooms = (None if pd.isna(value) else float(value) for value in numbers.loc[night])
        if price is not None or free is not None:
            rows.append((read_at, _day(night), hotel, price, free, rooms, *map(cell_text, texts.loc[night])))
    return rows


@never_blocks
def save_competitor_price(night, hotel, price, source):
    return _save(prix_concurrents=[(_now(), _day(night), hotel, float(price), source)])


@never_blocks
def save_prices_by_adults(night, readings):
    """`readings` : [(colonne du Sheet, adultes, prix)] relevés sur Xotelo. Prix None : aucune offre."""
    read_at, day = _now(), _day(night)
    rows = [
        (read_at, day, hotel, int(adults), None if price is None else float(price), "xotelo")
        for hotel, adults, price in readings
    ]
    return _save(prix_par_adultes=rows)


@never_blocks
def save_sheet_prices(df, hotels):
    """Reprend les prix du Sheet, pour les nuits et les hôtels encore absents de l'historique.

    Leur date de relevé n'est pas connue : c'est celle de la reprise qui est notée.
    """
    with closing(_connect_to_read()) as db:
        known = set(db.execute("SELECT DISTINCT nuit, hotel FROM prix_concurrents"))
    rows = _competitor_rows(df, hotels, _now())
    return _save(prix_concurrents=[row for row in rows if row[1:3] not in known])


@never_blocks
def save_copy(hotel, df, hotels, day):
    """Reprend une ancienne copie du Sheet : ce qui était connu le jour `day`."""
    read_at = _start_of(day)
    return _save(prix_concurrents=_competitor_rows(df, hotels, read_at), mes_prix=_my_rows(hotel, df, read_at))


def has_copy(hotel, day):
    """Vrai si la copie de ce jour est déjà dans l'historique."""
    with closing(_connect_to_read()) as db:
        found = db.execute("SELECT 1 FROM mes_prix WHERE hotel = ? AND releve_le = ? LIMIT 1", (hotel, _start_of(day)))
        return found.fetchone() is not None


@never_blocks
def save_my_prices(hotel, df):
    """Les nuits à venir dont le prix, les chambres libres, la règle ou l'événement a changé."""
    today = pd.Timestamp.now().normalize()
    with closing(_connect_to_read()) as db:
        # Avec un seul MAX, SQLite prend les autres colonnes sur la même ligne : la dernière.
        last = {
            night: tuple(values)
            for night, *values, _ in db.execute(
                "SELECT nuit, prix, libre, dispo, maj, evenement, MAX(rowid) FROM mes_prix"
                " WHERE hotel = ? AND nuit >= ? GROUP BY nuit",
                (hotel, _day(today)),
            )
        }
    rows = _my_rows(hotel, df[df.index >= today], _now())
    return _save(mes_prix=[row for row in rows if row[3:] != last.get(row[1])])


def cell_text(value):
    """Texte d'une cellule, None si elle est vide. Sheets renvoie 25 ou 25.0 pour « 25 »."""
    if isinstance(value, (int, float)) and not pd.isna(value):
        return f"{value:g}"
    return None if pd.isna(value) else str(value).strip() or None


# --- Lecture ---

def _connect_to_read():
    """La base, protégée contre l'écriture. Une base vide tant que rien n'est enregistré."""
    if db_path().exists() and db_path().stat().st_size:
        return sqlite3.connect(f"{db_path().absolute().as_uri()}?mode=ro", uri=True, timeout=30)
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA)
    return db


def _read(table, first, last, hotel):
    conditions = {"nuit >= ?": first and _day(first), "nuit <= ?": last and _day(last), "hotel = ?": hotel}
    conditions = {sql: value for sql, value in conditions.items() if value}
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    with closing(_connect_to_read()) as db:
        return pd.read_sql_query(
            f"SELECT * FROM {table}{where} ORDER BY releve_le, rowid",
            db,
            params=list(conditions.values()),
            parse_dates={"releve_le": "%Y-%m-%d %H:%M:%S", "nuit": "%Y-%m-%d"},
        )


def competitor_prices(first=None, last=None, hotel=None):
    """Relevés du plus ancien au plus récent, pour les nuits de `first` à `last` comprises."""
    return _read("prix_concurrents", first, last, hotel)


def my_prices(hotel, first=None, last=None):
    """Comme competitor_prices, pour l'hôtel `hotel` de clients.yml."""
    return _read("mes_prix", first, last, hotel)


def next_night_by_adults(days):
    """Nuit à relever parmi les `days` prochaines : la première jamais relevée, sinon la plus anciennement relevée."""
    today = pd.Timestamp.now().normalize()
    nights = pd.date_range(today, periods=max(1, int(days)))
    with closing(_connect_to_read()) as db:
        last = dict(db.execute(
            "SELECT nuit, MAX(releve_le) FROM prix_par_adultes WHERE nuit BETWEEN ? AND ? GROUP BY nuit",
            (_day(nights[0]), _day(nights[-1])),
        ))
    return min(nights, key=lambda night: last.get(_day(night), ""))


def prices_by_adults(adults, first, last):
    """Dernier relevé de chaque nuit et de chaque hôtel : nuit, hotel, prix, source, releve_le. Prix vide : aucune offre."""
    first_day, last_day = _day(first), _day(last)
    subquery = "SELECT nuit, hotel, prix, source, releve_le FROM prix_par_adultes WHERE adultes = ? AND nuit BETWEEN ? AND ?"
    params = [int(adults), first_day, last_day]
    if int(adults) == 2:
        subquery += " UNION ALL SELECT nuit, hotel, prix, source, releve_le FROM prix_concurrents WHERE nuit BETWEEN ? AND ?"
        params += [first_day, last_day]
    with closing(_connect_to_read()) as db:
        return pd.read_sql_query(
            f"SELECT nuit, hotel, prix, source, MAX(releve_le) AS releve_le FROM ({subquery}) GROUP BY nuit, hotel",
            db,
            params=params,
            parse_dates={"releve_le": "%Y-%m-%d %H:%M:%S", "nuit": "%Y-%m-%d"},
        )


def summary():
    """Nombre de prix relevés, date du premier, première et dernière nuit, concurrents, taille en octets."""
    with closing(_connect_to_read()) as db:
        count, *dates = db.execute(
            "SELECT COUNT(*), MIN(releve_le), MIN(nuit), MAX(nuit) FROM prix_concurrents"
        ).fetchone()
        hotels = [hotel for hotel, in db.execute("SELECT DISTINCT hotel FROM prix_concurrents ORDER BY hotel")]
    since, first, last = (date and pd.Timestamp(date) for date in dates)
    size = db_path().stat().st_size if db_path().exists() else 0
    return {"count": count, "since": since, "first": first, "last": last, "hotels": hotels, "size": size}


def export_csv(first=None, last=None):
    """Dernier prix de chaque jour de relevé, au format d'import de MaReceptionniste."""
    prices = competitor_prices(first, last)
    prices["date_releve"] = prices["releve_le"].dt.date
    prices = prices.drop_duplicates(["hotel", "nuit", "date_releve"], keep="last")
    prices = prices.sort_values(["hotel", "nuit", "releve_le"])
    prices = prices.rename(columns={"hotel": "concurrent", "nuit": "date_sejour"})
    return prices[["concurrent", "date_sejour", "prix", "date_releve", "source"]].to_csv(
        sep=";", decimal=",", index=False, float_format="%.2f", date_format="%Y-%m-%d", lineterminator="\r\n"
    )


def backup():
    """Contenu d'une copie de la base, complète même si l'automate écrit au même moment."""
    with closing(_connect_to_read()) as db:
        return db.serialize()
