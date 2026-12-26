"""Page Dashboard 2 (/analyse) : analyser les prix pour 2 adultes."""
import pandas as pd
from nicegui import app, run, ui

from .. import history
from . import analysis, charts, data, theme
from .formats import DAYS, MISSING, MONTHS, NBSP, euros, full_day, number, percent, plural, short_day
from .prices_page import NightDialog

TOGGLE_PROPS = "no-caps dense unelevated toggle-color=primary color=white text-color=info padding='4px 10px'"
PALETTE = ("#8dbbea", "#d2e3f7", "#eceef1", "#f9dccb", "#eda67f")
MEASURES = {
    "diff": ("Écart de prix", (-20, -5, 5, 20), "moins cher", "plus cher"),
    "gap": ("Remplissage", (-20, -5, 5, 20), "en retard", "en avance"),
    "market_change": ("Leur évolution", (-10, -2, 2, 10), "en baisse", "en hausse"),
}

WIDE = "max-sm:hidden"
ADVICE_COLUMNS = [
    {"name": "night", "label": "Nuit", "field": "night", "align": "left"},
    {"name": "way", "label": "Conseil", "field": "way", "align": "left"},
    {"name": "reasons", "label": "Pourquoi", "field": "reasons", "align": "left"},
    {"name": "price", "label": "Mon prix", "field": "price", "align": "right"},
    {"name": "calculated", "label": "Prix calculé", "field": "calculated", "align": "right", "classes": WIDE, "headerClasses": WIDE},
    {"name": "median", "label": "Concurrents", "field": "median", "align": "right", "classes": WIDE, "headerClasses": WIDE},
    {"name": "rule", "label": "Règle", "field": "rule", "align": "left", "classes": WIDE, "headerClasses": WIDE},
]
ADVICE_CELLS = {
    "night": """
        <div :class="props.row.weekend ? 'font-semibold' : ''">{{ props.row.night_text }}</div>
        <div v-if="props.row.event" class="text-xs muted max-w-[160px] truncate">{{ props.row.event }}</div>""",
    "way": """
        <span class="pill" :style="{background: props.row.way_bg, color: props.row.way_color}">
            <q-icon :name="props.row.way_icon" size="14px"></q-icon>{{ props.row.way_label }}
        </span>""",
    "reasons": """<div class="whitespace-pre-line min-w-[170px]">{{ props.row.reasons }}</div>""",
    "price": """<span class="font-semibold">{{ props.row.price_text }}</span>""",
    "calculated": """<span :class="props.row.calculated_kept ? 'muted' : ''">{{ props.row.calculated_text }}</span>""",
    "median": "{{ props.row.median_text }}",
    "rule": """<span :class="props.row.rule_set ? '' : 'muted'">{{ props.row.rule }}</span>""",
}

HOTEL_COLUMNS = [
    {"name": "hotel", "label": "Hôtel", "field": "hotel", "align": "left", "sortable": True},
    {"name": "price", "label": "Prix médian", "field": "price", "align": "right", "sortable": True},
    {"name": "diff", "label": "Face à moi", "field": "diff", "align": "right", "sortable": True},
    {"name": "change", "label": "Évolution", "field": "change", "align": "right", "sortable": True},
    {"name": "no_offer", "label": "Sans offre", "field": "no_offer", "align": "right", "sortable": True},
]
HOTEL_CELLS = {
    "hotel": """
        <div class="font-medium">{{ props.row.hotel }}</div>
        <div v-if="!props.row.used" class="text-xs muted">hors calcul</div>""",
    "price": "{{ props.row.price_text }}",
    "diff": """
        <div class="leading-tight">{{ props.row.diff_text }}</div>
        <div v-if="props.row.diff_sub" class="text-xs muted leading-tight">{{ props.row.diff_sub }}</div>""",
    "change": "{{ props.row.change_text }}",
    "no_offer": "{{ props.row.no_offer_text }}",
}


def page():
    with theme.frame("/analyse") as (name, sheet_key):
        AnalysisView(name, sheet_key)


class AnalysisView:
    def __init__(self, name, sheet_key):
        self.name, self.sheet_key = name, sheet_key
        self.sheet = None
        self.sheet_error = None
        self.history_error = None
        self.readings = pd.DataFrame()
        self.mine = pd.DataFrame()

        saved = app.storage.user.get("analysis")
        saved = saved if isinstance(saved, dict) else {}
        saved_days = saved.get("days") if saved.get("days") in (30, 90) else 30
        saved_since = saved.get("since") if saved.get("since") in data.PERIODS else "1s"

        with ui.row().classes("w-full items-end justify-between gap-x-4 gap-y-2"):
            with ui.row().classes("items-baseline gap-2"):
                ui.label("Analyse des prix").classes("text-xl font-semibold")
                ui.label("2 adultes").classes("muted")
            with ui.row().classes("items-end gap-x-4 gap-y-2"):
                self.days = ui.toggle(
                    {30: "30 nuits", 90: "90 nuits"},
                    value=saved_days,
                    on_change=self._filter_changed,
                ).props(TOGGLE_PROPS).classes("border border-slate-200").mark("days")
                with ui.column().classes("gap-1"):
                    ui.label("Période d'évolution").classes("muted text-xs")
                    self.since = ui.toggle(
                        list(data.PERIODS),
                        value=saved_since,
                        on_change=self._filter_changed,
                    ).props(TOGGLE_PROPS).classes("border border-slate-200").mark("since")

        self.messages = ui.column().classes("w-full gap-2")
        self.messages.visible = False
        self.spinner = ui.spinner(size="lg").classes("mx-auto my-16")

        with ui.column().classes("w-full gap-4") as self.content:
            self.tiles = ui.element("div").classes("w-full grid grid-cols-2 lg:grid-cols-5 gap-3")

            with ui.column().classes("card gap-2"):
                ui.label("Nuits à regarder").classes("font-semibold")
                self.advice_empty = ui.label("Rien à signaler sur ces nuits.").classes("muted")
                self.advice_table = ui.table(columns=ADVICE_COLUMNS, rows=[], row_key="night", pagination=10)
                self.advice_table.props("dense flat rows-per-page-options=[10,25,0]").classes("w-full")
                for column, template in ADVICE_CELLS.items():
                    self.advice_table.add_slot(
                        f"body-cell-{column}",
                        f'<q-td :props="props" class="cursor-pointer">{template}</q-td>',
                    )
                self.advice_table.on(
                    "rowClick",
                    lambda event: self.open_night(pd.Timestamp(event.args[1]["night"])),
                    [[], ["night"], None],
                )
                ui.label(_rules_caption()).classes("muted text-xs whitespace-pre-line")

            with ui.element("div").classes("w-full grid grid-cols-1 lg:grid-cols-2 lg:grid-rows-[auto_1fr] gap-4 items-start"):
                with ui.column().classes("card gap-3") as self.calendar_card:
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        ui.label("Calendrier").classes("font-semibold")
                        self.measure = ui.toggle(
                            {key: entry[0] for key, entry in MEASURES.items()},
                            value="diff",
                            on_change=self.show,
                        ).props(TOGGLE_PROPS).classes("border border-slate-200").mark("measure")
                    self.calendar_grid = ui.element("div").classes("w-full grid grid-cols-7 gap-[2px]")
                    self.calendar_legend = ui.row().classes("w-full items-center justify-center gap-2")

                with ui.column().classes("card gap-2"):
                    ui.label("Prix moyen par jour de la semaine").classes("font-semibold")
                    theme.legend(charts.WEEKDAYS_LEGEND)
                    self.weekday_chart = ui.echart({}).classes("w-full h-64")

                with ui.column().classes("card gap-2") as self.hotels_card:
                    ui.label("Hôtel par hôtel").classes("font-semibold")
                    self.hotels_table = ui.table(columns=HOTEL_COLUMNS, rows=[], row_key="hotel")
                    self.hotels_table.props("dense flat").classes("w-full")
                    for column, template in HOTEL_CELLS.items():
                        self.hotels_table.add_slot(
                            f"body-cell-{column}",
                            f'<q-td :props="props">{template}</q-td>',
                        )

        self._update_layout()
        self.content.visible = False
        self.night = NightDialog(self)
        ui.timer(data.CACHE_SECONDS, self.load)

    def _update_layout(self):
        if self.days.value == 90:
            self.calendar_card.classes(add="lg:row-span-2")
            self.hotels_card.classes(remove="lg:col-span-2")
        else:
            self.calendar_card.classes(remove="lg:row-span-2")
            self.hotels_card.classes(add="lg:col-span-2")

    def _filter_changed(self):
        app.storage.user["analysis"] = {"days": self.days.value, "since": self.since.value}
        self.show()

    async def load(self):
        self.sheet_error = None
        self.history_error = None
        try:
            self.sheet = await run.io_bound(data.read_sheet, self.sheet_key)
        except Exception as error:
            self.sheet_error = error
        else:
            if not self.sheet.nights.empty:
                first, last = self.sheet.nights.index[0], self.sheet.nights.index[-1]
                try:
                    self.readings = await run.io_bound(history.public_prices, first, last, adults=2)
                    self.mine = await run.io_bound(history.my_prices, first, last)
                except Exception as error:
                    self.history_error = error
                    self.readings = pd.DataFrame()
                    self.mine = pd.DataFrame()
            else:
                self.readings = pd.DataFrame()
                self.mine = pd.DataFrame()
        self.spinner.visible = False
        self.show()

    def show(self):
        self._show_messages()
        if self.sheet is None:
            self.content.visible = False
            return

        self.content.visible = True
        self._update_layout()
        delta = data.PERIODS[self.since.value]
        cutoff = None if delta is None else pd.Timestamp.now() - delta
        full_table = analysis.night_table(self.sheet, self.readings, self.mine, cutoff)
        table = full_table.iloc[:self.days.value]

        self._show_tiles(analysis.figures(table))
        self._show_advice(table, analysis.advice(table))
        self._show_calendar(table)

        self.weekday_chart.options.clear()
        self.weekday_chart.options.update(charts.weekdays(analysis.weekdays(table)))
        self.weekday_chart.update()

        hotels_df = analysis.hotels(self.sheet, self.readings, table, cutoff)
        self.hotels_table.update_rows([_hotel_row(row) for row in hotels_df.itertuples()])

    def _show_messages(self):
        self.messages.clear()
        self.messages.visible = bool(self.sheet_error or self.history_error)
        with self.messages:
            if self.sheet_error is not None:
                theme.notice(
                    "error",
                    "Google Sheet illisible",
                    f"{data.explain(self.sheet_error)}. Nouvel essai dans une minute.",
                )
            if self.history_error is not None:
                theme.notice("error", "Historique illisible", data.explain(self.history_error))

    def _show_tiles(self, figs):
        period_note = "depuis le premier relevé" if self.since.value == "Tous" else f"en {data.PERIOD_LABELS[self.since.value]}"
        rank_text = (
            MISSING if pd.isna(figs["rank"]) or pd.isna(figs["priced"])
            else f"{number(figs['rank'], 1)} sur {number(figs['priced'] + 1)}"
        )
        self.tiles.clear()
        with self.tiles:
            theme.tile(
                "Face aux concurrents",
                percent(figs["diff"], signed=True),
                f"moins cher {plural(figs['cheaper'], 'nuit')}, plus cher {number(figs['dearer'])}",
            )
            theme.tile("Mon rang", rank_text, "1 = le moins cher")
            theme.tile("Prix des concurrents", percent(figs["market_change"], signed=True), period_note)
            theme.tile("Mon prix", percent(figs["my_change"], signed=True), period_note)
            theme.tile("Remplissage", percent(figs["occupancy"]), f"objectif {percent(figs['target'])}")

    def _show_advice(self, table, items):
        self.advice_empty.visible = not items
        self.advice_table.visible = bool(items)
        self.advice_table.pagination_controls = len(items) > 10
        rows = []
        for item in items:
            row = table.loc[item["night"]]
            calculated = self.sheet.price_with_rule(item["night"], row["rule"])
            rows.append(_advice_row(row, item, calculated))
        self.advice_table.update_rows(rows)

    def _show_calendar(self, table):
        measure_key = self.measure.value
        _, thresholds, low_label, high_label = MEASURES[measure_key]
        self.calendar_grid.clear()
        with self.calendar_grid:
            for day_name in DAYS:
                ui.label(day_name).classes("text-center text-xs muted pb-1")
            if not table.empty:
                first_day, last_day = table.index[0], table.index[-1]
                for _ in range(first_day.weekday()):
                    ui.element("div")
                for i, night in enumerate(pd.date_range(first_day, last_day)):
                    if night not in table.index:
                        ui.element("div")
                        continue
                    row = table.loc[night]
                    value = row[measure_key]
                    bg = _bucket_color(value, thresholds)
                    day_label = f"{night.day} {MONTHS[night.month - 1]}" if i == 0 or night.day == 1 else str(night.day)
                    cell_style = (
                        "color: #1e293b; background: #fff; border: 1px solid #cbd5e1;"
                        if bg is None else f"color: #1e293b; background: {bg}; border: 1px solid transparent;"
                    )
                    btn = (
                        ui.element("button")
                        .classes("flex flex-col items-center justify-between h-[56px] min-w-0 w-full rounded px-0.5 py-1 overflow-hidden cursor-pointer hover:brightness-95")
                        .style(cell_style)
                        .mark(f"cal-{night:%Y-%m-%d}")
                    )
                    btn.props["type"] = "button"
                    btn.props["title"] = _calendar_tip(night, row)
                    btn.on("click", lambda _, n=night: self.open_night(n))
                    with btn:
                        with ui.row().classes("w-full items-center justify-between gap-0.5 no-wrap text-[10px] leading-snug"):
                            ui.label(day_label).classes("truncate")
                            if row["event"]:
                                ui.icon("event", size="11px")
                        ui.label(euros(row["price"])).classes("text-xs font-bold leading-tight truncate tabular-nums")
                        ui.label(_measure_text(measure_key, value)).classes("text-[10px] leading-tight truncate tabular-nums")

        self.calendar_legend.clear()
        with self.calendar_legend:
            ui.label(low_label).classes("muted text-xs")
            for color in PALETTE:
                ui.element("span").classes("w-5 h-3 rounded-sm").style(f"background: {color}")
            ui.label(high_label).classes("muted text-xs")

    async def open_night(self, night):
        await self.night.open(night)


def _bucket_color(value, thresholds):
    if pd.isna(value):
        return None
    for index, limit in enumerate(thresholds):
        if value < limit if index < 2 else value <= limit:
            return PALETTE[index]
    return PALETTE[-1]


def _measure_text(measure_key, value):
    if pd.isna(value):
        return MISSING
    if measure_key == "gap":
        return f"{number(value, 0, signed=True)}{NBSP}pts"
    return percent(value, signed=True)


def _calendar_tip(night, row):
    parts = [full_day(night).capitalize()]
    if row["event"]:
        parts.append(row["event"])
    parts.append(f"Mon prix : {euros(row['price'], 2)}")
    parts.append(f"Concurrents : {euros(row['median'])}")
    parts.append(f"Occupation : {percent(row['occupancy'])} (objectif {percent(row['target'])})")
    return " · ".join(parts)


def _advice_row(row, item, calculated):
    up = item["way"] == "up"
    bg, color, _ = theme.LEVELS["ok" if up else "error"]
    return {
        "night": item["night"].strftime("%Y-%m-%d"),
        "night_text": short_day(item["night"], year=False),
        "weekend": item["night"].weekday() in (4, 5),
        "event": row["event"],
        "way": item["way"],
        "way_label": "Monter ?" if up else "Baisser ?",
        "way_icon": "north_east" if up else "south_east",
        "way_bg": bg,
        "way_color": color,
        "reasons": "\n".join(item["reasons"]),
        "price_text": euros(row["price"], 2),
        "calculated_text": "gardé" if calculated is None else euros(calculated, 2),
        "calculated_kept": calculated is None,
        "median_text": euros(row["median"]),
        "rule": data.rule_label(row["rule"]),
        "rule_set": bool(row["rule"]),
    }


def _hotel_row(row):
    diff_sub = (
        f"moins cher {plural(row.cheaper, 'nuit')} sur {number(row.compared)}"
        if row.compared else ""
    )
    return {
        "hotel": row.hotel,
        "used": bool(row.used),
        "price": _number(row.price),
        "price_text": euros(row.price),
        "diff": _number(row.diff),
        "diff_text": percent(row.diff, signed=True),
        "diff_sub": diff_sub,
        "change": _number(row.change),
        "change_text": percent(row.change, signed=True),
        "no_offer": int(row.no_offer) if row.read else None,
        "no_offer_text": f"{number(row.no_offer)} sur {number(row.read)}" if row.read else MISSING,
    }


def _number(value):
    return None if pd.isna(value) else float(value)


def _rules_caption():
    return "\n".join((
        f"Monter ? Remplissage en avance d'au moins {plural(analysis.GAP_THRESHOLD, 'point')} et prix au moins {percent(analysis.DIFF_THRESHOLD)} sous les concurrents ; "
        f"ou la moitié des concurrents sans offre ({number(analysis.MIN_NO_OFFER)} au moins), s'il me reste des chambres et que je ne suis pas à plus de {percent(analysis.MAX_DIFF_FOR_SCARCITY)} au-dessus d'eux ; "
        f"ou concurrents en hausse d'au moins {percent(analysis.MARKET_CHANGE_THRESHOLD)} et mon prix monté de moins de la moitié.",
        f"Baisser ? Remplissage en retard d'au moins {plural(analysis.GAP_THRESHOLD, 'point')} et prix au moins {percent(analysis.DIFF_THRESHOLD)} au-dessus des concurrents ; "
        f"ou concurrents en baisse d'au moins {percent(analysis.MARKET_CHANGE_THRESHOLD)} et mon prix baissé de moins de la moitié.",
        "Ce sont des pistes : cette page ne change aucun prix.",
    ))
