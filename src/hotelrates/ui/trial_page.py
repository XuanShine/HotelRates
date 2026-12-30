"""Page Essai V2 : comparaison entre le dernier prix V1 envoyé et le calcul V2 (jamais envoyé)."""
import pandas as pd
from nicegui import run, ui

from .. import history
from . import data, theme
from .formats import MISSING, euros, number, plural, short_day

WIDE = "max-md:hidden"  # colonnes masquées sur téléphone
COLUMNS = [
    {"name": "night", "label": "Nuit", "field": "night", "align": "left", "sortable": True},
    {"name": "v1", "label": "V1 envoyé", "field": "v1", "sortable": True},
    {"name": "v2", "label": "V2 essai", "field": "v2", "sortable": True},
    {"name": "diff", "label": "Écart", "field": "diff", "sortable": True},
    {"name": "booked", "label": "Réservé", "field": "booked", "sortable": True, "classes": WIDE, "headerClasses": WIDE},
    {"name": "last_price", "label": "Prix l'an passé", "field": "last_price", "sortable": True, "classes": WIDE, "headerClasses": WIDE},
    {"name": "market", "label": "Concurrents", "field": "market", "sortable": True, "classes": WIDE, "headerClasses": WIDE},
    {"name": "reason", "label": "Pourquoi", "field": "reason", "align": "left", "classes": WIDE, "headerClasses": WIDE},
]
CELLS = {
    "night": """<div :class="props.row.weekend ? 'font-semibold' : ''">{{ props.row.night_text }}</div>""",
    "v1": "{{ props.row.v1_text }}",
    "v2": """<span class="font-semibold">{{ props.row.v2_text }}</span>""",
    "diff": "{{ props.row.diff_text }}",
    "booked": "{{ props.row.booked_text }}",
    "last_price": "{{ props.row.last_price_text }}",
    "market": "{{ props.row.market_text }}",
    "reason": "{{ props.row.reason }}",
}


def page():
    with theme.frame("/essai-v2"):
        TrialView()


class TrialView:
    def __init__(self):
        self.trial = None
        with ui.row().classes("w-full items-center gap-x-4 gap-y-2"):
            ui.label("Essai de la V2").classes("text-xl font-semibold")
            self.period = ui.toggle({30: "30 nuits", 90: "90 nuits", 0: "Tout"}, value=30, on_change=self.show)
            self.period.props("no-caps dense unelevated toggle-color=primary color=white text-color=info padding='4px 12px'") \
                .classes("border border-slate-200")
            ui.space()
            self.computed_at = ui.label().classes("muted")
        self.message = ui.column().classes("w-full")
        self.message.visible = False
        self.spinner = ui.spinner(size="lg").classes("mx-auto my-16")
        with ui.column().classes("w-full gap-4") as self.content:
            theme.notice("unknown", "Essai seulement : aucun prix V2 n'est envoyé à WuBook")
            self.figures = ui.element("div").classes("w-full grid grid-cols-2 lg:grid-cols-4 gap-3")
            with ui.column().classes("card gap-2"):
                self.count = ui.label().classes("font-semibold")
                self.table = ui.table(columns=COLUMNS, rows=[], row_key="night", pagination=31)
                self.table.props("dense flat rows-per-page-options=[31,62,0]").classes("w-full")
                for column, template in CELLS.items():
                    self.table.add_slot(f"body-cell-{column}", f'<q-td :props="props">{template}</q-td>')
        self.content.visible = False
        ui.timer(data.CACHE_SECONDS, self.load)

    @property
    def shown(self):
        return self.trial.iloc[:self.period.value or None]

    async def load(self):
        self.message.clear()
        self.message.visible = False
        try:
            self.trial = await run.io_bound(history.last_trial)
        except Exception as error:
            self.content.visible = False
            self.message.visible = True
            with self.message:
                theme.notice("error", "Base de données illisible", f"{data.explain(error)}. Nouvel essai dans une minute.")
        else:
            self.show()
        self.spinner.visible = False

    def show(self):
        if self.trial is None:
            return
        if self.trial.empty:
            self.content.visible = False
            self.computed_at.text = ""
            self.message.clear()
            self.message.visible = True
            with self.message:
                theme.notice(
                    "unknown",
                    "Aucun essai pour l'instant",
                    "Ajouter PMS_URL et PMS_API_KEY dans le fichier .env, puis attendre une heure le prochain calcul de l'automate.",
                )
            return
        nights = self.shown
        moment = self.trial["calcule_le"].iloc[0]
        self.computed_at.text = f"Calculé le {moment:%d/%m/%Y} à {moment:%H:%M}"
        self.content.visible = True
        self._show_figures(nights)
        self.count.text = plural(len(nights), "nuit")
        self.table.pagination_controls = len(nights) > 31
        self.table.update_rows([_row(row) for row in nights.itertuples()])

    def _show_figures(self, nights):
        both = nights.dropna(subset=["prix_v1", "prix_v2"])
        self.figures.clear()
        with self.figures:
            if len(both):
                v1_mean = both["prix_v1"].mean()
                v2_mean = both["prix_v2"].mean()
                diff_note = f"{euros(v2_mean - v1_mean, 2, signed=True)} face à la V1"
                higher = int((both["prix_v2"] > both["prix_v1"]).sum())
                lower = int((both["prix_v2"] < both["prix_v1"]).sum())
            else:
                v1_mean = v2_mean = float("nan")
                diff_note = "aucune nuit comparable"
                higher = lower = 0
            theme.tile("V1 moyen", euros(v1_mean, 2), f"sur {plural(len(both), 'nuit')} avec les deux prix")
            theme.tile("V2 moyen", euros(v2_mean, 2), diff_note)
            theme.tile("V2 plus chère", plural(higher, "nuit"), "au-dessus de la V1 envoyée")
            theme.tile("V2 moins chère", plural(lower, "nuit"), "en dessous de la V1 envoyée")


def _number(value):
    return None if pd.isna(value) else float(value)


def _row(row):
    diff = float("nan") if pd.isna(row.prix_v1) or pd.isna(row.prix_v2) else row.prix_v2 - row.prix_v1
    if pd.isna(row.reserve) and pd.isna(row.reserve_an):
        booked_text = MISSING
    elif pd.isna(row.reserve_an):
        booked_text = f"{number(row.reserve)} / {MISSING}"
    else:
        booked_text = f"{number(row.reserve)} / {number(row.reserve_an, 1)} l'an passé"
    if pd.isna(row.moins_cher) or pd.isna(row.median) or pd.isna(row.plus_cher):
        market_text = MISSING
    else:
        market_text = f"{number(row.moins_cher)} · {number(row.median)} · {number(row.plus_cher)}"
    return {
        "night": row.nuit.strftime("%Y-%m-%d"),
        "night_text": short_day(row.nuit, year=False),
        "weekend": row.nuit.weekday() in (4, 5),
        "v1": _number(row.prix_v1),
        "v1_text": euros(row.prix_v1, 2),
        "v2": _number(row.prix_v2),
        "v2_text": euros(row.prix_v2, 2),
        "diff": _number(diff),
        "diff_text": euros(diff, 2, signed=True),
        "booked": _number(row.reserve),
        "booked_text": booked_text,
        "last_price": _number(row.prix_an),
        "last_price_text": euros(row.prix_an, 2),
        "market": _number(row.median),
        "market_text": market_text,
        "reason": row.raison or MISSING,
    }
