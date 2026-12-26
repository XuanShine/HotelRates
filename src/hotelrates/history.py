"""Historique des prix, dans une base SQLite : un seul fichier, sans serveur.

Le Google Sheet ne garde que le dernier prix de chaque nuit, et une nuit passée en disparaît.
Ici chaque relevé s'ajoute aux précédents dans `prixhotel` (et l'état de mes nuits dans `etatnuit`),
pour suivre les prix d'une année sur l'autre.

L'automate et l'API écrivent, l'interface et l'API lisent. Les heures sont celles de Paris.
"""
from datetime import datetime

import pandas as pd
from loguru import logger
from sqlalchemy import func, insert
from sqlmodel import select

from .database import my_hotel, open_session, open_to_read
from .limits import outliers, price_bounds
from .models import EtatNuit, MY_SOURCES, PrixHotel, WUBOOK, WUBOOK_READ
from .paths import db_path


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _day(night):
    return pd.Timestamp(night).strftime("%Y-%m-%d")


def _start_of(day):
    return f"{_day(day)} 00:00:00"


def _moment(value):
    return pd.Timestamp(value).strftime("%Y-%m-%d %H:%M:%S")


# --- Écriture, par l'automate et l'API ---
# Un disque plein ou une base abîmée est signalé dans le journal, sans arrêter les prix.
never_blocks = logger.catch(message="Historique non enregistré")


def _save(prices=(), nights=(), keep=False):
    """Enregistre des lignes de PrixHotel et d'EtatNuit : tout est enregistré, ou rien. Renvoie le nombre de lignes."""
    tables = [(model, list(rows)) for model, rows in ((PrixHotel, prices), (EtatNuit, nights)) if rows]
    if not tables:
        return 0
    # La source n'est pas dans la clé ; un prix lu dans la même seconde ne doit pas remplacer
    # un prix envoyé, et il sera relu au passage suivant.
    prefix = "OR IGNORE" if keep else "OR REPLACE"
    saved = 0
    with open_session() as session:
        connection = session.connection()
        for model, rows in tables:
            saved += connection.execute(insert(model).prefix_with(prefix), rows).rowcount
    return saved


def _price_row(read_at, night, hotel, price, source, adults=2):
    return {
        "releve_le": read_at, "nuit": _day(night), "hotel": hotel,
        "prix": None if price is None else float(price), "source": source, "adulte": int(adults),
    }


def _competitor_rows(df, hotels, read_at):
    """Prix d'un onglet du Sheet, sans les montants aberrants."""
    prices = df.reindex(columns=list(hotels)).apply(pd.to_numeric, errors="coerce")
    prices = prices.mask(outliers(prices))
    return [
        _price_row(read_at, night, hotel, price, "sheet")
        for hotel in prices
        for night, price in prices[hotel].dropna().items()
    ]


def _my_rows(hotel, df, read_at):
    """Mon prix (WuBook) et l'état (chambres, règle, événement) de chaque nuit d'un onglet du Sheet."""
    numbers = df.reindex(columns=[hotel, "Libre", "Dispo"]).apply(pd.to_numeric, errors="coerce")
    numbers[hotel] = numbers[hotel].clip(*price_bounds()).round(2)
    texts = df.reindex(columns=["maj", "Evenement"])
    prices, nights = [], []
    for night in df.index:
        price, free, rooms = numbers.loc[night]
        free = None if pd.isna(free) else int(free)
        rooms = None if pd.isna(rooms) else int(rooms)
        maj, event = map(cell_text, texts.loc[night])
        if not pd.isna(price):
            prices.append(_price_row(read_at, night, hotel, price, WUBOOK))
        if not pd.isna(price) or any(value is not None for value in (free, rooms, maj, event)):
            nights.append({
                "releve_le": read_at, "nuit": _day(night), "hotel": hotel,
                "libre": free, "dispo": rooms, "maj": maj, "evenement": event,
            })
    return prices, nights


@never_blocks
def save_competitor_price(night, hotel, price, source):
    """Enregistre un prix concurrent (ou None si aucune offre) pour 2 adultes."""
    return _save(prices=[_price_row(_now(), night, hotel, price, source)])


@never_blocks
def save_prices_by_adults(night, readings):
    """`readings` : [(colonne du Sheet, adultes, prix)] relevés sur Xotelo. Prix None : aucune offre."""
    read_at = _now()
    rows = [_price_row(read_at, night, hotel, price, "xotelo", adults) for hotel, adults, price in readings]
    return _save(prices=rows)


@never_blocks
def save_sheet_prices(df, hotels):
    """Reprend les prix du Sheet, pour les nuits et les hôtels encore absents de l'historique.

    Un couple (nuit, hôtel) qui n'a qu'un relevé sans offre est déjà connu.
    Leur date de relevé n'est pas connue : c'est celle de la reprise qui est notée.
    """
    with open_to_read() as connection:
        statement = (
            select(PrixHotel.nuit, PrixHotel.hotel)
            .where(PrixHotel.adulte == 2, PrixHotel.source.not_in(MY_SOURCES))
            .distinct()
        )
        known = {(night, hotel) for night, hotel in connection.execute(statement)}
    rows = _competitor_rows(df, hotels, _now())
    return _save(prices=[row for row in rows if (row["nuit"], row["hotel"]) not in known])


@never_blocks
def save_copy(df, hotels, day):
    """Reprend une ancienne copie du Sheet : ce qui était connu le jour `day`."""
    read_at = _start_of(day)
    prices, nights = _my_rows(my_hotel().short, df, read_at)
    return _save(prices=_competitor_rows(df, hotels, read_at) + prices, nights=nights)


def has_copy(day):
    """Vrai si la copie de ce jour est déjà dans l'historique."""
    with open_to_read() as connection:
        statement = (
            select(PrixHotel.nuit)
            .where(
                PrixHotel.hotel == my_hotel().short,
                PrixHotel.source == WUBOOK,
                PrixHotel.releve_le == _start_of(day),
            )
            .limit(1)
        )
        return connection.execute(statement).first() is not None


@never_blocks
def save_my_prices(df):
    """Les nuits à venir dont le prix envoyé à WuBook, ou les chambres libres, la règle ou l'événement, a changé."""
    today = pd.Timestamp.now().normalize()
    hotel = my_hotel().short
    with open_to_read() as connection:
        # Avec un seul MAX, SQLite prend les autres colonnes sur la même ligne : la dernière.
        last_price = {
            night: price
            for night, price, _ in connection.execute(
                select(PrixHotel.nuit, PrixHotel.prix, func.max(PrixHotel.releve_le))
                .where(
                    PrixHotel.hotel == hotel,
                    PrixHotel.adulte == 2,
                    PrixHotel.source == WUBOOK,
                    PrixHotel.nuit >= _day(today),
                )
                .group_by(PrixHotel.nuit)
            )
        }
        last_night = {
            night: tuple(state)
            for night, *state, _ in connection.execute(
                select(
                    EtatNuit.nuit, EtatNuit.libre, EtatNuit.dispo, EtatNuit.maj, EtatNuit.evenement,
                    func.max(EtatNuit.releve_le),
                )
                .where(EtatNuit.hotel == hotel, EtatNuit.nuit >= _day(today))
                .group_by(EtatNuit.nuit)
            )
        }
    prices, nights = _my_rows(hotel, df[df.index >= today], _now())
    return _save(
        prices=[row for row in prices if row["prix"] != last_price.get(row["nuit"])],
        nights=[
            row for row in nights
            if (row["libre"], row["dispo"], row["maj"], row["evenement"]) != last_night.get(row["nuit"])
        ],
    )


@never_blocks
def save_read_prices(prices):
    """Enregistre mes prix lus dans WuBook (`internetPrice.read_my_prices`) qui ont changé."""
    if not any(prices.values()):
        return 0
    hotel = my_hotel().short
    with open_to_read() as connection:
        last_price = {
            (adults, night): price
            for adults, night, price, _ in connection.execute(
                select(PrixHotel.adulte, PrixHotel.nuit, PrixHotel.prix, func.max(PrixHotel.releve_le))
                .where(PrixHotel.hotel == hotel, PrixHotel.source == WUBOOK_READ)
                .group_by(PrixHotel.adulte, PrixHotel.nuit)
            )
        }
    read_at = _now()
    rows = []
    for adults, per_night in prices.items():
        adults = int(adults)
        for night, price in per_night.items():
            day = _day(night)
            if float(price) != last_price.get((adults, day)):
                rows.append(_price_row(read_at, day, hotel, price, WUBOOK_READ, adults))
    return _save(prices=rows, keep=True)


def add_prices(rows):
    """Ajoute des lignes de PrixHotel sans remplacement : un doublon lève IntegrityError et rien n'est enregistré."""
    rows = list(rows)
    if not rows:
        return 0
    with open_session() as session:
        session.connection().execute(insert(PrixHotel), rows)
    return len(rows)


def cell_text(value):
    """Texte d'une cellule, None si elle est vide. Sheets renvoie 25 ou 25.0 pour « 25 »."""
    if isinstance(value, (int, float)) and not pd.isna(value):
        return f"{value:g}"
    return None if pd.isna(value) else str(value).strip() or None


# --- Lecture ---

def price_query(
    first=None, last=None, hotel=None, adults=None, source=None, sent=None, since=None, offer=None, latest=False,
):
    """Requête sur PrixHotel, commune à l'API et aux pages. Les colonnes sont celles du modèle.

    `sent` : True pour mes prix envoyés à WuBook, False pour les prix publics (ni envoyés ni lus dans WuBook), None pour tous.
    `offer` : True pour les relevés avec un prix, False pour ceux sans offre, None pour les deux.
    `latest` : seulement le dernier relevé de chaque nuit, hôtel et nombre d'adultes ; mon prix envoyé, mon prix lu dans WuBook et mon prix public à part.
    """
    if latest:
        # Avec un seul MAX, SQLite prend les autres colonnes sur la même ligne.
        statement = select(
            func.max(PrixHotel.releve_le).label("releve_le"),
            PrixHotel.nuit, PrixHotel.hotel, PrixHotel.prix, PrixHotel.source, PrixHotel.adulte,
        ).group_by(
            PrixHotel.nuit, PrixHotel.hotel, PrixHotel.adulte,
            PrixHotel.source == WUBOOK, PrixHotel.source == WUBOOK_READ,
        )
    else:
        statement = select(PrixHotel)

    if first is not None:
        statement = statement.where(PrixHotel.nuit >= _day(first))
    if last is not None:
        statement = statement.where(PrixHotel.nuit <= _day(last))
    if hotel is not None:
        statement = statement.where(PrixHotel.hotel == hotel)
    if adults is not None:
        statement = statement.where(PrixHotel.adulte == int(adults))
    if source is not None:
        statement = statement.where(PrixHotel.source == source)
    if sent is True:
        statement = statement.where(PrixHotel.source == WUBOOK)
    elif sent is False:
        statement = statement.where(PrixHotel.source.not_in(MY_SOURCES))
    if since is not None:
        statement = statement.where(PrixHotel.releve_le >= _moment(since))

    if latest:
        if offer is not None:
            # Filtre appliqué après le choix du dernier relevé, pour ne pas reprendre un vieux prix avant un « complet ».
            sub = statement.subquery()
            filtered = select(sub).where(sub.c.prix.is_not(None) if offer else sub.c.prix.is_(None))
            return filtered.order_by(sub.c.nuit, sub.c.hotel, sub.c.adulte)
        return statement.order_by(PrixHotel.nuit, PrixHotel.hotel, PrixHotel.adulte)

    if offer is True:
        statement = statement.where(PrixHotel.prix.is_not(None))
    elif offer is False:
        statement = statement.where(PrixHotel.prix.is_(None))
    return statement.order_by(PrixHotel.releve_le, PrixHotel.nuit, PrixHotel.hotel, PrixHotel.adulte)


def find_prices(limit=None, offset=None, **filters):
    """Liste de dictionnaires sur PrixHotel, pour l'API."""
    statement = price_query(**filters)
    if limit is not None:
        statement = statement.limit(limit)
    if offset:
        statement = statement.offset(offset)
    with open_to_read() as connection:
        return [dict(row) for row in connection.execute(statement).mappings().all()]


def _frame(statement):
    with open_to_read() as connection:
        return pd.read_sql_query(
            statement,
            connection,
            parse_dates={"releve_le": "%Y-%m-%d %H:%M:%S", "nuit": "%Y-%m-%d"},
        )


def competitor_prices(first=None, last=None, hotel=None, adults=2, offer=None):
    """Prix publics des autres hôtels (le mien exclu), du plus ancien au plus récent."""
    statement = price_query(first=first, last=last, hotel=hotel, adults=adults, sent=False, offer=offer)
    return _frame(statement.where(PrixHotel.hotel != my_hotel().short))


def public_prices(first=None, last=None, hotel=None, adults=2, offer=None):
    """Prix publics (le mien compris), du plus ancien au plus récent."""
    return _frame(price_query(first=first, last=last, hotel=hotel, adults=adults, sent=False, offer=offer))


def my_prices(first=None, last=None):
    """Mes prix envoyés à WuBook, du plus ancien au plus récent."""
    return _frame(price_query(first=first, last=last, hotel=my_hotel().short, adults=2, sent=True))


def my_current_prices(first=None, last=None, adults=2):
    """Mes prix lus dans WuBook, du plus ancien au plus récent."""
    return _frame(price_query(first=first, last=last, hotel=my_hotel().short, adults=adults, source=WUBOOK_READ))


def latest_prices(first, last=None, adults=2, sent=None, offer=None):
    """Dernier relevé de chaque nuit et chaque hôtel."""
    return _frame(price_query(first=first, last=last, adults=adults, sent=sent, offer=offer, latest=True))


def my_nights(first=None, last=None):
    """Chambres libres, règle et événement de mes nuits, du plus ancien au plus récent."""
    statement = select(EtatNuit).where(EtatNuit.hotel == my_hotel().short)
    if first is not None:
        statement = statement.where(EtatNuit.nuit >= _day(first))
    if last is not None:
        statement = statement.where(EtatNuit.nuit <= _day(last))
    return _frame(statement.order_by(EtatNuit.releve_le, EtatNuit.nuit))


def next_night_by_adults(days):
    """Nuit à relever parmi les `days` prochaines : la première jamais relevée, sinon la plus anciennement relevée."""
    today = pd.Timestamp.now().normalize()
    nights = pd.date_range(today, periods=max(1, int(days)))
    with open_to_read() as connection:
        statement = (
            select(PrixHotel.nuit, func.max(PrixHotel.releve_le))
            .where(
                PrixHotel.adulte != 2,
                PrixHotel.source.not_in(MY_SOURCES),
                PrixHotel.nuit.between(_day(nights[0]), _day(nights[-1])),
            )
            .group_by(PrixHotel.nuit)
        )
        last = dict(connection.execute(statement).all())
    return min(nights, key=lambda night: last.get(_day(night), ""))


def summary():
    """Nombre de prix relevés, date du premier, première et dernière nuit, autres hôtels, taille en octets."""
    with open_to_read() as connection:
        count, *dates = connection.execute(
            select(func.count(), func.min(PrixHotel.releve_le), func.min(PrixHotel.nuit), func.max(PrixHotel.nuit))
            .select_from(PrixHotel)
        ).one()
        hotels = list(connection.scalars(
            select(PrixHotel.hotel)
            .where(PrixHotel.hotel != my_hotel().short)
            .distinct()
            .order_by(PrixHotel.hotel)
        ))
    since, first, last = (date and pd.Timestamp(date) for date in dates)
    size = db_path().stat().st_size if db_path().exists() else 0
    return {"count": count, "since": since, "first": first, "last": last, "hotels": hotels, "size": size}


def export_csv(first=None, last=None):
    """Dernier prix de chaque jour de relevé, au format d'import de MaReceptionniste."""
    prices = competitor_prices(first, last, offer=True)
    prices["date_releve"] = prices["releve_le"].dt.date
    prices = prices.drop_duplicates(["hotel", "nuit", "date_releve"], keep="last")
    prices = prices.sort_values(["hotel", "nuit", "releve_le"])
    prices = prices.rename(columns={"hotel": "concurrent", "nuit": "date_sejour"})
    return prices[["concurrent", "date_sejour", "prix", "date_releve", "source"]].to_csv(
        sep=";", decimal=",", index=False, float_format="%.2f", date_format="%Y-%m-%d", lineterminator="\r\n"
    )


def backup():
    """Contenu d'une copie de la base, complète même si l'automate écrit au même moment."""
    with open_to_read() as connection:
        return connection.connection.driver_connection.serialize()
