"""Prix de la page Booking d'un hôtel, TVA comprise, sans taxe de séjour."""
from datetime import timedelta
from urllib.parse import urlencode

from .scrape_accor import _browser_page

_EXTRACT = """() => {
    const env = window.booking.env;
    const rooms = env.b_rooms_available_and_soldout || [];
    const offers = rooms.flatMap(room => (room.b_blocks || []).map(block => ({
        price: block.b_raw_price,
        persons: block.b_max_persons,
        charges: ((block.b_price_breakdown_simplified || {}).b_included_charges || []).map(charge => ({
            type: charge.b_type,
            value: charge.b_raw_value,
        })),
    })));
    return {
        checkin: env.b_checkin_date,
        checkout: env.b_checkout_date,
        currency: env.b_selected_currency,
        offers,
    };
}"""


def _lowest(found, night, adults):
    """Prix le plus bas TVA comprise sans taxe de séjour, None sans offre, RuntimeError si la réponse est douteuse."""
    wanted = night.isoformat()
    next_day = (night + timedelta(days=1)).isoformat()
    checkin, checkout = found.get("checkin"), found.get("checkout")
    if checkin != wanted:
        raise RuntimeError(f"Booking a répondu pour {checkin} au lieu de {wanted}")
    if checkout != next_day:
        raise RuntimeError(f"Booking a répondu pour {checkin} → {checkout} au lieu de {wanted} → {next_day}")
    if found.get("currency") != "EUR":
        raise RuntimeError(f"Booking a répondu en {found.get('currency')} au lieu de EUR")
    offers = [offer for offer in found.get("offers") or [] if (offer.get("persons") or 0) >= adults]
    if not offers:
        return None
    prices = []
    for offer in offers:
        charges = offer.get("charges") or []
        if not any(charge.get("type") == "percentage__included" for charge in charges):
            continue
        city_tax = sum(
            float(charge.get("value") or 0)
            for charge in charges
            if str(charge.get("type") or "").startswith("per_person")
        )
        prices.append(round(float(offer["price"]) - city_tax, 2))
    if not prices:
        raise RuntimeError("Booking n'a pas détaillé les taxes")
    return min(prices)


def lowest_price(page_url, night, adults=2):
    """Prix le plus bas sur la page Booking de l'hôtel, ou None sans offre."""
    params = urlencode({
        "checkin": night.isoformat(),
        "checkout": (night + timedelta(days=1)).isoformat(),
        "group_adults": adults,
        "group_children": 0,
        "no_rooms": 1,
        "selected_currency": "EUR",
    })
    with _browser_page() as page:
        page.goto(f"{page_url}?{params}", wait_until="commit", timeout=45000)
        page.wait_for_function("window.booking?.env?.b_rooms_available_and_soldout", timeout=30000)
        found = page.evaluate(_EXTRACT)
    return _lowest(found, night, adults)
