"""Prix du site Reservit (Casabella, Bellaudière), TVA comprise, sans taxe de séjour."""
from datetime import timedelta

import httpx

URL = "https://secure.reservit.com/api/rs/bestprice/{key}"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
}


def lowest_price(key, night, adults=2):
    """Prix le plus bas, ou None si le site n'a plus de chambre."""
    response = httpx.get(
        URL.format(key=key),
        params={
            "lang": "FR", "version": 2, "nbroom": 1,
            "fromdate": night.isoformat(), "todate": (night + timedelta(days=1)).isoformat(),
            "roomAge1": ",".join(["40"] * adults),  # un âge 40 par adulte ; nbadt est ignoré
        },
        headers=HEADERS, timeout=20,
    )
    response.raise_for_status()
    price = response.json()["bestPrice_unFormatted"]
    return float(price) if price > 0 else None
