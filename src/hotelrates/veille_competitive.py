#!/usr/bin/env python
# coding: utf-8


# TODO : re-vérifier les prix avec un algo et un scraping xotelo avancée (sur plusiers jours)
# TODO : scraper avec booking, expedia, sur le site de l’hôtel, trivago, tripadvisor

import pandas as pd
import numpy as np
from concurrent.futures import ThreadPoolExecutor
from random import choice
from . import history
from .adapters import sheets as ss
from .database import find_hotel, followed, read_hotels
from .limits import MAX_COMPETITOR_PRICE, outliers
from .models import ADULTS
from .scraper import xotelo
import importlib
from datetime import date, datetime
pd.set_option('future.no_silent_downcasting', True)
import os

from loguru import logger


# Get the folder where this script is located
base_dir = os.path.dirname(os.path.abspath(__file__))


def _direct_price(module_name, night):
    """Call hotelrates.scraper.<module>.cost(night). 0 if missing or failed."""
    try:
        mod = importlib.import_module(f"hotelrates.scraper.{module_name}")
    except Exception as e:
        logger.warning(f"import scraper {module_name}: {e}")
        return 0
    cost_fn = getattr(mod, "cost", None)
    if cost_fn is None:
        logger.warning(f"{module_name} n'expose pas cost()")
        return 0
    try:
        price = cost_fn(night)
    except Exception as e:
        logger.warning(f"{module_name}.cost a échoué: {e}")
        return 0
    return _plausible_price(price)


def _night_date(night) -> date:
    if isinstance(night, datetime):
        return night.date()
    if isinstance(night, date):
        return night
    return pd.Timestamp(night).date()


def _plausible_price(price) -> int:
    """Prix entier, ou 0 s'il est absent, illisible ou trop élevé pour être vrai."""
    if not price or price is False:
        return 0
    try:
        value = int(price)
    except (TypeError, ValueError):
        return 0
    if value > MAX_COMPETITOR_PRICE:
        logger.warning(f"prix écarté, supérieur à {MAX_COMPETITOR_PRICE} €: {value}")
        return 0
    return value if value > 0 else 0


def _xotelo_price(tr_key, night) -> int | None:
    """Prix entier sur Xotelo, None si Xotelo a répondu sans offre, 0 en cas d'échec ou de prix écarté."""
    try:
        price = xotelo.lowest_price(tr_key, night)
    except Exception as e:
        logger.warning(f"xotelo.lowest_price a échoué: {e}")
        return 0
    if price is None:
        return None
    return _plausible_price(price)


def _agoda_price(hotel, night) -> int:
    """Prix Agoda d'un hôtel. 0 si absent ou en erreur."""
    from .scraper.scrape_agoda import hotel_price

    try:
        card = hotel_price(hotel.name, hotel.ville, _night_date(night), headless=True)
    except Exception as e:
        logger.warning(f"scrape_agoda a échoué pour {hotel.short}: {e}")
        return 0
    return _plausible_price(card.price_eur) if card else 0


def _trip_price(hotel, night) -> int:
    """Prix Trip.com d'un hôtel. 0 si absent ou en erreur."""
    from .scraper.scrape_trip import hotel_price

    try:
        card = hotel_price(hotel.name, hotel.ville, _night_date(night))
    except Exception as e:
        logger.warning(f"scrape_trip a échoué pour {hotel.short}: {e}")
        return 0
    return _plausible_price(card.price_eur) if card else 0


def fetch_price(hotel, tr_key, night):
    """(prix, source) : site direct, puis Xotelo, puis Agoda, puis Trip.com.

    Renvoie (None, "xotelo") si Xotelo a répondu sans offre d'un site retenu et qu'aucune autre source n'a trouvé de prix,
    ou (0, None) en cas d'échec ou de prix écarté partout.
    Agoda et Trip.com cherchent l'hôtel par son nom et sa ville ; sans ville dans la base, ils sont sautés.
    """
    record = find_hotel(hotel)
    if record and record.direct:
        price = _direct_price(record.direct, night)
        if price > 0:
            logger.debug(f"{hotel} via {record.direct}: {price}")
            return price, "direct"
        logger.info(f"{hotel}: {record.direct} sans prix, fallback xotelo")

    xotelo_price = _xotelo_price(tr_key, night)
    if xotelo_price:
        logger.debug(f"{hotel} via xotelo: {xotelo_price}")
        return xotelo_price, "xotelo"
    no_offer = (None, "xotelo") if xotelo_price is None else (0, None)
    if record is None or not record.ville:
        logger.info(f"{hotel}: xotelo sans prix, et pas de ville pour chercher sur Agoda et Trip.com")
        return no_offer
    logger.info(f"{hotel}: xotelo sans prix, fallback scrape_agoda")

    price = _agoda_price(record, night)
    if price > 0:
        logger.debug(f"{hotel} via scrape_agoda: {price}")
        return price, "agoda"
    logger.info(f"{hotel}: scrape_agoda sans prix, fallback scrape_trip")

    price = _trip_price(record, night)
    if price > 0:
        logger.debug(f"{hotel} via scrape_trip: {price}")
        return price, "trip"
    return no_offer


def load_df_and_concurrents(key:str) -> tuple[object, dict]:
    """Load the google sheet, worksheet Feuille1, and the followed hotels of the database.
    A followed hotel without a column gets one, in the dataframe and in the Sheet.

    Args:
        key (str): key of the google sheet

    Returns:
        tuple[object, dict]: - Dataframe of the Feuille1
                             - dict {<column>: <TripAdvisor id>} of the followed hotels
    """
    df = ss.load_df(key)
    trip_key = followed()

    for hotel in trip_key.keys():
        if hotel not in df.columns:
            df[hotel] = np.nan
            WORKSHEET = ss.open_worksheet(key, "Feuille1")
            next_col = len(WORKSHEET.row_values(1)) + 1
            WORKSHEET.add_cols(1)
            WORKSHEET.update_cell(1, next_col, hotel)
            
    return df, trip_key


# Les trois fonctions suivantes ne renvoient que les prix relevés, à écrire avec
# sheets.export_values. Un échec donne NaN, qui laisse l'ancien prix dans le Sheet.

def find_price(trip_key, dt_date=None, hotels=None):
    """Prix d'une nuit (aujourd'hui par défaut) chez les concurrents (tous par défaut).

    Chaque relevé (y compris une absence d'offre) va aussitôt dans l'historique.
    """
    night = pd.Timestamp(dt_date or date.today())
    prices = {}
    for hotel in hotels or trip_key:
        logger.debug(f"update {night} {hotel}")
        price, source = fetch_price(hotel, trip_key[hotel], night)
        if source is not None:
            history.save_competitor_price(night, hotel, price, source)
        prices[hotel] = price or np.nan
    return pd.DataFrame(prices, index=[night], dtype=float)


def fill_one_missing_price(df, trip_key, random=False):
    """Prix d'une case vide ou aberrante."""
    today = pd.Timestamp.now().normalize()
    prices = df.loc[df.index >= today, list(trip_key)]
    missing = (prices.isna() | outliers(prices)).stack()
    missing = missing[missing].index.tolist()
    if not missing:
        return pd.DataFrame()
    night, hotel = choice(missing if random else missing[:10])
    return find_price(trip_key, night, [hotel])


def update_random_price(df, trip_key, days):
    """Refresh one random competitor price in the next `days` nights (today included)."""
    days = int(days)
    if days < 1:
        logger.warning(f"days must be >= 1, got {days}")
        return pd.DataFrame()
    today = pd.Timestamp.now().normalize()
    nights = df.index[(df.index >= today) & (df.index < today + pd.Timedelta(days=days))]
    if nights.empty or not trip_key:
        logger.info(f"no dates in the next {days} days")
        return pd.DataFrame()
    return find_price(trip_key, choice(nights), [choice(list(trip_key))])


def _adult_prices(hotel, night):
    """Relevés Xotelo d'un hôtel pour une nuit : [(colonne du Sheet, adultes, prix ou None)]."""
    counts = ADULTS if hotel.mon_hotel else tuple(count for count in ADULTS if count != 2)
    readings = []
    for adults in counts:
        try:
            price = xotelo.lowest_price(hotel.id_tripadvisor, night, adults)
        except Exception as e:
            logger.warning(f"xotelo.lowest_price a échoué pour {hotel.short} ({adults} adultes): {e}")
            break
        if price is None:
            readings.append((hotel.short, adults, None))
        else:
            plausible = _plausible_price(price)
            if plausible:
                readings.append((hotel.short, adults, plausible))
    return readings


def update_prices_by_adults(days):
    """Relève sur Xotelo les prix d'une nuit pour 1 à 4 adultes, les miens compris. Renvoie la nuit et le nombre de relevés."""
    night = history.next_night_by_adults(days)
    hotels = read_hotels()
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda hotel: _adult_prices(hotel, night), hotels))
    readings = [reading for group in results for reading in group]
    if not readings:
        raise RuntimeError("Xotelo n'a répondu pour aucun hôtel")
    history.save_prices_by_adults(night, readings)
    return night, len(readings)


if __name__ == "__main__":
    sheet_key = "10vet57RQGSTB2SLOLhwJPehER9nU6gixURsYHv6NULU"
    df, trip_key = load_df_and_concurrents(sheet_key)
    ss.export_values(sheet_key, find_price(trip_key))
    ss.export_values(sheet_key, fill_one_missing_price(df, trip_key))
