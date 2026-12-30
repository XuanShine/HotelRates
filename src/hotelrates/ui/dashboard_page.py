"""Page Dashboard (accueil) : vue par nombre de personnes avec mes prix, règles et concurrents."""
from datetime import timedelta

import pandas as pd
from nicegui import app, run, ui

from .. import history
from ..database import my_hotel, read_hotels, read_rooms, read_settings
from ..models import ADULTS
from . import data, theme
from .formats import MISSING, euros, number, percent, plural, short_day
from .prices_page import SOURCES, NightDialog

OLD = timedelta(days=7)  # au-delà, le relevé est affiché en gris
TOGGLE_PROPS = "no-caps dense unelevated toggle-color=primary color=white text-color=info padding='4px 10px'"
MINE_STYLE = {"style": "background: #e4eef1", "headerStyle": "background: #e4eef1; color: #1f4e5f"}

MINE_HEADER = """
<q-th :props="props">
    <div class="text-[10px] font-normal leading-tight opacity-80">Mon hôtel</div>
    <div class="leading-tight">{{ props.col.short_label }}</div>
</q-th>"""
NIGHT_CELL = """
<q-td :props="props" class="cursor-pointer">
    <div :class="props.row.weekend ? 'font-semibold' : ''">{{ props.row.night_text }}</div>
    <div v-if="props.row.event" class="text-xs muted max-w-[140px] truncate">{{ props.row.event }}</div>
</q-td>"""
OCCUPANCY_CELL = """
<q-td :props="props" class="cursor-pointer">
    <template v-if="props.value">
        <div class="leading-tight">{{ props.value.text }}</div>
        <div v-if="props.value.sub" class="text-xs muted leading-tight">{{ props.value.sub }}</div>
    </template>
</q-td>"""
PRICE_CELL = """
<q-td :props="props" class="cursor-pointer">
    <span v-if="props.value" class="inline-flex items-center justify-end whitespace-nowrap" :title="props.value.tip">
        <span :class="props.value.old ? 'muted' : (props.value.bold ? 'font-semibold' : '')">{{ props.value.text }}</span>
        <span class="delta" :class="props.value.delta ? props.value.delta.way : ''">
            <template v-if="props.value.delta">
                <q-icon :name="props.value.delta.icon" size="16px"></q-icon>{{ props.value.delta.text }}
            </template>
        </span>
    </span>
</q-td>"""
CALCULATED_CELL = """
<q-td :props="props" class="cursor-pointer">
    <span v-if="props.value" :title="props.value.tip">{{ props.value.text }}</span>
</q-td>"""
MAJ_CELL = """
<q-td :props="props" class="cursor-pointer">
    <span v-if="props.value" class="inline-flex items-center gap-1 whitespace-nowrap" :class="props.value.set ? '' : 'muted'">
        <span>{{ props.value.text }}</span>
        <q-icon v-if="props.value.editable" name="edit" size="14px" class="opacity-70"></q-icon>
    </span>
</q-td>"""


def page():
    with theme.frame("/", wide=True):
        DashboardView()


class DashboardView:
    def __init__(self):
        self.name = my_hotel().name
        self.snapshot = None
        self.snapshot_error = None
        self.history_error = None
        self.public_readings = pd.DataFrame()
        self.my_readings = pd.DataFrame()
        self.booking_readings = pd.DataFrame()
        self.hotels = []
        self.rooms = []
        current = read_settings()
        self.days = current.jours_suivis
        self.minutes = current.minutes_adultes
        self.today = pd.Timestamp.now().normalize()
        self._history_seq = 0

        saved = app.storage.user.get("dashboard")
        saved = saved if isinstance(saved, dict) else {}
        saved_adults = saved.get("adults") if saved.get("adults") in ADULTS else 1
        saved_since = saved.get("since") if saved.get("since") in data.PERIODS else "1s"
        saved_hotels = saved.get("hotels") if saved.get("hotels") in ("competitors", "all") else "competitors"

        self.messages = ui.column().classes("w-full gap-2")
        self.messages.visible = False

        with ui.column().classes("w-full gap-0"):
            with ui.row().classes("w-full items-end justify-between gap-x-4 gap-y-2"):
                with ui.tabs(value=saved_adults, on_change=self._adults_changed) \
                        .classes("folder-tabs") \
                        .props("no-caps dense inline-label indicator-color=transparent active-color=primary") \
                        .mark("adults") as self.adults:
                    for count in ADULTS:
                        ui.tab(count, label=_people(count))

                with ui.row().classes("items-end gap-x-4 gap-y-2 pb-2"):
                    with ui.column().classes("gap-1"):
                        ui.label("Hôtels").classes("muted text-xs")
                        self.hotels_filter = ui.toggle(
                            {"competitors": "Concurrents", "all": "Tous les hôtels suivis"},
                            value=saved_hotels,
                            on_change=self._filter_changed,
                        ).props(TOGGLE_PROPS).classes("border border-slate-200").mark("hotels")
                    with ui.column().classes("gap-1"):
                        ui.label("Période d'évolution").classes("muted text-xs")
                        self.since = ui.toggle(
                            list(data.PERIODS),
                            value=saved_since,
                            on_change=self._filter_changed,
                        ).props(TOGGLE_PROPS).classes("border border-slate-200").mark("since")

            with ui.column().classes("folder gap-2"):
                self.spinner = ui.spinner(size="lg").classes("mx-auto my-16")
                with ui.column().classes("w-full gap-2") as self.content:
                    self.hints = ui.column().classes("w-full gap-1")
                    self.table = ui.table(columns=[], rows=[], row_key="night", pagination=31)
                    self.table.props("dense flat rows-per-page-options=[31,62,0]").classes("w-full first-column-fixed")
                    for column in ("occupancy", "current", "booking", "calculated", "maj"):
                        self.table.add_slot(f"header-cell-{column}", MINE_HEADER)
                    self.table.add_slot("body-cell", PRICE_CELL)
                    self.table.add_slot("body-cell-night", NIGHT_CELL)
                    self.table.add_slot("body-cell-occupancy", OCCUPANCY_CELL)
                    self.table.add_slot("body-cell-calculated", CALCULATED_CELL)
                    self.table.add_slot("body-cell-maj", MAJ_CELL)
                    self.table.on(
                        "rowClick",
                        lambda event: self.open_night(pd.Timestamp(event.args[1]["night"])),
                        [[], ["night"], None],
                    )
                    self.footnote = ui.label().classes("muted text-xs")
                self.content.visible = False

        self.night = NightDialog(self)
        ui.timer(data.CACHE_SECONDS, self.load)

    def _save_state(self):
        app.storage.user["dashboard"] = {
            "adults": self.adults.value,
            "since": self.since.value,
            "hotels": self.hotels_filter.value,
        }

    async def _adults_changed(self):
        self._save_state()
        await self._load_history()

    def _filter_changed(self):
        self._save_state()
        self.show()

    async def load(self):
        current = await run.io_bound(read_settings)
        self.days, self.minutes = current.jours_suivis, current.minutes_adultes
        self.today = pd.Timestamp.now().normalize()
        self.hotels = await run.io_bound(read_hotels)
        self.rooms = await run.io_bound(read_rooms)

        self.snapshot_error = None
        try:
            self.snapshot = await run.io_bound(data.read_snapshot)
        except Exception as error:
            self.snapshot_error = error

        await self._load_history()

    async def _load_history(self):
        adults = self.adults.value
        seq = self._history_seq = self._history_seq + 1
        last = self.today + pd.Timedelta(days=self.days - 1)
        history_error = None
        try:
            public = await run.io_bound(history.public_prices, self.today, last, adults=adults)
            mine = await run.io_bound(history.my_current_prices, self.today, last, adults=adults)
            booking = await run.io_bound(history.my_booking_prices, self.today, last, adults=adults)
        except Exception as error:
            history_error = error
            public, mine, booking = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
        if seq != self._history_seq or adults != self.adults.value:
            return
        self.public_readings = public
        self.my_readings = mine
        self.booking_readings = booking
        self.history_error = history_error
        self.spinner.visible = False
        self.content.visible = True
        self.show()

    def show(self):
        if self.spinner.visible:
            return
        self._show_messages()
        adults = self.adults.value
        people = _people(adults)
        has_room = any(room.synchro_adulte == adults for room in self.rooms)

        self.hints.clear()
        with self.hints:
            if not has_room:
                with ui.row().classes("items-center gap-1 muted text-xs"):
                    ui.label(f"Prix actuel WuBook : aucun type de chambre n'est choisi pour {people}.")
                    ui.link("Choisir dans Synchro WuBook", "/parametres/wubook").classes("text-primary")
            if self.history_error is None and self.booking_readings.empty:
                with ui.row().classes("items-center gap-1 muted text-xs"):
                    ui.label(f"Prix Booking : pas encore relevé pour {people}.")
                    ui.link("Récupérer les prix", "/recuperer").classes("text-primary")
            if self.history_error is None and self.public_readings.empty:
                message = f"Aucun prix relevé pour {people} pour l'instant."
                if adults != 2:
                    message += f" L'automate relève une nuit toutes les {self.minutes} minutes, en commençant par ce soir."
                ui.label(message).classes("muted text-xs")

        now = pd.Timestamp.now()
        delta = data.PERIODS[self.since.value]
        cutoff = None if delta is None else now - delta
        public_cmp = data.compare(self.public_readings, since=cutoff)
        my_cmp = data.compare(self.my_readings, since=cutoff) if has_room else pd.DataFrame(columns=data.COMPARE_COLUMNS)
        booking_cmp = data.compare(self.booking_readings, since=cutoff)
        public_by_key = {(row["nuit"], row["hotel"]): row for row in public_cmp.to_dict("records")}
        mine_short = my_hotel().short
        my_by_night = {row["nuit"]: row for row in my_cmp.to_dict("records") if row["hotel"] == mine_short}
        booking_by_night = {row["nuit"]: row for row in booking_cmp.to_dict("records") if row["hotel"] == mine_short}
        calculated = data.calculated_prices(self.snapshot, adults, self.public_readings) if self.snapshot is not None else {}

        shown_hotels = [hotel for hotel in self.hotels if hotel.concurrent]
        if self.hotels_filter.value == "all":
            shown_hotels += [hotel for hotel in self.hotels if not hotel.mon_hotel and not hotel.concurrent]

        columns = [
            {"name": "night", "label": "Date", "field": "night", "align": "left"},
            {"name": "occupancy", "label": "Mon hôtel / Occupation", "short_label": "Occupation",
             "field": "occupancy", "align": "right"} | MINE_STYLE,
            {"name": "current", "label": "Mon hôtel / Prix actuel WuBook", "short_label": "Prix actuel WuBook",
             "field": "current", "align": "right"} | MINE_STYLE,
            {"name": "booking", "label": "Mon hôtel / Prix Booking", "short_label": "Prix Booking",
             "field": "booking", "align": "right"} | MINE_STYLE,
            {"name": "calculated", "label": "Mon hôtel / Prix calculé", "short_label": "Prix calculé",
             "field": "calculated", "align": "right"} | MINE_STYLE,
            {"name": "maj", "label": "Mon hôtel / MAJ", "short_label": "MAJ",
             "field": "maj", "align": "left"} | MINE_STYLE,
            *[
                {"name": f"hotel_{hotel.id}", "label": hotel.short, "field": f"hotel_{hotel.id}", "align": "right"}
                for hotel in shown_hotels
            ],
        ]

        rows = []
        snapshot_nights = self.snapshot.nights if self.snapshot is not None else None
        for night in pd.date_range(self.today, periods=self.days):
            snapshot_row = snapshot_nights.loc[night] if snapshot_nights is not None and night in snapshot_nights.index else None
            booking_reading = booking_by_night.get(night)
            row = {
                "night": f"{night:%Y-%m-%d}",
                "night_text": short_day(night, year=False),
                "weekend": night.weekday() in (4, 5),
                "event": "" if snapshot_row is None else snapshot_row["event"],
                "occupancy": _occupancy_cell(snapshot_row),
                "current": _my_price_cell(my_by_night.get(night)),
                "booking": _competitor_cell(booking_reading, now, decimals=2) if booking_reading is not None else None,
                "calculated": _calculated_cell(calculated, night),
                "maj": _maj_cell(snapshot_row),
            }
            for hotel in shown_hotels:
                reading = public_by_key.get((night, hotel.short))
                row[f"hotel_{hotel.id}"] = _competitor_cell(reading, now) if reading is not None else None
            rows.append(row)

        self.table.pagination_controls = len(rows) > 31
        self.table.columns = columns
        self.table.update_rows(rows)
        self.footnote.text = _footnote(self.since.value)

    def _show_messages(self):
        self.messages.clear()
        self.messages.visible = bool(self.snapshot_error or self.history_error)
        with self.messages:
            if self.snapshot_error is not None:
                theme.notice(
                    "error",
                    "Base de données illisible",
                    f"{data.explain(self.snapshot_error)}. Nouvel essai dans une minute.",
                )
            if self.history_error is not None:
                theme.notice("error", "Historique illisible", data.explain(self.history_error))

    async def open_night(self, night):
        note = "" if self.adults.value == 2 else "prix pour 2 adultes"
        await self.night.open(night, note=note)


def _people(count):
    return f"{count} personne{'s' if count > 1 else ''}"


def _delta(change):
    if pd.isna(change):
        return None
    rounded = round(float(change))
    if not rounded:
        return None
    return {
        "way": "up" if rounded > 0 else "down",
        "icon": "keyboard_arrow_up" if rounded > 0 else "keyboard_arrow_down",
        "text": number(rounded, 0, signed=True),
    }


def _occupancy_cell(snapshot_row):
    if snapshot_row is None or pd.isna(snapshot_row["occupancy"]):
        return {"text": MISSING, "sub": ""}
    return {"text": percent(snapshot_row["occupancy"]), "sub": plural(snapshot_row["free"], "libre")}


def _my_price_cell(reading):
    if reading is None or pd.isna(reading["prix"]):
        return {"text": MISSING, "tip": "", "old": False, "bold": False, "delta": None}
    read_at = reading["releve_le"]
    return {
        "text": euros(reading["prix"], 2),
        "tip": f"Dans WuBook depuis le {read_at:%d/%m à %H:%M}",
        "old": False,
        "bold": True,
        "delta": _delta(reading["change"]),
    }


def _calculated_cell(calculated, night):
    if night not in calculated:
        return {"text": MISSING, "tip": ""}
    value = calculated[night]
    if value is None:
        return {"text": MISSING, "tip": "Prix gardé"}
    return {"text": euros(value, 2), "tip": ""}


def _maj_cell(snapshot_row):
    if snapshot_row is None:
        return {"text": MISSING, "set": False, "editable": False}
    rule = snapshot_row["rule"]
    return {"text": data.rule_label(rule), "set": bool(rule), "editable": True}


def _competitor_cell(reading, now, decimals=0):
    read_at = reading["releve_le"]
    old = bool(now - read_at > OLD)
    if pd.isna(reading["prix"]):
        return {"text": MISSING, "tip": f"Aucune offre le {read_at:%d/%m à %H:%M}", "old": old, "bold": False, "delta": None}
    source = SOURCES.get(reading["source"], reading["source"])
    tip = f"{euros(reading['prix'], decimals)} le {read_at:%d/%m à %H:%M}, {source}"
    if pd.notna(reading["before"]) and reading["before_at"] != read_at:
        before_source = SOURCES.get(reading["before_source"], reading["before_source"])
        tip += f". Avant : {euros(reading['before'], decimals)} le {reading['before_at']:%d/%m à %H:%M}, {before_source}"
    return {
        "text": euros(reading["prix"], decimals),
        "tip": tip,
        "old": old,
        "bold": False,
        "delta": _delta(reading["change"]),
    }


def _footnote(period_key):
    if period_key == "Tous":
        start = "écart avec le premier relevé"
    else:
        start = f"écart avec le prix connu il y a {data.PERIOD_LABELS[period_key]}, ou avec le premier relevé s'il est plus récent"
    return f"Flèche : {start}. – : aucune offre, ou prix inconnu. Case vide : pas encore relevé. En gris : relevé il y a plus de 7 jours."
