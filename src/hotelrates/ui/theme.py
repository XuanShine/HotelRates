"""Apparence commune aux pages : couleurs, en-tête, état de l'automate."""
from contextlib import contextmanager
from datetime import datetime

from nicegui import app, run, ui

from .. import config, journal
from ..clients import read_clients
from ..models import ADULTS
from . import data

COLORS = {
    "primary": "#1f4e5f", "secondary": "#7c6fb0", "accent": "#c08a3e", "info": "#5b6b82",
    "positive": "#2f855a", "negative": "#c53030", "warning": "#b7791f",
}
# Fond, texte et icône : un état se lit aussi sans la couleur.
LEVELS = {
    "ok": ("#e6f2eb", "#276749", "check_circle"),
    "warning": ("#f8f0e0", "#8a5a12", "schedule"),
    "error": ("#fbe9e9", "#c53030", "error"),
    "unknown": ("#eef1f5", "#5b6b82", "help"),
}
PAGES = {"/": ("Prix", "sell"), "/historique": ("Historique", "show_chart"), "/automate": ("Automate", "smart_toy")}
ADULTS_PAGES = {
    f"/adultes/{count}": (f"{count} adulte{'s' if count > 1 else ''}", "person" if count == 1 else "group")
    for count in ADULTS
}
SETTINGS_PAGES = {
    "/parametres/hotel": ("Mon hôtel", "hotel"),
    "/parametres/hotels": ("Liste des hôtels", "format_list_bulleted"),
    "/parametres/reglages": ("Autres paramètres", "tune"),
}

# Rien ne vient d'un autre site : l'interface marche sans accès à Internet.
CSS = """
body { font-family: "Inter", "Segoe UI", system-ui, sans-serif; font-size: 14px; color: #1e293b; background: #f5f7f9; }
.muted { color: #5b6b82; }
.card { background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; width: 100%; }
.pill { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px;
        font-size: 12px; font-weight: 500; white-space: nowrap; }
.nav { display: flex; align-items: center; gap: 6px; padding: 6px 12px; border-radius: 6px;
       color: #475569; font-weight: 500; text-decoration: none; }
.nav:hover { background: #f1f5f9; }
.nav.active { background: #e4eef1; color: #1f4e5f; font-weight: 600; }
.q-table--dense .q-table th, .q-table--dense .q-table td { height: 36px; padding: 4px 10px; }
.q-table th { font-weight: 600; color: #5b6b82; font-size: 12px; }
.q-table td { font-variant-numeric: tabular-nums; }
.first-column-fixed th:first-child, .first-column-fixed td:first-child { position: sticky; left: 0; z-index: 1; background: #fff; }
.reading { display: inline-flex; align-items: center; padding: 1px 6px; border-radius: 4px; }
.reading.up { background: #e6f2eb; color: #276749; padding-left: 0; }
.reading.down { background: #fbe9e9; color: #c53030; padding-left: 0; }
@media (max-width: 639px) {
  nav .nav { padding: 6px 5px; font-size: 13px; }
  nav .nav .q-icon { display: none; }
  .q-table--dense .q-table th, .q-table--dense .q-table td { padding: 4px 6px; }
  .q-table th:not(.sorted) .q-table__sort-icon { display: none; }
}
"""


def setup():
    app.colors(**COLORS)
    ui.add_css(CSS, shared=True)


def pill(level, text, icon=None):
    background, color, default_icon = LEVELS[level]
    with ui.element("span").classes("pill").style(f"background: {background}; color: {color}") as element:
        ui.icon(icon or default_icon, size="14px")
        ui.label(text)
    return element


def notice(level, title, detail=""):
    """Bandeau pleine largeur."""
    background, color, icon = LEVELS[level]
    with ui.row().classes("w-full items-start gap-2 no-wrap rounded-lg px-4 py-3").style(f"background: {background}"):
        ui.icon(icon, size="20px").style(f"color: {color}")
        with ui.column().classes("gap-0 min-w-0"):
            ui.label(title).classes("font-semibold").style(f"color: {color}")
            if detail:
                ui.label(detail).classes("break-words max-w-full")


def dialog_header(dialog, title, subtitle=""):
    with ui.row().classes("w-full items-start no-wrap"):
        with ui.column().classes("gap-0"):
            ui.label(title).classes("text-lg font-semibold")
            if subtitle:
                ui.label(subtitle).classes("muted")
        ui.space()
        ui.button(icon="close", on_click=dialog.close).props("flat round dense color=info aria-label=Fermer")


def legend(entries):
    """Légende d'un graphique : trait pour une ligne, carré pour une surface."""
    with ui.row().classes("gap-x-4 gap-y-1"):
        for shape, color, text in entries:
            with ui.row().classes("items-center gap-1.5 no-wrap"):
                ui.element("span").classes("w-4 h-0.5" if shape == "line" else "w-3 h-3 rounded-sm").style(f"background: {color}")
                ui.label(text).classes("muted text-xs")


@contextmanager
def frame(path):
    """En-tête et zone centrale d'une page. Donne le nom de l'hôtel et la clé de son Sheet."""
    clients = read_clients()
    name = app.storage.user.get("client")
    name = name if name in clients else next(iter(clients))
    sheet_key = clients[name]["key"]

    def choose(event):
        app.storage.user["client"] = event.value
        ui.navigate.reload()

    def leave():
        app.storage.user.clear()
        ui.navigate.to("/login")

    ui.page_title(f"{(PAGES | ADULTS_PAGES | SETTINGS_PAGES)[path][0]} · HotelRates")
    with ui.header().classes("bg-white text-slate-800 border-b border-slate-200 items-center px-4 py-2 gap-x-4 gap-y-1"):
        with ui.row().classes("items-center gap-2 no-wrap"):
            ui.label("HotelRates").classes("text-base font-bold text-primary")
            if len(clients) > 1:
                ui.select(list(clients), value=name, on_change=choose).props("dense borderless")
            else:
                ui.label(name).classes("muted")
        with ui.element("nav").classes("flex gap-1 max-lg:order-2 max-lg:w-full"):
            _links({"/": PAGES["/"]}, path)
            _menu("Adultes", "group", ADULTS_PAGES, path)
            _links({target: entry for target, entry in PAGES.items() if target != "/"}, path)
            _menu("Paramètres", "settings", SETTINGS_PAGES, path)
        ui.space()
        Automation(sheet_key)
        with ui.button(icon="logout", on_click=leave).props("flat round dense color=info aria-label=Déconnexion"):
            ui.tooltip("Déconnexion")
    with ui.column().classes("w-full max-w-[1200px] mx-auto gap-4"):
        yield name, sheet_key


def _menu(label, icon, pages, current):
    with ui.element("button").classes("nav" + (" active" if current in pages else "")).props("aria-haspopup=menu"):
        ui.icon(icon, size="18px")
        ui.label(label)
        with ui.menu().props("auto-close"), ui.column().classes("p-1 gap-0.5 items-stretch"):
            _links(pages, current)


def _links(pages, current):
    for target, (label, icon) in pages.items():
        with ui.link(target=target).classes("nav" + (" active" if target == current else "")):
            ui.icon(icon, size="18px")
            ui.label(label)


class Automation:
    """État de l'automate, et bouton qui lui demande une mise à jour immédiate."""

    requests = {}  # {clé du Sheet: heure de la demande}, commun à toutes les pages ouvertes

    def __init__(self, sheet_key):
        self.sheet_key = sheet_key
        self.level = "unknown"
        self.status = ui.link(target="/automate").classes("no-underline max-sm:order-1 max-sm:w-full").mark("automation")
        self.button = ui.button("Mettre à jour", icon="refresh", on_click=self.request)
        self.button.props("outline dense no-caps").classes("px-2")
        with self.button:
            ui.tooltip("Relever les prix de ce soir, tout recalculer et envoyer à WuBook")
        ui.timer(20, self.refresh)

    async def refresh(self):
        entries = await run.io_bound(journal.read_entries)
        self.level, title, detail = data.automation_status(entries, data.last_sheet(self.sheet_key))
        self.status.clear()
        with self.status, pill(self.level, title):
            if detail:
                ui.tooltip(detail)

        asked = self.requests.get(self.sheet_key)
        answer = asked and data.update_answer(entries, asked)
        if answer:
            level, message = answer
            ui.notify(message, type={"ok": "positive", "error": "negative"}.get(level, level))
            self.requests.pop(self.sheet_key, None)
        waiting = self.sheet_key in self.requests
        self.button.text = "En attente" if waiting else "Mettre à jour"
        self.button.set_enabled(not waiting)

    async def request(self):
        self.button.disable()
        try:
            await run.io_bound(config.request_update, self.sheet_key)
        except Exception as error:
            ui.notify(f"Demande non envoyée. {data.explain(error)}.", type="negative")
            self.button.enable()
            return
        self.requests[self.sheet_key] = datetime.now()
        if self.level == "error":
            ui.notify("Demande enregistrée. L'automate la traitera quand il refonctionnera.", type="warning")
        else:
            ui.notify("Demande envoyée. L'automate s'en occupe dans les 2 minutes.", type="positive")
        await self.refresh()
