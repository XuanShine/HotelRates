"""Lecture en lecture seule des séjours et chambres vendables dans le PMS."""
import csv
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from sqlalchemy import insert, inspect, text
from sqlmodel import select

from .database import open_session, open_to_read
from .models import SejourPms
from .wubook_api import SOLD_ROOM

PARIS = ZoneInfo("Europe/Paris")
PAGE_SIZE = 200
PAGE_DELAY = 0.6  # limite de l'API : 120 appels par minute
FULL_DAYS = 400
MAX_PILOTAGE_DAYS = 366
RCODE_MIN = 1_300_000_000
RCODE_MAX = 1_900_000_000

_last_full = None


def _url():
    return (os.getenv("PMS_URL") or "").strip().rstrip("/")


def _api_key():
    return (os.getenv("PMS_API_KEY") or "").strip()


def configured():
    """Vrai si l'adresse et la clé du PMS sont remplies dans l'environnement."""
    return bool(_url() and _api_key())


def _get(session, path, **params):
    """Appel GET vers le PMS, avec la clé dans l'en-tête Bearer uniquement."""
    url = f"{_url()}/{path.lstrip('/')}"
    query = {key: value for key, value in params.items() if value is not None}
    response = session.get(
        url,
        params=query,
        headers={"Authorization": f"Bearer {_api_key()}"},
        timeout=(10, 60),
    )
    response.raise_for_status()
    return response.json()


def _items(payload):
    return payload if isinstance(payload, list) else payload["items"]


def _read_reservations(session, cutoff):
    """Lit toutes les réservations dont le dernier départ est après `cutoff` (AAAA-MM-JJ)."""
    by_id = {}
    offset = 0
    first_total = None
    while True:
        if offset:
            time.sleep(PAGE_DELAY)
        page = _get(session, "/reservations", limit=PAGE_SIZE, offset=offset, date_debut=cutoff)
        items = page["items"]
        total = int(page["total"])
        if first_total is None:
            first_total = total
        for item in items:
            by_id[item["id"]] = item
        if not items:
            break
        offset += len(items)
        if offset >= total:
            break
    if len(by_id) < first_total:
        raise RuntimeError(f"Lecture PMS incomplète : {len(by_id)} réservations lues sur {first_total}")
    return list(by_id.values())


def _sold_rooms(session):
    """Noms des chambres du PMS correspondant au type vendu par l'automate (2C)."""
    types = _items(_get(session, "/types-chambre", limit=PAGE_SIZE))
    type_ids = {item["id"] for item in types if str(item.get("wubook_id")) == SOLD_ROOM}
    chambres = _items(_get(session, "/chambres", limit=PAGE_SIZE))
    rooms = {item["nom"] for item in chambres if item.get("type_chambre_id") in type_ids and item.get("nom")}
    if not rooms:
        raise RuntimeError(f"Aucune chambre PMS trouvée pour le type WuBook {SOLD_ROOM}")
    return rooms


def _to_paris(iso_utc):
    dt = datetime.fromisoformat(str(iso_utc))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(PARIS)


def _rcode_time(rcode):
    if rcode is None or isinstance(rcode, bool):
        return None
    try:
        timestamp = int(rcode)
    except (TypeError, ValueError):
        return None
    if RCODE_MIN < timestamp < RCODE_MAX:
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).astimezone(PARIS)
    return None


def _format_paris(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _rows(reservations, sold):
    """Transforme les réservations du PMS en lignes `SejourPms`."""
    rows = []
    for reservation in reservations:
        statut = reservation.get("statut")
        if statut == "option_devis":
            continue
        if statut == "annulee":
            if not reservation.get("annulee_le"):
                continue
            cancelled = _format_paris(_to_paris(reservation["annulee_le"]))
        else:
            cancelled = None

        created = _to_paris(reservation["date_creation"])
        from_rcode = _rcode_time(reservation.get("rcode"))
        booked = min(created, from_rcode) if from_rcode is not None else created
        booked_text = _format_paris(booked)

        rank = 0
        for stay in reservation.get("sejours") or []:
            arrivee = str(stay["date_debut"])[:10]
            depart = str(stay["date_fin"])[:10]
            if arrivee >= depart:
                continue
            room = stay.get("chambre") or None
            cents = stay.get("montant_centimes")
            rows.append({
                "source": "pms",
                "reservation": int(reservation["id"]),
                "rang": rank,
                "chambre": room,
                "chambre_2c": room in sold,
                "arrivee": arrivee,
                "depart": depart,
                "reserve_le": booked_text,
                "annule_le": cancelled,
                "montant": None if cents is None else float(cents) / 100,
            })
            rank += 1
    return rows


def _store(rows, cutoff):
    """Remplace les réservations PMS dont le dernier départ est après `cutoff`, en une transaction."""
    with open_session() as session:
        connection = session.connection()
        connection.execute(
            text(
                "DELETE FROM sejourpms WHERE source = 'pms' AND reservation IN ("
                "SELECT reservation FROM sejourpms WHERE source = 'pms' "
                "GROUP BY reservation HAVING MAX(depart) > :cutoff)"
            ),
            {"cutoff": cutoff},
        )
        if rows:
            connection.execute(insert(SejourPms).prefix_with("OR REPLACE"), rows)


def update_stays():
    """Met à jour les séjours PMS en base : lecture complète une fois par jour, partielle ensuite."""
    global _last_full
    today = date.today()
    full = _last_full != today
    cutoff = (today - timedelta(days=FULL_DAYS) if full else today).strftime("%Y-%m-%d")
    with requests.Session() as session:
        sold = _sold_rooms(session)
        reservations = _read_reservations(session, cutoff)
    rows = _rows(reservations, sold)
    _store(rows, cutoff)
    if full:
        _last_full = today
    return len(rows)


def rooms_on_sale(first, last):
    """Nombre de chambres vendables par nuit, lu dans le pilotage du PMS."""
    start = pd.Timestamp(first).normalize()
    end = pd.Timestamp(last).normalize()
    if start > end:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    values = {}
    with requests.Session() as session:
        chunk_start = start
        while chunk_start <= end:
            if chunk_start > start:
                time.sleep(PAGE_DELAY)
            chunk_end = min(end, chunk_start + pd.Timedelta(days=MAX_PILOTAGE_DAYS - 1))
            payload = _get(
                session,
                "/dashboard/pilotage",
                du=chunk_start.strftime("%Y-%m-%d"),
                au=chunk_end.strftime("%Y-%m-%d"),
            )
            for item in payload.get("serie") or []:
                count = item.get("nuits_vendables")
                values[pd.Timestamp(item["jour"])] = float("nan") if count is None else float(count)
            chunk_start = chunk_end + pd.Timedelta(days=1)
    if not values:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    return pd.Series(values, dtype=float).sort_index()


def closed_rooms(first, last):
    """Nombre de chambres hors vente par nuit : toutes les chambres du PMS moins celles en vente."""
    with requests.Session() as session:
        total = len(_items(_get(session, "/chambres", limit=PAGE_SIZE)))
    if not total:
        raise RuntimeError("Aucune chambre lue dans le PMS")
    return (total - rooms_on_sale(first, last)).clip(lower=0)


def read_stays():
    """Toute la table `sejourpms`, avec les dates en Timestamp."""
    with open_to_read() as connection:
        if not inspect(connection).has_table("sejourpms"):
            return pd.DataFrame(columns=list(SejourPms.model_fields))
        frame = pd.read_sql_query(
            select(SejourPms),
            connection,
            parse_dates={
                "arrivee": "%Y-%m-%d",
                "depart": "%Y-%m-%d",
                "reserve_le": "%Y-%m-%d %H:%M:%S",
                "annule_le": "%Y-%m-%d %H:%M:%S",
            },
        )
    if not frame.empty:
        frame["chambre_2c"] = frame["chambre_2c"].astype(bool)
    return frame


def import_cancellations(path):
    """Importe un CSV d'annulations WuBook antérieures au PMS (`source='wubook'`)."""
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as handle:
        for line in csv.DictReader(handle):
            arrivee = line["arrivee"].strip()[:10]
            depart = line["depart"].strip()[:10]
            if arrivee >= depart:
                continue
            count = int(line["chambres"])
            cancelled = (line.get("annule_le") or "").strip() or None
            for rank in range(count):
                rows.append({
                    "source": "wubook",
                    "reservation": int(line["reservation"]),
                    "rang": rank,
                    "chambre": None,
                    "chambre_2c": False,
                    "arrivee": arrivee,
                    "depart": depart,
                    "reserve_le": line["reserve_le"].strip(),
                    "annule_le": cancelled,
                    "montant": None,
                })
    if rows:
        with open_session() as session:
            session.connection().execute(insert(SejourPms).prefix_with("OR REPLACE"), rows)
    return len(rows)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage : python -m hotelrates.pms fichier.csv")
    count = import_cancellations(sys.argv[1])
    print(f"{count} ligne(s) importée(s)")


if __name__ == "__main__":
    main()
