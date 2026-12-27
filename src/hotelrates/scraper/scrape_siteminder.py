"""Prix du site SiteMinder (Esprit d'Azur), TVA comprise, sans taxe de séjour."""
import json
from datetime import timedelta

import httpx

URL = "https://direct-book.com/api/graphql"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "content-type": "application/json",
    "apollo-require-preflight": "true",
}
QUOTE_HASH = "88ebdccd2e646afb33792cca97a0a565ece454e6a98da899adf189a92bb12064"
ROOM_HASH = "5d5a8b8594b15a3d8fc0b564ee08e5315654468e1a4b9ab0690e4c94616c7cc9"
_capacities = {}  # channel -> {uuid: maxOccupancy}, seulement après une lecture réussie


def _get(operation, variables, sha):
    response = httpx.get(
        URL,
        params={
            "operationName": operation,
            "variables": json.dumps(variables),
            "extensions": json.dumps({"persistedQuery": {"version": 1, "sha256Hash": sha}}),
        },
        headers=HEADERS, timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("errors") or "data" not in payload or payload["data"] is None:
        raise RuntimeError(f"SiteMinder a répondu autre chose que prévu pour {operation}")
    return payload["data"]


def _room_caps(channel, checkin, checkout):
    if channel in _capacities:
        return _capacities[channel]
    data = _get("roomTypes", {
        "channelCode": channel, "checkInDate": checkin, "checkOutDate": checkout, "locale": "fr",
    }, ROOM_HASH)
    caps = {str(room["uuid"]): int(room["maxOccupancy"]) for room in data["roomTypes"]}
    _capacities[channel] = caps
    return caps


def lowest_price(key, night, adults=2):
    """Prix le plus bas d'une chambre assez grande, ou None s'il n'y en a plus."""
    channel, _, property_id = key.partition("/")
    checkin, checkout = night.isoformat(), (night + timedelta(days=1)).isoformat()
    caps = _room_caps(channel, checkin, checkout)
    data = _get("quoteSets", {
        "propertyId": int(property_id), "promocode": "", "checkInDate": checkin, "checkOutDate": checkout,
        "adults": adults, "children": 0, "infants": 0, "currencyFrom": "EUR", "currencyTo": "EUR",
        "showMemberDiscount": False,
    }, QUOTE_HASH)
    prices = []
    for quote_set in data.get("quoteSets") or []:
        if caps.get(str(quote_set.get("roomTypeId")), 0) < adults:
            continue
        for quote in quote_set.get("quotes") or []:
            if not quote.get("available") or quote.get("errors"):
                continue
            day = ((quote.get("breakdown") or [{}])[0] or {}).get("date")
            if day != checkin:
                raise RuntimeError(f"SiteMinder a renvoyé la nuit {day} au lieu de {checkin}")
            summary = quote.get("summary") or {}
            gross = ((summary.get("price") or {}).get("gross"))
            extra = ((summary.get("extraAdults") or {}).get("amount") or 0)
            # price.amount contient en plus la taxe de séjour.
            prices.append(float(gross) + float(extra))
    return min(prices) if prices else None
