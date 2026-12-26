"""Page Dashboard 3 : chaque nuit est une ligne de prix, le détail à droite."""
import pandas as pd
from nicegui import app, run, ui

from .. import history
from ..database import read_hotels, read_rooms, read_settings
from ..models import ADULTS
from . import data, strips, theme
from .formats import MISSING, euros, full_day, number, percent, plural, short_day
from .prices_page import NightDialog

TOGGLE_PROPS = "no-caps dense unelevated toggle-color=primary color=white text-color=info padding='4px 10px'"
NIGHTS_CHOICES = {"30": "30 nuits", "90": "90 nuits", "weekends": "Week-ends"}
HOTEL_CHOICES = {"competitors": "Concurrents", "all": "Tous les hôtels suivis"}
PEOPLE_CHOICES = {count: str(count) for count in ADULTS}

CSS = """
.strip-page { width: 100%; }
.strip-filters { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 12px 16px; }
.strip-main { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; width: 100%; align-items: start; }
.strip-legend { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center; }
.strip-legend-item { display: inline-flex; align-items: center; gap: 6px; color: #5b6b82; font-size: 12px; }
.strip-swatch-dot { width: 10px; height: 10px; border-radius: 50%; background: #7c8ba1; border: 2px solid #fff; box-shadow: 0 0 0 1px #7c8ba1; }
.strip-swatch-median { width: 0; height: 14px; border-left: 1px solid #5b6b82; }
.strip-swatch-mine { width: 4px; height: 16px; background: #1f4e5f; border-radius: 1px; }
.strip-swatch-calc { width: 9px; height: 9px; border: 2px solid #1f4e5f; transform: rotate(45deg); background: #fff; }
.strip-swatch-up { width: 16px; height: 2px; background: #276749; }
.strip-swatch-down { width: 16px; height: 2px; background: #c53030; }
.strip-week { margin-top: 12px; width: 100%; }
.strip-week-head { width: 100%; }
.strip-week-title { font-weight: 600; }
.strip-week-sum { color: #5b6b82; font-size: 12px; }
.strip-ticks-row { display: grid; grid-template-columns: 108px 92px minmax(0, 1fr) 24px 108px 88px 22px; gap: 6px; width: 100%; align-items: end; padding: 0 4px; box-sizing: border-box; }
.strip-col-head { font-size: 11px; color: #5b6b82; text-align: right; }
.strip-occ-head { text-align: left; }
.strip-mine-head { padding-right: 46px; }
.strip-ticks { position: relative; height: 16px; width: 100%; min-width: 0; overflow: visible; }
.strip-tick { position: absolute; transform: translateX(-50%); font-size: 11px; color: #5b6b82; white-space: nowrap; }
.strip-row { display: grid; grid-template-columns: 108px 92px minmax(0, 1fr) 24px 108px 88px 22px; gap: 6px;
             align-items: center; height: 44px; padding: 0 4px; border-radius: 6px; cursor: pointer; width: 100%; }
.strip-plot { width: 100%; min-width: 0; padding-right: 10px; box-sizing: border-box; }
.strip-row:hover { background: #f8fafc; }
.strip-row.strip-chosen { background: #e4eef1; }
.strip-date { min-width: 0; }
.strip-date-main { line-height: 1.15; }
.strip-date-event { font-size: 11px; color: #5b6b82; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 108px; }
.strip-occ { min-width: 0; width: 100%; }
.strip-occ-bar { position: relative; height: 6px; width: 100%; background: #e8ecf1; border-radius: 3px; }
.strip-occ-fill { height: 6px; background: #7c8ba1; border-radius: 3px; }
.strip-occ-target { position: absolute; top: -2px; width: 2px; height: 10px; background: #c08a3e; }
.strip-occ-free { font-size: 11px; color: #5b6b82; }
.strip-line { position: relative; height: 36px; width: 100%; overflow: visible; }
.strip-grid { position: absolute; top: 0; bottom: 0; width: 1px; background: #e8ecf1; }
.strip-band { position: absolute; top: 14px; height: 8px; background: rgba(124, 139, 161, 0.16); border-radius: 4px; }
.strip-median { position: absolute; top: 4px; bottom: 4px; width: 1px; background: #5b6b82; transform: translateX(-50%); }
.strip-trail { position: absolute; height: 2px; transform: translateY(-50%); }
.strip-trail-up { background: #276749; }
.strip-trail-down { background: #c53030; }
.strip-hit { position: absolute; width: 20px; height: 20px; transform: translate(-50%, -50%); display: flex;
             align-items: center; justify-content: center; }
.strip-dot { display: block; border-radius: 50%; border: 2px solid #fff; box-sizing: border-box; }
.strip-dot-old { opacity: 0.45; }
.strip-dot-hi { border-color: #c08a3e; }
.strip-dot-wide { border-radius: 8px; }
.strip-hi-price { position: absolute; left: 50%; bottom: 16px; transform: translateX(-50%); font-size: 10px; color: #c08a3e;
                  white-space: nowrap; background: rgba(255,255,255,0.88); padding: 0 2px; z-index: 6; }
.strip-hi-left { left: 0; transform: none; }
.strip-hi-right { left: auto; right: 0; transform: none; }
.strip-edge { position: absolute; right: 2px; top: 0; left: auto; font-size: 10px; color: #5b6b82; white-space: nowrap;
              background: rgba(255,255,255,0.9); padding: 0 2px; transform: none; z-index: 7; }
.strip-edge-low { top: auto; bottom: 0; }
.strip-mine { position: absolute; top: 2px; bottom: 2px; width: 4px; background: #1f4e5f; transform: translateX(-50%); z-index: 3; }
.strip-calc { position: absolute; top: 50%; width: 10px; height: 10px; border: 2px solid #1f4e5f; background: #fff;
              transform: translate(-50%, -50%) rotate(45deg); z-index: 4; }
.strip-calc-over { z-index: 5; }
.strip-nooffer { font-size: 10px; color: #5b6b82; text-align: right; width: 24px; }
.strip-empty { position: absolute; right: 4px; top: 11px; font-size: 11px; color: #5b6b82; }
.strip-price { text-align: right; font-variant-numeric: tabular-nums; align-items: flex-end; width: 100%; }
.strip-price-main { font-weight: 600; }
.strip-mine-line { display: flex; justify-content: flex-end; align-items: center; white-space: nowrap; }
.strip-delta { display: inline-block; width: 42px; margin-left: 4px; font-size: 12px; white-space: nowrap; text-align: left; }
.strip-delta.up { color: #276749; }
.strip-delta.down { color: #c53030; }
.strip-calc-col { text-align: right; }
.strip-nav .q-btn { padding: 8px 12px; }
.strip-panel { background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; }
.strip-panel-close { display: none; }
.strip-figures { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.strip-table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
.strip-table th, .strip-table td { padding: 4px 4px; text-align: right; font-size: 12px; white-space: nowrap; }
.strip-table th:first-child, .strip-table td:first-child { text-align: left; }
.strip-table th { color: #5b6b82; font-weight: 600; cursor: pointer; }
.strip-table .strip-col-on { background: #e4eef1; }
.strip-table .strip-mine-row { background: #e4eef1; }
.strip-table td.strip-hotel { cursor: pointer; }
.strip-change.up { color: #276749; font-size: 11px; }
.strip-change.down { color: #c53030; font-size: 11px; }
.strip-nav { display: flex; gap: 8px; }
@media (min-width: 1024px) {
  .strip-main { grid-template-columns: minmax(0, 1fr) 380px; }
  .strip-panel { position: sticky; top: 16px; max-height: calc(100vh - 32px); overflow: auto; }
}
@media (max-width: 1023px) {
  .strip-ticks-row { grid-template-columns: minmax(0, 1fr); }
  .strip-ticks-row > *:not(.strip-ticks) { display: none; }
  .strip-ticks { grid-column: 1; }
  .strip-tick { display: none; }
  .strip-tick.strip-tick-phone { display: block; }
  .strip-row { grid-template-columns: minmax(0, 1fr) auto 24px; grid-template-areas:
               "date mine nooffer" "plot plot nooffer";
               height: auto; min-height: 68px; padding: 6px 4px; align-items: center; }
  .strip-date { grid-area: date; }
  .strip-price { grid-area: mine; }
  .strip-plot { grid-area: plot; }
  .strip-nooffer { grid-area: nooffer; }
  .strip-occ, .strip-calc-col, .strip-rule { display: none; }
  .strip-date-main { white-space: nowrap; }
  .strip-date-event { max-width: 100%; }
  .strip-chosen { scroll-margin-bottom: 58vh; }
  .strip-panel { display: none; position: fixed; left: 0; right: 0; bottom: 0; z-index: 20;
                 max-height: 55vh; overflow: auto; border-radius: 16px 16px 0 0;
                 box-shadow: 0 -8px 24px rgba(15, 23, 42, 0.18); }
  .strip-panel.strip-panel-open { display: block; }
  .strip-panel-close { display: inline-flex; }
  .strip-scroll.strip-panel-pad { padding-bottom: 58vh; }
}
"""


def page():
    with theme.frame("/dashboard-3", wide=True) as (name, sheet_key):
        StripsView(name, sheet_key)


class StripsView:
    def __init__(self, name, sheet_key):
        self.name, self.sheet_key = name, sheet_key
        self.sheet = None
        self.sheet_error = None
        self.history_error = None
        self.public_readings = pd.DataFrame()
        self.my_readings = pd.DataFrame()
        self.sent_readings = pd.DataFrame()
        self.detail_readings = pd.DataFrame()
        self.detail_current = pd.DataFrame()
        self.detail_error = None
        self.hotels = []
        self.rooms = []
        self._row_elements = {}
        current = read_settings()
        self.days = current.jours_suivis
        self.minutes = current.minutes_adultes
        self.today = pd.Timestamp.now().normalize()
        self._history_seq = 0
        self._detail_seq = 0
        self._shown_key = None
        self.selected = self.today
        self.panel_touched = False
        self.rows = []

        saved = app.storage.user.get("strips")
        saved = saved if isinstance(saved, dict) else {}
        saved_people = saved.get("people") if saved.get("people") in ADULTS else 2
        saved_nights = saved.get("nights") if saved.get("nights") in NIGHTS_CHOICES else "30"
        saved_since = saved.get("since") if saved.get("since") in data.PERIODS else "1s"
        saved_hotels = saved.get("hotels") if saved.get("hotels") in HOTEL_CHOICES else "competitors"
        self._saved_highlight = saved.get("highlight") if isinstance(saved.get("highlight"), str) else ""

        ui.add_css(CSS)
        self.messages = ui.column().classes("w-full gap-2")
        self.messages.visible = False

        with ui.column().classes("w-full gap-3 strip-page"):
            with ui.element("div").classes("strip-filters"):
                with ui.column().classes("gap-1"):
                    ui.label("Personnes").classes("muted text-xs")
                    self.people = ui.toggle(
                        PEOPLE_CHOICES, value=saved_people, on_change=self._people_changed,
                    ).props(TOGGLE_PROPS).classes("border border-slate-200").mark("people")
                with ui.column().classes("gap-1"):
                    ui.label("Nuits").classes("muted text-xs")
                    self.nights = ui.toggle(
                        NIGHTS_CHOICES, value=saved_nights, on_change=self._filter_changed,
                    ).props(TOGGLE_PROPS).classes("border border-slate-200").mark("nights")
                with ui.column().classes("gap-1"):
                    ui.label("Période d'évolution").classes("muted text-xs")
                    self.since = ui.toggle(
                        list(data.PERIODS), value=saved_since, on_change=self._filter_changed,
                    ).props(TOGGLE_PROPS).classes("border border-slate-200").mark("since")
                with ui.column().classes("gap-1"):
                    ui.label("Hôtels").classes("muted text-xs")
                    self.hotels_filter = ui.toggle(
                        HOTEL_CHOICES, value=saved_hotels, on_change=self._filter_changed,
                    ).props(TOGGLE_PROPS).classes("border border-slate-200").mark("hotels")
                with ui.column().classes("gap-1"):
                    ui.label("Mettre en avant").classes("muted text-xs")
                    self.highlight = ui.select(
                        {"": "aucun"}, value="", on_change=self._highlight_changed,
                    ).props("dense outlined").classes("min-w-[160px]").mark("highlight")

            self.spinner = ui.spinner(size="lg").classes("mx-auto my-16")
            with ui.element("div").classes("strip-main") as self.content:
                with ui.column().classes("card gap-2"):
                    self.hints = ui.column().classes("w-full gap-1")
                    self._legend()
                    self.board = ui.column().classes("w-full gap-0 strip-scroll")
                with ui.column().classes("strip-panel gap-3") as self.panel:
                    self.panel_close = ui.button("Fermer", on_click=self._close_panel).props("flat dense no-caps").classes("strip-panel-close self-end")
                    self.panel_body = ui.column().classes("w-full gap-3")
            self.content.visible = False

        self.night = NightDialog(self)
        ui.timer(data.CACHE_SECONDS, self.load)

    def _legend(self):
        with ui.element("div").classes("strip-legend"):
            _legend_item("strip-swatch-dot", "un concurrent")
            _legend_item("strip-swatch-median", "médiane")
            _legend_item("strip-swatch-mine", "mon prix")
            _legend_item("strip-swatch-calc", "prix calculé")
            _legend_item("strip-swatch-up", "en hausse")
            _legend_item("strip-swatch-down", "en baisse")

    def _save_state(self):
        app.storage.user["strips"] = {
            "people": self.people.value,
            "nights": self.nights.value,
            "since": self.since.value,
            "hotels": self.hotels_filter.value,
            "highlight": self._saved_highlight,
        }

    async def _people_changed(self):
        self._save_state()
        await self._load_history()

    async def _filter_changed(self):
        self._save_state()
        nights = self.shown_nights()
        if self.selected not in nights:
            self.selected = nights[0] if nights else self.today
            await self._load_detail()
        self.show()

    async def _highlight_changed(self):
        self._saved_highlight = self.highlight.value
        await self._filter_changed()

    def _close_panel(self):
        self.panel_touched = False
        self.panel.classes(remove="strip-panel-open")
        self.board.classes(remove="strip-panel-pad")

    async def load(self):
        current = await run.io_bound(read_settings)
        self.days, self.minutes = current.jours_suivis, current.minutes_adultes
        previous = self.today
        self.today = pd.Timestamp.now().normalize()
        self.hotels = await run.io_bound(read_hotels)
        self.rooms = await run.io_bound(read_rooms)
        self.sheet_error = None
        try:
            self.sheet = await run.io_bound(data.read_sheet, self.sheet_key)
        except Exception as error:
            self.sheet_error = error
        if previous != self.today:
            nights = self.shown_nights()
            if self.selected not in nights:
                self.selected = nights[0] if nights else self.today
        await self._load_history()

    async def _load_history(self):
        adults = self.people.value
        seq = self._history_seq = self._history_seq + 1
        last = self.today + pd.Timedelta(days=self.days - 1)
        history_error = None
        try:
            public = await run.io_bound(history.public_prices, self.today, last, adults=adults)
            mine = await run.io_bound(history.my_current_prices, self.today, last, adults=adults)
            sent = await run.io_bound(history.my_prices, self.today, last)
        except Exception as error:
            history_error = error
            public, mine, sent = pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
        if seq != self._history_seq or adults != self.people.value:
            return
        self.public_readings = public
        self.my_readings = mine
        self.sent_readings = sent
        self.history_error = history_error
        self.spinner.visible = False
        self.content.visible = True
        nights = self.shown_nights()
        if self.selected not in nights:
            self.selected = nights[0] if nights else self.today
        await self._load_detail()
        self.show()

    async def _load_detail(self):
        night = self.selected
        seq = self._detail_seq = self._detail_seq + 1
        detail_error = None
        try:
            readings = await run.io_bound(history.public_prices, night, night, adults=None)
            current = await run.io_bound(history.my_current_prices, night, night, adults=None)
        except Exception as error:
            detail_error = error
            readings, current = pd.DataFrame(), pd.DataFrame()
        if seq != self._detail_seq or night != self.selected:
            return
        self.detail_readings = readings
        self.detail_current = current
        self.detail_error = detail_error

    def shown_nights(self):
        if self.nights.value == "weekends":
            nights = list(pd.date_range(self.today, periods=self.days))
            return [night for night in nights if night.weekday() in (4, 5)]
        count = min(90 if self.nights.value == "90" else 30, self.days)
        return list(pd.date_range(self.today, periods=count))

    def shown_hotels(self):
        shown = [hotel for hotel in self.hotels if hotel.concurrent]
        if self.hotels_filter.value == "all":
            shown += [hotel for hotel in self.hotels if not hotel.mon_hotel and not hotel.concurrent]
        return shown

    def show(self):
        if self.spinner.visible:
            return
        self._show_messages()
        adults = self.people.value
        has_room = any(room.synchro_adulte == adults for room in self.rooms)
        shown_hotels = self.shown_hotels()
        highlight_options = {"": "aucun", **{hotel.short: hotel.short for hotel in shown_hotels}}
        current_highlight = self._saved_highlight if self._saved_highlight in highlight_options else ""
        if self.highlight.options != highlight_options or self.highlight.value != current_highlight:
            self.highlight.set_options(highlight_options, value=current_highlight)
        self._saved_highlight = current_highlight

        self.hints.clear()
        with self.hints:
            if not has_room:
                with ui.row().classes("items-center gap-1 muted text-xs"):
                    ui.label(f"Prix actuel : aucun type de chambre n'est choisi pour {_people(adults)}.")
                    ui.link("Choisir dans Synchro WuBook", "/parametres/wubook").classes("text-primary")
            if self.history_error is None and self.public_readings.empty:
                message = f"Aucun prix relevé pour {_people(adults)} pour l'instant."
                if adults != 2:
                    message += f" L'automate relève une nuit toutes les {self.minutes} minutes, en commençant par ce soir."
                ui.label(message).classes("muted text-xs")

        now = pd.Timestamp.now()
        delta = data.PERIODS[self.since.value]
        cutoff = None if delta is None else now - delta
        nights = self.shown_nights()
        if self.selected not in nights:
            self.selected = nights[0] if nights else self.today
        rows = strips.night_rows(
            self.sheet, nights, shown_hotels, adults,
            self.public_readings, self.my_readings, self.sent_readings, cutoff, has_room,
        )
        self.rows = rows
        axis_spec = strips.axis(rows)
        key = (
            adults, self.nights.value, self.since.value, self.hotels_filter.value, current_highlight,
            bool(self.sheet_error), bool(self.history_error), bool(self.detail_error),
            repr(rows),
        )
        if key == self._shown_key:
            self._mark_chosen()
            self._show_panel(rows, adults)
            return
        self._shown_key = key
        self._row_elements = {}
        self.board.clear()
        with self.board:
            for group in strips.weeks(rows):
                with ui.column().classes("w-full strip-week gap-0"):
                    with ui.element("div").classes("strip-week-head"):
                        ui.label(group["label"]).classes("strip-week-title")
                        ui.label(_week_summary(group)).classes("strip-week-sum")
                        with ui.element("div").classes("strip-ticks-row"):
                            ui.element("div")
                            ui.label("Occupation").classes("strip-col-head strip-occ-head")
                            low, high, tick_values = axis_spec
                            parts = []
                            last = len(tick_values) - 1
                            mid = last // 2
                            for index, tick in enumerate(tick_values):
                                left = strips.position(tick, low, high)
                                shift = "-100%" if left >= 99 else ("0" if left <= 1 else "-50%")
                                phone = " strip-tick-phone" if index in (0, mid, last) else ""
                                parts.append(
                                    f'<span class="strip-tick{phone}" style="left:{left:.3f}%;transform:translateX({shift})">{number(tick)} €</span>'
                                )
                            ui.html("".join(parts), sanitize=False).classes("strip-ticks")
                            ui.element("div")
                            ui.label("Mon prix").classes("strip-col-head strip-mine-head")
                            ui.label("Prix calculé").classes("strip-col-head")
                            ui.element("div")
                    for row in group["rows"]:
                        self._night_row(row, axis_spec, current_highlight)
        self._show_panel(rows, adults)

    def _night_row(self, row, axis_spec, highlighted):
        night = row["night"]
        chosen = night == self.selected
        label = _aria(row)
        element = ui.element("div").classes("strip-row" + (" strip-chosen" if chosen else "")).mark(f"night-{night:%Y-%m-%d}")
        element.props(f'role=button tabindex=0 aria-label="{_escape_attr(label)}"')
        element.on("click", lambda n=night: self.choose(n))
        element.on("keydown.enter", lambda n=night: self.choose(n))
        self._row_elements[night] = element
        with element:
            with ui.column().classes("strip-date gap-0"):
                ui.label(short_day(night, year=False)).classes("strip-date-main" + (" font-semibold" if row["weekend"] else ""))
                if row["event"]:
                    ui.label(row["event"]).classes("strip-date-event")
            with ui.column().classes("strip-occ gap-0"):
                if row["occupancy"] is None:
                    ui.label(MISSING).classes("muted")
                else:
                    with ui.element("div").classes("strip-occ-bar"):
                        ui.element("div").classes("strip-occ-fill").style(f"width:{max(0, min(100, row['occupancy'])):.0f}%")
                        if row["target"] is not None:
                            ui.element("div").classes("strip-occ-target").style(f"left:{max(0, min(100, row['target'])):.0f}%")
                    free = "" if row["free"] is None else plural(row["free"], "libre")
                    ui.label(free).classes("strip-occ-free")
            ui.html(strips.strip_html(row, axis_spec, highlighted or None), sanitize=False).classes("strip-plot")
            no_offer = ui.element("div").classes("strip-nooffer")
            if row.get("no_offer"):
                names = ", ".join(row["no_offer"])
                with no_offer:
                    ui.label(f"{len(row['no_offer'])} {MISSING}")
                    ui.tooltip(f"{names} : aucune offre")
            with ui.column().classes("strip-price gap-0"):
                mine = row["mine"]
                with ui.element("div").classes("strip-mine-line"):
                    if mine is None:
                        ui.label(MISSING).classes("muted")
                        ui.label("").classes("strip-delta")
                    else:
                        ui.label(euros(mine["price"], 2)).classes("strip-price-main")
                        delta = _delta_text(mine.get("change"))
                        if delta:
                            ui.label(delta[1]).classes(f"strip-delta {delta[0]}")
                        else:
                            ui.label("").classes("strip-delta")
            with ui.column().classes("strip-price strip-calc-col gap-0"):
                if not row["calculated_known"]:
                    ui.label(MISSING).classes("muted")
                elif row["calculated"] is None:
                    ui.label("gardé").classes("muted")
                else:
                    ui.label(euros(row["calculated"], 2))
            with ui.element("div").classes("strip-rule"):
                if row["rule"]:
                    icon = ui.icon("push_pin", size="16px").classes("muted")
                    with icon:
                        ui.tooltip(data.rule_label(row["rule"]))

    def _show_panel(self, rows, adults):
        if self.panel_touched:
            self.panel.classes(add="strip-panel-open")
            self.board.classes(add="strip-panel-pad")
        else:
            self.panel.classes(remove="strip-panel-open")
            self.board.classes(remove="strip-panel-pad")
        row = next((item for item in rows if item["night"] == self.selected), None)
        self.panel_body.clear()
        with self.panel_body:
            if row is None:
                ui.label("Aucune nuit affichée.").classes("muted")
                return
            night = row["night"]
            days = (night - self.today).days
            when = {0: "ce soir", 1: "demain"}.get(days, f"dans {days} jours")
            ui.label(full_day(night).capitalize()).classes("text-lg font-semibold")
            ui.label(" · ".join(filter(None, [when, row["event"]]))).classes("muted")
            if row["occupancy"] is None:
                ui.label(f"Occupation {MISSING}").classes("muted")
            else:
                ui.label(f"Occupation {percent(row['occupancy'])} · objectif {percent(row['target'])}")
            ui.label(data.rule_label(row["rule"]) if self.sheet is not None else "Règle inconnue")
            with ui.element("div").classes("strip-figures"):
                mine = row["mine"]
                _figure("Mon prix", MISSING if mine is None else euros(mine["price"], 2), "" if mine is None else mine["origin"])
                if not row["calculated_known"]:
                    calc_text = MISSING
                elif row["calculated"] is None:
                    calc_text = "gardé"
                else:
                    calc_text = euros(row["calculated"], 2)
                _figure("Prix calculé", calc_text, "")
                _figure("Médiane des concurrents", MISSING if row["median"] is None else euros(row["median"]), "")
            detail = strips.night_detail(
                night, self.shown_hotels() + [hotel for hotel in self.hotels if hotel.mon_hotel],
                self.detail_readings, self.detail_current, self._cutoff(),
            )
            detail = strips.sort_detail(detail, adults)
            self._detail_table(detail, adults)
            note = "" if adults == 2 else "prix pour 2 adultes"
            rule = ui.button("Règle et évolution", on_click=lambda: self.open_night(night, note)).props("unelevated no-caps")
            if self.sheet is None:
                rule.disable()
            with ui.element("div").classes("strip-nav"):
                ui.button("Nuit précédente", icon="chevron_left", on_click=self._previous).props("outline no-caps")
                ui.button("Nuit suivante", icon="chevron_right", on_click=self._next).props("outline no-caps")

    def _detail_table(self, detail, adults):
        with ui.element("table").classes("strip-table"):
            with ui.element("thead"):
                with ui.element("tr"):
                    with ui.element("th"):
                        ui.label("Hôtel")
                    for count in ADULTS:
                        header = ui.element("th").classes("strip-col-on" if count == adults else "").mark(f"adults-{count}")
                        with header:
                            ui.label(str(count))
                        header.on("click", lambda c=count: self._choose_people(c))
            with ui.element("tbody"):
                for line in detail:
                    mine = line["name"] in ("Mon prix", "Mon prix public")
                    with ui.element("tr").classes("strip-mine-row" if mine else ""):
                        cell = ui.element("td").classes("strip-hotel")
                        with cell:
                            ui.label(line["name"])
                        if not mine:
                            cell.on("click", lambda hotel=line["hotel"]: self._highlight_hotel(hotel))
                        for count in ADULTS:
                            info = line["cells"][count]
                            td = ui.element("td").classes("strip-col-on" if count == adults else "")
                            with td:
                                if info["status"] == "never":
                                    ui.label("")
                                elif info["status"] == "no_offer":
                                    ui.label(MISSING)
                                else:
                                    ui.label(euros(info["price"]))
                                    change = info.get("change")
                                    if change is not None and round(change):
                                        way = "up" if change > 0 else "down"
                                        ui.label(number(round(change), 0, signed=True)).classes(f"strip-change {way}")

    def _cutoff(self):
        delta = data.PERIODS[self.since.value]
        return None if delta is None else pd.Timestamp.now() - delta

    async def choose(self, night):
        self.selected = pd.Timestamp(night).normalize()
        self.panel_touched = True
        self._mark_chosen()
        await self._load_detail()
        self._show_messages()
        self._show_panel(self.rows, self.people.value)
        await self._reveal_selected()

    def _mark_chosen(self):
        for night, element in self._row_elements.items():
            if night == self.selected:
                element.classes(add="strip-chosen")
            else:
                element.classes(remove="strip-chosen")

    async def _reveal_selected(self):
        try:
            await ui.run_javascript(
                "document.querySelector('.strip-chosen')?.scrollIntoView({block:'nearest', inline:'nearest'})",
                timeout=0.2,
            )
        except Exception:
            pass

    async def _choose_people(self, count):
        if count == self.people.value:
            return
        self.people.value = count

    def _highlight_hotel(self, hotel):
        self.highlight.value = hotel

    async def _previous(self):
        nights = [row["night"] for row in self.rows]
        if self.selected in nights:
            index = nights.index(self.selected)
            if index > 0:
                await self.choose(nights[index - 1])

    async def _next(self):
        nights = [row["night"] for row in self.rows]
        if self.selected in nights:
            index = nights.index(self.selected)
            if index < len(nights) - 1:
                await self.choose(nights[index + 1])

    def _show_messages(self):
        self.messages.clear()
        self.messages.visible = bool(self.sheet_error or self.history_error or self.detail_error)
        with self.messages:
            if self.sheet_error is not None:
                theme.notice(
                    "error",
                    "Google Sheet illisible",
                    f"{data.explain(self.sheet_error)}. Nouvel essai dans une minute.",
                )
            if self.history_error is not None:
                theme.notice("error", "Historique illisible", data.explain(self.history_error))
            elif self.detail_error is not None:
                theme.notice("error", "Historique illisible", data.explain(self.detail_error))

    async def open_night(self, night, note=""):
        await self.night.open(night, note=note)


def _legend_item(swatch, text):
    with ui.element("div").classes("strip-legend-item"):
        ui.element("span").classes(swatch)
        ui.label(text)


def _figure(label, value, note):
    with ui.column().classes("gap-0"):
        ui.label(label).classes("muted text-xs")
        ui.label(value).classes("text-lg font-semibold")
        if note:
            ui.label(note).classes("muted text-xs")


def _people(count):
    return f"{count} personne{'s' if count > 1 else ''}"


def _delta_text(change):
    if change is None or pd.isna(change):
        return None
    rounded = round(float(change))
    if not rounded:
        return None
    arrow = "⌃" if rounded > 0 else "⌄"
    way = "up" if rounded > 0 else "down"
    return way, f"{arrow} {number(rounded, 0, signed=True)}"


def _week_summary(group):
    parts = []
    if group["occupancy"] is not None:
        parts.append(f"{percent(group['occupancy'])} d'occupation")
    if group["diff"] is not None:
        diff = group["diff"]
        if abs(diff) < 0.5:
            parts.append("au niveau des concurrents")
        elif diff < 0:
            parts.append(f"{percent(abs(diff))} sous les concurrents")
        else:
            parts.append(f"{percent(diff)} au-dessus des concurrents")
    return " · ".join(parts)


def _aria(row):
    night = full_day(row["night"])
    mine = MISSING if row["mine"] is None else euros(row["mine"]["price"], 2)
    median = MISSING if row["median"] is None else euros(row["median"])
    occupancy = MISSING if row["occupancy"] is None else percent(row["occupancy"])
    return f"{night}, mon prix {mine}, médiane {median}, occupation {occupancy}"


def _escape_attr(text):
    return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
