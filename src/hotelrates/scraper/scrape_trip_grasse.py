"""
Scrape les hôtels autour de Grasse sur Trip.com pour une date donnée.

La page de résultats Trip.com charge ses cartes hôtel en JavaScript : elle est
ouverte dans Chromium, puis les cartes affichées sont lues dans le DOM.

Usage:
    python scrape_trip_grasse.py --checkin 2026-07-31
    python scrape_trip_grasse.py --checkin 2026-07-31 --checkout 2026-08-02 --limit 10
    python scrape_trip_grasse.py --checkin 2026-07-31 --output trip_grasse.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from playwright.sync_api import Error as PlaywrightError, Page, sync_playwright

TRIP_SEARCH_URL = "https://fr.trip.com/hotels/list"

SEARCH_PARAMS = {
    "flexType": "1",
    "fixedDate": "0",
    "cityId": "23038",
    "provinceId": "10216",
    "districtId": "0",
    "countryId": "31",
    "cityName": "Grasse",
    "destName": "Grasse, Alpes-Maritimes, Provence-Alpes-Côte d'Azur, France",
    "searchWord": "Grasse",
    "searchType": "CT",
    "optionId": "23038",
    "searchValue": "19|23038*19*23038",
    "curr": "EUR",
    "locale": "fr-FR",
    "old": "1",
}

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


@dataclass
class HotelPrice:
    name: str
    area: str
    price_eur: float  # taxes et frais inclus


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape les prix Trip.com des hôtels proches de Grasse pour une date donnée."
    )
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


def build_params(checkin: date, checkout: date, adults: int, rooms: int) -> dict[str, str]:
    params = dict(SEARCH_PARAMS)
    params.update(
        {
            "checkin": checkin.isoformat(),
            "checkout": checkout.isoformat(),
            "crn": str(rooms),
            "adult": str(adults),
        }
    )
    return params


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


def scrape_trip_grasse(
    checkin: date,
    checkout: date,
    adults: int = 2,
    rooms: int = 1,
    limit: int = 10,
    timeout: float = 20,
) -> list[HotelPrice]:
    url = f"{TRIP_SEARCH_URL}?{urlencode(build_params(checkin, checkout, adults, rooms))}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(
                user_agent=USER_AGENT,
                locale="fr-FR",
                viewport={"width": 1400, "height": 900},
            )
            page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
            page.wait_for_selector(".list-item .room-price .sale", timeout=timeout * 1000)
            page.wait_for_timeout(1500)  # les prix suivants
            return extract_cards(page)[:limit]
        finally:
            browser.close()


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
        hotels = scrape_trip_grasse(
            checkin=checkin,
            checkout=checkout,
            adults=args.adults,
            rooms=args.rooms,
            limit=args.limit,
        )
    except PlaywrightError as exc:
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