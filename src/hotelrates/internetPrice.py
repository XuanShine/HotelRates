"""Envoi des prix de Feuille2 vers WuBook, et lecture de mes prix en vente."""
import pandas as pd
from loguru import logger

from . import database
from .adapters.sheets import describe_dates, load_df
from .limits import price_bounds
from .wubook_api import fetch_prices, room_to_code, upload_prices


def upload_prices_df(df):
    """Envoie le prix de chaque nuit à partir d'aujourd'hui, entre le minimum et le maximum choisis.

    WuBook attend une liste d'un prix par jour, sans date. Chaque prix est donc replacé sur son
    jour : une nuit absente du Sheet ou sans prix devient None et garde son prix dans WuBook.
    """
    today = pd.Timestamp.now().normalize()
    rooms = [name for name in df.columns if name in room_to_code]
    prices = df.loc[df.index >= today, rooms].apply(pd.to_numeric, errors="coerce")
    if prices.isna().all(axis=None):
        raise ValueError("Feuille2 n'a aucun prix à partir d'aujourd'hui, rien n'est envoyé")
    prices = prices.reindex(pd.date_range(today, prices.index.max()))

    missing = prices.index[prices.isna().any(axis=1)]
    if len(missing):
        logger.warning(f"Nuits sans prix, non envoyées: {describe_dates(missing)}")
    lowest, highest = price_bounds()
    too_high = prices.index[(prices > highest).any(axis=1)]
    if len(too_high):
        logger.warning(f"Prix ramené au maximum ({highest:g} €): {describe_dates(too_high)}")

    prices = prices.clip(lowest, highest).round(2)
    upload_prices(
        today.strftime("%d/%m/%Y"),
        {
            room_to_code[name]: [None if pd.isna(price) else price for price in prices[name]]
            for name in rooms
        },
    )


def read_my_prices(days):
    """Lit dans WuBook mes prix en vente pour les `days` prochaines nuits, selon « Synchro adulte ».

    Renvoie {adultes: {nuit (Timestamp): prix}}. Si plusieurs types de chambres ont le même nombre
    d'adultes, le prix le moins cher est gardé. Un prix absent, non numérique ou inférieur à 0,01 € est ignoré.
    """
    by_adults = {}
    for room in database.read_rooms():
        if room.synchro_adulte is not None:
            by_adults.setdefault(room.synchro_adulte, []).append(room.id)
    if not by_adults:
        return {}

    today = pd.Timestamp.now().normalize()
    nights = pd.date_range(today, periods=max(1, int(days)))
    room_ids = [room_id for ids in by_adults.values() for room_id in ids]
    raw = fetch_prices(nights[0].strftime("%d/%m/%Y"), nights[-1].strftime("%d/%m/%Y"), room_ids)

    result = {}
    for adults, ids in by_adults.items():
        per_night = {}
        for room_id in ids:
            values = raw.get(str(room_id)) or []
            for night, value in zip(nights, values):
                if isinstance(value, bool) or value is None:
                    continue
                try:
                    amount = float(value)
                except (TypeError, ValueError):
                    continue
                if pd.isna(amount) or amount < 0.01:
                    continue
                if night not in per_night or amount < per_night[night]:
                    per_night[night] = amount
        result[adults] = per_night
    return result


if __name__ == "__main__":
    upload_prices_df(load_df("10vet57RQGSTB2SLOLhwJPehER9nU6gixURsYHv6NULU", "Feuille2"))
