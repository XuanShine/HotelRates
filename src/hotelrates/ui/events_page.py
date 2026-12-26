"""Page Événements : nuits à surveiller et dates à confirmer."""
from datetime import date

from nicegui import run, ui

from ..database import read_events
from ..models import Evenement
from . import events, settings, theme
from .formats import MISSING, NBSP, full_day, night_range, plural
from .settings_page import GRID, _save, _styled

TYPES = {"evenement": "Événement", "vacances": "Vacances scolaires"}
FILTERS = {"all": "Tout", "evenement": "Événements", "ferie": "Jours fériés", "vacances": "Vacances"}
IMPORTANCE = {1: "Faible", 2: "Moyenne", 3: "Forte"}
COLORS = {1: theme.LEVELS["unknown"][:2], 2: ("#e4eef1", theme.COLORS["primary"]), 3: (theme.COLORS["primary"], "white")}
TOGGLE = "no-caps dense unelevated toggle-color=primary color=white text-color=info"
WARNING = '<span class="pill" :style="props.row.warning">À confirmer</span>'
CELLS = {
    "name": """
        <div class="font-medium">{{ props.value }}</div>
        <div class="muted text-xs">{{ props.row.place }}</div>
        <div v-if="props.row.warning" class="md:hidden mt-1">""" + WARNING + """</div>""",
    "dates": """
        <div>{{ props.value }}</div>
        <div class="muted text-xs text-balance">{{ props.row.duration }}</div>""",
    "importance": '<span class="pill" :style="props.row.colors">{{ props.value }}</span>',
    "status": '<span v-if="props.row.warning">' + WARNING + '</span><span v-else class="muted text-xs">Confirmées</span>',
    "previous": '<span class="muted">{{ props.value }}</span>',
}


def _dates(event):
    return night_range(date.fromisoformat(event.premiere_nuit), date.fromisoformat(event.derniere_nuit))


def _row(event, editions, today):
    previous = events.previous_edition(event, editions)
    duration = plural(events.nights(event), "nuit")
    if event.derniere_nuit >= today.isoformat():
        days = (date.fromisoformat(event.premiere_nuit) - today).days
        when = {0: "ce soir", 1: "demain"}.get(days, f"dans{NBSP}{days}{NBSP}jours")
        duration += " · " + ("en cours" if days < 0 else when)
    background, color = COLORS[event.importance]
    warning, text, _ = theme.LEVELS["warning"]
    return {
        "id": event.id, "name": event.nom,
        "place": {"ferie": "Jour férié", "vacances": "Vacances scolaires"}.get(event.type, event.ville or ""),
        "dates": _dates(event).replace(" ", NBSP).replace(f"→{NBSP}", "→ "),  # sur téléphone, à la ligne après la flèche
        "duration": duration,
        "importance": IMPORTANCE[event.importance], "colors": {"background": background, "color": color},
        "warning": None if event.confirme else {"background": warning, "color": text},
        "previous": _dates(previous) if previous else MISSING,
    }


def page():
    with theme.frame("/evenements"):
        EventsView()


class EventsView:
    def __init__(self):
        ui.add_css("""
            .events .q-table td { white-space: normal; overflow-wrap: anywhere; padding-block: 9px; }
            @media (max-width: 767px) {
                .events .q-table { table-layout: fixed; }
                .events th:nth-child(1) { width: 32%; }
                .events th:nth-child(3) { width: 84px; }
                .events td:nth-child(2) { font-size: 12.5px; }
                .event-types .q-btn { font-size: 13px; padding-inline: 5px !important; }
            }
        """)
        with ui.row().classes("w-full items-center gap-x-4 gap-y-2"):
            ui.label("Événements").classes("text-xl font-semibold")
            self.count = ui.label().classes("muted max-sm:w-full")
            ui.space().classes("max-sm:hidden")
            self.period = ui.toggle(["À venir", "Passés"], value="À venir", on_change=self.show)
            self.period.props(TOGGLE + " padding='4px 12px'").classes("border border-slate-200")
            ui.button("Ajouter un événement", icon="add", on_click=lambda: self.open(Evenement())) \
                .props("unelevated dense no-caps").classes("px-3 max-sm:px-2")
        with ui.column().classes("card gap-3 max-sm:!px-2"):
            with ui.row().classes("w-full items-center gap-x-5 gap-y-3"):
                self.kind = ui.toggle(FILTERS, value="all", on_change=self.show).mark("event-types")
                self.kind.props(TOGGLE + " padding='4px 12px'").classes("event-types border border-slate-200")
                self.pending = ui.switch("Dates à confirmer seulement", on_change=self.show).props("dense")
            ui.label("Cliquer sur une ligne pour la modifier. Cette liste ne change aucun prix.").classes("muted")
            self.empty = ui.column().classes("w-full")
            with self.empty:
                theme.notice("unknown", "Aucun événement pour cette sélection")
            self.table = ui.table(rows=[], row_key="id", pagination=31, columns=[
                {"name": name, "label": label, "field": name, "align": "left", "classes": hide, "headerClasses": hide}
                for name, label, hide in (
                    ("name", "Événement", ""), ("dates", "Nuits", ""), ("importance", "Importance", ""),
                    ("status", "Dates", "max-md:hidden"), ("previous", "Édition précédente", "max-lg:hidden"),
                )
            ]).props("dense flat rows-per-page-options=[31,62,0]").classes("w-full events")
            for column, template in CELLS.items():
                self.table.add_slot(f"body-cell-{column}", f'<q-td :props="props" class="cursor-pointer">{template}</q-td>')
            self.table.on("rowClick", lambda event: self.choose(event.args[1]["id"]), [[], ["id"], None])
        self.dialog = ui.dialog()
        self.show()

    def show(self):
        today = date.today()
        editions = read_events()
        past = self.period.value == "Passés"
        rows = [event for event in editions if (event.derniere_nuit < today.isoformat()) == past]
        if past:
            rows.reverse()
        if self.kind.value != "all":
            rows = [event for event in rows if event.type == self.kind.value]
        pending = sum(not event.confirme for event in rows)
        period = ("passé" if len(rows) < 2 else "passés") if past else "à venir"
        self.count.text = f"{len(rows)} {period}, {plural(pending, 'date')} à confirmer"
        if self.pending.value:
            rows = [event for event in rows if not event.confirme]
        self.empty.visible = not rows
        self.table.visible = bool(rows)
        self.table.pagination_controls = len(rows) > 31
        self.table.update_rows([_row(event, editions, today) for event in rows])

    def choose(self, event_id):
        event = next((event for event in read_events() if event.id == event_id), None)
        if event is None:
            self.show()
        else:
            self.open(event)

    def open(self, event):
        """Une fiche sans identifiant prépare un ajout."""
        async def save():
            action = (events.save_event, event.id) if event.id else (events.add_event,)
            if await _save(button, fields, *action):
                ui.notify("Événement enregistré" if event.id else "Événement ajouté", type="positive")
                self.dialog.close()
                self.show()

        editions = read_events()
        previous = events.previous_edition(event, editions) if event.nom else None
        subtitle = f"Édition précédente : {_dates(previous)}" if previous else ""
        self.dialog.clear()
        with self.dialog, ui.card().classes("w-full !max-w-[680px] p-5 max-sm:p-4 gap-4 max-sm:gap-3"):
            theme.dialog_header(self.dialog, event.nom if event.id else "Ajouter un événement", subtitle)
            fields = _fields(event)
            with ui.row().classes("w-full items-center gap-2"):
                if event.id and event.type in TYPES and not events.has_later_edition(event, editions):
                    ui.button("Préparer l'édition suivante", icon="event_repeat", on_click=lambda: self.open(events.next_edition(event))) \
                        .props("outline no-caps").classes("max-sm:w-full sm:order-1")
                if event.id:
                    ui.button("Supprimer", icon="delete", on_click=lambda: self.remove(event)).props("flat no-caps color=negative").mark("remove")
                ui.space()
                button = ui.button("Enregistrer", on_click=save).props("unelevated no-caps").classes("sm:order-2").mark("save")
        self.dialog.open()

    async def remove(self, event):
        with ui.dialog() as question, ui.card().classes("p-5 gap-3"):
            period = ("le " if events.nights(event) == 1 else "du ") + _dates(event).replace(" → ", " au ")
            ui.label(f"Supprimer {event.nom}, {period} ?").classes("text-lg font-semibold")
            with ui.row().classes("w-full justify-end"):
                ui.button("Annuler", on_click=question.close).props("flat no-caps")
                ui.button("Confirmer la suppression", on_click=lambda: question.submit(True)).props("unelevated no-caps color=negative")
        confirmed = await question
        question.delete()
        if not confirmed:
            return
        try:
            await run.io_bound(events.remove_event, event.id)
        except Exception as error:
            ui.notify(f"Non supprimé. {settings.explain(error)}.", type="negative", multi_line=True)
            return
        ui.notify("Événement supprimé", type="positive")
        self.dialog.close()
        self.show()


def _fields(event):
    def preview():
        try:
            first = events.checked_night(fields["premiere_nuit"].value)
            last = events.checked_night(fields["derniere_nuit"].value)
            count, departure = events.checked_stay(first, last, event)
        except (ValueError, settings.Refused):
            stay.text = ""
        else:
            stay.text = f"{plural(count, 'nuit')}, départ le {full_day(departure)}"

    with ui.element("div").classes(GRID + " max-sm:gap-y-2"):
        fields = {}
        if event.type == "ferie":
            _styled(ui.input("Type", value="Jour férié")).disable()
        else:
            fields["type"] = _styled(ui.select(TYPES, label="Type", value=event.type))
        fields["nom"] = _styled(ui.input("Nom", value=event.nom or "")).set_enabled(event.type != "ferie")
        with ui.element("div").classes("col-span-full grid grid-cols-2 gap-4"):
            fields["ville"] = _styled(ui.input("Ville", value=event.ville))
            fields["importance"] = _styled(ui.select(IMPORTANCE, label="Importance", value=event.importance))
        fields["premiere_nuit"] = _styled(ui.input("Première nuit", value=event.premiere_nuit).props("type=date stack-label"),
                                          "La nuit du 15 au 16 s'écrit 15")
        fields["derniere_nuit"] = _styled(ui.input("Dernière nuit", value=event.derniere_nuit).props("type=date stack-label"))
        stay = ui.label().classes("font-medium self-center").mark("stay")
        for key in ("premiere_nuit", "derniere_nuit"):
            fields[key].on_value_change(preview)
        preview()
        fields["confirme"] = ui.checkbox("Dates confirmées", value=event.confirme)
        fields["regle"] = _styled(ui.input("Règle de prix conseillée (facultatif)", value=event.regle),
                                  "Pour mémoire, jamais appliquée seule. Par exemple 20 ou [250, 500]").classes("col-span-full")
        with ui.row().classes("col-span-full items-center no-wrap"):
            fields["source"] = _styled(ui.input("Page où vérifier les dates", value=event.source)).classes("min-w-0")
            if event.source and event.source.startswith(("https://", "http://")):
                ui.link("Ouvrir", event.source, new_tab=True)
        fields["note"] = _styled(ui.textarea("Note", value=event.note or "").props("rows=2 autogrow")).classes("col-span-full")
    return fields
