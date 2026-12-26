"""
Scrape les hôtels d'une ville ou d'un hôtel précis sur Agoda pour une date donnée.

Usage:
    python -m hotelrates.scraper.scrape_agoda --ville Grasse --checkin 2026-07-31
    python -m hotelrates.scraper.scrape_agoda --ville Nice --checkin 2026-07-31 --checkout 2026-08-02 --limit 20
    python -m hotelrates.scraper.scrape_agoda --checkin 2026-07-31 --output agoda.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache

import requests
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

from .matching import best_match, best_matches, in_city, words

AGODA_SEARCH_URL = "https://www.agoda.com/fr-fr/search"
AGODA_SUGGEST_URL = (
    "https://www.agoda.com/api/cronos/search/GetUnifiedSuggestResult/3/1/1/0/fr-fr/"
)
FRANCE_COUNTRY_ID = 153
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


@dataclass
class HotelPrice:
    name: str
    area: str
    price_eur: float


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape les prix Agoda des hôtels d'une ville pour une date donnée."
    )
    parser.add_argument(
        "--ville",
        default="Grasse",
        help="Ville recherchée (défaut: Grasse).",
    )
    parser.add_argument(
        "--checkin",
        help="Date d'arrivée au format YYYY-MM-DD.",
    )
    parser.add_argument(
        "--checkout",
        help="Date de départ au format YYYY-MM-DD. Par défaut: le lendemain du checkin.",
    )
    parser.add_argument(
        "--adults",
        type=int,
        default=2,
        help="Nombre d'adultes (défaut: 2).",
    )
    parser.add_argument(
        "--rooms",
        type=int,
        default=1,
        help="Nombre de chambres (défaut: 1).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=30,
        help="Nombre maximum d'hôtels à retourner (défaut: 30).",
    )
    parser.add_argument(
        "--output",
        help="Fichier CSV de sortie. Si absent, affiche les résultats dans la console.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Lance Chromium en mode headless.",
    )
    parser.add_argument(
        "--update-sheet",
        action="store_true",
        help="Met à jour Feuille1 (hôtels hors Aroma) pour les N prochains jours.",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=10,
        help="Nombre de jours à écrire avec --update-sheet (défaut: 10).",
    )
    return parser.parse_args()


def parse_iso_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def build_search_url(
    city_id: int,
    checkin: date,
    checkout: date,
    adults: int = 2,
    rooms: int = 1,
    hotel_id: int | None = None,
) -> str:
    prefix = f"hotel={hotel_id}&selectedproperty={hotel_id}&" if hotel_id else ""
    return (
        f"{AGODA_SEARCH_URL}?{prefix}city={city_id}"
        f"&checkIn={checkin.isoformat()}"
        f"&checkOut={checkout.isoformat()}"
        f"&rooms={rooms}"
        f"&adults={adults}"
        "&children=0"
        "&priceCur=EUR"
        f"&los={(checkout - checkin).days}"
        "&locale=fr-fr"
        "&currency=EUR"
    )


def _suggest(query: str) -> list[dict]:
    response = requests.get(
        AGODA_SUGGEST_URL,
        params={"searchText": query},
        headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
        timeout=20,
    )
    response.raise_for_status()
    return response.json().get("ViewModelList") or []


_CITIES: dict[str, int] = {}


def find_city(ville: str) -> int | None:
    """CityId Agoda d'une ville en France.

    Mouans-Sartoux est chez Agoda un quartier de Mougins : on prend le CityId sans comparer CityName à notre ville.
    """
    if ville in _CITIES:
        return _CITIES[ville]
    wanted = words(ville)
    if not wanted:
        return None
    for item in _suggest(ville):
        if item.get("IsHotel") or item.get("CountryId") != FRANCE_COUNTRY_ID:
            continue
        city_id = item.get("CityId")
        if city_id and words(item.get("Name")) == wanted:
            _CITIES[ville] = int(city_id)
            return _CITIES[ville]
    return None


@lru_cache
def find_properties(name: str, ville: str) -> tuple[int, ...]:
    """ObjectId Agoda de l'hôtel dans cette ville (3 au plus, du plus au moins ressemblant)."""
    city_id = find_city(ville)
    if city_id is None:
        return ()
    candidates: list[HotelPrice] = []
    ids: dict[int, int] = {}
    for rank, item in enumerate(_suggest(f"{name} {ville}")):
        if not item.get("IsHotel"):
            continue
        object_id = item.get("ObjectId")
        if not object_id or int(item.get("CityId") or 0) != city_id:
            continue
        candidates.append(HotelPrice(name=item.get("Name") or "", area="", price_eur=float(rank)))
        ids[rank] = int(object_id)
    ordered = [ids[int(card.price_eur)] for card in best_matches(candidates, name, ville)]
    return tuple(dict.fromkeys(ordered))[:3]


def parse_price_to_float(text: str) -> float | None:
    cleaned = text.replace("\xa0", " ")
    found = re.findall(r"(\d[\d\s.,]*)\s*€", cleaned)
    if not found:
        found = re.findall(r"€\s*(\d[\d\s.,]*)", cleaned)
    if not found:
        return None
    numeric = found[-1].replace(" ", "").replace(",", ".")
    try:
        return float(numeric)
    except ValueError:
        return None


def extract_cards(page: Page) -> list[HotelPrice]:
    raw_cards = page.evaluate(
        r"""
        () => Array.from(document.querySelectorAll('[data-selenium="hotel-item"]')).map((card) => {
            const name = card.querySelector('[data-selenium="hotel-name"]')?.textContent?.trim() || '';
            const area = card.querySelector('[data-selenium="area-city-text"]')?.textContent?.replace(/\s+/g, ' ').trim() || '';
            const priceBlock = card.querySelector('[data-element-name="property-card-price"]');
            const priceText = priceBlock ? priceBlock.textContent.replace(/\s+/g, ' ').trim() : '';
            return { name, area, priceText };
        })
        """
    )

    hotels: list[HotelPrice] = []
    for item in raw_cards:
        if not item["name"]:
            continue
        price = parse_price_to_float(item["priceText"])
        if price is None:
            continue
        hotels.append(
            HotelPrice(
                name=item["name"],
                area=item["area"],
                price_eur=price,
            )
        )
    return hotels


def load_all_results(page: Page, limit: int) -> list[HotelPrice]:
    previous_count = -1
    stable_rounds = 0

    for round_index in range(12):
        page.evaluate(
            """
            () => {
              const card = document.querySelector('[data-selenium="hotel-item"]');
              let el = document.scrollingElement || document.documentElement;
              let node = card ? card.parentElement : null;
              while (node) {
                if (node.scrollHeight > node.clientHeight + 40) {
                  el = node;
                  break;
                }
                node = node.parentElement;
              }
              el.scrollTop = Math.min(el.scrollTop + el.clientHeight, el.scrollHeight);
            }
            """
        )
        page.wait_for_timeout(1200)
        item_count = page.locator('[data-selenium="hotel-item"]').count()
        if item_count >= limit or (item_count == previous_count and round_index >= 4):
            stable_rounds += 1
        else:
            stable_rounds = 0
            previous_count = item_count
        if stable_rounds >= 2:
            break

    return extract_cards(page)[:limit]


def _dismiss_consent(page: Page) -> None:
    for name in ("Accepter", "Tout accepter", "J'accepte", "Accept"):
        try:
            button = page.get_by_role("button", name=name).first
            if button.is_visible(timeout=800):
                button.click(timeout=2000)
                page.wait_for_timeout(400)
                return
        except Exception:
            continue


@contextmanager
def _browser_page(headless: bool = True):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        context = browser.new_context(
            user_agent=DEFAULT_USER_AGENT,
            locale="fr-FR",
            viewport={"width": 1400, "height": 900},
        )
        try:
            yield context.new_page()
        finally:
            context.close()
            browser.close()


def _open_results(
    page: Page,
    city_id: int,
    checkin: date,
    checkout: date,
    adults: int,
    rooms: int,
    limit: int,
    hotel_id: int | None = None,
) -> list[HotelPrice]:
    url = build_search_url(city_id, checkin, checkout, adults, rooms, hotel_id=hotel_id)
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    _dismiss_consent(page)
    try:
        page.wait_for_selector('[data-selenium="hotel-item"]', timeout=20000)
    except PlaywrightTimeoutError as exc:
        body_text = page.locator("body").inner_text(timeout=5000)
        if re.search(r"captcha|robot|verify|challenge|forbidden", body_text, re.I):
            raise RuntimeError("Agoda a probablement déclenché une protection anti-bot.") from exc
        return []
    page.wait_for_timeout(1500)
    return load_all_results(page, limit)


def _price_on_page(
    page: Page,
    name: str,
    ville: str,
    checkin: date,
    checkout: date,
    adults: int = 2,
    rooms: int = 1,
) -> HotelPrice | None:
    city_id = find_city(ville)
    if city_id is None:
        return None
    hotel_ids = find_properties(name, ville)
    if not hotel_ids:
        cards = _open_results(page, city_id, checkin, checkout, adults, rooms, limit=50, hotel_id=None)
        return best_match([card for card in cards if in_city(card.area, ville)], name, ville)
    for hotel_id in hotel_ids:
        cards = _open_results(page, city_id, checkin, checkout, adults, rooms, limit=20, hotel_id=hotel_id)
        found = best_match([card for card in cards if in_city(card.area, ville)], name, ville)
        if found is not None:
            return found
    return None


def hotel_price(
    name: str,
    ville: str,
    checkin: date,
    checkout: date | None = None,
    headless: bool = True,
) -> HotelPrice | None:
    """Prix Agoda d'un hôtel pour une nuit, ou None s'il est absent."""
    if find_city(ville) is None:
        raise RuntimeError(f"Ville inconnue d'Agoda : {ville}")
    if checkout is None:
        checkout = checkin + timedelta(days=1)
    with _browser_page(headless=headless) as page:
        return _price_on_page(page, name, ville, checkin, checkout)


def update_sheet_prices(days: int = 10, sheet_key: str | None = None, headless: bool = True) -> None:
    """Écrit les prix Agoda des hôtels suivis (avec une ville) pour les `days` prochains jours."""
    import os

    import gspread
    import yaml

    from hotelrates.adapters import sheets as ss
    from hotelrates.database import read_hotels
    from hotelrates.limits import MAX_COMPETITOR_PRICE
    from hotelrates.paths import REPO_ROOT

    if sheet_key is None:
        with open(os.path.join(REPO_ROOT, "clients.yml"), "r") as handle:
            sheet_key = yaml.safe_load(handle)["Aroma"]["key"]

    worksheet = ss.open_worksheet(sheet_key, "Feuille1")
    headers = worksheet.row_values(1)
    date_labels = worksheet.col_values(1)
    columns = {header: index for index, header in enumerate(headers, start=1) if header.strip()}
    hotels = [hotel for hotel in read_hotels() if not hotel.mon_hotel and hotel.ville and hotel.short in columns]

    start = date.today()
    nights = [start + timedelta(days=offset) for offset in range(days)]
    cells = []
    missing = []

    with _browser_page(headless=headless) as page:
        for night in nights:
            label = night.strftime("%d/%m/%Y")
            try:
                row = date_labels.index(label) + 1
            except ValueError:
                missing.append(f"{label}: ligne absente")
                continue
            found: dict[str, HotelPrice] = {}
            try:
                for hotel in hotels:
                    card = _price_on_page(page, hotel.name, hotel.ville, night, night + timedelta(days=1))
                    if card is not None:
                        found[hotel.short] = card
                    time.sleep(1.2)
            except RuntimeError as exc:
                print(f"{label} arrêté: {exc}", file=sys.stderr)
                break
            for short, card in found.items():
                price = int(card.price_eur)
                if not 0 < price <= MAX_COMPETITOR_PRICE:
                    continue
                cells.append(gspread.Cell(row=row, col=columns[short], value=price))
                print(f"{label} {short} {price} ({card.name})", flush=True)
            if cells:
                worksheet.update_cells(cells, value_input_option="USER_ENTERED")
                print(f"{len(cells)} cellules écrites.", flush=True)
                cells = []
            absent = [hotel.short for hotel in hotels if hotel.short not in found]
            if absent:
                missing.append(f"{label}: {', '.join(absent)}")
            time.sleep(2)

    if missing:
        print("Sans prix: " + " | ".join(missing))


def scrape_agoda(
    ville: str,
    checkin: date,
    checkout: date,
    adults: int = 2,
    rooms: int = 1,
    limit: int = 30,
    headless: bool = False,
) -> list[HotelPrice]:
    city_id = find_city(ville)
    if city_id is None:
        raise RuntimeError(f"Ville inconnue d'Agoda : {ville}")
    with _browser_page(headless=headless) as page:
        return _open_results(page, city_id, checkin, checkout, adults, rooms, limit=limit)


def write_csv(path: str, hotels: list[HotelPrice]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as file_obj:
        writer = csv.writer(file_obj)
        writer.writerow(["hotel", "zone", "prix_eur"])
        for hotel in hotels:
            writer.writerow([hotel.name, hotel.area, hotel.price_eur])


def main() -> None:
    args = parse_args()

    if args.update_sheet:
        if args.days <= 0:
            print("--days doit être > 0.", file=sys.stderr)
            sys.exit(1)
        try:
            update_sheet_prices(days=args.days, headless=True)
        except Exception as exc:
            print(f"Erreur: {exc}", file=sys.stderr)
            sys.exit(1)
        return

    if not args.checkin:
        print("--checkin est requis sans --update-sheet.", file=sys.stderr)
        sys.exit(1)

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
        hotels = scrape_agoda(
            ville=args.ville,
            checkin=checkin,
            checkout=checkout,
            adults=args.adults,
            rooms=args.rooms,
            limit=args.limit,
            headless=args.headless,
        )
    except Exception as exc:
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
