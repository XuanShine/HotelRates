"""Page Récupérer les prix : formulaire, puis suivi du relevé groupé."""
from datetime import date, timedelta

from nicegui import ui

from .. import bulk_fetch, veille_competitive
from ..database import read_hotels
from . import fetch, settings, theme
from .events_page import TOGGLE
from .formats import DAYS
from .prices_page import SOURCES
from .settings_page import ADULT_CHOICES, GRID, _styled

ERROR = theme.LEVELS["error"][1]
CELL = """
<q-td :props="props">
    <div :class="['waiting', 'missing'].includes(props.value.kind) ? 'muted' : ''"
         :style="props.value.kind === 'failed' ? 'color: """ + ERROR + """' : ''">{{ props.value.text }}</div>
    <div v-if="props.value.note" class="muted text-xs">{{ props.value.note }}</div>
</q-td>"""


def page():
    with theme.frame("/recuperer"):
        FetchView()


class FetchView:
    def __init__(self):
        self.hotels = read_hotels()
        self.mine = next(hotel for hotel in self.hotels if hotel.mon_hotel)
        self.shown = None  # (relevé, version, adultes) déjà dessinés
        self.table = None
        self.adults_shown = None
        self.ready = False
        ui.label("Récupérer les prix").classes("text-xl font-semibold")
        with ui.column().classes("card gap-4"):
            self._nights()
            self._hotels()
            self._people()
            self._methods()
            self._speed()
            with ui.row().classes("w-full items-center gap-3"):
                self.summary = ui.label().classes("muted")
                ui.space()
                self.fetch_button = ui.button("Récupérer", icon="cloud_download", on_click=self.launch) \
                    .props("unelevated no-caps").mark("fetch")
            ui.label(
                "Chaque prix est enregistré dès qu'il est trouvé. "
                "Ceux des concurrents pour 2 adultes comptent dans le prochain calcul de mes prix."
            ).classes("muted")
        self.follow = ui.column().classes("card gap-3")
        self.follow.visible = False
        with self.follow:
            self.notice = ui.column().classes("w-full")
            self.progress = ui.linear_progress(value=0, show_value=False).classes("w-full")
            self.stop_button = ui.button("Arrêter", on_click=self.halt).props("outline no-caps color=negative").mark("stop")
            self.adults_toggle = ui.toggle({2: ADULT_CHOICES[2]}, value=2, on_change=self.refresh)
            self.adults_toggle.props(TOGGLE + " padding='4px 12px'").classes("border border-slate-200")
            self.adults_toggle.visible = False
            self.table_box = ui.column().classes("w-full")
        self.ready = True
        self._preview()
        self.refresh()
        ui.timer(1, self.refresh)

    def _error(self):
        label = ui.label().classes("text-sm")
        label.style(f"color: {ERROR}")
        label.visible = False
        return label

    def _show_error(self, label, message):
        label.text = message or ""
        label.visible = bool(message)

    def _nights(self):
        ui.label("Nuits").classes("font-semibold")
        today = date.today()
        with ui.element("div").classes(GRID):
            self.first = _styled(ui.input("Première nuit", value=today.isoformat()).props("type=date stack-label"))
            self.last = _styled(ui.input("Dernière nuit", value=(today + timedelta(days=6)).isoformat())
                                .props("type=date stack-label"))
        with ui.row().classes("gap-x-3 gap-y-1"):
            self.days = [ui.checkbox(label, value=True, on_change=self._preview) for label in DAYS]
        self.first.on_value_change(self._preview)
        self.last.on_value_change(self._preview)
        self.days_error = self._error()

    def _hotels(self):
        with ui.row().classes("w-full items-center gap-x-3"):
            ui.label("Hôtels").classes("font-semibold")
            self.hotel_toggle = ui.button("Tout cocher", on_click=self._toggle_hotels).props("flat no-caps dense")
        ordered = [hotel for hotel in self.hotels if not hotel.mon_hotel] + [self.mine]
        with ui.row().classes("w-full items-center gap-x-4 gap-y-1"):
            self.hotel_boxes = {}
            for hotel in ordered:
                caption = f"{hotel.name} (mon prix public)" if hotel.mon_hotel else hotel.name
                self.hotel_boxes[hotel.short] = ui.checkbox(
                    caption, value=not hotel.mon_hotel, on_change=self._hotels_changed,
                )
            self.booking_box = ui.checkbox(
                f"{self.mine.name} (mes prix sur Booking)",
                value=bool(self.mine.url_booking),
                on_change=self._hotels_changed,
            )
        self.hotels_error = self._error()
        self._hotels_changed()

    def _people(self):
        ui.label("Personnes").classes("font-semibold")
        with ui.row().classes("gap-x-4"):
            self.adult_boxes = {
                count: ui.checkbox(label, value=count == 2, on_change=self._preview)
                for count, label in ADULT_CHOICES.items()
            }
        self.adults_error = self._error()

    def _methods(self):
        ui.label("Méthodes").classes("font-semibold")
        with ui.row().classes("gap-x-4"):
            self.method_boxes = {
                key: ui.checkbox(SOURCES[key][:1].upper() + SOURCES[key][1:], value=True, on_change=self._preview)
                for key in veille_competitive.METHODS
            }
        self.methods_error = self._error()
        ui.label("Pour chaque prix, une méthode est tirée au sort. Si elle ne trouve rien, une autre est essayée.").classes("muted")
        official = [hotel.short for hotel in self.hotels if hotel.direct]
        if official:
            ui.label(f"Site de l'hôtel : seulement pour {', '.join(official)}.").classes("muted")
        ui.label("Mes prix sur Booking sont toujours lus sur la page de l'hôtel, sans tirage au sort.").classes("muted")

    def _speed(self):
        ui.label("Vitesse").classes("font-semibold")
        with ui.element("div").classes(GRID):
            self.scripts = _styled(ui.number("Scripts en parallèle", value=3, step=1, on_change=self._preview))
            self.delay = _styled(ui.number(
                "Délai entre chaque relevé d'un script", value=2, step=0.5, suffix="s", on_change=self._preview,
            ))

    def form(self):
        return {
            "premiere_nuit": self.first.value,
            "derniere_nuit": self.last.value,
            "jours": [rank for rank, box in enumerate(self.days) if box.value],
            "hotels": [short for short, box in self.hotel_boxes.items() if box.value],
            "booking": bool(self.booking_box.value),
            "adultes": [count for count, box in self.adult_boxes.items() if box.value],
            "methodes": [key for key, box in self.method_boxes.items() if box.value],
            "scripts": self.scripts.value,
            "delai": self.delay.value,
        }

    def _preview(self, *_):
        if self.ready:
            self.summary.text = fetch.describe(self.form())

    def _all_hotel_boxes(self):
        return (*self.hotel_boxes.values(), self.booking_box)

    def _hotels_changed(self, *_):
        all_on = all(box.value for box in self._all_hotel_boxes())
        self.hotel_toggle.text = "Tout décocher" if all_on else "Tout cocher"
        self._preview()

    def _toggle_hotels(self):
        all_on = all(box.value for box in self._all_hotel_boxes())
        for box in self._all_hotel_boxes():
            box.value = not all_on
        self._hotels_changed()

    def _clear_errors(self):
        for field in (self.first, self.last, self.scripts, self.delay):
            field.error = None
        for label in (self.days_error, self.hotels_error, self.adults_error, self.methods_error):
            self._show_error(label, "")

    def launch(self):
        self._clear_errors()
        try:
            targets, scripts, delay, methods = fetch.checked(self.form())
        except settings.Refused as error:
            fields = error.fields
            mapping = {
                "premiere_nuit": self.first, "derniere_nuit": self.last,
                "scripts": self.scripts, "delai": self.delay,
            }
            for name, field in mapping.items():
                if name in fields:
                    field.error = fields[name]
            self._show_error(self.days_error, fields.get("jours"))
            self._show_error(self.hotels_error, fields.get("hotels"))
            self._show_error(self.adults_error, fields.get("adultes"))
            self._show_error(self.methods_error, fields.get("methodes"))
            ui.notify(f"Relevé non lancé. {settings.explain(error)}.", type="negative", multi_line=True)
            return
        hotels = {hotel.short: hotel for hotel in self.hotels}
        try:
            bulk_fetch.start(targets, hotels, scripts, delay, methods)
        except bulk_fetch.AlreadyRunning:
            ui.notify("Un relevé est déjà en cours.", type="warning")
            return
        self.shown = None
        self.refresh()

    def halt(self):
        run = bulk_fetch.current()
        if run is not None:
            run.stop()
        self.refresh()

    def refresh(self):
        run = bulk_fetch.current()
        self.fetch_button.set_enabled(run is None or not run.running)
        if run is None:
            self.follow.visible = False
            return
        self.follow.visible = True
        adults_choices = list(dict.fromkeys(target.adults for target in run.targets))
        wanted = {count: ADULT_CHOICES[count] for count in adults_choices}
        if adults_choices and self.adults_toggle.options != wanted:
            self.adults_toggle.set_options(wanted, value=adults_choices[0])
        self.adults_toggle.visible = len(adults_choices) > 1
        adults = self.adults_toggle.value if adults_choices else 2
        key = (id(run), run.version, adults)
        if key == self.shown:
            return
        self.shown = key
        self.notice.clear()
        with self.notice:
            theme.notice(*fetch.status(run))
        self.progress.value = 0 if not run.total else run.done / run.total
        self.stop_button.visible = run.running
        rebuild = self.table is None or self.adults_shown != (id(run), adults)
        rows = fetch.grid_rows(run, adults)
        if rebuild:
            self.table_box.clear()
            cols = fetch.columns(run)
            with self.table_box:
                self.table = ui.table(rows=rows, row_key="night", pagination=31, columns=[
                    {"name": "label", "label": "Nuit", "field": "label", "align": "left"},
                    *[{"name": field, "label": title, "field": field, "align": "left"}
                      for field, title in cols.items()],
                ]).props("dense flat rows-per-page-options=[31,62,0]").classes("w-full first-column-fixed")
                for field in cols:
                    self.table.add_slot(f"body-cell-{field}", CELL)
            self.adults_shown = (id(run), adults)
        else:
            self.table.update_rows(rows)
        self.table.pagination_controls = len(rows) > 31
