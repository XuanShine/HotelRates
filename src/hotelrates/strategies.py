"""Calcul des stratégies de prix (V1 et Prévision) et choix de celle envoyée à WuBook."""
import json

import numpy as np
import pandas as pd
from loguru import logger

from . import history, pms, prevision, price
from .database import read_settings
from .limits import describe_dates, price_bounds

DETAILS = {
    "v1": "Compare le remplissage de chaque nuit à un objectif fixe : 10 % à 90 jours, 40 % à 30 jours, 75 % à 7 jours, 95 % le jour même. En retard, le prix va vers le concurrent le moins cher ; en avance, vers le plus cher.",
    "prevision": "Part des prix vendus ces 8 dernières semaines, ajustés à la saison avec les prix des concurrents. Puis +2 % par chambre attendue au-dessus de 72 % de remplissage, −2 % par chambre en dessous. Jamais sous le concurrent le moins cher. A besoin du PMS.",
}


def price_with_rule(base, maj, ecart_TO, prix_min):
    """Prix Prévision d'une nuit selon sa règle `maj`. NaN : garder le prix en place."""
    texte = "" if pd.isna(maj) else str(maj).strip()
    if texte.startswith("["):
        return price.prix_selon_maj(maj, ecart_TO, [], prix_min)
    pourcentage = pd.to_numeric(texte or 0, errors="coerce")
    if pd.isna(pourcentage) or not np.isfinite(pourcentage) or pd.isna(base):
        return np.nan
    return float((1 + pourcentage / 100) * base)


def _rule_reason(maj):
    """Texte de raison imposé par la règle `maj`, ou None si la stratégie donne sa propre raison."""
    texte = "" if pd.isna(maj) else str(maj).strip()
    if not texte:
        return None
    if texte.lower() == "non":
        return "Prix gardé par ma règle"
    if texte.startswith("["):
        try:
            values = [
                x for x in json.loads(texte)
                if isinstance(x, (int, float)) and not isinstance(x, bool) and not np.isnan(x)
            ]
        except ValueError:
            values = []
        if len(values) == 1:
            return "Prix fixe"
        if len(values) >= 2:
            return "Mon échelle de prix"
        return "Règle illisible"
    value = pd.to_numeric(texte, errors="coerce")
    if pd.isna(value) or not np.isfinite(value):
        return "Règle illisible"
    return None


def _v1_reason(maj, ecart_TO, prix):
    override = _rule_reason(maj)
    if override is not None:
        return override
    if pd.isna(ecart_TO):
        return "Remplissage inconnu"
    if pd.isna(prix):
        return "Pas assez de prix concurrents"
    points = int(round(ecart_TO))
    if points == 0:
        return "Dans l'objectif"
    if points < 0:
        count = abs(points)
        return f"{count} point{'s' if count > 1 else ''} sous l'objectif"
    return f"{points} point{'s' if points > 1 else ''} au-dessus de l'objectif"


def _prevision_reason(maj, base_reason):
    override = _rule_reason(maj)
    return base_reason if override is None else override


def compute(loaded, releves, now=None):
    """Calcule toutes les stratégies sans rien envoyer. Renvoie `(nights, table)`."""
    instant = pd.Timestamp.now() if now is None else pd.Timestamp(now)
    today = instant.normalize()

    # V1 : exactement comme avant, jamais bloquée par Prévision.
    market = price.prix_concurrents(releves, loaded.index) if now is None else price.prix_concurrents(releves, loaded.index, maintenant=instant)
    v1_nights = price.calcul_prix(loaded, market)
    v1_reasons = [
        _v1_reason(maj, ecart_TO, prix)
        for maj, ecart_TO, prix in zip(v1_nights["maj"], v1_nights["ecart_TO"], v1_nights["prix"])
    ]

    # Prévision : toute erreur est journalisée sans bloquer la V1.
    prix_min, prix_max = price_bounds()
    try:
        stays = pms.read_stays()
        past_start = prevision.past_readings_start(stays, instant)
        if past_start is not None:
            past_readings = history.public_prices(past_start, today - pd.Timedelta(days=1), adults=2)
        else:
            past_readings = pd.DataFrame()
        prev = prevision.base_prices(loaded, market, stays, past_readings, instant)
        prev_base = prev["base"].astype(float)
        prev_price = pd.Series(
            [
                price_with_rule(base, maj, ecart_TO, prix_min)
                for base, maj, ecart_TO in zip(prev_base, v1_nights["maj"], v1_nights["ecart_TO"])
            ],
            index=loaded.index,
            dtype=float,
        ).clip(prix_min, prix_max).round(2)
        prev_reasons = [
            _prevision_reason(maj, reason)
            for maj, reason in zip(v1_nights["maj"], prev["raison"])
        ]
    except Exception:
        logger.exception("Calcul de la stratégie Prévision impossible")
        prev_base = pd.Series(np.nan, index=loaded.index, dtype=float)
        prev_price = pd.Series(np.nan, index=loaded.index, dtype=float)
        prev_reasons = ["Calcul impossible"] * len(loaded)

    rows = [
        {
            "nuit": nuit,
            "strategie": "v1",
            "base": np.nan,
            "prix": prix,
            "raison": reason,
        }
        for nuit, prix, reason in zip(loaded.index, v1_nights["prix"], v1_reasons)
    ] + [
        {
            "nuit": nuit,
            "strategie": "prevision",
            "base": base,
            "prix": prix,
            "raison": reason,
        }
        for nuit, base, prix, reason in zip(loaded.index, prev_base, prev_price, prev_reasons)
    ]
    table = pd.DataFrame(rows, columns=["nuit", "strategie", "base", "prix", "raison"])

    result = v1_nights.copy()
    if read_settings().strategie == "prevision":
        result["prix"] = prev_price
        frozen = result["maj"].fillna("").astype(str).str.strip().str.lower() == "non"
        missing = result.index[prev_price.isna() & ~frozen]
        if len(missing):
            logger.warning(
                f"Prix Prévision absent, prix WuBook gardé : {describe_dates(missing)}"
            )
    return result, table
