"""Contrôle du formulaire « Récupérer les prix », sans rien qui dépende de NiceGUI."""
from datetime import date, timedelta

from .. import bulk_fetch, veille_competitive
from ..database import read_hotels
from ..models import ADULTS
from . import events, settings
from .formats import MISSING, NBSP, euros, number, plural, short_day
from .prices_page import SOURCES

MAX_READINGS = 5000
MAX_SCRIPTS = 6
LAST_NIGHT = 700  # jours


def _days(value):
    if not value:
        raise ValueError("Choisir au moins un jour")
    days = []
    for day in value:
        if type(day) is not int or day not in range(7):
            raise ValueError("Jour attendu, de lundi à dimanche")
        days.append(day)
    return days


def _hotels(value):
    if not value:
        raise ValueError("Choisir au moins un hôtel")
    known = {hotel.short for hotel in read_hotels()}
    for short in value:
        if short not in known:
            raise ValueError(f"Hôtel retiré de la liste : {short}")
    return list(value)


def _adults(value):
    if not value:
        raise ValueError("Choisir au moins un nombre d'adultes")
    counts = []
    for count in value:
        if count not in ADULTS:
            raise ValueError("Nombre d'adultes entre 1 et 4")
        counts.append(count)
    return sorted(set(counts))


def _methods(value):
    if not value:
        raise ValueError("Choisir au moins une méthode")
    methods = []
    for method in value:
        if method not in veille_competitive.METHODS:
            raise ValueError(f"Méthode inconnue : {method}")
        methods.append(method)
    return methods


CHECKS = {
    "premiere_nuit": events.checked_night,
    "derniere_nuit": events.checked_night,
    "jours": _days,
    "hotels": _hotels,
    "adultes": _adults,
    "methodes": _methods,
    "scripts": settings._number(1, MAX_SCRIPTS, required=True),
    "delai": settings._number(1, 60, decimals=1, required=True),
}


def _nights(first, last, days):
    night = first
    chosen = []
    while night <= last:
        if night.weekday() in days:
            chosen.append(night)
        night += timedelta(days=1)
    return chosen


def checked(form):
    """(cibles, scripts, délai, méthodes), ou Refused avec tous les champs faux."""
    values = settings._checked(form, CHECKS)
    wrong = {}
    today = date.today()
    first, last = values["premiere_nuit"], values["derniere_nuit"]
    if first < today:
        wrong["premiere_nuit"] = "Une nuit passée n'a plus de prix"
    if last < first:
        wrong["derniere_nuit"] = "Avant la première nuit"
    elif last > today + timedelta(days=LAST_NIGHT):
        wrong["derniere_nuit"] = f"Au plus dans {LAST_NIGHT} jours"
    nights = _nights(first, last, values["jours"]) if not wrong else []
    if not wrong and not nights:
        wrong["jours"] = "Aucune nuit pour ces jours"
    if wrong:
        raise settings.Refused(**wrong)
    hotels = [hotel.short for hotel in read_hotels() if hotel.short in values["hotels"]]
    if values["methodes"] == ["direct"]:
        missing = [hotel.short for hotel in read_hotels() if hotel.short in hotels and not hotel.direct]
        if missing:
            raise settings.Refused(methodes=f"Pas de site lu pour {', '.join(missing)} : choisir aussi une autre méthode")
    adults = values["adultes"]
    count = len(nights) * len(hotels) * len(adults)
    if count > MAX_READINGS:
        raise settings.Refused(f"{number(MAX_READINGS)} relevés au plus à la fois, ici {number(count)}")
    targets = [
        bulk_fetch.Target(night, hotel, count_)
        for night in nights for hotel in hotels for count_ in adults
    ]
    return targets, values["scripts"], values["delai"], values["methodes"]


def duration(seconds):
    """moins d'une minute, environ 5 min, environ 1 h 20."""
    if seconds < 60:
        return "moins d'une minute"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"environ {minutes}{NBSP}min"
    hours, rest = divmod(minutes, 60)
    if rest == 0:
        return f"environ {hours}{NBSP}h"
    return f"environ {hours}{NBSP}h {rest:02d}"


def describe(form):
    """Texte sous le formulaire, ou "" si la saisie est refusée."""
    try:
        targets, scripts, delay, methods = checked(form)
    except settings.Refused:
        return ""
    nights = len({target.night for target in targets})
    hotels = len({target.hotel for target in targets})
    adults = len({target.adults for target in targets})
    detail = f"{plural(nights, 'nuit')} × {plural(hotels, 'hôtel')}"
    if adults > 1:
        detail += f" × {plural(adults, 'nombre')} d'adultes"
    seconds = bulk_fetch.estimate(len(targets), scripts, delay, methods)
    return f"{plural(len(targets), 'relevé')} ({detail}), {duration(seconds)}"


def _bilan(found, none, missing, failed):
    parts = []
    if found:
        parts.append(plural(found, "prix trouvé"))
    if none:
        parts.append(f"{number(none)} sans offre")
    if missing:
        parts.append(plural(missing, "introuvable"))
    if failed:
        parts.append(plural(failed, "échec"))
    return ", ".join(parts)


def status(run):
    """(niveau, titre, détail) du bandeau de suivi."""
    found, none, missing, failed = run.counts()
    bilan = _bilan(found, none, missing, failed)
    done, total = run.done, run.total
    if run.running:
        left = duration(run.remaining_seconds())
        return "unknown", f"Relevé en cours : {done} sur {total}, encore {left}", bilan
    if run.stopped == "asked":
        return "warning", f"Relevé arrêté : {done} sur {total}", bilan
    if run.stopped == "failures":
        return (
            "error",
            f"Relevé arrêté après {bulk_fetch.MAX_FAILURES} échecs de suite",
            "Les sites ne répondent plus. Réessayer plus tard, avec moins de scripts ou un délai plus long.",
        )
    level = "warning" if failed else "ok"
    return level, "Relevé terminé", bilan


def _cell(result, stopped):
    if result is None:
        return {"text": "" if stopped else "…", "note": "", "kind": "waiting"}
    if result.failed:
        return {"text": "Échec", "note": "", "kind": "failed"}
    if result.missing:
        return {"text": "Introuvable", "note": "", "kind": "missing"}
    if result.price is None:
        return {"text": MISSING, "note": "", "kind": "none"}
    return {"text": euros(result.price), "note": SOURCES.get(result.source, result.source), "kind": "price"}


def grid_rows(run, adults):
    """Une ligne par nuit du relevé, pour ce nombre d'adultes."""
    results = run.results
    stopped = not run.running
    nights = list(dict.fromkeys(target.night for target in run.targets))
    hotels = list(dict.fromkeys(target.hotel for target in run.targets))
    rows = []
    for night in nights:
        row = {"night": night.isoformat(), "label": short_day(night)}
        for hotel in hotels:
            row[f"hotel-{hotel}"] = _cell(results.get(bulk_fetch.Target(night, hotel, adults)), stopped)
        rows.append(row)
    return rows
