"""Éditions d'un événement et contrôle des changements avant enregistrement."""
import re
from datetime import date, timedelta

from sqlmodel import select

from ..database import open_session
from ..models import Evenement
from . import data, settings

YEAR = timedelta(weeks=52)


def nights(event):
    """La dernière nuit compte aussi."""
    return (date.fromisoformat(event.derniere_nuit) - date.fromisoformat(event.premiere_nuit)).days + 1


def previous_edition(event, events):
    """La plus proche de la même semaine l'an dernier, à 120 jours près."""
    target = date.fromisoformat(event.premiere_nuit) - YEAR

    def distance(other):
        return abs((date.fromisoformat(other.premiere_nuit) - target).days)

    previous = min((other for other in events if other.nom == event.nom), key=distance, default=None)
    return previous if previous and distance(previous) <= 120 else None


def next_edition(event):
    """Propose les mêmes jours de la semaine, un an plus tard."""
    first = date.fromisoformat(event.premiere_nuit)
    return Evenement(
        type=event.type, nom=event.nom, ville=event.ville, importance=event.importance, regle=event.regle,
        source=event.source, confirme=False, note=f"Dates estimées d'après {first.year}.",
        premiere_nuit=(first + YEAR).isoformat(), derniere_nuit=(date.fromisoformat(event.derniere_nuit) + YEAR).isoformat(),
    )


def has_later_edition(event, events):
    limit = (date.fromisoformat(event.premiere_nuit) + timedelta(days=180)).isoformat()
    return any(other.nom == event.nom and other.premiere_nuit > limit for other in events)


def _name(value):
    name = settings._text(value)
    if re.search(r"\d{4}", name):
        raise ValueError("Sans l'année : le même nom relie les éditions entre elles")
    return name


def checked_night(value):
    try:
        day = date.fromisoformat(value or "")
    except ValueError:
        raise ValueError("Date attendue, par exemple 2027-03-15") from None
    if day.isoformat() != value or not 2020 <= day.year <= 2100:
        raise ValueError("Date attendue entre 2020 et 2100, par exemple 2027-03-15")
    return day


def _importance(value):
    if type(value) is not int or value not in (1, 2, 3):
        raise ValueError("Choisir une importance faible, moyenne ou forte")
    return value


def _optional(value):
    return (value or "").strip() or None


def _rule(value):
    rule = _optional(value)
    if rule and data.parse_rule(rule)[0] == "unreadable":
        raise ValueError("Règle illisible, par exemple 20 ou [250, 500]")
    return rule


def _kind(value):
    if value not in ("evenement", "vacances"):
        raise ValueError("Choisir un événement ou des vacances scolaires")
    return value


CHECKS = {
    "type": _kind, "nom": _name, "ville": _optional, "premiere_nuit": checked_night, "derniere_nuit": checked_night,
    "importance": _importance, "confirme": bool, "regle": _rule, "source": settings._url, "note": _optional,
}


def checked_stay(first, last, event):
    """Nombre de nuits et date de départ pour la fiche et l'enregistrement."""
    if event and event.type == "ferie" and abs((first - date.fromisoformat(event.premiere_nuit)).days) > 15:
        raise settings.Refused(premiere_nuit="15 jours d'écart au plus pour un jour férié")
    if last < first:
        raise settings.Refused(derniere_nuit="La dernière nuit ne peut pas précéder la première")
    if (last - first).days >= 100:
        raise settings.Refused(derniere_nuit="100 nuits au plus, vérifier l'année")
    return (last - first).days + 1, last + timedelta(days=1)


def _values(session, form, event=None):
    if event and event.type == "ferie":
        if form.get("type", event.type) != event.type:
            raise settings.Refused(type="Un jour férié garde son type")
        if form.get("nom", event.nom) != event.nom:
            raise settings.Refused(nom="Un jour férié garde son nom")
        form = {key: value for key, value in form.items() if key != "type"} | {"nom": event.nom}
    values = settings._checked(form, CHECKS)
    checked_stay(values["premiere_nuit"], values["derniere_nuit"], event)
    for key in ("premiere_nuit", "derniere_nuit"):
        values[key] = values[key].isoformat()
    other = session.exec(select(Evenement).where(
        Evenement.nom == values["nom"], Evenement.premiere_nuit == values["premiere_nuit"],
    )).first()
    if other and other is not event:
        raise settings.Refused(nom="Déjà dans la liste, à la même première nuit")
    return values


def _find(session, event_id):
    event = session.get(Evenement, event_id)
    if event is None:
        raise settings.Refused("Cet événement n'est plus dans la liste")
    return event


def save_event(event_id, form):
    with open_session() as session:
        event = _find(session, event_id)
        event.sqlmodel_update(_values(session, form, event))


def add_event(form):
    with open_session() as session:
        session.add(Evenement(**_values(session, form)))


def remove_event(event_id):
    with open_session() as session:
        session.delete(_find(session, event_id))
