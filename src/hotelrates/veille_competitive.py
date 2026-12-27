#!/usr/bin/env python
# coding: utf-8


# TODO : re-vérifier les prix avec un algo et un scraping xotelo avancée (sur plusiers jours)
# TODO : scraper avec booking, expedia, sur le site de l’hôtel, trivago, tripadvisor

import pandas as pd
from concurrent.futures import ThreadPoolExecutor
from . import history
from .database import find_hotel, followed, read_hotels, read_settings
from .limits import MAX_COMPETITOR_PRICE, outliers
from .models import ADULTS
from .nights import calendar
from .scraper import xotelo
import importlib
from datetime import date, datetime
pd.set_option('future.no_silent_downcasting', True)

from loguru import logger

# Dernier essai de chaque couple (nuit, hôtel) : un échec n'est pas enregistré et reviendrait toujours en tête.
_attempts = {}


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


def _pair_key(night, hotel):
    return (pd.Timestamp(night).strftime("%Y-%m-%d"), hotel)


def _remember_attempt(night, hotel):
    _attempts[_pair_key(night, hotel)] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _last_seen(night, hotel, last_readings):
    """Le plus récent entre le dernier relevé et le dernier essai."""
    key = _pair_key(night, hotel)
    return max(last_readings.get(key, ""), _attempts.get(key, ""))


def _last_public_readings(nights, found=None):
    """{(nuit ISO, hôtel): dernier releve_le} pour 2 adultes, avec ou sans offre."""
    if len(nights) == 0:
        return {}
    if found is None:
        found = history.public_prices(nights[0], nights[-1], adults=2)
    if found.empty:
        return {}
    last = found.drop_duplicates(["nuit", "hotel"], keep="last")
    return {
        (pd.Timestamp(row.nuit).strftime("%Y-%m-%d"), row.hotel): pd.Timestamp(row.releve_le).strftime("%Y-%m-%d %H:%M:%S")
        for row in last.itertuples()
    }


def _pick_pair(pairs, last_readings):
    """Couple le plus anciennement vu ; à égalité, la nuit la plus proche."""
    return min(pairs, key=lambda pair: (_last_seen(pair[0], pair[1], last_readings), pair[0], pair[1]))


def find_price(night=None, hotels=None):
    """Relève et enregistre les prix d'une nuit (aujourd'hui par défaut) chez les hôtels suivis.

    Chaque relevé (y compris une absence d'offre) va aussitôt dans l'historique.
    Un échec n'est pas enregistré. Renvoie le nombre de relevés enregistrés.
    """
    night = pd.Timestamp(night or date.today())
    trip_key = followed()
    saved = 0
    for hotel in hotels or trip_key:
        logger.debug(f"update {night} {hotel}")
        price, source = fetch_price(hotel, trip_key[hotel], night)
        _remember_attempt(night, hotel)
        if source is not None:
            history.save_competitor_price(night, hotel, price, source)
            saved += 1
    return saved


def update_oldest_price(days):
    """Relève le couple (nuit, hôtel) dont le dernier relevé public 2 adultes est le plus ancien."""
    settings = read_settings()
    nights = calendar(min(int(days), settings.jours_vente))
    hotels = list(followed())
    if nights.empty or not hotels:
        logger.info("Aucun couple à relever")
        return 0
    pairs = [(night, hotel) for night in nights for hotel in hotels]
    night, hotel = _pick_pair(pairs, _last_public_readings(nights))
    return find_price(night, [hotel])


def _usable_price(night, hotel, last_rows, aberrants):
    """Faux si jamais relevé, dernier relevé sans offre, ou prix aberrant."""
    row = last_rows.get((night, hotel))
    if row is None or pd.isna(row.prix):
        return False
    if night in aberrants.index and hotel in aberrants.columns and bool(aberrants.loc[night, hotel]):
        return False
    return True


def fill_missing_price():
    """Relève un couple sans prix utilisable parmi les nuits à vendre et les hôtels suivis."""
    nights = calendar(read_settings().jours_vente)
    hotels = list(followed())
    if nights.empty or not hotels:
        logger.info("Aucun prix manquant à relever")
        return 0
    found = history.public_prices(nights[0], nights[-1], adults=2)
    last_rows = {}
    if not found.empty:
        last = found.drop_duplicates(["nuit", "hotel"], keep="last")
        last_rows = {(pd.Timestamp(row.nuit).normalize(), row.hotel): row for row in last.itertuples()}
        prices = (
            last.pivot(index="nuit", columns="hotel", values="prix")
            .reindex(index=nights, columns=hotels)
            .astype(float)
        )
    else:
        prices = pd.DataFrame(index=nights, columns=hotels, dtype=float)
    aberrants = outliers(prices)
    missing = [
        (night, hotel)
        for night in nights
        for hotel in hotels
        if not _usable_price(night, hotel, last_rows, aberrants)
    ]
    if not missing:
        logger.info("Aucun prix manquant à relever")
        return 0
    night, hotel = _pick_pair(missing, _last_public_readings(nights, found))
    return find_price(night, [hotel])


def _adult_prices(hotel, night):
    """Relevés Xotelo d'un hôtel pour une nuit : [(nom court, adultes, prix ou None)]."""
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
