"""Calcul de la stratégie « Prévision », sans réseau ni WuBook."""
import numpy as np
import pandas as pd

from . import price

WEEKS = 8  # semaines de ventes récentes et d'évolution du remplissage
MIN_SALES = 8  # nombre minimal de ventes comparables pour le prix de départ
PRICE_PER_ROOM = 0.02  # hausse ou baisse par chambre attendue face à l'objectif
NORMAL_OCCUPANCY = 0.72  # taux de remplissage de référence
HIGHEST_SHARE = 1.0  # part maximale du niveau des concurrents pour le prix de départ
SEASON_WINDOW = 15  # nuits pour la médiane glissante centrée du niveau des concurrents
OLDEST_READING = pd.Timedelta(days=60)  # âge maximal d'un relevé public pour les nuits passées
A_YEAR = pd.Timedelta(days=364)  # 52 semaines : même jour de la semaine
YEAR_WINDOW = 14  # fenêtre de ±14 jours autour de la nuit de l'an passé
FINAL_AFTER = pd.Timedelta(hours=36)  # délai après la nuit où les réservations sont finales
MAX_STAY_NIGHTS = 7  # durée maximale d'une vente retenue
MAX_GROUP_ROOMS = 4  # taille maximale d'un groupe retenu
MIN_NIGHT_PRICE = 20  # prix minimal par nuit d'une vente retenue

_DAY_NS = pd.Timedelta(days=1).value
_A_YEAR_NS = A_YEAR.value
_FINAL_AFTER_NS = FINAL_AFTER.value


def _ns(value):
    return int(pd.Timestamp(value).as_unit("ns").value)


def _fmt_rooms(value):
    rounded = round(float(value), 1) + 0.0
    if rounded == int(rounded):
        return str(int(rounded))
    return f"{rounded:.1f}".replace(".", ",").replace("-", "−")


def _fmt_percent(ratio):
    value = round(float(ratio) * 100) + 0.0
    sign = "+" if value > 0 else ""
    return f"{sign}{int(value)} %".replace("-", "−")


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


def _recent_sales(by_night, now):
    """Ventes individuelles 2C non annulées des `WEEKS` dernières semaines."""
    if by_night.empty:
        return pd.DataFrame(columns=["nuit", "prix_nuit", "lead", "sunday"])
    since = now - pd.Timedelta(days=7 * WEEKS)
    kept = by_night[
        by_night["annule_le"].isna()
        & by_night["chambre_2c"]
        & (by_night["duree"] <= MAX_STAY_NIGHTS)
        & (by_night["chambres"] <= MAX_GROUP_ROOMS)
        & (by_night["prix_nuit"] >= MIN_NIGHT_PRICE)
        & (by_night["reserve_le"] >= since)
        & (by_night["reserve_le"] < now)
    ]
    if kept.empty:
        return pd.DataFrame(columns=["nuit", "prix_nuit", "lead", "sunday"])
    return pd.DataFrame({
        "nuit": kept["nuit"],
        "prix_nuit": kept["prix_nuit"].astype(float),
        "lead": (kept["nuit"] - kept["reserve_le"].dt.normalize()).dt.days.astype(float),
        "sunday": (kept["nuit"].dt.weekday == 6).to_numpy(dtype=bool),
    })


def past_readings_start(stays, now):
    """Première nuit passée à lire dans les relevés publics, ou None si aucune n'est utile."""
    instant = pd.Timestamp(now)
    today = instant.normalize()
    recent = _recent_sales(_by_night(stays), instant)
    if recent.empty:
        return None
    start = recent["nuit"].min() - pd.Timedelta(days=SEASON_WINDOW // 2)
    yesterday = today - pd.Timedelta(days=1)
    return start if start <= yesterday else None


def _competitor_levels(loaded_index, market, recent, past_readings, now, today):
    """Médiane par nuit et niveau saisonnier glissant sur 15 nuits (passé + futur)."""
    future_median = market.median(axis=1) if len(market.columns) else pd.Series(np.nan, index=loaded_index, dtype=float)
    past_median = pd.Series(dtype=float)
    if not recent.empty:
        start = recent["nuit"].min() - pd.Timedelta(days=SEASON_WINDOW // 2)
        yesterday = today - pd.Timedelta(days=1)
        if start <= yesterday:
            past_nights = pd.date_range(start, yesterday)
            if past_readings is not None and not past_readings.empty:
                read_at = pd.to_datetime(past_readings["releve_le"])
                fresh = past_readings[read_at >= now - OLDEST_READING]
            else:
                fresh = pd.DataFrame()
            past_market = price.prix_concurrents(fresh, past_nights, maintenant=now)
            past_median = past_market.median(axis=1) if len(past_market.columns) else pd.Series(np.nan, index=past_nights, dtype=float)

    first_day = min(past_median.index[0], loaded_index[0]) if not past_median.empty else loaded_index[0]
    last_day = loaded_index[-1]
    full_index = pd.date_range(first_day, last_day)
    median = pd.Series(np.nan, index=full_index, dtype=float)
    if not past_median.empty:
        median.loc[past_median.index] = past_median
    median.loc[future_median.index] = future_median
    level = median.rolling(SEASON_WINDOW, center=True, min_periods=5).median()
    return median, level


def _booking_index(by_night):
    """Tableaux triés de `reserve_le` et `max(annule_le, reserve_le)` par nuit, plus le compte final."""
    nuit_ns = by_night["nuit"].astype("datetime64[ns]").to_numpy().view("int64")
    res_ns = by_night["reserve_le"].astype("datetime64[ns]").to_numpy().view("int64")
    can_na = by_night["annule_le"].isna().to_numpy()
    can_ns = by_night["annule_le"].astype("datetime64[ns]").to_numpy().view("int64")

    order = np.argsort(nuit_ns, kind="mergesort")
    sorted_nights = nuit_ns[order]
    uniq, starts = np.unique(sorted_nights, return_index=True)
    ends = np.append(starts[1:], len(order))

    arrays = {}
    finals = {}
    empty = np.empty(0, dtype=np.int64)
    for night_ns, start, end in zip(uniq, starts, ends):
        idx = order[start:end]
        r = np.sort(res_ns[idx])
        c_mask = ~can_na[idx]
        c = np.sort(np.maximum(can_ns[idx][c_mask], res_ns[idx][c_mask])) if c_mask.any() else empty
        key = int(night_ns)
        arrays[key] = (r, c)
        final_t = key + _FINAL_AFTER_NS
        finals[key] = int(np.searchsorted(r, final_t, side="right") - np.searchsorted(c, final_t, side="right"))
    return arrays, finals


def _booked_scalar(arrays, night_ns, moment_ns):
    pair = arrays.get(night_ns)
    if pair is None:
        return 0
    r, c = pair
    return int(np.searchsorted(r, moment_ns, side="right") - np.searchsorted(c, moment_ns, side="right"))


def _booked_vector(arrays, night_ns, moments_ns):
    pair = arrays.get(night_ns)
    if pair is None:
        return np.zeros(len(moments_ns), dtype=float)
    r, c = pair
    return (np.searchsorted(r, moments_ns, side="right") - np.searchsorted(c, moments_ns, side="right")).astype(float)


def _expected_pickup(loaded_index, by_night, now, today):
    """Chambres supplémentaires attendues d'ici la nuit, pour chaque nuit de `loaded_index`."""
    arrays, finals = _booking_index(by_night)
    first_known_ns = _ns(by_night["nuit"].min())
    today_ns = _ns(today)
    now_ns = _ns(now)
    time_of_day_ns = now_ns - today_ns

    days = np.asarray((loaded_index - today).days, dtype=np.int64)
    is_sunday = np.asarray(loaded_index.weekday == 6, dtype=bool)
    nights_ns = loaded_index.astype("datetime64[ns]").to_numpy().view("int64")

    # 8 dernières semaines : précalculé par type de nuit (dimanche ou non).
    pickup_recent = np.full(len(loaded_index), np.nan, dtype=float)
    past_56 = [today - pd.Timedelta(days=k) for k in range(1, 7 * WEEKS + 1)]
    for sunday_flag in (False, True):
        comparable = [
            _ns(day) for day in past_56
            if (day.weekday() == 6) == sunday_flag and _ns(day) >= first_known_ns
        ]
        if len(comparable) < 5:
            continue
        target_mask = is_sunday == sunday_flag
        if not target_mask.any():
            continue
        target_days = days[target_mask]
        final_mean = float(np.mean([finals.get(m_ns, 0) for m_ns in comparable]))
        booked_sum = np.zeros(len(target_days), dtype=float)
        for m_ns in comparable:
            moments = m_ns - target_days * _DAY_NS + time_of_day_ns
            booked_sum += _booked_vector(arrays, m_ns, moments)
        booked_mean = booked_sum / len(comparable)
        pickup_recent[target_mask] = np.maximum(0.0, final_mean - booked_mean)

    # An passé : ±14 jours autour de nuit - 364 j, même type, déjà passées et connues.
    pickup_year = np.full(len(loaded_index), np.nan, dtype=float)
    sunday_offsets = [k for k in range(-YEAR_WINDOW, YEAR_WINDOW + 1) if k % 7 == 0]
    weekday_offsets = [k for k in range(-YEAR_WINDOW, YEAR_WINDOW + 1)]
    for i, (n_ns, sunday_flag) in enumerate(zip(nights_ns, is_sunday)):
        base_m_ns = int(n_ns) - _A_YEAR_NS
        base_weekday = int(loaded_index[i].weekday())  # même jour de la semaine 364 j plus tôt
        total_final = 0.0
        total_booked = 0.0
        count = 0
        offsets = sunday_offsets if sunday_flag else weekday_offsets
        for k in offsets:
            if not sunday_flag and (base_weekday + k) % 7 == 6:
                continue
            m_ns = base_m_ns + k * _DAY_NS
            if m_ns >= today_ns or m_ns < first_known_ns:
                continue
            total_final += finals.get(m_ns, 0)
            total_booked += _booked_scalar(arrays, m_ns, now_ns - _A_YEAR_NS + k * _DAY_NS)
            count += 1
        if count >= 1:
            pickup_year[i] = max(0.0, (total_final - total_booked) / count)

    both = ~np.isnan(pickup_recent) & ~np.isnan(pickup_year)
    pickup = np.where(both, 0.5 * (pickup_recent + pickup_year), np.where(~np.isnan(pickup_recent), pickup_recent, pickup_year))
    return pickup


def _start_price(n_ns, d, is_sunday, median_n, level_n, s_nuit, s_lead, s_sunday, s_share_level, s_share_night):
    """Prix de départ à partir du premier groupe d'au moins `MIN_SALES` ventes récentes."""
    other = s_nuit != n_ns
    if int(other.sum()) < MIN_SALES:
        return np.nan
    in_lead = other & (s_lead >= 0.5 * d) & (s_lead <= 1.6 * d + 2)
    groups = (
        in_lead & (s_sunday == is_sunday),
        in_lead,
        other & (s_lead >= 0.5 * min(d, 60)),
        other,
    )
    chosen = None
    for mask in groups:
        if int(mask.sum()) >= MIN_SALES:
            chosen = mask
            break
    if chosen is None:
        return np.nan

    estimates = []
    if not np.isnan(level_n):
        share = min(HIGHEST_SHARE, float(np.median(s_share_level[chosen])))
        estimates.append(share * level_n)
    if not np.isnan(median_n):
        share = min(HIGHEST_SHARE, float(np.median(s_share_night[chosen])))
        estimates.append(share * median_n)
    return float(np.mean(estimates)) if estimates else np.nan


def base_prices(loaded, market, stays, past_readings, now):
    """Prix de base (avant la règle de la nuit) et raison de la stratégie Prévision."""
    if loaded.empty:
        return pd.DataFrame({"base": pd.Series(dtype=float), "raison": pd.Series(dtype=object)}, index=loaded.index)

    instant = pd.Timestamp(now)
    today = instant.normalize()
    by_night = _by_night(stays)
    if by_night.empty:
        return pd.DataFrame(
            {"base": np.nan, "raison": "Aucun séjour lu dans le PMS"},
            index=loaded.index,
        )

    recent = _recent_sales(by_night, instant)
    median, level = _competitor_levels(loaded.index, market, recent, past_readings, instant, today)

    if not recent.empty:
        s_med = recent["nuit"].map(median).to_numpy(dtype=float)
        s_lvl = recent["nuit"].map(level).to_numpy(dtype=float)
        s_price = recent["prix_nuit"].to_numpy(dtype=float)
        share_night = s_price / s_med
        share_level = s_price / s_lvl
        valid = np.isfinite(share_night) & np.isfinite(share_level) & (s_med > 0) & (s_lvl > 0)
        s_nuit = recent["nuit"].astype("datetime64[ns]").to_numpy().view("int64")[valid]
        s_lead = recent["lead"].to_numpy(dtype=float)[valid]
        s_sunday = recent["sunday"].to_numpy(dtype=bool)[valid]
        s_share_night = share_night[valid]
        s_share_level = share_level[valid]
    else:
        s_nuit = np.empty(0, dtype=np.int64)
        s_lead = np.empty(0, dtype=float)
        s_sunday = np.empty(0, dtype=bool)
        s_share_night = np.empty(0, dtype=float)
        s_share_level = np.empty(0, dtype=float)

    pickup = _expected_pickup(loaded.index, by_night, instant, today)

    market_min = (
        market.min(axis=1).reindex(loaded.index).to_numpy(dtype=float)
        if len(market.columns)
        else np.full(len(loaded), np.nan, dtype=float)
    )
    med_arr = median.reindex(loaded.index).to_numpy(dtype=float)
    lvl_arr = level.reindex(loaded.index).to_numpy(dtype=float)
    libre_arr = pd.to_numeric(loaded["libre"], errors="coerce").to_numpy(dtype=float)
    dispo_arr = pd.to_numeric(loaded["dispo"], errors="coerce").to_numpy(dtype=float)
    nights_ns = loaded.index.astype("datetime64[ns]").to_numpy().view("int64")
    days_arr = np.asarray((loaded.index - today).days, dtype=int)
    sunday_arr = np.asarray(loaded.index.weekday == 6, dtype=bool)

    bases = np.full(len(loaded), np.nan, dtype=float)
    reasons = [""] * len(loaded)

    for i in range(len(loaded)):
        floor = market_min[i]
        if np.isnan(floor):
            reasons[i] = "Pas assez de prix concurrents"
            continue
        libre, dispo = libre_arr[i], dispo_arr[i]
        if np.isnan(libre) or np.isnan(dispo):
            reasons[i] = "Chambres libres inconnues"
            continue
        start = _start_price(
            int(nights_ns[i]), int(days_arr[i]), bool(sunday_arr[i]),
            med_arr[i], lvl_arr[i],
            s_nuit, s_lead, s_sunday, s_share_level, s_share_night,
        )
        if np.isnan(start):
            reasons[i] = "Pas assez de ventes récentes"
            continue

        pick = pickup[i]
        if np.isnan(pick) or dispo == 0:
            bases[i] = max(start, floor)
            reasons[i] = "Ventes récentes, sans prévision de remplissage"
            continue

        expected = (dispo - libre) + pick
        adj = PRICE_PER_ROOM * (expected - NORMAL_OCCUPANCY * dispo)
        raw = start * (1 + adj)
        if raw < floor:
            bases[i] = floor
            reasons[i] = f"{_fmt_rooms(expected)} ch. attendues sur {int(round(dispo))}, au prix du moins cher"
        else:
            bases[i] = raw
            reasons[i] = f"{_fmt_rooms(expected)} ch. attendues sur {int(round(dispo))}, {_fmt_percent(adj)}"

    return pd.DataFrame({"base": bases, "raison": reasons}, index=loaded.index)
