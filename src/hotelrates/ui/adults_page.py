"""Pages Adultes : prix publics de tous les hôtels (le mien compris) pour 1 à 4 adultes."""
from datetime import timedelta

import pandas as pd
from nicegui import run, ui

from .. import history
from ..database import read_hotels, read_settings
from . import theme
from .formats import MISSING, euros, short_day
from .prices_page import SOURCES

OLD = timedelta(days=7)  # au-delà, le relevé est affiché en gris
NIGHT = """
<q-td :props="props">
    <div :class="props.row.weekend ? 'font-semibold' : ''">{{ props.row.night_text }}</div>
</q-td>"""
CELL = """
<q-td :props="props">
    <span v-if="props.value" :class="props.value.old ? 'muted' : ''" :title="props.value.tip">{{ props.value.text }}</span>
</q-td>"""


def page_for(adults):
    def page():
        with theme.frame(f"/adultes/{adults}"):
            AdultsView(adults)
    return page


class AdultsView:
    def __init__(self, adults):
        self.adults = adults
        current = read_settings()
        self.days = current.jours_suivis
        self.minutes = current.minutes_adultes
        self.today = pd.Timestamp.now().normalize()
        self.readings = None
        self.hotels = []

        options = ({30: "30 nuits"} if self.days > 30 else {}) | {self.days: f"{self.days} nuit{'s' if self.days > 1 else ''}"}
        with ui.row().classes("w-full items-center gap-x-4 gap-y-2"):
            ui.label(f"Prix pour {adults} adulte{'s' if adults > 1 else ''}").classes("text-xl font-semibold")
            self.period = ui.toggle(options, value=min(30, self.days), on_change=self.show)
            self.period.props("no-caps dense unelevated toggle-color=primary color=white text-color=info padding='4px 12px'") \
                .classes("border border-slate-200")
            ui.space()
            self.covered = ui.label().classes("muted")

        self.spinner = ui.spinner(size="lg").classes("mx-auto my-16")
        self.empty = ui.column().classes("w-full")
        self.empty.visible = False
        with ui.column().classes("card gap-2") as self.card:
            self.table = ui.table(columns=[], rows=[], row_key="night", pagination=31)
            self.table.props("dense flat rows-per-page-options=[31,62,0]").classes("w-full first-column-fixed")
            self.table.add_slot("body-cell", CELL)
            self.table.add_slot("body-cell-night", NIGHT)
            ui.label(
                "Prix public le plus bas trouvé, taxes comprises, le mien compris : il peut différer de celui envoyé à WuBook. "
                "– : aucune offre. Case vide : pas encore relevé. En gris : relevé il y a plus de 7 jours."
            ).classes("muted text-xs")
        self.card.visible = False
        ui.timer(60, self.load)

    async def load(self):
        current = read_settings()
        self.days, self.minutes = current.jours_suivis, current.minutes_adultes
        self.today = pd.Timestamp.now().normalize()
        last = self.today + pd.Timedelta(days=self.days - 1)
        self.readings = await run.io_bound(history.latest_prices, self.today, last, adults=self.adults, sent=False)
        self.hotels = _ordered_hotels(await run.io_bound(read_hotels))
        self.spinner.visible = False
        self.show()

    def show(self):
        if self.readings is None:
            return
        covered = int(self.readings["nuit"].nunique())
        self.covered.text = f"{covered} nuit{'s' if covered > 1 else ''} relevée{'s' if covered > 1 else ''} sur {self.days}"
        if self.readings.empty:
            self.card.visible = False
            self.empty.clear()
            with self.empty:
                theme.notice(
                    "unknown",
                    "Aucun prix relevé pour l'instant",
                    f"L'automate relève une nuit toutes les {self.minutes} minutes, en commençant par ce soir.",
                )
            self.empty.visible = True
            return

        self.empty.visible = False
        self.card.visible = True
        now = pd.Timestamp.now()
        by_key = {(row["nuit"], row["hotel"]): row for row in self.readings.to_dict("records")}
        columns = [{"name": "night", "label": "Nuit", "field": "night", "align": "left"}] + [_column(hotel) for hotel in self.hotels]
        rows = []
        for night in pd.date_range(self.today, periods=min(self.period.value, self.days)):
            row = {
                "night": f"{night:%Y-%m-%d}",
                "night_text": short_day(night, year=False),
                "weekend": night.weekday() in (4, 5),
            }
            for hotel in self.hotels:
                reading = by_key.get((night, hotel.short))
                row[f"hotel_{hotel.id}"] = _cell(reading, now) if reading is not None else None
            rows.append(row)
        self.table.pagination_controls = len(rows) > 31
        self.table.columns = columns
        self.table.update_rows(rows)


def _ordered_hotels(hotels):
    """Mon hôtel, puis les concurrents, puis les hôtels seulement suivis."""
    return sorted(hotels, key=lambda hotel: 0 if hotel.mon_hotel else 1 if hotel.concurrent else 2)


def _column(hotel):
    column = {
        "name": f"hotel_{hotel.id}",
        "label": "Mon prix" if hotel.mon_hotel else hotel.short,
        "field": f"hotel_{hotel.id}",
        "align": "right",
    }
    if hotel.mon_hotel:
        column |= {
            "classes": "font-semibold",
            "style": "background: #e4eef1",
            "headerStyle": "background: #e4eef1; color: #1f4e5f",
        }
    return column


def _cell(reading, now):
    read_at = reading["releve_le"]
    old = bool(now - read_at > OLD)
    if pd.isna(reading["prix"]):
        return {"text": MISSING, "tip": f"Aucune offre le {read_at:%d/%m à %H:%M}", "old": old}
    source = SOURCES.get(reading["source"], reading["source"])
    return {"text": euros(reading["prix"]), "tip": f"{read_at:%d/%m à %H:%M}, {source}", "old": old}
