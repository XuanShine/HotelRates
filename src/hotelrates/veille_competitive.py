#!/usr/bin/env python
# coding: utf-8


# TODO : re-vérifier les prix avec un algo et un scraping xotelo avancée (sur plusiers jours)
# TODO : scraper avec booking, expedia, sur le site de l’hôtel, trivago, tripadvisor

import yaml
import pandas as pd
import numpy as np
from random import choice
from . import history
from .adapters import sheets as ss
from .limits import MAX_COMPETITOR_PRICE, outliers
from .paths import REPO_ROOT
from .scraper import xotelo
import importlib
from datetime import date, datetime, timedelta
pd.set_option('future.no_silent_downcasting', True)
import os

from loguru import logger


# Get the folder where this script is located
base_dir = os.path.dirname(os.path.abspath(__file__))


def _load_direct_scrapers():
    """Map short name and TripAdvisor id -> scraper module name from hotels.yml `direct`."""
    by_short = {}
    by_trip = {}
    path = os.path.join(REPO_ROOT, "hotels.yml")
    with open(path, "r") as f_in:
        hotels = yaml.safe_load(f_in) or {}
    for data in hotels.values():
        if not isinstance(data, dict):
            continue
        direct = data.get("direct")
        if not direct:
            continue
        module_name = os.path.splitext(os.path.basename(str(direct)))[0]
        if data.get("short"):
            by_short[data["short"]] = module_name
        if data.get("id_tripadvisor"):
            by_trip[str(data["id_tripadvisor"])] = module_name
    return by_short, by_trip


DIRECT_BY_SHORT, DIRECT_BY_TRIP = _load_direct_scrapers()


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


def _xotelo_price(tr_key, night) -> int:
    try:
        return _plausible_price(xotelo.cost(tr_key, night))
    except Exception as e:
        logger.warning(f"xotelo.cost a échoué: {e}")
        return 0


def _agoda_price(hotel, night) -> int:
    """Prix Agoda d'une colonne du sheet. 0 si absent ou en erreur."""
    from .scraper.scrape_agoda_grasse import scrape_sheet_hotels

    checkin = _night_date(night)
    try:
        found = scrape_sheet_hotels(checkin, [hotel], headless=True)
    except Exception as e:
        logger.warning(f"scrape_agoda_grasse a échoué pour {hotel}: {e}")
        return 0
    card = found.get(hotel)
    if card is None:
        return 0
    return _plausible_price(card.price_eur)


def _trip_price(hotel, night) -> int:
    """Prix Trip.com d'une colonne du sheet. 0 si absent ou en erreur."""
    from .scraper.scrape_agoda_grasse import match_sheet_hotels
    from .scraper.scrape_trip_grasse import scrape_trip_grasse

    checkin = _night_date(night)
    try:
        cards = scrape_trip_grasse(checkin, checkin + timedelta(days=1), limit=30)
    except Exception as e:
        logger.warning(f"scrape_trip_grasse a échoué pour {hotel}: {e}")
        return 0
    card = match_sheet_hotels(cards, [hotel]).get(hotel)
    if card is None:
        return 0
    return _plausible_price(card.price_eur)


def fetch_price(hotel, tr_key, night):
    """(prix, source) : site direct, puis Xotelo, puis Agoda, puis Trip.com. (0, None) sans prix."""
    module_name = DIRECT_BY_SHORT.get(hotel) or DIRECT_BY_TRIP.get(str(tr_key))
    if module_name:
        price = _direct_price(module_name, night)
        if price > 0:
            logger.debug(f"{hotel} via {module_name}: {price}")
            return price, "direct"
        logger.info(f"{hotel}: {module_name} sans prix, fallback xotelo")

    price = _xotelo_price(tr_key, night)
    if price > 0:
        logger.debug(f"{hotel} via xotelo: {price}")
        return price, "xotelo"
    logger.info(f"{hotel}: xotelo sans prix, fallback scrape_agoda_grasse")

    price = _agoda_price(hotel, night)
    if price > 0:
        logger.debug(f"{hotel} via scrape_agoda_grasse: {price}")
        return price, "agoda"
    logger.info(f"{hotel}: scrape_agoda_grasse sans prix, fallback scrape_trip_grasse")

    price = _trip_price(hotel, night)
    if price > 0:
        logger.debug(f"{hotel} via scrape_trip_grasse: {price}")
        return price, "trip"
    return 0, None


def load_df_and_concurrents(key:str) -> tuple[object, dict]:
    """Load the google sheet, worksheet Feuille1 and configHotelsConcurrents
    The dataframe will be fill with news hotels in configHotelsConcurrents.

    Args:
        key (str): key of the google sheet

    Returns:
        tuple[object, dict]: - Dataframe of the Feuille1
                             - dict {<key>: <name>} of the name of hotel concurrents in configHotelsConcurrents
    """
    df = ss.load_df(key)
    # On remplit le tableau avec les hotels qui sont présents dans le worksheet configHotelsConcurrents
    data = ss.open_worksheet(key, "configHotelsConcurrents").get_all_values()
    trip_key = {row[0]: row[1] for row in data[1:] if row[0].strip() and row[1].strip()}
    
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

    Chaque prix trouvé va aussitôt dans l'historique.
    """
    night = pd.Timestamp(dt_date or date.today())
    prices = {}
    for hotel in hotels or trip_key:
        logger.debug(f"update {night} {hotel}")
        price, source = fetch_price(hotel, trip_key[hotel], night)
        if price:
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


if __name__ == "__main__":
    sheet_key = "10vet57RQGSTB2SLOLhwJPehER9nU6gixURsYHv6NULU"
    df, trip_key = load_df_and_concurrents(sheet_key)
    ss.export_values(sheet_key, find_price(trip_key))
    ss.export_values(sheet_key, fill_one_missing_price(df, trip_key))
