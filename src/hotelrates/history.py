"""Historique des prix, dans une base SQLite : un seul fichier, sans serveur.

Chaque relevé s'ajoute aux précédents dans `prixhotel` (et l'état de mes nuits dans `etatnuit`),
pour suivre les prix d'une année sur l'autre.

L'automate, le relevé groupé de l'interface et l'API écrivent, l'interface et l'API lisent. Les heures sont celles de Paris.
"""
from datetime import datetime, timedelta

import pandas as pd
from loguru import logger
from sqlalchemy import func, insert, inspect
from sqlmodel import select

from .database import my_hotel, open_session, open_to_read
from .models import BOOKING, EssaiV2, EtatNuit, MY_SOURCES, PrixHotel, WUBOOK, WUBOOK_READ
from .paths import db_path

CHEAPEST_WITHIN = pd.Timedelta(hours=24)


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _day(night):
    return pd.Timestamp(night).strftime("%Y-%m-%d")


def _start_of(day):
    return f"{_day(day)} 00:00:00"


def _moment(value):
    return pd.Timestamp(value).strftime("%Y-%m-%d %H:%M:%S")


# --- Écriture, par l'automate et l'API ---
# Les prix déjà partis vers WuBook restent envoyés même si l'historique n'a pas pu s'écrire.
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


def save_competitor_price(night, hotel, price, source, adults=2):
    """Enregistre un prix public (ou None si aucune offre) pour le nombre d'adultes donné."""
    day = _day(night)
    adults = int(adults)
    moment = datetime.strptime(_now(), "%Y-%m-%d %H:%M:%S")
    with open_session() as session:
        connection = session.connection()
        while True:
            read_at = moment.strftime("%Y-%m-%d %H:%M:%S")
            existing = connection.execute(
                select(PrixHotel.source).where(
                    PrixHotel.nuit == day,
                    PrixHotel.hotel == hotel,
                    PrixHotel.adulte == adults,
                    PrixHotel.releve_le == read_at,
                )
            ).scalar_one_or_none()
            if existing is None or existing == source:
                break
            moment += timedelta(seconds=1)
        row = _price_row(read_at, day, hotel, price, source, adults)
        return connection.execute(insert(PrixHotel).prefix_with("OR REPLACE"), [row]).rowcount


def save_prices_by_adults(night, readings):
    """`readings` : [(nom court, adultes, prix)] relevés sur Xotelo. Prix None : aucune offre."""
    read_at = _now()
    rows = [_price_row(read_at, night, hotel, price, "xotelo", adults) for hotel, adults, price in readings]
    return _save(prices=rows)


def _my_night_rows(nuits, hotel, read_at):
    """Mon prix envoyé et l'état (chambres, règle, événement) des nuits à venir."""
    prices, nights = [], []
    for night, row in nuits.iterrows():
        price = row["prix"] if "prix" in nuits.columns else None
        free = None if pd.isna(row.get("libre")) else int(row["libre"])
        rooms = None if pd.isna(row.get("dispo")) else int(row["dispo"])
        maj, event = cell_text(row.get("maj")), cell_text(row.get("event"))
        if price is not None and not pd.isna(price):
            prices.append(_price_row(read_at, night, hotel, price, WUBOOK))
        if (price is not None and not pd.isna(price)) or any(value is not None for value in (free, rooms, maj, event)):
            nights.append({
                "releve_le": read_at, "nuit": _day(night), "hotel": hotel,
                "libre": free, "dispo": rooms, "maj": maj, "evenement": event,
            })
    return prices, nights


@never_blocks
def save_my_nights(nuits):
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
    prices, nights = _my_night_rows(nuits[nuits.index >= today], hotel, _now())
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
    """Texte d'une règle ou d'une note, None si elle est vide."""
    if isinstance(value, (int, float)) and not pd.isna(value):
        return f"{value:g}"
    return None if value is None or pd.isna(value) else str(value).strip() or None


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


def cheapest(readings):
    """Même tableau, avec pour chaque ligne le prix le moins cher des dernières 24 heures.

    Pour chaque (nuit, hôtel, adulte), on retient le dernier relevé de chaque source
    s'il a au plus 24 h, puis le moins cher. Un sans-offre remplace le prix du même site,
    pas celui lu ailleurs.
    """
    if readings.empty:
        return readings
    out = readings.copy()
    out["prix"] = out["prix"].astype(float)
    group = out.groupby(["nuit", "hotel", "adulte"], sort=False).ngroup().to_numpy()
    rank = pd.Series(range(len(out)), index=out.index, dtype=float)
    prices, read_at, names = out["prix"].to_numpy(), out["releve_le"].to_numpy(), out["source"].to_numpy()
    # Les prix repris du Google Sheet avaient été lus sur Xotelo : c'est le même site.
    site = out["source"].replace("sheet", "xotelo")
    sources = list(dict.fromkeys(site))
    eligible, origin = {}, {}
    for source in sources:
        # La ligne entière du dernier relevé : un sans-offre remplace l'ancien prix du même site.
        last = rank.where(site == source).groupby(group, sort=False).ffill().to_numpy()
        row = pd.Series(last).fillna(0).astype(int).to_numpy()
        fresh = pd.notna(last) & (read_at - read_at[row] <= CHEAPEST_WITHIN.to_timedelta64())
        eligible[source] = pd.Series(prices[row], index=out.index).where(fresh)
        origin[source] = pd.Series(names[row], index=out.index, dtype=object)
    table = pd.DataFrame(eligible, index=out.index)
    best = table.min(axis=1, skipna=True)
    matrix = table[sources].to_numpy()
    own = matrix[range(len(out)), site.map({source: column for column, source in enumerate(sources)}).to_numpy()]
    use_own = best.notna().to_numpy() & (own == best.to_numpy())
    fallback = pd.Series(pd.NA, index=out.index, dtype=object)
    for source in sources:
        fallback = fallback.mask(fallback.isna() & (table[source] == best), origin[source])
    out["prix"] = best.where(best.notna(), out["prix"])
    out["source"] = out["source"].where(best.isna() | use_own, fallback)
    return out


def _offer_filter(frame, offer):
    if offer is True:
        return frame[frame["prix"].notna()]
    if offer is False:
        return frame[frame["prix"].isna()]
    return frame


def competitor_prices(first=None, last=None, hotel=None, adults=2, offer=None):
    """Prix publics des autres hôtels (le mien exclu), du plus ancien au plus récent."""
    statement = price_query(first=first, last=last, hotel=hotel, adults=adults, sent=False)
    frame = cheapest(_frame(statement.where(PrixHotel.hotel != my_hotel().short)))
    return _offer_filter(frame, offer)


def public_prices(first=None, last=None, hotel=None, adults=2, offer=None):
    """Prix publics (le mien compris), du plus ancien au plus récent."""
    frame = cheapest(_frame(price_query(first=first, last=last, hotel=hotel, adults=adults, sent=False)))
    return _offer_filter(frame, offer)


def lowest_known_price(hotel):
    """Prix le plus bas jamais relevé pour cet hôtel ailleurs que sur son propre site, ou None."""
    known = select(func.min(PrixHotel.prix)).where(
        PrixHotel.hotel == hotel, PrixHotel.prix > 0, PrixHotel.source.not_in((*MY_SOURCES, "direct")),
    )
    with open_to_read() as connection:
        return connection.execute(known).scalar()


def my_prices(first=None, last=None):
    """Mes prix envoyés à WuBook, du plus ancien au plus récent."""
    return _frame(price_query(first=first, last=last, hotel=my_hotel().short, adults=2, sent=True))


def my_current_prices(first=None, last=None, adults=2):
    """Mes prix lus dans WuBook, du plus ancien au plus récent."""
    return _frame(price_query(first=first, last=last, hotel=my_hotel().short, adults=adults, source=WUBOOK_READ))


def my_booking_prices(first=None, last=None, adults=2):
    """Mes prix lus sur Booking, du plus ancien au plus récent."""
    return _frame(price_query(first=first, last=last, hotel=my_hotel().short, adults=adults, source=BOOKING))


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
                # Booking ne couvre que mon hôtel, pas les concurrents de cette nuit.
                PrixHotel.source.not_in((*MY_SOURCES, BOOKING)),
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


def _opt_float(value):
    return None if value is None or pd.isna(value) else float(value)


def save_trial(trial):
    """Enregistre l'essai V2 dans `essaiv2` (une ligne par nuit et par jour). Renvoie le nombre de lignes."""
    if trial is None or trial.empty:
        return 0
    now = _now()
    today = now[:10]
    rows = [
        {
            "nuit": _day(night),
            "jour": today,
            "calcule_le": now,
            "prix_v1": _opt_float(row.get("prix_v1")),
            "prix_v2": _opt_float(row.get("prix_v2")),
            "raison": str(row["raison"]),
            "reserve": _opt_float(row.get("reserve")),
            "vendable": _opt_float(row.get("vendable")),
            "reserve_an": _opt_float(row.get("reserve_an")),
            "prix_an": _opt_float(row.get("prix_an")),
            "moins_cher": _opt_float(row.get("moins_cher")),
            "median": _opt_float(row.get("median")),
            "plus_cher": _opt_float(row.get("plus_cher")),
            "maj": cell_text(row.get("maj")),
        }
        for night, row in trial.iterrows()
    ]
    with open_session() as session:
        return session.connection().execute(insert(EssaiV2).prefix_with("OR REPLACE"), rows).rowcount


def last_trial():
    """Dernier essai V2 enregistré, nuits à partir d'aujourd'hui, triées par nuit."""
    with open_to_read() as connection:
        if not inspect(connection).has_table("essaiv2"):
            return pd.DataFrame(columns=list(EssaiV2.model_fields))
        latest = connection.execute(select(func.max(EssaiV2.calcule_le))).scalar()
        if latest is None:
            return pd.DataFrame(columns=list(EssaiV2.model_fields))
        today = _day(pd.Timestamp.now().normalize())
        statement = (
            select(EssaiV2)
            .where(EssaiV2.calcule_le == latest, EssaiV2.nuit >= today)
            .order_by(EssaiV2.nuit)
        )
        return pd.read_sql_query(
            statement,
            connection,
            parse_dates={"nuit": "%Y-%m-%d", "jour": "%Y-%m-%d", "calcule_le": "%Y-%m-%d %H:%M:%S"},
        )
