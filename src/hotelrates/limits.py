"""Garde-fous sur les prix, en euros."""
import os

import pandas as pd
from dotenv import load_dotenv

load_dotenv()

# Bornes du prix de vente : ce qui part vers WuBook est toujours dans cet intervalle.
MIN_PRICE = float(os.getenv("MIN_PRICE", "45"))
MAX_PRICE = float(os.getenv("MAX_PRICE", "600"))

# Un prix concurrent est pris pour une erreur de la source au-dessus de ce montant, ou s'il est
# N fois plus haut ou plus bas que la médiane de la nuit. Les relevés réels de décembre 2026
# vont de 0,5 à 3,4 fois la médiane.
MAX_COMPETITOR_PRICE = 1000
OUTLIER_RATIO = 5


def outliers(prices):
    """Masque des prix aberrants de `prices` (une ligne par nuit, une colonne par concurrent).

    Cas réel : Ibis Budget Cannes à 4 545 € pendant le Festival, les autres étant vers 100 €.
    """
    values = prices.apply(pd.to_numeric, errors="coerce")
    out_of_bounds = (values <= 0) | (values > MAX_COMPETITOR_PRICE)
    values = values.mask(out_of_bounds)
    # Avec moins de 3 prix, la médiane ne dit pas lequel est faux.
    median = values.median(axis=1).where(values.notna().sum(axis=1) >= 3)
    ratio = values.div(median, axis=0)
    return out_of_bounds | (ratio > OUTLIER_RATIO) | (ratio < 1 / OUTLIER_RATIO)
