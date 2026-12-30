"""Ce que les pages Paramètres contrôlent et enregistrent dans la base, sans rien qui dépende de NiceGUI."""
import re
import unicodedata
from datetime import datetime

import pandas as pd
from sqlalchemy.exc import DBAPIError
from sqlmodel import select

from .. import history, wubook_api
from ..database import open_session, read_settings
from ..models import ADULTS, STRATEGIES, Hotel, Settings, TypeChambre
from . import data
from .formats import number, plural


class Refused(Exception):
    """Saisie refusée. `fields` : {champ: message à afficher dessous}."""

    def __init__(self, message=None, **fields):
        super().__init__(message or f"{plural(len(fields), 'champ')} à corriger")
        self.fields = fields


def explain(error):
    """Message affichable pour un enregistrement manqué."""
    if isinstance(error, Refused):
        return str(error)
    if isinstance(error, DBAPIError):
        if "readonly" in str(error.orig):
            return "L'interface n'a pas le droit d'écrire dans le dossier data"
        return f"La base de données a refusé : {error.orig}"
    return data.explain(error)


# --- Contrôle de chaque champ : la valeur à enregistrer, ou ValueError avec le message à afficher ---

def _text(value):
    if not (value or "").strip():
        raise ValueError("À remplir")
    return value.strip()


def _number(low, high, decimals=0, required=False):
    def check(value):
        if value is None:
            if required:
                raise ValueError("À remplir")
            return None
        if not low <= value <= high or value != round(value, decimals):
            raise ValueError(f"Nombre {'entier ' if not decimals else ''}entre {number(low)} et {number(high)}"
                             + (", une décimale au plus" if decimals == 1 else ""))
        return value if decimals else int(value)
    return check


def _tripadvisor(value):
    """L'identifiant, tel quel ou pris dans l'adresse de la page."""
    found = re.search(r"g\d+-d\d+", value or "")
    if not found:
        raise ValueError("Adresse d'une page TripAdvisor attendue, ou identifiant comme g187224-d219923")
    return found[0]


def _url(value):
    value = (value or "").strip()
    if value and not re.match(r"https?://\S+$", value):
        raise ValueError("Adresse attendue, commençant par https://")
    return value or None


def _booking_page(value):
    value = (value or "").strip()
    if not value:
        return None
    match = re.fullmatch(
        r"https://www\.booking\.com/hotel/([a-z]{2})/([a-z0-9_-]+)(?:\.[a-z]{2}(?:-[a-z]{2})?)?\.html(?:[?#]\S*)?",
        value,
        flags=re.IGNORECASE,
    )
    if not match:
        raise ValueError("Adresse de la page de l'hôtel sur Booking attendue")
    return f"https://www.booking.com/hotel/{match[1].lower()}/{match[2].lower()}.fr.html"


def _column(value):
    """Nom court de l'hôtel."""
    value = _text(value)
    if not re.fullmatch(r"[A-Za-z0-9]{2,20}", value):
        raise ValueError("2 à 20 lettres sans accent ou chiffres, sans espace")
    return value


def _time(value):
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value or ""):
        raise ValueError("Heure attendue, par exemple 01:10")
    return value


def _strategy(value):
    if value not in STRATEGIES:
        raise ValueError("À remplir")
    return value


def _shown_strategies(value):
    if isinstance(value, str):
        chosen = {key.strip() for key in value.split(",")}
    elif isinstance(value, (list, tuple, set)):
        chosen = set(value)
    else:
        chosen = set()
    keys = [key for key in STRATEGIES if key in chosen]
    if not keys:
        raise ValueError("En choisir au moins une")
    return ",".join(keys)


_minutes = _number(5, 1440, required=True)  # moins de 5 minutes approcherait des quotas de WuBook et de Google
_price = _number(10, 2000, decimals=2, required=True)

HOTEL = {
    "name": _text, "ville": _text, "short": _column, "concurrent": bool, "id_tripadvisor": _tripadvisor,
    "url_expedia": _url, "url_booking": _booking_page,
    "etoiles": _number(0, 5), "chambres": _number(1, 2000),
    "note_booking": _number(0, 10, decimals=1), "note_google": _number(0, 5, decimals=1),
}
SETTINGS = {
    "jours_suivis": _number(1, 700, required=True), "jours_vente": _number(30, 700, required=True),
    "minutes_releve": _minutes, "minutes_prix_manquant": _minutes,
    "minutes_adultes": _minutes, "heure_ce_soir": _time, "minutes_calcul": _minutes, "prix_min": _price, "prix_max": _price,
    "strategie": _strategy, "strategies_affichees": _shown_strategies,
}


def _checked(form, checks):
    values, wrong = {}, {}
    for name, value in form.items():
        try:
            values[name] = checks[name](value)
        except ValueError as error:
            wrong[name] = str(error)
    if wrong:
        raise Refused(**wrong)
    return values


# --- Hôtels ---

def save_hotel(hotel_id, form):
    values = _checked(form, HOTEL)
    with open_session() as session:
        hotel = _find(session, hotel_id)
        if hotel.mon_hotel and values.get("chambres") is None:
            raise Refused(chambres="À remplir")
        _refuse_duplicate(session, values["id_tripadvisor"], hotel_id)
        hotel.sqlmodel_update(values)
        _keep_a_competitor(session)


def add_hotel(form):
    values = _checked(form, HOTEL)
    column = values["short"]
    with open_session() as session:
        hotels = session.exec(select(Hotel)).all()
        if column.lower() in {name.lower() for hotel in hotels for name in (hotel.id, hotel.short)}:
            raise Refused(short="Déjà pris par un autre hôtel")
        _refuse_duplicate(session, values["id_tripadvisor"])
        session.add(Hotel(id=column.lower(), **values))


def remove_hotel(hotel_id):
    """Ses prix passés restent dans l'historique."""
    with open_session() as session:
        session.delete(_find(session, hotel_id))
        _keep_a_competitor(session)


def column_name(name):
    """Titre de colonne proposé : « Hôtel des Mimosas » donne « HotelDesMimosas »."""
    plain = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return "".join(word[0].upper() + word[1:] for word in re.findall(r"[A-Za-z0-9]+", plain))[:20]


def _find(session, hotel_id):
    hotel = session.get(Hotel, hotel_id)
    if hotel is None:
        raise Refused("Cet hôtel n'est plus dans la liste")
    return hotel


def _refuse_duplicate(session, id_tripadvisor, hotel_id=None):
    other = session.exec(select(Hotel).where(Hotel.id_tripadvisor == id_tripadvisor, Hotel.id != (hotel_id or ""))).first()
    if other:
        raise Refused(id_tripadvisor=f"C'est la page de {other.name}, déjà dans la liste")


def _keep_a_competitor(session):
    if session.exec(select(Hotel).where(Hotel.concurrent)).first() is None:
        raise Refused("Il faut garder au moins un concurrent : mes prix se calculent à partir des leurs")


# --- Réglages de l'automate ---

def save_settings(form):
    values = _checked(form, SETTINGS)
    if values["prix_min"] >= values["prix_max"]:
        raise Refused(prix_max="Doit dépasser le prix minimum")
    if values["jours_suivis"] > values["jours_vente"]:
        raise Refused(jours_suivis="Ne peut pas dépasser les nuits à vendre")
    if values.get("strategie") == "prevision" and read_settings().strategie == "v1":
        table = history.last_strategies()
        horizon = pd.Timestamp.now().normalize() + pd.Timedelta(days=30)
        ready = (
            not table.empty
            and table[(table["strategie"] == "prevision") & (table["nuit"] < horizon)]["prix"].notna().any()
        )
        if not ready:
            raise Refused(
                strategie=(
                    "Aucun prix « Prévision » calculé pour l'instant : "
                    "vérifier PMS_URL et PMS_API_KEY dans le fichier .env, puis attendre le prochain calcul"
                )
            )
    with open_session() as session:
        session.get(Settings, 1).sqlmodel_update(values)


def rereading(hotels, nights, minutes):
    """Délai entre deux relevés du même prix, le plus ancien étant repris toutes les `minutes`."""
    hours = hotels * nights * minutes / 60
    if hours < 48:
        return f"toutes les {plural(max(1, round(hours)), 'heure')}"
    return f"tous les {plural(round(hours / 24), 'jour')}"


# --- Types de chambres WuBook ---

def download_rooms():
    """Télécharge les types de chambres depuis WuBook, met la table à jour et renvoie leur nombre."""
    if not str(wubook_api.token or "").strip() or not str(wubook_api.lcode or "").strip():
        raise Refused(
            "Identifiants WuBook absents : ajouter WUBOOK_TOKEN et WUBOOK_LCODE au fichier .env, puis relancer l'interface"
        )
    try:
        raw = wubook_api.fetch_rooms()
    except wubook_api.WubookError as error:
        if error.code == -1:
            raise Refused(
                "WuBook refuse ces identifiants : vérifier WUBOOK_TOKEN et WUBOOK_LCODE dans le fichier .env"
            ) from error
        raise Refused(f"WuBook a répondu : {error.reason} (code {error.code})") from error
    except Exception as error:
        if wubook_api._is_transient(error):
            raise Refused("WuBook est injoignable : réessayer dans quelques minutes") from error
        raise
    if not raw:
        raise Refused("WuBook n'a renvoyé aucun type de chambre : la liste n'a pas changé")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    incoming = {}
    for room in raw:
        room_id = int(room["id"])
        personnes = int(room["occupancy"])
        incoming[room_id] = {
            "nom": str(room["name"]),
            "code": str(room.get("shortname") or ""),
            "personnes": personnes,
            "adultes": int(room["men"]) if room.get("men") is not None else personnes,
            "enfants": int(room.get("children") or 0),
            "parent": int(room.get("subroom") or 0) or None,
            "prix_lie": int(room.get("anchorate") or 0) or None,
            "telecharge_le": now,
        }
    with open_session() as session:
        existing = {room.id: room for room in session.exec(select(TypeChambre)).all()}
        for room_id, room in existing.items():
            if room_id in incoming:
                room.sqlmodel_update(incoming[room_id])
            else:
                session.delete(room)
        for room_id, values in incoming.items():
            if room_id not in existing:
                session.add(TypeChambre(id=room_id, **values))
    return len(incoming)


def save_room_adults(room_id, adults):
    """Enregistre le choix « Synchro adulte » (1 à 4, ou vide) d'un type de chambre."""
    if adults is not None and (isinstance(adults, bool) or not isinstance(adults, int) or adults not in ADULTS):
        raise Refused("Nombre entier entre 1 et 4 attendu")
    with open_session() as session:
        room = session.get(TypeChambre, room_id)
        if room is None:
            raise Refused("Ce type de chambre n'est plus dans la liste")
        room.synchro_adulte = adults
