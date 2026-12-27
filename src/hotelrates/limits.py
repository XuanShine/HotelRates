"""Garde-fous sur les prix, en euros."""
import pandas as pd

from .database import read_settings

# Un prix concurrent est pris pour une erreur de la source au-dessus de ce montant, ou s'il est
# N fois plus haut ou plus bas que la médiane de la nuit. Les relevés réels de décembre 2026
# vont de 0,5 à 3,4 fois la médiane.
MAX_COMPETITOR_PRICE = 1000
OUTLIER_RATIO = 5
# Le site d'un hôtel fermé peut afficher un prix provisoire : écarté sous cette part du prix le plus bas
# jamais relevé ailleurs pour cet hôtel.
MIN_OFFICIAL_RATIO = 0.5


def price_bounds():
    """(minimum, maximum) du prix de vente : ce qui part vers WuBook est toujours entre les deux."""
    settings = read_settings()
    return settings.prix_min, settings.prix_max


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


def describe_dates(dates, limit=5):
    """Liste courte pour les logs : « 12/05/2027, 13/05/2027 (+3) »."""
    dates = list(dates)
    more = f" (+{len(dates) - limit})" if len(dates) > limit else ""
    return ", ".join(f"{day:%d/%m/%Y}" for day in dates[:limit]) + more
