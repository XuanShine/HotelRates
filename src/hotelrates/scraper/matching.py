"""Reconnaître un hôtel dans les résultats d'un site, par son nom et sa ville."""

from __future__ import annotations

import re
import unicodedata

GENERIC = {"hotel", "hotels", "the", "a", "d", "de", "des", "du", "l", "la", "le", "les", "et", "and"}
RANGES = {"budget", "styles"}
_ALIASES = {"st": "saint", "ste": "sainte"}


def words(text: str | None) -> set[str]:
    """Mots significatifs en minuscules sans accents. B&B -> bnb, St/Ste -> saint/sainte."""
    if not text:
        return set()
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    plain = re.sub(r"\bb(?:\s*&\s*|\s+and\s+)b\b", "bnb", plain)
    return {_ALIASES.get(word, word) for word in re.findall(r"[a-z0-9]+", plain)}


def in_city(area: str | None, ville: str | None) -> bool:
    """Vrai si tous les mots de la ville apparaissent dans la zone."""
    city = words(ville)
    return bool(city) and city <= words(area)


def matches(found_name: str | None, name: str | None, ville: str | None) -> bool:
    """Vrai si le nom trouvé contient tous les mots propres de l'hôtel, avec la même gamme."""
    wanted = words(name) - GENERIC - words(ville)
    if not wanted:
        return False
    found = words(found_name)
    return wanted <= found and (found & RANGES) == (words(name) & RANGES)


def best_matches(cards, name: str | None, ville: str | None) -> list:
    """Cartes correspondantes, du moins au plus de mots en plus, puis de la moins à la plus chère."""
    ignored = GENERIC | words(ville)
    wanted = words(name) - ignored
    hits = [card for card in cards if matches(card.name, name, ville)]
    return sorted(hits, key=lambda card: (len(words(card.name) - ignored - wanted), card.price_eur))


def best_match(cards, name: str | None, ville: str | None):
    """Carte correspondante avec le moins de mots en plus, puis la moins chère, ou None."""
    return next(iter(best_matches(cards, name, ville)), None)
