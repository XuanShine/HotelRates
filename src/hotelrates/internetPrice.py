"""Envoi des prix de Feuille2 vers WuBook."""
import pandas as pd
from loguru import logger

from .adapters.sheets import describe_dates, load_df
from .limits import price_bounds
from .wubook_api import room_to_code, upload_prices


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


if __name__ == "__main__":
    upload_prices_df(load_df("10vet57RQGSTB2SLOLhwJPehER9nU6gixURsYHv6NULU", "Feuille2"))
