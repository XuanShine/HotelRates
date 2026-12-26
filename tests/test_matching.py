"""Hotel matching by name and city, without network or Playwright."""
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src")]

from hotelrates import database
from hotelrates.scraper.matching import best_match, best_matches, in_city, matches, words


@dataclass
class Card:
    name: str
    area: str
    price_eur: float


# Real cards observed on Agoda, plus a synthetic Ibis Budget in Mouans-Sartoux and Bellaudiere variants.
CARDS = [
    Card("B&B HOTEL Cannes Mouans Sartoux", "Mouans-Sartoux, Mougins - Voir sur la carte", 68),
    Card("Urban Style Cannes Mouans-Sartoux", "Mouans-Sartoux, Mougins - Voir sur la carte", 66),
    Card("ibis budget Cannes Mouans Sartoux", "Mouans-Sartoux, Mougins - Voir sur la carte", 55),
    Card("ibis Cannes Mouans Sartoux", "Mouans-Sartoux, Mougins - Voir sur la carte", 104),
    Card("Logis Hotel CasaBella", "Mouans-Sartoux, Mougins - Voir sur la carte", 82),
    Card("Best Western Plus Hotel Elixir Grasse", "Plan de Grasse, Grasse - Voir sur la carte", 117),
    Card("Hotel de la Poste Piscine", "Peymeinade, Saint-Vallier-de-Thiey - Voir sur la carte", 57),
    Card("Hotel le Prejoly", "St-Vallier-de-Thiey, Saint-Vallier-de-Thiey - Voir sur la carte", 71),
    Card("Hotel Panorama", "Centre-ville de Grasse, Grasse - Voir sur la carte", 61),
    Card("Logis Hotel La Bellaudiere", "Centre-ville de Grasse, Grasse - Voir sur la carte", 75),
    Card("Hôtel La Bellaudière", "Centre-ville de Grasse, Grasse - Voir sur la carte", 85),
    Card("Hotel Esprit d'Azur", "Nice centre, Nice - À 0,3 km du centre", 47),
    Card("OKKO Hotels Nice Aeroport", "Aéroport Nice -Côte d'Azur, Nice - Voir sur la carte", 80),
    Card("ibis budget Cannes Centre-Ville", "Centre-ville de Cannes, Cannes - Voir sur la carte", 72),
    Card("ibis budget Cannes Centre Ville", "Centre-ville de Cannes, Cannes - Voir sur la carte", 65),
]


class MatchingTests(unittest.TestCase):
    def test_words_normalizes_accents_bnb_and_saints(self):
        for variant in ("B&B", "B & B", "b and b", "BnB"):
            self.assertEqual(words(f"{variant} Hotel"), {"bnb", "hotel"}, variant)
        self.assertEqual(words("Hôtel La Bellaudière"), {"hotel", "la", "bellaudiere"})
        self.assertEqual(words("St-Vallier-de-Thiey"), {"saint", "vallier", "de", "thiey"})
        self.assertEqual(words("Ste-Maxime"), {"sainte", "maxime"})
        self.assertEqual(words(""), set())
        self.assertEqual(words(None), set())

    def test_in_city(self):
        self.assertTrue(in_city("Mouans-Sartoux, Mougins - Voir sur la carte", "Mouans-Sartoux"))
        self.assertTrue(in_city("Peymeinade, Saint-Vallier-de-Thiey - Voir sur la carte", "Peymeinade"))
        self.assertTrue(in_city("St-Vallier-de-Thiey, Saint-Vallier-de-Thiey", "Saint-Vallier-de-Thiey"))
        self.assertFalse(in_city("Mouans-Sartoux, Mougins - Voir sur la carte", "Grasse"))
        self.assertFalse(in_city("Grasse", ""))
        self.assertFalse(in_city("", "Grasse"))

    def test_every_starter_hotel_matches_its_real_card(self):
        expected = {
            "Aroma": ("Hotel Panorama", 61),
            "LaPoste": ("Hotel de la Poste Piscine", 57),
            "Casabella": ("Logis Hotel CasaBella", 82),
            "BestWestern": ("Best Western Plus Hotel Elixir Grasse", 117),
            "BnBMouans": ("B&B HOTEL Cannes Mouans Sartoux", 68),
            "IbisCannes": ("ibis budget Cannes Centre Ville", 65),
            "IbisMouans": ("ibis Cannes Mouans Sartoux", 104),
            "Bellaudiere": ("Hôtel La Bellaudière", 85),
            "EspritDAzur": ("Hotel Esprit d'Azur", 47),
        }
        for hotel in database.first_hotels():
            local = [card for card in CARDS if in_city(card.area, hotel.ville)]
            found = best_match(local, hotel.name, hotel.ville)
            self.assertIsNotNone(found, hotel.short)
            self.assertEqual((found.name, found.price_eur), expected[hotel.short], hotel.short)

    def test_range_words_must_match_on_both_sides(self):
        self.assertFalse(matches("ibis budget Cannes Mouans Sartoux", "Ibis Mouans Sartoux", "Mouans-Sartoux"))
        self.assertFalse(matches("ibis Styles Cannes Mouans Sartoux", "Ibis Mouans Sartoux", "Mouans-Sartoux"))
        self.assertFalse(matches("ibis Cannes Centre", "Ibis Budget Cannes Centre", "Cannes"))

    def test_generic_only_name_matches_nothing(self):
        self.assertFalse(matches("Hotel de Grasse", "Hôtel de Grasse", "Grasse"))
        self.assertIsNone(best_match(CARDS, "Hôtel de Grasse", "Grasse"))

    def test_best_matches_orders_all_matching_cards(self):
        local = [card for card in CARDS if in_city(card.area, "Grasse")]
        found = best_matches(local, "Hotel Bellaudiere", "Grasse")
        self.assertEqual(
            [(card.name, card.price_eur) for card in found],
            [("Hôtel La Bellaudière", 85), ("Logis Hotel La Bellaudiere", 75)],
        )
        self.assertEqual(best_matches(local, "Hôtel de Grasse", "Grasse"), [])

    def test_card_from_another_city_is_excluded(self):
        local = [card for card in CARDS if in_city(card.area, "Nice")]
        self.assertIsNone(best_match(local, "Hotel Panorama", "Nice"))


if __name__ == "__main__":
    unittest.main()
