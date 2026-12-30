"""V2 du calcul des prix (« Glissant »), en essai : rien n'est envoyé à WuBook."""
import numpy as np
import pandas as pd

from . import history, nights, pms, price
from .limits import price_bounds

DROP_PER_ROOM = 0.05  # baisse de 5 % par chambre de retard
NO_DROP_BEFORE = 30  # pas de baisse à plus de 30 jours de l'arrivée
NEARLY_FULL = 0.85  # pas de baisse si l'hôtel est rempli à 85 % ou plus
ROOMS_TO_MEDIAN = 10  # 10 chambres d'avance pour atteindre le prix médian
ROOMS_TO_TOP = 20  # 20 chambres d'avance pour atteindre le plus cher
MIN_RISE_MEDIAN = 1.2  # hausse minimale (+20 %) à 10 chambres d'avance
MIN_RISE_TOP = 1.4  # hausse minimale (+40 %) à 20 chambres d'avance
WINDOW = 14  # fenêtre de ±14 jours l'an passé
A_YEAR = pd.Timedelta(days=364)  # 52 semaines : même jour de la semaine

MIN_SALES_WITH_LEAD = 15
MIN_SALES_ANY_LEAD = 5
MAX_STAY_NIGHTS = 7
MAX_GROUP_ROOMS = 4
MIN_NIGHT_PRICE = 20
MANUAL_RULE_REASON = "Règle manuelle : la V2 ne s'applique pas"


def _gap_text(gap):
    return f"{abs(gap):.1f}".replace(".", ",")


def sliding_price(days, booked, on_sale, booked_last_year, last_price, competitors):
    """Prix conseillé par l'algorithme « Glissant » et raison courte, sans appel réseau."""
    prices = [float(value) for value in competitors if value is not None and not pd.isna(value)]
    if not prices:
        return np.nan, "Pas assez de prix concurrents"
    if pd.isna(booked_last_year):
        return np.nan, "Pas de données de l'an passé"
    if pd.isna(last_price):
        return np.nan, "Pas de prix comparable l'an passé"
    if pd.isna(on_sale) or on_sale <= 0:
        return np.nan, "Chambres en vente inconnues"

    low = float(np.min(prices))
    middle = float(np.median(prices))
    top = float(np.max(prices))
    base = max(float(last_price), low)
    gap = float(booked) - float(booked_last_year)

    if gap < 0:
        if days > NO_DROP_BEFORE:
            result = base
            detail = "trop tôt pour baisser"
        elif booked / on_sale >= NEARLY_FULL:
            result = base
            detail = "presque plein, pas de baisse"
        else:
            dropped = base * (1 + DROP_PER_ROOM * gap)
            if dropped <= low:
                result = low
                detail = "au prix du moins cher"
            else:
                result = dropped
                detail = "−5 % par chambre"
    else:
        mid_target = max(middle, base * MIN_RISE_MEDIAN)
        top_target = max(top, base * MIN_RISE_TOP)
        result = float(np.interp(gap, [0, ROOMS_TO_MEDIAN, ROOMS_TO_TOP], [base, mid_target, top_target]))
        detail = "vers le plus cher" if gap > ROOMS_TO_MEDIAN else "vers le prix médian"

    if abs(gap) < 0.05:
        reason = "Même rythme que l'an passé"
    elif gap < 0:
        reason = f"{_gap_text(gap)} ch. de retard : {detail}"
    else:
        reason = f"{_gap_text(gap)} ch. d'avance : {detail}"
    return float(result), reason


def _by_night(stays):
    """Une ligne par chambre et par nuit, avec durée du séjour, taille du groupe et prix par nuit."""
    columns = ["nuit", "reserve_le", "annule_le", "chambre_2c", "prix_nuit", "duree", "chambres"]
    if stays is None or stays.empty:
        return pd.DataFrame({
            "nuit": pd.Series(dtype="datetime64[ns]"),
            "reserve_le": pd.Series(dtype="datetime64[ns]"),
            "annule_le": pd.Series(dtype="datetime64[ns]"),
            "chambre_2c": pd.Series(dtype=bool),
            "prix_nuit": pd.Series(dtype=float),
            "duree": pd.Series(dtype=int),
            "chambres": pd.Series(dtype=int),
        })
    frame = stays.copy()
    frame["arrivee"] = pd.to_datetime(frame["arrivee"])
    frame["depart"] = pd.to_datetime(frame["depart"])
    frame["reserve_le"] = pd.to_datetime(frame["reserve_le"])
    frame["annule_le"] = pd.to_datetime(frame["annule_le"])
    frame["chambre_2c"] = frame["chambre_2c"].astype(bool)
    frame["duree"] = (frame["depart"] - frame["arrivee"]).dt.days
    frame = frame[frame["duree"] > 0]
    if frame.empty:
        return _by_night(pd.DataFrame())
    group_cols = ["source", "reservation"] if "source" in frame.columns else ["reservation"]
    frame["chambres"] = frame.groupby(group_cols)["duree"].transform("size")
    frame["prix_nuit"] = pd.to_numeric(frame["montant"], errors="coerce") / frame["duree"]

    counts = frame["duree"].to_numpy(dtype=int)
    repeated = frame.loc[frame.index.repeat(counts)].copy()
    offsets = np.arange(len(repeated)) - np.repeat(np.cumsum(counts) - counts, counts)
    repeated["nuit"] = repeated["arrivee"] + pd.to_timedelta(offsets, unit="D")
    return repeated[columns].reset_index(drop=True)


def booked_at(by_night, nights_index, moment):
    """Chambres réservées par nuit à l'instant `moment` (non encore annulées)."""
    index = pd.DatetimeIndex(pd.to_datetime(nights_index))
    if by_night is None or by_night.empty:
        return pd.Series(0.0, index=index, dtype=float)
    instant = pd.Timestamp(moment)
    active = (by_night["reserve_le"] <= instant) & (by_night["annule_le"].isna() | (by_night["annule_le"] > instant))
    counts = by_night.loc[active, "nuit"].value_counts()
    return pd.Series(index.map(counts).fillna(0).to_numpy(dtype=float), index=index)


def booked_last_year(by_night, nights_index, now):
    """Moyenne des chambres réservées l'an passé (±14 j, même règle du dimanche, même délai et heure)."""
    index = pd.DatetimeIndex(pd.to_datetime(nights_index))
    if by_night is None or by_night.empty:
        return pd.Series(np.nan, index=index, dtype=float)
    instant = pd.Timestamp(now)
    first_known = by_night["nuit"].min()
    is_sunday = index.weekday == 6
    total = np.zeros(len(index), dtype=float)
    used = np.zeros(len(index), dtype=float)
    for offset in range(-WINDOW, WINDOW + 1):
        shift = pd.Timedelta(days=offset)
        comparable = index - A_YEAR + shift
        valid = ((comparable.weekday == 6) == is_sunday) & (comparable >= first_known)
        if not valid.any():
            continue
        counts = booked_at(by_night, comparable, instant - A_YEAR + shift).to_numpy()
        total += np.where(valid, counts, 0.0)
        used += valid.astype(float)
    average = np.where(used > 0, total / np.where(used > 0, used, 1.0), np.nan)
    return pd.Series(average, index=index, dtype=float)


def _sales_pool(by_night):
    """Ventes individuelles 2C non annulées utilisables pour le prix de l'an passé."""
    if by_night is None or by_night.empty:
        return pd.DataFrame(columns=["nuit", "prix_nuit", "lead", "sunday"])
    kept = by_night[
        by_night["annule_le"].isna()
        & by_night["chambre_2c"].astype(bool)
        & (by_night["duree"] <= MAX_STAY_NIGHTS)
        & (by_night["chambres"] <= MAX_GROUP_ROOMS)
        & (by_night["prix_nuit"] >= MIN_NIGHT_PRICE)
    ]
    if kept.empty:
        return pd.DataFrame(columns=["nuit", "prix_nuit", "lead", "sunday"])
    return pd.DataFrame({
        "nuit": kept["nuit"],
        "prix_nuit": kept["prix_nuit"],
        "lead": (kept["nuit"] - kept["reserve_le"].dt.normalize()).dt.days,
        "sunday": kept["nuit"].dt.weekday == 6,
    })


def _median_from_pool(pool, night, days):
    if pool.empty:
        return np.nan
    target = pd.Timestamp(night).normalize()
    center = target - A_YEAR
    same_kind = pool["sunday"] == (target.weekday() == 6)
    distance = (pool["nuit"] - center).abs()
    lead_ok = (pool["lead"] >= days * 0.5) & (pool["lead"] <= days * 1.6 + 2)
    for span in (WINDOW, 21, 28):
        sample = pool.loc[same_kind & lead_ok & (distance <= pd.Timedelta(days=span)), "prix_nuit"]
        if len(sample) >= MIN_SALES_WITH_LEAD:
            return float(sample.median())
    fallback = pool.loc[same_kind & (distance <= pd.Timedelta(days=28)), "prix_nuit"]
    if len(fallback) >= MIN_SALES_ANY_LEAD:
        return float(fallback.median())
    return np.nan


def last_year_price(by_night, night, days):
    """Prix médian vendu l'an passé pour une chambre 2C comparable, ou NaN."""
    return _median_from_pool(_sales_pool(by_night), night, days)


def _maj_percent(maj):
    """Pourcentage numérique d'une règle `maj`, ou None si règle manuelle (fixe, échelle, non, illisible)."""
    text = history.cell_text(maj)
    if text is None:
        return 0.0
    value = pd.to_numeric(text, errors="coerce")
    if pd.isna(value) or not np.isfinite(value):
        return None
    return float(value)


def compute_trial(now=None):
    """Calcule la V2 pour les nuits à vendre, sans appeler WuBook."""
    instant = pd.Timestamp.now() if now is None else pd.Timestamp(now)
    today = instant.normalize()
    loaded = nights.load_nights()
    first, last = loaded.index[0], loaded.index[-1]
    market = price.prix_concurrents(history.public_prices(first, last, adults=2), loaded.index, maintenant=instant)

    sent = history.my_prices(first, last)
    if sent.empty:
        v1 = pd.Series(np.nan, index=loaded.index, dtype=float)
    else:
        v1 = sent.drop_duplicates("nuit", keep="last").set_index("nuit")["prix"].reindex(loaded.index).astype(float)

    by_night = _by_night(pms.read_stays())
    reserve = booked_at(by_night, loaded.index, instant)
    vendable = pms.rooms_on_sale(first, last).reindex(loaded.index).astype(float)
    reserve_an = booked_last_year(by_night, loaded.index, instant)
    pool = _sales_pool(by_night)
    prix_min, prix_max = price_bounds()

    rows = []
    for nuit in loaded.index:
        days = (nuit - today).days
        competitors = market.loc[nuit].dropna().to_numpy(dtype=float) if nuit in market.index else np.array([])
        if len(competitors):
            low, middle, top = float(np.min(competitors)), float(np.median(competitors)), float(np.max(competitors))
        else:
            low = middle = top = np.nan
        last_price = _median_from_pool(pool, nuit, days)
        maj_text = history.cell_text(loaded.at[nuit, "maj"])
        pct = _maj_percent(maj_text)
        if pct is None:
            v2_price = np.nan
            reason = MANUAL_RULE_REASON
        else:
            raw, reason = sliding_price(
                days, reserve.at[nuit], vendable.at[nuit], reserve_an.at[nuit], last_price, competitors
            )
            if pd.isna(raw):
                v2_price = np.nan
            else:
                v2_price = round(float(np.clip(raw * (1 + pct / 100), prix_min, prix_max)), 2)
        rows.append({
            "prix_v1": v1.at[nuit],
            "prix_v2": v2_price,
            "raison": reason,
            "reserve": reserve.at[nuit],
            "vendable": vendable.at[nuit],
            "reserve_an": reserve_an.at[nuit],
            "prix_an": last_price,
            "moins_cher": low,
            "median": middle,
            "plus_cher": top,
            "maj": maj_text,
        })
    return pd.DataFrame(rows, index=loaded.index)


def main():
    if not pms.configured():
        raise SystemExit("PMS_URL et PMS_API_KEY manquent dans .env")
    pms.update_stays()
    saved = history.save_trial(compute_trial())
    print(f"{saved} nuit(s) enregistrée(s)")


if __name__ == "__main__":
    main()
