"""Jours fériés de la table `evenement`, et libellé affiché pour chaque nuit."""
import unicodedata
from datetime import date, timedelta

import holidays
import pandas as pd

from .models import Evenement


def _nights_off(day):
    """Première et dernière nuit dont le lendemain est chômé : week-end et pont compris."""
    start = end = day
    if day.weekday() == 1:  # mardi : le lundi est pont
        start -= timedelta(days=1)
    elif day.weekday() == 3:  # jeudi : le vendredi est pont
        end += timedelta(days=1)
    while (start - timedelta(days=1)).weekday() >= 5:
        start -= timedelta(days=1)
    while (end + timedelta(days=1)).weekday() >= 5:
        end += timedelta(days=1)
    return (start - timedelta(days=1)).isoformat(), (end - timedelta(days=1)).isoformat()


def public_holidays(year):
    """Jours fériés français de l'année, un Evenement chacun, dans l'ordre des dates."""
    found = []
    for day, nom in sorted(holidays.France(years=year, language="fr").items()):
        premiere_nuit, derniere_nuit = _nights_off(day)
        nights = (date.fromisoformat(derniere_nuit) - date.fromisoformat(premiere_nuit)).days + 1
        found.append(Evenement(
            nom=nom, type="ferie", confirme=True, premiere_nuit=premiere_nuit, derniere_nuit=derniere_nuit,
            importance=2 if nights >= 3 else 1,
        ))
    return found


def _plain(text):
    """Sans accents ni casse, pour comparer une note et un nom d'événement."""
    decomposed = unicodedata.normalize("NFD", str(text or ""))
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn").casefold()


def _iso(night):
    return pd.Timestamp(night).strftime("%Y-%m-%d")


def night_labels(nights, events, notes):
    """{nuit: texte} : la note d'abord, puis les événements et jours fériés qui couvrent la nuit.

    Les vacances n'apparaissent pas. Un nom déjà contenu dans la note (ou l'inverse) n'est pas répété.
    """
    notes = {_iso(night): text for night, text in (notes or {}).items() if text}
    covering = [event for event in events if event.type in ("evenement", "ferie")]
    labels = {}
    for night in nights:
        iso = _iso(night)
        note = notes.get(iso) or ""
        names = []
        for event in sorted(
            (event for event in covering if event.premiere_nuit <= iso <= event.derniere_nuit),
            key=lambda event: (-event.importance, event.premiere_nuit, event.nom),
        ):
            folded_note, folded_name = _plain(note), _plain(event.nom)
            if folded_name and (folded_name in folded_note or (folded_note and folded_note in folded_name)):
                continue
            names.append(event.nom)
        labels[night] = " · ".join(part for part in (note, *names) if part)
    return labels
