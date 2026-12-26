"""Page Historique : l'évolution des prix d'un hôtel, et la comparaison avec l'année précédente."""
from datetime import datetime

import pandas as pd
from nicegui import run, ui

from .. import history
from ..database import competitors, my_hotel
from ..limits import MAX_COMPETITOR_PRICE
from ..models import ADULTS, WUBOOK
from . import charts, data, theme
from .formats import MISSING, NBSP, cents, euros, full_day, number, short_day

DAYS = 14  # jours de relevé affichés à la fois
EARLY = 14  # un prix relevé plus de jours avant la nuit a pu changer ensuite
CELL = """
<q-td :props="props" class="cursor-pointer">
    <span v-if="props.value" :class="'reading ' + props.value.way" :title="props.value.tip">
        <q-icon v-if="props.value.way" :name="'arrow_drop_' + props.value.way" size="16px"></q-icon>{{ props.value.text }}
    </span>
</q-td>"""
NIGHT = """
<q-td :props="props" class="cursor-pointer">
    <div :class="props.row.weekend ? 'font-semibold' : ''">{{ props.value }}</div>
    <div v-if="props.row.event" class="text-xs muted max-w-[90px] sm:max-w-[180px] truncate">{{ props.row.event }}</div>
</q-td>"""


async def page():
    with theme.frame("/historique"):
        recorded = await run.io_bound(history.summary)
        if recorded["count"]:
            await HistoryView(recorded).load()
        else:
            ui.label("Historique des prix").classes("text-xl font-semibold")
            theme.notice("unknown", "Aucun prix enregistré pour l'instant",
                         "L'automate ajoute ici chaque prix qu'il relève. Le premier apparaîtra dans les minutes qui suivent son démarrage.")


class HistoryView:
    def __init__(self, recorded):
        self.recorded = recorded
        self.mine = my_hotel().short
        self.periods = data.periods(recorded["first"], recorded["last"])
        # Les concurrents d'abord, puis les hôtels hors calcul, puis mes prix (envoyé et public).
        hotels = sorted(recorded["hotels"], key=[*competitors(), *recorded["hotels"]].index)
        self.hotel_labels = {hotel: hotel for hotel in hotels} | {
            WUBOOK: f"{self.mine} (prix envoyé à WuBook)",
            self.mine: f"{self.mine} (prix public)",
        }
        adult_labels = {count: f"{count} adulte{'s' if count > 1 else ''}" for count in ADULTS}
        with ui.row().classes("w-full items-center gap-x-4 gap-y-2"):
            ui.label("Historique des prix").classes("text-xl font-semibold")
            ui.label(f"{number(recorded['count'])} relevé{'s' if recorded['count'] > 1 else ''} depuis le {recorded['since']:%d/%m/%Y}, "
                     f"{number(recorded['size'] / 1e6, 1)}{NBSP}Mo").classes("muted")
            ui.space()
            with ui.dropdown_button("Exporter", icon="download", auto_close=True).props("outline dense no-caps").classes("px-2"):
                ui.item("Concurrents, période affichée (CSV)", on_click=lambda: self.export(*self.bounds))
                ui.item("Concurrents, tout l'historique (CSV)", on_click=lambda: self.export()).mark("export-all")
                ui.item("Base complète (SQLite)", on_click=self.backup).mark("backup")
                ui.separator()
                ui.item("Documentation de l'API", on_click=lambda: ui.navigate.to("/api/docs", new_tab=True)).mark("api-docs")
        with ui.row().classes("w-full gap-3"):
            self.hotel = ui.select(
                self.hotel_labels, label="Hôtel", value=next(iter(self.hotel_labels)), on_change=self._hotel_changed,
            ).mark("hotel")
            self.period = ui.select(
                list(self.periods), label="Nuits", value=next(iter(self.periods)), on_change=self.load,
            ).mark("period")
            self.adults = ui.select(adult_labels, label="Adultes", value=2, on_change=self.load).mark("adults")
            self.hotel.props("outlined dense").classes("bg-white w-64 max-sm:w-full")
            self.period.props("outlined dense").classes("bg-white w-56 max-sm:w-full")
            self.adults.props("outlined dense").classes("bg-white w-36 max-sm:w-full")
            self.adults.set_enabled(self.hotel.value != WUBOOK)
        self.content = ui.column().classes("w-full gap-4")
        self.dialog = ui.dialog()

    @property
    def bounds(self):
        return self.periods[self.period.value]

    @property
    def chosen_label(self):
        label = self.hotel_labels[self.hotel.value]
        return f"{label}, {self.adults.value} adulte{'s' if self.adults.value > 1 else ''}"

    async def _hotel_changed(self):
        sent = self.hotel.value == WUBOOK
        self.adults.set_enabled(not sent)
        if sent and self.adults.value != 2:
            self.adults.set_value(2)
            return
        await self.load()

    def _read(self, first, last):
        if self.hotel.value == WUBOOK:
            return history.my_prices(first, last)
        return history.public_prices(first, last, self.hotel.value, self.adults.value)

    async def load(self):
        chosen = self.hotel.value, self.period.value, self.adults.value
        first, last = self.bounds
        readings = await run.io_bound(self._read, first, last)
        a_year_before = await run.io_bound(self._read, first - data.A_YEAR, last - data.A_YEAR)
        nights_state = await run.io_bound(history.my_nights, first - data.A_YEAR, last)
        if chosen != (self.hotel.value, self.period.value, self.adults.value):
            return  # un autre choix est arrivé pendant la lecture, il a son propre chargement
        events, before = data.last_events(nights_state), data.last_prices(a_year_before)
        self.past = last < pd.Timestamp.now().normalize()
        # Sur une période passée (« Dernier prix »), on garde le dernier prix connu ; sinon, le dernier relevé tel quel.
        now = data.last_prices(readings) if self.past else readings.drop_duplicates("nuit", keep="last").set_index("nuit")[["prix", "releve_le"]]

        self.nights = pd.DataFrame(index=pd.date_range(first, last))
        self.nights["current"], self.nights["current_at"] = now["prix"], now["releve_le"]
        self.nights["current_no_offer"] = False if self.past else (self.nights["current"].isna() & self.nights["current_at"].notna())
        self.nights["event"] = [events.get(night, "") for night in self.nights.index]
        self.nights["night_before"] = self.nights.index - data.A_YEAR
        self.nights["before"] = self.nights["night_before"].map(before["prix"])
        self.nights["before_at"] = pd.to_datetime(self.nights["night_before"].map(before["releve_le"]))
        self.nights["event_before"] = [events.get(night, "") for night in self.nights["night_before"]]
        self.has_readings = not readings.empty
        # Pour des nuits passées, les mêmes dates de relevé ne disent rien : on compte les jours avant chaque nuit.
        self.aligned = self.past and data.reading_days(readings) > DAYS
        self.prices, self.changes, self.no_offer = data.evolution(readings, before_night=self.aligned)
        self.newest = len(self.prices.columns)  # position du dernier jour affiché

        self.content.clear()
        with self.content:
            with ui.column().classes("card gap-2"):
                self._show_evolution()
            with ui.column().classes("card gap-2"):
                self._show_years()

    # --- Évolution au fil des relevés ---

    def _show_evolution(self):
        with ui.row().classes("w-full items-center gap-x-4 gap-y-1"):
            ui.label(f"{self.chosen_label} : prix de chaque nuit au fil des relevés").classes("font-semibold")
            ui.space()
            if len(self.prices.columns) > DAYS:
                with ui.row().classes("items-center gap-1 no-wrap"):
                    self.older = ui.button(icon="chevron_left", on_click=lambda: self.turn(-DAYS))
                    self.dates = ui.label().classes("tabular-nums")
                    self.newer = ui.button(icon="chevron_right", on_click=lambda: self.turn(DAYS))
                    self.older.props('flat round dense color=info aria-label="Relevés plus anciens"')
                    self.newer.props('flat round dense color=info aria-label="Relevés plus récents"')
        if not self.has_readings:
            ui.label("Aucun prix relevé pour cet hôtel sur cette période.").classes("muted")
            return
        with ui.row().classes("gap-x-4 gap-y-1 items-center muted text-xs"):
            for way, text in (("down", "en baisse"), ("up", "en hausse")):
                with ui.element("span").classes(f"reading {way}"):
                    ui.icon(f"arrow_drop_{way}", size="16px")
                    ui.label(text).classes("inline")
            ui.label("depuis le relevé précédent. Prix en euros. "
                     + ("J−3 : trois jours avant la nuit. " if self.aligned else "")
                     + "Cliquer sur une nuit pour comparer les hôtels.")
        self.table = ui.table(columns=[], rows=[], row_key="night", pagination=31, pagination_controls=len(self.nights) > 31)
        self.table.props("dense flat rows-per-page-options=[31,62,0]").classes("w-full first-column-fixed")
        self.table.add_slot("body-cell", CELL)
        self.table.add_slot("body-cell-night_text", NIGHT)
        self.table.on("rowClick", lambda event: self.open_night(pd.Timestamp(event.args[1]["night"])), [[], ["night"], None])
        self.turn(0)

    def turn(self, days):
        """Avance ou recule dans les jours de relevé."""
        total = len(self.prices.columns)
        self.newest = min(max(self.newest + days, min(DAYS, total)), total)
        shown = self.prices.columns[max(self.newest - DAYS, 0):self.newest]
        if total > DAYS:
            first, last = (_day_label(day, "%d/%m/%Y") for day in (shown[0], shown[-1]))
            self.dates.text = f"{first} à {last}" if self.aligned else f"{first} au {last}"
            self.older.set_enabled(shown[0] != self.prices.columns[0])
            self.newer.set_enabled(self.newest < total)

        columns = {"night_text": "Nuit", "current": "Dernier prix" if self.past else "Prix actuel"}
        if self.nights["before"].notna().any():
            columns["before"] = "Un an plus tôt"
        columns |= {str(day): _day_label(day, "%d/%m") for day in shown}
        self.table.columns = [
            {"name": name, "label": label, "field": name, "align": "left" if name == "night_text" else "right"}
            for name, label in columns.items()
        ]
        self.table.update_rows([self._row(night, shown) for night in self.nights.index])

    def _row(self, night, shown):
        about = self.nights.loc[night]
        row = {
            "night": f"{night:%Y-%m-%d}", "night_text": short_day(night, year=False),
            "weekend": night.weekday() in (4, 5), "event": about["event"],
            "current": _cell(about["current"], read_at=about["current_at"], no_offer=bool(about["current_no_offer"])),
            "before": _cell(about["before"], read_at=about["before_at"]),
        }
        if night in self.prices.index:
            row |= {
                str(day): _cell(self.prices.loc[night, day], self.changes.loc[night, day], no_offer=bool(self.no_offer.loc[night, day]))
                for day in shown
            }
        return row

    # --- Comparaison avec l'année précédente ---

    def _show_years(self):
        ui.label("Face à l'année précédente").classes("font-semibold")
        nights = self.nights.copy()
        count = nights["before"].count()
        if not count:
            start = self.recorded["first"] + data.A_YEAR
            ui.label("Aucun prix enregistré un an plus tôt pour ces nuits."
                     + (f" La comparaison commence avec la nuit du {start:%d/%m/%Y}." if start > nights.index[-1] else "")).classes("muted")
            return
        early = ((nights["night_before"] - nights["before_at"]).dt.days > EARLY).sum()
        if early:
            ui.label(f"Un an plus tôt, {early} prix sur {count} datent de plus de {EARLY} jours avant la nuit : "
                     "ils ont pu changer ensuite.").classes("muted")
        theme.legend([("line", charts.MINE, self.chosen_label), ("line", charts.OTHERS, "Un an plus tôt, même jour de la semaine")])
        for name in ("current", "before"):  # un prix aberrant écraserait la courbe
            nights[name] = nights[name].where(nights[name] <= MAX_COMPETITOR_PRICE)
        ui.echart(charts.years(nights, self.chosen_label)).classes("w-full h-64")

    # --- Une nuit, tous les hôtels ---

    async def open_night(self, night):
        adults = self.adults.value
        if adults == 2 and self.hotel.value != self.mine:
            readings = await run.io_bound(history.competitor_prices, night, night)
            mine = await run.io_bound(history.my_prices, night, night)
            prices = data.by_day(readings, mine)
        else:
            readings = await run.io_bound(history.public_prices, night, night, adults=adults)
            prices = data.by_day(readings)
        rows = _first_and_last(prices, _no_offer_hotels(readings))
        highlighted = self.mine if self.hotel.value == WUBOOK else self.hotel.value
        subtitle = " · ".join(filter(None, [f"{adults} adulte{'s' if adults > 1 else ''}", self.nights.loc[night, "event"]]))
        self.dialog.clear()
        with self.dialog, ui.card().classes("w-full !max-w-[960px] p-0"), ui.column().classes("w-full gap-3 p-5"):
            theme.dialog_header(self.dialog, full_day(night).capitalize(), subtitle)
            evolution_chart(prices, highlighted)
            if rows:
                ui.table(rows=rows, columns=[
                    {"name": "hotel", "label": "Hôtel", "field": "hotel", "align": "left"},
                    {"name": "first", "label": "Premier prix", "field": "first"},
                    {"name": "last", "label": "Dernier prix", "field": "last"},
                    {"name": "change", "label": "Variation", "field": "change"},
                ], row_key="hotel").props("dense flat").classes("w-full")
        self.dialog.open()

    # --- Fichiers ---

    async def export(self, first=None, last=None):
        text = await run.io_bound(history.export_csv, first, last)
        dates = f"-{first:%Y-%m-%d}-{last:%Y-%m-%d}" if first else ""
        ui.download.content(text, f"prix-concurrents{dates}.csv", "text/csv")

    async def backup(self):
        ui.download.content(await run.io_bound(history.backup), f"hotelrates-{datetime.now():%Y-%m-%d}.db")


def _day_label(day, date_format):
    """Date d'un relevé, ou nombre de jours avant la nuit : J−3, J."""
    return f"{day:{date_format}}" if isinstance(day, pd.Timestamp) else f"J{number(day)}" if day else "J"


def _cell(value, change=0, read_at=None, no_offer=False):
    """Prix arrondi, avec sa couleur, ou « – » sans offre. L'infobulle donne le montant, la variation ou la date."""
    if no_offer:
        tip = f"Aucune offre le {read_at:%d/%m/%Y}" if pd.notna(read_at) else "Aucune offre"
        return {"text": MISSING, "way": "", "tip": tip}
    if pd.isna(value):
        return None
    way = "up" if change > 0 else "down" if change < 0 else ""
    tip = euros(value, cents(value))
    if way:
        tip += f", {euros(change, cents(change), signed=True)}"
    if pd.notna(read_at):
        tip += f" le {read_at:%d/%m/%Y}"
    return {"text": number(value), "way": way, "tip": tip}


def evolution_chart(prices, highlighted):
    """Prix de tous les hôtels pour une nuit, au fil des relevés. `prices` vient de data.by_day."""
    if len(prices) < 2:
        ui.label("La courbe apparaîtra après deux jours de relevés.").classes("muted")
    else:
        ui.echart(charts.evolution(prices, highlighted)).classes("w-full h-56")


def _no_offer_hotels(readings):
    """Hôtels dont le dernier relevé est sans offre."""
    if readings.empty:
        return set()
    last = readings.drop_duplicates("hotel", keep="last")
    return set(last.loc[last["prix"].isna(), "hotel"])


def _first_and_last(prices, no_offer=()):
    """Du moins cher au plus cher, chaque hôtel avec son premier et son dernier prix."""
    no_offer = set(no_offer)
    rows = []
    if len(prices):
        for hotel in prices.iloc[-1].sort_values().index:
            if hotel in no_offer:
                continue
            known = prices[hotel].dropna()
            if len(known):
                rows.append({
                    "hotel": hotel, "first": f"{euros(known.iloc[0])} le {known.index[0]:%d/%m/%Y}", "last": euros(known.iloc[-1]),
                    "change": euros(known.iloc[-1] - known.iloc[0], signed=True),
                })
    for hotel in sorted(no_offer):
        known = prices[hotel].dropna() if hotel in prices else pd.Series(dtype=float)
        first = f"{euros(known.iloc[0])} le {known.index[0]:%d/%m/%Y}" if len(known) else MISSING
        rows.append({"hotel": hotel, "first": first, "last": MISSING, "change": MISSING})
    return rows
