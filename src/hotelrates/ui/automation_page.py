"""Page Automate : ses tâches et son journal."""
from nicegui import run, ui

from .. import journal
from ..database import read_settings
from . import data, theme
from .formats import ago

# Tâches de scheduler : nom dans le journal, titre, fréquence. Les {champs} sont ceux de models.Settings.
JOBS = (
    ("yield_revenue", "Calculer les prix et les envoyer à WuBook", "toutes les {minutes_calcul} minutes"),
    ("read_my_prices", "Lire mes prix dans WuBook", "toutes les {minutes_calcul} minutes"),
    ("update_random_price", "Relever un prix au hasard sur les {jours_suivis} prochaines nuits", "toutes les {minutes_releve} minutes"),
    ("fill_one_missing_price_random", "Relever un prix manquant", "toutes les {minutes_prix_manquant} minutes environ"),
    ("update_prices_by_adults", "Relever une nuit pour 1 à 4 adultes", "toutes les {minutes_adultes} minutes"),
    ("find_price_today", "Relever tous les prix de ce soir", "chaque jour à {heure_ce_soir}"),
    ("cleanup", "Retirer du Sheet les nuits passées", "chaque jour à 00:05"),
    ("UPDATE_GO", "Mise à jour demandée avec le bouton", "sur demande"),
)
TITLES = {name: title.partition(" sur les ")[0] for name, title, _ in JOBS} | {
    "start_history": "Copier les prix du Sheet dans l'historique",
    "watch_config": "Lire la demande de mise à jour",
    "watch_settings": "Appliquer les paramètres",
}
JOURNAL_LINES = 200


def page():
    with theme.frame("/automate") as (_, sheet_key):
        AutomationView(sheet_key)


class AutomationView:
    def __init__(self, sheet_key):
        self.sheet_key = sheet_key
        self.entries = None
        ui.label("Automate").classes("text-xl font-semibold")
        self.status = ui.column().classes("w-full")
        with ui.column().classes("card gap-2"):
            with ui.row().classes("w-full items-center"):
                ui.label("Tâches").classes("font-semibold")
                ui.space()
                ui.link("Changer les fréquences", "/parametres/reglages")
            self.jobs = ui.column().classes("w-full gap-0")
        with ui.column().classes("card gap-2"):
            with ui.row().classes("w-full items-center"):
                ui.label("Journal").classes("font-semibold")
                ui.space()
                self.only_problems = ui.switch("Alertes et erreurs seulement", value=True, on_change=self.show_journal)
            self.journal = ui.column().classes("w-full gap-0")
        ui.timer(20, self.load)

    async def load(self):
        entries = await run.io_bound(journal.read_entries)
        if entries == self.entries:
            return
        self.entries = entries
        self.status.clear()
        with self.status:
            level, title, detail = data.automation_status(entries, data.last_sheet(self.sheet_key))
            theme.notice(level, title, detail)
        self.show_jobs()
        self.show_journal()

    def show_jobs(self):
        states, settings = journal.job_states(self.entries), read_settings().model_dump()
        self.jobs.clear()
        with self.jobs:
            for key, title, frequency in JOBS:
                state = states.get(key, {})
                with ui.row().classes("w-full items-center gap-x-4 gap-y-1 py-2 border-t border-slate-200"):
                    with ui.column().classes("gap-0 grow basis-72"):
                        ui.label(title.format_map(settings))
                        ui.label(frequency.format_map(settings)).classes("muted text-xs")
                    with ui.column().classes("gap-0 basis-72 grow"):
                        if not state:
                            ui.label("Pas encore dans le journal").classes("muted")
                        elif state["ok"]:
                            theme.pill("ok", f"Réussie {ago(state['done'])}")
                        else:
                            theme.pill("error", f"Échec {ago(state['failed'])}")
                            ui.label(state["reason"]).classes("text-xs break-words max-w-full")

    def show_journal(self):
        entries = self.entries or []
        if self.only_problems.value:
            entries = [entry for entry in entries if entry["level"] in ("WARNING", "ERROR", "CRITICAL")]
        self.journal.clear()
        with self.journal:
            if not entries:
                ui.label("Rien à signaler." if self.entries else "Le journal est vide.").classes("muted")
            for entry in reversed(entries[-JOURNAL_LINES:]):
                _journal_line(entry)


def _journal_line(entry):
    level = {"WARNING": "warning", "ERROR": "error", "CRITICAL": "error"}.get(entry["level"])
    message, outcome = entry["message"], journal.OUTCOME.match(entry["message"])
    if outcome and outcome[2] == "FAILED":
        message = f"Échec : {TITLES.get(outcome[1], outcome[1])}"
    with ui.row().classes("w-full gap-3 py-1 border-t border-slate-200 no-wrap items-start"):
        ui.label(f"{entry['time']:%d/%m %H:%M:%S}").classes("muted tabular-nums whitespace-nowrap")
        with ui.column().classes("gap-0 min-w-0 grow"):
            label = ui.label(message).classes("break-words max-w-full")
            if level:
                label.style(f"color: {theme.LEVELS[level][1]}")
            if outcome and outcome[2] == "FAILED":
                ui.label(journal.reason(entry)).classes("text-xs break-words max-w-full")
            if entry["details"]:
                with ui.expansion("Trace complète").props("dense header-class='muted px-0'").classes("w-full text-xs"):
                    ui.label(entry["details"]).classes("whitespace-pre-wrap break-words max-w-full font-mono")
