"""Calculs d'analyse des prix (2 adultes) pour la page Dashboard 2, sans dépendance à NiceGUI."""
import pandas as pd

from ..limits import MAX_COMPETITOR_PRICE, OUTLIER_RATIO, outliers
from . import data
from .formats import number, percent, plural

# Seuils des pistes d'action (advice).
GAP_THRESHOLD = 5  # points d'occupation par rapport à l'objectif
DIFF_THRESHOLD = 5  # % d'écart entre mon prix et la médiane des concurrents
MIN_NO_OFFER = 2  # concurrents sans offre au minimum
NO_OFFER_SHARE = 0.5  # part minimale des concurrents relevés sans offre
MAX_DIFF_FOR_SCARCITY = 10  # % au-dessus des concurrents au-delà duquel on ne conseille plus de monter
MARKET_CHANGE_THRESHOLD = 10  # % d'évolution de la médiane des concurrents
FOLLOW_RATIO = 0.5  # part minimale de l'évolution des concurrents que mon prix doit avoir suivie

NIGHT_COLUMNS = [
    "price", "median", "diff", "gap", "occupancy", "target", "free", "rooms",
    "event", "rule", "market_change", "my_change", "no_offer", "read", "rank", "priced",
]
HOTEL_COLUMNS = ["hotel", "price", "diff", "cheaper", "compared", "change", "no_offer", "read", "used"]


def night_table(snapshot, readings, mine, since):
    """Tableau d'analyse, une ligne par nuit de `snapshot.nights`."""
    nights = snapshot.nights
    if nights.empty:
        return pd.DataFrame(columns=NIGHT_COLUMNS)

    index = nights.index
    table = nights[["price", "median", "gap", "occupancy", "target", "free", "rooms", "event", "rule"]].copy()
    table["diff"] = (table["price"] / table["median"].where(table["median"] > 0) - 1) * 100

    valid_comp = snapshot.competitors[snapshot.used].mask(snapshot.ignored).reindex(index)
    priced = valid_comp.notna().sum(axis=1)
    table["priced"] = priced.astype(int)
    cheaper_than_me = valid_comp.lt(table["price"], axis=0).sum(axis=1)
    table["rank"] = (1 + cheaper_than_me).where(table["price"].notna() & (priced > 0))

    comp_readings = _filter_readings(readings, index, snapshot.used)
    cmp = data.compare(comp_readings, since=since)
    if cmp.empty:
        table["market_change"] = float("nan")
        table["no_offer"] = 0
        table["read"] = 0
    else:
        now_df = cmp.pivot(index="nuit", columns="hotel", values="prix").reindex(index=index, columns=snapshot.used).astype(float)
        before_df = cmp.pivot(index="nuit", columns="hotel", values="before").reindex(index=index, columns=snapshot.used).astype(float)
        ignored_now = snapshot.ignored.reindex(index=index, columns=snapshot.used, fill_value=False)
        ignored_before = outliers(before_df)
        valid = now_df.notna() & before_df.notna() & ~ignored_now & ~ignored_before
        cur_med = now_df.where(valid).median(axis=1)
        bef_med = before_df.where(valid).median(axis=1)
        table["market_change"] = (cur_med / bef_med.where(bef_med > 0) - 1) * 100
        table["read"] = cmp.groupby("nuit").size().reindex(index, fill_value=0).astype(int)
        table["no_offer"] = cmp["prix"].isna().groupby(cmp["nuit"]).sum().reindex(index, fill_value=0).astype(int)

    mine_sub = _filter_readings(mine, index)
    my_cmp = data.compare(mine_sub, since=since)
    if my_cmp.empty:
        table["my_change"] = float("nan")
    else:
        my_cmp = my_cmp.drop_duplicates("nuit", keep="last").set_index("nuit").reindex(index)
        table["my_change"] = (my_cmp["prix"] / my_cmp["before"].where(my_cmp["before"] > 0) - 1) * 100

    return table[NIGHT_COLUMNS]


def advice(table):
    """Pistes d'action : liste de {night, way, reasons}, triée par nuit, au plus une par nuit."""
    if table.empty:
        return []
    result = []
    for row in table.sort_index().itertuples():
        candidates = []

        # 1. Écart de remplissage + positionnement prix
        if pd.notna(row.gap) and pd.notna(row.diff):
            if row.gap >= GAP_THRESHOLD and row.diff <= -DIFF_THRESHOLD:
                candidates.append((
                    "up",
                    f"Remplissage en avance de {plural(abs(row.gap), 'point')}, "
                    f"prix {percent(abs(row.diff))} sous les concurrents",
                ))
            elif row.gap <= -GAP_THRESHOLD and row.diff >= DIFF_THRESHOLD:
                candidates.append((
                    "down",
                    f"Remplissage en retard de {plural(abs(row.gap), 'point')}, "
                    f"prix {percent(abs(row.diff))} au-dessus des concurrents",
                ))

        # 2. Concurrents sans offre alors qu'il reste des chambres
        if (
            row.read > 0
            and row.no_offer >= MIN_NO_OFFER
            and row.no_offer * 2 >= row.read
            and pd.notna(row.free)
            and row.free > 0
            and (pd.isna(row.diff) or row.diff <= MAX_DIFF_FOR_SCARCITY)
        ):
            candidates.append((
                "up",
                f"{plural(row.no_offer, 'concurrent')} sur {number(row.read)} sans offre, "
                f"il me reste {plural(row.free, 'chambre')}",
            ))

        # 3. Les concurrents ont fortement bougé sans que mon prix suive
        if pd.notna(row.my_change) and pd.notna(row.market_change):
            if row.market_change >= MARKET_CHANGE_THRESHOLD and row.my_change < row.market_change * FOLLOW_RATIO:
                candidates.append((
                    "up",
                    f"Les concurrents ont monté de {percent(abs(row.market_change))}, {_my_move(row.my_change, 'up')}",
                ))
            elif row.market_change <= -MARKET_CHANGE_THRESHOLD and row.my_change > row.market_change * FOLLOW_RATIO:
                candidates.append((
                    "down",
                    f"Les concurrents ont baissé de {percent(abs(row.market_change))}, {_my_move(row.my_change, 'down')}",
                ))

        if candidates:
            way = candidates[0][0]
            result.append({
                "night": row.Index,
                "way": way,
                "reasons": [reason for candidate_way, reason in candidates if candidate_way == way],
            })
    return result


def figures(table):
    """Chiffres résumés de la période affichée."""
    if table.empty:
        return {
            "diff": float("nan"), "cheaper": 0, "dearer": 0,
            "rank": float("nan"), "priced": float("nan"),
            "market_change": float("nan"), "my_change": float("nan"),
            "occupancy": float("nan"), "target": float("nan"),
        }
    both = table[["price", "median"]].dropna()
    ranked = table["rank"].notna()
    return {
        "diff": _median(table["diff"]),
        "cheaper": int((both["price"] < both["median"]).sum()),
        "dearer": int((both["price"] > both["median"]).sum()),
        "rank": float(table["rank"].mean()),
        "priced": float(table.loc[ranked, "priced"].mean()) if ranked.any() else float("nan"),
        "market_change": _median(table["market_change"]),
        "my_change": _median(table["my_change"]),
        "occupancy": float(table["occupancy"].mean()),
        "target": float(table["target"].mean()),
    }


def weekdays(table):
    """7 lignes (lundi à dimanche), moyenne de `price` et `median` sur les nuits qui ont les deux."""
    both = table[["price", "median"]].dropna()
    if both.empty:
        return pd.DataFrame({"price": float("nan"), "median": float("nan")}, index=range(7))
    return both.groupby(both.index.weekday)[["price", "median"]].mean().reindex(range(7))


def hotels(snapshot, readings, table, since):
    """Une ligne par hôtel suivi (concurrents puis suivis), sur les nuits de `table`, aberrants exclus."""
    ordered = list(snapshot.used) + [hotel for hotel in snapshot.competitors if hotel not in snapshot.used]
    if not ordered:
        return pd.DataFrame(columns=HOTEL_COLUMNS)

    nights = table.index
    my_prices = table["price"]
    median = table["median"]
    ignored_all = _ignored_for_hotels(snapshot, ordered, nights, median)

    cmp = data.compare(_filter_readings(readings, nights, ordered), since=since)
    ignored_before = _ignored_before(cmp, snapshot.used, ordered, nights)

    rows = []
    for hotel in ordered:
        comp_prices = snapshot.competitors[hotel].reindex(nights).mask(ignored_all[hotel])
        pair = pd.DataFrame({"hotel": comp_prices, "mine": my_prices}).dropna()
        pair = pair[pair["mine"] > 0]
        compared = int(len(pair))
        cheaper = int((pair["hotel"] < pair["mine"]).sum())
        diff = _median((pair["hotel"] / pair["mine"] - 1) * 100) if compared else float("nan")

        if cmp.empty:
            read, no_offer, change = 0, 0, float("nan")
        else:
            sub = cmp[cmp["hotel"] == hotel]
            read = int(len(sub))
            no_offer = int(sub["prix"].isna().sum())
            if sub.empty:
                change = float("nan")
            else:
                sub = sub.set_index("nuit")
                now_ok = sub["prix"].notna() & ~ignored_all[hotel].reindex(sub.index, fill_value=False)
                bef_ok = sub["before"].notna() & (sub["before"] > 0) & ~ignored_before[hotel].reindex(sub.index, fill_value=False)
                valid = sub[now_ok & bef_ok]
                change = _median((valid["prix"] / valid["before"] - 1) * 100) if len(valid) else float("nan")

        rows.append({
            "hotel": hotel,
            "price": _median(comp_prices),
            "diff": diff,
            "cheaper": cheaper,
            "compared": compared,
            "change": change,
            "no_offer": no_offer,
            "read": read,
            "used": hotel in snapshot.used,
        })
    return pd.DataFrame(rows, columns=HOTEL_COLUMNS)


def _median(series):
    valid = series.dropna()
    return float(valid.median()) if len(valid) else float("nan")


def _filter_readings(readings, nights, hotels_list=None):
    if readings is None or readings.empty or not len(nights):
        return pd.DataFrame(columns=data.COMPARE_COLUMNS)
    sub = readings[readings["nuit"].isin(nights)]
    if hotels_list is not None:
        sub = sub[sub["hotel"].isin(hotels_list)]
    return sub


def _ignored_for_hotels(snapshot, ordered, nights, median):
    """Masque des prix aberrants pour chaque hôtel suivi (snapshot.ignored pour les concurrents)."""
    result = pd.DataFrame(False, index=nights, columns=ordered)
    if snapshot.used:
        result[snapshot.used] = snapshot.ignored.reindex(index=nights, columns=snapshot.used, fill_value=False)
    for hotel in ordered:
        if hotel in snapshot.used:
            continue
        values = snapshot.competitors[hotel].reindex(nights).astype(float)
        ratio = values / median.where(median > 0)
        result[hotel] = (
            (values <= 0)
            | (values > MAX_COMPETITOR_PRICE)
            | (ratio > OUTLIER_RATIO)
            | (ratio < 1 / OUTLIER_RATIO)
        ).fillna(False)
    return result


def _ignored_before(cmp, used, ordered, nights):
    """Masque des prix de départ aberrants, avec les mêmes règles que pour les prix actuels."""
    result = pd.DataFrame(False, index=nights, columns=ordered)
    if cmp.empty:
        return result
    before_df = cmp.pivot(index="nuit", columns="hotel", values="before").reindex(index=nights, columns=ordered).astype(float)
    if used:
        result[used] = outliers(before_df[used]).fillna(False)
        clean_used = before_df[used].mask(result[used])
        median = clean_used.median(axis=1).where(clean_used.notna().sum(axis=1) >= 3)
    else:
        median = pd.Series(float("nan"), index=nights)
    for hotel in ordered:
        if hotel in used:
            continue
        values = before_df[hotel]
        ratio = values / median.where(median > 0)
        result[hotel] = (
            (values <= 0)
            | (values > MAX_COMPETITOR_PRICE)
            | (ratio > OUTLIER_RATIO)
            | (ratio < 1 / OUTLIER_RATIO)
        ).fillna(False)
    return result


def _my_move(my_change, market_way):
    rounded = round(float(my_change))
    if rounded == 0:
        return "mon prix n'a pas bougé"
    if market_way == "up":
        return f"mon prix de {percent(rounded)}" if rounded > 0 else f"mon prix a baissé de {percent(abs(rounded))}"
    return f"mon prix de {percent(abs(rounded))}" if rounded < 0 else f"mon prix a monté de {percent(rounded)}"
