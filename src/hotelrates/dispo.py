"""Chambres libres lues dans WuBook."""
from datetime import date, timedelta

import pandas as pd

from .wubook_api import get_avail, REAL_ROOMS


def free_rooms():
    """Series (Timestamp → chambres libres) : somme des chambres réelles.

    Écarte les dates sans disponibilité, ou dont la liste est vide.
    """
    today = date.today()
    years2 = date.today() + timedelta(days=729)
    disponibilite_brut = get_avail(today.strftime("%d/%m/%Y"), years2.strftime("%d/%m/%Y"))
    if isinstance(disponibilite_brut, dict):
        disponibilite_brut = {
            k: v for k, v in disponibilite_brut.items()
            if v is not None and not (hasattr(v, "__len__") and len(v) == 0)
        }
    df_dispo = pd.DataFrame(disponibilite_brut).T
    df_dispo.index = pd.to_datetime(df_dispo.index, dayfirst=True)
    return df_dispo[list(REAL_ROOMS)].sum(axis=1)
