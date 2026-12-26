"""Jours fériés de la table `evenement`."""
from datetime import date, timedelta

import holidays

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
