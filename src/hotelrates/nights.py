"""Nuits à vendre : règles, notes, événements, chambres. L'automate et l'interface passent par ici."""
import numpy as np
import pandas as pd

from .database import my_hotel, read_choices, read_events, read_settings
from .events import night_labels
from . import history


def calendar(days):
    """DatetimeIndex à partir d'aujourd'hui."""
    return pd.date_range(pd.Timestamp.now().normalize(), periods=max(1, int(days)))


def _last_libre(nuits):
    """Dernières chambres libres connues dans `etatnuit`."""
    recorded = history.my_nights(nuits[0], nuits[-1])
    if recorded.empty:
        return pd.Series(np.nan, index=nuits)
    last = recorded.drop_duplicates("nuit", keep="last").set_index("nuit")["libre"]
    return last.reindex(nuits).astype(float)


def load_nights(libres=None):
    """Une ligne par nuit de `calendar(jours_vente)` : maj, note, event, libre, dispo."""
    nuits = calendar(read_settings().jours_vente)
    choices = read_choices()
    notes = {}
    majs = {}
    for nuit in nuits:
        choice = choices.get(nuit.strftime("%Y-%m-%d"))
        notes[nuit] = choice.note if choice and choice.note else ""
        majs[nuit] = choice.maj if choice and choice.maj else ""
    labels = night_labels(nuits, read_events(), {nuit: note for nuit, note in notes.items() if note})
    if libres is None:
        libre = _last_libre(nuits)
    else:
        libre = pd.Series(libres).reindex(nuits).astype(float)
    rooms = my_hotel().chambres
    dispo = pd.Series(np.nan if rooms is None else float(rooms), index=nuits)
    return pd.DataFrame({
        "maj": [majs[nuit] for nuit in nuits],
        "note": [notes[nuit] for nuit in nuits],
        "event": [labels[nuit] for nuit in nuits],
        "libre": libre.to_numpy(),
        "dispo": dispo.to_numpy(),
    }, index=nuits)
