"""Ce que l'interface affiche et enregistre, sans rien qui dépende de NiceGUI.

Les prix et les règles viennent du Google Sheet, les relevés passés de history, l'état de
l'automate de journal. Dans le Sheet, l'interface n'écrit que les colonnes maj et Evenement, et la
case update_go. Les hôtels et les réglages, dans la base, sont dans settings.
"""
import json
import re
import threading
import time
from datetime import datetime, timedelta

import gspread
import pandas as pd
from loguru import logger

from .. import history, journal, price
from ..adapters import sheets
from ..database import followed, read_settings
from ..limits import outliers, price_bounds
from .formats import FULL_MONTHS, NBSP, ago, cents, euros, number

CACHE_SECONDS = 60  # une lecture du Sheet coûte 3 des 60 requêtes par minute permises par Google
OWN_COLUMNS = ("Evenement", "maj", "Dispo", "Libre", "Aroma", "ecart_TO")

_lock = threading.Lock()
_sheets = {}  # {clé du Sheet: (heure de lecture, Sheet)}


def read_sheet(sheet_key, fresh=False):
    """Feuille1, relue au plus une fois par minute quel que soit le nombre de pages ouvertes.

    Si Google ne répond pas, la dernière lecture est rendue : son heure est dans `read_at`.
    """
    with _lock:
        read_at, sheet = _sheets.get(sheet_key, (0, None))
        if sheet is None or fresh or time.monotonic() - read_at > CACHE_SECONDS:
            try:
                sheet = Sheet(sheets.load_df(sheet_key))
            except Exception as e:
                if sheet is None or fresh:
                    raise
                logger.warning(f"Sheet illisible, lecture de {sheet.read_at:%H:%M} gardée: {e}")
            else:
                _sheets[sheet_key] = (time.monotonic(), sheet)
        return sheet


def last_sheet(sheet_key):
    """Dernière lecture, sans appeler Google. None avant la première."""
    return _sheets.get(sheet_key, (0, None))[1]


def explain(error):
    """Message affichable pour un échec de lecture ou d'écriture."""
    if isinstance(error, sheets.UNREACHABLE):
        return "Google est injoignable"
    if isinstance(error, gspread.exceptions.APIError) and error.code == 429:
        return "Google limite le nombre de requêtes : réessayer dans une minute"
    if isinstance(error, (PermissionError, gspread.exceptions.SpreadsheetNotFound)):
        return "Le compte Google de l'automate n'a pas accès à ce Sheet"
    if "credentials are not configured" in str(error):
        return "Clé Google absente : définir GOOGLE_SHEET_PRIVATE_KEY dans le fichier .env"
    return str(error) if isinstance(error, NotSaved) else f"{type(error).__name__} : {error}"


# --- Règles de prix (colonne maj) ---

def parse_rule(maj):
    """(type, valeur) d'une cellule maj, selon price.prix_selon_maj."""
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
    """Contenu de la cellule maj. ValueError, avec un message à afficher, si la saisie est fausse."""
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

class Sheet:
    """Feuille1 lue à un instant, et ce que l'interface en déduit."""

    def __init__(self, df):
        self.read_at = datetime.now()
        self.today = pd.Timestamp.now().normalize()
        self.df = df
        self.lowest, self.highest = price_bounds()
        self.market = price.prix_concurrents(df)  # ce que voit le calcul des prix
        hotels = followed()
        self.competitors = df[[column for column in df if column in hotels]].apply(pd.to_numeric, errors="coerce")
        self.used = [hotel for hotel in self.competitors if hotel in self.market]
        self.ignored = outliers(self.competitors[self.used])
        self.nights = self._nights()

    def _nights(self):
        df = self.df[self.df.index >= self.today]
        prices = self.competitors[self.used].mask(self.ignored).loc[df.index]
        numbers = df.reindex(columns=["Aroma", "Libre", "Dispo"]).apply(pd.to_numeric, errors="coerce")
        texts = df.reindex(columns=["Evenement", "maj"])
        nights = pd.DataFrame({
            "sheet_price": numbers["Aroma"],
            "price": numbers["Aroma"].clip(self.lowest, self.highest),  # ce que reçoit WuBook
            "free": numbers["Libre"],
            "rooms": numbers["Dispo"],
            "median": prices.median(axis=1),
            "low": prices.min(axis=1),
            "high": prices.max(axis=1),
            "event": [history.cell_text(value) or "" for value in texts["Evenement"]],
            "rule": [history.cell_text(value) or "" for value in texts["maj"]],
        }, index=df.index)
        nights["occupancy"] = (1 - nights["free"] / nights["rooms"].where(nights["rooms"] > 0)) * 100
        booking = [
            price.evaluer_performance_booking((night - self.today).days, occupancy)
            for night, occupancy in nights["occupancy"].items()
        ]
        nights["target"] = [target for _, target, *_ in booking]
        nights["gap"] = [gap for *_, gap in booking]
        nights["pace"] = [
            None if pd.isna(gap) else status for status, *_, gap in booking
        ]
        nights["problems"] = [_problems(night, self.highest) for night in nights.itertuples()]
        return nights

    def price_with_rule(self, night, maj):
        """Prix que WuBook recevra pour cette nuit avec cette règle. None : prix laissé tel quel."""
        row = self.nights.loc[night]
        gap = price.calcul_ecart((night - self.today).days, row["free"], row["rooms"])
        value = price.prix_selon_maj(maj, gap, self.market.loc[night].tolist(), self.lowest)
        return None if pd.isna(value) else round(min(max(value, self.lowest), self.highest), 2)

    def night_prices(self, night, readings):
        """Prix de chaque concurrent pour une nuit, du moins cher au plus cher."""
        last = readings.drop_duplicates("hotel", keep="last").set_index("hotel")
        lines = []
        for hotel, value in self.competitors.loc[night].items():
            # Le Sheet a pu être modifié à la main depuis le dernier relevé.
            known = hotel in last.index and last.loc[hotel, "prix"] == value
            lines.append({
                "hotel": hotel,
                "price": None if pd.isna(value) else value,
                "read_at": last.loc[hotel, "releve_le"] if known else None,
                "source": last.loc[hotel, "source"] if known else None,
                "used": hotel in self.used,
                "ignored": hotel in self.used and bool(self.ignored.loc[night, hotel]),
            })
        return sorted(lines, key=lambda line: (line["price"] is None, line["price"] or 0))


def _problems(night, highest):
    """Ce qui mérite un coup d'œil sur une nuit de Sheet.nights."""
    kind, value = parse_rule(night.rule)
    found = []
    if kind == "unreadable":
        found.append("Règle illisible : le prix ne bouge plus")
    if pd.isna(night.occupancy):
        found.append("Chambres libres inconnues : le prix ne bouge plus")
    if pd.isna(night.price):
        found.append("Aucun prix")
    elif night.sheet_price > highest:
        found.append(f"{euros(night.sheet_price)} dans le Sheet, ramenés à {euros(highest)} pour WuBook")
    elif kind in ("follow", "percent"):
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
    """Le Sheet relu ne contient pas ce qui vient d'être écrit."""


def save_nights(sheet_key, nights, **columns):
    """Écrit des colonnes de Feuille1 pour ces nuits, puis relit le Sheet pour vérifier."""
    sheets.export_values(sheet_key, pd.DataFrame(columns, index=nights))
    sheet = read_sheet(sheet_key, fresh=True)
    for name, value in columns.items():
        found = sheet.df.reindex(index=nights, columns=[name])[name]
        wrong = [night for night in nights if history.cell_text(found[night]) != history.cell_text(value)]
        if wrong:
            raise NotSaved(f"{name} non enregistré pour : {sheets.describe_dates(wrong)}")
    return sheet


# --- État de l'automate ---

SILENCE = timedelta(minutes=30)  # sans réponse au-delà, avec des tâches toutes les 10 minutes


def current_status(sheet_key):
    return automation_status(journal.read_entries(), last_sheet(sheet_key))


def automation_status(entries, sheet=None, now=None):
    """(niveau, titre, détail). Niveaux : ok, warning, error, unknown."""
    now = now or datetime.now()
    settings = read_settings()
    # Trois tours manqués, en suivant la tâche la plus fréquente, puis le calcul des prix.
    often = min(settings.minutes_calcul, settings.minutes_releve, settings.minutes_prix_manquant)
    silence = max(SILENCE, timedelta(minutes=3 * often))
    late = max(2 * SILENCE, timedelta(minutes=3 * settings.minutes_calcul))
    if not entries:
        # Sans journal, il reste un indice : les nuits passées sont retirées chaque jour à 0 h 05.
        first = sheet.df.index.min() if sheet and len(sheet.df) else None
        if first is not None and first < sheet.today - pd.Timedelta(days=1):
            return "error", f"Automate arrêté depuis le {first:%d/%m/%Y}", "Les nuits passées sont encore dans le Sheet."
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


def _daily(readings, index, columns):
    """Dernier prix de chaque jour de relevé, en tableau. `jour_j` : -3 pour trois jours avant la nuit."""
    readings = readings.dropna(subset="prix")
    readings = readings.assign(jour=pd.to_datetime(readings["releve_le"]).dt.normalize())
    before_night = (readings["jour"] - pd.to_datetime(readings["nuit"])).dt.days
    # Repris du Sheet après la nuit, un prix reste le dernier connu pour elle.
    readings = readings.assign(jour_j=before_night.clip(upper=0))
    return readings.pivot_table(index=index, columns=columns, values="prix", aggfunc="last")


def evolution(readings, before_night=False):
    """Prix d'un hôtel, et variation de chacun depuis le relevé précédent.

    Deux tableaux : une ligne par nuit, une colonne par jour de relevé, vides sans relevé ce jour-là.
    Avec `before_night`, les jours se comptent par rapport à chaque nuit, de -90 à 0.
    """
    prices = _daily(readings, "nuit", "jour_j" if before_night else "jour")
    changes = prices - prices.ffill(axis=1).shift(axis=1)
    if before_night:
        near = prices.columns[prices.columns >= -FURTHEST]
        prices, changes = prices[near], changes[near]
    return prices, changes


def by_day(readings, my_readings):
    """Prix connus pour une nuit à la fin de chaque jour : une colonne par hôtel, sans les prix aberrants."""
    frames = [frame for frame in (readings, my_readings) if len(frame)]
    if not frames:
        return pd.DataFrame()
    prices = _daily(pd.concat(frames), "jour", "hotel")
    prices = prices.reindex(pd.date_range(prices.index[0], prices.index[-1])).ffill()
    return prices.mask(outliers(prices))


def last_prices(readings):
    """Dernier prix connu de chaque nuit, et sa date de relevé : colonnes prix et releve_le."""
    last = readings.dropna(subset="prix").drop_duplicates("nuit", keep="last")
    return last.set_index("nuit")[["prix", "releve_le"]].sort_index()


def reading_days(readings):
    """Nombre de jours où au moins un prix a été relevé."""
    return pd.to_datetime(readings["releve_le"]).dt.normalize().nunique()


def last_events(my_readings):
    """{nuit: événement}, d'après la dernière ligne enregistrée pour chaque nuit."""
    last = my_readings.drop_duplicates("nuit", keep="last").dropna(subset="evenement")
    return dict(zip(last["nuit"], last["evenement"]))
