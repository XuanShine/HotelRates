"""
Scrape les hôtels d'une ville ou d'un hôtel précis sur Trip.com pour une date donnée.

La page de résultats Trip.com charge ses cartes hôtel en JavaScript : elle est
ouverte dans Chromium, puis les cartes affichées sont lues dans le DOM.

Usage:
    python -m hotelrates.scraper.scrape_trip --ville Grasse --checkin 2026-07-31
    python -m hotelrates.scraper.scrape_trip --ville Nice --checkin 2026-07-31 --checkout 2026-08-02 --limit 10
    python -m hotelrates.scraper.scrape_trip --checkin 2026-07-31 --output trip.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from playwright.sync_api import (
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from .matching import best_match, in_city, words

TRIP_HOME_URL = "https://fr.trip.com/hotels/"
TRIP_SEARCH_URL = "https://fr.trip.com/hotels/list"
FRANCE_COUNTRY_ID = 31

SEARCH_PARAMS = {
    "flexType": "1",
    "fixedDate": "0",
    "districtId": "0",
    "curr": "EUR",
    "locale": "fr-FR",
    "old": "1",
}

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

_PLACES: dict[tuple[str | None, str], dict] = {}


@dataclass
class HotelPrice:
    name: str
    area: str
    price_eur: float  # prix affiché ; hotel_price retire ensuite la taxe de séjour


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape les prix Trip.com des hôtels d'une ville pour une date donnée."
    )
    parser.add_argument("--ville", default="Grasse", help="Ville recherchée (défaut: Grasse).")
    parser.add_argument("--checkin", required=True, help="Date d'arrivée au format YYYY-MM-DD.")
    parser.add_argument(
        "--checkout",
        help="Date de départ au format YYYY-MM-DD. Par défaut: le lendemain du checkin.",
    )
    parser.add_argument("--adults", type=int, default=2, help="Nombre d'adultes (défaut: 2).")
    parser.add_argument("--rooms", type=int, default=1, help="Nombre de chambres (défaut: 1).")
    parser.add_argument("--limit", type=int, default=10, help="Nombre max d'hôtels (défaut: 10).")
    parser.add_argument("--output", help="Fichier CSV de sortie.")
    return parser.parse_args()


def parse_iso_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def _suggestions(page: Page, query: str, timeout: float = 20) -> list[dict]:
    """Suggestions villes (CT) et hôtels (H) renvoyées par Trip.com pour `query`."""
    page.goto(TRIP_HOME_URL, wait_until="domcontentloaded", timeout=45000)
    field = page.locator("input[placeholder]").first
    field.wait_for(state="visible", timeout=timeout * 1000)
    field.click()

    def is_reply(response) -> bool:
        if "getHotelKeywords" not in response.url or response.request.method != "POST":
            return False
        try:
            body = response.request.post_data_json or {}
        except Exception:
            return False
        return (body.get("queryInfo") or {}).get("keyword") == query

    # Quand la page est lente, la première saisie peut partir avant que le JS n'écoute : jusqu'à 4 essais.
    reply = None
    for attempt in range(4):
        if attempt:
            field.fill("")
        try:
            with page.expect_response(is_reply, timeout=(timeout / 4) * 1000) as reply:
                field.fill(query)
            break
        except PlaywrightTimeoutError:
            if attempt == 3:
                raise

    data = reply.value.json().get("data") or {}
    keywords = (data.get("mainKeywordList") or {}).get("keywords") or []
    results = []
    for item in keywords:
        info = (item.get("keyword") or {}).get("keywordContentInfo") or {}
        kind = info.get("tripType")
        if kind not in ("CT", "H"):
            continue
        # controlInfo peut être incomplet sur les autres types (LM, T) : lu seulement pour CT et H.
        region = (item.get("controlInfo") or {}).get("regionInfo") or {}
        basic = region.get("basicCityModel") or {}
        display = region.get("displayCityModel") or {}
        keyword_id = info.get("keywordId")
        city_id = basic.get("cityId")
        if keyword_id is None or city_id is None:
            continue
        results.append(
            {
                "type": kind,
                "id": int(keyword_id),
                "name": info.get("keyword") or "",
                "ville": display.get("cityName") or "",
                "cityId": int(city_id),
                "provinceId": basic.get("provinceId"),
                "countryId": basic.get("countryId"),
            }
        )
    return results


def choose_city(suggestions: list[dict], ville: str) -> dict | None:
    """Première ville française de la liste correspondant à `ville`, ou None."""
    wanted = words(ville)
    if not wanted:
        return None
    for place in suggestions:
        if place.get("type") != "CT" or place.get("countryId") != FRANCE_COUNTRY_ID:
            continue
        if words(place.get("name")) == wanted:
            return place
    return None


def choose_hotel(suggestions: list[dict], name: str, ville: str) -> dict | None:
    """Meilleur hôtel de la liste pour ce nom et cette ville, ou None."""
    cards: list[HotelPrice] = []
    by_rank: dict[int, dict] = {}
    for rank, place in enumerate(suggestions):
        if place.get("type") != "H" or not in_city(place.get("ville"), ville):
            continue
        if place.get("countryId") not in (None, FRANCE_COUNTRY_ID):
            continue
        cards.append(HotelPrice(name=place.get("name") or "", area=place.get("ville") or "", price_eur=float(rank)))
        by_rank[rank] = place
    chosen = best_match(cards, name, ville)
    return by_rank[int(chosen.price_eur)] if chosen else None


def build_params(
    place: dict,
    checkin: date,
    checkout: date,
    adults: int = 2,
    rooms: int = 1,
) -> dict[str, str]:
    kind = place["type"]
    city_id = place["cityId"]
    if kind == "H":
        option_id = place["id"]
        search_value = f"31|{option_id}*31*{option_id}"
    else:
        option_id = city_id
        search_value = f"19|{city_id}*19*{city_id}"
    return {
        **SEARCH_PARAMS,
        "cityId": str(city_id),
        "provinceId": str(place.get("provinceId") or 0),
        "countryId": str(place.get("countryId") or FRANCE_COUNTRY_ID),
        "cityName": place.get("ville") or place["name"],
        "destName": place["name"],
        "searchWord": place["name"],
        "searchType": kind,
        "optionId": str(option_id),
        "searchValue": search_value,
        "checkin": checkin.isoformat(),
        "checkout": checkout.isoformat(),
        "crn": str(rooms),
        "adult": str(adults),
    }


def parse_euros(text: str) -> float | None:
    """« 1 234 € » -> 1234.0. None si le texte n'est pas un prix en euros."""
    match = re.fullmatch(r"(\d+(?:[.,]\d{1,2})?)€", re.sub(r"\s", "", text))
    return float(match.group(1).replace(",", ".")) if match else None


def extract_cards(page: Page) -> list[HotelPrice]:
    cards = page.evaluate(
        """
        () => Array.from(document.querySelectorAll('.list-item'), (card) => {
            const text = (selector) => card.querySelector(selector)?.textContent.trim() || '';
            const area = Array.from(card.querySelectorAll('.position-desc'), (el) => el.textContent.trim());
            // .sale est le prix à payer. Un éventuel prix barré est à côté.
            return { name: text('.hotelName'), area: area.join(' '), price: text('.room-price .sale') };
        })
        """
    )
    return [
        HotelPrice(name=card["name"], area=card["area"], price_eur=price)
        for card in cards
        if card["name"] and (price := parse_euros(card["price"])) is not None
    ]


@contextmanager
def _browser_page():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            yield browser.new_page(
                user_agent=USER_AGENT,
                locale="fr-FR",
                viewport={"width": 1400, "height": 900},
            )
        finally:
            browser.close()


def _find_key(value, key):
    if isinstance(value, dict):
        if key in value:
            return value[key]
        for item in value.values():
            found = _find_key(item, key)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_key(item, key)
            if found is not None:
                return found
    return None


def _prices_without_city_tax(html):
    """{nom: (total, prix sans taxe de séjour)} lu dans le HTML de la page."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', html, re.S)
    texts = []
    for chunk in chunks:
        try:
            texts.append(json.loads(f'"{chunk}"'))
        except json.JSONDecodeError:
            continue
    blob = "".join(texts)
    payload = None
    for line in blob.splitlines():
        if "priceInfoLayer" not in line:
            continue
        _, _, raw = line.partition(":")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        break
    hotels = _find_key(payload, "hotelList") if payload is not None else None
    prices = {}
    for hotel in hotels or []:
        name = (((hotel.get("hotelInfo") or {}).get("nameInfo") or {}).get("name"))
        rooms = hotel.get("roomInfo") or []
        layer = (rooms[0].get("priceInfoLayer") if rooms else None) or {}
        total = parse_euros((((layer.get("total") or {}).get("content")) or ""))
        if not name or total is None:
            continue
        taxes = [
            parse_euros(item.get("content") or "")
            for item in ((layer.get("payAtHotel") or {}).get("items") or [])
            if "taxe de séjour" in (item.get("title") or "").lower()
        ]
        if None in taxes:  # montant illisible : pas de prix plutôt qu'un prix avec la taxe
            continue
        prices[name] = (total, round(total - sum(taxes), 2))
    return prices


def hotel_price(
    name: str,
    ville: str,
    checkin: date,
    checkout: date | None = None,
    timeout: float = 20,
    adults: int = 2,
) -> HotelPrice | None:
    """Prix Trip.com d'un hôtel pour une nuit, ou None s'il est absent ou complet."""
    if checkout is None:
        checkout = checkin + timedelta(days=1)
    with _browser_page() as page:
        place = _PLACES.get((name, ville))
        if place is None:
            place = choose_hotel(_suggestions(page, f"{name} {ville}", timeout), name, ville)
            if place is None:
                return None
            _PLACES[(name, ville)] = place

        url = f"{TRIP_SEARCH_URL}?{urlencode(build_params(place, checkin, checkout, adults=adults))}"
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector(".list-item .room-price .sale", timeout=timeout * 1000)
        except PlaywrightTimeoutError:
            return None
        page.wait_for_timeout(1500)
        card = best_match(extract_cards(page), name, ville)
        if card is None:
            return None
        details = _prices_without_city_tax(page.content())
        if card.name not in details:
            raise RuntimeError("Détail des prix Trip.com absent")
        total, price = details[card.name]
        if abs(total - card.price_eur) > 1:
            raise RuntimeError("Détail des prix Trip.com incohérent")
        card.price_eur = price
        return card


def scrape_trip(
    ville: str,
    checkin: date,
    checkout: date,
    adults: int = 2,
    rooms: int = 1,
    limit: int = 10,
    timeout: float = 20,
) -> list[HotelPrice]:
    with _browser_page() as page:
        place = _PLACES.get((None, ville))
        if place is None:
            place = choose_city(_suggestions(page, ville, timeout), ville)
            if place is None:
                raise RuntimeError(f"Ville inconnue de Trip.com : {ville}")
            _PLACES[(None, ville)] = place

        url = f"{TRIP_SEARCH_URL}?{urlencode(build_params(place, checkin, checkout, adults, rooms))}"
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_selector(".list-item .room-price .sale", timeout=timeout * 1000)
        page.wait_for_timeout(1500)  # les prix suivants
        return extract_cards(page)[:limit]


def write_csv(path: str, hotels: list[HotelPrice]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as file_obj:
        writer = csv.writer(file_obj)
        writer.writerow(["hotel", "zone", "prix_eur"])
        for hotel in hotels:
            writer.writerow([hotel.name, hotel.area, hotel.price_eur])


def main() -> None:
    args = parse_args()

    try:
        checkin = parse_iso_date(args.checkin)
        checkout = parse_iso_date(args.checkout) if args.checkout else checkin + timedelta(days=1)
    except ValueError:
        print("Les dates doivent être au format YYYY-MM-DD.", file=sys.stderr)
        sys.exit(1)

    if checkout <= checkin:
        print("La date de départ doit être strictement postérieure à la date d'arrivée.", file=sys.stderr)
        sys.exit(1)

    try:
        hotels = scrape_trip(
            ville=args.ville,
            checkin=checkin,
            checkout=checkout,
            adults=args.adults,
            rooms=args.rooms,
            limit=args.limit,
        )
    except (PlaywrightError, RuntimeError) as exc:
        print(f"Erreur: {exc}", file=sys.stderr)
        sys.exit(1)

    if not hotels:
        print("Aucun hôtel avec prix trouvé.")
        return

    if args.output:
        write_csv(args.output, hotels)
        print(f"{len(hotels)} hôtels enregistrés dans {args.output}")
        return

    print(json.dumps([hotel.__dict__ for hotel in hotels], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
