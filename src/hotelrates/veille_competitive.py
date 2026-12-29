#!/usr/bin/env python
# coding: utf-8


# TODO : re-vérifier les prix avec un algo et un scraping xotelo avancée (sur plusiers jours)
# TODO : scraper avec booking, expedia, sur le site de l’hôtel, trivago, tripadvisor

import random
import threading

import pandas as pd
from concurrent.futures import ThreadPoolExecutor
from . import history
from .database import find_hotel, followed, read_hotels, read_settings
from .limits import MAX_COMPETITOR_PRICE, MIN_OFFICIAL_RATIO, outliers
from .models import ADULTS, BOOKING
from .nights import calendar
from .scraper import xotelo
import importlib
from datetime import date, datetime
pd.set_option('future.no_silent_downcasting', True)

from loguru import logger

# Dernier essai de chaque couple (nuit, hôtel) : un échec n'est pas enregistré et reviendrait toujours en tête.
_attempts = {}
# Agoda, Trip.com et le site d'Accor ouvrent chacun un Chromium, deux à la fois au plus même si plusieurs scripts tournent.
MAX_BROWSERS = 2
_browsers = threading.BoundedSemaphore(MAX_BROWSERS)


def _read_direct(hotel, night, adults=2):
    """Prix du site de l'hôtel, None sans chambre, 0 sans site ou prix écarté. Lève si le site échoue."""
    if not hotel.direct:
        return 0
    site, _, key = hotel.direct.partition(":")
    module = importlib.import_module(f"hotelrates.scraper.{site}")
    if getattr(module, "USES_BROWSER", False):
        with _browsers:
            price = module.lowest_price(key, _night_date(night), adults)
    else:
        price = module.lowest_price(key, _night_date(night), adults)
    if price is None:
        return None
    price = _plausible_price(price)
    # Cas réel : la Bellaudière affichait 30 € pendant sa fermeture, contre 75 € au plus bas ailleurs.
    lowest = history.lowest_known_price(hotel.short)
    if price and lowest and price < lowest * MIN_OFFICIAL_RATIO:
        logger.warning(f"prix du site de {hotel.short} écarté, trop bas: {price} € (au plus bas ailleurs: {lowest:g} €)")
        return 0
    return price


def _official_price(hotel, night):
    """Prix du site de l'hôtel. 0 en cas d'erreur, None s'il n'y a plus de chambre."""
    try:
        return _read_direct(hotel, night)
    except Exception as e:
        logger.warning(f"site de {hotel.short} a échoué: {e}")
        return 0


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
        value = int(float(price) + 0.5)  # 0,50 vers le haut, comme Xotelo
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


def _read_xotelo(hotel, night, adults=2):
    """Prix Xotelo, None sans offre. Lève si le site ne répond pas."""
    price = xotelo.lowest_price(hotel.id_tripadvisor, night, adults)
    if price is None:
        return None
    return _plausible_price(price)


def _read_agoda(hotel, night, adults=2):
    """Prix Agoda, 0 si pas de ville, pas de carte ou prix écarté. Lève si le site ne répond pas."""
    if not hotel.ville:
        return 0
    from .scraper.scrape_agoda import hotel_price

    with _browsers:
        card = hotel_price(hotel.name, hotel.ville, _night_date(night), headless=True, adults=adults)
    return _plausible_price(card.price_eur) if card else 0


def _read_trip(hotel, night, adults=2):
    """Prix Trip.com, 0 si pas de ville, pas de carte ou prix écarté. Lève si le site ne répond pas."""
    if not hotel.ville:
        return 0
    from .scraper.scrape_trip import hotel_price

    with _browsers:
        card = hotel_price(hotel.name, hotel.ville, _night_date(night), adults=adults)
    return _plausible_price(card.price_eur) if card else 0


def _agoda_price(hotel, night) -> int:
    """Prix Agoda d'un hôtel. 0 si absent ou en erreur."""
    try:
        return _read_agoda(hotel, night)
    except Exception as e:
        logger.warning(f"scrape_agoda a échoué pour {hotel.short}: {e}")
        return 0


def _trip_price(hotel, night) -> int:
    """Prix Trip.com d'un hôtel. 0 si absent ou en erreur."""
    try:
        return _read_trip(hotel, night)
    except Exception as e:
        logger.warning(f"scrape_trip a échoué pour {hotel.short}: {e}")
        return 0


# Ajouter un site = ajouter sa fonction ici, sa durée dans bulk_fetch.SECONDS et son nom dans SOURCES.
METHODS = {"direct": _read_direct, "xotelo": _read_xotelo, "agoda": _read_agoda, "trip": _read_trip}


class NoAnswer(Exception):
    """Aucune méthode n'a répondu."""


def fetch_price(hotel, tr_key, night):
    """(prix, source) : site de l'hôtel et Xotelo, le moins cher, puis Agoda, puis Trip.com.

    Sans prix nulle part : (None, "xotelo") si Xotelo dit qu'il n'y a plus de chambre,
    sinon (None, "direct") si le site de l'hôtel le dit, sinon (0, None).
    Agoda et Trip.com cherchent l'hôtel par son nom et sa ville ; sans ville dans la base, ils sont sautés.
    """
    record = find_hotel(hotel)
    official = _official_price(record, night) if record and record.direct else 0
    xotelo_price = _xotelo_price(tr_key, night)
    choices = []
    if official:
        choices.append((official, "direct"))
    if xotelo_price:
        choices.append((xotelo_price, "xotelo"))
    if choices:
        price, source = min(choices)
        logger.debug(f"{hotel} via {source}: {price}")
        return price, source
    if record is None or not record.ville:
        logger.info(f"{hotel}: ni site ni xotelo, et pas de ville pour chercher sur Agoda et Trip.com")
    else:
        logger.info(f"{hotel}: ni site ni xotelo, fallback scrape_agoda")
        price = _agoda_price(record, night)
        if price > 0:
            logger.debug(f"{hotel} via scrape_agoda: {price}")
            return price, "agoda"
        logger.info(f"{hotel}: scrape_agoda sans prix, fallback scrape_trip")
        price = _trip_price(record, night)
        if price > 0:
            logger.debug(f"{hotel} via scrape_trip: {price}")
            return price, "trip"
    if xotelo_price is None:
        return None, "xotelo"
    if official is None:
        return None, "direct"
    return 0, None


def fetch_reading(hotel, night, adults=2, methods=tuple(METHODS)):
    """(prix, source) d'un hôtel pour 1 à 4 adultes, méthodes tirées au sort.

    Premier prix trouvé : (prix, méthode). Un None de n'importe quelle méthode veut dire sans offre.
    Rien trouvé : (None, première méthode qui a dit None), sinon (0, None) = introuvable.
    Si aucune méthode n'a répondu, lève NoAnswer.
    """
    answered = False
    no_offer = None
    for method in random.sample(list(methods), len(methods)):
        try:
            price = METHODS[method](hotel, night, adults)
        except Exception as e:
            logger.warning(f"{method} a échoué pour {hotel.short}: {e}")
            continue
        answered = True
        if price:
            return price, method
        if price is None and no_offer is None:
            no_offer = method
    if not answered:
        raise NoAnswer("aucune méthode n'a répondu")
    if no_offer:
        return None, no_offer
    return 0, None


def fetch_booking(hotel, night, adults=2):
    """(prix au centime, « booking ») de la page Booking de l'hôtel, prix None sans offre. Lève si la page ne répond pas."""
    if not hotel.url_booking:
        raise NoAnswer("pas de page Booking pour cet hôtel")
    from .scraper import scrape_booking

    with _browsers:
        price = scrape_booking.lowest_price(hotel.url_booking, _night_date(night), adults)
    return (None if price is None else round(float(price), 2)), BOOKING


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
