"""Nuits à vendre : règles, notes, événements, chambres. L'automate et l'interface passent par ici."""
import numpy as np
import pandas as pd
import requests
from loguru import logger

from .database import my_hotel, read_choices, read_events, read_settings
from .events import night_labels
from . import history, pms


def calendar(days):
    """DatetimeIndex à partir d'aujourd'hui."""
    return pd.date_range(pd.Timestamp.now().normalize(), periods=max(1, int(days)))


def _last_known(nuits):
    """Dernières chambres libres et disponibles connues dans `etatnuit`."""
    recorded = history.my_nights(nuits[0], nuits[-1])
    if recorded.empty:
        return pd.DataFrame(np.nan, index=nuits, columns=["libre", "dispo"], dtype=float)
    last = recorded.drop_duplicates("nuit", keep="last").set_index("nuit")[["libre", "dispo"]]
    return last.reindex(nuits).astype(float)


def read_closed_rooms():
    """Chambres hors vente lues dans le PMS. PMS non configuré : aucune. PMS en panne : None, le dernier compte connu sert."""
    nuits = calendar(read_settings().jours_vente)
    if not pms.configured():
        return pd.Series(0.0, index=nuits)
    try:
        return pms.closed_rooms(nuits[0], nuits[-1])
    except (requests.RequestException, RuntimeError, ValueError, KeyError, TypeError) as error:
        logger.warning(f"Chambres hors vente non lues dans le PMS ({type(error).__name__})")
        return None


def load_nights(libres=None, fermees=None):
    """Une ligne par nuit de `calendar(jours_vente)` : maj, note, event, libre, dispo.

    `libres` : chambres libres lues dans WuBook ; sinon dernière valeur connue dans `etatnuit`.
    `fermees` : chambres hors vente lues dans le PMS ; sinon dernière valeur connue de `dispo`, à défaut le réglage.
    """
    nuits = calendar(read_settings().jours_vente)
    choices = read_choices()
    notes = {}
    majs = {}
    for nuit in nuits:
        choice = choices.get(nuit.strftime("%Y-%m-%d"))
        notes[nuit] = choice.note if choice and choice.note else ""
        majs[nuit] = choice.maj if choice and choice.maj else ""
    labels = night_labels(nuits, read_events(), {nuit: note for nuit, note in notes.items() if note})
    known = _last_known(nuits)
    if libres is None:
        libre = known["libre"]
    else:
        libre = pd.Series(libres).reindex(nuits).astype(float)
    rooms = my_hotel().chambres
    if rooms is None:
        dispo = pd.Series(np.nan, index=nuits)
    else:
        base = float(rooms)
        if fermees is None:
            dispo = known["dispo"]
        else:
            closed = pd.Series(fermees).reindex(nuits).astype(float)
            dispo = (base - closed).fillna(known["dispo"])
        dispo = dispo.fillna(base).clip(0.0, base)
        dispo = pd.Series(np.fmax(dispo.to_numpy(), libre.to_numpy()), index=nuits)
    return pd.DataFrame({
        "maj": [majs[nuit] for nuit in nuits],
        "note": [notes[nuit] for nuit in nuits],
        "event": [labels[nuit] for nuit in nuits],
        "libre": libre.to_numpy(),
        "dispo": dispo.to_numpy(),
    }, index=nuits)
