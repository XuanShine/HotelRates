"""Page Prix : mes prix face aux concurrents, et la règle de chaque nuit."""
import pandas as pd
from nicegui import run, ui

from .. import history
from ..database import my_hotel, read_settings
from . import charts, data, theme
from .formats import MISSING, NBSP, euros, full_day, number, percent, plural, short_day
from .history_page import evolution_chart

SOURCES = {
    "direct": "site de l'hôtel", "xotelo": "Xotelo", "agoda": "Agoda", "trip": "Trip.com",
    "sheet": "repris du Google Sheet",
}
# Remplissage par rapport à l'objectif, selon price.evaluer_performance_booking : texte, icône, couleur.
PACES = {
    "RETARD CRITIQUE": ("Retard", "south", "negative"),
    "Léger Retard": ("Retard", "south_east", "warning"),
    "Dans la cible (On Pace)": ("Dans la cible", "east", "info"),
    "Légère Avance": ("Avance", "north_east", "positive"),
    "AVANCE FORTE": ("Avance", "north", "positive"),
}
RULES = {
    "follow": "Suivre les concurrents",
    "percent": "Suivre avec un écart",
    "scale": "Mon échelle de prix",
    "fixed": "Prix fixe",
    "frozen": "Garder le prix actuel",
}
WIDE, WIDER = "max-md:hidden", "max-lg:hidden"  # colonnes masquées sur téléphone, sur tablette
COLUMNS = [
    {"name": "night", "label": "Nuit", "field": "night", "align": "left", "sortable": True},
    {"name": "price", "label": "Mon prix", "field": "price", "sortable": True},
    {"name": "median", "label": "Concurrents", "field": "median", "sortable": True},
    {"name": "diff", "label": "Écart", "field": "diff", "sortable": True, "classes": WIDE, "headerClasses": WIDE},
    {"name": "free", "label": "Libres", "field": "free", "sortable": True},
    {"name": "gap", "label": "Remplissage", "field": "gap", "align": "left", "sortable": True, "classes": WIDE, "headerClasses": WIDE},
    {"name": "rule", "label": "Règle", "field": "rule", "align": "left", "classes": WIDER, "headerClasses": WIDER},
]
CELLS = {
    "night": """
        <div :class="props.row.weekend ? 'font-semibold' : ''">{{ props.row.night_text }}</div>
        <div v-if="props.row.event" class="text-xs muted max-w-[90px] sm:max-w-[220px] truncate">{{ props.row.event }}</div>""",
    "price": """
        <q-icon v-if="props.row.problems" name="warning" size="16px" color="warning" class="mr-1">
            <q-tooltip>{{ props.row.problems }}</q-tooltip>
        </q-icon>
        <span class="font-semibold">{{ props.row.price_text }}</span>""",
    "median": """{{ props.row.median_text }}<span class="muted text-xs ml-2 max-sm:hidden">{{ props.row.range_text }}</span>""",
    "diff": "{{ props.row.diff_text }}",
    "free": """{{ props.row.free_text }}<span class="max-sm:hidden"> / {{ props.row.rooms }}</span>""",
    "gap": """
        <q-icon v-if="props.row.pace" :name="props.row.pace_icon" :color="props.row.pace_color" size="16px" class="mr-1"></q-icon>
        {{ props.row.pace }}""",
    "rule": """<span :class="props.row.rule_set ? '' : 'muted'">{{ props.row.rule }}</span>""",
}


def page():
    with theme.frame("/") as (name, sheet_key):
        PricesView(name, sheet_key)


class PricesView:
    def __init__(self, name, sheet_key):
        self.name, self.sheet_key = name, sheet_key
        self.sheet = None
        with ui.row().classes("w-full items-center gap-x-4 gap-y-2"):
            ui.label("Prix des prochaines nuits").classes("text-xl font-semibold")
            self.period = ui.toggle({30: "30 nuits", 90: "90 nuits", 0: "Tout"}, value=30, on_change=self.show)
            self.period.props("no-caps dense unelevated toggle-color=primary color=white text-color=info padding='4px 12px'") \
                .classes("border border-slate-200")
            ui.space()
            self.read_at = ui.label().classes("muted")
            ui.link("Ouvrir le Google Sheet", f"https://docs.google.com/spreadsheets/d/{sheet_key}/edit", new_tab=True)
        self.message = ui.column().classes("w-full")
        self.message.visible = False
        self.spinner = ui.spinner(size="lg").classes("mx-auto my-16")
        with ui.column().classes("w-full gap-4") as self.content:
            self.figures = ui.element("div").classes("w-full grid grid-cols-2 lg:grid-cols-5 gap-3")
            with ui.column().classes("card gap-2"):
                ui.label("Mon prix face aux concurrents").classes("font-semibold")
                theme.legend(charts.PRICES_LEGEND)
                self.chart = ui.echart({}, on_point_click=lambda event: self.open_night(self.shown.index[event.data_index]))
                self.chart.classes("w-full h-72")
            with ui.column().classes("card gap-2"):
                with ui.row().classes("w-full items-center"):
                    self.count = ui.label().classes("font-semibold")
                    ui.space()
                    self.only_problems = ui.switch("À vérifier seulement", on_change=self.show).props("dense")
                self.table = ui.table(columns=COLUMNS, rows=[], row_key="night", pagination=31)
                self.table.props("dense flat rows-per-page-options=[31,62,0]").classes("w-full")
                for column, template in CELLS.items():
                    self.table.add_slot(f"body-cell-{column}", f'<q-td :props="props" class="cursor-pointer">{template}</q-td>')
                self.table.on("rowClick", lambda event: self.open_night(pd.Timestamp(event.args[1]["night"])), [[], ["night"], None])
        self.content.visible = False
        self.night = NightDialog(self)
        ui.timer(data.CACHE_SECONDS, self.load)

    @property
    def shown(self):
        """Nuits de la période choisie."""
        return self.sheet.nights.iloc[:self.period.value or None]

    async def load(self):
        self.message.clear()
        self.message.visible = False
        try:
            self.sheet = await run.io_bound(data.read_sheet, self.sheet_key)
        except Exception as error:
            self.message.visible = True
            with self.message:
                theme.notice("error", "Google Sheet illisible", f"{data.explain(error)}. Nouvel essai dans une minute.")
        else:
            self.show()
        self.spinner.visible = False

    def show(self):
        if self.sheet is None:
            return
        nights = self.shown
        self.read_at.text = f"Lu à {self.sheet.read_at:%H:%M}"
        self.content.visible = True
        self._show_figures(data.key_figures(self.sheet.nights, len(nights)), len(nights))
        self.chart.options.clear()
        self.chart.options.update(charts.prices(nights))
        self.chart.update()
        if self.only_problems.value:
            nights = self.sheet.nights[self.sheet.nights["problems"].map(bool)]
        self.count.text = plural(len(nights), "nuit") + (" à vérifier" if self.only_problems.value else "")
        self.table.pagination_controls = len(nights) > 31
        self.table.update_rows([_row(night) for night in nights.itertuples()])

    def _show_figures(self, figures, count):
        tonight = figures["tonight"]
        self.figures.clear()
        with self.figures:
            if tonight is None:
                return
            _tile("Ce soir", euros(tonight["price"], 2), f"concurrents : {euros(tonight['median'])} en médiane")
            _tile("Chambres libres ce soir", f"{number(tonight['free'])} sur {number(tonight['rooms'])}",
                  f"occupation {percent(tonight['occupancy'])}, objectif {percent(tonight['target'])}")
            _tile(f"Occupation, {plural(count, 'nuit')}", percent(figures["occupancy"]),
                  f"objectif moyen {percent(figures['target'])}")
            _tile(f"Face aux concurrents, {plural(count, 'nuit')}", percent(figures["against_market"], signed=True),
                  "mon prix par rapport à leur médiane")
            tile = _tile("À vérifier", plural(figures["to_check"], "nuit"), "cliquer pour les afficher")
            tile.classes("max-lg:col-span-2 cursor-pointer hover:border-slate-400").mark("to-check")
            tile.on("click", lambda: self.only_problems.set_value(not self.only_problems.value))

    async def open_night(self, night):
        await self.night.open(night)


def _tile(label, value, note):
    with ui.column().classes("card gap-0.5 !p-3") as tile:
        ui.label(label).classes("muted text-xs")
        ui.label(value).classes("text-xl font-semibold")
        ui.label(note).classes("muted text-xs")
    return tile


def _row(night):
    """Ligne du tableau. Les nombres servent au tri, les textes à l'affichage."""
    pace, icon, color = PACES.get(night.pace, ("", "", ""))
    if abs(night.gap) > 5:
        pace += f" {number(abs(night.gap))}{NBSP}pts"
    diff = (night.price / night.median - 1) * 100
    return {
        "night": night.Index.strftime("%Y-%m-%d"), "night_text": short_day(night.Index, year=False),
        "weekend": night.Index.weekday() in (4, 5), "event": night.event,
        "price": _number(night.price), "price_text": euros(night.price, 2), "problems": " · ".join(night.problems),
        "median": _number(night.median), "median_text": euros(night.median),
        "range_text": f"{number(night.low)}–{number(night.high)}",
        "diff": _number(diff), "diff_text": percent(diff, signed=True),
        "free": _number(night.free), "free_text": number(night.free), "rooms": number(night.rooms),
        "gap": _number(night.gap), "pace": pace, "pace_icon": icon, "pace_color": color,
        "rule": data.rule_label(night.rule), "rule_set": bool(night.rule),
    }


def _number(value):
    return None if pd.isna(value) else float(value)


class NightDialog:
    """Une nuit : prix relevés, évolution, et la règle à appliquer."""

    def __init__(self, view):
        self.view = view
        with ui.dialog() as self.dialog, ui.card().classes("w-full !max-w-[960px] p-0"):
            self.body = ui.column().classes("w-full gap-4 p-5")

    async def open(self, night):
        sheet = self.view.sheet
        if sheet is None or night not in sheet.nights.index:
            return
        readings = await run.io_bound(history.competitor_prices, night, night)
        mine = await run.io_bound(history.my_prices, night, night)
        self.body.clear()
        row = sheet.nights.loc[night]
        days = (night - sheet.today).days
        when = {0: "ce soir", 1: "demain"}.get(days, f"dans {days} jours")
        with self.body:
            theme.dialog_header(self.dialog, full_day(night).capitalize(), " · ".join(filter(None, [when, row["event"]])))
            for problem in row["problems"]:
                theme.notice("warning", problem)
            with ui.element("div").classes("w-full grid grid-cols-1 md:grid-cols-2 items-start gap-6"):
                self._competitors(sheet, night, readings)
                RuleEditor(self, sheet, night)
            with ui.column().classes("w-full gap-1"):
                ui.label("Évolution des prix pour cette nuit").classes("font-semibold")
                evolution_chart(data.by_day(readings, mine), my_hotel().short)
        self.dialog.open()

    def _competitors(self, sheet, night, readings):
        """Prix du moins cher au plus cher, le mien à sa place."""
        lines = sheet.night_prices(night, readings)
        price = sheet.nights.loc[night, "price"]
        known = [line for line in lines if line["price"] is not None]
        if not pd.isna(price):
            position = sum(line["price"] < price for line in known)
            lines.insert(position, {"hotel": f"{self.view.name} (mon prix)", "price": price, "mine": True})
        highest = max((line["price"] for line in lines if line["price"] and not line.get("ignored")), default=1)
        with ui.column().classes("gap-1"):
            ui.label("Prix pour cette nuit").classes("font-semibold mb-1")
            for line in lines:
                mine = line.get("mine", False)
                with ui.element("div").classes("w-full grid grid-cols-[minmax(0,1fr)_80px_64px] sm:grid-cols-[minmax(0,1fr)_130px_64px] items-center gap-x-3 py-0.5"):
                    with ui.column().classes("gap-0"):
                        ui.label(line["hotel"]).classes("font-semibold" if mine else "")
                        ui.label(_reading(line)).classes("muted text-xs")
                    with ui.element("div"):
                        if line["price"] and not line.get("ignored"):
                            color = charts.MINE if mine else charts.OTHERS
                            width = 100 * line["price"] / highest
                            ui.element("div").classes("h-2 rounded-r").style(f"width: {width:.0f}%; background: {color}")
                    ui.label(euros(line["price"], 2 if mine else 0) if line["price"] else MISSING) \
                        .classes("text-right tabular-nums" + (" font-semibold" if mine else ""))


def _reading(line):
    """Origine et date d'un prix concurrent."""
    if line.get("mine"):
        return ""
    if line["price"] is None and line["read_at"] is None:
        return "pas de prix relevé"
    parts = []
    if line["read_at"] is not None:
        parts.append(f"{SOURCES.get(line['source'], line['source'])}, {line['read_at']:%d/%m à %H:%M}")
    if line["ignored"]:
        parts.append("ignoré, montant aberrant")
    elif not line["used"]:
        parts.append("seulement suivi, hors calcul")
    return " · ".join(parts)


class RuleEditor:
    """Choix de la règle, avec le prix qu'elle donnera."""

    def __init__(self, parent, sheet, night):
        self.parent, self.sheet, self.night = parent, sheet, night
        row = sheet.nights.loc[night]
        self.event_before = row["event"]
        kind, value = data.parse_rule(row["rule"])
        with ui.column().classes("gap-3"):
            ui.label("Ma règle").classes("font-semibold")
            self.kind = ui.select(RULES, value=kind if kind in RULES else None, on_change=self.preview).mark("rule-kind")
            self.kind.props("outlined dense").classes("w-full")
            self.percent = ui.number("Écart en %, par exemple 10 ou −15", value=value if kind == "percent" else 10, on_change=self.preview)
            self.percent.mark("rule-percent").props("outlined dense suffix=%").classes("w-full") \
                .bind_visibility_from(self.kind, "value", value="percent")
            fixed = value if kind == "fixed" else None if pd.isna(row["price"]) else round(row["price"])
            self.fixed = ui.number("Prix", value=fixed, on_change=self.preview)
            self.fixed.mark("rule-fixed").props("outlined dense suffix=€").classes("w-full") \
                .bind_visibility_from(self.kind, "value", value="fixed")
            scale = ", ".join(f"{price:g}" for price in value) if kind == "scale" else ""
            self.scale = ui.input("Du plus bas au plus haut, par exemple 250, 500", value=scale, on_change=self.preview)
            self.scale.mark("rule-scale").props("outlined dense suffix=€").classes("w-full") \
                .bind_visibility_from(self.kind, "value", value="scale")
            following = {f"{day:%Y-%m-%d}": short_day(day, year=False) for day in sheet.nights.index if night <= day}
            with ui.row().classes("w-full gap-3 no-wrap"):
                self.until = ui.select(following, label="Jusqu'à la nuit du", value=f"{night:%Y-%m-%d}", with_input=True,
                                       on_change=self.preview)
                self.until.props("outlined dense").classes("flex-1 min-w-0")
                self.event = ui.input("Événement", value=row["event"]).props("outlined dense").classes("flex-1 min-w-0")
            with ui.column().classes("w-full rounded-md bg-slate-50 border border-slate-200 px-3 py-2 gap-0"):
                self.result = ui.label().classes("font-semibold").mark("preview")
                self.detail = ui.label().classes("muted text-xs")
            self.save_button = ui.button("Enregistrer", on_click=self.save).props("unelevated no-caps").classes("self-end")
        self.preview()

    def cell(self):
        """Contenu à écrire dans la colonne maj. ValueError si la saisie est fausse."""
        if self.kind.value is None:
            raise ValueError("Choisir une règle")
        fields = {"percent": self.percent, "fixed": self.fixed, "scale": self.scale}
        return data.rule_cell(self.kind.value, fields[self.kind.value].value if self.kind.value in fields else None)

    def nights(self):
        until = pd.Timestamp(self.until.value or self.night)
        index = self.sheet.nights.index
        return [night for night in index if self.night <= night <= until]

    def preview(self):
        try:
            maj = self.cell()
        except ValueError as error:
            self.result.text, self.detail.text = str(error), ""
            self.save_button.disable()
            return
        self.save_button.enable()
        nights = self.nights()
        prices = [self.sheet.price_with_rule(night, maj) for night in nights]
        current = self.sheet.nights.loc[nights, "price"]
        found = [price for price in prices if price is not None]
        if not found:
            self.result.text = f"Prix gardé : {_span(current.dropna())}"
        else:
            self.result.text = f"Prix calculé : {_span(found)}"
        self.detail.text = f"{plural(len(nights), 'nuit')}, actuellement {_span(current.dropna())}"

    async def save(self):
        nights, columns = self.nights(), {"maj": self.cell()}
        event = self.event.value.strip()
        if event != self.event_before:
            columns["Evenement"] = event
        self.save_button.props("loading")
        try:
            self.parent.view.sheet = await run.io_bound(data.save_nights, self.parent.view.sheet_key, nights, **columns)
        except Exception as error:
            ui.notify(f"Règle non enregistrée. {data.explain(error)}.", type="negative", multi_line=True)
            return
        finally:
            self.save_button.props(remove="loading")
        stopped = (await run.io_bound(data.current_status, self.parent.view.sheet_key))[0] == "error"
        ui.notify(
            f"Règle enregistrée pour {plural(len(nights), 'nuit')}. "
            + ("Le prix changera quand l'automate refonctionnera." if stopped
               else f"Le prix part vers WuBook au prochain calcul, dans les {read_settings().minutes_calcul} minutes."),
            type="warning" if stopped else "positive", multi_line=True,
        )
        self.parent.dialog.close()
        self.parent.view.show()


def _span(prices):
    """« 82,50 € », ou « 78 à 96 € » quand les nuits diffèrent."""
    prices = list(prices)
    if not prices:
        return "aucun"
    low, high = min(prices), max(prices)
    return euros(low, 2) if low == high else f"{number(low, 2)} à {euros(high, 2)}"
