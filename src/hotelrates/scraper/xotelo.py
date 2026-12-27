from dataclasses import dataclass
from datetime import date, timedelta

import httpx
from loguru import logger

r = httpx.Client()
VAT = 0.10  # TVA de l'hébergement en France
# Sites qui comptent dans lowest_price : les grands sites et les sites officiels (choix du 27/12/2026).
# Ce sont les noms donnés par Xotelo. Les autres sites restent visibles dans rates().
KEPT_SITES = {
    "Booking.com", "Expedia.com", "Hotels.com", "Agoda.com", "Trip.com",
    "Official Site", "B&B Hotels", "ibis", "ibis Budget",
}


@dataclass(frozen=True)
class Rate:
    """Tarif d'un site pour une nuit."""

    source: str  # nom du site chez Xotelo : Booking.com, Expedia.com, Agoda.com, ibis…
    price: float  # euros TTC : TVA comprise, sans la taxe de séjour


def rates(hotel_key, date, adults=2) -> list[Rate]:
    """Tarifs par site, TVA comprise (sans la taxe de séjour), du moins au plus cher.

    Le champ ``rate`` de Xotelo est toujours hors taxes (vérifié le 27/12/2026 sur
    Booking, Agoda, Trip.com et Accor). Le champ ``tax`` est ignoré car il pourrait
    contenir la taxe de séjour.
    """
    url_base = "https://data.xotelo.com/api/rates"
    query = {
        "hotel_key": hotel_key,
        "chk_in": date.strftime("%Y-%m-%d"),
        "chk_out": (date + timedelta(days=1)).strftime("%Y-%m-%d"),
        "currency": "EUR",
        "adults": adults,
    }
    res = r.get(url_base, params=query, timeout=15)
    res.raise_for_status()
    data = res.json()["result"]["rates"]
    logger.debug(f"data: {data}")
    # Un site sans prix (rate absent ou nul) ne doit pas passer pour le moins cher.
    offers = [
        Rate(site["name"], round(site["rate"] * (1 + VAT), 2))
        for site in data or []
        if site.get("rate")
    ]
    return sorted(offers, key=lambda offer: offer.price)


def lowest_price(hotel_key, date, adults=2):
    """Prix le plus bas des sites retenus (KEPT_SITES), TVA comprise. None s'ils n'ont aucune offre."""
    prices = [offer.price for offer in rates(hotel_key, date, adults) if offer.source in KEPT_SITES]
    # 82,50 donne 83, comme le ROUND de SQLite qui a converti les anciens relevés (database.py).
    return int(min(prices) + 0.5) if prices else None


def cost(hotel_key, date):
    """Prix le plus bas des sites retenus, TVA comprise. 0 si aucun.
    date: datetime"""
    try:
        return lowest_price(hotel_key, date) or 0
    except httpx.HTTPStatusError as e:
        logger.error(f"Erreur HTTP {e.response.status_code} pour l'URL {e.request.url}")
        return 0
    except Exception as e:
        logger.error(f"Réponse Xotelo inexploitable pour {hotel_key}: {e!r}")
        return 0


def get_price(hotel_key, start, end):
    """start: datetime
    end: datetime"""
    assert start < end
    result = []
    while start < end:
        result.append(cost(hotel_key, start))
        start += timedelta(days=1)
        logger.debug((end - start).days)
    return result


if __name__ == "__main__":
    for offer in rates("g187221-d584620", date.today()):
        print(offer.source, offer.price)
