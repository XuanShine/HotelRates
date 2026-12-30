"""Page Stratégies : comparaison du prix envoyé face aux stratégies choisies."""
import pandas as pd
from nicegui import run, ui

from ..models import STRATEGIES
from . import charts, data, theme
from .formats import MISSING, euros, number, plural, short_day

WIDE = "max-md:hidden"  # colonnes masquées sur téléphone


def page():
    with theme.frame("/strategies"):
        StrategiesView()


class StrategiesView:
    def __init__(self):
        self.payload = None
        self._table_shown = None
        with ui.row().classes("w-full items-center gap-x-4 gap-y-2"):
            ui.label("Stratégies").classes("text-xl font-semibold")
            self.period = ui.toggle({30: "30 nuits", 90: "90 nuits", 0: "Tout"}, value=30, on_change=self.show)
            self.period.props("no-caps dense unelevated toggle-color=primary color=white text-color=info padding='4px 12px'") \
                .classes("border border-slate-200")
            ui.space()
            self.computed_at = ui.label().classes("muted")
        self.message = ui.column().classes("w-full")
        self.message.visible = False
        self.spinner = ui.spinner(size="lg").classes("mx-auto my-16")
        with ui.column().classes("w-full gap-4") as self.content:
            self.banner = ui.column().classes("w-full")
            self.figures = ui.element("div").classes("w-full grid grid-cols-2 lg:grid-cols-4 gap-3")
            with ui.column().classes("card gap-2"):
                self.legend = ui.row().classes("w-full")
                self.chart = ui.echart({}).classes("w-full h-72")
            with ui.column().classes("card gap-2"):
                self.count = ui.label().classes("font-semibold")
                self.table_box = ui.column().classes("w-full")
                self.table = None
        self.content.visible = False
        ui.timer(data.CACHE_SECONDS, self.load)

    @property
    def shown_nights(self):
        return self.payload["nights"].iloc[:self.period.value or None]

    async def load(self):
        self.message.clear()
        self.message.visible = False
        try:
            self.payload = await run.io_bound(data.read_strategies)
        except Exception as error:
            self.content.visible = False
            self.message.visible = True
            with self.message:
                theme.notice("error", "Base de données illisible", f"{data.explain(error)}. Nouvel essai dans une minute.")
        else:
            self.show()
        self.spinner.visible = False

    def show(self):
        if self.payload is None:
            return
        all_nights = self.payload["nights"]
        if all_nights.empty:
            self.content.visible = False
            self.computed_at.text = ""
            self.message.clear()
            self.message.visible = True
            with self.message:
                theme.notice(
                    "unknown",
                    "Aucun calcul pour l'instant",
                    "Il apparaîtra au prochain calcul de l'automate.",
                )
            return

        applied = self.payload["applied"]
        shown = self.payload["shown"]
        nights = self.shown_nights
        moment = self.payload["computed_at"]
        self.computed_at.text = f"Calculé le {moment:%d/%m/%Y} à {moment:%H:%M}"
        self.content.visible = True

        self.banner.clear()
        with self.banner:
            theme.notice(
                "unknown",
                f"Stratégie appliquée : {STRATEGIES.get(applied, applied)}",
                "Ses prix partent vers WuBook. Les autres sont seulement affichées. "
                "Le choix se fait dans Paramètres, Autres paramètres.",
            )

        self._show_figures(nights, shown)

        self.legend.clear()
        with self.legend:
            theme.legend(charts.strategies_legend(shown))
        self.chart.options.clear()
        self.chart.options.update(charts.strategies(nights, shown))
        self.chart.update()

        self.count.text = plural(len(nights), "nuit")
        if self._table_shown != shown:
            self._build_table(shown)
        self.table.pagination_controls = len(nights) > 31
        self.table.update_rows([_row(row, shown) for row in nights.itertuples()])

    def _show_figures(self, nights, shown):
        subset = ["sent", *(f"price_{key}" for key in shown)]
        comparable = nights.dropna(subset=subset)
        self.figures.clear()
        with self.figures:
            if len(comparable):
                sent_mean = comparable["sent"].mean()
                sent_note = f"moyenne sur {plural(len(comparable), 'nuit')}"
            else:
                sent_mean = float("nan")
                sent_note = "aucune nuit comparable"
            theme.tile("Prix envoyé", euros(sent_mean, 2), sent_note)
            for key in shown:
                if len(comparable):
                    mean = comparable[f"price_{key}"].mean()
                    note = f"{euros(mean - sent_mean, 2, signed=True)} face au prix envoyé"
                else:
                    mean = float("nan")
                    note = "aucune nuit comparable"
                theme.tile(STRATEGIES[key], euros(mean, 2), note)

    def _build_table(self, shown):
        self._table_shown = list(shown)
        columns = [
            {"name": "night", "label": "Nuit", "field": "night", "align": "left", "sortable": True},
            {"name": "sent", "label": "Prix envoyé", "field": "sent", "sortable": True},
            *(
                {"name": f"strat_{key}", "label": STRATEGIES[key], "field": f"price_{key}", "sortable": True}
                for key in shown
            ),
            {"name": "market", "label": "Concurrents", "field": "market", "sortable": True, "classes": WIDE, "headerClasses": WIDE},
        ]
        self.table_box.clear()
        with self.table_box:
            self.table = ui.table(columns=columns, rows=[], row_key="night", pagination=31)
            self.table.props("dense flat rows-per-page-options=[31,62,0]").classes("w-full")
            self.table.add_slot(
                "body-cell-night",
                '<q-td :props="props"><div :class="props.row.weekend ? \'font-semibold\' : \'\'">{{ props.row.night_text }}</div></q-td>',
            )
            self.table.add_slot(
                "body-cell-sent",
                '<q-td :props="props">{{ props.row.sent_text }}</q-td>',
            )
            for key in shown:
                self.table.add_slot(
                    f"body-cell-strat_{key}",
                    f'<q-td :props="props">'
                    f'<div class="font-semibold">{{{{ props.row.price_{key}_text }}}}</div>'
                    f'<div class="text-xs muted max-md:hidden">{{{{ props.row.reason_{key} }}}}</div>'
                    f"</q-td>",
                )
            self.table.add_slot(
                "body-cell-market",
                '<q-td :props="props">{{ props.row.market_text }}</q-td>',
            )


def _number(value):
    return None if pd.isna(value) else float(value)


def _row(row, shown):
    if pd.isna(row.low) or pd.isna(row.median) or pd.isna(row.high):
        market_text = MISSING
    else:
        market_text = f"{number(row.low)} · {number(row.median)} · {number(row.high)}"
    entry = {
        "night": row.Index.strftime("%Y-%m-%d"),
        "night_text": short_day(row.Index, year=False),
        "weekend": row.Index.weekday() in (4, 5),
        "sent": _number(row.sent),
        "sent_text": euros(row.sent, 2),
        "market": _number(row.median),
        "market_text": market_text,
    }
    for key in shown:
        value = getattr(row, f"price_{key}")
        reason = getattr(row, f"reason_{key}")
        entry[f"price_{key}"] = _number(value)
        entry[f"price_{key}_text"] = euros(value, 2)
        entry[f"reason_{key}"] = reason or MISSING
    return entry
