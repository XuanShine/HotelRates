"""Ce que l'interface affiche et enregistre, sans rien qui dépende de NiceGUI.

Les prix, les règles, les notes et le calcul de l'aperçu viennent de la base.
L'état de l'automate vient du journal. Les hôtels et les réglages sont dans settings.
"""
import json
import re
import threading
import time
from datetime import datetime, timedelta

import pandas as pd
from loguru import logger
from sqlalchemy.exc import DBAPIError

from .. import history, journal, nights, price, strategies
from ..database import competitors, followed, my_hotel, read_settings, save_choices
from ..limits import describe_dates, outliers, price_bounds
from ..models import MY_SOURCES, STRATEGIES, WUBOOK
from .formats import FULL_MONTHS, NBSP, ago, cents, euros, number

CACHE_SECONDS = 60  # une relecture de la base au plus une fois par minute, quel que soit le nombre de pages
PERIODS = {
    "12h": pd.Timedelta(hours=12),
    "1j": pd.Timedelta(days=1),
    "4j": pd.Timedelta(days=4),
    "1s": pd.Timedelta(days=7),
    "2s": pd.Timedelta(days=14),
    "1m": pd.Timedelta(days=30),
    "Tous": None,
}
PERIOD_LABELS = {
    "12h": "12 heures",
    "1j": "1 jour",
    "4j": "4 jours",
    "1s": "1 semaine",
    "2s": "2 semaines",
    "1m": "1 mois",
    "Tous": "le premier relevé",
}
COMPARE_COLUMNS = [
    "nuit", "hotel", "prix", "releve_le", "source",
    "before", "before_at", "before_source", "change",
]

_lock = threading.Lock()
_snapshot = (0, None)  # (heure de lecture, Snapshot)


def read_snapshot(fresh=False):
    """Instantané de la base, relu au plus une fois par minute quel que soit le nombre de pages ouvertes.

    Si la base ne répond pas, la dernière lecture est rendue : son heure est dans `read_at`.
    """
    global _snapshot
    with _lock:
        read_at, snapshot = _snapshot
        if snapshot is None or fresh or time.monotonic() - read_at > CACHE_SECONDS:
            try:
                snapshot = Snapshot()
            except Exception as e:
                if snapshot is None or fresh:
                    raise
                logger.warning(f"Base illisible, lecture de {snapshot.read_at:%H:%M} gardée: {e}")
            else:
                _snapshot = (time.monotonic(), snapshot)
        return snapshot


def explain(error):
    """Message affichable pour un échec de lecture ou d'écriture."""
    if isinstance(error, DBAPIError):
        if "readonly" in str(error.orig):
            return "L'interface n'a pas le droit d'écrire dans le dossier data"
        return f"La base de données a refusé : {error.orig}"
    if isinstance(error, FileNotFoundError):
        return "Base de données illisible"
    return str(error) if isinstance(error, NotSaved) else f"{type(error).__name__} : {error}"


# --- Règles de prix ---

def parse_rule(maj):
    """(type, valeur) d'une règle, selon price.prix_selon_maj."""
    text = history.cell_text(maj)
    if text is None:
        return "follow", None
    if text.startswith("["):
        try:
            prices = [value for value in json.loads(text) if isinstance(value, (int, float))]
        except ValueError:
            prices = []
        if len(prices) == 1:
            return "fixed", prices[0]
        return ("scale", sorted(prices)) if prices else ("unreadable", text)
    value = pd.to_numeric(text, errors="coerce")
    if not pd.isna(value):
        return ("percent", float(value)) if value else ("follow", None)
    return ("frozen", None) if text.lower() == "non" else ("unreadable", text)


def rule_label(maj):
    kind, value = parse_rule(maj)
    return {
        "follow": lambda: "Suit les concurrents",
        "percent": lambda: f"Concurrents {number(value, 0 if value == int(value) else 1, signed=True)}{NBSP}%",
        "fixed": lambda: f"Prix fixe, {euros(value, cents(value))}",
        "scale": lambda: f"Échelle, {number(value[0])} à {euros(value[-1])}",
        "frozen": lambda: "Figé",
        "unreadable": lambda: f"Illisible : {value}",
    }[kind]()


def rule_cell(kind, value=None):
    """Contenu de la règle. ValueError, avec un message à afficher, si la saisie est fausse."""
    if kind == "follow" or (kind == "percent" and value == 0):
        return ""
    if kind == "frozen":
        return "non"
    if kind == "percent":
        if value is None or not -90 <= value <= 300:
            raise ValueError("Écart attendu entre −90 et 300 %")
        return int(value) if value == int(value) else value
    if kind == "scale":
        prices = sorted(float(text) for text in re.findall(r"\d+(?:\.\d+)?", value or ""))
        if len(prices) < 2:
            raise ValueError("Au moins deux prix, par exemple 250 et 500")
    else:
        prices = [value]
    lowest, highest = price_bounds()
    if any(p is None or not lowest <= p <= highest for p in prices):
        raise ValueError(f"Prix attendu entre {number(lowest)} et {euros(highest)}")
    return json.dumps([int(p) if p == int(p) else p for p in prices])


# --- Nuits ---

class Snapshot:
    """Instantané lu dans la base à un instant."""

    def __init__(self):
        self.read_at = datetime.now()
        self.today = pd.Timestamp.now().normalize()
        self.lowest, self.highest = price_bounds()
        self.strategy = read_settings().strategie
        self.bases = {}
        if self.strategy == "prevision":
            last = history.last_strategies()
            if not last.empty:
                prev = last[(last["strategie"] == "prevision") & last["base"].notna()]
                self.bases = dict(zip(prev["nuit"], prev["base"].astype(float)))
        loaded = nights.load_nights()
        last = loaded.index[-1]
        public = history.public_prices(self.today, last, adults=2)
        latest = history.latest_prices(self.today, last, adults=2, sent=True)
        hotels = list(followed())
        self.competitors = pd.DataFrame(index=loaded.index, columns=hotels, dtype=float)
        if not public.empty:
            shown = public.drop_duplicates(["nuit", "hotel"], keep="last")
            if not shown.empty:
                pivoted = shown.pivot(index="nuit", columns="hotel", values="prix").astype(float)
                self.competitors = pivoted.reindex(index=loaded.index, columns=hotels)
        self.market = price.prix_concurrents(public, loaded.index)
        self.used = [hotel for hotel in self.competitors if hotel in self.market]
        self.ignored = outliers(self.competitors[self.used]) if self.used else pd.DataFrame(index=loaded.index)
        self.nights = self._nights(loaded, latest)

    def _nights(self, loaded, latest):
        prices = self.competitors[self.used].mask(self.ignored).reindex(loaded.index) if self.used else pd.DataFrame(index=loaded.index)
        mine = my_hotel().short
        my_price = pd.Series(float("nan"), index=loaded.index)
        if latest is not None and not latest.empty:
            read_at = pd.to_datetime(latest["releve_le"])
            # Un prix wubook relevé à 00:00:00 vient d'une ancienne copie, pas d'un envoi.
            sent = latest[
                (latest["hotel"] == mine)
                & (latest["source"] == WUBOOK)
                & (read_at != read_at.dt.normalize())
            ]
            if not sent.empty:
                my_price = sent.drop_duplicates("nuit", keep="last").set_index("nuit")["prix"].reindex(loaded.index).astype(float)
        nights_table = pd.DataFrame({
            "price": my_price,
            "free": loaded["libre"],
            "rooms": loaded["dispo"],
            "median": prices.median(axis=1) if len(prices.columns) else float("nan"),
            "low": prices.min(axis=1) if len(prices.columns) else float("nan"),
            "high": prices.max(axis=1) if len(prices.columns) else float("nan"),
            "event": loaded["event"],
            "note": loaded["note"],
            "rule": loaded["maj"],
        }, index=loaded.index)
        nights_table["occupancy"] = (1 - nights_table["free"] / nights_table["rooms"].where(nights_table["rooms"] > 0)) * 100
        booking = [
            price.evaluer_performance_booking((night - self.today).days, occupancy)
            for night, occupancy in nights_table["occupancy"].items()
        ]
        nights_table["target"] = [target for _, target, *_ in booking]
        nights_table["gap"] = [gap for *_, gap in booking]
        nights_table["pace"] = [
            None if pd.isna(gap) else status for status, *_, gap in booking
        ]
        market_empty = self.market.isna().all(axis=1) if len(self.market.columns) else pd.Series(True, index=loaded.index)
        nights_table["problems"] = [
            _problems(night, market_empty.loc[night.Index]) for night in nights_table.itertuples()
        ]
        return nights_table

    def price_with_rule(self, night, maj, market=None):
        """Prix que WuBook recevra pour cette nuit avec cette règle. None : prix laissé tel quel."""
        row = self.nights.loc[night]
        gap = price.calcul_ecart((night - self.today).days, row["free"], row["rooms"])
        if market is None and self.strategy == "prevision":
            value = strategies.price_with_rule(self.bases.get(night, float("nan")), maj, gap, self.lowest)
        else:
            around = self.market.loc[night] if market is None else market
            value = price.prix_selon_maj(maj, gap, list(around), self.lowest)
        return None if pd.isna(value) else round(min(max(value, self.lowest), self.highest), 2)

    def night_prices(self, night, readings):
        """Prix de chaque concurrent pour une nuit, du moins cher au plus cher."""
        last = readings.drop_duplicates("hotel", keep="last").set_index("hotel")
        lines = []
        for hotel, value in self.competitors.loc[night].items():
            known = hotel in last.index
            lines.append({
                "hotel": hotel,
                "price": None if pd.isna(value) else value,
                "read_at": last.loc[hotel, "releve_le"] if known else None,
                "source": last.loc[hotel, "source"] if known else None,
                "used": hotel in self.used,
                "ignored": hotel in self.used and bool(self.ignored.loc[night, hotel]),
            })
        return sorted(lines, key=lambda line: (line["price"] is None, line["price"] or 0))


def _problems(night, no_market):
    """Ce qui mérite un coup d'œil sur une nuit de Snapshot.nights."""
    kind, value = parse_rule(night.rule)
    found = []
    if kind == "unreadable":
        found.append("Règle illisible : le prix ne bouge plus")
    if pd.isna(night.occupancy):
        found.append("Chambres libres inconnues : le prix ne bouge plus")
    if pd.isna(night.price):
        found.append("Aucun prix")
    elif kind in ("follow", "percent"):
        if no_market:
            needed = min(3, len(competitors()))
            found.append(f"Moins de {needed} concurrent{'s' if needed > 1 else ''} avec un prix : le prix ne bouge plus")
        else:
            # L'écart voulu par la règle ne compte pas.
            ratio = night.price / (1 + (value or 0) / 100) / night.median
            if ratio > 2:
                found.append(f"Prix {number(night.price / night.median, 1)} fois plus haut que la médiane des concurrents")
            elif ratio < 0.5:
                found.append("Prix deux fois plus bas que la médiane des concurrents")
    return found


def key_figures(nights, days=30):
    """Chiffres du haut de page : ce soir, puis les `days` prochaines nuits."""
    soon = nights.iloc[:days]
    ratio = soon["price"] / soon["median"] - 1
    return {
        "tonight": nights.iloc[0] if len(nights) else None,
        "occupancy": soon["occupancy"].mean(),
        "target": soon["target"].mean(),
        "against_market": ratio.median() * 100,  # quelques nuits d'événement fausseraient la moyenne
        "to_check": int(nights["problems"].map(bool).sum()),
    }


class NotSaved(Exception):
    """La base relue ne contient pas ce qui vient d'être écrit."""


def save_nights(nights_index, **columns):
    """Enregistre les choix de ces nuits, puis relit la base pour vérifier."""
    changes = {}
    if "maj" in columns:
        changes["maj"] = history.cell_text(columns["maj"]) or ""
    if "note" in columns:
        changes["note"] = history.cell_text(columns["note"]) or ""
    save_choices(nights_index, **changes)
    snapshot = read_snapshot(fresh=True)
    if "maj" in changes:
        found = snapshot.nights.reindex(nights_index)["rule"]
        wrong = [night for night in nights_index if history.cell_text(found[night]) != history.cell_text(changes["maj"])]
        if wrong:
            raise NotSaved(f"maj non enregistré pour : {describe_dates(wrong)}")
    if "note" in changes:
        found = snapshot.nights.reindex(nights_index)["note"]
        wrong = [night for night in nights_index if history.cell_text(found[night]) != history.cell_text(changes["note"])]
        if wrong:
            raise NotSaved(f"note non enregistrée pour : {describe_dates(wrong)}")
    return snapshot


# --- État de l'automate ---

SILENCE = timedelta(minutes=30)  # sans réponse au-delà, avec des tâches toutes les 10 minutes


def current_status():
    return automation_status(journal.read_entries())


def automation_status(entries, now=None):
    """(niveau, titre, détail). Niveaux : ok, warning, error, unknown."""
    now = now or datetime.now()
    settings = read_settings()
    # Trois tours manqués, en suivant la tâche la plus fréquente, puis le calcul des prix.
    often = min(settings.minutes_calcul, settings.minutes_releve, settings.minutes_prix_manquant)
    silence = max(SILENCE, timedelta(minutes=3 * often))
    late = max(2 * SILENCE, timedelta(minutes=3 * settings.minutes_calcul))
    if not entries:
        return "unknown", "État de l'automate inconnu", "Aucun journal pour l'instant."
    last = entries[-1]["time"]
    if now - last > silence:
        return "error", f"Automate arrêté depuis le {last:%d/%m/%Y à %H:%M}", "Les prix ne partent plus vers WuBook."
    sending = journal.job_states(entries).get("yield_revenue")
    if sending is None:
        return "warning", "Automate démarré", "Aucun prix envoyé à WuBook pour l'instant."
    if not sending["ok"]:
        return "error", "Les prix ne partent plus vers WuBook", sending["reason"]
    done = sending["done"]
    return "ok" if now - done < late else "warning", f"Prix envoyés à WuBook {ago(done, now)}", ""


def update_answer(entries, asked, now=None):
    """(niveau, message) quand la mise à jour demandée à l'heure `asked` est finie. None tant qu'elle attend."""
    states = journal.job_states(entries)
    done = states.get("UPDATE_GO", {}).get("done")
    if done and done >= asked:
        # L'automate va au bout d'une demande même si une de ses étapes échoue.
        steps = [states[name] for name in ("find_price_today", "yield_revenue") if name in states]
        if any(not step["ok"] and step["failed"] >= asked for step in steps):
            return "error", "Mise à jour incomplète : la cause est dans la page Automate."
        return "ok", "Mise à jour terminée"
    if (now or datetime.now()) - asked > SILENCE:
        return "warning", "L'automate n'a pas répondu à la demande de mise à jour."
    return None


# --- Historique ---

A_YEAR = pd.Timedelta(days=364)  # un an plus tôt tombe le même jour de la semaine
FURTHEST = 90  # jours avant la nuit : plus tôt, les relevés sont trop rares pour être alignés


def periods(first, last):
    """{libellé: (première nuit, dernière nuit)} : les prochaines, puis chaque mois, du dernier au premier."""
    today = pd.Timestamp.now().normalize()
    choices = {f"{days} prochaines nuits": (today, today + pd.Timedelta(days=days - 1)) for days in (30, 90)}
    for month in reversed(pd.period_range(first, last, freq="M")):
        label = f"{FULL_MONTHS[month.month - 1].capitalize()} {month.year}"
        choices[label] = month.start_time, month.end_time.normalize()
    return choices


def _with_days(readings):
    """Ajoute `jour` (date du relevé) et `jour_j` (jours avant la nuit, 0 au plus)."""
    days = pd.to_datetime(readings["releve_le"]).dt.normalize()
    before_night = (days - pd.to_datetime(readings["nuit"])).dt.days
    # Relevé après la nuit, un prix reste le dernier connu pour elle.
    return readings.assign(jour=days, jour_j=before_night.clip(upper=0))


def _daily(readings, index, columns):
    """Dernier prix de chaque jour de relevé, en tableau. `jour_j` : -3 pour trois jours avant la nuit."""
    readings = _with_days(readings.dropna(subset="prix"))
    return readings.pivot_table(index=index, columns=columns, values="prix", aggfunc="last")


def evolution(readings, before_night=False):
    """Prix d'un hôtel, variation depuis le prix précédent, et masque des jours sans offre.

    Trois tableaux de mêmes lignes et colonnes : une ligne par nuit, une colonne par jour de relevé,
    vides sans relevé ce jour-là. Avec `before_night`, les jours se comptent par rapport à chaque nuit, de -90 à 0.
    """
    if readings.empty:
        empty = pd.DataFrame()
        return empty, empty, empty
    column = "jour_j" if before_night else "jour"
    last = _with_days(readings).drop_duplicates(["nuit", column], keep="last")
    prices = last.pivot(index="nuit", columns=column, values="prix").astype(float)
    seen = last.pivot(index="nuit", columns=column, values="releve_le").notna()
    no_offer = seen & prices.isna()
    changes = prices - prices.ffill(axis=1).shift(axis=1)
    if before_night:
        near = prices.columns[prices.columns >= -FURTHEST]
        prices, changes, no_offer = prices[near], changes[near], no_offer[near]
    return prices, changes, no_offer


def by_day(readings, my_readings=None):
    """Prix connus pour une nuit à la fin de chaque jour : une colonne par hôtel, sans les prix aberrants."""
    frames = [frame for frame in (readings, my_readings) if frame is not None and len(frame)]
    if not frames:
        return pd.DataFrame()
    prices = _daily(pd.concat(frames), "jour", "hotel")
    if prices.empty:
        return prices
    prices = prices.reindex(pd.date_range(prices.index[0], prices.index[-1])).ffill()
    return prices.mask(outliers(prices))


def last_prices(readings):
    """Dernier prix connu de chaque nuit, et sa date de relevé : colonnes prix et releve_le."""
    last = readings.dropna(subset="prix").drop_duplicates("nuit", keep="last")
    return last.set_index("nuit")[["prix", "releve_le"]].sort_index()


def reading_days(readings):
    """Nombre de jours où au moins un relevé a été enregistré."""
    return pd.to_datetime(readings["releve_le"]).dt.normalize().nunique()


def compare(readings, since=None):
    """Dernier relevé de chaque (nuit, hôtel) et son évolution depuis `since` (ou le premier relevé).

    `readings` a les colonnes de PrixHotel, triées du plus ancien au plus récent.
    Le départ est le dernier relevé avec un prix à `since` ou avant ; à défaut, le premier avec un prix
    après `since`. Un relevé sans offre n'est jamais un départ.
    """
    if readings.empty:
        return pd.DataFrame(columns=COMPARE_COLUMNS)
    last = readings.drop_duplicates(["nuit", "hotel"], keep="last")[["nuit", "hotel", "prix", "releve_le", "source"]]
    priced = readings.dropna(subset=["prix"])
    if priced.empty:
        return last.assign(
            prix=last["prix"].astype(float),
            before=float("nan"),
            before_at=pd.NaT,
            before_source=None,
            change=float("nan"),
        ).reset_index(drop=True)

    if since is None:
        start = priced.drop_duplicates(["nuit", "hotel"], keep="first")
    else:
        cutoff = pd.Timestamp(since)
        read_at = pd.to_datetime(priced["releve_le"])
        at_or_before = priced[read_at <= cutoff].drop_duplicates(["nuit", "hotel"], keep="last")
        after = priced[read_at > cutoff].drop_duplicates(["nuit", "hotel"], keep="first")
        start = pd.concat([at_or_before, after]).drop_duplicates(["nuit", "hotel"], keep="first")
    start = start[["nuit", "hotel", "prix", "releve_le", "source"]].rename(
        columns={"prix": "before", "releve_le": "before_at", "source": "before_source"}
    )
    result = last.merge(start, on=["nuit", "hotel"], how="left")
    result["prix"] = result["prix"].astype(float)
    result["before"] = result["before"].astype(float)
    result["change"] = result["prix"] - result["before"]
    return result[COMPARE_COLUMNS]


def calculated_prices(snapshot, adults, readings):
    """{nuit: prix ou None} pour les nuits de `snapshot.nights`.

    Pour 2 adultes : exactement ce que WuBook recevra. Pour 1, 3 ou 4 adultes : `{}` si la stratégie
    Prévision est appliquée (elle ne calcule que pour 2 adultes) ; sinon même formule V1 sur les
    relevés publics des concurrents pour ce nombre d'adultes, les nuits sans aucun concurrent relevé
    étant absentes. None signifie que la règle garde le prix en place.
    """
    if snapshot.nights.empty:
        return {}
    if adults == 2:
        return {night: snapshot.price_with_rule(night, rule) for night, rule in snapshot.nights["rule"].items()}
    if snapshot.strategy == "prevision":
        return {}
    if readings is None or readings.empty:
        return {}
    comp_names = competitors()
    sub = readings[readings["hotel"].isin(comp_names)]
    if "source" in sub:
        sub = sub[~sub["source"].isin(MY_SOURCES)]
    if "adulte" in sub:
        sub = sub[sub["adulte"] == adults]
    if sub.empty:
        return {}
    seen = set(pd.to_datetime(sub["nuit"]))
    market = price.prix_concurrents(sub, snapshot.nights.index)
    return {
        night: snapshot.price_with_rule(night, rule, market.loc[night])
        for night, rule in snapshot.nights["rule"].items()
        if night in seen
    }


def last_events(my_nights):
    """{nuit: événement}, d'après la dernière ligne d'EtatNuit enregistrée pour chaque nuit."""
    last = my_nights.drop_duplicates("nuit", keep="last").dropna(subset="evenement")
    return dict(zip(last["nuit"], last["evenement"]))


def read_strategies():
    """Dernier calcul des stratégies, joint au prix envoyé et aux concurrents de l'instantané."""
    current = read_settings()
    raw = history.last_strategies()
    if raw.empty:
        return {
            "applied": current.strategie,
            "shown": current.shown_strategies,
            "computed_at": None,
            "nights": pd.DataFrame(),
        }
    snapshot = read_snapshot()
    index = pd.DatetimeIndex(sorted(raw["nuit"].unique()))
    snap = snapshot.nights.reindex(index)
    table = pd.DataFrame({
        "sent": snap["price"].astype(float),
        "low": snap["low"].astype(float),
        "median": snap["median"].astype(float),
        "high": snap["high"].astype(float),
        "event": snap["event"].fillna(""),
    }, index=index)
    for key in STRATEGIES:
        part = raw[raw["strategie"] == key].drop_duplicates("nuit", keep="last").set_index("nuit")
        table[f"price_{key}"] = part["prix"].reindex(index).astype(float)
        table[f"reason_{key}"] = part["raison"].reindex(index).fillna("")
    return {
        "applied": current.strategie,
        "shown": current.shown_strategies,
        "computed_at": raw["calcule_le"].iloc[0],
        "nights": table,
    }
